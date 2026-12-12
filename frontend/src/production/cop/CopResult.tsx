import { useState } from "react";
import { fmtNum } from "../../format";
import type { CopAnswer, CopPart, CopSource, CopVerdict } from "../../types";
import { ButterflyPlot, StepStrip } from "./ButterflyPlot";

const VERDICT: Record<CopVerdict, { label: string; tone: string }> = {
  good: { label: "Fine", tone: "var(--ok)" },
  watch: { label: "Watch", tone: "var(--warn)" },
  notable: { label: "Notable", tone: "var(--danger)" },
  unknown: { label: "Not judged", tone: "var(--muted)" },
};

/** One COP test part: the picture, the numbers behind it, and the five answers. */
export function CopResult({ part, file }: { part: CopPart; file?: (name: string) => string }) {
  const m = part.metrics;
  const q = m.quality;
  const name = `cop-test-${String(part.id).padStart(2, "0")}`;
  return (
    <div className="cop-result">
      <div className="cop-result-head">
        <strong>COP test {part.test}{part.part > 1 ? `, part ${part.part}` : ""}</strong>
        <span className="muted">
          {part.speed_kph ?? "—"} km/h · {fmtNum(part.offload_pct, 0)}% offload · {q.strides} strides in {fmtNum(part.duration_s, 0)} s
          · {fmtNum(q.rate_hz, 0)} samples/s
        </span>
        {part.status === "too_short" && <span className="cop-flag">Too short to judge</span>}
        {q.rate_band === "reduced" && <span className="cop-flag">Reduced precision</span>}
        {file && (
          <span style={{ marginLeft: "auto", display: "flex", gap: 8 }}>
            <a className="prod-btn ghost" href={file(`${name}.csv`)} download>{name}.csv</a>
            <a className="prod-btn ghost" href={file(`${name}.json`)} download>.json</a>
          </span>
        )}
      </div>

      <div className="cop-result-grid">
        <div className="prod-card cop-result-plot">
          <div className="prod-eyebrow">Butterfly · crossing density</div>
          {m.plot ? (
            <>
              <ButterflyPlot plot={m.plot} kde={m.crossings.kde} height={340} />
              <StepStrip steps={m.plot.steps} />
            </>
          ) : <p className="muted">No trace saved.</p>}
          <div className="cop-figures">
            <Fig label="Hand-over wander, sideways" value={pm(m.crossings.lateral_sd_cm)} />
            <Fig label="Front / back" value={pm(m.crossings.ap_sd_cm)} />
            <Fig label="Densest 95% of crossings" value={m.crossings.kde ? `${fmtNum(m.crossings.kde.area95_cm2, 1)} cm²` : "—"} />
            <Fig label="Step width" value={m.crossings.step_width_cm == null ? "—" : `${fmtNum(m.crossings.step_width_cm, 1)} cm`} />
          </div>
        </div>

        <div className="cop-result-side">
          <LegBars part={part} />
          <Answers answers={part.analysis.answers} sources={part.analysis.sources} />
          {part.analysis.notes.length > 0 && (
            <ul className="cop-notes">{part.analysis.notes.map((n, i) => <li key={i}>{n}</li>)}</ul>
          )}
          <p className="muted cop-disclaimer">{part.analysis.disclaimer}</p>
        </div>
      </div>
    </div>
  );
}

const pm = (v: number | null | undefined) => (v == null ? "—" : `± ${fmtNum(v, 1)} cm`);

function Fig({ label, value }: { label: string; value: string }) {
  return (
    <div className="cop-fig">
      <div className="muted">{label}</div>
      <div className="mono">{value}</div>
    </div>
  );
}

function LegBars({ part }: { part: CopPart }) {
  const { load, legs } = part.metrics;
  const l = legs.line_left_cm ?? null;
  const r = legs.line_right_cm ?? null;
  const top = Math.max(l ?? 0, r ?? 0, 1);
  // Rounded once, so the two halves always add up to 100.
  const leftPct = load.left_pct == null ? null : Math.round(load.left_pct);
  return (
    <div className="prod-card cop-legs">
      <div className="prod-eyebrow">Left · right</div>
      {leftPct != null && (
        <div className="cop-share" aria-label={`Weight: left ${leftPct}%, right ${100 - leftPct}%`}>
          <span style={{ width: `${leftPct}%` }} className="l">L {leftPct}%</span>
          <span style={{ width: `${100 - leftPct}%` }} className="r">R {100 - leftPct}%</span>
        </div>
      )}
      <div className="muted cop-caption">Weight carried by each leg</div>
      {(l != null || r != null) && (
        <div className="cop-lines">
          {([["L", l], ["R", r]] as [string, number | null][]).map(([k, v]) => (
            <div key={k} className="cop-line-row">
              <span className="mono">{k}</span>
              <span className="cop-line-bar"><i style={{ width: `${((v ?? 0) / top) * 100}%` }} /></span>
              <span className="mono">{v == null ? "—" : `${fmtNum(v, 1)} cm`}</span>
            </div>
          ))}
          <div className="muted cop-caption">
            Heel-to-toe line while each foot is alone{legs.line_is_foot_frame ? "" : " (on the deck: belt speed unknown)"}
          </div>
        </div>
      )}
    </div>
  );
}

function Answers({ answers, sources }: { answers: CopAnswer[]; sources: CopSource[] }) {
  const [open, setOpen] = useState<string | null>(null);
  return (
    <div className="cop-answers">
      {answers.map((a) => {
        const v = VERDICT[a.verdict];
        return (
          <div key={a.key} className="cop-answer" style={{ borderLeftColor: v.tone }}>
            <div className="cop-answer-q">
              <span className="adv-tag" style={{ color: v.tone, borderColor: v.tone }}>{v.label}</span>
              <span>{a.question}</span>
            </div>
            <p>{a.answer}</p>
            <button className="prod-link" onClick={() => setOpen(open === a.key ? null : a.key)}>
              {open === a.key ? "Hide why" : "Why?"}
            </button>
            {open === a.key && (
              <div className="adv-why">
                <div className="prod-eyebrow">Based on</div>
                <ul>{a.basis.map((b, i) => <li key={i} className="mono">{b}</li>)}</ul>
                <div className="prod-eyebrow">Rule</div>
                <p>{a.rule}</p>
                {a.sources.length > 0 && (
                  <>
                    <div className="prod-eyebrow">Evidence</div>
                    <ul>
                      {a.sources.map((k) => {
                        const s = sources.find((x) => x.key === k);
                        return s ? <li key={k}><strong>{s.title}.</strong> {s.used_for}</li> : null;
                      })}
                    </ul>
                  </>
                )}
              </div>
            )}
          </div>
        );
      })}
    </div>
  );
}
