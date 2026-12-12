import { fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { NO_TREADMILL, drivingAt } from "../testFixtures";
import type { SessionLive, TreadmillState } from "../types";
import { BeltBanner, BeltCheck, TreadmillChip, beltAllowsStart, beltStatus } from "./treadmill";

/**
 * The treadmill link as therapists see it. The console connects by itself;
 * these screens exist for when it cannot, and above all for a link lost
 * mid-walk, when only the treadmill's own STOP reaches the belt.
 */

let fetchMock: ReturnType<typeof vi.fn>;
beforeEach(() => {
  fetchMock = vi.fn(async () => ({ ok: true, json: async () => ({}) }));
  vi.stubGlobal("fetch", fetchMock);
});
afterEach(() => vi.unstubAllGlobals());

const CONNECTED = drivingAt(2);
const NOT_FOUND: TreadmillState = { ...NO_TREADMILL, state: "failed", retry_in_s: 8, auto_connect: true,
  detail: "No treadmill found." };
const LOST: TreadmillState = { ...NO_TREADMILL, state: "failed", link_lost: true, running: true, retry_in_s: 2 };
const session = (belt_controlled: boolean) => ({ belt_controlled }) as unknown as SessionLive;

it("says connected quietly, and gives the reason and a way out when not", () => {
  expect(beltStatus(CONNECTED)).toMatchObject({ tone: "ok", canConnect: false });
  expect(beltStatus(NOT_FOUND)).toMatchObject({ tone: "warn", text: "Treadmill not found", canConnect: true });
  expect(beltStatus(NOT_FOUND).todo).toMatch(/trying again in 8 s/i);
  expect(beltStatus(LOST)).toMatchObject({ tone: "bad", text: "Treadmill connection lost" });
  expect(beltStatus({ ...NO_TREADMILL, auto_connect: false }).text).toBe("Treadmill disconnected");
  expect(beltStatus({ ...NO_TREADMILL, available: false }).tone).toBe("off");
});

it("the top-bar chip connects in one tap", async () => {
  render(<TreadmillChip treadmill={NOT_FOUND} />);
  fireEvent.click(screen.getByRole("button", { name: "Connect" }));
  await vi.waitFor(() => expect(fetchMock).toHaveBeenCalled());
  expect(fetchMock.mock.calls[0][0]).toBe("/api/treadmill/connect");
});

it("the chip says nothing while the treadmill works, and is absent with no belt control at all", () => {
  const { rerender, container } = render(<TreadmillChip treadmill={CONNECTED} />);
  expect(container).toBeEmptyDOMElement();       // only a fault is worth the space
  rerender(<TreadmillChip treadmill={{ ...NO_TREADMILL, available: false }} />);
  expect(container).toBeEmptyDOMElement();
});

it("a session starts without the belt only when someone chooses it", () => {
  expect(beltAllowsStart(CONNECTED, false)).toBe(true);
  expect(beltAllowsStart(NOT_FOUND, false)).toBe(false);
  expect(beltAllowsStart(NOT_FOUND, true)).toBe(true);
  expect(beltAllowsStart({ ...NO_TREADMILL, available: false }, false)).toBe(true);

  const choose = vi.fn();
  render(<BeltCheck treadmill={NOT_FOUND} withoutBelt={false} onWithoutBelt={choose} />);
  fireEvent.click(screen.getByRole("checkbox", { name: /start without belt control/i }));
  expect(choose).toHaveBeenCalledWith(true);
});

it("the wizard check is silent when the treadmill is connected", () => {
  const { container } = render(<BeltCheck treadmill={CONNECTED} withoutBelt={false} onWithoutBelt={vi.fn()} />);
  expect(container).toBeEmptyDOMElement();
});

it("mid-session, a lost link is an alarm pointing at the treadmill's own STOP", () => {
  render(<BeltBanner treadmill={LOST} session={session(true)} />);
  expect(screen.getByRole("alert")).toHaveTextContent(/treadmill's own STOP/);
  expect(screen.getByRole("button", { name: /reconnect now/i })).toBeInTheDocument();
});

it("a session started without the belt gets a calm note instead", () => {
  render(<BeltBanner treadmill={NOT_FOUND} session={session(false)} />);
  expect(screen.queryByRole("alert")).toBeNull();
  expect(screen.getByRole("status")).toHaveTextContent(/treadmill's own panel/);
});

it("the banner disappears once control is back", () => {
  const { container } = render(<BeltBanner treadmill={CONNECTED} session={session(true)} />);
  expect(container).toBeEmptyDOMElement();
});
