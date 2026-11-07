import { useCallback, useState } from "react";
import EngineeringConsole from "../App";
import { postJson } from "../api";
import { VirtualKeyboard, isTouchDevice } from "../components/VirtualKeyboard";
import type { Snapshot } from "../types";
import { useSocket } from "../useSocket";
import { ArchiveScreen } from "./ArchiveScreen";
import { HomeScreen, type Patient } from "./HomeScreen";
import { LandingScreen, actionFor, type Destination } from "./LandingScreen";
import { PatientsScreen } from "./PatientsScreen";
import { WHO_CAN, can, type Action } from "./permissions";
import { LockScreen, type Staff } from "./LockScreen";
import { PatientScreen } from "./PatientScreen";
import { SessionDetail } from "./SessionDetail";
import { ReportScreen } from "./ReportScreen";
import { SessionScreen } from "./SessionScreen";
import { StaffScreen } from "./StaffScreen";
import { TopBar, subsystems } from "./parts";
import { Wizard, type WizardResult } from "./Wizard";
import "./theme.css";

/**
 * The production console.
 *
 * One screen at a time, in the order a session actually happens: pick a way in,
 * work through the checks, walk, read the report. The engineering console we
 * built first is still here behind a technician-only door — it is how the
 * machine gets calibrated and diagnosed, and it stays the fallback while this
 * is new.
 *
 * There are two ways in, and they differ in exactly one thing: what survives
 * the session. Signing in gets the patient record and the history that comes
 * with it. The quick start gets a name and a session, and keeps nothing else.
 * Neither affects a single measurement — the deck does not know who is signed
 * in — so the choice is about records, not about care, and both paths run the
 * same safety checklist before the belt can move.
 */

type Screen =
  | { at: "landing" }
  /** Signing in, and where to go once somebody has. */
  | { at: "lock"; next: Destination | null }
  | { at: "home" }
  | { at: "archive" }
  | { at: "patients" }
  /** The quick path: a name, the same checks, no record. */
  | { at: "quick" }
  | { at: "patient"; id: string }
  | { at: "session-detail"; id: string; from: string }
  | { at: "wizard"; patient: Patient | null }
  | { at: "session" }
  | { at: "report"; id: string }
  | { at: "staff" }
  /** Where "back" goes, because the service console is reached from both. */
  | { at: "service"; from: "landing" | "home" };

export default function ProductionApp() {
  const [snapshot, setSnapshot] = useState<Snapshot | null>(null);
  const [staff, setStaff] = useState<Staff | null>(null);
  const [screen, setScreen] = useState<Screen>({ at: "landing" });
  const onMessage = useCallback((s: Snapshot) => setSnapshot(s), []);
  const socket = useSocket<Snapshot>("/ws/live", onMessage);

  // Stopping the belt must work from anywhere, including the lock screen.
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
  const resumable = !["session", "service", "staff", "session-detail", "report"]
    .includes(screen.at);
  // A quick session has nobody signed in, so "is anyone signed in" cannot be
  // the test for whether to resume: the running session itself is.
  if (snapshot?.session && resumable) {
    setScreen({ at: "session" });
  }

  // Every screen that shows a patient needs a name against it. Checking here
  // rather than at each of the half-dozen places that navigate: the report's
  // Done button, the service console's Back, a stale screen after a reload --
  // each of those used to land on the patient list with nobody signed in, and
  // fixing them one at a time just moves the hole around.
  //
  // The quick path stays open: it creates no record, reads nothing back, and
  // ends on a report of the session the person in front of the machine has
  // just run.
  // Starting a session, changing a record and reaching calibration need a name
  // against them. Reading a patient's history does not: it changes nothing, and
  // a PIN between a therapist and "how did she do last week?" is a PIN they
  // will work around.
  const NEEDS: Partial<Record<Screen["at"], Action>> = {
    home: "run-sessions",
    wizard: "run-sessions",
    staff: "manage-staff",
    service: "treadmill-settings",
  };
  const needed = NEEDS[screen.at];
  if (needed !== undefined && !staff) {
    return (
      <div className="prod">
        <TopBar snapshot={snapshot} />
        <div className="prod-body">
          <LockScreen
            onSignedIn={setStaff}
            need={needed}
            onCancel={() => setScreen({ at: "landing" })}
            onStopEverything={stopBelt}
          />
        </div>
      </div>
    );
  }

  // Signed in, but this is somebody else's job. Say so, rather than bouncing
  // them to a sign-in screen they have already used.
  if (needed !== undefined && !can(staff, needed)) {
    return (
      <div className="prod">
        <TopBar snapshot={snapshot} right={
          <button className="prod-btn ghost" onClick={() => setScreen({ at: "landing" })}>
            ⌂ Home
          </button>
        } />
        <div className="prod-body">
          <div className="prod-empty">
            <strong>Not for your role.</strong>
            <div className="muted" style={{ marginTop: 6, fontSize: 13 }}>
              {WHO_CAN[needed]} You are signed in as {staff?.name} ({staff?.role}).
            </div>
          </div>
        </div>
      </div>
    );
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
          }} onClick={() => setScreen(screen.at === "service" && screen.from === "landing"
            ? { at: "landing" } : { at: "home" })}>
            ← Back to the console
          </button>
        </div>
        <EngineeringConsole />
      </div>
    );
  }

  /**
   * Where somebody lands when they sign in without having asked for anywhere.
   *
   * It used to be the session screen for everyone, which met a technician with
   * "Not for your role" the moment they typed their PIN -- a correct refusal
   * in the wrong place.
   */
  const landingFor = (who: Staff): Screen => {
    if (can(who, "run-sessions")) return { at: "home" };
    if (can(who, "treadmill-settings")) return { at: "service", from: "landing" };
    return { at: "landing" };
  };

  /** Where a tile goes, and whether it stops for a PIN on the way. */
  const goTo = (where: Destination, who = staff) => {
    // Reading the records changes nothing, so both ways of reading them -- by
    // person, or by session -- are open.
    if (where === "patients") return setScreen({ at: "patients" });
    if (where === "archive") return setScreen({ at: "archive" });
    // Everything else is: starting a session, editing a record, and above all
    // the service console, which holds calibration -- and calibration is every
    // weight this machine reports. The quick start is the other open path, and
    // it creates no record and reads nothing back.
    if (!who) return setScreen({ at: "lock", next: where });
    if (where === "new-session") return setScreen({ at: "home" });
    if (where === "treadmill" || where === "service") {
      return setScreen({ at: "service", from: "landing" });
    }
    return setScreen({ at: "home" });
  };

  const tools = screen.at !== "session" ? (
    <>
      {can(staff, "manage-staff") && (
        <button className="prod-btn ghost" onClick={() => setScreen({ at: "staff" })}>Staff</button>
      )}
      {can(staff, "treadmill-settings") && (
        <button className="prod-btn ghost"
          onClick={() => setScreen({ at: "service", from: "home" })}>Service</button>
      )}
    </>
  ) : null;

  return (
    <div className="prod">
      <TopBar snapshot={snapshot} right={
        <div style={{ display: "flex", gap: 10, alignItems: "center" }}>
          {!["landing", "session", "wizard", "quick"].includes(screen.at) && (
            <button className="prod-btn ghost" onClick={() => setScreen({ at: "landing" })}>
              ⌂ Home
            </button>
          )}
          {tools}
          {staff && screen.at !== "session" && (
            <button className="prod-btn ghost" onClick={() => { setStaff(null); setScreen({ at: "landing" }); }}>
              {staff.name} · Sign out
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
            staff={staff}
            onGo={goTo}
            onQuickStart={() => setScreen({ at: "quick" })}
            onSignIn={() => setScreen({ at: "lock", next: null })}
            onSignOut={() => setStaff(null)}
            onStopEverything={stopBelt}
          />
        )}

        {screen.at === "lock" && (
          <LockScreen
            onSignedIn={(who) => {
              setStaff(who);
              if (screen.next) goTo(screen.next, who);
              else setScreen(landingFor(who));
            }}
            need={screen.next ? actionFor(screen.next) : undefined}
            onCancel={() => setScreen({ at: "landing" })}
            onStopEverything={stopBelt}
          />
        )}

        {screen.at === "patients" && (
          <PatientsScreen
            onOpen={(p) => setScreen({ at: "patient", id: p.id })}
            onBack={() => setScreen({ at: "landing" })}
          />
        )}

        {screen.at === "archive" && (
          <ArchiveScreen
            onOpen={(id) => setScreen({ at: "session-detail", id, from: "" })}
            onBack={() => setScreen({ at: "landing" })}
          />
        )}

        {screen.at === "quick" && snapshot && (
          <Wizard
            snapshot={snapshot}
            staff={null}
            patient={null}
            quick
            onCancel={() => setScreen({ at: "landing" })}
            onStart={(r) => void startSession(r, setScreen)}
          />
        )}

        {screen.at === "home" && (
          <HomeScreen
            onNewPatient={() => setScreen({ at: "wizard", patient: null })}
            onPickPatient={(p) => setScreen({ at: "patient", id: p.id })}
            onManageStaff={can(staff, "manage-staff")
              ? () => setScreen({ at: "staff" }) : undefined}
            onService={can(staff, "treadmill-settings")
              ? () => setScreen({ at: "service", from: "home" }) : undefined}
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
                                                : { at: "archive" })}
          />
        )}

        {screen.at === "wizard" && snapshot && staff && (
          <Wizard
            snapshot={snapshot}
            staff={staff}
            patient={screen.patient}
            onCancel={() => setScreen({ at: "home" })}
            onStart={(r) => void startSession(r, setScreen)}
          />
        )}

        {screen.at === "session" && snapshot?.session && (
          <SessionScreen
            snapshot={snapshot}
            session={snapshot.session}
            onFinished={(id) => setScreen({ at: "report", id })}
          />
        )}

        {screen.at === "session" && !snapshot?.session && (
          <div className="prod-empty">
            No session is running.{" "}
            <button className="prod-btn" onClick={() => setScreen({ at: "home" })}>Back to home</button>
          </div>
        )}

        {screen.at === "staff" && staff && (
          <StaffScreen me={staff} onDone={() => setScreen({ at: "home" })} />
        )}

        {screen.at === "report" && (
          <ReportScreen id={screen.id}
            onDone={() => setScreen(staff ? { at: "home" } : { at: "landing" })} />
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
    // Started without belt control when no treadmill is connected: the load
    // cells and gait still record, which is most of the value.
    without_treadmill: true,
  });
  setScreen({ at: "session" });
}
