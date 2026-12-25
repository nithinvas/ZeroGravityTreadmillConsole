"""The comfortable speed test: how fast somebody wants to walk, from the deck alone.

Two ways to run it:

* **Suggestions only** (stage 1, an option): the console suggests, the
  therapist taps Apply.
* **Automatic** (stage 2, the default): the walker steers the belt. The middle
  of the deck is marked, on the deck and on the screen, with a still zone from
  AUTO_ZONE_BACK_M behind it to AUTO_ZONE_FRONT_M ahead. Inside it the belt
  keeps its speed; step ahead of it and the belt speeds up, the faster the
  further ahead (AUTO_KP); drop behind it and the belt slows, harder
  (AUTO_KP_SLOW, AUTO_MAX_RATE_DOWN_KPH_S): slowing is the safe direction,
  and a walker drifting toward the back edge needs it at once. How fast the
  walker is moving over the deck damps it (AUTO_KD). The comfortable speed is
  the one the walker chooses to stay in the zone at. At the start speed a
  result needs AUTO_STEADY_AT_START_S, so walking on the line while getting
  going is not taken for an answer.

  The zone is wider ahead than behind (12 Dec 2026): the first walker's own
  spot at a comfortable speed was 7 cm ahead of the middle, half his steps
  between +2 and +11 cm, and a 6 cm zone kept letting the belt creep up; while
  slowing down took a walk to within 12 cm of the back edge.

  History, 12 Dec 2026: the first version moved the belt by an estimate every
  2 s and swung between 1 and 5 km/h for nine minutes; the second, a slow
  damped controller with no zone, crept from 3.7 to 4.9 km/h because the
  walker, who felt comfortable at 4.3, simply walked 12 cm ahead of the middle
  at every speed. Keeping up with a belt says nothing; choosing where to stand
  does, once the walker can see the middle.

  The belt's speed changes at a *rate*, kept exact internally and sent each
  time it reaches the next 0.1 km/h; never faster than AUTO_MAX_RATE_KPH_S,
  never above SPEED_LIMIT_KPH, never speeding up near the back, not at all
  through rails or missing steps, never starting a stopped belt. After every
  AUTO_REVERSALS_HALVE reversals inside AUTO_REVERSAL_WINDOW_S its gains halve,
  so an overshoot dies out. A speed changed by hand pauses it. The result: the
  belt held within AUTO_STEADY_KPH for AUTO_STEADY_S with the walker in the
  zone, or, if it keeps hunting within AUTO_HUNT_KPH for AUTO_HUNT_S, the
  middle of that.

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
* **Matched or not** is one verdict with a dead band: the walker counts as
  content once the estimate comes within MATCH_KPH of the belt, and stops
  counting only past MATCH_EXIT_KPH. The estimate is the median over the window,
  so one push or one lean does not flip it.
* **A result, once found, is kept**: stopping the belt or changing the speed
  afterwards does not take it back. Resuming automatic starts a new search.
* **The result**, with suggestions: content for MATCH_S, or bracketed, which is
  the walker wanting a bit faster at one speed and a bit slower at one just
  above it: the answer lies between, where the two cross.

Two things it watches for while the belt runs, because both make the deck's
picture of a step wrong: weight going into the rails (the deck load drops well
below its warm-up level) and the walker drifting to the back of the deck.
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
#: The hard ceiling for this test, whatever the treadmill itself allows. Raised
#: from 5 to 8 (12 Dec 2026) to see how it handles walking into running.
SPEED_LIMIT_KPH = 8.0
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
#: Running: both feet off the deck for at most this long is a flight phase, not
#: the walker stepping off, s. A landing after one is the next foot.
MAX_FLIGHT_S = 0.3
#: Getting started: walking time before anything is judged, s. Only long
#: enough for the first steps and a reference deck load (for the rails check):
#: there is no warm-up, the home is always the middle of the deck.
WARMUP_S = 5.0
#: Home: the middle of the deck, fore-aft, m.
HOME_M = 0.0
#: Where the walker stood is recorded over the last this-much of it, s.
HOME_FROM_S = 5.0
MIN_HOME_STEPS = 4
#: After the belt changes speed, steps are ignored this long while the walker adjusts, s.
SETTLE_S = 8.0
#: The suggestion is the average over this many steps, and needs this many.
WINDOW_STEPS = 12
MIN_STEPS = 8
#: How strongly a walker ahead of or behind home counts, per second: "back home
#: in one second", the paper's definition of unit gain.
GP_PER_S = 1.0
#: The walker counts as content once the estimate is within this of the belt, km/h ...
MATCH_KPH = 0.2
#: ... and stops counting only once it is further than this: the dead band.
MATCH_EXIT_KPH = 0.35
#: ... for this long before it is called the comfortable speed, s.
MATCH_S = 20.0
#: The largest single change suggested, km/h: small enough to be comfortable.
MAX_CHANGE_KPH = 0.5
#: Two speeds at most this far apart can bracket the answer, km/h.
BRACKET_KPH = 0.6
#: Automatic: the controller runs this often, s.
AUTO_EVERY_S = 0.5
#: The still zone: from this far behind the middle to this far ahead the belt keeps its speed, m.
AUTO_ZONE_BACK_M = 0.06
AUTO_ZONE_FRONT_M = 0.10
#: Belt acceleration per metre the walker is beyond the zone, (m/s^2)/m.
#: 10 cm beyond: about 0.6 km/h in 8 s; 20 cm beyond: the most, AUTO_MAX_RATE_KPH_S.
AUTO_KP = 0.2
#: Belt acceleration per m/s the walker moves over the deck, 1/s: the damping,
#: about 0.7 of critical with AUTO_KP.
AUTO_KD = 0.6
#: Never faster than this, km/h per second (a treadmill's own buttons: 0.5 to 1).
AUTO_MAX_RATE_KPH_S = 0.15
#: Slowing down: per metre behind the zone, (m/s^2)/m. 9 cm behind: about 0.26 km/h a second.
AUTO_KP_SLOW = 0.8
#: Slowing down: the damping, 1/s (about 0.7 of critical with AUTO_KP_SLOW).
AUTO_KD_SLOW = 1.2
#: ...and never slower than this, km/h per second.
AUTO_MAX_RATE_DOWN_KPH_S = 0.25
#: The controller takes the walker's position as the median of this many recent steps...
AUTO_WINDOW_STEPS = 4
#: ...and how fast they move over the deck as the slope of position over this
#: many: a third of the noise of the per-step drift on real walkers (12 Dec
#: 2026), whose left and right feet do not land at quite the same spot.
AUTO_SLOPE_STEPS = 8
#: Reversals of the belt's direction inside this long...
AUTO_REVERSAL_WINDOW_S = 90.0
#: ...halve both gains after every this many of them, to at most a quarter.
AUTO_REVERSALS_HALVE = 2
#: At the start speed a result needs this long on the line, s.
AUTO_STEADY_AT_START_S = 45.0
#: Still hunting, but only within this band for this long: the middle is the result.
AUTO_HUNT_KPH = 0.5
AUTO_HUNT_S = 60.0
#: Automatic: steps are ignored this long after the belt starts or after a resume, s.
AUTO_SETTLE_S = 2.0
#: Automatic: the "wants" figure shown uses a narrower dead band, km/h.
AUTO_MATCH_KPH = 0.1
AUTO_MATCH_EXIT_KPH = 0.25
#: Automatic: the belt holding within AUTO_STEADY_KPH this long is the result, s.
AUTO_STEADY_S = 20.0
AUTO_STEADY_KPH = 0.2
#: Belt running and no step for this long: something is wrong, s.
NO_STEPS_S = 4.0
#: Deck load below this share of its warm-up level: weight is going elsewhere.
RAILS_RATIO = 0.80
#: Further back than this from home, m.
BACK_M = 0.10
#: An offload change larger than this (points) re-takes the reference load.
OFFLOAD_CHANGE_PCT = 5.0

FILE_NAME = "pace-test.json"
VERSION = 3


def snap(kph: float, step: float = 0.1) -> float:
    return round(round(kph / step) * step, 2)


class PaceTest:
    def __init__(self, directory: Path | None, *, belt: Callable[[], float | None],
                 length_m: float, width_m: float, min_kph: float = 0.5, step_kph: float = 0.1,
                 offload: Callable[[], float | None] | None = None,
                 history: Callable[[], list[dict[str, Any]]] | None = None,
                 auto: bool = True) -> None:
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
        self._gap_since: float | None = None       # when the deck last went empty
        self._after_flight = False                 # this foot landed after a flight phase
        self._stance_y: deque[float] = deque(maxlen=60)   # centre of pressure through this stance
        self._last_stance_y: float | None = None   # its mean over the stance before the flight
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

        self._want: float | None = None
        self._want_key: tuple[Any, ...] | None = None
        self._verdict: str | None = None          # "matched", "faster", "slower"
        self._stays: dict[float, float] = {}      # belt speed -> how much faster the walker wanted
        #: Automatic.
        self.auto = auto
        self.paused = False
        self._auto_since = 0.0
        self._auto_at = -1e9
        self._auto_target: float | None = None
        self._exact: float | None = None           # the controller's exact belt speed, km/h
        self._auto_rate = 0.0                      # km/h per second, last tick
        self._auto_pos: float | None = None        # the walker's position from home, last tick, m
        self._start_kph: float | None = None       # the belt when the test began, km/h
        self._reversals: deque[float] = deque()    # when the belt's direction reversed
        self._last_dir = 0
        self._belt_log: deque[tuple[float, float]] = deque()
        self.auto_changes: list[dict[str, Any]] = []
        self.hand_changes: list[dict[str, Any]] = []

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
        if self._belt_kph is not None and (not self._belt_log or t - self._belt_log[-1][0] >= 0.5):
            self._belt_log.append((t, self._belt_kph))
            while self._belt_log and self._belt_log[0][0] < t - max(AUTO_STEADY_S, AUTO_HUNT_S) - 5:
                self._belt_log.popleft()
        if self.state == "warmup":
            self._warm_loads.append((t, total))
            while self._warm_loads and self._warm_loads[0][0] < t - HOME_FROM_S:
                self._warm_loads.popleft()
        self._advance(t)

        if x is None or y is None:
            if self._gap_since is None:
                self._gap_since = t
            self._prev_xy = None
            return
        if self._gap_since is not None:
            # Off the deck briefly between two feet is running; longer is a real gap.
            flight = t - self._gap_since <= MAX_FLIGHT_S and self._last_foot is not None
            self._gap_since = None
            if flight:
                self._after_flight = True
                self._last_stance_y = statistics.fmean(self._stance_y) if self._stance_y else None
            else:
                self._gap = True
                self._last_foot = None
            self._stance_y.clear()                 # a new stance starts with this landing
        self._stance_y.append(y)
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
            if self._belt_kph is None or kph is None:
                self._auto_since = t                # started or stopped: start the window again
                self._belt_log.clear()
                self._auto_target = None
                self._exact = None
            self._belt_kph = kph
            self._changed_at = t
            if not self.auto:
                self._matched_since = None
            if self.state == "warmup" and self._warmup_kph is not None and kph is not None \
                    and abs(kph - self._warmup_kph) >= 0.05:
                # The warm-up is at one speed: a change starts it again.
                self._walk_s = 0.0
                self._warm_loads.clear()
                self._restart_t = t
            if self.state == "warmup" and kph is not None:
                self._warmup_kph = kph
            # A result, once found, stays: the belt slowing to a stop, or a
            # speed set by hand afterwards, does not take it back.

    def _on_foot(self, t: float, y: float) -> None:
        self._last_step_t = t
        prev = self._last_foot
        self._last_foot = (t, y)
        if prev is None or self._belt_kph is None:
            return
        t0, y0 = prev
        step_s = t - t0
        cross, self._cross_y = self._cross_y, None
        if self._after_flight:
            # Running: the load never crosses between lanes, it lands in the
            # other one. Where the runner is: the centre of pressure over the
            # whole stance before (heel to toe, so under the body), not the
            # landing, which is out in front.
            self._after_flight = False
            if cross is None:
                cross = self._last_stance_y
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
                self._start_kph = self._belt_kph
                self.state = "finding"
        if self.state in ("finding", "found"):
            self._judge(t)

    def _window(self, t: float) -> list[dict[str, Any]]:
        if self.auto:
            # The belt moves in small steps all the time; only a start or a
            # resume needs the walker to settle first.
            since = max(self._auto_since + AUTO_SETTLE_S, self._home_t or 0.0)
        else:
            since = max(self._changed_at + SETTLE_S, self._home_t or 0.0)
        out: list[dict[str, Any]] = []
        for s in reversed(self.steps):
            if s["_t"] < since or len(out) >= WINDOW_STEPS:
                break
            out.append(s)
        return out[::-1]

    def _window_long(self, t: float) -> list[dict[str, Any]]:
        """Automatic: the last AUTO_SLOPE_STEPS settled steps (those of the start included)."""
        since = self._auto_since + AUTO_SETTLE_S
        out: list[dict[str, Any]] = []
        for s in reversed(self.steps):
            if s["_t"] < since or len(out) >= AUTO_SLOPE_STEPS:
                break
            out.append(s)
        return out[::-1]

    def _estimate(self, window: list[dict[str, Any]]) -> float | None:
        """What the walker would like, km/h: the belt plus how far they are pulling.

        Each step against the belt speed it was taken at, and the median of
        them, so a push or a lean in one or two steps does not move it."""
        if self._belt_kph is None or self.home_m is None or len(window) < MIN_STEPS:
            return None
        return statistics.median(
            s["belt_kph"] + 3.6 * (s["drift_m_s"] + GP_PER_S * (s["pos_m"] - self.home_m)) for s in window)

    def _blocked(self, t: float) -> bool:
        """Rails and missing steps make the steps themselves wrong: nothing is
        suggested or concluded through them. Drifting back is only a nudge."""
        w = self._warning(t)
        return w is not None and w["kind"] in ("rails", "no_steps")

    def _update_want(self, t: float) -> None:
        """The estimate and the verdict, again only when a step or the belt changed."""
        key = (len(self.steps), self._belt_kph, self._changed_at, self._auto_since, self._home_t)
        if key == self._want_key:
            return
        self._want_key = key
        window = self._window(t)
        self._want = self._estimate(window)
        if self._want is None or self._belt_kph is None:
            self._verdict = None
            return
        diff = self._want - self._belt_kph
        if self._want > SPEED_LIMIT_KPH and self._belt_kph >= SPEED_LIMIT_KPH - 0.05:
            diff = 0.0                                  # as fast as this test goes
        enter, leave = (AUTO_MATCH_KPH, AUTO_MATCH_EXIT_KPH) if self.auto else (MATCH_KPH, MATCH_EXIT_KPH)
        limit = leave if self._verdict == "matched" else enter
        self._verdict = "matched" if abs(diff) < limit else "faster" if diff > 0 else "slower"
        if not self.auto:
            self._stays[snap(self._belt_kph, 0.05)] = diff

    def _judge(self, t: float) -> None:
        self._update_want(t)
        if self._blocked(t):
            self._matched_since = None
            return
        want, belt = self._want, self._belt_kph
        if want is None or belt is None:
            return
        at_limit = want > SPEED_LIMIT_KPH and belt >= SPEED_LIMIT_KPH - 0.05
        if self._verdict != "matched":
            self._matched_since = None
        elif self._matched_since is None:
            self._matched_since = t
        if self.state != "finding":
            return
        if self.auto:
            if self.paused:
                return
            capped = (belt >= SPEED_LIMIT_KPH - 0.05 and self._auto_pos is not None
                      and self._auto_pos > AUTO_ZONE_FRONT_M)         # at the ceiling, still ahead
            steady = self._steady_kph(t, self._steady_needed(), AUTO_STEADY_KPH)
            home = self._auto_pos is not None and -AUTO_ZONE_BACK_M <= self._auto_pos <= AUTO_ZONE_FRONT_M
            if steady is not None and (home or capped):
                self._found(t, SPEED_LIMIT_KPH if capped else snap(steady, self.step_kph), want, capped,
                            "steady")
                return
            hunt = self._steady_kph(t, AUTO_HUNT_S, AUTO_HUNT_KPH)
            if hunt is not None and len(self._reversals) >= 3:
                self._found(t, snap(hunt, self.step_kph), want, False, "hunted")
            return
        if self._matched_since is not None and t - self._matched_since >= MATCH_S:
            self._found(t, SPEED_LIMIT_KPH if at_limit else snap(belt, self.step_kph), want, at_limit, "held")
            return
        bracket = self._bracket()
        if bracket is not None:
            self._found(t, snap(bracket, self.step_kph), want, False, "bracketed")

    def _bracket(self) -> float | None:
        """A speed where the walker wanted faster and one just above where they
        wanted slower: the answer is where the two cross."""
        best: float | None = None
        for a, da in self._stays.items():
            if da < MATCH_KPH:
                continue
            for b, db in self._stays.items():
                if a < b <= a + BRACKET_KPH + 1e-9 and db <= -MATCH_KPH:
                    cross = a + (b - a) * da / (da - db)
                    if best is None or cross < best:
                        best = cross
        return best

    def _at_start(self) -> bool:
        """The belt is still at the speed the test began at."""
        return (self._start_kph is not None and self._belt_kph is not None
                and self._belt_kph <= self._start_kph + 0.05)

    def _steady_needed(self) -> float:
        return AUTO_STEADY_AT_START_S if self._at_start() else AUTO_STEADY_S

    def _steady_kph(self, t: float, span_s: float, band_kph: float) -> float | None:
        """Automatic: the belt's mean speed, if it has stayed within band_kph for span_s."""
        since = max(self._auto_since, self._home_t or 0.0)
        if t - since < span_s or not self._belt_log or self._belt_log[0][0] > t - span_s + 1:
            return None
        recent = [v for at, v in self._belt_log if at >= t - span_s]
        if not recent or max(recent) - min(recent) > band_kph + 1e-9:
            return None
        return statistics.fmean(recent)

    def _found(self, t: float, kph: float, want: float, capped: bool, how: str) -> None:
        self.state = "found"
        self.result = {"kph": kph, "capped": capped,
                       "estimate_kph": round(min(want, SPEED_LIMIT_KPH), 2),
                       "offload_percent": self._offload(),
                       "found_at_s": round(t - (self._t0 or t), 1),
                       "how": how}

    def _warning(self, t: float) -> dict[str, str] | None:
        if self._belt_kph is not None and self._last_step_t is not None \
                and t - self._last_step_t > NO_STEPS_S:
            return {"kind": "no_steps", "text": "No steps seen for a few seconds.",
                    "todo": "Check the walker is stepping on the deck."}
        if self._belt_kph is None:
            return None                         # standing still says nothing about walking
        if self._ref_load:
            off = self._offload()
            if off is not None and self._ref_offload is not None \
                    and abs(off - self._ref_offload) > OFFLOAD_CHANGE_PCT:
                # The offload changed: what the deck should carry changed with it.
                loads = [v for _, v in self._loads if v >= MIN_LOAD_KG]
                if len(loads) > 50:
                    self._ref_load = statistics.median(loads)
                    self._ref_offload = off
            # On the deck only: running leaves it empty between feet, which is not the rails.
            loads = [v for _, v in self._loads if v >= MIN_LOAD_KG]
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
        if self.auto or self.state not in ("finding", "found") or self._now is None or self._belt_kph is None:
            return None
        if self._blocked(self._now):
            return None
        self._update_want(self._now)
        want = self._want
        if want is None or self._verdict in (None, "matched"):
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

    # ---- automatic -------------------------------------------------------------

    def auto_command(self) -> float | None:
        """Automatic: the speed to send the belt now, or None to leave it.

        A damped controller: the belt accelerates by where the walker is and
        how fast they move over the deck, from an exact speed kept here and
        sent each time it reaches the next step of the belt's grid. Nothing
        while paused, before the warm-up is over, once the result is in, while
        the belt is stopped, through rails or missing steps; never faster while
        near the back."""
        t, belt = self._now, self._belt_kph
        if not self.auto or self.paused or self.state != "finding" or t is None or belt is None:
            self._auto_rate = 0.0
            return None
        dt = t - self._auto_at
        if dt < AUTO_EVERY_S:
            return None
        self._auto_at = t
        dt = min(dt, 2 * AUTO_EVERY_S)
        if self._exact is None or abs(self._exact - belt) > 0.5:
            self._exact = belt                      # start from the belt (or catch up with it)
        warning = self._warning(t)
        if warning is not None and warning["kind"] in ("rails", "no_steps"):
            self._auto_rate = 0.0
            return None
        recent = self._window_long(t)
        if len(recent) < AUTO_SLOPE_STEPS or self.home_m is None:
            self._auto_rate = 0.0
            return None
        pos = statistics.median(s["pos_m"] for s in recent[-AUTO_WINDOW_STEPS:]) - self.home_m
        drift = _slope([s["_t"] for s in recent], [s["pos_m"] for s in recent])
        self._auto_pos = pos
        while self._reversals and self._reversals[0] < t - AUTO_REVERSAL_WINDOW_S:
            self._reversals.popleft()
        scale = max(0.25, 0.5 ** (len(self._reversals) // AUTO_REVERSALS_HALVE))
        beyond = pos - max(-AUTO_ZONE_BACK_M, min(AUTO_ZONE_FRONT_M, pos))   # 0 inside the zone
        if beyond == 0:
            rate = 0.0                                                  # in the zone: keep the speed
        elif beyond > 0:
            # Ahead: speed up, gently, less after each reversal.
            rate = 3.6 * scale * (AUTO_KP * beyond + AUTO_KD * drift)   # km/h per second
            rate = max(0.0, min(AUTO_MAX_RATE_KPH_S, rate))             # coming back on their own: wait
        else:
            # Behind: slow down, harder, and keep at it (easing as they come
            # forward) until they are back in the zone. Never faster while behind.
            rate = 3.6 * (AUTO_KP_SLOW * beyond + AUTO_KD_SLOW * drift)
            rate = max(-AUTO_MAX_RATE_DOWN_KPH_S, min(0.0, rate))
        if rate > 0 and ((warning is not None and warning["kind"] == "back")
                         or self._exact >= SPEED_LIMIT_KPH):
            rate = 0.0
        self._auto_rate = rate
        self._exact = min(SPEED_LIMIT_KPH, max(self.min_kph, self._exact + rate * dt))
        sent = self._auto_target if self._auto_target is not None else snap(belt, self.step_kph)
        # Up one step of the belt's grid at a time, down up to two; the exact
        # speed never runs ahead of what was sent.
        self._exact = min(sent + self.step_kph, max(sent - 2 * self.step_kph, self._exact))
        target = min(SPEED_LIMIT_KPH, max(self.min_kph, snap(self._exact, self.step_kph)))
        if abs(target - sent) < self.step_kph / 2:
            return None
        return target

    def record_auto(self, kph: float) -> None:
        """The belt was sent kph by the automatic control."""
        prev = self._auto_target if self._auto_target is not None else self._belt_kph
        if prev is not None and abs(kph - prev) >= 0.05:
            direction = 1 if kph > prev else -1
            if self._last_dir and direction != self._last_dir:
                self._reversals.append(self._now or 0.0)
            self._last_dir = direction
        self._auto_target = kph
        self.auto_changes.append({"t": round((self._now or 0) - (self._t0 or 0), 1), "kph": kph,
                                  "from_kph": self._belt_kph})

    def hand_change(self) -> None:
        """Somebody changed the speed by hand: automatic pauses until resumed."""
        self.hand_changes.append({"t": round((self._now or 0) - (self._t0 or 0), 1)})
        if self.auto:
            self.paused = True
            self._auto_target = None
            self._exact = None

    def set_auto(self, on: bool) -> None:
        """Automatic on (also resumes after a pause), or suggestions only."""
        self.auto = on
        self.paused = False
        self._auto_target = None
        self._exact = None
        self._reversals.clear()
        self._last_dir = 0
        self._auto_since = self._now or 0.0
        self._changed_at = self._now or 0.0
        self._matched_since = None
        self._belt_log.clear()
        self._want_key = None
        if self.state == "found":
            self.state = "finding"
            self.result = None

    # ---- reading ---------------------------------------------------------------

    def live(self) -> dict[str, Any]:
        t = self._now or 0.0
        window = self._window(t) if self.state in ("finding", "found") else []
        if self.state in ("finding", "found"):
            self._update_want(t)
        want = self._want if self.state in ("finding", "found") else None
        settle_from, settle_s = ((self._auto_since, AUTO_SETTLE_S) if self.auto
                                 else (self._changed_at, SETTLE_S))
        settling = (self.state in ("finding", "found") and self._belt_kph is not None
                    and t < settle_from + settle_s)
        steady_from = max(self._auto_since, self._home_t or 0.0)
        action = None
        if self.auto and self.state == "finding" and not settling and self._verdict is not None:
            r = self._auto_rate
            action = "faster" if r > 0.01 else "slower" if r < -0.01 else "holding"
        warning = self._warning(t) if self.state in ("finding", "found", "warmup") else None
        history = self._history()
        return {
            "state": self.state,
            "limit_kph": SPEED_LIMIT_KPH,
            "auto": self.auto,
            "paused": self.paused,
            "action": action,
            "pos_m": (round(self._live_pos(), 3) if self._live_pos() is not None else None),
            "zone_back_m": AUTO_ZONE_BACK_M,
            "zone_front_m": AUTO_ZONE_FRONT_M,
            "at_start": self.auto and self.state == "finding" and self._at_start(),
            "belt_kph": round(self._belt_kph, 2) if self._belt_kph is not None else None,
            "warmup_s": WARMUP_S,
            "steps": len(self.steps),
            "warmup_left_s": (round(max(0.0, WARMUP_S - self._walk_s), 0)
                              if self.state in ("waiting", "warmup") else 0),
            "warmup_restarted": self._restart_t is not None and t - self._restart_t < 8.0,
            "settling": settling,
            "measured_steps": len(window),
            "needed_steps": MIN_STEPS,
            "wants_kph": round(want, 1) if want is not None else None,
            "suggestion": self.suggestion(),
            "matched_s": (round(t - self._matched_since, 0)
                          if self._matched_since is not None and not self.auto else None),
            "match_needed_s": MATCH_S,
            "steady_s": (round(min(self._steady_needed(), t - max(steady_from, self._last_move_at())), 0)
                         if self.auto and self.state == "finding" and self._belt_kph is not None else None),
            "steady_needed_s": self._steady_needed(),
            "result": self.result,
            "warning": warning,
            "last": history[-1] if history else None,
            "saved": self.saved,
        }

    def _live_pos(self) -> float | None:
        """Where the walker is from the middle, m: the median of the last few steps."""
        recent = [s["pos_m"] for s in self.steps[-AUTO_WINDOW_STEPS:]
                  if self._now is not None and s["_t"] > self._now - 4.0]
        if len(recent) < 2:
            return None
        return statistics.median(recent) - HOME_M

    def _last_move_at(self) -> float:
        """When the belt last moved further than the steady band allows."""
        log = list(self._belt_log)
        if not log:
            return self._now or 0.0
        hi = lo = log[-1][1]
        for at, v in reversed(log):
            hi, lo = max(hi, v), min(lo, v)
            if hi - lo > AUTO_STEADY_KPH + 1e-9:
                return at
        return log[0][0]

    def record(self, cancelled: bool = False) -> dict[str, Any]:
        return {
            "version": VERSION,
            "kind": "pace-test",
            "started_at": self.started_at,
            "ended_at": dt.datetime.now(dt.UTC).isoformat(timespec="seconds"),
            "status": "cancelled" if cancelled else "complete" if self.result else "incomplete",
            "mode": "automatic" if self.auto else "suggestions",
            "result": self.result,
            "home_m": self.home_m,
            "warmup_pos_m": self.warmup_pos_m,
            "applies": self.applies,
            "auto_changes": self.auto_changes,
            "hand_changes": self.hand_changes,
            "steps": [{k: v for k, v in s.items() if not k.startswith("_")} for s in self.steps],
            "settings": {"limit_kph": SPEED_LIMIT_KPH, "warmup_s": WARMUP_S, "settle_s": SETTLE_S,
                         "window_steps": WINDOW_STEPS, "gp_per_s": GP_PER_S, "match_kph": MATCH_KPH,
                         "match_exit_kph": MATCH_EXIT_KPH, "match_s": MATCH_S,
                         "auto_every_s": AUTO_EVERY_S, "auto_kp": AUTO_KP, "auto_kd": AUTO_KD,
                         "auto_max_rate_kph_s": AUTO_MAX_RATE_KPH_S, "auto_window_steps": AUTO_WINDOW_STEPS,
                         "auto_slope_steps": AUTO_SLOPE_STEPS, "auto_zone_back_m": AUTO_ZONE_BACK_M,
                         "auto_zone_front_m": AUTO_ZONE_FRONT_M, "auto_kp_slow": AUTO_KP_SLOW,
                         "auto_kd_slow": AUTO_KD_SLOW,
                         "auto_max_rate_down_kph_s": AUTO_MAX_RATE_DOWN_KPH_S,
                         "auto_steady_at_start_s": AUTO_STEADY_AT_START_S,
                         "auto_steady_s": AUTO_STEADY_S, "auto_hunt_s": AUTO_HUNT_S},
        }

    def stop(self, cancelled: bool = False) -> dict[str, Any]:
        """Saves what there is. A test that never settled is kept, marked
        incomplete; a cancelled one is kept for tuning, marked cancelled, and
        never counts as a result."""
        if self.directory is not None and not self.saved:
            path = self.directory / FILE_NAME
            path.write_text(json.dumps(self.record(cancelled), indent=1), encoding="utf-8")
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


def _slope(xs: list[float], ys: list[float]) -> float:
    """Least-squares slope of ys against xs."""
    mx, my = statistics.fmean(xs), statistics.fmean(ys)
    den = sum((x - mx) ** 2 for x in xs)
    return 0.0 if den <= 0 else sum((x - mx) * (y - my) for x, y in zip(xs, ys, strict=True)) / den


def _pct(sorted_values: list[float], q: float) -> float:
    pos = q * (len(sorted_values) - 1)
    i = int(pos)
    j = min(i + 1, len(sorted_values) - 1)
    return sorted_values[i] + (sorted_values[j] - sorted_values[i]) * (pos - i)
