import { fireEvent, render, screen } from "@testing-library/react";
import { beforeEach, expect, it, vi } from "vitest";
import { AssessmentsScreen, testName } from "./assessments";

const asha = { id: "P-001", name: "Asha Rao", diagnosis: "Post-op Knee Replacement" };

beforeEach(() => {
  vi.stubGlobal("fetch", vi.fn(async (url: string) => {
    const body = String(url).endsWith("/P-001") ? asha : [asha];
    return { ok: true, json: async () => body, text: async () => JSON.stringify(body) };
  }) as unknown as typeof fetch);
});

it("offers the COP walk test, then who is being tested", async () => {
  const onRun = vi.fn();
  render(<AssessmentsScreen onRun={onRun} onBack={vi.fn()} />);
  expect(screen.getByRole("radio", { name: /COP walk test/ })).toHaveAttribute("aria-checked", "true");
  fireEvent.click(await screen.findByText("Asha Rao"));
  expect(onRun).toHaveBeenCalledWith("cop-test", expect.objectContaining({ id: "P-001" }));
  fireEvent.click(screen.getByRole("button", { name: /New patient/ }));
  expect(onRun).toHaveBeenLastCalledWith("cop-test", null);
});

it("names a test from a session's kind, and nothing for therapy", () => {
  expect(testName("cop-test")).toBe("COP walk test");
  expect(testName("therapy")).toBeNull();
  expect(testName(undefined)).toBeNull();
});

it("after a cancelled test, says nothing was saved and offers to run it again", async () => {
  const onRun = vi.fn();
  render(<AssessmentsScreen onRun={onRun} onBack={vi.fn()}
    cancelled={{ sessionId: "s1", kind: "cop-test", patientId: "P-001", patientName: "Asha Rao" }} />);
  expect(screen.getByText("COP walk test cancelled for Asha Rao.")).toBeInTheDocument();
  expect(screen.getByText(/nothing was saved/)).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Run it again" }));
  await vi.waitFor(() => expect(onRun).toHaveBeenCalledWith("cop-test", expect.objectContaining({ id: "P-001" })));
});
