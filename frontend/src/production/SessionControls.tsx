import { useState } from "react";
import { fmtNum } from "../format";
import type { SessionLive, Snapshot } from "../types";

/**
 * The therapist's session controls, offload and incline, on the tab row: once,
 * in one fixed place, whichever tab is open. The walker's own controls --
 * speed, the belt, STOP -- are in the big dock at the bottom (BeltDock).
 */

export const OFFLOAD_LADDER = [0, 20, 30, 40, 50, 60];

export function SessionControls({ snapshot, session, send }: {
  snapshot: Snapshot;
  session: SessionLive;
  send: (path: string, body?: object) => Promise<unknown>;
}) {
  const t = snapshot.treadmill;
  const b = snapshot.bws;
  const [busy, setBusy] = useState(false);
  const run = async (path: string, body?: object) => {
    setBusy(true);
    try { await send(path, body); } finally { setBusy(false); }
  };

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

  return (
    <div className="sc">
      {/* ---- incline ---- */}
      <div className="sc-group">
        <span className="op-ring-l">Incline</span>
        <span className="prod-stepper">
          <button aria-label="Less incline" disabled={!t.has_control || busy}
                  onClick={() => void run("/api/treadmill/incline", { steps: -1 })}>−</button>
          <span className="val">{t.target_incline_percent === null ? "—" : `${fmtNum(t.target_incline_percent, 0)}%`}</span>
          <button aria-label="More incline" disabled={!t.has_control || busy}
                  onClick={() => void run("/api/treadmill/incline", { steps: 1 })}>+</button>
        </span>
      </div>

      {/* ---- offload ---- */}
      <div className="sc-group">
        <span className="op-ring-l">
          Offload {fmtNum(offloadNow, 0)}%
          {pump && b.state === "holding" && b.measured_offload !== null && (
            <span className="muted"> · {fmtNum(b.measured_offload, 0)}% measured</span>
          )}
          {!pump && <span className="muted"> · set by hand</span>}
        </span>
        <div className="sc-presets" role="group" aria-label="Offload presets">
          {OFFLOAD_LADDER.map((v) => (
            <button key={v} className={`op-step${Math.round(offloadNow) === v ? " on" : ""}`}
                    disabled={busy || !offloadUsable(v)}
                    title={offloadUsable(v) ? undefined : "Above what this patient was calibrated to"}
                    onClick={() => void setOffload(v)}>
              {v}
            </button>
          ))}
        </div>
        {pump && maxOff === null && <span className="muted" style={{ fontSize: 11 }}>Calibrate in setup</span>}
      </div>
    </div>
  );
}
