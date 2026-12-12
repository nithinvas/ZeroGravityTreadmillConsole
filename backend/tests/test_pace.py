"""The comfortable speed test, against a simulated walker whose preferred speed is known."""

from __future__ import annotations

import json
from pathlib import Path

from treadmill.device.gait_model import GaitModel, GaitParams
from treadmill.gait import pace
from treadmill.gait.pace import PaceTest

RATE = 250.0
LENGTH, WIDTH = 0.78, 0.46


def corners(kg: float, x: float, y: float) -> tuple[float, float, float, float]:
    """The four corner loads that put `kg` at (x, y): the COP formula backwards."""
    a, b = x / (WIDTH / 2), y / (LENGTH / 2)
    return (kg / 4 * (1 - a + b), kg / 4 * (1 + a + b), kg / 4 * (1 + a - b), kg / 4 * (1 - a - b))


class Rig:
    def __init__(self, preferred_kph: float, belt_kph: float, tmp: Path | None = None,
                 load_scale: float = 1.0) -> None:
        self.belt = belt_kph
        self.load_scale = load_scale
        self.gait = GaitModel(GaitParams(preferred_kph=preferred_kph, belt_kph=belt_kph, wander_m=0.005))
        self.test = PaceTest(tmp, belt=lambda: self.belt, length_m=LENGTH, width_m=WIDTH,
                             offload=lambda: 0.0)
        self.t = 0.0

    def walk(self, seconds: float) -> None:
        end = self.t + seconds
        while self.t < end:
            self.gait.set(belt_kph=self.belt)
            kg, x, y = self.gait.at(self.t)
            self.test.add(int(self.t * 1e6), corners(kg * self.load_scale, x, y))
            self.t += 1 / RATE

    def until(self, state: str, limit_s: float = 300) -> None:
        waited = 0.0
        while self.test.state != state and waited < limit_s:
            self.walk(1.0)
            waited += 1.0


def test_it_warms_up_first_and_suggests_nothing_meanwhile() -> None:
    rig = Rig(preferred_kph=3.0, belt_kph=2.0)
    rig.walk(20)
    live = rig.test.live()
    assert live["state"] == "warmup"
    assert 35 <= live["warmup_left_s"] <= 45
    assert live["suggestion"] is None


def test_a_belt_that_is_too_slow_gets_a_faster_suggestion_and_then_a_result() -> None:
    rig = Rig(preferred_kph=3.0, belt_kph=2.0)
    rig.until("finding")
    rig.walk(pace.SETTLE_S + 8)
    first = rig.test.live()["suggestion"]
    assert first is not None and first["change"] == "faster"
    assert first["kph"] - 2.0 <= pace.MAX_CHANGE_KPH + 1e-9      # never a big jump at once

    # The therapist taps Apply each time, until it settles.
    for _ in range(12):
        s = rig.test.live()["suggestion"]
        if rig.test.state == "found":
            break
        if s is not None:
            rig.test.record_apply(s["kph"])
            rig.belt = s["kph"]
        rig.walk(pace.SETTLE_S + 10)
    rig.until("found", limit_s=60)
    result = rig.test.live()["result"]
    assert result is not None
    assert abs(result["kph"] - 3.0) <= 0.3


def test_a_belt_that_is_too_fast_gets_a_slower_suggestion() -> None:
    rig = Rig(preferred_kph=2.0, belt_kph=3.0)
    rig.until("finding")
    rig.walk(pace.SETTLE_S + 8)
    s = rig.test.live()["suggestion"]
    assert s is not None and s["change"] == "slower"


def test_at_the_right_speed_it_says_so_without_suggesting_a_change() -> None:
    rig = Rig(preferred_kph=2.5, belt_kph=2.5)
    rig.until("finding")
    rig.until("found", limit_s=60)
    live = rig.test.live()
    assert live["suggestion"] is None
    assert live["result"]["kph"] == 2.5


def test_never_suggests_above_five_km_h() -> None:
    rig = Rig(preferred_kph=6.5, belt_kph=4.8)
    rig.until("finding")
    rig.walk(pace.SETTLE_S + 8)
    s = rig.test.live()["suggestion"]
    assert s is not None and s["kph"] <= pace.SPEED_LIMIT_KPH and s["limited"]


def test_holding_the_rails_stops_the_suggestions_and_says_why() -> None:
    rig = Rig(preferred_kph=3.0, belt_kph=2.0)
    rig.until("finding")
    rig.load_scale = 0.6                 # forty percent of the weight into the rails
    rig.walk(5)
    live = rig.test.live()
    assert live["warning"]["kind"] == "rails"
    assert live["suggestion"] is None


def test_changing_speed_in_the_warm_up_starts_it_again() -> None:
    rig = Rig(preferred_kph=3.0, belt_kph=2.0)
    rig.walk(30)
    rig.belt = 2.5
    rig.walk(2)
    live = rig.test.live()
    assert live["state"] == "warmup" and live["warmup_restarted"]
    assert live["warmup_left_s"] >= 55


def test_it_is_saved_with_the_session(tmp_path: Path) -> None:
    rig = Rig(preferred_kph=2.5, belt_kph=2.5, tmp=tmp_path)
    rig.until("found", limit_s=200)
    rig.test.stop()
    saved = json.loads((tmp_path / pace.FILE_NAME).read_text())
    assert saved["status"] == "complete" and saved["result"]["kph"] == 2.5
    assert saved["steps"] and "_t" not in saved["steps"][0]
    assert pace.load(tmp_path)["result"]["kph"] == 2.5


def test_near_the_back_it_warns_and_still_suggests_slowing_down() -> None:
    rig = Rig(preferred_kph=2.0, belt_kph=3.0)
    rig.until("finding")
    rig.walk(pace.SETTLE_S + 8)
    live = rig.test.live()
    assert live["warning"]["kind"] == "back"
    assert live["suggestion"]["change"] == "slower"


def test_through_the_console(tmp_path: Path) -> None:
    """A session of the new kind starts the test, caps the speed at 5 km/h, applies, and saves."""
    import asyncio

    from fastapi.testclient import TestClient

    from treadmill.api.app import create_app
    from treadmill.belt.controller import TreadmillController
    from treadmill.belt.link import SimulatedTreadmill
    from treadmill.device.simulator import CELL_COUNTS_PER_KG, ZERO_OFFSETS, SimulatedBoard
    from treadmill.logs import setup_logging
    from treadmill.service import Console, ConsoleConfig

    setup_logging(None, console=False)
    console = Console(SimulatedBoard(rate_hz=500.0),
                      ConsoleConfig(data_dir=tmp_path, nominal_rate_hz=500.0),
                      TreadmillController(SimulatedTreadmill(broadcast_s=0.2)))
    with TestClient(create_app(console)) as c:
        c.post("/api/calibration", json={"zeros": list(ZERO_OFFSETS),
                                         "counts_per_kg": list(CELL_COUNTS_PER_KG)})
        for _ in range(50):
            if console.treadmill.ready:
                break
            asyncio.run(asyncio.sleep(0.1))
        started = c.post("/api/sessions", json={"patient_name": "Asha", "patient_id": "PT-0001",
                                                "kind": "pace-test", "start_speed_kph": 7.0})
        assert started.status_code == 200
        live = c.get("/api/sessions/current/pace-test").json()
        assert live is not None and live["limit_kph"] == 5.0

        # Nothing above 5 km/h reaches the belt in this test, by any route.
        c.post("/api/treadmill/speed", json={"kph": 9.0})
        assert console.treadmill.target_speed_kph <= 5.0
        applied = c.post("/api/sessions/current/pace-test/apply", json={"kph": 6.0})
        assert applied.status_code == 200
        assert console.treadmill.target_speed_kph <= 5.0

        sid = console.sessions.active.id
        c.post("/api/sessions/current/stop", json={})
        report = c.get(f"/api/sessions/{sid}")
        assert report.status_code == 200
        assert report.json()["pace_test"]["status"] in ("complete", "incomplete")
