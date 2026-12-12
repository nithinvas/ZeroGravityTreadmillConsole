"""The COP butterfly test: a timed walk, taken apart into steps and analysed.

    resample.py   any board rate (40-1000 Hz) onto one 100 Hz grid, 10 Hz low-pass
    butterfly.py  hand-overs, stances, crossings, walk / jog classification
    metrics.py    the published butterfly measures, with their own uncertainty
    analyser.py   five plain questions answered, each with its numbers and source
    runner.py     the test as the session runs it: parts, progress, saving
"""

from __future__ import annotations

import statistics
from collections.abc import Sequence
from typing import Any

from treadmill.cop.butterfly import ButterflyResult, analyse_walk
from treadmill.cop.metrics import rate_band, summarise
from treadmill.cop.resample import Cells, lowpass_zero_phase, resample

#: Bumped whenever a change would alter a saved result. Saved tests keep their
#: 100 Hz forces, so they can be re-analysed with a newer version.
ANALYSIS_VERSION = "cop-1"

#: Plot sampling, Hz, and the most points sent to the screen.
PLOT_HZ = 25
MAX_PLOT_POINTS = 1800


def analyse(t_s: Sequence[float], cells: Sequence[Sequence[float] | None], *, length_m: float,
            width_m: float, belt_m_s: float | None, rate_hz: float | None = None,
            already_gridded: bool = False) -> tuple[ButterflyResult, dict[str, Any]]:
    """Raw samples (any rate) or grid samples in; the taken-apart walk and its numbers out."""
    grid_v: list[Cells | None]
    if already_gridded:
        grid_t = list(t_s)
        grid_v = [None if c is None else (c[0], c[1], c[2], c[3]) for c in cells]
        measured = rate_hz or 0.0
    else:
        pairs = [(ti, c) for ti, c in zip(t_s, cells, strict=True) if c is not None]
        grid_t, grid_v, measured = resample([p[0] for p in pairs], [p[1] for p in pairs])
        if rate_hz is None:
            rate_hz = measured
    grid_v = lowpass_zero_phase(grid_v)
    res = analyse_walk(grid_t, grid_v, length_m=length_m, width_m=width_m, belt_m_s=belt_m_s)
    metrics = summarise(res, rate_hz=rate_hz or measured)
    metrics["plot"] = plot(res)
    metrics["version"] = ANALYSIS_VERSION
    return res, metrics


def plot(res: ButterflyResult, last_s: float | None = None) -> dict[str, Any]:
    """The trace drawn relative to the patient: sideways from the middle of
    their own lanes, front/back from their own average. Where on the deck
    they walked is taken out, so every butterfly is drawn the same way."""
    if not res.t:
        return {"trace": [], "steps": []}
    ys = [v for v in res.y if v is not None]
    y0 = statistics.mean(ys) if ys else 0.0
    t_end = res.t[-1]
    t_from = t_end - last_s if last_s else res.t[0]
    every = max(1, round((1 / PLOT_HZ) / (res.t[1] - res.t[0]))) if len(res.t) > 1 else 1
    trace: list[list[float] | None] = []
    for i in range(0, len(res.t), every):
        if res.t[i] < t_from:
            continue
        x, y, lo, hi = res.x[i], res.y[i], res.lane_l[i], res.lane_r[i]
        if x is None or y is None or lo is None or hi is None:
            trace.append(None)                    # a gap: lift the pen
            continue
        trace.append([round(res.t[i] - res.t[0], 2), round((x - (lo + hi) / 2) * 100, 2),
                      round((y - y0) * 100, 2)])
    if len(trace) > MAX_PLOT_POINTS:
        trace = trace[-MAX_PLOT_POINTS:]
    steps = [[round(s.t - res.t[0], 2), s.kind, s.to_side, s.included] for s in res.steps
             if s.t >= t_from]
    crossings = [[round(c.x_rel_m * 100, 2), round((c.y_m - y0) * 100, 2)] for c in res.crossings]
    return {"trace": trace, "steps": steps, "crossings": crossings}


def gait_status(res: ButterflyResult, last: int = 10) -> str:
    """Walking / changing to jogging / jogging, from the last few hand-overs."""
    recent = [s for s in res.steps if s.kind != "unclear"][-last:]
    if len(recent) < 3:
        return "unknown"
    jog = sum(1 for s in recent if s.kind == "jog") / len(recent)
    if jog >= 0.7:
        return "jogging"
    if jog > 0.0:
        return "transition"
    return "walking"


__all__ = ["ANALYSIS_VERSION", "analyse", "gait_status", "plot", "rate_band"]
