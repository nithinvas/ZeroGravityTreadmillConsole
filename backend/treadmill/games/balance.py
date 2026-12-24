"""Balance boat: the patient's left/right weight share, live, for a game.

The game on screen is a boat on a river that drifts toward whichever side the
patient leans on. This module turns the load cells into the one number that
steers it -- the share of the weight on the right foot -- and keeps the record
of how evenly the patient walked while playing.

The share itself comes from `treadmill.gait.share.ShareMeter`, which the
Balance panel in every session uses too.
"""

from __future__ import annotations

import csv
import datetime as dt
import json
import statistics
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from treadmill.gait.share import BLOCK_S, ShareMeter

GAMES = ("balance-boat", "star-reach")
#: Played standing still with the belt stopped: weight shifts to targets.
STANDING_GAMES = ("star-reach",)
#: How far from the target split still counts as level, per level. Level 3
#: keeps level 2's band; its difference is coins placed off the middle line.
LEVEL_BAND = {1: 0.06, 2: 0.04, 3: 0.04}
LEVELS = tuple(LEVEL_BAND)
DURATIONS_S = (120, 180, 300)

#: How long the balance point is taken over.
NEUTRAL_S = 10.0
#: Star reach: how long each lean is held while its reach is taken...
REACH_S = 4.0
#: ...and how far past the balance point it must get to count, m.
MIN_REACH_M = 0.02
#: The record keeps one row this often while playing.
TIMELINE_EVERY_S = 0.1

FILE_NAME = "game.json"
CSV_NAME = "game.csv"
PHASES = ("setup", "neutral", "ready", "playing", "finished")


def _now_iso() -> str:
    return dt.datetime.now(dt.UTC).isoformat(timespec="seconds")


class BalanceGame:
    """The share signal, the balance point and the record of one game session."""

    def __init__(self, directory: Path | None, *, width_m: float, target_right: float = 0.5,
                 level: int = 1, duration_s: float = 180.0, game: str = "balance-boat",
                 belt: Callable[[], float | None] = lambda: None) -> None:
        if game not in GAMES:
            raise ValueError(f"Unknown game {game!r}.")
        if level not in LEVEL_BAND:
            raise ValueError("The level is 1, 2 or 3.")
        if not 0.2 <= target_right <= 0.8:
            raise ValueError("The target split is between 20/80 and 80/20.")
        self.directory = directory
        self.game = game
        self.width_m = width_m
        self.target_right = target_right
        self.level = level
        self.band = LEVEL_BAND[level]
        self.duration_s = duration_s
        self._belt = belt
        self.session: Any = None
        self.phase = "setup"
        self.started_at: str | None = None
        self.saved = False

        self.meter = ShareMeter(width_m, standing_only=game in STANDING_GAMES)
        self._neutral_until: float | None = None
        self._neutral_started: float | None = None
        self._neutral_x: list[tuple[float, float]] = []
        self.neutral: dict[str, Any] | None = None
        #: Star reach: how far the patient can comfortably lean each way.
        self.reach: dict[str, float | None] = {"left": None, "right": None}
        self.reach_reason: str | None = None
        self._reach_side: str | None = None
        self._reach_started = 0.0
        self._reach_x: list[float] = []
        #: Per-side figures from the screen (stars caught, time to reach...).
        self.detail: dict[str, float] = {}

        self._play_started_t: float | None = None
        #: The screen's running score, so a game ended from the top bar (or a
        #: screen reloaded mid-game) keeps the coins already won.
        self.score: dict[str, float] = {"coins": 0, "rocks": 0, "played_s": 0.0}
        self._next_row_t = 0.0
        self.rows: list[tuple[float, float | None, bool, float | None, str]] = []
        self.result: dict[str, Any] | None = None

    # ---- feeding ---------------------------------------------------------------

    def add(self, t_us: int, cell_kg: Sequence[float]) -> None:
        if not self.meter.add(t_us, cell_kg):
            return
        now = self.meter.t
        self._neutral_step(now, [] if self.state == "empty" else self.meter.loaded)
        self._reach_step(now)
        self._record(now)

    # The meter's readings, under the names the rest of the game uses.
    @property
    def state(self) -> str:
        return self.meter.state

    @property
    def share_right(self) -> float | None:
        return self.meter.share_right

    @property
    def load_kg(self) -> float:
        return self.meter.load_kg

    @property
    def _t(self) -> float:
        return self.meter.t

    @property
    def _lanes(self) -> tuple[float, float] | None:
        return self.meter.lanes

    # ---- the balance point -----------------------------------------------------

    def start_neutral(self) -> dict[str, Any]:
        """Takes the next 10 s as the patient's even, natural stance or walk."""
        if self.phase in ("playing", "finished"):
            raise RuntimeError("The game has already started.")
        self.phase = "neutral"
        self._neutral_started = self._t
        self._neutral_until = self._t + NEUTRAL_S
        self._neutral_x = []
        return self.live()

    def _neutral_step(self, now: float, loaded: list[tuple[float, float, float]]) -> None:
        if self._neutral_until is None:
            return
        if loaded and loaded[-1][0] == now:
            _, x, total = loaded[-1]
            self._neutral_x.append((x, total))
        if now < self._neutral_until:
            return
        self._neutral_until = None
        if len(self._neutral_x) < 0.5 * NEUTRAL_S / BLOCK_S:
            self.phase = "setup"
            self.neutral = {"ok": False, "reason": "Nobody was on the deck long enough."}
            return
        weight = sum(w for _, w in self._neutral_x)
        mean_x = sum(x * w for x, w in self._neutral_x) / weight
        walking = self.state == "walking"
        if not walking:
            self.meter.balance_x = mean_x
        self.neutral = {
            "ok": True,
            "walking": walking,
            "centre_x_m": round(mean_x, 4),
            "lanes_m": [round(v, 4) for v in self._lanes] if self._lanes else None,
            "share_right": None if self.share_right is None else round(self.share_right, 3),
        }
        self.phase = "ready"

    # ---- star reach: how far each way -----------------------------------------

    def start_reach(self, side: str) -> dict[str, Any]:
        """Takes the next few seconds as the patient leaning as far as is
        comfortable toward one side. Targets are then placed within that reach."""
        if side not in ("left", "right"):
            raise ValueError("The side is left or right.")
        if self.phase in ("playing", "finished"):
            raise RuntimeError("The game has already started.")
        if self.meter.balance_x is None:
            raise RuntimeError("Set the balance point first, standing still.")
        self._reach_side = side
        self._reach_started = self._t
        self._reach_x = []
        self.reach_reason = None
        return self.live()

    def _reach_step(self, now: float) -> None:
        side = self._reach_side
        if side is None:
            return
        if self.state != "empty" and self.meter.x is not None:
            self._reach_x.append(self.meter.x)
        if now < self._reach_started + REACH_S:
            return
        self._reach_side = None
        centre = self.meter.balance_x
        if centre is None or len(self._reach_x) < 0.5 * REACH_S / BLOCK_S:
            self.reach_reason = "Nobody was standing on the deck long enough."
            return
        xs = sorted(self._reach_x)
        # The far end of the lean, ignoring the odd wobble past it.
        far = xs[int(0.1 * (len(xs) - 1))] if side == "left" else xs[int(0.9 * (len(xs) - 1))]
        distance = (centre - far) if side == "left" else (far - centre)
        if distance < MIN_REACH_M:
            self.reach_reason = f"That was hardly a lean: shift the weight onto the {side} leg and hold."
            return
        self.reach[side] = round(distance, 4)
        left, right = self.reach["left"], self.reach["right"]
        if left is not None and right is not None:
            self.meter.feet_x = (centre - left, centre + right)

    # ---- playing ---------------------------------------------------------------

    def start(self) -> dict[str, Any]:
        if self.phase == "finished":
            raise RuntimeError("This game has finished.")
        if self.phase == "playing":
            return self.live()
        self.phase = "playing"
        self._neutral_until = None
        self._reach_side = None
        self.started_at = _now_iso()
        self._play_started_t = self._t
        self._next_row_t = self._t
        return self.live()

    def in_band(self) -> bool:
        return (self.state != "empty" and self.share_right is not None
                and abs(self.share_right - self.target_right) <= self.band)

    def _record(self, now: float) -> None:
        if self.phase != "playing" or self._play_started_t is None or now < self._next_row_t:
            return
        # Stepped on, not reset from now, so the rows stay ten a second even
        # though blocks end every 20 ms.
        self._next_row_t = max(self._next_row_t + TIMELINE_EVERY_S, now)
        share = None if self.state == "empty" else self.share_right
        self.rows.append((now - self._play_started_t, share, self.in_band(), self._belt(), self.state))

    def finish(self, coins: int = 0, rocks: int = 0, played_s: float | None = None,
               status: str = "complete", detail: dict[str, float] | None = None) -> dict[str, Any]:
        """Ends the game and saves it. Coins and rocks come from the screen."""
        if self.phase == "finished" and self.result is not None:
            return self.result
        self.phase = "finished"
        if detail:
            self.detail = {k: float(v) for k, v in detail.items()}
        on_deck = [r for r in self.rows if r[1] is not None]
        shares = [r[1] for r in on_deck if r[1] is not None]
        self.result = {
            "game": self.game,
            "status": status,
            "started_at": self.started_at,
            "level": self.level,
            "target_right": self.target_right,
            "band": self.band,
            "duration_s": self.duration_s,
            "played_s": round(played_s if played_s is not None
                              else (self.rows[-1][0] if self.rows else 0.0), 1),
            "coins": int(coins),
            "rocks": int(rocks),
            "on_deck_s": round(len(on_deck) * TIMELINE_EVERY_S, 1),
            "time_in_band_percent": (round(100 * sum(1 for r in on_deck if r[2]) / len(on_deck), 1)
                                     if on_deck else None),
            "mean_share_right": round(statistics.fmean(shares), 3) if shares else None,
            "median_share_right": round(statistics.median(shares), 3) if shares else None,
            "neutral": self.neutral,
            "reach_m": self.reach if self.game in STANDING_GAMES else None,
            "detail": self.detail or None,
            # One point a second for the report's chart; game.csv has them all.
            "timeline": self._per_second(),
        }
        self._save()
        return self.result

    def _per_second(self) -> list[list[float]]:
        buckets: dict[int, list[float]] = {}
        for t, share, _band, _belt, _state in self.rows:
            if share is not None:
                buckets.setdefault(int(t), []).append(share)
        return [[float(sec), round(statistics.fmean(v), 3)] for sec, v in sorted(buckets.items())]

    def report_score(self, coins: int, rocks: int, played_s: float,
                     detail: dict[str, float] | None = None) -> dict[str, Any]:
        """The screen's score so far, sent as it plays."""
        if self.phase != "playing":
            raise RuntimeError("No game is being played.")
        self.score = {"coins": max(0, int(coins)), "rocks": max(0, int(rocks)),
                      "played_s": max(0.0, min(float(played_s), self.duration_s))}
        if detail:
            self.detail = {k: float(v) for k, v in detail.items()}
        return self.live()

    def stop(self) -> dict[str, Any] | None:
        """The session ended: keep whatever was played, with the last score the screen sent."""
        if self.phase == "finished":
            return self.result
        if self.phase != "playing":
            return None
        return self.finish(int(self.score["coins"]), int(self.score["rocks"]),
                           self.score["played_s"] or None, status="ended early",
                           detail=self.detail or None)

    def _save(self) -> None:
        if self.directory is None or self.saved:
            return
        (self.directory / FILE_NAME).write_text(json.dumps(self.result, indent=2), encoding="utf-8")
        with (self.directory / CSV_NAME).open("w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(("t_s", "share_right", "target_right", "in_band", "belt_kph", "state"))
            for t, share, band, belt, state in self.rows:
                w.writerow((f"{t:.2f}", "" if share is None else f"{share:.3f}", self.target_right,
                            int(band), "" if belt is None else belt, state))
        self.saved = True

    # ---- reading ---------------------------------------------------------------

    def live(self) -> dict[str, Any]:
        progress = None
        if self._neutral_until is not None and self._neutral_started is not None:
            progress = round(min(1.0, (self._t - self._neutral_started) / NEUTRAL_S), 2)
        return {
            "game": self.game,
            "phase": self.phase,
            "state": self.state,
            "share_right": None if self.share_right is None or self.state == "empty"
                           else round(self.share_right, 3),
            "load_kg": round(self.load_kg, 1),
            "target_right": self.target_right,
            "band": self.band,
            "in_band": self.in_band(),
            "level": self.level,
            "duration_s": self.duration_s,
            "neutral_progress": progress,
            "neutral": self.neutral,
            "standing_game": self.game in STANDING_GAMES,
            "balance_set": self.meter.balance_x is not None,
            "reach": {
                "left_m": self.reach["left"],
                "right_m": self.reach["right"],
                "capturing": self._reach_side,
                "progress": (round(min(1.0, (self._t - self._reach_started) / REACH_S), 2)
                             if self._reach_side else None),
                "reason": self.reach_reason,
            } if self.game in STANDING_GAMES else None,
            "score": self.score,
            "result": self.result,
        }


def load(directory: Path) -> dict[str, Any] | None:
    path = directory / FILE_NAME
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))  # type: ignore[no-any-return]
    except (OSError, ValueError):
        return None
