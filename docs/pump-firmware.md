# Requests to the firmware team: the air pump and the pressure sensor

Written against `firmware/testing/ads131_new`. The console now drives the pump
and holds an offload from the pressure sensor, so everything below is something
we have had to work around in software — in a few cases with no real cover.

Ordered by what they buy, not by effort.

## 1. Cut the triac when the host goes quiet

**The one that matters.** `link_deactivate()` already fires after 100 ms of host
silence. It should call `Triac_RequestPower(0)`.

Today, if the console crashes, the browser is closed, the USB cable is pulled or
the mini-PC loses power at the wrong moment, the pump holds its last setting
indefinitely. The chamber has no vent, so nothing brings it down. The console
mitigates every case it can see — it vents on session end, on fault, on abort
and on shutdown — but it cannot mitigate its own death, and that is precisely
the case that matters. Until this lands, the console prints a warning at startup
and the screen says a person must stay with the machine and the mains switch.

Roughly three lines, and it removes the only hazard here that software cannot
reach.

## 2. A pressure ceiling in the firmware

An absolute limit, independent of the host, that forces `Triac_RequestPower(0)`.
The console enforces 0.85 psi gauge, but it can only do that while it is alive
and while readings are arriving. A limit next to the sensor needs neither.

## 3. Assign explicit values in `PACKET_TYPES_T`

`// SERVO_STOP` sits commented out in the middle of the enum. Uncommenting it
silently shifts `TRIAC_SET_POWER` and `PRESSURE_DATA_OUT` by one, and the first
symptom would be a pump command landing on the stepper. Please write the numbers
down:

```c
typedef enum {
    ECHO_REQUEST = 0, ECHO_RESPONSE = 1, ADC_DATA_OUT = 2,
    ADC_SET_SAMPLE_RATE = 3, STEPPER_HOME = 4, STEPPER_MOVE_TO_HEIGHT = 5,
    TRIAC_SET_POWER = 6, PRESSURE_DATA_OUT = 7,
} PACKET_TYPES_T;
```

## 4. Enable the IWDG, and bound the blocking I²C reads

The BMP280 is read synchronously from the main loop. A wedged sensor stalls the
loop — while the triac keeps firing from its own ISR, because that is timer
driven and does not care that the main loop has stopped. A watchdog turns that
from "pump runs for ever" into "board resets", and the reset is survivable.

**This is no longer hypothetical.** Observed on the rig on 10 November 2026,
first run with the pump wired to mains:

| Time (UTC) | What the console saw |
|---|---|
| 07:49:54 | pressure gap, 1150 ms — *pump had no mains yet* |
| 07:52:44 | pressure gap, 850 ms — *still no mains* |
| 07:54:55 | host cut the pump: readings had stopped while it ran |
| 07:55:14 | sensor returned after a **17,850 ms** blackout |
| 07:57:26 | tare succeeded, ambient 13.6996 psi |
| after that | readings stopped and **did not come back** |

Two things matter here. The first gaps happened *before* the pump had mains, so
this is not only triac noise — the I²C read looks fragile by itself. And the
final stop was permanent: the board needed a power cycle, while ADC sampling
carried on at ~926 Sa/s throughout. So the ADC path survives whatever wedges
the sensor, which points at the blocking read rather than at the board as a
whole.

A bounded read that gives up and retries would have turned all of this into a
few dropped readings instead of a dead subsystem.

## 5. Bump `DEF_FILE_VERSION`

`bcdDevice` is still `0x0100`, so this firmware is indistinguishable from the
previous drop over USB. The console records the board's version in every session
file; right now those records cannot tell which firmware produced them, and we
have two in the field that behave differently.

## 6. Fix or disable the stepper

`STEPPER_HOME` and `STEPPER_MOVE_TO_HEIGHT` are reachable from the dispatcher,
but `main.c` never initialises the stepper, and the first `STEPPER_HOME` sets
`busy` with nothing to clear it — the board is then permanently busy. The
console never sends either packet (there is a test asserting that), but the
dispatcher should not accept a command it cannot carry out.

## 7. Please confirm the BMP280 is the intended sensor

It saturates at about 1100 hPa, which is roughly **1.26 psi above ambient** —
and the firmware does not detect the clip, so the reading simply stops rising
while the chamber keeps filling. A number that has stopped moving looks exactly
like a chamber that has stopped filling, which is the worst possible failure
mode for a control loop. The console detects saturation itself and faults.

For context on whether that headroom is enough: the published LBPP work puts
50% offload at roughly 25 mmHg, about 0.48 psi, and we measure 0.37 psi at 80%
offload for a 100 kg patient on the simulated chamber. So 1.26 psi is
comfortable for this machine. It would **not** be comfortable for a 100%-offload
design, and it leaves no margin for a stiffer seal or a larger patient than we
have tested.

## 8. `DELAY_MAX_US` hard-codes 50 Hz mains

`delay_us = 9000 - 70 * pct` assumes a 10 ms half-cycle. On 60 Hz the half cycle
is 8.33 ms, so commands 1 through 9 fall outside it and do nothing at all. Worth
a comment at minimum, and a build-time constant if this ever ships to 60 Hz.

## 9. Acknowledge `TRIAC_SET_POWER`, or report the triac back

`TRIAC_SET_POWER` returns nothing. `Triac_RequestPower()` sets a flag,
`Triac_Poll()` applies it, and no packet ever says it happened. The only
evidence a pump command arrived is the chamber pressure moving.

That is survivable while the pressure sensor is reliable. Request 4 above shows
it is not. With the sensor wedged, the console cannot distinguish:

* the command never left the host,
* the board never received it,
* the board received it and the pump did not run,
* the pump ran and the chamber is leaking.

The host now counts what it can see — payloads accepted by the link, and
payloads the link refused — which separates the first case from the rest. The
remaining three need one byte from the board. Either an ack for the packet, or
the current triac percentage included in an existing outbound packet, would do
it; the second is better, because it also catches a triac that was commanded
before a board reset and is still firing.

## Two things that are fine, noted so they are not "fixed"

* **`percent = 0` clearing `g_triac_enabled` is correct and we depend on it.**
  The ISR stops firing, so zero is a true off rather than a very short pulse.
  The entire host-side safety story rests on this.
* **Full on is unreachable** (the 2000 µs floor). That is a sensible place to
  stop, and nothing here needs more.
