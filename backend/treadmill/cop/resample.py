"""One analysis rate, whatever the board sends.

The deck's board has been seen at 44 samples a second and is meant to run
anywhere from 244 to 1000. Every butterfly measure here is a distance or a
spread of positions, and none of them may depend on how often the board
happened to report. So the first thing done to a COP test is to put the four
corner forces onto one fixed 100 Hz grid:

* **Faster than 100 Hz**, samples are averaged into 10 ms bins. Averaging is
  the anti-alias filter: it removes belt and motor buzz instead of folding it
  into the gait band the way skipping samples would.
* **Slower than 100 Hz**, the empty bins are filled by straight-line
  interpolation between the samples either side. Forces are interpolated, not
  the centre of pressure: a weighted position between two readings is not the
  position of the weighted readings, and only the forces add up physically.
* **A gap longer than MAX_GAP_S** (a dropped transfer, the patient stepping
  off) is left as a gap. Nothing is invented across it.

Then a zero-phase low-pass at 10 Hz (forward and backward through a
Butterworth), the filter the published butterfly work uses. Walking COP has
nothing a clinician reads above that.

All timing comes from the sample timestamps, never from a sample count.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field

from treadmill.gait.filters import butterworth_lowpass

#: The analysis grid.
GRID_HZ = 100.0
GRID_S = 1.0 / GRID_HZ
#: A gap in the input longer than this is a gap in the output.
MAX_GAP_S = 0.12
#: Low-pass cut-off, Hz (published butterfly work: 10 Hz Butterworth).
CUTOFF_HZ = 10.0

Cells = tuple[float, float, float, float]


@dataclass
class UniformResampler:
    """Streaming: push raw samples as they arrive, take grid samples out.

    `push` returns the grid samples that are now final, as ``(t_s, cells)``
    with ``cells = None`` inside a gap. Grid times are multiples of GRID_S on
    the same time base as the input, so two resamplers fed the same walk at
    different rates produce the same grid.
    """

    _bin: int | None = None
    _sum: list[float] = field(default_factory=lambda: [0.0] * 4)
    _n: int = 0
    _last_t: float | None = None          # time of the last emitted value
    _last_v: Cells | None = None          # and the value
    _last_raw_t: float | None = None
    rate_count: int = 0                   # raw samples seen
    first_t: float | None = None

    def push(self, t_s: float, cells: Sequence[float]) -> list[tuple[float, Cells | None]]:
        self.rate_count += 1
        if self.first_t is None:
            self.first_t = t_s
        if self._last_raw_t is not None and t_s <= self._last_raw_t:
            return []                      # never let time run backwards
        self._last_raw_t = t_s
        b = int(t_s // GRID_S)
        out: list[tuple[float, Cells | None]] = []
        if self._bin is None:
            self._bin = b
        if b != self._bin:
            out.extend(self._close_bin(b, t_s, cells))
            self._bin = b
        for i in range(4):
            self._sum[i] += cells[i]
        self._n += 1
        return out

    def _close_bin(self, new_bin: int, t_new: float, v_new: Sequence[float]
                   ) -> list[tuple[float, Cells | None]]:
        out: list[tuple[float, Cells | None]] = []
        assert self._bin is not None
        if self._n:
            tc = (self._bin + 0.5) * GRID_S
            s0, s1, s2, s3 = self._sum
            v: Cells = (s0 / self._n, s1 / self._n, s2 / self._n, s3 / self._n)
            out.append((tc, v))
            self._last_t, self._last_v = tc, v
        self._sum = [0.0] * 4
        self._n = 0
        # Bins with no sample between the one just closed and the new one.
        if new_bin - self._bin > 1:
            gap = t_new - (self._last_t if self._last_t is not None else t_new)
            for k in range(self._bin + 1, new_bin):
                tk = (k + 0.5) * GRID_S
                if self._last_v is None or gap > MAX_GAP_S:
                    out.append((tk, None))
                    continue
                f = (tk - self._last_t) / (t_new - self._last_t)    # type: ignore[operator]
                out.append((tk, tuple(a + (b - a) * f for a, b in zip(self._last_v, v_new, strict=False))))  # type: ignore[arg-type]
        return out

    def flush(self) -> list[tuple[float, Cells | None]]:
        if self._bin is None or not self._n:
            return []
        tc = (self._bin + 0.5) * GRID_S
        v = tuple(s / self._n for s in self._sum)
        self._sum, self._n = [0.0] * 4, 0
        self._last_t, self._last_v = tc, v      # type: ignore[assignment]
        return [(tc, v)]                         # type: ignore[list-item]

    @property
    def measured_rate_hz(self) -> float:
        if self.first_t is None or self._last_raw_t is None or self._last_raw_t <= self.first_t:
            return 0.0
        return (self.rate_count - 1) / (self._last_raw_t - self.first_t)


def resample(t_s: Sequence[float], cells: Sequence[Sequence[float]]
             ) -> tuple[list[float], list[Cells | None], float]:
    """Batch form: the whole recording onto the grid, plus the measured input rate."""
    r = UniformResampler()
    grid: list[tuple[float, Cells | None]] = []
    for ti, ci in zip(t_s, cells, strict=False):
        grid.extend(r.push(ti, ci))
    grid.extend(r.flush())
    return [g[0] for g in grid], [g[1] for g in grid], r.measured_rate_hz


def lowpass_zero_phase(values: Sequence[Cells | None], cutoff_hz: float = CUTOFF_HZ) -> list[Cells | None]:
    """Forward-backward Butterworth on each corner, segment by segment.

    Each unbroken stretch is filtered on its own so a gap never rings into its
    neighbours. Stretches too short to filter meaningfully are kept as they are.
    """
    out: list[Cells | None] = list(values)
    for a, b in _segments(values):
        if b - a < 8:
            continue
        for ch in range(4):
            xs = [values[i][ch] for i in range(a, b)]           # type: ignore[index]
            ys = _filtfilt(xs, cutoff_hz)
            for k, i in enumerate(range(a, b)):
                row = list(out[i])                               # type: ignore[arg-type]
                row[ch] = ys[k]
                out[i] = tuple(row)                              # type: ignore[assignment]
    return out


def _filtfilt(xs: list[float], cutoff_hz: float) -> list[float]:
    f = butterworth_lowpass(GRID_HZ, cutoff_hz)
    fwd = [f(x) for x in xs]
    g = butterworth_lowpass(GRID_HZ, cutoff_hz)
    back = [g(x) for x in reversed(fwd)]
    back.reverse()
    return back


def _segments(values: Sequence[object | None]) -> Iterable[tuple[int, int]]:
    i, n = 0, len(values)
    while i < n:
        while i < n and values[i] is None:
            i += 1
        j = i
        while j < n and values[j] is not None:
            j += 1
        if j > i:
            yield i, j
        i = j
