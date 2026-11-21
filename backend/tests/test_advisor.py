"""The patient advisor: each rule, on sessions built to trigger it.

What matters most is what it must never do: claim progress from noise, from
too few sessions, from sessions at different settings without saying so, or
from a session whose step detection went wrong; suggest reducing support while
the patient is going over the surgeon's weight limit; or say anything without
the numbers and source behind it.
"""

from __future__ import annotations

import random

import pytest

from treadmill.advisor import analyse
from treadmill.advisor.engine import digest
from treadmill.advisor.sources import SOURCES

PATIENT = {"id": "PT-9", "name": "Test Patient", "age": 60, "height_cm": 170}


def session(day: int, *, walking_s: float = 600.0, cadence: float = 90.0,
            step_length: float = 0.30, speed: float = 1.0, offload: float = 40.0,
            symmetry: float = 1.05, cv: float = 0.05, n_steps: int = 300,
            limit: float | None = None, steps_over: int = 0, medium_share: float = 0.0,
            running_share: float = 0.0, seed: int = 1) -> tuple[dict, dict, list[dict]]:
    """One saved session, as the console writes it."""
    rng = random.Random(seed + day)
    base = 60.0 / cadence
    # Left steps slower than right by the symmetry ratio, mean step time kept.
    left_t = base * 2 * symmetry / (1 + symmetry)
    right_t = base * 2 / (1 + symmetry)
    steps = []
    for i in range(n_steps):
        side = "L" if i % 2 == 0 else "R"
        t = (left_t if side == "L" else right_t) * (1 + rng.gauss(0, cv))
        steps.append({"time_s": float(i), "side": side, "step_time_s": t,
                      "step_length_m": step_length, "accepted": True, "transition": False,
                      "running": rng.random() < running_share, "condition_id": 1,
                      "confidence": "medium" if rng.random() < medium_share else "high"})
    sid = f"2026{10 + day // 28:02d}{1 + day % 28:02d}-120000-{day:08x}"
    meta = {
        "id": sid, "status": "completed",
        "started_at": f"2026-{10 + day // 28:02d}-{1 + day % 28:02d}T12:00:00+00:00",
        "duration_s": walking_s + 60,
        "details": {"patient_id": "PT-9", "speed_kph": speed, "bws_percent": offload,
                    "body_weight_kg": 80.0, "weight_bearing_limit_kg": limit,
                    "bws_applied_by_machine": True},
    }
    iqr_c, iqr_l = cadence * 0.08, step_length * 0.08
    summary = {
        "main_condition_id": 1, "steps_total": n_steps, "steps_accepted": n_steps,
        "walking_s": walking_s, "distance_m": walking_s * speed / 3.6,
        "blocks": [{
            "condition": {"id": 1, "speed_kph": speed, "bws_percent": offload},
            "steps_accepted": n_steps,
            "cadence_spm": {"median": cadence, "q1": cadence - iqr_c / 2, "q3": cadence + iqr_c / 2},
            "step_length_m": {"median": step_length, "q1": step_length - iqr_l / 2,
                              "q3": step_length + iqr_l / 2},
            "stride_length_m": {"median": 2 * step_length, "q1": None, "q3": None},
        }],
        "weight_bearing": {"session": {"steps": n_steps, "steps_over": steps_over,
                                       "left_median_kg": 30.0, "right_median_kg": 31.0}},
    }
    return meta, summary, steps


def keys(report: dict) -> set[str]:
    return {s["key"] for s in report["suggestions"]}


def change(report: dict, key: str) -> dict:
    return next(c for c in report["changes"] if c["key"] == key)


# ---- cleaning -------------------------------------------------------------------


def test_short_test_sessions_are_left_out_and_say_why() -> None:
    # On the first rig, 10 of 15 sessions were a few seconds of stepping on and off.
    r = analyse(PATIENT, [session(1, walking_s=5, n_steps=0), session(2, walking_s=30),
                          session(3), session(4)])
    left_out = [s for s in r["sessions"] if not s["usable"]]
    assert len(left_out) == 2
    assert all(s["excluded_reason"] for s in left_out)
    assert "data_quality" in keys(r)


def test_one_usable_session_is_a_baseline_not_a_trend() -> None:
    r = analyse(PATIENT, [session(1)])
    assert r["headline"] == "Not enough data yet"
    assert r["changes"] == []
    assert "baseline" in r["summary"]


def test_no_sessions_at_all_says_so_plainly() -> None:
    r = analyse(PATIENT, [])
    assert r["headline"] == "Not enough data yet"
    assert r["suggestions"] == []


# ---- judging change -------------------------------------------------------------


def test_a_real_gain_in_step_length_and_evenness_reads_as_improving() -> None:
    r = analyse(PATIENT, [session(1, step_length=0.28, symmetry=1.30),
                          session(8, step_length=0.34, symmetry=1.08)])
    assert change(r, "step_length")["verdict"] == "better"
    assert change(r, "symmetry")["verdict"] == "better"
    assert r["headline"] == "Improving"


def test_a_change_smaller_than_the_published_threshold_is_not_called_progress() -> None:
    # 1 cm is under the 0.02 m MCID, however tight the measurement.
    r = analyse(PATIENT, [session(1, step_length=0.30), session(8, step_length=0.31)])
    assert change(r, "step_length")["verdict"] == "none"
    assert r["headline"] == "Stable"


def test_cadence_is_never_called_better_or_worse() -> None:
    # At a fixed belt speed cadence moves opposite to step length: neither is good.
    r = analyse(PATIENT, [session(1, cadence=110, step_length=0.26),
                          session(8, cadence=90, step_length=0.32)])
    assert change(r, "cadence")["verdict"] in ("neutral", "none")


def test_comparison_prefers_the_same_speed_and_offload() -> None:
    r = analyse(PATIENT, [session(1, offload=50), session(5, offload=40), session(9, offload=40)])
    assert r["comparison"]["how"] == "same speed and offload"
    assert r["comparison"]["first"] == r["sessions"][1]["id"]


def test_sessions_at_different_settings_say_so() -> None:
    r = analyse(PATIENT, [session(1, offload=50), session(8, offload=40)])
    assert r["comparison"]["how"] == "same speed, different offload"
    assert "conditions_differ" in keys(r)


def test_irregular_step_timing_claims_no_variability_trend() -> None:
    # Above 15% robust CV the detector's noise and the walk cannot be told apart.
    r = analyse(PATIENT, [session(1, cv=0.30), session(8, cv=0.12)])
    assert change(r, "variability")["verdict"] == "none"


# ---- sessions whose measurement went wrong ------------------------------------


def test_implausible_cadence_marks_the_session_and_keeps_it_out_of_the_comparison() -> None:
    # The rig's 10 October session: 164 steps/min at 1 km/h, 0.10 m steps.
    sessions = [session(1, step_length=0.30), session(5, step_length=0.32),
                session(9, cadence=164, step_length=0.10)]
    r = analyse(PATIENT, sessions)
    bad = r["sessions"][2]
    assert bad["usable"] and bad["suspect_reason"]
    assert r["comparison"]["latest"] != bad["id"]
    assert any(k.startswith("check_") for k in keys(r))
    assert change(r, "step_length")["verdict"] != "worse"


def test_a_session_mostly_detected_with_low_confidence_is_suspect() -> None:
    d = digest(*session(1, medium_share=0.6))
    assert d.suspect_reason


# ---- suggestions -----------------------------------------------------------------


def test_steady_gait_at_one_offload_suggests_considering_less_support() -> None:
    r = analyse(PATIENT, [session(1, offload=40, limit=35), session(5, offload=40, limit=35)])
    s = next(s for s in r["suggestions"] if s["key"] == "reduce_offload")
    assert s["level"] == "consider"
    assert "30–35%" in s["title"]


def test_going_over_the_weight_limit_holds_the_offload() -> None:
    sessions = [session(1, limit=35), session(5, limit=35, steps_over=60)]
    r = analyse(PATIENT, sessions)
    assert "limit_exceeded" in keys(r)
    assert "reduce_offload" not in keys(r)
    s = next(s for s in r["suggestions"] if s["key"] == "limit_exceeded")
    assert s["level"] == "attention"
    assert "60 of 300" in s["text"]


def test_worsening_symmetry_holds_the_offload() -> None:
    r = analyse(PATIENT, [session(1, symmetry=1.05), session(5, symmetry=1.30)])
    assert "asymmetry_worse" in keys(r)
    assert "reduce_offload" not in keys(r)


def test_low_offload_steps_down_by_five_only() -> None:
    r = analyse(PATIENT, [session(1, offload=20), session(5, offload=20)])
    s = next(s for s in r["suggestions"] if s["key"] == "reduce_offload")
    assert "15%" in s["title"]


def test_nothing_to_reduce_at_full_weight() -> None:
    r = analyse(PATIENT, [session(1, offload=0), session(5, offload=0)])
    assert "reduce_offload" not in keys(r)


# ---- every statement has its basis ------------------------------------------------


@pytest.mark.parametrize("sessions", [
    [session(1, limit=35), session(5, limit=35, steps_over=60)],
    [session(1, offload=40), session(5, offload=40, symmetry=1.5)],
    [session(1, walking_s=5, n_steps=0), session(3), session(9, cadence=164, step_length=0.1)],
])
def test_every_suggestion_shows_its_numbers_its_rule_and_real_sources(sessions) -> None:
    r = analyse(PATIENT, sessions)
    assert r["suggestions"]
    for s in r["suggestions"]:
        assert s["basis"] and s["rule"], s["key"]
        assert all(k in SOURCES for k in s["sources"])
    assert {x["key"] for x in r["sources"]} >= {k for s in r["suggestions"] for k in s["sources"]}
    assert "fda-cds" in {x["key"] for x in r["sources"]}
    assert r["disclaimer"]


# ---- through the API, from files on disk ------------------------------------------


def _write(root, meta: dict, summary: dict, steps: list[dict]) -> None:
    import csv
    import json

    from treadmill.sessions.manager import STEP_FIELDS

    d = root / meta["id"]
    d.mkdir(parents=True)
    meta = meta | {"details": meta["details"] | {"patient_id": "PT-0001", "patient_name": "Asha Rao"}}
    (d / "session.json").write_text(json.dumps(meta))
    (d / "summary.json").write_text(json.dumps(summary))
    with open(d / "steps.csv", "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(STEP_FIELDS))
        w.writeheader()
        for st in steps:
            w.writerow({k: st.get(k, "") for k in STEP_FIELDS}
                       | {"speed_kph": 1.0, "amplitude_kg": 5.0, "reasons": ""})


def test_the_advisor_reads_a_patients_saved_sessions_through_the_api(tmp_path) -> None:
    from fastapi.testclient import TestClient

    from treadmill.api.app import create_app
    from treadmill.device.simulator import SimulatedBoard
    from treadmill.logs import setup_logging
    from treadmill.service import Console, ConsoleConfig

    for s in (session(1, offload=40, limit=35), session(5, offload=40, limit=35),
              session(6, walking_s=4, n_steps=0)):
        _write(tmp_path / "sessions", *s)
    setup_logging(None, console=False)
    console = Console(SimulatedBoard(rate_hz=500.0), ConsoleConfig(tmp_path, 500.0))
    with TestClient(create_app(console)) as c:
        c.post("/api/patients", json={"name": "Asha Rao", "age": 45, "height_cm": 158})
        r = c.get("/api/patients/PT-0001/advisor")
        assert r.status_code == 200, r.text
        body = r.json()
        assert len(body["sessions"]) == 3
        assert sum(1 for s in body["sessions"] if s["usable"]) == 2
        assert "reduce_offload" in {s["key"] for s in body["suggestions"]}
        assert c.get("/api/patients/PT-9999/advisor").status_code == 404


def test_the_most_urgent_suggestions_come_first() -> None:
    r = analyse(PATIENT, [session(1, walking_s=5, n_steps=0), session(3, limit=35),
                          session(9, limit=35, steps_over=60, walking_s=200)])
    levels = [s["level"] for s in r["suggestions"]]
    assert levels == sorted(levels, key=["attention", "consider", "info"].index)
    assert levels[0] == "attention"


def test_too_irregular_variability_is_said_to_be_unjudgeable() -> None:
    r = analyse(PATIENT, [session(1, cv=0.30), session(8, cv=0.25)])
    assert "too irregular to judge" in r["summary"]


def test_a_walk_mostly_classified_as_running_is_suspect_and_says_so() -> None:
    # The rig's 10 October session: 231 of 424 steps classed as running at 1 km/h,
    # and they were exactly its medium-confidence steps.
    d = digest(*session(1, running_share=0.55))
    assert "running" in d.suspect_reason
    r = analyse(PATIENT, [session(1), session(5), session(9, running_share=0.55)])
    check = next(s for s in r["suggestions"] if s["key"].startswith("check_"))
    assert any("running" in b for b in check["basis"])
