"""Offloading: the line, the sweep that measures it, the loop that holds it.

Everything here runs against `ChamberModel`, which puts the firmware's own triac
arithmetic behind a tank with a leak. That is not a proof the rig behaves this
way -- it is a way to exercise the console's half of the loop without a patient
zipped into the shorts, and to pin the behaviour that must not regress.

The clock is injected throughout, so a sweep that takes seventy seconds on the
rig takes milliseconds here.
"""

from __future__ import annotations

import math

import pytest

from treadmill.bws.calibration import MIN_BASELINE_KG, CalibrationRun, CalPhase, Observation
from treadmill.bws.chamber import ChamberModel
from treadmill.bws.controller import CEILING_PSI, PAUSE_BUDGET_S, STALE_S, BwsController, BwsError, BwsState
from treadmill.bws.hold import PressureHold
from treadmill.bws.link import BwsUnavailable
from treadmill.bws.mapping import MIN_R_SQUARED, OffloadPoint, fit_mapping
from treadmill.processor import PressureSample
from treadmill.protocol import frames

BODY_KG = 80.0
DT = 0.05


def line_points(slope: float = 0.0046, intercept: float = 0.0,
                offloads: tuple[float, ...] = (0.0, 30.0, 55.0, 80.0)) -> list[OffloadPoint]:
    return [OffloadPoint(offload_percent=o, gauge_psi=slope * o + intercept,
                         power_percent=int(o / 2), deck_kg=BODY_KG * (1 - o / 100),
                         at_s=float(i)) for i, o in enumerate(offloads)]


# ---- the line -----------------------------------------------------------


def test_a_clean_sweep_fits_a_line_and_is_accepted():
    mapping = fit_mapping(line_points(), BODY_KG, 14.7)
    assert mapping.quality.ok
    assert mapping.quality.r_squared == pytest.approx(1.0, abs=1e-6)
    assert mapping.pressure_for(40.0) == pytest.approx(0.184, abs=1e-4)


def test_the_line_is_never_asked_beyond_where_it_was_measured():
    # The hazard that decides the whole design. Fitting 0-40% and asking for
    # 80% overshoots by up to 7.6% of body weight on the thesis's own subjects --
    # the console believing it lifted more than it did, which puts weight back
    # onto a leg that cannot take it. So: refuse, loudly.
    mapping = fit_mapping(line_points(offloads=(0.0, 20.0, 40.0)), BODY_KG, 14.7)
    assert mapping.max_offload_percent == 40.0
    mapping.pressure_for(40.0)                     # the edge is fine
    with pytest.raises(ValueError, match="only calibrated to 40%"):
        mapping.pressure_for(60.0)


def test_readings_that_do_not_lie_on_a_line_are_refused():
    points = line_points()
    points[2] = OffloadPoint(offload_percent=55.0, gauge_psi=0.40, power_percent=27,
                             deck_kg=36.0, at_s=2.0)          # a slipped seal
    quality = fit_mapping(points, BODY_KG, 14.7).quality
    assert not quality.ok
    assert quality.r_squared < MIN_R_SQUARED
    assert "line" in quality.problem.lower()


def test_three_points_are_the_fewest_worth_judging():
    with pytest.raises(ValueError):
        fit_mapping(line_points(offloads=(0.0, 50.0)), BODY_KG, 14.7)


def test_the_power_hint_comes_from_the_nearest_measured_point():
    mapping = fit_mapping(line_points(), BODY_KG, 14.7)
    assert mapping.power_hint_for(56.0) == 27        # the 55% point's power


# ---- the hold loop ------------------------------------------------------


def hold_against_chamber(target_psi: float, start_power: int, seconds: float = 30.0,
                         ripple: float = 0.0) -> tuple[ChamberModel, PressureHold]:
    import math
    chamber = ChamberModel()
    loop = PressureHold(target_psi=target_psi, power=start_power)
    chamber.set_power(start_power)
    t = next_read = 0.0
    while t < seconds:
        if t >= next_read:
            next_read += chamber.params.sensor_period_s
            reading = (chamber.sensor_psi() - chamber.params.ambient_psi
                       + ripple * math.sin(2 * math.pi * 1.7 * t))
            power = loop.update(reading, t)
            if power is not None:
                chamber.set_power(power)
        chamber.advance(DT)
        t += DT
    return chamber, loop


def test_the_hold_loop_reaches_the_pressure_it_was_given():
    chamber, loop = hold_against_chamber(0.1843, 36)
    assert abs(chamber.gauge_psi - 0.1843) <= loop.deadband()
    assert loop.settled


def test_it_does_not_claim_to_be_holding_the_moment_pressure_arrives():
    # Pressure reaches the target seconds before the patient is carrying less:
    # the chamber equalises, the harness takes up, and the weight reading is a
    # two-second average. Announcing "holding 40%" at the first in-band reading
    # overstated what had actually come off by up to ten percentage points.
    from treadmill.bws.hold import SETTLE_DWELL_S
    loop = PressureHold(target_psi=0.1843, power=40)
    assert loop.update(0.1843, 0.0) is None
    assert not loop.settled, "one reading inside the band is not holding"
    assert loop.update(0.1843, SETTLE_DWELL_S - 0.5) is None
    assert not loop.settled
    assert loop.update(0.1843, SETTLE_DWELL_S + 0.1) is None
    assert loop.settled


def test_drifting_out_of_the_band_stops_it_reporting_a_hold():
    loop = PressureHold(target_psi=0.1843, power=40)
    loop.update(0.1843, 0.0)
    loop.update(0.10, 1.0)                      # a long way below again
    assert not loop.settled
    for t in range(1, 40):                       # let the average come back up
        loop.update(0.1843, 1.5 + t * 0.25)
    assert loop.settled
    loop.update(0.10, 60.0)
    assert not loop.settled, "a real drift out of the band is not holding"


def test_once_settled_the_loop_stops_touching_the_pump():
    # A one-sided actuator against an unmeasured leak will oscillate if it keeps
    # correcting. The chamber holds itself at a given power, so the loop must
    # leave it there.
    chamber, loop = hold_against_chamber(0.1843, 36, seconds=60.0)
    settled_power = loop.power
    for _ in range(40):
        assert loop.update(chamber.gauge_psi, 1000.0) is None
    assert loop.power == settled_power


def test_a_walking_ripple_does_not_make_it_hunt():
    # A walking patient modulates the chamber by about as much as the deadband
    # is wide. The loop must neither chase that nor let it stop the hold from
    # ever reporting itself as held.
    _, loop = hold_against_chamber(0.1843, 36, seconds=40.0, ripple=0.004)
    assert loop.settled, "a correctly held offload must still read as held"
    assert abs(loop.mean_psi - 0.1843) <= loop.deadband()


def test_above_target_it_commands_nothing_and_waits_for_the_leak():
    loop = PressureHold(target_psi=0.05, power=0)
    assert loop.update(0.30, 0.0) is None, "there is no actuator in that direction"
    assert loop.power == 0


def test_sitting_high_with_the_pump_off_is_reported_rather_than_hidden():
    loop = PressureHold(target_psi=0.05, power=0)
    loop.update(0.30, 0.0)
    assert not loop.stuck_high
    loop.update(0.30, 10.0)
    assert loop.stuck_high, "the operator should be told why nothing is happening"


def test_a_deadband_narrower_than_one_power_step_is_never_used():
    # One percent of triac moves the chamber about 0.009 psi. A tighter band is
    # a band the loop cannot land inside.
    assert PressureHold(target_psi=0.01).deadband() >= 0.010


# ---- the sweep ----------------------------------------------------------


class Rig:
    """A chamber, a deck that unloads as it inflates, and a clock we own."""

    def __init__(self, body_kg: float = 100.0, leak: float | None = None) -> None:
        self.chamber = ChamberModel()
        if leak is not None:
            self.chamber.set_leak_fault(leak)
        self.body_kg = body_kg
        self.now = 0.0
        self.frozen: float | None = None
        #: Peak-to-peak movement of the deck's own average, in kg. This is what
        #: an unsteady patient looks like now: the console judges stillness by
        #: whether that average wanders, not by Weighing's `stable` flag, which
        #: on the real deck is never true because its noise floor sits above
        #: the flag's threshold.
        self.sway_kg = 0.0

    @property
    def deck_kg(self) -> float:
        base = self.body_kg * (1.0 - self.chamber.offload_fraction())
        if self.sway_kg:
            # A slow shuffle, not sensor noise: half a cycle a second, so a
            # two-second window sees the whole swing.
            base += 0.5 * self.sway_kg * math.sin(2.0 * math.pi * 0.5 * self.now)
        return base

    def observe(self, stable: bool = True) -> Observation:
        return Observation(
            now_s=self.now,
            gauge_psi=self.chamber.sensor_psi() - self.chamber.params.ambient_psi,
            deck_kg=self.frozen if self.frozen is not None else self.deck_kg,
            deck_stable=stable,
            pressure_fresh=True,
        )

    def run_sweep(self, run: CalibrationRun, limit_s: float = 400.0,
                  stable: bool = True) -> CalibrationRun:
        while run.running and self.now < limit_s:
            action = run.step(self.observe(stable))
            if action.power_percent is not None:
                self.chamber.set_power(action.power_percent)
            self.chamber.advance(DT)
            self.now += DT
        return run


def test_a_full_sweep_records_ordered_points_and_fits():
    rig = Rig()
    run = rig.run_sweep(CalibrationRun())
    assert run.phase is CalPhase.DONE, run.error
    offloads = [p.offload_percent for p in run.points]
    assert offloads == sorted(offloads)
    assert len(run.points) == len(run.targets) + 1, "the baseline is a point too"
    assert run.points[0].offload_percent == pytest.approx(0.0, abs=0.5)
    assert run.points[-1].offload_percent >= 65.0      # top target is 70%
    mapping = fit_mapping(run.points, run.baseline_kg, run.ambient_psi)
    assert mapping.quality.ok, mapping.quality.problem


def test_the_sweep_records_where_it_landed_not_where_it_aimed():
    # The finest triac step moves the deck about 1.9 kg, so a target is reached
    # to within a rung of a ladder, never exactly. Recording the round number
    # instead of the real one is how a good line gets a false slope.
    rig = Rig()
    run = rig.run_sweep(CalibrationRun())
    assert run.phase is CalPhase.DONE
    aimed = set(run.targets)
    landed = {p.offload_percent for p in run.points[1:]}
    assert landed != aimed, "an exact hit on every target would mean rounding"
    for point, target in zip(run.points[1:], run.targets, strict=True):
        assert abs(point.offload_percent - target) < 6.0


def test_the_sweep_finishes_inside_the_time_a_patient_will_stand_for():
    rig = Rig()
    run = rig.run_sweep(CalibrationRun())
    assert run.phase is CalPhase.DONE
    assert run.progress()["elapsed_s"] < 150.0, run.timings


def test_a_patient_who_will_not_stand_still_is_asked_to_and_then_it_stops():
    rig = Rig()
    rig.sway_kg = 6.0          # shifting about, well past the 1 kg tolerance
    run = rig.run_sweep(CalibrationRun())
    assert run.phase is CalPhase.FAILED
    assert "still" in run.error.lower() or "steady" in run.error.lower()


def test_a_deck_that_stops_responding_fails_rather_than_pumping_for_ever():
    rig = Rig()
    run = CalibrationRun()
    # Get as far as the baseline, then freeze the deck: the pump will push and
    # nothing will move. This is the shape of a burst seal.
    while run.phase in (CalPhase.TARE, CalPhase.SEAT, CalPhase.RELAX, CalPhase.BASELINE):
        action = run.step(rig.observe())
        if action.power_percent is not None:
            rig.chamber.set_power(action.power_percent)
        rig.chamber.advance(DT)
        rig.now += DT
        if rig.now > 200:
            break
    rig.frozen = run.baseline_kg or 100.0
    rig.run_sweep(run)
    assert run.phase is CalPhase.FAILED
    assert run.power == 0, "a failed run must not leave the pump running"


def test_an_aborted_run_cuts_the_pump():
    rig = Rig()
    run = CalibrationRun()
    while run.running and rig.now < 300.0:
        action = run.step(rig.observe())
        if action.power_percent is not None:
            rig.chamber.set_power(action.power_percent)
        rig.chamber.advance(DT)
        rig.now += DT
        if run.phase is CalPhase.HOLD and run.power > 0:
            break
    assert run.power > 0
    assert run.abort("Stopped by the operator.").power_percent == 0
    assert run.phase is CalPhase.ABORTED


def test_every_phase_is_timed_so_a_live_run_can_be_tuned():
    rig = Rig()
    run = rig.run_sweep(CalibrationRun())
    assert set(run.timings) >= {"tare", "seat", "hold"}


# ---- the controller, and the things that stop the pump -------------------


class FakeLink:
    """Records commands and drives a chamber, like the board would."""

    name = "fake"

    def __init__(self, chamber: ChamberModel | None = None, fail: bool = False) -> None:
        self.chamber = chamber
        self.commands: list[int] = []
        self.fail = fail

    async def set_power(self, percent: int) -> None:
        if self.fail:
            from treadmill.bws.link import BwsUnavailable
            raise BwsUnavailable("gone")
        self.commands.append(percent)
        if self.chamber is not None:
            self.chamber.set_power(percent)


class Harness:
    """A controller wired to a chamber, stepped by hand on our own clock."""

    def __init__(self, body_kg: float = 100.0) -> None:
        self.chamber = ChamberModel()
        self.link = FakeLink(self.chamber)
        self.body_kg = body_kg
        self.now = 0.0
        self.stable = True
        #: As on the Rig: an unsteady patient moves the deck's average, which is
        #: what the console now judges, rather than flipping Weighing's flag.
        self.sway_kg = 0.0
        self.device_ms = 0
        self.feed_pressure = True
        self.controller = BwsController(self.link, self._deck, clock=lambda: self.now)

    def _deck(self) -> tuple[float, bool] | None:
        kg = self.body_kg * (1.0 - self.chamber.offload_fraction())
        if self.sway_kg:
            kg += 0.5 * self.sway_kg * math.sin(2.0 * math.pi * 0.5 * self.now)
        return (kg, self.stable)

    async def advance(self, seconds: float) -> None:
        steps = int(seconds / DT)
        for _ in range(steps):
            self.chamber.advance(DT)
            self.now += DT
            self.device_ms += int(DT * 1000)
            if self.feed_pressure:
                self.controller.on_pressure(PressureSample(
                    arrival_us=int(self.now * 1e6), device_ms=self.device_ms,
                    psi=self.chamber.sensor_psi(), segment=1))
            await self.controller._tick()


@pytest.mark.asyncio
async def test_a_machine_with_no_pump_says_so_and_refuses_everything():
    controller = BwsController(None)
    assert not controller.available
    assert controller.state is BwsState.UNAVAILABLE
    with pytest.raises(BwsError, match="no air pump"):
        await controller.tare()
    with pytest.raises(BwsError):
        await controller.start_calibration()


@pytest.mark.asyncio
async def test_taring_turns_the_absolute_reading_into_a_gauge_one():
    h = Harness()
    await h.controller.tare()
    await h.advance(3.0)
    assert h.controller.tared
    assert h.controller.ambient_psi == pytest.approx(h.chamber.params.ambient_psi, abs=0.01)
    assert h.controller.gauge_psi == pytest.approx(0.0, abs=0.01)
    assert h.controller.state is BwsState.IDLE


@pytest.mark.asyncio
async def test_nothing_is_calibrated_before_the_sensor_is_tared():
    h = Harness()
    with pytest.raises(BwsError, match="[Tt]are"):
        await h.controller.start_calibration()


@pytest.mark.asyncio
async def test_calibration_with_no_scale_is_refused_before_the_pump_moves():
    h = Harness()
    await h.controller.tare()
    await h.advance(3.0)
    h.controller.deck_reader = lambda: None
    with pytest.raises(BwsError, match="load cells"):
        await h.controller.start_calibration()
    assert h.controller.power == 0


@pytest.mark.asyncio
async def test_the_whole_procedure_runs_and_then_holds_an_offload():
    h = Harness()
    await h.controller.tare()
    await h.advance(3.0)
    await h.controller.start_calibration()
    await h.advance(200.0)
    assert h.controller.state is BwsState.IDLE, h.controller.fault
    assert h.controller.calibrated, h.controller.fault
    assert h.controller.power == 0, "calibration ends with the pump off"

    await h.controller.set_offload(40.0)
    await h.advance(30.0)
    assert h.controller.state is BwsState.HOLDING
    measured = 100.0 * (1.0 - h.chamber.offload_fraction() * 0 - h._deck()[0] / h.body_kg)
    assert measured == pytest.approx(40.0, abs=5.0), f"asked 40%, got {measured:.1f}%"


@pytest.mark.asyncio
async def test_an_offload_above_what_was_measured_is_refused():
    h = Harness()
    await h.controller.tare()
    await h.advance(3.0)
    await h.controller.start_calibration((20.0, 35.0, 50.0))
    await h.advance(200.0)
    assert h.controller.calibrated, h.controller.fault
    with pytest.raises(BwsError, match="only calibrated"):
        await h.controller.set_offload(85.0)
    assert h.controller.power == 0


@pytest.mark.asyncio
async def test_holding_an_offload_without_a_calibration_is_refused():
    h = Harness()
    await h.controller.tare()
    await h.advance(3.0)
    with pytest.raises(BwsError, match="not been calibrated"):
        await h.controller.set_offload(30.0)


@pytest.mark.asyncio
async def test_pressure_past_the_ceiling_cuts_the_pump_and_latches():
    # From a hold: driving by hand ignores the sensor altogether (see below).
    h = Harness()
    await _holding(h)
    # The simulated chamber tops out at about 0.64 psi, below the ceiling -- so
    # the cut-out is driven with a reading a stiffer real chamber would give.
    h.feed_pressure = False
    # Sustained, as a real over-pressure is: a single reading this far from the
    # last one would be thrown away as corruption.
    for i in range(14):
        h.controller.on_pressure(PressureSample(0, 50_000 + 50 * i,
                                                h.chamber.params.ambient_psi + 0.95, 1))
        await h.advance(0.05)
    await h.advance(0.2)
    assert h.controller.state is BwsState.FAULT
    assert h.controller.power == 0
    assert "limit" in h.controller.fault
    # Latched: it does not quietly start again when pressure falls.
    h.feed_pressure = True
    await h.advance(60.0)
    assert h.controller.state is BwsState.FAULT
    with pytest.raises(BwsError, match="[Cc]lear the fault"):
        await h.controller.set_offload(20.0)
    await h.controller.rearm()
    assert h.controller.state is BwsState.IDLE and not h.controller.fault


@pytest.mark.asyncio
async def test_with_the_cut_out_on_a_sensor_that_stops_reading_cuts_the_pump():
    h = Harness()
    h.controller.stop_pump_when_pressure_stops = True   # the optional cut-out
    await _holding(h)
    assert h.controller.power > 0
    h.feed_pressure = False
    await h.advance(3.0)
    assert h.controller.state is BwsState.FAULT
    assert h.controller.power == 0
    assert "stopped arriving" in h.controller.fault


@pytest.mark.asyncio
async def test_a_sensor_stuck_at_its_top_is_treated_as_blind_not_as_a_reading():
    # The BMP280 saturates near 1100 hPa and the firmware does not notice. A
    # number that has stopped rising looks exactly like a chamber that has
    # stopped filling, which is the one reading that must never be believed.
    # Persistently, though: one reading at the top is corruption (below), a run
    # of them for SUSPECT_PERSIST_S is a sensor that has hit its ceiling.
    h = Harness()
    await h.controller.tare()
    await h.advance(3.0)
    h.feed_pressure = False
    for i in range(20):                      # one second of readings at the top
        h.controller.on_pressure(PressureSample(0, 99_000 + 50 * i, frames.BMP280_MAX_PSI, 1))
        await h.advance(0.05)
    assert h.controller.state is BwsState.FAULT
    assert h.controller.power == 0
    assert "top of its range" in h.controller.fault


@pytest.mark.asyncio
async def test_losing_the_board_while_pumping_is_a_fault_not_a_silence():
    h = Harness()
    await h.controller.tare()
    await h.advance(3.0)
    await h.controller.manual_power(40)
    h.controller.on_link_change(connected=False)
    assert h.controller.state is BwsState.FAULT
    assert "disconnected" in h.controller.fault
    assert "mains" in h.controller.fault, "the operator needs to be told what to do"


@pytest.mark.asyncio
async def test_losing_the_board_with_the_pump_already_off_is_not_a_fault():
    h = Harness()
    h.controller.on_link_change(connected=False)
    assert h.controller.state is BwsState.IDLE


@pytest.mark.asyncio
async def test_ending_a_session_vents():
    h = Harness()
    await h.controller.tare()
    await h.advance(3.0)
    await h.controller.manual_power(50)
    await h.controller.end_session()
    assert h.controller.power == 0
    assert h.link.commands[-1] == 0


@pytest.mark.asyncio
async def test_closing_down_vents_even_with_no_session():
    h = Harness()
    # A reading has to have arrived: the pump never starts blind.
    await h.advance(0.2)
    await h.controller.manual_power(60)
    await h.controller.aclose()
    assert h.link.commands[-1] == 0


@pytest.mark.asyncio
async def test_aborting_a_calibration_vents_and_says_why():
    h = Harness()
    await h.controller.tare()
    await h.advance(3.0)
    await h.controller.start_calibration()
    await h.advance(30.0)
    await h.controller.abort_calibration("The patient asked to stop.")
    assert h.controller.power == 0
    assert h.link.commands[-1] == 0
    assert "patient asked to stop" in h.controller.fault


@pytest.mark.asyncio
async def test_setting_zero_offload_needs_no_calibration_and_cuts_the_pump():
    # Whatever else is broken, "put me back down" must always work.
    h = Harness()
    # A reading has to have arrived: the pump never starts blind.
    await h.advance(0.2)
    await h.controller.manual_power(45)
    await h.controller.set_offload(0)
    assert h.controller.power == 0
    assert h.controller.state is BwsState.IDLE


@pytest.mark.asyncio
async def test_the_snapshot_never_reports_an_offload_it_has_not_measured():
    h = Harness()
    snap = h.controller.snapshot()
    assert snap["gauge_psi"] is None and not snap["tared"]
    assert snap["measured_offload"] is None
    assert snap["calibrated"] is False
    assert snap["ceiling_psi"] == CEILING_PSI


@pytest.mark.asyncio
async def test_a_rejected_fit_leaves_the_session_uncalibrated():
    h = Harness()
    await h.controller.tare()
    await h.advance(3.0)
    await h.controller.start_calibration()
    await h.advance(200.0)
    assert h.controller.calibrated
    h.controller.mapping = None
    with pytest.raises(BwsError, match="not been calibrated"):
        await h.controller.set_offload(30.0)


# ---- keeping the run ----------------------------------------------------


@pytest.mark.asyncio
async def test_a_finished_run_is_written_to_disk_with_its_trace(tmp_path):
    # The runs worth studying on a rig being brought up are often the ones that
    # fail, and a failing rig is a rig that gets restarted.
    import json
    h = Harness()
    h.controller.log_dir = tmp_path / "bws"
    await h.controller.tare()
    await h.advance(3.0)
    await h.controller.start_calibration()
    await h.advance(200.0)
    assert h.controller.calibrated, h.controller.fault

    files = list((tmp_path / "bws").glob("*.json"))
    assert len(files) == 1
    saved = json.loads(files[0].read_text())
    assert saved["phase"] == "done"
    assert len(saved["points"]) == 4
    assert saved["mapping"]["quality"]["ok"]
    assert set(saved["timings"]) >= {"tare", "seat", "hold"}
    assert len(saved["trace"]["rows"]) > 100
    assert saved["trace"]["columns"] == ["t_s", "gauge_psi", "power_percent", "deck_kg"]


@pytest.mark.asyncio
async def test_a_failed_run_is_kept_too(tmp_path):
    h = Harness()
    h.controller.log_dir = tmp_path / "bws"
    await h.controller.tare()
    await h.advance(3.0)
    await h.controller.start_calibration()
    await h.advance(5.0)
    h.sway_kg = 6.0               # the patient will not settle
    await h.advance(400.0)
    saved = [p.name for p in (tmp_path / "bws").glob("*.json")]
    assert saved and "done" not in saved[0]


@pytest.mark.asyncio
async def test_a_disk_that_will_not_take_the_run_does_not_stop_the_pump_loop(tmp_path):
    bad = tmp_path / "not-a-directory"
    bad.write_text("in the way")
    h = Harness()
    h.controller.log_dir = bad / "bws"
    await h.controller.tare()
    await h.advance(3.0)
    await h.controller.start_calibration()
    await h.advance(200.0)
    assert h.controller.calibrated, "a logging failure must not fail the run"


# ---- can we tell a silent pump from a command that never left? ------------
#
# The board acknowledges nothing, so when the pump does not move there are two
# stories and the console used to tell neither: the link refused the payload, or
# the board took it and the pump did not respond. These cover the counters that
# separate them.


class CountingSource:
    """A packet source that refuses some payloads, like a full link window."""

    def __init__(self, refuse_after: int | None = None) -> None:
        self.sent: list[bytes] = []
        self.link_tx_refused = 0
        self.outbound_depth = 0
        self._refuse_after = refuse_after

    def queue_payload(self, payload: bytes) -> None:
        if self._refuse_after is not None and len(self.sent) >= self._refuse_after:
            # The real source counts the refusal and returns; it does not raise.
            self.link_tx_refused += 1
            return
        self.sent.append(payload)


@pytest.mark.asyncio
async def test_a_command_the_link_took_is_counted_as_sent() -> None:
    from treadmill.bws.link import UsbBwsLink

    source = CountingSource()
    link = UsbBwsLink(source)
    controller = BwsController(link, lambda: (80.0, True), clock=lambda: 0.0)

    # A reading has to have arrived: the pump never starts blind.
    controller.on_pressure(PressureSample(0, 1, 14.7, 1))
    await controller.manual_power(40)

    assert controller.snapshot()["commands"] == {"sent": 1, "refused": 0, "queued": 0}
    assert source.sent == [bytes([6, 40])]


@pytest.mark.asyncio
async def test_a_refused_payload_shows_up_as_refused_not_as_silence() -> None:
    from treadmill.bws.link import UsbBwsLink

    source = CountingSource(refuse_after=0)
    controller = BwsController(UsbBwsLink(source), lambda: (80.0, True),
                               clock=lambda: 0.0)

    # A reading has to have arrived: the pump never starts blind.
    controller.on_pressure(PressureSample(0, 1, 14.7, 1))
    await controller.manual_power(40)

    commands = controller.snapshot()["commands"]
    # The host still believes it commanded 40 -- queue_payload did not raise --
    # but the refusal is now visible instead of being indistinguishable from a
    # pump that ignored the order.
    assert commands["sent"] == 1
    assert commands["refused"] == 1
    assert source.sent == []


@pytest.mark.asyncio
async def test_the_snapshot_survives_a_link_with_no_counters() -> None:
    # The simulated board and the test fakes offer no send_stats. A missing
    # counter must not take the whole panel down.
    harness = Harness()
    await harness.advance(0.2)
    await harness.controller.manual_power(30)

    assert harness.controller.snapshot()["commands"] == {"sent": 1}


@pytest.mark.asyncio
async def test_a_failed_send_is_not_counted_as_sent() -> None:
    link = FakeLink(fail=True)
    controller = BwsController(link, lambda: (80.0, True), clock=lambda: 0.0)

    controller.on_pressure(PressureSample(0, 1, 14.7, 1))
    with pytest.raises(BwsUnavailable):
        await controller.manual_power(40)

    assert controller.snapshot()["commands"]["sent"] == 0


# ---- feeding the board's dead-man ------------------------------------------
#
# The triac stops firing if the board hears nothing for ~300 ms. That is what
# makes a stalled board safe, and it only works if the host keeps talking.


@pytest.mark.asyncio
async def test_a_running_pump_is_re_asserted_while_it_runs() -> None:
    harness = Harness()
    await harness.advance(0.2)
    await harness.controller.manual_power(40)
    before = len(harness.link.commands)

    await harness.advance(1.0)

    beats = len(harness.link.commands) - before
    # 1.0s at HEARTBEAT_S=0.2 -- allow for where the tick boundaries land.
    assert 4 <= beats <= 6, beats
    assert set(harness.link.commands[before:]) == {40}


@pytest.mark.asyncio
async def test_an_idle_pump_is_never_re_asserted() -> None:
    # A heartbeat for a stopped pump would be a command to start one.
    harness = Harness()
    await harness.advance(1.0)
    assert harness.link.commands == []


@pytest.mark.asyncio
async def test_the_heartbeat_is_not_counted_as_a_command() -> None:
    # commands_sent answers "did my instruction leave the host"; filling it with
    # heartbeats would make it useless for that.
    harness = Harness()
    await harness.advance(0.2)
    await harness.controller.manual_power(40)
    await harness.advance(1.0)

    assert harness.controller.snapshot()["commands"]["sent"] == 1


@pytest.mark.asyncio
async def test_the_heartbeat_stops_when_a_cut_out_stops_the_pump() -> None:
    harness = Harness()
    harness.controller.stop_pump_when_pressure_stops = True   # the optional cut-out
    await _holding(harness)
    # The real way this happens: the sensor goes quiet while the pump runs.
    harness.feed_pressure = False
    await harness.advance(3.0)                    # past STALE_S: the cut-out fired
    sent_at_fault = len(harness.link.commands)

    await harness.advance(1.0)

    assert harness.controller.state is BwsState.FAULT
    # The 0 that stopped it is the last thing the board hears.
    assert harness.link.commands[-1] == 0
    assert len(harness.link.commands) == sent_at_fault


@pytest.mark.asyncio
async def test_a_dead_link_does_not_turn_a_heartbeat_into_a_fault() -> None:
    harness = Harness()
    await harness.advance(0.2)
    await harness.controller.manual_power(40)
    harness.link.fail = True

    await harness.advance(1.0)       # must not raise

    assert harness.controller.state is BwsState.MANUAL


# ---- the deck's noise floor, measured on the rig ---------------------------
#
# 10 November 2026: with a person standing as still as they could, this deck's
# spread read 0.75-0.76 kg sample after sample -- a floor, not sway -- against
# Weighing's 0.5 kg bar. `deck_stable` was therefore false on all 22 samples of
# a baseline phase, twice in a row, and the run failed at 45 s telling the
# patient to stand stiller than the hardware can measure. The average itself
# held to a few hundred grams throughout.


def test_a_deck_whose_noise_floor_never_settles_still_yields_a_baseline() -> None:
    rig = Rig()
    # deck_stable=False for the whole run, as on the rig.
    run = rig.run_sweep(CalibrationRun(), stable=False)

    assert run.phase is CalPhase.DONE, run.error
    assert run.baseline_kg == pytest.approx(100.0, abs=1.0)
    assert len(run.points) == 4


def test_real_movement_is_still_refused_however_the_flag_reads() -> None:
    # The flag saying "quiet" must not excuse a deck that is visibly moving;
    # otherwise the fix above would just disable the check.
    rig = Rig()
    rig.sway_kg = 6.0
    run = rig.run_sweep(CalibrationRun(), stable=True)

    assert run.phase is CalPhase.FAILED
    assert run.baseline_kg == 0.0 or not run.points


def test_small_wander_is_averaged_rather_than_waited_out() -> None:
    # Half a kilogram is inside tolerance, so the run should take the weight
    # instead of standing there asking for better.
    rig = Rig()
    rig.sway_kg = 0.6
    run = rig.run_sweep(CalibrationRun(), stable=False)

    assert run.phase is CalPhase.DONE, run.error
    assert run.baseline_kg == pytest.approx(100.0, abs=1.0)


# ---- surviving the dropouts the board actually has ------------------------
#
# 10 November 2026, after the firmware learned to free a stuck I2C bus: 17
# dropouts in half an hour, median 359 ms, worst 1350 ms. The console gave up
# at 1.0 s, so the four over a second each threw away a calibration the board
# recovered from a third of a second later.


@pytest.mark.asyncio
async def test_a_dropout_shorter_than_the_threshold_is_never_noticed() -> None:
    harness = Harness()
    await harness.advance(1.0)          # a reading has to arrive before one can stop
    await harness.controller.manual_power(40)
    harness.feed_pressure = False
    await harness.advance(1.4)          # the rig's worst measured gap
    assert harness.controller.state is BwsState.MANUAL
    assert harness.controller.fault == ""


@pytest.mark.asyncio
async def test_a_dropout_mid_calibration_pauses_it_rather_than_failing_it() -> None:
    harness = Harness()
    harness.controller.stop_pump_when_pressure_stops = True   # the optional cut-out
    await harness.advance(1.0)
    await harness.controller.tare()
    await harness.advance(3.0)
    await harness.controller.start_calibration()
    await harness.advance(15.0)         # mid-seat, pump running
    assert harness.controller.state is BwsState.CALIBRATING
    assert harness.controller.power > 0

    harness.feed_pressure = False
    await harness.advance(4.0)          # past STALE_S, inside the budget

    # Pump off, but the run is still alive and says what it is waiting for.
    assert harness.controller.state is BwsState.CALIBRATING
    assert harness.controller.power == 0
    assert "sensor" in harness.controller.snapshot()["prompt"].lower()

    harness.feed_pressure = True
    await harness.advance(30.0)
    assert harness.controller.state is BwsState.CALIBRATING
    assert harness.controller.fault == ""


@pytest.mark.asyncio
async def test_a_sensor_that_never_returns_still_stops_the_run() -> None:
    # Patience has to be finite: somebody is standing in the harness.
    harness = Harness()
    harness.controller.stop_pump_when_pressure_stops = True   # the optional cut-out
    await harness.advance(1.0)
    await harness.controller.tare()
    await harness.advance(3.0)
    await harness.controller.start_calibration()
    await harness.advance(15.0)

    harness.feed_pressure = False
    await harness.advance(PAUSE_BUDGET_S + 5.0)

    assert harness.controller.state is BwsState.FAULT
    assert harness.controller.power == 0
    assert "stopped arriving" in harness.controller.fault


@pytest.mark.asyncio
async def test_the_pump_stops_the_moment_readings_do_even_while_waiting() -> None:
    # The pause is about keeping the run, not about keeping the pump running.
    harness = Harness()
    harness.controller.stop_pump_when_pressure_stops = True   # the optional cut-out
    await harness.advance(1.0)
    await harness.controller.tare()
    await harness.advance(3.0)
    await harness.controller.start_calibration()
    await harness.advance(15.0)
    assert harness.controller.power > 0

    harness.feed_pressure = False
    await harness.advance(STALE_S + 0.3)

    assert harness.controller.power == 0


def test_a_pause_is_not_charged_against_the_point_it_interrupted() -> None:
    run = CalibrationRun()
    rig = Rig()
    # Get it into the sweep, then take a reading of how far along the phase is.
    while run.phase is not CalPhase.HOLD and rig.now < 200.0:
        action = run.step(rig.observe())
        if action.power_percent is not None:
            rig.chamber.set_power(action.power_percent)
        rig.chamber.advance(DT)
        rig.now += DT
    assert run.phase is CalPhase.HOLD

    before = run._phase_started_s
    run.absorb_pause(4.0)

    assert run._phase_started_s == pytest.approx(before + 4.0)


# ---- calibrating against nothing ------------------------------------------
#
# 10 November 2026: a run was started with an empty deck. It took 1.2 kg as the
# body weight and reported all three targets reached in 33 seconds, with
# measured offload reading -60% -- 100 x (1 - 1.9/1.2), which is what dividing
# noise by noise gives you. It reached DONE. Only the fit-quality gate noticing
# a stray point stopped a mapping being installed, and that is luck: a kinder
# noise pattern passes R-squared on nonsense, and the hold loop then drives
# pressure from a line that believes the patient weighs a kilogram.


@pytest.mark.asyncio
async def test_calibration_is_refused_before_the_pump_runs_on_an_empty_deck() -> None:
    harness = Harness()
    harness.body_kg = 1.9
    await harness.advance(1.0)
    await harness.controller.tare()
    await harness.advance(3.0)

    with pytest.raises(BwsError, match="only carrying"):
        await harness.controller.start_calibration()

    assert harness.controller.power == 0
    assert harness.link.commands.count(0) == len(harness.link.commands)


def test_a_baseline_too_light_to_be_a_patient_stops_the_run() -> None:
    # The backstop, for a patient who steps off between starting and BASELINE.
    rig = Rig(body_kg=1.9)
    run = rig.run_sweep(CalibrationRun())

    assert run.phase is CalPhase.FAILED
    assert "too little" in run.error
    assert run.baseline_kg == 0.0


def test_a_real_patient_is_not_caught_by_the_guard() -> None:
    # The line is about an empty deck, not about who may use the machine.
    rig = Rig(body_kg=MIN_BASELINE_KG + 5.0)
    run = rig.run_sweep(CalibrationRun())

    assert run.phase is CalPhase.DONE, run.error



@pytest.mark.asyncio
async def test_letting_go_of_the_pump_forgets_the_reference() -> None:
    # The next person to stand there is not the last one.
    h = Harness()
    await h.advance(1.0)
    await h.controller.tare()
    await h.advance(3.0)
    await h.controller.manual_power(20)
    assert h.controller._manual_reference_kg is not None

    await h.controller.manual_power(0)
    assert h.controller._manual_reference_kg is None


# ---- calibrating in the session wizard -------------------------------------
#
# The wizard's offload step calibrates for the patient on the deck, then holds
# the offload the operator picks, and only then is the session started. So a
# calibration has to survive the session starting, and must not outlive it.


@pytest.mark.asyncio
async def test_the_wizard_calibration_takes_a_fresh_tare_then_runs() -> None:
    h = Harness()
    await h.advance(1.0)
    assert not h.controller.tared

    await h.controller.start_calibration(retare=True)
    assert h.controller.state is BwsState.TARING

    await h.advance(3.0)
    assert h.controller.tared
    assert h.controller.state is BwsState.CALIBRATING


@pytest.mark.asyncio
async def test_the_tares_instruction_does_not_linger_into_the_calibration() -> None:
    # "Do not touch the shorts" stayed on screen all through seating.
    h = Harness()
    await h.advance(1.0)
    await h.controller.start_calibration(retare=True)
    assert "room" in h.controller.prompt.lower()
    await h.advance(3.0)
    assert h.controller.state is BwsState.CALIBRATING
    assert "room" not in h.controller.prompt.lower()


@pytest.mark.asyncio
async def test_the_calibration_says_which_offloads_it_will_record() -> None:
    # The wizard lists the steps ahead of time, so it needs the targets.
    h = Harness()
    await h.advance(1.0)
    await h.controller.start_calibration(retare=True)
    await h.advance(3.0)
    assert h.controller.snapshot()["calibration"]["targets"] == [30.0, 55.0, 70.0]


@pytest.mark.asyncio
async def test_a_tare_that_fails_does_not_start_a_calibration() -> None:
    h = Harness()
    await h.advance(1.0)
    h.feed_pressure = False                     # nothing to tare against
    await h.controller.start_calibration(retare=True)
    await h.advance(5.0)

    assert h.controller.state is BwsState.IDLE
    assert h.controller.run is None
    assert "pressure" in h.controller.fault.lower()


@pytest.mark.asyncio
async def test_starting_the_session_keeps_the_calibration_and_the_offload() -> None:
    h = Harness()
    await h.advance(1.0)
    await h.controller.tare()
    await h.advance(3.0)
    lift = h.chamber.params.lift_psi_at_full_offload
    mapping = fit_mapping([OffloadPoint(offload_percent=o, gauge_psi=o / 100 * lift,
                                        power_percent=int(o), deck_kg=100 * (1 - o / 100),
                                        at_s=0.0) for o in (0, 30, 55, 70)], 100.0, 0.0)
    h.controller.mapping = mapping
    await h.controller.set_offload(30.0)

    await h.controller.begin_session()

    assert h.controller.mapping is mapping
    assert h.controller.state is BwsState.HOLDING
    assert h.controller.target_offload == 30.0


@pytest.mark.asyncio
async def test_ending_the_session_forgets_the_calibration() -> None:
    # One patient's calibration must never be used for the next.
    h = Harness()
    await h.advance(1.0)
    await h.controller.tare()
    await h.advance(3.0)
    lift = h.chamber.params.lift_psi_at_full_offload
    h.controller.mapping = fit_mapping([OffloadPoint(offload_percent=o, gauge_psi=o / 100 * lift,
                                                     power_percent=int(o), deck_kg=100 * (1 - o / 100),
                                                     at_s=0.0) for o in (0, 30, 55, 70)], 100.0, 0.0)
    await h.controller.set_offload(30.0)

    await h.controller.end_session()

    assert h.controller.mapping is None
    assert h.controller.power == 0
    assert h.controller.state is BwsState.IDLE


# ---- weighing before any air goes in ----------------------------------------
#
# The patient is weighed in the same two seconds as the tare, while the chamber
# is still empty. Weighing after seating meant waiting 10-25 s for the chamber
# to empty again first.


def test_the_patient_is_weighed_during_the_tare_and_the_chamber_never_empties() -> None:
    rig = Rig()
    run = rig.run_sweep(CalibrationRun(), stable=True)

    assert run.phase is CalPhase.DONE, run.error
    assert "relax" not in run.timings and "baseline" not in run.timings
    # No air in the chamber when weighed, so no lift hiding in the figure.
    assert run.baseline_kg == pytest.approx(100.0, abs=0.3)
    assert run.points[0].at_s <= 3.0


def test_a_patient_who_moves_while_zeroing_is_weighed_once_they_stand_still() -> None:
    rig = Rig()
    rig.sway_kg = 3.0                    # shifting about: well past the tolerance
    run = CalibrationRun()
    for _ in range(int(4.0 / 0.1)):      # the tare window and a little after
        action = run.step(rig.observe())
        if action.power_percent is not None:
            rig.chamber.set_power(action.power_percent)
        rig.chamber.advance(0.1)
        rig.now += 0.1
    assert run.phase is CalPhase.BASELINE
    assert run.power == 0                 # nothing inflates until they are weighed

    rig.sway_kg = 0.0
    run = rig.run_sweep(run, stable=True)
    assert run.phase is CalPhase.DONE, run.error
    assert run.baseline_kg == pytest.approx(100.0, abs=0.5)


@pytest.mark.asyncio
async def test_calibrating_again_reuses_the_recent_tare_and_weight() -> None:
    # Right after holding an offload the chamber is full. A fresh tare would
    # have to wait for it to empty; minutes later, the same patient, it need not.
    h = Harness()
    await h.advance(1.0)
    await h.controller.start_calibration(retare=True)
    await h.advance(200.0)
    first = h.controller.mapping
    assert first is not None, h.controller.run and h.controller.run.error
    await h.controller.set_offload(40.0)
    await h.advance(20.0)
    assert h.controller.gauge_psi > 0.05

    await h.controller.start_calibration(retare=True, reuse=True)
    assert h.controller.state is BwsState.CALIBRATING          # no taring, no waiting
    assert h.controller.run.baseline_kg == first.baseline_kg
    await h.advance(200.0)
    assert h.controller.mapping is not None, h.controller.run.error


@pytest.mark.asyncio
async def test_a_first_calibration_waits_for_the_chamber_to_empty_and_says_how_long() -> None:
    h = Harness()
    await h.advance(1.0)
    await h.controller.tare()
    await h.advance(3.0)
    await h.controller.manual_power(30)
    await h.advance(10.0)
    await h.controller.manual_power(0)
    await h.advance(0.5)

    with pytest.raises(BwsError, match=r"empties by itself in about \d+ s"):
        await h.controller.start_calibration(retare=True)


# ---- the default: a silent sensor does not stop the pump --------------------
#
# The rig's sensor drops out for seconds at a time, and each dropout was ending
# the session. Now the pump holds the power it had and control resumes when
# readings return.

@pytest.mark.asyncio
async def test_by_default_a_silent_sensor_leaves_a_hand_driven_pump_running() -> None:
    h = Harness()
    assert not h.controller.stop_pump_when_pressure_stops
    await h.controller.tare()
    await h.advance(3.0)
    await h.controller.manual_power(30)
    await h.advance(1.0)
    h.feed_pressure = False
    await h.advance(60.0)
    assert h.controller.state is BwsState.MANUAL
    assert h.controller.power == 30
    assert h.controller.fault == ""
    # By hand the sensor plays no part at all, so not even its silence is tracked.
    assert h.controller.snapshot()["pressure_silent_s"] is None


@pytest.mark.asyncio
async def test_while_silent_the_heartbeat_keeps_the_boards_dead_man_fed() -> None:
    # The board stops the triac after ~300 ms without hearing from us; holding
    # the power means saying it, not going quiet.
    h = Harness()
    await h.controller.tare()
    await h.advance(3.0)
    await h.controller.manual_power(30)
    h.feed_pressure = False
    await h.advance(3.0)
    before = len(h.link.commands)
    await h.advance(2.0)
    beats = h.link.commands[before:]
    assert len(beats) >= 8 and set(beats) == {30}


@pytest.mark.asyncio
async def test_a_hold_keeps_its_power_while_silent_and_steers_again_after() -> None:
    h = Harness()
    await h.controller.tare()
    await h.advance(3.0)
    await h.controller.start_calibration()
    await h.advance(200.0)
    assert h.controller.calibrated, h.controller.fault
    await h.controller.set_offload(40.0)
    await h.advance(30.0)
    assert h.controller.power > 0

    h.feed_pressure = False
    await h.advance(3.0)                # silence declared after STALE_S
    held = h.controller.power
    await h.advance(20.0)
    assert h.controller.state is BwsState.HOLDING
    assert h.controller.power == held, "never steered on a number it cannot see"
    assert "held" in h.controller.prompt

    h.feed_pressure = True
    await h.advance(20.0)
    assert h.controller.state is BwsState.HOLDING
    assert h.controller.snapshot()["pressure_silent_s"] is None
    assert h.controller.prompt == ""
    measured = 100.0 * (1.0 - h._deck()[0] / h.body_kg)
    assert measured == pytest.approx(40.0, abs=5.0)


@pytest.mark.asyncio
async def test_a_calibration_waits_with_its_pump_held_and_then_finishes() -> None:
    h = Harness()
    await h.advance(1.0)
    await h.controller.tare()
    await h.advance(3.0)
    await h.controller.start_calibration()
    await h.advance(15.0)
    assert h.controller.state is BwsState.CALIBRATING
    assert h.controller.power > 0

    h.feed_pressure = False
    await h.advance(3.0)                # silence declared after STALE_S
    power = h.controller.power
    assert power > 0
    await h.advance(60.0)               # far past the old 20 s budget
    assert h.controller.state is BwsState.CALIBRATING
    assert h.controller.power == power
    assert "sensor" in h.controller.prompt.lower()

    h.feed_pressure = True
    await h.advance(200.0)
    assert h.controller.state is BwsState.IDLE, h.controller.fault
    assert h.controller.calibrated, h.controller.fault


# ---- impossible readings ------------------------------------------------------
#
# 27 Nov 2026, on the rig: single readings of 17.48 and 17.37 psi absolute --
# above what a BMP280 can report -- with normal readings either side. Each one
# stopped the pump and ended the hold.

async def _holding(h: Harness) -> None:
    await h.controller.tare()
    await h.advance(3.0)
    await h.controller.start_calibration()
    await h.advance(200.0)
    assert h.controller.calibrated, h.controller.fault
    await h.controller.set_offload(40.0)
    await h.advance(30.0)
    assert h.controller.state is BwsState.HOLDING


def _inject(h: Harness, psi: float) -> bool:
    h.device_ms += 1
    return h.controller.on_pressure(PressureSample(0, h.device_ms, psi, 1))


@pytest.mark.asyncio
async def test_a_single_impossible_reading_is_ignored_and_the_hold_carries_on() -> None:
    h = Harness()
    await _holding(h)
    gauge = h.controller.gauge_psi
    assert _inject(h, 17.4756) is False          # the real one from the rig
    assert h.controller.gauge_psi == gauge, "never believed, not even for a tick"
    await h.advance(10.0)
    assert h.controller.state is BwsState.HOLDING
    assert h.controller.fault == ""
    assert h.controller.snapshot()["readings_ignored"] == 1


@pytest.mark.asyncio
async def test_a_jump_no_pump_could_make_is_ignored() -> None:
    h = Harness()
    await _holding(h)
    assert _inject(h, h.controller.absolute_psi + 2.0) is False
    assert _inject(h, 9.0) is False              # below any air on Earth's surface
    assert _inject(h, float("nan")) is False
    await h.advance(5.0)
    assert h.controller.state is BwsState.HOLDING


@pytest.mark.asyncio
async def test_a_real_change_that_persists_is_believed_after_half_a_second() -> None:
    # Corruption is one reading; a new level that stays is the new level, and
    # the ceiling then judges it as usual.
    h = Harness()
    await h.controller.tare()
    await h.advance(3.0)
    h.feed_pressure = False
    high = h.controller.ambient_psi + 1.2        # past the 0.85 psi ceiling
    for _ in range(14):                          # 0.7 s of it
        h.device_ms += 50
        h.controller.on_pressure(PressureSample(0, h.device_ms, high, 1))
        await h.advance(0.05)
    assert h.controller.gauge_psi == pytest.approx(1.2, abs=1e-6)
    await h.advance(0.2)
    assert h.controller.state is BwsState.FAULT
    assert "limit" in h.controller.fault


@pytest.mark.asyncio
async def test_ordinary_readings_are_all_accepted() -> None:
    h = Harness()
    await _holding(h)
    assert h.controller.snapshot()["readings_ignored"] == 0


# ---- never start blind --------------------------------------------------------

@pytest.mark.asyncio
async def test_driving_by_hand_is_independent_of_the_pressure_sensor() -> None:
    # At the rig team's request: by hand, the sensor plays no part -- it starts
    # without readings, and nothing the sensor says stops it.
    h = Harness()
    h.feed_pressure = False
    await h.advance(1.0)
    await h.controller.manual_power(27)            # no reading has ever arrived
    assert h.controller.state is BwsState.MANUAL and h.controller.power == 27
    for i in range(20):                            # a saturated sensor, for a second
        h.controller.on_pressure(PressureSample(0, 10_000 + 50 * i, frames.BMP280_MAX_PSI, 1))
        await h.advance(0.05)
    await h.advance(30.0)                          # then silence
    assert h.controller.state is BwsState.MANUAL
    assert h.controller.power == 27
    assert h.controller.fault == ""
    await h.controller.manual_power(0)             # Pump off still works
    assert h.controller.power == 0 and h.controller.state is BwsState.IDLE


@pytest.mark.asyncio
async def test_a_hold_and_a_calibration_will_not_start_blind_either() -> None:
    h = Harness()
    await _holding(h)
    await h.controller.set_offload(0)
    h.feed_pressure = False
    await h.advance(3.0)
    with pytest.raises(BwsError, match="No pressure readings"):
        await h.controller.set_offload(40.0)
    with pytest.raises(BwsError, match="No pressure readings"):
        await h.controller.start_calibration()
    assert h.controller.power == 0


@pytest.mark.asyncio
async def test_a_running_hold_can_still_be_retargeted_through_a_dropout() -> None:
    h = Harness()
    await _holding(h)
    h.feed_pressure = False
    await h.advance(3.0)
    await h.controller.set_offload(30.0)       # already holding: allowed
    assert h.controller.state is BwsState.HOLDING
