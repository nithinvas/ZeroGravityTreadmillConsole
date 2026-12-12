"""Reads the load-cell board over USB.

Interface 1 is vendor-specific (class 0xFF), so no operating-system driver claims
it: on macOS and Linux alike the backend opens it from user space. Interface 0 is
a HID boot keyboard; it is never touched. Both firmwares present the same
descriptors, so finding and claiming the board is the same either way.

What differs is everything after that. Under `Protocol.RAW` this is a pure
listener: the board streams 64-byte transfers unprompted and we read them. Under
`Protocol.LINK` the board sends no data until we acknowledge it, and then only
seven packets ahead of our last acknowledgement, so the reader has to talk back.
That is why the link layer runs *here*, in the reader thread, rather than
alongside the decoder: an acknowledgement that waits its turn in the event loop's
queue is an acknowledgement that stalls the stream.
"""

from __future__ import annotations

import logging
import queue
import threading
import time
from typing import Any

import usb.backend.libusb1
import usb.core
import usb.util

from treadmill.device.base import (
    DeviceUnavailable,
    LinkState,
    StateChange,
    StateSink,
    Transfer,
    TransferSink,
)
from treadmill.height.link import HeightUnavailable
from treadmill.logs import get_logger, log_event
from treadmill.protocol import frames
from treadmill.protocol.constants import (
    DEFAULT_PROTOCOL,
    PACKET_SIZE,
    USB_COMMAND_ENDPOINT,
    USB_DATA_ENDPOINT,
    USB_DATA_INTERFACE,
    USB_PRODUCT_ID,
    USB_VENDOR_ID,
    Protocol,
)
from treadmill.protocol.link import ACK_WINDOW_SIZE, MAX_PAYLOAD, LinkSession

log = get_logger("usb")

HEX_DUMP_TRANSFERS = 5
#: Resending a packet the instant another frame arrives, which is what the
#: firmware does, would put the same bytes on the wire a thousand times a second.
#: The board acknowledges within a millisecond or two, so this only ever fires
#: when something is genuinely lost.
LINK_RETRANSMIT_MS = 20.0
#: Link frames are written from the same thread that reads samples, so a write
#: that blocks stalls the stream. Short, because a late acknowledgement is worth
#: nothing: the next one is along in a few milliseconds.
LINK_WRITE_TIMEOUT_MS = 20
#: Application payloads moved from the event loop into the link per pass. The
#: reader wakes on every transfer -- hundreds a second while streaming -- so a
#: handful is plenty and keeps one caller from monopolising the window.
OUTBOUND_PER_POLL = 4


def libusb_backend() -> Any:
    """libusb from the `libusb-package` wheel if present, else the system library."""
    try:
        import libusb_package

        backend = usb.backend.libusb1.get_backend(find_library=libusb_package.find_library)
        if backend is not None:
            return backend
    except ImportError:
        pass
    return usb.backend.libusb1.get_backend()


def describe(dev: Any) -> dict[str, Any]:
    info: dict[str, Any] = {
        "vid": f"{dev.idVendor:04x}",
        "pid": f"{dev.idProduct:04x}",
        "bcd_device": f"{dev.bcdDevice:04x}",
        "bus": getattr(dev, "bus", None),
        "address": getattr(dev, "address", None),
    }
    for key, index in (("manufacturer", dev.iManufacturer), ("product", dev.iProduct),
                       ("serial", dev.iSerialNumber)):
        try:
            info[key] = usb.util.get_string(dev, index) if index else None
        except (usb.core.USBError, ValueError, NotImplementedError):
            info[key] = None
    return info


class UsbSource:
    name = "usb"

    def __init__(
        self,
        vid: int = USB_VENDOR_ID,
        pid: int = USB_PRODUCT_ID,
        interface: int = USB_DATA_INTERFACE,
        endpoint: int = USB_DATA_ENDPOINT,
        command_endpoint: int = USB_COMMAND_ENDPOINT,
        read_timeout_ms: int = 200,
        max_consecutive_timeouts: int = 25,
        retry_s: float = 1.0,
        protocol: Protocol = DEFAULT_PROTOCOL,
        rate_index: int | None = None,
    ) -> None:
        self._vid = vid
        self._pid = pid
        self._interface = interface
        self._endpoint = endpoint
        self._command_endpoint = command_endpoint
        self._timeout_ms = read_timeout_ms
        self._max_timeouts = max_consecutive_timeouts
        self._retry_s = retry_s
        self.protocol = Protocol(protocol)
        #: Which entry of the firmware's sample-rate table to ask for once the
        #: link is up. None leaves the board at whatever `ext_adc_init` chose.
        self._rate_index = rate_index
        self._segment = 0
        self.timeouts = 0
        #: The live link, for the diagnostics screen. None under `Protocol.RAW`.
        self.link: LinkSession | None = None
        #: Link frames the board would not take in time. A few are unremarkable;
        #: a steady stream of them means the stream is starved of acknowledgements.
        self.link_write_timeouts = 0
        #: Payloads waiting to go out, written from the event loop and drained
        #: by the reader thread. `LinkSession` is a plain dataclass whose deques
        #: and counters are mutated inside `feed`/`pending`; it is not thread
        #: safe and should not be made so. This queue is the handover instead,
        #: so the link is only ever touched by the thread that owns it.
        self._outbound: queue.SimpleQueue[bytes] = queue.SimpleQueue()
        #: Payloads the link refused because its own ring was full.
        self.link_tx_refused = 0
        #: The claimed device, published for `send`. Written by the reader thread
        #: and read by the event loop, so every touch takes the lock below.
        self._device: Any = None
        self._device_lock = threading.Lock()

    def send(self, payload: bytes) -> None:
        """Writes one command frame to the board's bulk OUT endpoint.

        Blocking, and called from a worker thread rather than the event loop.
        The lock keeps it from racing the reader's teardown on unplug — libusb
        will happily write to a handle that is being released, and the crash
        lands in the reader thread where it is hardest to explain.
        """
        if self.protocol is Protocol.LINK:
            # This endpoint is the link layer's input now. Raw bytes put on it
            # fail the link's checksum and are discarded, and behind it this
            # firmware has no UART relay and no stepper code at all, so there is
            # nothing to reach. Refusing is honest; writing would not be.
            raise HeightUnavailable(
                "This board's firmware has no belt-height support: the command "
                "endpoint carries the load-cell link instead."
            )
        with self._device_lock:
            dev = self._device
            if dev is None:
                raise HeightUnavailable(
                    "The board is not connected, so the command cannot be sent."
                )
            written = dev.write(self._command_endpoint, payload, timeout=self._timeout_ms)
        if written != len(payload):
            raise OSError(f"short command write: {written} of {len(payload)} bytes")

    def _start_link(self, dev: Any) -> LinkSession | None:
        """Brings up the link layer for a fresh connection, under `Protocol.LINK`.

        The sample-rate command goes out with six echoes behind it, which looks
        odd and is not. The board frees its outbound slots only when a whole
        seven-packet frame has been acknowledged, so a host that sends one packet
        and stops leaves that packet in slot zero being resent for ever. Seven
        packets complete the frame, the board clears all seven, and the echoes
        come back as proof the round trip works.
        """
        if self.protocol is not Protocol.LINK:
            self.link = None
            return None
        self._discard_outbound()
        link = LinkSession(retransmit_threshold_ms=LINK_RETRANSMIT_MS)
        if self._rate_index is not None:
            link.queue(frames.set_sample_rate(self._rate_index))
            for _ in range(ACK_WINDOW_SIZE - 1):
                link.queue(frames.echo_request(b"rate"))
            log_event(log, logging.INFO, "usb.link_rate_requested",
                      f"Asking the board for {frames.SAMPLE_RATES_HZ[self._rate_index]:g} Sa/s",
                      rate_index=self._rate_index, segment=self._segment)
        self.link = link
        # Nothing arrives until the board has heard from us at least once.
        self._write_frames(dev, link.pending(time.monotonic() * 1000.0))
        return link

    def _write_frames(self, dev: Any, out: list[bytes]) -> None:
        """Puts link frames on the bulk OUT endpoint, newest last.

        A frame that will not go out is dropped rather than retried: this runs in
        the thread that reads samples, and the link's own retransmission covers
        anything that mattered. Only a write that fails for a reason other than
        the endpoint being busy is allowed to bring the connection down.
        """
        for frame in out:
            try:
                with self._device_lock:
                    if self._device is None:
                        return
                    dev.write(self._command_endpoint, frame, timeout=LINK_WRITE_TIMEOUT_MS)
            except usb.core.USBTimeoutError:
                self.link_write_timeouts += 1

    def queue_payload(self, payload: bytes) -> None:
        """Offers one application payload for the link to carry. Any thread.

        Does not touch the `LinkSession` -- that belongs to the reader thread.
        Returns as soon as the payload is handed over; there is no confirmation
        that the board acted on it, because the protocol offers none.
        """
        if self.protocol is not Protocol.LINK:
            raise DeviceUnavailable(
                "This board is not running the link protocol, so there is "
                "nothing to send application packets to."
            )
        if not payload or len(payload) > MAX_PAYLOAD:
            raise ValueError(f"a payload is 1..{MAX_PAYLOAD} bytes, got {len(payload)}")
        with self._device_lock:
            if self._device is None:
                raise DeviceUnavailable("The board is not connected.")
        self._outbound.put(bytes(payload))

    @property
    def outbound_depth(self) -> int:
        return self._outbound.qsize()

    def _drain_outbound(self, link: LinkSession) -> None:
        """Moves queued payloads into the link. Reader thread only."""
        for _ in range(OUTBOUND_PER_POLL):
            try:
                payload = self._outbound.get_nowait()
            except queue.Empty:
                return
            if not link.queue(payload):
                self.link_tx_refused += 1

    def _discard_outbound(self) -> None:
        """Throws away anything queued while the board was away.

        A pump command written when the cable was out must never be applied
        minutes later when it comes back.
        """
        while True:
            try:
                self._outbound.get_nowait()
            except queue.Empty:
                return

    def run(self, sink: TransferSink, on_state: StateSink, stop: threading.Event) -> None:
        backend = libusb_backend()
        if backend is None:
            log_event(log, logging.ERROR, "usb.no_backend", "libusb could not be loaded")
            on_state(StateChange(LinkState.STOPPED, "libusb could not be loaded"))
            return
        announced_waiting = False
        while not stop.is_set():
            dev = usb.core.find(idVendor=self._vid, idProduct=self._pid, backend=backend)
            if dev is None:
                if not announced_waiting:
                    log_event(log, logging.INFO, "usb.waiting",
                              f"Waiting for the board {self._vid:04x}:{self._pid:04x}")
                    on_state(StateChange(LinkState.WAITING, "Board not found; is it plugged in?"))
                    announced_waiting = True
                stop.wait(self._retry_s)
                continue
            announced_waiting = False
            try:
                self._stream(dev, sink, on_state, stop)
            except usb.core.USBError as error:
                log_event(log, logging.WARNING, "usb.disconnected", f"USB link lost: {error}",
                          errno=getattr(error, "errno", None))
                on_state(StateChange(LinkState.DISCONNECTED, str(error), segment=self._segment))
            except Exception as error:  # never let the reader thread die silently
                log.exception("Unexpected USB reader failure", extra={"event": "usb.reader_failed",
                                                                       "fields": {}})
                on_state(StateChange(LinkState.DISCONNECTED, repr(error), segment=self._segment))
            finally:
                try:
                    usb.util.dispose_resources(dev)
                except Exception:
                    pass
            stop.wait(self._retry_s)
        on_state(StateChange(LinkState.STOPPED, "Reader stopped"))

    def _stream(self, dev: Any, sink: TransferSink, on_state: StateSink, stop: threading.Event) -> None:
        try:
            dev.get_active_configuration()
        except usb.core.USBError:
            dev.set_configuration()
        try:
            if dev.is_kernel_driver_active(self._interface):
                dev.detach_kernel_driver(self._interface)
        except (NotImplementedError, usb.core.USBError):
            pass  # macOS has no detach and binds no driver to a vendor-class interface
        usb.util.claim_interface(dev, self._interface)
        with self._device_lock:
            self._device = dev

        self._segment += 1
        info = describe(dev)
        log_event(log, logging.INFO, "usb.connected",
                  f"Board connected: {info.get('manufacturer')} {info.get('product')}",
                  segment=self._segment, **info)
        on_state(StateChange(LinkState.STREAMING, "Streaming", device=info, segment=self._segment))

        link = self._start_link(dev)
        consecutive_timeouts = 0
        dumped = 0
        try:
            while not stop.is_set():
                try:
                    raw = dev.read(self._endpoint, PACKET_SIZE, timeout=self._timeout_ms)
                except usb.core.USBTimeoutError:
                    consecutive_timeouts += 1
                    self.timeouts += 1
                    if consecutive_timeouts >= self._max_timeouts:
                        raise usb.core.USBError(
                            f"no data for {consecutive_timeouts * self._timeout_ms} ms"
                        ) from None
                    if link is not None:
                        # The board only speaks when spoken to, so keep offering.
                        self._drain_outbound(link)
                        self._write_frames(dev, link.pending(time.monotonic() * 1000.0))
                    continue
                arrival = time.monotonic_ns()
                consecutive_timeouts = 0
                data = bytes(raw)
                if dumped < HEX_DUMP_TRANSFERS:
                    dumped += 1
                    log_event(log, logging.INFO, "usb.rx_hex", f"rx[{dumped}] {data.hex(' ')}",
                              length=len(data), segment=self._segment)
                if link is None:
                    sink(Transfer(arrival_ns=arrival, data=data, segment=self._segment))
                    continue
                now_ms = time.monotonic() * 1000.0
                payloads = link.feed(data, now_ms)
                self._drain_outbound(link)
                # Answer before handing the payloads on: the board's window does
                # not move until this acknowledgement reaches it.
                self._write_frames(dev, link.pending(now_ms))
                for payload in payloads:
                    sink(Transfer(arrival_ns=arrival, data=payload, segment=self._segment))
        finally:
            try:
                with self._device_lock:
                    self._device = None
                usb.util.release_interface(dev, self._interface)
            except Exception:
                pass
