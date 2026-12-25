"""A treadmill walker for the simulator, with every gait quantity set directly.

The same model the COP tests use (tests/cop_synth.Walker), made endless and
adjustable while it runs, so the simulator can draw a real butterfly and a
COP test on it has known answers:

* where each foot lands sideways, with per-step scatter (crossing wander);
* how far each foot's pressure point rolls heel to toe (the gait line);
* how much load each leg takes;
* how long both feet are down, or, negative, how long neither is (jogging).

Positions are deck coordinates in metres from the centre: x to the right,
y toward the front. The belt carries a planted foot backwards.
"""

from __future__ import annotations

import math
import random
import threading
from dataclasses import asdict, dataclass, fields
from typing import Any

#: How hard a walker with a preferred speed is drawn back to their usual spot, 1/s.
WALKER_SPRING_PER_S = 1.5

#: Mean of the stance force profile over a stance (see _profile): 1.88 / pi.
PROFILE_MEAN = 1.88 / math.pi


def _profile(u: float) -> float:
    """Vertical force through one stance: the double hump, zero at both ends."""
    return math.sin(math.pi * u) * (1.0 + 0.18 * math.cos(2 * math.pi * u))


@dataclass
class GaitParams:
    body_weight_kg: float = 60.0
    cadence_spm: float = 100.0
    belt_kph: float = 3.0
    left_load: float = 1.0          # relative load each leg takes
    right_load: float = 1.0
    left_roll_m: float = 0.20       # heel-to-toe travel of each foot's COP
    right_roll_m: float = 0.20
    step_width_m: float = 0.14      # lane to lane
    wander_m: float = 0.0           # SD of sideways foot placement, per step
    double_support: float = 0.20    # fraction of a step both feet are down; < 0 = flight
    #: The speed this walker would choose, km/h. 0: keeps pace with any belt.
    #: Otherwise a belt slower than this pushes them forward on the deck, a
    #: faster one carries them back, until they settle where the two balance.
    preferred_kph: float = 0.0
    #: How a real walker answers the belt, for testing self-pacing: they take
    #: this long to change their own speed (0: at once)...
    walker_lag_s: float = 0.0
    #: ...partly match whatever the belt does (0: not at all, 1: entirely)...
    walker_follow: float = 0.0
    #: ...and are drawn back to their usual spot this hard, 1/s.
    walker_spring_per_s: float = WALKER_SPRING_PER_S

    def update(self, **changes: Any) -> None:
        names = {f.name for f in fields(self)}
        for key, value in changes.items():
            if key in names and value is not None:
                setattr(self, key, float(value))
        self.cadence_spm = min(200.0, max(30.0, self.cadence_spm))
        self.double_support = min(0.5, max(-0.4, self.double_support))
        self.belt_kph = max(0.0, self.belt_kph)


class GaitModel:
    def __init__(self, params: GaitParams | None = None, seed: int = 1) -> None:
        self.params = params or GaitParams()
        self._rng = random.Random(seed)
        self._lock = threading.Lock()
        # (start_s, stance_s, side, x_m, load_kg_scale, roll_m, belt_m_s, pos_m)
        self._steps: list[tuple[float, float, str, float, float, float, float, float]] = []
        self._next_start = 0.0
        self._next_side = "L"
        #: Where this walker is on the deck, fore-aft from home, m.
        self._pos = 0.0
        #: The walker's own speed over the ground, m/s, when it lags.
        self._walker_v: float | None = None

    def set(self, **changes: Any) -> dict[str, Any]:
        with self._lock:
            self.params.update(**changes)
            return asdict(self.params)

    def snapshot(self) -> dict[str, Any]:
        return asdict(self.params)

    def _extend(self, until: float) -> None:
        p = self.params
        while self._next_start <= until:
            side = self._next_side
            step = 60.0 / p.cadence_spm
            ds = p.double_support
            stance = step * (1 + ds)
            lane = (-1 if side == "L" else 1) * p.step_width_m / 2
            x = lane + (self._rng.gauss(0, p.wander_m) if p.wander_m > 0 else 0.0)
            load = p.left_load if side == "L" else p.right_load
            mean_load = (p.left_load + p.right_load) / 2 or 1.0
            # Scaled so the average total over a stride is body weight.
            scale = p.body_weight_kg * load / (mean_load * PROFILE_MEAN * (1 + ds))
            roll = p.left_roll_m if side == "L" else p.right_roll_m
            belt = p.belt_kph / 3.6
            if p.preferred_kph > 0:
                # People walk at the speed they like, eased back the further
                # ahead of their usual spot they get: a belt that is too slow
                # leaves them standing forward, one too fast further back.
                pref = p.preferred_kph / 3.6
                wanted = ((1 - p.walker_follow) * pref + p.walker_follow * belt
                          - p.walker_spring_per_s * self._pos)
                if p.walker_lag_s > 0:
                    if self._walker_v is None:
                        self._walker_v = belt
                    self._walker_v += (wanted - self._walker_v) * min(1.0, step / p.walker_lag_s)
                    walker = self._walker_v
                else:
                    walker = wanted
                self._pos = max(-0.25, min(0.25, self._pos + (walker - belt) * step))
            else:
                self._pos = 0.0
            self._steps.append((self._next_start, stance, side, x, scale, roll, belt, self._pos))
            self._next_start += step
            self._next_side = "R" if side == "L" else "L"

    def at(self, t: float) -> tuple[float, float, float]:
        """Total load (kg) and COP (x, y in m) at time t (s, increasing)."""
        with self._lock:
            self._extend(t + 1.0)
            while self._steps and self._steps[0][0] + self._steps[0][1] < t - 1.0:
                self._steps.pop(0)
            f_sum = fx = fy = 0.0
            for start, stance, _side, x, scale, roll, belt, pos in self._steps:
                u = (t - start) / stance
                if not 0.0 < u < 1.0:
                    continue
                f = _profile(u) * scale
                # Lands in front, carried back by the belt, rolls heel to toe.
                y = pos + belt * stance / 2 - belt * (t - start) + roll * (u - 0.5)
                f_sum += f
                fx += f * x
                fy += f * y
        if f_sum <= 1e-9:
            return 0.0, 0.0, 0.0
        return f_sum, fx / f_sum, fy / f_sum
