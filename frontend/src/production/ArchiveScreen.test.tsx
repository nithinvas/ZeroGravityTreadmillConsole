import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ArchiveScreen, type SessionRow } from "./ArchiveScreen";

/**
 * Every session the machine has run, quick ones included. A therapist reading
 * this list has to be able to tell which sessions have a patient behind them
 * and which were started without signing in — otherwise a name on a row implies
 * a record that is not there.
 */

const rows: SessionRow[] = [
  {
    id: "20261029-183038-b1a9c4bb", started_at: "2026-10-29T18:30:38",
    patient_name: "Walk-in assessment", patient_id: "", issue: null, tester: null,
    status: "completed", duration_s: 29, distance_m: 14, steps_accepted: 41,
  },
  {
    id: "20261010-164744-9376a458", started_at: "2026-10-10T16:47:44",
    patient_name: "Asha Rao", patient_id: "P-001", issue: "Post-op Knee Replacement",
    tester: "Dr Mehta", status: "completed", duration_s: 605, distance_m: 180,
    steps_accepted: 464,
  },
];

function mockSessions(result: SessionRow[] | Error = rows) {
  const fetchMock = vi.fn(async () => {
    if (result instanceof Error) throw result;
    return { ok: true, json: async () => result, text: async () => JSON.stringify(result) };
  });
  vi.stubGlobal("fetch", fetchMock as unknown as typeof fetch);
  return fetchMock;
}

beforeEach(() => {
  vi.useRealTimers();
});

describe("the quick-session list", () => {
  it("lists what the machine has run, newest first", async () => {
    mockSessions();
    render(<ArchiveScreen onOpen={vi.fn()} onBack={vi.fn()} />);

    expect(await screen.findByText("Walk-in assessment")).toBeTruthy();
    expect(screen.getByText("Asha Rao")).toBeTruthy();
    expect(screen.getByText(/464 steps/)).toBeTruthy();
  });

  it("marks the sessions that have no patient behind them", async () => {
    mockSessions();
    render(<ArchiveScreen onOpen={vi.fn()} onBack={vi.fn()} />);

    await screen.findByText("Walk-in assessment");
    // Exactly one: the signed-in session has a record and must not be labelled.
    const tags = screen.getAllByText("Quick session");
    expect(tags).toHaveLength(1);
    expect(tags[0].closest("button")?.textContent).toContain("Walk-in assessment");
  });

  it("asks only for sessions with no patient record behind them", async () => {
    const fetchMock = mockSessions();
    render(<ArchiveScreen onOpen={vi.fn()} onBack={vi.fn()} />);
    await screen.findByText("Walk-in assessment");
    expect(String((fetchMock.mock.calls[0] as unknown[])[0])).toContain("quick=true");
    expect(screen.getByText("Quick sessions")).toBeTruthy();
  });

  it("opens the session that was tapped", async () => {
    mockSessions();
    const onOpen = vi.fn();
    render(<ArchiveScreen onOpen={onOpen} onBack={vi.fn()} />);

    fireEvent.click(await screen.findByText("Asha Rao"));
    expect(onOpen).toHaveBeenCalledWith("20261010-164744-9376a458");
  });

  it("searches rather than making the therapist scroll", async () => {
    const fetchMock = mockSessions();
    render(<ArchiveScreen onOpen={vi.fn()} onBack={vi.fn()} />);
    await screen.findByText("Asha Rao");

    fireEvent.change(screen.getByPlaceholderText(/Search by name/i), {
      target: { value: "Asha" },
    });
    await waitFor(() => {
      const urls = fetchMock.mock.calls.map((c: unknown[]) => String(c[0]));
      expect(urls.some((u) => u.includes("q=Asha"))).toBe(true);
    });
  });

  it("says so when there is nothing yet, rather than looking broken", async () => {
    mockSessions([]);
    render(<ArchiveScreen onOpen={vi.fn()} onBack={vi.fn()} />);
    expect(await screen.findByText(/No sessions recorded yet/i)).toBeTruthy();
  });

  it("reports a failure instead of showing an empty list", async () => {
    mockSessions(new Error("the console is not answering"));
    render(<ArchiveScreen onOpen={vi.fn()} onBack={vi.fn()} />);
    expect(await screen.findByRole("alert")).toBeTruthy();
  });

  it("badges only the sessions that did not finish properly", async () => {
    mockSessions([
      { ...rows[1], id: "a", status: "completed" },
      { ...rows[1], id: "b", status: "interrupted", patient_name: "Half a walk" },
    ]);
    render(<ArchiveScreen onOpen={vi.fn()} onBack={vi.fn()} />);

    await screen.findByText("Half a walk");
    // An ordinary ending is the common case and needs no badge; every row
    // carrying an orange one trains a therapist to ignore all of them.
    expect(screen.queryByText("completed")).toBeNull();
    expect(screen.getByText("interrupted")).toBeTruthy();
  });
});
