import { useEffect, useState } from "react";
import { getJson } from "../api";
import { CELL_COLOURS } from "../components/LiveChart";
import { fmtDuration, fmtNum } from "../format";
import type { SessionReport, Spread } from "../types";
import { FootForceChart } from "./components/FootForceChart";
import { WeightBearingReport } from "./components/WeightBearingReport";
import { TimingTable } from "./GaitPanel";
import { mmss } from "./OperationPanel";
import { FitChart, FitList, useBoxSize } from "./fit";
import { CopResult } from "./cop/CopResult";
import { GameReport } from "./games/GameReport";
import { PaceReport } from "./PaceTestPanel";

/**
 * What the therapist reads afterwards, and what goes in the patient's file.
 *
 * The score at the top is a summary, not a measurement — it is spelled out
 * underneath so nobody treats an orange 74 as a diagnosis.
 */
type ReportTab = "overview" | "charts" | "timing" | "load" | "feet" | "deck" | "cop";

export function ReportScreen({ id, onDone }: { id: string; onDone: () => void }) {
  const [tab, setTab] = useState<ReportTab>("overview");
  const [report, setReport] = useState<SessionReport | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [copPart, setCopPart] = useState(0);

  useEffect(() => {
    getJson<SessionReport>(`/api/sessions/${encodeURIComponent(id)}`)
      .then(setReport, (e: Error) => setError(e.message));
  }, [id]);

  if (error) return <div className="prod-empty"><div className="prod-error">{error}</div></div>;
  if (!report) return <div className="prod-empty">Loading the report…</div>;

  const { meta, summary, steps, trace } = report;
  const copTests = report.cop_tests ?? [];
  const accepted = steps.filter((s) => s.accepted);
  const markers = meta.conditions.map((c) => ({
    x: c.start_s,
    label: c.speed_kph === null ? "stopped" : `${c.speed_kph} km/h`,
  }));
  const file = (name: string) => `/api/sessions/${encodeURIComponent(id)}/files/${name}`;

  const cadence = accepted.filter((s) => s.stride_time_s)
    .map((s) => [s.time_s, 120 / (s.stride_time_s as number)] as [number, number]);
  const stepLength = accepted.filter((s) => s.step_length_m !== null)
    .map((s) => [s.time_s, s.step_length_m as number] as [number, number]);

  const score = gaitScore(summary?.blocks?.[0]?.cadence_spm, summary?.steps_accepted, summary?.steps_total);

  return (
    <div className="fit-screen">
      <div style={{ display: "flex", alignItems: "center", gap: 16 }}>
        <div>
          <h2 style={{ margin: 0 }}>{meta.details.patient_name || meta.details.patient_id}</h2>
          <div className="muted" style={{ fontSize: 13 }}>
            <span className="mono">{meta.details.patient_id}</span> · {localTime(meta.started_at)} · {meta.status}
          </div>
        </div>
        <div style={{ marginLeft: "auto", display: "flex", gap: 10 }}>
          <a className="prod-btn ghost" href={file("steps.csv")} download>steps.csv</a>
          <a className="prod-btn ghost" href={file("trace.csv")} download>trace.csv</a>
          <button className="prod-btn primary" onClick={onDone}>Done</button>
        </div>
      </div>

      <div className="prod-summary">
        <Tile label="Duration" value={fmtDuration(meta.duration_s)} />
        <Tile label="Walking" value={summary ? fmtDuration(summary.walking_s) : "—"} />
        <Tile label="Distance" value={summary ? `${fmtNum(summary.distance_m, 1)} m` : "—"} />
        <Tile label="Steps" value={summary ? `${summary.steps_accepted} / ${summary.steps_total}` : "—"} />
        <Tile label="Offloading" value={meta.details.bws_percent !== null ? `${meta.details.bws_percent}%` : "—"} tone="warn" />
        <Tile label="Deck height" value={meta.height_mm ? `${meta.height_mm} mm` : "—"} />
      </div>

      {report.pace_test && <PaceReport saved={report.pace_test} />}

      {report.game && <GameReport saved={report.game} patientId={meta.details.patient_id} sessionId={meta.id} />}

      {summary?.operation && <OperationTiles op={summary.operation} />}

      <div className="prod-tabs" style={{ margin: 0, flex: "none" }}>
        {([["overview", "Overview"], ["charts", "Cadence & step length"], ["timing", "Step timing"],
           ["load", "Weight bearing"],
           ["feet", "Left / right load"], ["deck", "Load on the deck"],
           ...(copTests.length ? [["cop", "COP test"]] : [])] as [ReportTab, string][]).map(([k, label]) => (
          <button key={k} className={`prod-tab${tab === k ? " on" : ""}`} onClick={() => setTab(k)}>{label}</button>
        ))}
      </div>

      <div className="fit-fill">
        {tab === "overview" && (
          <div className="prod-two" style={{ flex: 1, minHeight: 0, alignItems: "stretch" }}>
            <div className="prod-card prod-score">
              <div className="prod-eyebrow">Gait quality</div>
              <div className="n">{score === null ? "—" : score}</div>
              <div className="prod-progress" style={{ marginTop: 10 }}>
                <span style={{ width: `${score ?? 0}%`, background: "var(--warn)" }} />
              </div>
              <p className="muted" style={{ fontSize: 12.5, marginBottom: 0 }}>
                A summary of how much of the walk the engine could measure confidently, not a
                clinical assessment. The numbers it is built from are alongside.
              </p>
            </div>
            <div className="prod-card" style={{ display: "flex", flexDirection: "column", minHeight: 0 }}>
              <div className="prod-eyebrow">Per condition</div>
              <FitList items={summary?.blocks ?? []} keyOf={(b) => String(b.condition.id)} gap={6}
                label="Condition pages"
                empty={<p className="muted">No steps were recorded.</p>}
                render={(b) => (
                  <div className="prod-dl-row">
                    <span>
                      {b.condition.speed_kph === null ? "Belt stopped" : `${b.condition.speed_kph} km/h`}
                      {" "}· {b.steps_accepted} steps
                    </span>
                    <span className="mono">{spread(b.cadence_spm, 1)} /min · {spread(b.step_length_m, 2)} m</span>
                  </div>
                )} />
            </div>
          </div>
        )}

        {tab === "charts" && (
          <div className="prod-two" style={{ flex: 1, minHeight: 0, alignItems: "stretch" }}>
            <div className="prod-card" style={{ display: "flex", flexDirection: "column", minHeight: 0 }}>
              <div className="prod-eyebrow">Cadence</div>
              <FitChart yLabel="steps/min" markers={markers}
                series={[{ name: "per stride", colour: "#4cc2ff", dots: true, points: cadence }]} />
            </div>
            <div className="prod-card" style={{ display: "flex", flexDirection: "column", minHeight: 0 }}>
              <div className="prod-eyebrow">Step length</div>
              <FitChart yLabel="m" markers={markers}
                series={[{ name: "per step", colour: "#19e5a5", dots: true, points: stepLength }]} />
            </div>
          </div>
        )}

        {tab === "timing" && (
          <div style={{ overflow: "auto", minHeight: 0, maxWidth: 760 }}>
            <TimingTable
              timing={summary?.timing ?? { available: false, reason: "Not measured in this session: recorded before step timing was added." }}
              basis={summary?.timing?.available
                ? `median of ${summary.timing.strides} ${summary.timing.running ? "running " : ""}strides${
                  !summary.timing.running && summary.timing.running_strides ? ", running strides left out" : ""}`
                : undefined} />
          </div>
        )}

        {tab === "load" && <WeightBearingReport summary={summary} meta={meta} />}

        {tab === "cop" && copTests.length > 0 && (
          <div style={{ overflow: "auto", minHeight: 0 }}>
            {copTests.length > 1 && (
              <div className="cop-parts">
                {copTests.map((p, i) => (
                  <button key={p.id} className={`prod-chip${i === copPart ? " on" : ""}`} onClick={() => setCopPart(i)}>
                    Test {p.test}{p.part > 1 ? `.${p.part}` : ""} · {p.speed_kph ?? "—"} km/h
                    {p.status === "too_short" ? " · too short" : ""}
                  </button>
                ))}
              </div>
            )}
            <CopResult part={copTests[Math.min(copPart, copTests.length - 1)]} file={file} />
          </div>
        )}

        {tab === "feet" && (
          <FeetCard report={report} />
        )}

        {tab === "deck" && (
          <div className="prod-card" style={{ flex: 1, display: "flex", flexDirection: "column", minHeight: 0 }}>
            <div className="prod-eyebrow">Load on the deck</div>
            <FitChart yLabel="kg" markers={markers} series={[
              { name: "total", colour: "#e8f0f7", points: zip(trace.time_s, trace.total_kg) },
              { name: "TL", colour: CELL_COLOURS[0], points: zip(trace.time_s, trace.tl_kg) },
              { name: "TR", colour: CELL_COLOURS[1], points: zip(trace.time_s, trace.tr_kg) },
              { name: "BR", colour: CELL_COLOURS[2], points: zip(trace.time_s, trace.br_kg) },
              { name: "BL", colour: CELL_COLOURS[3], points: zip(trace.time_s, trace.bl_kg) },
            ]} />
          </div>
        )}
      </div>
    </div>
  );
}

function Tile({ label, value, tone = "" }: { label: string; value: string; tone?: string }) {
  return (
    <div className="prod-stat">
      <div className="n" style={tone === "warn" ? { color: "var(--warn)" } : undefined}>{value}</div>
      <div className="l">{label}</div>
    </div>
  );
}

/**
 * A single number for the top of the report: what fraction of detected steps the
 * engine was confident about. Deliberately simple and deliberately explained —
 * an unexplained score invites being read as a clinical result.
 */
function gaitScore(_cadence: Spread | undefined, accepted?: number, total?: number): number | null {
  if (!total) return null;
  return Math.round(((accepted ?? 0) / total) * 100);
}

function spread(s: Spread, digits: number): string {
  return s.median === null ? "—" : fmtNum(s.median, digits);
}

function zip(xs: number[], ys: number[]): [number, number][] {
  return xs.map((x, i) => [x, ys[i]]);
}

function localTime(iso: string | null): string {
  if (!iso) return "—";
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? iso : d.toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });
}


/**
 * Per-foot load across the whole session.
 *
 * These are the same curves that were on the screen during the session -- the
 * console wrote down what it computed live rather than recomputing it here, so
 * the record cannot disagree with what the therapist watched.
 */
function FeetCard({ report }: { report: SessionReport }) {
  const feet = report.feet;
  if (!feet || feet.t.length < 2) return <p className="muted">No left/right load was recorded.</p>;

  const points = feet.t.map((t, i) => ({ t, left: feet.left[i], right: feet.right[i] }));
  const resolved = points.filter((p) => p.left !== null);
  // Mean total load over the session is the weight the deck actually carried,
  // which is the right reference even when body-weight support took some of it.
  const bw = Math.max(1, Math.round(
    feet.total.reduce((a, b) => a + b, 0) / Math.max(1, feet.total.length)));

  const peak = (side: "left" | "right") =>
    resolved.reduce((m, p) => Math.max(m, p[side] ?? 0), 0);
  const pl = peak("left");
  const pr = peak("right");
  const asym = pl + pr > 0 ? (200 * Math.abs(pl - pr)) / (pl + pr) : 0;

  return (
    <div className="prod-card" style={{ flex: 1, display: "flex", flexDirection: "column", minHeight: 0 }}>
      <div className="prod-eyebrow">Left / right load</div>
      <FeetChart points={points} bodyWeightKg={bw} />
      <div style={{ display: "flex", gap: 26, marginTop: 14, flexWrap: "wrap" }}>
        <Figure label="Peak, left" value={`${pl.toFixed(1)} kg`} />
        <Figure label="Peak, right" value={`${pr.toFixed(1)} kg`} />
        <Figure label="Difference" value={`${asym.toFixed(1)}%`} />
      </div>
      <p className="muted" style={{ fontSize: 12, marginTop: 12, marginBottom: 0 }}>
        Estimated by splitting one deck between two feet, not measured with two
        force plates. Gaps are moments that could not be resolved.
      </p>
    </div>
  );
}

/** The feet chart, as tall as the card has room for. */
function FeetChart({ points, bodyWeightKg }: { points: Parameters<typeof FootForceChart>[0]["points"]; bodyWeightKg: number }) {
  const [ref, box] = useBoxSize<HTMLDivElement>();
  return (
    <div ref={ref} style={{ flex: 1, minHeight: 160, overflow: "hidden" }}>
      <FootForceChart points={points} bodyWeightKg={bodyWeightKg} height={Math.max(160, box.h - 8)} showAll />
    </div>
  );
}

function Figure({ label, value }: { label: string; value: string }) {
  return (
    <div>
      <div style={{ fontSize: 20, fontWeight: 700 }}>{value}</div>
      <div className="muted" style={{ fontSize: 12 }}>{label}</div>
    </div>
  );
}

/** Calories, belt distance, pace, and pain and effort across the session. */
export function OperationTiles({ op }: { op: NonNullable<SessionReport["summary"]>["operation"] & object }) {
  const pace = op.average_speed_kph && op.average_speed_kph >= 0.5 ? 60 / op.average_speed_kph : null;
  const v = op.vitals;
  const pain = op.pain_start === null ? "—"
    : `${op.pain_start} → ${op.pain_peak} → ${op.pain_end}`;
  return (
    <div className="prod-summary" style={{ marginTop: 10 }}>
      <Tile label="Calories" value={`≈ ${fmtNum(op.kcal, 0)} kcal`} />
      <Tile label="Belt distance" value={`${fmtNum(op.belt_distance_m, 0)} m`} />
      <Tile label="Average pace" value={pace === null ? "—" : `${mmss(pace * 60)} /km`} />
      <Tile label="Pain start → peak → end" value={pain} tone={op.pain_peak !== null && op.pain_peak >= 7 ? "warn" : ""} />
      <Tile label="Peak effort" value={op.effort_peak === null ? "—" : `${op.effort_peak} / 10`} />
      <Tile label="Heart rate avg · max"
            value={v?.heart_rate_mean == null ? "—"
              : `${fmtNum(v.heart_rate_mean, 0)} · ${v.heart_rate_max ?? "—"} bpm`} />
      <Tile label="Resting SpO₂" value={v?.resting_spo2_percent == null ? "—" : `${v.resting_spo2_percent} %`}
            tone={v?.resting_spo2_percent != null && v.resting_spo2_percent < 92 ? "warn" : ""} />
    </div>
  );
}
