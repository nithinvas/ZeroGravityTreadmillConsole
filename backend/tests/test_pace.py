"""The comfortable speed test, against a simulated walker whose preferred speed is known."""

from __future__ import annotations

import json
import statistics
from pathlib import Path

from treadmill.device.gait_model import GaitModel, GaitParams
from treadmill.gait import pace
from treadmill.gait.pace import PaceTest

RATE = 250.0
LENGTH, WIDTH = 0.78, 0.46


def corners(kg: float, x: float, y: float) -> tuple[float, float, float, float]:
    """The four corner loads that put `kg` at (x, y): the COP formula backwards."""
    a, b = x / (WIDTH / 2), y / (LENGTH / 2)
    return (kg / 4 * (1 - a + b), kg / 4 * (1 + a + b), kg / 4 * (1 + a - b), kg / 4 * (1 - a - b))


class Rig:
    def __init__(self, preferred_kph: float, belt_kph: float, tmp: Path | None = None,
                 load_scale: float = 1.0, auto: bool = False) -> None:
        self.belt = belt_kph
        self.load_scale = load_scale
        self.gait = GaitModel(GaitParams(preferred_kph=preferred_kph, belt_kph=belt_kph, wander_m=0.005))
        self.test = PaceTest(tmp, belt=lambda: self.belt, length_m=LENGTH, width_m=WIDTH,
                             offload=lambda: 0.0, auto=auto)
        self.t = 0.0
        self.sent: list[float] = []

    def walk(self, seconds: float) -> None:
        end = self.t + seconds
        while self.t < end:
            self.gait.set(belt_kph=self.belt)
            kg, x, y = self.gait.at(self.t)
            self.test.add(int(self.t * 1e6), corners(kg * self.load_scale, x, y))
            self.t += 1 / RATE
            if self.test.auto and int(self.t * RATE) % int(RATE / 4) == 0:     # the console, 4 times a second
                kph = self.test.auto_command()
                if kph is not None:
                    self.belt = kph
                    self.test.record_auto(kph)
                    self.sent.append(kph)

    def until(self, state: str, limit_s: float = 300) -> None:
        waited = 0.0
        while self.test.state != state and waited < limit_s:
            self.walk(1.0)
            waited += 1.0


def test_it_takes_a_few_seconds_to_start_and_suggests_nothing_meanwhile() -> None:
    rig = Rig(preferred_kph=3.0, belt_kph=2.0)
    rig.walk(2.5)
    live = rig.test.live()
    assert live["state"] == "warmup"
    assert live["warmup_left_s"] <= pace.WARMUP_S
    assert live["suggestion"] is None


def test_a_belt_that_is_too_slow_gets_a_faster_suggestion_and_then_a_result() -> None:
    rig = Rig(preferred_kph=3.0, belt_kph=2.0)
    rig.until("finding")
    rig.walk(pace.SETTLE_S + 8)
    first = rig.test.live()["suggestion"]
    assert first is not None and first["change"] == "faster"
    assert first["kph"] - 2.0 <= pace.MAX_CHANGE_KPH + 1e-9      # never a big jump at once

    # The therapist taps Apply each time, until it settles.
    for _ in range(12):
        s = rig.test.live()["suggestion"]
        if rig.test.state == "found":
            break
        if s is not None:
            rig.test.record_apply(s["kph"])
            rig.belt = s["kph"]
        rig.walk(pace.SETTLE_S + 10)
    rig.until("found", limit_s=60)
    result = rig.test.live()["result"]
    assert result is not None
    assert abs(result["kph"] - 3.0) <= 0.3


def test_a_belt_that_is_too_fast_gets_a_slower_suggestion() -> None:
    rig = Rig(preferred_kph=2.0, belt_kph=3.0)
    rig.until("finding")
    rig.walk(pace.SETTLE_S + 8)
    s = rig.test.live()["suggestion"]
    assert s is not None and s["change"] == "slower"


def test_at_the_right_speed_it_says_so_without_suggesting_a_change() -> None:
    rig = Rig(preferred_kph=2.5, belt_kph=2.5)
    rig.until("finding")
    rig.until("found", limit_s=60)
    live = rig.test.live()
    assert live["suggestion"] is None
    assert live["result"]["kph"] == 2.5


def test_never_suggests_above_the_limit() -> None:
    rig = Rig(preferred_kph=pace.SPEED_LIMIT_KPH + 1.5, belt_kph=pace.SPEED_LIMIT_KPH - 0.2)
    rig.until("finding")
    rig.walk(pace.SETTLE_S + 8)
    s = rig.test.live()["suggestion"]
    assert s is not None and s["kph"] <= pace.SPEED_LIMIT_KPH and s["limited"]


def test_holding_the_rails_stops_the_suggestions_and_says_why() -> None:
    rig = Rig(preferred_kph=3.0, belt_kph=2.0)
    rig.until("finding")
    rig.load_scale = 0.6                 # forty percent of the weight into the rails
    rig.walk(5)
    live = rig.test.live()
    assert live["warning"]["kind"] == "rails"
    assert live["suggestion"] is None


def test_changing_speed_in_the_warm_up_starts_it_again() -> None:
    rig = Rig(preferred_kph=3.0, belt_kph=2.0)
    rig.walk(3)
    rig.belt = 2.5
    rig.walk(1)
    live = rig.test.live()
    assert live["state"] == "warmup" and live["warmup_restarted"]
    assert live["warmup_left_s"] >= pace.WARMUP_S - 2


def test_it_is_saved_with_the_session(tmp_path: Path) -> None:
    rig = Rig(preferred_kph=2.5, belt_kph=2.5, tmp=tmp_path)
    rig.until("found", limit_s=200)
    rig.test.stop()
    saved = json.loads((tmp_path / pace.FILE_NAME).read_text())
    assert saved["status"] == "complete" and saved["result"]["kph"] == 2.5
    assert saved["steps"] and "_t" not in saved["steps"][0]
    assert pace.load(tmp_path)["result"]["kph"] == 2.5


def test_near_the_back_it_warns_and_still_suggests_slowing_down() -> None:
    rig = Rig(preferred_kph=2.0, belt_kph=3.0)
    rig.until("finding")
    rig.walk(pace.SETTLE_S + 8)
    live = rig.test.live()
    assert live["warning"]["kind"] == "back"
    assert live["suggestion"]["change"] == "slower"


def test_through_the_console(tmp_path: Path) -> None:
    """A session of the new kind starts the test, caps the speed at the limit, applies, and saves."""
    import asyncio

    from fastapi.testclient import TestClient

    from treadmill.api.app import create_app
    from treadmill.belt.controller import TreadmillController
    from treadmill.belt.link import SimulatedTreadmill
    from treadmill.device.simulator import CELL_COUNTS_PER_KG, ZERO_OFFSETS, SimulatedBoard
    from treadmill.logs import setup_logging
    from treadmill.service import Console, ConsoleConfig

    setup_logging(None, console=False)
    console = Console(SimulatedBoard(rate_hz=500.0),
                      ConsoleConfig(data_dir=tmp_path, nominal_rate_hz=500.0),
                      TreadmillController(SimulatedTreadmill(broadcast_s=0.2)))
    with TestClient(create_app(console)) as c:
        c.post("/api/calibration", json={"zeros": list(ZERO_OFFSETS),
                                         "counts_per_kg": list(CELL_COUNTS_PER_KG)})
        for _ in range(50):
            if console.treadmill.ready:
                break
            asyncio.run(asyncio.sleep(0.1))
        started = c.post("/api/sessions", json={"patient_name": "Asha", "patient_id": "PT-0001",
                                                "kind": "pace-test", "start_speed_kph": 7.0})
        assert started.status_code == 200
        live = c.get("/api/sessions/current/pace-test").json()
        assert live is not None and live["limit_kph"] == pace.SPEED_LIMIT_KPH

        assert live["auto"] is True                     # automatic is the default
        # Nothing above the limit reaches the belt in this test, by any route.
        c.post("/api/treadmill/speed", json={"kph": 9.0})
        assert console.treadmill.target_speed_kph <= pace.SPEED_LIMIT_KPH
        assert c.get("/api/sessions/current/pace-test").json()["paused"]   # by hand: paused
        mode = c.post("/api/sessions/current/pace-test/mode", json={"auto": True})
        assert mode.status_code == 200 and not mode.json()["paused"]
        off = c.post("/api/sessions/current/pace-test/mode", json={"auto": False})
        assert off.json()["auto"] is False
        applied = c.post("/api/sessions/current/pace-test/apply", json={"kph": 6.0})
        assert applied.status_code == 200
        assert console.treadmill.target_speed_kph <= pace.SPEED_LIMIT_KPH

        sid = console.sessions.active.id
        c.post("/api/sessions/current/stop", json={})
        report = c.get(f"/api/sessions/{sid}")
        assert report.status_code == 200
        assert report.json()["pace_test"]["status"] in ("complete", "incomplete")


# ---- the fixes from the first walks on the rig ------------------------------------

def test_there_is_no_warm_up_only_a_few_seconds_to_start() -> None:
    assert pace.WARMUP_S <= 5.0
    rig = Rig(preferred_kph=2.5, belt_kph=2.5)
    rig.until("finding", limit_s=60)
    assert rig.test.state == "finding" and rig.t < 10
    assert rig.test.home_m == 0.0                   # always the middle of the deck


def test_a_suggestion_and_the_speed_is_right_never_show_together() -> None:
    rig = Rig(preferred_kph=2.6, belt_kph=2.4)
    rig.until("finding")
    for _ in range(60):
        rig.walk(1)
        live = rig.test.live()
        assert not (live["suggestion"] is not None and live["matched_s"] is not None)


def test_a_stopped_belt_raises_no_rails_warning() -> None:
    rig = Rig(preferred_kph=2.5, belt_kph=2.5)
    rig.until("finding")
    rig.belt = 0.0
    rig.load_scale = 0.5                 # standing, leaning on the rails
    rig.walk(6)
    assert rig.test.live()["warning"] is None


def test_wanting_faster_below_and_slower_above_brackets_the_answer() -> None:
    test = PaceTest(None, belt=lambda: None, length_m=LENGTH, width_m=WIDTH, auto=False)
    test._stays = {3.3: 0.3, 3.6: -0.3}
    assert abs(test._bracket() - 3.45) < 1e-9
    test._stays = {3.3: 0.3, 4.5: -0.3}          # too far apart to say
    assert test._bracket() is None


def test_a_cancelled_test_keeps_its_steps_and_is_never_a_result(tmp_path: Path) -> None:
    rig = Rig(preferred_kph=2.5, belt_kph=2.5, tmp=tmp_path)
    rig.until("found", limit_s=200)
    rig.test.stop(cancelled=True)
    saved = json.loads((tmp_path / pace.FILE_NAME).read_text())
    assert saved["status"] == "cancelled" and saved["steps"]


# ---- automatic ------------------------------------------------------------------------

def test_automatic_brings_the_belt_up_to_the_walker_and_finds_the_speed() -> None:
    # A walker who steers: moves well ahead on the deck when the belt is too slow.
    rig = lagging(Rig(preferred_kph=3.0, belt_kph=1.5, auto=True), 1.5, 0.2, 0.5)
    rig.until("found", limit_s=400)
    result = rig.test.live()["result"]
    assert result is not None and abs(result["kph"] - 3.0) <= 0.4
    assert rig.sent and max(rig.sent) <= 3.6
    # One grid step at a time, never above the ceiling.
    speeds = [1.5, *rig.sent]
    assert all(b - a <= 0.1 + 1e-9 for a, b in zip(speeds, speeds[1:], strict=False))   # up a step at a time


def test_automatic_brings_the_belt_down_too() -> None:
    rig = lagging(Rig(preferred_kph=2.0, belt_kph=3.2, auto=True), 1.5, 0.2, 0.5)
    rig.until("found", limit_s=400)
    result = rig.test.live()["result"]
    assert result is not None and abs(result["kph"] - 2.0) <= 0.4


def test_automatic_leaves_the_belt_alone_once_found() -> None:
    rig = Rig(preferred_kph=2.5, belt_kph=2.5, auto=True)
    rig.until("found", limit_s=200)
    sent = len(rig.sent)
    rig.walk(30)
    assert len(rig.sent) == sent and rig.test.state == "found"


def test_automatic_never_goes_above_the_limit() -> None:
    rig = lagging(Rig(preferred_kph=pace.SPEED_LIMIT_KPH + 1.5, belt_kph=pace.SPEED_LIMIT_KPH - 0.5,
                      auto=True), 1.5, 0.2, 0.5)
    rig.until("found", limit_s=300)
    assert max(rig.sent) <= pace.SPEED_LIMIT_KPH
    assert rig.test.result is not None and rig.test.result["capped"]


def test_automatic_holds_still_through_the_rails() -> None:
    rig = Rig(preferred_kph=3.5, belt_kph=1.5, auto=True)
    rig.until("finding")
    rig.load_scale = 0.6
    rig.walk(3)
    sent = len(rig.sent)
    rig.walk(10)
    assert len(rig.sent) == sent


def test_automatic_never_starts_a_stopped_belt() -> None:
    rig = Rig(preferred_kph=3.5, belt_kph=1.5, auto=True)
    rig.until("finding")
    rig.walk(6)
    rig.belt = 0.0
    sent = len(rig.sent)
    rig.walk(10)
    assert len(rig.sent) == sent and rig.belt == 0.0


def test_a_speed_change_by_hand_pauses_automatic_until_resumed() -> None:
    rig = Rig(preferred_kph=3.5, belt_kph=1.5, auto=True)
    rig.until("finding")
    rig.walk(6)
    rig.test.hand_change()
    rig.belt = 2.0
    sent = len(rig.sent)
    rig.walk(15)
    assert rig.test.live()["paused"] and len(rig.sent) == sent
    rig.test.set_auto(True)
    rig.walk(15)
    assert not rig.test.paused and len(rig.sent) > sent


def test_automatic_shows_what_it_is_doing() -> None:
    rig = Rig(preferred_kph=3.5, belt_kph=1.5, auto=True)
    rig.until("finding")
    rig.walk(12)
    live = rig.test.live()
    assert live["auto"] and live["suggestion"] is None
    assert live["action"] in ("faster", "holding")


def test_stopping_the_belt_after_the_result_keeps_it(tmp_path: Path) -> None:
    """On the rig, 12 Dec: Stop on the treadmill's console, the belt slowed from
    3.7 to 3.4 and stopped, and the 3.6 km/h result was thrown away."""
    rig = Rig(preferred_kph=2.5, belt_kph=2.5, tmp=tmp_path, auto=True)
    rig.until("found", limit_s=200)
    found = rig.test.result
    rig.belt = 2.2                      # slowing down...
    rig.walk(1)
    rig.belt = 0.0                      # ...and stopped
    rig.walk(3)
    assert rig.test.state == "found" and rig.test.result == found
    rig.test.stop()
    assert json.loads((tmp_path / pace.FILE_NAME).read_text())["status"] == "complete"


def test_a_speed_by_hand_after_the_result_keeps_it() -> None:
    rig = Rig(preferred_kph=2.5, belt_kph=2.5)
    rig.until("found", limit_s=200)
    found = rig.test.result
    rig.belt = 3.0
    rig.walk(20)
    assert rig.test.result == found



# ---- automatic, against walkers who answer late (12 Dec 2026: the first version
# swung between 1 and 5 km/h for nine minutes on a real walker) -----------------

def lagging(rig: Rig, lag_s: float, follow: float, spring: float) -> Rig:
    rig.gait.params.walker_lag_s = lag_s
    rig.gait.params.walker_follow = follow
    rig.gait.params.walker_spring_per_s = spring
    return rig


def reversals(speeds: list[float]) -> int:
    count, last = 0, 0
    for a, b in zip(speeds, speeds[1:], strict=False):
        d = 1 if b > a else -1
        if last and d != last:
            count += 1
        last = d
    return count


def test_automatic_settles_for_a_walker_who_answers_late() -> None:
    for lag, follow, spring in ((4.0, 0.5, 0.3), (6.0, 0.6, 0.2)):
        rig = lagging(Rig(preferred_kph=3.5, belt_kph=1.0, auto=True), lag, follow, spring)
        rig.until("found", limit_s=300)
        assert rig.test.result is not None, (lag, follow)
        assert abs(rig.test.result["kph"] - 3.5) <= 0.4
        # No swinging: once near the speed, the belt stays near it. The slowest,
        # most belt-following walker may dip further while the belt slows down
        # hard, which is the price of slowing down promptly for everybody else.
        near = next(i for i, v in enumerate(rig.sent) if abs(v - 3.5) <= 0.3)
        allowed = 0.5 if lag <= 4.0 else 1.0
        assert all(abs(v - 3.5) <= allowed for v in rig.sent[near:])


def test_automatic_settles_coming_down_too() -> None:
    rig = lagging(Rig(preferred_kph=3.0, belt_kph=4.5, auto=True), 5.0, 0.6, 0.3)
    rig.until("found", limit_s=300)
    assert rig.test.result is not None and abs(rig.test.result["kph"] - 3.0) <= 0.4


def test_automatic_never_changes_the_belt_faster_than_its_limit() -> None:
    rig = Rig(preferred_kph=4.5, belt_kph=1.0, auto=True)
    rig.until("finding")
    start_t, start_kph = rig.t, rig.belt
    rig.walk(30)
    assert rig.belt - start_kph <= pace.AUTO_MAX_RATE_KPH_S * (rig.t - start_t) + 0.1


def test_repeated_reversals_calm_it_down() -> None:
    test = PaceTest(None, belt=lambda: 3.0, length_m=LENGTH, width_m=WIDTH, auto=True)
    test._now = 100.0
    for i, kph in enumerate((3.1, 3.0, 3.1, 3.0, 3.1)):
        test._now = 100.0 + i
        test.record_auto(kph)
    assert len(test._reversals) == 3        # up, down, up, down, up: three turns after the first move
    scale = max(0.25, 0.5 ** (len(test._reversals) // pace.AUTO_REVERSALS_HALVE))
    assert scale == 0.5                      # the gains are halved



# ---- automatic, steered from the middle of the deck (12 Dec 2026, third version) ----

def test_inside_the_still_zone_the_belt_keeps_its_speed() -> None:
    rig = Rig(preferred_kph=3.0, belt_kph=3.0, auto=True)   # content where they are: in the zone
    rig.walk(40)
    assert rig.sent == [] or all(abs(v - 3.0) <= 0.1 for v in rig.sent)


def test_it_climbs_from_one_to_a_brisk_walk_in_under_a_minute() -> None:
    rig = lagging(Rig(preferred_kph=4.3, belt_kph=1.0, auto=True), 2.5, 0.4, 0.5)
    while rig.t < 60 and abs(rig.belt - 4.3) > 0.3:
        rig.walk(1)
    assert abs(rig.belt - 4.3) <= 0.3 and rig.t < 55
    assert max(rig.sent) <= 4.5                       # without overshooting


def test_further_ahead_climbs_faster() -> None:
    def rate_at(pos_m: float) -> float:
        test = PaceTest(None, belt=lambda: 2.0, length_m=LENGTH, width_m=WIDTH, auto=True)
        test.state, test.home_m, test._now, test._belt_kph, test._auto_at = "finding", 0.0, 100.0, 2.0, 0.0
        test._auto_since = 0.0
        test.steps = [{"t": 90 + i * 0.6, "_t": 90 + i * 0.6, "belt_kph": 2.0, "drift_m_s": 0.0,
                       "pos_m": pos_m, "step_s": 0.6} for i in range(12)]
        test._last_step_t = 99.9
        test.auto_command()
        return test._auto_rate
    assert rate_at(0.03) == 0.0 and rate_at(0.09) == 0.0 and rate_at(-0.05) == 0.0   # in the zone
    assert 0 < rate_at(0.15) < rate_at(0.25)
    assert rate_at(-0.10) < 0


def test_slowing_down_is_stronger_than_speeding_up() -> None:
    def rate_at(pos_m: float) -> float:
        test = PaceTest(None, belt=lambda: 3.0, length_m=LENGTH, width_m=WIDTH, auto=True)
        test.state, test.home_m, test._now, test._belt_kph, test._auto_at = "finding", 0.0, 100.0, 3.0, 0.0
        test._auto_since = 0.0
        test.steps = [{"t": 90 + i * 0.6, "_t": 90 + i * 0.6, "belt_kph": 3.0, "drift_m_s": 0.0,
                       "pos_m": pos_m, "step_s": 0.6} for i in range(12)]
        test._last_step_t = 99.9
        test.auto_command()
        return test._auto_rate
    # The same distance beyond the zone: behind slows faster than ahead speeds up.
    assert -rate_at(-pace.AUTO_ZONE_BACK_M - 0.05) > 2 * rate_at(pace.AUTO_ZONE_FRONT_M + 0.05)
    assert rate_at(-0.30) >= -pace.AUTO_MAX_RATE_DOWN_KPH_S - 1e-9


def test_it_keeps_slowing_while_the_walker_is_still_behind_though_coming_forward() -> None:
    test = PaceTest(None, belt=lambda: 4.0, length_m=LENGTH, width_m=WIDTH, auto=True)
    test.state, test.home_m, test._now, test._belt_kph, test._auto_at = "finding", 0.0, 100.0, 4.0, 0.0
    test._auto_since = 0.0
    # About 12 cm behind and coming forward 2 cm a second (12 Dec 2026: the belt held here).
    test.steps = [{"t": 95 + i * 0.6, "_t": 95 + i * 0.6, "belt_kph": 4.0, "drift_m_s": 0.0,
                   "pos_m": -0.18 + 0.012 * i, "step_s": 0.6} for i in range(8)]
    test._last_step_t = 99.9
    test.auto_command()
    assert test._auto_rate < 0


def test_on_the_line_at_the_start_speed_needs_longer_for_a_result() -> None:
    rig = Rig(preferred_kph=1.0, belt_kph=1.0, auto=True)     # content at the start speed
    rig.until("finding")
    live = rig.test.live()
    assert live["at_start"] is True and live["steady_needed_s"] == pace.AUTO_STEADY_AT_START_S
    rig.walk(pace.AUTO_STEADY_S + 5)
    assert rig.test.state == "finding"                         # 20 s on the line is not enough here
    rig.until("found", limit_s=60)
    assert rig.test.result is not None and rig.test.result["kph"] == 1.0


def test_the_live_view_shows_where_the_walker_is() -> None:
    rig = Rig(preferred_kph=3.0, belt_kph=3.0, auto=True)
    rig.walk(10)
    live = rig.test.live()
    assert live["zone_back_m"] == pace.AUTO_ZONE_BACK_M and live["zone_front_m"] == pace.AUTO_ZONE_FRONT_M
    assert live["pos_m"] is not None and abs(live["pos_m"]) < 0.25


# --- Running (12 Dec 2026: the ceiling went from 5 to 8 km/h) ------------------------

def test_a_runner_s_steps_and_position_are_still_seen() -> None:
    """Running leaves the deck empty between feet: that is a flight phase, not a gap."""
    for belt, pref, expect_cm in ((7.5, 7.5, 0.0), (7.0, 7.5, 9.0), (7.5, 7.0, -9.0)):
        rig = lagging(Rig(preferred_kph=pref, belt_kph=belt, auto=False), 0, 0, 1.5)
        rig.gait.params.double_support, rig.gait.params.cadence_spm = -0.1, 160
        rig.walk(40)
        steps = [s for s in rig.test.steps if s["t"] > 20]
        assert len(steps) >= 45                                    # about 53 in 20 s
        pos_cm = 100 * statistics.median(s["pos_m"] for s in steps)
        assert abs(pos_cm - expect_cm) <= 2.0
        assert rig.test.live()["warning"] is None                  # not "on the rails"


def test_automatic_follows_a_walker_into_a_run() -> None:
    rig = lagging(Rig(preferred_kph=7.3, belt_kph=1.0, auto=True), 1.5, 0.2, 0.5)
    params = rig.gait.params
    for _ in range(150):
        if rig.belt >= 6.5:
            params.double_support, params.cadence_spm = -0.15, 160    # breaks into a run
        rig.walk(1)
        if rig.test.state == "found":
            break
    result = rig.test.result
    assert result is not None and abs(result["kph"] - 7.3) <= 0.4
    assert max(rig.sent) <= pace.SPEED_LIMIT_KPH
