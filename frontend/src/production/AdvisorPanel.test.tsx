import { fireEvent, render, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { AdvisorPanel, type AdvisorReport, formatValue } from "./AdvisorPanel";

const REPORT: AdvisorReport = {
  engine: "advisor 1.0.0",
  generated_at: "2026-11-21T10:00:00+05:30",
  headline: "Improving",
  summary: "Test Patient: 2 usable sessions between 1 Oct 2026 and 8 Oct 2026.",
  comparison: { first: "a", latest: "b", how: "same speed and offload" },
  changes: [{
    key: "step_length", label: "Step length", unit: "m", first: 0.28, latest: 0.34, delta: 0.06,
    verdict: "better", why: "Meets the 0.02 m meaningful-change threshold",
    series: [{ session: "a", at: "", value: 0.28 }, { session: "b", at: "", value: 0.34 }],
    sources: ["tka-mcid"],
  }],
  suggestions: [{
    key: "reduce_offload", level: "consider", title: "Consider reducing the offload to 30–35%",
    text: "Gait has held up across 2 sessions at 40%.",
    basis: ["2 sessions at 40% offload"], rule: "Two or more sessions at the same offload…",
    sources: ["alterg-increments"],
  }],
  sessions: [],
  sources: [{ key: "alterg-increments", title: "AlterG clinical protocol", url: "https://x",
              used_for: "Body weight progressed in 1-5% steps" }],
  disclaimer: "Decision support for the treating therapist.",
};

describe("the advisor panel", () => {
  beforeEach(() => {
    vi.stubGlobal("fetch", vi.fn(async () => ({ ok: true, status: 200, json: async () => REPORT })));
  });

  it("leads with the verdict and the plain-language summary", async () => {
    render(<AdvisorPanel patientId="PT-9" onClose={() => {}} />);
    expect(await screen.findByText("Improving")).toBeInTheDocument();
    expect(screen.getByText(/2 usable sessions/)).toBeInTheDocument();
  });

  it("shows the basis, rule and evidence behind a suggestion on request", async () => {
    render(<AdvisorPanel patientId="PT-9" onClose={() => {}} />);
    await screen.findByText(/Consider reducing the offload/);
    expect(screen.queryByText("2 sessions at 40% offload")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Why?" }));
    expect(screen.getByText("2 sessions at 40% offload")).toBeInTheDocument();
    expect(screen.getByText(/AlterG clinical protocol/)).toBeInTheDocument();
  });

  it("shows progress, first → latest, when asked", async () => {
    render(<AdvisorPanel patientId="PT-9" onClose={() => {}} />);
    await screen.findByText("Improving");
    expect(screen.queryByText("0.28 m → 0.34 m")).toBeNull();      // a side panel, not a dashboard
    fireEvent.click(screen.getByRole("button", { name: "Show progress" }));
    expect(screen.getByText("Show progress", { selector: ".advc-user" })).toBeInTheDocument();
    expect(screen.getByText("0.28 m → 0.34 m")).toBeInTheDocument();
    expect(screen.getByText("Improved")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Show progress" })).toBeNull();
  });

  it("can be closed out of the way of the session history", async () => {
    const onClose = vi.fn();
    render(<AdvisorPanel patientId="PT-9" onClose={onClose} />);
    await screen.findByText("Improving");
    fireEvent.click(screen.getByRole("button", { name: "Close the advisor" }));
    expect(onClose).toHaveBeenCalled();
  });

  it("formats each unit the way a therapist reads it", () => {
    expect(formatValue(1.234, "ratio")).toBe("1.23");
    expect(formatValue(12, "%")).toBe("12%");
    expect(formatValue(null, "m")).toBe("—");
  });
});
