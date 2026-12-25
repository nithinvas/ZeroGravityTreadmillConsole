"""The wrist band: stay connected to the registered band, and keep it measuring.

What it does, once a second for the life of the console:

1. **Connect** to the band registered on the Service screen, and only to that one
   — a clinic with two machines must never read the other patient's band. With
   no band registered it does nothing at all. Retries back off to once a minute,
   like the treadmill.
2. **Keep the link open.** The band hangs up on a host that stays quiet for about
   20 s, so every 5 s the console asks for a real-time snapshot, which also
   brings the skin temperature.
3. **Notice the band being worn.** A heart rate or SpO2 reading is the proof:
   the band's optical sensor only gives one on skin. Skin temperature is a
   quicker hint, but only a hint -- 31-35 °C on one wrist, yet the first rig's
   band read 27.5 °C on a real wrist, inside the 26-28 °C of a table. So a warm
   reading counts as worn, and a cool one counts as off only while no reading
   has arrived for a minute.
4. **Measure while worn.** Heart rate and SpO2 only flow during a measurement,
   and each only during its own kind: a heart-rate measurement gives heart rate,
   an SpO2 one gives SpO2. During an SpO2 measurement the heart-rate byte keeps
   the last heart rate the band had, unchanged, which looks like a reading and
   is not (found on the rig, 12 Dec 2026: on 11 Dec that leftover was taken for
   a live heart rate). So the two alternate, HR_MEASURE_S of heart rate then
   SPO2_MEASURE_S of SpO2, with a stop between, and each value is taken only
   from its own measurement.
   When the band does not look worn, a short check runs every few minutes
   instead -- otherwise a cool band would never get the chance to prove it is
   on. During a session it measures throughout, whatever the temperature.
5. **During a session: heart rate every second.** The band's exercise mode
   ("Walk") sends a heart rate every second for as long as it runs, while the
   console sends it a heartbeat every second. SpO2 cannot be measured at the
   same time (JCVital, 23 Dec 2026), and a wrist SpO2 taken while walking is
   not reliable, so SpO2 is measured once, at rest, while the patient is set
   up (`request_spo2`), and not during the session. A band that sends nothing
   in exercise mode falls back to heart-rate measurements in turns.

Readings are kept with the time they arrived. They age out after two minutes:
a heart rate from five minutes ago is shown as no reading, not as the current one.
"""

from __future__ import annotations

import asyncio
import collections
import contextlib
import logging
import time
from collections.abc import Callable
from enum import StrEnum
from typing import Any

from treadmill.band import protocol as p
from treadmill.band.link import BandLink, BandUnavailable
from treadmill.logs import get_logger, log_event

log = get_logger("band")

RETRY_DELAYS_S = (2.0, 5.0, 10.0, 20.0, 30.0, 60.0)
WATCH_INTERVAL_S = 1.0
#: The band drops a host that sends nothing for ~20 s.
KEEPALIVE_S = 5.0
BATTERY_EVERY_S = 60.0
#: The two measurements take turns: heart rate this long, then SpO2 this long.
#: Each gives its first reading ~10-15 s in. Heart rate gets the longer turn:
#: it changes with walking, SpO2 hardly does.
HR_MEASURE_S = 90
#: JCVital's minimum for an SpO2 measurement (23 Dec 2026). 45 s before.
SPO2_MEASURE_S = 60
#: An SpO2 reading is shown for this long: the onboarding's resting reading
#: has to last until Start.
SPO2_EXPIRE_S = 10 * 60
#: An SpO2 asked for (the onboarding opened) is still wanted for this long.
SPO2_REQUEST_S = 10 * 60
#: An SpO2 this recent needs no new one when the onboarding asks.
SPO2_FRESH_S = 120
#: Heart rate pauses while SpO2 is measured; it counts as held, not old, until
#: this long after the SpO2 measurement ends (time for the band to start again).
HR_HELD_AFTER_SPO2_S = 30
#: In exercise mode the band expects a heartbeat from the host every second.
EXERCISE_HEARTBEAT_S = 1.0
#: Exercise mode with no packet from the band for this long has stopped working.
EXERCISE_SILENT_S = 30.0
#: The band's exercise mode refused this many times in a row: alternate instead.
EXERCISE_MAX_REFUSALS = 2
#: The pause between one measurement ending and the next starting.
MEASURE_GAP_S = 3.0
#: Skin temperature that means "on a wrist", with a gap so it does not flicker.
WORN_FROM_C = 30.0
OFF_BELOW_C = 29.0
#: After a heart rate or SpO2, a cool temperature does not count as "off" for
#: this long. Covers the ~10 s gap while one measurement hands over to the next.
READINGS_HOLD_S = 60.0
#: Off the wrist (as far as the temperature says), a check measurement this long...
PROBE_S = 30.0
#: ...every this often. A heart rate comes ~10-15 s into a measurement on skin.
PROBE_EVERY_S = 180.0
#: A heart rate in the first seconds of a heart-rate measurement is a leftover:
#: a real one takes ~12 s to come.
HR_IGNORE_FIRST_S = 5.0
#: A reading older than this is no reading.
EXPIRE_S = 120.0
#: Worn this long with no heart rate or SpO2 is a fault worth a warning: the
#: band is loose, or the sensor cannot see the skin. Normally a reading comes
#: ~10-15 s into each measurement.
NO_DATA_AFTER_S = 60.0
SCAN_TIMEOUT_S = 8.0
MAX_LOG = 100


class BandState(StrEnum):
    NOT_REGISTERED = "not_registered"
    IDLE = "idle"
    CONNECTING = "connecting"
    READY = "ready"
    FAILED = "failed"


class BandError(RuntimeError):
    """Meant for the operator."""


class _Reading:
    __slots__ = ("at", "value")

    def __init__(self) -> None:
        self.value: float | None = None
        self.at: float | None = None

    def set(self, value: float | None, now: float) -> None:
        if value is not None:
            self.value, self.at = value, now

    def clear(self) -> None:
        self.value = self.at = None

    def age(self, now: float) -> float | None:
        return None if self.at is None else max(0.0, now - self.at)

    def current(self, now: float, expire_s: float = EXPIRE_S) -> float | None:
        age = self.age(now)
        return self.value if age is not None and age <= expire_s else None


class BandController:
    def __init__(self, link: BandLink | None, *, clock: Callable[[], float] = time.monotonic) -> None:
        self.link = link
        self.clock = clock
        self.state = BandState.IDLE
        self.detail = ""
        self.device_name = ""
        self.auto_connect = True
        self.link_lost = False
        self.battery_percent: int | None = None
        #: True on a wrist, False off it, None until the first temperature.
        self.worn: bool | None = None
        self.heart_rate = _Reading()
        self.spo2 = _Reading()
        self.skin_temp = _Reading()
        self.steps: int | None = None
        #: When the band last went onto a wrist, while it is on one.
        self._worn_since: float | None = None
        #: The link dropped while somebody was wearing the band.
        self.lost_while_worn = False
        self.log: list[dict[str, Any]] = []
        #: The last few packets as they came, for diagnosing a band that sends
        #: something other than what the parser expects.
        self.recent_packets: collections.deque[dict[str, Any]] = collections.deque(maxlen=6)
        self._measuring_until: float | None = None
        #: The running measurement is a short check, not a full one.
        self._probing = False
        #: When the last heart rate or SpO2 arrived.
        self._last_reading_at: float | None = None
        #: Readings came while the temperature said "off": for this wearer the
        #: temperature cannot tell on from off, so only readings stopping can.
        self._reads_cool = False
        self._next_probe_at = 0.0
        #: A session is running: measure throughout. The console sets this.
        self.session_active = False
        self._next_measure_at = 0.0
        self._measure_started = 0.0
        #: The measurement running now, and the one to start next.
        self._kind: p.Measurement | None = None
        self._next_kind = p.Measurement.HEART_RATE
        # Exercise mode, during a session.
        #: The band is in exercise mode, as far as the console knows.
        self._exercise = False
        self._exercise_started = 0.0
        #: When the last exercise packet came (heart rate or not).
        self._exercise_heard_at: float | None = None
        #: An exercise packet has come on this connection: the band supports it.
        self._exercise_works = False
        #: The band does not do exercise mode: alternate measurements instead.
        self._exercise_failed = False
        self._exercise_refusals = 0
        self._awaiting_exercise_reply = False
        #: The band refused to start: end whatever mode it is in before trying again.
        self._pending_end = False
        self._next_heartbeat_at = 0.0
        #: SpO2 was asked for (the onboarding opened): measure it next, when worn.
        self._spo2_requested_at: float | None = None
        #: When the last SpO2 measurement ended: heart rate was paused for it.
        self._spo2_ended_at: float | None = None
        #: The band said it was taken off (0x86): temperature alone does not undo that.
        self._removed_at: float | None = None
        #: The band reported movement during a measurement ("keep still").
        self._moving_at: float | None = None
        self._next_keepalive_at = 0.0
        self._next_battery_at = 0.0
        self._attempt = 0
        self._next_attempt_at = 0.0
        self._connect_lock = asyncio.Lock()
        self._scan_lock = asyncio.Lock()
        self._update_idle_state()

    # ---- state ------------------------------------------------------------

    @property
    def available(self) -> bool:
        return self.link is not None

    @property
    def registered(self) -> bool:
        return self.link is not None and bool(self.link.address)

    @property
    def ready(self) -> bool:
        return self.state is BandState.READY and self.link is not None and self.link.connected

    @property
    def measuring(self) -> bool:
        return self._measuring_until is not None or self._exercise

    def request_spo2(self) -> bool:
        """SpO2 first: the onboarding has opened, so the session starts with one.

        Returns False when a recent SpO2 makes a new one unnecessary.
        """
        now = self.clock()
        age = self.spo2.age(now)
        if (age is not None and age < SPO2_FRESH_S) or self._kind == p.Measurement.SPO2:
            return False
        self._spo2_requested_at = now
        return True

    def _spo2_wanted(self, now: float) -> bool:
        at = self._spo2_requested_at
        return at is not None and now - at < SPO2_REQUEST_S

    @property
    def continuous_hr(self) -> bool:
        """Heart rate comes every second (exercise mode), not in turns."""
        return self._exercise and self._exercise_works

    @property
    def retry_in_s(self) -> int | None:
        if (not self.registered or not self.auto_connect or self.ready
                or self._connect_lock.locked()):
            return None
        return max(0, round(self._next_attempt_at - self.clock()))

    def vitals(self) -> dict[str, Any]:
        """The readings, as the session and the Operation tab use them."""
        now = self.clock()

        def age(r: _Reading, expire_s: float = EXPIRE_S) -> float | None:
            a = r.age(now)
            return None if a is None or a > expire_s else round(a, 1)

        hr, spo2, temp = (self.heart_rate.current(now), self.spo2.current(now, SPO2_EXPIRE_S),
                          self.skin_temp.current(now))
        no_data = False
        if self.ready and self.worn and self._worn_since is not None:
            heard = max(self.heart_rate.at or 0.0, self.spo2.at or 0.0, self._worn_since)
            no_data = now - heard > NO_DATA_AFTER_S
        if self.worn is False:
            # Off the wrist, the last pulse belongs to whoever wore it before:
            # it is not this moment's reading, however recent.
            hr = spo2 = None
        return {
            "registered": self.registered,
            "connected": self.ready,
            "worn": self.worn if self.ready else None,
            "measuring": self.measuring and self.ready,
            #: Worn, but no heart rate or SpO2 for a minute: the one band fault
            #: the screens warn about while connected.
            "no_data": no_data,
            "heart_rate_bpm": None if hr is None else int(hr),
            "heart_rate_age_s": None if hr is None else age(self.heart_rate),
            "spo2_percent": None if spo2 is None else int(spo2),
            "spo2_age_s": None if spo2 is None else age(self.spo2, SPO2_EXPIRE_S),
            #: Heart rate every second (exercise mode), not in turns.
            "continuous_hr": self.continuous_hr and self.ready,
            #: An SpO2 measurement is running now.
            "spo2_measuring": self.ready and self._kind == p.Measurement.SPO2,
            #: Heart rate is paused for SpO2 (the band cannot do both): its last
            #: value stands for now and is not out of date.
            "heart_rate_held": self.ready and (
                self._kind == p.Measurement.SPO2
                or (self._spo2_ended_at is not None and now - self._spo2_ended_at < HR_HELD_AFTER_SPO2_S)),
            #: The band saw movement during a measurement in the last 30 s.
            "moving": (self.ready and self._moving_at is not None and now - self._moving_at < 30),
            "skin_temp_c": temp,
            "skin_temp_age_s": age(self.skin_temp),
        }

    def snapshot(self) -> dict[str, Any]:
        return {
            "available": self.available,
            "backend": self.link.name if self.link is not None else None,
            "state": str(self.state),
            "detail": self.detail,
            "device_name": self.device_name,
            "address": getattr(self.link, "address", None),
            "connected_address": getattr(self.link, "connected_address", None) if self.ready else None,
            "auto_connect": self.auto_connect,
            "link_lost": self.link_lost,
            "lost_while_worn": self.link_lost and self.lost_while_worn,
            "retry_in_s": self.retry_in_s,
            "scanning": self._scan_lock.locked(),
            "battery_percent": self.battery_percent if self.ready else None,
            "steps": self.steps if self.ready else None,
            "recent_packets": list(self.recent_packets),
        } | self.vitals()

    def recent_log(self, limit: int = 40) -> list[dict[str, Any]]:
        return self.log[-limit:]

    def _note(self, text: str, level: str = "info") -> None:
        self.log.append({"at": round(time.time(), 3), "level": level, "text": text})
        del self.log[:-MAX_LOG]

    def _update_idle_state(self) -> None:
        if self.link is None:
            self.state, self.detail = BandState.IDLE, "This console has no band support"
        elif not self.registered:
            self.state, self.detail = BandState.NOT_REGISTERED, "No band registered to this console"
        elif not self.auto_connect:
            self.state, self.detail = BandState.IDLE, "Disconnected"

    # ---- connecting -------------------------------------------------------

    async def connect(self, *, by_operator: bool = True) -> dict[str, Any]:
        if by_operator:
            self.auto_connect = True
            self._attempt = 0
            self._next_attempt_at = 0.0
        if self.link is None:
            raise BandError("This console was started without band support (--band none).")
        if not self.registered:
            raise BandError("Register a band first: Scan, then choose the band.")
        if self.ready:
            return self.snapshot()
        if self._connect_lock.locked():
            raise BandError("A connection attempt is already running.")
        if self._scan_lock.locked():
            raise BandError("A scan is running. Try again when it finishes.")
        async with self._connect_lock:
            await self._drop_link()
            self.state, self.detail = BandState.CONNECTING, "Looking for the band"
            quiet = not by_operator and self._attempt > 0
            try:
                name = await self.link.connect(self._on_packet)
            except (BandUnavailable, TimeoutError, ConnectionError, OSError) as error:
                reason = str(error) or error.__class__.__name__
                self.state, self.detail = BandState.FAILED, reason
                self._note(reason, "error")
                log_event(log, logging.DEBUG if quiet else logging.WARNING, "band.connect_failed",
                          reason)
                return self.snapshot()
            self.device_name = name
            was_lost, self.link_lost = self.link_lost, False
            self.lost_while_worn = False
            self._attempt = 0
            self.state, self.detail = BandState.READY, f"Connected to {name}"
            self._note(f"Reconnected to {name}" if was_lost else f"Connected to {name}")
            log_event(log, logging.INFO, "band.connected", f"Connected to {name}",
                      device=name, reconnect=was_lost)
            # The band's own on/off-wrist detection, reported during measurements.
            await self._send(p.wear_detection(True))
            now = self.clock()
            self._next_keepalive_at = now        # a snapshot straight away: is it worn?
            self._next_battery_at = now
            self._next_measure_at = now
            self._next_probe_at = now
            await self._service(now)
            return self.snapshot()

    async def disconnect(self) -> dict[str, Any]:
        """An operator's Disconnect: stays disconnected until Connect."""
        self.auto_connect = False
        self.link_lost = False
        await self._end_exercise()
        await self._stop_measuring()
        await self._drop_link()
        self._update_idle_state()
        self._note("Disconnected")
        return self.snapshot()

    def _reset_cycle(self) -> None:
        """Forgets every measurement and mode: the band is a new connection."""
        self._measuring_until = None
        self._probing = False
        self._kind = None
        self._next_kind = p.Measurement.HEART_RATE
        self._last_reading_at = None
        self._reads_cool = False
        self._exercise = False
        self._exercise_heard_at = None
        self._exercise_works = False
        self._exercise_failed = False
        self._exercise_refusals = 0
        self._awaiting_exercise_reply = False
        self._pending_end = False
        self._removed_at = None
        self._moving_at = None
        self._spo2_ended_at = None

    async def _drop_link(self) -> None:
        self._reset_cycle()
        self.worn = None
        self._worn_since = None
        if self.link is not None:
            with contextlib.suppress(Exception):
                await self.link.disconnect()

    # ---- the watchdog -----------------------------------------------------

    async def keep_connected(self) -> None:
        if self.link is None:
            return
        while True:
            try:
                await self.watch_once()
            except Exception as error:  # must outlive any one failure
                log_event(log, logging.WARNING, "band.watchdog_failed", f"Band watchdog: {error}")
            await asyncio.sleep(WATCH_INTERVAL_S)

    async def watch_once(self) -> None:
        if self.link is None:
            return
        if self.state is BandState.READY and not self.link.connected:
            self._lost()
        if self.ready:
            await self._service(self.clock())
            return
        if (not self.registered or not self.auto_connect or self._connect_lock.locked()
                or self._scan_lock.locked() or self.clock() < self._next_attempt_at):
            if not self.registered or not self.auto_connect:
                self._update_idle_state()
            return
        await self.connect(by_operator=False)
        if not self.ready:
            delay = RETRY_DELAYS_S[min(self._attempt, len(RETRY_DELAYS_S) - 1)]
            self._attempt += 1
            self._next_attempt_at = self.clock() + delay

    def _lost(self) -> None:
        self._reset_cycle()
        self.lost_while_worn = bool(self.worn)
        self.worn = None
        self._worn_since = None
        self.link_lost = True
        self._attempt = 0
        self._next_attempt_at = self.clock() + RETRY_DELAYS_S[0]
        self.state, self.detail = BandState.FAILED, "The band connection was lost; reconnecting…"
        self._note(self.detail, "error")
        log_event(log, logging.WARNING, "band.link_lost", self.detail)

    async def _service(self, now: float) -> None:
        """Keep-alive, battery, and the measurement cycle."""
        if now >= self._next_keepalive_at:
            self._next_keepalive_at = now + KEEPALIVE_S
            await self._send(p.real_time(True))
        if now >= self._next_battery_at:
            self._next_battery_at = now + BATTERY_EVERY_S
            await self._send(p.battery())

        if self.session_active and not self._exercise_failed:
            await self._session_cycle(now)
            return
        if self._exercise:
            # The session ended (or exercise mode failed): back to the usual cycle.
            await self._end_exercise()
            if self._kind == p.Measurement.SPO2:
                await self._stop_measuring()
            self._next_measure_at = now + MEASURE_GAP_S
            return

        full = bool(self.worn) or self.session_active
        if (self._measuring_until is not None and full and self._spo2_wanted(now)
                and self._kind != p.Measurement.SPO2 and not self.session_active):
            # SpO2 was asked for: this heart-rate turn makes way for it.
            await self._stop_measuring()
            self._next_kind = p.Measurement.SPO2
            self._next_measure_at = now + MEASURE_GAP_S
            return
        if self._measuring_until is not None:
            if self._probing and full:
                # The check found the band on (or a session began): carry on as
                # a full measurement. The band was asked for the full length already.
                self._probing = False
                self._measuring_until = self._measure_started + _length(self._kind) + 2.0
            if not full and not self._probing:
                await self._stop_measuring()
                self._note("Band taken off: measuring stopped")
                self._next_probe_at = now + PROBE_EVERY_S
            elif now >= self._measuring_until:
                if self._probing:
                    self._next_probe_at = now + PROBE_EVERY_S
                else:
                    self._next_measure_at = now + MEASURE_GAP_S
                    self._next_kind = (p.Measurement.SPO2 if self._kind == p.Measurement.HEART_RATE
                                       else p.Measurement.HEART_RATE)
                await self._stop_measuring()
        elif now >= (self._next_measure_at if full else self._next_probe_at):
            # A check is a heart-rate measurement: its first reading comes soonest.
            kind = self._next_kind if full else p.Measurement.HEART_RATE
            if self.session_active:
                kind = p.Measurement.HEART_RATE     # (no exercise mode) SpO2 is for the onboarding
            elif full and self._spo2_wanted(now):
                kind = p.Measurement.SPO2
            if kind == p.Measurement.SPO2:
                self._spo2_requested_at = None
            await self._send(p.measure(kind, _length(kind), start=True))
            self._kind = kind
            self._measure_started = now
            self._probing = not full
            self._measuring_until = now + (PROBE_S if self._probing else _length(kind) + 2.0)

    # ---- the session cycle: exercise mode, with SpO2 now and then ----------

    async def _session_cycle(self, now: float) -> None:
        if not self._exercise:
            if self._measuring_until is not None:
                if (self._kind == p.Measurement.SPO2 and not self._probing
                        and now < self._measuring_until):
                    return          # the onboarding's SpO2: let it finish first
                # A check or turn from before the session: stop it first.
                await self._stop_measuring()
                self._next_measure_at = now + MEASURE_GAP_S
                return
            if self._pending_end:
                self._pending_end = False
                await self._send(p.exercise(p.ExerciseAction.END))
                self._next_measure_at = now + MEASURE_GAP_S
                return
            if now < self._next_measure_at:
                return
            await self._start_exercise(now)
            self._spo2_requested_at = None      # SpO2 is for the onboarding, not the session
            return

        if now >= self._next_heartbeat_at:
            self._next_heartbeat_at = now + EXERCISE_HEARTBEAT_S
            await self._send(p.exercise_heartbeat())

        silent_since = self._exercise_heard_at or self._exercise_started
        if now - silent_since > EXERCISE_SILENT_S:
            if not self._exercise_works:
                self._note("The band sends no heart rate in exercise mode: measuring in turns", "warning")
                log_event(log, logging.WARNING, "band.exercise_unsupported",
                          "No exercise-mode packets; falling back to alternating measurements")
                self._exercise_failed = True
                await self._end_exercise()
                self._next_measure_at = now + MEASURE_GAP_S
            else:
                self._note("Exercise mode went quiet: restarting it", "warning")
                await self._end_exercise()
                self._next_measure_at = now + MEASURE_GAP_S
            return

    async def _start_exercise(self, now: float) -> None:
        self._exercise = True
        self._exercise_started = now
        self._exercise_heard_at = None
        self._awaiting_exercise_reply = True
        self._next_heartbeat_at = now + EXERCISE_HEARTBEAT_S
        await self._send(p.exercise(p.ExerciseAction.START))

    async def _end_exercise(self) -> None:
        if not self._exercise:
            return
        self._exercise = False
        self._awaiting_exercise_reply = False
        await self._send(p.exercise(p.ExerciseAction.END))

    async def _stop_measuring(self) -> None:
        if self._measuring_until is None:
            return
        kind = self._kind or p.Measurement.HEART_RATE
        if kind == p.Measurement.SPO2:
            self._spo2_ended_at = self.clock()
        self._measuring_until = None
        self._probing = False
        self._kind = None
        # The band will not start the next measurement until this one is stopped.
        await self._send(p.measure(kind, _length(kind), start=False))

    async def _send(self, payload: bytes) -> None:
        if self.link is None or not self.link.connected:
            return
        try:
            await self.link.write(payload)
        except (TimeoutError, ConnectionError, OSError) as error:
            log_event(log, logging.DEBUG, "band.write_failed", f"Write to the band failed: {error}")

    def _on_packet(self, packet: bytes) -> None:
        reply = p.parse(packet)
        now = self.clock()
        self.recent_packets.append({"at": round(time.time(), 2), "hex": packet.hex(" ")})
        if isinstance(reply, p.RealTime):
            self.steps = reply.steps
            # Each value only from its own measurement: outside it the band
            # repeats its last one, which is not a reading.
            hr = (reply.heart_rate_bpm if self._kind == p.Measurement.HEART_RATE
                  and now - self._measure_started >= HR_IGNORE_FIRST_S else None)
            spo2 = reply.spo2_percent if self._kind == p.Measurement.SPO2 else None
            self.heart_rate.set(hr, now)
            self.spo2.set(spo2, now)
            self.skin_temp.set(reply.skin_temp_c, now)
            was = self.worn
            removed = self._removed_at is not None and now - self._removed_at < READINGS_HOLD_S
            if hr is not None or spo2 is not None:
                self.worn = True
                self._removed_at = None
                self._last_reading_at = now
                if reply.skin_temp_c is not None:
                    self._reads_cool = reply.skin_temp_c < WORN_FROM_C
            elif reply.skin_temp_c is not None:
                recent = (self._reads_cool and self._last_reading_at is not None
                          and now - self._last_reading_at < READINGS_HOLD_S)
                if reply.skin_temp_c >= WORN_FROM_C and not removed:
                    # (A band just taken off is still warm: the band's own word wins.)
                    self.worn = True
                elif reply.skin_temp_c < OFF_BELOW_C and not recent:
                    self.worn = False
            if self.worn and self._worn_since is None:
                self._worn_since = now
            elif not self.worn:
                self._worn_since = None
            if was is not None and was != self.worn:
                self._note("Band put on" if self.worn else "Band taken off")
        elif isinstance(reply, p.Battery):
            self.battery_percent = reply.percent
        elif isinstance(reply, p.ExerciseData):
            self._on_exercise_data(reply, now)
        elif isinstance(reply, p.ExerciseEnded):
            if self._exercise:
                self._exercise = False          # the session cycle starts it again
                self._note("The band ended its exercise mode" + (" (too few steps)" if reply.auto else ""))
        elif isinstance(reply, p.ExercisePrompt):
            pass        # "few steps: end the walk?" -- the walk goes on; the session decides
        elif isinstance(reply, p.ExerciseReply):
            if self._awaiting_exercise_reply:
                self._awaiting_exercise_reply = False
                if reply.ok:
                    self._exercise_refusals = 0
                elif self._exercise:
                    # Usually a mode still running from before: end it, then start again.
                    self._exercise_refusals += 1
                    self._exercise = False
                    self._next_measure_at = now + MEASURE_GAP_S
                    if self._exercise_refusals >= EXERCISE_MAX_REFUSALS:
                        self._exercise_failed = True
                        self._note("The band refused exercise mode: measuring in turns", "warning")
                    self._pending_end = True
        elif isinstance(reply, p.WearReply):
            if reply.event == p.WearEvent.MOVING:
                self._moving_at = now
            elif reply.event == p.WearEvent.CHANGED and reply.worn is not None:
                was = self.worn
                self.worn = reply.worn
                self._removed_at = None if reply.worn else now
                if reply.worn:
                    # As good as a reading: the cool-skin rule must not undo it.
                    self._last_reading_at = now
                    temp = self.skin_temp.value
                    self._reads_cool = self._reads_cool or (temp is not None and temp < WORN_FROM_C)
                if reply.worn and self._worn_since is None:
                    self._worn_since = now
                elif not reply.worn:
                    self._worn_since = None
                if was is not None and was != self.worn:
                    self._note("Band put on" if self.worn else "Band taken off")

    def _on_exercise_data(self, reply: p.ExerciseData, now: float) -> None:
        self._exercise_heard_at = now
        self._exercise_works = True
        if reply.steps is not None:
            self.steps = reply.steps
        if (reply.heart_rate_bpm is None or not self._exercise
                or self._kind == p.Measurement.SPO2           # may be a held value
                or now - self._exercise_started < HR_IGNORE_FIRST_S):
            return
        self.heart_rate.set(reply.heart_rate_bpm, now)
        self._last_reading_at = now
        if not self.worn:
            if self.worn is not None:
                self._note("Band put on")
            self.worn = True
            self._removed_at = None
        if self._worn_since is None:
            self._worn_since = now

    # ---- registering the band --------------------------------------------

    async def scan(self) -> list[dict[str, Any]]:
        if self.link is None:
            raise BandError("This console was started without band support.")
        if self._scan_lock.locked():
            raise BandError("A scan is already running.")
        if self._connect_lock.locked():
            raise BandError("A connection attempt is running. Try again in a few seconds.")
        async with self._scan_lock:
            try:
                found = await self.link.scan(SCAN_TIMEOUT_S)
            except BandUnavailable as error:
                raise BandError(str(error)) from error
        rows = [f.as_dict() for f in found]
        connected = getattr(self.link, "connected_address", None) if self.ready else None
        if connected and all(r["address"] != connected for r in rows):
            # A connected band stops advertising: list it anyway.
            rows.insert(0, {"name": self.device_name or connected, "address": connected, "rssi": None})
        for row in rows:
            row["registered"] = row["address"] == self.link.address
            row["connected"] = row["address"] == connected
        self._note(f"Found {len(rows)} band{'s' if len(rows) != 1 else ''}")
        return rows

    async def register(self, address: str | None) -> dict[str, Any]:
        """Makes `address` this console's band (None: no band), and connects to it."""
        if self.link is None:
            raise BandError("This console was started without band support.")
        if self.link.address != address:
            await self._stop_measuring()
            await self._drop_link()
            self.heart_rate.clear()
            self.spo2.clear()
            self.skin_temp.clear()
            self.battery_percent = None
            self.device_name = ""
        self.link.address = address
        self.auto_connect = True
        self.link_lost = False
        self._attempt = 0
        self._next_attempt_at = 0.0
        if address:
            self.state, self.detail = BandState.IDLE, "Band registered; connecting"
            self._note(f"Band registered: {address}")
        else:
            self._update_idle_state()
            self._note("Band unregistered")
        return self.snapshot()

    async def close(self) -> None:
        await self._stop_measuring()
        await self._drop_link()


def _length(kind: p.Measurement | None) -> int:
    return SPO2_MEASURE_S if kind == p.Measurement.SPO2 else HR_MEASURE_S
