import { useEffect, useState } from "react";
import { getJson } from "../api";
import { fmtDuration } from "../format";
import { Icon } from "./Icon";

/**
 * The patient advisor: progress across this patient's sessions, and what the
 * therapist might consider next -- each with the numbers, rule and source
 * behind it, one tap away.
 *
 * Everything comes from the console's own analysis (treadmill/advisor): it is
 * arithmetic on the saved sessions, not a language model, so it cannot invent
 * a figure. This panel only lays it out.
 */

export interface AdvisorChange {
  key: string;
  label: string;
  unit: string;
  first: number | null;
  latest: number | null;
  delta: number | null;
  verdict: "better" | "worse" | "neutral" | "none";
  why: string;
  series: { session: string; at: string; value: number }[];
  sources: string[];
}

export interface AdvisorSuggestion {
  key: string;
  level: "attention" | "consider" | "info";
  title: string;
  text: string;
  basis: string[];
  rule: string;
  sources: string[];
}

export interface AdvisorSession {
  id: string;
  started_at: string;
  walking_s: number;
  speed_kph: number | null;
  offload_pct: number | null;
  steps_accepted: number;
  cadence_spm: number | null;
  step_length_m: number | null;
  usable: boolean;
  excluded_reason: string;
  suspect_reason: string;
}

export interface AdvisorReport {
  engine: string;
  generated_at: string;
  headline: string;
  summary: string;
  comparison: { first: string; latest: string; how: string } | null;
  changes: AdvisorChange[];
  suggestions: AdvisorSuggestion[];
  sessions: AdvisorSession[];
  sources: { key: string; title: string; url: string; used_for: string }[];
  disclaimer: string;
}

const HEADLINE_TONE: Record<string, string> = {
  Improving: "var(--ok, #3ecf8e)",
  Declining: "var(--danger, #e5534b)",
  Mixed: "var(--warn, #f5b041)",
  Stable: "var(--accent)",
};

const LEVEL: Record<AdvisorSuggestion["level"], { label: string; tone: string }> = {
  attention: { label: "Attention", tone: "var(--danger, #e5534b)" },
  consider: { label: "Consider", tone: "var(--accent)" },
  info: { label: "Note", tone: "var(--muted)" },
};

const VERDICT: Record<AdvisorChange["verdict"], { word: string; tone: string }> = {
  better: { word: "Improved", tone: "var(--ok, #3ecf8e)" },
  worse: { word: "Worse", tone: "var(--danger, #e5534b)" },
  neutral: { word: "Changed", tone: "var(--accent)" },
  none: { word: "About the same", tone: "var(--muted)" },
};

export function formatValue(v: number | null, unit: string): string {
  if (v === null) return "—";
  switch (unit) {
    case "m": return `${v.toFixed(2)} m`;
    case "ratio": return v.toFixed(2);
    case "% CV": return `${v.toFixed(1)}%`;
    case "%": return `${v.toFixed(0)}%`;
    case "s": return fmtDuration(v);
    case "steps/min": return `${v.toFixed(0)} /min`;
    default: return String(v);
  }
}

function Spark({ series, tone }: { series: AdvisorChange["series"]; tone: string }) {
  if (series.length < 2) return null;
  const vals = series.map((p) => p.value);
  const lo = Math.min(...vals), hi = Math.max(...vals);
  const w = 100, h = 28;
  const pts = vals.map((v, i) =>
    `${(i / (vals.length - 1)) * w},${h - 3 - ((v - lo) / (hi - lo || 1)) * (h - 6)}`).join(" ");
  return (
    <svg viewBox={`0 0 ${w} ${h}`} preserveAspectRatio="none" aria-hidden="true"
         style={{ width: "100%", height: 30, display: "block" }}>
      <polyline points={pts} fill="none" stroke={tone} strokeWidth="2" vectorEffect="non-scaling-stroke" />
    </svg>
  );
}

function SuggestionCard({ s, sources }: { s: AdvisorSuggestion; sources: AdvisorReport["sources"] }) {
  const [open, setOpen] = useState(false);
  const lvl = LEVEL[s.level];
  return (
    <div className="adv-sugg" style={{ borderLeftColor: lvl.tone }}>
      <div style={{ display: "flex", gap: 10, alignItems: "baseline", flexWrap: "wrap" }}>
        <span className="adv-tag" style={{ color: lvl.tone, borderColor: lvl.tone }}>{lvl.label}</span>
        <strong style={{ fontSize: 15.5 }}>{s.title}</strong>
      </div>
      <p style={{ margin: "6px 0 0", fontSize: 14, lineHeight: 1.5 }}>{s.text}</p>
      <button className="prod-link" aria-expanded={open} onClick={() => setOpen((o) => !o)}>
        {open ? "Hide why" : "Why?"}
      </button>
      {open && (
        <div className="adv-why">
          <div className="prod-eyebrow">Based on</div>
          <ul>{s.basis.map((b, i) => <li key={i} className="mono">{b}</li>)}</ul>
          <div className="prod-eyebrow">Rule</div>
          <p>{s.rule}</p>
          {s.sources.length > 0 && (
            <>
              <div className="prod-eyebrow">Evidence</div>
              <ul>
                {s.sources.map((k) => {
                  const src = sources.find((x) => x.key === k);
                  return src ? <li key={k}><strong>{src.title}.</strong> {src.used_for}</li> : null;
                })}
              </ul>
            </>
          )}
        </div>
      )}
    </div>
  );
}

export function AdvisorPanel({ patientId, onClose }: { patientId: string; onClose?: () => void }) {
  const [r, setR] = useState<AdvisorReport | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [showSessions, setShowSessions] = useState(false);
  const [showSources, setShowSources] = useState(false);

  useEffect(() => {
    getJson<AdvisorReport>(`/api/patients/${encodeURIComponent(patientId)}/advisor`)
      .then(setR, (e: Error) => setError(e.message));
  }, [patientId]);

  return (
    <section className="prod-card adv" aria-label="AI Advisor">
      <div style={{ display: "flex", alignItems: "center", gap: 12, flexWrap: "wrap" }}>
        <div className="prod-eyebrow" style={{ margin: 0, display: "inline-flex", gap: 6, alignItems: "center" }}>
          <Icon name="spark" size={15} /> AI Advisor
        </div>
        {r && (
          <span className="adv-headline" style={{ color: HEADLINE_TONE[r.headline] ?? "var(--muted)",
                                                  borderColor: HEADLINE_TONE[r.headline] ?? "var(--line)" }}>
            {r.headline}
          </span>
        )}
        {onClose && (
          <button className="prod-btn ghost" style={{ marginLeft: "auto" }} onClick={onClose}>Close</button>
        )}
      </div>

      {error && <div className="prod-error" role="alert" style={{ marginTop: 12 }}>{error}</div>}
      {!r && !error && <p className="muted">Analysing every session…</p>}

      {r && (
        <>
          <p style={{ fontSize: 15.5, lineHeight: 1.6, margin: "12px 0 0", maxWidth: 900 }}>{r.summary}</p>

          {r.suggestions.length > 0 && (
            <>
              <div className="prod-eyebrow" style={{ marginTop: 18 }}>Suggestions for the therapist</div>
              <div style={{ display: "grid", gap: 10 }}>
                {r.suggestions.map((s) => <SuggestionCard key={s.key} s={s} sources={r.sources} />)}
              </div>
            </>
          )}

          {r.changes.length > 0 && (
            <>
              <div className="prod-eyebrow" style={{ marginTop: 18 }}>
                Progress{r.comparison ? ` · ${r.comparison.how}` : ""}
              </div>
              <div className="adv-grid">
                {r.changes.map((c) => {
                  const v = VERDICT[c.verdict];
                  return (
                    <div key={c.key} className="adv-metric" title={c.why}>
                      <div className="muted" style={{ fontSize: 12.5 }}>{c.label}</div>
                      <div className="mono" style={{ fontSize: 17, fontWeight: 700, marginTop: 2 }}>
                        {formatValue(c.first, c.unit)} → {formatValue(c.latest, c.unit)}
                      </div>
                      <Spark series={c.series} tone={v.tone} />
                      <div style={{ fontSize: 12.5, color: v.tone, fontWeight: 600 }}>{v.word}</div>
                      <div className="muted" style={{ fontSize: 11.5, marginTop: 2 }}>{c.why}</div>
                    </div>
                  );
                })}
              </div>
            </>
          )}

          <div style={{ display: "flex", gap: 18, marginTop: 16, flexWrap: "wrap" }}>
            <button className="prod-link" aria-expanded={showSessions} onClick={() => setShowSessions((x) => !x)}>
              {showSessions ? "Hide sessions" : `Sessions analysed (${r.sessions.length})`}
            </button>
            <button className="prod-link" aria-expanded={showSources} onClick={() => setShowSources((x) => !x)}>
              {showSources ? "Hide evidence" : `Evidence used (${r.sources.length})`}
            </button>
          </div>

          {showSessions && (
            <table className="prod-table" style={{ width: "100%", fontSize: 13.5, marginTop: 8 }}>
              <thead>
                <tr><th style={{ textAlign: "left" }}>Date</th><th>Walking</th><th>Speed</th>
                  <th>Offload</th><th>Cadence</th><th>Step</th><th style={{ textAlign: "left" }}>Used?</th></tr>
              </thead>
              <tbody>
                {[...r.sessions].reverse().map((s) => (
                  <tr key={s.id}>
                    <td>{new Date(s.started_at).toLocaleDateString(undefined, { day: "numeric", month: "short", year: "numeric" })}</td>
                    <td className="mono" style={{ textAlign: "center" }}>{fmtDuration(s.walking_s)}</td>
                    <td className="mono" style={{ textAlign: "center" }}>{s.speed_kph ?? "—"}</td>
                    <td className="mono" style={{ textAlign: "center" }}>{s.offload_pct != null ? `${s.offload_pct}%` : "—"}</td>
                    <td className="mono" style={{ textAlign: "center" }}>{s.cadence_spm?.toFixed(0) ?? "—"}</td>
                    <td className="mono" style={{ textAlign: "center" }}>{s.step_length_m?.toFixed(2) ?? "—"}</td>
                    <td style={{ color: !s.usable ? "var(--muted)" : s.suspect_reason ? "var(--warn)" : undefined }}>
                      {!s.usable ? `No — ${s.excluded_reason}` : s.suspect_reason ? `Check — ${s.suspect_reason}` : "Yes"}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}

          {showSources && (
            <ul className="adv-sources">
              {r.sources.map((s) => (
                <li key={s.key}><strong>{s.title}.</strong> {s.used_for}
                  <div className="muted mono" style={{ fontSize: 11.5 }}>{s.url}</div></li>
              ))}
            </ul>
          )}

          <p className="muted" style={{ fontSize: 12, marginTop: 14, marginBottom: 0 }}>
            {r.disclaimer} · {r.engine}
          </p>
        </>
      )}
    </section>
  );
}
