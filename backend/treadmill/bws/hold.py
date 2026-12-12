"""Holding a pressure with a pump that can only push.

Three facts decide the shape of this, and each rules something out:

* **One-sided actuator.** The pump inflates; nothing deflates. Down is a
  passive leak at a rate nobody chose. So when pressure is above target there
  is nothing to do but command zero and wait -- and nothing to integrate,
  because there is no actuator in that direction to wind up.
* **The sensor updates about four times a second** behind a twenty-a-second
  packet rate, so the same value arrives roughly five times running. Nothing
  here differentiates anything; a difference across duplicated samples is noise
  multiplied by five.
* **One percent of triac power is a big step.** On the simulated chamber the
  finest step moves the chamber about 0.009 psi. A deadband narrower than that
  is a deadband the loop cannot stay inside, so it would hunt for ever.

Which leaves: start from the power the calibration recorded for this offload,
trim slowly on the error, and once inside the band **stop touching it**. The
chamber has a stable equilibrium at every power; left alone it will sit there.

The trimming was fixed steps -- two percent up, three down, every half second --
and on two pumps that oscillated: a 30% hold swung between 18% and 38% for as
long as it ran, which is a walking patient's weight bouncing by seven kilograms.
Fixed steps ignore that the chamber answers about a second late, and two pumps
make every step twice as big. Outside the band it is now a PI controller on
pressure (see pid.py), tuned against the fitted two-pump model; inside the band
it still leaves the pump alone.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from treadmill.bws.pid import PI

#: Never narrower than one power step is worth, or the loop cannot settle.
MIN_DEADBAND_PSI = 0.010
DEADBAND_FRACTION = 0.03
#: PI gains, in percent of power per psi of error and seconds. Tuned on the
#: fitted two-pump chamber (handover/two-pump-control/) for no overshoot across
#: a -30% to +40% spread of seal, with half again the measured dead time.
HOLD_KC = 45.0
HOLD_TI_S = 3.5
#: Start a hold at this fraction of the power the calibration recorded.
#:
#: The recorded power is right for the moment it was recorded; a seal that has
#: shifted since makes it wrong, and a hint 30% too high started at face value
#: overshot by 7.5 points before the loop pulled it back. Starting at 80% and
#: letting the PI climb kept every case within 3 points, for a second or two
#: more -- approaching from underneath, as everywhere else in this package.
HINT_FRACTION = 0.8
#: Power may rise no faster than this; it may always fall at once.
HOLD_RISE_PER_S = 4.0
#: A gap between updates longer than this is not integrated: whatever happened
#: in it was not seen, and a long gap would otherwise become a burst of power.
MAX_DT_S = 0.5
#: Sitting above target this long with the pump already off is worth saying.
OVER_PATIENCE_S = 6.0
#: How long the pressure has to stay inside the band before this says it is
#: holding. Pressure arrives at the target several seconds before the patient
#: is actually carrying less -- the chamber equalises, the harness takes up, and
#: the weight reading is a two-second average besides. Measured on the chamber:
#: calling it settled on the first in-band reading overstated the offload
#: reached by up to ten percentage points, which is the one number a therapist
#: must be able to believe.
SETTLE_DWELL_S = 3.0
#: Weight on this value, per reading, when averaging the pressure. A walking
#: patient modulates the chamber by about as much as the deadband is wide, so
#: whether the loop has *arrived* is a question about the average and not about
#: the last sample -- otherwise a perfectly held offload never reports itself
#: as held. Stepping still uses the live reading, because that has to be quick.
MEAN_WEIGHT = 0.12
#: Below this (gauge, from tare) the shorts are slack: air goes into taking
#: them up, not into lifting anyone, so the pressure error says nothing about
#: how much power is needed. The calibration's seat uses the same figure.
SLACK_PSI = 0.02
#: While slack, power creeps up from the start at this rate instead of the PI
#: chasing an error that cannot move -- and never past this multiple of it.
SLACK_RAMP_PER_S = 1.5
SLACK_MAX_FACTOR = 1.6


@dataclass
class PressureHold:
    """Drives one pressure. `update` returns a new power, or None for leave it."""

    target_psi: float
    power: int = 0
    ceiling: int = 100
    settled: bool = False
    over_since_s: float | None = None
    stuck_high: bool = False
    #: When the average pressure first came inside the band and stayed there.
    inside_since_s: float | None = None
    #: A slow average of the readings, for deciding whether this is holding.
    mean_psi: float | None = None

    _pi: PI = field(default_factory=PI)
    _last_s: float | None = None
    #: Whether the shorts have taken up their slack since this hold began.
    taut: bool = False
    _start_power: int = 0
    _slack_since_s: float | None = None

    def __post_init__(self) -> None:
        self._start_power = self.power
        self._pi = PI(kc=HOLD_KC, ti_s=HOLD_TI_S, rise_per_s=HOLD_RISE_PER_S,
                      out_max=float(self.ceiling))
        self._pi.reset(float(self.power))

    def deadband(self) -> float:
        return max(MIN_DEADBAND_PSI, DEADBAND_FRACTION * self.target_psi)

    def retarget(self, target_psi: float) -> None:
        """Aim somewhere else without throwing away the power we are at."""
        self.target_psi = target_psi
        self.settled = False
        self.inside_since_s = None
        self.mean_psi = None
        self.over_since_s = None
        self.stuck_high = False

    def update(self, gauge_psi: float, now_s: float) -> int | None:
        """Call once per *fresh* reading. None means leave the power alone."""
        self.mean_psi = (gauge_psi if self.mean_psi is None
                         else self.mean_psi + MEAN_WEIGHT * (gauge_psi - self.mean_psi))
        error = self.target_psi - gauge_psi
        band = self.deadband()

        # Arrival is judged on the average; the step below is judged on the
        # live reading. The two differ by about one gait cycle.
        if abs(self.target_psi - self.mean_psi) <= band:
            if self.inside_since_s is None:
                self.inside_since_s = now_s
            self.settled = (now_s - self.inside_since_s) >= SETTLE_DWELL_S
        else:
            self.settled = False
            self.inside_since_s = None

        dt = 0.0 if self._last_s is None else min(MAX_DT_S, max(0.0, now_s - self._last_s))
        self._last_s = now_s

        if not self.taut:
            slack = self._take_up_slack(gauge_psi, now_s)
            if slack is not None or not self.taut:
                return slack

        if abs(error) <= band:
            # The plant holds itself here. Fiddling with a one-sided actuator
            # against an unmeasured leak is how this becomes a slow oscillation.
            self.over_since_s = None
            self.stuck_high = False
            return None

        if error < 0 and self.power == 0:
            # Nothing left to give back; the leak is the only way down.
            if self.over_since_s is None:
                self.over_since_s = now_s
            self.stuck_high = (now_s - self.over_since_s) >= OVER_PATIENCE_S
            return None
        self.over_since_s = None
        if error > 0:
            self.stuck_high = False

        self._pi.out_max = float(self.ceiling)
        new = min(self.ceiling, self._pi.update(self.target_psi, gauge_psi, dt))
        if new == self.power:
            return None
        self.power = new
        return new

    def _take_up_slack(self, gauge_psi: float, now_s: float) -> int | None:
        """Fill the shorts gently; hand over to the PI once there is pressure.

        On 14 November a hold started on an empty chamber: nothing pressurised
        for five seconds while the shorts filled, the PI read that as the
        whole error, climbed from 18% to 35%, and the subject went to 59%
        offload. Here the power only creeps while slack, and the moment the
        chamber answers it drops back to the calibrated start and the PI takes
        over from underneath -- what the calibration's own seat does.
        """
        if gauge_psi >= SLACK_PSI:
            self.taut = True
            self._pi.reset(float(self._start_power))
            if self.power == self._start_power:
                return None
            self.power = min(self.ceiling, self._start_power)
            return self.power
        if self._slack_since_s is None:
            self._slack_since_s = now_s
        cap = max(self._start_power, int(SLACK_MAX_FACTOR * self._start_power))
        want = min(self.ceiling, cap, int(self._start_power
                                          + SLACK_RAMP_PER_S * (now_s - self._slack_since_s)))
        if want == self.power:
            return None
        self.power = want
        return want
