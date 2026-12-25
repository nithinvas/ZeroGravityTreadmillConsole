"""The comparison tool against data whose answers are known.

    cd backend && .venv/bin/python -m pytest -q ../tools/validation/test_compare.py
"""

from __future__ import annotations

import dataclasses
import math
import random
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

import compare as c  # noqa: E402

from treadmill.device.base import Transfer  # noqa: E402
from treadmill.device.gait_model import GaitModel, GaitParams  # noqa: E402
from treadmill.protocol.decoder import encode_packet  # noqa: E402
from treadmill.protocol.health import StreamHealth  # noqa: E402

RATE = 976.5625
L, W = 0.78, 0.46
BW = 70.0
PROFILE = c.CalibrationProfile(zeros=(1000.0, -2000.0, 300.0, 0.0),
                               counts_per_kg=(16400.0, 16100.0, 16600.0, 16250.0), method="manual")
STOMPS = (3.0, 3.7, 5.2)            # uneven, as the plan asks
WALK_FROM, WALK_S = 8.0, 40.0
FRAME = 1 / 240


def corners(kg: float, x: float, y: float) -> list[float]:
    a, b = x / (W / 2), y / (L / 2)
    return [kg / 4 * (1 - a + b), kg / 4 * (1 + a + b), kg / 4 * (1 + a - b), kg / 4 * (1 - a - b)]


def stomping(t: float, at: list[float]) -> float:
    """Standing load, with a sharp 50 ms blow starting exactly at each time."""
    kg = BW
    for s in at:
        if 0 <= t - s < 0.05:
            kg += 0.9 * BW * math.sin(math.pi * (t - s) / 0.05)
    return kg


@dataclasses.dataclass
class Made:
    folder: Path
    lands: list[tuple[float, str]]
    lifts: list[tuple[float, str]]
    stomps: list[float]


def make_session(root: Path, **gait: float) -> Made:
    """A whole session, written by the console's own ActiveSession."""
    model = GaitModel(GaitParams(body_weight_kg=BW, cadence_spm=104, belt_kph=3.0, wander_m=0.004, **gait))
    rng = random.Random(4)
    end = WALK_FROM + WALK_S
    stomps = [*STOMPS, *(end + s for s in STOMPS)]
    details = c.SessionDetails(patient_name="T1", speed_kph=0.0, body_weight_kg=BW)
    folder = root / "20270101-100000-simulate"
    processor = c.StreamProcessor(StreamHealth(RATE), RATE)
    session = None
    truth: dict[float, tuple[float, str]] = {}
    n = round((end + 9) * RATE / 4)
    changes = [(WALK_FROM, 3.0), (end, 0.0)]
    for k in range(n):
        quads = []
        for i in range(4):
            t = (4 * k + i) / RATE
            if WALK_FROM <= t < end:
                kg, x, y = model.at(t - WALK_FROM)
                for start, stance, side, *_ in model._steps:
                    truth[start] = (stance, side)
            else:
                kg, x, y = stomping(t, stomps), 0.01, 0.0
            raw = [round(v * g + z + rng.gauss(0, 300)) for v, g, z in
                   zip(corners(kg, x, y), PROFILE.counts_per_kg, PROFILE.zeros, strict=True)]
            quads.append(tuple(raw))
        now_ns = 5_000_000_000 + round((4 * k + 3) / RATE * 1e9)
        transfer = Transfer(arrival_ns=now_ns, data=encode_packet(quads), segment=1)
        samples = processor.process(transfer)
        if session is None:
            session = c.ActiveSession(folder, details, PROFILE, {}, RATE, samples[0].t_us)
            session.set_deck(L, W)
        if changes and 4 * k / RATE >= changes[0][0]:
            session.add_condition(changes.pop(0)[1], "walk", 0.0, "speed")
        session.on_transfer(transfer)
        session.on_samples(samples)
    assert session is not None
    session.finish("completed")
    steps = [(WALK_FROM + s, WALK_FROM + s + d, side) for s, (d, side) in sorted(truth.items())]
    steps = [s for s in steps if s[0] > WALK_FROM + 3 and s[1] < end - 1]
    return Made(folder, [(a, s) for a, _, s in steps], [(b, s) for _, b, s in steps], stomps)


def write_labels(path: Path, made: Made, offset: float = 11.37, rate: float = 1.0, swap: bool = False) -> Path:
    """What a perfect marker would write: the video started `offset` s earlier, one frame at a time."""
    def video(t: float) -> float:
        return math.ceil((t + offset) * rate / FRAME - 1e-6) * FRAME
    lines = ["# take: 3A", "event,foot,time_s"]
    other = {"L": "R", "R": "L"} if swap else {"L": "L", "R": "R"}
    lines += [f"stomp,,{video(t):.5f}" for t in made.stomps]
    lines += [f"land,{other[s]},{video(t):.5f}" for t, s in made.lands]
    lines += [f"lift,{other[s]},{video(t):.5f}" for t, s in made.lifts]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


@pytest.fixture(scope="module")
def made(tmp_path_factory: pytest.TempPathFactory) -> Made:
    return make_session(tmp_path_factory.mktemp("session"))


@pytest.fixture(scope="module")
def played(made: Made) -> c.Replay:
    return c.replay(made.folder)


def line_up(r: c.Replay, labels: c.Labels) -> c.Sync:
    return c.synchronise(labels.times("stomp"), c.impacts(r.t, r.total, r.rate))


def test_replay_gives_exactly_what_the_console_saved(played: c.Replay) -> None:
    assert played.summary["steps_total"] == played.saved["steps_total"] > 50
    for a, b in zip(played.saved["blocks"], played.summary["blocks"], strict=True):
        assert a["cadence_spm"] == b["cadence_spm"]
    assert played.summary["timing"]["left"] == played.saved["timing"]["left"]
    assert played.summary["weight_bearing"]["session"] == played.saved["weight_bearing"]["session"]


def test_the_clocks_line_up_within_one_video_frame(made: Made, played: c.Replay, tmp_path: Path) -> None:
    sync = line_up(played, c.read_labels(write_labels(tmp_path / "a.csv", made)))
    assert sync.n == 6
    for t in (3.0, 25.0, 50.0):
        assert abs(sync.deck(t + 11.37) - t) < FRAME


def test_slow_clock_drift_is_followed(made: Made, played: c.Replay, tmp_path: Path) -> None:
    sync = line_up(played, c.read_labels(write_labels(tmp_path / "a.csv", made, rate=1.0002)))
    assert abs(sync.deck((50 + 11.37) * 1.0002) - 50) < FRAME


def test_a_walk_with_known_answers(made: Made, played: c.Replay, tmp_path: Path) -> None:
    labels = c.read_labels(write_labels(tmp_path / "a.csv", made))
    rows, notes = c.compare_take(played, labels, line_up(played, labels), 3.0)
    by = {(r.metric, r.note): r for r in rows}
    c.show("Simulated walker", rows)
    found = next(r for r in rows if r.metric == "Steps found")
    false = next(r for r in rows if r.metric == "False steps")
    assert found.mean == 0 and false.mean == 0
    assert abs(by[("Cadence", "")].mean) < 0.5
    assert abs(by[("Step length", "")].mean) < 1.0
    # Left and right are the same length here, so the side is not judged.
    assert "too even" in notes[-1]


def test_video_strides_from_marks() -> None:
    v = c.video_strides({"L": [0.0, 1.2], "R": [0.6, 1.8]}, {"L": [0.75], "R": [0.15, 1.35]})
    first = v[0]
    assert first.side == "L" and first.stance == pytest.approx(0.75) and first.stride == pytest.approx(1.2)
    assert first.single == pytest.approx(0.45)


def test_swapped_shoes_are_noticed(made: Made, played: c.Replay, tmp_path: Path) -> None:
    labels = c.read_labels(write_labels(tmp_path / "a.csv", made, swap=True))
    _, notes = c.compare_take(played, labels, line_up(played, labels), 3.0)
    assert any("swapped" in n for n in notes)


def test_another_sessions_video_is_refused(made: Made, played: c.Replay, tmp_path: Path) -> None:
    other = dataclasses.replace(made, stomps=[2.0, 3.1, 3.5, 70.0, 70.4, 72.1])
    with pytest.raises(c.Refused):
        line_up(played, c.read_labels(write_labels(tmp_path / "a.csv", other)))


def test_baked_in_slow_motion_is_refused(made: Made, played: c.Replay, tmp_path: Path) -> None:
    with pytest.raises(c.Refused):
        line_up(played, c.read_labels(write_labels(tmp_path / "a.csv", made, rate=8.0)))


def test_evenly_spaced_stomps_that_fit_twice_are_refused() -> None:
    hits = [(float(i), 50.0) for i in range(12)]
    with pytest.raises(c.Refused, match="more than one place"):
        c.synchronise([0.0, 1.0, 2.0], hits)


def test_a_limp_is_put_on_the_right_side(tmp_path: Path) -> None:
    t, strides = 0.0, []
    for _ in range(14):
        strides.append(("L", t, t + 0.80))
        strides.append(("R", t + 0.65, t + 1.35))
        t += 1.2
    lands = {s: [a for side, a, _ in strides if side == s] for s in "LR"}
    lifts = {s: [b for side, _, b in strides if side == s] for s in "LR"}
    v = c.video_strides(lands, lifts)
    left = [x.stance for x in v if x.side == "L"]
    right = [x.stance for x in v if x.side == "R"]
    assert min(left) > max(right)


# ---- the other stages -----------------------------------------------------------------


def bench(loads: list[tuple[float, float, float, float]], scale: float = 1.0
          ) -> tuple[list[float], list[list[float]]]:
    """(seconds, kg, x_cm, y_cm) one after another at 100 samples a second."""
    rng = random.Random(1)
    t, cells = [], []
    for secs, kg, x, y in loads:
        for _ in range(round(secs * 100)):
            t.append(len(t) / 100)
            cells.append([scale * v + rng.gauss(0, 0.05) for v in corners(kg, x / 100, y / 100)])
    return t, cells


def test_known_weights_are_found_in_order() -> None:
    t, cells = bench([(12, 0, 0, 0), (15, 20, 0, 0), (12, 0, 0, 0), (15, 20, 15, 30), (15, 20, -15, 30)])
    rows, notes = c.compare_deck(c.plateaus(t, cells, L, W), [
        {"place": "centre", "known_kg": "20", "x_cm": "0", "y_cm": "0"},
        {"place": "front right", "known_kg": "20", "x_cm": "15", "y_cm": "30"},
        {"place": "front left", "known_kg": "20", "x_cm": "-15", "y_cm": "30"}])
    assert [r.verdict for r in rows] == ["pass", "pass"]
    assert "Empty deck" in notes[-1]


def test_a_deck_that_reads_heavy_fails() -> None:
    t, cells = bench([(15, 60, 0, 0), (15, 80, 0, 0)], scale=1.03)
    rows, _ = c.compare_deck(c.plateaus(t, cells, L, W), [{"known_kg": "60"}, {"known_kg": "80"}])
    assert rows[0].verdict == "fail" and rows[0].mean == pytest.approx(3.0, abs=0.1)


def test_a_missing_weight_is_refused_not_guessed() -> None:
    t, cells = bench([(15, 20, 0, 0)])
    with pytest.raises(c.Refused, match="2 weights are listed but 1"):
        c.compare_deck(c.plateaus(t, cells, L, W), [{"known_kg": "20"}, {"known_kg": "40"}])


def test_belt_speed_from_tape_marks() -> None:
    passes = [i * 3.0 for i in range(11)]                    # 2.5 m every 3 s = 3.0 km/h
    row, true = c.compare_belt(passes, 2.5, 3.0)
    assert true == pytest.approx(3.0) and row.verdict == "pass"
    row, _ = c.compare_belt(passes, 2.5, 3.2)
    assert row.verdict == "fixable offset"
    with pytest.raises(c.Refused, match="missed"):
        c.compare_belt(passes[:4] + passes[5:], 2.5, 3.0)


def test_readings_typed_from_the_screen() -> None:
    rows = c.compare_readings([
        {"metric": "heart_rate_bpm", "screen": s, "reference": r}
        for s, r in (("80", "82"), ("95", "93"), ("101", "100"))
    ] + [{"metric": "heart_rate_bpm", "screen": "", "reference": "90"}])
    assert rows[0].n == 3 and rows[0].verdict == "pass"
    with pytest.raises(c.Refused, match="Unknown metric"):
        c.compare_readings([{"metric": "hart rate", "screen": "1", "reference": "1"}])


def test_verdicts() -> None:
    assert c.judge("x", [1.0] * 12, 2, "ms").verdict == "pass"
    assert c.judge("x", [31.0, 29.0] * 6, 20, "ms").verdict == "fixable offset"
    assert c.judge("x", [90.0, -20.0] * 6, 20, "ms").verdict == "fail"
    assert c.judge("x", [90.0, -90.0] * 6, 20, "ms").verdict == "fail: too scattered"
    assert c.judge("x", [1.0] * 3, 20, "ms").verdict == "not enough data"
