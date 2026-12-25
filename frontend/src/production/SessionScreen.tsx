import { useEffect, useState } from "react";
import { postJson } from "../api";
import { fmtDuration } from "../format";
import { WeightBearingPanel } from "./components/WeightBearingPanel";
import { GaitPanel } from "./GaitPanel";
import { OperationPanel } from "./OperationPanel";
import { SessionControls } from "./SessionControls";
import { BeltDock } from "./BeltDock";
import { CopTestPanel } from "./cop/CopTestPanel";
import { PaceTestPanel } from "./PaceTestPanel";
import { GamePanel } from "./games/GamePanel";
import { gameName } from "./games/games";
import { BandBanner } from "./band";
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
  const isGame = session.details.kind === "game";
  const test = isGame ? gameName(session.details.game) ?? "Game" : testName(session.details.kind);
  // Therapy: two tabs, Session and Gait analysis, under one control bar.
  const [tab, setTab] = useState<"session" | "gait" | "cop">(test ? "cop" : "session");
  const [error, setError] = useState<string | null>(null);
  const [stopping, setStopping] = useState(false);
  // Once the speed test has its result, Cancel is gone: a found result is only ever saved.
  const [paceFound, setPaceFound] = useState(false);
  const g = session.gait;
  // Read from the session rather than from how this screen was opened. Resuming
  // a session -- after a reload, or because it was started from somewhere else
  // -- used to reset the header to 0% while the saved report said 40%.
  const bws = session.condition.bws_percent ?? 0;
  const t = snapshot.treadmill;

  const send = (path: string, body?: object) =>
    postJson(path, body ?? {}).catch((e) => setError((e as Error).message));


  // Cancelling throws the session or test away, so it takes a second tap within a few seconds.
  const [confirmCancel, setConfirmCancel] = useState(false);
  useEffect(() => {
    if (!confirmCancel) return;
    const timer = setTimeout(() => setConfirmCancel(false), 6000);
    return () => clearTimeout(timer);
  }, [confirmCancel]);
  const cancelSession = async () => {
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
    <div className="sess">
      <div className="prod-session-top">
        <div>
          <strong>{session.details.patient_name || session.details.patient_id}</strong>
          <div className="muted mono" style={{ fontSize: 12 }}>
            {test ? `${test} · ` : ""}{session.details.patient_id}
          </div>
        </div>
        <div className="mono sess-clock">
          {fmtDuration(session.elapsed_s)}
        </div>
        <div className="muted" style={{ fontSize: 12 }}>
          {bws}% BWS · {session.condition.speed_kph === null ? "belt stopped" : `${session.condition.speed_kph} km/h`}
        </div>
        {test && !paceFound && (
          // A test's Cancel is kept well away from End test and save: on 12 Dec two
          // finished tests were thrown away by a tap meant for End.
          <button className={`prod-btn ghost prod-cancel${confirmCancel ? " confirm" : ""}`}
                  disabled={stopping} onClick={() => void cancelSession()}>
            {confirmCancel ? `Tap again to throw this ${isGame ? "game" : "test"} away`
              : isGame ? "Cancel game" : "Cancel test"}
          </button>
        )}
        {!test && (
          // Beside End session and save, as asked for, but grey and two taps:
          // the second tap is what keeps a slip from discarding a session.
          <button className={`prod-btn ghost prod-cancel${confirmCancel ? " confirm" : ""}`}
                  style={{ marginLeft: "auto" }} disabled={stopping} onClick={() => void cancelSession()}>
            {confirmCancel ? "Tap again to discard (not saved)" : "Cancel session"}
          </button>
        )}
        <button className="prod-btn danger" style={test ? { marginLeft: "auto" } : undefined}
                disabled={stopping} onClick={endSession}>
          {stopping ? "Saving…" : isGame ? "End game and save" : test ? "End test and save" : "End session and save"}
        </button>
        {/* STOP BELT is in the dock at the bottom, nearest the walker. */}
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

      {!test && <div className="prod-tabs sess-tabs">
        <button className={`prod-tab${tab === "session" ? " on" : ""}`} onClick={() => setTab("session")}>
          Session
        </button>
        <button className={`prod-tab${tab === "gait" ? " on" : ""}`} onClick={() => setTab("gait")}>
          Gait analysis
        </button>
        {/* Only when steps are not being counted, and why. */}
        {g.prompt && <span className="muted sess-prompt">{g.prompt}</span>}
        {/* The therapist's controls, offload and incline, on the tab row. */}
        <SessionControls snapshot={snapshot} session={session} send={send} />
      </div>}

      {error && <div className="prod-error" role="alert" style={{ margin: "8px 16px 0" }}>{error}</div>}

      {/* Everything between the bars takes the rest of the screen. */}
      <div className="sess-main">
        {tab === "session" && (
          <div className="sess-tab">
            <OperationPanel snapshot={snapshot} session={session} send={send} />
            {/* A surgeon's limit makes per-leg load a safety reading: here, where it cannot be missed. */}
            {session.weight_bearing.limit_kg !== null && <WeightBearingPanel wb={session.weight_bearing} compact />}
          </div>
        )}

        {tab === "gait" && <GaitPanel session={session} />}

        {isGame && <GamePanel snapshot={snapshot} session={session} />}

        {tab === "cop" && !isGame && (
          <div className="sess-test">
            {session.details.kind === "pace-test" ? <PaceTestPanel onFound={setPaceFound} /> : (
              <CopTestPanel sessionId={session.id}
                file={(name) => `/api/sessions/${encodeURIComponent(session.id)}/files/${name}`} />
            )}
          </div>
        )}
      </div>

      {/* The walker's controls: big, at the bottom, the same on every session screen. */}
      <BeltDock snapshot={snapshot} send={send} presets={!test} vitals={!!test}
        maxKph={session.details.kind === "pace-test" ? PACE_LIMIT_KPH : undefined} />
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
/** The tests' belt controls: the same dock as therapy, without the presets. */
export function TestBeltBar({ snapshot, send, maxKph }: {
  snapshot: Snapshot;
  send: (path: string, body?: object) => Promise<unknown>;
  /** A test's own ceiling, below the machine's. */
  maxKph?: number;
}) {
  return <BeltDock snapshot={snapshot} send={send} maxKph={maxKph} vitals />;
}
