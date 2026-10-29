"""The console end to end against the new firmware's protocol.

`tests/test_link.py` covers the link layer itself. This covers what the rest of
the console does with what comes out of it: three samples a packet instead of
four, the board's own clock, and the behaviour when the configured protocol and
the board's firmware disagree -- which is the mistake most likely to happen in
the field, since nothing in the board's USB descriptors tells the two apart.
"""

from __future__ import annotations

import threading
import time

from tests.conftest import numbered
from treadmill.device.base import LinkState, StateChange, Transfer
from treadmill.device.simulator import SimulatedBoard, SimulatedLinkBoard
from treadmill.processor import StreamProcessor
from treadmill.protocol import frames
from treadmill.protocol.constants import Protocol
from treadmill.protocol.health import StreamHealth

RATE = 976.5625


def make(protocol: Protocol = Protocol.LINK, rate: float = RATE) -> StreamProcessor:
    return StreamProcessor(StreamHealth(rate), rate, protocol=protocol)


def adc(first: int, device_ms: int) -> bytes:
    return frames.encode_adc_packet(frames.AdcPacket(
        device_ms=device_ms,
        offsets_ms=(0, 1, 1),
        samples=[(first + k, 100, 200, 300) for k in range(frames.SAMPLES_PER_ADC_PACKET)],
    ))


# ---- decoding -----------------------------------------------------------


def test_emits_three_timestamped_samples_per_packet() -> None:
    p = make()
    samples = p.process(Transfer(arrival_ns=1_000_000_000, data=adc(10, 0), segment=1))

    assert [s.values[0] for s in samples] == [10, 11, 12]
    assert [s.values[1] for s in samples] == [100, 100, 100]
    assert samples[-1].t_us == 1_000_000
    assert all(b.t_us > a.t_us for a, b in zip(samples, samples[1:], strict=False))
    assert p.health.counters.samples == 3


def test_an_echo_reply_is_counted_not_decoded_as_samples() -> None:
    p = make()
    payload = bytes([frames.PacketType.ECHO_RESPONSE]) + b"rate"

    assert p.process(Transfer(arrival_ns=0, data=payload, segment=1)) == []
    assert p.health.counters.other_payloads == 1
    assert p.health.counters.short_transfers == 0


def test_a_truncated_adc_packet_is_refused() -> None:
    p = make()
    assert p.process(Transfer(arrival_ns=0, data=adc(0, 0)[:-4], segment=1)) == []
    assert p.health.counters.short_transfers == 1


def test_the_old_firmware_s_transfers_produce_nothing_under_the_new_protocol() -> None:
    # The console has to be told which firmware is flashed, so getting it wrong
    # is possible. It must fail visibly and produce no readings at all, never a
    # plausible-looking weight from misread bytes.
    p = make()
    for _ in range(50):
        assert p.process(Transfer(arrival_ns=0, data=numbered(), segment=1)) == []
    assert p.health.counters.samples == 0
    assert "no_samples" in [w.code for w in p.health.warnings(streaming=True)]


def test_the_new_firmware_s_payloads_produce_nothing_under_the_old_protocol() -> None:
    # And the other way round: a 56-byte payload is not a 64-byte transfer.
    p = make(Protocol.RAW)
    for _ in range(50):
        assert p.process(Transfer(arrival_ns=0, data=adc(0, 0), segment=1)) == []
    assert p.health.counters.samples == 0
    assert p.health.counters.short_transfers == 50
    codes = [w.code for w in p.health.warnings(streaming=True)]
    assert "no_samples" in codes and "short_transfers" in codes


# ---- the board's own clock ----------------------------------------------


def test_samples_the_board_dropped_are_counted_from_its_own_clock() -> None:
    # `ext_adc_poll` throws a packet away without a word when its outbound ring
    # is full. Arrival times cannot show it -- the next transfer is on time --
    # so the device timestamp is the only evidence there is.
    p = make()
    period_ms = 1000.0 / RATE
    arrival = 0
    device_ms = 0
    for index in range(6):
        p.process(Transfer(arrival_ns=arrival, data=adc(index * 3, round(device_ms)), segment=1))
        arrival += int(3 * period_ms * 1e6)
        device_ms += 3 * period_ms
    assert p.health.counters.device_gaps == 0

    # 30 ms of board time for the next three samples: about 26 samples missing.
    device_ms += 30
    p.process(Transfer(arrival_ns=arrival, data=adc(99, round(device_ms)), segment=1))

    assert p.health.counters.device_gaps == 1
    assert 20 <= p.health.counters.device_gap_samples <= 32
    assert "device_gaps" in [w.code for w in p.health.warnings(streaming=True)]


def test_the_millisecond_quantisation_is_not_mistaken_for_a_gap() -> None:
    # Three samples span 3.07 ms at this rate, so the board's integer timestamp
    # steps 3, 3, 4, 3... Every one of those must pass without comment.
    p = make()
    period_ms = 1000.0 / RATE
    for index in range(200):
        p.process(Transfer(
            arrival_ns=int(index * 3 * period_ms * 1e6),
            data=adc(index * 3, round(index * 3 * period_ms)),
            segment=1,
        ))
    assert p.health.counters.device_gaps == 0
    assert p.health.counters.samples == 600


def test_a_wrap_of_the_board_s_clock_is_not_a_gap() -> None:
    p = make()
    p.process(Transfer(arrival_ns=0, data=adc(0, 0xFFFF_FFFE), segment=1))
    p.process(Transfer(arrival_ns=3_000_000, data=adc(3, 1), segment=1))
    assert p.health.counters.device_gaps == 0


# ---- the whole path, against a simulated board --------------------------


def drain(source, seconds: float) -> list[Transfer]:
    """Runs a packet source for a while and collects what it produced."""
    out: list[Transfer] = []
    states: list[StateChange] = []
    stop = threading.Event()
    thread = threading.Thread(target=source.run, args=(out.append, states.append, stop),
                              daemon=True)
    thread.start()
    time.sleep(seconds)
    stop.set()
    thread.join(timeout=2.0)
    assert states and states[0].state is LinkState.STREAMING
    return out


def test_the_link_simulator_streams_decodable_samples_at_the_rate_asked_for() -> None:
    index = frames.nearest_rate_index(RATE)
    source = SimulatedLinkBoard(rate_index=index)
    source.set_load("static", kg=70.0)
    transfers = drain(source, 0.5)

    p = make(rate=RATE)
    samples = [s for t in transfers for s in p.process(t)]

    assert p.health.counters.short_transfers == 0
    # Allow for the handshake at the start and the cut-off at the end.
    assert 0.5 * RATE * 0.5 < len(samples) < RATE * 0.75
    assert p.health.counters.other_payloads >= frames.SAMPLES_PER_ADC_PACKET, \
        "the echoes padding the rate command should have come back"
    assert source.echoes == 6, "the board should have seen the six padding echoes"
    assert source._rate_index == index, "and obeyed the sample-rate command"


def test_the_two_simulators_agree_on_what_the_deck_weighs() -> None:
    # Same deck, same calibration, two protocols: the weight must not depend on
    # which firmware carried the bytes.
    from treadmill.device.simulator import CELL_COUNTS_PER_KG, ZERO_OFFSETS

    board = SimulatedBoard()
    board.set_load("static", kg=70.0)
    link = SimulatedLinkBoard(board=board)

    raw_p = make(Protocol.RAW)
    link_p = make(Protocol.LINK)
    raw = [s for t in drain(board, 0.3) for s in raw_p.process(t)]
    link_samples = [s for t in drain(link, 0.3) for s in link_p.process(t)]
    assert raw and link_samples

    def kg(sample) -> float:
        return sum((v - z) / c for v, z, c
                   in zip(sample.values, ZERO_OFFSETS, CELL_COUNTS_PER_KG, strict=True))

    raw_kg = sum(kg(s) for s in raw) / len(raw)
    link_kg = sum(kg(s) for s in link_samples) / len(link_samples)
    assert abs(raw_kg - link_kg) < 0.5
    assert abs(raw_kg - 70.0) < 1.0


def test_a_board_that_restarts_its_clock_is_not_billions_of_dropped_samples() -> None:
    # Found by replaying a recording in a loop: the second pass starts the device
    # clock over, and a modular subtraction turned that into a gap of 4.3 billion
    # samples. A clock that goes backwards, or jumps implausibly far forward, is
    # a restart and tells us nothing about what came between.
    p = make()
    p.process(Transfer(arrival_ns=0, data=adc(0, 500_000), segment=1))
    p.process(Transfer(arrival_ns=3_000_000, data=adc(3, 0), segment=1))
    assert p.health.counters.device_gaps == 0
    assert p.health.counters.device_gap_samples == 0

    # And still reads samples afterwards, from the new clock.
    samples = p.process(Transfer(arrival_ns=6_000_000, data=adc(6, 3), segment=1))
    assert [s.values[0] for s in samples] == [6, 7, 8]
    assert p.health.counters.device_gaps == 0
