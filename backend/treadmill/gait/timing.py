"""Stance, swing and support times for each foot, from the per-foot split.

The decomposer (decompose.py) labels every instant: left foot alone, right foot
alone, both feet down, neither (running), or unresolved. A foot is on the deck
whenever it is alone or both are down, so:

* **Stance** of a foot: from the moment it is first on the deck (the start of
  the hand-over onto it: initial contact) to the moment it leaves (the end of
  the hand-over away from it: toe-off). Double support + single support +
  double support.
* **Swing**: from that toe-off to the same foot's next contact.
* **Stride**: contact to the next contact of the same foot. Stance % is
  stance / stride (about 60% in healthy walking).
* **Single support**: the time the foot carries the patient alone.
* **Double support %**: time with both feet down in the stride, over the stride
  (about 20% in healthy walking; more is a sign of caution or instability).

The double-support boundaries are where the decomposer's hysteresis puts them
(ENTER / EXIT there), tuned so that walking reads close to the expected 20%.
Not yet compared against a reference such as high-speed video: until it is,
read left against right, and one session against the next, before reading the
absolute values.

A stride with any unresolved moment in it, or outside the plausible ranges
below, is dropped, never estimated.
"""

from __future__ import annotations

import statistics
from collections import deque
from dataclasses import asdict, dataclass
from typing import Any

#: Plausible ranges, s. Outside them a stance or stride is a detection error or a pause.
MIN_STANCE_S, MAX_STANCE_S = 0.15, 3.0
MIN_STRIDE_S, MAX_STRIDE_S = 0.4, 4.0
#: The live figures are medians of this many recent strides per foot ...
#: Three: one odd stride is outvoted, and a change of pace shows within two
#: strides. Eight made the Gait tab lag 10 s behind (24 Dec 2026). The session
#: summary uses every stride.
ROLLING = 3
#: ... shown once each foot has this many ...
MIN_TO_SHOW = 2
#: ... and only while the last one is this recent, s.
STALE_S = 10.0

LEFT, RIGHT, DOUBLE, FLIGHT = "left", "right", "double", "flight"


@dataclass(frozen=True)
class Stride:
    side: str               # the foot whose stance this is
    contact_t: float        # its initial contact, s from the session start
    stance_s: float
    swing_s: float
    stride_s: float
    single_support_s: float
    double_support_s: float  # both feet down, anywhere in this stride
    running: bool            # a flight phase in this stride

    @property
    def stance_pct(self) -> float:
        return 100 * self.stance_s / self.stride_s

    @property
    def double_support_pct(self) -> float:
        return 100 * self.double_support_s / self.stride_s


class _Foot:
    """One foot's stance in progress, and the last complete one."""

    def __init__(self) -> None:
        self.on = False
        self.contact_t: float | None = None
        self.single_s = 0.0
        self.alone = False                 # carried the patient alone at some point
        self.clean = False                 # began from a clean swing
        # The last finished stance, waiting for the next contact to close its stride.
        self.last: tuple[float, float, float, float, float] | None = None
        # (contact_t, toe_off_t, single_s, double_cum_at_contact, unresolved_cum_at_contact)


class GaitTiming:
    """Feed it the decomposer's settled samples in time order."""

    def __init__(self) -> None:
        self._phase: str | None = None
        self._since = 0.0
        self._t = 0.0
        self._double_cum = 0.0
        self._flight_cum = 0.0
        self._unresolved_cum = 0.0
        self._feet = {LEFT: _Foot(), RIGHT: _Foot()}
        self.strides: list[Stride] = []
        self._recent: dict[str, deque[Stride]] = {LEFT: deque(maxlen=ROLLING), RIGHT: deque(maxlen=ROLLING)}
        # Where the running totals stood at each foot's last contact.
        self._marks: dict[str, tuple[float, float]] = {}
        self._flight_at: dict[str, float] = {}

    def restart(self) -> None:
        """A new speed or offload changes the timing: the live figures start again."""
        for d in self._recent.values():
            d.clear()

    def on_sample(self, t: float, phase: str) -> None:
        if self._phase is None:
            self._phase, self._since, self._t = phase, t, t
            return
        dt = max(0.0, t - self._t)
        # Time spent in the phase just ended, since the last sample.
        if self._phase == DOUBLE:
            self._double_cum += dt
        elif self._phase == FLIGHT:
            self._flight_cum += dt
        elif self._phase not in (LEFT, RIGHT):
            self._unresolved_cum += dt
        else:
            self._feet[self._phase].single_s += dt
        self._t = t
        if phase == self._phase:
            return
        previous, self._phase, self._since = self._phase, phase, t
        for side, foot in self._feet.items():
            was_on = previous in (side, DOUBLE)
            now_on = phase in (side, DOUBLE)
            if not was_on and now_on:
                self._contact(side, foot, t, clean=previous in (LEFT, RIGHT, FLIGHT))
            elif was_on and not now_on:
                self._toe_off(foot, t, clean=phase in (LEFT, RIGHT, FLIGHT))
            if phase == side:
                foot.alone = True
        if phase not in (LEFT, RIGHT, DOUBLE, FLIGHT):
            # Unresolved: nothing either side of it can be trusted.
            for foot in self._feet.values():
                foot.on, foot.last = False, None

    def _contact(self, side: str, foot: _Foot, t: float, *, clean: bool) -> None:
        if foot.last is not None and clean:
            c0, to, single, dbl0, unr0 = foot.last
            stride = t - c0
            stance = to - c0
            if (self._unresolved_cum == unr0 and MIN_STRIDE_S <= stride <= MAX_STRIDE_S
                    and MIN_STANCE_S <= stance <= MAX_STANCE_S and stance < stride):
                s = Stride(side=side, contact_t=round(c0, 3), stance_s=stance, swing_s=t - to,
                           stride_s=stride, single_support_s=single,
                           double_support_s=self._double_cum - dbl0,
                           running=self._flight_cum > self._flight_at.get(side, self._flight_cum))
                self.strides.append(s)
                self._recent[side].append(s)
        foot.on, foot.contact_t, foot.single_s, foot.alone, foot.clean = True, t, 0.0, False, clean
        foot.last = None
        self._marks[side] = (self._double_cum, self._unresolved_cum)
        self._flight_at[side] = self._flight_cum

    def _toe_off(self, foot: _Foot, t: float, *, clean: bool) -> None:
        if foot.on and foot.clean and clean and foot.alone and foot.contact_t is not None:
            side = LEFT if foot is self._feet[LEFT] else RIGHT
            dbl0, unr0 = self._marks.get(side, (self._double_cum, self._unresolved_cum))
            foot.last = (foot.contact_t, t, foot.single_s, dbl0, unr0)
        else:
            foot.last = None
        foot.on = False

    # ---- what the screen and the report read ------------------------------------

    def live(self, unavailable_reason: str | None = None) -> dict[str, Any]:
        recent = {side: [x for x in d if self._t - x.contact_t <= STALE_S + x.stride_s]
                  for side, d in self._recent.items()}
        ready = all(len(v) >= MIN_TO_SHOW for v in recent.values())
        out: dict[str, Any] = {"available": ready, "reason": None}
        if not ready:
            out["reason"] = unavailable_reason or (
                "Waiting for clear steps on both feet" if self.strides
                else "Waiting for walking with one foot clearly in the air at a time")
            return out
        out |= _figures(recent[LEFT], recent[RIGHT])
        return out

    def summary(self) -> dict[str, Any]:
        # Walking strides, unless the session was all running.
        walk = [s for s in self.strides if not s.running]
        use = walk if len(walk) >= 2 * MIN_TO_SHOW else self.strides
        left = [s for s in use if s.side == LEFT]
        right = [s for s in use if s.side == RIGHT]
        if len(left) < MIN_TO_SHOW or len(right) < MIN_TO_SHOW:
            return {"available": False, "strides": len(self.strides),
                    "reason": "Too few clear strides on both feet"}
        return {"available": True, "strides": len(use),
                "running_strides": len(self.strides) - len(walk),
                **_figures(left, right), "validated": False}

    def rows(self) -> list[dict[str, Any]]:
        return [asdict(s) for s in self.strides]


def _figures(left: list[Stride], right: list[Stride]) -> dict[str, Any]:
    def foot(xs: list[Stride]) -> dict[str, Any]:
        return {
            "stance_s": round(statistics.median(s.stance_s for s in xs), 3),
            "swing_s": round(statistics.median(s.swing_s for s in xs), 3),
            "single_support_s": round(statistics.median(s.single_support_s for s in xs), 3),
            "stride_s": round(statistics.median(s.stride_s for s in xs), 3),
            "stance_pct": round(statistics.median(s.stance_pct for s in xs), 1),
            "n": len(xs),
        }
    lf, rf = foot(left), foot(right)
    out: dict[str, Any] = {
        "left": lf, "right": rf,
        "double_support_pct": round(statistics.median(s.double_support_pct for s in left + right), 1),
        "running": sum(s.running for s in left + right) > (len(left) + len(right)) / 2,
    }
    for key, name in (("stance_s", "stance"), ("single_support_s", "single_support"), ("swing_s", "swing")):
        a, b = lf[key], rf[key]
        if a > 0 and b > 0:
            out[f"{name}_ratio"] = round(max(a, b) / min(a, b), 3)
            out[f"{name}_shorter"] = "left" if a < b else "right" if b < a else None
    return out
