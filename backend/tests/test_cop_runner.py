"""The COP test as a session runs it: settling, parts per speed, saving."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.cop_synth import Walker
from treadmill.cop.runner import CopTest, load_parts

US = 1_000_000


def fake_session(tmp_path: Path, speed: float = 3.0):
    return SimpleNamespace(
        id="s1", directory=tmp_path, start_us=10 * US, deck={"length_m": 0.77, "width_m": 0.48},
        conditions=[{"id": 1, "start_s": 0.0, "speed_kph": speed, "incline_percent": 0}],
    )


def feed(test: CopTest, session, w: Walker, rate: float = 244, change=None):
    t, cells = w.sample(rate, jitter=0.2)
    for ti, c in zip(t, cells, strict=False):
        if change:
            change(ti, session)
        test.add(int(ti * US), c)


def test_waits_for_the_speed_to_settle_then_records(tmp_path):
    s = fake_session(tmp_path)
    test = CopTest(s, offload=lambda: 0.0, settle_s=10)
    w = Walker(seconds=9, belt_m_s=3 / 3.6)
    feed(test, s, w)
    assert test.state == "settling" and test.live()["settle_remaining_s"] > 0
    assert not list(tmp_path.glob("cop-test-*"))


def test_runs_to_the_target_and_saves(tmp_path):
    s = fake_session(tmp_path)
    test = CopTest(s, offload=lambda: 20.0, settle_s=5, target_strides=25)
    feed(test, s, Walker(seconds=60, belt_m_s=3 / 3.6, lateral_sd=0.008))
    assert test.state == "done"
    parts = load_parts(tmp_path)
    assert len(parts) == 1
    p = parts[0]
    assert p["status"] == "complete" and p["ended_because"] == "target reached"
    assert p["speed_kph"] == 3.0 and p["offload_pct"] == 20.0
    assert p["metrics"]["quality"]["strides"] >= 25
    assert len(p["analysis"]["answers"]) == 5
    rows = (tmp_path / "cop-test-01.csv").read_text().splitlines()
    assert rows[0].startswith("time_s") and len(rows) > 100 * 20
    assert test.live()["result"]["id"] == 1


def test_a_speed_change_closes_the_part_and_starts_another(tmp_path):
    s = fake_session(tmp_path)
    test = CopTest(s, offload=lambda: 0.0, settle_s=5, target_strides=200, max_s=300)

    def change(ti, session):
        if ti - 10 >= 40 and session.conditions[-1]["id"] == 1:
            session.conditions.append({"id": 2, "start_s": 40.0, "speed_kph": 3.5, "incline_percent": 0})

    feed(test, s, Walker(seconds=90, belt_m_s=3 / 3.6), change=change)
    test.stop()
    parts = load_parts(tmp_path)
    assert [p["speed_kph"] for p in parts] == [3.0, 3.5]
    assert parts[0]["ended_because"] == "condition changed"
    assert parts[1]["ended_because"] == "stopped"
    assert parts[0]["test"] == parts[1]["test"] == 1
    assert parts[1]["t_start_s"] >= 45                    # settled again after the change


def test_an_offload_change_closes_the_part(tmp_path):
    s = fake_session(tmp_path)
    off = {"v": 0.0}
    test = CopTest(s, offload=lambda: off["v"], settle_s=5, target_strides=200, max_s=300)

    def change(ti, session):
        if ti - 10 >= 35:
            off["v"] = 30.0

    feed(test, s, Walker(seconds=70, belt_m_s=3 / 3.6), change=change)
    test.stop()
    parts = load_parts(tmp_path)
    assert parts[0]["ended_because"] == "offload changed"
    assert parts[-1]["offload_pct"] == 30.0


def test_stopped_early_is_too_short(tmp_path):
    s = fake_session(tmp_path)
    test = CopTest(s, offload=lambda: 0.0, settle_s=2)
    feed(test, s, Walker(seconds=12, belt_m_s=3 / 3.6))
    out = test.stop()
    assert out["state"] == "stopped"
    assert load_parts(tmp_path)[0]["status"] == "too_short"


def test_a_second_test_in_the_same_session_numbers_on(tmp_path):
    s = fake_session(tmp_path)
    for _ in range(2):
        test = CopTest(s, offload=lambda: 0.0, settle_s=2, target_strides=20)
        feed(test, s, Walker(seconds=40, belt_m_s=3 / 3.6))
    parts = load_parts(tmp_path)
    assert [p["id"] for p in parts] == [1, 2]
    assert [p["test"] for p in parts] == [1, 2]


def test_progress_off_the_event_loop(tmp_path):
    s = fake_session(tmp_path)
    test = CopTest(s, offload=lambda: 0.0, settle_s=2, target_strides=20, inline=False)
    t, cells = Walker(seconds=40, belt_m_s=3 / 3.6).sample(244)
    for ti, c in zip(t, cells, strict=False):
        test.add(int(ti * US), c)
        if test.progress_due:
            got = test.progress_job()
            if got:
                job, token = got
                test.apply_progress(token, *job())
    assert test.state == "done"
    p = load_parts(tmp_path)[0]
    n = len((tmp_path / "cop-test-01.csv").read_text().splitlines()) - 1
    assert p["duration_s"] == pytest.approx(n / 100, abs=0.05)


def test_too_slow_a_board_is_refused(tmp_path):
    s = fake_session(tmp_path)
    test = CopTest(s, offload=lambda: 0.0, settle_s=2)
    feed(test, s, Walker(seconds=30, belt_m_s=3 / 3.6), rate=20)
    assert test.state == "stopped"
    assert load_parts(tmp_path)[0]["ended_because"] == "board rate too low"


def test_through_the_api_on_the_simulated_walker(tmp_path):
    """Start, watch, stop; the part is saved, in the report, and downloadable."""
    import time

    from fastapi.testclient import TestClient

    from tests.test_operation import PROFILE
    from treadmill.api.app import create_app
    from treadmill.device.simulator import SimulatedBoard
    from treadmill.logs import setup_logging
    from treadmill.service import Console, ConsoleConfig

    rate = 250.0
    setup_logging(tmp_path / "logs", console=False)
    console = Console(SimulatedBoard(rate_hz=rate), ConsoleConfig(data_dir=tmp_path, nominal_rate_hz=rate))
    console.profile = PROFILE
    with TestClient(create_app(console)) as c:
        assert c.post("/api/sessions/current/cop-test/start").status_code == 409   # no session yet
        g = c.post("/api/simulator/gait", json={"cadence_spm": 150, "right_load": 0.8, "belt_kph": 3}).json()
        assert g["mode"] == "gait" and g["right_load"] == 0.8
        r = c.post("/api/sessions", json={"patient_name": "Asha", "patient_id": "P-COP",
                                          "without_treadmill": True, "body_weight_kg": 60,
                                          "speed_kph": 3.0})
        assert r.status_code == 200, r.text
        live = c.post("/api/sessions/current/cop-test/start").json()
        assert live["state"] == "settling"
        assert c.post("/api/sessions/current/cop-test/start").status_code == 409  # one at a time
        console.cop_test.settle_s = 1.0                  # not 30 s in a unit test
        deadline = time.monotonic() + 30
        live = {}
        while time.monotonic() < deadline:
            live = c.get("/api/sessions/current/cop-test").json()
            if live["state"] == "recording" and live["strides"] >= 3 and live["plot"]:
                break
            time.sleep(0.5)
        assert live["state"] == "recording", live
        assert live["status"] == "walking" and live["rate_band"] == "full"
        assert live["plot"]["trace"]
        out = c.post("/api/sessions/current/cop-test/stop").json()
        assert out["state"] == "stopped" and out["result"]["metrics"]["load"]["left_pct"] > 50
        sid = console.sessions.active.id
        c.post("/api/sessions/current/stop", json={})
        assert c.get("/api/sessions/current/cop-test").json() is None
        report = c.get(f"/api/sessions/{sid}").json()
        assert len(report["cop_tests"]) == 1
        assert c.get(f"/api/sessions/{sid}/files/cop-test-01.csv").status_code == 200
        assert c.get(f"/api/sessions/{sid}/files/cop-test-1.csv").status_code == 404
