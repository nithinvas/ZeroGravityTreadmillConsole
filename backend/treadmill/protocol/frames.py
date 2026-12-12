"""The new firmware's application packets, inside the link layer.

Every packet the board sends or accepts begins with a type byte from
`PACKET_TYPES_T` in the firmware's `config/inc/common_defs.h`. Only the ADC
stream and the sample-rate command exist so far; the servo and pump entries in
that enum are comments with nothing behind them.

The pressure packet is `PRESSURE_DATA_PACKET_T` from `bmp280/src/bmp280_sensor.c`,
nine bytes of type, device uptime and an IEEE-754 float of **absolute** psi --
about 14.7 sitting on a bench, so every reading needs an ambient tare before it
means anything. It arrives unprompted twenty times a second, but the sensor is
configured with a 250 ms standby, so only about four of those twenty are new
measurements: the same value comes back roughly five times in a row. Anything
that differentiates it is differentiating a staircase.

The ADC packet is `ADC_DATA_PACKET_T` from `ads131m04/src/ext_adc.c`, packed::

    offset  size  field
    0       1     packet type, ADC_DATA_OUT
    1       4     device uptime in milliseconds, uint32, at the first sample
    5       17    sample 1: offset in ms (uint8) then ch0..ch3 (int32)
    22      17    sample 2
    39      17    sample 3
                                                        = 56 bytes

Three samples, not the four of the old bare-int32 stream. The millisecond
offsets are coarser than the sample period at every rate the board offers, so
they are not used for timing; the uint32 at the front is, because it makes a
dropped packet visible instead of something to infer from arrival times.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass
from enum import IntEnum

from treadmill.protocol.decoder import Quad

#: Samples the firmware packs into one ADC packet (`ADC_DATA_INDEX_MAX`).
SAMPLES_PER_ADC_PACKET = 3


class PacketType(IntEnum):
    """`PACKET_TYPES_T`. The order *is* the wire encoding, so it must not drift.

    Note the firmware team's own host reference (`host_scripts/application.c`)
    and `usb_test.py` carry a stale copy with `ADC_SET_GAIN` inserted before
    `ADC_SET_SAMPLE_RATE`, which makes them send 4 where the firmware reads 3.
    This is the firmware's numbering, taken from `common_defs.h`.

    The numbering is held in place by a test that writes every value out as a
    literal, because `// SERVO_STOP` sits commented out in the middle of the
    firmware's enum. Uncommenting it would make the pump 7 and pressure 8 --
    and the first symptom would be pump commands arriving as *stepper*
    commands, which is the one thing below that must never be sent.
    """

    ECHO_REQUEST = 0
    ECHO_RESPONSE = 1
    ADC_DATA_OUT = 2
    ADC_SET_SAMPLE_RATE = 3
    #: Present so the numbering is right. **Never send these two.** `main.c`
    #: links neither `stepper_motor_init` nor `stepper_motor_poll`, and
    #: `move_to_home()` sets `stepper_state.busy = TRUE` with nothing left
    #: running to clear it -- so the first height command wedges the module for
    #: good. Belt height stays unavailable until the firmware initialises it.
    STEPPER_HOME = 4
    STEPPER_MOVE_TO_HEIGHT = 5
    #: The air pump, as a mains triac phase-angle dimmer.
    TRIAC_SET_POWER = 6
    #: Absolute pressure from the BMP280, unprompted at 20 packets/s.
    PRESSURE_DATA_OUT = 7


#: `sample_rates[]` in `ext_adc.c`: the index the board expects, and the rate it
#: gives with the 8 MHz ADC clock this board has. Index 0 is what the console
#: now asks for (the firmware's "250 samples/s").
SAMPLE_RATES_HZ = (
    244.140625,    # OSR 16384
    488.28125,     # OSR 8192
    976.5625,      # OSR 4096
    1953.125,      # OSR 2048
    3906.25,       # OSR 1024
    7812.5,        # OSR 512
    15625.0,       # OSR 256
    31250.0,       # OSR 128
)
#: What the board runs at until the host says otherwise. The 27 November 2026
#: firmware runs the load cells at "250" -- OSR 16384, index 0. The October
#: drop wrote `CLOCK_OSR_4096` (index 2), the September one OSR 2048 (index 3).
FIRMWARE_DEFAULT_RATE_INDEX = 0

_ADC_PACKET = struct.Struct("<BI" + "B4i" * SAMPLES_PER_ADC_PACKET)
ADC_PACKET_SIZE = _ADC_PACKET.size  # 56

_PRESSURE_PACKET = struct.Struct("<BIf")
PRESSURE_PACKET_SIZE = _PRESSURE_PACKET.size  # 9

#: A BMP280 tops out at 1100 hPa absolute. Standard atmosphere is about 1013,
#: so there is roughly 1.26 psi of gauge headroom before the reading simply
#: stops rising -- and the firmware does not flag the clip.
BMP280_MAX_PSI = 15.954
STANDARD_ATMOSPHERE_PSI = 14.696


@dataclass(frozen=True, slots=True)
class AdcPacket:
    #: Device uptime at the first sample, in milliseconds. Wraps every 49.7 days.
    device_ms: int
    #: Millisecond offset of each sample from `device_ms`, saturating at 255.
    offsets_ms: tuple[int, ...]
    samples: list[Quad]


def decode_adc_packet(payload: bytes) -> AdcPacket:
    """Reads one `ADC_DATA_OUT` payload, oldest sample first."""
    if len(payload) != ADC_PACKET_SIZE:
        raise ValueError(f"an ADC packet is {ADC_PACKET_SIZE} bytes, got {len(payload)}")
    values = _ADC_PACKET.unpack(payload)
    if values[0] != PacketType.ADC_DATA_OUT:
        raise ValueError(f"packet type {values[0]} is not ADC_DATA_OUT")
    device_ms = values[1]
    offsets: list[int] = []
    samples: list[Quad] = []
    for i in range(SAMPLES_PER_ADC_PACKET):
        base = 2 + i * 5
        offsets.append(values[base])
        samples.append((values[base + 1], values[base + 2], values[base + 3], values[base + 4]))
    return AdcPacket(device_ms, tuple(offsets), samples)


def encode_adc_packet(packet: AdcPacket) -> bytes:
    """Inverse of `decode_adc_packet`; used by the simulator and the tests."""
    if len(packet.samples) != SAMPLES_PER_ADC_PACKET:
        raise ValueError(f"an ADC packet carries {SAMPLES_PER_ADC_PACKET} samples")
    if len(packet.offsets_ms) != SAMPLES_PER_ADC_PACKET:
        raise ValueError("one millisecond offset per sample")
    flat: list[int] = [int(PacketType.ADC_DATA_OUT), packet.device_ms & 0xFFFF_FFFF]
    for offset, sample in zip(packet.offsets_ms, packet.samples, strict=True):
        flat.append(min(255, max(0, offset)))
        flat.extend(sample)
    return _ADC_PACKET.pack(*flat)


#: `DELAY_MIN_US` / `DELAY_MAX_US` in `Triac/src/Triac.c`. The firmware maps a
#: percent onto a phase delay, so a percent is a *delay*, not a power: half the
#: number is nowhere near half the energy. Mirrored here the way
#: `height/protocol.py` mirrors the motion profile -- the simulator needs it to
#: reproduce the dead zone honestly, and nothing else should use it.
TRIAC_DELAY_MIN_US = 2000
TRIAC_DELAY_MAX_US = 9000


def triac_delay_us(percent: int) -> int:
    """The firing delay the firmware will use for `percent`.

    `0` is a genuine full off -- `Triac_ApplyPower` clears `g_triac_enabled` and
    the zero-cross handler stops firing altogether. Full *on* is unreachable:
    the floor of 2000 us leaves roughly 36 degrees of every half-cycle unused.
    """
    if percent <= 0:
        return TRIAC_DELAY_MAX_US
    percent = min(100, percent)
    span = TRIAC_DELAY_MAX_US - TRIAC_DELAY_MIN_US
    return TRIAC_DELAY_MAX_US - (span * percent) // 100


def set_triac_power(percent: int) -> bytes:
    """The `TRIAC_SET_POWER` payload: pump power as 0..100.

    Refused here rather than clamped. The firmware drops anything above 100
    silently -- no clamp, no error, no acknowledgement that a command took
    effect at all -- so a mistake is invisible unless this side catches it.
    """
    if not 0 <= percent <= 100:
        raise ValueError(f"pump power is 0..100, got {percent}")
    return bytes([int(PacketType.TRIAC_SET_POWER), percent])


@dataclass(frozen=True, slots=True)
class PressurePacket:
    #: Device uptime when the reading was taken, in milliseconds.
    device_ms: int
    #: Absolute pressure, not gauge. Subtract a measured ambient to get useful.
    psi: float


def decode_pressure_packet(payload: bytes) -> PressurePacket:
    """Reads one `PRESSURE_DATA_OUT` payload."""
    if len(payload) != PRESSURE_PACKET_SIZE:
        raise ValueError(
            f"a pressure packet is {PRESSURE_PACKET_SIZE} bytes, got {len(payload)}"
        )
    kind, device_ms, psi = _PRESSURE_PACKET.unpack(payload)
    if kind != PacketType.PRESSURE_DATA_OUT:
        raise ValueError(f"packet type {kind} is not PRESSURE_DATA_OUT")
    return PressurePacket(device_ms, psi)


def encode_pressure_packet(packet: PressurePacket) -> bytes:
    """Inverse of `decode_pressure_packet`; used by the simulator and the tests."""
    return _PRESSURE_PACKET.pack(
        int(PacketType.PRESSURE_DATA_OUT), packet.device_ms & 0xFFFF_FFFF, packet.psi
    )


def set_sample_rate(index: int) -> bytes:
    """The `ADC_SET_SAMPLE_RATE` payload. The board ignores an index above 7."""
    if not 0 <= index < len(SAMPLE_RATES_HZ):
        raise ValueError(f"sample-rate index {index} is outside 0..{len(SAMPLE_RATES_HZ) - 1}")
    return bytes([int(PacketType.ADC_SET_SAMPLE_RATE), index])


def echo_request(message: bytes = b"") -> bytes:
    """An echo the board bounces back as `ECHO_RESPONSE`; a link liveness check."""
    return bytes([int(PacketType.ECHO_REQUEST)]) + message


def nearest_rate_index(rate_hz: float) -> int:
    """The index whose rate is closest to `rate_hz`, in log space."""
    import math

    if rate_hz <= 0:
        raise ValueError("rate must be positive")
    target = math.log(rate_hz)
    return min(range(len(SAMPLE_RATES_HZ)), key=lambda i: abs(math.log(SAMPLE_RATES_HZ[i]) - target))
