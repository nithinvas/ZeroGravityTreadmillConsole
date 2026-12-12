import { useEffect, useState } from "react";
import { getJson, postJson } from "../api";
import { Keypad } from "./parts";

/**
 * The one lock on this console: the machine's settings PIN.
 *
 * Sessions, assessments and patient records need no sign-in. Treadmill
 * settings do, because calibration is every weight the machine reports. There
 * are no names and no roles: one PIN, asked on every visit.
 *
 * The first visit sets it. A forgotten PIN is cleared at the mini PC with
 * `treadmill settings-pin --clear`, never from this screen.
 */
export function SettingsPinScreen({ onUnlocked, onCancel, onStopEverything }: {
  onUnlocked: () => void;
  onCancel: () => void;
  onStopEverything: () => void;
}) {
  const [isSet, setIsSet] = useState<boolean | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  /** Setting a first PIN: the first entry, waiting for the same again. */
  const [first, setFirst] = useState<string | null>(null);
  const [asking, setAsking] = useState(true);

  useEffect(() => {
    getJson<{ set: boolean }>("/api/settings-pin").then(
      (r) => setIsSet(r.set), (e: Error) => setError(e.message));
  }, []);

  const check = async (pin: string) => {
    setBusy(true);
    setError(null);
    try {
      await postJson("/api/settings-pin/check", { pin });
      onUnlocked();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  };

  const create = async (pin: string) => {
    if (first === null) { setFirst(pin); setError(null); return; }
    if (pin !== first) {
      setFirst(null);
      setError("The two PINs were different. Start again.");
      return;
    }
    setBusy(true);
    setError(null);
    try {
      await postJson("/api/settings-pin", { pin });
      onUnlocked();
    } catch (e) {
      setFirst(null);
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  };

  const title = isSet === false
    ? (first === null ? "Choose a settings PIN (4–8 digits)" : "Enter the same PIN again")
    : "Settings PIN";

  return (
    <div className="prod-lock">
      <div className="prod-lock-inner">
        <h1>Treadmill settings</h1>
        <p className="muted">
          {isSet === false
            ? "No settings PIN is set on this machine yet. Choose one now: it will be asked every time "
              + "Settings is opened. Keep it to the people who calibrate and service the machine."
            : "Calibration, belt pairing and deck setup. Enter the settings PIN."}
        </p>
        {error && <div className="prod-error" role="alert">{error}</div>}
        {isSet === null && !error && <p className="muted">Loading…</p>}
        {isSet !== null && !asking && (
          <button className="prod-btn primary" style={{ marginTop: 18 }} onClick={() => setAsking(true)}>
            Enter PIN
          </button>
        )}
        <button className="prod-btn" style={{ marginTop: 26 }} onClick={onCancel}>← Back</button>
        <button className="prod-btn danger" style={{ marginTop: 14 }} onClick={onStopEverything}>
          Stop the treadmill
        </button>
        <p className="muted" style={{ fontSize: 12, marginTop: 10 }}>Stopping never needs a PIN.</p>
      </div>

      {isSet !== null && asking && !busy && (
        <Keypad
          key={`${isSet}-${first ?? ""}-${error ?? ""}`}
          title={error ?? title}
          mask
          onCancel={() => { setAsking(false); setFirst(null); }}
          onDone={(pin) => void (isSet ? check(pin) : create(pin))}
        />
      )}
    </div>
  );
}
