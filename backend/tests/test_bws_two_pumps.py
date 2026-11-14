"""Calibration on the two-pump rig, as it stood on 14 November 2026.

A second pump was fitted and both run from one triac command, roughly doubling
the airflow into the same chamber. The stepping loop that worked on one pump
then failed three ways in one afternoon:

  * the first seat of the session went 44% -> 70% -> 93% -> 100% offload in
    three seconds, lifting the subject clear of the deck;
  * every 30% point oscillated between ~15% and ~55% and timed out;
  * not one point was recorded all day.

The rig here is fitted to that day's trace (handover/two-pump-control/), and
deliberately keeps everything the real loop has to fight: 0.8 s of dead time,
a sensor that updates four times a second, the deck figure being a two-second
rolling mean, and -- for the first seat -- slack in the shorts that swallows air
before anything pressurises.
"""

from __future__ import annotations

from collections import deque

import pytest

from treadmill.bws.calibration import CalibrationRun, CalPhase, Observation
from treadmill.bws.chamber import ChamberModel, ChamberParams

TICK_S = 0.1            # the console's control rate
PLANT_DT = 0.01
DECK_WINDOW_S = 2.0     # Weighing's rolling mean

#: Slack measured from the first seat on 14 November: air the shorts took before
#: any pressure built, in psi-seconds of inflow.
TODAYS_SLACK = 4.5


class TwoPumpRig:
    def __init__(self, body_kg: float = 75.0, slack: float = 0.0,
                 gain_scale: float = 1.0, deck_drift_kg: float = 0.0,
                 tare_offset_psi: float = 0.0) -> None:
        self.chamber = ChamberModel(params=ChamberParams.two_pumps(
            slack_psi_s=slack, gain_scale=gain_scale))
        self.body_kg = body_kg
        self.now = 0.0
        #: The deck going light with no air in the chamber, over the first
        #: fifteen seconds -- what happened at the start of the first live seat.
        self.deck_drift_kg = deck_drift_kg
        #: The gauge's resting reading when the console's tare has aged.
        self.tare_offset_psi = tare_offset_psi
        self._deck: deque[float] = deque(maxlen=int(round(DECK_WINDOW_S / PLANT_DT)))
        #: Highest true offload, by phase, for judging overshoot.
        self.peak: dict[str, float] = {}

    @property
    def true_offload(self) -> float:
        return 100.0 * self.chamber.offload_fraction()

    @property
    def deck_kg(self) -> float:
        if not self._deck:
            return self.body_kg
        return sum(self._deck) / len(self._deck)

    def observe(self) -> Observation:
        return Observation(
            now_s=self.now,
            gauge_psi=(self.chamber.sensor_psi() - self.chamber.params.ambient_psi
                       + self.tare_offset_psi),
            deck_kg=self.deck_kg,
            deck_stable=False,          # as on the real deck: never quiet enough
            pressure_fresh=True,
        )

    def run(self, run: CalibrationRun, limit_s: float = 420.0) -> CalibrationRun:
        steps = int(round(TICK_S / PLANT_DT))
        while run.running and self.now < limit_s:
            action = run.step(self.observe())
            if action.power_percent is not None:
                self.chamber.set_power(action.power_percent)
            for _ in range(steps):
                self.chamber.advance(PLANT_DT)
                drift = self.deck_drift_kg * min(1.0, self.now / 15.0)
                self._deck.append(self.body_kg * (1.0 - self.chamber.offload_fraction())
                                  - drift)
            self.now += TICK_S
            key = str(run.phase)
            if run.phase is CalPhase.HOLD and run.target_percent is not None:
                key = f"hold {run.target_percent:.0f}"
            self.peak[key] = max(self.peak.get(key, 0.0), self.true_offload)
        return run


def test_a_seated_two_pump_sweep_records_every_point() -> None:
    rig = TwoPumpRig()
    run = rig.run(CalibrationRun())

    assert run.phase is CalPhase.DONE, run.error
    assert len(run.points) == 4
    for point, target in zip(run.points[1:], (30.0, 55.0, 70.0)):
        assert abs(point.offload_percent - target) <= 2.0, point


def test_no_point_overshoots_its_target() -> None:
    # Overshoot is more of a person's weight than was asked for.
    rig = TwoPumpRig()
    rig.run(CalibrationRun())

    for target in (30, 55, 70):
        assert rig.peak[f"hold {target}"] <= target + 3.0, rig.peak


def test_the_first_seat_with_slack_shorts_does_not_run_away() -> None:
    # The 15:06 event: slack, then the shorts go taut with the pumps high.
    rig = TwoPumpRig(slack=TODAYS_SLACK)
    run = rig.run(CalibrationRun())

    assert rig.peak["seat"] < 60.0, rig.peak
    assert run.phase is CalPhase.DONE, run.error


def test_twice_the_slack_still_stays_well_short_of_lifting_them() -> None:
    rig = TwoPumpRig(slack=2 * TODAYS_SLACK)
    rig.run(CalibrationRun())

    assert rig.peak["seat"] < 66.0, rig.peak


@pytest.mark.parametrize("gain_scale", [0.7, 1.4])
def test_a_leaky_or_a_tight_seal_still_calibrates(gain_scale: float) -> None:
    # People differ: a loose fit holds less pressure per point of power, a
    # snug one more. Both have to work without retuning.
    rig = TwoPumpRig(gain_scale=gain_scale)
    run = rig.run(CalibrationRun())

    assert run.phase is CalPhase.DONE, run.error
    for target in (30, 55, 70):
        assert rig.peak[f"hold {target}"] <= target + 4.0, rig.peak


def test_the_whole_calibration_is_quicker_than_the_one_pump_record() -> None:
    # Tuesday's one-pump run took 145 s. The point of the second pump was
    # speed, and with a controller that suits it, it delivers.
    rig = TwoPumpRig(slack=TODAYS_SLACK)
    run = rig.run(CalibrationRun())

    assert run.phase is CalPhase.DONE, run.error
    assert rig.now < 145.0, f"took {rig.now:.0f} s"


def test_a_dropout_resumes_with_the_pumps_actually_running() -> None:
    # The console stops the pumps during a pressure dropout. The run must not
    # go on believing they are still at its last power, or a controller that
    # has not changed its mind would never send the command again.
    rig = TwoPumpRig()
    run = CalibrationRun()
    while run.phase is not CalPhase.HOLD:
        a = run.step(rig.observe())
        if a.power_percent is not None:
            rig.chamber.set_power(a.power_percent)
        for _ in range(10):
            rig.chamber.advance(PLANT_DT)
            rig._deck.append(rig.body_kg * (1.0 - rig.chamber.offload_fraction()))
        rig.now += TICK_S
    for _ in range(100):                       # ten seconds into the first point
        a = run.step(rig.observe())
        if a.power_percent is not None:
            rig.chamber.set_power(a.power_percent)
        for _ in range(10):
            rig.chamber.advance(PLANT_DT)
        rig.now += TICK_S
    assert run.power > 0

    rig.chamber.set_power(0)                    # the console's cut
    run.absorb_pause(3.0)
    rig.now += 3.0

    assert run.power == 0
    action = run.step(rig.observe())
    assert action.power_percent is not None and action.power_percent > 0


def test_recorded_pressure_and_offload_describe_the_same_moment() -> None:
    # The deck figure lags the chamber by about a second; a point taken while
    # the chamber is still moving would pair two different moments. Checked
    # against the rig's own truth: the pressure each point recorded should
    # imply the offload it recorded.
    rig = TwoPumpRig()
    run = rig.run(CalibrationRun())
    lift = rig.chamber.params.lift_psi_at_full_offload

    assert run.phase is CalPhase.DONE, run.error
    for point in run.points[1:]:
        implied = 100.0 * point.gauge_psi / lift
        assert abs(implied - point.offload_percent) <= 0.6, point


def test_the_baseline_is_taken_with_the_chamber_actually_empty() -> None:
    # Taken while the chamber still carried some of the patient, the baseline
    # read 0.72% low, and every offload figure afterwards inherited it.
    rig = TwoPumpRig()
    run = rig.run(CalibrationRun())

    assert run.phase is CalPhase.DONE, run.error
    assert abs(1.0 - run.baseline_kg / rig.body_kg) <= 0.003


# ---- holding an offload for a walking patient --------------------------------
#
# Once calibrated, the therapist picks an offload and the console holds it
# while the patient walks. The fixed-step loop that did this oscillated on two
# pumps: a 30% hold swung between 18% and 38% for as long as it ran.


def _held(gain_scale: float = 1.0, target: float = 30.0, hint_scale: float = 1.0,
          seconds: float = 60.0, slack: float = 0.0) -> list[float]:
    import asyncio
    import math

    from tests.test_bws import Harness

    from treadmill.bws.mapping import OffloadPoint, fit_mapping

    async def go() -> list[float]:
        h = Harness(body_kg=75.0)
        params = ChamberParams.two_pumps(gain_scale=gain_scale, slack_psi_s=slack)
        h.chamber = ChamberModel(params=params)
        h.link.chamber = h.chamber
        real = h.chamber.sensor_psi
        # Gait: each step pulses the chamber a little.
        h.chamber.sensor_psi = lambda: real() + 0.004 * math.sin(2 * math.pi * 1.7 * h.now)
        await h.advance(1.0)
        await h.controller.tare()
        await h.advance(3.0)
        lift = params.lift_psi_at_full_offload

        def u_eq(o: float) -> int:
            return int(round(hint_scale * (2 + (o / 100 * lift) * params.leak_per_s
                                           / params.full_flow_psi_per_s * 100)))

        h.controller.mapping = fit_mapping(
            [OffloadPoint(offload_percent=o, gauge_psi=o / 100 * lift,
                          power_percent=u_eq(o) if o else 0,
                          deck_kg=75 * (1 - o / 100), at_s=0.0) for o in (0, 30, 55, 70)],
            75.0, 0.0)
        await h.controller.set_offload(target)
        out = []
        for _ in range(int(seconds / 0.5)):
            await h.advance(0.5)
            out.append(100.0 * h.chamber.offload_fraction())
        return out

    return asyncio.run(go())


@pytest.mark.parametrize("gain_scale", [0.7, 1.0, 1.4])
def test_a_held_offload_stays_put_while_the_patient_walks(gain_scale: float) -> None:
    trace = _held(gain_scale=gain_scale)
    last = trace[-50:]                                  # the last 25 seconds
    assert max(last) - min(last) <= 3.0, f"swinging {min(last):.1f}..{max(last):.1f}"
    assert all(abs(x - 30.0) <= 3.0 for x in last)


def test_a_hold_does_not_overshoot_even_on_a_stale_hint() -> None:
    # The calibration's recorded power can be wrong by the time it is used --
    # a seal that has settled, a harness re-tightened. Starting below it keeps
    # the overshoot small even when it is 30% too high.
    trace = _held(hint_scale=1.3)
    assert max(trace) <= 30.0 + 3.5, f"peaked at {max(trace):.1f}%"


@pytest.mark.parametrize("target", [55.0, 70.0])
def test_higher_offloads_hold_too(target: float) -> None:
    trace = _held(target=target)
    last = trace[-50:]
    assert all(abs(x - target) <= 3.0 for x in last), f"{min(last):.1f}..{max(last):.1f}"


@pytest.mark.parametrize("target", [30.0, 40.0, 55.0])
def test_a_hold_from_an_empty_chamber_does_not_overshoot(target: float) -> None:
    # 14 November, 16:21: a hold started on an empty chamber with the shorts
    # gone slack again. Nothing pressurised while the slack filled, so the PI
    # saw the full error for five seconds, climbed from 18% to 35% power, and
    # the subject went to 59% offload -- far past what was asked.
    trace = _held(target=target, slack=TODAYS_SLACK, seconds=90.0)
    assert max(trace) <= target + 3.5, f"peaked at {max(trace):.1f}%"
    assert all(abs(x - target) <= 3.0 for x in trace[-40:]), \
        f"{min(trace[-40:]):.1f}..{max(trace[-40:]):.1f}"


def test_a_deck_that_drifts_light_does_not_end_seat_early() -> None:
    # The first live seat on 14 November: the deck read 5% light with no air in
    # the chamber at all, seat handed over to the PI while the shorts were still
    # slack, and the subject reached 87% offload. Reproduced here -- 4 kg of
    # drift, today's slack, and the aged tare's 0.0045 psi resting offset.
    rig = TwoPumpRig(slack=TODAYS_SLACK, deck_drift_kg=4.0, tare_offset_psi=0.0045)
    run = rig.run(CalibrationRun())

    assert rig.peak["seat"] < 60.0, rig.peak
    assert run.phase is CalPhase.DONE, run.error
