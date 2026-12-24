"""The left/right share of the weight: the Balance panel and the balance games."""

from __future__ import annotations

import pytest

from treadmill.gait.share import BalanceTracker, ShareMeter

WIDTH = 0.46
RATE = 976.5625
US = 1_000_000


def point_load(kg: float, x: float, y: float = 0.0) -> tuple[float, float, float, float]:
    """TL, TR, BR, BL for a load at x (right +) on a deck WIDTH wide."""
    right = 0.5 + x / WIDTH
    front = 0.5 + y
    back = 1 - front
    return (kg * (1 - right) * front, kg * right * front, kg * right * back, kg * (1 - right) * back)


def walk(tracker: BalanceTracker | ShareMeter, seconds: float, *, left_kg: float = 60.0,
         right_kg: float = 60.0, lane_centre: float = 0.0, step_s: float = 0.6, start_s: float = 0.0) -> None:
    """Feet taking turns in two lanes 14 cm apart; each step loads one foot."""
    n = int(seconds * RATE)
    for i in range(n):
        t = start_s + i / RATE
        right = int(t / step_s) % 2 == 0
        x = lane_centre + (0.07 if right else -0.07)
        tracker.add(int(t * US), point_load(right_kg if right else left_kg, x))


def test_an_even_walker_reads_fifty_fifty() -> None:
    b = BalanceTracker(WIDTH)
    walk(b, 12.0)
    live = b.live()
    assert live["state"] == "walking"
    assert live["share_right"] == pytest.approx(0.5, abs=0.02)
    assert live["uneven"] is False
    summary = b.summary()
    assert summary is not None and summary["mean_share_right"] == pytest.approx(0.5, abs=0.02)


def test_favouring_the_left_leg_shows_as_more_on_the_right() -> None:
    b = BalanceTracker(WIDTH)
    walk(b, 12.0, left_kg=40.0, right_kg=60.0)
    live = b.live()
    assert live["share_right"] == pytest.approx(0.6, abs=0.03)
    assert live["uneven"] is True


def test_walking_on_the_right_of_the_belt_is_not_more_weight_on_the_right_leg() -> None:
    # Plain left half against right half of the deck would read about 72 % right here.
    b = BalanceTracker(WIDTH)
    walk(b, 12.0, lane_centre=0.10)
    assert b.live()["share_right"] == pytest.approx(0.5, abs=0.02)


def test_the_figure_follows_a_change_within_the_window() -> None:
    b = BalanceTracker(WIDTH)
    walk(b, 10.0)
    walk(b, 8.0, left_kg=40.0, right_kg=60.0, start_s=10.0)
    assert b.live()["share_right"] == pytest.approx(0.6, abs=0.03)


def test_nobody_on_the_deck_reads_nothing() -> None:
    b = BalanceTracker(WIDTH)
    for i in range(int(3 * RATE)):
        b.add(int(i * US / RATE), (0.3, -0.2, 0.1, 0.0))
    assert b.live()["share_right"] is None and b.summary() is None


def test_standing_with_the_feet_found_reads_the_shift_onto_each_foot() -> None:
    m = ShareMeter(WIDTH)
    m.feet_x = (-0.09, 0.09)
    m.balance_x = 0.0
    for i in range(int(3 * RATE)):
        m.add(int(i * US / RATE), point_load(60.0, 0.045))   # halfway to the right foot
    assert m.state == "standing"
    assert m.share() == pytest.approx(0.75, abs=0.02)
