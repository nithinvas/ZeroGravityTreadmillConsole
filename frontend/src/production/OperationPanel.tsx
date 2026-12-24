import { useState } from "react";
import { fmtNum } from "../format";
import type { OperationLive, Rating, SessionLive, Snapshot } from "../types";
import { vitalView } from "./band";
import { RatingButtons } from "./SessionPlan";

/**
 * The Session tab: what running the session needs, and nothing it does not.
 *
 * Vitals and totals on the left, the countdown in the middle, pain and effort
 * one tap away on the right. Speed, the belt, incline and offload are in the
 * control bar above the tabs (SessionControls), so they are not repeated here;
 * gait figures are on the Gait analysis tab. Everything estimated says so ("≈").
 */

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
  const g = session.gait;
  const [busy, setBusy] = useState(false);
  if (!op) return null;

  const run = async (path: string, body?: object) => {
    setBusy(true);
    try { await send(path, body); } finally { setBusy(false); }
  };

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
      {/* ---- running totals ---- */}
      <div className="op-stats">
        <Stat label="Calories" value={`≈ ${fmtNum(op.kcal, 0)}`} unit="kcal" hint="Estimate, corrected for offload" />
        <Stat label={op.on_deck === false && t.running ? "Distance · paused, no one on the belt" : "Distance"}
              value={op.belt_distance_m >= 1000 ? fmtNum(op.belt_distance_m / 1000, 2) : fmtNum(op.belt_distance_m, 0)}
              unit={op.belt_distance_m >= 1000 ? "km" : "m"}
              hint="Counted only while somebody is on the deck" />
        {/* From the wrist band. The treadmill's own heart-rate field is not used. */}
        <div className="op-vitals">
          <VitalStat label="Heart rate" view={vitalView(op.vitals ?? snapshot.band, "heart_rate")} />
          <VitalStat label="Skin temp" view={vitalView(op.vitals ?? snapshot.band, "skin_temp")}
                     hint="Measured on the wrist: usually 2–4 °C below core body temperature" />
        </div>
        <Stat label="Steps" value={String(g.steps_accepted)} unit="steps" />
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

      {/* ---- pain, effort ---- */}
      <div className="op-right">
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
