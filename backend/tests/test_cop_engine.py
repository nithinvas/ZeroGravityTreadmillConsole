"""The COP butterfly engine against walks with known answers.

Level 1 of the test plan: put a known gait in (cop_synth.Walker), check the
numbers that come out. Level 2: the same walk at every board rate from 40 to
1000 Hz gives the same numbers. Level 3: gaps, noise, an unzeroed corner and
very slow walking degrade gracefully instead of producing confident nonsense.
"""

from __future__ import annotations

import pytest

from tests.cop_synth import Walker
from treadmill.cop import analyse, gait_status
from treadmill.cop.metrics import rate_band
from treadmill.cop.resample import GRID_S, UniformResampler, resample

L, W = 0.77, 0.48


def run(w: Walker, rate: float = 244.0, **kw):
    t, cells = w.sample(rate, **{"jitter": 0.2, **kw})
    return analyse(t, cells, length_m=L, width_m=W, belt_m_s=w.belt_m_s)


def _line_truth(w: Walker, roll: float) -> float:
    """Heel-to-toe travel while the foot is alone: the roll over single support."""
    ds = w.double_support if not callable(w.double_support) else 0.2
    return roll * (1 - ds) / (1 + ds)


# ---- resampling ------------------------------------------------------------------


@pytest.mark.parametrize("rate", [40, 100, 244, 1000])
def test_resampler_lands_on_one_grid_at_any_rate(rate):
    t = [i / rate for i in range(int(rate * 2))]
    cells = [[ti, 2 * ti, 0.0, 1.0] for ti in t]
    gt, gv, measured = resample(t, cells)
    assert measured == pytest.approx(rate, rel=0.01)
    steps = [b - a for a, b in zip(gt, gt[1:], strict=False)]
    assert max(steps) == pytest.approx(GRID_S, abs=1e-9)
    # A linear ramp stays a linear ramp: no lag, no overshoot.
    for ti, v in zip(gt[5:-5], gv[5:-5], strict=False):
        assert v is not None and v[0] == pytest.approx(ti, abs=0.006)


def test_a_long_gap_stays_a_gap():
    r = UniformResampler()
    out = []
    for ti in [0.0, 0.01, 0.02, 0.5, 0.51]:
        out += r.push(ti, [1, 1, 1, 1])
    out += r.flush()
    assert any(v is None for _, v in out)


# ---- level 1: known answers ------------------------------------------------------------


def test_a_symmetric_walker_reads_symmetric():
    w = Walker(seconds=60)
    _, m = run(w)
    assert m["quality"]["enough"]
    assert m["load"]["left_pct"] == pytest.approx(50, abs=1)
    assert m["legs"]["line_symmetry_index"] == pytest.approx(0, abs=0.02)
    assert m["legs"]["step_time_ratio"] == pytest.approx(1.0, abs=0.03)
    assert m["crossings"]["lateral_symmetry_cm"] == pytest.approx(0, abs=0.3)


def test_single_support_line_matches_the_roll():
    w = Walker(seconds=60, left_roll=0.20, right_roll=0.14)
    _, m = run(w)
    assert m["legs"]["line_left_cm"] == pytest.approx(100 * _line_truth(w, 0.20), rel=0.1)
    assert m["legs"]["line_right_cm"] == pytest.approx(100 * _line_truth(w, 0.14), rel=0.1)
    truth_si = (0.20 - 0.14) / (0.20 + 0.14)
    assert m["legs"]["line_symmetry_index"] == pytest.approx(truth_si, abs=0.03)
    assert m["legs"]["line_shorter"] == "right"


@pytest.mark.parametrize("right_scale", [1.0, 0.8, 0.6])
def test_known_load_split(right_scale):
    w = Walker(seconds=60, right_scale=right_scale)
    _, m = run(w)
    truth = 100 * 1 / (1 + right_scale)
    assert m["load"]["left_pct"] == pytest.approx(truth, abs=2)


def test_load_on_one_leg_does_not_read_as_a_shorter_line():
    """Loading a leg less must not look like that foot rolling less."""
    _, m = run(Walker(seconds=60, right_scale=0.7))
    assert abs(m["legs"]["line_symmetry_index"]) < 0.05


def test_crossing_wander_grows_with_foot_placement_scatter():
    sds = []
    for scatter in (0.0, 0.01, 0.02):
        _, m = run(Walker(seconds=60, lateral_sd=scatter, seed=3))
        sds.append(m["crossings"]["lateral_sd_cm"])
    assert sds[0] < 0.1
    assert sds[1] > sds[0] and sds[2] > sds[1]
    assert sds[2] / sds[1] == pytest.approx(2.0, rel=0.25)      # wander scales with scatter


def test_kde_area_grows_with_wander():
    areas = [run(Walker(seconds=60, lateral_sd=s, seed=5))[1]["crossings"]["kde"]["area95_cm2"]
             for s in (0.005, 0.01, 0.02)]
    assert areas[0] < areas[1] < areas[2]


@pytest.mark.parametrize("dx,dy", [(0.10, 0.0), (-0.10, 0.0), (0.0, 0.20), (0.05, -0.20)])
def test_where_on_the_deck_they_walk_changes_nothing(dx, dy):
    """Position invariance: the reason front/back position was dropped."""
    base = run(Walker(seconds=60, lateral_sd=0.01, seed=2))[1]
    moved = run(Walker(seconds=60, lateral_sd=0.01, seed=2, shift_x=dx, shift_y=dy))[1]
    for group, key in [("load", "left_pct"), ("legs", "line_left_cm"), ("legs", "line_right_cm"),
                       ("crossings", "lateral_symmetry_cm"), ("crossings", "lateral_sd_cm"),
                       ("crossings", "ap_sd_cm"), ("crossings", "step_width_cm")]:
        assert moved[group][key] == pytest.approx(base[group][key], abs=0.25), (group, key)


def test_deck_size_scales_centimetres_not_ratios():
    w = Walker(seconds=60, lateral_sd=0.01, right_roll=0.15)
    t, cells = w.sample(244, jitter=0.2)
    _, a = analyse(t, cells, length_m=L, width_m=W, belt_m_s=None)
    _, b = analyse(t, cells, length_m=L * 1.1, width_m=W * 1.1, belt_m_s=None)
    assert b["crossings"]["step_width_cm"] == pytest.approx(1.1 * a["crossings"]["step_width_cm"], rel=0.03)
    assert b["load"]["left_pct"] == pytest.approx(a["load"]["left_pct"], abs=0.5)
    assert b["legs"]["line_symmetry_index"] == pytest.approx(a["legs"]["line_symmetry_index"], abs=0.02)


def test_wander_growing_through_the_test_is_seen():
    _, m = run(Walker(seconds=70, lateral_sd=0.004, lateral_sd_end=0.03))
    d = m["drift"]
    assert d["available"] and d["lateral_sd_last_cm"] > 1.5 * d["lateral_sd_first_cm"]
    _, flat = run(Walker(seconds=70, lateral_sd=0.01))
    f = flat["drift"]
    assert f["lateral_sd_last_cm"] < 1.5 * f["lateral_sd_first_cm"] + 0.3


def test_jogging_is_recognised_and_left_out():
    res, m = run(Walker(seconds=40, cadence=160, belt_m_s=2.0, double_support=-0.25))
    assert m["quality"]["steps"]["jog"] > 0.9 * sum(m["quality"]["steps"].values())
    assert m["crossings"]["n"] == 0
    assert not m["quality"]["enough"]
    assert gait_status(res) == "jogging"


def test_walk_to_jog_switches_at_the_right_step():
    switch = 30
    w = Walker(seconds=40, cadence=130, belt_m_s=1.5,
               double_support=lambda k: 0.2 if k < switch else -0.25)
    res, _ = run(w)
    step_s = 60 / 130
    first_jog = next(s for s in res.steps if s.kind == "jog")
    assert first_jog.t - 10.0 == pytest.approx(switch * step_s, abs=2.5 * step_s)
    kinds = [s.kind for s in res.steps]
    assert "walk" in kinds[: switch - 3] and all(k != "jog" for k in kinds[: switch - 3])


def test_status_reads_transition_while_mixed():
    w = Walker(seconds=40, cadence=130, belt_m_s=1.5,
               double_support=lambda k: 0.2 if k % 2 == 0 or k < 20 else -0.25)
    res, _ = run(w)
    assert gait_status(res) == "transition"


# ---- level 2: any board rate --------------------------------------------------------------


@pytest.mark.parametrize("rate", [40, 60, 80, 120, 244, 500, 1000])
def test_the_same_walk_at_every_rate(rate):
    w = Walker(seconds=60, lateral_sd=0.01, right_scale=0.85, right_roll=0.16, seed=4)
    ref = run(w, 1000)[1]
    got = run(w, rate)[1]
    tight = rate >= 120
    tol = {"pct": 1.0 if tight else 2.0, "cm": 0.3 if tight else 0.8, "si": 0.02 if tight else 0.05}
    assert got["load"]["left_pct"] == pytest.approx(ref["load"]["left_pct"], abs=tol["pct"])
    si, sd = "line_symmetry_index", "lateral_sd_cm"
    assert got["legs"][si] == pytest.approx(ref["legs"][si], abs=tol["si"])
    assert got["crossings"][sd] == pytest.approx(ref["crossings"][sd], abs=tol["cm"])
    assert got["crossings"]["n"] >= ref["crossings"]["n"] - 3
    assert got["quality"]["rate_band"] == rate_band(rate)


def test_rate_bands():
    assert rate_band(25) == "refused"
    assert rate_band(44) == "reduced"
    assert rate_band(150) == "normal"
    assert rate_band(244) == "full"


# ---- level 3: robustness ---------------------------------------------------------------------


def test_dropped_transfers_do_not_break_it():
    _, m = run(Walker(seconds=60), drop=[(10, 10.3), (25, 25.05), (40, 40.2)])
    assert m["quality"]["enough"]
    assert m["load"]["left_pct"] == pytest.approx(50, abs=2)


def test_noise_and_an_unzeroed_corner():
    _, m = run(Walker(seconds=60, lateral_sd=0.01), noise_kg=0.3, offset_kg=(3, 0, 0, 0))
    assert m["quality"]["enough"]
    assert m["load"]["left_pct"] == pytest.approx(50, abs=3)


def test_very_slow_walking():
    _, m = run(Walker(seconds=90, cadence=60, belt_m_s=0.28, double_support=0.35))
    assert m["quality"]["enough"]
    assert m["load"]["left_pct"] == pytest.approx(50, abs=2)


def test_nobody_on_the_deck():
    t = [i / 244 for i in range(244 * 20)]
    cells = [[0.2, 0.1, 0.3, 0.0] for _ in t]
    res, m = analyse(t, cells, length_m=L, width_m=W, belt_m_s=0.8)
    assert not m["quality"]["enough"]
    assert "nobody" in m["quality"]["reason"]


def test_stepping_off_mid_test():
    w = Walker(seconds=60)
    t, cells = w.sample(244)
    cells = [c if not (30 < ti - 10 < 38) else [0.0, 0.0, 0.0, 0.0] for ti, c in zip(t, cells, strict=False)]
    _, m = analyse(t, cells, length_m=L, width_m=W, belt_m_s=w.belt_m_s)
    assert m["load"]["left_pct"] == pytest.approx(50, abs=2)


def test_fast_enough_for_the_console():
    import time
    w = Walker(seconds=120)
    t, cells = w.sample(1000)
    t0 = time.perf_counter()
    analyse(t, cells, length_m=L, width_m=W, belt_m_s=w.belt_m_s)
    assert time.perf_counter() - t0 < 3.0
