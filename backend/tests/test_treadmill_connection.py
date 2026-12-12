"""Keeping the treadmill connected, and choosing which one.

The controller could always connect; nothing ever asked it to except a button
in the engineering console. These cover the watchdog that now does it — at
start-up, after a dropped link, with backoff — the rule that an operator's
Disconnect is respected, and that a dropped link mid-walk keeps the belt's last
known state rather than recording a stop that never happened.
"""

from __future__ import annotations

import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from treadmill.api.app import create_app
from treadmill.belt import controller as controller_module
from treadmill.belt.choice import TreadmillChoiceStore
from treadmill.belt.controller import ConnectionState, TreadmillController, TreadmillError
from treadmill.belt.link import SimulatedTreadmill
from treadmill.device.simulator import CELL_COUNTS_PER_KG, ZERO_OFFSETS, SimulatedBoard
from treadmill.logs import setup_logging
from treadmill.service import Console, ConsoleConfig


def machine_and_controller() -> tuple[SimulatedTreadmill, TreadmillController]:
    machine = SimulatedTreadmill(broadcast_s=0)
    return machine, TreadmillController(machine)


def due_now(controller: TreadmillController) -> None:
    """Skips the backoff wait, so a test does not sleep through it."""
    controller._next_attempt_at = 0.0


async def test_the_watchdog_connects_by_itself() -> None:
    machine, controller = machine_and_controller()
    await controller.watch_once()
    assert controller.can_control
    assert machine.connect_attempts == 1
    await controller.watch_once()          # already connected: leaves it alone
    assert machine.connect_attempts == 1


async def test_a_missing_treadmill_is_retried_with_growing_gaps() -> None:
    machine, controller = machine_and_controller()
    machine.powered = False
    await controller.watch_once()
    assert controller.state is ConnectionState.FAILED
    first = controller.retry_in_s
    assert first is not None and first >= 1
    await controller.watch_once()          # still waiting: no second attempt yet
    assert machine.connect_attempts == 1
    due_now(controller)
    await controller.watch_once()
    assert machine.connect_attempts == 2
    assert controller.retry_in_s is not None and controller.retry_in_s > first

    machine.powered = True                 # someone switched it on
    due_now(controller)
    await controller.watch_once()
    assert controller.can_control
    assert controller.retry_in_s is None


async def test_an_operators_disconnect_is_respected_until_connect() -> None:
    machine, controller = machine_and_controller()
    await controller.watch_once()
    await controller.disconnect()
    due_now(controller)
    await controller.watch_once()
    assert not controller.ready
    assert controller.snapshot()["auto_connect"] is False
    await controller.connect()
    assert controller.can_control and controller.auto_connect


async def test_a_dropped_link_is_noticed_and_the_belt_state_is_kept() -> None:
    machine, controller = machine_and_controller()
    await controller.watch_once()
    await controller.start_belt()
    await controller.set_speed(3.0)
    events: list[str] = []
    controller.on_event = lambda e: events.append(e.kind)

    machine.lose_connection()
    await controller.watch_once()
    snap = controller.snapshot()
    assert snap["link_lost"] is True
    assert snap["connected"] is False
    assert "STOP" in snap["detail"]
    # The motor runs on without us: no "belt stopped" event, the speed is kept.
    assert "belt" not in events
    assert controller.running and controller.target_speed_kph == pytest.approx(3.0)

    machine.powered = True
    due_now(controller)
    await controller.watch_once()
    assert controller.can_control
    assert controller.link_lost is False
    assert controller.target_speed_kph == pytest.approx(3.0)
    assert "belt" not in events


async def test_scan_lists_the_machines_and_marks_the_connected_one() -> None:
    machine, controller = machine_and_controller()
    await controller.watch_once()
    found = await controller.scan()
    assert found == [{"name": "Simulated treadmill", "address": machine.ADDRESS, "rssi": -48,
                      "chosen": False, "connected": True}]


async def test_choosing_another_machine_switches_to_it() -> None:
    machine, controller = machine_and_controller()
    await controller.watch_once()
    await controller.choose("AA:BB:CC:DD:EE:FF")
    assert not controller.ready            # dropped the wrong one
    due_now(controller)
    await controller.watch_once()
    assert not controller.ready            # and the chosen one is not in range
    assert "AA:BB:CC:DD:EE:FF" in controller.detail

    await controller.choose(machine.ADDRESS)
    await controller.watch_once()
    assert controller.can_control
    assert controller.snapshot()["address"] == machine.ADDRESS


async def test_scanning_twice_at_once_is_refused() -> None:
    machine, controller = machine_and_controller()
    async with controller._scan_lock:
        with pytest.raises(TreadmillError, match="already running"):
            await controller.scan()
        # Nor does the watchdog start a connection on top of a scan.
        await controller.watch_once()
        assert machine.connect_attempts == 0


def test_the_choice_survives_a_restart_and_rejects_rubbish(tmp_path: Path) -> None:
    store = TreadmillChoiceStore(tmp_path / "treadmill.json")
    assert not store.saved
    store.save("AA:BB:CC:DD:EE:FF", "GA200S")
    again = TreadmillChoiceStore(tmp_path / "treadmill.json")
    assert again.choice.address == "AA:BB:CC:DD:EE:FF" and again.choice.name == "GA200S"
    with pytest.raises(ValueError):
        store.save("rm -rf /", "")
    (tmp_path / "treadmill.json").write_text("{not json")
    assert TreadmillChoiceStore(tmp_path / "treadmill.json").choice.address is None


# ---- through the API -------------------------------------------------------


def console_for(tmp_path: Path, machine: SimulatedTreadmill) -> Console:
    setup_logging(None, console=False)
    return Console(SimulatedBoard(rate_hz=500.0, cadence_spm=110.0),
                   ConsoleConfig(data_dir=tmp_path, nominal_rate_hz=500.0),
                   TreadmillController(machine))


def wait_for(predicate, timeout_s: float = 3.0) -> bool:  # type: ignore[no-untyped-def]
    end = time.monotonic() + timeout_s
    while time.monotonic() < end:
        if predicate():
            return True
        time.sleep(0.05)
    return False


def test_the_console_connects_at_start_up(tmp_path: Path) -> None:
    machine = SimulatedTreadmill(broadcast_s=0.2)
    with TestClient(create_app(console_for(tmp_path, machine))) as c:
        assert wait_for(lambda: c.get("/api/treadmill").json()["has_control"])


def test_scan_and_choose_through_the_api_and_the_choice_is_kept(tmp_path: Path) -> None:
    machine = SimulatedTreadmill(broadcast_s=0.2)
    with TestClient(create_app(console_for(tmp_path, machine))) as c:
        found = c.post("/api/treadmill/scan").json()["found"]
        assert [f["address"] for f in found] == [machine.ADDRESS]
        chosen = c.post("/api/treadmill/choose",
                        json={"address": machine.ADDRESS, "name": "Simulated treadmill"}).json()
        assert chosen["address"] == machine.ADDRESS
        assert c.post("/api/treadmill/choose", json={"address": "no spaces allowed"}).status_code == 400
        assert c.get("/api/status").json()["treadmill"]["chosen_name"] == "Simulated treadmill"

    # A new console on the same data folder is pinned to the same machine.
    fresh = SimulatedTreadmill(broadcast_s=0.2)
    console_for(tmp_path, fresh)
    assert fresh.address == machine.ADDRESS


def test_nothing_changes_the_treadmill_mid_session(tmp_path: Path) -> None:
    machine = SimulatedTreadmill(broadcast_s=0.2)
    with TestClient(create_app(console_for(tmp_path, machine))) as c:
        c.post("/api/calibration", json={"zeros": list(ZERO_OFFSETS),
                                         "counts_per_kg": list(CELL_COUNTS_PER_KG)})
        assert wait_for(lambda: c.get("/api/treadmill").json()["has_control"])
        live = c.post("/api/sessions", json={"patient_name": "Asha Rao"}).json()
        assert live["belt_controlled"] is True
        for path, body in (("/api/treadmill/disconnect", None), ("/api/treadmill/scan", None),
                           ("/api/treadmill/choose", {"address": None})):
            response = c.post(path, json=body)
            assert response.status_code == 409, path
            assert "End the session first" in response.json()["detail"]
        assert c.get("/api/treadmill").json()["has_control"] is True
        c.post("/api/sessions/current/stop", json={})


def test_a_session_started_without_the_belt_says_so(tmp_path: Path) -> None:
    machine = SimulatedTreadmill(broadcast_s=0.2)
    machine.powered = False
    with TestClient(create_app(console_for(tmp_path, machine))) as c:
        c.post("/api/calibration", json={"zeros": list(ZERO_OFFSETS),
                                         "counts_per_kg": list(CELL_COUNTS_PER_KG)})
        refused = c.post("/api/sessions", json={"patient_name": "Asha Rao"})
        assert refused.status_code == 409
        live = c.post("/api/sessions", json={"patient_name": "Asha Rao",
                                             "without_treadmill": True}).json()
        assert live["belt_controlled"] is False
        c.post("/api/sessions/current/stop", json={})


def test_retry_delays_reach_a_minute_and_stay_there() -> None:
    assert controller_module.RETRY_DELAYS_S[-1] == 60.0
    assert list(controller_module.RETRY_DELAYS_S) == sorted(controller_module.RETRY_DELAYS_S)


def test_the_simulator_can_switch_the_treadmill_off_and_on(tmp_path: Path) -> None:
    machine = SimulatedTreadmill(broadcast_s=0.2)
    with TestClient(create_app(console_for(tmp_path, machine))) as c:
        assert wait_for(lambda: c.get("/api/treadmill").json()["has_control"])
        assert c.post("/api/simulator/treadmill", json={"powered": False}).json() == {"powered": False}
        assert wait_for(lambda: c.get("/api/treadmill").json()["link_lost"])
        c.post("/api/simulator/treadmill", json={"powered": True})
        assert wait_for(lambda: c.get("/api/treadmill").json()["has_control"], timeout_s=6.0)


async def test_repeated_automatic_failures_are_quiet_in_the_log(caplog: pytest.LogCaptureFixture) -> None:
    machine, controller = machine_and_controller()
    machine.powered = False
    with caplog.at_level("DEBUG", logger="treadmill"):
        for _ in range(4):
            due_now(controller)
            await controller.watch_once()
    levels = [r.levelname for r in caplog.records if getattr(r, "event", "") == "ble.connect_failed"
              or "No treadmill found" in r.getMessage()]
    assert levels.count("WARNING") == 1
