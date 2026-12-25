import { useState } from "react";
import { fmtNum } from "../format";
import type { Snapshot } from "../types";
import { vitalView } from "./band";

/**
 * The walker's controls, big, along the bottom of every session screen:
 * speed down and up with the speed between them, the speed presets, pause or
 * start the belt, and STOP BELT.
 *
 * At the bottom because that is the edge nearest the hands of somebody
 * walking on the deck, and where the start screen keeps its own START and
 * stop. Sized to be hit while walking, without looking for long: the person
 * pressing them may be the patient. Therapy and the tests use the same dock,
 * so the controls are in the same place whatever is running.
 */

export const SPEED_LADDER = [0.5, 1.0, 1.5, 2.0, 2.5, 3.0, 4.0];

export function BeltDock({ snapshot, send, maxKph, presets = false, vitals = false }: {
  snapshot: Snapshot;
  send: (path: string, body?: object) => Promise<unknown>;
  /** A test's own ceiling, below the machine's. */
  maxKph?: number;
  /** The speed presets (therapy). */
  presets?: boolean;
  /** Heart rate from the wrist band (tests, which have no Session tab). */
  vitals?: boolean;
}) {
  const t = snapshot.treadmill;
  const [busy, setBusy] = useState(false);
  const run = async (path: string, body?: object) => {
    setBusy(true);
    try { await send(path, body); } finally { setBusy(false); }
  };
  const speed = t.target_speed_kph ?? t.reported_speed_kph ?? null;
  const lim = t.limits;
  const top = Math.min(maxKph ?? Infinity, lim?.max_speed_kph ?? Infinity);
  const ladder = SPEED_LADDER.filter((v) => (!lim || v >= lim.min_speed_kph - 1e-9) && v <= top + 1e-9);
  const atTop = speed !== null && speed >= top - 0.05;
  const hr = vitalView(snapshot.band, "heart_rate");
  const band = vitals && !!snapshot.band?.available && !!snapshot.band.registered;

  return (
    <div className="dock" role="group" aria-label="Belt">
      <div className="dock-speed">
        <button className="dock-step" aria-label="Slower" disabled={!t.can_change_speed || busy}
                onClick={() => void run("/api/treadmill/speed", { steps: -1 })}>−</button>
        <div className="dock-val">
          <span className="dock-label">Speed</span>
          <span className="dock-num">{speed === null ? "—" : fmtNum(speed, 1)}</span>
          <span className="dock-unit">km/h{maxKph !== undefined ? ` · max ${maxKph}` : ""}</span>
        </div>
        <button className="dock-step" aria-label="Faster" disabled={!t.can_change_speed || busy || atTop}
                onClick={() => void run("/api/treadmill/speed", { steps: 1 })}>+</button>
      </div>

      {presets && (
        <div className="dock-presets" role="group" aria-label="Speed presets">
          {ladder.map((v) => (
            <button key={v} className={`dock-preset${speed !== null && Math.abs(speed - v) < 0.05 ? " on" : ""}`}
                    disabled={!t.can_change_speed || busy} onClick={() => void run("/api/treadmill/speed", { kph: v })}>
              {fmtNum(v, 1)}
            </button>
          ))}
        </div>
      )}

      {band && (
        <div className="dock-vitals">
          <span>♥ <strong>{hr.value}</strong> <small>{hr.tone === "live" ? "bpm" : hr.unit}</small></span>
        </div>
      )}

      <div className="dock-end">
        {t.connected && (t.running ? (
          <button className="dock-belt" disabled={!t.can_stop || busy}
                  onClick={() => void run("/api/treadmill/stop")}>❚❚ Pause belt</button>
        ) : (
          <button className="dock-belt start" disabled={!t.can_start || busy}
                  onClick={() => void run("/api/treadmill/start")}>▶ Start belt</button>
        ))}
        {/* Belt first, always: never waits on anything else. */}
        <button className="dock-stop" onClick={() => void send("/api/treadmill/stop")}>■ STOP BELT</button>
      </div>
    </div>
  );
}
