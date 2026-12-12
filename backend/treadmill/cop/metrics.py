"""Numbers from a taken-apart butterfly (butterfly.py).

Every measure here is one a published butterfly or gait study reports, with
one deliberate omission: the front/back *position* of the crossing point. It
depends on where along the belt the patient chooses to walk, so it says
nothing about them. The front/back *spread* of the crossings is kept: it is
taken around their own average and so does not care where that is.

Sideways quantities are relative to the patient's own lanes, never to the
deck's centre line.

Units in the output are centimetres, seconds and per cent, rounded for the
screen; the analyser (analyser.py) reads these and nothing else.
"""

from __future__ import annotations

import math
import random
import statistics
from collections.abc import Callable, Sequence
from typing import Any

from treadmill.cop.butterfly import ButterflyResult, Crossing, Stance

#: Valid strides wanted, and the fewest that are reported at all.
TARGET_STRIDES = 50
MIN_STRIDES = 20
#: Measured input rate bands, Hz.
RATE_FULL_HZ = 200.0
RATE_REDUCED_HZ = 80.0
RATE_REFUSED_HZ = 30.0
#: A third of the test must hold at least this many crossings to compare thirds.
MIN_PER_THIRD = 6
BOOTSTRAP = 200
#: 95% of a 2-D normal lies inside this many squared standard deviations.
CHI2_95_2DOF = 5.991
KDE_GRID = 41


def rate_band(rate_hz: float) -> str:
    if rate_hz < RATE_REFUSED_HZ:
        return "refused"
    if rate_hz < RATE_REDUCED_HZ:
        return "reduced"
    if rate_hz < RATE_FULL_HZ:
        return "normal"
    return "full"


def summarise(res: ButterflyResult, *, rate_hz: float, seed: int = 0) -> dict[str, Any]:
    rng = random.Random(seed)
    steps = [s for s in res.steps if s.included]
    kinds = {k: sum(1 for s in steps if s.kind == k) for k in ("walk", "jog", "unclear")}
    stances = [s for s in res.stances if s.included and s.kind == "walk"]
    left = [s for s in stances if s.side == "L"]
    right = [s for s in stances if s.side == "R"]
    xs = [c for c in res.crossings]

    out: dict[str, Any] = {
        "quality": {
            "rate_hz": round(rate_hz, 1),
            "rate_band": rate_band(rate_hz),
            "strides": len(xs),
            "target_strides": TARGET_STRIDES,
            "enough": len(xs) >= MIN_STRIDES,
            "steps": kinds,
            "jog_share": round(kinds["jog"] / len(steps), 3) if steps else 0.0,
            "fallback_crossings": sum(1 for c in xs if c.fallback),
            "missed_hand_overs": missed_hand_overs(res),
            "belt_known": res.belt_m_s is not None,
            "body_weight_kg": round(res.body_weight_kg, 1),
            "reason": res.reason,
        },
    }

    # ---- load: equal weight on both legs? ---------------------------------------
    tot = res.left_impulse + res.right_impulse
    load: dict[str, Any] = {}
    if tot > 0:
        lp = 100 * res.left_impulse / tot
        load = {
            "left_pct": round(lp, 1),
            "right_pct": round(100 - lp, 1),
            # Percent of the larger, the advisor's definition.
            "asymmetry_pct": round(100 * abs(res.left_impulse - res.right_impulse)
                                   / max(res.left_impulse, res.right_impulse), 1),
            "more_on": "left" if lp > 50 else "right" if lp < 50 else None,
            "peak_left_kg": _r(_med([s.peak_kg for s in left])),
            "peak_right_kg": _r(_med([s.peak_kg for s in right])),
        }
        load["left_pct_ci"] = _boot_ci(rng, stances, _left_share_of_stances)
    out["load"] = load

    # ---- legs: is one moving differently? ------------------------------------------
    ll, lr = _med([s.line_m for s in left]), _med([s.line_m for s in right])
    legs: dict[str, Any] = {
        "line_left_cm": _cm(ll),
        "line_right_cm": _cm(lr),
        "line_is_foot_frame": res.belt_m_s is not None,
        "single_support_left_s": _r(_med([s.duration_s for s in left]), 3),
        "single_support_right_s": _r(_med([s.duration_s for s in right]), 3),
    }
    if ll and lr:
        # COP symmetry index, (L - R) / (L + R): fallers study 2025.
        legs["line_symmetry_index"] = round((ll - lr) / (ll + lr), 3)
        legs["line_shorter"] = "left" if ll < lr else "right" if lr < ll else None
        legs["line_symmetry_ci"] = _boot_ci(rng, stances, _line_si)
    st_l, st_r = _step_times(res)
    if st_l and st_r:
        a, b = statistics.median(st_l), statistics.median(st_r)
        legs["step_time_left_s"] = round(a, 3)
        legs["step_time_right_s"] = round(b, 3)
        legs["step_time_ratio"] = round(max(a, b) / min(a, b), 3)
        legs["step_time_slower"] = "left" if a > b else "right" if b > a else None
    ss_l, ss_r = legs["single_support_left_s"], legs["single_support_right_s"]
    if ss_l and ss_r:
        legs["single_support_ratio"] = round(max(ss_l, ss_r) / min(ss_l, ss_r), 3)
        legs["single_support_shorter"] = "left" if ss_l < ss_r else "right" if ss_r < ss_l else None
    hand = [t.duration_s for t in res.transits if t.included]
    legs["hand_over_s"] = _r(_med(hand), 3)
    out["legs"] = legs

    # ---- crossings: symmetry, consistency, balance ------------------------------------
    cross: dict[str, Any] = {"n": len(xs)}
    if len(xs) >= 2:
        rel = [c.x_rel_m for c in xs]
        ys = [c.y_m for c in xs]
        span = statistics.median(c.span_m for c in xs)
        lat_sym = statistics.mean(rel)
        cross |= {
            # Lateral symmetry: sideways shift of the crossing from the middle of
            # the two lanes (Kalron & Frid 2015). + is toward the right foot.
            "lateral_symmetry_cm": _cm(lat_sym),
            "lateral_symmetry_pct_of_width": round(100 * lat_sym / span, 1) if span else None,
            "toward": "right" if lat_sym > 0 else "left" if lat_sym < 0 else None,
            "lateral_sd_cm": _cm(statistics.pstdev(rel)),
            "ap_sd_cm": _cm(statistics.pstdev(ys)),
            "ellipse95_cm2": _ellipse_area_cm2(rel, ys),
            "outside_lanes": sum(1 for c in xs if abs(c.x_rel_m) > c.span_m / 2),
            "step_width_cm": _cm(span),
        }
        cross["lateral_sd_ci"] = _boot_ci(
            rng, xs, lambda cs: statistics.pstdev([c.x_rel_m for c in cs]) * 100)
        cross["ap_sd_ci"] = _boot_ci(rng, xs, lambda cs: statistics.pstdev([c.y_m for c in cs]) * 100)
        kde = kde_grid(rel, ys)
        if kde:
            cross["kde"] = kde
        sw = _step_widths(res)
        if len(sw) >= 4:
            cross["step_width_sd_cm"] = _cm(statistics.pstdev(sw))
    out["crossings"] = cross

    # ---- drift: becoming more irregular during the test? ------------------------------
    out["drift"] = _drift(res, xs)
    return out


# ---- pieces ------------------------------------------------------------------------


def _intervals(res: ButterflyResult) -> list[tuple[float, str]]:
    """Time from one walking hand-over to the next, with the foot it landed on.

    An interval far longer than usual means hand-overs the trace could not
    resolve (a foot landing almost on the middle line); it is left out rather
    than read as one very slow step.
    """
    raw = [(b.t - a.t, b.to_side) for a, b in zip(res.steps, res.steps[1:], strict=False)
           if a.included and b.included and a.kind == b.kind == "walk" and b.to_side != a.to_side]
    if len(raw) < 3:
        return []
    med = statistics.median(d for d, _ in raw)
    return [(d, s) for d, s in raw if 0.5 * med <= d <= 1.5 * med]


def missed_hand_overs(res: ButterflyResult) -> int:
    raw = [b.t - a.t for a, b in zip(res.steps, res.steps[1:], strict=False)
           if a.included and b.included and a.kind == b.kind == "walk"]
    if len(raw) < 3:
        return 0
    med = statistics.median(raw)
    return sum(max(0, round(d / med) - 1) for d in raw if d > 1.5 * med)


def _step_times(res: ButterflyResult) -> tuple[list[float], list[float]]:
    left: list[float] = []
    right: list[float] = []
    for d, side in _intervals(res):
        (left if side == "L" else right).append(d)
    return left, right


def _step_widths(res: ButterflyResult) -> list[float]:
    st = [s for s in res.stances if s.included and s.kind == "walk"]
    return [abs(b.x_m - a.x_m) for a, b in zip(st, st[1:], strict=False) if a.side != b.side]


def _drift(res: ButterflyResult, xs: list[Crossing]) -> dict[str, Any]:
    n = len(xs)
    if n < 3 * MIN_PER_THIRD:
        return {"available": False, "reason": f"needs at least {3 * MIN_PER_THIRD} strides"}
    k = n // 3
    first, last = xs[:k], xs[-k:]
    a = statistics.pstdev([c.x_rel_m for c in first]) * 100
    b = statistics.pstdev([c.x_rel_m for c in last]) * 100
    c_ = statistics.pstdev([c.y_m for c in first]) * 100
    d = statistics.pstdev([c.y_m for c in last]) * 100
    out: dict[str, Any] = {
        "available": True,
        "lateral_sd_first_cm": round(a, 2), "lateral_sd_last_cm": round(b, 2),
        "ap_sd_first_cm": round(c_, 2), "ap_sd_last_cm": round(d, 2),
    }
    times = [d for d, _ in _intervals(res)]
    if len(times) >= 3 * MIN_PER_THIRD:
        m = len(times) // 3
        out["step_time_cv_first_pct"] = round(_cv(times[:m]), 1)
        out["step_time_cv_last_pct"] = round(_cv(times[-m:]), 1)
    return out


def _left_share_of_stances(stances: Sequence[Stance]) -> float | None:
    # Mean per stance on each side, so a resample that happens to draw more
    # left stances than right does not move the share.
    left = [s.impulse for s in stances if s.side == "L"]
    right = [s.impulse for s in stances if s.side == "R"]
    if not left or not right:
        return None
    a, b = sum(left) / len(left), sum(right) / len(right)
    return 100 * a / (a + b) if a + b > 0 else None


def _line_si(stances: Sequence[Stance]) -> float | None:
    left = _med([s.line_m for s in stances if s.side == "L"])
    right = _med([s.line_m for s in stances if s.side == "R"])
    return (left - right) / (left + right) if left and right else None


def _boot_ci(rng: random.Random, items: Sequence[Any],
             fn: Callable[[list[Any]], float | None]) -> list[float] | None:
    """90% interval by resampling strides: the measure's own uncertainty."""
    items = list(items)
    if len(items) < 8:
        return None
    vals = []
    for _ in range(BOOTSTRAP):
        sample = [items[rng.randrange(len(items))] for _ in items]
        v = fn(sample)
        if v is not None:
            vals.append(v)
    if len(vals) < BOOTSTRAP // 2:
        return None
    vals.sort()
    return [round(vals[int(0.05 * len(vals))], 3), round(vals[int(0.95 * len(vals)) - 1], 3)]


def _ellipse_area_cm2(xs: list[float], ys: list[float]) -> float | None:
    if len(xs) < 3:
        return None
    mx, my = statistics.mean(xs), statistics.mean(ys)
    sxx = sum((a - mx) ** 2 for a in xs) / len(xs)
    syy = sum((b - my) ** 2 for b in ys) / len(ys)
    sxy = sum((a - mx) * (b - my) for a, b in zip(xs, ys, strict=False)) / len(xs)
    det = max(0.0, sxx * syy - sxy * sxy)
    return round(math.pi * CHI2_95_2DOF * math.sqrt(det) * 1e4, 2)


def kde_grid(xs: list[float], ys: list[float]) -> dict[str, Any] | None:
    """2-D Gaussian kernel density of crossing points around their own mean.

    The published method (post-stroke 2020; fallers 2025) reads the shape of
    this surface; here it also gives the area holding the densest 50% and 95%
    of crossings -- one number for how spread out the hand-overs are.
    Bandwidth: Scott's rule per axis, with a 3 mm floor so a nearly perfect
    walker does not collapse to a spike.
    """
    n = len(xs)
    if n < 5:
        return None
    mx, my = statistics.mean(xs), statistics.mean(ys)
    rx = [a - mx for a in xs]
    ry = [b - my for b in ys]
    sx, sy = statistics.pstdev(rx), statistics.pstdev(ry)
    f = n ** (-1 / 6)
    hx, hy = max(0.003, sx * f), max(0.003, sy * f)
    half = max(0.03, 4 * max(sx, sy, hx, hy))
    step = 2 * half / (KDE_GRID - 1)
    grid = []
    for j in range(KDE_GRID):
        gy = -half + j * step
        row = []
        for i in range(KDE_GRID):
            gx = -half + i * step
            v = 0.0
            for a, b in zip(rx, ry, strict=False):
                v += math.exp(-0.5 * (((gx - a) / hx) ** 2 + ((gy - b) / hy) ** 2))
            row.append(v / (n * 2 * math.pi * hx * hy))
        grid.append(row)
    cell = step * step
    flat = sorted((v for row in grid for v in row), reverse=True)
    mass = sum(flat) * cell
    areas = {}
    for p in (0.5, 0.95):
        acc, cells = 0.0, 0
        for v in flat:
            acc += v * cell
            cells += 1
            if acc >= p * mass:
                break
        areas[p] = cells * cell * 1e4
    peak = flat[0] if flat else 1.0
    return {
        "area50_cm2": round(areas[0.5], 2),
        "area95_cm2": round(areas[0.95], 2),
        "half_cm": round(half * 100, 2),
        "grid": [[round(v / peak, 3) for v in row] for row in grid],   # 0..1, row = front/back
        "points_cm": [[round(a * 100, 2), round(b * 100, 2)] for a, b in zip(rx, ry, strict=False)],
    }


def _cv(xs: list[float]) -> float:
    m = statistics.mean(xs)
    return 100 * statistics.pstdev(xs) / m if m else 0.0


def _med(xs: list[float]) -> float | None:
    return statistics.median(xs) if xs else None


def _cm(v: float | None) -> float | None:
    return None if v is None else round(v * 100, 2)


def _r(v: float | None, nd: int = 1) -> float | None:
    return None if v is None else round(v, nd)
