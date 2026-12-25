import { act, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import type { SessionLive, Snapshot } from "../types";
import { SessionScreen } from "./SessionScreen";

const post = vi.fn(async (_path: string, _body?: object) => ({ meta: { id: "s1" } }));
vi.mock("../api", () => ({ postJson: (p: string, b?: object) => post(p, b), getJson: vi.fn(async () => null) }));

const TREADMILL = {
  connected: true, has_control: true, running: true, can_start: false, can_stop: true,
  can_change_speed: true, target_speed_kph: 2.0, reported_speed_kph: 2.0,
  target_incline_percent: 0, reported_incline_percent: 0, limits: null,
};

function session(kind = "therapy"): SessionLive {
  return {
    id: "s1", elapsed_s: 60,
    details: { patient_name: "Test Patient", patient_id: "P1", kind },
    condition: { speed_kph: 2.0, activity: "walk", bws_percent: 0 },
    gait: { prompt: null, steps_accepted: 0, steps_total: 0, cadence_spm: null, step_length_m: null },
    weight_bearing: { limit_kg: null },
    feet: { quality: "unusable", reason: "", body_weight_kg: 0, samples: [] },
    operation: null,
  } as unknown as SessionLive;
}

beforeEach(() => post.mockClear());
afterEach(() => vi.useRealTimers());

it("a therapy session has Cancel session beside End session and save, and it takes two taps", async () => {
  const onCancelled = vi.fn();
  const snapshot = { treadmill: TREADMILL, bws: null, band: null } as unknown as Snapshot;
  render(<SessionScreen snapshot={snapshot} session={session()} onFinished={vi.fn()} onCancelled={onCancelled} />);
  const cancel = screen.getByRole("button", { name: "Cancel session" });
  const end = screen.getByRole("button", { name: "End session and save" });
  expect(cancel.nextElementSibling).toBe(end);                 // right beside it
  expect(cancel.className).toContain("ghost");                 // grey, not red like End
  fireEvent.click(cancel);
  expect(post).not.toHaveBeenCalled();                         // one tap only asks
  fireEvent.click(screen.getByRole("button", { name: "Tap again to discard (not saved)" }));
  await vi.waitFor(() => expect(post).toHaveBeenCalledWith("/api/sessions/current/cancel", {}));
  await vi.waitFor(() => expect(onCancelled).toHaveBeenCalled());
});

it("the first tap is forgotten after a few seconds", () => {
  vi.useFakeTimers();
  const snapshot = { treadmill: TREADMILL, bws: null, band: null } as unknown as Snapshot;
  render(<SessionScreen snapshot={snapshot} session={session()} onFinished={vi.fn()} />);
  fireEvent.click(screen.getByRole("button", { name: "Cancel session" }));
  expect(screen.getByRole("button", { name: "Tap again to discard (not saved)" })).toBeInTheDocument();
  act(() => { vi.advanceTimersByTime(6500); });
  expect(screen.getByRole("button", { name: "Cancel session" })).toBeInTheDocument();
});
