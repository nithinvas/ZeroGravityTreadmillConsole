"""The five answers: right verdict, right leg, and always a basis and a source."""

from __future__ import annotations

import copy

import pytest

from tests.cop_synth import Walker
from treadmill.advisor.sources import SOURCES
from treadmill.cop import analyse, analyser
from treadmill.cop.analyser import answer

L, W = 0.77, 0.48


def metrics_for(w: Walker, rate=244):
    t, cells = w.sample(rate, jitter=0.2)
    return analyse(t, cells, length_m=L, width_m=W, belt_m_s=w.belt_m_s)[1]


@pytest.fixture(scope="module")
def healthy():
    return metrics_for(Walker(seconds=60, lateral_sd=0.008))


@pytest.fixture(scope="module")
def protecting_right():
    return metrics_for(Walker(seconds=60, lateral_sd=0.008, right_scale=0.75, right_roll=0.13))


def by_key(result):
    return {a["key"]: a for a in result["answers"]}


def test_a_healthy_walk(healthy):
    a = by_key(answer(healthy, speed_kph=3.0, offload_pct=0))
    assert a["load"]["verdict"] == "good"
    assert a["legs"]["verdict"] == "good"
    assert a["balance"]["verdict"] == "good"
    assert a["irregular"]["verdict"] == "good"
    assert a["consistency"]["verdict"] == "unknown"           # first test: a baseline
    assert "Baseline" in a["consistency"]["answer"]


def test_protecting_one_leg_names_that_leg(protecting_right):
    a = by_key(answer(protecting_right, speed_kph=3.0, offload_pct=0))
    assert a["load"]["verdict"] == "notable"
    assert "left leg" in a["load"]["answer"]                  # more weight on the good side
    assert a["legs"]["verdict"] in ("watch", "notable")
    assert "right" in a["legs"]["answer"]


def test_every_answer_shows_its_basis_and_sources(healthy, protecting_right):
    for m in (healthy, protecting_right):
        r = answer(m, speed_kph=3.0, offload_pct=0)
        assert len(r["answers"]) == 5
        assert r["disclaimer"]
        for a in r["answers"]:
            assert a["basis"], a["key"]
            assert a["rule"], a["key"]
        keys = {s["key"] for s in r["sources"]}
        assert {k for a in r["answers"] for k in a["sources"]} <= keys
        for s in r["sources"]:
            assert s["key"] in SOURCES and s["title"] and s["url"]


def test_too_few_strides_says_so():
    m = metrics_for(Walker(seconds=12))
    r = answer(m, speed_kph=3.0, offload_pct=0)
    assert all(a["verdict"] == "unknown" for a in r["answers"])
    assert "strides" in r["answers"][0]["answer"]


def test_low_board_rate_is_flagged_and_not_compared(healthy):
    m = metrics_for(Walker(seconds=60, lateral_sd=0.008), rate=44)
    hist = [{"metrics": healthy, "speed_kph": 3.0, "offload_pct": 0, "started_at": "2026-12-01"}]
    r = answer(m, speed_kph=3.0, offload_pct=0, history=hist)
    assert any("samples a second" in n for n in r["notes"])
    assert by_key(r)["consistency"]["verdict"] == "unknown"


def test_slow_walking_note(healthy):
    r = answer(healthy, speed_kph=1.0, offload_pct=0)
    assert any("Slow walking" in n for n in r["notes"])


def test_compared_only_like_with_like(healthy):
    later = copy.deepcopy(healthy)
    later["crossings"]["lateral_sd_cm"] = healthy["crossings"]["lateral_sd_cm"] + 1.0
    other_speed = [{"metrics": healthy, "speed_kph": 4.0, "offload_pct": 0, "started_at": "2026-12-01"}]
    got = by_key(answer(later, speed_kph=3.0, offload_pct=0, history=other_speed))
    assert got["consistency"]["verdict"] == "unknown"
    other_offload = [{"metrics": healthy, "speed_kph": 3.0, "offload_pct": 40, "started_at": "2026-12-01"}]
    got = by_key(answer(later, speed_kph=3.0, offload_pct=0, history=other_offload))
    assert "Baseline" in got["consistency"]["answer"]


def test_change_is_not_judged_until_repeatability_is_known(healthy):
    later = copy.deepcopy(healthy)
    later["crossings"]["lateral_sd_cm"] = healthy["crossings"]["lateral_sd_cm"] + 1.0
    hist = [{"metrics": healthy, "speed_kph": 3.0, "offload_pct": 0, "started_at": "2026-12-01"}]
    a = by_key(answer(later, speed_kph=3.0, offload_pct=0, history=hist))["consistency"]
    assert a["verdict"] == "unknown" and "not yet measured" in a["answer"]


def test_change_judged_once_repeatability_is_set(healthy, monkeypatch):
    monkeypatch.setitem(analyser.MDC, "lateral_sd_cm", 0.5)
    hist = [{"metrics": healthy, "speed_kph": 3.0, "offload_pct": 0, "started_at": "2026-12-01"}]
    worse = copy.deepcopy(healthy)
    worse["crossings"]["lateral_sd_cm"] = healthy["crossings"]["lateral_sd_cm"] + 1.0
    got = by_key(answer(worse, speed_kph=3.0, offload_pct=0, history=hist))
    assert got["consistency"]["verdict"] == "watch"
    same = copy.deepcopy(healthy)
    same["crossings"]["lateral_sd_cm"] = healthy["crossings"]["lateral_sd_cm"] + 0.2
    got = by_key(answer(same, speed_kph=3.0, offload_pct=0, history=hist))
    assert got["consistency"]["verdict"] == "good"


def test_hand_overs_outside_the_feet(healthy):
    m = copy.deepcopy(healthy)
    m["crossings"]["outside_lanes"] = max(1, int(0.2 * m["crossings"]["n"]))
    assert by_key(answer(m, speed_kph=3.0, offload_pct=0))["balance"]["verdict"] == "notable"
    m["crossings"]["outside_lanes"] = 1
    assert by_key(answer(m, speed_kph=3.0, offload_pct=0))["balance"]["verdict"] == "watch"


def test_fatigue_during_the_test():
    m = metrics_for(Walker(seconds=70, lateral_sd=0.004, lateral_sd_end=0.03))
    a = by_key(answer(m, speed_kph=3.0, offload_pct=0))["irregular"]
    assert a["verdict"] == "watch" and "end of the test" in a["answer"]


def test_jogging_is_explained():
    m = metrics_for(Walker(seconds=60, cadence=130, belt_m_s=1.5,
                           double_support=lambda k: 0.2 if k < 90 else -0.25))
    r = answer(m, speed_kph=5.4, offload_pct=0)
    assert any("jogging steps" in n for n in r["notes"])


def test_no_crossings_located_is_not_judged(healthy):
    m = copy.deepcopy(healthy)
    m["crossings"] = {"n": 0}
    m["drift"] = {"available": False}
    a = by_key(answer(m, speed_kph=3.0, offload_pct=0))
    assert a["consistency"]["verdict"] == "unknown"
    assert a["balance"]["verdict"] == "unknown"


def test_the_split_adds_up_to_100_rounded_half_up(healthy):
    m = copy.deepcopy(healthy)
    m["load"] |= {"left_pct": 50.5, "right_pct": 49.5, "asymmetry_pct": 2.0}
    assert "left 51%, right 49%" in by_key(answer(m, speed_kph=3.0, offload_pct=0))["load"]["answer"]
