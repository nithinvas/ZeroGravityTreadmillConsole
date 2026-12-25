import { fmtNum } from "../format";
import { LiveGaitChart } from "../components/LiveGaitChart";
import { BalancePanel } from "./components/BalancePanel";
import { FootForceChart } from "./components/FootForceChart";
import { WeightBearingPanel } from "./components/WeightBearingPanel";
import type { FootTiming, GaitTiming, SessionLive } from "../types";

/**
 * The Gait analysis tab: what the walking looks like, foot by foot.
 *
 * How fast and how far each step goes (cadence, step and stride length), how
 * each foot's time is spent (stance, swing, support), how each leg is loaded,
 * and how all of it is moving over the last few minutes.
 *
 * The left / right balance is always here. Peak load per leg is here only
 * when no weight-bearing limit was set: with a limit it is a safety reading,
 * and lives on the Session tab where it cannot be missed.
 */
export function GaitPanel({ session }: { session: SessionLive }) {
  const g = session.gait;
  const limitSet = session.weight_bearing.limit_kg !== null;
  return (
    <div className="gait">
      {/* Three full-height columns: how each step goes, how each leg is loaded, and the trend. */}
      <div className="gait-col">
        <div className="prod-metrics">
          <Metric label="Cadence" value={fmtNum(g.cadence_spm, 0)} unit="steps/min" />
          <Metric label="Step length" value={fmtNum(g.step_length_m, 2)} unit="m" />
          <Metric label="Stride length" value={fmtNum(g.stride_length_m, 2)} unit="m" />
        </div>
        <TimingTable timing={session.timing} />
      </div>
      <div className="gait-col">
        <BalancePanel balance={session.balance} />
        <section className="panel">
          <div className="panel-head"><h2>Peak load per leg</h2></div>
          {!limitSet && <WeightBearingPanel wb={session.weight_bearing} compact />}
          <LiveFeet session={session} />
        </section>
      </div>
      <div className="gait-col">
        <LiveGaitChart gait={g} timing={session.timing ?? { available: false, reason: null }} />
      </div>
    </div>
  );
}

function Metric({ label, value, unit }: { label: string; value: string; unit: string }) {
  return (
    <div className="prod-metric">
      <div className="l">{label}</div>
      <div className="v">{value}</div>
      <div className="u">{unit}</div>
    </div>
  );
}

const ROWS: { key: keyof FootTiming; label: string; unit: string; digits: number; ratio?: "stance" | "swing" | "single_support" }[] = [
  { key: "stance_s", label: "Stance time", unit: "s", digits: 2, ratio: "stance" },
  { key: "swing_s", label: "Swing time", unit: "s", digits: 2, ratio: "swing" },
  { key: "single_support_s", label: "Single support", unit: "s", digits: 2, ratio: "single_support" },
  { key: "stance_pct", label: "Stance, % of stride", unit: "%", digits: 0 },
];

/** Left against right. A difference only gets called out past 10%: below that it is within normal walking. */
export function TimingTable({ timing, basis }: {
  timing?: GaitTiming;
  /** What the figures are medians of; live, the last few strides. */
  basis?: string;
}) {
  if (!timing || !timing.available || !timing.left || !timing.right) {
    return (
      <section className="panel">
        <div className="panel-head"><h2>Step timing</h2></div>
        <div className="prod-empty">
          <strong>Not available yet.</strong>
          <div className="muted" style={{ marginTop: 6, fontSize: 13 }}>
            {timing?.reason ?? "This console does not measure step timing."}
          </div>
        </div>
      </section>
    );
  }
  const { left, right } = timing;
  return (
    <section className="panel">
      <div className="panel-head">
        <h2>Step timing <span className="muted">· {basis ?? `last ${Math.min(left.n, right.n)} strides each foot`}</span></h2>
      </div>
      <table className="gait-table">
        <thead>
          <tr><th /><th>Left</th><th>Right</th><th>Difference</th></tr>
        </thead>
        <tbody>
          {ROWS.map((r) => {
            const ratio = r.ratio ? (timing[`${r.ratio}_ratio`] as number | undefined) : undefined;
            const shorter = r.ratio ? (timing[`${r.ratio}_shorter`] as string | null | undefined) : undefined;
            const notable = ratio !== undefined && ratio >= 1.1;
            return (
              <tr key={r.key}>
                <th>{r.label}</th>
                <td className="mono">{fmtNum(left[r.key], r.digits)} <small>{r.unit}</small></td>
                <td className="mono">{fmtNum(right[r.key], r.digits)} <small>{r.unit}</small></td>
                <td className={notable ? "warn" : "muted"}>
                  {ratio === undefined ? "" : notable && shorter
                    ? `${shorter} ${Math.round((ratio - 1) * 100)}% shorter`
                    : "even"}
                </td>
              </tr>
            );
          })}
          <tr>
            <th>Double support, % of stride</th>
            <td className="mono" colSpan={2} style={{ textAlign: "center" }}>
              {timing.running ? "none (running)" : <>{fmtNum(timing.double_support_pct ?? null, 0)} <small>%</small></>}
            </td>
            <td />
          </tr>
        </tbody>
      </table>
      <p className="muted" style={{ fontSize: 12, marginTop: 10 }}>
        From one deck, not yet checked against a reference: compare left with right, and one
        session with the next, before reading the exact values.
      </p>
    </section>
  );
}

function LiveFeet({ session }: { session: SessionLive }) {
  const feet = session.feet;
  if (feet.quality === "unusable") {
    return (
      <div className="prod-empty">
        <strong>Left / right load is not available.</strong>
        <div className="muted" style={{ marginTop: 6, fontSize: 13 }}>
          {feet.reason || "Waiting for enough walking to tell the two feet apart."}
        </div>
      </div>
    );
  }
  return (
    <div>
      {feet.quality === "fair" && (
        <div className="muted" style={{ fontSize: 12.5, marginBottom: 8 }}>
          {feet.reason} — read the shape, not the exact numbers.
        </div>
      )}
      <FootForceChart points={feet.samples} bodyWeightKg={feet.body_weight_kg} seconds={10} height={300} />
      <p className="muted" style={{ fontSize: 12, marginTop: 10 }}>
        Estimated from one deck, not two force plates. A break in a line is a
        moment the console could not resolve, not a moment the foot was unloaded.
      </p>
    </div>
  );
}
