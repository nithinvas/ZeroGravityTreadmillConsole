import { render, screen } from "@testing-library/react";
import { OffloadPanel } from "./OffloadPanel";
import { BWS_ABSENT, BWS_CALIBRATED } from "../testFixtures";

test("a console without the pump says so instead of offering controls", () => {
  render(<OffloadPanel bws={BWS_ABSENT} />);
  expect(screen.getByText(/number a therapist sets by hand/i)).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: /pump off/i })).not.toBeInTheDocument();
});

test("the warning about the missing watchdog is always on screen", () => {
  // Not a dismissible banner: it stays true for as long as this firmware is on
  // the board, so it is part of the layout.
  render(<OffloadPanel bws={BWS_CALIBRATED} />);
  expect(screen.getByText(/no watchdog/i)).toBeInTheDocument();
  expect(screen.getByText(/no vent/i)).toBeInTheDocument();
  expect(screen.getByText(/weighted dummy/i)).toBeInTheDocument();
});

test("pump off is offered whatever state the pump is in", () => {
  render(<OffloadPanel bws={{ ...BWS_CALIBRATED, state: "fault", fault: "Pressure too high." }} />);
  const off = screen.getByRole("button", { name: /pump off/i });
  expect(off).toBeEnabled();
  expect(screen.getByText(/Pressure too high/)).toBeInTheDocument();
  expect(screen.getByRole("button", { name: /clear and re-arm/i })).toBeInTheDocument();
});

test("driving the pump by hand needs an acknowledgement first", () => {
  render(<OffloadPanel bws={BWS_CALIBRATED} />);
  expect(screen.queryByRole("slider", { name: /pump power/i })).not.toBeInTheDocument();
  expect(screen.getByText(/mains switch is within reach/i)).toBeInTheDocument();
});

test("the offload slider stops at the offload the sweep actually reached", () => {
  render(<OffloadPanel bws={BWS_CALIBRATED} />);
  expect(screen.getByRole("slider", { name: "Offload" })).toHaveAttribute("max", "80");
});

test("holding is refused until the session has been calibrated", () => {
  render(<OffloadPanel bws={{ ...BWS_CALIBRATED, calibrated: false, mapping: null }} />);
  expect(screen.getByRole("button", { name: /^hold$/i })).toBeDisabled();
  expect(screen.getByText(/no pressure to aim for/i)).toBeInTheDocument();
});

test("a saturated sensor is called out rather than shown as a number", () => {
  render(<OffloadPanel bws={{ ...BWS_CALIBRATED, saturated: true, absolute_psi: 15.95 }} />);
  expect(screen.getByText(/SATURATED/)).toBeInTheDocument();
});

test("readings that have stopped arriving are shown as stopped", () => {
  render(<OffloadPanel bws={{ ...BWS_CALIBRATED, pressure_fresh: false }} />);
  expect(screen.getByText("stopped")).toBeInTheDocument();
});

test("the fitted line is shown with its range and why it will not be extended", () => {
  render(<OffloadPanel bws={BWS_CALIBRATED} />);
  expect(screen.getByText(/pressure = 0\.0046\d* × offload%/)).toBeInTheDocument();
  expect(screen.getByText(/refuses rather/i)).toBeInTheDocument();
});

test("a run in progress shows the phase, the prompt and the points so far", () => {
  render(<OffloadPanel bws={{
    ...BWS_CALIBRATED,
    state: "calibrating",
    prompt: "Please stand still — hold the rails lightly, feet flat.",
    calibration: {
      phase: "hold", prompt: "", point_index: 1, points_total: 4,
      target_percent: 55, power_percent: 44, baseline_kg: 99.8, retries: 2,
      error: "", elapsed_s: 51.2, timings: { tare: 2, seat: 16.9, relax: 7.3 },
      recorded: BWS_CALIBRATED.mapping!.points.slice(0, 2),
    },
  }} />);
  expect(screen.getByText("Recording a point")).toBeInTheDocument();
  expect(screen.getByText(/aiming for 55%/)).toBeInTheDocument();
  expect(screen.getByText(/retry 2 of 3/)).toBeInTheDocument();
  expect(screen.getByText(/stand still/i)).toBeInTheDocument();
  expect(screen.getByRole("button", { name: /abort/i })).toBeEnabled();
  expect(screen.getByText("31.1%")).toBeInTheDocument();
  // The per-phase timings are the point of tomorrow's run.
  expect(screen.getByText(/seat 17s/)).toBeInTheDocument();
});

test("the measured offload is labelled as coming from the load cells", () => {
  render(<OffloadPanel bws={{ ...BWS_CALIBRATED, measured_offload: 39.2 }} />);
  expect(screen.getByText("39.2")).toBeInTheDocument();
  expect(screen.getByText(/from the load cells/i)).toBeInTheDocument();
});

test("a refused command is called out, not left to look like a quiet pump", () => {
  render(<OffloadPanel bws={{
    ...BWS_CALIBRATED,
    power_percent: 80,
    commands: { sent: 3, refused: 2, queued: 0 },
  }} />);
  expect(screen.getByText("Commands out")).toBeInTheDocument();
  expect(screen.getByText("3")).toBeInTheDocument();
  expect(screen.getByText(/2 REFUSED/)).toBeInTheDocument();
});

test("no refusals reads as none refused rather than as nothing at all", () => {
  render(<OffloadPanel bws={{
    ...BWS_CALIBRATED,
    commands: { sent: 5, refused: 0, queued: 0 },
  }} />);
  expect(screen.getByText(/none refused/)).toBeInTheDocument();
});

test("while the sensor is silent the panel says the pump is held, not stopped", () => {
  render(<OffloadPanel bws={{ ...BWS_CALIBRATED, pressure_fresh: false, pressure_silent_s: 12,
                              stops_pump_without_pressure: false }} />);
  expect(screen.getByText(/none for 12 s — pump held/)).toBeInTheDocument();
  expect(screen.getByText(/stop arriving, the pump keeps running/i)).toBeInTheDocument();
});

test("the pressure sensor log has its own section", () => {
  render(<OffloadPanel bws={BWS_CALIBRATED} />);
  expect(screen.getByRole("heading", { name: /pressure sensor log/i })).toBeInTheDocument();
  expect(screen.getByRole("region", { name: /pressure packets/i })).toBeInTheDocument();
});

test("driving by hand says plainly that the pressure sensor is not used", () => {
  render(<OffloadPanel bws={BWS_CALIBRATED} />);
  expect(screen.getByText(/play no part here/i)).toBeInTheDocument();
  expect(screen.getByText(/except when driving by hand/i)).toBeInTheDocument();
});
