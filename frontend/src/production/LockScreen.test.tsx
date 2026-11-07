import { render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { LockScreen, type Staff } from "./LockScreen";
import type { Action } from "./permissions";

/**
 * The sign-in screen asks for the job it is about to allow, and offers only
 * the people who hold it. Listing every name and then refusing the wrong one
 * wastes a PIN and teaches nothing — and "Who is running this session?" is the
 * wrong question entirely of somebody on their way to calibration.
 */

const STAFF: Staff[] = [
  { id: "1", name: "Dr Kapoor", role: "therapist", created_at: "" },
  { id: "2", name: "Dr Nithin", role: "technician", created_at: "" },
  { id: "3", name: "Dr Rao", role: "admin", created_at: "" },
];

function mockStaff(result: Staff[] = STAFF) {
  vi.stubGlobal("fetch", vi.fn(async () => ({
    ok: true, json: async () => result, text: async () => JSON.stringify(result),
  })) as unknown as typeof fetch);
}

function open(need?: Action, staff: Staff[] = STAFF) {
  mockStaff(staff);
  render(<LockScreen onSignedIn={vi.fn()} need={need} />);
}

async function namesShown() {
  await waitFor(() => expect(screen.queryByText(/Loading/)).toBeNull());
  return STAFF.map((s) => s.name).filter((n) => screen.queryByText(n) !== null);
}

beforeEach(() => vi.restoreAllMocks());

describe("signing in for a particular job", () => {
  it("offers technicians and admins for the machine, not therapists", async () => {
    open("treadmill-settings");
    expect(await namesShown()).toEqual(["Dr Nithin", "Dr Rao"]);
    expect(screen.getByText(/Who is servicing the machine\?/)).toBeTruthy();
  });

  it("offers therapists and admins for a session, not technicians", async () => {
    open("run-sessions");
    expect(await namesShown()).toEqual(["Dr Kapoor", "Dr Rao"]);
    expect(screen.getByText(/Who is running this session\?/)).toBeTruthy();
  });

  it("offers only admins for the staff list", async () => {
    open("manage-staff");
    expect(await namesShown()).toEqual(["Dr Rao"]);
    expect(screen.getByText(/Who is changing the staff list\?/)).toBeTruthy();
  });

  it("offers everybody when no particular job was asked for", async () => {
    open(undefined);
    expect(await namesShown()).toEqual(["Dr Kapoor", "Dr Nithin", "Dr Rao"]);
    expect(screen.getByText(/Who is signing in\?/)).toBeTruthy();
  });

  it("says so when nobody on this machine holds the job", async () => {
    // Rather than an empty space where the names should be. A machine whose
    // staff all predate the role model can land exactly here.
    open("manage-staff", [STAFF[0], STAFF[1]]);
    expect(await screen.findByText(/No admin is set up on this machine/)).toBeTruthy();
    expect(screen.getByText(/can change somebody's role/i)).toBeTruthy();
  });
});
