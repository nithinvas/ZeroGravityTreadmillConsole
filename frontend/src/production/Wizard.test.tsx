import { fireEvent, render, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { CAPABILITIES, HEIGHT_NOT_HOMED, NO_EXTRAS, NO_TREADMILL } from "../testFixtures";
import type { Snapshot } from "../types";
import type { Patient } from "./HomeScreen";
import type { Staff } from "./LockScreen";
import { Wizard } from "./Wizard";

/**
 * Most machines in the field have the load cells and nothing else: the deck
 * actuator is not fitted on all of them and the balloon, pump and pressure
 * sensor are still prototype. A therapist must be able to run a session on one,
 * and must not be walked through screens for hardware that is not there.
 */

const snapshot = (over: Partial<Snapshot> = {}) =>
  ({
    app: { version: "0.1.0", source: "sim", nominal_rate_hz: 976.5625 },
    link: { state: "streaming", detail: "", device: {}, segment: 1, since_s: 10 },
    calibration: { status: "ok", message: "", method: "defaults", in_use: "defaults" },
    warnings: [],
    weight: {
      live_kg: 70, average_kg: 70, std_kg: 0.1, stable: true,
      cells_kg: [17.5, 17.5, 17.5, 17.5], raw: [0, 0, 0, 0], window_s: 2,
    },
    treadmill: NO_TREADMILL,
    height: HEIGHT_NOT_HOMED,
    capabilities: CAPABILITIES,
    session: null,
    ...over,
  }) as unknown as Snapshot;

const patient: Patient = {
  id: "P-001", name: "Asha Rao", age: 54, height_cm: 160, weight_kg: 70,
  diagnosis: "Post-op Knee Replacement",
} as unknown as Patient;

const staff: Staff = { id: "S-1", name: "Dr Mehta", role: "therapist" } as unknown as Staff;

const CRITICAL = [
  "Pressure Chamber Zipper Sealed",
  "Safety Harness Locked",
  "Emergency Stop Accessible",
  "Verbal Consent Obtained",
];

function open(snap: Snapshot, onStart = vi.fn()) {
  render(
    <Wizard snapshot={snap} staff={staff} patient={patient} onCancel={vi.fn()} onStart={onStart} />,
  );
  return onStart;
}

/** Walks from the patient step to the safety step, which needs a saved patient. */
async function toSafety() {
  fireEvent.click(screen.getByRole("button", { name: /to safety/i }));
  await screen.findByText(/Pressure Chamber Zipper Sealed/);
}

function tickCriticalChecks() {
  for (const title of CRITICAL) {
    fireEvent.click(screen.getByText(title));
  }
}

beforeEach(() => {
  vi.stubGlobal("fetch", vi.fn(async () => ({
    ok: true,
    json: async () => patient,
    text: async () => JSON.stringify(patient),
  })) as unknown as typeof fetch);
});

describe("the wizard on a machine with no balloon hardware", () => {
  it("offers no balloon step when the actuator is not fitted", async () => {
    open(snapshot({ capabilities: NO_EXTRAS }));
    await toSafety();

    const labels = screen.getAllByText(
      /^(Patient|Safety|Weight|Balloon|Offload|Verify|Setup|Session)$/,
    ).map((n) => n.textContent);
    expect(labels).not.toContain("Balloon");
    expect(labels).toContain("Offload");
    expect(labels).toContain("Verify");
  });

  it("still offers the balloon step on a machine that has the actuator", async () => {
    open(snapshot());
    await toSafety();

    const labels = screen.getAllByText(
      /^(Patient|Safety|Weight|Balloon|Offload|Verify|Setup|Session)$/,
    ).map((n) => n.textContent);
    expect(labels).toContain("Balloon");
  });

  it("goes from weight straight to offloading, skipping the missing step", async () => {
    open(snapshot({ capabilities: NO_EXTRAS }));
    await toSafety();
    tickCriticalChecks();
    fireEvent.click(screen.getByRole("button", { name: /to weight/i }));
    await screen.findByText(/Stand still on the deck/);

    // The button names the step it actually reaches, rather than a balloon
    // screen that does not exist on this machine.
    fireEvent.click(screen.getByRole("button", { name: /to offloading/i }));
    expect(await screen.findByText(/Offloading and Limits/)).toBeTruthy();
    expect(screen.getByText(/no air pump, pressure sensor or balloon fitted/i)).toBeTruthy();
  });

  it("keeps the weight-bearing limit, which has nothing to do with the pump", async () => {
    open(snapshot({ capabilities: NO_EXTRAS }));
    await toSafety();
    tickCriticalChecks();
    fireEvent.click(screen.getByRole("button", { name: /to weight/i }));
    fireEvent.click(await screen.findByRole("button", { name: /to offloading/i }));

    expect(await screen.findByText(/Weight-bearing limit/i)).toBeTruthy();
  });

  it("starts the session, naming what was set by hand", async () => {
    const onStart = open(snapshot({ capabilities: NO_EXTRAS }));
    await toSafety();
    tickCriticalChecks();
    fireEvent.click(screen.getByRole("button", { name: /to weight/i }));
    fireEvent.click(await screen.findByRole("button", { name: /to offloading/i }));
    fireEvent.click(await screen.findByRole("button", { name: /to verify/i }));
    await screen.findByText(/Last look before the belt moves/);

    expect(screen.getByText(/Not fitted on this machine/)).toBeTruthy();
    expect(screen.getByText(/the deck actuator/)).toBeTruthy();
    // Both the balloon height and the offload: neither is driven here.
    expect(screen.getAllByText(/set by hand/).length).toBeGreaterThanOrEqual(2);

    const start = screen.getByRole("button", { name: /start session/i });
    expect(start).not.toBeDisabled();
    fireEvent.click(start);
    expect(onStart).toHaveBeenCalledTimes(1);
  });

  it("still refuses to start with no calibration, which a session truly needs", async () => {
    const onStart = open(snapshot({
      capabilities: NO_EXTRAS,
      calibration: { status: "missing", message: "", method: null, in_use: "" },
    } as unknown as Partial<Snapshot>));
    await toSafety();
    tickCriticalChecks();
    fireEvent.click(screen.getByRole("button", { name: /to weight/i }));
    fireEvent.click(await screen.findByRole("button", { name: /to offloading/i }));
    fireEvent.click(await screen.findByRole("button", { name: /to verify/i }));

    expect(screen.getByRole("button", { name: /start session/i })).toBeDisabled();
    expect(onStart).not.toHaveBeenCalled();
  });
});
