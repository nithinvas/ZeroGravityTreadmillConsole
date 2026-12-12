"""Pressure readings arriving on the same stream as the load cells."""

from __future__ import annotations

import struct
import threading
import time

import pytest

from treadmill.bws.chamber import ChamberModel
from treadmill.device.base import DeviceUnavailable, Transfer
from treadmill.device.simulator import SimulatedBoard, SimulatedLinkBoard
from treadmill.processor import PressureSample, StreamProcessor
from treadmill.protocol import frames
from treadmill.protocol.constants import Protocol
from treadmill.protocol.health import StreamHealth

RATE = 976.5625


def make(on_pressure=None) -> StreamProcessor:
    return StreamProcessor(StreamHealth(RATE), RATE, protocol=Protocol.LINK,
                           on_pressure=on_pressure)


def pressure(device_ms: int, psi: float = 14.75) -> bytes:
    return struct.pack("<BIf", 7, device_ms, psi)


def test_a_pressure_packet_yields_no_samples_and_is_counted_apart() -> None:
    got: list[PressureSample] = []
    p = make(got.append)

    assert p.process(Transfer(arrival_ns=1_000_000, data=pressure(100), segment=1)) == []

    assert p.health.counters.pressure_packets == 1
    assert p.health.counters.samples == 0
    # Not a short transfer, and not an unrecognised payload.
    assert p.health.counters.short_transfers == 0
    assert p.health.counters.other_payloads == 0
    assert [(s.device_ms, round(s.psi, 2)) for s in got] == [(100, 14.75)]


def test_pressure_never_touches_the_sample_clock_or_the_rate_meter() -> None:
    # Two different things sharing one stream. A pressure packet must not make
    # the console think the load cells are running faster than they are.
    p = make()
    for i in range(50):
        p.process(Transfer(arrival_ns=i * 50_000_000, data=pressure(i * 50), segment=1))
    assert p.health.rate.rate_hz is None
    assert p.latest is None


def test_a_dropped_reading_shows_up_as_a_gap_in_the_board_s_clock() -> None:
    # `queue_raw_tx` failing is discarded at the producer, so the device clock
    # is the only evidence -- and being blind while inflating is the cost.
    p = make()
    p.process(Transfer(arrival_ns=0, data=pressure(0), segment=1))
    p.process(Transfer(arrival_ns=50_000_000, data=pressure(50), segment=1))
    assert p.health.counters.pressure_gaps == 0

    p.process(Transfer(arrival_ns=500_000_000, data=pressure(500), segment=1))
    assert p.health.counters.pressure_gaps == 1
    assert "pressure_gaps" in [w.code for w in p.health.warnings(streaming=True)]


def test_a_board_that_restarts_its_clock_is_not_a_gap() -> None:
    p = make()
    p.process(Transfer(arrival_ns=0, data=pressure(900_000), segment=1))
    p.process(Transfer(arrival_ns=50_000_000, data=pressure(10), segment=1))
    assert p.health.counters.pressure_gaps == 0


def test_the_two_clocks_are_kept_apart() -> None:
    # Both come from the board's SysTick but are read at different moments.
    # Sharing one counter would make every pressure packet look like a hole in
    # the ADC stream.
    from tests.conftest import numbered  # a 64-byte raw transfer is not used here

    p = make()
    adc = frames.encode_adc_packet(frames.AdcPacket(
        device_ms=0, offsets_ms=(0, 1, 1), samples=[(1, 2, 3, 4)] * 3))
    p.process(Transfer(arrival_ns=0, data=adc, segment=1))
    for ms in (10, 60, 110, 160):
        p.process(Transfer(arrival_ns=ms * 1_000_000, data=pressure(ms), segment=1))
    adc2 = frames.encode_adc_packet(frames.AdcPacket(
        device_ms=3, offsets_ms=(0, 1, 1), samples=[(1, 2, 3, 4)] * 3))
    p.process(Transfer(arrival_ns=3_000_000, data=adc2, segment=1))

    assert p.health.counters.device_gaps == 0
    assert p.health.counters.pressure_gaps == 0
    assert numbered  # imported for the conftest side-effect check only


def test_a_malformed_pressure_packet_is_discarded_and_noted() -> None:
    p = make()
    assert p.process(Transfer(arrival_ns=0, data=pressure(1)[:-2], segment=1)) == []
    assert p.health.counters.short_transfers == 1
    assert p.health.counters.pressure_packets == 0


def test_an_unknown_packet_type_still_lands_in_other_payloads() -> None:
    p = make()
    p.process(Transfer(arrival_ns=0, data=bytes([99, 1, 2]), segment=1))
    assert p.health.counters.other_payloads == 1
    assert p.health.counters.pressure_packets == 0


# ---- the outbound path --------------------------------------------------


def test_a_command_cannot_be_queued_against_the_old_firmware() -> None:
    from treadmill.device.usb_source import UsbSource

    with pytest.raises(DeviceUnavailable):
        UsbSource().queue_payload(frames.set_triac_power(40))


def test_inflating_the_simulated_chamber_unloads_the_simulated_deck() -> None:
    """The whole loop, in process: a command reaches the chamber over the real
    link layer, pressure comes back as real packets, and the deck reads less.
    """
    board = SimulatedBoard(rate_hz=RATE)
    board.set_load("static", kg=80.0)
    source = SimulatedLinkBoard(board=board, chamber=ChamberModel())
    seen: list[PressureSample] = []
    p = make(seen.append)

    out: list[Transfer] = []
    stop = threading.Event()
    thread = threading.Thread(target=source.run, args=(out.append, lambda s: None, stop),
                              daemon=True)
    thread.start()
    try:
        def drain() -> list:
            got = []
            while out:
                got += p.process(out.pop(0))
            return got

        time.sleep(1.0)
        before = drain()
        source.queue_payload(frames.set_triac_power(60))
        time.sleep(3.0)
        after = drain()
    finally:
        stop.set()
        thread.join(timeout=2.0)

    def deck_kg(samples) -> float:
        from treadmill.device.simulator import CELL_COUNTS_PER_KG, ZERO_OFFSETS
        s = samples[-1]
        return sum((v - z) / c for v, z, c
                   in zip(s.values, ZERO_OFFSETS, CELL_COUNTS_PER_KG, strict=True))

    assert deck_kg(before) == pytest.approx(80, abs=2)
    assert deck_kg(after) < 65          # the balloon is carrying the difference
    assert seen and seen[-1].psi > 14.7  # and the sensor saw it
    assert p.health.counters.pressure_gaps == 0
    assert source.stepper_commands_ignored == 0  # never send 4 or 5


def test_a_board_with_no_pump_fitted_behaves_exactly_as_before() -> None:
    source = SimulatedLinkBoard(board=SimulatedBoard(rate_hz=RATE), chamber=None)
    p = make()
    out: list[Transfer] = []
    stop = threading.Event()
    thread = threading.Thread(target=source.run, args=(out.append, lambda s: None, stop),
                              daemon=True)
    thread.start()
    try:
        source.queue_payload(frames.set_triac_power(60))  # accepted and ignored
        time.sleep(1.0)
        while out:
            p.process(out.pop(0))
    finally:
        stop.set()
        thread.join(timeout=2.0)

    assert p.health.counters.pressure_packets == 0
    assert p.health.counters.samples > 0
