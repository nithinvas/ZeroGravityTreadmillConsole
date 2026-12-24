import { fireEvent, render, screen } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { drivingAt } from "../testFixtures";
import type { Snapshot } from "../types";
import { BeltDock } from "./BeltDock";

function setup(kph: number, props: { presets?: boolean; maxKph?: number } = {}) {
  const send = vi.fn(async (_path: string, _body?: object) => undefined);
  const snapshot = { treadmill: drivingAt(kph) } as unknown as Snapshot;
  render(<BeltDock snapshot={snapshot} send={send} {...props} />);
  return send;
}

it("has the walker's controls: speed down and up, pause, and STOP BELT", () => {
  const send = setup(2.0);
  expect(screen.getByText("2.0")).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Faster" }));
  expect(send).toHaveBeenCalledWith("/api/treadmill/speed", { steps: 1 });
  fireEvent.click(screen.getByRole("button", { name: "■ STOP BELT" }));
  expect(send).toHaveBeenCalledWith("/api/treadmill/stop");
  expect(screen.getByRole("button", { name: /Pause belt/ })).toBeInTheDocument();
});

it("a speed preset sets that speed", async () => {
  const send = setup(2.0, { presets: true });
  fireEvent.click(screen.getByRole("button", { name: "3.0" }));
  await vi.waitFor(() => expect(send).toHaveBeenCalledWith("/api/treadmill/speed", { kph: 3 }));
});

it("a test's ceiling stops Faster and the presets above it", () => {
  setup(3.0, { presets: true, maxKph: 3 });
  expect(screen.getByRole("button", { name: "Faster" })).toBeDisabled();
  expect(screen.queryByRole("button", { name: "4.0" })).toBeNull();
});
