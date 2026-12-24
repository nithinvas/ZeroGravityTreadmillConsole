"""The JCVital V8 band's Bluetooth protocol (J-Style "blesdkv8").

The band has no standard heart-rate or pulse-oximeter service. Everything goes
through one vendor service: commands are written to FFF6, replies arrive on FFF7.

Every command is 16 bytes: an opcode, its arguments, zeros, and a last byte that
is the sum of the other fifteen. Taken from J-Style's own SDK, and checked
against the band on 11 December 2026 (SpO2 97-98 %, heart rate 59 bpm).

Two traps found on the way:

* The measurement types differ between J-Style's SDKs. The V8 library numbers
  heart rate 2, SpO2 3 and HRV 4; the 2301 library numbers them 1, 2, 3. Sent
  to a V8, the 2301 "SpO2" is a heart-rate measurement.
* Heart rate and SpO2 only appear in the real-time packet *while a measurement
  runs*. Outside one the band reports steps and skin temperature, and zeros.

Never send 0x12 (factory reset), or mode 0x99 to a history command (deletes it).

Continuous heart rate (from JCVital's API document, received 23 Dec 2026): in
exercise mode (0x19, "Walk") the band sends a 0x18 packet with the heart rate
every second, for as long as the mode runs, while the host sends it a 0x17
heartbeat every second. JCVital also confirmed: heart rate and SpO2 cannot be
measured together, and an SpO2 measurement needs at least 60 s. 0x86 turns on
the band's own wear detection, reported during measurements.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import IntEnum

SERVICE = "0000fff0-0000-1000-8000-00805f9b34fb"
COMMAND = "0000fff6-0000-1000-8000-00805f9b34fb"
NOTIFY = "0000fff7-0000-1000-8000-00805f9b34fb"
#: What the band advertises as: "JCV8B C939D3", the last part being its address.
NAME_PREFIXES = ("JCV",)

OP_REAL_TIME = 0x09
OP_BATTERY = 0x13
OP_EXERCISE_HEARTBEAT = 0x17     # host -> band, every second in exercise mode
OP_EXERCISE_DATA = 0x18          # band -> host, every second in exercise mode
OP_EXERCISE = 0x19
OP_MEASURE = 0x28
OP_WEAR = 0x86
#: The band's error reply to an exercise-mode command (e.g. a mode already running).
OP_EXERCISE_ERROR = 0xA6
#: Exercise-mode type "Walk".
WALK = 9


class ExerciseAction(IntEnum):
    START = 1
    PAUSE = 2
    RESUME = 3
    END = 4
    QUERY = 5


class Measurement(IntEnum):
    """`MeasurementDataType_V8`. Each gives only its own value: during an SpO2
    measurement the heart-rate byte repeats the last heart rate, unchanged."""

    HEART_RATE = 2
    SPO2 = 3
    HRV = 4


def frame(*head: int) -> bytes:
    """A 16-byte command: the given bytes, zeros, and the checksum last."""
    if len(head) > 15:
        raise ValueError("A command has at most 15 bytes before its checksum.")
    body = bytearray(16)
    body[: len(head)] = bytes(head)
    body[15] = sum(body[:15]) & 0xFF
    return bytes(body)


def real_time(on: bool) -> bytes:
    """Real-time data on or off, with the temperature (the second byte, as in
    JCVital's own example). Each "on" also makes the band send one packet at once."""
    return frame(OP_REAL_TIME, 1 if on else 0, 1 if on else 0)


def battery() -> bytes:
    return frame(OP_BATTERY)


def measure(kind: Measurement, seconds: int, start: bool) -> bytes:
    """Starts (or stops) a measurement lasting `seconds`."""
    seconds = max(30, min(int(seconds), 0xFFFF))
    return frame(OP_MEASURE, int(kind), 1 if start else 0, 0, seconds & 0xFF, seconds >> 8)


def exercise(action: ExerciseAction, mode: int = WALK) -> bytes:
    """Starts, pauses, resumes or ends the band's exercise mode."""
    return frame(OP_EXERCISE, int(action), mode)


def exercise_heartbeat() -> bytes:
    """The host's once-a-second packet in exercise mode. It carries the phone's
    GPS distance, pace and signal in JCVital's app; a treadmill has none, so zeros."""
    return frame(OP_EXERCISE_HEARTBEAT)


def wear_detection(on: bool) -> bytes:
    return frame(OP_WEAR, 1 if on else 0)


# ---- replies --------------------------------------------------------------

#: Readings outside these are the band saying "nothing yet", not physiology.
HEART_RATE_RANGE = (30, 230)
SPO2_RANGE = (70, 100)
SKIN_TEMP_RANGE_C = (15.0, 45.0)


@dataclass(frozen=True, slots=True)
class RealTime:
    steps: int
    heart_rate_bpm: int | None
    spo2_percent: int | None
    skin_temp_c: float | None


@dataclass(frozen=True, slots=True)
class Battery:
    percent: int


@dataclass(frozen=True, slots=True)
class MeasurementReply:
    kind: int


@dataclass(frozen=True, slots=True)
class ExerciseData:
    """The band's once-a-second packet in exercise mode."""
    heart_rate_bpm: int | None
    steps: int | None


@dataclass(frozen=True, slots=True)
class ExerciseEnded:
    """The band left exercise mode by itself (`auto`: it decided the walk was over)."""
    auto: bool


@dataclass(frozen=True, slots=True)
class ExercisePrompt:
    """Few steps for 10 (level 1) or 20 (level 2) minutes: the band asks whether to end."""
    level: int


@dataclass(frozen=True, slots=True)
class ExerciseReply:
    ok: bool


class WearEvent(IntEnum):
    MEASUREMENT_STARTED = 1     # sent as a measurement starts; assumes "removed"
    CHANGED = 2                 # worn or removed, during a measurement
    MOVING = 3                  # movement during a measurement: "keep still"


@dataclass(frozen=True, slots=True)
class WearReply:
    event: int
    worn: bool | None


Reply = (RealTime | Battery | MeasurementReply | ExerciseData | ExerciseEnded | ExercisePrompt
         | ExerciseReply | WearReply)


def _within(value: float, bounds: tuple[float, float]) -> bool:
    return bounds[0] <= value <= bounds[1]


def parse(packet: bytes) -> Reply | None:
    """One notification from FFF7, or None for anything this console does not use.

    The real-time packet (32 bytes on the V8):
    steps 1-4, calories 5-8, distance 9-12, exercise 13-20, heart rate 21,
    skin temperature 22-23 (tenths of a degree), SpO2 24.
    A short packet carries what it has: the radio may cut it at the MTU.
    """
    if not packet:
        return None
    op = packet[0]
    if op == OP_REAL_TIME and len(packet) >= 5:
        steps = int.from_bytes(packet[1:5], "little")
        hr = packet[21] if len(packet) > 21 else 0
        temp = int.from_bytes(packet[22:24], "little") / 10 if len(packet) > 23 else 0.0
        spo2 = packet[24] if len(packet) > 24 else 0
        return RealTime(
            steps=steps,
            heart_rate_bpm=hr if _within(hr, HEART_RATE_RANGE) else None,
            spo2_percent=spo2 if _within(spo2, SPO2_RANGE) else None,
            skin_temp_c=round(temp, 1) if _within(temp, SKIN_TEMP_RANGE_C) else None,
        )
    if op == OP_BATTERY and len(packet) >= 2:
        return Battery(min(100, packet[1]))
    if op == OP_MEASURE and len(packet) >= 2:
        return MeasurementReply(packet[1])
    if op == OP_EXERCISE_DATA and len(packet) >= 2:
        hr = packet[1]
        if hr == 0xFF:
            return ExerciseEnded(auto=len(packet) > 2 and packet[2] == 2)
        if hr == 0xAA and len(packet) > 2 and packet[2] in (1, 2) and not any(packet[3:15]):
            return ExercisePrompt(packet[2])
        steps = int.from_bytes(packet[2:6], "little") if len(packet) >= 6 else None
        return ExerciseData(heart_rate_bpm=hr if _within(hr, HEART_RATE_RANGE) else None, steps=steps)
    if op == OP_EXERCISE and len(packet) >= 2:
        return ExerciseReply(ok=packet[1] == 1)
    if op == OP_EXERCISE_ERROR:
        return ExerciseReply(ok=False)
    if op == OP_WEAR and len(packet) >= 2:
        event = packet[1]
        worn = (packet[2] == 1) if event == WearEvent.CHANGED and len(packet) > 2 else None
        return WearReply(event=event, worn=worn)
    return None


def exercise_packet(*, heart_rate_bpm: int = 0, steps: int = 0) -> bytes:
    """Builds the band's exercise-mode packet. For the simulator and tests."""
    body = bytearray(20)
    body[0] = OP_EXERCISE_DATA
    body[1] = heart_rate_bpm & 0xFF
    body[2:6] = steps.to_bytes(4, "little")
    return bytes(body)


def real_time_packet(*, steps: int = 0, heart_rate_bpm: int = 0, spo2_percent: int = 0,
                     skin_temp_c: float = 0.0) -> bytes:
    """Builds the band's real-time packet. For the simulator and tests."""
    body = bytearray(32)
    body[0] = OP_REAL_TIME
    body[1:5] = steps.to_bytes(4, "little")
    body[21] = heart_rate_bpm & 0xFF
    body[22:24] = round(skin_temp_c * 10).to_bytes(2, "little")
    body[24] = spo2_percent & 0xFF
    return bytes(body)
