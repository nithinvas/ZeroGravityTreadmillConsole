import { fireEvent, render, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { CAPABILITIES, HEIGHT_NOT_HOMED, NO_EXTRAS, NO_TREADMILL, drivingAt } from "../testFixtures";
import type { Snapshot } from "../types";
import type { Patient } from "./HomeScreen";
import { Wizard, restingSpo2 } from "./Wizard";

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
      live_kg: 70.5, average_kg: 70.34, held_kg: 70, std_kg: 0.1, stable: true,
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


const CRITICAL = [
  "Pressure Chamber Zipper Sealed",
  "Safety Harness Locked",
  "Emergency Stop Accessible",
  "Verbal Consent Obtained",
];

function open(snap: Snapshot, onStart = vi.fn()) {
  render(
    <Wizard snapshot={snap} patient={patient} onCancel={vi.fn()} onStart={onStart} />,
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

    // The treadmill is not connected: starting without the belt is a choice.
    const start = screen.getByRole("button", { name: /start session/i });
    expect(start).toBeDisabled();
    fireEvent.click(screen.getByRole("checkbox", { name: /start without belt control/i }));
    expect(start).not.toBeDisabled();
    fireEvent.click(start);
    expect(onStart).toHaveBeenCalledTimes(1);
    expect(onStart.mock.calls[0][0].withoutBelt).toBe(true);
  });

  it("with the treadmill connected, asks nothing and starts with the belt", async () => {
    const onStart = open(snapshot({ capabilities: NO_EXTRAS, treadmill: { ...drivingAt(1), running: false } }));
    await toSafety();
    tickCriticalChecks();
    fireEvent.click(screen.getByRole("button", { name: /to weight/i }));
    fireEvent.click(await screen.findByRole("button", { name: /to offloading/i }));
    fireEvent.click(await screen.findByRole("button", { name: /to verify/i }));
    await screen.findByText(/Last look before the belt moves/);

    expect(screen.queryByRole("checkbox", { name: /start without belt control/i })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: /start session/i }));
    expect(onStart).toHaveBeenCalledTimes(1);
    expect(onStart.mock.calls[0][0].withoutBelt).toBe(false);
  });

  it("warns that the band is not on the patient, but still lets the session start", async () => {
    const band = {
      available: true, registered: true, connected: true, worn: false, measuring: false, no_data: false,
      heart_rate_bpm: null, heart_rate_age_s: null, spo2_percent: null, spo2_age_s: null,
      skin_temp_c: 26.5, skin_temp_age_s: 1, state: "ready", auto_connect: true, link_lost: false,
    };
    const onStart = open(snapshot({ capabilities: NO_EXTRAS, treadmill: { ...drivingAt(1), running: false },
                                    band } as unknown as Partial<Snapshot>));
    await toSafety();
    tickCriticalChecks();
    fireEvent.click(screen.getByRole("button", { name: /to weight/i }));
    fireEvent.click(await screen.findByRole("button", { name: /to offloading/i }));
    fireEvent.click(await screen.findByRole("button", { name: /to verify/i }));
    await screen.findByText(/Last look before the belt moves/);

    expect(screen.getByText("Wrist band not on the patient")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: /start session/i }));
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

describe("a quick session", () => {
  function openQuick(onStart = vi.fn()) {
    render(
      <Wizard snapshot={snapshot({ capabilities: NO_EXTRAS })} patient={null} quick
        onCancel={vi.fn()} onStart={onStart} />,
    );
    return onStart;
  }

  it("asks for a name and nothing else", async () => {
    openQuick();
    expect(screen.getByText(/Who is walking\?/)).toBeTruthy();
    expect(screen.getByText(/Patient name/)).toBeTruthy();
    // No age, height, weight or diagnosis: those belong to a record, and this
    // path creates none.
    expect(screen.queryByText(/Age \(years\)/)).toBeNull();
    expect(screen.queryByText(/Diagnosis/)).toBeNull();
  });

  it("says plainly what it will not keep", () => {
    openQuick();
    expect(screen.getByText(/Creates no patient record/i)).toBeTruthy();
    expect(screen.getByText(/Quick sessions/)).toBeTruthy();
  });

  it("will not go on without a name", () => {
    openQuick();
    expect(screen.getByRole("button", { name: /to safety check/i })).toBeDisabled();
  });

  it("runs the same safety checklist as a signed-in session", async () => {
    openQuick();
    fireEvent.change(screen.getByRole("textbox"), { target: { value: "Walk-in" } });
    fireEvent.click(screen.getByRole("button", { name: /to safety check/i }));

    await screen.findByText(/Safety Checklist/);
    for (const title of CRITICAL) expect(screen.getByText(title)).toBeTruthy();
    expect(screen.getByText(/0 of 7 confirmed/)).toBeTruthy();
    // And it is still gated: the belt cannot be reached without confirming them.
    expect(screen.getByRole("button", { name: /Confirm the critical items first/i }))
      .toBeDisabled();
  });

  it("creates no patient record, and carries the name and measured weight", async () => {
    const onStart = openQuick();
    fireEvent.change(screen.getByRole("textbox"), { target: { value: "Walk-in" } });
    fireEvent.click(screen.getByRole("button", { name: /to safety check/i }));
    await screen.findByText(/Safety Checklist/);
    tickCriticalChecks();
    fireEvent.click(screen.getByRole("button", { name: /to weight/i }));

    // The deck's reading is what the session must run on, not a typed guess.
    fireEvent.click(await screen.findByRole("button", { name: /as the record weight/i }));
    fireEvent.click(screen.getByRole("button", { name: /to offloading/i }));
    fireEvent.click(await screen.findByRole("button", { name: /to verify/i }));
    fireEvent.click(await screen.findByRole("checkbox", { name: /start without belt control/i }));
    fireEvent.click(screen.getByRole("button", { name: /start session/i }));

    expect(onStart).toHaveBeenCalledTimes(1);
    const result = onStart.mock.calls[0][0];
    expect(result.patient).toBeNull();
    expect(result.patientName).toBe("Walk-in");
    expect(result.bodyWeightKg).toBe(70);
    // Nothing was POSTed to /api/patients.
    const posted = (globalThis.fetch as unknown as { mock: { calls: unknown[][] } }).mock.calls;
    expect(posted.some((c) => String(c[0]).includes("/api/patients"))).toBe(false);
  });
});


describe("resting SpO2, measured while the patient is set up", () => {
  const band = (over: object) => snapshot({ band: {
    available: true, registered: true, connected: true, worn: true, spo2_percent: null, spo2_age_s: null,
    ...over } } as unknown as Partial<Snapshot>);

  it("asks the band for it when the onboarding opens", () => {
    const fetchMock = vi.fn().mockResolvedValue(new Response("{}"));
    vi.stubGlobal("fetch", fetchMock);
    render(<Wizard snapshot={snapshot()} patient={patient} onCancel={() => {}} onStart={() => {}} />);
    expect(fetchMock).toHaveBeenCalledWith("/api/band/spo2", expect.objectContaining({ method: "POST" }));
    vi.unstubAllGlobals();
  });

  it("says what there is for the verify step", () => {
    expect(restingSpo2(snapshot())).toBe("— (no band)");
    expect(restingSpo2(band({ spo2_percent: 97, spo2_age_s: 30 }))).toBe("97 %");
    expect(restingSpo2(band({}))).toBe("measuring…");
    expect(restingSpo2(band({ worn: false }))).toBe("— (band not worn)");
    expect(restingSpo2(band({ connected: false }))).toBe("— (band not connected)");
  });
});
