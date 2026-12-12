import { useEffect, useState } from "react";
import { getJson } from "../api";
import type { Patient } from "./HomeScreen";
import { initials } from "./parts";
import { FitList } from "./fit";

/**
 * Every patient this machine knows, with a search box that is always there.
 *
 * Search was hidden behind an "Existing Patient" toggle on the screen for
 * starting a session, which is the wrong place for it twice over: finding
 * somebody is not the same job as starting their session, and a search you
 * have to reveal is a search nobody uses. A therapist looking somebody up has
 * either a name or a card with an id on it, so both match here.
 *
 * Each row carries how many sessions the patient has done and when the last
 * one was. A list of names and ages tells a therapist nothing they did not
 * already know walking up to the machine.
 *
 * Nobody is registered from here. This screen reads; a patient comes into
 * existence as part of starting their first session, which is the one moment
 * somebody is standing at the machine to be measured.
 */

interface PatientRow extends Patient {
  session_count: number;
  last_session_at: string | null;
}

/** "Today", "Yesterday", or a date — what a therapist actually asks. */
function lastSeen(iso: string | null): string {
  if (!iso) return "No sessions yet";
  const when = new Date(iso);
  if (Number.isNaN(when.getTime())) return "No sessions yet";
  const days = Math.floor((Date.now() - when.getTime()) / 86_400_000);
  if (days <= 0) return "Last here today";
  if (days === 1) return "Last here yesterday";
  if (days < 7) return `Last here ${days} days ago`;
  return `Last here ${when.toLocaleDateString(undefined,
    { day: "numeric", month: "short", year: "numeric" })}`;
}

export function PatientsScreen({ onOpen, onBack, onQuickSessions }: {
  onOpen: (p: Patient) => void;
  onBack: () => void;
  /** Sessions run with the quick START: a name and no record, so no patient row. */
  onQuickSessions?: () => void;
}) {
  const [rows, setRows] = useState<PatientRow[] | null>(null);
  const [query, setQuery] = useState("");
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    const path = query.trim()
      ? `/api/patients?q=${encodeURIComponent(query.trim())}&limit=200`
      : "/api/patients?limit=200";
    const timer = setTimeout(() => {
      getJson<PatientRow[]>(path).then(
        (found) => { setRows(found); setError(null); },
        (e: Error) => { setRows([]); setError(e.message); },
      );
    }, 200);
    return () => clearTimeout(timer);
  }, [query]);

  return (
    <div className="prod-list-screen">
      <div className="prod-list-head">
        <button className="prod-btn" onClick={onBack}>← Back</button>
        <div className="prod-eyebrow" style={{ margin: 0 }}>Patients</div>
        {onQuickSessions && (
          <button className="prod-btn ghost" onClick={onQuickSessions}>Quick sessions</button>
        )}
        <input className="prod-input" style={{ marginLeft: "auto", maxWidth: 420 }}
          placeholder="Search by name or patient ID"
          aria-label="Search by name or patient ID"
          value={query} onChange={(e) => setQuery(e.target.value)} />
      </div>

      {error && <div className="prod-error" role="alert">{error}</div>}

      {rows === null ? <p className="muted">Loading…</p> : (
        <FitList items={rows} keyOf={(p) => p.id} resetKey={query} label="Patient pages"
          empty={(
            <div className="prod-empty">
              {query.trim()
                ? <>Nobody matches “{query.trim()}”.</>
                : <>No patients yet. They are registered when a session is started.</>}
            </div>
          )}
          render={(p) => (
            <button className="prod-patient" onClick={() => onOpen(p)}>
              <div className="prod-avatar" style={{ margin: 0 }}>{initials(p.name)}</div>
              <div className="who">
                <div className="name">{p.name}<span className="pid">{p.id}</span></div>
                <div className="meta">
                  {[
                    p.age ? `Age ${p.age}` : null,
                    p.height_cm ? `${p.height_cm} cm` : null,
                    p.weight_kg ? `${p.weight_kg} kg` : null,
                    p.diagnosis || null,
                  ].filter(Boolean).join(" · ") || "No details recorded"}
                </div>
              </div>
              <div className="prod-patient-activity">
                <strong>{p.session_count || "—"}</strong>
                <small>{p.session_count === 1 ? "session" : "sessions"}</small>
                <small className="muted">{lastSeen(p.last_session_at)}</small>
              </div>
              <div className="go">›</div>
            </button>
          )} />
      )}
    </div>
  );
}
