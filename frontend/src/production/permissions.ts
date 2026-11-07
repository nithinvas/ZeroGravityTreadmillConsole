/**
 * Who may do what.
 *
 * One table, because the alternative is a role check at each of the dozen
 * places that navigate, and those drift. Three jobs share this machine and
 * they want different things from it:
 *
 *   therapist   runs the clinic's day: registers patients, starts sessions.
 *   technician  keeps the machine honest: calibration, pairing, diagnostics.
 *   admin       both, plus the staff list.
 *
 * Reading is not here, deliberately. A patient's history and the archive are
 * open to anyone standing at the machine, signed in or not, because reading
 * changes nothing — see `PRIVATE` in App.tsx.
 *
 * This gates the interface, not the API. The console has no request
 * authentication yet, so a role here stops somebody tapping the wrong tile; it
 * does not stop somebody with the machine's address. The same was always true
 * of the PIN, which the lock screen is honest about: "for attribution and
 * against casual misuse; the data is protected by disk encryption, not by
 * this."
 */

export const ROLES = ["admin", "therapist", "technician"] as const;
export type Role = (typeof ROLES)[number];

export type Action =
  /** The service console: calibration, belt pairing, deck height, diagnostics. */
  | "treadmill-settings"
  /** Registering a patient and putting one on the deck. */
  | "run-sessions"
  /** Adding staff, resetting a PIN, changing a role. */
  | "manage-staff";

const GRANTS: Record<Role, readonly Action[]> = {
  admin: ["treadmill-settings", "run-sessions", "manage-staff"],
  therapist: ["run-sessions"],
  technician: ["treadmill-settings"],
};

/** What to say when somebody's role does not reach something. */
export const WHO_CAN: Record<Action, string> = {
  "treadmill-settings": "A technician or an admin can open this.",
  "run-sessions": "A therapist or an admin can do this.",
  "manage-staff": "An admin can do this.",
};

export function can(staff: { role: string } | null | undefined, action: Action): boolean {
  if (!staff) return false;
  const grants = GRANTS[staff.role as Role];
  return grants !== undefined && grants.includes(action);
}

/** True for a role this console knows. Anything else is treated as least-privileged. */
export function isRole(value: string): value is Role {
  return (ROLES as readonly string[]).includes(value);
}
