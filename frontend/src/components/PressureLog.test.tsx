import { render, screen, waitFor } from "@testing-library/react";
import { beforeEach, expect, test, vi } from "vitest";
import { PressureLog, type PressureRow } from "./PressureLog";

const T = 1_795_000_000;

function row(seq: number, board_ms: number, extra: Partial<PressureRow> = {}): PressureRow {
  return { seq, at: T + seq * 0.05, board_ms, absolute_psi: 13.8, gauge_psi: 0.1,
           new: true, gap_ms: 250, ...extra };
}

function serve(reply: object) {
  vi.stubGlobal("fetch", vi.fn(async () => ({
    ok: true, status: 200, json: async () => reply, text: async () => JSON.stringify(reply),
  })) as unknown as typeof fetch);
}

beforeEach(() => vi.unstubAllGlobals());

test("each packet is listed with whether it is new and the gap before it", async () => {
  serve({
    rows: [row(1, 1000, { gap_ms: null }), row(2, 1000, { new: false, gap_ms: null }),
           row(3, 1250), row(4, 7250, { gap_ms: 6000 })],
    last_seq: 4, now: T + 1, silent_s: 0.2, files: [],
  });
  render(<PressureLog />);
  await waitFor(() => expect(screen.getByText("6000 ms")).toBeInTheDocument());
  expect(screen.getAllByText("repeat")).toHaveLength(1);
  expect(screen.getByText("6000 ms").closest("tr")).toHaveClass("bad");
  expect(screen.getByText(/1 gap over 250 ms/)).toBeInTheDocument();
  expect(screen.getByRole("status")).toHaveTextContent("Packets arriving");
});

test("a board that has gone quiet says for how long", async () => {
  serve({ rows: [row(1, 1000)], last_seq: 1, now: T + 40, silent_s: 37, files: [] });
  render(<PressureLog />);
  await waitFor(() => expect(screen.getByRole("status")).toHaveTextContent("No packets for 37 s"));
});

test("each saved day can be downloaded", async () => {
  serve({ rows: [], last_seq: 0, now: T, silent_s: null,
          files: [{ day: "20261127", bytes: 2_400_000 }] });
  render(<PressureLog />);
  const link = await screen.findByRole("link", { name: "27/11" });
  expect(link).toHaveAttribute("href", "/api/bws/pressure-log/20261127.csv");
});

test("a reading the pump controller threw away is marked, not hidden", async () => {
  serve({ rows: [row(1, 1000), row(2, 1050, { absolute_psi: 17.4756, ignored: true, gap_ms: 50 })],
          last_seq: 2, now: T + 1, silent_s: 0.1, files: [] });
  render(<PressureLog />);
  const cell = await screen.findByText("IGNORED");
  expect(cell.closest("tr")).toHaveClass("bad");
  expect(screen.getByText(/1 impossible reading ignored/)).toBeInTheDocument();
});
