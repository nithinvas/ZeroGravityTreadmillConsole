"""The per-session line that turns a wanted offload into a pressure.

Pressure against offload is a straight line for any one person -- Hibbert's
2022 Cal Poly thesis on the Boost 2 found R^2 above 0.99 for every subject it
published, and the five subjects whose raw data it prints come out at 0.998 to
0.9997 over the range we care about. So rather than storing a reading every 5%,
we measure a handful of points, fit a line, and read anything off it.

Two things that buys beyond speed:

* **One bad reading gets diluted** instead of becoming the answer for its whole
  band. A lookup table has no opinion about a point taken while the patient was
  leaning on the handrail.
* **The fit can say it is wrong.** Points that do not lie on a line mean
  something is: a seal leaking, a zip half closed, a load cell dying. That
  check is the main reason to prefer a line, and it is why four points are
  worth the extra seconds over three -- with three there is barely a residual
  to look at.

What it must never do is answer for an offload higher than the top point
measured. Extrapolating fails quietly and in the worst direction: on the
thesis's own subjects, a line fitted to 0-40% claimed up to 7.6% more offload
than was really there, which is 7.6% of body weight landing on a leg that was
meant to be spared it.
"""

from __future__ import annotations

import datetime as dt
from dataclasses import asdict, dataclass, field
from typing import Any

#: Below this the points are not on a line and the calibration is not usable.
MIN_R_SQUARED = 0.97
#: A single point further than this from the fit, as a fraction of the whole
#: pressure span, means one reading is bad rather than the curve being bent.
MAX_RESIDUAL_FRACTION = 0.08
#: Pressure must rise with offload. A flat or falling fit is a broken rig.
MIN_SLOPE_PSI_PER_PERCENT = 1e-5


@dataclass(frozen=True, slots=True)
class OffloadPoint:
    """One measured rung: how much pressure held how much of them up."""

    offload_percent: float
    gauge_psi: float
    #: The triac power that settled here. Gives the hold loop a starting guess
    #: instead of making it hunt up from zero.
    power_percent: int
    #: What the deck actually read, for the record.
    deck_kg: float
    #: Seconds from the start of the run. Kept so the timings can be reviewed
    #: afterwards and the procedure tuned against a real rig.
    at_s: float = 0.0
    #: How many times the patient had to be asked to stand still for this one.
    retries: int = 0

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class MappingQuality:
    r_squared: float
    max_residual_psi: float
    #: The worst residual as a fraction of the pressure span.
    max_residual_fraction: float
    ok: bool
    #: Operator-readable, and empty when `ok`.
    problem: str = ""

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class OffloadMapping:
    """`gauge_psi = slope * offload_percent + intercept`, fitted per session."""

    slope: float
    intercept: float
    points: tuple[OffloadPoint, ...]
    quality: MappingQuality
    baseline_kg: float
    ambient_psi: float
    created_at: str = field(
        default_factory=lambda: dt.datetime.now(dt.UTC).isoformat(timespec="seconds")
    )

    @property
    def max_offload_percent(self) -> float:
        """The highest point actually measured. Nothing above this is answered."""
        return max((p.offload_percent for p in self.points), default=0.0)

    def pressure_for(self, offload_percent: float) -> float:
        """Gauge psi for a wanted offload. Raises above the measured range."""
        if offload_percent < 0:
            raise ValueError("offload cannot be negative")
        if offload_percent > self.max_offload_percent + 1e-9:
            raise ValueError(
                f"this session was only calibrated to {self.max_offload_percent:.0f}% "
                f"offload, and the line must not be asked beyond it"
            )
        return max(0.0, self.slope * offload_percent + self.intercept)

    def power_hint_for(self, offload_percent: float) -> int:
        """Roughly the power that held this offload, from the nearest point."""
        if not self.points:
            return 0
        nearest = min(self.points, key=lambda p: abs(p.offload_percent - offload_percent))
        return nearest.power_percent

    def offload_for(self, gauge_psi: float) -> float:
        """The inverse, for showing what a pressure is worth. Display only."""
        if abs(self.slope) < MIN_SLOPE_PSI_PER_PERCENT:
            return 0.0
        return (gauge_psi - self.intercept) / self.slope

    def as_dict(self) -> dict[str, Any]:
        return {
            "slope": self.slope,
            "intercept": self.intercept,
            "baseline_kg": self.baseline_kg,
            "ambient_psi": self.ambient_psi,
            "created_at": self.created_at,
            "max_offload_percent": self.max_offload_percent,
            "quality": self.quality.as_dict(),
            "points": [p.as_dict() for p in self.points],
        }


def fit_mapping(points: list[OffloadPoint], baseline_kg: float,
                ambient_psi: float) -> OffloadMapping:
    """Least squares through the measured points, with a verdict on the fit."""
    if len(points) < 3:
        raise ValueError("a line needs at least three points to be worth checking")

    xs = [p.offload_percent for p in points]
    ys = [p.gauge_psi for p in points]
    n = len(xs)
    mean_x = sum(xs) / n
    mean_y = sum(ys) / n
    sxx = sum((x - mean_x) ** 2 for x in xs)
    if sxx <= 0:
        raise ValueError("every point was taken at the same offload")
    slope = sum((x - mean_x) * (y - mean_y) for x, y in zip(xs, ys, strict=True)) / sxx
    intercept = mean_y - slope * mean_x

    residuals = [abs(y - (slope * x + intercept)) for x, y in zip(xs, ys, strict=True)]
    ss_res = sum(r * r for r in residuals)
    ss_tot = sum((y - mean_y) ** 2 for y in ys)
    r_squared = 1.0 - ss_res / ss_tot if ss_tot > 0 else 0.0
    span = max(ys) - min(ys)
    fraction = max(residuals) / span if span > 0 else 1.0

    problem = ""
    if slope < MIN_SLOPE_PSI_PER_PERCENT:
        problem = ("Pressure did not rise as the patient was unloaded. The chamber "
                   "may not be sealing, or the deck is not reading correctly.")
    elif r_squared < MIN_R_SQUARED:
        problem = (f"The readings do not lie on a line (R² {r_squared:.3f}). Check the "
                   f"zip is fully closed and the patient was not holding the rails.")
    elif fraction > MAX_RESIDUAL_FRACTION:
        problem = (f"One reading is well off the others (out by {fraction:.0%} of the "
                   f"pressure range). Something moved during the sweep.")

    return OffloadMapping(
        slope=slope,
        intercept=intercept,
        points=tuple(points),
        quality=MappingQuality(
            r_squared=round(r_squared, 5),
            max_residual_psi=round(max(residuals), 5),
            max_residual_fraction=round(fraction, 4),
            ok=not problem,
            problem=problem,
        ),
        baseline_kg=baseline_kg,
        ambient_psi=ambient_psi,
    )
