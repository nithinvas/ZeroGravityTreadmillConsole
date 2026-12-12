"""The patient advisor: what has changed across a patient's sessions, and what
a therapist might consider next.

Phase one is deliberately not a language model. Everything here is arithmetic
on the saved sessions and rules written down in this file, for three reasons:

* **It cannot invent a number.** Small offline models get figures wrong; a
  report a therapist acts on must not.
* **Every statement can be checked.** Each finding and suggestion carries the
  numbers it came from, the rule that fired and the source behind the rule
  (sources.py). That is what FDA's clinical decision support guidance asks of
  software that is meant to support a clinician rather than replace them.
* **It runs instantly** on the console's four small cores, which are also
  running the pump's safety loop.

The analysis, in order:

1. **Digest** each session: walking time, steps, cadence, step length, step
   timing symmetry (left vs right), step-to-step variability, load through
   each leg and steps over the surgeon's limit, the offload and belt speed.
2. **Clean**: leave out sessions too short or too unreliable to say anything
   (on the first rig, 10 of 15 sessions were tests of a few seconds), and say
   which and why.
3. **Compare like with like**: cadence and step length depend on belt speed
   and offload, so the latest session is compared with the earliest one at the
   same speed -- and the same offload where there is one.
4. **Judge change** against published thresholds where they exist (step
   length 0.02 m; symmetry ratio 0.15) and against the measurement's own
   uncertainty everywhere, so day-to-day noise is not reported as progress.
5. **Suggest**, conservatively, with the basis shown. Suggestions are for the
   therapist to decide; the advisor never changes a setting.
"""

from __future__ import annotations

import math
import statistics
from dataclasses import asdict, dataclass, field
from datetime import datetime
from typing import Any

from treadmill.advisor.sources import SOURCES

ENGINE_VERSION = "advisor 1.0.0"

# ---- what makes a session usable --------------------------------------------
#: Less walking than this says little about gait: a few seconds of stepping on
#: and off. The first rig had sessions of 3, 5 and 32 seconds with no steps.
MIN_WALKING_S = 60.0
MIN_ACCEPTED_STEPS = 40
#: Below this share of detected steps accepted, the gait engine could not
#: measure the walk confidently enough to compare it with another.
MIN_ACCEPTANCE = 0.6
#: Steps per side needed before a left/right comparison means anything.
MIN_STEPS_PER_SIDE = 10
#: A session whose steps the gait engine was mostly unsure of is kept, but not
#: trusted for comparisons while cleaner sessions exist. On the first rig one
#: session had 231 of 424 steps at medium confidence -- and read 164 steps/min
#: at 1 km/h, which is extra steps being detected, not a patient shuffling.
MIN_HIGH_CONFIDENCE = 0.6
#: Walking cadence above this at slow belt speeds is almost certainly the
#: detector counting extra steps. A measurement sanity check, not a clinical norm.
IMPLAUSIBLE_CADENCE_SPM = 150.0
IMPLAUSIBLE_BELOW_KPH = 2.5
#: Steps the gait engine classed as running. On a rehabilitation walk, more
#: than a few means the detector misread the walk (or it was not a walk).
MAX_RUNNING_SHARE = 0.3
#: Step-time variability (robust CV) above this is too irregular to tell
#: walking from detection noise, so no trend is claimed from it.
RELIABLE_CV_PCT = 15.0

# ---- matching conditions ----------------------------------------------------
SAME_SPEED_KPH = 0.15
SAME_OFFLOAD_PCT = 5.0

# ---- what counts as a real change ----------------------------------------------
#: Anchor-based MCID for step length after knee arthroplasty (sources: tka-mcid).
STEP_LENGTH_MCID_M = 0.02
#: No MCID is published for cadence; this is only a floor under the statistical
#: test, so a 1 step/min wobble on a huge session is not called a change.
CADENCE_FLOOR_SPM = 3.0
#: Minimal detectable change in step asymmetry ratio (sources: sla-mdc).
SYMMETRY_MDC = 0.15
#: Within 5% counts as symmetric (sources: sla-mdc); around 1.38 people notice
#: it (sources: asym-perception).
SYMMETRIC_RATIO = 1.05
VISIBLE_ASYMMETRY_RATIO = 1.38
#: Load difference between legs worth mentioning, in percent of the larger.
LOAD_ASYMMETRY_PCT = 15.0
#: Share of steps over the weight-bearing limit that calls for holding offload.
OVER_LIMIT_ATTENTION_PCT = 10.0
OVER_LIMIT_CLEAR_PCT = 2.0
#: Two-sided z for "beyond measurement uncertainty".
Z = 2.0

# ---- suggestions ------------------------------------------------------------
OFFLOAD_STEP_PCT = (5, 10)
LOW_OFFLOAD_PCT = 30.0
SHORT_WALK_S = 300.0
MIN_SESSIONS_FOR_PROGRESS = 2


# =============================================================================
# 1. digest
# =============================================================================


@dataclass
class SessionDigest:
    id: str
    started_at: str
    duration_s: float
    walking_s: float
    distance_m: float
    speed_kph: float | None
    offload_pct: float | None
    offload_by_machine: bool
    limit_kg: float | None
    body_weight_kg: float | None
    steps_total: int
    steps_accepted: int
    acceptance: float | None
    cadence_spm: float | None
    cadence_se: float | None
    step_length_m: float | None
    step_length_se: float | None
    step_time_cv_pct: float | None
    symmetry_ratio: float | None
    symmetry_slower_side: str | None
    load_left_kg: float | None
    load_right_kg: float | None
    load_asymmetry_pct: float | None
    wb_steps: int
    steps_over: int
    pct_over: float | None
    high_confidence: float | None = None
    running_share: float | None = None
    usable: bool = True
    excluded_reason: str = ""
    #: Kept, but not trusted for comparisons while cleaner sessions exist.
    suspect_reason: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {k: (round(v, 4) if isinstance(v, float) else v) for k, v in asdict(self).items()}


def _num(value: Any) -> float | None:
    try:
        f = float(value)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def _median_se(q1: float | None, q3: float | None, n: int) -> float | None:
    """Standard error of a median from its interquartile range.

    IQR/1.349 estimates the spread of a roughly normal sample; the median's
    standard error is about 1.253 times the mean's.
    """
    if q1 is None or q3 is None or n < 5:
        return None
    return 1.253 * ((q3 - q1) / 1.349) / math.sqrt(n)


def digest(meta: dict[str, Any], summary: dict[str, Any] | None,
           steps: list[dict[str, Any]]) -> SessionDigest:
    """Everything the advisor needs from one saved session."""
    details = meta.get("details") or {}
    summary = summary or {}
    main_id = summary.get("main_condition_id")
    block = next((b for b in summary.get("blocks") or []
                  if b.get("condition", {}).get("id") == main_id), None) or {}
    cond = block.get("condition") or {}

    cadence = block.get("cadence_spm") or {}
    length = block.get("step_length_m") or {}
    n_main = int(block.get("steps_accepted") or 0)

    # Step-level measures, from the main condition's accepted, steady steps.
    good = [s for s in steps if s.get("accepted") and not s.get("transition")
            and not s.get("running") and (main_id is None or s.get("condition_id") == main_id)]
    times = [s["step_time_s"] for s in good if _num(s.get("step_time_s"))]
    cv = None
    if len(times) >= 20:
        # Robust: median absolute deviation, scaled to match a standard
        # deviation. A few mis-detected steps should not read as an unsteady
        # patient, and with a plain SD they do.
        med = statistics.median(times)
        mad = statistics.median([abs(t - med) for t in times])
        cv = 100.0 * 1.4826 * mad / med if med > 0 else None
    # Confidence and running are judged on every accepted step, running ones
    # included: on the rig, a session's medium-confidence steps were exactly
    # the ones classified as running, so counting only walking steps hid both.
    every = [s for s in steps if s.get("accepted") and not s.get("transition")
             and (main_id is None or s.get("condition_id") == main_id)]
    high = sum(1 for s in every if s.get("confidence") == "high")
    running = sum(1 for s in every if s.get("running"))
    left = [s["step_time_s"] for s in good if s.get("side") == "L" and _num(s.get("step_time_s"))]
    right = [s["step_time_s"] for s in good if s.get("side") == "R" and _num(s.get("step_time_s"))]
    ratio, slower = None, None
    if len(left) >= MIN_STEPS_PER_SIDE and len(right) >= MIN_STEPS_PER_SIDE:
        ml, mr = statistics.median(left), statistics.median(right)
        if min(ml, mr) > 0:
            ratio = max(ml, mr) / min(ml, mr)
            slower = "left" if ml > mr else "right"

    wb = summary.get("weight_bearing") or {}
    wbs = wb.get("session") or {}
    ll, lr = _num(wbs.get("left_median_kg")), _num(wbs.get("right_median_kg"))
    load_asym = (100.0 * abs(ll - lr) / max(ll, lr)) if ll and lr and max(ll, lr) > 0 else None
    wb_steps = int(wbs.get("steps") or 0)
    over = int(wbs.get("steps_over") or 0)
    limit = _num(details.get("weight_bearing_limit_kg"))

    total = int(summary.get("steps_total") or 0)
    accepted = int(summary.get("steps_accepted") or 0)
    d = SessionDigest(
        id=str(meta.get("id", "")),
        started_at=str(meta.get("started_at", "")),
        duration_s=float(_num(meta.get("duration_s")) or 0.0),
        walking_s=float(_num(summary.get("walking_s")) or 0.0),
        distance_m=float(_num(summary.get("distance_m")) or 0.0),
        speed_kph=_num(cond.get("speed_kph")) if cond else _num(details.get("speed_kph")),
        offload_pct=_num(cond.get("bws_percent")) if cond else _num(details.get("bws_percent")),
        offload_by_machine=bool(details.get("bws_applied_by_machine")),
        limit_kg=limit,
        body_weight_kg=_num(details.get("body_weight_kg")),
        steps_total=total,
        steps_accepted=accepted,
        acceptance=(accepted / total) if total else None,
        cadence_spm=_num(cadence.get("median")),
        cadence_se=_median_se(_num(cadence.get("q1")), _num(cadence.get("q3")), n_main),
        step_length_m=_num(length.get("median")),
        step_length_se=_median_se(_num(length.get("q1")), _num(length.get("q3")), n_main),
        step_time_cv_pct=cv,
        symmetry_ratio=ratio,
        symmetry_slower_side=slower,
        load_left_kg=ll,
        load_right_kg=lr,
        load_asymmetry_pct=load_asym,
        wb_steps=wb_steps,
        steps_over=over,
        pct_over=(100.0 * over / wb_steps) if (limit and wb_steps) else None,
        high_confidence=(high / len(every)) if every else None,
        running_share=(running / len(every)) if every else None,
    )
    # 2. clean
    if d.walking_s < MIN_WALKING_S:
        d.usable, d.excluded_reason = False, (
            f"only {d.walking_s:.0f} s of walking" if d.walking_s else "no walking recorded")
    elif d.steps_accepted < MIN_ACCEPTED_STEPS:
        d.usable, d.excluded_reason = False, f"only {d.steps_accepted} steps measured"
    elif d.acceptance is not None and d.acceptance < MIN_ACCEPTANCE:
        d.usable, d.excluded_reason = False, (
            f"only {100 * d.acceptance:.0f}% of steps could be measured confidently")
    elif d.cadence_spm is None or d.step_length_m is None:
        d.usable, d.excluded_reason = False, "no cadence or step length for the main condition"
    if d.usable:
        if (d.cadence_spm is not None and d.cadence_spm > IMPLAUSIBLE_CADENCE_SPM
                and d.speed_kph is not None and d.speed_kph < IMPLAUSIBLE_BELOW_KPH):
            d.suspect_reason = (f"{d.cadence_spm:.0f} steps/min at {d.speed_kph} km/h is unusual "
                                "for walking; extra steps may have been detected")
        elif d.running_share is not None and d.running_share > MAX_RUNNING_SHARE:
            d.suspect_reason = (f"{100 * d.running_share:.0f}% of steps were classified as "
                                "running, at a walking speed")
        elif d.high_confidence is not None and d.high_confidence < MIN_HIGH_CONFIDENCE:
            d.suspect_reason = (f"only {100 * d.high_confidence:.0f}% of steps were detected "
                                "with high confidence")
    return d


# =============================================================================
# 3-4. compare
# =============================================================================


@dataclass
class Change:
    key: str
    label: str
    unit: str
    first: float | None
    latest: float | None
    delta: float | None
    #: "better", "worse", "neutral" (a direction that is neither), or "none"
    #: (within noise / not enough data).
    verdict: str
    why: str
    series: list[dict[str, Any]] = field(default_factory=list)
    sources: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        out = asdict(self)
        for k in ("first", "latest", "delta"):
            if isinstance(out[k], float):
                out[k] = round(out[k], 4)
        return out


def _beyond_noise(a: float, b: float, se_a: float | None, se_b: float | None) -> bool | None:
    if se_a is None or se_b is None:
        return None
    return abs(b - a) > Z * math.hypot(se_a, se_b)


def _same(a: float | None, b: float | None, tol: float) -> bool:
    return a is not None and b is not None and abs(a - b) <= tol


def comparison_pair(usable: list[SessionDigest]) -> tuple[SessionDigest, SessionDigest, str] | None:
    """The earliest session comparable with the latest, and how comparable it is."""
    if len(usable) < MIN_SESSIONS_FOR_PROGRESS:
        return None
    latest = usable[-1]
    same_both = [d for d in usable[:-1] if _same(d.speed_kph, latest.speed_kph, SAME_SPEED_KPH)
                 and _same(d.offload_pct, latest.offload_pct, SAME_OFFLOAD_PCT)]
    if same_both:
        return same_both[0], latest, "same speed and offload"
    same_speed = [d for d in usable[:-1] if _same(d.speed_kph, latest.speed_kph, SAME_SPEED_KPH)]
    if same_speed:
        return same_speed[0], latest, "same speed, different offload"
    return usable[0], latest, "different speed"


def _series(usable: list[SessionDigest], attr: str) -> list[dict[str, Any]]:
    return [{"session": d.id, "at": d.started_at, "value": round(getattr(d, attr), 4)}
            for d in usable if getattr(d, attr) is not None]


def changes(usable: list[SessionDigest], first: SessionDigest, latest: SessionDigest) -> list[Change]:
    out: list[Change] = []

    # Step length: published MCID and the measurement's own uncertainty.
    a, b = first.step_length_m, latest.step_length_m
    if a is not None and b is not None:
        noise = _beyond_noise(a, b, first.step_length_se, latest.step_length_se)
        big = abs(b - a) >= STEP_LENGTH_MCID_M
        real = big and noise is not False
        verdict = ("better" if b > a else "worse") if real else "none"
        why = (f"{'Meets' if big else 'Below'} the 0.02 m meaningful-change threshold"
               + ("" if noise is None else
                  f"; {'beyond' if noise else 'within'} measurement uncertainty"))
        out.append(Change("step_length", "Step length", "m", a, b, b - a, verdict, why,
                          _series(usable, "step_length_m"), ["tka-mcid"]))

    # Cadence: no MCID; reported, judged only against noise, and not called
    # better or worse -- at a fixed belt speed, longer steps mean fewer of them.
    a, b = first.cadence_spm, latest.cadence_spm
    if a is not None and b is not None:
        noise = _beyond_noise(a, b, first.cadence_se, latest.cadence_se)
        real = abs(b - a) >= CADENCE_FLOOR_SPM and noise is not False
        out.append(Change("cadence", "Cadence", "steps/min", a, b, b - a,
                          "neutral" if real else "none",
                          "No published threshold; " + ("beyond" if real else "within")
                          + " this patient's measurement uncertainty. At a fixed belt speed, "
                            "cadence moves opposite to step length.",
                          _series(usable, "cadence_spm"), []))

    # Step timing symmetry: MDC 0.15 in ratio.
    a, b = first.symmetry_ratio, latest.symmetry_ratio
    if a is not None and b is not None:
        real = abs(b - a) >= SYMMETRY_MDC
        out.append(Change("symmetry", "Step timing, left vs right", "ratio", a, b, b - a,
                          ("better" if b < a else "worse") if real else "none",
                          f"{'At or above' if real else 'Below'} the 0.15 minimal detectable change "
                          "(1.00 is perfectly even)",
                          _series(usable, "symmetry_ratio"), ["sla-mdc", "asym-perception"]))

    # Variability: no validated cut-off; this patient's own trend, 25% relative.
    a, b = first.step_time_cv_pct, latest.step_time_cv_pct
    if a is not None and b is not None and a > 0:
        reliable = a <= RELIABLE_CV_PCT and b <= RELIABLE_CV_PCT
        rel = (b - a) / a
        real = reliable and abs(rel) >= 0.25
        why = ("No validated cut-off; a 25% relative change in this patient's own "
               "variability is reported. Lower is steadier." if reliable else
               f"Step timing varies by more than {RELIABLE_CV_PCT:.0f}% from step to step, too "
               "irregular to tell walking from detection noise; no trend is claimed.")
        out.append(Change("variability", "Step-to-step variability", "% CV", a, b, b - a,
                          ("better" if b < a else "worse") if real else "none", why,
                          _series(usable, "step_time_cv_pct"), ["gait-variability"]))

    # Walking time per session: descriptive.
    a, b = first.walking_s, latest.walking_s
    out.append(Change("walking", "Walking time", "s", a, b, b - a,
                      ("better" if b > a else "worse") if abs(b - a) >= 30 else "none",
                      "Per session; 30 s or more is reported.",
                      _series(usable, "walking_s"), []))

    # Offload: lower with gait holding up is progress, but it is a setting, not
    # an outcome -- so it is reported, and judged only alongside the others.
    a, b = first.offload_pct, latest.offload_pct
    if a is not None and b is not None:
        out.append(Change("offload", "Offload", "%", a, b, b - a,
                          "neutral" if abs(b - a) >= 1 else "none",
                          "Set by the therapist; reported for context.",
                          _series(usable, "offload_pct"), []))

    # Steps over the weight-bearing limit.
    a, b = first.pct_over, latest.pct_over
    if a is not None and b is not None:
        real = abs(b - a) >= 5.0
        out.append(Change("over_limit", "Steps over the weight limit", "%", a, b, b - a,
                          ("better" if b < a else "worse") if real else "none",
                          "Share of steps above the surgeon's limit; 5 points or more is reported.",
                          _series(usable, "pct_over"), ["pwb-compliance"]))
    return out


# =============================================================================
# 5. suggest
# =============================================================================


@dataclass
class Suggestion:
    key: str
    #: "attention" (act on before the next session), "consider", or "info".
    level: str
    title: str
    text: str
    basis: list[str]
    rule: str
    sources: list[str]

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def _fmt_pct(x: float | None) -> str:
    return "—" if x is None else f"{x:.0f}%"


def suggest(usable: list[SessionDigest], excluded: list[SessionDigest],
            pair: tuple[SessionDigest, SessionDigest, str] | None,
            found: dict[str, Change],
            suspect: list[SessionDigest] | None = None) -> list[Suggestion]:
    out: list[Suggestion] = []
    if not usable:
        return out
    latest = usable[-1]

    # -- the weight-bearing limit comes first: it is the surgeon's instruction.
    over_now = latest.pct_over is not None and latest.pct_over >= OVER_LIMIT_ATTENTION_PCT
    if over_now and latest.limit_kg is not None:
        out.append(Suggestion(
            "limit_exceeded", "attention",
            "Steps are going over the weight-bearing limit",
            f"In the latest session {latest.steps_over} of {latest.wb_steps} steps "
            f"({latest.pct_over:.0f}%) went over the {latest.limit_kg:.0f} kg limit. "
            f"Keep the offload at {_fmt_pct(latest.offload_pct)} or raise it; do not reduce it "
            "until steps stay under the limit.",
            [f"Limit: {latest.limit_kg:.0f} kg per leg",
             f"Steps over: {latest.steps_over} of {latest.wb_steps} ({latest.pct_over:.0f}%)",
             f"Offload: {_fmt_pct(latest.offload_pct)}"],
            f"Steps over the limit at or above {OVER_LIMIT_ATTENTION_PCT:.0f}% of the session.",
            ["pwb-compliance"]))

    sym = found.get("symmetry")
    if sym and sym.verdict == "worse":
        out.append(Suggestion(
            "asymmetry_worse", "attention",
            "Left and right steps have become less even",
            f"Step timing went from a ratio of {sym.first:.2f} to {sym.latest:.2f} "
            f"({latest.symmetry_slower_side} side slower). Check for pain or fatigue before "
            "reducing support.",
            [f"Symmetry ratio {sym.first:.2f} → {sym.latest:.2f} (1.00 is even)",
             f"Change {sym.delta:+.2f}; minimal detectable change 0.15"],
            "Symmetry ratio worsened by at least the minimal detectable change (0.15).",
            ["sla-mdc"]))
    elif latest.symmetry_ratio is not None and latest.symmetry_ratio >= VISIBLE_ASYMMETRY_RATIO:
        out.append(Suggestion(
            "asymmetry_visible", "consider",
            "Uneven stepping is large enough to see",
            f"The {latest.symmetry_slower_side} step takes {latest.symmetry_ratio:.2f} times as "
            "long as the other. Asymmetry of this size is usually visible; it may be worth "
            "addressing before progressing support or speed.",
            [f"Symmetry ratio {latest.symmetry_ratio:.2f}",
             f"Noticeable from about {VISIBLE_ASYMMETRY_RATIO:.2f}"],
            f"Latest symmetry ratio at or above {VISIBLE_ASYMMETRY_RATIO:.2f}.",
            ["asym-perception"]))

    if (latest.load_asymmetry_pct is not None and latest.load_asymmetry_pct >= LOAD_ASYMMETRY_PCT
            and latest.load_left_kg and latest.load_right_kg):
        lighter = "left" if latest.load_left_kg < latest.load_right_kg else "right"
        out.append(Suggestion(
            "load_asymmetry", "info",
            f"Less weight is going through the {lighter} leg",
            f"Median load per step: left {latest.load_left_kg:.1f} kg, right "
            f"{latest.load_right_kg:.1f} kg ({latest.load_asymmetry_pct:.0f}% difference). "
            "Expected while protecting an operated leg; worth watching as it recovers.",
            [f"Left {latest.load_left_kg:.1f} kg, right {latest.load_right_kg:.1f} kg"],
            f"Load difference between legs of {LOAD_ASYMMETRY_PCT:.0f}% or more.",
            []))

    # -- reducing offload: only when nothing above argues against it.
    blocking = {s.key for s in out} & {"limit_exceeded", "asymmetry_worse"}
    same_offload = [d for d in usable if _same(d.offload_pct, latest.offload_pct, 0.5)]
    var = found.get("variability")
    steady = (len(same_offload) >= 2
              and latest.offload_pct is not None and latest.offload_pct >= 5
              and not blocking
              and (latest.symmetry_ratio is None or latest.symmetry_ratio < VISIBLE_ASYMMETRY_RATIO)
              and (latest.acceptance or 0) >= 0.8
              and not (var and var.verdict == "worse")
              and (latest.pct_over is None or latest.pct_over <= OVER_LIMIT_CLEAR_PCT))
    if steady:
        n = latest.offload_pct
        lo, hi = max(0, n - OFFLOAD_STEP_PCT[1]), max(0, n - OFFLOAD_STEP_PCT[0])
        if n <= LOW_OFFLOAD_PCT:
            lo = max(0, n - OFFLOAD_STEP_PCT[0])
        basis = [f"{len(same_offload)} sessions at {n:.0f}% offload",
                 f"{100 * (latest.acceptance or 0):.0f}% of steps measured confidently"]
        if latest.limit_kg is not None and latest.pct_over is not None:
            basis.append(f"Steps over the {latest.limit_kg:.0f} kg limit: {latest.pct_over:.0f}%")
        if latest.symmetry_ratio is not None:
            basis.append(f"Step timing ratio {latest.symmetry_ratio:.2f}")
        target = f"{lo:.0f}%" if lo == hi else f"{lo:.0f}–{hi:.0f}%"
        out.append(Suggestion(
            "reduce_offload", "consider",
            f"Consider reducing the offload to {target}",
            f"Gait has held up across {len(same_offload)} sessions at {n:.0f}%: stepping is "
            "being measured reliably"
            + (", no steps over the weight limit" if latest.limit_kg is not None else "")
            + (", and left and right are not visibly uneven" if latest.symmetry_ratio is not None
               else "")
            + ". Progression is individual; steps of 5 points are common in published "
              "protocols, 10 by clinic convention."
            + (" Below 30% the walking pattern is close to unsupported walking." if n <= 40 else ""),
            basis,
            "Two or more sessions at the same offload, with no limit breaches, no worsening "
            "symmetry or variability, and at least 80% of steps measured.",
            ["bwstt-individual", "alterg-increments", "tka-alterg-trial", "bwstt-30"]))

    if latest.walking_s < SHORT_WALK_S:
        out.append(Suggestion(
            "short_sessions", "info",
            "Walking bouts are short",
            f"The latest session had {latest.walking_s / 60:.1f} min of walking. Longer bouts "
            "give steadier measurements, so changes between sessions are easier to trust.",
            [f"Walking time {latest.walking_s:.0f} s"],
            f"Latest walking time under {SHORT_WALK_S / 60:.0f} minutes.",
            []))

    for d in suspect or []:
        used = pair is not None and d.id in (pair[0].id, pair[1].id)
        out.append(Suggestion(
            f"check_{d.id}", "consider",
            f"Check the session on {_date(d.started_at)}",
            f"Its measurements look unreliable: {d.suspect_reason}. "
            + ("It is still in the comparison, because there are not enough cleaner sessions. "
               if used else "It is left out of the comparison while cleaner sessions exist. ")
            + "If the patient was walking normally, this points at step detection rather than "
              "at the patient.",
            [f"{d.cadence_spm:.0f} steps/min, {d.step_length_m:.2f} m steps at "
             f"{d.speed_kph} km/h",
             f"High-confidence steps: {100 * (d.high_confidence or 0):.0f}%",
             f"Steps classified as running: {100 * (d.running_share or 0):.0f}%"],
            f"Cadence above {IMPLAUSIBLE_CADENCE_SPM:.0f} steps/min below "
            f"{IMPLAUSIBLE_BELOW_KPH} km/h, over {100 * MAX_RUNNING_SHARE:.0f}% of steps "
            f"classified as running, or under {100 * MIN_HIGH_CONFIDENCE:.0f}% of steps detected "
            "with high confidence.",
            []))

    if excluded:
        reasons = sorted({d.excluded_reason for d in excluded})
        out.append(Suggestion(
            "data_quality", "info",
            f"{len(excluded)} session{'s' if len(excluded) != 1 else ''} left out of the analysis",
            "Too short or too unreliable to compare: " + "; ".join(reasons) + ". "
            "Ending test or aborted sessions without saving keeps the history clean.",
            [f"{len(excluded)} of {len(excluded) + len(usable)} sessions"],
            f"Sessions with under {MIN_WALKING_S:.0f} s walking, under {MIN_ACCEPTED_STEPS} steps, "
            f"or under {100 * MIN_ACCEPTANCE:.0f}% of steps measured are left out.",
            []))

    if pair and pair[2] != "same speed and offload":
        out.append(Suggestion(
            "conditions_differ", "info",
            "Sessions were at different settings",
            f"The comparison is between sessions at {pair[2]}. Step length and cadence change "
            "with belt speed and offload, so read the trend with that in mind.",
            [f"First: {pair[0].speed_kph} km/h, {_fmt_pct(pair[0].offload_pct)} offload",
             f"Latest: {pair[1].speed_kph} km/h, {_fmt_pct(pair[1].offload_pct)} offload"],
            "Compared sessions differ in belt speed or offload.",
            []))
    return out


# =============================================================================
# the report
# =============================================================================


def _date(iso: str) -> str:
    try:
        return datetime.fromisoformat(iso).astimezone().strftime("%-d %b %Y")
    except ValueError:
        return iso[:10]


def _headline(found: dict[str, Change], usable: list[SessionDigest]) -> str:
    if len(usable) < MIN_SESSIONS_FOR_PROGRESS:
        return "Not enough data yet"
    better = sum(1 for c in found.values() if c.verdict == "better")
    worse = sum(1 for c in found.values() if c.verdict == "worse")
    if better and not worse:
        return "Improving"
    if worse and not better:
        return "Declining"
    if better and worse:
        return "Mixed"
    return "Stable"


def _summary(name: str, usable: list[SessionDigest], excluded: list[SessionDigest],
             pair: tuple[SessionDigest, SessionDigest, str] | None,
             found: dict[str, Change]) -> str:
    total = len(usable) + len(excluded)
    if not usable:
        return (f"{name} has {total} saved session{'s' if total != 1 else ''}, none with enough "
                "walking to analyse. A session needs at least a minute of measured walking.")
    span = (f"between {_date(usable[0].started_at)} and {_date(usable[-1].started_at)}"
            if len(usable) > 1 else f"on {_date(usable[0].started_at)}")
    parts = [f"{name}: {len(usable)} usable session{'s' if len(usable) != 1 else ''} {span}"
             + (f" ({len(excluded)} short or unreliable left out)." if excluded else ".")]
    if pair is None:
        parts.append("One usable session is not enough to judge progress; this is a baseline.")
        d = usable[-1]
        parts.append(f"At {d.speed_kph} km/h and {_fmt_pct(d.offload_pct)} offload: "
                     f"{d.cadence_spm:.0f} steps/min, {d.step_length_m:.2f} m steps, "
                     f"{d.walking_s / 60:.1f} min walking.")
        return " ".join(parts)
    first, latest, how = pair
    parts.append(f"Comparing {_date(first.started_at)} with {_date(latest.started_at)} ({how}).")
    for key in ("step_length", "symmetry", "variability", "over_limit", "walking"):
        c = found.get(key)
        if not c or c.first is None or c.latest is None:
            continue
        fmt = {"m": "{:.2f} m", "ratio": "{:.2f}", "% CV": "{:.1f}%", "%": "{:.0f}%",
               "s": "{:.0f} s"}[c.unit]
        if (key == "variability" and c.verdict == "none"
                and max(c.first, c.latest) > RELIABLE_CV_PCT):
            parts.append(f"{c.label} is too irregular to judge "
                         f"({fmt.format(c.first)} → {fmt.format(c.latest)}).")
            continue
        word = {"better": "improved", "worse": "worsened", "none": "about the same",
                "neutral": "changed"}[c.verdict]
        parts.append(f"{c.label} {word}: {fmt.format(c.first)} → {fmt.format(c.latest)}.")
    off = found.get("offload")
    if off and off.verdict == "neutral":
        parts.append(f"Offload went from {off.first:.0f}% to {off.latest:.0f}%.")
    return " ".join(parts)


def analyse(patient: dict[str, Any], sessions: list[tuple[dict[str, Any], dict[str, Any] | None,
                                                          list[dict[str, Any]]]],
            now: datetime | None = None) -> dict[str, Any]:
    """The whole report for one patient, as JSON-ready data."""
    digests = sorted((digest(m, s, st) for m, s, st in sessions), key=lambda d: d.started_at)
    usable = [d for d in digests if d.usable]
    excluded = [d for d in digests if not d.usable]
    trusted = [d for d in usable if not d.suspect_reason]
    basis = trusted if len(trusted) >= MIN_SESSIONS_FOR_PROGRESS else usable
    pair = comparison_pair(basis)
    found = {c.key: c for c in changes(basis, pair[0], pair[1])} if pair else {}
    suggestions = suggest(basis, excluded, pair, found,
                          suspect=[d for d in usable if d.suspect_reason])
    # Most urgent first; within a level, in the order the rules ran.
    order = {"attention": 0, "consider": 1, "info": 2}
    suggestions.sort(key=lambda g: order[g.level])
    used = sorted({s for c in found.values() for s in c.sources}
                  | {s for g in suggestions for s in g.sources} | {"fda-cds"})
    name = str(patient.get("name") or patient.get("id") or "This patient")
    return {
        "engine": ENGINE_VERSION,
        "generated_at": (now or datetime.now().astimezone()).isoformat(timespec="seconds"),
        "patient": {k: patient.get(k) for k in ("id", "name", "age", "height_cm", "weight_kg",
                                                "diagnosis")},
        "headline": _headline(found, usable),
        "summary": _summary(name, usable, excluded, pair, found),
        "comparison": None if pair is None else {
            "first": pair[0].id, "latest": pair[1].id, "how": pair[2]},
        "changes": [c.as_dict() for c in found.values()],
        "suggestions": [s.as_dict() for s in suggestions],
        "sessions": [d.as_dict() for d in digests],
        "sources": [{"key": k} | SOURCES[k] for k in used],
        "disclaimer": ("Decision support for the treating therapist, calculated from this "
                       "machine's measurements. It does not diagnose and changes no settings; "
                       "every suggestion shows the numbers and rule behind it."),
    }
