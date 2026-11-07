import { useEffect, useState } from "react";
import { getJson, postJson } from "../api";
import { FirstRunSetup } from "./StaffScreen";
import { Keypad, initials } from "./parts";
import { can, type Action, type Role } from "./permissions";

export interface Staff {
  id: string;
  name: string;
  role: Role;
  created_at: string;
}

/**
 * Signing in: tap your name, four digits.
 *
 * It asks for the job it is about to let you do, and offers only the people
 * who hold it. Showing every name and then refusing the wrong one wastes a
 * PIN and teaches nothing -- and "Who is running this session?" is the wrong
 * question entirely when somebody is on their way to calibration.
 *
 * Not a username and password. This is a shared touch screen with no keyboard,
 * used several times a day by somebody whose hands are on a patient — a
 * password here becomes a sticky note on the monitor, which is worse than no
 * login at all. The PIN is for attribution and against casual misuse; the data
 * is protected by disk encryption, not by this.
 *
 * Stopping the machine must never require signing in, which is why the stop
 * control stays on this screen.
 */
/** What to ask, and who to offer, for each job behind the sign-in. */
const ASKING: Record<Action, { title: string; sub: string; nobody: string }> = {
  "run-sessions": {
    title: "Who is running this session?",
    sub: "Tap your name, then enter your PIN. A session is recorded against whoever runs it.",
    nobody: "No therapist or admin is set up on this machine.",
  },
  "treadmill-settings": {
    title: "Who is servicing the machine?",
    sub: "Calibration and belt setup. A wrong coefficient makes every weight this "
      + "machine reports wrong, so it is kept to the people trained for it.",
    nobody: "No technician or admin is set up on this machine.",
  },
  "manage-staff": {
    title: "Who is changing the staff list?",
    sub: "Adding people, resetting a PIN, changing a role.",
    nobody: "No admin is set up on this machine.",
  },
};

const ANYONE = {
  title: "Who is signing in?",
  sub: "Tap your name, then enter your PIN. Reading a patient's history needs no sign-in.",
  nobody: "Nobody is set up on this machine yet.",
};

export function LockScreen({ onSignedIn, need, onCancel, onStopEverything }: {
  onSignedIn: (who: Staff) => void;
  /** The job being signed in for. Narrows the list to the people who hold it. */
  need?: Action;
  /** Back to the landing screen, where a session can still be started without this. */
  onCancel?: () => void;
  onStopEverything?: () => void;
}) {
  const [staff, setStaff] = useState<Staff[] | null>(null);
  const [picked, setPicked] = useState<Staff | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const asking = need ? ASKING[need] : ANYONE;
  // Only the people who can do the thing on the other side of this screen.
  const allowed = (staff ?? []).filter((s) => (need ? can(s, need) : true));

  useEffect(() => {
    getJson<Staff[]>("/api/staff").then(setStaff, (e: Error) => setError(e.message));
  }, []);

  const signIn = async (pin: string) => {
    if (!picked) return;
    setBusy(true);
    setError(null);
    try {
      onSignedIn(await postJson<Staff>("/api/sign-in", { staff_id: picked.id, pin }));
    } catch (e) {
      setError((e as Error).message);
      setPicked(null);
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="prod-lock">
      <div className="prod-lock-inner">
        <h1>{asking.title}</h1>
        <p className="muted">{asking.sub}</p>

        {error && <div className="prod-error" role="alert">{error}</div>}

        {staff === null && <p className="muted">Loading…</p>}

        {staff !== null && staff.length > 0 && allowed.length === 0 && (
          <div className="prod-empty">
            <strong>{asking.nobody}</strong>
            <div className="muted" style={{ marginTop: 6, fontSize: 13 }}>
              An admin can change somebody&apos;s role on the Staff screen.
            </div>
          </div>
        )}

        {staff !== null && staff.length === 0 && (
          <FirstRunSetup onCreated={() => {
            getJson<Staff[]>("/api/staff").then(setStaff, () => undefined);
          }} />
        )}

        <div className="prod-staff">
          {allowed.map((s) => (
            <button key={s.id} className={picked?.id === s.id ? "on" : ""}
              onClick={() => { setPicked(s); setError(null); }}>
              <div className="prod-avatar">{initials(s.name)}</div>
              <div>{s.name}</div>
              <div className="role">{s.role}</div>
            </button>
          ))}
        </div>

        {onCancel && (
          <button className="prod-btn" style={{ marginTop: 26 }} onClick={onCancel}>
            ← Back
          </button>
        )}

        {onStopEverything && (
          <button className="prod-btn danger" style={{ marginTop: 14 }} onClick={onStopEverything}>
            Stop the treadmill
          </button>
        )}
        <p className="muted" style={{ fontSize: 12, marginTop: 10 }}>
          Stopping never needs a sign-in.
        </p>
      </div>

      {picked && !busy && (
        <Keypad
          title={`PIN for ${picked.name}`}
          mask
          onCancel={() => setPicked(null)}
          onDone={signIn}
        />
      )}
    </div>
  );
}
