import { useEffect, useState } from "react";
import { postJson } from "../api";
import { fmtDuration, fmtNum } from "../format";
import { LiveChart } from "../components/LiveChart";
import { LiveGaitChart } from "../components/LiveGaitChart";
import { FootForceChart } from "./components/FootForceChart";
import { WeightBearingPanel } from "./components/WeightBearingPanel";
import { OperationPanel } from "./OperationPanel";
import { CopTestPanel } from "./cop/CopTestPanel";
import { PaceTestPanel } from "./PaceTestPanel";
import { BandBanner, vitalView } from "./band";
import { PACE_LIMIT_KPH, testName } from "./assessments";
import { BeltBanner } from "./treadmill";
import type { SessionLive, Snapshot } from "../types";

/**
 * The screen a therapist watches while somebody is walking.
 *
 * Laid out so the numbers that change are readable from beside the treadmill
 * rather than in front of the screen, and so the two controls that matter in a
 * hurry — stop the belt, end the session — are never more than one press away
 * and never move.
 */
export function SessionScreen({ snapshot, session, onFinished, onCancelled }: {
  snapshot: Snapshot;
  session: SessionLive;
  onFinished: (id: string) => void;
  /** After a test is cancelled: the belt has stopped and nothing was saved. */
  onCancelled?: (details: SessionLive["details"]) => void;
}) {
  // An assessment is its own short session: it opens on the test, and has
  // the belt controls beside it. Therapy has no test tab: tests are run from
  // the Assessments tile, and kept apart from therapy.
  const test = testName(session.details.kind);
  const [tab, setTab] = useState<"operation" | "live" | "gait" | "feet" | "cop">(test ? "cop" : "operation");
  const [error, setError] = useState<string | null>(null);
  const [stopping, setStopping] = useState(false);
  const g = session.gait;
  // Read from the session rather than from how this screen was opened. Resuming
  // a session -- after a reload, or because it was started from somewhere else
  // -- used to reset the header to 0% while the saved report said 40%.
  const bws = session.condition.bws_percent ?? 0;
  const t = snapshot.treadmill;
  const controlled = t.connected && t.has_control;

  const send = (path: string, body?: object) =>
    postJson(path, body ?? {}).catch((e) => setError((e as Error).message));

  const stopEverything = async () => {
    // Belt first, always: ending the session writes files, and nobody should be
    // waiting on a disk while the deck is still moving under them.
    await send("/api/treadmill/stop");
  };

  // Cancelling throws the test away, so it takes a second tap within a few seconds.
  const [confirmCancel, setConfirmCancel] = useState(false);
  useEffect(() => {
    if (!confirmCancel) return;
    const timer = setTimeout(() => setConfirmCancel(false), 6000);
    return () => clearTimeout(timer);
  }, [confirmCancel]);
  const cancelTest = async () => {
    if (!confirmCancel) { setConfirmCancel(true); return; }
    setStopping(true);
    try {
      await postJson("/api/sessions/current/cancel", {});
      onCancelled?.(session.details);
    } catch (e) {
      setError((e as Error).message);
      setStopping(false);
      setConfirmCancel(false);
    }
  };

  const endSession = async () => {
    setStopping(true);
    try {
      const result = await postJson<{ meta: { id: string } }>("/api/sessions/current/stop", {});
      onFinished(result.meta.id);
    } catch (e) {
      setError((e as Error).message);
      setStopping(false);
    }
  };

  return (
    <>
      <div className="prod-session-top">
        <div>
          <strong>{session.details.patient_name || session.details.patient_id}</strong>
          <div className="muted mono" style={{ fontSize: 12 }}>
            {test ? `${test} · ` : ""}{session.details.patient_id}
          </div>
        </div>
        <div className="mono" style={{ fontSize: 20, fontWeight: 700 }}>
          {fmtDuration(session.elapsed_s)}
        </div>
        <div className="muted" style={{ fontSize: 12 }}>
          {bws}% BWS · {session.condition.speed_kph === null ? "belt stopped" : `${session.condition.speed_kph} km/h`}
        </div>
        {test && (
          <button className={`prod-btn${confirmCancel ? " danger" : " ghost"}`} style={{ marginLeft: "auto" }}
                  disabled={stopping} onClick={() => void cancelTest()}>
            {confirmCancel ? "Tap again to cancel (nothing is saved)" : "Cancel test"}
          </button>
        )}
        <button className="prod-btn danger" style={test ? undefined : { marginLeft: "auto" }}
                disabled={stopping} onClick={endSession}>
          {stopping ? "Saving…" : test ? "End test and save" : "End session and save"}
        </button>
        <button className="prod-estop" onClick={stopEverything}>
          ■ STOP BELT
        </button>
      </div>

      {/* The belt link, mid-session: loud if control was lost, quiet if the
          session was started without it on purpose. */}
      <BeltBanner treadmill={t} session={session} />
      {/* The wrist band, mid-session: only when it is worn but silent, or dropped. */}
      <BandBanner band={snapshot.band} />

      {/* The pump, mid-session. A board drop must not end the walk or bury the
          numbers: the session keeps recording, and this strip is the way back
          to the offload -- one tap, without leaving the screen. */}
      <PumpStrip snapshot={snapshot} bws={bws} send={send} />

      {test && <TestBeltBar snapshot={snapshot} send={send}
        maxKph={session.details.kind === "pace-test" ? PACE_LIMIT_KPH : undefined} />}

      {!test && <div className="prod-tabs">
        <button className={`prod-tab${tab === "operation" ? " on" : ""}`} onClick={() => setTab("operation")}>
          Operation
        </button>
        <button className={`prod-tab${tab === "live" ? " on" : ""}`} onClick={() => setTab("live")}>
          Live metrics
        </button>
        <button className={`prod-tab${tab === "gait" ? " on" : ""}`} onClick={() => setTab("gait")}>
          Gait analysis
        </button>
        <button className={`prod-tab${tab === "feet" ? " on" : ""}`} onClick={() => setTab("feet")}>
          Left / right load
        </button>
        <span className="muted" style={{ marginLeft: "auto", alignSelf: "center", fontSize: 12.5 }}>
          {g.prompt ?? `${g.steps_accepted} of ${g.steps_total} steps accepted`}
        </span>
      </div>}

      {tab === "operation" && (
        <div style={{ padding: "12px 16px 0" }}>
          <OperationPanel snapshot={snapshot} session={session} send={send} />
        </div>
      )}

      {tab === "cop" && (
        <div style={{ padding: "12px 16px" }}>
          {session.details.kind === "pace-test" ? <PaceTestPanel /> : (
            <CopTestPanel sessionId={session.id}
              file={(name) => `/api/sessions/${encodeURIComponent(session.id)}/files/${name}`} />
          )}
        </div>
      )}

      {tab !== "operation" && tab !== "cop" && <>
      <div className="prod-metrics">
        <Metric label="Cadence" value={fmtNum(g.cadence_spm, 0)} unit="steps/min" tone="info" />
        <Metric label="Step length" value={fmtNum(g.step_length_m, 2)} unit="m" />
        <Metric label="Stride length" value={fmtNum(g.stride_length_m, 2)} unit="m" />
        <Metric label="Distance" value={fmtNum(session.distance_m, 1)} unit="m" />
        <Metric label="Walking" value={fmtDuration(session.walking_s)} unit="of session" />
        {snapshot.bws?.state === "holding" ? (
          <Metric label="Offloading"
            value={snapshot.bws.measured_offload !== null ? fmtNum(snapshot.bws.measured_offload, 0) : String(bws)}
            unit={`% measured · ${bws}% held by the machine`} tone="warn" />
        ) : (
          <Metric label="Offloading" value={String(bws)} unit="% (set by hand)" tone="warn" />
        )}
      </div>

      {controlled && (
        <div style={{ display: "flex", gap: 40, justifyContent: "center", padding: "16px 0", borderBottom: "1px solid var(--line)" }}>
          <div>
            <div className="prod-eyebrow" style={{ textAlign: "center", marginBottom: 8 }}>Speed</div>
            <div className="prod-stepper">
              <button disabled={!t.can_change_speed} aria-label="Slower"
                onClick={() => send("/api/treadmill/speed", { steps: -1 })}>−</button>
              <span className="val">{t.target_speed_kph === null ? "—" : fmtNum(t.target_speed_kph, 1)}</span>
              <button disabled={!t.can_change_speed} aria-label="Faster"
                onClick={() => send("/api/treadmill/speed", { steps: 1 })}>+</button>
            </div>
          </div>
          <div>
            <div className="prod-eyebrow" style={{ textAlign: "center", marginBottom: 8 }}>Incline</div>
            <div className="prod-stepper">
              <button disabled={!t.has_control} aria-label="Less incline"
                onClick={() => send("/api/treadmill/incline", { steps: -1 })}>−</button>
              <span className="val">{t.target_incline_percent === null ? "—" : fmtNum(t.target_incline_percent, 0)}%</span>
              <button disabled={!t.has_control} aria-label="More incline"
                onClick={() => send("/api/treadmill/incline", { steps: 1 })}>+</button>
            </div>
          </div>
          <div>
            <div className="prod-eyebrow" style={{ textAlign: "center", marginBottom: 8 }}>Belt</div>
            <div className="prod-stepper">
              <button className="prod-btn" disabled={!t.can_start}
                onClick={() => send("/api/treadmill/start")}>Start</button>
              <button className="prod-btn danger" disabled={!t.can_stop}
                onClick={() => send("/api/treadmill/stop")}>Stop</button>
            </div>
          </div>
        </div>
      )}

      <div style={{ padding: "0 18px 4px" }}>
        <WeightBearingPanel wb={session.weight_bearing} />
      </div>
      </>}

      <div style={{ padding: 18 }}>
        {error && <div className="prod-error" role="alert">{error}</div>}
        {tab === "live" && <LiveChart />}
        {tab === "gait" && <LiveGaitChart gait={g} />}
        {tab === "feet" && <LiveFeet session={session} />}

      </div>
    </>
  );
}

function Metric({ label, value, unit, tone = "" }: {
  label: string; value: string; unit: string; tone?: string;
}) {
  return (
    <div className={`prod-metric ${tone}`}>
      <div className="l">{label}</div>
      <div className="v">{value}</div>
      <div className="u">{unit}</div>
    </div>
  );
}


/**
 * What each foot is carrying, live.
 *
 * The decomposition holds a sample back until the next foot has landed, so this
 * trails real time by about half a second. That is deliberate: it is the same
 * curve the report will show, rather than a provisional one that gets revised.
 */
function LiveFeet({ session }: { session: SessionLive }) {
  const feet = session.feet;
  if (feet.quality === "unusable") {
    return (
      <div className="prod-empty">
        <strong>Left / right load is not available.</strong>
        <div className="muted" style={{ marginTop: 6, fontSize: 13 }}>
          {feet.reason || "Waiting for enough walking to tell the two feet apart."}
        </div>
      </div>
    );
  }
  return (
    <div>
      {feet.quality === "fair" && (
        <div className="muted" style={{ fontSize: 12.5, marginBottom: 8 }}>
          {feet.reason} — read the shape, not the exact numbers.
        </div>
      )}
      <FootForceChart
        points={feet.samples}
        bodyWeightKg={feet.body_weight_kg}
        seconds={10}
        height={190}
      />
      <p className="muted" style={{ fontSize: 12, marginTop: 10 }}>
        Estimated from one deck, not two force plates. A break in a line is a
        moment the console could not resolve, not a moment the foot was unloaded.
      </p>
    </div>
  );
}

export function PumpStrip({ snapshot, bws, send }: {
  snapshot: Snapshot;
  bws: number;
  send: (path: string, body?: object) => Promise<unknown>;
}) {
  const b = snapshot.bws;
  const [busy, setBusy] = useState(false);
  if (!b?.available) return null;
  const fault = b.state === "fault";
  const silent = !fault && b.pressure_silent_s != null;
  if (!fault && !silent) return null;
  const canResume = bws > 0 && !!b.mapping && b.mapping.quality.ok;
  const boardUp = snapshot.link?.state === "streaming";

  const run = async (...steps: [string, object?][]) => {
    setBusy(true);
    try {
      for (const [path, body] of steps) {
        // send() reports a refusal on screen and resolves undefined; stop there.
        const ok = await send(path, body).then((r) => r !== undefined);
        if (!ok) break;
      }
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="prod-error" role="alert"
         style={{ margin: "10px 16px 0", display: "flex", gap: 12, alignItems: "center", flexWrap: "wrap" }}>
      <div style={{ flex: "1 1 320px" }}>
        {fault ? (
          <><strong>The pump stopped.</strong> {b.fault} The session is still recording.</>
        ) : (
          <><strong>No pressure readings for {Math.round(b.pressure_silent_s ?? 0)} s.</strong>{" "}
            The pump is held at {b.power_percent}% until they return.</>
        )}
        {fault && !boardUp && (
          <span className="muted"> Waiting for the board — reconnect its USB-C if it does not come back.</span>
        )}
      </div>
      {fault && canResume && (
        <button className="prod-btn primary" disabled={busy || !boardUp}
                onClick={() => void run(["/api/bws/rearm"], ["/api/bws/offload", { percent: bws }])}>
          Clear and hold {bws}% again
        </button>
      )}
      {fault && (
        <button className="prod-btn" disabled={busy} onClick={() => void run(["/api/bws/rearm"])}>
          Clear and re-arm
        </button>
      )}
      {silent && b.power_percent > 0 && (
        <button className="prod-btn danger" disabled={busy} onClick={() => void run(["/api/bws/vent"])}>
          Pump off
        </button>
      )}
    </div>
  );
}

/**
 * The test screen's belt controls: speed, pause and the band's readings.
 *
 * A test needs nothing else from the Operation page: the offload was set in
 * the wizard and changing it mid-test only splits the recording, and a test
 * has no countdown or pain and effort scores.
 */
export function TestBeltBar({ snapshot, send, maxKph }: {
  snapshot: Snapshot;
  send: (path: string, body?: object) => Promise<unknown>;
  /** A test's own ceiling, below the machine's. */
  maxKph?: number;
}) {
  const t = snapshot.treadmill;
  const [busy, setBusy] = useState(false);
  const run = async (path: string, body?: object) => {
    setBusy(true);
    try { await send(path, body); } finally { setBusy(false); }
  };
  const speed = t.target_speed_kph ?? t.reported_speed_kph ?? null;
  const hr = vitalView(snapshot.band, "heart_rate");
  const spo2 = vitalView(snapshot.band, "spo2");
  const band = !!snapshot.band?.available && !!snapshot.band.registered;
  return (
    <div className="test-belt" role="group" aria-label="Belt">
      <span className="op-ring-l">Speed</span>
      <span className="prod-stepper">
        <button aria-label="Slower" disabled={!t.can_change_speed || busy}
                onClick={() => void run("/api/treadmill/speed", { steps: -1 })}>‹</button>
        <span className="val">{speed === null ? "—" : fmtNum(speed, 1)}</span>
        <button aria-label="Faster"
                disabled={!t.can_change_speed || busy || (maxKph !== undefined && speed !== null && speed >= maxKph - 0.05)}
                onClick={() => void run("/api/treadmill/speed", { steps: 1 })}>›</button>
      </span>
      <span className="muted">km/h{maxKph !== undefined ? ` · max ${maxKph}` : ""}</span>
      {t.connected && (t.running ? (
        <button className="prod-btn" disabled={!t.can_stop || busy}
                onClick={() => void run("/api/treadmill/stop")}>Pause belt</button>
      ) : (
        <button className="prod-btn primary" disabled={!t.can_start || busy}
                onClick={() => void run("/api/treadmill/start")}>Start belt</button>
      ))}
      {band && (
        <span className="test-vitals">
          <span>♥ <strong>{hr.value}</strong> <small className="muted">{hr.tone === "live" ? "bpm" : hr.unit}</small></span>
          <span>SpO₂ <strong>{spo2.value}</strong> <small className="muted">{spo2.tone === "live" ? "%" : spo2.unit}</small></span>
        </span>
      )}
    </div>
  );
}
