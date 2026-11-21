"""Building this session's offload line, one measured point at a time.

A pure state machine: it is handed what the console can see and returns what
to do about it. No sleeping, no I/O, no clock of its own -- time arrives as an
argument, the way `protocol/link.py` takes `now_ms`. That is what makes the
awkward cases (overshoot, a patient who will not stand still, a chamber that
will not fill) into ordinary unit tests instead of something you can only find
on a rig with a person in it.

The shape of the run:

    TARE (+ weigh) -> SEAT -> HOLD(each point) -> DONE

The patient is weighed during the tare, while the chamber is still empty
because nothing has inflated it yet. That weight is also the mapping's 0%
point. It used to be taken after seating, which meant a RELAX phase waiting
10-25 s for the chamber to empty first; weighing before any air goes in
removes that wait entirely. BASELINE remains only as a fallback for a patient
who moved during the tare window.

Each point is reached by driving the **deck weight** to the target and holding
it there, rather than ramping past a threshold and recovering. The loop
converges on the number by itself, so there is no overshoot case to handle.
The rule that is easy to get backwards: a deck reading *heavier* than target
means the patient is not yet lifted enough, so it needs **more** power.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from enum import StrEnum

from treadmill.bws.mapping import OffloadPoint
from treadmill.bws.pid import PI

#: Where the rungs go. The top one must be at or above the highest offload
#: anybody will ask for in the session, because the line is never extrapolated.
#: Where the sweep stops on the way up.
#:
#: The top one was 80%, lowered to 70% on 10 November 2026 after watching it on
#: the rig. Not because 80% is out of reach -- the chamber got to 81.5% offload
#: at 0.4773 psi, so the pump has the pressure for it. It is that nothing holds
#: still up there. At 80% offload barely 15 kg of a 75 kg patient is left on the
#: deck, so the same few hundred grams of sway and sensor noise that pass
#: unnoticed at 30% become a large share of what is being measured, and the
#: readings swung between 70% and 81% while the triac sat at full power. The
#: point could never settle inside its band.
#:
#: 70% leaves about 22 kg on the deck, which is enough to measure against.
DEFAULT_POINTS: tuple[float, ...] = (30.0, 55.0, 70.0)

#: Offload aimed at while the shorts are seating, as a fraction.
#:
#: Below the first reading, so the run goes straight on into it from
#: underneath. It was 50%, when seating was followed by emptying the chamber;
#: with that wait gone, a 50% seat would make the 30% reading come down to its
#: target while every other point -- and every therapy hold -- comes up to
#: one, and a harness need not sit the same way both ways.
SEAT_OFFLOAD = 0.25
#: Seat is done anywhere within this of its target. Its job is to pull the
#: shorts taut, not to land on a number, and a PI approaching from below can
#: take a long time to cross the last half-point.
SEAT_TOLERANCE = 0.03

#: Seat, first stage: how fast to add power while the shorts take up slack.
#:
#: Seat is two stages because of what happened on 14 November 2026. While the
#: fabric is slack it swallows air and nothing pressurises; a controller that
#: keeps adding power through that learns it needs 70-odd percent, then keeps
#: it when the shorts go taut -- and the chamber, now sealed, takes the subject
#: to 100% in three seconds. So: raise power gently until the chamber starts
#: holding pressure, then drop to a known-safe power and let the PI take over.
#: Slower here means the slack fills at a lower power, which means less air in
#: flight at the moment the shorts tighten.
SLACK_RAMP_PER_S = 1.5
#: The shorts are taut once the chamber holds this much above this run's tare.
#:
#: Judged on pressure alone. The first live run of this seat, on 14 November
#: 2026, also accepted "the deck reads 5% light" -- and the deck had drifted
#: four kilograms on its own with no air in the chamber at all (0.0047 psi).
#: Seat handed over to the PI while the shorts were still slack; the PI pushed
#: through the slack to 58% power and was holding it when the shorts went taut,
#: and the subject reached 87% offload. Pressure cannot drift like that without
#: air, and the sensor sees it about a second before the deck does.
#:
#: Relative to the tare because the gauge read 0.0045 psi at rest that day: the
#: console's tare had aged forty minutes. 0.02 psi above is about 3% of lift.
SEATED_PSI = 0.02
#: Rough power to hold an offload on the two-pump rig, from the fitted model:
#: about two points of offload per point of power, above a 2% stall. Only used
#: to pick a safe restart power, never to hold anything.
NOMINAL_STALL_PERCENT = 2.0
NOMINAL_POWER_PER_OFFLOAD = 0.5
#: Restart below that estimate, so the PI approaches from underneath. A tight
#: seal holds more pressure per point of power than nominal, and approaching
#: from above is how feet leave the deck.
RESTART_FRACTION = 0.7
SEAT_HOLD_S = 3.0

TARE_S = 2.0
#: The deck's own stability window. Matching `Weighing.WINDOW_US`.
HOLD_S = 2.0
#: How close to the target the deck has to get before we stop nudging and
#: simply record where we landed.
#:
#: This cannot be tight. The triac takes whole percents, and on the simulated
#: chamber one percent -- the finest step there is -- moves the deck by about
#: 1.9 kg across most of the range. Insisting on a kilogram would be asking the
#: loop to stop between two rungs of a ladder, and it would hunt until it timed
#: out. So the band is wider than one step, and **the point is recorded at the
#: offload actually reached, not the one asked for**. A line through
#: (78.3%, 0.361 psi) is worth exactly as much as one through (80%, 0.364) --
#: it is the pairing that has to be true, not the roundness of the number.
#:
#: Tightened from 3 kg / 3% on 14 November 2026. With the PI approaching from
#: below, a wide band recorded the 30% point at 26.8% -- a true pairing, but
#: visibly not "settled at 30%", and taken while still climbing. +-1.5 kg puts
#: points within about a point and a half of their targets for ~15 s more.
MIN_BAND_KG = 1.5
BAND_FRACTION_OF_BASELINE = 0.02

MAX_RETRIES_PER_POINT = 3
POINT_TIMEOUT_S = 60.0
RUN_TIMEOUT_S = 420.0
SEAT_TIMEOUT_S = 90.0
#: Standing still for a weight takes seconds. Waiting minutes for it means
#: something is wrong that more waiting will not fix.
BASELINE_TIMEOUT_S = 45.0

#: How much the deck's own average may wander and still count as a weight.
#:
#: Not the same question as `Weighing.stable`, which asks whether the
#: instantaneous readings are quiet. Measured on the rig, this deck's spread
#: sits at 0.75-0.76 kg sample after sample with a person standing as still as
#: they can -- a noise floor, not sway, and above `Weighing`'s 0.5 kg bar. So
#: that flag is never true here and a baseline judged on it never arrives,
#: however still the patient stands.
#:
#: `deck_kg` is already a two-second mean, and its mean was steady to a few
#: hundred grams across those same runs. So ask the question the measurement
#: can answer: has the average held still, rather than is the signal quiet.
#: The same correction the hold loop needed, for the same reason.
BASELINE_MAX_DRIFT_KG = 1.0

#: The least a patient can plausibly weigh, for the purpose of refusing to
#: calibrate against nothing.
#:
#: Watched this happen on 10 November 2026: a run was started with an empty
#: deck, took 1 kg as the body weight, and reported all three targets reached
#: within 33 seconds -- offload against a 1 kg baseline is arithmetic, not
#: measurement, and the figures came out negative. It reached DONE. The only
#: thing that stopped a mapping being installed was the fit-quality gate
#: noticing one point was off, which is luck rather than a safeguard: a
#: different noise pattern passes R-squared on nonsense and the hold loop then
#: drives pressure from a line that believes the patient weighs a kilogram.
#:
#: Deliberately low. This is not a judgement about who may use the machine --
#: it is the line below which the deck is obviously carrying no one.
MIN_BASELINE_KG = 20.0



class CalPhase(StrEnum):
    TARE = "tare"
    SEAT = "seat"
    RELAX = "relax"           # no longer entered; kept so old saved runs still read
    BASELINE = "baseline"
    HOLD = "hold"
    DONE = "done"
    FAILED = "failed"
    ABORTED = "aborted"


@dataclass(frozen=True, slots=True)
class Observation:
    """What the console can see right now."""

    now_s: float
    gauge_psi: float
    #: Total on the deck. None when there is no calibration to weigh with.
    deck_kg: float | None
    #: True when the deck has been steady for its whole window.
    deck_stable: bool
    #: False when no fresh pressure reading has arrived lately.
    pressure_fresh: bool = True


@dataclass(frozen=True, slots=True)
class Action:
    """What to do before the next observation."""

    power_percent: int | None = None
    #: Shown to whoever is running the test. Empty means leave it as it was.
    prompt: str = ""
    finished: bool = False


@dataclass
class CalibrationRun:
    targets: Sequence[float] = DEFAULT_POINTS
    phase: CalPhase = CalPhase.TARE
    #: Nothing is recorded until this is known.
    baseline_kg: float = 0.0
    ambient_psi: float = 0.0
    power: int = 0
    points: list[OffloadPoint] = field(default_factory=list)
    index: int = 0
    retries: int = 0
    error: str = ""
    prompt: str = ""
    #: Per-phase timings, so a live run can be reviewed and the procedure tuned.
    timings: dict[str, float] = field(default_factory=dict)

    _started_s: float | None = None
    _phase_started_s: float = 0.0
    _inside_since_s: float | None = None
    #: Recent (time, deck_kg) pairs, for judging the baseline on its own mean.
    _weights: list[tuple[float, float]] = field(default_factory=list)
    #: Recent (time, gauge_psi), over the same window as `_weights`.
    #:
    #: The deck figure is a two-second rolling mean, so it describes the
    #: chamber as it was about a second ago; the pressure is instantaneous. A
    #: point recorded while the chamber is still moving would pair two
    #: different moments -- in simulation, half a point to a point of offload
    #: of skew, which is the size of effect a linearity study is looking for.
    #: Averaging the pressure over the same window makes both describe the
    #: same stretch of time.
    _pressures: list[tuple[float, float]] = field(default_factory=list)
    _next_step_s: float = 0.0
    #: The controller for seat and every point. One instance, carried across
    #: targets so each starts from where the last one left the pumps.
    _pi: PI = field(default_factory=PI)
    _pi_last_s: float | None = None
    #: Seat's first stage is over: the shorts are taut.
    _slack_done: bool = False
    _ambient_total: float = 0.0
    _ambient_n: int = 0

    # ---- what the screen needs -------------------------------------------

    @property
    def running(self) -> bool:
        return self.phase not in (CalPhase.DONE, CalPhase.FAILED, CalPhase.ABORTED)

    @property
    def target_percent(self) -> float | None:
        if self.phase is not CalPhase.HOLD or self.index >= len(self.targets):
            return None
        return self.targets[self.index]

    def progress(self) -> dict[str, object]:
        return {
            "phase": str(self.phase),
            "prompt": self.prompt,
            "point_index": self.index,
            "points_total": len(self.targets) + 1,   # the baseline counts
            "targets": list(self.targets),
            "target_percent": self.target_percent,
            "power_percent": self.power,
            "baseline_kg": round(self.baseline_kg, 1) if self.baseline_kg else None,
            "retries": self.retries,
            "error": self.error,
            "elapsed_s": round(self._elapsed(self._last_now), 1),
            "timings": {k: round(v, 1) for k, v in self.timings.items()},
            "recorded": [p.as_dict() for p in self.points],
        }

    _last_now: float = 0.0

    # ---- driving ----------------------------------------------------------

    def abort(self, why: str) -> Action:
        self.phase = CalPhase.ABORTED
        self.error = why
        self.power = 0
        return Action(power_percent=0, prompt=why, finished=True)

    def _fail(self, why: str) -> Action:
        self.phase = CalPhase.FAILED
        self.error = why
        self.power = 0
        return Action(power_percent=0, prompt=why, finished=True)

    def _elapsed(self, now: float) -> float:
        return 0.0 if self._started_s is None else now - self._started_s

    def absorb_pause(self, seconds: float) -> None:
        """Move every deadline on by `seconds`, as if the wait had not happened.

        Called when the console has held the run still -- the pressure sensor
        dropped out and the pump was stopped until it came back. Without this,
        a second or two of waiting is charged against the point's own budget and
        a couple of dropouts can time out a point that was progressing fine.

        Everything measured in elapsed time has to move together, including the
        stillness timer: the patient was asked to stay as they were, so the
        seconds they spent waiting should not count as seconds spent steady.
        """
        if seconds <= 0:
            return
        self._phase_started_s += seconds
        self._next_step_s += seconds
        if self._started_s is not None:
            self._started_s += seconds
        if self._inside_since_s is not None:
            self._inside_since_s += seconds
        # The chamber has been emptying throughout, so the weights gathered
        # before the pause describe a deck that no longer exists.
        self._weights.clear()
        self._pressures.clear()
        if self._pi_last_s is not None:
            self._pi_last_s += seconds
        # The console stopped the pumps for the pause, so they are at zero
        # whatever this run last asked for. Say so, or a controller that has not
        # changed its mind would never send the command again. Restart below
        # where it was -- the chamber has partly emptied, and approaching from
        # underneath is the safe side.
        self._pi.reset(RESTART_FRACTION * self._pi.output)
        self.power = 0

    def _enter(self, phase: CalPhase, now: float, prompt: str) -> None:
        self.timings[str(self.phase)] = (
            self.timings.get(str(self.phase), 0.0) + (now - self._phase_started_s))
        self.phase = phase
        self._phase_started_s = now
        self._inside_since_s = None
        # Weights from the phase just finished say nothing about this one, and
        # between a hold point and the next the deck moves on purpose.
        self._weights.clear()
        self._pressures.clear()
        if phase is CalPhase.HOLD:
            # Carry on from the power the pumps are at; the integral absorbs it.
            self._pi.reset(float(self.power))
            self._pi_last_s = now
        self.prompt = prompt

    def step(self, obs: Observation) -> Action:
        """One pass. Returns what to do before the next observation."""
        now = obs.now_s
        self._last_now = now
        if self._started_s is None:
            self._started_s = now
            self._phase_started_s = now
        if not self.running:
            return Action(finished=True)

        if self._elapsed(now) > RUN_TIMEOUT_S:
            return self._fail("Calibration took too long and was stopped.")
        if not obs.pressure_fresh:
            return self._fail(
                "The pressure readings stopped arriving. The pump has been switched "
                "off; check the board is still connected."
            )

        in_phase = now - self._phase_started_s

        if self.phase is CalPhase.TARE:
            # The chamber is empty -- nothing has inflated it yet -- so this is
            # also the moment to weigh the patient. Weighing used to wait until
            # after seating, which meant waiting 10-25 s for the chamber to
            # empty again first; here it costs nothing.
            self._ambient_total += obs.gauge_psi
            self._ambient_n += 1
            if obs.deck_kg is not None and self._deck_held_still(now, obs.deck_kg):
                if self._inside_since_s is None:
                    self._inside_since_s = now
            else:
                self._inside_since_s = None
            if in_phase >= TARE_S:
                self.ambient_psi = self._ambient_total / max(1, self._ambient_n)
                steady = (self._inside_since_s is not None
                          and now - self._inside_since_s >= HOLD_S - 0.15)
                if steady:
                    return self._record_baseline(now, obs)
                self._enter(CalPhase.BASELINE, now,
                            "Stand still, hands off the rails. Measuring your full weight.")
            return Action(power_percent=0,
                          prompt="Getting ready. Stand still, hands off the rails, "
                                 "and do not lean on the shorts.")

        if self.phase is CalPhase.SEAT:
            if obs.deck_kg is None:
                return self._fail("The deck is not weighing, so offload cannot be measured.")
            if in_phase > SEAT_TIMEOUT_S:
                return self._fail(
                    "The chamber would not inflate enough to seat the shorts. Check the "
                    "zip is fully closed and the pump is running."
                )
            lifted = 1.0 - obs.deck_kg / self.baseline_kg

            if not self._slack_done:
                if obs.gauge_psi - self.ambient_psi < SEATED_PSI:
                    return self._ramp_slack(now)
                # Taut. Drop to a safe power whatever the ramp had reached --
                # that figure was set by the slack, not by the chamber.
                self._slack_done = True
                restart = RESTART_FRACTION * (
                    NOMINAL_STALL_PERCENT
                    + NOMINAL_POWER_PER_OFFLOAD * SEAT_OFFLOAD * 100.0)
                self._pi.reset(min(self._pi.output, restart))
                self._pi_last_s = now

            if lifted >= SEAT_OFFLOAD - SEAT_TOLERANCE:
                if self._inside_since_s is None:
                    self._inside_since_s = now
                if now - self._inside_since_s >= SEAT_HOLD_S:
                    # Straight on to the readings: the weight was taken before
                    # any air went in, so there is nothing to empty the
                    # chamber for. The first point is just above the seat.
                    self._enter(CalPhase.HOLD, now, self._hold_prompt())
                    changed = self._drive(now, self.targets[0], lifted * 100.0)
                    return Action(power_percent=changed, prompt=self.prompt)
            else:
                self._inside_since_s = None
            changed = self._drive(now, SEAT_OFFLOAD * 100.0, lifted * 100.0)
            return Action(power_percent=changed)

        if self.phase is CalPhase.BASELINE:
            # Only when the patient was moving during the zeroing window. The
            # pump has not run, so there is still nothing to wait for but them.
            if obs.deck_kg is None:
                return self._fail("The deck is not weighing, so offload cannot be measured.")
            if in_phase > BASELINE_TIMEOUT_S:
                return self._fail(
                    "The weight on the deck would not hold still long enough to "
                    "measure. Have the patient stand square with both feet on the "
                    "deck and their hands off the rails, then start again.")
            if not self._deck_held_still(now, obs.deck_kg):
                self._inside_since_s = None
                return Action(power_percent=0,
                              prompt="Please stand still — measuring your full weight.")
            if self._inside_since_s is None:
                self._inside_since_s = now
            if now - self._inside_since_s < HOLD_S:
                return Action(power_percent=0)
            return self._record_baseline(now, obs)

        if self.phase is CalPhase.HOLD:
            return self._hold(obs, now, in_phase)

        return Action(finished=True)

    # ---- the per-point loop ----------------------------------------------

    def start_seated(self, baseline_kg: float) -> None:
        """Begin at SEAT with a weight already known -- "Calibrate again".

        The controller's tare is reused, so this run's zero is the controller's
        own (gauge already relative to it).
        """
        self.baseline_kg = baseline_kg
        self.ambient_psi = 0.0
        self.points = [OffloadPoint(offload_percent=0.0, gauge_psi=0.0, power_percent=0,
                                    deck_kg=baseline_kg, at_s=0.0)]
        self.phase = CalPhase.SEAT
        self.prompt = "Fitting the shorts. Stand still and hold the rails lightly."

    def _record_baseline(self, now: float, obs: Observation) -> Action:
        """The patient's full weight, from the window just judged steady."""
        measured = self._held_mean() or obs.deck_kg or 0.0
        if measured < MIN_BASELINE_KG:
            return self._fail(
                f"The deck is only carrying {measured:.1f} kg, which is too "
                f"little to be the patient's weight. Check that they are "
                f"standing on the deck with both feet, then start again.")
        self.baseline_kg = measured
        self.points.append(OffloadPoint(
            offload_percent=0.0, gauge_psi=0.0, power_percent=0,
            deck_kg=self.baseline_kg, at_s=round(self._elapsed(now), 1)))
        self._enter(CalPhase.SEAT, now,
                    "Fitting the shorts. Stand still and hold the rails lightly.")
        return Action(power_percent=0, prompt=self.prompt)

    def _hold_prompt(self) -> str:
        # The offloads it stops at are not the patient's business, nor the
        # therapist's: the screen shows the readings as one progress bar.
        return "Calibrating. Stand still and hold the rails lightly."

    def _ramp_slack(self, now: float) -> Action:
        """Seat's first stage: a slow, steady rise while the shorts take up slack."""
        dt = 0.0 if self._pi_last_s is None else now - self._pi_last_s
        self._pi_last_s = now
        self._pi.output = min(100.0, self._pi.output + SLACK_RAMP_PER_S * dt)
        new = int(round(self._pi.output))
        if new == self.power:
            return Action()
        self.power = new
        return Action(power_percent=new)

    def _drive(self, now: float, target_percent: float, measured_percent: float) -> int | None:
        """One PI step towards an offload. Returns the new power if it changed."""
        dt = 0.0 if self._pi_last_s is None else now - self._pi_last_s
        self._pi_last_s = now
        new = self._pi.update(target_percent, measured_percent, dt)
        if new == self.power:
            return None
        self.power = new
        return new

    def _deck_held_still(self, now: float, deck_kg: float) -> bool:
        """Has the deck's own average stopped moving?

        Asked instead of `Weighing.stable`, which reports whether the raw
        readings are quiet. On the rig that spread sits at 0.75-0.76 kg with a
        person standing as still as they can -- a noise floor above Weighing's
        0.5 kg bar -- so the flag is never true and anything waiting on it waits
        for ever, telling the patient to stand stiller than the hardware can
        measure.

        `deck_kg` is already a two-second mean. Its own wander over the last
        couple of seconds answers the question the measurement can actually
        answer, and it still catches a patient who genuinely shifts: moving
        about moves the mean by far more than a kilogram.
        """
        self._weights = [(t, kg) for t, kg in self._weights if now - t <= HOLD_S]
        self._weights.append((now, deck_kg))
        held = [kg for _, kg in self._weights]
        return (max(held) - min(held)) <= BASELINE_MAX_DRIFT_KG

    def _held_mean(self) -> float | None:
        """The mean of the window just judged steady, which is what to record."""
        if not self._weights:
            return None
        return sum(kg for _, kg in self._weights) / len(self._weights)

    def band_kg(self) -> float:
        """How close counts as arrived. Never tighter than one power step."""
        return max(MIN_BAND_KG, BAND_FRACTION_OF_BASELINE * self.baseline_kg)

    def _hold(self, obs: Observation, now: float, in_phase: float) -> Action:
        if obs.deck_kg is None:
            return self._fail("The deck stopped weighing part-way through.")
        target = self.target_percent
        if target is None:
            return self._finish(now)

        if in_phase > POINT_TIMEOUT_S:
            if self.power >= 100:
                return self._fail(
                    f"The pump reached full power without taking {target:.0f}% off. "
                    f"The chamber is probably leaking, or the zip is not fully closed."
                )
            return self._fail(f"Could not settle at {target:.0f}% offload in time.")

        want_kg = self.baseline_kg * (1.0 - target / 100.0)
        error_kg = obs.deck_kg - want_kg

        # The controller runs on every tick, in the band or out of it. Deciding
        # when a point counts is a separate question, asked below.
        measured = 100.0 * (1.0 - obs.deck_kg / self.baseline_kg)
        changed = self._drive(now, target, measured)
        self._pressures = [(t, g) for t, g in self._pressures if now - t <= HOLD_S]
        self._pressures.append((now, obs.gauge_psi))

        if abs(error_kg) > self.band_kg():
            self._inside_since_s = None
            return Action(power_percent=changed)

        # In the band. It only counts while the patient is actually still --
        # judged on the deck's own average, for the reason in _deck_held_still.
        if not self._deck_held_still(now, obs.deck_kg):
            self._inside_since_s = None
            self.prompt = "Please stand still — hold the rails lightly, feet flat."
            return Action(power_percent=changed, prompt=self.prompt)

        if self._inside_since_s is None:
            self._inside_since_s = now
        if now - self._inside_since_s < HOLD_S:
            return Action(power_percent=changed)

        # Recorded where it actually landed, not where it was aimed. The fit
        # wants a true pairing, not a round number.
        reached = 100.0 * (1.0 - obs.deck_kg / self.baseline_kg)
        aligned_psi = sum(g for _, g in self._pressures) / len(self._pressures)
        self.points.append(OffloadPoint(
            offload_percent=round(reached, 2),
            gauge_psi=aligned_psi,
            power_percent=self.power,
            deck_kg=obs.deck_kg,
            at_s=round(self._elapsed(now), 1),
            retries=self.retries,
        ))
        self.index += 1
        self.retries = 0
        if self.index >= len(self.targets):
            return self._finish(now)
        self._enter(CalPhase.HOLD, now, self._hold_prompt())
        return Action(prompt=self.prompt)

    def _finish(self, now: float) -> Action:
        self._enter(CalPhase.DONE, now, "Calibration finished.")
        self.power = 0
        return Action(power_percent=0, prompt="Calibration finished.", finished=True)
