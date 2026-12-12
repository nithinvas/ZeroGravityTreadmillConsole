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

describe("the calibration, as three stages the operator can follow", () => {
  const progress = (over: object) => ({
    phase: "seat", prompt: "", point_index: 0, points_total: 4, targets: [30, 55, 70],
    target_percent: null, power_percent: 0, baseline_kg: null, retries: 0, error: "",
    elapsed_s: 10, timings: {}, recorded: [], ...over,
  });
  const base = { offload_percent: 0, gauge_psi: 0, power_percent: 0, deck_kg: 74.8, at_s: 2 };

  it("lists the three stages before it starts, and no offload percentages", () => {
    const steps = calibrationSteps({ ...BWS_CALIBRATED, mapping: null, calibration: null }, false);
    expect(steps.map((s) => s.title)).toEqual(["Getting ready", "Fitting the shorts", "Calibrating"]);
    expect(steps.every((s) => s.state === "todo")).toBe(true);
    expect(JSON.stringify(steps)).not.toMatch(/\d+%/);
  });

  it("is getting ready while the sensor is zeroed and the patient weighed", () => {
    const b = { ...BWS_CALIBRATED, mapping: null, state: "taring" as const, calibration: null };
    expect(calibrationSteps(b, false).map((s) => s.state)).toEqual(["now", "todo", "todo"]);
  });

  it("fills the progress bar one reading at a time", () => {
    const b = { ...BWS_CALIBRATED, mapping: null, state: "calibrating" as const,
      calibration: progress({ phase: "hold", point_index: 1, baseline_kg: 74.8,
        recorded: [base, { ...base, offload_percent: 31.0, gauge_psi: 0.1477, power_percent: 12 }] }) };
    const steps = calibrationSteps(b, false);
    expect(steps.map((s) => s.state)).toEqual(["done", "done", "now"]);
    expect(steps[0].result).toBe("74.8 kg");
    expect(steps[2].progress).toEqual({ done: 1, total: 3 });
  });

  it("shows everything done once this patient's line is in", () => {
    const steps = calibrationSteps(calibratedAt("2026-11-14T11:01:30Z"), true);
    expect(steps.every((s) => s.state === "done")).toBe(true);
  });

  it("shows which stage a failed calibration stopped at", () => {
    const failedIn = (over: object) => calibrationSteps({ ...BWS_CALIBRATED, mapping: null,
      state: "idle" as const, calibration: progress({ phase: "failed", error: "x", ...over }) }, false)
      .findIndex((s) => s.state === "failed");
    expect(failedIn({ recorded: [] })).toBe(0);                                  // weighing
    expect(failedIn({ recorded: [base], timings: { tare: 2 } })).toBe(1);         // the shorts
    expect(failedIn({ recorded: [base], timings: { tare: 2, seat: 12 } })).toBe(2); // the readings
  });

  it("shows no finding on a stage that has not finished", () => {
    // The run carries a provisional weight while still zeroing.
    const b = { ...BWS_CALIBRATED, mapping: null, state: "calibrating" as const,
      calibration: progress({ phase: "tare", baseline_kg: 75.0 }) };
    expect(calibrationSteps(b, false)[0].result).toBeUndefined();
  });
});

describe("calibrating again", () => {
  beforeEach(() => {
    vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
      sent.push({ url: String(url), body: init?.body ? JSON.parse(String(init.body)) : null });
      return { ok: true, status: 200, json: async () => ({}), text: async () => "{}" };
    }) as unknown as typeof fetch);
    sent = [];
  });
  let sent: { url: string; body: unknown }[] = [];

  it("reuses this patient's zero and weight, so it does not wait for the chamber", async () => {
    const held = { ...calibratedAt("2026-11-14T11:01:30Z"), state: "holding" as const,
      target_offload: 40, settled: true, gauge_psi: 0.21 };
    render(<MachineOffload snapshot={snap(held)} bws={40}
      setBws={() => {}} calStartedAt={T0} setCalStartedAt={() => {}} />);
    const again = screen.getByRole("button", { name: /calibrate again/i });
    expect(again).toBeEnabled();
    fireEvent.click(again);
    await vi.waitFor(() => expect(sent.some((c) => c.url.includes("/api/bws/calibrate"))).toBe(true));
    expect(sent.find((c) => c.url.includes("/api/bws/calibrate"))!.body)
      .toMatchObject({ retare: true, reuse: true });
  });

  it("a first calibration with air in the chamber says how long to wait", () => {
    render(<MachineOffload snapshot={snap({ ...BWS_CALIBRATED, mapping: null, gauge_psi: 0.2 })} bws={0}
      setBws={() => {}} calStartedAt={null} setCalStartedAt={() => {}} />);
    expect(screen.getByRole("button", { name: /^calibrate$/i })).toBeDisabled();
    expect(screen.getByText(/emptying the chamber first — about \d+ s/i)).toBeInTheDocument();
  });
});

describe("when the pump stops, and skipping it", () => {
  let calls: { url: string; body: unknown }[];
  const ours = calibratedAt("2026-11-14T11:01:30Z");

  beforeEach(() => {
    calls = [];
    vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
      calls.push({ url: String(url), body: init?.body ? JSON.parse(String(init.body)) : null });
      return { ok: true, status: 200, json: async () => ({}), text: async () => "{}" };
    }) as unknown as typeof fetch);
  });

  it("lets the session start at full weight even with a pump fault", () => {
    // Skipping offloading must always be possible: a calibration that failed
    // because the board dropped out cannot keep the patient from walking.
    const fault: BwsState = { ...BWS_CALIBRATED, state: "fault", power_percent: 0,
                              fault: "The board disconnected while the pump was running." };
    expect(offloadReady(fault, 0, T0).ok).toBe(true);
    expect(offloadReady(fault, 40, T0).ok).toBe(false);
  });

  it("a hold the board dropped can be cleared and resumed in one tap", async () => {
    const dropped: BwsState = { ...ours, state: "fault", power_percent: 0,
                                fault: "The board disconnected while the pump was running." };
    render(<MachineOffload snapshot={snap(dropped)} bws={40}
      setBws={() => {}} calStartedAt={T0} setCalStartedAt={() => {}} />);
    fireEvent.click(screen.getByRole("button", { name: /clear and hold 40% again/i }));
    await vi.waitFor(() => expect(calls.map((c) => c.url)).toEqual(["/api/bws/rearm", "/api/bws/offload"]));
    expect(calls[1].body).toEqual({ percent: 40 });
  });

  it("a calibration the board dropped can be cleared and run again", async () => {
    const dropped: BwsState = { ...BWS_CALIBRATED, mapping: null, state: "fault", power_percent: 0,
                                gauge_psi: 0, fault: "The board disconnected while the pump was running." };
    render(<MachineOffload snapshot={snap(dropped)} bws={0}
      setBws={() => {}} calStartedAt={T0} setCalStartedAt={() => {}} />);
    expect(screen.getByRole("button", { name: /^clear and re-arm$/i })).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: /clear and calibrate again/i }));
    await vi.waitFor(() => expect(calls.map((c) => c.url)).toEqual(["/api/bws/rearm", "/api/bws/calibrate"]));
  });
});
