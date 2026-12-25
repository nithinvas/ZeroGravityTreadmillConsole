import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { CAPABILITIES, HEIGHT_NOT_HOMED, NO_TREADMILL } from "../testFixtures";
import type { Snapshot } from "../types";
import { LandingScreen } from "./LandingScreen";

/**
 * The screen the console sits on all day. Two ways past it, and the whole point
 * is that a therapist can tell them apart before committing to one: New Session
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

function open(snapshot: Snapshot | null) {
  const handlers = { onGo: vi.fn(), onQuickStart: vi.fn(), onStopEverything: vi.fn() };
  render(<LandingScreen snapshot={snapshot} {...handlers} />);
  return handlers;
}

describe("the landing screen", () => {
  it("offers four tiles, in this order, and a way to just start", () => {
    // Treadmill Settings is a technician's door, not one of a therapist's
    // jobs, so it is the gear beside START rather than another tile.
    const { container } = render(<LandingScreen snapshot={ready} onGo={vi.fn()}
      onQuickStart={vi.fn()} onStopEverything={vi.fn()} />);
    const titles = [...container.querySelectorAll(".prod-tile strong")].map((e) => e.textContent);
    expect(titles).toEqual(["New Session", "Assessments", "Games", "Patients"]);
    expect(screen.getByRole("button", { name: /START/ })).toBeTruthy();
  });

  it("asks nobody to sign in: every tile goes straight through", () => {
    const h = open(ready);
    expect(screen.queryByText(/Sign in/i)).toBeNull();
    for (const title of ["New Session", "Assessments", "Games", "Patients"]) {
      fireEvent.click(screen.getByText(title));
    }
    expect(h.onGo.mock.calls.map((c) => c[0])).toEqual(["new-session", "assessments", "games", "patients"]);
  });

  it("says what the quick start costs, on the button itself", () => {
    open(ready);
    expect(screen.getByText(/no record kept/i)).toBeTruthy();
  });

  it("starts a quick session without signing anybody in", () => {
    const h = open(ready);
    fireEvent.click(screen.getByRole("button", { name: /START/ }));
    expect(h.onQuickStart).toHaveBeenCalledTimes(1);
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

  it("opens Treadmill Settings from the gear beside START", () => {
    const h = open(ready);
    expect(screen.queryByText("Treadmill Settings")).toBeNull();     // no tile
    fireEvent.click(screen.getByRole("button", { name: "Treadmill settings" }));
    expect(h.onGo).toHaveBeenCalledWith("treadmill");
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
    const { container } = render(<LandingScreen snapshot={ready} onGo={vi.fn()}
      onQuickStart={vi.fn()} onStopEverything={vi.fn()} />);
    expect(container.querySelectorAll("svg[data-icon]").length).toBe(6);   // 4 tiles, stop, gear
    expect(container.textContent).not.toMatch(/[＋⏻⌕▤☺✸]/);
  });
});
