"""The share of the patient's weight on each side, live: one number from four corners.

Used by the Balance panel in every session and by the balance games. It answers
"how much of the weight is the right leg carrying?" as a share between 0 (all on
the left) and 1 (all on the right) -- not kilograms per leg, which needs one foot
in the air at a time (see `weightbearing`).

How the share is found
----------------------
The four corners are averaged into 20 ms blocks (which also takes out the 50 Hz
mains hum) and the sideways centre of pressure is worked out from the deck's
width: ``x = W/2 * (right - left) / total``.

* **Walking.** Each foot is alone on the deck for part of every step, so the
  sideways extremes of the trace over the last few seconds are the two foot
  lanes. Over the last stride the force-weighted mean of the trace sits
  between those lanes in proportion to the load each foot carried, so
  ``share = (mean - left lane) / (right lane - left lane)``. Averaging over a
  whole stride is what keeps every step's swing from one foot to the other from
  rocking the figure. Measured against the patient's own lanes, it does not
  matter where on the deck they walk, nor that a corner reads a kilogram or two
  with nobody on it. (Plain left half against right half of the deck would
  read "more on the right" for anyone walking on the right of the belt.)
* **Standing.** There are no lanes, so the share is how far the centre of
  pressure has moved from a centre over the distance between the feet. Both
  can be set: the centre from a balance point (`balance_x`), the feet from a
  reach calibration (`feet_x`). Otherwise the lanes last seen walking, else the
  deck's middle and a typical 14 cm.

The result is smoothed over about 0.4 s: quick enough to steer by, calm
enough not to twitch.
"""

from __future__ import annotations

import math
import statistics
from collections import deque
from collections.abc import Sequence
from dataclasses import dataclass

US_PER_S = 1_000_000
BLOCK_US = 20_000
BLOCK_S = BLOCK_US / US_PER_S
#: Below this on the deck, nobody is on it.
MIN_LOAD_KG = 10.0
#: The trace the foot lanes are read from.
LANE_WINDOW_S = 4.0
#: One stride at a slow rehabilitation walk: what each share is averaged over.
STRIDE_S = 1.2
#: Sideways spread (10th to 90th percentile) that means two feet taking turns...
WALKING_SPREAD_M = 0.06
#: ...as long as the trace swaps sides this often in the lane window: steps,
#: not one lean from one foot onto the other.
WALKING_SWAPS = 3
#: Standing still, the share follows the centre of pressure over this much.
STANDING_S = 0.3
#: Foot spacing assumed standing when no walking has been seen yet.
DEFAULT_STEP_WIDTH_M = 0.14
SMOOTH_TAU_S = 0.4


@dataclass(frozen=True)
class Block:
    t: float
    x: float | None
    total: float


def percentile(sorted_values: Sequence[float], q: float) -> float:
    pos = q * (len(sorted_values) - 1)
    i = int(pos)
    j = min(i + 1, len(sorted_values) - 1)
    return sorted_values[i] + (sorted_values[j] - sorted_values[i]) * (pos - i)


def weighted_x(loaded: list[tuple[float, float, float]], since: float) -> float | None:
    """The force-weighted sideways centre of pressure since a time."""
    weight = total_x = 0.0
    for t, x, total in loaded:
        if t >= since:
            weight += total
            total_x += x * total
    return total_x / weight if weight > 0 else None


class ShareMeter:
    """Fed every sample; keeps the live share of the weight on the right."""

    def __init__(self, width_m: float, smooth_tau_s: float = SMOOTH_TAU_S,
                 standing_only: bool = False) -> None:
        self.width_m = width_m
        #: For a game played standing: never read the trace as walking.
        self.standing_only = standing_only
        self.smooth_tau_s = smooth_tau_s
        keep = int((LANE_WINDOW_S + 1.0) / BLOCK_S)
        self.blocks: deque[Block] = deque(maxlen=keep)
        self._sum = [0.0] * 4
        self._n = 0
        self._block_end: int | None = None
        #: Time of the newest block, s.
        self.t = 0.0
        self.state = "empty"
        self.share_right: float | None = None
        self.load_kg = 0.0
        #: (t, x, total) of every block with someone on it, over the lane window.
        self.loaded: list[tuple[float, float, float]] = []
        #: The foot lanes, last seen walking.
        self.lanes: tuple[float, float] | None = None
        #: Standing: the centre of pressure that counts as even.
        self.balance_x: float | None = None
        #: Standing: where each foot is (left, right), from a reach calibration.
        self.feet_x: tuple[float, float] | None = None
        #: The latest sideways centre of pressure, m, before any smoothing.
        self.x: float | None = None

    def add(self, t_us: int, cell_kg: Sequence[float]) -> bool:
        """One sample (TL, TR, BR, BL kg). True when it completed a 20 ms block."""
        if self._block_end is None:
            self._block_end = t_us + BLOCK_US
        for i in range(4):
            self._sum[i] += cell_kg[i]
        self._n += 1
        if t_us < self._block_end:
            return False
        tl, tr, br, bl = (v / self._n for v in self._sum)
        self._sum = [0.0] * 4
        self._n = 0
        self._block_end = t_us + BLOCK_US
        total = tl + tr + br + bl
        x = (self.width_m / 2) * ((tr + br) - (tl + bl)) / total if total >= MIN_LOAD_KG else None
        self.t = t_us / US_PER_S
        self.x = x
        self.blocks.append(Block(self.t, x, total))
        self._update()
        return True

    def _update(self) -> None:
        now = self.t
        window = [b for b in self.blocks if b.t >= now - LANE_WINDOW_S]
        recent = window[-int(0.5 / BLOCK_S):]
        self.load_kg = statistics.fmean(b.total for b in recent) if recent else 0.0
        self.loaded = [(b.t, b.x, b.total) for b in window if b.x is not None]
        if self.load_kg < MIN_LOAD_KG or len(self.loaded) < 25:
            self.state = "empty"
            return

        xs = sorted(x for _, x, _ in self.loaded)
        lo, hi = percentile(xs, 0.10), percentile(xs, 0.90)
        raw: float | None = None
        if not self.standing_only and hi - lo >= WALKING_SPREAD_M and self._swaps(lo, hi) >= WALKING_SWAPS:
            self.state = "walking"
            self.lanes = (lo, hi)
            mean_x = weighted_x(self.loaded, now - STRIDE_S)
            if mean_x is not None:
                raw = (mean_x - lo) / (hi - lo)
        else:
            self.state = "standing"
            mean_x = weighted_x(self.loaded, now - STANDING_S)
            if mean_x is not None:
                raw = self.standing_share(mean_x)

        if raw is not None:
            raw = min(1.0, max(0.0, raw))
            if self.share_right is None:
                self.share_right = raw
            else:
                alpha = 1.0 - math.exp(-BLOCK_S / self.smooth_tau_s)
                self.share_right += alpha * (raw - self.share_right)

    def _swaps(self, lo: float, hi: float) -> int:
        """How often the trace went from one lane to the other, with a dead band."""
        mid, dead = (lo + hi) / 2, (hi - lo) / 4
        side = 0
        swaps = 0
        for _, x, _ in self.loaded:
            now = 1 if x > mid + dead else -1 if x < mid - dead else side
            if side and now != side:
                swaps += 1
            side = now
        return swaps

    def standing_share(self, x: float) -> float:
        """The share on the right for a standing centre of pressure, unclamped."""
        if self.feet_x is not None:
            left, right = self.feet_x
            centre = self.balance_x if self.balance_x is not None else (left + right) / 2
            # Each side of the centre maps onto its own foot, so a balance point
            # that is not midway between the feet still reads 50 / 50.
            if x >= centre:
                return 0.5 + 0.5 * (x - centre) / max(right - centre, 1e-3)
            return 0.5 - 0.5 * (centre - x) / max(centre - left, 1e-3)
        spacing = (self.lanes[1] - self.lanes[0]) if self.lanes else DEFAULT_STEP_WIDTH_M
        if self.balance_x is not None:
            centre = self.balance_x
        else:
            centre = (self.lanes[0] + self.lanes[1]) / 2 if self.lanes else 0.0
        return 0.5 + (x - centre) / spacing

    def share(self) -> float | None:
        """The share on the right, or None with nobody on the deck."""
        return None if self.state == "empty" else self.share_right


#: The Balance panel: the share sampled this often, and how far back it looks.
BALANCE_EVERY_S = 0.1
BALANCE_WINDOW_S = 6.0
#: Off even by more than this (5 percentage points), the panel says which side.
BALANCE_UNEVEN = 0.05
#: A state (walking, standing) must last this long before it counts: the first
#: step of a walk loads one foot alone, and the smoothing needs a moment.
BALANCE_SETTLE_S = 2.0


class BalanceTracker:
    """The Balance panel in a session: the left/right share over the last few
    strides, how much it varies, and the whole session's figure for the record."""

    def __init__(self, width_m: float) -> None:
        self.meter = ShareMeter(width_m)
        self._next_t = 0.0
        self._window: deque[tuple[float, float, str]] = deque()
        #: Walking only: standing still has no lanes to measure against.
        self._walking: list[float] = []
        self._state = "empty"
        self._state_since = 0.0

    def add(self, t_us: int, cell_kg: Sequence[float]) -> None:
        if not self.meter.add(t_us, cell_kg):
            return
        now = self.meter.t
        if now < self._next_t:
            return
        self._next_t = max(self._next_t + BALANCE_EVERY_S, now)
        share = self.meter.share()
        while self._window and self._window[0][0] < now - BALANCE_WINDOW_S:
            self._window.popleft()
        if self.meter.state != self._state:
            self._state, self._state_since = self.meter.state, now
        if share is None or now - self._state_since < BALANCE_SETTLE_S:
            return
        self._window.append((now, share, self.meter.state))
        if self.meter.state == "walking":
            self._walking.append(share)

    def live(self) -> dict[str, object]:
        shares = [s for _, s, _ in self._window]
        mean = statistics.fmean(shares) if shares else None
        spread = statistics.pstdev(shares) if len(shares) > 1 else None
        session = statistics.fmean(self._walking) if self._walking else None
        return {
            "state": self.meter.state,
            "share_right": None if mean is None else round(mean, 3),
            "variation": None if spread is None else round(spread, 3),
            "window_s": BALANCE_WINDOW_S,
            "uneven": mean is not None and abs(mean - 0.5) > BALANCE_UNEVEN,
            "session_share_right": None if session is None else round(session, 3),
            "walking_s": round(len(self._walking) * BALANCE_EVERY_S, 1),
        }

    def summary(self) -> dict[str, object] | None:
        if not self._walking:
            return None
        return {
            "mean_share_right": round(statistics.fmean(self._walking), 3),
            "sd": round(statistics.pstdev(self._walking), 3) if len(self._walking) > 1 else 0.0,
            "walking_s": round(len(self._walking) * BALANCE_EVERY_S, 1),
        }
