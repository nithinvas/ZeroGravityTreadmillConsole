import { render, screen } from "@testing-library/react";
import { expect, it } from "vitest";
import type { BandState, Vitals } from "../types";
import { BandBanner, BandCheck, bandStartWarning, bandStatus, bandWarning, vitalView } from "./band";

const VITALS: Vitals = {
  registered: true, connected: true, worn: true, measuring: true,
  heart_rate_bpm: 72, heart_rate_age_s: 0.5, spo2_percent: 98, spo2_age_s: 0.5,
  skin_temp_c: 33.4, skin_temp_age_s: 0.5,
};

const BAND: BandState = {
  ...VITALS, available: true, backend: "ble", state: "ready", detail: "", device_name: "JCV8B C939D3",
  address: "AA:BB", connected_address: "AA:BB", auto_connect: true, link_lost: false,
  retry_in_s: null, scanning: false, battery_percent: 90, steps: 10,
};

it("shows a fresh reading plainly and an old one with its age", () => {
  expect(vitalView(VITALS, "heart_rate")).toEqual({ value: "72", unit: "beats/min", tone: "live" });
  expect(vitalView({ ...VITALS, heart_rate_age_s: 61 }, "heart_rate"))
    .toEqual({ value: "72", unit: "beats/min · 61 s ago", tone: "old" });
  // SpO2 comes from the onboarding, then every 3 minutes: shown plainly until well past that.
  expect(vitalView({ ...VITALS, spo2_age_s: 380 }, "spo2"))
    .toEqual({ value: "98", unit: "%", tone: "live" });
  expect(vitalView({ ...VITALS, spo2_age_s: 480 }, "spo2"))
    .toEqual({ value: "98", unit: "% · 8 min ago", tone: "old" });
  expect(vitalView(VITALS, "skin_temp").value).toBe("33.4");
});

it("says why there is no reading", () => {
  expect(vitalView(null, "heart_rate").unit).toBe("no band");
  const none = { ...VITALS, heart_rate_bpm: null, heart_rate_age_s: null };
  expect(vitalView({ ...none, connected: false }, "heart_rate").unit).toBe("band not connected");
  expect(vitalView({ ...none, worn: false }, "heart_rate").unit).toBe("band not worn");
  expect(vitalView(none, "heart_rate")).toEqual({ value: "…", unit: "measuring", tone: "none" });
});

it("starting a session: says nothing while the band works, or on a machine with no band", () => {
  const { container, rerender } = render(<BandCheck band={BAND} />);
  expect(container).toBeEmptyDOMElement();
  rerender(<BandCheck band={{ ...BAND, state: "not_registered", registered: false, connected: false }} />);
  expect(container).toBeEmptyDOMElement();
  rerender(<BandCheck band={undefined} />);
  expect(container).toBeEmptyDOMElement();
});

it("starting a session: warns when the band is not connected, not worn, or silent", () => {
  expect(bandStartWarning({ ...BAND, connected: false, state: "failed" }))
    .toMatchObject({ text: "Wrist band not connected", canConnect: true });
  expect(bandStartWarning({ ...BAND, worn: false, heart_rate_bpm: null, spo2_percent: null })?.text)
    .toBe("Wrist band not on the patient");
  expect(bandStartWarning({ ...BAND, no_data: true, heart_rate_bpm: null, spo2_percent: null })?.text)
    .toBe("Band worn, but no readings");
  render(<BandCheck band={{ ...BAND, connected: false, state: "failed" }} />);
  expect(screen.getByRole("button", { name: "Connect" })).toBeInTheDocument();
  expect(screen.getByText(/You can still start/)).toBeInTheDocument();
});

it("during a session: warns only when worn but silent, or dropped while worn", () => {
  const { container, rerender } = render(<BandBanner band={BAND} />);
  expect(container).toBeEmptyDOMElement();
  rerender(<BandBanner band={{ ...BAND, connected: false, state: "failed", link_lost: true, lost_while_worn: false }} />);
  expect(container).toBeEmptyDOMElement();
  rerender(<BandBanner band={{ ...BAND, no_data: true, heart_rate_bpm: null, spo2_percent: null }} />);
  expect(screen.getByText("Band worn, but no readings.")).toBeInTheDocument();
  rerender(<BandBanner band={{ ...BAND, connected: false, state: "failed", link_lost: true,
                                 lost_while_worn: true, retry_in_s: 4 }} />);
  expect(screen.getByText("Band connection lost.")).toBeInTheDocument();
  expect(screen.getByText("Reconnecting in 4 s")).toBeInTheDocument();
  expect(bandWarning({ ...BAND, no_data: true, worn: false })).toBeNull();
});

it("a worn band with no readings says to check the fit, not 'measuring'", () => {
  const silent = { ...VITALS, no_data: true, heart_rate_bpm: null, heart_rate_age_s: null };
  expect(vitalView(silent, "heart_rate").unit).toBe("no reading · check the fit");
});

it("no band registered: the Service status says where to register one", () => {
  expect(bandStatus({ ...BAND, state: "not_registered", connected: false }).todo).toMatch(/Service/);
});

it("heart rate paused for SpO2 shows as usual, and SpO2 says nothing of measuring", () => {
  const during = { ...VITALS, continuous_hr: true, spo2_measuring: true, heart_rate_held: true,
    heart_rate_age_s: 50 };
  expect(vitalView(during, "spo2")).toEqual({ value: "98", unit: "%", tone: "live" });
  expect(vitalView(during, "heart_rate")).toEqual({ value: "72", unit: "beats/min", tone: "live" });
  expect(vitalView({ ...during, heart_rate_held: false }, "heart_rate"))
    .toEqual({ value: "72", unit: "beats/min · 50 s ago", tone: "old" });
});
