"""The chamber model: one actuated direction, one passive one."""

from __future__ import annotations

import pytest

from treadmill.bws.chamber import ChamberModel, ChamberParams


def settle(chamber: ChamberModel, seconds: float, dt: float = 0.02) -> None:
    for _ in range(int(seconds / dt)):
        chamber.advance(dt)


def test_zero_power_conducts_nothing_and_full_power_never_conducts_everything() -> None:
    c = ChamberModel()
    assert c.conducted_fraction(0) == 0.0
    assert 0.9 < c.conducted_fraction(100) < 1.0  # the 2000 us floor costs the rest


def test_half_the_percent_is_nowhere_near_half_the_power() -> None:
    # The whole reason the mapping has to be measured rather than computed.
    c = ChamberModel()
    assert c.conducted_fraction(50) / c.conducted_fraction(100) < 0.6


def test_sixty_hertz_mains_has_a_dead_zone_at_the_bottom() -> None:
    # `DELAY_MAX_US = 9000` is a 50 Hz half-cycle. At 60 Hz the half-cycle is
    # 8333 us, so the firmware fires after it has ended and nothing happens.
    sixty = ChamberModel(params=ChamberParams(mains_hz=60))
    assert sixty.conducted_fraction(9) == 0.0
    assert sixty.conducted_fraction(30) > 0.0
    assert ChamberModel(params=ChamberParams(mains_hz=50)).conducted_fraction(9) > 0.0


def test_pressure_rises_under_power_and_falls_through_the_leak() -> None:
    c = ChamberModel()
    c.set_power(60)
    settle(c, 10)
    inflated = c.gauge_psi
    assert inflated > 0.1

    c.set_power(0)
    settle(c, 10)
    assert c.gauge_psi < inflated * 0.1  # the only way down there is


def test_the_chamber_unloads_the_patient() -> None:
    c = ChamberModel()
    assert c.offload_fraction() == 0.0
    c.set_power(70)
    settle(c, 15)
    assert 0.5 < c.offload_fraction() <= 1.0


def test_the_sensor_repeats_itself_about_five_times() -> None:
    # 250 ms standby read every 50 ms. Anything that differentiates this
    # stream naively is differentiating a staircase.
    c = ChamberModel(params=ChamberParams(noise_psi=0.0))
    c.set_power(60)
    readings = []
    for _ in range(40):          # 2 s at the board's 50 ms packet interval
        settle(c, 0.05, dt=0.05)
        readings.append(c.sensor_psi())
    assert len(readings) == 40
    assert 6 <= len(set(readings)) <= 10  # about one new value per 250 ms


def test_the_sensor_clips_and_says_nothing_about_it() -> None:
    c = ChamberModel(params=ChamberParams(
        full_flow_psi_per_s=5.0, leak_per_s=0.0, noise_psi=0.0))
    c.set_power(100)
    settle(c, 10)
    assert c.sensor_psi() == pytest.approx(c.params.sensor_max_psi)
    assert c.gauge_psi > 2.0  # the real pressure went far past what it reports


def test_a_stuck_sensor_stops_reporting_while_pressure_keeps_rising() -> None:
    c = ChamberModel(params=ChamberParams(noise_psi=0.0))
    c.set_power(60)
    settle(c, 2)
    frozen = c.sensor_psi()
    c.stick_sensor()
    settle(c, 5)
    assert c.sensor_psi() == frozen
    assert c.gauge_psi > 0  # the chamber is still filling behind the stuck reading


def test_a_worse_leak_holds_less_pressure_for_the_same_power() -> None:
    tight, loose = ChamberModel(), ChamberModel()
    loose.set_leak_fault(3.0)
    for c in (tight, loose):
        c.set_power(50)
        settle(c, 15)
    assert loose.gauge_psi < tight.gauge_psi * 0.6
