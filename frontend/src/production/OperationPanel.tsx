import { useState } from "react";
import { fmtNum } from "../format";
import type { OperationLive, Rating, SessionLive, Snapshot } from "../types";
import { vitalView } from "./band";
import { RatingButtons } from "./SessionPlan";

/**
 * The session's Operation page: the treadmill-style view.
 *
 * Speed presets down the left, offload presets down the right, a big countdown
 * in the middle, the running totals beside it, and pain and effort one tap
 * away. Everything that is estimated says so ("≈"); everything else is
 * measured -- at the belt, the deck or the chamber.
 */

const SPEED_LADDER = [4.0, 3.0, 2.5, 2.0, 1.5, 1.0, 0.5];
const OFFLOAD_LADDER = [60, 50, 40, 30, 20, 0];
/** How often to prompt for pain and effort. */
const ASK_EVERY_S = 300;

export function mmss(seconds: number | null | undefined): string {
  if (seconds === null || seconds === undefined || !Number.isFinite(seconds)) return "—";
  const s = Math.max(0, Math.round(seconds));
  return `${String(Math.floor(s / 60)).padStart(2, "0")}:${String(s % 60).padStart(2, "0")}`;
}

/** Amber advice from pain and effort. Never acted on automatically. */
export function ratingAdvice(op: OperationLive): string | null {
  const pain = op.pain?.value;
  if (pain !== undefined && pain !== null) {
    if (op.pain_baseline !== null && pain - op.pain_baseline >= 2) {
      return `Pain up ${pain - op.pain_baseline} points since the start — consider slowing down or more offload.`;
    }
    if (pain >= 7) return "Pain is 7 or more — consider slowing down, more offload, or stopping.";
  }
  if ((op.effort?.value ?? 0) >= 7) return "Effort is very hard — consider a rest.";
  return null;
}

export function OperationPanel({ snapshot, session, send }: {
  snapshot: Snapshot;
  session: SessionLive;
  send: (path: string, body?: object) => Promise<unknown>;
}) {
  const op = session.operation;
  const t = snapshot.treadmill;
  const b = snapshot.bws;
  const g = session.gait;
  const [busy, setBusy] = useState(false);
  if (!op) return null;

  const run = async (path: string, body?: object) => {
    setBusy(true);
    try { await send(path, body); } finally { setBusy(false); }
  };

  // ---- speed -----------------------------------------------------------
  const lim = t.limits;
  const speed = t.target_speed_kph ?? t.reported_speed_kph ?? null;
  const ladder = SPEED_LADDER.filter((v) => !lim || (v >= lim.min_speed_kph - 1e-9 && v <= lim.max_speed_kph + 1e-9));
  const canSpeed = t.can_change_speed;

  // ---- offload ---------------------------------------------------------
  const pump = !!b?.available;
  const maxOff = pump && b.mapping && b.mapping.quality.ok ? b.mapping.max_offload_percent : null;
  const heldOff = pump && b.state === "holding" ? b.target_offload : null;
  const offloadNow = heldOff ?? session.condition.bws_percent ?? 0;
  const setOffload = async (pct: number) => {
    if (pump) {
      if (pct === 0) await run("/api/bws/vent");
      else await run("/api/bws/offload", { percent: pct });
    }
    // The session records the change, so the report knows which stretch ran at what.
    if (session.condition.speed_kph !== null) {
      await run("/api/sessions/current/condition", {
        speed_kph: session.condition.speed_kph, activity: session.condition.activity,
        bws_percent: pct, note: `Offload ${pct}%`,
      });
    }
  };
  const offloadUsable = (pct: number) =>
    pct === 0 || !pump || (maxOff !== null && pct <= Math.floor(maxOff));

  // ---- the clock ---------------------------------------------------------
  const planned = op.planned_s;
  const remaining = op.remaining_s;
  const frac = planned && remaining !== null ? Math.max(0, Math.min(1, remaining / planned)) : null;
  const lastMinute = remaining !== null && remaining <= 60;

  // ---- ratings -----------------------------------------------------------
  const rate = (kind: Rating["kind"], value: number) => run("/api/sessions/current/rating", { kind, value });
  const lastAsked = Math.max(op.pain?.t_s ?? 0, op.effort?.t_s ?? 0);
  const askNow = session.elapsed_s - lastAsked >= ASK_EVERY_S;
  const advice = ratingAdvice(op);
  const painDelta = op.pain && op.pain_baseline !== null && op.pain.note !== "before"
    ? op.pain.value - op.pain_baseline : null;

  return (
    <div className="op">
      {/* ---- speed presets ---- */}
      <div className="op-ladder" role="group" aria-label="Speed presets">
        {ladder.map((v) => (
          <button key={v} className={`op-step${speed !== null && Math.abs(speed - v) < 0.05 ? " on" : ""}`}
                  disabled={!canSpeed || busy} onClick={() => void run("/api/treadmill/speed", { kph: v })}>
            {fmtNum(v, 1)}
          </button>
        ))}
        <span className="op-unit">km/h</span>
      </div>

      {/* ---- running totals ---- */}
      <div className="op-stats">
        <Stat label="Calories" value={`≈ ${fmtNum(op.kcal, 0)}`} unit="kcal" hint="Estimate, corrected for offload" />
        <Stat label={op.on_deck === false && t.running ? "Distance · paused, no one on the belt" : "Distance"}
              value={op.belt_distance_m >= 1000 ? fmtNum(op.belt_distance_m / 1000, 2) : fmtNum(op.belt_distance_m, 0)}
              unit={op.belt_distance_m >= 1000 ? "km" : "m"}
              hint="Counted only while somebody is on the deck" />
        <Stat label="Pace" value={op.pace_min_per_km === null ? "—" : mmss(op.pace_min_per_km * 60)} unit="min/km" />
        {/* From the wrist band. The treadmill's own heart-rate field is not used. */}
        <div className="op-vitals">
          <VitalStat label="Heart rate" view={vitalView(op.vitals ?? snapshot.band, "heart_rate")} />
          <VitalStat label="SpO₂" view={vitalView(op.vitals ?? snapshot.band, "spo2")} />
          <VitalStat label="Skin temp" view={vitalView(op.vitals ?? snapshot.band, "skin_temp")}
                     hint="Measured on the wrist: usually 2–4 °C below core body temperature" />
        </div>
        <Stat label="Steps" value={String(g.steps_accepted)} unit={g.cadence_spm ? `${fmtNum(g.cadence_spm, 0)} /min` : "steps"} />
        <Stat label="Step length" value={fmtNum(g.step_length_m, 2)} unit="m" />
      </div>

      {/* ---- the clock ---- */}
      <div className="op-centre">
        <div className={`op-ring${lastMinute ? " warn" : ""}${op.time_up ? " done" : ""}`}
             style={{ ["--frac" as string]: frac === null ? 1 : frac }}>
          <div className="op-ring-in">
            <div className="op-ring-l">{planned ? (op.time_up ? "Time reached" : "Count down") : "Elapsed"}</div>
            <div className="op-ring-v" role="timer">{planned ? mmss(remaining) : mmss(op.active_s || session.elapsed_s)}</div>
            {planned && <div className="op-ring-u">of {mmss(planned)} planned</div>}
          </div>
        </div>
        <div className="op-laps">
          <span className="op-ring-l">Total laps</span>
          <span className="op-laps-v">{fmtNum(op.laps, 1)}</span>
          <span className="muted" style={{ fontSize: 11 }}>400 m track</span>
        </div>
        {(op.ending_soon || op.time_up) && (
          <div className="op-end" role="alert">
            {op.time_up
              ? (t.running ? "Time reached — slowing the belt down." : "Time reached — the belt has stopped.")
              : `Slowing down in ${Math.ceil(remaining ?? 0)} s.`}
            <button className="prod-btn" disabled={busy}
                    onClick={() => void run("/api/sessions/current/extend", { minutes: 5 })}>+5 min</button>
          </div>
        )}
      </div>

      {/* ---- incline, pain, effort ---- */}
      <div className="op-right">
        <div className="op-row">
          <span className="op-ring-l">Incline</span>
          <span className="prod-stepper">
            <button aria-label="Less incline" disabled={!t.has_control || busy}
                    onClick={() => void run("/api/treadmill/incline", { steps: -1 })}>−</button>
            <span className="val">{t.target_incline_percent === null ? "—" : `${fmtNum(t.target_incline_percent, 0)}%`}</span>
            <button aria-label="More incline" disabled={!t.has_control || busy}
                    onClick={() => void run("/api/treadmill/incline", { steps: 1 })}>+</button>
          </span>
        </div>
        <div className="op-rating">
          <div className="op-row">
            <span className="op-ring-l">Pain <span className="muted">0 none · 10 worst</span></span>
            <strong className="mono">
              {op.pain ? op.pain.value : "—"}
              {painDelta !== null && painDelta !== 0 && (
                <span style={{ color: painDelta > 0 ? "var(--warn)" : "var(--ok, #3ecf8e)", marginLeft: 6 }}>
                  {painDelta > 0 ? `↑${painDelta}` : `↓${-painDelta}`}
                </span>
              )}
            </strong>
          </div>
          <RatingButtons label="Pain" value={op.pain?.value ?? null} disabled={busy}
                         onPick={(v) => void rate("pain", v)} />
        </div>
        <div className="op-rating">
          <div className="op-row">
            <span className="op-ring-l">Effort <span className="muted">0 nothing · 5 hard · 10 max</span></span>
            <strong className="mono">{op.effort ? op.effort.value : "—"}</strong>
          </div>
          <RatingButtons label="Effort" value={op.effort?.value ?? null} disabled={busy}
                         onPick={(v) => void rate("effort", v)} />
        </div>
        {askNow && <div className="op-ask">Time to ask: pain and effort</div>}
      </div>

      {/* ---- offload presets ---- */}
      <div className="op-ladder" role="group" aria-label="Offload presets">
        {OFFLOAD_LADDER.map((v) => (
          <button key={v} className={`op-step${Math.round(offloadNow) === v ? " on" : ""}`}
                  disabled={busy || !offloadUsable(v)}
                  title={offloadUsable(v) ? undefined : "Above what this patient was calibrated to"}
                  onClick={() => void setOffload(v)}>
            {v}
          </button>
        ))}
        <span className="op-unit">{pump ? "offload %" : "offload % (by hand)"}</span>
        {pump && maxOff === null && <span className="muted" style={{ fontSize: 11 }}>Calibrate in setup</span>}
      </div>

      {/* ---- the bar ---- */}
      <div className="op-bar">
        <div className="op-bar-g">
          <span className="op-ring-l">Speed</span>
          <span className="prod-stepper">
            <button aria-label="Slower" disabled={!canSpeed || busy}
                    onClick={() => void run("/api/treadmill/speed", { steps: -1 })}>‹</button>
            <span className="val">{speed === null ? "—" : fmtNum(speed, 1)}</span>
            <button aria-label="Faster" disabled={!canSpeed || busy}
                    onClick={() => void run("/api/treadmill/speed", { steps: 1 })}>›</button>
          </span>
        </div>
        {t.connected && (
          t.running ? (
            <button className="prod-btn" disabled={!t.can_stop || busy}
                    onClick={() => void run("/api/treadmill/stop")}>Pause belt</button>
          ) : (
            <button className="prod-btn primary" disabled={!t.can_start || busy}
                    onClick={() => void run("/api/treadmill/start")}>Start belt</button>
          )
        )}
        <div className="op-bar-g">
          <span className="op-ring-l">Elapsed</span>
          <span className="mono" style={{ fontSize: 26, fontWeight: 800 }}>{mmss(session.elapsed_s)}</span>
        </div>
        <div className="op-bar-g">
          <span className="op-ring-l">Offload</span>
          <span className="mono" style={{ fontSize: 26, fontWeight: 800 }}>
            {fmtNum(offloadNow, 0)}%
            {pump && b.state === "holding" && b.measured_offload !== null && (
              <span className="muted" style={{ fontSize: 13, fontWeight: 500 }}> · {fmtNum(b.measured_offload, 0)}% measured</span>
            )}
          </span>
        </div>
      </div>

      {advice && <div className="op-advice" role="status">{advice}</div>}
    </div>
  );
}

function VitalStat({ label, view, hint }: { label: string; view: ReturnType<typeof vitalView>; hint?: string }) {
  return (
    <div className={`op-stat op-vital ${view.tone}`} title={hint}>
      <div className="op-stat-v">{view.value} <span className="op-stat-u">{view.unit}</span></div>
      <div className="op-ring-l">{label}</div>
    </div>
  );
}

function Stat({ label, value, unit, hint }: { label: string; value: string; unit: string; hint?: string }) {
  return (
    <div className="op-stat" title={hint}>
      <div className="op-stat-v">{value} <span className="op-stat-u">{unit}</span></div>
      <div className="op-ring-l">{label}</div>
    </div>
  );
}
