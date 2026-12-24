"""Balance boat: the weight-share signal it steers by, and the game session record."""

from __future__ import annotations

import json
import statistics
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from treadmill.api.app import create_app
from treadmill.belt.controller import TreadmillController
from treadmill.belt.link import SimulatedTreadmill
from treadmill.device.gait_model import GaitModel, GaitParams
from treadmill.device.simulator import CELL_COUNTS_PER_KG, ZERO_OFFSETS, SimulatedBoard
from treadmill.games.balance import NEUTRAL_S, REACH_S, BalanceGame
from treadmill.logs import setup_logging
from treadmill.service import Console, ConsoleConfig

RATE = 500.0
LENGTH, WIDTH = 0.77, 0.48


def corners(kg: float, x: float, y: float) -> tuple[float, float, float, float]:
    """The four corner loads that put `kg` at (x, y): the COP formula backwards."""
    a, b = x / (WIDTH / 2), y / (LENGTH / 2)
    return (kg / 4 * (1 - a + b), kg / 4 * (1 + a + b), kg / 4 * (1 + a - b), kg / 4 * (1 - a - b))


class Walker:
    """The simulator's two-footed walker on a deck, feeding a game."""

    def __init__(self, game: BalanceGame, **params: float) -> None:
        self.game = game
        self.model = GaitModel(GaitParams(wander_m=0.005, **params))  # type: ignore[arg-type]
        self.t = 0.0
        self.offset_x = 0.0

    def walk(self, seconds: float, every_s: float = 0.1) -> list[float]:
        """Walks; returns the share the game read every `every_s` (once it has one)."""
        seen: list[float] = []
        end = self.t + seconds
        next_read = self.t
        while self.t < end:
            kg, x, y = self.model.at(self.t)
            self.game.add(int(self.t * 1e6), corners(kg, x + self.offset_x, y))
            if self.t >= next_read:
                next_read += every_s
                if self.game.share_right is not None and self.game.state != "empty":
                    seen.append(self.game.share_right)
            self.t += 1 / RATE
        return seen

    def stand(self, seconds: float, kg: float, x: float) -> list[tuple[float, float]]:
        out = []
        end = self.t + seconds
        while self.t < end:
            self.game.add(int(self.t * 1e6), corners(kg, x, 0.0))
            out.append((self.t, self.game.share_right or 0.0))
            self.t += 1 / RATE
        return out

    def empty(self, seconds: float) -> None:
        end = self.t + seconds
        while self.t < end:
            self.game.add(int(self.t * 1e6), (0.3, -0.2, 0.1, 0.0))
            self.t += 1 / RATE


@pytest.mark.parametrize(("left", "right"), [(1.0, 1.0), (1.0, 1.5), (1.5, 1.0), (1.0, 1.22)])
def test_walking_the_share_is_each_foots_load(left: float, right: float) -> None:
    w = Walker(BalanceGame(None, width_m=WIDTH), belt_kph=2.0, left_load=left, right_load=right)
    w.walk(10)
    seen = w.walk(20)
    assert w.game.state == "walking"
    assert statistics.fmean(seen) == pytest.approx(right / (left + right), abs=0.015)
    assert statistics.pstdev(seen) < 0.03        # steady enough to steer a boat by


def test_walking_off_centre_does_not_change_the_share() -> None:
    w = Walker(BalanceGame(None, width_m=WIDTH), belt_kph=1.0, right_load=1.5)
    w.offset_x = 0.06                            # six centimetres right of the middle
    w.walk(10)
    assert statistics.fmean(w.walk(20)) == pytest.approx(0.6, abs=0.015)


def test_standing_the_share_follows_a_weight_shift_within_a_second() -> None:
    game = BalanceGame(None, width_m=WIDTH)
    w = Walker(game)
    w.stand(3, 70, 0.0)
    assert game.state == "standing" and game.share_right == pytest.approx(0.5, abs=0.01)
    shifted = w.stand(1.5, 70, 0.014)            # 1.4 cm right: 60 % on the right foot
    half = [s for t, s in shifted if t >= shifted[0][0] + 0.5]
    one = [s for t, s in shifted if t >= shifted[0][0] + 1.0]
    assert half[0] > 0.55                        # more than halfway in half a second
    assert one[0] > 0.58
    assert shifted[-1][1] == pytest.approx(0.6, abs=0.01)


def test_an_empty_deck_reads_empty_and_counts_no_time() -> None:
    game = BalanceGame(None, width_m=WIDTH)
    w = Walker(game, belt_kph=2.0)
    w.walk(6)
    game.start()
    w.empty(3)
    live = game.live()
    assert live["state"] == "empty" and live["share_right"] is None and live["in_band"] is False
    w.walk(6)
    result = game.finish(coins=3, rocks=1)
    assert result["on_deck_s"] < result["played_s"] - 2


def test_the_balance_point_is_taken_over_ten_seconds() -> None:
    game = BalanceGame(None, width_m=WIDTH)
    w = Walker(game)
    w.stand(2, 70, 0.01)
    game.start_neutral()
    assert game.phase == "neutral"
    w.stand(NEUTRAL_S / 2, 70, 0.01)
    assert 0.4 < (game.live()["neutral_progress"] or 0) < 0.6
    w.stand(NEUTRAL_S / 2 + 0.1, 70, 0.01)
    assert game.phase == "ready" and game.neutral is not None and game.neutral["ok"] is True
    # Standing where they stood evenly now reads even, though it is off the middle.
    w.stand(1, 70, 0.01)
    assert game.share_right == pytest.approx(0.5, abs=0.01)


def test_nobody_on_the_deck_for_the_balance_point_says_so() -> None:
    game = BalanceGame(None, width_m=WIDTH)
    w = Walker(game)
    game.start_neutral()
    w.empty(NEUTRAL_S + 0.5)
    assert game.phase == "setup" and game.neutral == {
        "ok": False, "reason": "Nobody was on the deck long enough."}


def test_a_target_split_moves_what_counts_as_level(tmp_path: Path) -> None:
    game = BalanceGame(tmp_path, width_m=WIDTH, target_right=0.4, level=2, duration_s=120)
    w = Walker(game, belt_kph=2.0, left_load=1.5, right_load=1.0)    # 60/40, as asked
    w.walk(8)
    game.start()
    w.walk(20)
    result = game.finish(coins=12, rocks=0, played_s=20)
    assert result["time_in_band_percent"] > 90
    assert result["mean_share_right"] == pytest.approx(0.4, abs=0.015)
    assert result["band"] == 0.04 and result["target_right"] == 0.4
    saved = json.loads((tmp_path / "game.json").read_text())
    assert saved["coins"] == 12 and saved["status"] == "complete"
    assert 20 <= len(saved["timeline"]) <= 21 and saved["timeline"][5][1] == pytest.approx(0.4, abs=0.03)
    rows = (tmp_path / "game.csv").read_text().splitlines()
    assert rows[0] == "t_s,share_right,target_right,in_band,belt_kph,state"
    assert 190 <= len(rows) - 1 <= 210            # ten rows a second


def test_an_even_walk_misses_a_lopsided_target() -> None:
    game = BalanceGame(None, width_m=WIDTH, target_right=0.35, level=1)
    w = Walker(game, belt_kph=2.0)
    w.walk(8)
    game.start()
    w.walk(10)
    assert game.finish()["time_in_band_percent"] < 10


def test_bad_settings_are_refused() -> None:
    with pytest.raises(ValueError):
        BalanceGame(None, width_m=WIDTH, level=4)
    with pytest.raises(ValueError):
        BalanceGame(None, width_m=WIDTH, target_right=0.9)
    with pytest.raises(ValueError):
        BalanceGame(None, width_m=WIDTH, game="tennis")


# ---- through the console and the API ----------------------------------------


def wait_for(predicate, timeout_s: float = 4.0) -> bool:  # type: ignore[no-untyped-def]
    end = time.monotonic() + timeout_s
    while time.monotonic() < end:
        if predicate():
            return True
        time.sleep(0.05)
    return False


def test_a_game_session_is_played_saved_and_listed(tmp_path: Path) -> None:
    setup_logging(None, console=False)
    console = Console(SimulatedBoard(rate_hz=RATE, cadence_spm=110.0),
                      ConsoleConfig(data_dir=tmp_path, nominal_rate_hz=RATE),
                      TreadmillController(SimulatedTreadmill(broadcast_s=0.2)))
    with TestClient(create_app(console)) as c:
        c.post("/api/calibration", json={"zeros": list(ZERO_OFFSETS),
                                         "counts_per_kg": list(CELL_COUNTS_PER_KG)})
        assert c.post("/api/sessions", json={
            "patient_name": "Asha", "patient_id": "P-9", "without_treadmill": True,
            "kind": "game", "game": "tennis"}).status_code == 400
        started = c.post("/api/sessions", json={
            "patient_name": "Asha", "patient_id": "P-9", "without_treadmill": True,
            "kind": "game", "game": "balance-boat", "game_target_right": 0.5,
            "game_level": 2, "game_duration_s": 120})
        assert started.status_code == 200, started.text

        with c.websocket_connect("/ws/game") as ws:
            first = ws.receive_json()
        assert first["game"]["phase"] == "setup" and first["game"]["level"] == 2
        assert "board_ok" in first and "belt_kph" in first

        assert c.post("/api/sessions/current/game/start").json()["phase"] == "playing"
        assert wait_for(lambda: len(console.game.rows) >= 5)  # type: ignore[union-attr]
        # The screen's running score: what a reloaded screen resumes from.
        scored = c.post("/api/sessions/current/game/score",
                        json={"coins": 3, "rocks": 1, "played_s": 1.0}).json()
        assert scored["score"] == {"coins": 3, "rocks": 1, "played_s": 1.0}
        result = c.post("/api/sessions/current/game/finish",
                        json={"coins": 7, "rocks": 2, "played_s": 1.5}).json()
        assert result["coins"] == 7 and result["level"] == 2 and result["status"] == "complete"
        stopped = c.post("/api/sessions/current/stop", json={})
        assert stopped.status_code == 200, stopped.text
        sid = stopped.json()["meta"]["id"]

        report = c.get(f"/api/sessions/{sid}").json()
        assert report["game"]["coins"] == 7
        history = c.get("/api/patients/P-9/games").json()
        assert [g["session_id"] for g in history] == [sid]
        assert c.post("/api/sessions/current/game/start").status_code == 409   # nothing running


def test_ending_a_session_mid_game_keeps_what_was_played(tmp_path: Path) -> None:
    setup_logging(None, console=False)
    console = Console(SimulatedBoard(rate_hz=RATE, cadence_spm=110.0),
                      ConsoleConfig(data_dir=tmp_path, nominal_rate_hz=RATE),
                      TreadmillController(SimulatedTreadmill(broadcast_s=0.2)))
    with TestClient(create_app(console)) as c:
        c.post("/api/calibration", json={"zeros": list(ZERO_OFFSETS),
                                         "counts_per_kg": list(CELL_COUNTS_PER_KG)})
        c.post("/api/sessions", json={"patient_name": "Asha", "without_treadmill": True,
                                      "kind": "game", "game": "balance-boat"})
        c.post("/api/sessions/current/game/start")
        assert wait_for(lambda: len(console.game.rows) >= 3)  # type: ignore[union-attr]
        c.post("/api/sessions/current/game/score", json={"coins": 5, "rocks": 1, "played_s": 0.4})
        sid = c.post("/api/sessions/current/stop", json={}).json()["meta"]["id"]
        saved = c.get(f"/api/sessions/{sid}").json()["game"]
        # Ended from the top bar: the coins the screen had already won are kept.
        assert saved["status"] == "ended early"
        assert saved["coins"] == 5 and saved["rocks"] == 1 and saved["played_s"] == 0.4


# ---- Star reach: the standing game ----------------------------------------------------

def stand(game: BalanceGame, t: float, seconds: float, kg: float, x: float) -> float:
    end = t + seconds
    while t < end:
        game.add(int(t * 1e6), corners(kg, x, 0.0))
        t += 1 / RATE
    return t


def test_star_reach_needs_a_balance_point_before_the_reach() -> None:
    game = BalanceGame(None, width_m=WIDTH, game="star-reach")
    stand(game, 0.0, 2.0, 60.0, 0.0)
    with pytest.raises(RuntimeError, match="balance point"):
        game.start_reach("left")


def test_star_reach_maps_each_lean_onto_its_own_reach() -> None:
    game = BalanceGame(None, width_m=WIDTH, game="star-reach")
    t = stand(game, 0.0, 1.0, 60.0, 0.01)
    game.start_neutral()
    t = stand(game, t, NEUTRAL_S + 0.2, 60.0, 0.01)       # balance point 1 cm right of middle
    assert game.phase == "ready" and game.live()["balance_set"]
    game.start_reach("left")
    t = stand(game, t, 0.8, 60.0, -0.02)
    t = stand(game, t, 3.4, 60.0, -0.05)                  # leans 6 cm left of the balance point
    game.start_reach("right")
    t = stand(game, t, 0.8, 60.0, 0.03)
    t = stand(game, t, 3.4, 60.0, 0.05)                   # 4 cm right of it
    reach = game.live()["reach"]
    assert reach["left_m"] == pytest.approx(0.06, abs=0.002)
    assert reach["right_m"] == pytest.approx(0.04, abs=0.002)
    # Halfway to each reach reads a quarter of the way from even, each side.
    stand(game, t, 2.0, 60.0, 0.01 + 0.02)
    assert game.share_right == pytest.approx(0.75, abs=0.02)
    stand(game, t + 2.0, 2.0, 60.0, 0.01 - 0.03)
    assert game.share_right == pytest.approx(0.25, abs=0.02)


def test_a_reach_that_is_hardly_a_lean_is_refused() -> None:
    game = BalanceGame(None, width_m=WIDTH, game="star-reach")
    t = stand(game, 0.0, 1.0, 60.0, 0.0)
    game.start_neutral()
    t = stand(game, t, NEUTRAL_S + 0.2, 60.0, 0.0)
    game.start_reach("right")
    stand(game, t, REACH_S + 0.2, 60.0, 0.005)
    live = game.live()
    assert live["reach"]["right_m"] is None and "hardly a lean" in live["reach"]["reason"]


def test_star_reach_saves_the_per_side_figures(tmp_path: Path) -> None:
    game = BalanceGame(tmp_path, width_m=WIDTH, game="star-reach", duration_s=120)
    t = stand(game, 0.0, 1.0, 60.0, 0.0)
    game.start()
    stand(game, t, 5.0, 60.0, 0.02)
    game.report_score(7, 2, 5.0, {"caught_left": 3, "caught_right": 4, "reach_time_left_s": 2.1})
    saved = game.stop()
    assert saved is not None and saved["status"] == "ended early"
    assert saved["detail"]["caught_right"] == 4 and saved["coins"] == 7
    assert json.loads((tmp_path / "game.json").read_text())["game"] == "star-reach"


@pytest.mark.parametrize(("game", "belt_runs"), [("balance-boat", True), ("star-reach", False)])
def test_a_standing_game_never_starts_the_belt(tmp_path: Path, game: str, belt_runs: bool) -> None:
    setup_logging(None, console=False)
    console = Console(SimulatedBoard(rate_hz=RATE, cadence_spm=110.0),
                      ConsoleConfig(data_dir=tmp_path, nominal_rate_hz=RATE),
                      TreadmillController(SimulatedTreadmill(broadcast_s=0.2)))
    with TestClient(create_app(console)) as c:
        c.post("/api/calibration", json={"zeros": list(ZERO_OFFSETS),
                                         "counts_per_kg": list(CELL_COUNTS_PER_KG)})
        assert wait_for(lambda: console.treadmill.can_control)
        started = c.post("/api/sessions", json={"patient_name": "Asha", "kind": "game", "game": game})
        assert started.status_code == 200, started.text
        assert console.treadmill.running is belt_runs
        if not belt_runs:
            with c.websocket_connect("/ws/game") as ws:
                live = ws.receive_json()["game"]
            assert live["standing_game"] and live["reach"]["capturing"] is None
            assert c.post("/api/sessions/current/game/reach", json={"side": "left"}).status_code == 409
            assert c.post("/api/sessions/current/game/reach", json={"side": "up"}).status_code == 422
        c.post("/api/sessions/current/stop", json={})
