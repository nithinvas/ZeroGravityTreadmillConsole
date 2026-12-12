"""What a session needs, and what it merely has.

Most machines in the field are the load cells and a frame: the deck actuator is
not on all of them, and the balloon, pump and pressure sensor are prototype
hardware the console has never driven. A session has to run on one of those, and
every weight it reports is measured at the deck regardless of what is or is not
inflating the balloon. These tests hold that line, in both directions -- the
load cells and a calibration still *are* required.
"""

from __future__ import annotations

import time
from pathlib import Path

from fastapi.testclient import TestClient

from treadmill.api.app import create_app
from treadmill.device.simulator import CELL_COUNTS_PER_KG, ZERO_OFFSETS, SimulatedBoard
from treadmill.height.controller import HeightController
from treadmill.height.link import SimulatedHeightMechanism
from treadmill.logs import setup_logging
from treadmill.service import Console, ConsoleConfig

RATE = 976.5625


def console(tmp_path: Path, height: HeightController | None = None) -> Console:
    setup_logging(None, console=False)
    return Console(
        SimulatedBoard(rate_hz=RATE),
        ConsoleConfig(data_dir=tmp_path, nominal_rate_hz=RATE),
        height=height,
    )


def calibrate(c: TestClient) -> None:
    c.post("/api/calibration", json={"zeros": list(ZERO_OFFSETS),
                                     "counts_per_kg": list(CELL_COUNTS_PER_KG)})
    time.sleep(1.0)


def test_a_bare_machine_reports_what_it_cannot_drive(tmp_path: Path) -> None:
    with TestClient(create_app(console(tmp_path))) as c:
        caps = c.get("/api/status").json()["capabilities"]

    assert caps == {"belt_height": False, "body_weight_support": False, "treadmill": False,
                    "band": False}


def test_an_actuator_that_is_fitted_is_reported(tmp_path: Path) -> None:
    fitted = HeightController(SimulatedHeightMechanism())
    with TestClient(create_app(console(tmp_path, height=fitted))) as c:
        caps = c.get("/api/status").json()["capabilities"]

    assert caps["belt_height"] is True
    # Still false: this is prototype hardware nothing has ever driven.
    assert caps["body_weight_support"] is False


def test_a_session_runs_with_no_actuator_and_no_pump(tmp_path: Path) -> None:
    with TestClient(create_app(console(tmp_path))) as c:
        calibrate(c)
        start = {"patient_name": "Asha Rao", "without_treadmill": True,
                 "bws_percent": 40, "weight_bearing_limit_kg": 35}
        assert c.post("/api/sessions", json=start).status_code == 200

        live = c.get("/api/status").json()["session"]
        assert live is not None
        # The things that matter clinically are all still there.
        assert live["condition"]["bws_percent"] == 40

        result = c.post("/api/sessions/current/stop", json={}).json()

    details = result["meta"]["details"]
    assert details["weight_bearing_limit_kg"] == 35
    assert details["bws_percent"] == 40
    # And the record says the offload was not the machine's doing, so nobody
    # reading this later mistakes a hand-set figure for a measured one.
    assert details["bws_applied_by_machine"] is False


def test_a_session_still_needs_the_load_cells_calibrated(tmp_path: Path) -> None:
    # The one thing that is genuinely required: without coefficients nothing can
    # be weighed, so there is no session worth recording.
    with TestClient(create_app(console(tmp_path))) as c:
        refusal = c.post("/api/sessions", json={"patient_name": "Asha Rao",
                                                "without_treadmill": True})
        assert refusal.status_code == 409


def test_an_offload_the_pump_is_holding_is_recorded_as_the_machines(tmp_path: Path) -> None:
    # The wizard calibrates and sets the offload before Start, so by the time
    # the session opens the pump is already holding it. The record takes the
    # console's own figure, not whatever the screen sent, and says so.
    from treadmill.bws.controller import BwsState

    con = console(tmp_path)
    with TestClient(create_app(con)) as c:
        calibrate(c)
        con.bws.state = BwsState.HOLDING
        con.bws.target_offload = 35.0
        start = {"patient_name": "Asha Rao", "without_treadmill": True, "bws_percent": 20}
        assert c.post("/api/sessions", json=start).status_code == 200
        result = c.post("/api/sessions/current/stop", json={}).json()

    details = result["meta"]["details"]
    assert details["bws_applied_by_machine"] is True
    assert details["bws_percent"] == 35.0
