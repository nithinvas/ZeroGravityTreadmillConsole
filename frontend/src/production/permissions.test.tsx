import { describe, expect, it } from "vitest";
import { ROLES, can, isRole, type Action, type Role } from "./permissions";

/**
 * Three jobs share this machine. The table is small enough to state in full,
 * which is the point of having one: a role check scattered across a dozen
 * screens is a role check that drifts.
 */

const ALL: Action[] = ["treadmill-settings", "run-sessions", "manage-staff"];

const EXPECTED: Record<Role, Action[]> = {
  admin: ["treadmill-settings", "run-sessions", "manage-staff"],
  therapist: ["run-sessions"],
  technician: ["treadmill-settings"],
};

describe("who may do what", () => {
  it.each(ROLES)("grants %s exactly what their job needs", (role) => {
    for (const action of ALL) {
      expect(can({ role }, action)).toBe(EXPECTED[role].includes(action));
    }
  });

  it("keeps a therapist out of calibration", () => {
    // A wrong coefficient makes every weight the machine reports wrong.
    expect(can({ role: "therapist" }, "treadmill-settings")).toBe(false);
  });

  it("keeps a technician away from patients and the staff list", () => {
    expect(can({ role: "technician" }, "run-sessions")).toBe(false);
    expect(can({ role: "technician" }, "manage-staff")).toBe(false);
  });

  it("lets an admin do all three", () => {
    for (const action of ALL) expect(can({ role: "admin" }, action)).toBe(true);
  });

  it("grants nothing to somebody who has not signed in", () => {
    for (const action of ALL) {
      expect(can(null, action)).toBe(false);
      expect(can(undefined, action)).toBe(false);
    }
  });

  it("grants nothing for a role it does not know", () => {
    // An older console, a hand-edited database, a role added later: an
    // unrecognised role gets the least privilege, never the most.
    for (const action of ALL) expect(can({ role: "patient" }, action)).toBe(false);
    expect(isRole("patient")).toBe(false);
    expect(isRole("admin")).toBe(true);
  });
});
