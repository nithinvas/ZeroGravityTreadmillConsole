"""The PI controller's own promises, each tested on its own.

The whole-run simulations in test_bws_two_pumps.py show the controller works.
These pin down the properties that make it safe -- each is a reason the old
loop lifted someone off the deck, so each gets its own test.
"""

from __future__ import annotations

from treadmill.bws.pid import PI


def test_power_never_rises_faster_than_the_limit() -> None:
    pi = PI(rise_per_s=4.0)
    outs = [pi.update(target=70.0, measured=0.0, dt=0.1) for _ in range(10)]
    # 4 %/s for one second: no more than 4 percent, whatever the error says.
    assert outs[-1] <= 4
    for a, b in zip(outs, outs[1:]):
        assert b - a <= 1


def test_power_can_always_be_cut_at_once() -> None:
    # The leak is the only way down; hesitating to cut is the dangerous side.
    pi = PI()
    pi.reset(40.0)
    out = pi.update(target=30.0, measured=90.0, dt=0.1)
    assert out < 40 - 10


def test_no_windup_while_the_output_is_held_back() -> None:
    # Seat's lesson: power stored up while nothing was happening comes back
    # out as overshoot the moment the chamber starts to respond.
    pi = PI(rise_per_s=1.0)
    for _ in range(300):                       # thirty seconds pinned by the rise limit
        pi.update(target=50.0, measured=0.0, dt=0.1)
    assert pi.integral <= pi.output + 1e-6


def test_no_windup_against_the_floor() -> None:
    pi = PI()
    for _ in range(300):
        pi.update(target=0.0, measured=40.0, dt=0.1)
    assert pi.output == 0.0
    assert pi.integral == 0.0


def test_reset_carries_on_from_the_given_power() -> None:
    pi = PI()
    pi.reset(22.0)
    # At target, with no error, it should hold where it was put.
    out = pi.update(target=30.0, measured=30.0, dt=0.1)
    assert out == 22


def test_it_settles_with_no_error_left() -> None:
    # A plant that holds two points of offload per point of power, with a lag.
    pi = PI()
    offload = 0.0
    for _ in range(1200):
        power = pi.update(target=30.0, measured=offload, dt=0.1)
        offload += 0.1 * (2.0 * power - offload) / 1.7
    assert abs(offload - 30.0) < 1.5


def test_output_is_whole_percent() -> None:
    pi = PI()
    out = pi.update(target=33.3, measured=12.7, dt=0.1)
    assert isinstance(out, int)


def test_a_zero_or_negative_step_changes_nothing() -> None:
    pi = PI()
    pi.reset(15.0)
    assert pi.update(target=80.0, measured=0.0, dt=0.0) == 15
    assert pi.integral == 15.0
