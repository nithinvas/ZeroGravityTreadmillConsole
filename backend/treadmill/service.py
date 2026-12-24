"""The running console: reader thread, processing loop, recorder and health log.

The USB read blocks, so the source runs on its own OS thread and hands transfers
to the asyncio loop through a bounded queue. A full queue is counted and shown,
never silently absorbed.
"""

from __future__ import annotations

import asyncio
import dataclasses
import logging
import threading
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

import psutil

from treadmill import __version__
from treadmill.band.controller import BandController
from treadmill.belt.choice import TreadmillChoiceStore
from treadmill.belt.controller import TreadmillController, TreadmillError, TreadmillEvent
from treadmill.bws.controller import BwsController, BwsState
from treadmill.bws.pressure_log import PressureLog
from treadmill.calibration.profile import CalibrationProfile, Method
from treadmill.calibration.store import CalibrationStore
from treadmill.calibration.weighing import Capture, Weighing
from treadmill.chart import ChartFeed
from treadmill.cop.runner import CopTest
from treadmill.deck import DeckStore
from treadmill.device.base import LinkState, PacketSource, StateChange, Transfer
from treadmill.gait.cellhealth import CellHealthMonitor
from treadmill.gait.cop_live import LiveCop
from treadmill.gait.pace import SPEED_LIMIT_KPH, PaceTest
from treadmill.games.balance import STANDING_GAMES, BalanceGame
from treadmill.height.controller import HeightController
from treadmill.logs import get_logger, log_event
from treadmill.people.settings_pin import SettingsPin
from treadmill.people.store import PeopleStore
from treadmill.processor import PressureSample, StreamProcessor
from treadmill.protocol.constants import CHANNEL_NAMES, SAMPLES_PER_PACKET, Protocol
from treadmill.protocol.frames import SAMPLES_PER_ADC_PACKET
from treadmill.protocol.health import StreamHealth, finite_or_none
from treadmill.protocol.link import LinkSession
from treadmill.sessions.manager import ActiveSession, SessionDetails, SessionManager
from treadmill.storage.recorder import Recorder

log = get_logger("stream")

QUEUE_SIZE = 8192
HEALTH_LOG_INTERVAL_S = 10.0
#: The session clock: energy, belt distance and the countdown, once a second.
SESSION_TICK_S = 1.0
#: How long before the planned end the screen warns that the belt will slow.
ENDING_WARN_S = 10.0
#: Somebody stays "on the deck" this long after the load was last there, so a
#: step's swing or a lifted foot does not stop the distance counting.
ON_DECK_HOLD_S = 2.0
#: The slow-down at the end: this many steps, this far apart -- about 10 s in all.
RAMP_STEPS = 5
RAMP_STEP_S = 2.0
NO_DATA_AFTER_S = 1.5
#: Below this many samples a second the board is stuck (the pressure sensor
#: fault), and a game on the screen would steer on gappy data: it pauses.
GAME_MIN_RATE_HZ = 300.0


@dataclass
class ConsoleConfig:
    data_dir: Path
    nominal_rate_hz: float
    #: Which firmware the board is running. The two do not interoperate, so this
    #: has to match what is flashed; see `docs/firmware-compatibility.md`.
    protocol: Protocol = Protocol.RAW


class Console:
    def __init__(
        self,
        source: PacketSource,
        config: ConsoleConfig,
        treadmill: TreadmillController | None = None,
        height: HeightController | None = None,
        bws: BwsController | None = None,
        band: BandController | None = None,
    ) -> None:
        self.source = source
        self.config = config
        # No link means no belt control: the console still streams, records and
        # measures, and every treadmill control reports itself as unavailable.
        self.treadmill = treadmill if treadmill is not None else TreadmillController(None)
        self.treadmill.on_event = self._on_treadmill_event
        # The treadmill chosen on the Service screen outranks --treadmill-address:
        # it is the more recent decision, and the one a clinic can see and change.
        self.treadmill_choice = TreadmillChoiceStore(config.data_dir / "treadmill.json")
        if self.treadmill_choice.saved and self.treadmill.link is not None:
            self.treadmill.link.address = self.treadmill_choice.choice.address
        # The patient's wrist band: heart rate, SpO2, skin temperature. One band
        # per console, registered on the Service screen and kept in band.json;
        # with none registered the console never connects to any band.
        self.band = band if band is not None else BandController(None)
        self.band_choice = TreadmillChoiceStore(config.data_dir / "band.json", what="band")
        if self.band_choice.saved and self.band.link is not None:
            self.band.link.address = self.band_choice.choice.address
            self.band._update_idle_state()
        # Belt height: refuses to move while a session records, so the deck can
        # never rise under a patient who is already walking on it.
        self.height = height if height is not None else HeightController(None)
        # The air pump and its pressure sensor. No link means no pump: the
        # console still runs sessions, and offload stays a number set by hand.
        self.bws = bws if bws is not None else BwsController(None)
        self.bws.deck_reader = self._deck_reading
        if self.bws.available and self.bws.log_dir is None:
            self.bws.log_dir = config.data_dir / "bws"

        # Every pressure packet, for the log in Settings > Offload and a CSV a
        # day on disk. Only where there is a pump: elsewhere there is no sensor.
        self.pressure_log = PressureLog(
            config.data_dir / "logs" / "pressure" if self.bws.available else None)

        self.health = StreamHealth(config.nominal_rate_hz)
        self.processor = StreamProcessor(self.health, config.nominal_rate_hz,
                                         protocol=config.protocol,
                                         on_pressure=self._on_pressure)
        # Watches for a corner that has stopped responding. Runs whenever the
        # deck is being walked on, session or not, because a cell can fail
        # between sessions and the next one would record understated weights.
        self.cell_health = CellHealthMonitor()
        self.recorder = Recorder(config.data_dir / "recordings")
        self.calibration_store = CalibrationStore(config.data_dir / "calibration")
        self.profile: CalibrationProfile | None = self.calibration_store.load()
        self.weighing = Weighing()
        self._weighing_segment: int | None = None
        self.chart = ChartFeed()
        self.sessions = SessionManager(config.data_dir / "sessions")
        # Patients. Separate from the session index, which is a
        # throwaway cache rebuilt from folders; this one *is* the record.
        self.people = PeopleStore(config.data_dir / "people.sqlite")
        self.settings_pin = SettingsPin(config.data_dir / "settings-pin.json")
        self.deck = DeckStore(config.data_dir / "deck.json")
        self.cop = LiveCop()
        self.cop.set_deck(self.deck.geometry.length_m, self.deck.geometry.width_m)
        #: The timed COP test, while one runs (or has just finished) in this session.
        self.cop_test: CopTest | None = None
        #: The comfortable speed test, while a session of that kind runs.
        self.pace_test: PaceTest | None = None
        #: The game, while a session of that kind runs.
        self.game: BalanceGame | None = None
        self._cop_busy = False
        self.link_state = LinkState.WAITING
        self.link_detail = "Starting"
        self.device: dict[str, Any] = {}
        self.segment = 0
        self._link_since = time.monotonic()
        self._last_data = 0.0
        self._queue: asyncio.Queue[Transfer] | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._tasks: list[asyncio.Task[None]] = []
        self._closing_session = False
        self._ramp_task: asyncio.Task[None] | None = None
        self._process = psutil.Process()
        self._process.cpu_percent(None)

    # ---- lifecycle -------------------------------------------------------

    async def start(self) -> None:
        self._loop = asyncio.get_running_loop()
        self._queue = asyncio.Queue(maxsize=QUEUE_SIZE)
        self._tasks = [
            asyncio.create_task(self._consume(), name="consume"),
            asyncio.create_task(self._health_log(), name="health-log"),
            asyncio.create_task(self._session_clock(), name="session-clock"),
            # Connects to the treadmill at start-up and again whenever the link
            # drops, so nobody has to find a Connect button before a session.
            asyncio.create_task(self.treadmill.keep_connected(), name="treadmill-watchdog"),
            # The same for the wrist band, which also keeps it measuring while worn.
            asyncio.create_task(self.band.keep_connected(), name="band-watchdog"),
        ]
        self.bws.start()
        self._thread = threading.Thread(target=self._run_source, name="usb-reader", daemon=True)
        self._thread.start()
        defaults = self.calibration_store.load_defaults()
        if defaults is None:
            log_event(get_logger("calibration"), logging.WARNING, "calibration.defaults_not_present",
                      f"Default coefficients not present ({self.calibration_store.defaults_path})")
        else:
            log_event(get_logger("calibration"), logging.INFO, "calibration.defaults_loaded",
                      f"Default coefficients loaded from {self.calibration_store.defaults_path}",
                      counts_per_kg=list(defaults.counts_per_kg))
        if self.profile is not None:
            log_event(get_logger("calibration"), logging.INFO, "calibration.in_use",
                      f"Calibration in use: {self.profile.method}", method=self.profile.method,
                      counts_per_kg=list(self.profile.counts_per_kg))
        log_event(log, logging.INFO, "stream.started",
                  f"TreadMill {__version__} started with source '{self.source.name}'",
                  version=__version__, source=self.source.name,
                  nominal_rate_hz=self.config.nominal_rate_hz, data_dir=str(self.config.data_dir))

    def _on_pressure(self, sample: PressureSample) -> None:
        """Each pressure packet, on the reader thread: log it, then hand it on."""
        accepted = self.bws.on_pressure(sample)
        self.pressure_log.record(sample, self.bws.ambient_psi, ignored=not accepted)

    async def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            await asyncio.to_thread(self._thread.join, 3.0)
        for task in self._tasks:
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        if self.recorder.active is not None:
            self.recorder.stop()
        if self.sessions.active is not None:
            # The server is going down mid-session: the belt must not be left running.
            self._closing_session = True
            await self.treadmill.end_session()
        self.height.session_active = False
        self.band.session_active = False
        # Last thing before the link goes: let the air out. Nothing on the board
        # will do it for us, so a console that exits with the pump running
        # leaves it running.
        await self.bws.aclose()
        self.pressure_log.close()
        self.sessions.shutdown()
        await self.treadmill.disconnect()
        await self.band.close()
        log_event(log, logging.INFO, "stream.stopped", "TreadMill stopped")

    # ---- reader thread -> loop -------------------------------------------

    def _run_source(self) -> None:
        try:
            self.source.run(self._sink, self._on_state_threadsafe, self._stop)
        except Exception as error:  # a source must never take the reader thread down silently
            log.exception("Packet source failed", extra={"event": "stream.source_failed", "fields": {}})
            self._on_state_threadsafe(StateChange(LinkState.STOPPED, f"Source failed: {error}"))

    def _sink(self, transfer: Transfer) -> None:
        loop = self._loop
        if loop is not None and not loop.is_closed():
            loop.call_soon_threadsafe(self._enqueue, transfer)

    def _enqueue(self, transfer: Transfer) -> None:
        assert self._queue is not None
        try:
            self._queue.put_nowait(transfer)
        except asyncio.QueueFull:
            self.health.counters.queue_overflows += 1
        depth = self._queue.qsize()
        if depth > self.health.max_queue_depth:
            self.health.max_queue_depth = depth

    def _on_state_threadsafe(self, change: StateChange) -> None:
        loop = self._loop
        if loop is not None and not loop.is_closed():
            loop.call_soon_threadsafe(self._on_state, change)

    def _on_state(self, change: StateChange) -> None:
        if self.link_state == LinkState.STREAMING and change.state == LinkState.DISCONNECTED:
            self.health.counters.reconnects += 1
        # The pump has no watchdog, so a board that goes away while it is
        # running is a fault to be shown, not a silence to be waited out.
        self.bws.on_link_change(change.state == LinkState.STREAMING)
        if change.state == LinkState.DISCONNECTED:
            self.pressure_log.link_lost()
        self.link_state = change.state
        self.link_detail = change.detail
        self._link_since = time.monotonic()
        if change.device:
            self.device = change.device
        if change.segment:
            self.segment = change.segment

    # ---- processing ------------------------------------------------------

    async def _consume(self) -> None:
        assert self._queue is not None
        while True:
            transfer = await self._queue.get()
            # Raw first: a processing bug must never cost the recording.
            try:
                self.recorder.write(transfer)
            except OSError as error:
                log_event(get_logger("storage"), logging.ERROR, "storage.write_failed",
                          f"Could not write the recording: {error}")
                self.recorder.active = None
            session = self.sessions.active
            if session is not None:
                session.on_transfer(transfer)
            samples = self.processor.process(transfer)
            if transfer.segment != self._weighing_segment:
                self._weighing_segment = transfer.segment
                self.weighing.reset()
                self.chart.reset()
                self.cell_health = CellHealthMonitor()   # a reconnect starts fresh
                self.cop.reset()
            for sample in samples:
                self.weighing.add(sample.t_us, sample.values)
                self.chart.add(sample, self.profile)
                if self.profile is not None:
                    kg = self.profile.cell_kg(sample.values)
                    self.cell_health.on_sample(sample.t_us / 1_000_000, kg)
                    self.cop.add(sample.t_us, kg)
            if session is not None and samples:
                session.on_samples(samples)
                test = self.cop_test
                if test is not None and test.session is session:
                    try:
                        for sample in samples:
                            if sample.t_us >= session.start_us:
                                test.add(sample.t_us, session.profile.cell_kg(sample.values))
                        if test.progress_due and not self._cop_busy:
                            job = test.progress_job()
                            if job is not None:
                                self._cop_busy = True
                                asyncio.create_task(self._cop_progress(test, *job), name="cop-progress")
                    except Exception as error:   # the test must never take a session down
                        log_event(log, logging.WARNING, "cop.test_failed", f"COP test: {error}")
                        self.cop_test = None
                pace = self.pace_test
                if pace is not None and pace.session is session:
                    try:
                        for sample in samples:
                            if sample.t_us >= session.start_us:
                                pace.add(sample.t_us, session.profile.cell_kg(sample.values))
                    except Exception as error:   # nor may this one
                        log_event(log, logging.WARNING, "pace.test_failed",
                                  f"Comfortable speed test: {error}")
                        self.pace_test = None
                game = self.game
                if game is not None and game.session is session:
                    try:
                        for sample in samples:
                            if sample.t_us >= session.start_us:
                                game.add(sample.t_us, session.profile.cell_kg(sample.values))
                    except Exception as error:   # nor may a game
                        log_event(log, logging.WARNING, "game.failed", f"Game: {error}")
                        self.game = None
            self._last_data = time.monotonic()

    async def _health_log(self) -> None:
        while True:
            await asyncio.sleep(HEALTH_LOG_INTERVAL_S)
            self.processor.flush_warnings()
            c = self.health.counters
            rate = self.health.rate.rate_hz
            fields = {
                "state": str(self.link_state),
                "rate_hz": round(rate, 2) if rate is not None else None,
                "transfers": c.transfers, "short": c.short_transfers,
                "out_of_range": c.out_of_range, "timeouts": self._timeouts(),
                "reconnects": c.reconnects, "queue_max": self.health.max_queue_depth,
                "cpu_pct": round(self._process.cpu_percent(None), 1),
                "rss_mb": round(self._process.memory_info().rss / 1e6, 1),
            }
            log_event(log, logging.INFO, "stream.health", "health", **fields)
            for warning in self.health.warnings(self.link_state == LinkState.STREAMING):
                if warning.code in {"channels_identical", "rate_mismatch"}:
                    log_event(log, logging.WARNING, f"stream.{warning.code}", warning.message)

    def _timeouts(self) -> int:
        return int(getattr(self.source, "timeouts", 0))

    # ---- recording -------------------------------------------------------

    def start_recording(self, label: str) -> dict[str, Any]:
        rec = self.recorder.start(label, self.config.nominal_rate_hz, self.device,
                                  self.config.protocol)
        return {"id": rec.id, "label": rec.label}

    def stop_recording(self) -> dict[str, Any]:
        return self.recorder.stop()

    # ---- sessions --------------------------------------------------------

    def now_us(self) -> int:
        """The sample clock's latest time: sessions and conditions are timed on it."""
        latest = self.processor.latest
        return latest.t_us if latest is not None else 0

    async def start_session(self, details: SessionDetails) -> ActiveSession:
        """Opens the session, then brings the belt up to the starting speed.

        The belt is started *after* the session exists, so the first metres of
        walking are already being recorded when the motor engages. If the
        treadmill refuses, the session is left running rather than thrown away:
        the load cells are the measurement, and an operator can drive the belt
        from its own console while the recording continues.
        """
        # Filters are designed for the rate actually arriving, not the nominal one: the
        # firmware's real rate is still unconfirmed (976.5625 vs 250 samples/s).
        observed = self.health.rate.rate_hz
        rate = observed if observed and observed > 50 else self.config.nominal_rate_hz
        if details.kind == "pace-test" and details.start_speed_kph is not None:
            details = dataclasses.replace(
                details, start_speed_kph=min(details.start_speed_kph, SPEED_LIMIT_KPH))
        session = self.sessions.start(details, self.profile, self.device, rate, self.now_us(),
                                      self.config.protocol)
        session.treadmill = self.treadmill.snapshot()
        session.height_mm = self.height.target_mm
        session.set_deck(self.deck.geometry.length_m, self.deck.geometry.width_m)
        self.height.session_active = True
        self.band.session_active = True     # measure throughout, whatever the temperature
        # The SpO2 measured at rest during the onboarding (none is measured in the session).
        resting = self.band.vitals().get("spo2_percent")
        if resting is not None:
            session.vitals_stats.resting_spo2 = int(resting)
        self.pace_test = None
        if details.kind == "pace-test":
            self.pace_test = self._new_pace_test(session)
            asyncio.create_task(self._pace_drive(self.pace_test), name="pace-drive")
        self.game = None
        if details.kind == "game" and details.game is not None:
            self.game = BalanceGame(
                session.directory, width_m=self.deck.geometry.width_m,
                target_right=details.game_target_right, level=details.game_level,
                duration_s=details.game_duration_s or 180.0, game=details.game,
                belt=self._belt_kph)
            self.game.session = session
        # The wizard calibrated and set the offload before Start was pressed, so
        # the pump is already holding it. begin_session leaves that alone;
        # end_session is what clears it, so nothing reaches the next patient.
        await self.bws.begin_session()
        # A game played standing still never starts the belt: the patient is
        # standing on it. The dock still starts it if the therapist chooses.
        standing = details.kind == "game" and details.game in STANDING_GAMES
        if self.treadmill.can_control and not standing:
            try:
                await self.treadmill.begin_session()
                # The plan's starting speed and incline. The belt always comes
                # up at its minimum first; the treadmill ramps to these itself.
                start = details.start_speed_kph
                if start is not None and start > self.treadmill.start_speed_kph:
                    await self.treadmill.set_speed(start)
                if details.start_incline_percent:
                    await self.treadmill.set_incline(details.start_incline_percent)
            except (TreadmillError, ConnectionError, OSError) as error:
                log_event(get_logger("ble"), logging.WARNING, "ble.session_start_failed",
                          f"The session started, but the belt did not: {error}")
        return session

    # ---- which treadmill ---------------------------------------------------

    def _no_session(self, what: str) -> None:
        if self.sessions.active is not None:
            raise RuntimeError(f"End the session first: {what} would leave the belt "
                               "without control under the patient.")

    async def scan_treadmills(self) -> list[dict[str, Any]]:
        self._no_session("scanning")
        return await self.treadmill.scan()

    async def choose_treadmill(self, address: str | None, name: str = "") -> dict[str, Any]:
        self._no_session("changing the treadmill")
        self.treadmill_choice.save(address, name)
        return await self.treadmill.choose(address)

    async def disconnect_treadmill(self) -> dict[str, Any]:
        self._no_session("disconnecting")
        return await self.treadmill.disconnect()

    def treadmill_snapshot(self) -> dict[str, Any]:
        choice = self.treadmill_choice.choice
        return self.treadmill.snapshot() | {
            "chosen_name": choice.name if self.treadmill_choice.saved and choice.address else "",
        }

    # ---- which wrist band ---------------------------------------------------

    def _no_session_band(self, what: str) -> None:
        if self.sessions.active is not None:
            raise RuntimeError(f"End the session first: {what} would stop the patient's "
                               "heart rate and SpO2 mid-session.")

    async def scan_bands(self) -> list[dict[str, Any]]:
        self._no_session_band("scanning")
        return await self.band.scan()

    async def register_band(self, address: str | None, name: str = "") -> dict[str, Any]:
        self._no_session_band("changing the band")
        self.band_choice.save(address, name)
        return await self.band.register(address)

    async def disconnect_band(self) -> dict[str, Any]:
        self._no_session_band("disconnecting the band")
        return await self.band.disconnect()

    def band_snapshot(self) -> dict[str, Any]:
        choice = self.band_choice.choice
        return self.band.snapshot() | {
            "registered_name": choice.name if self.band_choice.saved and choice.address else "",
        }

    # ---- deck geometry -----------------------------------------------------

    def set_deck(self, length_m: float, width_m: float) -> dict[str, Any]:
        """Change the load-cell spacing. Not mid-session: a session keeps one value."""
        if self.sessions.active is not None:
            raise RuntimeError("End the session first: a session keeps the spacing it started with.")
        geometry = self.deck.set(length_m, width_m)
        self.cop.set_deck(geometry.length_m, geometry.width_m)
        return geometry.to_dict()

    # ---- the session clock -------------------------------------------------

    async def _session_clock(self) -> None:
        last = time.monotonic()
        while True:
            await asyncio.sleep(SESSION_TICK_S)
            now = time.monotonic()
            dt, last = now - last, now
            session = self.sessions.active
            if session is None or self._closing_session:
                continue
            try:
                self._tick_session(session, dt)
                await self._countdown(session)
            except Exception as error:      # the clock must never take a session down
                log_event(log, logging.WARNING, "session.clock_failed",
                          f"Session clock: {error}")

    def _tick_session(self, session: ActiveSession, dt: float) -> None:
        t = self.treadmill
        current = session.conditions[-1]
        if t.ready:
            speed = (t.reported_speed_kph or t.target_speed_kph or 0.0) if t.running else 0.0
            incline = t.reported_incline_percent or t.target_incline_percent or 0.0
        else:
            # No belt control: the speed is what the form said, but it only
            # counts while somebody is actually stepping.
            walking = session.engine.live()["state"] != "idle"
            speed = (current["speed_kph"] or 0.0) if walking else 0.0
            incline = current.get("incline_percent") or 0.0
        gait = getattr(self.source, "gait", None)
        if gait is not None and t.ready:
            gait.set(belt_kph=speed)        # the simulated walker keeps pace with the belt
        mass = session.details.body_weight_kg or (session.feet.body_weight_kg or None)
        session.tick(dt, speed, incline, mass, self._offload_fraction(session),
                     session.engine.running, None, self._on_deck(session),
                     vitals=self.band.vitals())

    def _on_deck(self, session: ActiveSession) -> bool:
        """Is anybody on the deck? Read from the load cells, not the belt.

        Somebody is there while the front of the deck carries at least the gait
        engine's own minimum (5 kg), or steps are still being counted. With no
        load-cell data arriving there is no way to tell, so the belt alone
        counts, as it did before.
        """
        now = time.monotonic()
        fresh = (self.link_state == LinkState.STREAMING and self._last_data
                 and now - self._last_data <= NO_DATA_AFTER_S)
        if not fresh:
            return True
        engine = session.engine
        loaded = engine.front_kg >= engine.config.min_front_kg or engine.live()["state"] != "idle"
        if loaded:
            session.last_on_deck = now
            return True
        return session.last_on_deck is not None and now - session.last_on_deck <= ON_DECK_HOLD_S

    def _offload_fraction(self, session: ActiveSession) -> float:
        """The weight taken off now: measured at the deck when the pump holds it."""
        b = self.bws
        if b.available and b.state is BwsState.HOLDING:
            measured = b.measured_offload()
            if measured is not None:
                return min(max(measured / 100.0, 0.0), 0.95)
        bws = session.conditions[-1].get("bws_percent")
        return min(max((bws or 0.0) / 100.0, 0.0), 0.95)

    async def _countdown(self, session: ActiveSession) -> None:
        remaining = session.remaining_s()
        if remaining is None:
            session.ending_soon = False
            return
        session.ending_soon = 0 < remaining <= ENDING_WARN_S and not session.time_up
        if remaining > 0 or session.time_up:
            return
        session.time_up = True
        log_event(log, logging.INFO, "session.time_reached",
                  "The planned session time is up; slowing the belt down")
        if self.treadmill.can_control and self.treadmill.running:
            self._ramp_task = asyncio.create_task(self._ramp_down(session), name="ramp-down")

    async def _ramp_down(self, session: ActiveSession) -> None:
        """Down to the slowest speed in a few steps, then stop. The pump is not touched.

        Called off the moment more time is added: every step checks that the
        session is still over.
        """
        t = self.treadmill

        def still_ending() -> bool:
            return (self.sessions.active is session and session.time_up
                    and t.running and t.can_control and not self._closing_session)

        try:
            floor = t.start_speed_kph
            top = t.target_speed_kph or t.reported_speed_kph or floor
            step = max(0.1, (top - floor) / RAMP_STEPS)
            speed = top
            while still_ending() and speed > floor + 1e-6:
                speed = max(floor, speed - step)
                await t.set_speed(speed)
                await asyncio.sleep(RAMP_STEP_S)
            if still_ending():
                await t.stop_belt()
                log_event(log, logging.INFO, "session.belt_stopped_at_time",
                          "Belt stopped at the end of the planned time")
        except (TreadmillError, ConnectionError, OSError) as error:
            log_event(get_logger("ble"), logging.WARNING, "ble.ramp_down_failed",
                      f"Could not slow the belt at the end of the session: {error}")

    def rate(self, kind: str, value: int) -> dict[str, Any]:
        """Pain or effort, recorded with what the machine was doing at the time."""
        session = self.sessions.active
        if session is None:
            raise RuntimeError("No session is running.")
        speed = session.conditions[-1]["speed_kph"]
        offload = None
        if self.bws.available and self.bws.state is BwsState.HOLDING:
            offload = self.bws.measured_offload()
        if offload is None:
            offload = session.conditions[-1].get("bws_percent")
        return session.add_rating(kind, value, speed, offload)

    def extend_session(self, minutes: float) -> None:
        session = self.sessions.active
        if session is None:
            raise RuntimeError("No session is running.")
        session.extend(minutes)

    async def stop_session(self, notes: str = "") -> dict[str, Any]:
        """Stops the belt first, then closes the session.

        In that order deliberately: stopping the belt is the safety-relevant half
        and must not wait on files being written. The belt stopping is not
        recorded as a condition here, though — a session always ends with the belt
        stopped, so a final 0 km/h block with no steps in it would appear in every
        report and say nothing.
        """
        self._closing_session = True
        if self.pace_test is not None:
            try:
                self.pace_test.stop()               # saves what there is
            except Exception as error:
                log_event(log, logging.WARNING, "pace.test_failed", f"Comfortable speed test: {error}")
            self.pace_test = None
        if self.game is not None:
            try:
                self.game.stop()                    # keeps whatever was played
            except Exception as error:
                log_event(log, logging.WARNING, "game.failed", f"Game: {error}")
            self.game = None
        if self.cop_test is not None:
            try:
                self.cop_test.stop()                # saves what there is
            except Exception as error:
                log_event(log, logging.WARNING, "cop.test_failed", f"COP test: {error}")
            self.cop_test = None
        try:
            await self.treadmill.end_session()
            # Only now. The chamber is what is carrying the patient, so venting
            # before the belt has stopped would set them down while walking.
            await self.bws.end_session()
        finally:
            self._closing_session = False
            self.height.session_active = False
            self.band.session_active = False
        return self.sessions.stop(notes)

    async def cancel_session(self) -> dict[str, Any]:
        """Stops the belt and releases the offload, then discards the session.

        The same safe order as ending one. A COP test in progress is dropped,
        not saved: nothing of a cancelled session goes into the record. A
        comfortable speed test is kept marked cancelled, for tuning; it never
        counts as a result.
        """
        if self.sessions.active is None:
            raise RuntimeError("No session is running.")
        self._closing_session = True
        self.cop_test = None
        self.game = None                            # a cancelled game is not kept
        if self.pace_test is not None:
            try:
                self.pace_test.stop(cancelled=True)     # kept for tuning, never a result
            except Exception as error:
                log_event(log, logging.WARNING, "pace.test_failed", f"Comfortable speed test: {error}")
        self.pace_test = None
        try:
            await self.treadmill.end_session()
            await self.bws.end_session()
        finally:
            self._closing_session = False
            self.height.session_active = False
            self.band.session_active = False
        return self.sessions.cancel()

    # ---- the COP test ----------------------------------------------------

    async def _cop_progress(self, test: CopTest, job: Any, token: tuple[int, int]) -> None:
        """The live progress analysis, on a worker thread so the pump and belt
        loops never wait for it."""
        try:
            res, metrics = await asyncio.to_thread(job)
            test.apply_progress(token, res, metrics)
        except Exception as error:
            log_event(log, logging.WARNING, "cop.progress_failed", f"COP test progress: {error}")
        finally:
            self._cop_busy = False

    def start_cop_test(self) -> dict[str, Any]:
        session = self.sessions.active
        if session is None:
            raise RuntimeError("Start a session first: the COP test runs inside one.")
        running = self.cop_test
        if running is not None and running.session is session and running.state in ("settling", "recording"):
            raise RuntimeError("A COP test is already running.")
        patient = session.details.patient_id

        def offload() -> float | None:
            return round(100 * self._offload_fraction(session), 1)

        def history() -> list[dict[str, Any]]:
            return self.sessions.cop_history(patient, exclude=session.id)

        self.cop_test = CopTest(session, offload=offload, history=history, inline=False)
        return self.cop_test.live()

    def stop_cop_test(self) -> dict[str, Any]:
        test = self.cop_test
        if test is None or test.session is not self.sessions.active:
            raise RuntimeError("No COP test is running.")
        return test.stop()

    def cop_test_live(self) -> dict[str, Any] | None:
        test = self.cop_test
        if test is None or test.session is not self.sessions.active:
            return None
        return test.live()

    # ---- the comfortable speed test --------------------------------------

    # ---- games -------------------------------------------------------------

    def _belt_kph(self) -> float | None:
        t = self.treadmill
        if not t.ready or not t.running:
            return None
        return t.reported_speed_kph or t.target_speed_kph

    def board_ok(self) -> bool:
        """False while the board delivers a fraction of its samples (the stuck sensor)."""
        rate = self.health.rate.rate_hz
        return rate is not None and rate >= GAME_MIN_RATE_HZ

    def game_input(self) -> dict[str, Any]:
        """What a game screen steers by, sent many times a second."""
        game = self.game
        session = self.sessions.active
        live = game.live() if game is not None and game.session is session else None
        return {"game": live, "belt_kph": self._belt_kph(), "board_ok": self.board_ok()}

    def _active_game(self) -> BalanceGame:
        game = self.game
        if game is None or game.session is not self.sessions.active:
            raise RuntimeError("No game is running.")
        return game

    def game_neutral(self) -> dict[str, Any]:
        return self._active_game().start_neutral()

    def game_reach(self, side: str) -> dict[str, Any]:
        return self._active_game().start_reach(side)

    def game_start(self) -> dict[str, Any]:
        return self._active_game().start()

    def game_finish(self, coins: int, rocks: int, played_s: float | None,
                    detail: dict[str, float] | None = None) -> dict[str, Any]:
        return self._active_game().finish(coins, rocks, played_s, detail=detail)

    def game_score(self, coins: int, rocks: int, played_s: float,
                   detail: dict[str, float] | None = None) -> dict[str, Any]:
        return self._active_game().report_score(coins, rocks, played_s, detail)

    def _new_pace_test(self, session: ActiveSession) -> PaceTest:
        patient = session.details.patient_id
        limits = self.treadmill.limits

        def belt() -> float | None:
            t = self.treadmill
            if not t.ready or not t.running:
                return None
            return t.reported_speed_kph or t.target_speed_kph

        test = PaceTest(
            session.directory, belt=belt,
            length_m=self.deck.geometry.length_m, width_m=self.deck.geometry.width_m,
            min_kph=limits.min_speed_kph, step_kph=limits.speed_step_kph,
            offload=lambda: round(100 * self._offload_fraction(session), 1),
            history=lambda: self.sessions.pace_history(patient, exclude=session.id),
        )
        test.session = session
        return test

    def speed_cap_kph(self) -> float | None:
        """The most the belt may be asked for in the session running now, if less than the machine's."""
        session = self.sessions.active
        if session is not None and session.details.kind == "pace-test":
            return SPEED_LIMIT_KPH
        return None

    def pace_test_live(self) -> dict[str, Any] | None:
        test = self.pace_test
        if test is None or test.session is not self.sessions.active:
            return None
        return test.live()

    async def _pace_drive(self, test: PaceTest) -> None:
        """Automatic: sends the belt whatever the test asks for, while the test lasts.

        The test decides; this only carries it out. A failure is logged and
        the belt left where it is: the next tick may try again."""
        while self.pace_test is test:
            await asyncio.sleep(0.25)            # the test itself paces the changes (AUTO_EVERY_S)
            if self.pace_test is not test or self._closing_session:
                return
            try:
                kph = test.auto_command()
                if kph is None or not self.treadmill.running:
                    continue
                await self.treadmill.set_speed(min(kph, SPEED_LIMIT_KPH))
                test.record_auto(kph)
            except (TreadmillError, ConnectionError, OSError) as error:
                log_event(log, logging.WARNING, "pace.auto_failed", f"Automatic speed: {error}")
            except Exception as error:      # never take the session down
                log_event(log, logging.WARNING, "pace.test_failed", f"Comfortable speed test: {error}")

    def pace_hand_speed(self) -> None:
        """Somebody changed the belt speed by hand: automatic pauses."""
        test = self.pace_test
        if test is not None and test.session is self.sessions.active:
            test.hand_change()

    def pace_mode(self, auto: bool) -> dict[str, Any]:
        """Automatic on (and resumed), or suggestions only."""
        test = self.pace_test
        if test is None or test.session is not self.sessions.active:
            raise RuntimeError("No comfortable speed test is running.")
        test.set_auto(auto)
        return test.live()

    async def apply_pace(self, kph: float) -> dict[str, Any]:
        """The therapist's Apply: the suggested speed, sent to the belt."""
        test = self.pace_test
        if test is None or test.session is not self.sessions.active:
            raise RuntimeError("No comfortable speed test is running.")
        kph = min(kph, SPEED_LIMIT_KPH)
        await self.treadmill.set_speed(kph)
        test.record_apply(kph)
        return test.live()

    # ---- the deck, as the offload loop sees it ---------------------------

    def _deck_reading(self) -> tuple[float, bool] | None:
        """Kilograms on the deck and whether they are holding still.

        None when the scale is not calibrated, which is a refusal rather than a
        guess: without it there is no way to tell how much weight came off, and
        offload is a percentage of something unknown.
        """
        if self.profile is None:
            return None
        weight = self.weighing.weight(self.profile)
        if weight is None:
            return None
        return float(weight["average_kg"]), bool(weight["stable"])

    # ---- treadmill --------------------------------------------------------

    def capabilities(self) -> dict[str, bool]:
        """Which parts of the machine this console can actually drive.

        A session needs the load cells and a calibration, and nothing else. The
        rest of the machine is optional, and some of it does not exist yet, so
        the screens ask here instead of presenting controls for hardware that is
        not fitted.
        """
        return {
            "belt_height": self.height.available,
            "body_weight_support": self.bws.available,
            "treadmill": self.treadmill.available,
            "band": self.band.available,
        }

    def _samples_per_packet(self) -> int:
        """How many samples one packet of this firmware carries."""
        if self.config.protocol is Protocol.LINK:
            return SAMPLES_PER_ADC_PACKET
        return SAMPLES_PER_PACKET

    def _link_layer_status(self) -> dict[str, Any] | None:
        """The link layer's own counters, or None when the board does not use one."""
        link: LinkSession | None = getattr(self.source, "link", None)
        if link is None:
            return None
        return {
            "up": link.initialised,
            "queued": link.queued,
            "write_timeouts": getattr(self.source, "link_write_timeouts", 0),
            # Payloads the link would not take (window full, or the board muted
            # pending an ack). A pump command that does nothing and a refusal
            # here are the same silence otherwise.
            "tx_refused": getattr(self.source, "link_tx_refused", 0),
            "outbound_depth": getattr(self.source, "outbound_depth", 0),
        } | asdict(link.counters)

    def _on_treadmill_event(self, event: TreadmillEvent) -> None:
        """Keeps the gait maths and the belt in step.

        Every speed the operator selects becomes a new condition, which is what
        step and stride length integrate. A stopped belt becomes a condition with
        no speed at all — the treadmill has no such thing as 0 km/h — so lengths
        read "unavailable" for that stretch instead of being computed from a speed
        the deck no longer has.
        """
        session = self.sessions.active
        if session is None or event.kind == "connection" or self._closing_session:
            return
        current = session.conditions[-1]
        speed = current["speed_kph"]
        incline = current.get("incline_percent")
        if event.kind == "belt":
            speed = self.treadmill.target_speed_kph if event.running else None
        elif event.kind == "speed" and event.speed_kph is not None:
            if not self.treadmill.running:
                return  # a target set while the belt is stopped changes nothing under the patient
            speed = event.speed_kph
        elif event.kind == "incline" and event.incline_percent is not None:
            incline = event.incline_percent
        if speed == current["speed_kph"] and incline == current.get("incline_percent"):
            return
        self.sessions.new_condition(
            speed, current["activity"], current["bws_percent"], event.detail, incline
        )

    # ---- calibration and weight ------------------------------------------

    def capture(self) -> Capture | None:
        """The last 2 s averaged per cell, or None before 1 s of data is in."""
        return self.weighing.capture()

    def save_profile(self, profile: CalibrationProfile) -> None:
        self.calibration_store.save(profile)
        self.profile = profile

    def use_defaults(self) -> CalibrationProfile:
        """Selects the defaults file for every calculation. Raises if there is no file."""
        defaults = self.calibration_store.load_defaults()
        if defaults is None:
            raise LookupError("Default values are not present. Set them first.")
        self.save_profile(defaults)
        return defaults

    def save_defaults(self, profile: CalibrationProfile, note: str = "") -> CalibrationProfile:
        saved = self.calibration_store.save_defaults(profile, note)
        if self.profile is not None and self.profile.method == Method.DEFAULTS:
            self.profile = saved  # the defaults are in use, so the new ones take effect now
        return saved

    def clear_profile(self) -> None:
        self.calibration_store.clear()
        self.profile = None

    def firmware_bcd(self) -> str | None:
        value = self.device.get("bcd_device")
        return str(value) if value is not None else None

    def calibration_status(self) -> dict[str, Any]:
        profile = self.profile
        defaults = self.calibration_store.defaults_info()
        if profile is None:
            in_use = "none"
        else:
            in_use = "defaults" if profile.method == Method.DEFAULTS else "custom"
        base = {"in_use": in_use, "defaults": defaults}
        if profile is None:
            message = "No coefficients selected. Weight and loads cannot be shown until you choose some."
            if not defaults["present"]:
                message += " Default values are not present."
            return base | {"status": "missing", "message": message, "active": None}
        board = self.firmware_bcd()
        if profile.firmware_bcd and board and profile.firmware_bcd != board:
            return base | {
                "status": "firmware_mismatch",
                "message": f"These coefficients were made on firmware {profile.firmware_bcd}, but the "
                           f"board reports {board}. A firmware change can rescale the ADC: recalibrate.",
                "active": profile.to_dict(),
            }
        return base | {"status": "ok", "message": "", "active": profile.to_dict()}

    # ---- snapshot for the API and UI ---------------------------------------

    def snapshot(self) -> dict[str, Any]:
        streaming = self.link_state == LinkState.STREAMING
        counters = self.health.counters.as_dict()
        counters["timeouts"] = self._timeouts()
        rate = finite_or_none(self.health.rate.rate_hz)
        age = time.monotonic() - self._last_data if self._last_data else None
        warnings = [w.__dict__ for w in self.health.warnings(streaming)]
        if streaming and (age is None or age > NO_DATA_AFTER_S) and \
                time.monotonic() - self._link_since > NO_DATA_AFTER_S:
            warnings.insert(0, {"code": "no_data",
                                "message": "Connected, but no data is arriving from the board."})
        deck = self.cell_health.report()
        if deck.fault:
            # Ahead of lesser warnings: a dead corner makes every weight wrong,
            # and nothing downstream can tell.
            warnings.insert(0, {"code": "cell_not_responding", "message": deck.fault})
        stats = {s.name: s for s in self.health.channel_stats()}
        channels = []
        for name in CHANNEL_NAMES:
            s = stats.get(name)
            channels.append({
                "name": name,
                "last": s.last if s else None,
                "mean": round(s.mean, 1) if s else None,
                "min": s.minimum if s else None,
                "max": s.maximum if s else None,
                "std": round(s.std, 1) if s else None,
                "noise": round(s.step_noise, 1) if s else None,
            })
        return {
            "deck": deck.as_dict(),
            "app": {"version": __version__, "source": self.source.name,
                    "nominal_rate_hz": self.config.nominal_rate_hz,
                    "protocol": str(self.config.protocol)},
            "link": {"state": str(self.link_state), "detail": self.link_detail,
                     "device": self.device, "segment": self.segment,
                     "since_s": round(time.monotonic() - self._link_since, 1)},
            "stream": {
                "rate_hz": round(rate, 2) if rate is not None else None,
                "packets_per_s": round(rate / self._samples_per_packet(), 2)
                if rate is not None else None,
                "session_rate_hz": _round(self.health.rate.session_rate_hz, 3),
                "elapsed_s": round(self.health.rate.elapsed_s, 1),
                "sample_period_us": round(self.processor.clock.observed_period_us, 2),
                "last_data_age_s": round(age, 2) if age is not None else None,
                "max_queue_depth": self.health.max_queue_depth,
                "counters": counters,
            },
            "channels": channels,
            "capabilities": self.capabilities(),
            "link_layer": self._link_layer_status(),
            "warnings": warnings,
            "recording": self.recorder.status(),
            "calibration": {k: v for k, v in self.calibration_status().items()
                            if k not in ("active", "defaults")}
            | {"method": self.profile.method if self.profile else None},
            "weight": self.weighing.weight(self.profile) if self.profile is not None else None,
            "capture_ready": self.weighing.ready,
            "simulator": getattr(self.source, "mode", None),
            "treadmill": self.treadmill_snapshot(),
            "band": self.band_snapshot(),
            "height": self.height.snapshot(),
            "bws": self.bws.snapshot(),
            "session": self.sessions.active.live() if self.sessions.active is not None else None,
        }


def _round(value: float | None, digits: int) -> float | None:
    value = finite_or_none(value)
    return round(value, digits) if value is not None else None
