import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { drivingAt } from "../testFixtures";
import type { PaceTestLive, Snapshot } from "../types";
import { PaceReport, PaceTestPanel } from "./PaceTestPanel";
import { TestBeltBar } from "./SessionScreen";

const base: PaceTestLive = {
  state: "finding", limit_kph: 5, auto: false, paused: false, action: null, belt_kph: 2, warmup_s: 5,
  steps: 120, warmup_left_s: 0, warmup_restarted: false,
  settling: false, measured_steps: 10, needed_steps: 8, wants_kph: 2.4, suggestion: null,
  matched_s: null, match_needed_s: 20, steady_s: null, steady_needed_s: 30,
  result: null, warning: null, last: null, saved: false, pos_m: null, zone_back_m: 0.06, zone_front_m: 0.1, at_start: false,
};
const auto: PaceTestLive = { ...base, auto: true, wants_kph: 2.6, steady_s: 4 };

function serve(live: PaceTestLive) {
  const posts: { url: string; body: unknown }[] = [];
  vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
    if (init?.method === "POST") posts.push({ url, body: JSON.parse(String(init.body)) });
    return new Response(JSON.stringify(live), { status: 200 });
  }));
  return posts;
}

afterEach(() => vi.unstubAllGlobals());

describe("the comfortable speed test, automatic", () => {
  it("says the belt is speeding up because the walker is ahead of the line", async () => {
    serve({ ...auto, action: "faster", pos_m: 0.15 });
    render(<PaceTestPanel />);
    expect(await screen.findByText("Speeding up")).toBeInTheDocument();
    expect(screen.getByText(/walker is ahead of the centre line/)).toBeInTheDocument();
    expect(screen.getByRole("img", { name: "Walker position: ahead of the line" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Apply/ })).toBeNull();
  });

  it("counts toward the result while the speed holds", async () => {
    serve({ ...auto, action: "holding", steady_s: 20 });
    render(<PaceTestPanel />);
    expect(await screen.findByText("Holding this speed")).toBeInTheDocument();
    expect(screen.getByText(/10 s to go/)).toBeInTheDocument();
  });

  it("after a speed change by hand, offers to resume", async () => {
    const posts = serve({ ...auto, paused: true });
    render(<PaceTestPanel />);
    fireEvent.click(await screen.findByRole("button", { name: "Resume automatic" }));
    await waitFor(() => expect(posts).toEqual([
      { url: "/api/sessions/current/pace-test/mode", body: { auto: true } },
    ]));
  });

  it("can switch to suggestions only", async () => {
    const posts = serve({ ...auto, action: "holding" });
    render(<PaceTestPanel />);
    fireEvent.click(await screen.findByRole("button", { name: "Switch to suggestions only" }));
    await waitFor(() => expect(posts[0]).toEqual(
      { url: "/api/sessions/current/pace-test/mode", body: { auto: false } }));
  });

  it("says it never starts a stopped belt", async () => {
    serve({ ...auto, belt_kph: null });
    render(<PaceTestPanel />);
    expect(await screen.findByText("The belt is stopped")).toBeInTheDocument();
  });

  it("shows the belt's speed big", async () => {
    serve({ ...auto, action: "holding", belt_kph: 3.7 });
    render(<PaceTestPanel />);
    expect(await screen.findByLabelText("Belt speed 3.7 km/h")).toBeInTheDocument();
  });

  it("asks the walker to step ahead while still at the start speed", async () => {
    serve({ ...auto, action: "holding", at_start: true, steady_needed_s: 45, pos_m: 0.02 });
    render(<PaceTestPanel />);
    expect(await screen.findByText("Step ahead of the line to start")).toBeInTheDocument();
    expect(screen.getByText(/for 45 seconds makes it the comfortable speed/)).toBeInTheDocument();
  });

  it("counts a walker 8 cm ahead as on the line: the zone is wider in front", async () => {
    serve({ ...auto, action: "holding", pos_m: 0.08 });
    render(<PaceTestPanel />);
    expect(await screen.findByRole("img", { name: "Walker position: on the line" })).toBeInTheDocument();
  });

  it("says when the result is in, so the screen can drop Cancel", async () => {
    serve({ ...auto, state: "found", result: { kph: 4.3, capped: false, estimate_kph: 4.3,
                                              offload_percent: 0, found_at_s: 90, how: "steady" } });
    const onFound = vi.fn();
    render(<PaceTestPanel onFound={onFound} />);
    await waitFor(() => expect(onFound).toHaveBeenLastCalledWith(true));
  });

  it("tells the walker how to steer", async () => {
    serve(auto);
    render(<PaceTestPanel />);
    expect(await screen.findByText(/step ahead of the centre line to go/)).toBeInTheDocument();
  });

  it("shows the walker on the line inside the still zone", async () => {
    serve({ ...auto, action: "holding", pos_m: 0.03 });
    render(<PaceTestPanel />);
    expect(await screen.findByRole("img", { name: "Walker position: on the line" })).toBeInTheDocument();
  });
});

describe("the comfortable speed test", () => {
  it("asks the walker to walk naturally when only suggesting", async () => {
    serve(base);
    render(<PaceTestPanel />);
    expect(await screen.findByText(/Don't try to push/)).toBeInTheDocument();
  });

  it("takes a few seconds to start and suggests nothing yet", async () => {
    serve({ ...base, state: "warmup", warmup_left_s: 3 });
    render(<PaceTestPanel />);
    expect(await screen.findByText("Starting in 3 s")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Apply/ })).toBeNull();
  });

  it("says when a speed change restarted the start", async () => {
    serve({ ...base, state: "warmup", warmup_left_s: 5, warmup_restarted: true });
    render(<PaceTestPanel />);
    expect(await screen.findByText(/it is starting again/)).toBeInTheDocument();
  });

  it("offers a faster speed, and Apply sends exactly that", async () => {
    const posts = serve({ ...base, suggestion: { kph: 2.4, change: "faster", wants_kph: 2.6, limited: false } });
    render(<PaceTestPanel />);
    expect(await screen.findByText("Walking faster than the belt")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Apply 2.4 km/h" }));
    await waitFor(() => expect(posts).toEqual([
      { url: "/api/sessions/current/pace-test/apply", body: { kph: 2.4 } },
    ]));
    expect(screen.getByText(/only changes when you tap Apply/)).toBeInTheDocument();
  });

  it("says when the walker wants more than 5 km/h", async () => {
    serve({ ...base, belt_kph: 4.5, suggestion: { kph: 5, change: "faster", wants_kph: 6.2, limited: true } });
    render(<PaceTestPanel />);
    expect(await screen.findByText("This test stops at 5 km/h.")).toBeInTheDocument();
  });

  it("asks the walker to let go of the rails, and offers nothing meanwhile", async () => {
    serve({ ...base, warning: { kind: "rails", text: "Hands off the rails, please.", todo: "Holding on…" } });
    render(<PaceTestPanel />);
    expect(await screen.findByRole("alert")).toHaveTextContent("Hands off the rails");
  });

  it("holds a speed that looks right before calling it", async () => {
    serve({ ...base, matched_s: 12 });
    render(<PaceTestPanel />);
    expect(await screen.findByText("The speed looks right")).toBeInTheDocument();
    expect(screen.getByText(/8 more seconds/)).toBeInTheDocument();
  });

  it("shows the result, and the last one to compare", async () => {
    serve({ ...base, state: "found",
            result: { kph: 2.5, capped: false, estimate_kph: 2.52, offload_percent: 20, found_at_s: 140 },
            last: { session_id: "S1", started_at: "2026-12-03T10:00:00+00:00", kph: 2.2, offload_percent: 20 } });
    render(<PaceTestPanel />);
    expect(await screen.findByText("Comfortable speed")).toBeInTheDocument();
    expect(screen.getByText(/Last time: 2.2 km\/h/)).toBeInTheDocument();
    expect(screen.getByText(/End test and save/)).toBeInTheDocument();
  });

  it("puts the result on the report, or says it was not found", () => {
    const { rerender } = render(<PaceReport saved={{ status: "complete", started_at: "", warmup_pos_m: 0,
      applies: [{ t: 80, kph: 2.4, from_kph: 2 }],
      result: { kph: 2.4, capped: false, estimate_kph: 2.4, offload_percent: 20, found_at_s: 120 } }} />);
    expect(screen.getByText(/Found after 1 speed change\./)).toBeInTheDocument();
    rerender(<PaceReport saved={{ status: "incomplete", started_at: "", warmup_pos_m: null, applies: [], result: null }} />);
    expect(screen.getByText(/Not found/)).toBeInTheDocument();
  });

  it("the speed bar stops at the test's 5 km/h", () => {
    const snapshot = { treadmill: drivingAt(5) } as unknown as Snapshot;
    render(<TestBeltBar snapshot={snapshot} send={vi.fn(async () => undefined)} maxKph={5} />);
    expect(screen.getByRole("button", { name: "Faster" })).toBeDisabled();
    expect(screen.getByText(/max 5/)).toBeInTheDocument();
  });
});
