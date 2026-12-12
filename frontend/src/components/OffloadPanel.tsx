import { useState } from "react";
import { postJson } from "../api";
import { fmtNum } from "../format";
import type { BwsState } from "../types";
import { PressureLog } from "./PressureLog";

/**
 * Bringing the air pump up, and watching it work.
 *
 * This is a technician's screen, not a therapist's. It exists because three
 * numbers about this rig are unknown until somebody measures them — how fast the
 * chamber leaks, what the triac curve looks like, and how long a sweep takes
 * with a person standing in it — and because the hardware has two properties
 * that make an unattended console a bad idea:
 *
 * * The board has no watchdog. If this console stops talking, the pump holds
 *   its last power for ever.
 * * The chamber has no valve. Down is a leak, at whatever rate the seal gives.
 *
 * So the warning at the top is not boilerplate, the Pump off button is the
 * largest control on the screen and never moves, and every number says whether
 * it was measured or merely asked for.
 */
export function OffloadPanel({ bws: b }: { bws: BwsState }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [power, setPower] = useState(0);
  const [offload, setOffload] = useState(30);
  const [acknowledged, setAcknowledged] = useState(false);
  // Refusals mean the link would not carry the payload, so the board never saw
  // it. Nothing else distinguishes that from a pump that did not respond.
  const refused = b.commands?.refused ?? 0;

  const send = async (path: string, body?: object) => {
    setBusy(true);
    setError(null);
    try {
      await postJson(path, body ?? {});
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  };

  if (!b.available) {
    return (
      <section className="panel">
        <h2>Offloading</h2>
        <p className="muted">
          This console was started without the air pump, so offloading is a number
          a therapist sets by hand and nothing on the machine moves.
        </p>
        <p className="muted" style={{ fontSize: 12.5 }}>
          To enable it, start the console with <code>--pump usb</code> on a board
          running the link firmware. Read the warning on this screen first.
        </p>
      </section>
    );
  }

  const cal = b.calibration;
  const running = b.state === "calibrating";
  const faulted = b.state === "fault";

  return (
    <section className="panel offload">
      <div className="panel-head">
        <h2>Offloading</h2>
        <div className={`pill pill-${faulted ? "disconnected" : b.state === "idle" ? "waiting" : "streaming"}`}>
          <span className="dot" />
          {faulted ? "Fault" : STATE_LABEL[b.state] ?? b.state}
        </div>
      </div>

      {/* Never collapsed and never dismissible: it is true for as long as this
          firmware is on the board, not just the first time somebody looks. */}
      <div className="warn-box" role="note">
        <strong>Somebody must stay with the machine.</strong>
        <ul>
          <li>
            The board has <strong>no watchdog</strong>. If this console or the
            browser stops, the pump keeps running at its last setting. The mains
            switch is the only thing that will stop it.
          </li>
          <li>
            The chamber has <strong>no vent</strong>. "Pump off" stops adding air;
            the pressure then falls only as fast as the seal leaks.
          </li>
          <li>
            Pressure is cut automatically above{" "}
            <strong>{fmtNum(b.ceiling_psi, 2)} psi</strong>
            {b.stops_pump_without_pressure ? ", if the readings stop arriving," : ""} or
            if the board disconnects — <strong>except when driving by hand</strong>,
            which ignores the pressure sensor. That is host-side only.
          </li>
          {!b.stops_pump_without_pressure && (
            <li>
              If the pressure readings <strong>stop arriving, the pump keeps running</strong>{" "}
              at the power it had. Nothing watches the chamber until they return —
              stop the pump yourself if they do not.
            </li>
          )}
          <li>Bring the rig up with a weighted dummy before anybody is zipped in.</li>
        </ul>
      </div>

      {faulted && (
        <div className="prod-error" role="alert">
          <strong>The pump was stopped.</strong> {b.fault}
          <div style={{ marginTop: 8 }}>
            <button className="btn" disabled={busy} onClick={() => void send("/api/bws/rearm")}>
              Clear and re-arm
            </button>
          </div>
        </div>
      )}
      {!faulted && b.fault && <div className="prod-error" role="alert">{b.fault}</div>}
      {error && <div className="prod-error" role="alert">{error}</div>}

      <div className="readouts">
        <Readout label="Chamber" value={b.gauge_psi === null ? "—" : fmtNum(b.gauge_psi, 3)}
                 unit="psi above room" tone={b.gauge_psi !== null && b.gauge_psi > b.ceiling_psi * 0.8 ? "warn" : ""} />
        <Readout label="Sensor" value={b.absolute_psi === null ? "—" : fmtNum(b.absolute_psi, 2)}
                 unit={b.saturated ? "psi — SATURATED" : "psi absolute"}
                 tone={b.saturated ? "warn" : ""} />
        <Readout label="Pump" value={String(b.power_percent)} unit="% commanded" />
        <Readout label="On the deck" value={b.deck_kg === null ? "—" : fmtNum(b.deck_kg, 1)}
                 unit={b.deck_stable === false ? "kg — moving" : "kg"} />
        <Readout label="Measured offload"
                 value={b.measured_offload === null ? "—" : fmtNum(b.measured_offload, 1)}
                 unit="% from the load cells" />
        <Readout label="Readings" value={b.pressure_fresh ? "arriving" : "stopped"}
                 unit={b.pressure_silent_s ? `none for ${fmtNum(b.pressure_silent_s, 0)} s — pump held`
                   : "about 4 a second"}
                 tone={b.pressure_fresh ? "" : "warn"} />
        {/* The board acknowledges no command, so this is the only way to tell a
            pump that ignored an order from one that never received it. */}
        <Readout label="Commands out" value={String(b.commands?.sent ?? 0)}
                 unit={refused > 0 ? `sent — ${refused} REFUSED` : "sent, none refused"}
                 tone={refused > 0 ? "warn" : ""} />
      </div>

      {/* Largest control, fixed position, always enabled. */}
      <button className="btn danger big" style={{ width: "100%", marginTop: 14 }}
              onClick={() => void send("/api/bws/vent")}>
        ■ PUMP OFF
      </button>

      <h3>1 · Tare the sensor</h3>
      <p className="muted">
        The sensor reads absolute pressure, so the room has to be measured before
        the chamber means anything. Pump off, nobody touching the shorts, two seconds.
      </p>
      <div className="row">
        <button className="btn" disabled={busy || running} onClick={() => void send("/api/bws/tare")}>
          {b.state === "taring" ? "Measuring…" : "Tare"}
        </button>
        <span className="muted">
          {b.tared ? `Room is ${fmtNum(b.ambient_psi ?? 0, 2)} psi` : "Not tared yet"}
        </span>
      </div>

      <h3>2 · Drive the pump by hand</h3>
      <p className="muted">
        For characterising the rig: step the triac and watch what the chamber and
        the deck do. The number is a <em>phase delay</em>, not a power — the
        firmware computes <code>9000 − 70 × percent</code> microseconds, so it is
        strongly non-linear and 1–9% does nothing at all on 60 Hz mains.
      </p>
      <p className="prompt" role="note">
        Pressure readings play no part here: the pump starts and keeps running
        whatever the sensor reports, with <strong>no {fmtNum(b.ceiling_psi, 2)} psi
        cut-out</strong>. Watch the chamber yourself. Pump off, and the board
        disconnecting, still stop it.
      </p>
      {!acknowledged ? (
        <label className="row" style={{ gap: 8 }}>
          <input type="checkbox" checked={acknowledged}
                 onChange={(e) => setAcknowledged(e.target.checked)} />
          <span>I am at the machine and the mains switch is within reach.</span>
        </label>
      ) : (
        <div className="row">
          <input type="range" min={0} max={100} step={1} value={power} style={{ flex: 1 }}
                 aria-label="Pump power" onChange={(e) => setPower(Number(e.target.value))} />
          <span className="mono" style={{ width: 48, textAlign: "right" }}>{power}%</span>
          <button className="btn" disabled={busy || running}
                  onClick={() => void send("/api/bws/power", { percent: power })}>
            Apply
          </button>
        </div>
      )}

      <h3>3 · Calibrate this session</h3>
      <p className="muted">
        Three stops on the way up, with the load cells watching, then a straight
        line fitted through them. The line is never asked for more offload than
        the sweep actually reached.
      </p>
      <div className="row">
        <button className="btn primary" disabled={busy || running || !b.tared}
                onClick={() => void send("/api/bws/calibrate")}>
          Start calibration
        </button>
        {running && (
          <button className="btn danger" disabled={busy}
                  onClick={() => void send("/api/bws/calibrate/abort")}>
            Abort
          </button>
        )}
      </div>

      {cal && (
        <div className="cal-progress">
          <div className="row">
            <strong>{PHASE_LABEL[cal.phase] ?? cal.phase}</strong>
            <span className="muted mono">{fmtNum(cal.elapsed_s, 0)}s</span>
            {cal.target_percent !== null && (
              <span className="muted">aiming for {fmtNum(cal.target_percent, 0)}%</span>
            )}
            {cal.retries > 0 && <span className="muted">retry {cal.retries} of 3</span>}
          </div>
          {(b.prompt || cal.prompt) && (
            <p className="prompt">{b.prompt || cal.prompt}</p>
          )}
          <div className="dots" aria-label="Points recorded">
            {Array.from({ length: cal.points_total }, (_, i) => (
              <span key={i} className={`dot${i < cal.recorded.length ? " on" : ""}`} />
            ))}
          </div>
          {cal.recorded.length > 0 && (
            <table className="grid">
              <thead>
                <tr><th>Landed</th><th>Pressure</th><th>Pump</th><th>Deck</th><th>At</th></tr>
              </thead>
              <tbody>
                {cal.recorded.map((p, i) => (
                  <tr key={i}>
                    <td className="mono">{fmtNum(p.offload_percent, 1)}%</td>
                    <td className="mono">{fmtNum(p.gauge_psi, 4)} psi</td>
                    <td className="mono">{p.power_percent}%</td>
                    <td className="mono">{fmtNum(p.deck_kg, 1)} kg</td>
                    <td className="mono muted">{fmtNum(p.at_s, 0)}s</td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
          {Object.keys(cal.timings).length > 0 && (
            <p className="muted" style={{ fontSize: 12 }}>
              Time in each phase:{" "}
              {Object.entries(cal.timings).map(([k, v]) => `${k} ${fmtNum(v, 0)}s`).join(" · ")}
              {" — this is what tells us which part of the procedure to shorten."}
            </p>
          )}
        </div>
      )}

      {b.mapping && (
        <div className="mapping">
          <h3>The line this session is using</h3>
          <p className="mono">
            pressure = {fmtNum(b.mapping.slope, 5)} × offload% + {fmtNum(b.mapping.intercept, 5)} psi
          </p>
          <p className="muted">
            Fitted through {b.mapping.points.length} points up to{" "}
            {fmtNum(b.mapping.max_offload_percent, 0)}% offload against a baseline of{" "}
            {fmtNum(b.mapping.baseline_kg, 1)} kg. R² {fmtNum(b.mapping.quality.r_squared, 4)},
            worst point off by {fmtNum(b.mapping.quality.max_residual_psi, 4)} psi.
          </p>
          <p className="muted" style={{ fontSize: 12.5 }}>
            Above {fmtNum(b.mapping.max_offload_percent, 0)}% the console refuses rather
            than extending the line. Extrapolating a fit taken over a short range
            overstates the lift by several percent of body weight, which would put
            load back onto a leg that is not meant to take it.
          </p>
        </div>
      )}

      <h3>4 · Hold an offload</h3>
      <div className="row">
        <input type="range" min={0} max={b.mapping ? Math.floor(b.mapping.max_offload_percent) : 80}
               step={1} value={offload} style={{ flex: 1 }} aria-label="Offload"
               onChange={(e) => setOffload(Number(e.target.value))} />
        <span className="mono" style={{ width: 48, textAlign: "right" }}>{offload}%</span>
        <button className="btn primary" disabled={busy || running || !b.calibrated}
                onClick={() => void send("/api/bws/offload", { percent: offload })}>
          Hold
        </button>
      </div>
      {b.target_offload !== null && b.target_offload > 0 && (
        <p className={b.settled ? "muted" : "prompt"}>
          {b.settled
            ? `Holding ${fmtNum(b.target_offload, 0)}%. Load cells say ${
                b.measured_offload === null ? "—" : fmtNum(b.measured_offload, 1) + "%"
              }.`
            : `Adjusting towards ${fmtNum(b.target_offload, 0)}%…`}
        </p>
      )}
      {!b.calibrated && (
        <p className="muted">Calibrate first — without the line there is no pressure to aim for.</p>
      )}

      <h3>5 · Pressure sensor log</h3>
      <p className="muted">
        Every packet the board sends, newest first — about 20 a second. <em>Gap</em> is
        the board&apos;s own clock since the previous packet: about 50 ms is normal,
        amber is over 0.25 s, red is over 2.5 s. The value itself changes only about
        4 times a second, so runs of the same number are normal.
      </p>
      <PressureLog />
    </section>
  );
}

const STATE_LABEL: Record<string, string> = {
  unavailable: "Not fitted",
  idle: "Pump off",
  taring: "Taring",
  calibrating: "Calibrating",
  holding: "Holding",
  manual: "Driven by hand",
  fault: "Fault",
};

const PHASE_LABEL: Record<string, string> = {
  tare: "Measuring the room",
  seat: "Seating the shorts",
  relax: "Letting the chamber down",
  baseline: "Measuring full weight",
  hold: "Recording a point",
  done: "Finished",
  failed: "Failed",
  aborted: "Stopped",
};

function Readout({ label, value, unit, tone = "" }: {
  label: string; value: string; unit: string; tone?: string;
}) {
  return (
    <div className={`readout ${tone}`}>
      <div className="l">{label}</div>
      <div className="v mono">{value}</div>
      <div className="u">{unit}</div>
    </div>
  );
}
