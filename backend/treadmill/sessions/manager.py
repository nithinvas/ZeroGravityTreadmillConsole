"""Test sessions: the equivalent of the mobile app's Firmware Tester mode.

A session records everything needed to review it later:

    <data>/sessions/20260919-183015-3f2a9c1e/
        session.json      who, what, when, conditions, the calibration used, versions
        steps.csv         every detected step with its confidence and reasons
        trace.csv         the four cells and total load in kg, 10 times a second
        summary.json      per-condition medians and ranges
        raw/segment-*.tmraw   every USB transfer, untouched, for replay

Files are written as the session runs, so a crash leaves a recoverable session
marked "interrupted" rather than nothing.
"""

from __future__ import annotations

import csv
import datetime as dt
import json
import logging
import re
import sqlite3
import time
import uuid
from collections import deque
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, TextIO

from treadmill import __version__
from treadmill import db as db_module
from treadmill.calibration.profile import CalibrationProfile
from treadmill.cop.runner import load_parts
from treadmill.deck import DEFAULT_WIDTH_M
from treadmill.device.base import Transfer
from treadmill.gait.decompose import StreamingDecomposer
from treadmill.gait.engine import GaitEngine, Step
from treadmill.gait.pace import load as load_pace
from treadmill.gait.share import BalanceTracker
from treadmill.gait.speed import SpeedTimeline
from treadmill.gait.timing import GaitTiming
from treadmill.gait.weightbearing import WeightBearingTracker
from treadmill.games.balance import GAMES, LEVEL_BAND
from treadmill.games.balance import load as load_game
from treadmill.logs import get_logger, log_event
from treadmill.processor import Sample
from treadmill.protocol.constants import USB_PRODUCT_ID, USB_VENDOR_ID, Protocol
from treadmill.sessions.energy import EnergyMeter, pace_min_per_km
from treadmill.sessions.index import SessionIndex, index_row
from treadmill.sessions.summary import summarize
from treadmill.storage.raw_format import VERSION, RawHeader, RawWriter

log = get_logger("session")

US_PER_S = 1_000_000
TRACE_INTERVAL_US = 100_000  # 10 points per second in trace.csv
#: Per-foot curves are written 25 times a second. The decomposition itself runs
#: at the full sample rate -- it has to, the hand-over between feet lasts about a
#: tenth of a second -- but the curve only has to be drawn, and 25 Hz is already
#: smoother than any screen will show. Storing the result rather than the raw
#: cells keeps a session to a few hundred kB instead of several MB, and means the
#: report shows exactly what was computed live rather than a recomputation of it.
FEET_INTERVAL_US = 40_000
STEP_FIELDS = (
    "time_s",
    "side",
    "step_time_s",
    "step_length_m",
    "stride_time_s",
    "stride_length_m",
    "speed_kph",
    "confidence",
    "accepted",
    "transition",
    "running",
    "condition_id",
    "amplitude_kg",
    "reasons",
)
ACTIVITIES = ("walk", "jog", "run")
#: What a session is for. Therapy is walking as treatment; an assessment
#: measures how someone walks and treats nothing, so its record is listed, shown
#: and compared apart from the therapy sessions.
KINDS = ("therapy", "cop-test", "pace-test", "game")
#: Pain is the Numeric Pain Rating Scale, effort the Borg CR10; both 0-10.
RATING_KINDS = ("pain", "effort")
#: One lap of a standard running track, for the "laps" figure.
LAP_M = 400.0


@dataclass(frozen=True)
class SessionDetails:
    patient_name: str
    patient_id: str = ""
    issue: str = ""
    tester: str = ""
    speed_kph: float = 0.0
    activity: str = "walk"
    body_weight_kg: float | None = None
    bws_percent: float | None = None
    incline_percent: float | None = None
    #: The surgeon's weight-bearing limit for the operated leg, in kg. The
    #: prescription is written per leg, so this is compared against each leg's
    #: peak, never against the total.
    weight_bearing_limit_kg: float | None = None
    #: False when the offload above was set on the rig by hand because the
    #: machine has no pump to drive. Worth recording: a hand-set offload is an
    #: estimate, and someone reading the report a month later cannot tell
    #: otherwise. Every weight in the session is measured at the deck either way.
    bws_applied_by_machine: bool = False
    notes: str = ""
    #: The session plan from the wizard's Verify step. The countdown counts the
    #: belt's moving time against this; None means no countdown.
    planned_duration_s: float | None = None
    start_speed_kph: float | None = None
    start_incline_percent: float | None = None
    #: Pain before starting, 0-10 (Numeric Pain Rating Scale), if asked.
    baseline_pain: int | None = None
    #: One of KINDS: a therapy session, an assessment, or a game.
    kind: str = "therapy"
    #: For a game session: which game, the split it aims for (share of weight
    #: on the right foot), its level and how long it runs.
    game: str | None = None
    game_target_right: float = 0.5
    game_level: int = 1
    game_duration_s: float | None = None

    def __post_init__(self) -> None:
        if not self.patient_name.strip() and not self.patient_id.strip():
            raise ValueError("Enter the patient's name or ID.")
        if not 0 <= self.speed_kph <= 25:
            raise ValueError("Belt speed must be between 0 and 25 km/h.")
        if self.activity not in ACTIVITIES:
            raise ValueError(f"Activity must be one of {', '.join(ACTIVITIES)}.")
        if self.planned_duration_s is not None and not 0 < self.planned_duration_s <= 4 * 3600:
            raise ValueError("A planned session is between 1 second and 4 hours.")
        if self.baseline_pain is not None and not 0 <= self.baseline_pain <= 10:
            raise ValueError("Pain is scored 0 to 10.")
        if self.kind not in KINDS:
            raise ValueError(f"A session is one of {', '.join(KINDS)}.")
        if self.kind == "game":
            if self.game not in GAMES:
                raise ValueError(f"A game session plays one of {', '.join(GAMES)}.")
            if self.game_level not in LEVEL_BAND:
                raise ValueError("The game level is 1, 2 or 3.")
            if not 0.2 <= self.game_target_right <= 0.8:
                raise ValueError("The target split is between 20/80 and 80/20.")
            if self.game_duration_s is not None and not 30 <= self.game_duration_s <= 1800:
                raise ValueError("A game runs between 30 seconds and 30 minutes.")


class VitalsStats:
    """Running figures for the wrist band's readings over one session."""

    def __init__(self) -> None:
        self.hr: list[int] = []
        self.spo2: list[int] = []
        self.temp: list[float] = []
        #: The SpO2 measured at rest while the patient was set up: the band
        #: cannot measure it alongside heart rate, so the session has no other.
        self.resting_spo2: int | None = None

    def add(self, hr: int | None, spo2: int | None, temp: float | None) -> None:
        if hr is not None:
            self.hr.append(int(hr))
        if spo2 is not None:
            self.spo2.append(int(spo2))
        if temp is not None:
            self.temp.append(float(temp))

    def summary(self) -> dict[str, Any] | None:
        if not (self.hr or self.spo2 or self.temp or self.resting_spo2 is not None):
            return None
        def mean(xs: Sequence[float]) -> float | None:
            return round(sum(xs) / len(xs), 1) if xs else None
        return {
            "heart_rate_mean": mean(self.hr),
            "heart_rate_min": min(self.hr) if self.hr else None,
            "heart_rate_max": max(self.hr) if self.hr else None,
            "resting_spo2_percent": self.resting_spo2,
            "skin_temp_mean": mean(self.temp),
            "readings": max(len(self.hr), len(self.spo2), len(self.temp)),
        }


class ActiveSession:
    def __init__(
        self,
        directory: Path,
        details: SessionDetails,
        profile: CalibrationProfile,
        device: dict[str, Any],
        nominal_rate_hz: float,
        start_us: int,
        protocol: Protocol = Protocol.RAW,
    ) -> None:
        self.id = directory.name
        self.directory = directory
        self.details = details
        self.profile = profile
        self.device = dict(device)
        self.nominal_rate_hz = nominal_rate_hz
        self.protocol = Protocol(protocol)
        self.start_us = start_us
        self.started_at = dt.datetime.now(dt.UTC).isoformat(timespec="seconds")
        self.started_monotonic = time.monotonic()
        self.speed = SpeedTimeline()
        self.engine = GaitEngine(nominal_rate_hz, self.speed)
        self.conditions: list[dict[str, Any]] = []
        self.steps: list[dict[str, Any]] = []
        #: How the treadmill was reached, if at all, recorded with the session.
        self.treadmill: dict[str, Any] | None = None
        #: The deck height this session ran at, in mm, when it is known.
        self.height_mm: int | None = None
        self.last_us = start_us
        (directory / "raw").mkdir(parents=True)
        self._raw: RawWriter | None = None
        self._raw_segment: int | None = None
        self._raw_files: list[dict[str, Any]] = []
        self._steps_file: TextIO = open(directory / "steps.csv", "w", newline="", encoding="utf-8")  # noqa: SIM115
        self._steps_csv = csv.writer(self._steps_file)
        self._steps_csv.writerow(STEP_FIELDS)
        self._trace_file: TextIO = open(directory / "trace.csv", "w", newline="", encoding="utf-8")  # noqa: SIM115
        self._trace_csv = csv.writer(self._trace_file)
        self._trace_csv.writerow(("time_s", "tl_kg", "tr_kg", "br_kg", "bl_kg", "total_kg"))
        self.feet = StreamingDecomposer()
        # Stance, swing and support times, from the same per-foot split.
        self.timing = GaitTiming()
        #: Load-cell spacing this session was recorded with (Settings → COP).
        self.deck: dict[str, Any] | None = None
        # Body weight comes from the record, never from the deck: a patient on
        # the handrails puts part of their weight through their arms, and a
        # deck-derived body weight would make every percentage flatter
        # than the truth.
        self.weight_bearing = WeightBearingTracker(
            body_weight_kg=details.body_weight_kg,
            limit_kg=details.weight_bearing_limit_kg,
        )
        #: Left/right share of the weight; the deck's real width arrives in set_deck.
        self.balance = BalanceTracker(DEFAULT_WIDTH_M)
        self._feet_file: TextIO = open(directory / "feet.csv", "w", newline="", encoding="utf-8")  # noqa: SIM115
        self._feet_csv = csv.writer(self._feet_file)
        self._feet_csv.writerow(("time_s", "left_kg", "right_kg", "total_kg", "phase", "confidence"))
        self._feet_next = start_us
        #: The most recent per-foot samples, for the live screen to draw.
        self.recent_feet: deque[dict[str, Any]] = deque(maxlen=750)
        self._trace_block = [0.0] * 4
        self._trace_n = 0
        self._trace_next = start_us + TRACE_INTERVAL_US
        self._last_flush = time.monotonic()
        #: Energy and belt distance, added second by second by the console.
        self.energy = EnergyMeter()
        self.heart_rate_bpm: int | None = None
        #: The wrist band's latest readings (see `BandController.vitals`).
        self.vitals: dict[str, Any] = {}
        self.vitals_stats = VitalsStats()
        #: Whether anybody was on the deck at the last tick.
        self.on_deck = True
        #: When the deck last carried somebody (monotonic), for riding out a lifted foot.
        self.last_on_deck: float | None = None
        self._current_speed = 0.0
        #: Pain (NRS) and effort (Borg CR10) as the therapist taps them.
        self.ratings: list[dict[str, Any]] = []
        #: The countdown: a warning before the end, and the end itself.
        self.ending_soon = False
        self.time_up = False
        #: The planned time, which "+5 min" extends; the details keep the original.
        self.planned_s: float | None = details.planned_duration_s
        self.add_condition(
            details.speed_kph, details.activity, details.bws_percent, "start", details.incline_percent
        )
        if details.baseline_pain is not None:
            self.add_rating("pain", details.baseline_pain, None, details.bws_percent, note="before")

    # ---- conditions --------------------------------------------------------

    def add_condition(
        self,
        speed_kph: float | None,
        activity: str,
        bws_percent: float | None,
        note: str,
        incline_percent: float | None = None,
    ) -> dict[str, Any]:
        condition_id = len(self.conditions) + 1
        condition: dict[str, Any] = {
            "id": condition_id,
            "start_s": round((self.last_us - self.start_us) / US_PER_S, 3),
            "speed_kph": speed_kph,
            "activity": activity,
            "bws_percent": bws_percent,
            "incline_percent": incline_percent,
            "note": note,
        }
        self.conditions.append(condition)
        # None means the deck was not moving. Lengths are then reported as
        # unavailable for that stretch rather than computed from a stale speed.
        self.speed.set(self.last_us, speed_kph)
        self.engine.set_condition(condition_id)
        self.timing.restart()
        self._write_meta("recording")
        return condition

    # ---- the clock, energy and ratings ------------------------------------

    def tick(self, dt_s: float, speed_kph: float, incline_percent: float, mass_kg: float | None,
             offload_fraction: float, running: bool, heart_rate_bpm: int | None = None,
             on_deck: bool = True, vitals: dict[str, Any] | None = None) -> None:
        """One second of the session, as the console saw it."""
        self.on_deck = on_deck
        self.energy.add(dt_s, speed_kph, incline_percent, mass_kg, offload_fraction, running, on_deck)
        if vitals is not None:
            self.vitals = vitals
            heart_rate_bpm = vitals.get("heart_rate_bpm")
            self._record_vitals(vitals, dt_s)
        self.heart_rate_bpm = heart_rate_bpm
        self._current_speed = speed_kph

    def _record_vitals(self, vitals: dict[str, Any], dt_s: float) -> None:
        """Writes a row to vitals.csv for every second that brought a new reading."""
        def fresh(key: str, age_key: str) -> Any:
            age = vitals.get(age_key)
            return vitals.get(key) if age is not None and age <= dt_s + 0.5 else None

        hr = fresh("heart_rate_bpm", "heart_rate_age_s")
        spo2 = fresh("spo2_percent", "spo2_age_s")
        temp = fresh("skin_temp_c", "skin_temp_age_s")
        if hr is None and spo2 is None and temp is None:
            return
        self.vitals_stats.add(hr, spo2, temp)
        if spo2 is not None and self.vitals_stats.resting_spo2 is None:
            # The onboarding's reading, finishing just after Start.
            self.vitals_stats.resting_spo2 = int(spo2)
        t_s = round(time.monotonic() - self.started_monotonic, 1)
        with (self.directory / "vitals.csv").open("a", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            if f.tell() == 0:
                w.writerow(("t_s", "heart_rate_bpm", "spo2_percent", "skin_temp_c"))
            w.writerow((t_s, "" if hr is None else hr, "" if spo2 is None else spo2,
                        "" if temp is None else temp))

    def remaining_s(self) -> float | None:
        if self.planned_s is None:
            return None
        return max(0.0, self.planned_s - self.energy.moving_s)

    def extend(self, minutes: float) -> None:
        """More time: the countdown resumes, and an ending in progress is called off."""
        if minutes <= 0:
            raise ValueError("Add at least a minute.")
        base = max(self.planned_s or 0.0, self.energy.moving_s)
        self.planned_s = base + minutes * 60.0
        self.time_up = False
        self.ending_soon = False
        self._write_meta("recording")

    def add_rating(self, kind: str, value: int, speed_kph: float | None,
                   offload_percent: float | None, note: str = "") -> dict[str, Any]:
        if kind not in RATING_KINDS:
            raise ValueError(f"A rating is one of {', '.join(RATING_KINDS)}.")
        if not 0 <= int(value) <= 10:
            raise ValueError("Ratings are 0 to 10.")
        rating = {
            "t_s": round(time.monotonic() - self.started_monotonic, 1),
            "kind": kind,
            "value": int(value),
            "speed_kph": speed_kph,
            "offload_percent": None if offload_percent is None else round(offload_percent, 1),
            "note": note,
        }
        self.ratings.append(rating)
        with (self.directory / "ratings.csv").open("a", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            if f.tell() == 0:
                w.writerow(("t_s", "kind", "value", "speed_kph", "offload_percent", "note"))
            w.writerow([rating[k] for k in ("t_s", "kind", "value", "speed_kph",
                                            "offload_percent", "note")])
        return rating

    def _latest(self, kind: str) -> dict[str, Any] | None:
        return next((r for r in reversed(self.ratings) if r["kind"] == kind), None)

    def _operation(self) -> dict[str, Any]:
        speed = self._current_speed
        pace = pace_min_per_km(speed)
        pains = [r for r in self.ratings if r["kind"] == "pain"]
        baseline = pains[0]["value"] if pains else None
        return {
            "planned_s": self.planned_s,
            "active_s": round(self.energy.moving_s, 1),
            "walking_s": round(self.energy.walking_s, 1),
            "on_deck": self.on_deck,
            "remaining_s": None if self.remaining_s() is None else round(self.remaining_s() or 0.0, 1),
            "ending_soon": self.ending_soon,
            "time_up": self.time_up,
            "kcal": round(self.energy.kcal, 1),
            "belt_distance_m": round(self.energy.distance_m, 1),
            "laps": round(self.energy.distance_m / LAP_M, 2),
            "pace_min_per_km": None if pace is None else round(pace, 2),
            "average_mets": None if self.energy.average_mets is None else round(self.energy.average_mets, 2),
            "heart_rate_bpm": self.heart_rate_bpm,
            "vitals": self.vitals or None,
            "pain": self._latest("pain"),
            "pain_baseline": baseline,
            "effort": self._latest("effort"),
            "ratings": self.ratings[-40:],
        }

    def _operation_summary(self) -> dict[str, Any]:
        pains = [r["value"] for r in self.ratings if r["kind"] == "pain"]
        efforts = [r["value"] for r in self.ratings if r["kind"] == "effort"]
        return {
            "kcal": round(self.energy.kcal, 1),
            "belt_distance_m": round(self.energy.distance_m, 1),
            "moving_s": round(self.energy.moving_s, 1),
            "average_speed_kph": (round(self.energy.distance_m / self.energy.moving_s * 3.6, 2)
                                  if self.energy.moving_s > 0 else None),
            "average_mets": None if self.energy.average_mets is None else round(self.energy.average_mets, 2),
            "planned_s": self.planned_s,
            "pain_start": pains[0] if pains else None,
            "pain_peak": max(pains) if pains else None,
            "pain_end": pains[-1] if pains else None,
            "effort_peak": max(efforts) if efforts else None,
            "ratings": self.ratings,
            "vitals": self.vitals_stats.summary(),
        }

    # ---- data --------------------------------------------------------------

    def on_transfer(self, transfer: Transfer) -> None:
        if self._raw_segment != transfer.segment or self._raw is None:
            self._close_raw()
            path = self.directory / "raw" / f"segment-{len(self._raw_files) + 1:04d}.tmraw"
            self._raw = RawWriter(
                path,
                RawHeader(
                    VERSION,
                    _hex(self.device.get("vid"), USB_VENDOR_ID),
                    _hex(self.device.get("pid"), USB_PRODUCT_ID),
                    _hex(self.device.get("bcd_device"), 0),
                    self.nominal_rate_hz,
                    time.time_ns(),
                    self.protocol,
                ),
            )
            self._raw_segment = transfer.segment
            self._raw_files.append({"file": f"raw/{path.name}", "source_segment": transfer.segment})
        self._raw.write(transfer.arrival_ns, transfer.data)

    def on_samples(self, samples: list[Sample]) -> list[Step]:
        new_steps: list[Step] = []
        for sample in samples:
            if sample.t_us < self.start_us:
                continue
            self.last_us = sample.t_us
            cells = self.profile.cell_kg(sample.values)
            fresh = self.engine.feed(sample.t_us, cells[0], cells[1])
            new_steps += fresh
            secs = (sample.t_us - self.start_us) / US_PER_S
            self.weight_bearing.on_sample(secs, sum(cells))
            self.balance.add(sample.t_us, cells)
            for st in fresh:
                self.weight_bearing.on_step((st.t_us - self.start_us) / US_PER_S, st.side)
            self._decompose(sample.t_us, cells)
            for i in range(4):
                self._trace_block[i] += cells[i]
            self._trace_n += 1
            if sample.t_us >= self._trace_next:
                avg = [v / self._trace_n for v in self._trace_block]
                self._trace_csv.writerow(
                    [round((sample.t_us - self.start_us) / US_PER_S, 2)]
                    + [round(v, 2) for v in avg]
                    + [round(sum(avg), 2)]
                )
                self._trace_block = [0.0] * 4
                self._trace_n = 0
                self._trace_next = sample.t_us + TRACE_INTERVAL_US
        for step in new_steps:
            row = step.as_dict()
            row["time_s"] = round((step.t_us - self.start_us) / US_PER_S, 3)
            self.steps.append(row)
            self._steps_csv.writerow([";".join(row[f]) if f == "reasons" else row[f] for f in STEP_FIELDS])
        if time.monotonic() - self._last_flush >= 1.0:
            self._steps_file.flush()
            self._trace_file.flush()
            self._feet_file.flush()
            self._last_flush = time.monotonic()
        return new_steps

    def _decompose(self, t_us: int, cells: list[float]) -> None:
        """Split this sample between the two feet, once it is far enough back.

        The decomposer holds samples until the next foot has landed, because a
        hand-over cannot be resolved before then. What comes out is already
        settled, so it is written once and never revised.
        """
        for foot in self.feet.push((t_us - self.start_us) / US_PER_S, cells):
            self.timing.on_sample(foot.t, foot.phase.value)     # every settled sample, full rate
            if t_us < self._feet_next:
                continue
            self._feet_next = t_us + FEET_INTERVAL_US
            row = foot.as_dict()
            self.recent_feet.append(row)
            self._feet_csv.writerow([
                row["t"], row["left"], row["right"], row["total"],
                row["phase"], row["confidence"],
            ])

    # ---- live and finish ---------------------------------------------------

    def live(self) -> dict[str, Any]:
        accepted = [s for s in self.steps if s["accepted"]]
        return {
            "id": self.id,
            "details": asdict(self.details),
            "elapsed_s": round(time.monotonic() - self.started_monotonic, 1),
            "condition": self.conditions[-1],
            "conditions": len(self.conditions),
            "gait": self.engine.live(),
            "walking_s": round(sum(s["step_time_s"] for s in accepted), 1),
            "distance_m": round(sum(s["step_length_m"] for s in self.steps if s["step_length_m"]), 1),
            "recent_steps": self.steps[-12:],
            # Whether the console was driving the belt when the session began. A
            # session started without it says so calmly; one that loses it mid-run
            # must say so loudly, and this is how the screen tells them apart.
            "belt_controlled": bool(self.treadmill and self.treadmill.get("has_control")),
            # The Operation page: countdown, energy, belt distance, ratings.
            "operation": self._operation(),
            # The last ~30 s of per-foot curve, already settled. The live chart
            # draws these; the report reads the same rows back from feet.csv, so
            # the two cannot disagree.
            "weight_bearing": self.weight_bearing.state().as_dict(),
            "balance": self.balance.live(),
            "timing": self.timing.live(
                self.feet.reason if self.feet.quality.value == "unusable" else None),
            "feet": {
                "quality": self.feet.quality.value,
                "reason": self.feet.reason,
                "body_weight_kg": round(self.feet.body_weight_kg, 1),
                "samples": list(self.recent_feet),
            },
        }

    def finish(self, status: str, closing_notes: str = "") -> dict[str, Any]:
        self._close_raw()
        self._steps_file.close()
        self._trace_file.close()
        # Whatever the decomposer was still holding back is resolvable now that
        # the walk has stopped, so the record keeps the last stride too.
        for foot in self.feet.flush():
            self.timing.on_sample(foot.t, foot.phase.value)
            row = foot.as_dict()
            self._feet_csv.writerow([
                row["t"], row["left"], row["right"], row["total"],
                row["phase"], row["confidence"],
            ])
        self._feet_file.close()
        self.weight_bearing.finish((self.last_us - self.start_us) / US_PER_S)
        summary = summarize(self.steps, self.conditions)
        summary["weight_bearing"] = self.weight_bearing.summary()
        summary["balance"] = self.balance.summary()
        summary["timing"] = self.timing.summary()
        self._write_strides()
        summary["operation"] = self._operation_summary()
        (self.directory / "summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
        return self._write_meta(status, closing_notes)

    def _write_strides(self) -> None:
        """Every stride the timing kept, for the record and any later analysis."""
        rows = self.timing.rows()
        with open(self.directory / "strides.csv", "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(["side", "contact_t", "stance_s", "swing_s", "stride_s",
                        "single_support_s", "double_support_s", "running"])
            for r in rows:
                w.writerow([r["side"], r["contact_t"], round(r["stance_s"], 4), round(r["swing_s"], 4),
                            round(r["stride_s"], 4), round(r["single_support_s"], 4),
                            round(r["double_support_s"], 4), int(r["running"])])

    def _close_raw(self) -> None:
        if self._raw is not None:
            digest = self._raw.close()
            self._raw_files[-1].update(records=self._raw.records, sha256=digest)
            self._raw = None

    def set_deck(self, length_m: float, width_m: float) -> None:
        """Use the machine's load-cell spacing. Called before any sample arrives."""
        self.deck = {"length_m": length_m, "width_m": width_m}
        self.feet = StreamingDecomposer(deck_length_m=length_m, deck_width_m=width_m)
        self.balance = BalanceTracker(width_m)
        self._write_meta("recording")

    def _write_meta(self, status: str, closing_notes: str = "") -> dict[str, Any]:
        meta = {
            "id": self.id,
            "status": status,
            "details": asdict(self.details),
            "started_at": self.started_at,
            "finished_at": dt.datetime.now(dt.UTC).isoformat(timespec="seconds")
            if status != "recording"
            else None,
            "duration_s": round(time.monotonic() - self.started_monotonic, 1),
            "closing_notes": closing_notes,
            "conditions": self.conditions,
            "calibration": self.profile.to_dict(),
            "device": self.device,
            "treadmill": self.treadmill,
            "height_mm": self.height_mm,
            "deck": self.deck,
            "nominal_rate_hz": self.nominal_rate_hz,
            "protocol": str(self.protocol),
            "gait_engine": asdict(self.engine.config),
            "app_version": __version__,
            "raw_files": self._raw_files,
        }
        (self.directory / "session.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
        return meta


class SessionManager:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.root.mkdir(parents=True, exist_ok=True)
        self.index = SessionIndex(root / "index.sqlite")
        self.active: ActiveSession | None = None
        self._recover_interrupted()
        if self.index.count() == 0:
            self.index.rebuild(root)

    def start(
        self,
        details: SessionDetails,
        profile: CalibrationProfile | None,
        device: dict[str, Any],
        nominal_rate_hz: float,
        now_us: int,
        protocol: Protocol = Protocol.RAW,
    ) -> ActiveSession:
        if self.active is not None:
            raise RuntimeError("A session is already running.")
        if profile is None:
            raise LookupError(
                "Select coefficients on the Calibration tab first: every load and "
                "gait value is computed from them."
            )
        name = dt.datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:8]
        self.active = ActiveSession(self.root / name, details, profile, device, nominal_rate_hz,
                                    now_us, protocol)
        log_event(
            log,
            logging.INFO,
            "session.started",
            f"Session started: {name}",
            session=name,
            speed_kph=details.speed_kph,
            activity=details.activity,
        )
        return self.active

    def new_condition(
        self,
        speed_kph: float | None,
        activity: str,
        bws_percent: float | None,
        note: str,
        incline_percent: float | None = None,
    ) -> dict[str, Any]:
        if self.active is None:
            raise RuntimeError("No session is running.")
        if activity not in ACTIVITIES:
            raise ValueError(f"Activity must be one of {', '.join(ACTIVITIES)}.")
        condition = self.active.add_condition(speed_kph, activity, bws_percent, note, incline_percent)
        log_event(
            log,
            logging.INFO,
            "session.condition",
            f"Condition {condition['id']}: {speed_kph} km/h, {activity}",
            session=self.active.id,
            **{k: v for k, v in condition.items() if k != "id"},
        )
        return condition

    def stop(self, closing_notes: str = "") -> dict[str, Any]:
        session = self.active
        if session is None:
            raise RuntimeError("No session is running.")
        self.active = None
        meta = session.finish("completed", closing_notes)
        summary = json.loads((session.directory / "summary.json").read_text(encoding="utf-8"))
        self.index.upsert(index_row(meta, summary, session.directory.name))
        # A session is the only moment the patient records can have changed, and
        # the only moment somebody is standing at the machine to notice if the
        # disk is full. Backing up here rather than on a timer means the copy is
        # always of a state somebody cared about, and never mid-write.
        try:
            db_module.backup_all(self.root.parent)
        except (OSError, sqlite3.Error) as error:   # never lose a session over a backup
            log_event(log, logging.WARNING, "db.backup_failed",
                      f"Could not back up the databases: {error}")
        log_event(
            log,
            logging.INFO,
            "session.finished",
            f"Session finished: {session.id}",
            session=session.id,
            steps_accepted=summary["steps_accepted"],
        )
        return {"meta": meta, "summary": summary}

    def cancel(self) -> dict[str, Any]:
        """Closes the running session as cancelled: kept on disk, out of the record.

        The folder stays, marked "cancelled", so a walk that went wrong still
        leaves a trace for a technician. The index keeps it too, but every list
        and comparison leaves cancelled sessions out.
        """
        session = self.active
        if session is None:
            raise RuntimeError("No session is running.")
        self.active = None
        meta = session.finish("cancelled", "Cancelled before the end; not part of the record.")
        summary = json.loads((session.directory / "summary.json").read_text(encoding="utf-8"))
        self.index.upsert(index_row(meta, summary, session.directory.name))
        log_event(log, logging.INFO, "session.cancelled", f"Session cancelled: {session.id}",
                  session=session.id)
        return {"meta": meta}

    def shutdown(self) -> None:
        """The server is stopping mid-session: save what there is, clearly marked."""
        if self.active is not None:
            session, self.active = self.active, None
            meta = session.finish("interrupted", "The server stopped during the session.")
            summary = json.loads((session.directory / "summary.json").read_text(encoding="utf-8"))
            self.index.upsert(index_row(meta, summary, session.directory.name))

    def report(self, session_id: str, max_trace_points: int = 3000) -> dict[str, Any] | None:
        directory = self._folder(session_id)
        if directory is None:
            return None
        meta = json.loads((directory / "session.json").read_text(encoding="utf-8"))
        summary_path = directory / "summary.json"
        summary = json.loads(summary_path.read_text(encoding="utf-8")) if summary_path.exists() else None
        steps = _read_steps(directory / "steps.csv")
        trace = _read_trace(directory / "trace.csv", max_trace_points)
        feet = _read_feet(directory / "feet.csv")
        cop_tests = load_parts(directory)
        return {"meta": meta, "summary": summary, "steps": steps, "trace": trace, "feet": feet,
                "cop_tests": cop_tests, "pace_test": load_pace(directory),
                "game": load_game(directory)}

    def cop_history(self, patient_id: str, exclude: str | None = None, limit: int = 100
                    ) -> list[dict[str, Any]]:
        """Every saved COP test part of one patient, oldest first, for comparing like with like."""
        if not patient_id:
            return []
        parts: list[dict[str, Any]] = []
        for row in self.index.search(patient_id, None, None, limit, 0):
            sid = str(row.get("id", ""))
            directory = self._folder(sid)
            if directory is None or sid == exclude:
                continue
            try:
                meta = json.loads((directory / "session.json").read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if (meta.get("details") or {}).get("patient_id") != patient_id:
                continue
            for p in load_parts(directory):
                if p.get("status") == "complete":
                    parts.append(p | {"session_id": sid})
        parts.sort(key=lambda p: p.get("started_at") or "")
        return parts

    def pace_history(self, patient_id: str, exclude: str | None = None, limit: int = 100
                     ) -> list[dict[str, Any]]:
        """Every finished comfortable speed test of one patient, oldest first."""
        if not patient_id:
            return []
        out: list[dict[str, Any]] = []
        for row in self.index.search(patient_id, None, None, limit, 0, kind="pace-test"):
            sid = str(row.get("id", ""))
            directory = self._folder(sid)
            if directory is None or sid == exclude or row.get("patient_id") != patient_id:
                continue
            saved = load_pace(directory)
            if saved and saved.get("status") == "complete":
                out.append({"session_id": sid, "started_at": saved.get("started_at"),
                            "kph": (saved.get("result") or {}).get("kph"),
                            "offload_percent": (saved.get("result") or {}).get("offload_percent")})
        out.sort(key=lambda p: p.get("started_at") or "")
        return out

    def game_history(self, patient_id: str, exclude: str | None = None, limit: int = 100
                     ) -> list[dict[str, Any]]:
        """Every saved game of one patient, oldest first."""
        if not patient_id:
            return []
        out: list[dict[str, Any]] = []
        for row in self.index.search(patient_id, None, None, limit, 0, kind="game"):
            sid = str(row.get("id", ""))
            directory = self._folder(sid)
            if directory is None or sid == exclude or row.get("patient_id") != patient_id:
                continue
            saved = load_game(directory)
            if saved:
                out.append({"session_id": sid} | {k: saved.get(k) for k in (
                    "game", "started_at", "level", "target_right", "coins", "rocks",
                    "time_in_band_percent", "mean_share_right", "played_s", "status", "detail")})
        out.sort(key=lambda g: g.get("started_at") or "")
        return out

    def records_for_patient(self, patient_id: str, limit: int = 200
                            ) -> list[tuple[dict[str, Any], dict[str, Any] | None, list[dict[str, Any]]]]:
        """Every saved session of one patient: metadata, summary and steps.

        For the advisor. Leaves out the trace and the foot curves, which it does
        not use and which are most of a session's size.
        """
        out = []
        for row in self.index.search(patient_id, None, None, limit, 0):
            directory = self._folder(str(row.get("id", "")))
            if directory is None:
                continue
            try:
                meta = json.loads((directory / "session.json").read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if (meta.get("details") or {}).get("patient_id") != patient_id:
                continue                      # the index search matches substrings
            if meta.get("status") == "recording":
                continue
            summary_path = directory / "summary.json"
            try:
                summary = (json.loads(summary_path.read_text(encoding="utf-8"))
                           if summary_path.exists() else None)
            except (OSError, ValueError):
                summary = None
            out.append((meta, summary, _read_steps(directory / "steps.csv")))
        return out

    def file_path(self, session_id: str, name: str) -> Path | None:
        directory = self._folder(session_id)
        allowed = name in ("steps.csv", "trace.csv", "session.json", "summary.json",
                           "vitals.csv") or bool(
            COP_FILE.fullmatch(name))
        if directory is None or not allowed:
            return None
        path = directory / name
        return path if path.exists() else None

    def _folder(self, session_id: str) -> Path | None:
        # Only a plain folder name inside the sessions root: never a path from the request.
        if not session_id or "/" in session_id or "\\" in session_id or session_id.startswith("."):
            return None
        directory = self.root / session_id
        return directory if (directory / "session.json").exists() else None

    def _recover_interrupted(self) -> None:
        """A session left "recording" by a crash or power cut is summarised from its files."""
        for meta_path in self.root.glob("*/session.json"):
            try:
                meta = json.loads(meta_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if meta.get("status") != "recording":
                continue
            steps = _read_steps(meta_path.parent / "steps.csv")
            summary = summarize(steps, meta.get("conditions", []))
            (meta_path.parent / "summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
            meta["status"] = "interrupted"
            meta["closing_notes"] = "Recovered after the server stopped unexpectedly."
            meta_path.write_text(json.dumps(meta, indent=2), encoding="utf-8")
            self.index.upsert(index_row(meta, summary, meta_path.parent.name))
            log_event(
                log,
                logging.WARNING,
                "session.recovered",
                f"Recovered interrupted session {meta.get('id')}",
                session=meta.get("id"),
            )


#: A saved COP test part: its 100 Hz forces or its result.
COP_FILE = re.compile(r"cop-test-\d{2,3}\.(csv|json)")


def _read_steps(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    out = []
    with open(path, newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            try:
                out.append(
                    {
                        "time_s": float(row["time_s"]),
                        "side": row["side"],
                        "step_time_s": float(row["step_time_s"]),
                        "step_length_m": _float(row["step_length_m"]),
                        "stride_time_s": _float(row["stride_time_s"]),
                        "stride_length_m": _float(row["stride_length_m"]),
                        "speed_kph": _float(row["speed_kph"]),
                        "confidence": row["confidence"],
                        "accepted": row["accepted"] == "True",
                        "transition": row["transition"] == "True",
                        "running": row["running"] == "True",
                        "condition_id": int(row["condition_id"]),
                        "amplitude_kg": _float(row["amplitude_kg"]),
                        "reasons": [r for r in row["reasons"].split(";") if r],
                    }
                )
            except (KeyError, ValueError):
                continue  # a half-written final line after a power cut
    return out


def _read_trace(path: Path, max_points: int) -> dict[str, list[float]]:
    columns: dict[str, list[float]] = {
        "time_s": [],
        "tl_kg": [],
        "tr_kg": [],
        "br_kg": [],
        "bl_kg": [],
        "total_kg": [],
    }
    if not path.exists():
        return columns
    with open(path, newline="", encoding="utf-8") as f:
        rows = [r for r in csv.DictReader(f) if len(r) == 6 and all(r.values())]
    step = max(1, len(rows) // max_points)
    for row in rows[::step]:
        for key in columns:
            columns[key].append(float(row[key]))
    return columns


def _float(value: str) -> float | None:
    return float(value) if value not in ("", "None") else None


def _hex(value: Any, default: int) -> int:
    try:
        return int(str(value), 16)
    except (TypeError, ValueError):
        return default


def _read_feet(path: Path) -> dict[str, Any]:
    """The per-foot curves, exactly as they were computed during the session."""
    if not path.exists():
        return {"t": [], "left": [], "right": [], "total": [], "phase": []}
    t, left, right, total, phase = [], [], [], [], []
    with open(path, newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            try:
                t.append(float(row["time_s"]))
                # Blank means the hand-over could not be resolved there. It stays
                # None so the chart breaks the line rather than drawing through.
                left.append(_float(row["left_kg"]))
                right.append(_float(row["right_kg"]))
                total.append(float(row["total_kg"]))
                phase.append(row["phase"])
            except (KeyError, TypeError, ValueError):
                continue
    return {"t": t, "left": left, "right": right, "total": total, "phase": phase}
