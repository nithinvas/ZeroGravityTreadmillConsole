"""The new firmware's link layer, driven from both ends.

There is no board running this firmware yet, so the device side here is the same
`LinkSession` the host uses -- which is legitimate, because the firmware's
`dll.c` is one implementation used on both ends and this is a port of it. The
tests that matter are the ones about behaviour the framing alone does not give:
that a silent host gets no data, that a lost frame is recovered, that a corrupt
one is refused, and that payloads reach the application in order.
"""

from __future__ import annotations

import pytest

from treadmill.protocol import frames
from treadmill.protocol.link import (
    ACK_WINDOW_SIZE,
    FRAME_BIT,
    MAX_PAYLOAD,
    FrameType,
    LinkSession,
    crc8,
)

DEVICE_ACK_MS = 1.0


#: `application_tx_buffer` is 1800 bytes of 57-byte entries.
FIRMWARE_TX_RING = 31


def device() -> LinkSession:
    """A session configured as `application_init` configures the firmware's."""
    return LinkSession(ack_threshold_ms=DEVICE_ACK_MS, retransmit_threshold_ms=0.0,
                       tx_capacity=FIRMWARE_TX_RING)


def adc_payload(first_sample: int) -> bytes:
    packet = frames.AdcPacket(
        device_ms=first_sample,
        offsets_ms=(0, 1, 1),
        samples=[(first_sample + k, 0, 0, 0) for k in range(frames.SAMPLES_PER_ADC_PACKET)],
    )
    return frames.encode_adc_packet(packet)


class Wire:
    """Runs a host and a device against each other on a clock we control."""

    def __init__(self, loss: set[int] | None = None, corrupt: set[int] | None = None) -> None:
        self.device = device()
        self.host = LinkSession(retransmit_threshold_ms=20.0)
        self.now_ms = 0.0
        self.to_host: list[bytes] = []
        self.to_device: list[bytes] = []
        self.delivered: list[bytes] = []
        self.device_received: list[bytes] = []
        #: Every frame the device put on the wire, kept for inspection.
        self.sniffed: list[bytes] = []
        #: Indices into the device-to-host frame sequence to drop or damage.
        self.loss = loss or set()
        self.corrupt = corrupt or set()
        self._down = 0

    def step(self, ms: float = 0.5) -> None:
        self.now_ms += ms
        for frame in self.to_device:
            self.device_received.extend(self.device.feed(frame, self.now_ms))
        self.to_device = []
        for frame in self.device.pending(self.now_ms):
            index = self._down
            self._down += 1
            if index in self.loss:
                continue
            if index in self.corrupt:
                frame = frame[:-1] + bytes([frame[-1] ^ 0xFF])
            self.sniffed.append(frame)
            self.to_host.append(frame)
        for frame in self.to_host:
            self.delivered.extend(self.host.feed(frame, self.now_ms))
        self.to_host = []
        self.to_device += self.host.pending(self.now_ms)

    def run(self, steps: int, ms: float = 0.5) -> None:
        for _ in range(steps):
            self.step(ms)

    def adc(self) -> list[frames.AdcPacket]:
        return [frames.decode_adc_packet(p) for p in self.delivered
                if p[0] == frames.PacketType.ADC_DATA_OUT]

    def sample_ids(self) -> list[int]:
        return [s[0] for packet in self.adc() for s in packet.samples]


# ---- framing ------------------------------------------------------------


def test_crc_matches_the_published_check_value():
    # CRC-8/GSM-A: polynomial 0x1D, zero initial value, no reflection, no final
    # xor. Its documented check value pins down every one of those choices.
    assert crc8(b"123456789") == 0x37


def test_a_frame_is_valid_when_the_crc_over_all_of_it_is_zero():
    # How the firmware checks a frame, so how we build one.
    body = bytes([FrameType.DATA, 0x7F, 0x02]) + adc_payload(0)
    frame = body + bytes([crc8(body)])
    assert len(frame) == 60
    assert crc8(frame) == 0x00


def test_an_adc_packet_fits_the_firmware_s_payload_limit():
    assert frames.ADC_PACKET_SIZE == 56
    assert frames.ADC_PACKET_SIZE <= MAX_PAYLOAD


def test_an_adc_packet_round_trips():
    packet = frames.AdcPacket(99, (0, 1, 2), [(1, 2, 3, 4), (5, 6, 7, 8), (9, 10, 11, 12)])
    assert frames.decode_adc_packet(frames.encode_adc_packet(packet)) == packet


def test_a_payload_bigger_than_the_board_can_hold_is_refused():
    link = LinkSession()
    with pytest.raises(ValueError):
        link.queue(bytes(MAX_PAYLOAD + 1))


# ---- the handshake ------------------------------------------------------


def test_the_board_sends_no_data_until_the_host_answers():
    # The firmware's `link_transmit` gates data on having heard from us. A
    # listener-only console -- which is what this one was -- waits for ever.
    board = device()
    for packet in range(ACK_WINDOW_SIZE):
        board.queue(adc_payload(packet * 3))
    out: list[bytes] = []
    for step in range(100):
        out += board.pending(step * 1.0)
    assert out, "the board should at least be acking"
    assert all(frame[0] == FrameType.ACK for frame in out), \
        "no data frame may leave the board before the host has spoken"


def test_a_session_offers_an_ack_even_before_it_has_heard_anything():
    # This is what kicks the link off against a board that happens to be quiet.
    host = LinkSession()
    out = host.pending(0.0)
    assert [frame[0] for frame in out] == [FrameType.ACK]


def test_the_link_comes_up_and_data_flows():
    wire = Wire()
    for packet in range(ACK_WINDOW_SIZE):
        wire.device.queue(adc_payload(packet * 3))
    wire.run(40)
    assert wire.device.initialised and wire.host.initialised
    assert wire.sample_ids() == list(range(ACK_WINDOW_SIZE * 3))


def test_the_window_keeps_turning_past_one_frame():
    wire = Wire()
    total = ACK_WINDOW_SIZE * 4
    for packet in range(total):
        wire.device.queue(adc_payload(packet * 3))
    wire.run(200)
    assert wire.sample_ids() == list(range(total * 3))
    assert wire.device.queued == 0, "every completed frame should be let go of"


def test_the_frame_bit_alternates_between_frames():
    wire = Wire()
    for packet in range(ACK_WINDOW_SIZE * 2):
        wire.device.queue(adc_payload(packet * 3))
    wire.run(200)
    seen = {bool(f[2] & FRAME_BIT) for f in wire.sniffed if f[0] == FrameType.DATA}
    assert seen == {False, True}


# ---- things going wrong -------------------------------------------------


def test_a_lost_frame_is_retransmitted_and_arrives_in_order():
    wire = Wire(loss={3, 4})
    total = ACK_WINDOW_SIZE * 3
    for packet in range(total):
        wire.device.queue(adc_payload(packet * 3))
    wire.run(300)
    assert wire.sample_ids() == list(range(total * 3)), "nothing may be lost or reordered"
    assert wire.device.counters.retransmits > 0


def test_a_corrupted_frame_is_refused_and_then_recovered():
    wire = Wire(corrupt={3, 4})
    total = ACK_WINDOW_SIZE * 3
    for packet in range(total):
        wire.device.queue(adc_payload(packet * 3))
    wire.run(300)
    assert wire.host.counters.crc_errors == 2
    assert wire.sample_ids() == list(range(total * 3))


def test_frames_that_arrive_out_of_order_are_handed_over_in_order():
    host = LinkSession()
    payloads = [adc_payload(i * 3) for i in range(3)]
    frames_in = []
    for number, payload in enumerate(payloads):
        body = bytes([FrameType.DATA, 0x00, number]) + payload
        frames_in.append(body + bytes([crc8(body)]))

    assert host.feed(frames_in[2], 0.0) == [], "slot 2 cannot be delivered before 0 and 1"
    assert host.feed(frames_in[0], 0.1) == [payloads[0]]
    # The frame that fills the gap releases everything behind it at once.
    assert host.feed(frames_in[1], 0.2) == [payloads[1], payloads[2]]


def test_a_duplicate_frame_is_handed_over_once():
    host = LinkSession()
    payload = adc_payload(0)
    body = bytes([FrameType.DATA, 0x00, 0]) + payload
    frame = body + bytes([crc8(body)])
    assert host.feed(frame, 0.0) == [payload]
    assert host.feed(frame, 0.1) == []


def test_an_unknown_frame_type_is_rejected_not_guessed_at():
    host = LinkSession()
    body = bytes([9, 0x00, 0]) + b"whatever"
    assert host.feed(body + bytes([crc8(body)]), 0.0) == []
    assert host.counters.rejected == 1


def test_a_link_that_goes_quiet_is_torn_down_and_comes_back():
    wire = Wire()
    wire.device.queue(adc_payload(0))
    wire.run(30)
    assert wire.device.initialised

    # The host vanishes: nothing more reaches the board.
    for _ in range(300):
        wire.now_ms += 1.0
        wire.device.pending(wire.now_ms)
    assert not wire.device.initialised
    assert wire.device.counters.resets == 1

    wire.device.queue(adc_payload(3))
    wire.run(60)
    assert wire.device.initialised
    assert 3 in wire.sample_ids()


def test_a_full_outbound_ring_drops_packets_and_says_so():
    # The firmware ignores `queue_raw_tx` failing, which is how samples vanish
    # when the host stops draining. Here it is at least counted.
    board = LinkSession(tx_capacity=4)
    accepted = [board.queue(adc_payload(i * 3)) for i in range(6)]
    assert accepted == [True, True, True, True, False, False]
    assert board.counters.tx_dropped == 2


# ---- commands going the other way ---------------------------------------


def test_the_sample_rate_command_reaches_the_board():
    wire = Wire()
    wire.host.queue(frames.set_sample_rate(2))
    for _ in range(ACK_WINDOW_SIZE - 1):
        wire.host.queue(frames.echo_request(b"rate"))
    # Give the board something to send, so the link has traffic both ways.
    for packet in range(ACK_WINDOW_SIZE):
        wire.device.queue(adc_payload(packet * 3))
    wire.run(200)

    commands = [p for p in wire.device_received
                if p[0] == frames.PacketType.ADC_SET_SAMPLE_RATE]
    assert commands == [frames.set_sample_rate(2)]
    assert wire.host.queued == 0, "a completed frame should free the host's slots too"


def test_a_partial_frame_is_delivered_but_never_released():
    # A property of the protocol worth knowing, not a defect here: slots are
    # freed only when a whole frame of seven has been acknowledged, so a sender
    # that stops short keeps those slots for ever. The payloads do arrive -- the
    # far end has them -- but the queue never empties.
    #
    # The ADC stream never hits this, because the board always has more samples.
    # A host that sends one command and stops does, which is why `_start_link`
    # pads the sample-rate command out to a full frame.
    wire = Wire()
    wire.host.queue(frames.set_sample_rate(2))
    for packet in range(ACK_WINDOW_SIZE * 3):
        wire.device.queue(adc_payload(packet * 3))
    wire.run(200)

    assert [p for p in wire.device_received
            if p[0] == frames.PacketType.ADC_SET_SAMPLE_RATE] == [frames.set_sample_rate(2)]
    assert wire.host.queued == 1, "acknowledged, delivered, and still held"
    assert wire.host.counters.retransmits == 0, "acknowledged, so not resent either"


def test_the_firmware_s_rate_table_is_the_one_we_index_into():
    # `ext_adc.c`'s `sample_rates[]`, in order. The September drop booted at
    # index 3 (OSR 2048, 1953 Sa/s); the October one writes CLOCK_OSR_4096, so
    # it now starts at index 2 -- the rate the bench board has always run at.
    assert frames.SAMPLE_RATES_HZ[2] == pytest.approx(976.5625)
    assert frames.SAMPLE_RATES_HZ[3] == pytest.approx(1953.125)
    assert frames.SAMPLE_RATES_HZ[0] == pytest.approx(244.140625)
    assert frames.FIRMWARE_DEFAULT_RATE_INDEX == 0
    assert frames.nearest_rate_index(976.7137) == 2
    with pytest.raises(ValueError):
        frames.set_sample_rate(len(frames.SAMPLE_RATES_HZ))
