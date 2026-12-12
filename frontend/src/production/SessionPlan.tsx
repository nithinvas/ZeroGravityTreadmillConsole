import { fmtNum } from "../format";

/**
 * The session plan, on the Verify step: how long, how fast to start, the
 * incline, and the patient's pain before anything moves.
 *
 * The countdown on the Operation page counts the belt's moving time against
 * the duration, and at zero the console slows the belt down and stops it.
 */

export interface SessionPlan {
  /** Null: no countdown, just elapsed time. */
  durationMin: number | null;
  startSpeedKph: number;
  startInclinePct: number;
  /** Numeric Pain Rating Scale before starting, 0-10; null if not asked. */
  baselinePain: number | null;
}

export const DEFAULT_PLAN: SessionPlan = {
  durationMin: 10, startSpeedKph: 1.0, startInclinePct: 0, baselinePain: null,
};

const DURATIONS = [5, 10, 15, 20, 30];
const SPEEDS = [0.5, 1.0, 1.5, 2.0, 3.0];

export function SessionPlanCard({ plan, onChange, minKph = 0.5, maxKph = 6, stepKph = 0.1, test = false }: {
  plan: SessionPlan;
  onChange: (p: SessionPlan) => void;
  minKph?: number;
  maxKph?: number;
  stepKph?: number;
  /** An assessment: level, and over when the test is, so no countdown or incline. */
  test?: boolean;
}) {
  const set = (patch: Partial<SessionPlan>) => onChange({ ...plan, ...patch });
  const clampSpeed = (v: number) =>
    Math.min(maxKph, Math.max(minKph, Math.round(v / stepKph) * stepKph));
  return (
    <div className="prod-card" aria-label={test ? "Comfortable speed" : "Session plan"}>
      <div className="prod-eyebrow">{test ? "Comfortable speed" : "Session plan"}</div>
      {test && (
        <p className="muted" style={{ fontSize: 13.5, margin: "0 0 12px" }}>
          Select a speed you can walk at comfortably. The belt starts at this speed, and you can
          still adjust it before the recording starts.
        </p>
      )}
      <div className="plan-grid">
        {!test && <>
        <span className="plan-l">Duration</span>
        <div className="prod-chips">
          {DURATIONS.map((m) => (
            <button key={m} className={`prod-chip${plan.durationMin === m ? " on" : ""}`}
                    aria-pressed={plan.durationMin === m} onClick={() => set({ durationMin: m })}>
              {m} min
            </button>
          ))}
          <span className="prod-stepper" style={{ marginLeft: 6 }}>
            <button aria-label="Less time" disabled={!plan.durationMin || plan.durationMin <= 1}
                    onClick={() => set({ durationMin: Math.max(1, (plan.durationMin ?? 10) - 1) })}>−</button>
            <span className="val">{plan.durationMin ?? "—"}</span>
            <button aria-label="More time"
                    onClick={() => set({ durationMin: Math.min(240, (plan.durationMin ?? 9) + 1) })}>+</button>
          </span>
          <button className={`prod-chip${plan.durationMin === null ? " on" : ""}`}
                  aria-pressed={plan.durationMin === null} onClick={() => set({ durationMin: null })}>
            No countdown
          </button>
        </div>
        </>}

        <span className="plan-l">{test ? "Speed" : "Start speed"}</span>
        <div className="prod-chips">
          {SPEEDS.filter((v) => v >= minKph - 1e-9 && v <= maxKph + 1e-9).map((v) => (
            <button key={v} className={`prod-chip${Math.abs(plan.startSpeedKph - v) < 1e-9 ? " on" : ""}`}
                    onClick={() => set({ startSpeedKph: v })}>
              {fmtNum(v, 1)}
            </button>
          ))}
          <span className="prod-stepper" style={{ marginLeft: 6 }}>
            <button aria-label="Slower start" onClick={() => set({ startSpeedKph: clampSpeed(plan.startSpeedKph - stepKph) })}>−</button>
            <span className="val">{fmtNum(plan.startSpeedKph, 1)}</span>
            <button aria-label="Faster start" onClick={() => set({ startSpeedKph: clampSpeed(plan.startSpeedKph + stepKph) })}>+</button>
          </span>
          <span className="muted">km/h</span>
        </div>

        {!test && <>
        <span className="plan-l">Incline</span>
        <div className="prod-chips">
          <span className="prod-stepper">
            <button aria-label="Less incline" disabled={plan.startInclinePct <= 0}
                    onClick={() => set({ startInclinePct: Math.max(0, plan.startInclinePct - 1) })}>−</button>
            <span className="val">{plan.startInclinePct}</span>
            <button aria-label="More incline"
                    onClick={() => set({ startInclinePct: Math.min(15, plan.startInclinePct + 1) })}>+</button>
          </span>
          <span className="muted">%</span>
        </div>
        </>}

        {!test && <>
        <span className="plan-l">Pain now</span>
        <div>
          <RatingButtons value={plan.baselinePain} label="Pain before starting"
                         onPick={(v) => set({ baselinePain: plan.baselinePain === v ? null : v })} />
          <div className="muted" style={{ fontSize: 12, marginTop: 4 }}>
            0 = no pain, 10 = worst imaginable. Optional — tap again to clear.
          </div>
        </div>
        </>}
      </div>
    </div>
  );
}

/** Eleven big buttons, 0 to 10: the pain and effort scales use the same row. */
export function RatingButtons({ value, onPick, label, disabled = false }: {
  value: number | null;
  onPick: (v: number) => void;
  label: string;
  disabled?: boolean;
}) {
  return (
    <div className="rating-row" role="group" aria-label={label}>
      {Array.from({ length: 11 }, (_, v) => (
        <button key={v} className={`rating-b r${v}${value === v ? " on" : ""}`} disabled={disabled}
                aria-pressed={value === v} onClick={() => onPick(v)}>
          {v}
        </button>
      ))}
    </div>
  );
}
