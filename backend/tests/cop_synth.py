"""A treadmill walker with known answers, for testing the COP butterfly.

Unlike `test_decompose.walker`, this one is a continuous function of time, so
it can be sampled at any rate and with jittered timestamps -- the board's
real behaviour -- and every per-step quantity the analyser reports is set
directly:

* where each foot lands sideways (lane + per-step scatter), which is what
  makes the butterfly's crossing point wander;
* how far each foot's pressure point rolls (the gait line, per leg);
* how much load each leg takes (per-leg scale);
* how long both feet are down, or, negative, how long neither is (jogging);
* a walk-to-jog ramp, by giving double support as a function of step number.
"""

from __future__ import annotations

import math
import random
from collections.abc import Callable
from dataclasses import dataclass, field

DEFAULT_LENGTH_M = 0.77
DEFAULT_WIDTH_M = 0.48


def cells_for(total: float, copx: float, copy_: float, length_m: float, width_m: float) -> list[float]:
    """The four corner readings (TL, TR, BR, BL) for this load and position."""
    px = total * copx / (width_m / 2)
    py = total * copy_ / (length_m / 2)
    return [(total + py - px) / 4, (total + py + px) / 4,
            (total + px - py) / 4, (total - px - py) / 4]


def _profile(u: float) -> float:
    """Vertical force through one stance: the double hump, zero at both ends."""
    return math.sin(math.pi * u) * (1.0 + 0.18 * math.cos(2 * math.pi * u))


@dataclass
class Walker:
    seconds: float = 60.0
    bw: float = 70.0
    cadence: float = 100.0                # steps / min
    left_x: float = -0.07                 # lane centres, m (deck coordinates)
    right_x: float = 0.07
    shift_x: float = 0.0                  # where on the deck the patient walks
    shift_y: float = 0.0
    left_scale: float = 1.0               # load each leg takes, relative
    right_scale: float = 1.0
    left_roll: float = 0.20               # heel-to-toe travel of each foot's COP, m
    right_roll: float = 0.20
    belt_m_s: float = 0.83                # 3 km/h
    double_support: float | Callable[[int], float] = 0.20   # fraction of a step; <0 = flight
    lateral_sd: float = 0.0               # per-step scatter of foot placement, m
    lateral_sd_end: float | None = None   # if set, scatter ramps to this by the end
    seed: int = 1
    _steps: list[tuple[float, float, str, float, float]] = field(default_factory=list, init=False)

    def __post_init__(self) -> None:
        rng = random.Random(self.seed)
        step = 60.0 / self.cadence
        n = int(self.seconds / step) + 3
        for k in range(-1, n):
            side = "L" if k % 2 == 0 else "R"
            frac = max(0.0, min(1.0, k / max(1, n - 1)))
            sd = self.lateral_sd if self.lateral_sd_end is None else \
                self.lateral_sd + (self.lateral_sd_end - self.lateral_sd) * frac
            lane = self.left_x if side == "L" else self.right_x
            ds = self.double_support(k) if callable(self.double_support) else self.double_support
            stance = step * (1 + ds)
            self._steps.append((k * step, stance, side, lane + rng.gauss(0, sd), ds))
        self._norm = 1.0
        # Normalise so the mean total over whole strides is body weight.
        ts = [i / 200 for i in range(int(self.seconds * 200))]
        mean = sum(self._raw(ti)[0] for ti in ts) / max(1, len(ts))
        self._norm = self.bw / mean if mean > 0 else 1.0

    def _raw(self, ti: float) -> tuple[float, float, float]:
        f_sum = fx = fy = 0.0
        for start, stance, side, x, _ in self._steps:
            u = (ti - start) / stance
            if not 0.0 < u < 1.0:
                continue
            scale = self.left_scale if side == "L" else self.right_scale
            roll = self.left_roll if side == "L" else self.right_roll
            f = _profile(u) * self.bw * scale
            # Lands in front, carried back by the belt, rolls heel to toe.
            travel = self.belt_m_s * stance
            y = travel / 2 - self.belt_m_s * (ti - start) + roll * (u - 0.5)
            f_sum += f
            fx += f * x
            fy += f * y
        if f_sum <= 1e-9:
            return 0.0, 0.0, 0.0
        return f_sum, fx / f_sum, fy / f_sum

    def at(self, ti: float, length_m: float = DEFAULT_LENGTH_M,
           width_m: float = DEFAULT_WIDTH_M) -> list[float]:
        f, x, y = self._raw(ti)
        f *= self._norm
        if f <= 0:
            return [0.0] * 4
        return cells_for(f, x + self.shift_x, y + self.shift_y, length_m, width_m)

    def sample(self, rate_hz: float, *, jitter: float = 0.0, length_m: float = DEFAULT_LENGTH_M,
               width_m: float = DEFAULT_WIDTH_M, noise_kg: float = 0.0, offset_kg=(0, 0, 0, 0),
               drop: list[tuple[float, float]] | None = None, seed: int = 7):
        """Timestamps (s) and corner kg, as a board at `rate_hz` would deliver them."""
        rng = random.Random(seed)
        dt = 1.0 / rate_hz
        t, cells = [], []
        n = int(self.seconds * rate_hz)
        for i in range(n):
            ti = 10.0 + i * dt + (rng.uniform(-jitter, jitter) * dt if jitter else 0.0)
            if drop and any(a <= ti - 10.0 < b for a, b in drop):
                continue
            c = self.at(ti - 10.0, length_m, width_m)
            if noise_kg:
                c = [v + rng.gauss(0, noise_kg) for v in c]
            c = [v + o for v, o in zip(c, offset_kg, strict=False)]
            t.append(ti)
            cells.append(c)
        return t, cells

    # ---- ground truth -------------------------------------------------------------
