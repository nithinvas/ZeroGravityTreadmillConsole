import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { DeckPanel } from "./DeckPanel";

const deck = (over = {}) => ({
  length_m: 0.78, width_m: 0.46, length_cm: 78, width_cm: 46, set_at: null, is_default: true, ...over,
});

afterEach(() => vi.restoreAllMocks());

function mockFetch(responses: Array<{ ok?: boolean; status?: number; body: unknown }>) {
  const calls: Array<{ url: string; init?: RequestInit }> = [];
  vi.spyOn(globalThis, "fetch").mockImplementation(async (url, init) => {
    calls.push({ url: String(url), init });
    const r = responses.shift() ?? { body: {} };
    return new Response(JSON.stringify(r.body), { status: r.status ?? (r.ok === false ? 400 : 200),
      headers: { "content-type": "application/json" } });
  });
  return calls;
}

it("shows the factory figure as not measured, and saves new distances in centimetres", async () => {
  const calls = mockFetch([
    { body: deck() },
    { body: deck({ length_m: 0.7, width_m: 0.42, length_cm: 70, width_cm: 42, is_default: false,
                   set_at: "2026-11-30T10:00:00+00:00" }) },
  ]);
  render(<DeckPanel />);
  expect(await screen.findByText("Not measured yet")).toBeInTheDocument();
  const save = screen.getByRole("button", { name: "Save" });
  expect(save).toBeDisabled();
  fireEvent.change(screen.getByLabelText(/Front to back/), { target: { value: "70" } });
  fireEvent.change(screen.getByLabelText(/Left to right/), { target: { value: "42" } });
  fireEvent.click(save);
  expect(await screen.findByText("Measured")).toBeInTheDocument();
  expect(screen.getByRole("status")).toHaveTextContent("New sessions use these distances");
  expect(JSON.parse(String(calls[1].init?.body))).toEqual({ length_cm: 70, width_cm: 42 });
});

it("says why a save was refused", async () => {
  mockFetch([{ body: deck() }, { status: 409, body: { detail: "End the session first." } }]);
  render(<DeckPanel />);
  await screen.findByText("Not measured yet");
  fireEvent.change(screen.getByLabelText(/Front to back/), { target: { value: "75" } });
  fireEvent.click(screen.getByRole("button", { name: "Save" }));
  await waitFor(() => expect(screen.getByRole("alert")).toHaveTextContent("End the session first"));
});
