import type { Snapshot } from "../types";
import { Icon, type IconName } from "./Icon";
import type { Staff } from "./LockScreen";
import { initials, readiness } from "./parts";
import { WHO_CAN, can, type Action } from "./permissions";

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
  icon: IconName;
  /** Tiles that reach patient records ask who is looking first. */
  needsSignIn: boolean;
  /** What a signed-in person's role has to allow. Absent means anyone. */
  needs?: Action;
  /** Drawn as a big tile. Treadmill Settings is the gear beside START instead. */
  tile: boolean;
}

const TILES: Tile[] = [
  { id: "new-session", title: "New Session", sub: "Register or pick a patient",
    icon: "plus", needsSignIn: true, needs: "run-sessions", tile: true },
  // The same records the Patients tile reads, arranged by session rather than
  // by person. Gating one and not the other would be arbitrary.
  { id: "archive", title: "Archive", sub: "Every session this machine has run",
    icon: "archive", needsSignIn: false, tile: true },
  // Reading a patient's history is not the same as acting on the machine, and
  // a therapist looking up "how did she do last week?" between patients should
  // not have to stop and type a PIN. Nothing here changes anything.
  { id: "patients", title: "Patients", sub: "Records, history and progress",
    icon: "person", needsSignIn: false, tile: true },
  // Everything behind this changes how the machine behaves or what it
  // measures -- calibration above all -- so it asks for a PIN like starting a
  // session does. "Connect the belt over Bluetooth" named one thing in there
  // and hid the rest.
  { id: "treadmill", title: "Treadmill Settings",
    sub: "Calibration, belt pairing, deck height and diagnostics",
    icon: "settings", needsSignIn: true, needs: "treadmill-settings", tile: false },
];

/**
 * The three big tiles, left to right. A therapist's day is these three:
 * start a session, look someone up, look a session up. Treadmill Settings --
 * calibration, pairing, diagnostics -- is a technician's door, so it is the
 * gear in the bottom row instead of a quarter of the screen.
 */
const TILE_ORDER: Destination[] = ["new-session", "patients", "archive"];

/** Whether reaching `where` means saying who you are first. */
export function needsSignIn(where: Destination): boolean {
  return TILES.find((t) => t.id === where)?.needsSignIn ?? true;
}

/** Which job `where` belongs to, so the sign-in screen can offer only those. */
export function actionFor(where: Destination): Action | undefined {
  if (where === "service") return "treadmill-settings";
  return TILES.find((t) => t.id === where)?.needs;
}

export function LandingScreen({ snapshot, staff, onGo, onQuickStart, onSignIn, onSignOut,
  onStopEverything }: {
  snapshot: Snapshot | null;
  /** Who is signed in, if anyone. Null is the normal state here. */
  staff: Staff | null;
  onGo: (where: Destination) => void;
  onQuickStart: () => void;
  onSignIn: () => void;
  onSignOut: () => void;
  onStopEverything: () => void;
}) {
  const state = readiness(snapshot);
  const blocked = state?.severity === "bad";
  const settingsBarred = staff !== null && !can(staff, "treadmill-settings");

  return (
    <div className="prod-landing">
      <div className="prod-landing-tiles">
        {TILE_ORDER.map((id) => TILES.find((t) => t.id === id)!).map((t) => {
          // Signed in but the wrong job for it: say whose job it is rather than
          // letting somebody tap a tile that will only refuse them.
          const barred = staff !== null && t.needs !== undefined && !can(staff, t.needs);
          return (
            <button key={t.id} className={`prod-tile${barred ? " barred" : ""}`}
              disabled={barred} onClick={() => onGo(t.id)}>
              <span className="prod-tile-icon" aria-hidden="true"><Icon name={t.icon} size={34} /></span>
              <span className="prod-tile-text">
                <strong>{t.title}</strong>
                <small>{barred && t.needs ? WHO_CAN[t.needs] : t.sub}</small>
              </span>
              {t.needsSignIn && !staff && <span className="prod-tile-lock">Sign in</span>}
            </button>
          );
        })}
      </div>

      {state && (
        <div className={`prod-landing-state ${state.severity}`} role="status">
          <strong>{state.what}</strong>
          {state.todo && <span>{state.todo}</span>}
        </div>
      )}

      <div className="prod-landing-foot">
        <button className="prod-icon-btn danger" title="Stop the treadmill"
          aria-label="Stop the treadmill" onClick={onStopEverything}><Icon name="power" size={20} /></button>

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

        <button className="prod-icon-btn" title={settingsBarred ? WHO_CAN["treadmill-settings"] : "Treadmill settings"}
          aria-label="Treadmill settings" disabled={settingsBarred} onClick={() => onGo("treadmill")}>
          <Icon name="settings" size={22} />
        </button>
      </div>
    </div>
  );
}
