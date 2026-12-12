"""The COP test as a session runs it.

Started by the therapist from the session's COP tab, at the patient's
comfortable speed:

1. **Settling.** Nothing is recorded until the belt has held the current speed
   and offload for SETTLE_S, so the walk has settled into its own rhythm.
2. **Recording.** The four corner forces go onto the 100 Hz grid as they
   arrive (any board rate). Every PROGRESS_EVERY_S the part so far is
   analysed, for the progress count and the walk / jog status.
3. **Done** at TARGET_STRIDES usable strides, or MAX_S, whichever is first;
   or **stopped** by the therapist. Fewer than MIN_STRIDES is "too short".

A change of speed or offload (a new session condition) closes the running
part -- saved with its own result -- and starts a new part at the new
setting, settling first. Results are only ever compared at one speed and
offload, so a part never mixes two.

Each part is saved in the session folder as `cop-test-NN.csv` (the 100 Hz
forces, so it can be re-analysed when the analysis improves) and
`cop-test-NN.json` (result, answers, everything needed to read it later).
"""

from __future__ import annotations

import csv
import datetime as dt
import json
import logging
from collections.abc import Callable
from pathlib import Path
from typing import Any

from treadmill.cop import ANALYSIS_VERSION, analyse, gait_status, plot
from treadmill.cop.analyser import answer
from treadmill.cop.metrics import MIN_STRIDES, TARGET_STRIDES, rate_band
from treadmill.cop.resample import UniformResampler
from treadmill.logs import get_logger, log_event

log = get_logger("cop")

US_PER_S = 1_000_000
SETTLE_S = 30.0
MAX_S = 120.0
PROGRESS_EVERY_S = 2.0
#: An offload change larger than this (percentage points) starts a new part,
#: the same tolerance the advisor uses to call two tests comparable.
OFFLOAD_CHANGE_PCT = 5.0
#: Live trace shown while recording, s.
LIVE_TRACE_S = 8.0


class CopTest:
    def __init__(self, session: Any, *, offload: Callable[[], float | None],
                 history: Callable[[], list[dict[str, Any]]] | None = None,
                 target_strides: int = TARGET_STRIDES, max_s: float = MAX_S,
                 settle_s: float = SETTLE_S, inline: bool = True) -> None:
        """inline=False: progress is left for the caller to compute off the
        event loop (progress_job / apply_progress) instead of inside add()."""
        self.session = session
        self.directory: Path = session.directory
        self._offload = offload
        self._history = history or (lambda: [])
        self.target = target_strides
        self.max_s = max_s
        self.settle_s = settle_s
        self.test_id = _next_test_id(self.directory)
        self.state = "settling"
        self.parts: list[dict[str, Any]] = []
        self._cond_id: int | None = None
        self._cond_t: float | None = None           # when the current condition began, s
        self._now: float | None = None
        self._resampler: UniformResampler | None = None
        self._grid_t: list[float] = []
        self._grid_v: list[Any] = []
        self._part_t0: float | None = None
        self._next_progress: float = 0.0
        self._live: dict[str, Any] = {}
        self._part_meta: dict[str, Any] = {}
        self.inline = inline
        #: Set when a progress analysis is due and inline is False.
        self.progress_due = False
        self._part_token = 0
        log_event(log, logging.INFO, "cop.test_started", f"COP test {self.test_id} started",
                  session=session.id)

    # ---- feeding ---------------------------------------------------------------------

    def add(self, t_us: int, cell_kg: list[float]) -> None:
        if self.state in ("done", "stopped"):
            return
        t = t_us / US_PER_S
        self._now = t
        cond = self.session.conditions[-1]
        if cond["id"] != self._cond_id:
            if self.state == "recording":
                self._close_part("condition changed")
            self._cond_id = cond["id"]
            self._cond_t = self.session.start_us / US_PER_S + float(cond.get("start_s") or 0.0)
            self.state = "settling"
        if self.state == "settling":
            if self._cond_t is None or t - self._cond_t < self.settle_s:
                return
            if not cond.get("speed_kph"):
                return                                  # belt stopped: nothing to test
            self._begin_part(t, cond)
        assert self._resampler is not None
        for gt, gv in self._resampler.push(t, cell_kg):
            self._grid_t.append(gt)
            self._grid_v.append(gv)
        if t >= self._next_progress:
            self._next_progress = t + PROGRESS_EVERY_S
            if self._offload_moved():
                self._close_part("offload changed")
                self._cond_t = t                    # settle again at the new offload
                self.state = "settling"
                return
            if self.inline:
                self._progress()
            else:
                self.progress_due = True
        if self.state == "recording" and self._part_t0 is not None and t - self._part_t0 >= self.max_s:
            self._close_part("time")
            self.state = "done"

    def stop(self) -> dict[str, Any]:
        if self.state == "recording":
            self._close_part("stopped")
        self.state = "stopped" if self.state != "done" else "done"
        return self.live()

    # ---- parts -----------------------------------------------------------------------

    def _begin_part(self, t: float, cond: dict[str, Any]) -> None:
        self.state = "recording"
        self._resampler = UniformResampler()
        self._grid_t, self._grid_v = [], []
        self._part_t0 = t
        self._next_progress = t + PROGRESS_EVERY_S
        self._live = {}
        self._part_token += 1
        self._part_meta = {
            "speed_kph": cond.get("speed_kph"),
            "offload_pct": _round(self._offload(), 1),
            "incline_percent": cond.get("incline_percent"),
            "condition_id": cond.get("id"),
            "started_at": dt.datetime.now(dt.UTC).isoformat(timespec="seconds"),
            "t_start_s": round(t - self.session.start_us / US_PER_S, 2),
        }

    def _offload_moved(self) -> bool:
        was, now = self._part_meta.get("offload_pct"), self._offload()
        return was is not None and now is not None and abs(now - was) > OFFLOAD_CHANGE_PCT

    def progress_job(self) -> tuple[Callable[[], tuple[Any, dict[str, Any]]], tuple[int, int]] | None:
        """A snapshot of the part so far, as a job to run on another thread.

        Returns the job and a token; hand both results back to apply_progress.
        """
        self.progress_due = False
        if self.state != "recording" or len(self._grid_t) < 200:
            return None
        grid_t, grid_v = list(self._grid_t), list(self._grid_v)
        job = self._analyser_for(grid_t, grid_v)
        return job, (self._part_token, len(grid_t))

    def apply_progress(self, token: tuple[int, int], res: Any, metrics: dict[str, Any]) -> None:
        if self.state != "recording" or token[0] != self._part_token:
            return                                    # that part has closed meanwhile
        self._apply(res, metrics, token[1])

    def _analyser_for(self, grid_t: list[float], grid_v: list[Any]
                      ) -> Callable[[], tuple[Any, dict[str, Any]]]:
        deck = self.session.deck or {"length_m": 0.78, "width_m": 0.46}
        speed = self._part_meta.get("speed_kph")
        belt = speed / 3.6 if speed else None
        rate = self._resampler.measured_rate_hz if self._resampler else 0.0
        return lambda: analyse(grid_t, grid_v, length_m=deck["length_m"], width_m=deck["width_m"],
                               belt_m_s=belt, rate_hz=rate, already_gridded=True)

    def _analyse(self) -> tuple[Any, dict[str, Any]]:
        return self._analyser_for(self._grid_t, self._grid_v)()

    def _progress(self) -> None:
        if len(self._grid_t) < 200:
            return
        res, metrics = self._analyse()
        self._apply(res, metrics, len(self._grid_t))

    def _apply(self, res: Any, metrics: dict[str, Any], n: int) -> None:
        self._live = {
            "strides": metrics["quality"]["strides"],
            "status": gait_status(res),
            "rate_hz": metrics["quality"]["rate_hz"],
            "rate_band": metrics["quality"]["rate_band"],
            "plot": plot(res, last_s=LIVE_TRACE_S),
        }
        if metrics["quality"]["rate_band"] == "refused":
            self._close_part("board rate too low", (res, metrics, n))
            self.state = "stopped"
        elif metrics["quality"]["strides"] >= self.target:
            self._close_part("target reached", (res, metrics, n))
            self.state = "done"

    def _close_part(self, why: str, done: tuple[Any, dict[str, Any], int] | None = None) -> None:
        """Saves the part. `done` is an analysis already made of its first n grid
        samples; the part is then cut there, so the saved forces match the result."""
        if not self._grid_t:
            return
        if done is not None:
            res, metrics, n = done
            del self._grid_t[n:], self._grid_v[n:]
        else:
            res, metrics = self._analyse()
        number = _next_file_number(self.directory)
        part = dict(self._part_meta)
        enough = metrics["quality"]["enough"]
        part |= {
            "id": number,
            "test": self.test_id,
            "part": len(self.parts) + 1,
            "status": "complete" if enough else "too_short",
            "ended_because": why,
            "duration_s": round(self._grid_t[-1] - self._grid_t[0], 1),
            "deck": self.session.deck,
            "rate_hz": metrics["quality"]["rate_hz"],
            "version": ANALYSIS_VERSION,
            "metrics": metrics,
        }
        part["analysis"] = answer(metrics, speed_kph=part.get("speed_kph"),
                                  offload_pct=part.get("offload_pct"),
                                  history=self._history() + [p for p in self.parts])
        base = self.directory / f"cop-test-{number:02d}"
        try:
            with open(base.with_suffix(".csv"), "w", newline="", encoding="utf-8") as f:
                w = csv.writer(f)
                w.writerow(("time_s", "tl_kg", "tr_kg", "br_kg", "bl_kg"))
                t0 = self.session.start_us / US_PER_S
                for gt, gv in zip(self._grid_t, self._grid_v, strict=False):
                    w.writerow([round(gt - t0, 3)] + ([""] * 4 if gv is None else [round(v, 3) for v in gv]))
            tmp = base.with_suffix(".tmp")
            tmp.write_text(json.dumps(part, indent=1), encoding="utf-8")
            tmp.replace(base.with_suffix(".json"))
        except OSError as error:
            log_event(log, logging.ERROR, "cop.save_failed", f"Could not save the COP test: {error}")
        self.parts.append(part)
        log_event(log, logging.INFO, "cop.part_saved",
                  f"COP test {self.test_id} part {part['part']}: {metrics['quality']['strides']} strides "
                  f"at {part.get('speed_kph')} km/h ({why})", session=self.session.id)
        self._grid_t, self._grid_v = [], []
        self._resampler = None
        self._part_t0 = None

    # ---- reading ---------------------------------------------------------------------

    def live(self) -> dict[str, Any]:
        settle_left = None
        if self.state == "settling" and self._cond_t is not None and self._now is not None:
            settle_left = max(0.0, round(self.settle_s - (self._now - self._cond_t), 1))
        elapsed = (round(self._now - self._part_t0, 1)
                   if self.state == "recording" and self._now and self._part_t0 else None)
        live = self._live if self.state == "recording" else {}
        status = live.get("status")
        return {
            "test_id": self.test_id,
            "state": self.state,
            "settle_remaining_s": settle_left,
            "elapsed_s": elapsed,
            "max_s": self.max_s,
            "target_strides": self.target,
            "min_strides": MIN_STRIDES,
            "strides": live.get("strides", 0),
            "status": status,
            "jogging": status == "jogging",
            "rate_hz": live.get("rate_hz"),
            "rate_band": live.get("rate_band")
            or (rate_band(live["rate_hz"]) if live.get("rate_hz") else None),
            "speed_kph": self._part_meta.get("speed_kph") if self.state == "recording" else
            self.session.conditions[-1].get("speed_kph"),
            "plot": live.get("plot"),
            "parts": [part_summary(p) for p in self.parts],
            "result": self.parts[-1] if self.parts and self.state in ("done", "stopped") else None,
        }


def part_summary(p: dict[str, Any]) -> dict[str, Any]:
    q = (p.get("metrics") or {}).get("quality") or {}
    return {
        "id": p.get("id"), "test": p.get("test"), "part": p.get("part"), "status": p.get("status"),
        "speed_kph": p.get("speed_kph"), "offload_pct": p.get("offload_pct"),
        "strides": q.get("strides"), "duration_s": p.get("duration_s"),
        "verdicts": {a["key"]: a["verdict"] for a in (p.get("analysis") or {}).get("answers", [])},
    }


def load_parts(directory: Path) -> list[dict[str, Any]]:
    """Every saved COP test part in one session folder, in order."""
    out = []
    for path in sorted(directory.glob("cop-test-*.json")):
        try:
            out.append(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            continue
    return out


def _next_file_number(directory: Path) -> int:
    nums = [int(p.stem.rsplit("-", 1)[1]) for p in directory.glob("cop-test-*.json")
            if p.stem.rsplit("-", 1)[1].isdigit()]
    return max(nums, default=0) + 1


def _next_test_id(directory: Path) -> int:
    return max((p.get("test", 0) for p in load_parts(directory)), default=0) + 1


def _round(v: float | None, nd: int) -> float | None:
    return None if v is None else round(v, nd)
