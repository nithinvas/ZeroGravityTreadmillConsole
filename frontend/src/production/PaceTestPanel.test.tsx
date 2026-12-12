import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { drivingAt } from "../testFixtures";
import type { PaceTestLive, Snapshot } from "../types";
import { PaceReport, PaceTestPanel } from "./PaceTestPanel";
import { TestBeltBar } from "./SessionScreen";

const base: PaceTestLive = {
  state: "finding", limit_kph: 5, belt_kph: 2, steps: 120, warmup_left_s: 0, warmup_restarted: false,
  settling: false, measured_steps: 10, needed_steps: 8, wants_kph: 2.4, suggestion: null,
  matched_s: null, match_needed_s: 20, result: null, warning: null, last: null, saved: false,
};

function serve(live: PaceTestLive) {
  const posts: { url: string; body: unknown }[] = [];
  vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
    if (init?.method === "POST") posts.push({ url, body: JSON.parse(String(init.body)) });
    return new Response(JSON.stringify(live), { status: 200 });
  }));
  return posts;
}

afterEach(() => vi.unstubAllGlobals());

describe("the comfortable speed test", () => {
  it("counts down the warm-up and suggests nothing yet", async () => {
    serve({ ...base, state: "warmup", warmup_left_s: 42 });
    render(<PaceTestPanel />);
    expect(await screen.findByText("Warm-up: 0:42 left")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Apply/ })).toBeNull();
  });

  it("says when a speed change restarted the warm-up", async () => {
    serve({ ...base, state: "warmup", warmup_left_s: 60, warmup_restarted: true });
    render(<PaceTestPanel />);
    expect(await screen.findByText(/warm-up started again/)).toBeInTheDocument();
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
