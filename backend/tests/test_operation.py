"""The Operation page's numbers: energy, pace, laps, the countdown, ratings."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from treadmill import service as service_module
from treadmill.calibration.profile import CalibrationProfile, Method
from treadmill.device.simulator import CELL_COUNTS_PER_KG, ZERO_OFFSETS
from treadmill.service import Console
from treadmill.sessions.energy import EnergyMeter, kcal_per_min, pace_min_per_km
from treadmill.sessions.manager import SessionDetails, SessionManager

RATE = 976.5625
PROFILE = CalibrationProfile(
    tuple(float(z) for z in ZERO_OFFSETS),  # type: ignore[arg-type]
    CELL_COUNTS_PER_KG, Method.FOUR_POSITION, firmware_bcd="0000")


def start(tmp_path: Path, **plan: object) -> SessionManager:
    manager = SessionManager(tmp_path)
    details = SessionDetails(patient_name="Asha Rao", patient_id="P-014", speed_kph=2.0,
                             body_weight_kg=70.0, **plan)  # type: ignore[arg-type]
    manager.start(details, PROFILE, {}, RATE, now_us=0)
    return manager


# ---- energy -------------------------------------------------------------------

def test_the_worked_example_from_the_plan() -> None:
    # 70 kg, 2 km/h, flat, 40% offload: about 1.9 kcal a minute.
    assert kcal_per_min(2.0, 0.0, 70.0, 0.40) == pytest.approx(1.925, abs=0.01)


def test_offload_only_lowers_the_cost_of_moving_not_of_being_alive() -> None:
    standing = kcal_per_min(0.0, 0.0, 70.0, 0.0)
    assert kcal_per_min(0.0, 0.0, 70.0, 0.9) == pytest.approx(standing)
    assert kcal_per_min(3.0, 0.0, 70.0, 0.5) < kcal_per_min(3.0, 0.0, 70.0, 0.0)
    assert kcal_per_min(3.0, 0.0, 70.0, 0.5) > standing


def test_incline_and_running_cost_more() -> None:
    assert kcal_per_min(3.0, 5.0, 70.0) > kcal_per_min(3.0, 0.0, 70.0)
    assert kcal_per_min(8.0, 0.0, 70.0, running=True) > kcal_per_min(8.0, 0.0, 70.0)
    # Downhill is not credited.
    assert kcal_per_min(3.0, -5.0, 70.0) == pytest.approx(kcal_per_min(3.0, 0.0, 70.0))


def test_pace_is_minutes_per_kilometre_and_absent_at_a_crawl() -> None:
    assert pace_min_per_km(2.0) == pytest.approx(30.0)
    assert pace_min_per_km(0.3) is None
    assert pace_min_per_km(None) is None


def test_the_meter_counts_distance_and_time_only_while_the_belt_moves() -> None:
    m = EnergyMeter()
    for _ in range(600):                       # ten minutes at 2 km/h
        m.add(1.0, 2.0, 0.0, 70.0, 0.4, False)
    for _ in range(60):                        # a minute stopped
        m.add(1.0, 0.0, 0.0, 70.0, 0.4, False)
    assert m.distance_m == pytest.approx(333.3, abs=0.5)
    assert m.moving_s == pytest.approx(600)
    assert m.kcal == pytest.approx(19.25, abs=0.2)


def test_an_empty_belt_adds_no_distance_or_energy_but_the_countdown_still_runs() -> None:
    m = EnergyMeter()
    for _ in range(300):                       # five minutes walking
        m.add(1.0, 2.0, 0.0, 70.0, 0.0, False, on_deck=True)
    walked, burned = m.distance_m, m.kcal
    for _ in range(300):                       # five minutes with nobody on the belt
        m.add(1.0, 2.0, 0.0, 70.0, 0.0, False, on_deck=False)
    assert m.distance_m == pytest.approx(walked)
    assert m.kcal == pytest.approx(burned)
    assert m.walking_s == pytest.approx(300)
    assert m.moving_s == pytest.approx(600)    # what the countdown counts


def test_the_deck_is_occupied_by_load_not_by_the_belt(monkeypatch) -> None:
    from treadmill.device.base import LinkState
    from treadmill.service import ON_DECK_HOLD_S, Console

    clock = [1000.0]
    monkeypatch.setattr("treadmill.service.time.monotonic", lambda: clock[0])
    engine = SimpleNamespace(front_kg=0.0, config=SimpleNamespace(min_front_kg=5.0),
                             live=lambda: {"state": "idle"})
    session = SimpleNamespace(engine=engine, last_on_deck=None)
    console = SimpleNamespace(link_state=LinkState.STREAMING, _last_data=clock[0])
    on_deck = lambda: Console._on_deck(console, session)  # noqa: E731

    assert on_deck() is False                  # belt may run; nobody is on it
    engine.front_kg = 30.0
    assert on_deck() is True
    engine.front_kg = 0.0                      # stepped off...
    clock[0] += ON_DECK_HOLD_S - 0.5
    console._last_data = clock[0]
    assert on_deck() is True                   # ...a lifted foot is ridden out
    clock[0] += 1.0
    console._last_data = clock[0]
    assert on_deck() is False
    console._last_data = clock[0] - 10         # no load-cell data: cannot tell
    assert on_deck() is True


# ---- the session ----------------------------------------------------------------

def test_the_live_view_carries_the_operation_numbers(tmp_path: Path) -> None:
    manager = start(tmp_path, planned_duration_s=600.0)
    session = manager.active
    assert session is not None
    for _ in range(60):
        session.tick(1.0, 2.0, 0.0, 70.0, 0.4, False, 83)
    op = session.live()["operation"]
    assert op["remaining_s"] == pytest.approx(540)
    assert op["pace_min_per_km"] == pytest.approx(30.0)
    assert op["belt_distance_m"] == pytest.approx(33.3, abs=0.2)
    assert op["laps"] == pytest.approx(0.08, abs=0.01)
    assert op["kcal"] == pytest.approx(1.9, abs=0.1)
    assert op["heart_rate_bpm"] == 83


def test_ratings_are_kept_with_the_baseline_and_summarised(tmp_path: Path) -> None:
    manager = start(tmp_path, baseline_pain=2)
    session = manager.active
    assert session is not None
    session.add_rating("pain", 4, 2.0, 40.0)
    session.add_rating("effort", 5, 2.0, 40.0)
    session.add_rating("pain", 3, 2.0, 40.0)
    op = session.live()["operation"]
    assert op["pain_baseline"] == 2 and op["pain"]["value"] == 3 and op["effort"]["value"] == 5
    with pytest.raises(ValueError):
        session.add_rating("pain", 11, None, None)
    with pytest.raises(ValueError):
        session.add_rating("mood", 3, None, None)
    result = manager.stop()
    o = result["summary"]["operation"]
    assert (o["pain_start"], o["pain_peak"], o["pain_end"], o["effort_peak"]) == (2, 4, 3, 5)
    assert (tmp_path / result["meta"]["id"] / "ratings.csv").read_text().count("\n") == 5
    saved = json.loads((tmp_path / result["meta"]["id"] / "summary.json").read_text())
    assert saved["operation"]["pain_peak"] == 4


def test_extending_adds_time_and_calls_off_the_end(tmp_path: Path) -> None:
    manager = start(tmp_path, planned_duration_s=60.0)
    session = manager.active
    assert session is not None
    for _ in range(70):
        session.tick(1.0, 2.0, 0.0, 70.0, 0.0, False)
    assert session.remaining_s() == 0
    session.time_up = True
    session.extend(5)
    assert not session.time_up
    assert session.remaining_s() == pytest.approx(300)


# ---- the end of the countdown -------------------------------------------------------

class FakeBelt:
    def __init__(self) -> None:
        self.running = True
        self.can_control = True
        self.target_speed_kph: float | None = 3.0
        self.reported_speed_kph: float | None = 3.0
        self.start_speed_kph = 1.0
        self.calls: list[tuple[str, float | None]] = []

    async def set_speed(self, kph: float) -> None:
        self.calls.append(("speed", round(kph, 2)))
        self.target_speed_kph = kph

    async def stop_belt(self) -> None:
        self.calls.append(("stop", None))
        self.running = False


def fake_console(manager: SessionManager, belt: FakeBelt) -> SimpleNamespace:
    console = SimpleNamespace(sessions=manager, treadmill=belt, _closing_session=False,
                              _ramp_task=None)
    console._ramp_down = lambda session: Console._ramp_down(console, session)
    return console


@pytest.mark.asyncio
async def test_at_zero_the_belt_is_slowed_in_steps_then_stopped(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(service_module, "RAMP_STEP_S", 0.0)
    manager = start(tmp_path, planned_duration_s=10.0)
    session = manager.active
    assert session is not None
    belt = FakeBelt()
    console = fake_console(manager, belt)
    session.tick(5.0, 3.0, 0.0, 70.0, 0.0, False)
    await Console._countdown(console, session)           # 5 s left
    assert session.ending_soon and not session.time_up
    session.tick(6.0, 3.0, 0.0, 70.0, 0.0, False)
    await Console._countdown(console, session)
    assert session.time_up
    await console._ramp_task
    speeds = [v for k, v in belt.calls if k == "speed"]
    assert speeds == sorted(speeds, reverse=True) and speeds[-1] == 1.0 and len(speeds) == 5
    assert belt.calls[-1] == ("stop", None)


@pytest.mark.asyncio
async def test_adding_time_during_the_slow_down_calls_it_off(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(service_module, "RAMP_STEP_S", 0.01)
    manager = start(tmp_path, planned_duration_s=1.0)
    session = manager.active
    assert session is not None
    belt = FakeBelt()
    console = fake_console(manager, belt)
    session.tick(2.0, 3.0, 0.0, 70.0, 0.0, False)
    await Console._countdown(console, session)
    await asyncio.sleep(0.015)                            # one step down
    session.extend(5)
    await console._ramp_task
    assert ("stop", None) not in belt.calls
    assert belt.running


def test_the_plan_ratings_and_extend_go_through_the_api(tmp_path: Path) -> None:
    from fastapi.testclient import TestClient

    from treadmill.api.app import create_app
    from treadmill.device.simulator import SimulatedBoard
    from treadmill.logs import setup_logging
    from treadmill.service import ConsoleConfig

    setup_logging(tmp_path / "logs", console=False)
    console = Console(SimulatedBoard(rate_hz=RATE), ConsoleConfig(data_dir=tmp_path, nominal_rate_hz=RATE))
    console.profile = PROFILE
    with TestClient(create_app(console)) as c:
        r = c.post("/api/sessions", json={"patient_name": "Asha", "without_treadmill": True,
                                          "body_weight_kg": 70, "planned_duration_s": 600,
                                          "start_speed_kph": 1.5, "baseline_pain": 2})
        assert r.status_code == 200, r.text
        op = r.json()["operation"]
        assert op["planned_s"] == 600 and op["pain_baseline"] == 2
        r = c.post("/api/sessions/current/rating", json={"kind": "effort", "value": 4})
        assert r.status_code == 200 and r.json()["value"] == 4
        assert c.post("/api/sessions/current/rating", json={"kind": "effort", "value": 12}).status_code == 422
        assert c.post("/api/sessions/current/rating", json={"kind": "mood", "value": 3}).status_code == 400
        r = c.post("/api/sessions/current/extend", json={"minutes": 5})
        assert r.json()["operation"]["planned_s"] == pytest.approx(900)
        c.post("/api/sessions/current/stop", json={})
        assert c.post("/api/sessions/current/rating", json={"kind": "pain", "value": 1}).status_code == 409
