"""Turns USB transfers into timestamped samples and keeps the health counters.

Synchronous and free of I/O, so the whole path from bytes to samples is tested
directly, and replay produces exactly what live streaming produced.

Two firmwares, two shapes of input, one output:

* `Protocol.RAW` -- a 64-byte transfer holding four samples of four channels as
  bare little-endian int32, which is what the bench board sends.
* `Protocol.LINK` -- one application payload, the link layer already stripped off
  by the packet source. An `ADC_DATA_OUT` payload carries three samples and the
  board's own millisecond clock.

Either way the samples come out identical, and so does everything above this.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from treadmill.device.base import Transfer
from treadmill.logs import WarningAggregator, get_logger
from treadmill.protocol import frames
from treadmill.protocol.constants import PACKET_SIZE, Protocol
from treadmill.protocol.decoder import Quad, decode_packet, in_adc_range
from treadmill.protocol.health import StreamHealth
from treadmill.protocol.sample_clock import SampleClock

log = get_logger("decoder")

#: A device-clock jump worth this many samples beyond what arrived is a gap, not
#: the millisecond quantisation of the board's timestamp.
GAP_SAMPLES = 2.0
#: The board's millisecond clock is a uint32, so it wraps every 49.7 days.
DEVICE_MS_WRAP = 1 << 32
#: A forward jump beyond this is not a gap in a continuing stream but a clock
#: that started again -- the board rebooted, or a replay looped. Counting it as
#: dropped samples would report billions of them. The link tears down after
#: 100 ms of silence, so no real gap comes anywhere near this.
CLOCK_RESTART_MS = 60_000
#: A step in the pressure clock beyond this is a reading the board threw away
#: rather than jitter. The sensor truly updates about every 250 ms behind a
#: 20 Hz packet rate, so this is one missed measurement.
PRESSURE_GAP_MS = 250


@dataclass(frozen=True, slots=True)
class Sample:
    t_us: int
    values: Quad
    segment: int


@dataclass(frozen=True, slots=True)
class PressureSample:
    """One reading from the air-pump board's pressure sensor.

    `psi` is **absolute** -- roughly 14.7 with the chamber open -- so it means
    nothing until an ambient tare is subtracted from it.
    """

    arrival_us: int
    device_ms: int
    psi: float
    segment: int


@dataclass(frozen=True, slots=True)
class _Decoded:
    """What one transfer yielded, before timestamping."""

    quads: list[Quad]
    #: The board's own clock at the first sample, when the firmware provides it.
    device_ms: int | None = None


class StreamProcessor:
    def __init__(self, health: StreamHealth, nominal_rate_hz: float,
                 warnings: WarningAggregator | None = None,
                 protocol: Protocol = Protocol.RAW,
                 on_pressure: Callable[[PressureSample], None] | None = None) -> None:
        self.health = health
        self.protocol = Protocol(protocol)
        #: Where pressure readings go. They ride the same stream as the load
        #: cells, so they arrive here, but they are not samples and must not
        #: touch the sample clock or the rate meter.
        self.on_pressure = on_pressure
        self.clock = SampleClock(1_000_000.0 / nominal_rate_hz)
        self._nominal_period_us = 1_000_000.0 / nominal_rate_hz
        self._warnings = warnings or WarningAggregator(log)
        self._segment: int | None = None
        self._last_device_ms: int | None = None
        #: Kept apart from the sample clock above. Both come from the board's
        #: SysTick but are read at different moments, so sharing one would make
        #: every pressure packet look like a hole in the ADC stream.
        self._last_pressure_ms: int | None = None
        self.latest: Sample | None = None

    def process(self, transfer: Transfer) -> list[Sample]:
        counters = self.health.counters
        counters.transfers += 1
        counters.bytes += len(transfer.data)

        if transfer.segment != self._segment:
            # A new connection: never carry timing or statistics across it.
            self._segment = transfer.segment
            self.clock.reset()
            self._last_device_ms = None
            self._last_pressure_ms = None
            self.health.reset_segment()

        decoded = self._decode(transfer)
        if decoded is None or not decoded.quads:
            return []

        count = len(decoded.quads)
        arrival_us = transfer.arrival_ns // 1000
        self._check_device_clock(decoded, count, transfer.segment)
        stamps = self.clock.stamp(count, arrival_us)
        self.health.rate.add(arrival_us, count)

        samples: list[Sample] = []
        for t_us, quad in zip(stamps, decoded.quads, strict=True):
            if not all(in_adc_range(v) for v in quad):
                counters.out_of_range += 1
                self._warnings.note("decoder.out_of_range",
                                    "A value outside the 24-bit ADC range was discarded",
                                    values=list(quad), segment=transfer.segment)
                continue
            self.health.add_sample(t_us, quad)
            samples.append(Sample(t_us, quad, transfer.segment))
        counters.samples += len(samples)
        if samples:
            self.latest = samples[-1]
        return samples

    # ---- decoding --------------------------------------------------------

    def _decode(self, transfer: Transfer) -> _Decoded | None:
        if self.protocol is Protocol.RAW:
            return self._decode_raw(transfer)
        return self._decode_link(transfer)

    def _decode_raw(self, transfer: Transfer) -> _Decoded | None:
        if len(transfer.data) != PACKET_SIZE:
            self.health.counters.short_transfers += 1
            self._warnings.note("decoder.short_transfer",
                                f"Discarded a {len(transfer.data)}-byte transfer",
                                length=len(transfer.data), segment=transfer.segment)
            return None
        return _Decoded(decode_packet(transfer.data))

    def _decode_link(self, transfer: Transfer) -> _Decoded | None:
        payload = transfer.data
        if not payload:
            self.health.counters.short_transfers += 1
            return None
        if payload[0] == frames.PacketType.PRESSURE_DATA_OUT:
            self._handle_pressure(payload, transfer)
            return None
        if payload[0] != frames.PacketType.ADC_DATA_OUT:
            # An echo reply, or something this console does not handle yet.
            self.health.counters.other_payloads += 1
            return None
        try:
            packet = frames.decode_adc_packet(payload)
        except ValueError as error:
            self.health.counters.short_transfers += 1
            self._warnings.note("decoder.bad_adc_packet", f"Discarded an ADC packet: {error}",
                                length=len(payload), segment=transfer.segment)
            return None
        return _Decoded(packet.samples, packet.device_ms)

    def _handle_pressure(self, payload: bytes, transfer: Transfer) -> None:
        """Decodes a pressure reading and hands it on. Never yields samples."""
        try:
            packet = frames.decode_pressure_packet(payload)
        except ValueError as error:
            self.health.counters.short_transfers += 1
            self._warnings.note("decoder.bad_pressure_packet",
                                f"Discarded a pressure packet: {error}",
                                length=len(payload), segment=transfer.segment)
            return
        self.health.counters.pressure_packets += 1
        self._check_pressure_clock(packet.device_ms, transfer.segment)
        if self.on_pressure is not None:
            self.on_pressure(PressureSample(
                arrival_us=transfer.arrival_ns // 1000,
                device_ms=packet.device_ms,
                psi=packet.psi,
                segment=transfer.segment,
            ))

    def _check_pressure_clock(self, device_ms: int, segment: int) -> None:
        """Counts pressure readings the board threw away while its ring was full."""
        previous = self._last_pressure_ms
        self._last_pressure_ms = device_ms
        if previous is None:
            return
        elapsed = ((device_ms - previous + DEVICE_MS_WRAP // 2) % DEVICE_MS_WRAP
                   - DEVICE_MS_WRAP // 2)
        if elapsed < 0 or elapsed > CLOCK_RESTART_MS:
            return  # the board restarted; nothing can be said about the gap
        if elapsed > PRESSURE_GAP_MS:
            self.health.counters.pressure_gaps += 1
            self._warnings.note(
                "decoder.pressure_gap",
                f"The board's clock advanced {elapsed} ms between pressure readings",
                segment=segment,
            )

    # ---- the board's own clock -------------------------------------------

    def _check_device_clock(self, decoded: _Decoded, count: int, segment: int) -> None:
        """Counts samples the board dropped, which only its own clock reveals.

        `ext_adc_poll` throws a packet away without a word when its outbound ring
        is full, so an unexplained jump in the device timestamp is the only trace.
        Arrival times cannot show this: the transfer that follows a drop arrives
        exactly on time.
        """
        device_ms = decoded.device_ms
        previous = self._last_device_ms
        self._last_device_ms = device_ms
        if device_ms is None or previous is None:
            return
        # Signed, so the uint32 wrap reads as the small step it is while a clock
        # that went backwards reads as negative.
        elapsed_ms = ((device_ms - previous + DEVICE_MS_WRAP // 2) % DEVICE_MS_WRAP
                      - DEVICE_MS_WRAP // 2)
        if elapsed_ms < 0 or elapsed_ms > CLOCK_RESTART_MS:
            # The board's clock started again. Nothing can be said about what
            # happened in between, so say nothing.
            return
        period_us = self.clock.observed_period_us or self._nominal_period_us
        expected_ms = count * period_us / 1000.0
        missing = (elapsed_ms - expected_ms) * 1000.0 / period_us
        if missing < GAP_SAMPLES:
            return
        counters = self.health.counters
        counters.device_gaps += 1
        counters.device_gap_samples += round(missing)
        self._warnings.note(
            "decoder.device_gap",
            f"The board's clock advanced {elapsed_ms} ms for {count} samples: "
            f"about {round(missing)} samples were dropped on the board",
            segment=segment,
        )

    def flush_warnings(self) -> None:
        self._warnings.flush()
