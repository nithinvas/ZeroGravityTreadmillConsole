import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { PatientsScreen } from "./PatientsScreen";

/**
 * Looking somebody up. Search used to be hidden behind an "Existing Patient"
 * toggle on the screen for starting a session; a therapist with a card in
 * their hand should be able to type the id straight in.
 */

const people = [
  {
    id: "PT-0001", name: "Asha Rao", age: 54, height_cm: 160, weight_kg: 70,
    diagnosis: "Post-op Knee Replacement", therapist_id: "S-1", notes: "",
    created_at: "", updated_at: "",
    session_count: 3, last_session_at: new Date().toISOString(),
  },
  {
    id: "PT-0002", name: "Ramesh Kumar", age: 62, height_cm: 168, weight_kg: 74,
    diagnosis: "Hip Fracture Recovery", therapist_id: "S-1", notes: "",
    created_at: "", updated_at: "",
    session_count: 0, last_session_at: null,
  },
];

function mockPatients(result: typeof people | Error = people) {
  const fetchMock = vi.fn(async () => {
    if (result instanceof Error) throw result;
    return { ok: true, json: async () => result, text: async () => JSON.stringify(result) };
  });
  vi.stubGlobal("fetch", fetchMock as unknown as typeof fetch);
  return fetchMock;
}

function open() {
  const props = { onOpen: vi.fn(), onBack: vi.fn() };
  render(<PatientsScreen {...props} />);
  return props;
}

describe("the patients list", () => {
  it("lists everyone, with how often they have been here", async () => {
    mockPatients();
    open();

    expect(await screen.findByText("Asha Rao")).toBeTruthy();
    expect(screen.getByText("Ramesh Kumar")).toBeTruthy();
    expect(screen.getByText("PT-0001")).toBeTruthy();
    expect(screen.getByText("3")).toBeTruthy();
    expect(screen.getByText(/Last here today/i)).toBeTruthy();
  });

  it("says plainly when somebody has never been on the machine", async () => {
    mockPatients();
    open();
    await screen.findByText("Ramesh Kumar");
    expect(screen.getByText(/No sessions yet/i)).toBeTruthy();
  });

  it("offers search without being asked to", async () => {
    mockPatients();
    open();
    // Present on arrival, not behind a toggle.
    expect(screen.getByPlaceholderText(/Search by name or patient ID/i)).toBeTruthy();
  });

  it("searches by name", async () => {
    const fetchMock = mockPatients();
    open();
    await screen.findByText("Asha Rao");

    fireEvent.change(screen.getByPlaceholderText(/Search by name/i), {
      target: { value: "asha" },
    });
    await waitFor(() => {
      const urls = fetchMock.mock.calls.map((c: unknown[]) => String(c[0]));
      expect(urls.some((u) => u.includes("q=asha"))).toBe(true);
    });
  });

  it("searches by patient id, which is what is printed on the card", async () => {
    const fetchMock = mockPatients();
    open();
    await screen.findByText("Asha Rao");

    fireEvent.change(screen.getByPlaceholderText(/Search by name/i), {
      target: { value: "PT-0003" },
    });
    await waitFor(() => {
      const urls = fetchMock.mock.calls.map((c: unknown[]) => String(c[0]));
      expect(urls.some((u) => u.includes("q=PT-0003"))).toBe(true);
    });
  });

  it("opens the patient that was tapped", async () => {
    mockPatients();
    const { onOpen } = open();
    fireEvent.click(await screen.findByText("Asha Rao"));
    expect(onOpen).toHaveBeenCalledWith(expect.objectContaining({ id: "PT-0001" }));
  });

  it("names the search that found nobody", async () => {
    mockPatients([]);
    open();
    expect(await screen.findByText(/No patients yet/i)).toBeTruthy();
  });

  it("does not offer to register anybody", async () => {
    // This screen reads. A patient comes into existence as part of starting
    // their first session, which is the moment somebody is at the machine to
    // be measured -- and that path asks who is running it.
    mockPatients();
    open();
    await screen.findByText("Asha Rao");
    expect(screen.queryByText(/New patient/i)).toBeNull();
  });

  it("reports a failure rather than showing an empty list", async () => {
    mockPatients(new Error("the console is not answering"));
    open();
    expect(await screen.findByRole("alert")).toBeTruthy();
  });
});
