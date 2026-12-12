"""Centre of pressure, live, for the COP test screen in Settings.

A test tool, not a clinical one: it runs all the time (no session needed) so
the deck's wiring, size and centre can be checked and walking can be watched.

What it does with every load-cell sample:

* Averages the four corners into 20 ms blocks (50 points a second). Block
  averaging is the low-pass: it takes out belt and motor buzz without
  inventing wiggles the way skipping samples would.
* Subtracts an empty-deck zero, if one was taken on this screen, so a corner
  that reads a kilogram with nobody on it does not drag the centre about.
* Works out the centre of pressure from the deck's load-cell spacing
  (Settings -> COP):  x = W/2 * (right - left) / total,
  y = L/2 * (front - back) / total. Nothing is drawn below MIN_LOAD_KG: with
  no one on the deck the ratio is noise divided by almost nothing.

And over the last few seconds:

* **Where the patient is.** Walking, each foot is alone on the deck for part
  of every step, and the centre of pressure is then right under it. The
  lateral extremes of the trace are the two foot lanes, and the patient's
  position is halfway between them -- however unevenly they load their legs.
  Standing still there are no lanes, so position is the plain centre of
  pressure, which a patient leaning on one leg also moves. The screen says
  which of the two it is using.
* **Left/right load.** With the lanes known, the force-weighted mean of the
  trace sits between them in proportion to the share each foot carried.
* **Crossing point and steadiness.** Each time the trace crosses the line
  midway between the lanes, the load is passing from one foot to the other;
  the fore-aft position there is the butterfly's crossing point, and how much
  it wanders from crossing to crossing is how steady the pattern is.
"""

from __future__ import annotations

import statistics
from collections import deque
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

US_PER_S = 1_000_000
BLOCK_US = 20_000
KEEP_S = 12
#: Metrics are taken over this much of the most recent trace.
WINDOW_S = 8.0
#: Below this much on the deck, nobody is standing on it.
MIN_LOAD_KG = 10.0
#: Lateral spread (between the 10th and 90th percentile) that means two feet
#: taking turns rather than one person standing still.
WALKING_SPREAD_M = 0.06
#: Centred: the patient's position within this of the deck's middle line.
CENTRED_M = 0.03
#: Off-centre warning beyond this.
OFF_CENTRE_M = 0.05
CORNERS = ("TL", "TR", "BR", "BL")
CORNER_NAMES = {"TL": "front-left", "TR": "front-right", "BR": "back-right", "BL": "back-left"}


@dataclass
class _Point:
    seq: int
    t: float
    cells: tuple[float, float, float, float]
    total: float
    x: float | None
    y: float | None


class LiveCop:
    def __init__(self) -> None:
        self._points: deque[_Point] = deque(maxlen=KEEP_S * US_PER_S // BLOCK_US)
        self._seq = 0
        self._sum = [0.0] * 4
        self._n = 0
        self._block_end: int | None = None
        self._zero: tuple[float, float, float, float] | None = None
        self._recent_raw: deque[tuple[float, float, float, float]] = deque(maxlen=50)
        self.length_m = 0.78
        self.width_m = 0.46

    # ---- feeding --------------------------------------------------------------

    def reset(self) -> None:
        self._points.clear()
        self._recent_raw.clear()
        self._sum = [0.0] * 4
        self._n = 0
        self._block_end = None

    def set_deck(self, length_m: float, width_m: float) -> None:
        self.length_m, self.width_m = length_m, width_m

    def add(self, t_us: int, cell_kg: Sequence[float]) -> None:
        if self._block_end is None:
            self._block_end = t_us + BLOCK_US
        for i in range(4):
            self._sum[i] += cell_kg[i]
        self._n += 1
        if t_us < self._block_end:
            return
        raw = tuple(v / self._n for v in self._sum)
        self._sum = [0.0] * 4
        self._n = 0
        self._block_end = t_us + BLOCK_US
        self._recent_raw.append(raw)  # type: ignore[arg-type]
        zero = self._zero or (0.0, 0.0, 0.0, 0.0)
        tl, tr, br, bl = (raw[i] - zero[i] for i in range(4))
        total = tl + tr + br + bl
        x = y = None
        if total >= MIN_LOAD_KG:
            x = (self.width_m / 2) * ((tr + br) - (tl + bl)) / total
            y = (self.length_m / 2) * ((tl + tr) - (bl + br)) / total
        self._seq += 1
        self._points.append(_Point(self._seq, t_us / US_PER_S, (tl, tr, br, bl), total, x, y))

    # ---- zero -------------------------------------------------------------------

    def zero(self) -> dict[str, Any]:
        """Take the empty deck as zero: the last second of each corner."""
        if len(self._recent_raw) < 10:
            raise RuntimeError("No load-cell data yet: wait a second and try again.")
        rows = list(self._recent_raw)
        self._zero = tuple(statistics.fmean(r[i] for r in rows) for i in range(4))  # type: ignore[assignment]
        self._points.clear()
        return {"zero_kg": [round(v, 2) for v in self._zero]}  # type: ignore[union-attr]

    def clear_zero(self) -> None:
        self._zero = None
        self._points.clear()

    # ---- reading ------------------------------------------------------------------

    def snapshot(self, since: int = 0) -> dict[str, Any]:
        pts = list(self._points)
        latest = pts[-1] if pts else None
        new = [p for p in pts if p.seq > since]
        return {
            "seq": latest.seq if latest else since,
            "points": [[p.seq, round(p.t, 3),
                        None if p.x is None else round(p.x, 4),
                        None if p.y is None else round(p.y, 4),
                        round(p.total, 1)] for p in new],
            "corners": self._corners(latest),
            "zeroed": self._zero is not None,
            "deck": {"length_m": self.length_m, "width_m": self.width_m},
            "metrics": self._metrics(pts),
        }

    def _corners(self, p: _Point | None) -> list[dict[str, Any]]:
        if p is None:
            return []
        total = p.total
        out = []
        for name, kg in zip(CORNERS, p.cells):
            out.append({"name": name, "where": CORNER_NAMES[name], "kg": round(kg, 2),
                        "share": round(kg / total, 3) if total > 1.0 else None})
        return out

    def _metrics(self, pts: list[_Point]) -> dict[str, Any]:
        if not pts:
            return {"state": "no_data"}
        newest = pts[-1].t
        recent = [p for p in pts if p.t >= newest - WINDOW_S]
        loaded = [p for p in recent if p.x is not None]
        load = statistics.fmean(p.total for p in recent[-25:]) if recent else 0.0
        if len(loaded) < 0.5 * len(recent) or len(loaded) < 25:
            return {"state": "empty", "load_kg": round(load, 1)}

        xs = sorted(p.x for p in loaded)  # type: ignore[misc]
        lo, hi = _pct(xs, 0.10), _pct(xs, 0.90)
        spread = hi - lo
        w = [p.total for p in loaded]
        wx = sum(p.x * p.total for p in loaded) / sum(w)  # type: ignore[operator]
        wy = sum(p.y * p.total for p in loaded) / sum(w)  # type: ignore[operator]
        walking = spread >= WALKING_SPREAD_M

        out: dict[str, Any] = {"load_kg": round(load, 1), "spread_m": round(spread, 4)}
        if walking:
            mid = (lo + hi) / 2
            right_share = min(1.0, max(0.0, (wx - lo) / spread))
            crossings = _crossings(loaded, mid)
            out |= {
                "state": "walking",
                "centre_x_m": round(mid, 4),
                "centre_y_m": round(wy, 4),
                "left_lane_m": round(lo, 4),
                "right_lane_m": round(hi, 4),
                "right_share": round(right_share, 3),
                "crossings": len(crossings),
                "crossing_y_m": round(statistics.median(crossings), 4) if len(crossings) >= 4 else None,
                "steadiness_m": round(statistics.pstdev(crossings), 4) if len(crossings) >= 4 else None,
            }
        else:
            path = sum(_dist(a, b) for a, b in zip(loaded, loaded[1:]))
            span = max(loaded[-1].t - loaded[0].t, 1e-6)
            out |= {
                "state": "standing",
                "centre_x_m": round(wx, 4),
                "centre_y_m": round(wy, 4),
                "sway_speed_m_s": round(path / span, 4),
                "sway_x_m": round(statistics.pstdev(p.x for p in loaded), 4),  # type: ignore[misc]
                "sway_y_m": round(statistics.pstdev(p.y for p in loaded), 4),  # type: ignore[misc]
            }
        off = abs(out["centre_x_m"])
        out["centred"] = off <= CENTRED_M
        out["off_centre"] = off > OFF_CENTRE_M
        return out


def _pct(sorted_values: list[float], q: float) -> float:
    pos = q * (len(sorted_values) - 1)
    i = int(pos)
    j = min(i + 1, len(sorted_values) - 1)
    return sorted_values[i] + (sorted_values[j] - sorted_values[i]) * (pos - i)


def _crossings(loaded: list[_Point], mid: float) -> list[float]:
    """Fore-aft position each time the trace passes the line between the lanes."""
    ys: list[float] = []
    for a, b in zip(loaded, loaded[1:]):
        if b.t - a.t > 2.5 * BLOCK_US / US_PER_S:      # a gap: nobody on the deck between
            continue
        da, db = a.x - mid, b.x - mid                   # type: ignore[operator]
        if da == db or (da < 0) == (db < 0):
            continue
        f = da / (da - db)
        ys.append(a.y + f * (b.y - a.y))                # type: ignore[operator]
    return ys


def _dist(a: _Point, b: _Point) -> float:
    return ((b.x - a.x) ** 2 + (b.y - a.y) ** 2) ** 0.5  # type: ignore[operator]
