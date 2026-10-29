"""The new firmware's application packets, inside the link layer.

Every packet the board sends or accepts begins with a type byte from
`PACKET_TYPES_T` in the firmware's `config/inc/common_defs.h`. Only the ADC
stream and the sample-rate command exist so far; the servo and pump entries in
that enum are comments with nothing behind them.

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
    """

    ECHO_REQUEST = 0
    ECHO_RESPONSE = 1
    ADC_DATA_OUT = 2
    ADC_SET_SAMPLE_RATE = 3


#: `sample_rates[]` in `ext_adc.c`: the index the board expects, and the rate it
#: gives with the 8 MHz ADC clock this board has. Index 2 is what the bench board
#: delivers today; `ext_adc_init` currently selects index 3.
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
#: What the board runs at until the host says otherwise (`ext_adc_init`).
FIRMWARE_DEFAULT_RATE_INDEX = 3

_ADC_PACKET = struct.Struct("<BI" + "B4i" * SAMPLES_PER_ADC_PACKET)
ADC_PACKET_SIZE = _ADC_PACKET.size  # 56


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
