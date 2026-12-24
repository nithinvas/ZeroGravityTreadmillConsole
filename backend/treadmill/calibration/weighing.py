"""Live averaging for captures and for the weight display.

Mirrors the mobile app's `StabilityWindow` and weight screen: a 2 s rolling
window; a capture is allowed once it covers 1 s, even if the readings are still
moving (flagged, not refused); the weight is "stable" when its standard deviation
over the window is at most 0.5 kg.

Mains hum: the load-cell wiring picks up 50 Hz from the supply, measured at
0.67 kg standard deviation on the empty rig deck (24 Dec 2026), 94 % of it at
exactly 50 Hz. Judged sample by sample, that alone kept an empty deck from ever
reading "stable" and made the live figure jump by about a kilogram. So every
figure here is built from 100 ms block means first: 100 ms holds whole cycles of
both 50 Hz (5) and 60 Hz (6), so the hum averages to nothing inside each block,
while a person stepping on or shifting their weight still shows in full.
"""

from __future__ import annotations

import statistics
from collections import deque
from dataclasses import dataclass
from typing import Any

from treadmill.calibration.profile import CalibrationProfile
from treadmill.protocol.constants import CHANNEL_NAMES

WINDOW_US = 2_000_000
MIN_CAPTURE_US = 1_000_000
MIN_CAPTURE_SAMPLES = 8
#: A cell's spread of 100 ms block means above this marks a capture as
#: fluctuating. The empty rig deck measured 120-320 counts (24 Dec 2026, about
#: 8,700 counts/kg); raw samples, hum included, measured 1,800-10,000.
CAPTURE_MAX_STD_COUNTS = 500.0
STABLE_WEIGHT_MAX_STD_KG = 0.5
#: Whole cycles of both 50 Hz and 60 Hz mains, so a block's mean carries no hum.
BLOCK_US = 100_000
#: Once the weight is stable the figure shown holds still until the average
#: moves further than this from it. A 60.7 kg person standing still on the rig
#: (24 Dec 2026) moved the 2 s average over 0.10 kg -- body tremor and the
#: heartbeat, not the scale -- which flickered the last digit five times a second.
HOLD_BAND_KG = 0.3


@dataclass(frozen=True)
class Capture:
    means: tuple[float, float, float, float]
    stds: tuple[float, float, float, float]
    samples: int
    covered_s: float
    stable: bool

    def as_dict(self) -> dict[str, object]:
        return {
            "means": [round(m, 1) for m in self.means],
            "stds": [round(s, 1) for s in self.stds],
            "cells": list(CHANNEL_NAMES),
            "samples": self.samples,
            "covered_s": round(self.covered_s, 2),
            "stable": self.stable,
        }


class Weighing:
    """Fed every sample; answers capture requests and the live weight."""

    def __init__(self) -> None:
        self._samples: deque[tuple[int, tuple[int, int, int, int]]] = deque()
        self._held_kg: float | None = None

    def reset(self) -> None:
        self._samples.clear()
        self._held_kg = None

    def _hold(self, average_kg: float, stable: bool) -> float:
        """The weight to show: the average, held still while it only wobbles.

        Follows the average while it is settling, and jumps to it as soon as it
        moves beyond the band (someone stepped on or off), like a clinic scale.
        """
        held = self._held_kg
        if not stable or held is None or abs(average_kg - held) > HOLD_BAND_KG:
            held = round(average_kg, 1)
        self._held_kg = held
        return held

    def add(self, t_us: int, values: tuple[int, int, int, int]) -> None:
        self._samples.append((t_us, values))
        cutoff = t_us - WINDOW_US
        while self._samples and self._samples[0][0] <= cutoff:
            self._samples.popleft()

    @property
    def covered_us(self) -> int:
        if len(self._samples) < 2:
            return 0
        return self._samples[-1][0] - self._samples[0][0]

    @property
    def ready(self) -> bool:
        return len(self._samples) >= MIN_CAPTURE_SAMPLES and self.covered_us >= MIN_CAPTURE_US

    def _blocks(self) -> list[tuple[float, float, float, float]]:
        """Per-cell raw means of consecutive 100 ms blocks, newest first.

        Counted back from the newest sample, so the first block always ends now.
        The oldest block is dropped when the window does not fill it, because a
        part-block mean carries a fraction of a hum cycle.
        """
        if not self._samples:
            return []
        newest = self._samples[-1][0]
        sums: list[list[float]] = []
        counts: list[int] = []
        for t_us, values in reversed(self._samples):
            index = (newest - t_us) // BLOCK_US
            while len(sums) <= index:
                sums.append([0.0, 0.0, 0.0, 0.0])
                counts.append(0)
            row = sums[index]
            for channel, value in enumerate(values):
                row[channel] += value
            counts[index] += 1
        if len(sums) > 1 and self.covered_us < len(sums) * BLOCK_US:
            sums.pop()
            counts.pop()
        return [
            tuple(total / n for total in row)  # type: ignore[misc]
            for row, n in zip(sums, counts, strict=True) if n
        ]

    def capture(self) -> Capture | None:
        """The window's per-cell means, or None until it covers 1 s.

        The means are of every sample. The spread that decides "stable" is of
        the 100 ms block means, so mains hum does not count as movement.
        """
        if not self.ready:
            return None
        columns = list(zip(*(v for _, v in self._samples), strict=True))
        means = tuple(statistics.fmean(col) for col in columns)
        blocks = list(zip(*self._blocks(), strict=True))
        stds = tuple(statistics.pstdev(col) if len(col) > 1 else 0.0 for col in blocks)
        return Capture(
            means=means,  # type: ignore[arg-type]
            stds=stds,  # type: ignore[arg-type]
            samples=len(self._samples),
            covered_s=self.covered_us / 1e6,
            stable=all(s <= CAPTURE_MAX_STD_COUNTS for s in stds),
        )

    def weight(self, profile: CalibrationProfile) -> dict[str, Any] | None:
        if not self._samples:
            return None
        latest = self._samples[-1][1]
        blocks = self._blocks()
        # The newest 100 ms, not the newest sample: one sample carries the hum.
        cells = profile.cell_kg(blocks[0])
        block_totals = [profile.total_kg(b) for b in blocks]
        average = profile.total_kg(tuple(
            statistics.fmean(col) for col in zip(*(v for _, v in self._samples), strict=True)
        ))
        spread = statistics.pstdev(block_totals) if len(block_totals) > 1 else 0.0
        stable = self.ready and spread <= STABLE_WEIGHT_MAX_STD_KG
        shown = max(0.0, average)
        return {
            # Clamped at zero for display: noise on an empty deck dips slightly
            # negative, and a weight reading should never show that as real.
            "live_kg": round(max(0.0, sum(cells)), 2),
            "average_kg": round(shown, 2),
            # What a person should read: steady while they stand still.
            "held_kg": self._hold(shown, stable),
            "std_kg": round(spread, 3),
            "stable": stable,
            "cells_kg": [round(c, 2) for c in cells],
            "raw": list(latest),
            "window_s": round(self.covered_us / 1e6, 2),
        }
