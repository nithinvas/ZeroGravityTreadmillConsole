import { render, screen } from "@testing-library/react";
import { expect, it } from "vitest";
import type { GaitTiming, SessionLive } from "../types";
import { GaitPanel, TimingTable } from "./GaitPanel";

const foot = (stance: number, single: number) => ({
  stance_s: stance, swing_s: 1.2 - stance, single_support_s: single, stride_s: 1.2,
  stance_pct: (100 * stance) / 1.2, n: 8,
});

const TIMING: GaitTiming = {
  available: true, reason: null, left: foot(0.78, 0.5), right: foot(0.66, 0.38),
  double_support_pct: 22, running: false,
  stance_ratio: 1.18, stance_shorter: "right", single_support_ratio: 1.32, single_support_shorter: "right",
  swing_ratio: 1.29, swing_shorter: "left",
};

function session(timing?: GaitTiming, limit: number | null = null): SessionLive {
  return {
    gait: { cadence_spm: 98, step_length_m: 0.41, stride_length_m: 0.83 },
    timing,
    weight_bearing: { quality: "good", reason: "", left_kg: 40, right_kg: 38, combined_kg: null,
                      left_pct_bw: 50, right_pct_bw: 48, combined_pct_bw: null, body_weight_kg: 80,
                      limit_kg: limit, steps: 20, steps_over: 0, separation: 0.6 },
    feet: { quality: "unusable", reason: "waiting", body_weight_kg: 0, samples: [] },
  } as unknown as SessionLive;
}

it("shows left and right stance, and calls out the shorter side", () => {
  render(<TimingTable timing={TIMING} />);
  expect(screen.getByText("Stance time")).toBeInTheDocument();
  expect(screen.getByText("right 18% shorter")).toBeInTheDocument();
  expect(screen.getByText("right 32% shorter")).toBeInTheDocument();
  expect(screen.getByText(/not yet checked against a reference/)).toBeInTheDocument();
});

it("says why when step timing is not available", () => {
  render(<TimingTable timing={{ available: false, reason: "Waiting for clear steps on both feet" }} />);
  expect(screen.getByText("Waiting for clear steps on both feet")).toBeInTheDocument();
});

it("running has no double support", () => {
  render(<TimingTable timing={{ ...TIMING, running: true, double_support_pct: 0 }} />);
  expect(screen.getByText("none (running)")).toBeInTheDocument();
});

it("the gait tab has the step figures, timing and per-leg load", () => {
  render(<GaitPanel session={session(TIMING)} />);
  expect(screen.getByText("Cadence")).toBeInTheDocument();
  expect(screen.getByText("Stride length")).toBeInTheDocument();
  expect(screen.getByText("Step timing", { exact: false })).toBeInTheDocument();
  expect(screen.getByText("Peak load per leg")).toBeInTheDocument();
  expect(screen.getByText("Left / right balance")).toBeInTheDocument();
  expect(screen.getByLabelText("Left and right stance time over time")).toBeInTheDocument();
  expect(screen.getByText("Peak load · left leg")).toBeInTheDocument();
});

it("with a weight-bearing limit, per-leg load is on the Session tab instead", () => {
  render(<GaitPanel session={session(TIMING, 20)} />);
  expect(screen.queryByText("Peak load · left leg")).toBeNull();
});
