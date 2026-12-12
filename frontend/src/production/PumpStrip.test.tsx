import { fireEvent, render, screen } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { BWS_ABSENT, BWS_CALIBRATED } from "../testFixtures";
import type { BwsState, Snapshot } from "../types";
import { PumpStrip } from "./SessionScreen";

/**
 * Mid-session, the board drops and the pump stops. The walk goes on; this strip
 * is the one-tap way back to the offload, whatever else is on the screen.
 */

const snap = (bws: BwsState, link = "streaming"): Snapshot =>
  ({ bws, link: { state: link } }) as unknown as Snapshot;

const DROPPED: BwsState = { ...BWS_CALIBRATED, state: "fault", power_percent: 0,
  fault: "The board disconnected while the pump was running." };

it("says nothing while the pump is fine", () => {
  const { container } = render(<PumpStrip snapshot={snap(BWS_CALIBRATED)} bws={40} send={vi.fn()} />);
  expect(container).toBeEmptyDOMElement();
});

it("says nothing on a machine with no pump", () => {
  const { container } = render(<PumpStrip snapshot={snap(BWS_ABSENT)} bws={0} send={vi.fn()} />);
  expect(container).toBeEmptyDOMElement();
});

it("after a board drop, clears and resumes the session's offload in one tap", async () => {
  const send = vi.fn(async (_path: string, _body?: object) => ({}));
  render(<PumpStrip snapshot={snap(DROPPED)} bws={40} send={send} />);
  expect(screen.getByText(/still recording/i)).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: /clear and hold 40% again/i }));
  await vi.waitFor(() => expect(send).toHaveBeenCalledTimes(2));
  expect(send.mock.calls[0][0]).toBe("/api/bws/rearm");
  expect(send.mock.calls[1]).toEqual(["/api/bws/offload", { percent: 40 }]);
});

it("does not try to resume until the board is back, but can always clear", () => {
  render(<PumpStrip snapshot={snap(DROPPED, "waiting")} bws={40} send={vi.fn()} />);
  expect(screen.getByRole("button", { name: /clear and hold 40% again/i })).toBeDisabled();
  expect(screen.getByRole("button", { name: /^clear and re-arm$/i })).toBeEnabled();
  expect(screen.getByText(/waiting for the board/i)).toBeInTheDocument();
});

it("stops after a refused clear rather than starting the pump", async () => {
  const send = vi.fn(async (_path: string, _body?: object) => undefined); // a refusal
  render(<PumpStrip snapshot={snap(DROPPED)} bws={40} send={send} />);
  fireEvent.click(screen.getByRole("button", { name: /clear and hold 40% again/i }));
  await vi.waitFor(() => expect(send).toHaveBeenCalledTimes(1));
});
