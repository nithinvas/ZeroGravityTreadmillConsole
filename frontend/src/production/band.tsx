import { useState } from "react";
import { postJson } from "../api";
import type { BandState, Vitals } from "../types";

/**
 * The patient's wrist band, as therapists see it.
 *
 * The console connects to its one registered band by itself, and starts
 * measuring as soon as the band is on a wrist. So the screens mostly just show
 * numbers. What they must get right is the other cases: no band, band not
 * worn, a reading that is getting old. A stale heart rate shown as if it were
 * live is worse than no heart rate.
 */

/** Older than this, a reading is shown with its age. */
const SHOW_AGE_AFTER_S = 15;
/**
 * SpO2 is measured in the onboarding and then every 3 minutes of the session:
 * its age only matters well past that.
 */
const SPO2_SHOW_AGE_AFTER_S = 420;

export type VitalKind = "heart_rate" | "spo2" | "skin_temp";

export interface VitalView {
  value: string;
  unit: string;
  /** "live", "old" (shown with its age), or "none". */
  tone: "live" | "old" | "none";
}

const UNITS: Record<VitalKind, string> = { heart_rate: "beats/min", spo2: "%", skin_temp: "°C" };

/** One reading, with what to say when there is none. */
export function vitalView(v: Vitals | null | undefined, kind: VitalKind): VitalView {
  if (!v || !v.registered) return { value: "—", unit: "no band", tone: "none" };
  const value = kind === "heart_rate" ? v.heart_rate_bpm : kind === "spo2" ? v.spo2_percent : v.skin_temp_c;
  const age = kind === "heart_rate" ? v.heart_rate_age_s : kind === "spo2" ? v.spo2_age_s : v.skin_temp_age_s;
  if (value !== null && value !== undefined) {
    const text = kind === "skin_temp" ? value.toFixed(1) : String(Math.round(value));
    if (kind === "heart_rate" && v.heart_rate_held) {
      // The band cannot measure both: heart rate pauses for the minute SpO2
      // takes. Its last value stands, shown as usual (the saved record keeps
      // the true times).
      return { value: text, unit: UNITS[kind], tone: "live" };
    }
    const after = kind === "spo2" ? SPO2_SHOW_AGE_AFTER_S : SHOW_AGE_AFTER_S;
    if (age !== null && age > after) {
      const ago = age >= 120 ? `${Math.round(age / 60)} min ago` : `${Math.round(age)} s ago`;
      return { value: text, unit: `${UNITS[kind]} · ${ago}`, tone: "old" };
    }
    return { value: text, unit: UNITS[kind], tone: "live" };
  }
  if (!v.connected) return { value: "—", unit: "band not connected", tone: "none" };
  if (v.no_data && kind !== "skin_temp") return { value: "—", unit: "no reading · check the fit", tone: "none" };
  if (v.worn === false) return { value: "—", unit: "band not worn", tone: "none" };
  return { value: "…", unit: "measuring", tone: "none" };
}

export type BandTone = "ok" | "warn" | "bad" | "off";

export function bandStatus(b: BandState): { tone: BandTone; text: string; todo?: string } {
  if (!b.available) return { tone: "off", text: "No band support on this console" };
  if (b.state === "not_registered") {
    return { tone: "off", text: "No band registered",
      todo: "Register this machine's band under Service → Session → Wrist band." };
  }
  if (b.connected) {
    if (b.worn === false) return { tone: "warn", text: "Band not worn", todo: "Put the band on the patient's wrist." };
    return { tone: "ok", text: b.measuring ? "Band measuring" : "Band connected", todo: b.device_name || undefined };
  }
  if (b.link_lost) {
    return { tone: "bad", text: "Band connection lost",
      todo: b.retry_in_s != null ? `Reconnecting in ${b.retry_in_s} s` : "Reconnecting…" };
  }
  if (b.state === "connecting") return { tone: "warn", text: "Connecting to the band…" };
  if (!b.auto_connect) return { tone: "warn", text: "Band disconnected" };
  return { tone: "warn", text: "Band not found",
    todo: "Is it charged and nearby, with no phone app connected to it?" };
}

/**
 * What is wrong with the band, or null when nothing is.
 *
 * Only two things count. A band nobody is wearing, or one lying switched off
 * in a drawer, is normal and says nothing.
 */
export function bandWarning(b: BandState): { tone: "warn" | "bad"; text: string; todo: string } | null {
  if (!b.available || !b.registered) return null;
  if (b.connected && b.worn && b.no_data) {
    return { tone: "warn", text: "Band worn, but no readings",
      todo: "Tighten it, sensor against the skin, a finger's width above the wrist bone." };
  }
  if (b.lost_while_worn) {
    return { tone: "bad", text: "Band connection lost",
      todo: b.retry_in_s != null ? `Reconnecting in ${b.retry_in_s} s` : "Reconnecting…" };
  }
  return null;
}

/**
 * What to tell the therapist about the band as a session starts, or null.
 *
 * Never a reason not to start: without the band the session simply has no
 * heart rate or SpO2. A machine with no band registered says nothing at all.
 */
export function bandStartWarning(b: BandState | undefined):
    { text: string; todo: string; canConnect: boolean } | null {
  if (!b || !b.available || !b.registered) return null;
  const fit = bandWarning(b);
  if (fit && b.connected) return { text: fit.text, todo: fit.todo, canConnect: false };
  if (!b.connected) {
    return { text: "Wrist band not connected", canConnect: true,
      todo: b.state === "connecting" ? "Connecting…"
        : "Is it charged and nearby, with no phone app connected to it?" };
  }
  if (!b.worn) {
    return { text: "Wrist band not on the patient", canConnect: false,
      todo: "Put it on snugly: heart rate shows within ~15 s, then heart rate and SpO₂ take turns." };
  }
  return null;
}

/** The band line on the wizard's last step: a warning only, never blocking Start. */
export function BandCheck({ band }: { band: BandState | undefined }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const w = bandStartWarning(band);
  if (!w) return null;
  const connect = async () => {
    setBusy(true);
    setError(null);
    try { await postJson("/api/band/connect", {}); }
    catch (e) { setError((e as Error).message); }
    finally { setBusy(false); }
  };
  return (
    <div className="prod-belt-check" role="group" aria-label="Wrist band">
      <div className="prod-belt warn">
        <span className="dot" />
        <span className="words">
          <strong>{w.text}</strong>
          <em>{error ?? w.todo}</em>
        </span>
        {w.canConnect && (
          <button className="prod-btn" disabled={busy || band?.state === "connecting"} onClick={() => void connect()}>
            {busy || band?.state === "connecting" ? "Connecting…" : "Connect"}
          </button>
        )}
      </div>
      <small className="muted">You can still start: heart rate and SpO₂ are recorded once the band works.</small>
    </div>
  );
}

/** The session screen's band warning: worn but silent, or dropped while worn. */
export function BandBanner({ band }: { band: BandState | undefined }) {
  const w = band ? bandWarning(band) : null;
  if (!w) return null;
  return (
    <div className={`prod-belt-banner ${w.tone === "bad" ? "bad" : "quiet"}`} role="status" aria-label="Wrist band">
      <strong>{w.text}.</strong>
      <span>{w.todo}</span>
    </div>
  );
}
