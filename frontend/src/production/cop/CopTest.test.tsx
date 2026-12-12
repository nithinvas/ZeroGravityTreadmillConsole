import { fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { CopPart, CopPlot, CopTestLive } from "../../types";
import { ButterflyPlot } from "./ButterflyPlot";
import { CopResult } from "./CopResult";
import { CopTestPanel } from "./CopTestPanel";

const PLOT: CopPlot = {
  trace: [[0, -7, 8], [0.1, -3, 2], [0.2, 3, -2], null, [0.4, 7, -8]],
  steps: [[0, "walk", "L", true], [0.6, "walk", "R", true], [1.2, "jog", "L", false]],
  crossings: [[0.2, 0.1], [-0.3, 0.4]],
};

const PART: CopPart = {
  id: 1, test: 1, part: 1, status: "complete", ended_because: "target reached",
  speed_kph: 3, offload_pct: 20, started_at: "2026-12-10T10:00:00+00:00", duration_s: 58, rate_hz: 244,
  metrics: {
    quality: { rate_hz: 244, rate_band: "full", strides: 50, target: 50, enough: true,
               steps: { walk: 100 }, jog_share: 0, belt_known: true, body_weight_kg: 60, reason: "" },
    load: { left_pct: 57, right_pct: 43, asymmetry_pct: 24, more_on: "left" },
    legs: { line_left_cm: 13.6, line_right_cm: 8.5, line_is_foot_frame: true, line_symmetry_index: 0.23 },
    crossings: { n: 46, lateral_sd_cm: 0.5, ap_sd_cm: 0.6, step_width_cm: 14, outside_lanes: 0,
                 kde: { area50_cm2: 1.2, area95_cm2: 4.5, half_cm: 3, points_cm: [[0, 0]],
                        grid: [[0, 0.2, 0], [0.3, 1, 0.3], [0, 0.2, 0]] } },
    drift: { available: true },
    plot: PLOT,
  },
  analysis: {
    answers: [
      { key: "load", question: "Does the person put equal weight on both legs?",
        answer: "More weight goes through the left leg: 57% against 43%.", verdict: "notable",
        basis: ["Left 57%, right 43%"], rule: "15% or more of the larger leg's share is notable.",
        sources: ["sla-mdc"] },
      { key: "legs", question: "Is one leg moving differently from the other?",
        answer: "Yes: the right foot rolls through 38% less.", verdict: "watch",
        basis: ["Line L 13.6 cm, R 8.5 cm"], rule: "Symmetry index 0.10 or more.", sources: [] },
    ],
    notes: ["Slow walking (1.0 km/h): wander is naturally larger."],
    sources: [{ key: "sla-mdc", title: "Step asymmetry MDC", url: "https://x", used_for: "Symmetric within 5%" }],
    disclaimer: "Decision support for the treating therapist.",
  },
};

function live(over: Partial<CopTestLive>): CopTestLive {
  return {
    test_id: 1, state: "recording", settle_remaining_s: null, elapsed_s: 20, max_s: 120,
    target_strides: 50, min_strides: 20, strides: 12, status: "walking", jogging: false,
    rate_hz: 244, rate_band: "full", speed_kph: 3, plot: PLOT, parts: [], result: null, ...over,
  };
}

function serve(get: CopTestLive | null, post?: CopTestLive) {
  const fetchMock = vi.fn(async (_url: string, init?: RequestInit) => ({
    ok: true, status: 200, json: async () => (init?.method === "POST" ? post ?? get : get),
  }));
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

afterEach(() => vi.unstubAllGlobals());

describe("the butterfly plot", () => {
  it("draws the trace, lifting the pen over gaps, with the crossings and density", () => {
    const { container } = render(<ButterflyPlot plot={PLOT} kde={PART.metrics.crossings.kde} />);
    expect(container.querySelectorAll("polyline")).toHaveLength(1);     // the lone point after the gap is not a line
    expect(container.querySelectorAll(".cop-fly-cross")).toHaveLength(2);
    expect(container.querySelectorAll(".cop-fly-kde rect").length).toBeGreaterThan(0);
  });
});

describe("a COP result", () => {
  it("shows the weight split, both lines and the answers", () => {
    render(<CopResult part={PART} file={(n) => `/f/${n}`} />);
    expect(screen.getByText("L 57%")).toBeInTheDocument();
    expect(screen.getByText("8.5 cm")).toBeInTheDocument();
    expect(screen.getByText(/left leg: 57% against 43%/)).toBeInTheDocument();
    expect(screen.getByText("Notable")).toBeInTheDocument();
    expect(screen.getByText(/Slow walking/)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "cop-test-01.csv" })).toHaveAttribute("href", "/f/cop-test-01.csv");
  });

  it("opens the basis, rule and evidence behind an answer", () => {
    render(<CopResult part={PART} />);
    fireEvent.click(screen.getAllByText("Why?")[0]);
    expect(screen.getByText("Left 57%, right 43%")).toBeInTheDocument();
    expect(screen.getByText(/15% or more/)).toBeInTheDocument();
    expect(screen.getByText("Step asymmetry MDC.")).toBeInTheDocument();
  });

  it("says when a test was too short", () => {
    render(<CopResult part={{ ...PART, status: "too_short" }} />);
    expect(screen.getByText("Too short to judge")).toBeInTheDocument();
  });
});

describe("the COP test tab", () => {
  it("asks for the middle of the deck and starts a test", async () => {
    const f = serve(null, live({ state: "settling", settle_remaining_s: 30, plot: null }));
    render(<CopTestPanel sessionId="s1" file={(n) => n} />);
    expect(screen.getByText(/Walk in the middle of the deck, look straight ahead/)).toBeInTheDocument();
    fireEvent.click(await screen.findByText("Start COP test"));
    expect(await screen.findByText(/recording starts in 30 s/)).toBeInTheDocument();
    expect(f).toHaveBeenCalledWith("/api/sessions/current/cop-test/start", expect.objectContaining({ method: "POST" }));
  });

  it("shows progress and the walking status while recording", async () => {
    serve(live({}));
    render(<CopTestPanel sessionId="s1" file={(n) => n} />);
    expect(await screen.findByText("Walking")).toBeInTheDocument();
    expect(screen.getByText("12")).toBeInTheDocument();
    expect(screen.getByText("Stop and save")).toBeInTheDocument();
  });

  it("warns when the patient is jogging and when the board is slow", async () => {
    serve(live({ status: "jogging", jogging: true, rate_band: "reduced", rate_hz: 44 }));
    render(<CopTestPanel sessionId="s1" file={(n) => n} />);
    expect(await screen.findByText(/Slow down to continue/)).toBeInTheDocument();
    expect(screen.getByText(/44 samples a second/)).toBeInTheDocument();
  });

  it("shows the result when done", async () => {
    serve(live({ state: "done", result: PART }));
    render(<CopTestPanel sessionId="s1" file={(n) => n} />);
    expect(await screen.findByText(/left leg: 57% against 43%/)).toBeInTheDocument();
    expect(screen.getByText("Start another test")).toBeInTheDocument();
  });
});
