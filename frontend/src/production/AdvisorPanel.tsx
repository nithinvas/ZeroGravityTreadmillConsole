import { useEffect, useState } from "react";
import { getJson } from "../api";
import { fmtDuration } from "../format";
import { Icon } from "./Icon";
import { FitList } from "./fit";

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

function SuggestionCard({ s, onWhy }: { s: AdvisorSuggestion; onWhy: () => void }) {
  const lvl = LEVEL[s.level];
  return (
    <div className="adv-sugg" style={{ borderLeftColor: lvl.tone }}>
      <div style={{ display: "flex", gap: 10, alignItems: "baseline", flexWrap: "wrap" }}>
        <span className="adv-tag" style={{ color: lvl.tone, borderColor: lvl.tone }}>{lvl.label}</span>
        <strong style={{ fontSize: 15.5 }}>{s.title}</strong>
      </div>
      <p style={{ margin: "6px 0 0", fontSize: 14, lineHeight: 1.5 }}>{s.text}</p>
      <button className="prod-link" onClick={onWhy}>Why?</button>
    </div>
  );
}

/** One suggestion's basis, rule and evidence: shown in place of the list. */
function WhyView({ s, sources, onBack }: { s: AdvisorSuggestion; sources: AdvisorReport["sources"]; onBack: () => void }) {
  const lvl = LEVEL[s.level];
  return (
    <div className="adv-why" style={{ borderLeftColor: lvl.tone }}>
      <button className="prod-link" onClick={onBack}>‹ Back to suggestions</button>
      <strong style={{ display: "block", margin: "6px 0" }}>{s.title}</strong>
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
  );
}

type Topic = "progress" | "sessions" | "evidence";

const TOPICS: { key: Topic; ask: string }[] = [
  { key: "progress", ask: "Show progress" },
  { key: "sessions", ask: "Which sessions did you use?" },
  { key: "evidence", ask: "What is this based on?" },
];

function Bot({ children }: { children: React.ReactNode }) {
  return (
    <div className="advc-msg">
      <span className="advc-avatar" aria-hidden="true"><Icon name="spark" size={14} /></span>
      <div className="advc-bubble">{children}</div>
    </div>
  );
}

function ProgressReply({ r }: { r: AdvisorReport }) {
  if (!r.changes.length) return <p>Not enough comparable sessions to show progress yet.</p>;
  return (
    <>
      <p>Comparing sessions at {r.comparison?.how ?? "the settings available"}:</p>
      <div className="advc-grid">
        {r.changes.map((c) => {
          const v = VERDICT[c.verdict];
          return (
            <div key={c.key} className="adv-metric" title={c.why}>
              <div className="muted" style={{ fontSize: 11.5 }}>{c.label}</div>
              <div className="mono" style={{ fontSize: 13.5, fontWeight: 700 }}>
                {formatValue(c.first, c.unit)} → {formatValue(c.latest, c.unit)}
              </div>
              <Spark series={c.series} tone={v.tone} />
              <div style={{ fontSize: 11.5, color: v.tone, fontWeight: 600 }}>{v.word}</div>
            </div>
          );
        })}
      </div>
    </>
  );
}

function SessionsReply({ r }: { r: AdvisorReport }) {
  return (
    <>
      <p>I looked at {r.sessions.length} session{r.sessions.length === 1 ? "" : "s"}:</p>
      <FitList items={[...r.sessions].reverse()} keyOf={(s) => s.id} gap={4} label="Session pages"
        render={(s) => (
          <div className="advc-li">
            <strong>{new Date(s.started_at).toLocaleDateString(undefined, { day: "numeric", month: "short" })}</strong>
            {" "}
            <span style={{ color: !s.usable ? "var(--muted)" : s.suspect_reason ? "var(--warn)" : "var(--ok, #3ecf8e)" }}>
              {!s.usable ? `left out — ${s.excluded_reason}` : s.suspect_reason ? `check — ${s.suspect_reason}` : "used"}
            </span>
          </div>
        )} />
    </>
  );
}

function EvidenceReply({ r }: { r: AdvisorReport }) {
  return (
    <>
      <p>Every number comes from this machine&apos;s measurements; the thresholds come from:</p>
      <FitList items={r.sources} keyOf={(s) => s.key} gap={6} label="Source pages"
        render={(s) => <div className="advc-li"><strong>{s.title}.</strong> {s.used_for}</div>} />
      <p className="muted" style={{ fontSize: 12, margin: "6px 0 0" }}>{r.disclaimer} · {r.engine}</p>
    </>
  );
}

/**
 * The advisor as a side panel, like a coding assistant's chat: it sits beside
 * the patient's session history, never above it. It opens with what it found
 * and what it suggests, and answers the obvious follow-ups from chips rather
 * than a text box -- every answer is computed, not generated, so there is
 * nothing a free-form question could be answered with that these do not cover.
 */
export function AdvisorPanel({ patientId, onClose }: { patientId: string; onClose?: () => void }) {
  const [r, setR] = useState<AdvisorReport | null>(null);
  const [error, setError] = useState<string | null>(null);
  // One answer at a time, in the space the panel has: nothing piles up below
  // the fold. "summary" is what it found and suggests; the chips switch.
  const [view, setView] = useState<Topic | "summary">("summary");
  const [why, setWhy] = useState<AdvisorSuggestion | null>(null);

  useEffect(() => {
    setR(null);
    setView("summary");
    setWhy(null);
    getJson<AdvisorReport>(`/api/patients/${encodeURIComponent(patientId)}/advisor`)
      .then(setR, (e: Error) => setError(e.message));
  }, [patientId]);

  const tone = r ? HEADLINE_TONE[r.headline] ?? "var(--muted)" : "var(--muted)";
  const asked = TOPICS.find((t) => t.key === view);

  return (
    <aside className="advc" aria-label="AI Advisor">
      <header className="advc-head">
        <Icon name="spark" size={16} />
        <strong>AI Advisor</strong>
        {r && <span className="adv-headline" style={{ color: tone, borderColor: tone }}>{r.headline}</span>}
        {onClose && (
          <button className="advc-close" aria-label="Close the advisor" onClick={onClose}>
            <Icon name="cross" size={16} />
          </button>
        )}
      </header>

      <div className="advc-body">
        {error && <div className="prod-error" role="alert">{error}</div>}
        {!r && !error && <Bot><p className="muted">Reading every session…</p></Bot>}
        {r && view === "summary" && !why && (
          <>
            <Bot><p>{r.summary}</p></Bot>
            {r.suggestions.length > 0 && (
              <div className="advc-fill">
                <p className="advc-say">
                  {r.suggestions.length === 1 ? "One thing" : `${r.suggestions.length} things`} for you to consider:
                </p>
                <FitList items={r.suggestions} keyOf={(s) => s.key} gap={8} label="Suggestion pages"
                  render={(s) => <SuggestionCard s={s} onWhy={() => setWhy(s)} />} />
              </div>
            )}
          </>
        )}
        {r && view === "summary" && why && <WhyView s={why} sources={r.sources} onBack={() => setWhy(null)} />}
        {r && asked && (
          <>
            <div className="advc-user">{asked.ask}</div>
            <div className="advc-fill advc-answer">
              {view === "progress" && <ProgressReply r={r} />}
              {view === "sessions" && <SessionsReply r={r} />}
              {view === "evidence" && <EvidenceReply r={r} />}
            </div>
          </>
        )}
      </div>

      {r && (
        <footer className="advc-foot">
          {view !== "summary" && (
            <button className="advc-chip" onClick={() => { setView("summary"); setWhy(null); }}>Summary</button>
          )}
          {TOPICS.filter((t) => t.key !== view).map((t) => (
            <button key={t.key} className="advc-chip" onClick={() => { setView(t.key); setWhy(null); }}>{t.ask}</button>
          ))}
          <p className="muted" style={{ fontSize: 11, margin: "6px 0 0", width: "100%" }}>
            Decision support for the therapist. Changes no settings.
          </p>
        </footer>
      )}
    </aside>
  );
}
