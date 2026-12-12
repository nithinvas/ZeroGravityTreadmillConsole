"""The wrist band: stay connected to the registered band, and keep it measuring.

What it does, once a second for the life of the console:

1. **Connect** to the band registered on the Service screen, and only to that one
   — a clinic with two machines must never read the other patient's band. With
   no band registered it does nothing at all. Retries back off to once a minute,
   like the treadmill.
2. **Keep the link open.** The band hangs up on a host that stays quiet for about
   20 s, so every 5 s the console asks for a real-time snapshot, which also
   brings the skin temperature.
3. **Notice the band being worn**, from skin temperature: on a wrist it reads
   31-35 °C, on a table 26-28 °C. A heart rate or SpO2 reading also counts.
4. **Measure while worn.** Heart rate and SpO2 only flow during a measurement,
   so one SpO2 measurement (which reports heart rate too) runs after another.
   Off the wrist nothing runs, which spares the band's battery.

Readings are kept with the time they arrived. They age out after two minutes:
a heart rate from five minutes ago is shown as no reading, not as the current one.
"""

from __future__ import annotations

import asyncio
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
#: One measurement's length. Long, because the first readings of each take
#: 10 s (SpO2) and 35 s (heart rate) to come.
MEASURE_S = 300
#: The pause between one measurement ending and the next starting.
MEASURE_GAP_S = 3.0
#: Skin temperature that means "on a wrist", with a gap so it does not flicker.
WORN_FROM_C = 30.0
OFF_BELOW_C = 29.0
#: A reading older than this is no reading.
EXPIRE_S = 120.0
#: Worn this long with no heart rate or SpO2 is a fault worth a warning: the
#: band is loose, or the sensor cannot see the skin. Normally SpO2 comes after
#: ~10 s and heart rate after ~35 s of each measurement.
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

    def current(self, now: float) -> float | None:
        age = self.age(now)
        return self.value if age is not None and age <= EXPIRE_S else None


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
        self._measuring_until: float | None = None
        self._next_measure_at = 0.0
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
        return self._measuring_until is not None

    @property
    def retry_in_s(self) -> int | None:
        if (not self.registered or not self.auto_connect or self.ready
                or self._connect_lock.locked()):
            return None
        return max(0, round(self._next_attempt_at - self.clock()))

    def vitals(self) -> dict[str, Any]:
        """The readings, as the session and the Operation tab use them."""
        now = self.clock()

        def age(r: _Reading) -> float | None:
            a = r.age(now)
            return None if a is None or a > EXPIRE_S else round(a, 1)

        hr, spo2, temp = (self.heart_rate.current(now), self.spo2.current(now),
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
            "spo2_age_s": None if spo2 is None else age(self.spo2),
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
            now = self.clock()
            self._next_keepalive_at = now        # a snapshot straight away: is it worn?
            self._next_battery_at = now
            self._next_measure_at = now
            await self._service(now)
            return self.snapshot()

    async def disconnect(self) -> dict[str, Any]:
        """An operator's Disconnect: stays disconnected until Connect."""
        self.auto_connect = False
        self.link_lost = False
        await self._stop_measuring()
        await self._drop_link()
        self._update_idle_state()
        self._note("Disconnected")
        return self.snapshot()

    async def _drop_link(self) -> None:
        self._measuring_until = None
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
        self._measuring_until = None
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

        if self._measuring_until is not None:
            if not self.worn:
                await self._stop_measuring()
                self._note("Band taken off: measuring stopped")
            elif now >= self._measuring_until:
                await self._stop_measuring()
                self._next_measure_at = now + MEASURE_GAP_S
        elif self.worn and now >= self._next_measure_at:
            await self._send(p.measure(p.Measurement.SPO2, MEASURE_S, start=True))
            self._measuring_until = now + MEASURE_S + 2.0

    async def _stop_measuring(self) -> None:
        if self._measuring_until is None:
            return
        self._measuring_until = None
        # The band will not start the next measurement until this one is stopped.
        await self._send(p.measure(p.Measurement.SPO2, MEASURE_S, start=False))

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
        if isinstance(reply, p.RealTime):
            self.steps = reply.steps
            self.heart_rate.set(reply.heart_rate_bpm, now)
            self.spo2.set(reply.spo2_percent, now)
            self.skin_temp.set(reply.skin_temp_c, now)
            was = self.worn
            if reply.heart_rate_bpm is not None or reply.spo2_percent is not None:
                self.worn = True
            elif reply.skin_temp_c is not None:
                if reply.skin_temp_c >= WORN_FROM_C:
                    self.worn = True
                elif reply.skin_temp_c < OFF_BELOW_C:
                    self.worn = False
            if self.worn and self._worn_since is None:
                self._worn_since = now
            elif not self.worn:
                self._worn_since = None
            if was is not None and was != self.worn:
                self._note("Band put on" if self.worn else "Band taken off")
        elif isinstance(reply, p.Battery):
            self.battery_percent = reply.percent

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
