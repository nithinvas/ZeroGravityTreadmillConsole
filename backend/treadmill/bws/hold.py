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
"""

from __future__ import annotations

from dataclasses import dataclass

#: Never narrower than one power step is worth, or the loop cannot settle.
MIN_DEADBAND_PSI = 0.010
DEADBAND_FRACTION = 0.03
#: Power steps. Up is actuated and fast, so it is approached carefully; down
#: waits on a leak nobody has measured, so it is taken readily.
MAX_STEP_UP = 2
MAX_STEP_DOWN = 3
#: No faster than two true sensor periods.
STEP_INTERVAL_S = 0.5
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

    _next_step_s: float = 0.0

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

        if abs(error) <= band:
            # The plant holds itself here. Fiddling with a one-sided actuator
            # against an unmeasured leak is how this becomes a slow oscillation.
            self.over_since_s = None
            self.stuck_high = False
            return None

        if error < 0:                      # too much pressure
            if self.power == 0:
                # Nothing left to give back; the leak is the only way down.
                if self.over_since_s is None:
                    self.over_since_s = now_s
                self.stuck_high = (now_s - self.over_since_s) >= OVER_PATIENCE_S
                return None
            self.over_since_s = None
            if now_s < self._next_step_s:
                return None
            self._next_step_s = now_s + STEP_INTERVAL_S
            self.power = max(0, self.power - MAX_STEP_DOWN)
            return self.power

        self.over_since_s = None
        self.stuck_high = False
        if self.power >= self.ceiling:
            return None
        if now_s < self._next_step_s:
            return None
        self._next_step_s = now_s + STEP_INTERVAL_S
        self.power = min(self.ceiling, self.power + MAX_STEP_UP)
        return self.power
