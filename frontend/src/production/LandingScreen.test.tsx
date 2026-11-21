import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { CAPABILITIES, HEIGHT_NOT_HOMED, NO_TREADMILL } from "../testFixtures";
import type { Snapshot } from "../types";
import { LandingScreen, needsSignIn } from "./LandingScreen";
import type { Staff } from "./LockScreen";

/**
 * The screen the console sits on all day. Two ways past it, and the whole point
 * is that a therapist can tell them apart before committing to one: signing in
 * keeps a record, the quick start does not.
 */

const ready = {
  app: { version: "0.1.0", source: "sim", nominal_rate_hz: 976.5625 },
  link: { state: "streaming", detail: "", device: {}, segment: 1, since_s: 10 },
  calibration: { status: "ok", message: "", method: "defaults", in_use: "defaults" },
  warnings: [],
  treadmill: NO_TREADMILL,
  height: HEIGHT_NOT_HOMED,
  capabilities: CAPABILITIES,
  session: null,
} as unknown as Snapshot;

const staff: Staff = {
  id: "S-1", name: "Dr Mehta", role: "therapist", created_at: "",
};

function open(snapshot: Snapshot | null, who: Staff | null = null) {
  const handlers = {
    onGo: vi.fn(), onQuickStart: vi.fn(), onSignIn: vi.fn(),
    onSignOut: vi.fn(), onService: vi.fn(), onStopEverything: vi.fn(),
  };
  render(<LandingScreen snapshot={snapshot} staff={who} {...handlers} />);
  return handlers;
}

describe("the landing screen", () => {
  it("offers the four destinations and a way to just start", () => {
    open(ready);
    for (const name of ["New Session", "Archive", "Patients", "Treadmill Settings"]) {
      expect(screen.getByText(name)).toBeTruthy();
    }
    expect(screen.getByRole("button", { name: /START/ })).toBeTruthy();
  });

  it("asks who you are before anything that acts on the machine", () => {
    open(ready);
    // Starting a session, the archive, and the belt -- whose pairing lives in
    // the service console beside calibration, and calibration is every weight
    // this machine reports.
    for (const where of ["new-session", "treadmill"] as const) {
      expect(needsSignIn(where)).toBe(true);
    }
    expect(screen.getAllByText("Sign in")).toHaveLength(3); // 2 badges + the button
  });

  it("lets anyone read the records, by person or by session", () => {
    // Reading changes nothing, and a PIN between a therapist and "how did she
    // do last week?" is a PIN they will work around. Gating one of these two
    // views and not the other would be arbitrary.
    open(ready);
    for (const where of ["patients", "archive"] as const) {
      expect(needsSignIn(where)).toBe(false);
      const tile = screen.getByText(where === "patients" ? "Patients" : "Archive")
        .closest("button");
      expect(tile?.textContent).not.toContain("Sign in");
    }
  });

  it("drops the badges once somebody has signed in", () => {
    open(ready, staff);
    expect(screen.queryByText("Sign in")).toBeNull();
    expect(screen.getByText(/Dr Mehta/)).toBeTruthy();
  });

  it("says what the quick start costs, on the button itself", () => {
    open(ready);
    expect(screen.getByText(/no record kept/i)).toBeTruthy();
  });

  it("starts a quick session without signing anybody in", () => {
    const h = open(ready);
    fireEvent.click(screen.getByRole("button", { name: /START/ }));
    expect(h.onQuickStart).toHaveBeenCalledTimes(1);
    expect(h.onSignIn).not.toHaveBeenCalled();
  });

  it("will not start when the machine cannot measure anything", () => {
    // No calibration: every weight comes from it, so there is nothing to record.
    const h = open({
      ...ready,
      calibration: { status: "missing", message: "", method: null, in_use: "" },
    } as unknown as Snapshot);

    const start = screen.getByRole("button", { name: /START/ });
    expect(start).toBeDisabled();
    fireEvent.click(start);
    expect(h.onQuickStart).not.toHaveBeenCalled();
    expect(screen.getByText(/No calibration is selected/i)).toBeTruthy();
  });

  it("offers one door to the service console, not two", () => {
    // The gear beside Sign in went where the Treadmill Settings tile goes.
    open(ready);
    expect(screen.queryByLabelText("Service console")).toBeNull();
    expect(screen.getByText("Treadmill Settings")).toBeTruthy();
  });

  it("keeps stopping the treadmill reachable from the idle screen", () => {
    const h = open(ready);
    fireEvent.click(screen.getByLabelText("Stop the treadmill"));
    expect(h.onStopEverything).toHaveBeenCalledTimes(1);
  });

  it("does not pretend to be ready before the console has answered", () => {
    open(null);
    expect(screen.getByRole("button", { name: /START/ })).toBeTruthy();
    expect(screen.getByText(/Connecting to the console/i)).toBeTruthy();
  });
});

describe("the landing screen's icons", () => {
  // The console's browser has no font with "＋" or "⏻" in it: New Session and
  // the Stop button showed empty rectangles on the rig. Drawn icons only.
  it("draws every icon rather than relying on a font having the character", () => {
    const { container } = render(<LandingScreen snapshot={ready} staff={null} onGo={vi.fn()}
      onQuickStart={vi.fn()} onSignIn={vi.fn()} onSignOut={vi.fn()} onStopEverything={vi.fn()} />);
    expect(container.querySelectorAll("svg[data-icon]").length).toBe(5);
    expect(container.textContent).not.toMatch(/[＋⏻⌕▤☺✸]/);
  });
});
