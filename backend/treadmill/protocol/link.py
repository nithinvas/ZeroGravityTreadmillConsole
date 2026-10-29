"""The new firmware's reliable link layer, as the host end of it.

A port of `firmware/ipc/src/dll.c`, deliberately faithful: the two ends have to
agree bit for bit, and the firmware is the side we cannot change. Every frame on
the wire is::

    offset  size  field
    0       1     frame type: DATA 0, ACK 1, DEBUG 2, LINK_RESET 3
    1       1     ack bitfield -- which of the sender's seven receive slots are filled
    2       1     packet number 0..6 in the low bits, frame bit in bit 7  (DATA only)
    3       n     application payload, at most 60 bytes
    3+n     1     CRC-8/GSM-A, polynomial 0x1D, initial value 0x00

The CRC covers the whole frame, and a frame is valid when the CRC computed over
every byte *including* the CRC byte comes out `0x00`. That is how the firmware
checks it, so it is how we check it.

Two things about this protocol matter more than the framing:

* **The board says nothing useful until we talk to it.** `link_transmit` only
  sends data when `initialised && packet_received`, and `initialised` is set only
  on receiving a frame from us that passes CRC. Until then the board emits a
  three-byte ACK roughly every millisecond and nothing else. A listener-only host
  waits forever while looking perfectly connected.
* **It is a seven-slot sliding window.** The board frees a slot only once we have
  acknowledged all seven, so an ACK has to go back promptly or the stream stalls.
  `pending` therefore forces an ACK the moment a frame completes, which plain
  `dll.c` leaves to its one-millisecond timer.

Deliberately free of I/O and of any clock of its own: time arrives as an argument
so a test can drive two of these against each other and watch the whole handshake.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from enum import IntEnum

#: `LINK_ACK_WINDOW_SIZE`. The frame bit is bit 7, immediately above the window.
ACK_WINDOW_SIZE = 7
FRAME_BIT = 1 << ACK_WINDOW_SIZE
WINDOW_MASK = FRAME_BIT - 1

#: `LINK_OVERHEAD`: type, ack, packet number, CRC.
OVERHEAD = 4
#: `USB_MTU`, fixed by the CH32X035's USB hardware.
USB_MTU = 64
#: `APPLICATION_MAX_DATA_SIZE`.
MAX_PAYLOAD = USB_MTU - OVERHEAD

#: The thresholds `application_init` passes to `link_init`, in milliseconds.
RESET_THRESHOLD_MS = 100.0
RETRANSMIT_THRESHOLD_MS = 0.0
#: The firmware acks every millisecond. We do not need to: one ack per completed
#: frame keeps the window turning, and seven packets is 10.7 ms of samples at the
#: board's default rate. Fewer writes, same throughput.
ACK_THRESHOLD_MS = 3.0

_CRC_POLYNOMIAL = 0x1D


def _crc_table(polynomial: int = _CRC_POLYNOMIAL) -> tuple[int, ...]:
    """`generate_crc_table` from `main.c`: MSB-first, no reflection."""
    table = []
    for i in range(256):
        crc = i
        for _ in range(8):
            crc = ((crc << 1) ^ polynomial) & 0xFF if crc & 0x80 else (crc << 1) & 0xFF
        table.append(crc)
    return tuple(table)


CRC_TABLE = _crc_table()


def crc8(data: bytes) -> int:
    """CRC-8/GSM-A over `data`, starting from `crc_start` = 0x00."""
    crc = 0
    for byte in data:
        crc = CRC_TABLE[crc ^ byte]
    return crc


class FrameType(IntEnum):
    DATA = 0
    ACK = 1
    DEBUG = 2
    LINK_RESET = 3


class ByteIndex(IntEnum):
    TYPE = 0
    ACK = 1
    NUMBER = 2
    DATA_START = 3


@dataclass
class LinkCounters:
    frames_in: int = 0
    frames_out: int = 0
    payloads_in: int = 0
    crc_errors: int = 0
    #: Frames dropped for a bad packet number, a stale frame bit or an unknown type.
    rejected: int = 0
    #: Times the board went quiet long enough for the link to be torn down.
    resets: int = 0
    retransmits: int = 0
    #: Payloads the application offered when the outbound queue was full.
    tx_dropped: int = 0


@dataclass
class LinkSession:
    """One end of the link. The firmware runs the same state machine.

    `mtu` is the largest application payload, matching the far end's
    `APPLICATION_MAX_DATA_SIZE`; `tx_capacity` stands in for the firmware's
    1800-byte outbound ring, which holds about thirty ADC packets.
    """

    mtu: int = MAX_PAYLOAD
    reset_threshold_ms: float = RESET_THRESHOLD_MS
    ack_threshold_ms: float = ACK_THRESHOLD_MS
    retransmit_threshold_ms: float = RETRANSMIT_THRESHOLD_MS
    tx_capacity: int = 30

    initialised: bool = False
    counters: LinkCounters = field(default_factory=LinkCounters)

    _staged_transmit_ack: int = 0
    _transmit_ack: int = 0
    _receive_ack: int = 0
    _receive_index: int = 0
    _packet_received: bool = False
    _rob: list[bytes | None] = field(default_factory=lambda: [None] * ACK_WINDOW_SIZE)
    _retransmit_count: list[int] = field(default_factory=lambda: [0] * ACK_WINDOW_SIZE)
    _sent_at_ms: list[float] = field(default_factory=lambda: [0.0] * ACK_WINDOW_SIZE)
    _tx: deque[bytes] = field(default_factory=deque)
    _outbox: list[bytes] = field(default_factory=list)
    _last_receive_ms: float = 0.0
    _last_ack_ms: float = float("-inf")
    _frame_completed: bool = False

    # ---- application side ------------------------------------------------

    def queue(self, payload: bytes) -> bool:
        """Offers one application payload. False when the outbound ring is full."""
        if not payload or len(payload) > self.mtu:
            raise ValueError(f"a payload is 1..{self.mtu} bytes, got {len(payload)}")
        if len(self._tx) >= self.tx_capacity:
            self.counters.tx_dropped += 1
            return False
        self._tx.append(bytes(payload))
        return True

    @property
    def queued(self) -> int:
        return len(self._tx)

    # ---- wire side -------------------------------------------------------

    def feed(self, frame: bytes, now_ms: float) -> list[bytes]:
        """Takes one received frame; returns the payloads it completes, in order.

        A frame may deliver nothing (an ACK, a duplicate) or several payloads at
        once, when it is the one that fills a gap in the reorder buffer.
        """
        self.counters.frames_in += 1
        if len(frame) < 2 or crc8(frame) != 0x00:
            self.counters.crc_errors += 1
            return []
        body = frame[:-1]
        kind = body[ByteIndex.TYPE]

        if kind == FrameType.DATA:
            if len(body) < ByteIndex.DATA_START:
                self.counters.rejected += 1
                return []
            number = body[ByteIndex.NUMBER]
            if (self._receive_ack & FRAME_BIT) != (number & FRAME_BIT):
                # From the frame before or after this one: already handled, or too early.
                self.counters.rejected += 1
                return []
            number &= WINDOW_MASK
            if number >= ACK_WINDOW_SIZE:
                self.counters.rejected += 1
                return []
            self._staged_transmit_ack = body[ByteIndex.ACK]
            self._receive_ack |= 1 << number
            self._rob[number] = body[ByteIndex.DATA_START:]
            self._last_receive_ms = now_ms
        elif kind == FrameType.ACK:
            if len(body) <= ByteIndex.ACK:
                self.counters.rejected += 1
                return []
            self._staged_transmit_ack = body[ByteIndex.ACK]
            self._last_receive_ms = now_ms
        elif kind == FrameType.DEBUG:
            return []  # for whatever is watching the bus, not for us
        elif kind == FrameType.LINK_RESET:
            self._receive_index = 0
            self._receive_ack = 0
            self._transmit_ack = 0
            return []
        else:
            self.counters.rejected += 1
            return []

        payloads = self._dispatch()
        self._advance_frame()

        if not self.initialised:
            # Tell the far end to start from a clean window, exactly as dll.c does
            # on its first good frame.
            self._emit(bytes([FrameType.LINK_RESET, 0]))
            self.initialised = True

        self._packet_received = True
        self.counters.payloads_in += len(payloads)
        return payloads

    def pending(self, now_ms: float) -> list[bytes]:
        """The frames to put on the wire now. Call after `feed`, and on idle."""
        if self.initialised and (now_ms - self._last_receive_ms) > self.reset_threshold_ms:
            self._deactivate()

        transmitted = 0
        if self.initialised and self._packet_received:
            self._packet_received = False
            if (self._transmit_ack & FRAME_BIT) != (self._staged_transmit_ack & FRAME_BIT):
                # The far end has taken the whole frame: let go of those payloads.
                for index in range(ACK_WINDOW_SIZE):
                    if self._tx:
                        self._tx.popleft()
                    self._retransmit_count[index] = 0
            self._transmit_ack = self._staged_transmit_ack
            transmitted = self._transmit_window(now_ms)

        # An ack is what frees the far end's window, so send one whenever a frame
        # has just completed, and otherwise no faster than the threshold.
        due = (now_ms - self._last_ack_ms) >= self.ack_threshold_ms
        if transmitted == 0 and (self._frame_completed or due):
            self._last_ack_ms = now_ms
            self._emit(bytes([FrameType.ACK, self._receive_ack]))
        self._frame_completed = False

        frames, self._outbox = self._outbox, []
        self.counters.frames_out += len(frames)
        return frames

    # ---- internals -------------------------------------------------------

    def _emit(self, body: bytes) -> None:
        self._outbox.append(body + bytes([crc8(body)]))

    def _transmit_window(self, now_ms: float) -> int:
        sent = 0
        for index in range(ACK_WINDOW_SIZE):
            if self._transmit_ack & (1 << index):
                continue  # the far end already has it
            if index >= len(self._tx):
                break
            first = self._retransmit_count[index] == 0
            if not first and (now_ms - self._sent_at_ms[index]) < self.retransmit_threshold_ms:
                continue
            header = bytes([
                FrameType.DATA,
                self._receive_ack,
                index | (self._transmit_ack & FRAME_BIT),
            ])
            self._emit(header + self._tx[index])
            if not first:
                self.counters.retransmits += 1
            self._retransmit_count[index] += 1
            self._sent_at_ms[index] = now_ms
            sent += 1
        return sent

    def _dispatch(self) -> list[bytes]:
        """Hands the application every slot that is now in order."""
        payloads: list[bytes] = []
        while self._receive_index < ACK_WINDOW_SIZE:
            payload = self._rob[self._receive_index]
            if payload is None:
                break
            payloads.append(payload)
            self._rob[self._receive_index] = None
            self._receive_index += 1
        return payloads

    def _advance_frame(self) -> None:
        """Toggles the frame bit once all seven slots are filled and handed on.

        The far end reads the toggle as "that frame is done" and starts the next.
        """
        if (self._receive_ack & WINDOW_MASK) != WINDOW_MASK:
            return
        if self._receive_index != ACK_WINDOW_SIZE:
            return
        self._receive_index = 0
        self._receive_ack = (self._receive_ack & FRAME_BIT) ^ FRAME_BIT
        self._rob = [None] * ACK_WINDOW_SIZE
        self._frame_completed = True

    def _deactivate(self) -> None:
        """The far end went quiet: drop the link and wait for it to come back."""
        self.counters.resets += 1
        self.initialised = False
        self._receive_ack = 0
        self._transmit_ack = 0
        self._staged_transmit_ack = 0
        self._receive_index = 0
        self._rob = [None] * ACK_WINDOW_SIZE
        self._retransmit_count = [0] * ACK_WINDOW_SIZE
        self._frame_completed = False
