import { fireEvent, render, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { BWS_ABSENT, BWS_CALIBRATED } from "../testFixtures";
import type { BwsState, Snapshot } from "../types";
import { calibratedHere, MachineOffload, offloadReady } from "./MachineOffload";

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
