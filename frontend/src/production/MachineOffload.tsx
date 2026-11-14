import { useState } from "react";
import { postJson } from "../api";
import { fmtNum } from "../format";
import type { BwsState, Snapshot } from "../types";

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
  tare: "Measuring the room",
  seat: "Seating the shorts",
  relax: "Letting the chamber down",
  baseline: "Measuring full weight",
  hold: "Recording a point",
  done: "Finished",
  failed: "Failed",
  aborted: "Stopped",
};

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
      <div className="prod-card" style={{ display: "flex", flexWrap: "wrap", gap: 28, alignItems: "flex-end" }}>
        <div>
          <div className="prod-eyebrow">On the deck now</div>
          <div className="mono" style={{ fontSize: 56, fontWeight: 800, lineHeight: 1 }}>
            {weight ? fmtNum(weight.average_kg, 1) : "—"}
            <span style={{ fontSize: 20, color: "var(--muted)" }}> kg</span>
          </div>
          {targetKg !== null && bws > 0 && (
            <div className="muted" style={{ marginTop: 6 }}>
              target {fmtNum(targetKg, 1)} kg — {bws}% of {fmtNum(baseline ?? 0, 1)} kg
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
        <div style={{ marginLeft: "auto" }}>
          <span className="mono" style={{
            fontSize: 13, padding: "5px 10px", borderRadius: 999,
            border: `1px solid ${status.tone}`, color: status.tone,
          }}>{status.text}</span>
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
        <p className="muted" style={{ marginTop: 4, maxWidth: 640 }}>
          With the patient zipped in and standing still, the console seats the shorts, weighs the
          patient with the chamber empty, then takes readings at 30, 55 and 70% offload and fits
          a line from pressure to offload. About a minute and a half.
        </p>
        {!running && (
          <button className="prod-btn primary big" disabled={busy || chamberFull || b.state === "fault"}
                  onClick={() => void calibrate()}>
            {here ? "Calibrate again" : "Calibrate"}
          </button>
        )}
        {chamberFull && <p className="muted" style={{ fontSize: 13 }}>Letting the chamber empty first…</p>}
        {running && (
          <div style={{ display: "grid", gap: 8 }}>
            <div style={{ display: "flex", gap: 14, alignItems: "baseline", flexWrap: "wrap" }}>
              <strong>{b.state === "taring" ? "Measuring the room" : cal ? PHASE[cal.phase] ?? cal.phase : "Starting"}</strong>
              {cal && <span className="muted mono">{fmtNum(cal.elapsed_s, 0)} s</span>}
              {cal?.target_percent != null && <span className="muted">aiming for {fmtNum(cal.target_percent, 0)}%</span>}
              {cal && (
                <span aria-label="Points recorded" className="mono" style={{ letterSpacing: 4 }}>
                  {Array.from({ length: cal.points_total }, (_, i) => (i < cal.recorded.length ? "●" : "○")).join("")}
                </span>
              )}
            </div>
            {(b.prompt || cal?.prompt) && <p style={{ margin: 0 }}>{b.prompt || cal?.prompt}</p>}
            <div>
              <button className="prod-btn" disabled={busy} onClick={() => void send("/api/bws/calibrate/abort")}>
                Stop calibrating
              </button>
            </div>
          </div>
        )}
        {m && !running && (
          <div style={{ display: "flex", gap: 24, flexWrap: "wrap", marginTop: 14, alignItems: "center" }}>
            <Line m={m} />
            <dl className="prod-dl" style={{ minWidth: 220 }}>
              <div><dt>Line</dt><dd className="mono">psi = {m.slope.toFixed(5)} × % {m.intercept >= 0 ? "+" : "−"} {Math.abs(m.intercept).toFixed(4)}</dd></div>
              <div><dt>Fit</dt><dd className="mono">R² {m.quality.r_squared.toFixed(4)}</dd></div>
              <div><dt>Body weight</dt><dd className="mono">{fmtNum(m.baseline_kg, 1)} kg</dd></div>
              <div><dt>Calibrated up to</dt><dd className="mono">{fmtNum(m.max_offload_percent, 0)}%</dd></div>
            </dl>
          </div>
        )}
      </div>

      {/* ---- 2. choose ---- */}
      <div className="prod-card">
        <div className="prod-eyebrow">2 · Choose the offload</div>
        <p className="muted" style={{ marginTop: 4 }}>
          {m ? "The console holds the pressure the line gives for this offload."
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
                <div className="muted" style={{ fontSize: 12.5 }}>{above ? "Above what was calibrated" : p.note}</div>
              </button>
            );
          })}
        </div>
      </div>
    </div>
  );
}
