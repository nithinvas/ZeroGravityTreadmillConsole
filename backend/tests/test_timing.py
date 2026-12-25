"""Stance, swing and support times from the per-foot split."""

from __future__ import annotations

from tests.test_pace import LENGTH, WIDTH, corners
from treadmill.device.gait_model import GaitModel, GaitParams
from treadmill.gait.decompose import StreamingDecomposer
from treadmill.gait.timing import GaitTiming


def feed(timing: GaitTiming, phases: list[tuple[str, float]], repeat: int = 1, t0: float = 0.0) -> float:
    """Phases as (label, duration); sampled every 4 ms."""
    t = t0
    for _ in range(repeat):
        for label, dur in phases:
            end = t + dur
            while t < end - 1e-9:
                timing.on_sample(t, label)
                t += 0.004
    return t


# Walking: L alone 0.45, both 0.15, R alone 0.45, both 0.15. Stride 1.2 s.
WALK = [("left", 0.45), ("double", 0.15), ("right", 0.45), ("double", 0.15)]


def test_walking_stance_swing_and_double_support() -> None:
    tm = GaitTiming()
    feed(tm, WALK, repeat=12)
    live = tm.live()
    assert live["available"]
    for side in ("left", "right"):
        f = live[side]
        assert abs(f["stride_s"] - 1.2) < 0.02
        assert abs(f["stance_s"] - 0.75) < 0.02          # 0.15 + 0.45 + 0.15
        assert abs(f["swing_s"] - 0.45) < 0.02
        assert abs(f["single_support_s"] - 0.45) < 0.02
        assert abs(f["stance_pct"] - 62.5) < 1.5
    assert abs(live["double_support_pct"] - 25.0) < 1.5
    assert live["running"] is False


def test_a_limp_shows_as_a_shorter_stance_on_one_side() -> None:
    tm = GaitTiming()
    # Off the painful right leg quickly: right alone 0.30, left alone 0.55.
    feed(tm, [("left", 0.55), ("double", 0.15), ("right", 0.30), ("double", 0.15)], repeat=12)
    live = tm.live()
    assert live["right"]["stance_s"] < live["left"]["stance_s"]
    assert live["stance_shorter"] == "right" and live["stance_ratio"] > 1.2
    assert live["single_support_shorter"] == "right"


def test_running_has_no_double_support() -> None:
    tm = GaitTiming()
    feed(tm, [("left", 0.30), ("flight", 0.08), ("right", 0.30), ("flight", 0.08)], repeat=15)
    live = tm.live()
    assert live["available"] and live["running"] is True
    assert live["double_support_pct"] == 0.0
    assert abs(live["left"]["stance_s"] - 0.30) < 0.02 and abs(live["left"]["swing_s"] - 0.46) < 0.02


def test_an_unresolved_moment_drops_the_strides_around_it() -> None:
    tm = GaitTiming()
    t = feed(tm, WALK, repeat=3)
    before = len(tm.strides)
    t = feed(tm, [("left", 0.2), ("unavailable", 0.3), ("left", 0.1), ("double", 0.15), ("right", 0.45),
                  ("double", 0.15)], t0=t)
    # The broken left stance never becomes a stride.
    assert all(s.contact_t < 3.5 or s.side == "right" for s in tm.strides[before:])


def test_nothing_shown_until_both_feet_have_clear_steps() -> None:
    tm = GaitTiming()
    feed(tm, [("double", 5.0)])                          # shuffling: never one foot alone
    live = tm.live()
    assert live["available"] is False and live["reason"]
    assert tm.summary()["available"] is False


def test_a_new_speed_starts_the_live_figures_again() -> None:
    tm = GaitTiming()
    t = feed(tm, WALK, repeat=8)
    tm.restart()
    assert tm.live()["available"] is False
    feed(tm, WALK, repeat=6, t0=t)
    assert tm.live()["available"] is True


def test_the_simulated_walker_through_the_real_split() -> None:
    """End to end: the deck's four cells, the split, the timing. Left and right agree."""
    model = GaitModel(GaitParams(double_support=0.2, cadence_spm=100, belt_kph=3.0, preferred_kph=3.0))
    dec = StreamingDecomposer(deck_length_m=LENGTH, deck_width_m=WIDTH)
    tm = GaitTiming()
    t = 0.0
    while t < 30:
        kg, x, y = model.at(t)
        for f in dec.push(t, corners(kg, x, y)):
            tm.on_sample(f.t, f.phase.value)
        t += 1 / 250
    live = tm.live()
    assert live["available"]
    assert abs(live["left"]["stride_s"] - 1.2) < 0.03
    assert live["stance_ratio"] < 1.05
    # Stance reads a little short of the model's 0.72 s: the split only calls a
    # hand-over once the load has clearly started moving.
    assert 0.6 <= live["left"]["stance_s"] <= 0.75
    summary = tm.summary()
    assert summary["available"] and summary["validated"] is False
