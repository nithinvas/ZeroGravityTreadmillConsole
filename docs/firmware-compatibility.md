# The new load-cell firmware: what works, what breaks

Reviewed `tools/skeleton.zip` — the CH32X035 / ADS131M04 firmware the firmware team
sent (single commit, *Initial*, 19 Sep 2026) — against this console as it stands.

## Verdict

**It was not compatible; it is now.** As written, this console would have
enumerated the board, claimed the interface, reported "Streaming" — and decoded
**zero samples**. Three things changed in the firmware, and each one alone was
enough to stop the stream.

The console now speaks both protocols, chosen by `--protocol raw|link`
(`TREADMILL_PROTOCOL` in the deployed configuration). What that took, and what is
still missing, is at the end of this document. Two caveats worth reading first:

* **Belt height does not work under the new firmware**, and cannot — see below.
* **Nothing has been tested against a board.** The link layer is exercised from
  both ends in `tests/test_link.py`, which is sound as far as it goes, because
  the firmware's `dll.c` is one implementation used on both ends and the host
  side here is a port of it. It is not a substitute for a flashed board. Expect
  the first real connection to need a session with a USB trace.

## What the board sends today

Not a guess. `test data/20261010-164744-9376a458/raw/segment-0001.tmraw` is a
verbatim capture of every USB transfer from the 10 October session: **51,790
transfers, every one exactly 64 bytes**, decoding as 16 little-endian int32s —
four samples of four channels, no header, no timestamp, no checksum. That is
exactly what `protocol/decoder.py` implements, and it is what the bench board
still runs. The firmware in `skeleton.zip` is a different, newer thing.

## The three blocking differences

### 1. Every transfer now carries a link-layer header and a CRC

`common_defs.h`:

```c
#define LINK_OVERHEAD (4u)   // PACK TYPE(1B) | ACK(1B) | PACK NUMBER(1B) |.....| CRC(1B)
#define USB_MTU (64u)
#define APPLICATION_MAX_DATA_SIZE (USB_MTU - LINK_OVERHEAD)   // 60
```

On the wire, a data frame is:

| offset | size | field |
|---|---|---|
| 0 | 1 | frame type — `DATA` 0, `ACK` 1, `PACK_DEBUG` 2, `LINK_RESET` 3 |
| 1 | 1 | ack bitfield (the sender's receive window) |
| 2 | 1 | packet number, 0–6, with bit 7 as the frame bit |
| 3 | n | application payload |
| 3+n | 1 | CRC-8/GSM-A, poly `0x1D`, init `0x00` |

The CRC covers the whole frame; `link_received_packet` recomputes it over
everything *including* the CRC byte and requires the result to be `0x00`.

The ADC payload (`ext_adc.c`) is 56 bytes — so **60 bytes on the wire, not 64**:

```c
typedef struct __attribute__((packed)) {
    uint8_t  timestamp;      // ms since this packet's base, saturating at 255
    int32_t  channel_0 .. channel_3;
} ADC_DATA_T;                                    // 17 bytes

typedef struct __attribute__((packed)) {
    uint8_t  packet_type;    // ADC_DATA_OUT == 2
    uint32_t timestamp_ms;   // device uptime, milliseconds
    ADC_DATA_T data[3];
} ADC_DATA_PACKET_T;                             // 56 bytes
```

In Python that is `struct.Struct("<BI" + "B4i" * 3)` — verified, 56 bytes.

Also expect **3-byte `ACK` frames** on the same IN endpoint, which our 64-byte
check discards too.

### 2. The board stays mute until the host speaks the protocol

This is the one that matters most, and it is easy to miss. In `dll.c`:

```c
if (ls->initialised && ls->packet_received) { /* ... transmit data ... */ }
```

`initialised` is set **only** inside `link_received_packet`, i.e. only after the
host sends a frame whose CRC checks out. `packet_received` is set in the same place
and cleared on every transmit pass. So data moves only in response to host traffic.

Our reader is a pure listener — `UsbSource` reads EP `0x82` and never writes unless
someone moves the belt height. Against this firmware it would receive a 3-byte
ACK-only frame roughly **every millisecond, forever**, and never one sample. And
because bytes *are* arriving, the 25-consecutive-timeout reconnect never fires: the
console sits there looking healthy.

Beyond the handshake it is a 7-slot sliding window (`LINK_ACK_WINDOW_SIZE 7`) with
a frame bit, a reorder buffer and retransmission. The firmware only frees a window
slot once the host has acknowledged all seven. **We have to implement the whole
protocol, not just parse a new header.**

### 3. Samples per packet and the default sample rate both changed

- **3 samples per packet**, not 4 (`ADC_DATA_INDEX_MAX 3`).
- `ext_adc_init()` sets `CLOCK_OSR_2048` → **1953.125 Sa/s** nominal. The bench
  board delivers 976.71 Sa/s today, which is `CLOCK_OSR_4096`. So the new firmware
  doubles the rate by default.

To get today's rate the host must send `ADC_SET_SAMPLE_RATE` with index 2, or
`ext_adc_init` has to be changed to `CLOCK_OSR_4096`. Worth confirming which the
firmware team intended — nothing in the tree says.

## What does not change

Genuinely reusable, and worth saying plainly:

- **Enumeration and claiming.** VID/PID stay `413D:2107`; interface 1 stays
  vendor-specific `FF/80/55` with bulk IN `0x82` and bulk OUT `0x02`, 64-byte max
  packet; interface 0 stays the HID keyboard we never touch. `UsbSource` needs no
  change to find and open the board.
- **Channel layout.** Four channels, `int32` sign-extended from 24-bit, in order
  `channel_0 … channel_3`. The `TL, TR, BR, BL` mapping and the ±2²³ range check
  stay as they are.
- **Scale.** `ext_adc_init` sets PGA gain 64 on all four channels. Cross-checked
  against our calibration: 16,405 counts/kg at gain 64 implies roughly 0.037 mV/kg
  at the cell, which is what 2 mV/V cells of this capacity give on a 3.3 V rail.
  So the existing coefficients keep their magnitude. Re-verify with a known weight
  anyway — this is an inference, not a measurement.
- **We finally get a device clock.** A `uint32` millisecond timestamp per packet
  means dropped samples become *detectable* instead of inferred. Today
  `SampleClock` has to reconstruct timing from arrival times alone.

## Things that will still bite us after we speak the protocol

1. **`bcdDevice` does not change.** It is `0x0100` in `skeleton.zip` and `0100` in
   the October recording; the strings are identical too (`Sepal` / `Gripper` /
   serial `0123456789`). So the "these coefficients were made on firmware X"
   guard in `service.py` will **not** fire across this change, even though the OSR
   differs. Ask for `DEF_FILE_VERSION` to be bumped. Separately: every board
   shipping with serial `0123456789` will make fleet support miserable.
2. **`.tmraw` cannot tell the two formats apart.** The header carries vid, pid and
   bcd_device — none of which change. Bump `TMRAW` to version 2 with an explicit
   protocol field *before* anyone records against new firmware, or past recordings
   become ambiguous.
3. **The board's TX ring holds about 48 ms.** 1800 bytes ≈ 31 ADC packets ≈ 93
   samples ≈ 48 ms at 1953 Sa/s. `ext_adc_poll` ignores `queue_raw_tx` returning
   false, so a host stall longer than that drops samples with no counter — the
   packet timestamp is the only evidence. Use it.
4. **`retransmit_threshold` is 0.** Every received frame re-sends every un-acked
   window slot immediately, so expect two to three times the USB traffic and plenty
   of duplicates. The host must dedupe by packet number (their reference `dll.c`
   does, via the reorder buffer).
5. **`ack_threshold` is 1 ms.** That is ~1000 ACK-only transfers per second even
   with no data. Together with data at the new default rate the host faces roughly
   1,650 bulk reads per second against today's 244 — about seven times the syscall
   load in the reader thread. Ask them to raise the idle ACK interval.
6. **The per-sample timestamp is coarser than the sample period.** 1 ms resolution
   against a 0.51 ms period, so the in-packet deltas come out as 0, 1, 1. Only the
   `uint32` packet timestamp is useful for timing; keep `SampleClock` for spacing
   the three samples inside a packet.

## Belt height stops working

Worth calling out separately, because it is a function loss rather than a parsing
problem. `height/protocol.py` sends an 8-byte `HT` frame to EP `0x02`, and the
board we have relays those bytes to the STM32's UART.

In this firmware EP `0x02` feeds the link layer instead. An 8-byte `HT` frame fails
the CRC check 255 times out of 256 and is dropped; the remaining case reaches the
packet-type switch, hits `default`, and is ignored. There is no UART relay anywhere
in the tree, `firmware/stepper/` is a header with no implementation, and
`specs.txt` still lists the stepper and the pump UART as to-do.

So height control needs a decision: keep the UART relay as a link-layer packet
type, or move the stepper into this firmware and give it a packet type of its own.

## Send back to the firmware team

- `host_scripts/application.c` carries a **stale copy of the packet-type enum**
  with `ADC_SET_GAIN` inserted before `ADC_SET_SAMPLE_RATE`. It therefore sends
  `ADC_SET_SAMPLE_RATE` as 4, while the firmware's own enum makes it 3 — the
  firmware's `switch` falls through to `default` and ignores it. **Their reference
  host cannot actually change the sample rate.** `usb_test.py` has the same stale
  numbering.
- `ext_adc_set_gain()` is declared in `ext_adc.h` and never defined; its only
  caller is commented out in `main.c`. Gain is hard-wired to 64. We want host
  control of gain before we ever change load cells.
- `graph.py`, `fft.py` and `read_usb.py` in the same tree still assume the old raw
  int32 stream and will not work against this firmware either. Delete or update
  them — someone will otherwise try to calibrate with one.
- Add a dropped-sample counter for the `queue_raw_tx` failure path and report it,
  so overruns are visible rather than inferred.
- Confirm the intended default OSR (2048 here vs 4096 on the board today).

**The bigger ask:** reliable, windowed, retransmitting delivery is the wrong trade
for a continuous sensor stream. A lost sample is better than a stalled stream, and
with a device timestamp we can see the gaps ourselves. A plain streaming mode for
the ADC path — header and CRC, no window, no ACK dependency — would remove the
handshake, the duplicate traffic and the 1 kHz ACK chatter at once, and it is a far
smaller change on both sides.

## What the console now does

`treadmill/protocol/link.py` is the host end of the link layer, a port of the
firmware's `dll.c`: CRC-8/GSM-A, the seven-slot reorder buffer, the ack bitfield
and the frame bit, retransmission, and the teardown when the far end goes quiet.
It has no I/O and no clock of its own — time arrives as an argument — so the
tests drive two of them against each other and watch the whole handshake.

It runs in the reader thread, inside `UsbSource`, rather than next to the
decoder. That is deliberate: the board's window does not move until our
acknowledgement reaches it, and an acknowledgement that waits its turn in the
event loop's queue is an acknowledgement that stalls the stream. The source
hands application payloads upward, so everything above the device layer is
unchanged.

Three departures from `dll.c`, all of them additive:

* **An acknowledgement goes out the moment a frame completes**, rather than only
  on the one-millisecond timer. That is the acknowledgement the board is waiting
  for, so sending it immediately lets the idle interval drop to 3 ms — roughly
  400 writes a second instead of the firmware's 1,000.
* **Retransmission waits 20 ms** instead of firing on every frame received. The
  firmware's zero threshold means it resends every unacknowledged slot each time
  anything arrives, which puts the same bytes on the wire a thousand times a
  second to no purpose.
* **The sample-rate command is padded out to a full frame** with six echo
  requests. The board frees its outbound slots only when all seven have been
  acknowledged, so a host that sends one packet and stops holds that slot for
  ever; `test_a_partial_frame_is_delivered_but_never_released` pins the
  behaviour down. The echoes come back, which also proves the round trip works.

Above the device layer:

* `protocol/frames.py` decodes `ADC_DATA_OUT` — `struct.Struct("<BI" + "B4i" * 3)`
  — and builds `ADC_SET_SAMPLE_RATE` against the firmware's own rate table. The
  console asks for the configured rate as soon as the link is up, so the board no
  longer runs at whatever `ext_adc_init` chose.
* `StreamProcessor` takes three samples a packet instead of four and uses the
  board's millisecond clock to **count the samples the board dropped**. Arrival
  times cannot show those: the transfer after a drop arrives exactly on time.
  A clock that goes backwards, or jumps implausibly far forward, is a restart and
  is reported as nothing — found by replaying a recording in a loop, where the
  second pass otherwise read as a gap of 4.3 billion samples.
* `.tmraw` is version 2, with a protocol field. Under the link protocol it stores
  payloads rather than wire frames: the acknowledgements cannot be replayed, so
  the framing has nothing to offer a replay, and link problems are diagnosed from
  the live counters instead. Version 1 files still read, as `raw`.
* Replay reads the protocol out of the recording, and the simulators know their
  own, so only a real board needs the flag told to it.
* **Getting the flag wrong is now visible.** A mismatch used to leave the console
  looking healthy while reading nothing. There is a `no_samples` warning when
  transfers arrive and no sample can be read from any of them, and the readiness
  banner shows it as a fault: *"The board is connected but sending nothing
  readable."*

`--source sim-link` runs the whole console against the new protocol with no
hardware. Both ends of the link run in process, the deck is the same simulated
deck, and a 30-second run decoded 30,366 samples at 975.9 Sa/s with no short
transfers, no gaps and no warnings — and six echoes returned, which is the
handshake confirming itself.

## Running without the hardware that does not exist yet

The load cells and a calibration are the only things a session actually needs.
The deck actuator is not fitted on every machine, and the air pump, pressure
sensor and balloon are prototype hardware the console has never driven — so the
console now asks what is fitted instead of assuming, in one place:
`Console.capabilities()`, reported in the status payload as `capabilities`.

* `belt_height` follows the height controller, which is absent under the link
  protocol (see above) and whenever the console is started with `--height none`.
* `body_weight_support` is `BWS_FITTED` in `service.py`, false everywhere. One
  line to change when the hardware exists, rather than each screen deciding for
  itself what is real.

The session wizard builds its own steps from that. On a machine with no actuator
there is no balloon step at all — a therapist is not walked through a screen of
disabled buttons — and the step after the weight measurement says it goes to
offloading, because that is where it goes. The offload step stays either way: it
carries the surgeon's weight-bearing limit, which has nothing to do with the
pump, and recording the offload the therapist set on the rig by hand is the only
record of it there is. The verify screen names what is not fitted and says those
parts were set by hand. Nothing about any of this blocks starting.

What the console measures does not change. Every weight comes from the deck,
whatever is or is not holding the patient up, so a hand-set offload costs
nothing in accuracy — only in knowing the figure exactly, which is why the
session record carries `bws_applied_by_machine`. Someone reading a report a month
later can tell a hand-set 40% from a measured one.

Verified end to end: a session on a machine reporting
`{belt_height: false, body_weight_support: false, treadmill: false}`, over the
link protocol, weighed the patient, recorded the 40% offload as not
machine-applied, kept the 35 kg per-leg limit, and produced a summary with
weight bearing in it.

## What is still missing

* **Belt height, when a machine has it.** Refused outright under the link
  protocol rather than written into a link the board would discard. This needs
  the firmware decision above before there is anything to build against.
* **A board.** Everything here is verified against a port of the firmware's own
  link layer, not against silicon.
* **Gain control.** The firmware hard-wires PGA 64 and `ext_adc_set_gain` is
  declared but never defined, so there is nothing to call yet.
