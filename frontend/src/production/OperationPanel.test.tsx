import { fireEvent, render, screen } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { BWS_ABSENT, BWS_CALIBRATED } from "../testFixtures";
import type { BwsState, OperationLive, SessionLive, Snapshot } from "../types";
import { mmss, OperationPanel, ratingAdvice } from "./OperationPanel";
import { SessionControls } from "./SessionControls";

const OP: OperationLive = {
  planned_s: 600, active_s: 159, remaining_s: 441, ending_soon: false, time_up: false,
  kcal: 21.4, belt_distance_m: 320, laps: 0.8, pace_min_per_km: 30, average_mets: 2.1,
  heart_rate_bpm: null, pain: null, pain_baseline: null, effort: null, ratings: [],
};

const TREADMILL = {
  connected: true, has_control: true, running: true, can_start: false, can_stop: true,
  can_change_speed: true, target_speed_kph: 2.0, reported_speed_kph: 2.0,
  target_incline_percent: 0, reported_incline_percent: 0,
  limits: { min_speed_kph: 0.5, max_speed_kph: 6, speed_step_kph: 0.1,
            min_incline_percent: 0, max_incline_percent: 15, incline_step_percent: 1 },
};

function setup(op: Partial<OperationLive> = {}, bws: BwsState = BWS_ABSENT) {
  const session = {
    elapsed_s: 170, condition: { speed_kph: 2.0, activity: "walk", bws_percent: 40 },
    gait: { steps_accepted: 212, cadence_spm: 64, step_length_m: 0.42 },
    operation: { ...OP, ...op },
  } as unknown as SessionLive;
  const snapshot = { treadmill: TREADMILL, bws } as unknown as Snapshot;
  const send = vi.fn(async (_path: string, _body?: object) => ({}));
  render(<OperationPanel snapshot={snapshot} session={session} send={send} />);
  return send;
}

function setupControls(bws: BwsState = BWS_ABSENT) {
  const session = {
    elapsed_s: 170, condition: { speed_kph: 2.0, activity: "walk", bws_percent: 40 },
  } as unknown as SessionLive;
  const snapshot = { treadmill: TREADMILL, bws } as unknown as Snapshot;
  const send = vi.fn(async (_path: string, _body?: object) => ({}));
  render(<SessionControls snapshot={snapshot} session={session} send={send} />);
  return send;
}

it("formats minutes and seconds", () => {
  expect(mmss(441)).toBe("07:21");
  expect(mmss(null)).toBe("—");
});

it("shows the countdown and an estimated calorie figure, without pace, laps or controls", () => {
  setup();
  expect(screen.getByRole("timer")).toHaveTextContent("07:21");
  expect(screen.getByText("of 10:00 planned")).toBeInTheDocument();
  expect(screen.getByText("≈ 21")).toBeInTheDocument();
  // Pace and laps were the speed and the distance again; the controls are in the bar above.
  expect(screen.queryByText("Pace")).toBeNull();
  expect(screen.queryByText("Total laps")).toBeNull();
  expect(screen.queryByRole("group", { name: "Speed presets" })).toBeNull();
  expect(screen.queryByText("Step length")).toBeNull();
  // No wrist band on this console: both readings say so.
  expect(screen.getAllByText("no band")).toHaveLength(2);
});

it("shows the wrist band's heart rate and skin temperature, and no SpO2 in the session", () => {
  setup({
    heart_rate_bpm: 74,
    vitals: {
      registered: true, connected: true, worn: true, measuring: true,
      heart_rate_bpm: 74, heart_rate_age_s: 1, spo2_percent: 97, spo2_age_s: 480,
      skin_temp_c: 33.1, skin_temp_age_s: 2,
    },
  });
  expect(screen.getByText("74")).toBeInTheDocument();
  expect(screen.getByText("33.1")).toBeInTheDocument();
  // SpO2 is measured once, at rest, in the onboarding: not on the session screen.
  expect(screen.queryByText("SpO₂")).toBeNull();
  expect(screen.queryByText("97")).toBeNull();
});

it("says when the band is not worn", () => {
  setup({
    vitals: {
      registered: true, connected: true, worn: false, measuring: false,
      heart_rate_bpm: null, heart_rate_age_s: null, spo2_percent: null, spo2_age_s: null,
      skin_temp_c: 26.5, skin_temp_age_s: 1,
    },
  });
  expect(screen.getAllByText("band not worn")).toHaveLength(1);
  expect(screen.getByText("26.5")).toBeInTheDocument();
});


it("tapping pain records it", async () => {
  const send = setup();
  fireEvent.click(screen.getAllByRole("group", { name: "Pain" })[0].querySelectorAll("button")[4]);
  await vi.waitFor(() => expect(send).toHaveBeenCalledWith("/api/sessions/current/rating", { kind: "pain", value: 4 }));
});

it("offloads above this patient's calibration cannot be chosen", () => {
  setupControls({ ...BWS_CALIBRATED, state: "holding", target_offload: 40,
              mapping: { ...BWS_CALIBRATED.mapping!, max_offload_percent: 45 } });
  const group = screen.getByRole("group", { name: "Offload presets" });
  const b = (n: string) => Array.from(group.querySelectorAll("button")).find((x) => x.textContent === n)!;
  expect(b("50")).toBeDisabled();
  expect(b("40")).toBeEnabled();
  expect(b("0")).toBeEnabled();
});

it("warns before the end and offers more time", async () => {
  const send = setup({ remaining_s: 6, ending_soon: true });
  expect(screen.getByRole("alert")).toHaveTextContent("Slowing down in 6 s");
  fireEvent.click(screen.getByRole("button", { name: "+5 min" }));
  await vi.waitFor(() => expect(send).toHaveBeenCalledWith("/api/sessions/current/extend", { minutes: 5 }));
});

it("advises on a pain rise, but never acts on it", () => {
  const pain = (value: number) => ({ t_s: 100, kind: "pain" as const, value, speed_kph: 2, offload_percent: 40, note: "" });
  expect(ratingAdvice({ ...OP, pain: pain(4), pain_baseline: 2 })).toMatch(/up 2 points/);
  expect(ratingAdvice({ ...OP, pain: pain(3), pain_baseline: 2 })).toBeNull();
  expect(ratingAdvice({ ...OP, pain: pain(7), pain_baseline: null })).toMatch(/7 or more/);
  expect(ratingAdvice({ ...OP, effort: { ...pain(8), kind: "effort" } })).toMatch(/very hard/);
});
