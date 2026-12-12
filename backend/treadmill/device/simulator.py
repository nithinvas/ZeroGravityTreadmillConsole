"""A software load-cell board, for development and tests without hardware.

`SimulatedBoard` produces real 64-byte transfers at the configured rate, so
everything from the decoder upwards runs exactly as with the bench board. It can
also reproduce the firmware's `payload_index += 1` packing bug, to demonstrate
that the backend detects it.

`SimulatedLinkBoard` below is the same deck behind the newer firmware's reliable
link layer, for the protocol we have no board to test against yet.
"""

from __future__ import annotations

import logging
import math
import random
import threading
import time

from treadmill.bws.chamber import ChamberModel
from treadmill.device.base import LinkState, StateChange, StateSink, Transfer, TransferSink
from treadmill.device.gait_model import GaitModel
from treadmill.logs import get_logger, log_event
from treadmill.protocol import frames
from treadmill.protocol.constants import DEFAULT_NOMINAL_RATE_HZ, SAMPLES_PER_PACKET, Protocol
from treadmill.protocol.decoder import Quad, encode_packet
from treadmill.protocol.link import ACK_WINDOW_SIZE, LinkSession

log = get_logger("usb")

#: Corner spacing the "gait" walker is drawn for, m (the rig's deck).
GAIT_DECK_LENGTH_M = 0.77
GAIT_DECK_WIDTH_M = 0.48

#: `BMP280_READ_INTERVAL_MS` -- the board sends a reading this often, whether
#: or not the sensor has taken a new one.
PRESSURE_INTERVAL_MS = 50.0

# Zero offsets and per-cell sensitivities from the four-corner calibration made on
# the bench board (firmware 0100, 14.68 kg reference), so the simulator reads
# correctly with the saved default coefficients.
ZERO_OFFSETS = (-553_477, 405_763, -549_397, -63_667)
CELL_COUNTS_PER_KG = (-22_442.38, -21_816.8, -22_406.59, -21_849.17)


class SimulatedBoard:
    #: A bare 64-byte stream, like the bench board.
    protocol = Protocol.RAW

    def __init__(
        self,
        rate_hz: float = DEFAULT_NOMINAL_RATE_HZ,
        packing_bug: bool = False,
        walker_kg: float = 60.0,
        cadence_spm: float = 105.0,
        noise_counts: float = 150.0,
        seed: int = 1,
    ) -> None:
        self.name = "simulator (packing bug)" if packing_bug else "simulator"
        self._rate = rate_hz
        self._bug = packing_bug
        self._walker_kg = walker_kg
        self._stride_hz = cadence_spm / 120.0
        self._noise = noise_counts
        self._rng = random.Random(seed)
        #: "walking", "gait", "static" (a weight at x, y) or "empty". Changed live
        #: from the API. "walking" is a simple sway, kept for the step tests;
        #: "gait" is a real two-footed walker that draws a butterfly.
        self.mode = "walking"
        self.gait = GaitModel(seed=seed)
        #: 0..1 of the walker's weight currently carried by the balloon. Set by
        #: `SimulatedLinkBoard` from its chamber, so inflating really does
        #: unload the deck and a calibration sweep finds real points.
        self.offload_fraction = 0.0
        self.static_kg = 20.0
        self.static_x = 0.5  # 0 = left edge, 1 = right edge
        self.static_y = 0.5  # 0 = top edge, 1 = bottom edge

    def set_load(self, mode: str, kg: float = 0.0, x: float = 0.5, y: float = 0.5) -> None:
        if mode not in ("walking", "gait", "static", "empty"):
            raise ValueError(f"unknown simulator mode {mode!r}")
        self.mode = mode
        self.static_kg = max(0.0, kg)
        self.static_x = min(1.0, max(0.0, x))
        self.static_y = min(1.0, max(0.0, y))

    def sample(self, index: int) -> Quad:
        """The four channels at sample `index`: the current load plus noise."""
        carried = 1.0 - min(1.0, max(0.0, self.offload_fraction))
        if self.mode == "gait":
            kg, x, y = self.gait.at(index / self._rate)
            kg *= carried
            px = kg * x / (GAIT_DECK_WIDTH_M / 2)
            py = kg * y / (GAIT_DECK_LENGTH_M / 2)
            corners = ((kg + py - px) / 4, (kg + py + px) / 4, (kg + px - py) / 4, (kg - px - py) / 4)
            return tuple(  # type: ignore[return-value]
                int(zero + c * v + self._rng.gauss(0.0, self._noise))
                for zero, c, v in zip(ZERO_OFFSETS, CELL_COUNTS_PER_KG, corners, strict=True)
            )
        if self.mode != "walking":
            kg = (self.static_kg if self.mode == "static" else 0.0) * carried
            x, y = self.static_x, self.static_y
            # A rigid plate on four supports: each corner's share falls off linearly with distance.
            static_shares = ((1 - x) * (1 - y), x * (1 - y), x * y, (1 - x) * y)
            return tuple(  # type: ignore[return-value]
                int(zero + c * kg * share + self._rng.gauss(0.0, self._noise))
                for zero, c, share in zip(ZERO_OFFSETS, CELL_COUNTS_PER_KG, static_shares, strict=True)
            )
        t = index / self._rate
        phase = 2 * math.pi * self._stride_hz * t
        left = 0.5 + 0.35 * math.sin(phase)  # lateral weight shift, once per stride
        front = 0.5 + 0.2 * math.cos(2 * phase)  # fore-aft, once per step
        load = self._walker_kg * carried * (1.0 + 0.1 * math.sin(2 * phase))
        shares = (left * front, (1 - left) * front, (1 - left) * (1 - front), left * (1 - front))
        return tuple(  # type: ignore[return-value]
            int(zero + c * load * share + self._rng.gauss(0.0, self._noise))
            for zero, c, share in zip(ZERO_OFFSETS, CELL_COUNTS_PER_KG, shares, strict=True)
        )

    def packet(self, first_index: int) -> bytes:
        if not self._bug:
            return encode_packet([self.sample(first_index + k) for k in range(SAMPLES_PER_PACKET)])
        # The firmware bug: 16 successive readings, keeping only channel 0 of each.
        channel0 = [self.sample(first_index + k)[0] for k in range(16)]
        return encode_packet([tuple(channel0[i:i + 4]) for i in range(0, 16, 4)])  # type: ignore[misc]

    def run(self, sink: TransferSink, on_state: StateSink, stop: threading.Event) -> None:
        samples_per_transfer = 16 if self._bug else SAMPLES_PER_PACKET
        period_ns = 1e9 * samples_per_transfer / self._rate
        device = {"vid": "sim", "pid": "sim", "product": self.name, "bcd_device": "0000"}
        log_event(log, logging.INFO, "usb.connected", f"Connected to {self.name}", segment=1)
        on_state(StateChange(LinkState.STREAMING, "Streaming", device=device, segment=1))
        start = time.monotonic_ns()
        sent = 0
        while not stop.is_set():
            data = self.packet(sent * samples_per_transfer)
            sink(Transfer(arrival_ns=time.monotonic_ns(), data=data, segment=1))
            sent += 1
            # Paced against a deadline so the long-run rate is exact despite sleep granularity.
            wait_ns = start + sent * period_ns - time.monotonic_ns()
            if wait_ns > 0:
                stop.wait(wait_ns / 1e9)
        on_state(StateChange(LinkState.STOPPED, "Simulator stopped"))


class SimulatedLinkBoard:
    """A board running the firmware the team sent, link layer and all.

    Both ends of the link run here, the real `LinkSession` on each side, trading
    frames in memory the way they would over the bulk endpoints. That is more
    than a convenience: the handshake, the seven-slot window and the frame bit
    are the parts most likely to be wrong, and this is the only way to exercise
    them until a board is flashed. It also means `--source sim-link` drives the
    whole console, screens included, against the new protocol.

    The device side mirrors `ext_adc_poll` and `application_poll`: three samples
    per packet with the board's millisecond clock in front of them, an outbound
    ring about thirty packets deep that silently drops a packet when it is full,
    and `ADC_SET_SAMPLE_RATE` and `ECHO_REQUEST` handled as the firmware handles
    them.
    """

    protocol = Protocol.LINK

    #: `application_tx_buffer` is 1800 bytes of 57-byte entries.
    TX_RING_PACKETS = 1800 // (frames.ADC_PACKET_SIZE + 1)

    def __init__(
        self,
        rate_index: int = frames.FIRMWARE_DEFAULT_RATE_INDEX,
        board: SimulatedBoard | None = None,
        chamber: ChamberModel | None = None,
    ) -> None:
        self.name = "simulator (new firmware link)"
        self._board = board if board is not None else SimulatedBoard()
        self._rate_index = rate_index
        #: None means a board with no pump fitted: the triac command is
        #: accepted and ignored and no pressure is sent, which is exactly the
        #: pre-pump firmware. Every test written before this still passes.
        self.chamber = chamber
        #: Height commands the firmware would swallow. `main.c` never starts
        #: the stepper, so counting these catches the console sending one.
        self.stepper_commands_ignored = 0
        self._outbound: list[bytes] = []
        self._outbound_lock = threading.Lock()
        self._pressure_due_ms = 0.0
        #: Exposed so a test can see what the host asked for and what came back.
        self.echoes = 0
        #: The host end of the simulated link, so diagnostics read the same here
        #: as against a board.
        self.link: LinkSession | None = None

    # The API screen drives load through these, same as the raw simulator.
    @property
    def mode(self) -> str:
        return self._board.mode

    def set_load(self, mode: str, kg: float = 0.0, x: float = 0.5, y: float = 0.5) -> None:
        self._board.set_load(mode, kg, x, y)

    @property
    def gait(self) -> GaitModel:
        return self._board.gait

    @property
    def rate_hz(self) -> float:
        return frames.SAMPLE_RATES_HZ[self._rate_index]

    def queue_payload(self, payload: bytes) -> None:
        """Same handover as `UsbSource`, so a controller cannot tell them apart."""
        with self._outbound_lock:
            self._outbound.append(bytes(payload))

    @property
    def outbound_depth(self) -> int:
        with self._outbound_lock:
            return len(self._outbound)

    def run(self, sink: TransferSink, on_state: StateSink, stop: threading.Event) -> None:
        device = LinkSession(ack_threshold_ms=1.0, retransmit_threshold_ms=0.0,
                             tx_capacity=self.TX_RING_PACKETS)
        host = LinkSession(retransmit_threshold_ms=20.0)
        self.link = host
        host.queue(frames.set_sample_rate(self._rate_index))
        for _ in range(ACK_WINDOW_SIZE - 1):
            host.queue(frames.echo_request(b"rate"))
        with self._outbound_lock:
            self._outbound.clear()

        info = {"vid": "sim", "pid": "sim", "product": self.name, "bcd_device": "0100"}
        log_event(log, logging.INFO, "usb.connected", f"Connected to {self.name}", segment=1)
        on_state(StateChange(LinkState.STREAMING, "Streaming", device=info, segment=1))

        start_ns = time.monotonic_ns()
        last_ms = 0.0
        self._pressure_due_ms = 0.0
        produced = 0          # ADC packets the device has built
        to_device: list[bytes] = []
        to_host: list[bytes] = []
        while not stop.is_set():
            now_ns = time.monotonic_ns()
            now_ms = (now_ns - start_ns) / 1e6

            # --- the device: read the ADC, pack three samples, queue a packet ---
            due = int(now_ms * self.rate_hz / 1000.0) // frames.SAMPLES_PER_ADC_PACKET
            while produced < due:
                first = produced * frames.SAMPLES_PER_ADC_PACKET
                base_ms = round(1000.0 * first / self.rate_hz)
                offsets = tuple(
                    min(255, round(1000.0 * k / self.rate_hz))
                    for k in range(frames.SAMPLES_PER_ADC_PACKET)
                )
                packet = frames.AdcPacket(
                    device_ms=base_ms,
                    offsets_ms=offsets,
                    samples=[self._board.sample(first + k)
                             for k in range(frames.SAMPLES_PER_ADC_PACKET)],
                )
                # queue returning False is the firmware's silent drop.
                device.queue(frames.encode_adc_packet(packet))
                produced += 1

            # --- the chamber, and the pressure it reports ---
            if self.chamber is not None:
                self.chamber.advance(max(0.0, (now_ms - last_ms) / 1000.0))
                self._board.offload_fraction = self.chamber.offload_fraction()
                while now_ms >= self._pressure_due_ms:
                    self._pressure_due_ms += PRESSURE_INTERVAL_MS
                    device.queue(frames.encode_pressure_packet(frames.PressurePacket(
                        device_ms=int(now_ms), psi=self.chamber.sensor_psi(),
                    )))
            last_ms = now_ms

            # --- anything the console asked us to send ---
            with self._outbound_lock:
                outbound, self._outbound = self._outbound, []
            for payload in outbound:
                host.queue(payload)

            # --- the wire, both directions ---
            for frame in to_device:
                for payload in device.feed(frame, now_ms):
                    self._handle_on_device(payload, device)
            to_device = []
            to_host += device.pending(now_ms)

            arrival_ns = time.monotonic_ns()
            for frame in to_host:
                for payload in host.feed(frame, now_ms):
                    sink(Transfer(arrival_ns=arrival_ns, data=payload, segment=1))
            to_host = []
            to_device += host.pending(now_ms)

            # One ADC packet is 1.5 ms at the board's default rate; waking twice
            # per packet keeps the window turning without spinning a core.
            stop.wait(0.5 * frames.SAMPLES_PER_ADC_PACKET / self.rate_hz)
        on_state(StateChange(LinkState.STOPPED, "Simulator stopped"))

    def _handle_on_device(self, payload: bytes, device: LinkSession) -> None:
        """`application_poll`: echo what is echoable, obey the rate command."""
        if not payload:
            return
        kind = payload[0]
        if kind == frames.PacketType.ECHO_REQUEST:
            self.echoes += 1
            device.queue(bytes([frames.PacketType.ECHO_RESPONSE]) + payload[1:])
        elif kind == frames.PacketType.ADC_SET_SAMPLE_RATE and len(payload) >= 2:
            index = payload[1]
            if index < len(frames.SAMPLE_RATES_HZ):
                self._rate_index = index
        elif kind == frames.PacketType.TRIAC_SET_POWER and len(payload) >= 2:
            # The firmware drops anything above 100 without a word; so do we.
            if payload[1] <= 100 and self.chamber is not None:
                self.chamber.set_power(payload[1])
        elif kind in (frames.PacketType.STEPPER_HOME,
                      frames.PacketType.STEPPER_MOVE_TO_HEIGHT):
            # `main.c` links neither stepper function, so the real board does
            # nothing with these -- except wedge itself. Counted so a test can
            # assert the console never sends one.
            self.stepper_commands_ignored += 1
