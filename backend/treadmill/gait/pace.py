"""The comfortable speed test: how fast somebody wants to walk, from the deck alone.

Stage 1 of self-pacing: the console measures and suggests, the therapist
decides. Nothing here moves the belt; a suggestion only reaches the treadmill
when somebody taps Apply.

The method is Song, Choi & Collins (2020, J NeuroEng Rehabil 17:68), adapted to
one deck with four vertical load cells instead of a split-belt force treadmill:

* **Foot landings from the butterfly.** With both feet on one plate the deck
  sees a single centre of pressure. On one foot it sits in that foot's lane; at
  each hand-over it races across to the other lane. Each arrival in the other
  lane is a new foot taking the load, and where it arrives is that foot's
  position (Song et al. take the COP at contact from the foot's own plate).
* **Per step** (their Eq. 2 and 3), with y forward and the belt carrying a
  planted foot back at v:

      drift    = (y_new - y_prev) / (t_new - t_prev)   how fast the walker moves
                                                       over the deck

  Walking speed is belt + drift. For where the walker is, the paper uses the
  midpoint of the two feet at contact, measured against a home learned at
  warm-up, so its offset of half a step length cancels. Against a fixed home
  (below) it would not, and half a step changes with speed. The butterfly's
  crossing point does not have that problem: halfway through each hand-over
  the load is shared between both feet, and for somebody walking in the
  middle of the deck that point is the middle, at any speed. No fore-aft force is measured, so their
  acceleration term (Eq. 1) is left out; averaging over steps does its job.
* **Home is the middle of the deck**, and the walker is asked to walk there.
  The paper sets home from a fixed-speed warm-up, which works because its belt
  then follows the walker. Here the belt stays put between suggestions, and a
  walker on a belt that is too slow does not keep drifting: they settle a
  little forward and match it. A home learned at that speed would call the
  wrong speed right. A fixed home is the other choice the paper allows. The
  warm-up is still there, at one speed, for the walker to settle in; where
  they walked during it is kept with the result.
* **The suggestion** is their speed law (Eq. 4) at full gain, because a
  therapist applies it once rather than the belt nudging every step:

      suggested = belt + mean(drift + GP * (position - home))

  averaged over the last WINDOW_STEPS steps once the walker has settled into
  the current speed, never above SPEED_LIMIT_KPH, never more than
  MAX_CHANGE_KPH from the belt at once.
* **The result.** When the suggestion stays within MATCH_KPH of the belt for
  MATCH_S, that speed is the comfortable speed.

Two things it watches for, because both make the deck's picture of a step
wrong: weight going into the rails (the deck load drops well below its warm-up
level) and the walker drifting to the back of the deck.
"""

from __future__ import annotations

import datetime as dt
import json
import statistics
from collections import deque
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

US_PER_S = 1_000_000
#: The hard ceiling for this test, whatever the treadmill itself allows.
SPEED_LIMIT_KPH = 5.0
#: Cell readings are averaged into blocks this long: the low-pass.
BLOCK_S = 0.02
#: Nobody is on the deck below this, kg.
MIN_LOAD_KG = 10.0
#: The two foot lanes come from this much of the most recent trace, s.
LANE_WINDOW_S = 6.0
#: The lanes must be at least this far apart for two feet to be told apart, m.
MIN_SPAN_M = 0.035
#: The trace has arrived at a foot once it is within this share of the lane span.
SIDE_ZONE = 0.30
#: A step outside these is a missed or a doubled detection, and is dropped (the
#: paper drops steps over 1.2 s).
MIN_STEP_S = 0.25
MAX_STEP_S = 1.2
#: Warm-up: walking time at one speed before anything is suggested, s.
WARMUP_S = 60.0
#: Home: the middle of the deck, fore-aft, m.
HOME_M = 0.0
#: Where the walker settled is read over the last this-much of the warm-up, s.
HOME_FROM_S = 30.0
MIN_HOME_STEPS = 10
#: After the belt changes speed, steps are ignored this long while the walker adjusts, s.
SETTLE_S = 8.0
#: The suggestion is the average over this many steps, and needs this many.
WINDOW_STEPS = 10
MIN_STEPS = 8
#: How strongly a walker ahead of or behind home counts, per second: "back home
#: in one second", the paper's definition of unit gain.
GP_PER_S = 1.0
#: The suggestion and the belt agree within this, km/h.
MATCH_KPH = 0.15
#: ... for this long before it is called the comfortable speed, s.
MATCH_S = 20.0
#: The largest single change suggested, km/h: small enough to be comfortable.
MAX_CHANGE_KPH = 0.5
#: Belt running and no step for this long: something is wrong, s.
NO_STEPS_S = 4.0
#: Deck load below this share of its warm-up level: weight is going elsewhere.
RAILS_RATIO = 0.80
#: Further back than this from home, m.
BACK_M = 0.10
#: An offload change larger than this (points) re-takes the reference load.
OFFLOAD_CHANGE_PCT = 5.0

FILE_NAME = "pace-test.json"
VERSION = 1


def snap(kph: float, step: float = 0.1) -> float:
    return round(round(kph / step) * step, 2)


class PaceTest:
    def __init__(self, directory: Path | None, *, belt: Callable[[], float | None],
                 length_m: float, width_m: float, min_kph: float = 0.5, step_kph: float = 0.1,
                 offload: Callable[[], float | None] | None = None,
                 history: Callable[[], list[dict[str, Any]]] | None = None) -> None:
        """belt() is the belt speed in km/h while it runs, else None."""
        self.directory = directory
        #: The session this test belongs to, set by whoever starts it.
        self.session: Any = None
        self._belt = belt
        self.length_m, self.width_m = length_m, width_m
        self.min_kph, self.step_kph = min_kph, step_kph
        self._offload = offload or (lambda: None)
        self._history = history or (lambda: [])
        self.started_at = dt.datetime.now(dt.UTC).isoformat(timespec="seconds")
        self.state = "waiting"
        self.saved = False

        self._sum = [0.0] * 4
        self._n = 0
        self._block_end: float | None = None
        self._now: float | None = None
        self._t0: float | None = None

        self._trace: deque[tuple[float, float]] = deque()          # (t, x) while loaded
        self._loads: deque[tuple[float, float]] = deque()          # (t, total) last few s
        self._lanes: tuple[float, float] | None = None
        self._lanes_at = -1.0
        self._side: str | None = None
        self._gap = True
        self._last_foot: tuple[float, float] | None = None
        self._last_step_t: float | None = None
        self._prev_xy: tuple[float, float] | None = None
        self._cross_y: float | None = None

        self.steps: list[dict[str, Any]] = []
        self._belt_kph: float | None = None
        self._changed_at = 0.0
        self._walk_s = 0.0
        self._warmup_kph: float | None = None
        self._restart_t: float | None = None
        self._warm_loads: deque[tuple[float, float]] = deque()
        self.home_m: float | None = None
        self.warmup_pos_m: float | None = None
        self._home_t: float | None = None
        self._ref_load: float | None = None
        self._ref_offload: float | None = None
        self._matched_since: float | None = None
        self.result: dict[str, Any] | None = None
        self.applies: list[dict[str, Any]] = []

    # ---- feeding ---------------------------------------------------------------

    def add(self, t_us: int, cell_kg: Sequence[float]) -> None:
        """One load-cell sample: TL, TR, BR, BL in kg."""
        t = t_us / US_PER_S
        if self._block_end is None:
            self._block_end = t + BLOCK_S
        for i in range(4):
            self._sum[i] += cell_kg[i]
        self._n += 1
        if t < self._block_end:
            return
        tl, tr, br, bl = (v / self._n for v in self._sum)
        self._sum = [0.0] * 4
        self._n = 0
        self._block_end = t + BLOCK_S
        total = tl + tr + br + bl
        if total < MIN_LOAD_KG:
            self._point(t, total, None, None)
        else:
            x = (self.width_m / 2) * ((tr + br) - (tl + bl)) / total
            y = (self.length_m / 2) * ((tl + tr) - (bl + br)) / total
            self._point(t, total, x, y)

    def _point(self, t: float, total: float, x: float | None, y: float | None) -> None:
        last = self._now
        self._now = t
        if self._t0 is None:
            self._t0 = t
        self._watch_belt(t)
        self._loads.append((t, total))
        while self._loads and self._loads[0][0] < t - 3.0:
            self._loads.popleft()

        walking = (self._belt_kph is not None and self._last_step_t is not None
                   and t - self._last_step_t < 2.0)
        if walking and last is not None:
            self._walk_s += t - last
        if self.state == "warmup":
            self._warm_loads.append((t, total))
            while self._warm_loads and self._warm_loads[0][0] < t - HOME_FROM_S:
                self._warm_loads.popleft()
        self._advance(t)

        if x is None or y is None:
            self._gap = True
            self._last_foot = None
            self._prev_xy = None
            return
        prev_xy, self._prev_xy = self._prev_xy, (x, y)
        self._trace.append((t, x))
        while self._trace and self._trace[0][0] < t - LANE_WINDOW_S:
            self._trace.popleft()
        if t - self._lanes_at >= 0.5 and len(self._trace) >= 50:
            xs = sorted(v for _, v in self._trace)
            self._lanes = (_pct(xs, 0.10), _pct(xs, 0.90))
            self._lanes_at = t
        if self._lanes is None:
            return
        lo, hi = self._lanes
        span = hi - lo
        if span < MIN_SPAN_M:
            return
        mid = (lo + hi) / 2
        if prev_xy is not None and (prev_xy[0] - mid) * (x - mid) < 0:
            f = (prev_xy[0] - mid) / (prev_xy[0] - x)
            self._cross_y = prev_xy[1] + f * (y - prev_xy[1])
        side = "L" if x <= lo + SIDE_ZONE * span else "R" if x >= hi - SIDE_ZONE * span else None
        if side is None or side == self._side:
            return
        if self._side is not None and not self._gap:
            self._on_foot(t, y)
        else:
            self._last_foot = (t, y)
        self._side = side
        self._gap = False

    def _watch_belt(self, t: float) -> None:
        kph = self._belt()
        if kph is not None and kph < 0.05:
            kph = None
        if (kph is None) != (self._belt_kph is None) or (
                kph is not None and self._belt_kph is not None and abs(kph - self._belt_kph) >= 0.05):
            self._belt_kph = kph
            self._changed_at = t
            self._matched_since = None
            if self.state == "warmup" and self._warmup_kph is not None and kph is not None \
                    and abs(kph - self._warmup_kph) >= 0.05:
                # The warm-up is at one speed: a change starts it again.
                self._walk_s = 0.0
                self._warm_loads.clear()
                self._restart_t = t
            if self.state == "warmup" and kph is not None:
                self._warmup_kph = kph
            if self.state == "found":
                self.state = "finding"
                self.result = None

    def _on_foot(self, t: float, y: float) -> None:
        self._last_step_t = t
        prev = self._last_foot
        self._last_foot = (t, y)
        if prev is None or self._belt_kph is None:
            return
        t0, y0 = prev
        step_s = t - t0
        cross, self._cross_y = self._cross_y, None
        if not MIN_STEP_S <= step_s <= MAX_STEP_S or cross is None:
            return
        self.steps.append({
            "t": round(t - (self._t0 or 0.0), 3),
            "_t": t,
            "belt_kph": round(self._belt_kph, 2),
            "drift_m_s": round((y - y0) / step_s, 4),
            "pos_m": round(cross, 4),
            "step_s": round(step_s, 3),
        })

    # ---- the test --------------------------------------------------------------

    def _advance(self, t: float) -> None:
        if self.state == "waiting" and self._belt_kph is not None and self._last_step_t is not None:
            self.state = "warmup"
            self._warmup_kph = self._belt_kph
            self._walk_s = 0.0
        if self.state == "warmup" and self._walk_s >= WARMUP_S:
            recent = [s["pos_m"] for s in self.steps if s["_t"] >= t - HOME_FROM_S]
            if len(recent) >= MIN_HOME_STEPS:
                self.home_m = HOME_M
                self.warmup_pos_m = round(statistics.median(recent), 4)
                self._home_t = t
                loads = [v for _, v in self._warm_loads if v >= MIN_LOAD_KG]
                self._ref_load = statistics.median(loads) if loads else None
                self._ref_offload = self._offload()
                self.state = "finding"
        if self.state in ("finding", "found"):
            self._judge(t)

    def _window(self, t: float) -> list[dict[str, Any]]:
        since = max(self._changed_at + SETTLE_S, self._home_t or 0.0)
        return [s for s in self.steps if s["_t"] >= since][-WINDOW_STEPS:]

    def _estimate(self, window: list[dict[str, Any]]) -> float | None:
        """What the walker would like, km/h: the belt plus how far they are pulling."""
        if self._belt_kph is None or self.home_m is None or len(window) < MIN_STEPS:
            return None
        e = statistics.fmean(s["drift_m_s"] + GP_PER_S * (s["pos_m"] - self.home_m) for s in window)
        return self._belt_kph + 3.6 * e

    def _blocked(self, t: float) -> bool:
        """Rails and missing steps make the steps themselves wrong: nothing is
        suggested or concluded through them. Drifting back is only a nudge."""
        w = self._warning(t)
        return w is not None and w["kind"] in ("rails", "no_steps")

    def _judge(self, t: float) -> None:
        if self._blocked(t):
            self._matched_since = None
            return
        want = self._estimate(self._window(t))
        if want is None or self._belt_kph is None:
            return
        at_limit = want > SPEED_LIMIT_KPH and self._belt_kph >= SPEED_LIMIT_KPH - 0.05
        matched = abs(want - self._belt_kph) < MATCH_KPH or at_limit
        if not matched:
            self._matched_since = None
            if self.state == "found":
                self.state = "finding"
                self.result = None
            return
        if self._matched_since is None:
            self._matched_since = t
        if self.state == "finding" and t - self._matched_since >= MATCH_S:
            self.state = "found"
            kph = SPEED_LIMIT_KPH if at_limit else snap(self._belt_kph, self.step_kph)
            self.result = {"kph": kph, "capped": at_limit,
                           "estimate_kph": round(min(want, SPEED_LIMIT_KPH), 2),
                           "offload_percent": self._offload(),
                           "found_at_s": round(t - (self._t0 or t), 1)}

    def _warning(self, t: float) -> dict[str, str] | None:
        if self._belt_kph is not None and self._last_step_t is not None \
                and t - self._last_step_t > NO_STEPS_S:
            return {"kind": "no_steps", "text": "No steps seen for a few seconds.",
                    "todo": "Check the walker is stepping on the deck."}
        if self._ref_load:
            off = self._offload()
            if off is not None and self._ref_offload is not None \
                    and abs(off - self._ref_offload) > OFFLOAD_CHANGE_PCT:
                # The offload changed: what the deck should carry changed with it.
                loads = [v for _, v in self._loads if v >= MIN_LOAD_KG]
                if len(loads) > 50:
                    self._ref_load = statistics.median(loads)
                    self._ref_offload = off
            loads = [v for _, v in self._loads]
            if len(loads) > 50 and statistics.median(loads) < RAILS_RATIO * self._ref_load:
                return {"kind": "rails", "text": "Hands off the rails, please.",
                        "todo": "Holding on takes weight off the deck, so the steps cannot be measured."}
        if self.home_m is not None and len(self.steps) >= 3:
            recent = [s for s in self.steps[-3:] if s["_t"] > (self._home_t or 0)]
            if len(recent) == 3 and statistics.fmean(s["pos_m"] for s in recent) < self.home_m - BACK_M:
                return {"kind": "back", "text": "Walking near the back of the deck.",
                        "todo": "Slowing the belt a little will bring the walker forward."}
        return None

    def suggestion(self) -> dict[str, Any] | None:
        """The speed to try next, or None when there is nothing to change."""
        if self.state not in ("finding", "found") or self._now is None or self._belt_kph is None:
            return None
        if self._blocked(self._now):
            return None
        want = self._estimate(self._window(self._now))
        if want is None or abs(want - self._belt_kph) < MATCH_KPH:
            return None
        target = min(want, SPEED_LIMIT_KPH)
        target = max(self._belt_kph - MAX_CHANGE_KPH, min(self._belt_kph + MAX_CHANGE_KPH, target))
        target = max(snap(target, self.step_kph), self.min_kph)
        if abs(target - self._belt_kph) < self.step_kph / 2:
            return None
        return {"kph": round(target, 1), "change": "faster" if target > self._belt_kph else "slower",
                "wants_kph": round(want, 1), "limited": want > SPEED_LIMIT_KPH}

    def record_apply(self, kph: float) -> None:
        self.applies.append({"t": round((self._now or 0) - (self._t0 or 0), 1), "kph": kph,
                             "from_kph": self._belt_kph})

    # ---- reading ---------------------------------------------------------------

    def live(self) -> dict[str, Any]:
        t = self._now or 0.0
        window = self._window(t) if self.state in ("finding", "found") else []
        want = self._estimate(window)
        settling = (self.state in ("finding", "found") and self._belt_kph is not None
                    and t < self._changed_at + SETTLE_S)
        warning = self._warning(t) if self.state in ("finding", "found", "warmup") else None
        history = self._history()
        return {
            "state": self.state,
            "limit_kph": SPEED_LIMIT_KPH,
            "belt_kph": self._belt_kph,
            "steps": len(self.steps),
            "warmup_left_s": round(max(0.0, WARMUP_S - self._walk_s), 0) if self.state in ("waiting", "warmup")
                             else 0,
            "warmup_restarted": self._restart_t is not None and t - self._restart_t < 8.0,
            "settling": settling,
            "measured_steps": len(window),
            "needed_steps": MIN_STEPS,
            "wants_kph": round(want, 1) if want is not None else None,
            "suggestion": self.suggestion(),
            "matched_s": round(t - self._matched_since, 0) if self._matched_since is not None else None,
            "match_needed_s": MATCH_S,
            "result": self.result,
            "warning": warning,
            "last": history[-1] if history else None,
            "saved": self.saved,
        }

    def record(self) -> dict[str, Any]:
        return {
            "version": VERSION,
            "kind": "pace-test",
            "started_at": self.started_at,
            "ended_at": dt.datetime.now(dt.UTC).isoformat(timespec="seconds"),
            "status": "complete" if self.result else "incomplete",
            "result": self.result,
            "home_m": self.home_m,
            "warmup_pos_m": self.warmup_pos_m,
            "applies": self.applies,
            "steps": [{k: v for k, v in s.items() if not k.startswith("_")} for s in self.steps],
            "settings": {"limit_kph": SPEED_LIMIT_KPH, "warmup_s": WARMUP_S, "settle_s": SETTLE_S,
                         "window_steps": WINDOW_STEPS, "gp_per_s": GP_PER_S, "match_kph": MATCH_KPH,
                         "match_s": MATCH_S},
        }

    def stop(self) -> dict[str, Any]:
        """Saves what there is. A test that never settled is kept, marked incomplete."""
        if self.directory is not None and not self.saved:
            path = self.directory / FILE_NAME
            path.write_text(json.dumps(self.record(), indent=1), encoding="utf-8")
            self.saved = True
        return self.live()


def load(directory: Path) -> dict[str, Any] | None:
    """The saved comfortable speed test of one session, without its step list."""
    path = directory / FILE_NAME
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    data.pop("steps", None)
    return data


def _pct(sorted_values: list[float], q: float) -> float:
    pos = q * (len(sorted_values) - 1)
    i = int(pos)
    j = min(i + 1, len(sorted_values) - 1)
    return sorted_values[i] + (sorted_values[j] - sorted_values[i]) * (pos - i)
