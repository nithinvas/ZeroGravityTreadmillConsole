"""The live centre of pressure behind the Settings COP test screen."""

from __future__ import annotations

import pytest

from tests.test_decompose import DECK_LENGTH_M, DECK_WIDTH_M, cells_for, walker
from treadmill.gait.cop_live import LiveCop


def feed(cop: LiveCop, t: list[float], cells: list[list[float]], offset: float = 0.0) -> None:
    for ti, c in zip(t, cells):
        cop.add(int((ti + offset) * 1_000_000), c)


def standing(seconds: float, total: float, x: float, y: float, rate: float = 250.0):
    n = int(seconds * rate)
    return [i / rate for i in range(n)], [cells_for(total, x, y) for _ in range(n)]


def new_cop() -> LiveCop:
    cop = LiveCop()
    cop.set_deck(DECK_LENGTH_M, DECK_WIDTH_M)
    return cop


def test_an_empty_deck_draws_nothing() -> None:
    cop = new_cop()
    feed(cop, *standing(3, 2.0, 0.0, 0.0))
    snap = cop.snapshot()
    assert snap["metrics"]["state"] == "empty"
    assert all(p[2] is None for p in snap["points"])


def test_standing_reads_the_plain_centre_of_pressure() -> None:
    cop = new_cop()
    feed(cop, *standing(4, 70.0, 0.04, -0.02))
    m = cop.snapshot()["metrics"]
    assert m["state"] == "standing"
    assert m["centre_x_m"] == pytest.approx(0.04, abs=1e-3)
    assert m["centre_y_m"] == pytest.approx(-0.02, abs=1e-3)
    assert m["centred"] is False and m["off_centre"] is False


def test_walking_finds_the_two_lanes_and_puts_the_patient_between_them() -> None:
    cop = new_cop()
    t, cells, _ = walker(seconds=10, left_x=-0.09, right_x=0.06)
    feed(cop, t, cells)
    m = cop.snapshot()["metrics"]
    assert m["state"] == "walking"
    assert m["left_lane_m"] == pytest.approx(-0.09, abs=0.015)
    assert m["right_lane_m"] == pytest.approx(0.06, abs=0.015)
    assert m["centre_x_m"] == pytest.approx(-0.015, abs=0.01)
    assert m["right_share"] == pytest.approx(0.5, abs=0.06)
    assert m["crossings"] >= 10 and m["steadiness_m"] is not None
    assert m["centred"] is True


def test_leaning_on_one_leg_is_load_not_position() -> None:
    cop = new_cop()
    t, cells, _ = walker(seconds=10, left_x=-0.08, right_x=0.08, left_scale=0.6, right_scale=1.4)
    feed(cop, t, cells)
    m = cop.snapshot()["metrics"]
    assert m["centre_x_m"] == pytest.approx(0.0, abs=0.015)   # still in the middle...
    assert m["right_share"] > 0.6                             # ...loading the right leg harder


def test_walking_off_to_one_side_is_flagged() -> None:
    cop = new_cop()
    t, cells, _ = walker(seconds=10, left_x=0.0, right_x=0.15)
    feed(cop, t, cells)
    m = cop.snapshot()["metrics"]
    assert m["centre_x_m"] == pytest.approx(0.075, abs=0.015)
    assert m["off_centre"] is True


def test_zero_takes_out_what_an_empty_deck_reads() -> None:
    cop = new_cop()
    t, _ = standing(2, 0.0, 0.0, 0.0)
    feed(cop, t, [[3.0, -1.0, 0.5, 1.5] for _ in t])
    cop.zero()
    t2, cells = standing(4, 70.0, 0.0, 0.0)
    feed(cop, t2, [[c + z for c, z in zip(row, (3.0, -1.0, 0.5, 1.5))] for row in cells], offset=3)
    m = cop.snapshot()["metrics"]
    assert m["centre_x_m"] == pytest.approx(0.0, abs=1e-3)
    assert m["centre_y_m"] == pytest.approx(0.0, abs=1e-3)


def test_new_points_only_since_the_last_read_and_corner_shares() -> None:
    cop = new_cop()
    feed(cop, *standing(1, 60.0, 0.0, 0.1))
    first = cop.snapshot()
    feed(cop, *standing(1, 60.0, 0.0, 0.1), offset=1)
    second = cop.snapshot(since=first["seq"])
    assert second["points"] and all(p[0] > first["seq"] for p in second["points"])
    shares = {c["name"]: c["share"] for c in second["corners"]}
    assert shares["TL"] > shares["BL"] and sum(shares.values()) == pytest.approx(1.0, abs=0.01)


def test_the_api_serves_it(tmp_path) -> None:
    from fastapi.testclient import TestClient

    from tests.test_operation import PROFILE, RATE
    from treadmill.api.app import create_app
    from treadmill.device.simulator import SimulatedBoard
    from treadmill.logs import setup_logging
    from treadmill.service import Console, ConsoleConfig

    setup_logging(tmp_path / "logs", console=False)
    console = Console(SimulatedBoard(rate_hz=RATE), ConsoleConfig(data_dir=tmp_path, nominal_rate_hz=RATE))
    console.profile = PROFILE
    with TestClient(create_app(console)) as c:
        r = c.get("/api/cop/live")
        assert r.status_code == 200 and "metrics" in r.json() and r.json()["calibrated"] is True
        c.post("/api/deck", json={"length_cm": 70, "width_cm": 42})
        assert c.get("/api/cop/live").json()["deck"] == {"length_m": 0.70, "width_m": 0.42}
        assert c.post("/api/cop/zero/clear").json() == {"zeroed": False}
