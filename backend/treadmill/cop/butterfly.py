"""The butterfly, taken apart into steps.

Input: the four corner forces on the 100 Hz analysis grid (resample.py) and
the deck's load-cell spacing. Output: every hand-over between the feet, every
single-support stance, and where each stride's two hand-overs cross.

How a treadmill butterfly forms, and how each part is found here:

* **Single support** (one wing's edge): one foot carries everything, so the
  deck's centre of pressure *is* that foot's. It sits in that foot's lane and
  slides back as the belt carries the foot.
* **Hand-over** (the diagonal): both feet are down and the pressure point
  travels across from the trailing foot to the leading one. It starts when the
  leading foot lands (initial contact, IC) and ends when the trailing foot
  lifts (toe-off, TO).
* **Crossing**: the diagonal from left to right and the one back from right to
  left cross each other once a stride. That point is the butterfly's
  intersection (Kalron & Frid 2015; the KDE papers use the same definition:
  the line IC->opposite TO, one each way).

Finding the hand-overs is done per stride, against where each foot actually
landed that time, not against fixed thresholds: a patient whose foot lands two
centimetres wide on one step must not lose that step. Each crossing of the
line between the lanes is one hand-over; its start is the last moment the
pressure point was still within 20% of the span from the foot it is leaving,
its end the first moment it is within 20% of the foot it is going to.

Running is recognised by what the deck sees, never by the belt speed: a
stretch where the total load falls below FLIGHT_FRACTION of body weight is a
moment with no foot down. A hand-over made through the air is a jog step; it
has no diagonal and so no crossing. Offload lowers the speed at which people
start to jog (Kram et al. 1997), which is why the speed cannot be used.

Everything sideways is measured from the patient's own lanes, recomputed
every half second over the surrounding six, so where on the deck they walk --
and drifting across it during the test -- changes nothing.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass, field

from treadmill.cop.resample import GRID_S, Cells

#: Below this fraction of body weight, no foot is on the deck.
FLIGHT_FRACTION = 0.10
#: A no-foot stretch must last this long to count as a flight phase, s.
MIN_FLIGHT_S = 0.03
#: Nobody is on the deck below this load, kg.
MIN_LOAD_KG = 10.0
#: The feet must be at least this far apart sideways to be told apart, m.
MIN_SPAN_M = 0.035
#: Side hysteresis, as a fraction of the lane span: the trace has moved to a
#: foot once it is this close to that foot's lane. Generous, so a foot that
#: lands well in toward the middle still counts as a step.
SIDE_ENTER = 0.40
#: Plateau tolerance: a hand-over has begun once the pressure point is more than
#: this fraction of the span away from the foot it is leaving.
PLATEAU = 0.20
#: A foot's single-support line is measured where the pressure point is within
#: this fraction of the lane span of that foot: where it is really alone.
CORE = 0.08
#: Lanes are measured over this much either side of each moment, s.
LANE_HALF_WINDOW_S = 3.0
LANE_STEP_S = 0.5
#: Steps at each end left out, as the published protocols do (settling in,
#: slowing down).
TRIM_STEPS = 3


@dataclass
class Transit:
    """One hand-over from one foot to the other: the diagonal."""
    i_start: int
    i_end: int
    i_cross: int
    to_side: str                  # "L" or "R": the foot taking the load
    start: tuple[float, float]    # COP at IC of the leading foot, m
    end: tuple[float, float]      # COP at TO of the trailing foot, m
    trail_x: float                # where the trailing foot was, m
    lead_x: float                 # where the leading foot landed, m
    t_start: float
    t_end: float
    included: bool = True

    @property
    def duration_s(self) -> float:
        return self.t_end - self.t_start


@dataclass
class Stance:
    """One foot alone on the deck."""
    side: str
    i_start: int
    i_end: int
    t_start: float
    t_end: float
    line_m: float                 # single-support line: COP path under the foot, m
    deck_line_m: float            # the same path as the deck saw it (belt motion included)
    x_m: float                    # median sideways position: where the foot was
    peak_kg: float
    included: bool = True
    kind: str = "walk"            # "walk" if both hand-overs around it were walking
    impulse: float = 0.0          # kg·s carried while alone

    @property
    def duration_s(self) -> float:
        return self.t_end - self.t_start


@dataclass
class Step:
    """A hand-over, classified."""
    t: float
    to_side: str
    kind: str                     # "walk" | "jog" | "unclear"
    included: bool = True


@dataclass
class Crossing:
    t: float
    x_m: float                    # absolute, m (deck coordinates)
    y_m: float
    x_rel_m: float                # from the patient's lane midpoint, m
    span_m: float                 # the two lanes' separation then
    fallback: bool = False        # True if taken from the mid-line, not two lines


@dataclass
class ButterflyResult:
    t: list[float]
    x: list[float | None]
    y: list[float | None]
    total: list[float]
    body_weight_kg: float
    lane_l: list[float | None]
    lane_r: list[float | None]
    transits: list[Transit] = field(default_factory=list)
    stances: list[Stance] = field(default_factory=list)
    steps: list[Step] = field(default_factory=list)
    crossings: list[Crossing] = field(default_factory=list)
    belt_m_s: float | None = None
    left_impulse: float = 0.0
    right_impulse: float = 0.0
    reason: str = ""


def analyse_walk(t: Sequence[float], cells: Sequence[Cells | None], *,
                 length_m: float, width_m: float, belt_m_s: float | None = None) -> ButterflyResult:
    """Take the butterfly apart. `cells` are TL, TR, BR, BL in kg; None is a gap.

    `belt_m_s` turns each single-support line into the foot's own frame: the
    deck sees the pressure point carried back by the belt *and* rolling heel to
    toe, and only the roll belongs to the foot. A foot that rolls less shows a
    *longer* line on the deck, so without the belt speed the per-foot lines are
    reported as the deck saw them and flagged as such.
    """
    n = len(t)
    total = [0.0 if c is None else c[0] + c[1] + c[2] + c[3] for c in cells]
    on = [v for v in total if v >= MIN_LOAD_KG]
    bw = _median(on) if on else 0.0
    res = ButterflyResult(list(t), [None] * n, [None] * n, total, bw, [None] * n, [None] * n)
    res.belt_m_s = belt_m_s
    if bw < MIN_LOAD_KG or n < 50:
        res.reason = "nobody walking on the deck"
        return res
    floor = max(MIN_LOAD_KG / 2, FLIGHT_FRACTION * bw)

    x: list[float | None] = [None] * n
    y: list[float | None] = [None] * n
    for i, c in enumerate(cells):
        if c is None or total[i] < floor:
            continue
        tl, tr, br, bl = c
        f = total[i]
        x[i] = (width_m / 2) * ((tr + br) - (tl + bl)) / f
        y[i] = (length_m / 2) * ((tl + tr) - (bl + br)) / f
    res.x, res.y = x, y
    res.lane_l, res.lane_r = _lanes(t, x)

    events = _events(t, x, cells, total, floor, res.lane_l, res.lane_r)
    _build(res, events)
    _trim(res)
    _crossings(res)
    _impulse(res)
    return res


# ---- lanes ----------------------------------------------------------------------


def _lanes(t: Sequence[float], x: Sequence[float | None]) -> tuple[list[float | None], list[float | None]]:
    """Each foot's lane, around every moment: the 10th and 90th percentile of
    the sideways position over the surrounding six seconds."""
    n = len(t)
    lo_out: list[float | None] = [None] * n
    hi_out: list[float | None] = [None] * n
    if n == 0:
        return lo_out, hi_out
    t0, t1 = t[0], t[-1]
    anchors: list[tuple[float, float | None, float | None]] = []
    a = t0
    j0 = 0
    while a <= t1 + 1e-9:
        while j0 < n and t[j0] < a - LANE_HALF_WINDOW_S:
            j0 += 1
        xs: list[float] = []
        j = j0
        while j < n and t[j] <= a + LANE_HALF_WINDOW_S:
            xj = x[j]
            if xj is not None:
                xs.append(xj)
            j += 1
        if len(xs) >= 50:
            xs.sort()
            lo, hi = _pct(xs, 0.10), _pct(xs, 0.90)
            anchors.append((a, lo, hi) if hi - lo >= MIN_SPAN_M else (a, None, None))
        else:
            anchors.append((a, None, None))
        a += LANE_STEP_S
    for i in range(n):
        k = min(len(anchors) - 1, max(0, round((t[i] - t0) / LANE_STEP_S)))
        lo_out[i], hi_out[i] = anchors[k][1], anchors[k][2]
    return lo_out, hi_out


# ---- events: hand-overs and flights ------------------------------------------------


@dataclass
class _Event:
    kind: str            # "cross" | "flight" | "gap"
    i: int               # crossing index, or start of flight/gap
    j: int               # end of flight/gap (exclusive); == i for a crossing
    side_before: str | None
    side_after: str | None


def _events(t: Sequence[float], x: Sequence[float | None], cells: Sequence[Cells | None],
            total: Sequence[float], floor: float, lane_l: Sequence[float | None],
            lane_r: Sequence[float | None]) -> list[_Event]:
    n = len(t)
    events: list[_Event] = []
    side: str | None = None
    last_mid_cross: int | None = None
    i = 0
    while i < n:
        if cells[i] is None or x[i] is None:
            # A run with no position: a gap in the data, or a flight phase.
            j = i
            while j < n and (cells[j] is None or x[j] is None):
                j += 1
            is_gap = any(cells[k] is None for k in range(i, j))
            if is_gap or (j - i) * GRID_S > 1.0:
                events.append(_Event("gap", i, j, side, None))
                side = None
            elif (j - i) * GRID_S >= MIN_FLIGHT_S:
                events.append(_Event("flight", i, j, side, None))   # side_after filled below
            i = j
            last_mid_cross = None
            continue
        lo, hi = lane_l[i], lane_r[i]
        if lo is None or hi is None:
            i += 1
            continue
        xi, xp = x[i], x[i - 1] if i > 0 else None
        if xi is None:
            i += 1
            continue
        span = hi - lo
        u = (xi - lo) / span
        if xp is not None and lane_l[i - 1] is not None:
            u_prev = (xp - lo) / span
            if (u_prev - 0.5) * (u - 0.5) <= 0 and u_prev != u:
                last_mid_cross = i if abs(u - 0.5) <= abs(u_prev - 0.5) else i - 1
        new_side = side
        if u < SIDE_ENTER:
            new_side = "L"
        elif u > 1 - SIDE_ENTER:
            new_side = "R"
        if new_side != side:
            if side is not None:
                prev = events[-1] if events else None
                if prev is not None and prev.kind == "flight" and prev.side_after is None and prev.j >= i - 1:
                    prev.side_after = new_side          # the side change happened in the air
                else:
                    c = last_mid_cross if last_mid_cross is not None else i
                    events.append(_Event("cross", c, c, side, new_side))
            elif events and events[-1].kind == "flight" and events[-1].side_after is None:
                events[-1].side_after = new_side
            side = new_side
        elif (events and events[-1].kind == "flight" and events[-1].side_after is None
              and new_side is not None):
            events[-1].side_after = new_side
        i += 1
    return events


def _build(res: ButterflyResult, events: list[_Event]) -> None:
    t, x, y = res.t, res.x, res.y
    hand_overs: list[tuple[int, int, str, str]] = []   # (start, end, kind, to_side) in time order
    for k, ev in enumerate(events):
        if ev.kind == "flight":
            if ev.side_before and ev.side_after and ev.side_before != ev.side_after:
                hand_overs.append((ev.i, ev.j, "jog", ev.side_after))
            continue
        if ev.kind != "cross":
            continue
        prev_i = events[k - 1].j if k > 0 else 0
        next_i = events[k + 1].i if k + 1 < len(events) else len(t)
        tr = _transit(res, ev, prev_i, next_i)
        if tr is None:
            hand_overs.append((ev.i, ev.i + 1, "unclear", ev.side_after or "?"))
        else:
            res.transits.append(tr)
            hand_overs.append((tr.i_start, tr.i_end, "walk", tr.to_side))

    for a, _b, kind, to_side in hand_overs:
        res.steps.append(Step(t[min(a, len(t) - 1)], to_side, kind))

    # A stance runs from the end of one hand-over to the start of the next, on
    # the foot the first one handed the load to.
    for (_a0, b0, k0, side), (a1, _, k1, _) in zip(hand_overs, hand_overs[1:], strict=False):
        lo, hi = b0, a1
        kind = "walk" if k0 == k1 == "walk" else "jog" if "jog" in (k0, k1) else "unclear"
        pts: list[tuple[float, float, float, float]] = [
            (xi, yi, res.total[i], t[i]) for i in range(lo, hi)
            if (xi := x[i]) is not None and (yi := y[i]) is not None]
        if len(pts) < 3 or side not in ("L", "R"):
            continue
        xm = _median([p[0] for p in pts])
        peak = max(p[2] for p in pts)
        # The line is measured only where the foot is truly alone: at the edges
        # of a stance the other foot still carries a little, and a little load
        # half a step away drags the pressure point a long way fore-aft.
        mid = (lo + hi) // 2
        ll, lr = res.lane_l[mid], res.lane_r[mid]
        if ll is not None and lr is not None:
            tol = CORE * (lr - ll)
            idx = [k for k, p in enumerate(pts) if abs(p[0] - xm) <= tol]
            if len(idx) >= 3:
                pts = pts[idx[0]: idx[-1] + 1]
        # Even there its first and last moments are mixed with the other foot,
        # and a few per cent of load fifty centimetres away is centimetres of
        # error, worse for whichever foot is carrying less. So the line is the
        # speed the pressure point travels in the middle of the stance, where it
        # is clean, times how long the foot was alone.
        dur = pts[-1][3] - pts[0][3]
        c0, c1 = int(len(pts) * 0.2), max(int(len(pts) * 0.8), int(len(pts) * 0.2) + 3)
        core = pts[c0:c1] if c1 - c0 >= 3 else pts
        ts = [p[3] for p in core]
        sx = _slope(ts, [p[0] for p in core])
        sy = _slope(ts, [p[1] for p in core])
        deck_line = math.hypot(sx, sy) * dur
        if res.belt_m_s is not None:
            # Add back what the belt carried, so the path is the foot's own.
            line = math.hypot(sx, sy + res.belt_m_s) * dur
        else:
            line = deck_line
        res.stances.append(Stance(side, lo, hi, t[lo], t[min(hi, len(t) - 1)], line, deck_line,
                                  xm, peak, kind=kind))


def _transit(res: ButterflyResult, ev: _Event, prev_i: int, next_i: int) -> Transit | None:
    x, y, t = res.x, res.y, res.t
    c = ev.i
    before = [v for i in range(prev_i, c) if (v := x[i]) is not None]
    after = [v for i in range(c + 1, next_i) if (v := x[i]) is not None]
    if len(before) < 3 or len(after) < 3:
        return None
    before.sort()
    after.sort()
    # The foot being left is at the outer edge of where the trace was before.
    if ev.side_before == "L":
        p, q = _pct(before, 0.10), _pct(after, 0.90)
    else:
        p, q = _pct(before, 0.90), _pct(after, 0.10)
    span = abs(q - p)
    if span < MIN_SPAN_M:
        return None
    tol = PLATEAU * span
    s = None
    for i in range(c, prev_i - 1, -1):
        xi = x[i]
        if xi is None:
            break
        if abs(xi - p) <= tol:
            s = i
            break
    e = None
    for i in range(c, next_i):
        xi = x[i]
        if xi is None:
            break
        if abs(xi - q) <= tol:
            e = i
            break
    if s is None or e is None or e <= s:
        return None
    return Transit(s, e, c, ev.side_after or "?", (x[s], y[s]), (x[e], y[e]),     # type: ignore[arg-type]
                   p, q, t[s], t[e])


def _trim(res: ButterflyResult) -> None:
    """Leave out the first and last TRIM_STEPS steps, and everything in them."""
    if len(res.steps) <= 2 * TRIM_STEPS:
        for s in res.steps:
            s.included = False
        for tr in res.transits:
            tr.included = False
        for st in res.stances:
            st.included = False
        return
    t_lo = res.steps[TRIM_STEPS].t
    t_hi = res.steps[-TRIM_STEPS - 1].t
    for k, s in enumerate(res.steps):
        s.included = TRIM_STEPS <= k < len(res.steps) - TRIM_STEPS
    for tr in res.transits:
        tr.included = t_lo <= tr.t_start <= t_hi
    for st in res.stances:
        st.included = t_lo <= st.t_start and st.t_end <= t_hi


def _crossings(res: ButterflyResult) -> None:
    """One crossing a stride: each right-to-left diagonal with the left-to-right
    one just before it, if nothing else happened between them."""
    trs = res.transits
    for a, b in zip(trs, trs[1:], strict=False):
        if not (a.included and b.included) or a.to_side == b.to_side or b.to_side != "L":
            continue
        # Consecutive: no other hand-over between them.
        if any(a.t_start < s.t < b.t_start and s.kind != "walk" for s in res.steps):
            continue
        if b.t_start - a.t_end > 2.0:
            continue
        pt = _intersect(a.start, a.end, b.start, b.end)
        fallback = pt is None
        if pt is None:
            pa = (res.x[a.i_cross], res.y[a.i_cross])
            pb = (res.x[b.i_cross], res.y[b.i_cross])
            pt = ((pa[0] + pb[0]) / 2, (pa[1] + pb[1]) / 2)   # type: ignore[operator]
        i = b.i_cross
        lo, hi = res.lane_l[i], res.lane_r[i]
        if lo is None or hi is None:
            continue
        mid = (lo + hi) / 2
        res.crossings.append(Crossing(res.t[i], pt[0], pt[1], pt[0] - mid, hi - lo, fallback))


Point = tuple[float, float]


def _intersect(a0: Point, a1: Point, b0: Point, b1: Point) -> tuple[float, float] | None:
    """Where two hand-over diagonals cross, if they really do."""
    dax, day = a1[0] - a0[0], a1[1] - a0[1]
    dbx, dby = b1[0] - b0[0], b1[1] - b0[1]
    det = dax * dby - day * dbx
    if abs(det) < 1e-8:
        return None
    ex, ey = b0[0] - a0[0], b0[1] - a0[1]
    ta = (ex * dby - ey * dbx) / det
    tb = (ex * day - ey * dax) / det
    # Allow a little extrapolation: at a low sample rate the ends of each
    # diagonal are a sample short.
    if not (-0.5 <= ta <= 1.5 and -0.5 <= tb <= 1.5):
        return None
    return a0[0] + ta * dax, a0[1] + ta * day


def _impulse(res: ButterflyResult) -> None:
    """Load each foot carried, kg·s, over the included strides.

    Alone on the deck a foot carries everything. During a hand-over the load is
    shared by the lever rule between where the two feet actually were.
    """
    left = right = 0.0
    for st in res.stances:
        st.impulse = sum(res.total[i] for i in range(st.i_start, st.i_end)) * GRID_S
        if not st.included or st.kind != "walk":
            continue
        imp = st.impulse
        if st.side == "L":
            left += imp
        else:
            right += imp
    for tr in res.transits:
        if not tr.included:
            continue
        span = tr.lead_x - tr.trail_x
        if abs(span) < 1e-6:
            continue
        for i in range(tr.i_start, tr.i_end):
            xi = res.x[i]
            if xi is None:
                continue
            u = min(1.0, max(0.0, (xi - tr.trail_x) / span))
            f = res.total[i] * GRID_S
            lead, trail = u * f, (1 - u) * f
            if tr.to_side == "R":
                right += lead
                left += trail
            else:
                left += lead
                right += trail
    res.left_impulse, res.right_impulse = left, right


# ---- small helpers ----------------------------------------------------------------


def _pct(sorted_values: Sequence[float], q: float) -> float:
    pos = q * (len(sorted_values) - 1)
    i = int(pos)
    j = min(i + 1, len(sorted_values) - 1)
    return sorted_values[i] + (sorted_values[j] - sorted_values[i]) * (pos - i)


def _median(xs: Sequence[float]) -> float:
    s = sorted(xs)
    m = len(s) // 2
    return s[m] if len(s) % 2 else (s[m - 1] + s[m]) / 2


def _slope(xs: Sequence[float], ys: Sequence[float]) -> float:
    k = len(xs)
    mx, my = sum(xs) / k, sum(ys) / k
    den = sum((a - mx) ** 2 for a in xs)
    return 0.0 if den < 1e-12 else sum((a - mx) * (b - my) for a, b in zip(xs, ys, strict=False)) / den
