import { fireEvent, render, screen } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { drivingAt } from "../testFixtures";
import type { Snapshot } from "../types";
import { TestBeltBar } from "./SessionScreen";

it("the test screen changes speed from its own bar, with no Operation tab needed", () => {
  const send = vi.fn(async () => undefined);
  const snapshot = { treadmill: drivingAt(1.5) } as unknown as Snapshot;
  render(<TestBeltBar snapshot={snapshot} send={send} />);
  expect(screen.getByText("1.5")).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Faster" }));
  expect(send).toHaveBeenCalledWith("/api/treadmill/speed", { steps: 1 });
});
