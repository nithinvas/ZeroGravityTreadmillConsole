import type { Snapshot } from "../types";
import { Icon, type IconName } from "./Icon";
import { readiness } from "./parts";

/**
 * Where the console sits when nobody is using it.
 *
 * Everything a therapist does starts here with one tap: a session, an
 * assessment, the patient records, or the quick START for a walk-in who should
 * not get a record. Nothing asks who you are. The one lock is the gear:
 * treadmill settings hold calibration, which is every weight this machine
 * reports, so they ask for the machine's settings PIN.
 */

export type Destination = "new-session" | "assessments" | "games" | "patients" | "treadmill";

interface Tile {
  id: Destination;
  title: string;
  sub: string;
  icon: IconName;
}

const TILES: Tile[] = [
  { id: "new-session", title: "New Session", sub: "Register or pick a patient", icon: "plus" },
  { id: "assessments", title: "Assessments", sub: "COP walk · comfortable speed", icon: "spark" },
  { id: "games", title: "Games", sub: "Balance boat · Star reach", icon: "boat" },
  { id: "patients", title: "Patients", sub: "Records, history and progress", icon: "person" },
];

export function LandingScreen({ snapshot, onGo, onQuickStart, onStopEverything }: {
  snapshot: Snapshot | null;
  onGo: (where: Destination) => void;
  onQuickStart: () => void;
  onStopEverything: () => void;
}) {
  const state = readiness(snapshot);
  const blocked = state?.severity === "bad";

  return (
    <div className="prod-landing">
      <div className="prod-landing-tiles">
        {TILES.map((t) => (
          <button key={t.id} className="prod-tile" onClick={() => onGo(t.id)}>
            <span className="prod-tile-icon" aria-hidden="true"><Icon name={t.icon} size={34} /></span>
            <span className="prod-tile-text">
              <strong>{t.title}</strong>
              <small>{t.sub}</small>
            </span>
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
          aria-label="Stop the treadmill" onClick={onStopEverything}><Icon name="power" size={20} /></button>

        <button className="prod-btn primary prod-landing-start" disabled={blocked}
          onClick={onQuickStart}>
          START
          <small>{blocked ? "Not ready" : "Quick session, no record kept"}</small>
        </button>

        <button className="prod-icon-btn" title="Treadmill settings (PIN)"
          aria-label="Treadmill settings" onClick={() => onGo("treadmill")}>
          <Icon name="settings" size={22} />
        </button>
      </div>
    </div>
  );
}
