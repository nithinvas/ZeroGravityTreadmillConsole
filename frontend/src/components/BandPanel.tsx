import { useState } from "react";
import { postJson } from "../api";
import type { BandState, FoundBand } from "../types";
import { bandStatus, vitalView } from "../production/band";

/**
 * The wrist band: which one belongs to this machine, and what it is reading.
 *
 * One band per console. The console connects to the registered band only, so in
 * a clinic with two machines each reads its own patient's band and never the
 * other's. Register by the code at the end of the band's name ("JCV8B C939D3"),
 * and label the band with the machine it belongs to.
 */
export function BandPanel({ band: b }: { band: BandState | undefined }) {
  const [found, setFound] = useState<FoundBand[] | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  if (!b) return null;
  if (!b.available) {
    return (
      <section className="panel band">
        <h2>Wrist band</h2>
        <p className="muted">This console was started without band support (--band none).</p>
      </section>
    );
  }

  const act = async (what: string, run: () => Promise<unknown>) => {
    setBusy(what);
    setError(null);
    try {
      await run();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(null);
    }
  };
  const scan = () => act("scan", async () => {
    setFound((await postJson<{ found: FoundBand[] }>("/api/band/scan", {})).found);
  });
  const register = (address: string | null, name: string) => act(address ?? "forget", async () => {
    await postJson("/api/band/register", { address, name });
    setFound((rows) => rows?.map((r) => ({ ...r, registered: r.address === address })) ?? null);
  });

  const s = bandStatus(b);
  const hr = vitalView(b, "heart_rate");
  const spo2 = vitalView(b, "spo2");
  const temp = vitalView(b, "skin_temp");
  const pill = s.tone === "ok" ? "streaming" : s.tone === "bad" || s.tone === "off" ? "disconnected" : "waiting";

  return (
    <section className="panel band">
      <div className="panel-head">
        <h2>Wrist band <span className="muted">· heart rate and SpO₂</span></h2>
        <div className={`pill pill-${pill}`}><span className="dot" />{s.text}</div>
      </div>

      {b.registered && (
        <div className="band-readings">
          <div><strong>{hr.value}</strong> <span className="muted">{hr.unit}</span><div className="muted">Heart rate</div></div>
          <div><strong>{spo2.value}</strong> <span className="muted">{spo2.unit}</span><div className="muted">SpO₂</div></div>
          <div><strong>{temp.value}</strong> <span className="muted">{temp.unit}</span><div className="muted">Skin temperature</div></div>
          <div>
            <strong>{b.battery_percent ?? "—"}</strong> <span className="muted">%</span>
            <div className="muted">Band battery</div>
          </div>
        </div>
      )}
      {s.todo && s.tone !== "ok" && <p className="hint">{s.todo}</p>}

      <div className="treadmill-picker">
        <h3>This machine's band</h3>
        <p className="muted">
          {b.address
            ? <>Registered: <strong>{b.registered_name || b.device_name || b.address}</strong>{" "}
                <span className="mono">{b.address}</span>. This console connects to no other band.</>
            : "No band registered: the console connects to none. Close the band's phone app, then scan."}
        </p>
        <div className="actions">
          <button className="btn" disabled={busy !== null || b.scanning} onClick={() => void scan()}>
            {busy === "scan" || b.scanning ? "Scanning… (8 s)" : "Scan for bands"}
          </button>
          {b.connected && (
            <button className="btn ghost" disabled={busy !== null}
              onClick={() => void act("disconnect", () => postJson("/api/band/disconnect", {}))}>
              Disconnect
            </button>
          )}
          {!b.connected && b.address && (
            <button className="btn ghost" disabled={busy !== null || b.state === "connecting"}
              onClick={() => void act("connect", () => postJson("/api/band/connect", {}))}>
              Connect
            </button>
          )}
          {b.address && (
            <button className="btn ghost" disabled={busy !== null} onClick={() => void register(null, "")}>
              Unregister
            </button>
          )}
        </div>
        {found !== null && found.length === 0 && (
          <p className="hint">
            None found. Is the band charged and within a few metres? A band connected to a phone does
            not show up: close the JCVital app or switch the phone's Bluetooth off.
          </p>
        )}
        {found !== null && found.length > 0 && (
          <ul className="treadmill-found">
            {found.map((f) => (
              <li key={f.address}>
                <span>
                  <strong>{f.name}</strong>{" "}
                  <span className="mono muted">{f.address}</span>
                  {f.rssi !== null && <span className="muted"> · {f.rssi} dBm</span>}
                  {f.connected && <span className="pill pill-streaming"><span className="dot" />Connected</span>}
                </span>
                {f.registered
                  ? <span className="muted">This machine's band</span>
                  : (
                    <button className="btn" disabled={busy !== null} onClick={() => void register(f.address, f.name)}>
                      {busy === f.address ? "Registering…" : "Register to this machine"}
                    </button>
                  )}
              </li>
            ))}
          </ul>
        )}
        {error && <p className="error" role="alert">{error}</p>}
      </div>
    </section>
  );
}
