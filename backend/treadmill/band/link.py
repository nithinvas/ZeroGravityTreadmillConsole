"""The band's transport contract, the real Bluetooth link, and a simulated band.

Same split as the treadmill (`treadmill.belt.link`): the controller never imports
bleak, so the whole flow runs and is tested on a machine with no band in range.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import random
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Protocol

from treadmill.band import protocol as p
from treadmill.logs import get_logger, log_event

if TYPE_CHECKING:
    from bleak import BleakClient

log = get_logger("band")

OnPacket = Callable[[bytes], None]
CONNECT_TIMEOUT_S = 20.0
FIND_TIMEOUT_S = 10.0


@dataclass(frozen=True, slots=True)
class FoundBand:
    name: str
    address: str
    rssi: int | None = None

    def as_dict(self) -> dict[str, object]:
        return {"name": self.name, "address": self.address, "rssi": self.rssi}


class BandUnavailable(Exception):
    """Nothing to talk to: band off, out of range, held by a phone, or no Bluetooth."""


class BandLink(Protocol):
    name: str
    #: The one band this console may connect to. None: no band registered.
    address: str | None
    connected_address: str | None

    async def connect(self, on_packet: OnPacket) -> str: ...

    async def write(self, payload: bytes) -> None: ...

    async def disconnect(self) -> None: ...

    async def scan(self, timeout_s: float) -> list[FoundBand]: ...

    @property
    def connected(self) -> bool: ...


def looks_like_band(name: str | None) -> bool:
    return bool(name) and any(str(name).upper().startswith(x) for x in p.NAME_PREFIXES)


class BleBandLink:
    """The band over bleak: BlueZ on the mini PC, CoreBluetooth on a Mac."""

    name = "ble"

    def __init__(self, address: str | None = None) -> None:
        self.address = address
        self.connected_address: str | None = None
        self._client: BleakClient | None = None

    @property
    def connected(self) -> bool:
        return self._client is not None and self._client.is_connected

    async def connect(self, on_packet: OnPacket) -> str:
        if not self.address:
            raise BandUnavailable("No band is registered to this console.")
        try:
            from bleak import BleakClient, BleakScanner
            from bleak.exc import BleakError
        except ImportError as error:  # pragma: no cover - depends on the host
            raise BandUnavailable("The Bluetooth library is not installed on this machine.") from error

        device = await BleakScanner.find_device_by_address(self.address, timeout=FIND_TIMEOUT_S)
        if device is None:
            raise BandUnavailable(
                "The band was not found. Check it is charged, within a few metres, and that "
                "no phone app is connected to it.")
        label = getattr(device, "name", None) or self.address
        client = BleakClient(device, timeout=CONNECT_TIMEOUT_S)
        try:
            await client.connect()
        except BleakError as error:
            raise ConnectionError(f"Could not connect to {label}: {error}") from error
        except OSError as error:  # pragma: no cover - radio off, permission denied
            raise BandUnavailable(f"The Bluetooth radio refused the connection: {error}") from error
        if client.services.get_service(p.SERVICE) is None:
            await client.disconnect()
            raise ConnectionError(f"{label} is not a supported wrist band (no FFF0 service).")

        def handler(_sender: Any, data: bytearray) -> None:
            on_packet(bytes(data))

        try:
            await client.start_notify(p.NOTIFY, handler)
        except (BleakError, ValueError) as error:
            await client.disconnect()
            raise ConnectionError(f"Could not listen to {label}: {error}") from error
        self._client = client
        self.connected_address = str(getattr(device, "address", "")) or self.address
        return str(label)

    async def write(self, payload: bytes) -> None:
        client = self._client
        if client is None or not client.is_connected:
            raise ConnectionError("The band is not connected.")
        # Without response: the band answers on FFF7 anyway, and a write that waits
        # for an acknowledgement hung for good when the band dropped the link.
        await asyncio.wait_for(client.write_gatt_char(p.COMMAND, payload, response=False), 5.0)

    async def scan(self, timeout_s: float) -> list[FoundBand]:
        try:
            from bleak import BleakScanner
            from bleak.exc import BleakError
        except ImportError as error:  # pragma: no cover - depends on the host
            raise BandUnavailable("The Bluetooth library is not installed on this machine.") from error
        try:
            seen = await BleakScanner.discover(timeout=timeout_s, return_adv=True)
        except (BleakError, OSError) as error:  # pragma: no cover - radio off
            raise BandUnavailable(f"Could not scan for bands: {error}") from error
        found = []
        for device, adv in seen.values():
            name = adv.local_name or getattr(device, "name", None)
            if looks_like_band(name):
                found.append(FoundBand(str(name), str(device.address), adv.rssi))
        found.sort(key=lambda f: -(f.rssi if f.rssi is not None else -999))
        return found

    async def disconnect(self) -> None:
        client, self._client = self._client, None
        self.connected_address = None
        if client is None:
            return
        try:
            await client.disconnect()
        except Exception as error:  # pragma: no cover - the link is going away anyway
            log_event(log, logging.DEBUG, "band.disconnect_failed", f"Disconnect failed: {error}")


class SimulatedBand:
    """A band in this process. Behaves like the V8 as far as the console can tell.

    Off the wrist it reports room temperature and zeros. On the wrist, a
    heart-rate measurement produces heart rate after `hr_after_s`, and an SpO2
    measurement SpO2 after `spo2_after_s`, once a second, until its time is up.
    Like the real V8, the heart-rate byte keeps the last heart rate at all other
    times: a value that looks like a reading and is not one.

    Exercise mode (0x19) sends a heart rate every second after `hr_after_s`
    (0 until then). `exercise_supported=False` is a band that ignores it;
    `spo2_in_exercise=False` one that gives no SpO2 while exercise mode runs
    unpaused. With wear detection on (0x86), it reports being put on or taken
    off while it measures.
    """

    name = "sim"
    ADDRESS = "SIM:BA:ND:00:00:01"
    DEVICE_NAME = "JCV8B SIM001"

    def __init__(self, *, tick_s: float = 1.0, spo2_after_s: float = 10.0,
                 hr_after_s: float = 12.0, exercise_supported: bool = True,
                 spo2_in_exercise: bool = True) -> None:
        self.address: str | None = None
        self.connected_address: str | None = None
        #: False: switched off or out of range. It neither advertises nor connects.
        self.powered = True
        self.worn = True
        self.heart_rate_bpm = 72
        self.spo2_percent = 97
        self.skin_temp_c = 33.4
        self.battery_percent = 88
        self.tick_s = tick_s
        self.spo2_after_s = spo2_after_s
        self.hr_after_s = hr_after_s
        self.written: list[bytes] = []
        self.connect_attempts = 0
        self._on_packet: OnPacket | None = None
        self._connected = False
        self._task: asyncio.Task[None] | None = None
        self._measuring_s: float | None = None   # elapsed, while a measurement runs
        self._measure_for_s = 0.0
        self._measure_kind = 0
        self._last_hr = 0
        self._steps = 0
        self.exercise_supported = exercise_supported
        self.spo2_in_exercise = spo2_in_exercise
        #: Seconds in exercise mode while it runs, None when it does not.
        self._exercise_s: float | None = None
        self._exercise_paused = False
        self._wear_detection = False
        self._reported_worn: bool | None = None

    @property
    def connected(self) -> bool:
        return self._connected

    @property
    def measuring(self) -> bool:
        return self._measuring_s is not None

    @property
    def in_exercise(self) -> bool:
        return self._exercise_s is not None

    async def connect(self, on_packet: OnPacket) -> str:
        self.connect_attempts += 1
        if not self.address:
            raise BandUnavailable("No band is registered to this console.")
        if not self.powered or self.address != self.ADDRESS:
            raise BandUnavailable("The band was not found.")
        self._on_packet = on_packet
        self._connected = True
        self.connected_address = self.ADDRESS
        if self.tick_s > 0:
            self._task = asyncio.create_task(self._run(), name="sim-band")
        return self.DEVICE_NAME

    async def scan(self, timeout_s: float) -> list[FoundBand]:
        if not self.powered or self._connected:     # a connected band stops advertising
            return []
        return [FoundBand(self.DEVICE_NAME, self.ADDRESS, -52)]

    async def write(self, payload: bytes) -> None:
        if not self._connected:
            raise ConnectionError("not connected")
        self.written.append(bytes(payload))
        op = payload[0]
        if op == p.OP_REAL_TIME and payload[1]:
            self._emit(self.real_time())
        elif op == p.OP_BATTERY:
            self._emit(bytes([p.OP_BATTERY, self.battery_percent]) + bytes(14))
        elif op == p.OP_MEASURE:
            if payload[2]:
                self._measuring_s = 0.0
                self._measure_for_s = max(30, int.from_bytes(payload[4:6], "little"))
                self._measure_kind = payload[1]
            else:
                self._measuring_s = None
            self._emit(p.frame(p.OP_MEASURE, payload[1]))
            if payload[2] and self._wear_detection:
                self._emit(p.frame(p.OP_WEAR, p.WearEvent.MEASUREMENT_STARTED, 0))
                self._reported_worn = None
        elif op == p.OP_WEAR:
            self._wear_detection = bool(payload[1])
            self._emit(p.frame(p.OP_WEAR, payload[1]))
        elif op == p.OP_EXERCISE and self.exercise_supported:
            action = payload[1]
            if action == p.ExerciseAction.START:
                if self._exercise_s is not None:
                    self._emit(p.frame(p.OP_EXERCISE, 0))       # a mode is running already
                else:
                    self._exercise_s, self._exercise_paused = 0.0, False
                    self._emit(p.frame(p.OP_EXERCISE, 1, 0x26, 0x12, 0x23))
            elif action == p.ExerciseAction.END:
                if self._exercise_s is None:
                    self._emit(p.frame(p.OP_EXERCISE_ERROR))
                else:
                    self._exercise_s = None
                    self._emit(p.frame(p.OP_EXERCISE, 1, payload[2]))
            elif action in (p.ExerciseAction.PAUSE, p.ExerciseAction.RESUME):
                self._exercise_paused = action == p.ExerciseAction.PAUSE
                self._emit(p.frame(p.OP_EXERCISE, 1 if self._exercise_s is not None else 0))

    def real_time(self) -> bytes:
        on = self.worn
        t = self._measuring_s
        jitter = random.randint(-2, 2)
        hr_ready = (on and t is not None and t >= self.hr_after_s
                    and self._measure_kind == p.Measurement.HEART_RATE)
        spo2_ready = (on and t is not None and t >= self.spo2_after_s
                      and self._measure_kind == p.Measurement.SPO2
                      and (self.spo2_in_exercise or self._exercise_s is None or self._exercise_paused))
        if hr_ready:
            self._last_hr = self.heart_rate_bpm + jitter
        in_hr = t is not None and self._measure_kind == p.Measurement.HEART_RATE
        return p.real_time_packet(
            steps=self._steps,
            # Live during a heart-rate measurement (0 until the sensor finds a
            # pulse); at any other time, the last one, held.
            heart_rate_bpm=(self._last_hr if hr_ready else 0) if in_hr else self._last_hr,
            spo2_percent=self.spo2_percent if spo2_ready else 0,
            skin_temp_c=self.skin_temp_c if on else 26.5,
        )

    def advance(self, dt_s: float) -> None:
        """One step of the band's own clock. The broadcast loop calls it; tests may too."""
        if self._exercise_s is not None and not self._exercise_paused:
            self._exercise_s += dt_s
            self._steps += 2 if self.worn else 0
            live = self.worn and self._exercise_s >= self.hr_after_s
            hr = self.heart_rate_bpm + random.randint(-2, 2) if live else 0
            if live:
                self._last_hr = hr
            self._emit(p.exercise_packet(heart_rate_bpm=hr, steps=self._steps))
        if self._measuring_s is None:
            return
        if self._wear_detection and self._reported_worn != self.worn and self._measuring_s >= 2:
            self._reported_worn = self.worn
            self._emit(p.frame(p.OP_WEAR, p.WearEvent.CHANGED, 1 if self.worn else 0))
        self._measuring_s += dt_s
        if self._measuring_s > self._measure_for_s:
            self._measuring_s = None
            return
        self._emit(self.real_time())

    def lose_connection(self) -> None:
        """Switched off or walked out of range, without a goodbye."""
        self._connected = False
        self.connected_address = None
        self.powered = False
        self._measuring_s = None
        self._exercise_s = None
        if self._task is not None:
            self._task.cancel()
            self._task = None

    async def disconnect(self) -> None:
        self._connected = False
        self.connected_address = None
        self._measuring_s = None
        self._exercise_s = None
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None

    def _emit(self, packet: bytes) -> None:
        if self._on_packet is not None and self._connected:
            self._on_packet(packet)

    async def _run(self) -> None:
        while True:
            await asyncio.sleep(self.tick_s)
            self.advance(self.tick_s)
