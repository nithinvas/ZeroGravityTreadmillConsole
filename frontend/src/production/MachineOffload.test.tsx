import { fireEvent, render, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { BWS_ABSENT, BWS_CALIBRATED } from "../testFixtures";
import type { BwsState, Snapshot } from "../types";
import { calibratedHere, calibrationSteps, MachineOffload, offloadReady } from "./MachineOffload";

/**
 * The offload step on a machine that drives its own balloon: calibrate for the
 * patient on the deck, choose an offload, let it settle, then start. On two
 * pumps, choosing a pump power by hand reached 100% offload at 49% -- so the
 * operator chooses an offload, and these rules keep that safe.
 */

const T0 = Date.parse("2026-11-14T11:00:00Z");

const calibratedAt = (iso: string): BwsState => ({
  ...BWS_CALIBRATED,
  mapping: { ...BWS_CALIBRATED.mapping!, created_at: iso, max_offload_percent: 68.8 },
});

const snap = (bws: BwsState): Snapshot =>
  ({
    weight: { live_kg: 73.6, average_kg: 73.6, std_kg: 0.7, stable: false,
              cells_kg: [18, 19, 19, 17], raw: [0, 0, 0, 0], window_s: 2 },
    bws,
  }) as unknown as Snapshot;

describe("whose calibration it is", () => {
  it("never uses a line fitted before this screen's own Calibrate press", () => {
    // A cancelled wizard leaves the last patient's mapping on the console.
    const stale = calibratedAt("2026-11-14T10:00:00Z");
    expect(calibratedHere(stale, T0)).toBe(false);
  });

  it("uses the line from this screen's calibration", () => {
    expect(calibratedHere(calibratedAt("2026-11-14T11:01:30Z"), T0)).toBe(true);
  });

  it("uses nothing before Calibrate has been pressed at all", () => {
    expect(calibratedHere(calibratedAt("2026-11-14T11:01:30Z"), null)).toBe(false);
  });
});

describe("when the session may start", () => {
  const ours = calibratedAt("2026-11-14T11:01:30Z");

  it("allows full weight with the pump off, without calibrating", () => {
    expect(offloadReady({ ...BWS_CALIBRATED, mapping: null, power_percent: 0 }, 0, null).ok).toBe(true);
  });

  it("needs this patient's calibration for any offload", () => {
    const r = offloadReady(calibratedAt("2026-11-14T10:00:00Z"), 40, T0);
    expect(r.ok).toBe(false);
    expect(r.why).toMatch(/calibrate/i);
  });

  it("waits for the offload to settle before going on", () => {
    const reaching = { ...ours, state: "holding" as const, target_offload: 40, settled: false };
    const r = offloadReady(reaching, 40, T0);
    expect(r.ok).toBe(false);
    expect(r.why).toMatch(/settling/i);
  });

  it("goes on once the chosen offload is held and settled", () => {
    const held = { ...ours, state: "holding" as const, target_offload: 40, settled: true };
    expect(offloadReady(held, 40, T0).ok).toBe(true);
  });

  it("does not count a hold at a different offload", () => {
    const other = { ...ours, state: "holding" as const, target_offload: 20, settled: true };
    expect(offloadReady(other, 40, T0).ok).toBe(false);
  });

  it("will not go on while calibrating", () => {
    expect(offloadReady({ ...ours, state: "calibrating" }, 0, T0).ok).toBe(false);
  });
});

describe("the step itself", () => {
  let calls: { url: string; body: unknown }[];

  beforeEach(() => {
    calls = [];
    vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
      calls.push({ url: String(url), body: init?.body ? JSON.parse(String(init.body)) : null });
      return { ok: true, status: 200, json: async () => ({}), text: async () => "{}" };
    }) as unknown as typeof fetch);
  });

  it("shows the live weight on the deck", () => {
    render(<MachineOffload snapshot={snap({ ...BWS_CALIBRATED, mapping: null })} bws={0}
      setBws={() => {}} calStartedAt={null} setCalStartedAt={() => {}} />);
    expect(screen.getByText("73.6")).toBeInTheDocument();
  });

  it("offers no offload above zero until calibrated", () => {
    render(<MachineOffload snapshot={snap({ ...BWS_CALIBRATED, mapping: null })} bws={0}
      setBws={() => {}} calStartedAt={null} setCalStartedAt={() => {}} />);
    expect(screen.getByRole("button", { name: /40%/ })).toBeDisabled();
    expect(screen.getByRole("button", { name: /0%.*Full Weight/ })).toBeEnabled();
  });

  it("calibrating takes a fresh tare first", async () => {
    render(<MachineOffload snapshot={snap({ ...BWS_CALIBRATED, mapping: null, gauge_psi: 0 })} bws={0}
      setBws={() => {}} calStartedAt={null} setCalStartedAt={() => {}} />);
    fireEvent.click(screen.getByRole("button", { name: /^calibrate$/i }));
    await vi.waitFor(() => expect(calls.some((c) => c.url.includes("/api/bws/calibrate"))).toBe(true));
    const call = calls.find((c) => c.url.includes("/api/bws/calibrate"))!;
    expect(call.body).toMatchObject({ retare: true });
  });

  it("an offload above what was calibrated cannot be chosen", () => {
    render(<MachineOffload snapshot={snap(calibratedAt("2026-11-14T11:01:30Z"))} bws={0}
      setBws={() => {}} calStartedAt={T0} setCalStartedAt={() => {}} />);
    // Calibrated to 68.8%: 70% is beyond the line and is refused, 50% is not.
    expect(screen.getByRole("button", { name: /70%/ })).toBeDisabled();
    expect(screen.getByRole("button", { name: /50%/ })).toBeEnabled();
  });

  it("choosing an offload asks the console to hold it", async () => {
    render(<MachineOffload snapshot={snap(calibratedAt("2026-11-14T11:01:30Z"))} bws={0}
      setBws={() => {}} calStartedAt={T0} setCalStartedAt={() => {}} />);
    fireEvent.click(screen.getByRole("button", { name: /40%/ }));
    await vi.waitFor(() => expect(calls.some((c) => c.url.includes("/api/bws/offload"))).toBe(true));
    expect(calls.find((c) => c.url.includes("/api/bws/offload"))!.body).toMatchObject({ percent: 40 });
  });

  it("full weight switches the pump off", async () => {
    render(<MachineOffload snapshot={snap(calibratedAt("2026-11-14T11:01:30Z"))} bws={40}
      setBws={() => {}} calStartedAt={T0} setCalStartedAt={() => {}} />);
    fireEvent.click(screen.getByRole("button", { name: /0%.*Full Weight/ }));
    await vi.waitFor(() => expect(calls.some((c) => c.url.includes("/api/bws/vent"))).toBe(true));
  });

  it("a console with no pump has nothing to calibrate", () => {
    // Guard against the step being shown without hardware.
    expect(offloadReady(BWS_ABSENT, 0, null).ok).toBe(true);
  });
});

describe("the calibration, as steps the operator can follow", () => {
  const progress = (over: object) => ({
    phase: "seat", prompt: "", point_index: 0, points_total: 4, targets: [30, 55, 70],
    target_percent: null, power_percent: 0, baseline_kg: null, retries: 0, error: "",
    elapsed_s: 10, timings: {}, recorded: [], ...over,
  });

  it("lists every step before it starts, so nobody is surprised by the pump", () => {
    const steps = calibrationSteps({ ...BWS_CALIBRATED, mapping: null, calibration: null }, false);
    expect(steps.map((s) => s.title)).toEqual([
      "Zero the pressure sensor", "Seat the shorts", "Empty the chamber", "Weigh the patient",
      "Reading at 30% offload", "Reading at 55% offload", "Reading at 70% offload", "Fit the line",
    ]);
    expect(steps.every((s) => s.state === "todo")).toBe(true);
  });

  it("marks where it is, and what the earlier steps found", () => {
    const b = { ...BWS_CALIBRATED, mapping: null, state: "calibrating" as const,
      calibration: progress({ phase: "hold", point_index: 1, target_percent: 55, baseline_kg: 74.8,
        recorded: [
          { offload_percent: 0, gauge_psi: 0, power_percent: 0, deck_kg: 74.8, at_s: 30 },
          { offload_percent: 31.0, gauge_psi: 0.1477, power_percent: 12, deck_kg: 51.6, at_s: 48 },
        ] }) };
    const steps = calibrationSteps(b, false);
    expect(steps.map((s) => s.state)).toEqual(
      ["done", "done", "done", "done", "done", "now", "todo", "todo"]);
    expect(steps[3].result).toBe("74.8 kg");
    expect(steps[4].result).toBe("31.0% at 0.148 psi");
  });

  it("shows everything done, with the fit, once this patient's line is in", () => {
    const steps = calibrationSteps(calibratedAt("2026-11-14T11:01:30Z"), true);
    expect(steps.every((s) => s.state === "done")).toBe(true);
    expect(steps[7].result).toMatch(/R²/);
  });

  it("shows which step a failed calibration stopped at", () => {
    const b = { ...BWS_CALIBRATED, mapping: null, state: "idle" as const,
      calibration: progress({ phase: "failed", error: "The patient would not stand still.",
        recorded: [{ offload_percent: 0, gauge_psi: 0, power_percent: 0, deck_kg: 74.8, at_s: 30 }] }) };
    const steps = calibrationSteps(b, false);
    expect(steps[4].state).toBe("failed");
  });

  it("shows no finding on a step that has not finished", () => {
    // The run carries a provisional weight while still seating the shorts.
    const b = { ...BWS_CALIBRATED, mapping: null, state: "calibrating" as const,
      calibration: progress({ phase: "seat", baseline_kg: 75.0 }) };
    expect(calibrationSteps(b, false)[3].result).toBeUndefined();
  });
});
