import { useEffect, useState } from "react";
import { getJson, postJson } from "../../api";
import { fmtNum } from "../../format";
import type { CopTestLive } from "../../types";
import { ButterflyPlot, StepStrip } from "./ButterflyPlot";
import { CopResult } from "./CopResult";

const POLL_MS = 700;

const STATUS: Record<string, { text: string; cls: string }> = {
  walking: { text: "Walking", cls: "walk" },
  transition: { text: "Changing to jogging", cls: "mixed" },
  jogging: { text: "Jogging", cls: "jog" },
  unknown: { text: "Waiting for steps", cls: "" },
};

/**
 * The session's COP test tab.
 *
 * At the patient's comfortable speed, after a warm-up: press Start, the test
 * waits for the speed to have settled, then records until enough strides are
 * in. Changing speed or offload closes the part and starts a new one.
 */
export function CopTestPanel({ sessionId, file }: { sessionId: string; file: (name: string) => string }) {
  const [live, setLive] = useState<CopTestLive | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    let stop = false;
    let timer: ReturnType<typeof setTimeout>;
    const tick = async () => {
      try {
        const l = await getJson<CopTestLive | null>("/api/sessions/current/cop-test");
        if (!stop) setLive(l);
      } catch (e) {
        if (!stop) setError((e as Error).message);
      }
      if (!stop) timer = setTimeout(tick, POLL_MS);
    };
    void tick();
    return () => { stop = true; clearTimeout(timer); };
  }, [sessionId]);

  const act = async (path: string) => {
    setBusy(true);
    setError(null);
    try {
      setLive(await postJson<CopTestLive>(path, {}));
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  };

  const running = live?.state === "settling" || live?.state === "recording";

  return (
    <div className="cop-test">
      <div className="cop-banner" role="note">
        Walk in the middle of the deck, look straight ahead, at a speed that feels comfortable.
      </div>
      {error && <div className="prod-error" role="alert">{error}</div>}

      {!running && (
        <div className="prod-card cop-start">
          <div>
            <strong>COP butterfly test</strong>
            <p className="muted" style={{ margin: "4px 0 0" }}>
              About a minute of steady walking: {live?.target_strides ?? 50} strides, at most {fmtNum(live?.max_s ?? 120, 0)} s.
              Warm up first. Recording starts once the speed has held for 30 s. Keep the speed and offload
              the same as last time to compare tests.
            </p>
          </div>
          <button className="prod-btn primary" disabled={busy} onClick={() => void act("/api/sessions/current/cop-test/start")}>
            {live ? "Start another test" : "Start COP test"}
          </button>
        </div>
      )}

      {live?.state === "settling" && (
        <div className="prod-card cop-progress">
          <strong>Settling</strong>
          <span className="muted">
            {live.speed_kph ? `Hold ${live.speed_kph} km/h: recording starts in ${fmtNum(live.settle_remaining_s, 0)} s.`
              : "Start the belt: the test records only while it is moving."}
          </span>
          <button className="prod-btn" disabled={busy} onClick={() => void act("/api/sessions/current/cop-test/stop")}>Cancel</button>
        </div>
      )}

      {live?.state === "recording" && (
        <div className="cop-live-grid">
          <div className="prod-card">
            {live.plot ? <ButterflyPlot plot={live.plot} height={380} showCrossings={false} />
              : <div className="muted" style={{ padding: 40, textAlign: "center" }}>Waiting for steps…</div>}
            {live.plot && <StepStrip steps={live.plot.steps} />}
          </div>
          <div className="prod-card cop-progress-side">
            <div className="prod-eyebrow">Recording · {live.speed_kph} km/h</div>
            <div className="cop-count"><span className="mono">{live.strides}</span> / {live.target_strides} strides</div>
            <div className="cop-bar"><i style={{ width: `${Math.min(100, (live.strides / live.target_strides) * 100)}%` }} /></div>
            <div className="muted">{fmtNum(live.elapsed_s, 0)} s of at most {fmtNum(live.max_s, 0)} s</div>
            {live.status && (
              <div className={`cop-status ${STATUS[live.status]?.cls ?? ""}`}>{STATUS[live.status]?.text ?? live.status}</div>
            )}
            {live.jogging && (
              <div className="cop-warn-box">Jogging: the butterfly is a walking measure, and jogging steps are left out. Slow down to continue.</div>
            )}
            {live.rate_band === "reduced" && (
              <div className="cop-warn-box">The board is sending {fmtNum(live.rate_hz, 0)} samples a second: results will carry reduced precision.</div>
            )}
            <p className="muted" style={{ fontSize: 13 }}>Changing the speed or offload saves this part and starts a new one.</p>
            <button className="prod-btn" disabled={busy} onClick={() => void act("/api/sessions/current/cop-test/stop")}>Stop and save</button>
          </div>
        </div>
      )}

      {live?.result && !running && <CopResult part={live.result} file={file} />}

      {live && live.parts.length > 1 && (
        <div className="muted" style={{ fontSize: 13, marginTop: 8 }}>
          This test: {live.parts.map((p) => `${p.speed_kph} km/h (${p.strides} strides)`).join(" · ")}. All parts are in the report.
        </div>
      )}
    </div>
  );
}
