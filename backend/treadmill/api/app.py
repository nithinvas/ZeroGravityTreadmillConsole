"""HTTP and WebSocket API, plus the built UI.

Listens on 127.0.0.1 by default: the only client is the kiosk on the same machine.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import AsyncIterator, Awaitable
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Query, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from treadmill import __version__
from treadmill.advisor import analyse
from treadmill.belt.controller import TreadmillError
from treadmill.belt.ftms import SESSION_START_SPEED_KPH
from treadmill.calibration import solver
from treadmill.calibration.profile import CalibrationProfile, Method
from treadmill.bws.controller import BwsError, BwsState
from treadmill.bws.link import BwsUnavailable
from treadmill.height.controller import HeightError
from treadmill.logs import COMPONENTS, LIVE_BUFFER, get_logger, log_event, set_component_level
from treadmill.people.store import ROLES, PeopleError
from treadmill.service import Console
from treadmill.sessions.manager import ACTIVITIES, SessionDetails

log = get_logger("api")

LIVE_INTERVAL_S = 0.2
LEVELS = {"debug": 10, "info": 20, "warning": 30, "error": 40}


class RecordingStart(BaseModel):
    label: str = Field(default="", max_length=80)


class LoggingChange(BaseModel):
    component: str
    level: str


class ManualCalibration(BaseModel):
    zeros: list[float] = Field(min_length=4, max_length=4)
    counts_per_kg: list[float] = Field(min_length=4, max_length=4)
    method: str = Method.MANUAL
    known_weight_kg: float | None = None
    note: str = Field(default="", max_length=200)


class SolveRequest(BaseModel):
    known_weight_kg: float = Field(gt=0)
    zeros: list[float] = Field(min_length=4, max_length=4)
    #: One row of four loaded means per capture position: one row, or four for the corners.
    loaded: list[list[float]] = Field(min_length=1, max_length=4)


class SimulatorLoad(BaseModel):
    mode: str
    kg: float = Field(default=0.0, ge=0, le=300)
    x: float = Field(default=0.5, ge=0, le=1)
    y: float = Field(default=0.5, ge=0, le=1)


ALLOWED_METHODS = {Method.MANUAL, Method.DEFAULTS, Method.ONE_CAPTURE, Method.FOUR_POSITION,
                   Method.FOUR_POSITION_SHARED}


class SessionStart(BaseModel):
    patient_name: str = Field(default="", max_length=120)
    patient_id: str = Field(default="", max_length=60)
    issue: str = Field(default="", max_length=500)
    tester: str = Field(default="", max_length=120)
    #: Ignored when the treadmill is connected: the belt always opens at its minimum.
    speed_kph: float = Field(default=SESSION_START_SPEED_KPH, ge=0, le=25)
    activity: str = "walk"
    body_weight_kg: float | None = Field(default=None, gt=0, le=300)
    bws_percent: float | None = Field(default=None, ge=0, le=100)
    #: The surgeon's weight-bearing limit for the operated leg, in kg.
    weight_bearing_limit_kg: float | None = Field(default=None, gt=0, le=300)
    notes: str = Field(default="", max_length=2000)
    #: Starting without belt control is allowed, but only when asked for explicitly,
    #: so nobody discovers mid-session that the + and − buttons do nothing.
    without_treadmill: bool = False


class ConditionChange(BaseModel):
    speed_kph: float = Field(ge=0, le=25)
    activity: str = "walk"
    bws_percent: float | None = Field(default=None, ge=0, le=100)
    note: str = Field(default="", max_length=200)


class SpeedRequest(BaseModel):
    """Either an absolute target, or a number of increments to move by."""

    kph: float | None = Field(default=None, ge=0, le=25)
    steps: int | None = Field(default=None, ge=-100, le=100)


class InclineRequest(BaseModel):
    percent: float | None = Field(default=None, ge=-30, le=30)
    steps: int | None = Field(default=None, ge=-100, le=100)


class OffloadRequest(BaseModel):
    """How much of the patient's weight to take off, as a percentage."""

    percent: float = Field(ge=0, le=100)


class PumpPowerRequest(BaseModel):
    """Technician bring-up only: a triac percentage, straight through.

    Not a power and not an offload -- the firmware turns this into a phase delay
    (`9000 - 70*pct` microseconds), so it is non-linear in both. It exists to
    characterise a rig, not to run a session.
    """

    percent: int = Field(ge=0, le=100)


class CalibrateRequest(BaseModel):
    #: Where to stop and record on the way up. Three is the design; more is
    #: slower but tighter, and tomorrow's rig run is what decides.
    points: list[float] | None = Field(default=None, min_length=3, max_length=11)
    #: Take a fresh tare first. The session wizard does; the service console,
    #: which has its own Tare button, need not.
    retare: bool = False
    #: With retare: "Calibrate again" for the same patient may reuse a recent
    #: tare and weight instead of waiting for the chamber to empty.
    reuse: bool = False


class HeightRequest(BaseModel):
    """Either an absolute height in millimetres, or a number of 10 mm steps."""

    mm: float | None = Field(default=None, ge=0, le=1000)
    steps: int | None = Field(default=None, ge=-100, le=100)


class PatientIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    id: str | None = Field(default=None, max_length=32)
    age: int | None = Field(default=None, ge=0, le=130)
    height_cm: float | None = Field(default=None, gt=0, le=300)
    weight_kg: float | None = Field(default=None, gt=0, le=400)
    diagnosis: str = Field(default="", max_length=200)
    therapist_id: str = Field(default="", max_length=64)
    notes: str = Field(default="", max_length=2000)


class PatientEdit(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    age: int | None = Field(default=None, ge=0, le=130)
    height_cm: float | None = Field(default=None, gt=0, le=300)
    weight_kg: float | None = Field(default=None, gt=0, le=400)
    diagnosis: str | None = Field(default=None, max_length=200)
    therapist_id: str | None = Field(default=None, max_length=64)
    notes: str | None = Field(default=None, max_length=2000)


class StaffIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    pin: str = Field(min_length=4, max_length=8)
    role: str = "therapist"


class PinChange(BaseModel):
    pin: str = Field(min_length=4, max_length=8)


class RoleChange(BaseModel):
    role: str


class SignIn(BaseModel):
    staff_id: str
    pin: str = Field(min_length=1, max_length=16)


class SessionStop(BaseModel):
    notes: str = Field(default="", max_length=2000)


class ClientLog(BaseModel):
    level: str = "error"
    event: str = "ui.error"
    message: str = Field(max_length=2000)


def create_app(console: Console, ui_dir: Path | None = None) -> FastAPI:
    @contextlib.asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        await console.start()
        try:
            yield
        finally:
            await console.stop()

    app = FastAPI(title="TreadMill console", version=__version__, lifespan=lifespan)

    @app.get("/api/status")
    async def status() -> dict[str, Any]:
        return console.snapshot()

    @app.get("/api/recordings")
    async def recordings() -> list[dict[str, Any]]:
        return console.recorder.list()

    @app.post("/api/recordings/start")
    async def start_recording(body: RecordingStart) -> dict[str, Any]:
        try:
            return console.start_recording(body.label)
        except RuntimeError as error:
            raise HTTPException(status_code=409, detail=str(error)) from error

    @app.post("/api/recordings/stop")
    async def stop_recording() -> dict[str, Any]:
        try:
            return console.stop_recording()
        except RuntimeError as error:
            raise HTTPException(status_code=409, detail=str(error)) from error

    @app.get("/api/calibration")
    async def calibration() -> dict[str, Any]:
        return console.calibration_status() | {"history": console.calibration_store.history(10)}

    @app.post("/api/calibration/use-defaults")
    async def use_defaults() -> dict[str, Any]:
        try:
            console.use_defaults()
        except LookupError as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        return console.calibration_status()

    @app.post("/api/calibration/defaults")
    async def set_defaults(body: ManualCalibration) -> dict[str, Any]:
        """Writes the default coefficients file. Does not change what is in use."""
        profile = _profile_from(body, Method.DEFAULTS, console.firmware_bcd())
        console.save_defaults(profile, body.note)
        return console.calibration_status()

    @app.post("/api/calibration/capture")
    async def capture() -> dict[str, Any]:
        result = console.capture()
        if result is None:
            raise HTTPException(status_code=409,
                                detail="Not enough readings yet: hold still for at least one second.")
        return result.as_dict()

    @app.post("/api/calibration/solve")
    def solve(body: SolveRequest) -> dict[str, Any]:
        if any(len(row) != 4 for row in body.loaded):
            raise HTTPException(status_code=400, detail="Each capture needs four cell values.")
        if len(body.loaded) not in (1, 4):
            raise HTTPException(status_code=400, detail="Send one capture, or one per corner.")
        deltas = [[v - z for v, z in zip(row, body.zeros, strict=True)] for row in body.loaded]
        result = solver.solve(deltas, body.known_weight_kg)
        if result is None:
            raise HTTPException(
                status_code=422,
                detail="These captures do not determine a calibration: the deck barely moved. "
                       "Check the weight is on the deck, and at a different corner each time.",
            )
        if len(body.loaded) == 1:
            method = Method.ONE_CAPTURE
        else:
            method = Method.FOUR_POSITION if result.kind == "per_cell" else Method.FOUR_POSITION_SHARED
        return {"counts_per_kg": [round(c, 2) for c in result.counts_per_kg], "kind": result.kind,
                "method": method}

    @app.post("/api/calibration")
    async def save_calibration(body: ManualCalibration) -> dict[str, Any]:
        """Selects these coefficients for every calculation."""
        if body.method not in ALLOWED_METHODS or body.method == Method.DEFAULTS:
            # "defaults" is only ever the defaults file: use /use-defaults for that.
            raise HTTPException(status_code=400, detail=f"Unknown method {body.method!r}.")
        console.save_profile(_profile_from(body, body.method, console.firmware_bcd()))
        return console.calibration_status()

    @app.delete("/api/calibration")
    async def clear_calibration() -> dict[str, Any]:
        console.clear_profile()
        return console.calibration_status()

    @app.post("/api/simulator/load")
    async def simulator_load(body: SimulatorLoad) -> dict[str, Any]:
        set_load = getattr(console.source, "set_load", None)
        if set_load is None:
            raise HTTPException(status_code=409, detail="Only available with the simulator source.")
        try:
            set_load(body.mode, body.kg, body.x, body.y)
        except ValueError as error:
            raise HTTPException(status_code=400, detail=str(error)) from error
        return body.model_dump()

    # ---- treadmill -------------------------------------------------------

    @app.get("/api/treadmill")
    async def treadmill() -> dict[str, Any]:
        return console.treadmill.snapshot() | {"log": console.treadmill.recent_log()}

    @app.post("/api/treadmill/connect")
    async def treadmill_connect() -> dict[str, Any]:
        try:
            return await console.treadmill.connect()
        except TreadmillError as error:
            raise HTTPException(status_code=409, detail=str(error)) from error

    @app.post("/api/treadmill/disconnect")
    async def treadmill_disconnect() -> dict[str, Any]:
        return await console.treadmill.disconnect()

    @app.post("/api/treadmill/start")
    async def treadmill_start() -> dict[str, Any]:
        return await _belt(console.treadmill.start_belt())

    @app.post("/api/treadmill/stop")
    async def treadmill_stop() -> dict[str, Any]:
        return await _belt(console.treadmill.stop_belt())

    @app.post("/api/treadmill/speed")
    async def treadmill_speed(body: SpeedRequest) -> dict[str, Any]:
        if body.steps is not None:
            return await _belt(console.treadmill.adjust_speed(body.steps))
        if body.kph is None:
            raise HTTPException(status_code=400, detail="Send either a speed or a number of steps.")
        return await _belt(console.treadmill.set_speed(body.kph))

    @app.post("/api/treadmill/incline")
    async def treadmill_incline(body: InclineRequest) -> dict[str, Any]:
        if body.steps is not None:
            return await _belt(console.treadmill.adjust_incline(body.steps))
        if body.percent is None:
            raise HTTPException(status_code=400, detail="Send either an incline or a number of steps.")
        return await _belt(console.treadmill.set_incline(body.percent))

    # ---- patients and staff ------------------------------------------------

    def _with_activity(found: list[Any]) -> list[dict[str, Any]]:
        """Patients, each carrying how often they have been here and when last.

        `Patient` has carried `session_count` and `last_session_at` since it was
        written -- "filled in on the way out for the patient list; never stored"
        -- and nothing ever filled them. The sessions live in a different store,
        so this is where the two meet.
        """
        rows = [p.as_dict() for p in found]
        activity = console.sessions.index.activity_by_patient([r["id"] for r in rows])
        return [r | activity.get(r["id"], {}) for r in rows]

    @app.get("/api/patients")
    def patients(q: str = "", limit: int = Query(50, ge=1, le=200)) -> list[dict[str, Any]]:
        return _with_activity(console.people.search_patients(q, limit))

    @app.get("/api/patients/recent")
    def recent_patients(limit: int = Query(8, ge=1, le=50)) -> list[dict[str, Any]]:
        return _with_activity(console.people.recent_patients(limit))

    @app.get("/api/patients/{patient_id}/advisor")
    def patient_advisor(patient_id: str) -> dict[str, Any]:
        """Progress across this patient's sessions, and suggestions with their basis."""
        found = console.people.patient(patient_id)
        if found is None:
            raise HTTPException(status_code=404, detail="No such patient.")
        return analyse(found.as_dict(), console.sessions.records_for_patient(patient_id))

    @app.post("/api/patients")
    def add_patient(body: PatientIn) -> dict[str, Any]:
        try:
            return console.people.add_patient(**body.model_dump()).as_dict()
        except PeopleError as error:
            raise HTTPException(status_code=400, detail=str(error)) from error

    @app.get("/api/patients/{patient_id}")
    def patient(patient_id: str) -> dict[str, Any]:
        found = console.people.patient(patient_id)
        if found is None:
            raise HTTPException(status_code=404, detail="No such patient.")
        # Their history comes from the session index, which already searches by id.
        history = console.sessions.index.search(patient_id, None, None, 50, 0)
        return found.as_dict() | {"sessions": history}

    @app.patch("/api/patients/{patient_id}")
    def edit_patient(patient_id: str, body: PatientEdit) -> dict[str, Any]:
        try:
            return console.people.update_patient(patient_id, **body.model_dump()).as_dict()
        except PeopleError as error:
            raise HTTPException(status_code=404, detail=str(error)) from error

    @app.get("/api/staff")
    def staff() -> list[dict[str, Any]]:
        """Names for the lock screen. PINs never leave the store."""
        return [s.as_dict() for s in console.people.staff()]

    @app.post("/api/staff")
    def add_staff(body: StaffIn) -> dict[str, Any]:
        if body.role not in ROLES:
            raise HTTPException(status_code=400, detail=f"Role must be one of {', '.join(ROLES)}.")
        try:
            return console.people.add_staff(body.name, body.pin, body.role).as_dict()
        except PeopleError as error:
            raise HTTPException(status_code=400, detail=str(error)) from error

    @app.delete("/api/staff/{staff_id}")
    def remove_staff(staff_id: str) -> dict[str, str]:
        try:
            console.people.remove_staff(staff_id)
        except PeopleError as error:
            # 409, not 404: "the last technician" is a refusal, not a missing thing.
            raise HTTPException(status_code=409, detail=str(error)) from error
        log_event(log, logging.WARNING, "api.staff_removed", "A staff member was removed",
                  staff_id=staff_id)
        return {"removed": staff_id}

    @app.post("/api/staff/{staff_id}/pin")
    def reset_pin(staff_id: str, body: PinChange) -> dict[str, str]:
        try:
            console.people.set_pin(staff_id, body.pin)
        except PeopleError as error:
            raise HTTPException(status_code=400, detail=str(error)) from error
        log_event(log, logging.INFO, "api.pin_changed", "A PIN was changed", staff_id=staff_id)
        return {"changed": staff_id}

    @app.post("/api/staff/{staff_id}/role")
    def set_role(staff_id: str, body: RoleChange) -> dict[str, Any]:
        try:
            who = console.people.set_role(staff_id, body.role)
        except PeopleError as error:
            # 409 for the same reason as removal: refusing to strand the clinic.
            raise HTTPException(status_code=409, detail=str(error)) from error
        log_event(log, logging.WARNING, "api.role_changed", "A staff role was changed",
                  staff_id=staff_id, role=who.role)
        return who.as_dict()

    @app.post("/api/sign-in")
    def sign_in(body: SignIn) -> dict[str, Any]:
        try:
            who = console.people.check_pin(body.staff_id, body.pin)
        except PeopleError as error:
            # 401, not 400: the UI tells these apart, and a wrong PIN is not a
            # malformed request.
            raise HTTPException(status_code=401, detail=str(error)) from error
        log_event(log, logging.INFO, "api.sign_in", f"{who.name} signed in",
                  staff=who.name, role=who.role)
        return who.as_dict()

    @app.get("/api/stats/today")
    def stats_today() -> dict[str, Any]:
        """The four tiles on the home screen."""
        import datetime as dt

        today = dt.date.today().isoformat()
        rows = console.sessions.index.search("", today, today, 500, 0)
        durations = [r["duration_s"] for r in rows if r.get("duration_s")]
        patients, staff = console.people.count()
        return {
            "sessions_today": len(rows),
            "avg_duration_s": round(sum(durations) / len(durations), 1) if durations else 0.0,
            "patients": patients,
            "staff": staff,
            "uptime_s": round(console.health.rate.elapsed_s, 0),
        }

    # ---- body-weight support ---------------------------------------------
    #
    # Everything that can move the pump is a POST, so nothing actuates on a
    # page load or a refresh.

    @app.get("/api/bws")
    async def bws() -> dict[str, Any]:
        return console.bws.snapshot()

    @app.post("/api/bws/tare")
    async def bws_tare() -> dict[str, Any]:
        return await _bws(console.bws.tare())

    @app.post("/api/bws/calibrate")
    async def bws_calibrate(body: CalibrateRequest | None = None) -> dict[str, Any]:
        points = tuple(sorted(body.points)) if body and body.points else None
        return await _bws(console.bws.start_calibration(
            points, retare=bool(body and body.retare), reuse=bool(body and body.reuse)))

    @app.post("/api/bws/calibrate/abort")
    async def bws_calibrate_abort() -> dict[str, Any]:
        return await _bws(console.bws.abort_calibration())

    @app.post("/api/bws/offload")
    async def bws_offload(body: OffloadRequest) -> dict[str, Any]:
        return await _bws(console.bws.set_offload(body.percent))

    @app.post("/api/bws/vent")
    async def bws_vent() -> dict[str, Any]:
        """Pump off, now. Never refuses -- it is the way out of everything."""
        return await _bws(console.bws.vent())

    @app.post("/api/bws/rearm")
    async def bws_rearm() -> dict[str, Any]:
        return await _bws(console.bws.rearm())

    @app.post("/api/bws/power")
    async def bws_power(body: PumpPowerRequest) -> dict[str, Any]:
        return await _bws(console.bws.manual_power(body.percent))

    @app.get("/api/bws/trace")
    async def bws_trace() -> dict[str, Any]:
        """The pressure, power and deck weight this session, for review.

        Exists so a live run can be looked at afterwards and the procedure
        tightened -- which is the whole point of the first rig session.
        """
        return {
            "columns": ["t_s", "gauge_psi", "power_percent", "deck_kg"],
            "rows": [[round(t, 2), round(p, 4), w, None if k is None else round(k, 1)]
                     for t, p, w, k in console.bws.trace],
        }

    # ---- belt height -----------------------------------------------------

    @app.get("/api/height")
    async def height() -> dict[str, Any]:
        return console.height.snapshot()

    @app.post("/api/height/home")
    async def height_home() -> dict[str, Any]:
        return await _height(console.height.home())

    @app.post("/api/height/move")
    async def height_move(body: HeightRequest) -> dict[str, Any]:
        if body.steps is not None:
            return await _height(console.height.nudge(body.steps))
        if body.mm is None:
            raise HTTPException(status_code=400, detail="Send either a height or a number of steps.")
        return await _height(console.height.move_to(body.mm))

    @app.post("/api/height/stop")
    async def height_stop() -> dict[str, Any]:
        return await _height(console.height.stop())

    # ---- sessions --------------------------------------------------------

    @app.post("/api/sessions")
    async def start_session(body: SessionStart) -> dict[str, Any]:
        controlled = console.treadmill.can_control
        if not controlled and not body.without_treadmill:
            raise HTTPException(
                status_code=409,
                detail=console.treadmill.detail
                + ". Connect it on the treadmill panel, or start the session without belt control "
                  "and drive the treadmill from its own console.",
            )
        fields = body.model_dump(exclude={"without_treadmill"})
        # Whether the balloon was actually driven is the console's own knowledge,
        # not the screen's, so it is recorded here rather than sent up -- and it
        # means the pump is holding an offload now, not merely that one is fitted.
        holding = console.bws.state is BwsState.HOLDING and console.bws.target_offload is not None
        fields["bws_applied_by_machine"] = holding
        if holding:
            fields["bws_percent"] = console.bws.target_offload
        if controlled:
            # The belt is about to be started at its minimum, so that is the speed
            # the gait maths must use. Anything typed into the form would be a
            # second, divergent source of truth for the same number.
            fields["speed_kph"] = max(SESSION_START_SPEED_KPH,
                                      console.treadmill.limits.min_speed_kph)
            fields["incline_percent"] = console.treadmill.target_incline_percent
        try:
            details = SessionDetails(**fields)
        except ValueError as error:
            raise HTTPException(status_code=400, detail=str(error)) from error
        try:
            session = await console.start_session(details)
        except (RuntimeError, LookupError) as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        return session.live()

    @app.get("/api/sessions/current")
    async def current_session() -> dict[str, Any] | None:
        return console.sessions.active.live() if console.sessions.active else None

    @app.post("/api/sessions/current/condition")
    async def change_condition(body: ConditionChange) -> dict[str, Any]:
        try:
            return console.sessions.new_condition(body.speed_kph, body.activity, body.bws_percent, body.note)
        except RuntimeError as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        except ValueError as error:
            raise HTTPException(status_code=400, detail=str(error)) from error

    @app.post("/api/sessions/current/stop")
    async def stop_session(body: SessionStop) -> dict[str, Any]:
        try:
            return await console.stop_session(body.notes)
        except RuntimeError as error:
            raise HTTPException(status_code=409, detail=str(error)) from error

    @app.get("/api/sessions")
    def search_sessions(
        q: str = "",
        date_from: str | None = Query(default=None, alias="from", pattern=r"^\d{4}-\d{2}-\d{2}$"),
        date_to: str | None = Query(default=None, alias="to", pattern=r"^\d{4}-\d{2}-\d{2}$"),
        limit: int = Query(50, ge=1, le=500),
        offset: int = Query(0, ge=0),
    ) -> list[dict[str, Any]]:
        return console.sessions.index.search(q, date_from, date_to, limit, offset)

    @app.get("/api/sessions/options")
    def session_options() -> dict[str, Any]:
        return {"activities": list(ACTIVITIES)}

    @app.get("/api/sessions/{session_id}")
    def session_report(session_id: str) -> dict[str, Any]:
        report = console.sessions.report(session_id)
        if report is None:
            raise HTTPException(status_code=404, detail="No such session.")
        return report

    @app.get("/api/sessions/{session_id}/files/{name}")
    def session_file(session_id: str, name: str) -> Response:
        path = console.sessions.file_path(session_id, name)
        if path is None:
            raise HTTPException(status_code=404, detail="No such file.")
        media = "text/csv" if name.endswith(".csv") else "application/json"
        return FileResponse(path, media_type=media, filename=f"{session_id}-{name}")

    @app.websocket("/ws/chart")
    async def live_chart(ws: WebSocket) -> None:
        await ws.accept()
        last = 0
        try:
            while True:
                points = console.chart.since(last)
                if points:
                    last = int(points[-1][0])
                await ws.send_json({"units": console.chart.units, "points": points})
                await asyncio.sleep(LIVE_INTERVAL_S)
        except (WebSocketDisconnect, RuntimeError):
            return

    @app.get("/api/logs")
    def logs(
        limit: int = Query(500, ge=1, le=5000),
        level: str = "debug",
        component: str | None = None,
    ) -> list[dict[str, Any]]:
        return _filter(LIVE_BUFFER.recent(5000), level, component)[-limit:]

    @app.post("/api/logging")
    def change_logging(body: LoggingChange) -> dict[str, str]:
        try:
            set_component_level(body.component, body.level)
        except ValueError as error:
            raise HTTPException(status_code=400, detail=str(error)) from error
        log_event(log, logging.INFO, "api.log_level_changed",
                  f"Log level for {body.component} set to {body.level}",
                  component_changed=body.component, level=body.level)
        return {"component": body.component, "level": body.level}

    @app.get("/api/logging")
    def logging_levels() -> dict[str, str]:
        return {c: logging.getLevelName(get_logger(c).getEffectiveLevel()).lower() for c in COMPONENTS}

    @app.post("/api/client-log")
    def client_log(body: ClientLog) -> JSONResponse:
        level = LEVELS.get(body.level.lower(), logging.ERROR)
        log_event(get_logger("ui"), level, body.event if body.event.startswith("ui.") else "ui.error",
                  body.message)
        return JSONResponse({"ok": True})

    @app.websocket("/ws/live")
    async def live(ws: WebSocket) -> None:
        await ws.accept()
        try:
            while True:
                await ws.send_json(console.snapshot())
                await asyncio.sleep(LIVE_INTERVAL_S)
        except (WebSocketDisconnect, RuntimeError):
            return

    @app.websocket("/ws/logs")
    async def live_logs(ws: WebSocket) -> None:
        await ws.accept()
        queue = LIVE_BUFFER.subscribe()
        try:
            for entry in LIVE_BUFFER.recent(200):
                await ws.send_json(entry)
            while True:
                await ws.send_json(await queue.get())
        except (WebSocketDisconnect, RuntimeError):
            return
        finally:
            LIVE_BUFFER.unsubscribe(queue)

    if ui_dir is not None and (ui_dir / "index.html").exists():
        app.mount("/assets", StaticFiles(directory=ui_dir / "assets"), name="assets")

        @app.get("/{path:path}", include_in_schema=False)
        def ui(path: str) -> FileResponse:
            candidate = (ui_dir / path).resolve()
            if path and candidate.is_file() and ui_dir.resolve() in candidate.parents:
                return FileResponse(candidate)
            return FileResponse(ui_dir / "index.html")

    return app


async def _belt(command: Awaitable[dict[str, Any]]) -> dict[str, Any]:
    """Runs one treadmill command, turning a refusal into a message the operator can act on."""
    try:
        return await command
    except TreadmillError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    except (ConnectionError, OSError) as error:
        raise HTTPException(status_code=502, detail=f"The treadmill link failed: {error}") from error


async def _bws(command: Awaitable[dict[str, Any]]) -> dict[str, Any]:
    """One pump command, with a refusal the operator can act on."""
    try:
        return await command
    except BwsError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    except BwsUnavailable as error:
        raise HTTPException(status_code=502, detail=str(error)) from error
    except (ConnectionError, OSError) as error:
        raise HTTPException(status_code=502,
                            detail=f"The pump link failed: {error}") from error


async def _height(command: Awaitable[dict[str, Any]]) -> dict[str, Any]:
    """One height command, with a refusal the operator can act on."""
    try:
        return await command
    except HeightError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    except (ConnectionError, OSError) as error:
        raise HTTPException(status_code=502, detail=f"The height link failed: {error}") from error


def _profile_from(body: ManualCalibration, method: str, firmware_bcd: str | None) -> CalibrationProfile:
    try:
        return CalibrationProfile(
            zeros=(body.zeros[0], body.zeros[1], body.zeros[2], body.zeros[3]),
            counts_per_kg=(body.counts_per_kg[0], body.counts_per_kg[1],
                           body.counts_per_kg[2], body.counts_per_kg[3]),
            method=method,
            firmware_bcd=firmware_bcd,
            known_weight_kg=body.known_weight_kg,
            note=body.note,
        )
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error


def _filter(entries: list[dict[str, Any]], level: str, component: str | None) -> list[dict[str, Any]]:
    minimum = LEVELS.get(level.lower(), 10)
    return [
        e for e in entries
        if LEVELS.get(str(e.get("level")), 10) >= minimum
        and (component is None or e.get("component") == component)
    ]
