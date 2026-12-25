"""Checks the console's metrics against outside references. See docs/metric-test-plan.md.

    cd backend
    .venv/bin/python ../tools/validation/compare.py <command> ...

    check    SESSION                    the session's own numbers, recomputed from its raw data
    take     SESSION LABELS             the same, plus everything the video can judge
    labels   LABELS_A LABELS_B          how well two markings of one video agree
    deck     RECORDING WEIGHTS          known weights (Stage 1)
    belt     LABELS --length-m --kph    tape-mark passes (Stage 2)
    readings READINGS                   anything read off the screen beside a reference
    report                              all saved results as one markdown page

Nothing here changes a session or the console's calculations. Results are saved
as JSON in tools/validation/results (not in git).

The console's side is never re-implemented: raw transfers go back through the
real decoder and a real `ActiveSession` in a temporary folder, so what is judged
is the code that ran.
"""

from __future__ import annotations

import argparse
import csv
import json
import statistics
import sys
import tempfile
import threading
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / "backend"))

from treadmill.calibration.profile import CalibrationProfile  # noqa: E402
from treadmill.device.replay import ReplaySource  # noqa: E402
from treadmill.gait.decompose import DECK_LENGTH_M, DECK_WIDTH_M, FootSample, Phase  # noqa: E402
from treadmill.processor import PressureSample, Sample, StreamProcessor  # noqa: E402
from treadmill.protocol.constants import Protocol  # noqa: E402
from treadmill.protocol.health import StreamHealth  # noqa: E402
from treadmill.sessions.energy import kcal_per_min  # noqa: E402
from treadmill.sessions.manager import ActiveSession, SessionDetails  # noqa: E402

US = 1_000_000
RESULTS = HERE / "results"
SIDE = {"left": "L", "right": "R"}

#: metric -> (largest acceptable average error, unit). From docs/metric-test-plan.md.
MARKS: dict[str, tuple[float, str]] = {
    "Steps found": (2.0, "% missed"),
    "False steps": (1.0, "% extra"),
    "Cadence": (2.0, "%"),
    "Step time": (2.0, "%"),
    "Step length": (5.0, "%"),
    "Landing time": (20.0, "ms"),
    "Lift-off time": (20.0, "ms"),
    "Lift-off time, force-dip method": (20.0, "ms"),
    "Stance time": (30.0, "ms"),
    "Swing time": (30.0, "ms"),
    "Single support": (30.0, "ms"),
    "Stance %": (3.0, "points"),
    "Double support %": (3.0, "points"),
    "Weight on the deck": (1.0, "% or 0.5 kg"),
    "COP position": (1.0, "cm"),
    "Belt speed": (2.0, "%"),
}
#: Metrics typed into readings.csv: (mark, "abs" or "pct").
READING_MARKS: dict[str, tuple[float, str]] = {
    "incline_deg": (0.5, "abs"), "deck_height_cm": (1.0, "abs"), "chamber_psi": (0.01, "abs"),
    "offload_pct": (3.0, "abs"), "duration_s": (1.0, "abs"), "walking_time_s": (2.0, "pct"),
    "belt_distance_m": (2.0, "pct"), "distance_m": (5.0, "pct"), "pace_s_per_km": (2.0, "pct"),
    "heart_rate_bpm": (5.0, "abs"), "resting_spo2_pct": (3.0, "abs"), "skin_temp_c": (0.5, "abs"),
    "step_width_cm": (2.0, "abs"), "comfortable_speed_kph": (0.3, "abs"),
    "weight_kg": (0.5, "abs"), "steps": (2.0, "pct"), "pain": (0.0, "abs"), "effort": (0.0, "abs"),
}
#: Fewer comparisons than this and no verdict is given.
MIN_N = 10


class Refused(Exception):
    """The data cannot support an answer. The message says what to do about it."""


# ---- results ---------------------------------------------------------------------


@dataclass
class Row:
    metric: str
    n: int
    mean: float
    sd: float
    worst: float
    unit: str
    mark: float
    verdict: str
    note: str = ""


def judge(metric: str, errors: Sequence[float], mark: float, unit: str, min_n: int = MIN_N,
          note: str = "") -> Row:
    """pass / fixable offset / fail, from the errors (console minus reference)."""
    n = len(errors)
    if n == 0:
        return Row(metric, 0, 0.0, 0.0, 0.0, unit, mark, "not enough data", note)
    mean = statistics.fmean(errors)
    sd = statistics.pstdev(errors)
    worst = max(errors, key=abs)
    if n < min_n:
        verdict = "not enough data"
    elif abs(mean) <= mark + 1e-9:
        # A small average can hide errors that cancel out.
        verdict = "pass" if sd <= 2 * mark + 1e-9 else "fail: too scattered"
    elif sum(abs(e - mean) <= mark for e in errors) >= 0.9 * n:
        verdict = "fixable offset"
    else:
        verdict = "fail"
    return Row(metric, n, mean, sd, worst, unit, mark, verdict, note)


def show(title: str, rows: Iterable[Row], checks: Iterable[tuple[str, str, str]] = ()) -> None:
    print(f"\n{title}\n{'-' * len(title)}")
    rows = list(rows)
    if rows:
        print(f"{'metric':<34}{'n':>4}{'average':>10}{'spread':>9}{'worst':>9}{'mark':>7}  unit / verdict")
        for r in rows:
            print(f"{r.metric:<34}{r.n:>4}{r.mean:>+10.2f}{r.sd:>9.2f}{r.worst:>+9.2f}{r.mark:>7g}"
                  f"  {r.unit} / {r.verdict}{'  · ' + r.note if r.note else ''}")
    for name, state, detail in checks:
        print(f"[{state:^7}] {name}: {detail}")


def save(kind: str, name: str, rows: Iterable[Row], checks: Iterable[tuple[str, str, str]] = (),
         **extra: Any) -> Path:
    RESULTS.mkdir(exist_ok=True)
    path = RESULTS / f"{kind}-{name}.json"
    path.write_text(json.dumps({"kind": kind, "name": name, **extra, "rows": [vars(r) for r in rows],
                                "checks": [list(c) for c in checks]}, indent=1), encoding="utf-8")
    return path


# ---- the console's side ------------------------------------------------------------


class _Tap:
    """Stands in for the session's decomposer and keeps every settled sample at full rate."""

    def __init__(self, inner: Any) -> None:
        self._inner = inner
        self.seen: list[FootSample] = []

    def push(self, t: float, cells: Sequence[float]) -> list[FootSample]:
        out: list[FootSample] = self._inner.push(t, cells)
        self.seen += out
        return out

    def flush(self) -> list[FootSample]:
        out: list[FootSample] = self._inner.flush()
        self.seen += out
        return out

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)


def read_raw(path: Path, rate_hz: float) -> tuple[list[Sample], list[PressureSample], StreamHealth]:
    source = ReplaySource(path, speed=0)
    health = StreamHealth(rate_hz)
    pressure: list[PressureSample] = []
    processor = StreamProcessor(health, rate_hz, protocol=source.protocol_of() or Protocol.RAW,
                                on_pressure=pressure.append)
    samples: list[Sample] = []
    source.run(lambda tr: samples.extend(processor.process(tr)), lambda _c: None, threading.Event())
    if not samples:
        raise Refused(f"No load-cell data in {path}. Copy the whole session folder, including raw/.")
    return samples, pressure, health


@dataclass
class Replay:
    directory: Path
    meta: dict[str, Any]
    saved: dict[str, Any]                 # the summary.json the console wrote
    summary: dict[str, Any]               # the same, recomputed now
    session: ActiveSession
    t: list[float]
    cells: list[list[float]]
    feet: list[FootSample]
    pressure: list[tuple[float, float]]   # (s, absolute psi)
    health: StreamHealth
    total: list[float] = field(init=False)

    def __post_init__(self) -> None:
        self.total = [sum(c) for c in self.cells]

    @property
    def rate(self) -> float:
        return (len(self.t) - 1) / (self.t[-1] - self.t[0])

    @property
    def steps(self) -> list[dict[str, Any]]:
        return self.session.steps


def replay(directory: Path) -> Replay:
    """The whole session again, through the console's own code."""
    try:
        meta = json.loads((directory / "session.json").read_text(encoding="utf-8"))
        saved = json.loads((directory / "summary.json").read_text(encoding="utf-8"))
    except FileNotFoundError as error:
        raise Refused(f"{directory} is not a finished session folder: {error}") from error
    rate = float(meta["nominal_rate_hz"])
    samples, pressure, health = read_raw(directory / "raw", rate)
    start_us = samples[0].t_us
    known = {f.name for f in fields(SessionDetails)}
    details = SessionDetails(**{k: v for k, v in meta["details"].items() if k in known})
    profile = CalibrationProfile.from_dict(meta["calibration"])

    with tempfile.TemporaryDirectory() as tmp:
        session = ActiveSession(Path(tmp) / directory.name, details, profile, {}, rate, start_us)
        if meta.get("deck"):
            session.set_deck(meta["deck"]["length_m"], meta["deck"]["width_m"])
        tap = _Tap(session.feet)
        session.feet = tap  # type: ignore[assignment]
        later = sorted(meta["conditions"][1:], key=lambda c: c["start_s"])
        batch: list[Sample] = []
        for sample in samples:
            while later and (sample.t_us - start_us) / US > later[0]["start_s"]:
                session.on_samples(batch)
                batch = []
                c = later.pop(0)
                session.add_condition(c["speed_kph"], c["activity"], c["bws_percent"], c["note"],
                                      c["incline_percent"])
            batch.append(sample)
        session.on_samples(batch)
        session.finish("completed")
        summary = json.loads((session.directory / "summary.json").read_text(encoding="utf-8"))

    return Replay(directory, meta, saved, summary, session,
                  [(s.t_us - start_us) / US for s in samples],
                  [profile.cell_kg(s.values) for s in samples], tap.seen,
                  [((p.arrival_us - start_us) / US, p.psi) for p in pressure], health)


# ---- check: no video needed ------------------------------------------------------------


def _near(a: float | None, b: float | None, tol: float) -> bool:
    return a is None and b is None if a is None or b is None else abs(a - b) <= tol


def leg_loads(r: Replay) -> dict[str, dict[str, float]]:
    """Each leg's typical peak, three ways.

    * console: the highest total load between two landings, as on the screen
    * alone:   the highest load while that foot was the only one down (measured, no estimate)
    * split:   the highest load on that foot, counting its share while both are down

    The first two use the same unsmoothed samples, so they differ only in which
    moments they look at. The split is the console's own curve, smoothed over 60 ms.
    """
    out: dict[str, dict[str, float]] = {}
    unsmoothed = dict(zip(r.t, r.total, strict=True))
    loads = r.session.weight_bearing.steps
    feet = r.feet
    i = 0
    alone: dict[str, list[float]] = {"L": [], "R": []}
    split: dict[str, list[float]] = {"L": [], "R": []}
    console: dict[str, list[float]] = {"L": [], "R": []}
    for step, nxt in zip(loads, loads[1:], strict=False):
        if nxt.t - step.t > 2.0:
            continue
        while i < len(feet) and feet[i].t < step.t:
            i += 1
        j, solo, share = i, 0.0, 0.0
        phase = Phase.LEFT if step.side == "L" else Phase.RIGHT
        while j < len(feet) and feet[j].t < nxt.t:
            f = feet[j]
            if f.phase is phase:
                solo = max(solo, unsmoothed.get(f.t, f.total_kg))
            if f.phase is not Phase.UNAVAILABLE:
                share = max(share, f.left_kg if step.side == "L" else f.right_kg)
            j += 1
        if solo > 0:
            console[step.side].append(step.peak_kg)
            alone[step.side].append(solo)
            split[step.side].append(share)
    for side in "LR":
        if console[side]:
            out[side] = {"n": len(console[side]), "console": statistics.median(console[side]),
                         "alone": statistics.median(alone[side]), "split": statistics.median(split[side])}
    return out


def self_checks(r: Replay) -> list[tuple[str, str, str]]:
    out: list[tuple[str, str, str]] = []

    def add(name: str, ok: bool | None, detail: str) -> None:
        out.append((name, "ok" if ok else "look" if ok is None else "PROBLEM", detail))

    old, new = r.saved, r.summary
    # The sample clock starts afresh on replay, so a step at either edge may differ.
    same = (abs(old["steps_total"] - new["steps_total"]) <= 2
            and abs(old["steps_accepted"] - new["steps_accepted"]) <= 4)
    add("Replay gives the saved result", same,
        f"steps {new['steps_accepted']}/{new['steps_total']} now, "
        f"{old['steps_accepted']}/{old['steps_total']} saved")
    for a, b in zip(old["blocks"], new["blocks"], strict=False):
        ok = (_near(a["cadence_spm"]["median"], b["cadence_spm"]["median"], 1.0)
              and _near(a["step_length_m"]["median"], b["step_length_m"]["median"], 0.01))
        if not ok:
            add(f"Condition {a['condition']['id']} medians", False,
                f"cadence {a['cadence_spm']['median']} → {b['cadence_spm']['median']}, step length "
                f"{a['step_length_m']['median']} → {b['step_length_m']['median']}")

    c = r.health.counters
    add("Data quality", c.device_gap_samples + c.out_of_range + c.short_transfers == 0 or None,
        f"{r.rate:.0f} samples/s, {c.device_gap_samples} dropped on the board, "
        f"{c.out_of_range} out of range")

    if new["steps_total"]:
        add("Gait quality score", True, f"{round(100 * new['steps_accepted'] / new['steps_total'])} = "
            f"{new['steps_accepted']} accepted ÷ {new['steps_total']} detected")

    typed = not (r.meta.get("treadmill") or {}).get("connected")
    if typed:
        add("Belt speed source", None, "the belt was not connected, so the speed was typed in by hand; "
            "step length, distance and calories are only as good as that")
    why = ("the typed speed is wrong, or extra steps are being counted" if typed
           else "extra steps are probably being counted")
    for b in new["blocks"]:
        speed, cad = b["condition"]["speed_kph"], b["cadence_spm"]["median"]
        n = b["steps_accepted"]
        if speed and cad and speed < 2.5 and cad > 150:
            add("Believable cadence", False, f"{cad:.0f} steps/min at {speed} km/h: {why}")
        if speed and n and speed < 5 and b["running_steps"] > 0.1 * n:
            add("Walking read as running", False,
                f"{b['running_steps']} of {n} steps at {speed} km/h were marked as running"
                + (": check the typed speed" if typed else ""))

    # Two distances, two methods.
    end = r.t[-1]
    conds = r.meta["conditions"]
    belt_m = kcal = 0.0
    mass = r.meta["details"].get("body_weight_kg")
    for k, cond in enumerate(conds):
        stop = conds[k + 1]["start_s"] if k + 1 < len(conds) else end
        secs = max(0.0, stop - cond["start_s"])
        v = cond["speed_kph"] or 0.0
        belt_m += v / 3.6 * secs
        if v and mass:
            kcal += kcal_per_min(v, cond["incline_percent"] or 0.0, mass,
                                 (cond["bws_percent"] or 0.0) / 100, cond["activity"] != "walk") * secs / 60
    step_m = new["distance_m"]
    op = old.get("operation")
    shown = op["belt_distance_m"] if op else None
    base = shown if shown is not None else belt_m
    if base > 0:
        gap = 100 * (step_m - base) / base
        add("Distance against Belt distance", abs(gap) <= 5,
            f"{step_m:.1f} m from steps, {base:.1f} m from the belt ({gap:+.0f}%)")
    if op:
        add("Belt distance against speed × time", abs(op["belt_distance_m"] - belt_m) <= 0.05 * belt_m + 2,
            f"{op['belt_distance_m']} m shown, {belt_m:.1f} m from the recorded speeds")
        if mass and kcal:
            add("Calories arithmetic", abs(op["kcal"] - kcal) <= 0.07 * kcal + 0.5 or None,
                f"{op['kcal']} shown, {kcal:.1f} by the ACSM formula with the set speed and offload")

    for side, v in leg_loads(r).items():
        extra = v["console"] - v["alone"]
        limit = 0.03 * (mass or v["alone"])
        add(f"Load on the {'left' if side == 'L' else 'right'} leg", abs(extra) <= limit,
            f"{v['console']:.1f} kg shown, {v['alone']:.1f} kg while that foot was alone, "
            f"{v['split']:.1f} kg by the left/right split ({v['n']:.0f} steps)")
    wb = r.session.weight_bearing
    if wb.limit_kg is not None:
        again = sum(s.peak_kg > wb.limit_kg for s in wb.steps)
        was = (old.get("weight_bearing") or {}).get("session", {}).get("steps_over")
        add("Steps over the limit", was is None or abs(again - was) <= 1,
            f"{again} recounted, {was} saved, limit {wb.limit_kg} kg")

    if r.pressure:
        psi = [p for _, p in r.pressure]
        add("Chamber pressure in the raw data", True,
            f"{len(psi)} readings, {min(psi):.3f} to {max(psi):.3f} psi absolute")
    out += cop_checks(r.directory)
    return out


def cop_checks(directory: Path) -> list[tuple[str, str, str]]:
    """Step width and load share of each COP test, worked out a second, simpler way."""
    out = []
    for path in sorted(directory.glob("cop-test-*.json")):
        part = json.loads(path.read_text(encoding="utf-8"))
        deck = part.get("deck") or {"width_m": DECK_WIDTH_M}
        half = deck["width_m"] / 2
        xs, fs = [], []
        with open(path.with_suffix(".csv"), encoding="utf-8") as f:
            for row in csv.DictReader(f):
                if not row["tl_kg"]:
                    continue
                tl, tr, br, bl = (float(row[k]) for k in ("tl_kg", "tr_kg", "br_kg", "bl_kg"))
                total = tl + tr + br + bl
                if total > 10:
                    xs.append(half * (tr + br - tl - bl) / total)
                    fs.append(total)
        if len(xs) < 200:
            continue
        q = statistics.quantiles(xs, n=20)
        lo, hi = q[1], q[17]                     # 10th and 90th percentiles: the two feet
        m = part["metrics"]
        width = m["crossings"].get("step_width_cm")
        share = m["load"].get("left_pct")
        mean_x = sum(x * f for x, f in zip(xs, fs, strict=True)) / sum(fs)
        rough = 100 * (hi - mean_x) / (hi - lo) if hi > lo else None
        ok = (width is not None and abs(width - 100 * (hi - lo)) <= 2.0
              and share is not None and rough is not None and abs(share - rough) <= 5)
        out.append((f"COP test {path.stem[-2:]}", "ok" if ok else "look",
                    f"step width {width} cm (rough check {100 * (hi - lo):.1f}), left load {share}% "
                    f"(rough check {rough:.0f}%)" if rough is not None else "feet not separated"))
    return out


# ---- the video's side --------------------------------------------------------------------


@dataclass
class Labels:
    info: dict[str, str]
    events: dict[str, list[tuple[float, str]]]   # land, lift, stomp, tape -> (s, "L"/"R"/"")

    def times(self, kind: str, side: str | None = None) -> list[float]:
        return [t for t, s in self.events.get(kind, []) if side is None or s == side]


def read_labels(path: Path) -> Labels:
    info: dict[str, str] = {}
    events: dict[str, list[tuple[float, str]]] = {}
    with open(path, encoding="utf-8-sig", newline="") as f:
        lines = []
        for line in f:
            if line.startswith("#"):
                key, _, value = line[1:].partition(":")
                info[key.strip()] = value.strip()
            elif line.strip():
                lines.append(line)
    for row in csv.DictReader(lines):
        side = row["foot"].strip().upper()[:1]
        events.setdefault(row["event"].strip(), []).append((float(row["time_s"]), side))
    for v in events.values():
        v.sort()
    return Labels(info, events)


def match(ref: Sequence[float], got: Sequence[float], tol: float) -> list[tuple[int, int]]:
    """One-to-one pairs, closest first."""
    near = sorted((abs(a - b), i, j) for i, a in enumerate(ref) for j, b in enumerate(got) if abs(a - b) <= tol)
    used_i: set[int] = set()
    used_j: set[int] = set()
    out = []
    for _, i, j in near:
        if i not in used_i and j not in used_j:
            used_i.add(i)
            used_j.add(j)
            out.append((i, j))
    return sorted(out)


def smooth(xs: Sequence[float], n: int) -> list[float]:
    """Centred moving average."""
    n = max(1, n | 1)
    half, out, run = n // 2, [], 0.0
    padded = [xs[0]] * half + list(xs) + [xs[-1]] * half
    run = sum(padded[:n])
    out.append(run / n)
    for i in range(n, len(padded)):
        run += padded[i] - padded[i - n]
        out.append(run / n)
    return out


def impacts(t: Sequence[float], total: Sequence[float], rate: float) -> list[tuple[float, float]]:
    """(time, strength) of every sudden rise in load: stomps, and heel strikes too."""
    f = smooth(total, round(0.008 * rate))
    k = max(1, round(0.006 * rate))
    rise = [0.0] * len(f)
    for i in range(k, len(f) - k):
        rise[i] = f[i + k] - f[i - k]
    typical = statistics.median(total)
    floor = max(2.0, 0.05 * typical)
    found: list[tuple[float, float, int]] = []
    for i in range(k, len(f) - k):
        if rise[i] > floor and rise[i] >= rise[i - 1] and rise[i] > rise[i + 1]:
            if found and t[i] - found[-1][0] < 0.15:
                if rise[i] > found[-1][1]:
                    found[-1] = (t[i], rise[i], i)
            else:
                found.append((t[i], rise[i], i))
    # First contact: where the load leaves the level it had just before the blow.
    # Read from barely smoothed data, or the smoothing itself would move it earlier.
    fine = smooth(total, 3)
    out = []
    for _, strength, i in found:
        base = statistics.median(fine[max(0, i - round(0.06 * rate)):max(1, i - round(0.025 * rate))])
        top = max(fine[i:i + max(2, round(0.03 * rate))])
        level = base + 0.08 * (top - base)
        j = i
        while j > 0 and fine[j] > level and i - j < 0.04 * rate:
            j -= 1
        out.append((t[j], strength))
    return out


@dataclass
class Sync:
    offset: float          # deck = offset + rate * video
    rate: float
    residual_ms: float
    n: int

    def deck(self, video_t: float) -> float:
        return self.offset + self.rate * video_t


def synchronise(stomps: Sequence[float], hits: Sequence[tuple[float, float]]) -> Sync:
    """Line the video's clock up with the deck's, from the stomps at both ends."""
    if len(stomps) < 3:
        raise Refused("Mark at least 3 stomps (key S), and ideally 3 more at the end.")
    first = [s for s in stomps if s - stomps[0] < 8]
    last = [s for s in stomps if s - stomps[0] >= 8]
    times = [h[0] for h in hits]

    def fit(group: Sequence[float], offset: float, tol: float) -> tuple[float, float, list[int]] | None:
        idx, err = [], []
        for s in group:
            j = min(range(len(times)), key=lambda k: abs(times[k] - s - offset))
            err.append(times[j] - s - offset)
            idx.append(j)
        shift = statistics.fmean(err)
        if len(set(idx)) < len(group) or max(abs(e - shift) for e in err) > tol:
            return None
        return offset + shift, sum(hits[j][1] for j in idx), idx

    options = []
    for hit in times:
        a = fit(first, hit - first[0], 0.03)
        if a is None:
            continue
        strength, idx, ends = a[1], list(a[2]), None
        if last:
            span = last[0] - first[0]
            tries = [fit(last, h - last[0], 0.03) for h in times if abs(h - last[0] - a[0]) <= 0.02 + 0.01 * span]
            good = [x for x in tries if x]
            if not good:
                continue
            ends = max(good, key=lambda x: x[1])
            strength += ends[1]
            idx += ends[2]
        options.append((strength, a[0], idx))
    if not options:
        raise Refused("The stomps in the video do not match any in the deck data. Check that this video "
                      "belongs to this session, and that it is the original slo-mo file.")
    options.sort(reverse=True)
    best = options[0]
    rivals = [o for o in options[1:] if abs(o[1] - best[1]) > 0.1 and o[0] > 0.8 * best[0]]
    if rivals:
        raise Refused("The stomps fit the deck data in more than one place. Stomp harder and unevenly "
                      "(stomp-stomp, pause, stomp), with the belt stopped.")
    marks = first + last
    ys = [times[j] for j in best[2]]
    if last:
        mx, my = statistics.fmean(marks), statistics.fmean(ys)
        rate = (sum((x - mx) * (y - my) for x, y in zip(marks, ys, strict=True))
                / sum((x - mx) ** 2 for x in marks))
    else:
        rate = 1.0
        mx, my = statistics.fmean(marks), statistics.fmean(ys)
    if abs(rate - 1) > 0.002:
        raise Refused(f"The video runs at {rate:.3f} of real time. It was probably exported with the "
                      "slow motion baked in: send the original file by cable.")
    offset = my - rate * mx
    res = statistics.fmean((y - offset - rate * x) ** 2 for x, y in zip(marks, ys, strict=True)) ** 0.5
    return Sync(offset, rate, 1000 * res, len(marks))


@dataclass
class VideoStride:
    side: str
    land: float
    lift: float
    next_land: float
    single: float | None        # the other foot's swing inside this stance

    @property
    def stance(self) -> float:
        return self.lift - self.land

    @property
    def stride(self) -> float:
        return self.next_land - self.land


def video_strides(lands: dict[str, list[float]], lifts: dict[str, list[float]]) -> list[VideoStride]:
    out = []
    for side, other in (("L", "R"), ("R", "L")):
        for a, b in zip(lands[side], lands[side][1:], strict=False):
            mine = [x for x in lifts[side] if a < x < b]
            if len(mine) != 1 or b - a > 4:
                continue
            off = [x for x in lifts[other] if a <= x <= mine[0]]
            on = [x for x in lands[other] if a <= x <= mine[0]]
            single = on[0] - off[0] if len(off) == len(on) == 1 and on[0] > off[0] else None
            out.append(VideoStride(side, a, mine[0], b, single))
    return sorted(out, key=lambda s: s.land)


def force_dips(r: Replay, near: Sequence[float], reach: float = 0.1) -> list[float | None]:
    """The dip in total force nearest each time: Roerdink 2008's lift-off."""
    f = smooth(r.total, round(0.015 * r.rate))
    out: list[float | None] = []
    for at in near:
        lo = max(1, round((at - reach - r.t[0]) * r.rate))
        hi = min(len(f) - 1, round((at + reach - r.t[0]) * r.rate))
        dips = [i for i in range(lo, hi) if f[i] < f[i - 1] and f[i] <= f[i + 1]]
        out.append(r.t[min(dips, key=lambda i: abs(r.t[i] - at))] if dips else None)
    return out


def compare_take(r: Replay, labels: Labels, sync: Sync, true_kph: float | None) -> tuple[list[Row], list[str]]:
    notes: list[str] = []
    lands = {s: [sync.deck(t) for t in labels.times("land", s)] for s in "LR"}
    lifts = {s: [sync.deck(t) for t in labels.times("lift", s)] for s in "LR"}
    every = sorted((t, s) for s in "LR" for t in lands[s])
    if len(every) < 6:
        raise Refused("Mark at least 6 landings.")
    lo, hi = every[0][0] - 0.25, every[-1][0] + 0.25
    rows: list[Row] = []

    def add(metric: str, errors: Sequence[float], min_n: int = MIN_N, note: str = "") -> None:
        mark, unit = MARKS[metric]
        rows.append(judge(metric, errors, mark, unit, min_n, note))

    # Steps. The console's own count is of accepted steps.
    steps = [s for s in r.steps if s["accepted"] and lo <= s["time_s"] <= hi]
    pairs: list[tuple[float, dict[str, Any]]] = []
    for side in "LR":
        mine = [s for s in steps if s["side"] == side]
        pairs += [(lands[side][i], mine[j]) for i, j in match(lands[side], [s["time_s"] for s in mine], 0.25)]
    n = len(every)
    for metric, value, detail in (("Steps found", 100 * (n - len(pairs)) / n, f"{len(pairs)} of {n}"),
                                  ("False steps", 100 * (len(steps) - len(pairs)) / n,
                                   f"{len(steps) - len(pairs)} extra")):
        mark, unit = MARKS[metric]
        verdict = "not enough data" if n < 20 else "pass" if value <= mark else "fail"
        rows.append(Row(metric, n, value, 0.0, value, unit, mark, verdict, detail))
    swapped = sum(1 for s in steps if match(lands["R" if s["side"] == "L" else "L"], [s["time_s"]], 0.15))
    if swapped > 0.5 * max(1, len(steps)):
        notes.append("Left and right look swapped between the video and the deck: check the shoe tape "
                     "and the marking.")
    add("Landing time", [1000 * (s["time_s"] - t) for t, s in pairs], note="step counter")

    gaps = {t: t - p for (p, a), (t, b) in zip(every, every[1:], strict=False) if a != b and t - p < 2}
    timed = [(gaps[t], s) for t, s in pairs if t in gaps]
    add("Step time", [100 * (s["step_time_s"] - g) / g for g, s in timed])
    speeds = {s["speed_kph"] for _, s in timed}
    kph = true_kph if true_kph is not None else next(iter(speeds)) if len(speeds) == 1 else None
    if kph:
        add("Step length", [100 * (s["step_length_m"] - g * kph / 3.6) / (g * kph / 3.6)
                            for g, s in timed if s["step_length_m"] is not None],
            note="" if true_kph is not None else "uses the console's own speed: pass --true-kph")

    video = video_strides(lands, lifts)
    cad = []
    for side in "LR":
        mine = [(s["time_s"], s["stride_time_s"]) for s in steps if s["side"] == side and s["stride_time_s"]]
        ends = [v for v in video if v.side == side]
        for i, j in match([v.next_land for v in ends], [m[0] for m in mine], 0.25):
            cad.append(100 * (120 / mine[j][1] - 120 / ends[i].stride) / (120 / ends[i].stride))
    add("Cadence", cad)

    # Step timing, stride by stride.
    deck = [s for s in r.session.timing.strides if lo <= s.contact_t <= hi]
    both: list[tuple[VideoStride, Any]] = []
    for side in ("left", "right"):
        d = [s for s in deck if s.side == side]
        v = [s for s in video if s.side == SIDE[side]]
        both += [(v[i], d[j]) for i, j in match([x.land for x in v], [x.contact_t for x in d], 0.25)]
    both.sort(key=lambda p: p[0].land)
    solo = [(v, d) for v, d in both if v.single is not None]
    add("Landing time", [1000 * (d.contact_t - v.land) for v, d in both], note="step timing")
    offs = [(v.lift, d.contact_t + d.stance_s) for v, d in both]
    add("Lift-off time", [1000 * (d - v) for v, d in offs])
    dips = force_dips(r, [d for _, d in offs])
    add("Lift-off time, force-dip method",
        [1000 * (x - v) for (v, _), x in zip(offs, dips, strict=True) if x is not None])
    add("Stance time", [1000 * (d.stance_s - v.stance) for v, d in both])
    add("Swing time", [1000 * (d.swing_s - (v.stride - v.stance)) for v, d in both])
    add("Single support", [1000 * (d.single_support_s - v.single) for v, d in solo if v.single is not None])
    add("Stance %", [d.stance_pct - 100 * v.stance / v.stride for v, d in both])
    add("Double support %", [d.double_support_pct - 100 * (v.stance - v.single) / v.stride
                             for v, d in solo if v.single is not None])

    med: Callable[[str, bool], float | None] = lambda side, vid: (  # noqa: E731
        statistics.median(v.stance if vid else d.stance_s for v, d in both if v.side == side)
        if any(v.side == side for v, _ in both) else None)
    vl, vr, dl, dr = med("L", True), med("R", True), med("L", False), med("R", False)
    if vl and vr and dl and dr:
        vd, dd = 100 * (vl / vr - 1), 100 * (dl / dr - 1)
        real = abs(vd) >= 5
        notes.append(f"Left against right stance: video {vd:+.0f}%, console {dd:+.0f}%"
                     + (" — same side" if real and vd * dd > 0 else " — WRONG SIDE" if real else
                        " — too even to test the side"))
    return rows, notes


# ---- stages 1 and 2 ---------------------------------------------------------------------------


@dataclass
class Plateau:
    start: float
    end: float
    kg: float
    x_cm: float
    y_cm: float
    drift_kg: float


def plateaus(t: Sequence[float], cells: Sequence[Sequence[float]], length_m: float, width_m: float,
             min_s: float = 8.0) -> list[Plateau]:
    """Every stretch where the load held still: one placed weight each."""
    rate = (len(t) - 1) / (t[-1] - t[0])
    k = max(1, round(0.25 * rate))
    blocks = [(t[i], [statistics.fmean(c[j] for c in cells[i:i + k]) for j in range(4)])
              for i in range(0, len(t) - k + 1, k)]
    out: list[Plateau] = []
    run: list[tuple[float, list[float]]] = []

    def close() -> None:
        # The first and last second are the weight being put down and picked up.
        body = run[4:-4]
        if len(body) * 0.25 < min_s - 2:
            return
        mean = [statistics.fmean(b[1][j] for b in body) for j in range(4)]
        total = sum(mean)
        x = y = 0.0
        if total > 2:
            tl, tr, br, bl = mean
            x = 50 * width_m * (tr + br - tl - bl) / total
            y = 50 * length_m * (tl + tr - br - bl) / total
        edge = max(4, len(body) // 5)
        drift = (statistics.fmean(sum(b[1]) for b in body[-edge:])
                 - statistics.fmean(sum(b[1]) for b in body[:edge]))
        out.append(Plateau(body[0][0], body[-1][0] + 0.25, total, x, y, drift))

    for b in blocks:
        # Compared with the last second, not the whole run, so slow drift stays one plateau.
        # Corner by corner, so sliding a weight sideways also ends it.
        if run:
            ref = [statistics.fmean(p[1][j] for p in run[-4:]) for j in range(4)]
            if max(abs(b[1][j] - ref[j]) for j in range(4)) > 0.4:
                close()
                run = []
        run.append(b)
    close()
    return out


def compare_deck(found: list[Plateau], placed: list[dict[str, str]]) -> tuple[list[Row], list[str]]:
    loaded = [p for p in found if p.kg > 2]
    empty = [p for p in found if p.kg <= 2]
    if len(loaded) != len(placed):
        lines = "\n".join(f"  {p.start:6.1f}-{p.end:6.1f} s  {p.kg:6.2f} kg at {p.x_cm:+.1f}, {p.y_cm:+.1f} cm"
                          for p in loaded)
        raise Refused(f"{len(placed)} weights are listed but {len(loaded)} steady loads were found:\n{lines}\n"
                      "Leave each weight alone for at least 10 s, and list them in the order placed.")
    rows, notes = [], []
    errors, places = [], []
    for p, w in zip(loaded, placed, strict=True):
        known = float(w["known_kg"])
        err = p.kg - known
        errors.append(100 * err / known)
        ok = abs(err) <= max(0.5, 0.01 * known)
        line = f"{w.get('place', '')}: {known:g} kg read {p.kg:.2f} ({err:+.2f} kg)"
        if w.get("x_cm") and w.get("y_cm"):
            off = ((p.x_cm - float(w["x_cm"])) ** 2 + (p.y_cm - float(w["y_cm"])) ** 2) ** 0.5
            places.append(off)
            ok = ok and off <= 1.0
            line += (f", at {p.x_cm:+.1f}, {p.y_cm:+.1f} cm instead of "
                     f"{float(w['x_cm']):+.1f}, {float(w['y_cm']):+.1f} ({off:.1f} cm off)")
        if p.end - p.start > 120:
            line += f", drift {p.drift_kg:+.2f} kg in {(p.end - p.start) / 60:.0f} min"
        notes.append(("ok       " if ok else "PROBLEM  ") + line)
    worst = max(abs(p.kg - float(w["known_kg"])) / max(0.5, 0.01 * float(w["known_kg"]))
                for p, w in zip(loaded, placed, strict=True))
    mark, unit = MARKS["Weight on the deck"]
    rows.append(Row("Weight on the deck", len(errors), statistics.fmean(errors), statistics.pstdev(errors),
                    max(errors, key=abs), unit, mark, "pass" if worst <= 1 else "fail"))
    if places:
        mark, unit = MARKS["COP position"]
        rows.append(Row("COP position", len(places), statistics.fmean(places), statistics.pstdev(places),
                        max(places), unit, mark, "pass" if max(places) <= mark else "fail"))
    if empty:
        notes.append("Empty deck read " + ", ".join(f"{p.kg:+.2f}" for p in empty) + " kg")
    return rows, notes


def compare_belt(passes: Sequence[float], length_m: float, kph: float) -> tuple[Row, float]:
    if len(passes) < 4:
        raise Refused("Mark the tape at least 4 times (key T).")
    turns = [b - a for a, b in zip(passes, passes[1:], strict=False)]
    if max(turns) > 1.5 * statistics.median(turns):
        raise Refused("One turn is much longer than the rest: a tape pass was probably missed.")
    true = 3.6 * length_m * len(turns) / (passes[-1] - passes[0])
    errors = [100 * (kph - 3.6 * length_m / d) / (3.6 * length_m / d) for d in turns]
    mark, unit = MARKS["Belt speed"]
    row = judge("Belt speed", errors, mark, unit, min_n=3, note=f"shown {kph:g}, really {true:.3f} km/h")
    return row, true


def compare_readings(lines: list[dict[str, str]]) -> list[Row]:
    groups: dict[str, list[float]] = {}
    for line in lines:
        if not line.get("screen", "").strip() or not line.get("reference", "").strip():
            continue
        name = line["metric"].strip()
        if name not in READING_MARKS:
            raise Refused(f"Unknown metric '{name}'. Use one of: {', '.join(READING_MARKS)}")
        a, b = float(line["screen"]), float(line["reference"])
        if READING_MARKS[name][1] == "pct":
            if b == 0:
                raise Refused(f"{name}: a reference of 0 cannot be judged in per cent.")
            groups.setdefault(name, []).append(100 * (a - b) / b)
        else:
            groups.setdefault(name, []).append(a - b)
    return [judge(name, errs, READING_MARKS[name][0], "%" if READING_MARKS[name][1] == "pct" else
                  name.rsplit("_", 1)[-1] if "_" in name else "", min_n=3) for name, errs in groups.items()]


def compare_labels(a: Labels, b: Labels) -> list[Row]:
    rows = []
    for kind in ("land", "lift", "stomp"):
        errors = []
        lost = 0
        for side in sorted({s for _, s in a.events.get(kind, []) + b.events.get(kind, [])}):
            x, y = a.times(kind, side), b.times(kind, side)
            pairs = match(x, y, 0.25)
            lost += len(x) + len(y) - 2 * len(pairs)
            errors += [1000 * (y[j] - x[i]) for i, j in pairs]
        if errors:
            rows.append(judge(f"Marking: {kind}", errors, 10.0, "ms", min_n=3,
                              note=f"{lost} marks have no partner" if lost else ""))
    return rows


# ---- report --------------------------------------------------------------------------------------


def write_report(out: Path) -> str:
    saved = [json.loads(p.read_text(encoding="utf-8")) for p in sorted(RESULTS.glob("*.json"))]
    if not saved:
        raise Refused("No results yet.")
    lines = ["# Metric validation results", "",
             "Written by `tools/validation/compare.py report`. Errors are the console minus the reference.",
             "Pass marks are explained in `docs/metric-test-plan.md`.", "",
             "| Metric | Takes | Comparisons | Average error by take | Worst single error | Mark | Verdict |",
             "|---|---|---|---|---|---|---|"]
    by: dict[str, list[tuple[str, dict[str, Any]]]] = {}
    for s in saved:
        for r in s["rows"]:
            name = r["metric"] + (f" ({r['note']})" if r["note"] in ("step counter", "step timing") else "")
            by.setdefault(name, []).append((s["name"], r))
    order = ("fail", "fixable offset", "not enough data", "pass")
    for metric, items in by.items():
        verdicts = [r["verdict"] for _, r in items]
        overall = next(o for o in order if any(v.startswith(o) for v in verdicts))
        if len(set(verdicts)) > 1:
            overall += f" ({sum(v == 'pass' for v in verdicts)} of {len(verdicts)} takes pass)"
        means = [r["mean"] for _, r in items]
        span = f"{means[0]:+.2f}" if len(means) == 1 else f"{min(means):+.2f} to {max(means):+.2f}"
        worst = max((r["worst"] for _, r in items), key=abs)
        first = items[0][1]
        lines.append(f"| {metric} | {len(items)} | {sum(r['n'] for _, r in items)} | {span} | {worst:+.2f} "
                     f"| {first['mark']:g} {first['unit']} | {overall} |")
    problems = [(s["name"], c) for s in saved for c in s["checks"] if c[1] != "ok"]
    if problems:
        lines += ["", "## Checks that need a look", ""]
        lines += [f"- **{name}** — {c[0]}: {c[2]}" for name, c in problems]
    text = "\n".join(lines) + "\n"
    out.write_text(text, encoding="utf-8")
    return text


# ---- command line -----------------------------------------------------------------------------------


def _csv(path: Path) -> list[dict[str, str]]:
    with open(path, encoding="utf-8-sig", newline="") as f:
        return [r for r in csv.DictReader(f) if any((v or "").strip() for v in r.values())]


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("check")
    p.add_argument("session", type=Path)
    p = sub.add_parser("take")
    p.add_argument("session", type=Path)
    p.add_argument("labels", type=Path)
    p.add_argument("--true-kph", type=float, help="the belt's measured speed, from the belt command")
    p = sub.add_parser("labels")
    p.add_argument("a", type=Path)
    p.add_argument("b", type=Path)
    p = sub.add_parser("deck")
    p.add_argument("recording", type=Path)
    p.add_argument("weights", type=Path)
    p.add_argument("--calibration", type=Path, required=True,
                   help="a session folder made with the same calibration")
    p = sub.add_parser("belt")
    p.add_argument("labels", type=Path)
    p.add_argument("--length-m", type=float, required=True)
    p.add_argument("--kph", type=float, required=True, help="the speed on the screen")
    p = sub.add_parser("readings")
    p.add_argument("readings", type=Path)
    p = sub.add_parser("report")
    p.add_argument("--out", type=Path, default=HERE.parents[1] / "reports" / "Metric validation results.md")
    a = parser.parse_args(argv)

    try:
        if a.command == "check":
            r = replay(a.session)
            checks = self_checks(r)
            show(f"Session {a.session.name}", [], checks)
            save("check", a.session.name, [], checks)
        elif a.command == "take":
            r = replay(a.session)
            labels = read_labels(a.labels)
            sync = synchronise(labels.times("stomp"), impacts(r.t, r.total, r.rate))
            rows, notes = compare_take(r, labels, sync, a.true_kph)
            checks = self_checks(r)
            show(f"{a.labels.stem} against session {a.session.name}", rows, checks)
            print(f"\nClocks lined up from {sync.n} stomps, {sync.residual_ms:.1f} ms apart on average.")
            if sync.n < 6:
                print("Only one group of stomps: slow drift between the clocks was not checked.")
            print("\n".join(notes))
            save("take", a.labels.stem, rows, checks, notes=notes, sync=vars(sync), session=a.session.name)
        elif a.command == "labels":
            rows = compare_labels(read_labels(a.a), read_labels(a.b))
            show("Second marking minus first", rows)
            save("labels", a.a.stem, rows)
        elif a.command == "deck":
            meta = json.loads((a.calibration / "session.json").read_text(encoding="utf-8"))
            rec = json.loads((a.recording / "meta.json").read_text(encoding="utf-8"))
            samples, _, _ = read_raw(a.recording, float(rec["nominal_rate_hz"]))
            profile = CalibrationProfile.from_dict(meta["calibration"])
            size = meta.get("deck") or {"length_m": DECK_LENGTH_M, "width_m": DECK_WIDTH_M}
            found = plateaus([(s.t_us - samples[0].t_us) / US for s in samples],
                             [profile.cell_kg(s.values) for s in samples], size["length_m"], size["width_m"])
            rows, notes = compare_deck(found, _csv(a.weights))
            show(f"Known weights, {a.recording.name}", rows)
            print("\n".join(notes))
            save("deck", a.recording.name, rows, notes=notes)
        elif a.command == "belt":
            row, true = compare_belt(read_labels(a.labels).times("tape"), a.length_m, a.kph)
            show(f"Belt, {a.labels.stem}", [row])
            save("belt", a.labels.stem, [row], shown_kph=a.kph, true_kph=true)
        elif a.command == "readings":
            rows = compare_readings(_csv(a.readings))
            show("Screen against reference", rows)
            save("readings", a.readings.stem, rows)
        elif a.command == "report":
            print(write_report(a.out))
    except Refused as error:
        print(f"Cannot compare: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
