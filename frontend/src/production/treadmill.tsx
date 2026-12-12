import { useState } from "react";
import { postJson } from "../api";
import type { SessionLive, TreadmillState } from "../types";

/**
 * The treadmill's Bluetooth link, as therapists see it.
 *
 * The console connects by itself at start-up and again whenever the link
 * drops, so most of the time this says nothing more than "connected". What it
 * exists for is the other cases: a treadmill that is off, one still paired with
 * the old tablet app, and above all a link lost mid-walk, when the belt keeps
 * running and the only STOP that works is the one on the treadmill.
 */

export type BeltTone = "ok" | "warn" | "bad" | "off";

export interface BeltStatus {
  tone: BeltTone;
  text: string;
  todo?: string;
  /** Whether a Connect button would do anything useful right now. */
  canConnect: boolean;
}

export function beltStatus(t: TreadmillState): BeltStatus {
  if (!t.available) {
    return { tone: "off", text: "No belt control on this console", canConnect: false,
      todo: "Speed is set on the treadmill's own panel." };
  }
  if (t.connected && t.has_control) {
    return { tone: "ok", text: "Treadmill connected", todo: t.device_name || undefined, canConnect: false };
  }
  if (t.connected) {
    return { tone: "warn", text: "Treadmill connected, but not under control", canConnect: true,
      todo: "Check no phone or tablet is connected to it, then connect again." };
  }
  if (t.link_lost) {
    return { tone: "bad", text: "Treadmill connection lost", canConnect: true,
      todo: t.state === "connecting" ? "Reconnecting…"
        : t.retry_in_s != null ? `Reconnecting in ${t.retry_in_s} s` : "Reconnecting…" };
  }
  if (t.state === "connecting") {
    return { tone: "warn", text: "Connecting to the treadmill…", canConnect: false };
  }
  if (t.auto_connect === false) {
    return { tone: "warn", text: "Treadmill disconnected", canConnect: true };
  }
  return {
    tone: "warn", text: "Treadmill not found", canConnect: true,
    todo: t.retry_in_s != null
      ? `Is it switched on, and not connected to a tablet? Trying again in ${t.retry_in_s} s.`
      : "Is it switched on, and not connected to a phone or tablet?",
  };
}

function useConnect() {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const connect = async () => {
    setBusy(true);
    setError(null);
    try {
      await postJson("/api/treadmill/connect", {});
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  };
  return { busy, error, connect };
}

/**
 * The top bar's treadmill warning, with Connect. Says nothing while the
 * treadmill is connected and under control: only a fault is worth the space.
 */
export function TreadmillChip({ treadmill: t }: { treadmill: TreadmillState }) {
  const { busy, error, connect } = useConnect();
  if (!t.available) return null;
  const s = beltStatus(t);
  if (s.tone === "ok" && !error) return null;
  return (
    <div className={`prod-belt ${s.tone}`} role="status" aria-label="Treadmill">
      <span className="dot" />
      <span className="words">
        <strong>{s.text}</strong>
        {(error || (s.tone !== "ok" && s.todo)) && <em>{error ?? s.todo}</em>}
      </span>
      {s.canConnect && (
        <button className="prod-btn" disabled={busy || t.state === "connecting"}
          onClick={() => void connect()}>
          {busy || t.state === "connecting" ? "Connecting…" : "Connect"}
        </button>
      )}
    </div>
  );
}

/**
 * The treadmill line on the wizard's last step.
 *
 * Starting without the belt is allowed — the load cells are the measurement —
 * but only when someone chooses it. It used to happen silently whenever the
 * treadmill was not connected, leaving + and − on the session screen doing
 * nothing and nobody told why.
 */
export function BeltCheck({ treadmill: t, withoutBelt, onWithoutBelt }: {
  treadmill: TreadmillState;
  withoutBelt: boolean;
  onWithoutBelt: (v: boolean) => void;
}) {
  const { busy, error, connect } = useConnect();
  const s = beltStatus(t);
  if (s.tone === "ok" || s.tone === "off") return null;
  return (
    <div className="prod-belt-check" role="group" aria-label="Treadmill connection">
      <div className={`prod-belt ${s.tone}`}>
        <span className="dot" />
        <span className="words">
          <strong>{s.text}</strong>
          {(error ?? s.todo) && <em>{error ?? s.todo}</em>}
        </span>
        {s.canConnect && (
          <button className="prod-btn" disabled={busy || t.state === "connecting"}
            onClick={() => void connect()}>
            {busy || t.state === "connecting" ? "Connecting…" : "Connect"}
          </button>
        )}
      </div>
      <label className="prod-belt-opt">
        <input type="checkbox" checked={withoutBelt} onChange={(e) => onWithoutBelt(e.target.checked)} />
        <span>
          Start without belt control
          <small>Speed is set on the treadmill's own panel. The session still records and measures.</small>
        </span>
      </label>
    </div>
  );
}

/** Whether Start may be pressed, as far as the belt is concerned. */
export function beltAllowsStart(t: TreadmillState, withoutBelt: boolean): boolean {
  return !t.available || (t.connected && t.has_control) || withoutBelt;
}

/**
 * The session screen's belt warning.
 *
 * Loud when control was there at the start and has gone: the belt runs on and
 * the console's own STOP cannot reach it. Quiet when the session was started
 * without the belt on purpose.
 */
export function BeltBanner({ treadmill: t, session }: { treadmill: TreadmillState; session: SessionLive }) {
  const { busy, error, connect } = useConnect();
  if (!t.available || (t.connected && t.has_control)) return null;
  if (session.belt_controlled) {
    return (
      <div className="prod-belt-banner bad" role="alert">
        <strong>Belt control lost. Use the treadmill's own STOP if the patient needs to stop.</strong>
        <span>{error ?? beltStatus(t).todo ?? "Reconnecting…"}</span>
        <button className="prod-btn" disabled={busy || t.state === "connecting"} onClick={() => void connect()}>
          {busy || t.state === "connecting" ? "Connecting…" : "Reconnect now"}
        </button>
      </div>
    );
  }
  return (
    <div className="prod-belt-banner quiet" role="status">
      <span>No belt control: set the speed on the treadmill's own panel.</span>
      <button className="prod-btn ghost" disabled={busy || t.state === "connecting"} onClick={() => void connect()}>
        {busy || t.state === "connecting" ? "Connecting…" : "Connect"}
      </button>
    </div>
  );
}
