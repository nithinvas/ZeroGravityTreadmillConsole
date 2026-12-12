"""Five plain questions about a COP test, answered with their basis.

Built the way the patient advisor is (treadmill/advisor): arithmetic and rules
written down here, never a language model. Each answer carries the numbers it
came from, the rule that decided it and the papers behind the rule, so the
therapist reviews the basis instead of trusting a sentence.

The research gives *group* differences -- people with MS, after amputation,
after stroke, older fallers -- and almost no per-patient cut-offs. So:

* where a threshold is published (step-time symmetry: within 5% is symmetric,
  around 1.38 people notice it), it is used and named;
* where none is (crossing wander, KDE area), the first test is a baseline and
  later tests are compared with it, at the same speed and offload;
* nothing is called a change until this machine's own repeatability (the
  minimal detectable change, from test-retest on the rig) is known. Until
  then the numbers are shown and the change is "not yet judged".

Verdicts: "good" (even / steady), "watch", "notable", "unknown".
"""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass, field
from typing import Any

from treadmill.advisor.engine import LOAD_ASYMMETRY_PCT, SYMMETRIC_RATIO, VISIBLE_ASYMMETRY_RATIO
from treadmill.advisor.sources import SOURCES

#: Load difference between the legs (percent of the larger) treated as even.
LOAD_EVEN_PCT = 5.0
#: A single-support line difference worth naming, as |(L-R)/(L+R)|.
LINE_SI_NOTABLE = 0.10
#: Crossing shifted toward one foot by this share of the step width.
LATERAL_SYMMETRY_PCT = 10.0
#: Share of crossings landing outside the space between the feet.
OUTSIDE_WATCH = 0.02
OUTSIDE_NOTABLE = 0.10
#: Within-test drift: wander in the last third this many times the first,
#: and by at least this much, before it is called growing.
DRIFT_RATIO = 1.5
DRIFT_MIN_CM = 0.5
DRIFT_CV_POINTS = 2.0
#: Minimal detectable change per measure, from test-retest on this machine.
#: None until measured: changes are then reported but not judged.
MDC: dict[str, float | None] = {"lateral_sd_cm": None, "ap_sd_cm": None, "area95_cm2": None,
                                "line_symmetry_index": None, "load_asymmetry_pct": None}
#: Tests compared across sessions only at the same speed and offload.
SAME_SPEED_KPH = 0.15
SAME_OFFLOAD_PCT = 5.0
SLOW_KPH = 1.5

DISCLAIMER = ("Decision support for the treating clinician. These figures describe how the "
              "load moved on the treadmill deck during this test; they are not a diagnosis.")


@dataclass
class Answer:
    key: str
    question: str
    answer: str
    verdict: str
    basis: list[str] = field(default_factory=list)
    rule: str = ""
    sources: list[str] = field(default_factory=list)


def answer(metrics: dict[str, Any], *, speed_kph: float | None = None,
           offload_pct: float | None = None,
           history: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """Answers for one test part. `history` is earlier parts' saved results
    (each with "metrics", "speed_kph", "offload_pct", "started_at")."""
    q = metrics.get("quality", {})
    notes: list[str] = []
    if q.get("rate_band") == "reduced":
        notes.append(f"The board sent {q.get('rate_hz')} samples a second (244 expected): each "
                     "hand-over is only a few samples long, so the wander figures carry extra "
                     "uncertainty and are not compared with other tests.")
    if speed_kph is not None and speed_kph < SLOW_KPH:
        notes.append(f"Slow walking ({speed_kph:.1f} km/h): wander is naturally larger at slow "
                     "speeds, so compare only with tests at the same speed.")
    if q.get("jog_share", 0) > 0:
        steps = q.get("steps", {})
        notes.append(f"{steps.get('jog', 0)} jogging steps (no foot on the deck) were left out: "
                     "the butterfly is a walking measure.")
    if not q.get("belt_known", True):
        notes.append("The belt speed was not known, so each foot's pressure line is shown as the "
                     "deck saw it (a foot that rolls less shows a longer line).")

    if not q.get("enough"):
        why = (f"Only {q.get('strides', 0)} usable strides (at least 20 are needed, about 50 is "
               "best).")
        if q.get("reason"):
            why = q["reason"].capitalize() + ". " + why
        answers = [Answer(k, text, why, "unknown", [], "Too few strides to say anything reliable.",
                          ["strides-needed"]) for k, text in QUESTIONS]
    else:
        comparable = _comparable(history or [], speed_kph, offload_pct, q)
        answers = [_load(metrics), _legs(metrics), _consistency(metrics, comparable, q),
                   _balance(metrics), _irregular(metrics, comparable, q)]

    keys = sorted({s for a in answers for s in a.sources} | {"fda-cds"})
    sources = [{"key": k, **SOURCES[k]} for k in keys if k in SOURCES]
    return {"answers": [asdict(a) for a in answers], "notes": notes, "sources": sources,
            "disclaimer": DISCLAIMER}


QUESTIONS = [
    ("load", "Does the person put equal weight on both legs?"),
    ("legs", "Is one leg moving differently from the other?"),
    ("consistency", "Is the walking consistent from step to step?"),
    ("balance", "Is the person keeping their side-to-side balance?"),
    ("irregular", "Are the steps becoming more irregular?"),
]
_Q = dict(QUESTIONS)


# ---- the five ------------------------------------------------------------------


def _load(m: dict[str, Any]) -> Answer:
    load = m.get("load") or {}
    if not load:
        return Answer("load", _Q["load"], "Not measured.", "unknown")
    lp, rp, asym = load["left_pct"], load["right_pct"], load["asymmetry_pct"]
    # Shown rounded once, so the two always add up to 100 (and match the screen's bar).
    # Half up, as the screen rounds (Python's round() would make 50.5 into 50).
    lp = math.floor(lp + 0.5)
    rp = 100 - lp
    ci = load.get("left_pct_ci")
    basis = [f"Load carried: left {lp:.0f}%, right {rp:.0f}%",
             f"Difference: {asym:.0f}% of the heavier leg"]
    if load.get("peak_left_kg") and load.get("peak_right_kg"):
        basis.append(f"Peak while alone on the deck: left {load['peak_left_kg']:.0f} kg, "
                     f"right {load['peak_right_kg']:.0f} kg")
    if ci:
        basis.append(f"Left share, 90% range from stride to stride: {ci[0]:.0f}-{ci[1]:.0f}%")
    side = load.get("more_on")
    rule = (f"Under {LOAD_EVEN_PCT:.0f}% difference is even; {LOAD_ASYMMETRY_PCT:.0f}% or more is "
            "worth acting on (the advisor's load rule).")
    within_noise = ci is not None and ci[0] <= 50 <= ci[1]
    if asym < LOAD_EVEN_PCT or within_noise:
        return Answer("load", _Q["load"], f"Yes, about evenly: left {lp:.0f}%, right {rp:.0f}%.",
                      "good", basis, rule, [])
    verdict = "notable" if asym >= LOAD_ASYMMETRY_PCT else "watch"
    return Answer("load", _Q["load"],
                  f"More weight goes through the {side} leg: {max(lp, rp):.0f}% against "
                  f"{min(lp, rp):.0f}%.", verdict, basis, rule, [])


def _legs(m: dict[str, Any]) -> Answer:
    legs = m.get("legs") or {}
    cross = m.get("crossings") or {}
    basis: list[str] = []
    findings: list[tuple[int, str]] = []          # (severity 1|2, sentence)

    r, slower = legs.get("step_time_ratio"), legs.get("step_time_slower")
    if r:
        basis.append(f"Step time: left {legs['step_time_left_s']:.2f} s, right "
                     f"{legs['step_time_right_s']:.2f} s (ratio {r:.2f})")
        if r >= VISIBLE_ASYMMETRY_RATIO:
            findings.append((2, f"the {slower} step takes {r:.2f} times as long"))
        elif r > SYMMETRIC_RATIO:
            findings.append((1, f"the {slower} step is slightly longer (ratio {r:.2f})"))
    sr, shorter = legs.get("single_support_ratio"), legs.get("single_support_shorter")
    if sr:
        basis.append(f"Time alone on each foot: left {legs['single_support_left_s']:.2f} s, right "
                     f"{legs['single_support_right_s']:.2f} s (ratio {sr:.2f})")
        if sr >= VISIBLE_ASYMMETRY_RATIO:
            findings.append((2, f"the {shorter} leg is stood on alone for much less time"))
        elif sr > SYMMETRIC_RATIO:
            findings.append((1, f"the {shorter} leg is stood on alone for a little less time"))
    si = legs.get("line_symmetry_index")
    if si is not None:
        frame = "" if legs.get("line_is_foot_frame") else " (as the deck saw it)"
        basis.append(f"Pressure line under each foot{frame}: left {legs['line_left_cm']:.1f} cm, "
                     f"right {legs['line_right_cm']:.1f} cm (index {si:+.2f})")
        ci = legs.get("line_symmetry_ci")
        clear = ci is None or not (ci[0] <= 0 <= ci[1])
        if abs(si) >= LINE_SI_NOTABLE and clear and legs.get("line_is_foot_frame"):
            pct = round(100 * abs(legs["line_left_cm"] - legs["line_right_cm"])
                        / max(legs["line_left_cm"], legs["line_right_cm"]))
            findings.append((1, f"the {legs['line_shorter']} foot rolls through {pct}% less "
                                "(shorter heel-to-toe line)"))
    ls = cross.get("lateral_symmetry_pct_of_width")
    if ls is not None:
        basis.append(f"Crossing point {abs(cross['lateral_symmetry_cm']):.1f} cm toward the "
                     f"{cross.get('toward') or 'middle'} foot ({abs(ls):.0f}% of step width)")
        if abs(ls) >= LATERAL_SYMMETRY_PCT:
            findings.append((1, f"the hand-over is shifted toward the {cross['toward']} foot"))

    rule = (f"Step and stance time ratios: within {SYMMETRIC_RATIO:.2f} is symmetric, "
            f"{VISIBLE_ASYMMETRY_RATIO:.2f} or more is usually visible. Line difference named at "
            f"{LINE_SI_NOTABLE:.2f} if it is larger than its own stride-to-stride uncertainty. "
            f"Crossing shift named at {LATERAL_SYMMETRY_PCT:.0f}% of step width.")
    sources = ["sla-mdc", "asym-perception", "butterfly-ms", "butterfly-kde-fallers"]
    if not findings:
        return Answer("legs", _Q["legs"], "No: both legs are doing the same job.", "good",
                      basis, rule, sources)
    worst = max(s for s, _ in findings)
    text = "Yes: " + "; ".join(t for _, t in findings) + "."
    return Answer("legs", _Q["legs"], text[0].upper() + text[1:],
                  "notable" if worst == 2 else "watch", basis, rule, sources)


def _consistency(m: dict[str, Any], comparable: list[dict[str, Any]], q: dict[str, Any]) -> Answer:
    c = m.get("crossings") or {}
    if c.get("lateral_sd_cm") is None or c.get("ap_sd_cm") is None:
        return Answer("consistency", _Q["consistency"],
                      "Not enough hand-overs could be located to judge consistency.", "unknown",
                      [f"Hand-overs located: {c.get('n', 0)}"],
                      "Needs the crossing point of at least two strides.", [])
    basis = [f"Crossing wander: side to side ±{c['lateral_sd_cm']:.1f} cm, front/back "
             f"±{c['ap_sd_cm']:.1f} cm over {c['n']} strides"]
    kde = c.get("kde")
    if kde:
        basis.append(f"Densest 95% of crossings cover {kde['area95_cm2']:.0f} cm² "
                     f"(densest half: {kde['area50_cm2']:.0f} cm²)")
    if c.get("step_width_sd_cm") is not None:
        basis.append(f"Step width {c['step_width_cm']:.0f} cm, varying by ±{c['step_width_sd_cm']:.1f} cm")
    rule = ("No published cut-off for crossing wander exists. The first test at a speed and "
            "offload is this patient's baseline; later ones are compared with it.")
    sources = ["butterfly-ms", "butterfly-kde-stroke", "butterfly-kde-fallers", "gait-variability"]
    prev = comparable[-1] if comparable else None
    if prev is None or q.get("rate_band") == "reduced":
        text = (f"Baseline recorded: the hand-over point wanders ±{c['lateral_sd_cm']:.1f} cm side "
                f"to side and ±{c['ap_sd_cm']:.1f} cm front to back.")
        return Answer("consistency", _Q["consistency"], text, "unknown", basis, rule, sources)
    pc = prev["metrics"].get("crossings") or {}
    basis.append(f"Last comparable test ({prev.get('started_at', '')[:10]}): "
                 f"±{pc.get('lateral_sd_cm', 0):.1f} cm side to side, "
                 f"±{pc.get('ap_sd_cm', 0):.1f} cm front/back")
    change = _judge(c.get("lateral_sd_cm"), pc.get("lateral_sd_cm"), "lateral_sd_cm")
    text = {"better": "More consistent than last time.",
            "worse": "Less consistent than last time.",
            "same": "About as consistent as last time.",
            "unjudged": (f"Wander ±{c['lateral_sd_cm']:.1f} cm now, ±{pc.get('lateral_sd_cm', 0):.1f} cm "
                         "last time. This machine's repeatability is not yet measured, so the "
                         "difference is not judged.")}[change]
    verdict = {"better": "good", "same": "good", "worse": "watch", "unjudged": "unknown"}[change]
    return Answer("consistency", _Q["consistency"], text, verdict, basis, rule, sources)


def _balance(m: dict[str, Any]) -> Answer:
    c = m.get("crossings") or {}
    n = c.get("n", 0)
    if not n or c.get("lateral_sd_cm") is None:
        return Answer("balance", _Q["balance"],
                      "Not enough hand-overs could be located to judge side-to-side control.",
                      "unknown", [f"Hand-overs located: {n}"],
                      "Needs the crossing point of at least two strides.", [])
    out = c.get("outside_lanes", 0)
    share = out / n if n else 0.0
    basis = [f"Side-to-side wander of the hand-over: ±{c.get('lateral_sd_cm', 0):.1f} cm",
             f"Hand-overs outside the space between the feet: {out} of {n}"]
    if c.get("step_width_sd_cm") is not None:
        basis.append(f"Step width varies by ±{c['step_width_sd_cm']:.1f} cm")
    rule = ("Walking on a treadmill cannot measure balance directly. Proxies: how far the "
            "hand-over strays sideways, and hand-overs landing outside the feet (seen in older "
            f"fallers). {OUTSIDE_NOTABLE:.0%} or more outside is named; any is watched. Confirm with a "
            "balance test (for example Berg, or timed up-and-go).")
    sources = ["butterfly-kde-fallers", "butterfly-ms"]
    if share >= OUTSIDE_NOTABLE:
        return Answer("balance", _Q["balance"],
                      f"Side-to-side control looks unsteady: {out} of {n} hand-overs landed outside "
                      "the feet.", "notable", basis, rule, sources)
    if share >= OUTSIDE_WATCH:
        return Answer("balance", _Q["balance"],
                      f"Mostly steady; {out} hand-over{'s' if out != 1 else ''} strayed outside the feet.",
                      "watch", basis, rule, sources)
    return Answer("balance", _Q["balance"],
                  "Side-to-side control looks steady: every hand-over stayed between the feet.",
                  "good", basis, rule, sources)


def _irregular(m: dict[str, Any], comparable: list[dict[str, Any]], q: dict[str, Any]) -> Answer:
    d = m.get("drift") or {}
    basis: list[str] = []
    growing: list[str] = []
    sources = ["gait-variability", "butterfly-amputation"]
    if d.get("available"):
        a, b = d["lateral_sd_first_cm"], d["lateral_sd_last_cm"]
        basis.append(f"Side-to-side wander, first third ±{a:.1f} cm, last third ±{b:.1f} cm")
        if b >= DRIFT_RATIO * a and b - a >= DRIFT_MIN_CM:
            growing.append("the hand-over wandered more by the end of the test")
        a2, b2 = d["ap_sd_first_cm"], d["ap_sd_last_cm"]
        basis.append(f"Front/back wander, first third ±{a2:.1f} cm, last third ±{b2:.1f} cm")
        if b2 >= DRIFT_RATIO * a2 and b2 - a2 >= DRIFT_MIN_CM:
            growing.append("front/back wander grew during the test")
        if "step_time_cv_first_pct" in d:
            c1, c2 = d["step_time_cv_first_pct"], d["step_time_cv_last_pct"]
            basis.append(f"Step-time variation, first third {c1:.1f}%, last third {c2:.1f}%")
            if c2 - c1 >= DRIFT_CV_POINTS:
                growing.append("step timing became less regular")
    else:
        basis.append(f"Within-test trend: {d.get('reason', 'not available')}")
    prev = comparable[-1] if comparable else None
    if prev is not None and q.get("rate_band") != "reduced":
        pc = (prev["metrics"].get("crossings") or {})
        c = m.get("crossings") or {}
        if pc.get("kde") and c.get("kde"):
            basis.append(f"Area of 95% of hand-overs: {c['kde']['area95_cm2']:.0f} cm² now, "
                         f"{pc['kde']['area95_cm2']:.0f} cm² last comparable test")
    rule = (f"Within the test: wander in the last third at least {DRIFT_RATIO} times the first and "
            f"{DRIFT_MIN_CM} cm more, or step-time variation up {DRIFT_CV_POINTS:.0f} points. Across "
            "sessions: only at the same speed and offload, and only beyond this machine's measured "
            "repeatability.")
    if growing:
        return Answer("irregular", _Q["irregular"],
                      "Yes, during this test: " + "; ".join(growing) + ". Fatigue is a common "
                      "reason; consider a rest or more offload.", "watch", basis, rule, sources)
    if not d.get("available"):
        return Answer("irregular", _Q["irregular"], "Not enough strides to tell.", "unknown",
                      basis, rule, sources)
    return Answer("irregular", _Q["irregular"], "No: the steps stayed as regular at the end as at "
                  "the start.", "good", basis, rule, sources)


# ---- helpers ---------------------------------------------------------------------


def _comparable(history: list[dict[str, Any]], speed: float | None, offload: float | None,
                q: dict[str, Any]) -> list[dict[str, Any]]:
    out = []
    for h in history:
        hm = h.get("metrics") or {}
        hq = hm.get("quality") or {}
        if not hq.get("enough") or hq.get("rate_band") == "reduced":
            continue
        if speed is None or h.get("speed_kph") is None or abs(h["speed_kph"] - speed) > SAME_SPEED_KPH:
            continue
        ho, o = h.get("offload_pct"), offload
        if (ho is None) != (o is None) or (ho is not None and abs(ho - o) > SAME_OFFLOAD_PCT):
            continue
        out.append(h)
    out.sort(key=lambda h: h.get("started_at", ""))
    return out


def _judge(now: float | None, before: float | None, key: str) -> str:
    mdc = MDC.get(key)
    if now is None or before is None or mdc is None:
        return "unjudged"
    if now <= before - mdc:
        return "better"
    if now >= before + mdc:
        return "worse"
    return "same"
