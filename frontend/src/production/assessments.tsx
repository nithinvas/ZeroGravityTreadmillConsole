import { useEffect, useState } from "react";
import { getJson } from "../api";
import { FitList } from "./fit";
import type { Patient } from "./HomeScreen";
import { Icon } from "./Icon";
import { initials } from "./parts";

/** What a session is for: walking as treatment, or one of the assessments. */
export type SessionKind = "therapy" | "cop-test" | "pace-test" | "game";

export interface AssessmentTest {
  kind: Exclude<SessionKind, "therapy" | "game">;
  name: string;
  /** One line on what it measures. */
  what: string;
  /** How it runs, in the order the therapist does it. */
  how: string;
}

/**
 * The tests this machine can run. Each one is a short session of its own kind:
 * the same safety checks, weighing and offload as therapy, then the test, and a
 * record kept with the patient's tests rather than mixed into their therapy.
 */
export const TESTS: AssessmentTest[] = [
  {
    kind: "cop-test",
    name: "COP walk test",
    what: "The butterfly: how evenly and consistently the patient loads each leg while walking.",
    how: "Warm up for a couple of minutes at a comfortable speed, then start the recording.",
  },
  {
    kind: "pace-test",
    name: "Comfortable speed test",
    what: "Finds the walking speed that feels natural, from the steps on the deck.",
    how: "A one-minute warm-up at one speed, then try the suggested speeds until it settles. "
      + "Never above 8 km/h.",
  },
];

/** The comfortable speed test's ceiling, km/h. The backend enforces it too. */
export const PACE_LIMIT_KPH = 8;

export function testName(kind: string | null | undefined): string | null {
  return TESTS.find((t) => t.kind === kind)?.name ?? null;
}

/** The Assessments tile: choose the test, then who is being tested. */
/** A test that was just cancelled, so the screen can say so and offer it again. */
export interface CancelledTest {
  /** The cancelled session, so a live update that still carries it is not resumed. */
  sessionId: string;
  kind: string;
  patientId: string;
  patientName: string;
}

export function AssessmentsScreen({ onRun, onBack, cancelled = null }: {
  onRun: (kind: AssessmentTest["kind"], patient: Patient | null) => void;
  onBack: () => void;
  cancelled?: CancelledTest | null;
}) {
  const [chosen, setChosen] = useState<AssessmentTest>(
    TESTS.find((t) => t.kind === cancelled?.kind) ?? TESTS[0]);
  const [notice, setNotice] = useState<CancelledTest | null>(cancelled);
  const again = async () => {
    if (!notice) return;
    const test = TESTS.find((t) => t.kind === notice.kind);
    if (!test) return;
    try {
      onRun(test.kind, await getJson<Patient>(`/api/patients/${encodeURIComponent(notice.patientId)}`));
    } catch {
      setNotice(null);
    }
  };
  const [patients, setPatients] = useState<Patient[] | null>(null);
  const [query, setQuery] = useState("");

  useEffect(() => {
    const path = query.trim() ? `/api/patients?q=${encodeURIComponent(query.trim())}` : "/api/patients/recent";
    const timer = setTimeout(() => {
      getJson<Patient[]>(path).then(setPatients, () => setPatients([]));
    }, 200);
    return () => clearTimeout(timer);
  }, [query]);

  return (
    <div className="prod-home" style={{ gridTemplateRows: "minmax(0, 1fr)" }}>
      <div style={{ display: "flex", flexDirection: "column", minHeight: 0 }}>
        <div style={{ display: "flex", alignItems: "center", gap: 14, marginBottom: 14 }}>
          <button className="prod-btn" onClick={onBack}>← Back</button>
          <div className="prod-eyebrow" style={{ margin: 0 }}>Assessments</div>
        </div>
        {notice && (
          <div className="diag-cancelled" role="status">
            <div>
              <strong>{testName(notice.kind) ?? "Test"} cancelled for {notice.patientName}.</strong>
              <span>The belt was stopped and nothing was saved.</span>
            </div>
            <div className="diag-cancelled-actions">
              {notice.patientId && (
                <button className="prod-btn primary" onClick={() => void again()}>Run it again</button>
              )}
              <button className="prod-btn ghost" onClick={() => setNotice(null)}>Dismiss</button>
            </div>
          </div>
        )}
        <div className="diag-tests" role="radiogroup" aria-label="Test">
          {TESTS.map((t) => (
            <button key={t.kind} role="radio" aria-checked={chosen.kind === t.kind}
              className={`prod-card diag-test${chosen.kind === t.kind ? " on" : ""}`}
              onClick={() => setChosen(t)}>
              <strong>{t.name}</strong>
              <span>{t.what}</span>
              <small className="muted">{t.how}</small>
            </button>
          ))}
        </div>
        <p className="muted" style={{ fontSize: 12.5 }}>
          A test is recorded with the patient's tests, apart from their therapy sessions, so each
          result is compared with their earlier ones.
        </p>
      </div>

      <div style={{ minWidth: 0, minHeight: 0, display: "flex", flexDirection: "column" }}>
        <div style={{ display: "flex", alignItems: "center", gap: 12, marginBottom: 12 }}>
          <div className="prod-eyebrow" style={{ margin: 0 }}>Who is being tested?</div>
          <button className="prod-btn" style={{ marginLeft: "auto" }} onClick={() => onRun(chosen.kind, null)}>
            <Icon name="plus" size={16} /> New patient
          </button>
        </div>
        <input className="prod-input" style={{ marginBottom: 14 }} placeholder="Name or patient ID"
          aria-label="Search patients" value={query} onChange={(e) => setQuery(e.target.value)} />
        {patients === null ? <div className="prod-empty">Loading…</div> : (
          <FitList items={patients} keyOf={(p) => p.id} gap={12} resetKey={query} label="Patient pages"
            empty={<div className="prod-empty">{query ? "Nobody matches that." : "No patients yet."}</div>}
            render={(p) => (
              <button className="prod-patient" onClick={() => onRun(chosen.kind, p)}>
                <div className="prod-avatar">{initials(p.name)}</div>
                <div className="who">
                  <div className="name">{p.name}<span className="pid">{p.id}</span></div>
                  {p.diagnosis && <span className="tag">{p.diagnosis}</span>}
                </div>
                <div className="go">›</div>
              </button>
            )} />
        )}
      </div>
    </div>
  );
}
