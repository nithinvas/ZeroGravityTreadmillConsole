import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { SettingsPinScreen } from "./SettingsPin";

function tap(digits: string) {
  for (const d of digits) fireEvent.click(screen.getByRole("button", { name: d }));
}

function serve(isSet: boolean, ok: (url: string, body: { pin: string }) => boolean) {
  const calls: { url: string; body: { pin: string } }[] = [];
  vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
    if (!init || !init.method || init.method === "GET") {
      return new Response(JSON.stringify({ set: isSet }), { status: 200 });
    }
    const body = JSON.parse(String(init.body));
    calls.push({ url, body });
    return ok(url, body)
      ? new Response(JSON.stringify({ ok: true }), { status: 200 })
      : new Response(JSON.stringify({ detail: "That PIN is not right." }), { status: 401 });
  }));
  return calls;
}

afterEach(() => vi.unstubAllGlobals());

describe("the settings PIN", () => {
  it("opens Settings with the right PIN and refuses a wrong one", async () => {
    const calls = serve(true, (_u, b) => b.pin === "4417");
    const onUnlocked = vi.fn();
    render(<SettingsPinScreen onUnlocked={onUnlocked} onCancel={vi.fn()} onStopEverything={vi.fn()} />);
    await screen.findByText("Settings PIN");
    tap("0000");
    fireEvent.click(screen.getByRole("button", { name: "OK" }));
    await screen.findByRole("alert");
    expect(onUnlocked).not.toHaveBeenCalled();
    tap("4417");
    fireEvent.click(screen.getByRole("button", { name: "OK" }));
    await waitFor(() => expect(onUnlocked).toHaveBeenCalled());
    expect(calls.every((c) => c.url.endsWith("/api/settings-pin/check"))).toBe(true);
  });

  it("sets a first PIN, asking for it twice", async () => {
    const calls = serve(false, () => true);
    const onUnlocked = vi.fn();
    render(<SettingsPinScreen onUnlocked={onUnlocked} onCancel={vi.fn()} onStopEverything={vi.fn()} />);
    await screen.findByText(/Choose a settings PIN/);
    tap("4417");
    fireEvent.click(screen.getByRole("button", { name: "OK" }));
    await screen.findByText("Enter the same PIN again");
    tap("4417");
    fireEvent.click(screen.getByRole("button", { name: "OK" }));
    await waitFor(() => expect(onUnlocked).toHaveBeenCalled());
    expect(calls).toEqual([{ url: "/api/settings-pin", body: { pin: "4417" } }]);
  });
});
