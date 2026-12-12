import { useState } from "react";
import { postJson } from "../api";

const SPOTS: Record<string, [number, number]> = {
  Centre: [0.5, 0.5],
  TL: [0.1, 0.1],
  TR: [0.9, 0.1],
  BR: [0.9, 0.9],
  BL: [0.1, 0.9],
};

/** Two-footed walker presets: each sets everything, so they do not stack. */
const NORMAL = { left_load: 1, right_load: 1, left_roll_m: 0.2, right_roll_m: 0.2, wander_m: 0.004,
                 double_support: 0.2, cadence_spm: 100 };
const GAITS: Record<string, object> = {
  "Even": NORMAL,
  "Protects right leg": { ...NORMAL, right_load: 0.75, right_roll_m: 0.13 },
  "Unsteady": { ...NORMAL, wander_m: 0.025 },
  "Jogging": { ...NORMAL, double_support: -0.25, cadence_spm: 160 },
};

/** Shown only when the backend runs the simulator: stands in for putting weights on a real deck. */
export function SimulatorPanel({ mode }: { mode: string }) {
  const [kg, setKg] = useState("20");
  const [error, setError] = useState<string | null>(null);

  const send = async (body: object) => {
    setError(null);
    try {
      await postJson("/api/simulator/load", body);
    } catch (e) {
      setError((e as Error).message);
    }
  };

  const gait = async (body: object) => {
    setError(null);
    try {
      await postJson("/api/simulator/gait", body);
    } catch (e) {
      setError((e as Error).message);
    }
  };

  const treadmill = async (powered: boolean) => {
    setError(null);
    try {
      await postJson("/api/simulator/treadmill", { powered });
    } catch (e) {
      setError((e as Error).message);
    }
  };

  const band = async (body: object) => {
    setError(null);
    try {
      await postJson("/api/simulator/band", body);
    } catch (e) {
      setError((e as Error).message);
    }
  };

  return (
    <section className="panel sim">
      <h2>Simulator <span className="muted">· now: {mode}</span></h2>
      <div className="actions">
        <button className="btn" onClick={() => send({ mode: "empty" })}>Empty deck</button>
        <button className="btn" onClick={() => send({ mode: "walking" })}>Walker</button>
        <button className="btn" onClick={() => gait({})}>Two-footed walker</button>
      </div>
      <div className="actions">
        {/* The Bluetooth link: switching the simulated treadmill off drops the
            link mid-walk, which is what the console must shout about. */}
        <button className="btn ghost" onClick={() => treadmill(false)}>Treadmill off</button>
        <button className="btn ghost" onClick={() => treadmill(true)}>Treadmill on</button>
      </div>
      <div className="actions">
        {/* The simulated wrist band: on and off the wrist, out of range, a low SpO2. */}
        <button className="btn ghost" onClick={() => band({ worn: true })}>Band on wrist</button>
        <button className="btn ghost" onClick={() => band({ worn: false })}>Band off wrist</button>
        <button className="btn ghost" onClick={() => band({ powered: false })}>Band out of range</button>
        <button className="btn ghost" onClick={() => band({ powered: true })}>Band back</button>
        <button className="btn ghost" onClick={() => band({ spo2_percent: 91, heart_rate_bpm: 118 })}>
          Band: SpO₂ 91, HR 118
        </button>
      </div>
      <div className="actions">
        {/* For the COP test: a walk with known answers. */}
        {Object.entries(GAITS).map(([name, body]) => (
          <button key={name} className="btn ghost" onClick={() => gait(body)}>{name}</button>
        ))}
      </div>
      <div className="actions">
        {/* For the comfortable speed test: a walker who would choose this speed.
            "Matches belt" is the ordinary walker, who keeps pace with any belt. */}
        <span className="muted">Walker prefers:</span>
        {[0, 2, 3, 4, 6].map((v) => (
          <button key={v} className="btn ghost" onClick={() => gait({ preferred_kph: v })}>
            {v === 0 ? "Matches belt" : `${v} km/h`}
          </button>
        ))}
      </div>
      <div className="actions">
        <label className="inline">
          Weight (kg)
          <input inputMode="decimal" value={kg} onChange={(e) => setKg(e.target.value)} />
        </label>
        {Object.entries(SPOTS).map(([name, [x, y]]) => (
          <button key={name} className="btn" onClick={() => send({ mode: "static", kg: Number(kg), x, y })}>
            {name}
          </button>
        ))}
      </div>
      {error && <p className="error">{error}</p>}
    </section>
  );
}
