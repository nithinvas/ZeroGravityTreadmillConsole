"""Building this session's offload line, one measured point at a time.

A pure state machine: it is handed what the console can see and returns what
to do about it. No sleeping, no I/O, no clock of its own -- time arrives as an
argument, the way `protocol/link.py` takes `now_ms`. That is what makes the
awkward cases (overshoot, a patient who will not stand still, a chamber that
will not fill) into ordinary unit tests instead of something you can only find
on a rig with a person in it.

The shape of the run:

    TARE -> SEAT -> RELAX -> BASELINE -> HOLD(each point) -> DONE

`BASELINE` is also the mapping's 0% point -- free, exact, and the reason the
sweep only ever climbs afterwards. Taking it last instead would mean waiting
out the leak twice, which cost 11 seconds of nothing in simulation.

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
SEAT_OFFLOAD = 0.50
SEAT_HOLD_S = 3.0
#: Pressure under this counts as back down after seating.
SETTLED_PSI = 0.005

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
MIN_BAND_KG = 3.0
BAND_FRACTION_OF_BASELINE = 0.03
#: One power step per two true sensor periods -- the sensor only updates ~4 Hz.
STEP_INTERVAL_S = 0.5
POWER_STEP = 2
#: Within this of the target, step by one instead of two so it settles sooner.
FINE_STEP_KG = 6.0

MAX_RETRIES_PER_POINT = 3
POINT_TIMEOUT_S = 60.0
RUN_TIMEOUT_S = 420.0
SEAT_TIMEOUT_S = 90.0
RELAX_TIMEOUT_S = 90.0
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
    RELAX = "relax"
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
    _next_step_s: float = 0.0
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

    def _enter(self, phase: CalPhase, now: float, prompt: str) -> None:
        self.timings[str(self.phase)] = (
            self.timings.get(str(self.phase), 0.0) + (now - self._phase_started_s))
        self.phase = phase
        self._phase_started_s = now
        self._inside_since_s = None
        # Weights from the phase just finished say nothing about this one, and
        # between a hold point and the next the deck moves on purpose.
        self._weights.clear()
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
            self._ambient_total += obs.gauge_psi
            self._ambient_n += 1
            if in_phase >= TARE_S:
                self.ambient_psi = self._ambient_total / max(1, self._ambient_n)
                self._enter(CalPhase.SEAT, now,
                            "Inflating so the shorts seat. Stand still and hold the rails lightly.")
            return Action(power_percent=0,
                          prompt="Measuring the resting pressure. Do not touch the chamber.")

        if self.phase is CalPhase.SEAT:
            if obs.deck_kg is None:
                return self._fail("The deck is not weighing, so offload cannot be measured.")
            if in_phase > SEAT_TIMEOUT_S:
                return self._fail(
                    "The chamber would not inflate enough to seat the shorts. Check the "
                    "zip is fully closed and the pump is running."
                )
            # The baseline is not known yet, so seat against the weight we can
            # see falling rather than a percentage.
            if self._inside_since_s is None and self.baseline_kg == 0.0:
                self.baseline_kg = obs.deck_kg          # provisional, refined later
            lifted = 1.0 - (obs.deck_kg / self.baseline_kg if self.baseline_kg else 1.0)
            if lifted >= SEAT_OFFLOAD:
                if self._inside_since_s is None:
                    self._inside_since_s = now
                if now - self._inside_since_s >= SEAT_HOLD_S:
                    self.baseline_kg = 0.0              # measured properly at BASELINE
                    self._enter(CalPhase.RELAX, now, "Letting the chamber back down.")
                    self.power = 0
                    return Action(power_percent=0, prompt=self.prompt)
                return Action()
            return self._raise(now)

        if self.phase is CalPhase.RELAX:
            if in_phase > RELAX_TIMEOUT_S:
                return self._fail(
                    "The chamber did not empty. It may be sealed shut, or the leak path "
                    "is blocked -- release it by hand before trying again."
                )
            if obs.gauge_psi <= SETTLED_PSI:
                self._enter(CalPhase.BASELINE, now,
                            "Stand still. Measuring your full weight.")
            return Action(power_percent=0)

        if self.phase is CalPhase.BASELINE:
            if obs.deck_kg is None:
                return self._fail("The deck is not weighing, so offload cannot be measured.")
            if in_phase > BASELINE_TIMEOUT_S:
                return self._fail(
                    "The weight on the deck would not hold still long enough to "
                    "measure. Have the patient stand square with both feet on the "
                    "deck and their hands off the rails, then start again.")
            if not self._deck_held_still(now, obs.deck_kg):
                self._inside_since_s = None
                return Action(prompt="Please stand still — measuring your full weight.")
            if self._inside_since_s is None:
                self._inside_since_s = now
            if now - self._inside_since_s < HOLD_S:
                return Action()
            # The mean of the window, not the last sample: the window is what
            # was judged steady, so it is what should be recorded.
            measured = self._held_mean() or obs.deck_kg
            if measured < MIN_BASELINE_KG:
                return self._fail(
                    f"The deck is only carrying {measured:.1f} kg, which is too "
                    f"little to be the patient's weight. Check that they are "
                    f"standing on the deck with both feet, then start again.")
            self.baseline_kg = measured
            self.points.append(OffloadPoint(
                offload_percent=0.0, gauge_psi=0.0, power_percent=0,
                deck_kg=self.baseline_kg, at_s=round(self._elapsed(now), 1)))
            self._enter(CalPhase.HOLD, now, self._hold_prompt())
            return Action()

        if self.phase is CalPhase.HOLD:
            return self._hold(obs, now, in_phase)

        return Action(finished=True)

    # ---- the per-point loop ----------------------------------------------

    def _hold_prompt(self) -> str:
        target = self.target_percent
        return (f"Taking {target:.0f}% off your weight. Stand still."
                if target is not None else "")

    def _raise(self, now: float) -> Action:
        """One power step up, no faster than the sensor can keep up with."""
        if now < self._next_step_s:
            return Action()
        self._next_step_s = now + STEP_INTERVAL_S
        self.power = min(100, self.power + POWER_STEP)
        return Action(power_percent=self.power)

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

    def _nudge(self, now: float, error_kg: float) -> Action:
        """Heavier than wanted means not lifted enough, so give it more power."""
        if now < self._next_step_s:
            return Action()
        self._next_step_s = now + STEP_INTERVAL_S
        size = POWER_STEP if abs(error_kg) > FINE_STEP_KG else 1
        self.power = max(0, min(100, self.power + (size if error_kg > 0 else -size)))
        return Action(power_percent=self.power)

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

        if abs(error_kg) > self.band_kg():
            self._inside_since_s = None
            return self._nudge(now, error_kg)

        # In the band. It only counts while the patient is actually still --
        # judged on the deck's own average, for the reason in _deck_held_still.
        if not self._deck_held_still(now, obs.deck_kg):
            self._inside_since_s = None
            self.prompt = "Please stand still — hold the rails lightly, feet flat."
            return Action(prompt=self.prompt)

        if self._inside_since_s is None:
            self._inside_since_s = now
        if now - self._inside_since_s < HOLD_S:
            return Action()

        # Recorded where it actually landed, not where it was aimed. The fit
        # wants a true pairing, not a round number.
        reached = 100.0 * (1.0 - obs.deck_kg / self.baseline_kg)
        self.points.append(OffloadPoint(
            offload_percent=round(reached, 2),
            gauge_psi=obs.gauge_psi,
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
