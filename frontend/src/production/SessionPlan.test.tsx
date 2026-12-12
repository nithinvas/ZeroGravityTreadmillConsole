import { fireEvent, render, screen } from "@testing-library/react";
import { useState } from "react";
import { expect, it } from "vitest";
import { DEFAULT_PLAN, type SessionPlan, SessionPlanCard } from "./SessionPlan";

function Harness({ onPlan }: { onPlan: (p: SessionPlan) => void }) {
  const [plan, setPlan] = useState(DEFAULT_PLAN);
  return <SessionPlanCard plan={plan} onChange={(p) => { setPlan(p); onPlan(p); }} minKph={0.5} maxKph={6} />;
}

it("collects duration, starting speed and a baseline pain score", () => {
  let last = DEFAULT_PLAN;
  render(<Harness onPlan={(p) => { last = p; }} />);
  fireEvent.click(screen.getByRole("button", { name: "20 min" }));
  fireEvent.click(screen.getByRole("button", { name: "1.5" }));
  fireEvent.click(screen.getByRole("group", { name: "Pain before starting" }).querySelectorAll("button")[3]);
  expect(last).toMatchObject({ durationMin: 20, startSpeedKph: 1.5, baselinePain: 3 });
  fireEvent.click(screen.getByRole("button", { name: "No countdown" }));
  expect(last.durationMin).toBeNull();
});

it("a test asks only for the comfortable speed: no countdown, incline or pain", () => {
  render(<SessionPlanCard plan={DEFAULT_PLAN} onChange={() => undefined} test />);
  expect(screen.getByText("Comfortable speed")).toBeInTheDocument();
  expect(screen.getByText(/Select a speed you can walk at comfortably/)).toBeInTheDocument();
  expect(screen.queryByText("Session plan")).toBeNull();
  expect(screen.queryByText("Duration")).toBeNull();
  expect(screen.queryByText("Incline")).toBeNull();
  expect(screen.queryByRole("group", { name: "Pain before starting" })).toBeNull();
});
