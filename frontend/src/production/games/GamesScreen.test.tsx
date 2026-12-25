import { fireEvent, render, screen } from "@testing-library/react";
import { beforeEach, expect, it, vi } from "vitest";
import { GameResultTiles } from "./GamePanel";
import { GamesScreen } from "./GamesScreen";
import { gameName, splitText } from "./games";

const asha = { id: "P-001", name: "Asha Rao", diagnosis: "Stroke, left side" };

beforeEach(() => {
  vi.stubGlobal("fetch", vi.fn(async () => ({
    ok: true, json: async () => [asha], text: async () => JSON.stringify([asha]),
  })) as unknown as typeof fetch);
});

it("offers the balance boat with its settings, then who is playing", async () => {
  const onRun = vi.fn();
  render(<GamesScreen onRun={onRun} onBack={vi.fn()} />);
  expect(screen.getByRole("radio", { name: /Balance boat/ })).toHaveAttribute("aria-checked", "true");
  fireEvent.click(screen.getByRole("button", { name: "5 min" }));
  fireEvent.click(screen.getByRole("button", { name: "2" }));
  // A leg that must carry less: 60 / 40, left / right.
  fireEvent.click(screen.getByRole("button", { name: "More on the left" }));
  fireEvent.click(screen.getByRole("button", { name: "More on the left" }));
  expect(screen.getByTestId("target-split")).toHaveTextContent("60 / 40");
  fireEvent.click(await screen.findByText("Asha Rao"));
  expect(onRun).toHaveBeenCalledWith(
    { game: "balance-boat", level: 2, durationS: 300, targetRight: 0.4 },
    expect.objectContaining({ id: "P-001" }));
  fireEvent.click(screen.getByRole("button", { name: "Even" }));
  expect(screen.getByTestId("target-split")).toHaveTextContent("50 / 50");
});

it("names games and writes splits left / right", () => {
  expect(gameName("balance-boat")).toBe("Balance boat");
  expect(gameName("therapy")).toBeNull();
  expect(splitText(0.5)).toBe("50 / 50");
  expect(splitText(0.4)).toBe("60 / 40");
  expect(splitText(0.537)).toBe("46 / 54");
});

it("shows a finished game's figures", () => {
  render(<GameResultTiles saved={{
    game: "balance-boat", status: "complete", started_at: null, level: 1, target_right: 0.5, band: 0.06,
    duration_s: 180, played_s: 180, coins: 41, rocks: 2, on_deck_s: 176, time_in_band_percent: 83.4,
    mean_share_right: 0.53, median_share_right: 0.52,
  }} />);
  expect(screen.getByText("41")).toBeInTheDocument();
  expect(screen.getByText("83 %")).toBeInTheDocument();
  expect(screen.getByText("47 / 53")).toBeInTheDocument();
  expect(screen.getByText("3:00")).toBeInTheDocument();
});

it("offers Star reach, played standing, with no target split", async () => {
  const onRun = vi.fn();
  render(<GamesScreen onRun={onRun} onBack={vi.fn()} />);
  fireEvent.click(screen.getByRole("button", { name: "More on the left" }));
  fireEvent.click(screen.getByRole("radio", { name: /Star reach/ }));
  expect(screen.queryByTestId("target-split")).toBeNull();
  expect(screen.getByText(/Stars fall 40 % of the way/)).toBeInTheDocument();
  fireEvent.click(await screen.findByText("Asha Rao"));
  expect(onRun).toHaveBeenCalledWith(
    { game: "star-reach", level: 1, durationS: 180, targetRight: 0.5 }, expect.objectContaining({ id: "P-001" }));
});

it("shows a finished Star reach game per side", () => {
  render(<GameResultTiles saved={{
    game: "star-reach", status: "complete", started_at: null, level: 2, target_right: 0.5, band: 0.04,
    duration_s: 180, played_s: 180, coins: 14, rocks: 3, on_deck_s: 178, time_in_band_percent: null,
    mean_share_right: 0.52, median_share_right: 0.5,
    detail: { caught_left: 6, caught_right: 8, missed_left: 3, missed_right: 0, reach_time_left_s: 3.4, reach_time_right_s: 1.9 },
  }} />);
  expect(screen.getByText("Stars caught")).toBeInTheDocument();
  expect(screen.getByText("6 · 3.4 s · 3 missed")).toBeInTheDocument();
  expect(screen.getByText("8 · 1.9 s")).toBeInTheDocument();
});
