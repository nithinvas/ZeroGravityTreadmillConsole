import { useCallback, useState } from "react";
import EngineeringConsole from "../App";
import { postJson } from "../api";
import { VirtualKeyboard, isTouchDevice } from "../components/VirtualKeyboard";
import type { Snapshot } from "../types";
import { useSocket } from "../useSocket";
import { ArchiveScreen } from "./ArchiveScreen";
import { AssessmentsScreen, type CancelledTest, type SessionKind } from "./assessments";
import { HomeScreen, type Patient } from "./HomeScreen";
import { LandingScreen, type Destination } from "./LandingScreen";
import { GamesScreen } from "./games/GamesScreen";
import type { GameSettings } from "./games/games";
import { PatientsScreen } from "./PatientsScreen";
import { PatientScreen } from "./PatientScreen";
import { SessionDetail } from "./SessionDetail";
import { ReportScreen } from "./ReportScreen";
import { SessionScreen } from "./SessionScreen";
import { SettingsPinScreen } from "./SettingsPin";
import { TopBar, subsystems } from "./parts";
import { Wizard, type WizardResult } from "./Wizard";
import "./theme.css";

/**
 * The production console.
 *
 * One screen at a time, in the order a session actually happens: pick a way in,
 * work through the checks, walk, read the report. The engineering console we
 * built first is still here behind the settings PIN — it is how the machine
 * gets calibrated and diagnosed.
 *
 * Nobody signs in. There are two ways to walk, and they differ in exactly one
 * thing: what survives the session. New Session keeps a patient record and its
 * history; the quick START keeps a name and a session and nothing else. Both
 * run the same safety checklist before the belt can move.
 */

type Screen =
  | { at: "landing" }
  /** The settings PIN, on the way into the service console. */
  | { at: "settings-pin" }
  | { at: "home" }
  /** Sessions run with the quick START, reached from Patients. */
  | { at: "quick-sessions" }
  | { at: "assessments"; cancelled?: CancelledTest }
  | { at: "games" }
  | { at: "patients" }
  /** The quick path: a name, the same checks, no record. */
  | { at: "quick" }
  | { at: "patient"; id: string }
  | { at: "session-detail"; id: string; from: string }
  | { at: "wizard"; patient: Patient | null; kind?: SessionKind; game?: GameSettings }
  | { at: "session" }
  | { at: "report"; id: string }
  | { at: "service" };

export default function ProductionApp() {
  const [snapshot, setSnapshot] = useState<Snapshot | null>(null);
  const [screen, setScreen] = useState<Screen>({ at: "landing" });
  /** The session just cancelled: a late live update still carrying it is not resumed. */
  const [cancelledId, setCancelledId] = useState<string | null>(null);
  const onMessage = useCallback((s: Snapshot) => setSnapshot(s), []);
  const socket = useSocket<Snapshot>("/ws/live", onMessage);

  // Stopping the belt must work from anywhere, including the PIN screen.
  const stopBelt = () => void postJson("/api/treadmill/stop").catch(() => undefined);

  // A session already running when the screen loads — after a reload, or a
  // browser that was restarted mid-session — must be picked up, not lost.
  //
  // The report is excluded deliberately. Ending a session and showing its
  // report happens faster than the next live snapshot arrives, so for a moment
  // the snapshot still carries the session that just finished. Without this the
  // therapist was thrown off the report they had just earned, onto the session
  // screen, and then — once the snapshot caught up — onto "No session is
  // running" with a single button back to the home screen. The report was
  // generated, stored and then never shown.
  const resumable = !["session", "service", "settings-pin", "session-detail", "report"]
    .includes(screen.at);
  // Cancelling a test is faster than the next live update, which can still
  // carry the session just cancelled: that one is not picked up again.
  const justCancelled = !!snapshot?.session && snapshot.session.id === cancelledId;
  if (snapshot?.session && resumable && !justCancelled) {
    setScreen({ at: "session" });
  }

  if (screen.at === "service") {
    return (
      <div style={{ position: "fixed", inset: 0, overflow: "auto" }}>
        <div style={{
          display: "flex", alignItems: "center", gap: 14, padding: "8px 16px",
          background: "#111820", borderBottom: "1px solid #1f2c38", color: "#e8f0f7",
          font: "14px system-ui",
        }}>
          <strong>Service console</strong>
          <span style={{ color: "#7e8fa0", fontSize: 12.5 }}>
            Calibration, diagnostics and the raw signal. Everything here affects every measurement.
          </span>
          {/* The subsystem dots live here rather than on the clinical screens:
              three of them report hardware that is not wired yet, and a
              therapist cannot act on any of them. */}
          {snapshot && (
            <span style={{ display: "flex", gap: 14, fontSize: 11.5, color: "#7e8fa0" }}>
              {subsystems(snapshot).map((x) => (
                <span key={x.name} style={{ display: "inline-flex", alignItems: "center", gap: 5 }}>
                  <i style={{
                    width: 6, height: 6, borderRadius: "50%", display: "inline-block",
                    background: x.state === "ok" ? "#19e5a5"
                      : x.state === "warn" ? "#f5b74e"
                      : x.state === "bad" ? "#ff6378" : "#44566b",
                  }} />
                  {x.name}
                </span>
              ))}
              <span>v{snapshot.app.version}
                {snapshot.link.device.bcd_device ? ` · fw ${snapshot.link.device.bcd_device}` : ""}</span>
            </span>
          )}
          <button style={{
            marginLeft: "auto", background: "#19e5a5", border: "none", color: "#062018",
            borderRadius: 8, padding: "8px 16px", fontWeight: 700, cursor: "pointer",
          }} onClick={() => setScreen({ at: "landing" })}>
            ← Back to the console
          </button>
        </div>
        <EngineeringConsole />
      </div>
    );
  }

  /**
   * Where a tile goes. Only Settings asks for anything: its PIN. Sessions,
   * assessments and the patient records are open to whoever is at the machine.
   */
  const goTo = (where: Destination) => {
    if (where === "patients") return setScreen({ at: "patients" });
    if (where === "new-session") return setScreen({ at: "home" });
    if (where === "assessments") return setScreen({ at: "assessments" });
    if (where === "games") return setScreen({ at: "games" });
    return setScreen({ at: "settings-pin" });
  };

  return (
    <div className="prod">
      <TopBar snapshot={snapshot} right={
        <div style={{ display: "flex", gap: 10, alignItems: "center" }}>
          {!["landing", "session", "wizard", "quick"].includes(screen.at) && (
            <button className="prod-btn ghost" onClick={() => setScreen({ at: "landing" })}>
              ⌂ Home
            </button>
          )}
        </div>
      } />

      {/* The kiosk has no desktop and so no system keyboard. Patient names are
          typed here or nowhere. */}
      <VirtualKeyboard enabled={isTouchDevice()} />

      <div className="prod-body">
        {socket !== "open" && (
          <div className="prod-error" style={{ margin: 18 }}>
            No live connection to the console. Values are not updating.
          </div>
        )}

        {screen.at === "landing" && (
          <LandingScreen
            snapshot={snapshot}
            onGo={goTo}
            onQuickStart={() => setScreen({ at: "quick" })}
            onStopEverything={stopBelt}
          />
        )}

        {screen.at === "settings-pin" && (
          <SettingsPinScreen
            onUnlocked={() => setScreen({ at: "service" })}
            onCancel={() => setScreen({ at: "landing" })}
            onStopEverything={stopBelt}
          />
        )}

        {screen.at === "patients" && (
          <PatientsScreen
            onOpen={(p) => setScreen({ at: "patient", id: p.id })}
            onBack={() => setScreen({ at: "landing" })}
            onQuickSessions={() => setScreen({ at: "quick-sessions" })}
          />
        )}

        {screen.at === "quick-sessions" && (
          <ArchiveScreen
            onOpen={(id) => setScreen({ at: "session-detail", id, from: "" })}
            onBack={() => setScreen({ at: "patients" })}
          />
        )}

        {screen.at === "assessments" && (
          <AssessmentsScreen
            cancelled={screen.cancelled ?? null}
            onRun={(kind, patient) => setScreen({ at: "wizard", patient, kind })}
            onBack={() => setScreen({ at: "landing" })}
          />
        )}

        {screen.at === "games" && (
          <GamesScreen
            onRun={(game, patient) => setScreen({ at: "wizard", patient, kind: "game", game })}
            onBack={() => setScreen({ at: "landing" })}
          />
        )}

        {screen.at === "quick" && snapshot && (
          <div className="prod-flow"><Wizard
            snapshot={snapshot}
            patient={null}
            quick
            onCancel={() => setScreen({ at: "landing" })}
            onStart={(r) => startSession(r, setScreen)}
          /></div>
        )}

        {screen.at === "home" && (
          <HomeScreen
            onNewPatient={() => setScreen({ at: "wizard", patient: null })}
            onPickPatient={(p) => setScreen({ at: "patient", id: p.id })}
          />
        )}

        {screen.at === "patient" && (
          <PatientScreen
            patientId={screen.id}
            onStart={(p) => setScreen({ at: "wizard", patient: p })}
            onOpenSession={(id) => setScreen({ at: "session-detail", id, from: screen.id })}
            onBack={() => setScreen({ at: "patients" })}
          />
        )}

        {screen.at === "session-detail" && (
          <SessionDetail
            id={screen.id}
            onBack={() => setScreen(screen.from ? { at: "patient", id: screen.from }
                                                : { at: "quick-sessions" })}
          />
        )}

        {screen.at === "wizard" && snapshot && (
          <div className="prod-flow"><Wizard
            snapshot={snapshot}
            patient={screen.patient}
            kind={screen.kind}
            game={screen.game}
            onCancel={() => setScreen(screen.kind === "game" ? { at: "games" }
              : screen.kind && screen.kind !== "therapy" ? { at: "assessments" } : { at: "home" })}
            onStart={(r) => startSession(r, setScreen)}
          /></div>
        )}

        {screen.at === "session" && snapshot?.session && (
          <SessionScreen
            snapshot={snapshot}
            session={snapshot.session}
            onFinished={(id) => setScreen({ at: "report", id })}
            onCancelled={(d) => {
              setCancelledId(snapshot.session?.id ?? null);
              // A cancelled therapy session goes back to the start; a cancelled test to the tests.
              if (!d.kind || d.kind === "therapy") { setScreen({ at: "landing" }); return; }
              if (d.kind === "game") { setScreen({ at: "games" }); return; }
              setScreen({ at: "assessments", cancelled: { sessionId: snapshot.session?.id ?? "",
                kind: d.kind ?? "", patientId: d.patient_id, patientName: d.patient_name || d.patient_id } });
            }}
          />
        )}

        {screen.at === "session" && !snapshot?.session && (
          <div className="prod-empty">
            No session is running.{" "}
            <button className="prod-btn" onClick={() => setScreen({ at: "landing" })}>Back to home</button>
          </div>
        )}

        {screen.at === "report" && (
          <ReportScreen id={screen.id}
            onDone={() => setScreen({ at: "landing" })} />
        )}
      </div>
    </div>
  );
}

async function startSession(r: WizardResult, setScreen: (s: Screen) => void) {
  await postJson("/api/sessions", {
    // A quick session has a name and no record behind it, so patient_id is
    // empty — which is also how the archive tells the two apart.
    patient_name: r.patientName || r.patient?.name || "",
    patient_id: r.patient?.id ?? "",
    issue: r.patient?.diagnosis ?? "",
    tester: "",
    body_weight_kg: r.bodyWeightKg,
    bws_percent: r.bwsPercent || null,
    weight_bearing_limit_kg: r.weightBearingLimitKg,
    planned_duration_s: r.plan?.durationMin ? r.plan.durationMin * 60 : null,
    start_speed_kph: r.plan?.startSpeedKph ?? null,
    start_incline_percent: r.plan?.startInclinePct || null,
    baseline_pain: r.plan?.baselinePain ?? null,
    // Only when chosen on the last step. The console refuses a session with
    // no belt control otherwise, and the wizard shows why.
    without_treadmill: r.withoutBelt ?? false,
    kind: r.kind ?? "therapy",
    ...(r.game ? {
      game: r.game.game,
      game_target_right: r.game.targetRight,
      game_level: r.game.level,
      game_duration_s: r.game.durationS,
    } : {}),
  });
  setScreen({ at: "session" });
}
