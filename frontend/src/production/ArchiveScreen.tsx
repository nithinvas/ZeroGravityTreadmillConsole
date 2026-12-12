import { useEffect, useState } from "react";
import { getJson } from "../api";
import { fmtDuration } from "../format";
import { FitList } from "./fit";

/** One row of `/api/sessions`; only the fields this list shows. */
export interface SessionRow {
  id: string;
  started_at: string | null;
  patient_name: string | null;
  patient_id: string | null;
  issue: string | null;
  tester: string | null;
  status: string | null;
  duration_s: number | null;
  distance_m: number | null;
  steps_accepted: number | null;
}

/**
 * Every session this machine has run, newest first.
 *
 * Quick sessions appear here beside the rest. They are the ones with a name and
 * no patient id, and the list says so: a session nobody can trace back to a
 * record is still worth reading, but a therapist should not have to work out
 * which kind they are looking at.
 */
export function ArchiveScreen({ onOpen, onBack, title = "Quick sessions", filter = "quick=true" }: {
  onOpen: (id: string) => void;
  onBack: () => void;
  title?: string;
  /** Extra query for `/api/sessions`. By default, sessions with no patient record. */
  filter?: string;
}) {
  const [rows, setRows] = useState<SessionRow[] | null>(null);
  const [query, setQuery] = useState("");
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    const path = query.trim()
      ? `/api/sessions?q=${encodeURIComponent(query.trim())}&limit=100${filter ? `&${filter}` : ""}`
      : `/api/sessions?limit=100${filter ? `&${filter}` : ""}`;
    const timer = setTimeout(() => {
      getJson<SessionRow[]>(path).then(setRows, (e: Error) => {
        setRows([]);
        setError(e.message);
      });
    }, 200);
    return () => clearTimeout(timer);
  }, [query, filter]);

  return (
    <div className="prod-home" style={{ gridTemplateColumns: "1fr", gridTemplateRows: "minmax(0, 1fr)" }}>
      <div style={{ display: "flex", flexDirection: "column", minHeight: 0 }}>
        <div style={{ display: "flex", alignItems: "center", gap: 14 }}>
          <button className="prod-btn" onClick={onBack}>← Back</button>
          <div className="prod-eyebrow" style={{ margin: 0 }}>{title}</div>
          <input className="prod-input" style={{ marginLeft: "auto", maxWidth: 420 }}
            placeholder="Search by name, ID or diagnosis"
            value={query} onChange={(e) => setQuery(e.target.value)} />
        </div>

        {error && <div className="prod-error" role="alert" style={{ marginTop: 14 }}>{error}</div>}

        {rows === null ? <p className="muted">Loading…</p> : (
          <div className="fit-fill" style={{ marginTop: 16 }}>
            <FitList items={rows} keyOf={(r) => r.id} resetKey={query} label="Archive pages"
              empty={<p className="muted">{query.trim() ? "No session matches that." : "No sessions recorded yet."}</p>}
              render={(r) => (
                <button className="prod-card prod-archive-row" onClick={() => onOpen(r.id)}>
                  <div style={{ minWidth: 0 }}>
                    <strong>{r.patient_name || "Unnamed"}</strong>
                    {!r.patient_id && <span className="prod-tag">Quick session</span>}
                    {/* "completed" is the ordinary ending and needs no badge. The
                        ones worth flagging are a session that never finished --
                        "recording" from a console that died mid-walk, or the
                        "interrupted" it becomes on the next start. */}
                    {r.status && r.status !== "completed" && (
                      <span className="prod-tag warn">{r.status}</span>
                    )}
                    <div className="muted" style={{ fontSize: 12.5 }}>
                      {(r.started_at ?? "").replace("T", " ").slice(0, 16)}
                      {r.issue ? ` · ${r.issue}` : ""}
                      {r.tester ? ` · ${r.tester}` : ""}
                    </div>
                  </div>
                  <div className="mono" style={{ textAlign: "right", whiteSpace: "nowrap" }}>
                    {r.duration_s ? fmtDuration(r.duration_s) : "—"}
                    <div className="muted" style={{ fontSize: 12.5 }}>
                      {r.steps_accepted ?? 0} steps
                      {r.distance_m ? ` · ${r.distance_m.toFixed(0)} m` : ""}
                    </div>
                  </div>
                </button>
              )} />
          </div>
        )}
      </div>
    </div>
  );
}
