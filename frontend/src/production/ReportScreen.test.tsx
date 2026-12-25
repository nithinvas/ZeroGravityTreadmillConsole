import { render, screen } from "@testing-library/react";
import { expect, it } from "vitest";
import type { OperationSummary } from "../types";
import { OperationTiles } from "./ReportScreen";

const op: OperationSummary = {
  kcal: 40, belt_distance_m: 600, moving_s: 600, average_speed_kph: 3.6, average_mets: 3,
  planned_s: 600, pain_start: null, pain_peak: null, pain_end: null, effort_peak: null, ratings: [],
  vitals: { heart_rate_mean: 96.4, heart_rate_min: 80, heart_rate_max: 118,
            resting_spo2_percent: 97, skin_temp_mean: 33, readings: 600 },
};

it("reports heart rate over the session and the resting SpO2", () => {
  render(<OperationTiles op={op} />);
  expect(screen.getByText("96 · 118 bpm")).toBeInTheDocument();
  expect(screen.getByText("97 %")).toBeInTheDocument();
});

it("says so when the band gave nothing", () => {
  render(<OperationTiles op={{ ...op, vitals: null }} />);
  expect(screen.getByText("Resting SpO₂").parentElement).toHaveTextContent("—");
});
