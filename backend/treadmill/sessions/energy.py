"""Energy cost of walking on this machine: an estimate, and labelled as one.

The ACSM metabolic equations (ACSM's Guidelines for Exercise Testing and
Prescription), with v the belt speed in metres a minute and g the incline as a
fraction::

    walking   VO2 = 3.5 + 0.1 v + 1.8 v g      ml O2 / kg / min
    running   VO2 = 3.5 + 0.2 v + 0.9 v g

and about 5 kcal for every litre of oxygen.

The machine takes weight off the patient, so the cost of *moving* is charged
on the weight still on the legs, M x (1 - offload), while the resting 3.5 is
charged on the whole body -- the chamber does not lower anyone's metabolism.
Published lower-body positive pressure work (Grabowski & Kram, 2008) found
metabolic cost falls *less* than in proportion to the support, so this reads
slightly low. That is why every screen shows it with "≈".

The treadmill reports its own calorie figure, but it assumes a body weight of
its own and no support, so it is not used.
"""

from __future__ import annotations

from dataclasses import dataclass

#: kcal per litre of oxygen consumed, the usual round figure.
KCAL_PER_L_O2 = 5.0
#: Resting oxygen uptake, ml/kg/min: one MET.
REST_VO2 = 3.5
#: Below this the belt is not taken to be moving.
MOVING_KPH = 0.2


def vo2_ml_kg_min(speed_kph: float, incline_percent: float, running: bool) -> float:
    """Gross oxygen uptake per kilogram for walking or running at this speed."""
    v = max(0.0, speed_kph) * 1000.0 / 60.0
    g = max(0.0, incline_percent) / 100.0          # downhill is not credited
    if running:
        return REST_VO2 + 0.2 * v + 0.9 * v * g
    return REST_VO2 + 0.1 * v + 1.8 * v * g


def kcal_per_min(speed_kph: float, incline_percent: float, mass_kg: float,
                 offload_fraction: float = 0.0, running: bool = False) -> float:
    """Energy a minute for a patient of `mass_kg` with this much weight taken off."""
    if mass_kg <= 0:
        return 0.0
    offload = min(max(offload_fraction, 0.0), 0.95)
    moving = vo2_ml_kg_min(speed_kph, incline_percent, running) - REST_VO2
    if speed_kph < MOVING_KPH:
        moving = 0.0
    vo2_ml_min = REST_VO2 * mass_kg + moving * mass_kg * (1.0 - offload)
    return vo2_ml_min / 1000.0 * KCAL_PER_L_O2


def pace_min_per_km(speed_kph: float | None) -> float | None:
    """Minutes per kilometre; None when the belt is too slow for it to mean anything."""
    if speed_kph is None or speed_kph < 0.5:
        return None
    return 60.0 / speed_kph


@dataclass
class EnergyMeter:
    """Adds up energy and walked distance second by second during a session.

    The belt running is not enough: distance and energy are counted only while
    somebody is on the deck. An empty belt turning covers no one's distance.
    The countdown still counts belt time, so a session left running with
    nobody on it still slows down and stops when its time is up.
    """

    kcal: float = 0.0
    distance_m: float = 0.0
    #: Seconds the belt was moving, which is what the countdown counts.
    moving_s: float = 0.0
    #: Seconds the belt was moving with somebody on it.
    walking_s: float = 0.0
    #: Running total of VO2 x seconds, for an average MET figure.
    _vo2_s: float = 0.0
    _seconds: float = 0.0

    def add(self, dt_s: float, speed_kph: float, incline_percent: float, mass_kg: float | None,
            offload_fraction: float, running: bool, on_deck: bool = True) -> None:
        if dt_s <= 0:
            return
        moving = speed_kph >= MOVING_KPH
        if moving:
            self.moving_s += dt_s
        if moving and on_deck:
            self.walking_s += dt_s
            self.distance_m += speed_kph / 3.6 * dt_s
            vo2 = vo2_ml_kg_min(speed_kph, incline_percent, running)
            self._vo2_s += vo2 * dt_s
            self._seconds += dt_s
            if mass_kg:
                self.kcal += kcal_per_min(speed_kph, incline_percent, mass_kg,
                                          offload_fraction, running) * dt_s / 60.0

    @property
    def average_mets(self) -> float | None:
        if self._seconds <= 0:
            return None
        return self._vo2_s / self._seconds / REST_VO2
