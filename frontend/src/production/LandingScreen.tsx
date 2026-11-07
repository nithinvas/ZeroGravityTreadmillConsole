import type { Snapshot } from "../types";
import type { Staff } from "./LockScreen";
import { initials, readiness } from "./parts";

/**
 * Where the console sits when nobody is using it.
 *
 * Two ways past this screen, and the difference matters. Signing in gets you
 * the patient record: history, a named therapist on every session, somewhere
 * for the next visit to be compared against. The quick start gets you walking
 * in under a minute with nothing kept but the session itself — for the
 * assessment that was not booked, the demonstration, the patient who is already
 * standing on the deck.
 *
 * Neither is a lesser machine. A quick session measures, records and reports
 * exactly what a signed-in one does; what it does not do is build a record that
 * outlives it. That is the whole of the difference, and the screen says so
 * rather than making a therapist find out afterwards.
 */

export type Destination = "new-session" | "archive" | "patients" | "treadmill" | "service";

interface Tile {
  id: Destination;
  title: string;
  sub: string;
  icon: string;
  /** Tiles that reach patient records ask who is looking first. */
  needsSignIn: boolean;
}

const TILES: Tile[] = [
  { id: "new-session", title: "New Session", sub: "Register or pick a patient",
    icon: "＋", needsSignIn: true },
  // The same records the Patients tile reads, arranged by session rather than
  // by person. Gating one and not the other would be arbitrary.
  { id: "archive", title: "Archive", sub: "Every session this machine has run",
    icon: "▤", needsSignIn: false },
  // Reading a patient's history is not the same as acting on the machine, and
  // a therapist looking up "how did she do last week?" between patients should
  // not have to stop and type a PIN. Nothing here changes anything.
  { id: "patients", title: "Patients", sub: "Records, history and progress",
    icon: "☺", needsSignIn: false },
  // Belt pairing lives in the service console alongside calibration, so this
  // asks for a PIN like the rest. It is not patient data, but it is the screen
  // that can change every measurement the machine makes.
  { id: "treadmill", title: "Treadmill", sub: "Connect the belt over Bluetooth",
    icon: "✸", needsSignIn: true },
];

/** Whether reaching `where` means saying who you are first. */
export function needsSignIn(where: Destination): boolean {
  return TILES.find((t) => t.id === where)?.needsSignIn ?? true;
}

export function LandingScreen({ snapshot, staff, onGo, onQuickStart, onSignIn, onSignOut,
  onService, onStopEverything }: {
  snapshot: Snapshot | null;
  /** Who is signed in, if anyone. Null is the normal state here. */
  staff: Staff | null;
  onGo: (where: Destination) => void;
  onQuickStart: () => void;
  onSignIn: () => void;
  onSignOut: () => void;
  /** The service console. Technician territory, so it signs you in first. */
  onService: () => void;
  onStopEverything: () => void;
}) {
  const state = readiness(snapshot);
  const blocked = state?.severity === "bad";

  return (
    <div className="prod-landing">
      <div className="prod-landing-tiles">
        {TILES.map((t) => (
          <button key={t.id} className="prod-tile" onClick={() => onGo(t.id)}>
            <span className="prod-tile-icon" aria-hidden="true">{t.icon}</span>
            <span className="prod-tile-text">
              <strong>{t.title}</strong>
              <small>{t.sub}</small>
            </span>
            {t.needsSignIn && !staff && <span className="prod-tile-lock">Sign in</span>}
          </button>
        ))}
      </div>

      {state && (
        <div className={`prod-landing-state ${state.severity}`} role="status">
          <strong>{state.what}</strong>
          {state.todo && <span>{state.todo}</span>}
        </div>
      )}

      <div className="prod-landing-foot">
        <button className="prod-icon-btn danger" title="Stop the treadmill"
          aria-label="Stop the treadmill" onClick={onStopEverything}>⏻</button>
        <button className="prod-icon-btn" title="Service console"
          aria-label="Service console" onClick={onService}>⚙</button>

        {staff ? (
          <button className="prod-btn" onClick={onSignOut}>
            <span className="prod-avatar small">{initials(staff.name)}</span>
            {staff.name} — sign out
          </button>
        ) : (
          <button className="prod-btn" onClick={onSignIn}>Sign in</button>
        )}

        <button className="prod-btn primary prod-landing-start" disabled={blocked}
          onClick={onQuickStart}>
          START
          <small>{blocked ? "Not ready" : "Quick session, no record kept"}</small>
        </button>
      </div>
    </div>
  );
}
