"""The pressure log: every packet the board sends, in memory and on disk."""

from __future__ import annotations

import csv
from pathlib import Path

from fastapi.testclient import TestClient

from treadmill.api.app import create_app
from treadmill.bws.pressure_log import KEEP_DAYS, PressureLog
from treadmill.device.simulator import SimulatedBoard
from treadmill.logs import setup_logging
from treadmill.processor import PressureSample
from treadmill.service import Console, ConsoleConfig


class Clock:
    def __init__(self) -> None:
        self.t = 1_795_000_000.0     # some afternoon in late 2026

    def __call__(self) -> float:
        return self.t


def sample(board_ms: int, psi: float = 13.8) -> PressureSample:
    return PressureSample(arrival_us=0, device_ms=board_ms, psi=psi, segment=1)


def test_repeats_are_kept_but_marked_and_gaps_come_from_the_boards_clock() -> None:
    log = PressureLog(None, wall=Clock())
    log.record(sample(1000), ambient_psi=13.7)
    log.record(sample(1000), ambient_psi=13.7)      # the same measurement again
    log.record(sample(1250), ambient_psi=13.7)
    log.record(sample(7250), ambient_psi=13.7)      # six seconds of nothing
    rows = log.since()["rows"]
    assert [r["new"] for r in rows] == [True, False, True, True]
    assert [r["gap_ms"] for r in rows] == [None, None, 250, 6000]
    assert rows[0]["gauge_psi"] == 0.1
    assert [r["seq"] for r in rows] == [1, 2, 3, 4]


def test_before_a_tare_there_is_no_gauge_reading_only_the_absolute_one() -> None:
    log = PressureLog(None, wall=Clock())
    log.record(sample(10, 13.797), ambient_psi=None)
    row = log.since()["rows"][0]
    assert row["absolute_psi"] == 13.797 and row["gauge_psi"] is None


def test_the_view_asks_only_for_what_it_has_not_seen() -> None:
    log = PressureLog(None, wall=Clock())
    for i in range(10):
        log.record(sample(i * 50), ambient_psi=None)
    got = log.since(after=7)
    assert [r["seq"] for r in got["rows"]] == [8, 9, 10]
    assert got["last_seq"] == 10
    assert len(log.since(after=0, limit=4)["rows"]) == 4


def test_it_says_how_long_the_board_has_been_quiet() -> None:
    clock = Clock()
    log = PressureLog(None, wall=clock)
    assert log.since()["silent_s"] is None
    log.record(sample(0), ambient_psi=None)
    clock.t += 42.0
    assert log.since()["silent_s"] == 42.0


def test_a_board_restart_does_not_read_as_a_negative_gap() -> None:
    log = PressureLog(None, wall=Clock())
    log.record(sample(90_000), ambient_psi=None)
    log.link_lost()
    log.record(sample(72), ambient_psi=None)
    assert log.since()["rows"][-1]["gap_ms"] is None


def test_memory_holds_only_the_last_few_minutes() -> None:
    log = PressureLog(None, keep=100, wall=Clock())
    for i in range(250):
        log.record(sample(i * 50), ambient_psi=None)
    rows = log.since(limit=3000)["rows"]
    assert len(rows) == 100 and rows[0]["seq"] == 151


def test_every_packet_goes_to_a_csv_for_the_day(tmp_path: Path) -> None:
    clock = Clock()
    log = PressureLog(tmp_path, wall=clock)
    log.record(sample(1000, 13.8), ambient_psi=13.7)
    log.record(sample(1000, 13.8), ambient_psi=13.7)
    log.record(sample(4000, 13.9), ambient_psi=13.7)
    log.close()
    files = log.files()
    assert len(files) == 1
    path = log.path_for(files[0]["day"])
    assert path is not None
    with path.open() as f:
        rows = list(csv.DictReader(f))
    assert [r["new"] for r in rows] == ["1", "0", "1"]
    assert rows[2]["gap_ms"] == "3000"
    assert rows[0]["absolute_psi"] == "13.8"


def test_old_days_are_deleted(tmp_path: Path) -> None:
    (tmp_path / "pressure-20200101.csv").write_text("old\n")
    log = PressureLog(tmp_path, wall=Clock())
    log.record(sample(0), ambient_psi=None)
    log.close()
    assert not (tmp_path / "pressure-20200101.csv").exists()
    assert KEEP_DAYS >= 7


def test_a_day_is_the_only_thing_it_will_hand_out(tmp_path: Path) -> None:
    log = PressureLog(tmp_path, wall=Clock())
    log.record(sample(0), ambient_psi=None)
    log.close()
    assert log.path_for("../../etc/passwd") is None
    assert log.path_for("2026112") is None
    assert log.path_for("19990101") is None


def test_the_endpoint_answers_on_a_console_without_a_pump(tmp_path: Path) -> None:
    setup_logging(tmp_path / "logs", console=False)
    console = Console(SimulatedBoard(rate_hz=244.140625),
                      ConsoleConfig(data_dir=tmp_path, nominal_rate_hz=244.140625))
    with TestClient(create_app(console)) as c:
        got = c.get("/api/bws/pressure-log").json()
        assert got["rows"] == [] and got["files"] == []
        assert c.get("/api/bws/pressure-log/20261127.csv").status_code == 404
