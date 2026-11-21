import { useState } from "react";
import { postJson } from "../api";
import { fmtNum } from "../format";
import type { BwsState, Snapshot } from "../types";
import { Icon } from "./Icon";

/**
 * The offload step on a machine that drives its own balloon.
 *
 * Three things, in order, on one screen:
 *
 *   1. Calibrate for the patient now on the deck. The console seats the
 *      shorts, weighs them with the chamber empty, takes readings at 30, 55
 *      and 70% offload and fits a straight line: pressure = slope x offload +
 *      intercept. A line from another patient is never used -- the fit depends
 *      on the seal, the shorts and the person.
 *   2. Choose an offload. The console turns it into a pressure with that line
 *      and holds the pressure with a PI controller on the pump.
 *   3. Watch the deck. The live weight is the check that the chamber is doing
 *      what was asked; the session cannot start until it has settled.
 *
 * On two pumps, picking a pump power by hand reached 100% offload at 49%
 * power. That is why the operator chooses an offload here, never a power.
 */

export const PRESETS = [
  { pct: 0, label: "Full Weight", note: "No offloading" },
  { pct: 20, label: "Light Support", note: "Early mobilisation" },
  { pct: 40, label: "Moderate", note: "Partial weight bearing" },
  { pct: 50, label: "Standard", note: "Half body weight" },
  { pct: 70, label: "High Support", note: "Significant unloading" },
];

const PHASE: Record<string, string> = {
  tare: "Zeroing the pressure sensor",
  seat: "Seating the shorts",
  relax: "Emptying the chamber",
  baseline: "Weighing the patient",
  hold: "Taking a reading",
  done: "Finished",
  failed: "Failed",
  aborted: "Stopped",
};

const DEFAULT_TARGETS = [30, 55, 70];

export type StepState = "done" | "now" | "todo" | "failed";

export interface CalStep {
  title: string;
  /** What the operator and the patient should be doing during this step. */
  say: string;
  state: StepState;
  /** What the step found, once it has. */
  result?: string;
}

/**
 * The calibration, as the list of steps the operator watches go by.
 *
 * It used to be one changing label and four dots, which said nothing about
 * what was coming or what each stage had found. A therapist needs to know what
 * to tell the patient now ("stand still", "hands off the rails"), how far
 * through it is, and -- afterwards -- what it measured: the patient's weight,
 * and the offload and pressure each reading actually landed on.
 */
export function calibrationSteps(b: BwsState, here: boolean): CalStep[] {
  const cal = b.calibration;
  const targets = cal?.targets?.length ? cal.targets : DEFAULT_TARGETS;
  const m = here ? b.mapping : null;
  const points = m ? m.points : cal?.recorded ?? [];
  const baselineKg = m?.baseline_kg ?? cal?.baseline_kg ?? null;

  const steps: Omit<CalStep, "state">[] = [
    { title: "Zero the pressure sensor",
      say: "Pump off. Nobody touches the shorts for two seconds." },
    { title: "Seat the shorts",
      say: "The chamber fills gently until the shorts are snug. Patient stands still, hands off the rails." },
    { title: "Empty the chamber",
      say: "The pump stops and the air leaks back out." },
    { title: "Weigh the patient",
      say: "Full weight on the deck. Standing still, looking ahead.",
      result: baselineKg !== null ? `${fmtNum(baselineKg, 1)} kg` : undefined },
    ...targets.map((t, i) => {
      const p = points[i + 1];
      return {
        title: `Reading at ${fmtNum(t, 0)}% offload`,
        say: "The pump settles the patient at this offload and records the pressure. Stand still.",
        result: p ? `${fmtNum(p.offload_percent, 1)}% at ${p.gauge_psi.toFixed(3)} psi` : undefined,
      };
    }),
    { title: "Fit the line",
      say: "Pressure against offload, for this patient only.",
      result: m ? `straight line, R² ${m.quality.r_squared.toFixed(3)}` : undefined },
  ];

  // Where the run is now, as an index into the list above.
  let now: number;
  const running = b.state === "taring" || b.state === "calibrating";
  if (b.state === "taring") now = 0;
  else if (running && cal) {
    now = cal.phase === "tare" ? 0
      : cal.phase === "seat" ? 1
      : cal.phase === "relax" ? 2
      : cal.phase === "baseline" ? 3
      : cal.phase === "hold" ? 4 + Math.max(0, cal.point_index)
      : cal.phase === "done" ? steps.length
      : steps.length - 1;
  } else if (m) now = steps.length;
  else now = -1;

  const failedHere = !running && !m && cal !== null
    && (cal.phase === "failed" || cal.phase === "aborted");
  const failedAt = failedHere ? Math.min(steps.length - 1, Math.max(0,
    cal.recorded.length > 0 ? 3 + cal.recorded.length : 1)) : -1;

  return steps.map((st, i) => {
    const state: StepState = i === failedAt ? "failed"
      : now === -1 ? "todo"
      : i < now ? "done" : i === now ? "now" : "todo";
    // A finding belongs to a finished step only: the run carries a provisional
    // weight from before it has weighed anyone.
    return { ...st, state, result: state === "done" ? st.result : undefined };
  });
}

function StepList({ steps, prompt }: { steps: CalStep[]; prompt: string }) {
  return (
    <ol style={{ listStyle: "none", padding: 0, margin: "12px 0 0", display: "grid", gap: 6 }}>
      {steps.map((st, i) => {
        const colour = st.state === "done" ? "var(--ok, #3ecf8e)"
          : st.state === "now" ? "var(--accent)"
          : st.state === "failed" ? "var(--danger, #e5534b)" : "var(--muted)";
        return (
          <li key={i} aria-current={st.state === "now" ? "step" : undefined}
              data-state={st.state}
              style={{ display: "grid", gridTemplateColumns: "28px 1fr auto", gap: 12, alignItems: "start",
                       padding: "8px 10px", borderRadius: 10,
                       background: st.state === "now" ? "rgba(25,229,165,.07)" : undefined,
                       opacity: st.state === "todo" ? 0.55 : 1 }}>
            <span style={{ width: 24, height: 24, borderRadius: "50%", display: "grid", placeItems: "center",
                           border: `2px solid ${colour}`, color: colour, fontSize: 12, fontWeight: 700 }}>
              {st.state === "done" ? <Icon name="check" size={14} />
                : st.state === "failed" ? <Icon name="cross" size={14} /> : i + 1}
            </span>
            <span>
              <strong style={{ color: st.state === "now" ? "var(--accent)" : undefined }}>{st.title}</strong>
              {st.state === "now" && (
                <div style={{ fontSize: 14, marginTop: 2 }}>{prompt || st.say}</div>
              )}
            </span>
            <span className="mono muted" style={{ fontSize: 13, whiteSpace: "nowrap" }}>{st.result ?? ""}</span>
          </li>
        );
      })}
    </ol>
  );
}

/** Chamber pressure above which a fresh tare would read the leak, not the room. */
const EMPTY_PSI = 0.01;

/**
 * A mapping made during this wizard, for this patient.
 *
 * The console keeps a mapping until a session ends, so one from a cancelled
 * wizard -- someone else's -- could still be sitting there. Only a line fitted
 * after this screen's own Calibrate press counts.
 */
export function calibratedHere(b: BwsState, calStartedAt: number | null): boolean {
  if (!b.mapping || !b.mapping.quality.ok || calStartedAt === null) return false;
  const made = Date.parse(b.mapping.created_at);
  return Number.isFinite(made) && made >= calStartedAt - 2000;
}

/** Whether the session may start, and if not, why -- in the operator's words. */
export function offloadReady(b: BwsState, bws: number, calStartedAt: number | null):
    { ok: boolean; why: string } {
  if (b.state === "fault") return { ok: false, why: "Clear the pump fault first." };
  if (b.state === "taring" || b.state === "calibrating") {
    return { ok: false, why: "Wait for the calibration to finish." };
  }
  if (bws === 0) {
    return b.power_percent === 0
      ? { ok: true, why: "" }
      : { ok: false, why: "Waiting for the pump to switch off." };
  }
  if (!calibratedHere(b, calStartedAt)) return { ok: false, why: "Calibrate for this patient first." };
  if (b.state !== "holding" || b.target_offload !== bws) {
    return { ok: false, why: `Choose ${bws}% again to apply it.` };
  }
  if (!b.settled) return { ok: false, why: `Reaching ${bws}% — the deck is still settling.` };
  return { ok: true, why: "" };
}

function Line({ m }: { m: NonNullable<BwsState["mapping"]> }) {
  const w = 340, h = 190, l = 46, r = w - 12, t = 14, bt = h - 30;
  const X = (o: number) => l + (o / 80) * (r - l);
  const yMax = Math.max(0.45, ...m.points.map((p) => p.gauge_psi * 1.1));
  const Y = (p: number) => bt - (p / yMax) * (bt - t);
  const x0 = m.slope ? Math.max(0, -m.intercept / m.slope) : 0;
  const xEnd = Math.min(80, m.max_offload_percent + 5);
  return (
    <svg viewBox={`0 0 ${w} ${h}`} style={{ width: "100%", maxWidth: 420, height: "auto", display: "block" }}
         role="img" aria-label="Calibration: chamber pressure against offload, with the fitted line">
      {[0, 0.1, 0.2, 0.3, 0.4].filter((v) => v <= yMax).map((v) => (
        <g key={v}>
          <line x1={l} y1={Y(v)} x2={r} y2={Y(v)} stroke="var(--line)" />
          <text x={l - 6} y={Y(v) + 3.5} textAnchor="end" fontSize="10" fill="var(--muted)" className="mono">{v.toFixed(1)}</text>
        </g>
      ))}
      {[0, 20, 40, 60, 80].map((o) => (
        <text key={o} x={X(o)} y={bt + 14} textAnchor="middle" fontSize="10" fill="var(--muted)" className="mono">{o}</text>
      ))}
      <text x={(l + r) / 2} y={h - 2} textAnchor="middle" fontSize="10.5" fill="var(--muted)">offload %</text>
      <text x={l} y={t - 3} fontSize="10.5" fill="var(--muted)">psi</text>
      <line x1={X(x0)} y1={Y(m.slope * x0 + m.intercept)} x2={X(xEnd)} y2={Y(m.slope * xEnd + m.intercept)}
            stroke="var(--warn)" strokeWidth="2" />
      {m.points.map((p, i) => (
        <circle key={i} cx={X(p.offload_percent)} cy={Y(p.gauge_psi)} r="5"
                fill="var(--accent)" stroke="var(--panel)" strokeWidth="2">
          <title>{`${fmtNum(p.offload_percent, 1)}% at ${p.gauge_psi.toFixed(4)} psi`}</title>
        </circle>
      ))}
    </svg>
  );
}

export function MachineOffload({ snapshot, bws, setBws, calStartedAt, setCalStartedAt }: {
  snapshot: Snapshot;
  bws: number;
  setBws: (pct: number) => void;
  calStartedAt: number | null;
  setCalStartedAt: (t: number) => void;
}) {
  const b = snapshot.bws;
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const weight = snapshot.weight;
  const cal = b.calibration;
  const running = b.state === "taring" || b.state === "calibrating";
  const here = calibratedHere(b, calStartedAt);
  const m = here ? b.mapping : null;
  const chamberFull = (b.gauge_psi ?? 0) > EMPTY_PSI && !running;
  const steps = calibrationSteps(b, here);
  // The run's own prompt is the current one; the console-level prompt can be
  // left over from the tare.
  const livePrompt = b.state === "taring" ? b.prompt : cal?.prompt ?? "";
  const failed = !running && !here && calStartedAt !== null && cal !== null
    && (cal.phase === "failed" || cal.phase === "aborted")
    ? (cal.error || (cal.phase === "aborted" ? "Calibration was stopped." : "Calibration failed."))
    : !running && !here && calStartedAt !== null && b.mapping && !b.mapping.quality.ok
      ? `The readings did not make a straight line: ${b.mapping.quality.problem}`
      : null;

  const send = async (path: string, body?: object) => {
    setBusy(true);
    setError(null);
    try {
      await postJson(path, body ?? {});
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  };

  const calibrate = async () => {
    setBws(0);
    setCalStartedAt(Date.now());
    await send("/api/bws/calibrate", { retare: true });
  };

  const choose = async (pct: number) => {
    setBws(pct);
    if (pct === 0) await send("/api/bws/vent");
    else await send("/api/bws/offload", { percent: pct });
  };

  const baseline = m?.baseline_kg ?? null;
  const targetKg = baseline !== null ? baseline * (1 - bws / 100) : null;
  const targetPsi = m && bws > 0 ? m.slope * bws + m.intercept : null;
  const holding = b.state === "holding" && b.target_offload === bws && bws > 0;
  const status =
    b.state === "fault" ? { text: "Pump stopped", tone: "var(--danger, #e5534b)" }
    : b.state === "taring" ? { text: "Measuring the room", tone: "var(--accent)" }
    : b.state === "calibrating" ? { text: cal ? PHASE[cal.phase] ?? cal.phase : "Calibrating", tone: "var(--accent)" }
    : holding && b.settled ? { text: `Holding ${bws}%`, tone: "var(--ok)" }
    : holding ? { text: `Reaching ${bws}%`, tone: "var(--warn)" }
    : { text: b.power_percent > 0 ? "Pump running" : "Pump off", tone: "var(--muted)" };

  return (
    <div style={{ display: "grid", gap: 18 }}>
      {/* ---- live: always in view ---- */}
      {/* Pinned: the live weight is the operator's check on everything below
          it, so it must not scroll away while they watch the steps. */}
      <div className="prod-card" style={{ display: "flex", flexWrap: "wrap", gap: 28, alignItems: "flex-end",
                                          position: "sticky", top: 0, zIndex: 2,
                                          boxShadow: "0 8px 18px rgba(0,0,0,.35)" }}>
        <div>
          <div className="prod-eyebrow">On the deck now</div>
          <div className="mono" style={{ fontSize: 56, fontWeight: 800, lineHeight: 1 }}>
            {weight ? fmtNum(weight.average_kg, 1) : "—"}
            <span style={{ fontSize: 20, color: "var(--muted)" }}> kg</span>
          </div>
          {targetKg !== null && bws > 0 && (
            <div className="muted" style={{ marginTop: 6 }}>
              aiming for {fmtNum(targetKg, 1)} kg on the deck — {bws}% of {fmtNum(baseline ?? 0, 1)} kg lifted
            </div>
          )}
        </div>
        <div>
          <div className="prod-eyebrow">Offload measured</div>
          <div className="mono" style={{ fontSize: 30, fontWeight: 700 }}>
            {b.measured_offload !== null ? `${fmtNum(b.measured_offload, 1)}%` : "—"}
          </div>
        </div>
        <div>
          <div className="prod-eyebrow">Chamber</div>
          <div className="mono" style={{ fontSize: 22 }}>
            {b.gauge_psi !== null ? b.gauge_psi.toFixed(3) : "—"}
            <span style={{ fontSize: 13, color: "var(--muted)" }}>
              {targetPsi !== null ? ` / ${targetPsi.toFixed(3)} psi` : " psi"}
            </span>
          </div>
        </div>
        <div>
          <div className="prod-eyebrow">Pump</div>
          <div className="mono" style={{ fontSize: 22 }}>{b.power_percent}%</div>
        </div>
        <div style={{ marginLeft: "auto", display: "grid", gap: 10, justifyItems: "end" }}>
          <span className="mono" style={{
            fontSize: 13, padding: "5px 10px", borderRadius: 999,
            border: `1px solid ${status.tone}`, color: status.tone,
          }}>{status.text}</span>
          {/* Always within reach while air is going in, wherever the operator
              has scrolled to: the service screen's big PUMP OFF, here. */}
          {b.power_percent > 0 && !running && (
            <button className="prod-btn danger" disabled={busy} onClick={() => void choose(0)}>
              Pump off
            </button>
          )}
        </div>
      </div>

      {error && <div className="prod-error" role="alert">{error}</div>}
      {b.state === "fault" && (
        <div className="prod-error" role="alert">
          {b.fault}
          <button className="prod-btn" style={{ marginLeft: 12 }} disabled={busy}
                  onClick={() => void send("/api/bws/rearm")}>Clear</button>
        </div>
      )}

      {/* ---- 1. calibrate ---- */}
      <div className="prod-card">
        <div className="prod-eyebrow">1 · Calibrate for this patient</div>
        <p className="muted" style={{ marginTop: 4, maxWidth: 680 }}>
          Zip the patient in and have them stand still in the middle of the deck. The console
          measures how much chamber pressure lifts how much of <em>this</em> patient's weight.
          About a minute and a half.
        </p>
        <div style={{ display: "flex", gap: 12, alignItems: "center", marginTop: 10, flexWrap: "wrap" }}>
          {running ? (
            <button className="prod-btn" disabled={busy} onClick={() => void send("/api/bws/calibrate/abort")}>
              Stop calibrating
            </button>
          ) : (
            <button className="prod-btn primary big" disabled={busy || chamberFull || b.state === "fault"}
                    onClick={() => void calibrate()}>
              {here ? "Calibrate again" : "Calibrate"}
            </button>
          )}
          {running && cal && <span className="muted mono">{fmtNum(cal.elapsed_s, 0)} s</span>}
          {chamberFull && (
            <span className="muted" style={{ fontSize: 13 }}>
              {here ? "Calibrate again" : "Calibrate"} is available once the chamber has emptied.
            </span>
          )}
        </div>
        {(running || !m) && <StepList steps={steps} prompt={running ? livePrompt : ""} />}
        {failed && (
          <div className="prod-error" role="alert" style={{ marginTop: 12 }}>
            {failed} Nothing from this attempt is used; calibrate again.
          </div>
        )}
        {m && !running && (
          <div style={{ marginTop: 18, display: "grid", gap: 12 }}>
            <div style={{ fontSize: 16 }}>
              <strong style={{ color: "var(--ok, #3ecf8e)" }}>Calibrated.</strong>{" "}
              Offloads up to <strong>{fmtNum(m.max_offload_percent, 0)}%</strong> are available
              for this patient ({fmtNum(m.baseline_kg, 1)} kg).
            </div>
            <div style={{ display: "flex", gap: 24, flexWrap: "wrap", alignItems: "center" }}>
              <Line m={m} />
              <div style={{ minWidth: 260 }}>
                <table className="prod-table" style={{ width: "100%", fontSize: 14 }}>
                  <thead>
                    <tr><th style={{ textAlign: "left" }}>Aimed for</th><th>Reached</th><th>Pressure</th><th>Pump</th></tr>
                  </thead>
                  <tbody className="mono">
                    {m.points.slice(1).map((p, i) => (
                      <tr key={i}>
                        <td>{fmtNum((cal?.targets ?? DEFAULT_TARGETS)[i] ?? p.offload_percent, 0)}%</td>
                        <td style={{ textAlign: "center" }}>{fmtNum(p.offload_percent, 1)}%</td>
                        <td style={{ textAlign: "center" }}>{p.gauge_psi.toFixed(3)} psi</td>
                        <td style={{ textAlign: "center" }}>{p.power_percent}%</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
                <p className="muted mono" style={{ fontSize: 12, marginTop: 10 }}>
                  psi = {m.slope.toFixed(5)} × offload% {m.intercept >= 0 ? "+" : "−"} {Math.abs(m.intercept).toFixed(4)}
                  {" "}· R² {m.quality.r_squared.toFixed(4)}
                </p>
              </div>
            </div>
          </div>
        )}
      </div>

      {/* ---- 2. choose ---- */}
      <div className="prod-card">
        <div className="prod-eyebrow">2 · Choose the offload</div>
        <p className="muted" style={{ marginTop: 4 }}>
          {m ? "The console turns the offload into a chamber pressure with this patient's line, and the pump holds that pressure."
             : "Calibrate first. Full weight needs no calibration."}
        </p>
        <div className="prod-chips" style={{ gap: 12 }}>
          {PRESETS.map((p) => {
            const above = m !== null && p.pct > m.max_offload_percent;
            const disabled = busy || running || (p.pct > 0 && (!m || above));
            const on = bws === p.pct;
            return (
              <button key={p.pct} className="prod-card" disabled={disabled}
                style={{ width: 170, textAlign: "left", cursor: disabled ? "not-allowed" : "pointer",
                         opacity: disabled ? 0.45 : 1, borderColor: on ? "var(--accent)" : undefined }}
                onClick={() => void choose(p.pct)}>
                <div className="mono" style={{ fontSize: 28, fontWeight: 800, color: on ? "var(--accent)" : undefined }}>{p.pct}%</div>
                <strong>{p.label}</strong>
                <div className="muted" style={{ fontSize: 12.5 }}>
                  {above ? "Above what was calibrated"
                    : m ? `≈ ${fmtNum(m.baseline_kg * (1 - p.pct / 100), 1)} kg on the deck`
                    : p.note}
                </div>
              </button>
            );
          })}
        </div>
      </div>
    </div>
  );
}
