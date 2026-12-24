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
from treadmill.band.controller import BandError
from treadmill.band.link import SimulatedBand
from treadmill.belt.controller import TreadmillError
from treadmill.belt.ftms import SESSION_START_SPEED_KPH
from treadmill.belt.link import SimulatedTreadmill
from treadmill.bws.controller import BwsError, BwsState
from treadmill.bws.link import BwsUnavailable
from treadmill.calibration import solver
from treadmill.calibration.profile import CalibrationProfile, Method
from treadmill.height.controller import HeightError
from treadmill.logs import COMPONENTS, LIVE_BUFFER, get_logger, log_event, set_component_level
from treadmill.people.settings_pin import WrongPin
from treadmill.people.store import PeopleError
from treadmill.service import Console
from treadmill.sessions.manager import SessionDetails

log = get_logger("api")

LIVE_INTERVAL_S = 0.2
#: A game steers on this: 20 updates a second.
GAME_INTERVAL_S = 0.05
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


class SimulatorGait(BaseModel):
    """The simulator's two-footed walker. Any field left out stays as it is."""
    body_weight_kg: float | None = Field(default=None, ge=10, le=250)
    cadence_spm: float | None = Field(default=None, ge=30, le=200)
    belt_kph: float | None = Field(default=None, ge=0, le=20)
    left_load: float | None = Field(default=None, ge=0.2, le=2)
    right_load: float | None = Field(default=None, ge=0.2, le=2)
    left_roll_m: float | None = Field(default=None, ge=0, le=0.4)
    right_roll_m: float | None = Field(default=None, ge=0, le=0.4)
    step_width_m: float | None = Field(default=None, ge=0.02, le=0.4)
    wander_m: float | None = Field(default=None, ge=0, le=0.08)
    double_support: float | None = Field(default=None, ge=-0.4, le=0.5)
    #: The speed the walker would choose, km/h; 0 keeps pace with any belt.
    preferred_kph: float | None = Field(default=None, ge=0, le=8)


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
    #: The session plan from the Verify step.
    planned_duration_s: float | None = Field(default=None, gt=0, le=4 * 3600)
    start_speed_kph: float | None = Field(default=None, ge=0, le=25)
    start_incline_percent: float | None = Field(default=None, ge=-30, le=30)
    baseline_pain: int | None = Field(default=None, ge=0, le=10)
    #: "therapy", an assessment ("cop-test", "pace-test"), or "game".
    kind: str = "therapy"
    #: For a game session.
    game: str | None = Field(default=None, max_length=40)
    game_target_right: float = Field(default=0.5, ge=0.2, le=0.8)
    game_level: int = Field(default=1, ge=1, le=3)
    game_duration_s: float | None = Field(default=None, ge=30, le=1800)


class GameFinish(BaseModel):
    coins: int = Field(default=0, ge=0, le=100_000)
    rocks: int = Field(default=0, ge=0, le=100_000)
    played_s: float | None = Field(default=None, ge=0, le=4 * 3600)
    #: Per-side figures some games keep (Star reach: stars and times per side).
    detail: dict[str, float] | None = Field(default=None, max_length=20)


class GameReach(BaseModel):
    side: str = Field(pattern="^(left|right)$")


class RatingRequest(BaseModel):
    #: "pain" is the Numeric Pain Rating Scale; "effort" the Borg CR10. Both 0-10.
    kind: str
    value: int = Field(ge=0, le=10)


class ExtendRequest(BaseModel):
    minutes: float = Field(gt=0, le=60)


class DeckRequest(BaseModel):
    """Load-cell spacing, centre to centre, in centimetres."""
    length_cm: float = Field(gt=0)
    width_cm: float = Field(gt=0)


class ConditionChange(BaseModel):
    speed_kph: float = Field(ge=0, le=25)
    activity: str = "walk"
    bws_percent: float | None = Field(default=None, ge=0, le=100)
    note: str = Field(default="", max_length=200)


class SimulatorTreadmillPower(BaseModel):
    powered: bool


class SimulatorBand(BaseModel):
    """The simulated wrist band. Any field left out stays as it is."""

    powered: bool | None = None
    worn: bool | None = None
    heart_rate_bpm: int | None = Field(default=None, ge=30, le=220)
    spo2_percent: int | None = Field(default=None, ge=70, le=100)


class BandRegistration(BaseModel):
    """The band to register to this console; no address unregisters it."""

    address: str | None = Field(default=None, max_length=64)
    name: str = Field(default="", max_length=80)


class TreadmillChoiceRequest(BaseModel):
    """The treadmill to pin this console to; no address means the first one found."""

    address: str | None = Field(default=None, max_length=64)
    name: str = Field(default="", max_length=80)


class SpeedRequest(BaseModel):
    """Either an absolute target, or a number of increments to move by."""

    kph: float | None = Field(default=None, ge=0, le=25)
    steps: int | None = Field(default=None, ge=-100, le=100)


class PaceModeRequest(BaseModel):
    """The comfortable speed test: the belt follows the walker, or only suggests."""

    auto: bool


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
    notes: str = Field(default="", max_length=2000)


class PatientEdit(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    age: int | None = Field(default=None, ge=0, le=130)
    height_cm: float | None = Field(default=None, gt=0, le=300)
    weight_kg: float | None = Field(default=None, gt=0, le=400)
    diagnosis: str | None = Field(default=None, max_length=200)
    notes: str | None = Field(default=None, max_length=2000)


class SessionStop(BaseModel):
    notes: str = Field(default="", max_length=2000)


class SettingsPinIn(BaseModel):
    pin: str = Field(min_length=1, max_length=16)


class SettingsPinSet(BaseModel):
    pin: str = Field(min_length=1, max_length=16)
    #: Needed to change a PIN; not for the first one.
    current: str | None = Field(default=None, max_length=16)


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

    @app.get("/api/simulator/gait")
    async def simulator_gait_get() -> dict[str, Any]:
        gait = getattr(console.source, "gait", None)
        if gait is None:
            raise HTTPException(status_code=409, detail="Only available with the simulator source.")
        return {"mode": console.source.mode, **gait.snapshot()}  # type: ignore[attr-defined]

    @app.post("/api/simulator/gait")
    async def simulator_gait(body: SimulatorGait) -> dict[str, Any]:
        """Switches the simulator to the two-footed walker and sets how it walks."""
        gait = getattr(console.source, "gait", None)
        if gait is None:
            raise HTTPException(status_code=409, detail="Only available with the simulator source.")
        console.source.set_load("gait")  # type: ignore[attr-defined]
        return {"mode": "gait", **gait.set(**body.model_dump(exclude_none=True))}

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

    @app.post("/api/simulator/treadmill")
    async def simulator_treadmill(body: SimulatorTreadmillPower) -> dict[str, Any]:
        """Switches the simulated treadmill off (the link drops, the belt runs on) or on."""
        machine = console.treadmill.link
        if not isinstance(machine, SimulatedTreadmill):
            raise HTTPException(status_code=409, detail="Only available with the simulated treadmill.")
        if body.powered:
            machine.powered = True
        else:
            machine.lose_connection()
        return {"powered": machine.powered}

    @app.post("/api/simulator/band")
    async def simulator_band(body: SimulatorBand) -> dict[str, Any]:
        """Puts the simulated band on or off the wrist, switches it off, or sets its readings."""
        band = console.band.link
        if not isinstance(band, SimulatedBand):
            raise HTTPException(status_code=409, detail="Only available with the simulated band.")
        if body.powered is True:
            band.powered = True
        elif body.powered is False:
            band.lose_connection()
        if body.worn is not None:
            band.worn = body.worn
        if body.heart_rate_bpm is not None:
            band.heart_rate_bpm = body.heart_rate_bpm
        if body.spo2_percent is not None:
            band.spo2_percent = body.spo2_percent
        return {"powered": band.powered, "worn": band.worn,
                "heart_rate_bpm": band.heart_rate_bpm, "spo2_percent": band.spo2_percent}

    # ---- wrist band --------------------------------------------------------

    @app.get("/api/band")
    async def band() -> dict[str, Any]:
        return console.band_snapshot() | {"log": console.band.recent_log()}

    @app.post("/api/band/spo2")
    async def band_spo2() -> dict[str, Any]:
        """The onboarding opened: measure SpO2 first, so the session starts with one."""
        return {"requested": console.band.request_spo2()}

    @app.post("/api/band/connect")
    async def band_connect() -> dict[str, Any]:
        try:
            await console.band.connect()
            return console.band_snapshot()
        except BandError as error:
            raise HTTPException(status_code=409, detail=str(error)) from error

    @app.post("/api/band/disconnect")
    async def band_disconnect() -> dict[str, Any]:
        try:
            await console.disconnect_band()
            return console.band_snapshot()
        except RuntimeError as error:
            raise HTTPException(status_code=409, detail=str(error)) from error

    @app.post("/api/band/scan")
    async def band_scan() -> dict[str, Any]:
        """The bands in range. Takes several seconds: the radio has to listen."""
        try:
            return {"found": await console.scan_bands()}
        except RuntimeError as error:
            raise HTTPException(status_code=409, detail=str(error)) from error

    @app.post("/api/band/register")
    async def band_register(body: BandRegistration) -> dict[str, Any]:
        try:
            await console.register_band(body.address, body.name)
            return console.band_snapshot()
        except ValueError as error:
            raise HTTPException(status_code=400, detail=str(error)) from error
        except RuntimeError as error:
            raise HTTPException(status_code=409, detail=str(error)) from error

    # ---- treadmill -------------------------------------------------------

    @app.get("/api/treadmill")
    async def treadmill() -> dict[str, Any]:
        return console.treadmill_snapshot() | {"log": console.treadmill.recent_log()}

    @app.post("/api/treadmill/connect")
    async def treadmill_connect() -> dict[str, Any]:
        try:
            return await console.treadmill.connect()
        except TreadmillError as error:
            raise HTTPException(status_code=409, detail=str(error)) from error

    @app.post("/api/treadmill/disconnect")
    async def treadmill_disconnect() -> dict[str, Any]:
        try:
            return await console.disconnect_treadmill()
        except RuntimeError as error:
            raise HTTPException(status_code=409, detail=str(error)) from error

    @app.post("/api/treadmill/scan")
    async def treadmill_scan() -> dict[str, Any]:
        """The treadmills in range. Takes several seconds: the radio has to listen."""
        try:
            return {"found": await console.scan_treadmills()}
        except (RuntimeError, TreadmillError) as error:
            raise HTTPException(status_code=409, detail=str(error)) from error

    @app.post("/api/treadmill/choose")
    async def treadmill_choose(body: TreadmillChoiceRequest) -> dict[str, Any]:
        try:
            return await console.choose_treadmill(body.address, body.name)
        except ValueError as error:
            raise HTTPException(status_code=400, detail=str(error)) from error
        except (RuntimeError, TreadmillError) as error:
            raise HTTPException(status_code=409, detail=str(error)) from error

    @app.post("/api/treadmill/start")
    async def treadmill_start() -> dict[str, Any]:
        return await _belt(console.treadmill.start_belt())

    @app.post("/api/treadmill/stop")
    async def treadmill_stop() -> dict[str, Any]:
        return await _belt(console.treadmill.stop_belt())

    @app.post("/api/treadmill/speed")
    async def treadmill_speed(body: SpeedRequest) -> dict[str, Any]:
        console.pace_hand_speed()           # a speed by hand pauses automatic pacing
        cap = console.speed_cap_kph()
        if body.steps is not None:
            t = console.treadmill
            if cap is not None and body.steps > 0:
                base = t.target_speed_kph or t.reported_speed_kph or 0.0
                if base + body.steps * t.limits.speed_step_kph > cap + 1e-6:
                    # This test has a ceiling of its own, below the machine's.
                    return await _belt(t.set_speed(cap))
            return await _belt(t.adjust_speed(body.steps))
        if body.kph is None:
            raise HTTPException(status_code=400, detail="Send either a speed or a number of steps.")
        kph = min(body.kph, cap) if cap is not None else body.kph
        return await _belt(console.treadmill.set_speed(kph))

    @app.post("/api/treadmill/incline")
    async def treadmill_incline(body: InclineRequest) -> dict[str, Any]:
        if body.steps is not None:
            return await _belt(console.treadmill.adjust_incline(body.steps))
        if body.percent is None:
            raise HTTPException(status_code=400, detail="Send either an incline or a number of steps.")
        return await _belt(console.treadmill.set_incline(body.percent))

    # ---- patients ------------------------------------------------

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
        # Therapy only: an assessment is a few minutes at one speed, and set
        # beside the therapy sessions it would read as a sudden drop in distance.
        therapy = [r for r in console.sessions.records_for_patient(patient_id)
                   if ((r[0].get("details") or {}).get("kind") or "therapy") == "therapy"]
        return analyse(found.as_dict(), therapy)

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

    # ---- the settings PIN: the console's one lock ------------------------

    @app.get("/api/settings-pin")
    def settings_pin_state() -> dict[str, bool]:
        return {"set": console.settings_pin.is_set()}

    @app.post("/api/settings-pin/check")
    def settings_pin_check(body: SettingsPinIn) -> dict[str, bool]:
        try:
            console.settings_pin.check(body.pin)
        except PeopleError as error:
            raise HTTPException(status_code=401, detail=str(error)) from error
        log_event(log, logging.INFO, "api.settings_opened", "Settings opened with the PIN")
        return {"ok": True}

    @app.post("/api/settings-pin")
    def settings_pin_set(body: SettingsPinSet) -> dict[str, bool]:
        first = not console.settings_pin.is_set()
        try:
            console.settings_pin.set(body.pin, body.current)
        except WrongPin as error:              # the current PIN was wrong
            raise HTTPException(status_code=401, detail=str(error)) from error
        except PeopleError as error:           # the new one is too weak
            raise HTTPException(status_code=400, detail=str(error)) from error
        log_event(log, logging.WARNING, "api.settings_pin_set",
                  "Settings PIN set" if first else "Settings PIN changed")
        return {"ok": True}

    @app.get("/api/stats/today")
    def stats_today() -> dict[str, Any]:
        """The four tiles on the home screen."""
        import datetime as dt

        today = dt.date.today().isoformat()
        rows = console.sessions.index.search("", today, today, 500, 0)
        durations = [r["duration_s"] for r in rows if r.get("duration_s")]
        patients = console.people.count()
        return {
            "sessions_today": len(rows),
            "avg_duration_s": round(sum(durations) / len(durations), 1) if durations else 0.0,
            "patients": patients,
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

    @app.get("/api/bws/pressure-log")
    async def bws_pressure_log(after: int = Query(0, ge=0),
                               limit: int = Query(500, ge=1, le=3000)) -> dict[str, Any]:
        """Every pressure packet received since `after`, for the live log view."""
        return console.pressure_log.since(after, limit)

    @app.get("/api/bws/pressure-log/{day}.csv")
    async def bws_pressure_log_day(day: str) -> FileResponse:
        """One day of pressure packets as a CSV, for the firmware team."""
        path = console.pressure_log.path_for(day)
        if path is None:
            raise HTTPException(404, f"No pressure log for {day}.")
        return FileResponse(path, media_type="text/csv", filename=f"pressure-{day}.csv")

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

    @app.post("/api/sessions/current/rating")
    async def session_rating(body: RatingRequest) -> dict[str, Any]:
        """Pain or effort as the patient reports it, stamped with speed and offload."""
        try:
            return console.rate(body.kind, body.value)
        except RuntimeError as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        except ValueError as error:
            raise HTTPException(status_code=400, detail=str(error)) from error

    @app.post("/api/sessions/current/extend")
    async def session_extend(body: ExtendRequest) -> dict[str, Any]:
        """More time on the countdown; calls off a slow-down already under way."""
        try:
            console.extend_session(body.minutes)
        except RuntimeError as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        return console.sessions.active.live() if console.sessions.active else {}

    @app.get("/api/deck")
    async def get_deck() -> dict[str, Any]:
        """The deck's load-cell spacing, used for the centre of pressure."""
        return console.deck.geometry.to_dict()

    @app.post("/api/deck")
    async def set_deck(body: DeckRequest) -> dict[str, Any]:
        try:
            return console.set_deck(body.length_cm / 100.0, body.width_cm / 100.0)
        except ValueError as error:
            raise HTTPException(status_code=400, detail=str(error)) from error
        except RuntimeError as error:
            raise HTTPException(status_code=409, detail=str(error)) from error

    @app.get("/api/cop/live")
    async def cop_live(since: int = 0) -> dict[str, Any]:
        """Live centre of pressure for the Settings test screen: new trace points and metrics."""
        snap = console.cop.snapshot(since)
        rate = console.health.rate.rate_hz
        snap["rate_hz"] = round(rate, 1) if rate else None
        snap["nominal_rate_hz"] = console.config.nominal_rate_hz
        snap["calibrated"] = console.profile is not None
        return snap

    @app.post("/api/cop/zero")
    async def cop_zero() -> dict[str, Any]:
        try:
            return console.cop.zero()
        except RuntimeError as error:
            raise HTTPException(status_code=409, detail=str(error)) from error

    @app.post("/api/cop/zero/clear")
    async def cop_zero_clear() -> dict[str, Any]:
        console.cop.clear_zero()
        return {"zeroed": False}

    @app.post("/api/sessions/current/cop-test/start")
    async def cop_test_start() -> dict[str, Any]:
        """Starts the timed COP test; it waits for the speed to settle, then records."""
        try:
            return console.start_cop_test()
        except RuntimeError as error:
            raise HTTPException(status_code=409, detail=str(error)) from error

    @app.post("/api/sessions/current/cop-test/stop")
    async def cop_test_stop() -> dict[str, Any]:
        try:
            return console.stop_cop_test()
        except RuntimeError as error:
            raise HTTPException(status_code=409, detail=str(error)) from error

    @app.post("/api/sessions/current/game/neutral")
    async def game_neutral() -> dict[str, Any]:
        """Takes the next 10 s as the patient's even stance or walk."""
        try:
            return console.game_neutral()
        except RuntimeError as error:
            raise HTTPException(status_code=409, detail=str(error)) from error

    @app.post("/api/sessions/current/game/reach")
    async def game_reach(body: GameReach) -> dict[str, Any]:
        """Star reach: the next 4 s as the patient leaning as far as is comfortable."""
        try:
            return console.game_reach(body.side)
        except (RuntimeError, ValueError) as error:
            raise HTTPException(status_code=409, detail=str(error)) from error

    @app.post("/api/sessions/current/game/start")
    async def game_start() -> dict[str, Any]:
        try:
            return console.game_start()
        except RuntimeError as error:
            raise HTTPException(status_code=409, detail=str(error)) from error

    @app.post("/api/sessions/current/game/finish")
    async def game_finish(body: GameFinish) -> dict[str, Any]:
        """The screen's coins and rocks; the balance figures are worked out here."""
        try:
            return console.game_finish(body.coins, body.rocks, body.played_s, body.detail)
        except RuntimeError as error:
            raise HTTPException(status_code=409, detail=str(error)) from error

    @app.post("/api/sessions/current/game/score")
    async def game_score(body: GameFinish) -> dict[str, Any]:
        """The screen's score so far, kept in case the game is ended from the top bar."""
        try:
            return console.game_score(body.coins, body.rocks, body.played_s or 0.0, body.detail)
        except RuntimeError as error:
            raise HTTPException(status_code=409, detail=str(error)) from error

    @app.get("/api/patients/{patient_id}/games")
    async def patient_games(patient_id: str) -> list[dict[str, Any]]:
        return console.sessions.game_history(patient_id)

    @app.get("/api/sessions/current/pace-test")
    async def pace_test_live() -> dict[str, Any] | None:
        return console.pace_test_live()

    @app.post("/api/sessions/current/pace-test/mode")
    async def pace_test_mode(body: PaceModeRequest) -> dict[str, Any]:
        try:
            return console.pace_mode(body.auto)
        except RuntimeError as error:
            raise HTTPException(status_code=409, detail=str(error)) from error

    @app.post("/api/sessions/current/pace-test/apply")
    async def pace_test_apply(body: SpeedRequest) -> dict[str, Any]:
        if body.kph is None:
            raise HTTPException(status_code=400, detail="Send the speed to apply.")
        try:
            return await console.apply_pace(body.kph)
        except RuntimeError as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        except TreadmillError as error:
            raise HTTPException(status_code=409, detail=str(error)) from error

    @app.get("/api/sessions/current/cop-test")
    async def cop_test_live() -> dict[str, Any] | None:
        return console.cop_test_live()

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

    @app.post("/api/sessions/current/cancel")
    async def cancel_session() -> dict[str, Any]:
        try:
            return await console.cancel_session()
        except RuntimeError as error:
            raise HTTPException(status_code=409, detail=str(error)) from error

    @app.get("/api/sessions")
    def search_sessions(
        q: str = "",
        date_from: str | None = Query(default=None, alias="from", pattern=r"^\d{4}-\d{2}-\d{2}$"),
        date_to: str | None = Query(default=None, alias="to", pattern=r"^\d{4}-\d{2}-\d{2}$"),
        limit: int = Query(50, ge=1, le=500),
        offset: int = Query(0, ge=0),
        kind: str | None = Query(default=None, pattern=r"^[a-z-]{1,20}$"),
        quick: bool = False,
    ) -> list[dict[str, Any]]:
        return console.sessions.index.search(q, date_from, date_to, limit, offset, kind=kind, quick=quick)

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

    @app.websocket("/ws/game")
    async def live_game(ws: WebSocket) -> None:
        """The game's steering signal: fast enough to steer by, small enough to send often."""
        await ws.accept()
        try:
            while True:
                await ws.send_json(console.game_input())
                await asyncio.sleep(GAME_INTERVAL_S)
        except (WebSocketDisconnect, RuntimeError):
            return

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
            # An address under /api or /ws that matched no route is a mistake,
            # not a page: answering with the app's HTML hides it behind a 200.
            if path.split("/", 1)[0] in ("api", "ws"):
                raise HTTPException(status_code=404, detail="No such endpoint.")
            candidate = (ui_dir / path).resolve()
            if path and candidate.is_file() and ui_dir.resolve() in candidate.parents:
                return FileResponse(candidate)
            # The page names the build's assets, so it must never be kept: a
            # browser holding an old copy would run the old app after an update.
            return FileResponse(ui_dir / "index.html", headers={"Cache-Control": "no-cache"})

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
