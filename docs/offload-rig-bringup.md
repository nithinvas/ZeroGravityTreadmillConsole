# Bringing the offload loop up on the rig

What to do on the machine, in order, and what to write down. The point of the
first session is not to prove the loop works — the simulated chamber already
does that — but to measure the three things about *this* rig that software
cannot guess, and to find out where the calibration time actually goes.

## Before anybody is zipped in

1. Start the console with the pump enabled:

   ```bash
   .venv/bin/python -m treadmill.cli serve --source usb --protocol link --pump usb
   ```

   It prints a warning and refuses to enable the pump on anything but the link
   firmware. Without `--pump usb` nothing on the machine moves, which is how
   every console in the field stays today.

2. Open **Offload** in the service console. Read the box at the top. The two
   facts in it are not boilerplate: the board has no watchdog, and the chamber
   has no vent.

3. **Watch pressure arrive with the pump off.** The sensor should read about
   14.7 psi absolute and "Readings: arriving". If it reads anything else, stop:
   the tare and everything after it are built on this number.

4. **Tare.** Two seconds, pump off, nobody touching the shorts. It refuses if
   the reading wanders more than 0.02 psi, which usually means somebody is
   leaning on the chamber.

5. **Characterise the rig with a weighted dummy, not a person.** Tick the
   acknowledgement, then step the pump by hand: 10, 20, 30 … 60%, pausing at
   each until the pressure stops climbing. Write down, at each step:

   | Pump % | Gauge psi at equilibrium | Deck kg | Seconds to get there |
   |---|---|---|---|

   Then set the pump to 0 and time how long the pressure takes to fall back to
   near zero. **That number — the leak rate — decides more about this procedure
   than anything else.** On the simulated chamber it is about 7 seconds, which
   is why the sweep goes upward only and never comes back down between points.
   If the real seal takes a minute, the procedure needs rethinking and this is
   where we find that out.

## The first calibration with a person

Have them stand square, feet flat, hands off the rails. Then **Start
calibration** and leave it alone. It will say what it wants at each step.

Expect roughly two minutes. From the simulated chamber:

| Phase | What it is doing | Time |
|---|---|---|
| Tare | measuring the room | 2 s |
| Seat | inflating to ~50% so the shorts tighten and fit | 18 s |
| Relax | waiting for the leak to bring it back to zero | 7 s |
| Baseline | measuring full body weight on the deck | 3 s |
| Hold | three points: ~30%, ~55%, ~80% | 87 s |
| **Total** | | **~118 s** |

The console records the time in every phase and shows it. **That table is the
thing to look at afterwards**, because it says which part to shorten.

## Where the time probably goes, and what to try next

The hold phase is three quarters of the total, and it is slow for a reason worth
understanding: one percent of triac power moves the deck about 1.9 kg, so the
loop approaches each target in steps it cannot make finer, and then has to wait
for the deck reading — a two-second average — to confirm where it landed.

Things to try, in the order they are likely to pay off:

1. **Start each point from the power the previous one needed**, plus the slope
   between the last two. The loop already starts from the last power, but it
   does not yet extrapolate. Should save several steps per point.
2. **Record on the way up without stopping.** The sweep currently settles at
   each target. It does not have to: it could ramp steadily and record whenever
   the deck is steady and the pressure fresh, taking whatever offloads it
   passes through. The line does not care where the points are, only that they
   are honest. This is the big one — it could halve the hold phase.
3. **Drop the seat phase into the first ramp.** Seating the shorts already
   passes through 50% offload. If the deck is steady on the way up, that is a
   usable point and the dedicated seat-and-relax cycle (25 s) partly disappears.
   Keep the relax, though: the baseline has to be measured at zero pressure.
4. **Two points instead of three**, only if the first few sessions show R²
   consistently above 0.999 and residuals under 1% — and never with a shorter
   range, because the range is what makes extrapolation unnecessary.

Decide these from the measured timings, not from this list.

## Where the data ends up

Every run, finished or failed, is written to `<data-dir>/bws/` as a JSON file
named for when it ended and how: the recorded points, the fitted line, the time
in each phase, and the whole pressure/power/deck-weight trace behind it. Send me
those files after the session and I can tell you where the time went.

The live trace is also at `GET /api/bws/trace` while the console is up.

## One thing not to be alarmed by

The simulated board shows "the board dropped N samples in M gaps" when the web
server, a browser and the simulator all compete for the same CPU. Measured
directly, adding the pressure stream costs **nothing**: 20 pressure packets a
second alongside the ADC stream produced zero dropped samples over twelve
seconds, with and without the pump fitted. If the warning appears on the rig it
is about the host not draining the board fast enough, which is a different
problem and one the counters distinguish.

## What the console will refuse, and why

* **An offload above the highest the sweep reached.** Not a safety margin — a
  measurement. Fitting over 0–40% and asking for 80% overstates the lift by up
  to 7.6% of body weight on the published subjects, which puts load back onto a
  leg that is not meant to take it.
* **A calibration the readings do not support** (R² below 0.97, or a point more
  than 8% off the line). The usual cause is the zip not fully closed or the
  patient holding the rails.
* **A session with no scale.** Offload is a percentage of body weight, and
  without the load cells there is nothing to take a percentage of.

## What it will do by itself

Cut the pump, and latch until somebody clears it, on any of:

* gauge pressure above 0.85 psi;
* the pressure sensor reading at the top of its range (it saturates near
  1.26 psi gauge and the firmware does not notice);
* readings stopping for more than a second while the pump is running;
* the board disconnecting while the pump is running.

None of these covers the console itself dying. See `pump-firmware.md`.
