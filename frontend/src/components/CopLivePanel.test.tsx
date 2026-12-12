import { render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { CopLivePanel } from "./CopLivePanel";

afterEach(() => vi.restoreAllMocks());

const base = {
  seq: 3, zeroed: false, deck: { length_m: 0.78, width_m: 0.46 }, rate_hz: 244, nominal_rate_hz: 244.14, calibrated: true,
  points: [[1, 0.0, 0.0, 0.0, 70], [2, 0.02, 0.01, 0.0, 70], [3, 0.04, 0.02, 0.01, 70]],
  corners: [
    { name: "TL", where: "front-left", kg: 30, share: 0.43 }, { name: "TR", where: "front-right", kg: 15, share: 0.21 },
    { name: "BR", where: "back-right", kg: 10, share: 0.14 }, { name: "BL", where: "back-left", kg: 15, share: 0.21 },
  ],
};

function serve(body: object) {
  vi.spyOn(globalThis, "fetch").mockImplementation(async () =>
    new Response(JSON.stringify(body), { status: 200, headers: { "content-type": "application/json" } }));
}

it("tells a walker off to one side which way to move, and reads load separately from position", async () => {
  serve({ ...base, metrics: { state: "walking", load_kg: 70, spread_m: 0.15, centre_x_m: 0.07, centre_y_m: 0.0,
    left_lane_m: 0.0, right_lane_m: 0.14, right_share: 0.6, crossings: 12, crossing_y_m: 0.04, steadiness_m: 0.012,
    centred: false, off_centre: true } });
  render(<CopLivePanel />);
  expect(await screen.findByRole("status")).toHaveTextContent("7.0 cm to the right of the middle — move left");
  expect(screen.getByText("40 / 60 %")).toBeInTheDocument();
  expect(screen.getByText("± 1.2 cm")).toBeInTheDocument();
});

it("highlights the heaviest corner for the wiring check and warns when the board is slow", async () => {
  serve({ ...base, rate_hz: 45, metrics: { state: "standing", load_kg: 70, centre_x_m: 0.0, centre_y_m: 0.1,
    sway_speed_m_s: 0.01, sway_x_m: 0.002, sway_y_m: 0.002, centred: true, off_centre: false } });
  render(<CopLivePanel />);
  expect(await screen.findByText(/sending 45 samples a second instead of 244/)).toBeInTheDocument();
  expect(screen.getByText("TL · front-left").closest(".cop-corner")).toHaveClass("on");
  expect(screen.getByText(/Centred ✓/)).toBeInTheDocument();
});
