import { useEffect, useState } from "react";
import { postJson } from "../api";
import { fmtNum } from "../format";
import type { Snapshot } from "../types";
import type { Patient } from "./HomeScreen";
import { MachineOffload, offloadReady } from "./MachineOffload";
import { DEFAULT_PLAN, type SessionPlan, SessionPlanCard } from "./SessionPlan";
import { type GameSettings, gameName, splitText } from "./games/games";
import { Steps, TAIL_STEPS, TapNumber } from "./parts";
import { BandCheck, vitalView } from "./band";
import { PACE_LIMIT_KPH, TESTS, type SessionKind } from "./assessments";
import { BeltCheck, beltAllowsStart } from "./treadmill";

const DIAGNOSES = [
  "Post-op Knee Replacement", "Hip Fracture Recovery", "Ankle Ligament Repair",
  "Neurological Rehab", "Cardiac Rehabilitation", "Lumbar Disc Surgery",
  "Stroke Rehabilitation", "Arthritis Management", "Sports Injury Recovery",
  "Fracture Rehabilitation", "Spinal Cord Injury", "ACL Reconstruction",
];

/**
 * Every item has to be confirmed by a person before a patient is put on a
 * machine that moves. The critical ones are marked, and none of them can be
 * satisfied by the console itself — that is the point: these are the checks
 * software cannot make.
 */
const CHECKS = [
  { id: "zipper", critical: true, title: "Pressure Chamber Zipper Sealed",
    why: "Fully closed and sealed from hip to hip, with no gaps." },
  { id: "harness", critical: true, title: "Safety Harness Locked",
    why: "All buckles clicked in and straps adjusted to the patient." },
  { id: "footwear", critical: false, title: "Appropriate Footwear",
    why: "Proper athletic shoes, laces tied, nothing open-toed." },
  { id: "estop", critical: true, title: "Emergency Stop Accessible",
    why: "Within the patient's reach and confirmed working." },
  { id: "skin", critical: false, title: "No Open Wounds or Skin Breakdown",
    why: "Check for pressure sores or broken skin before loading." },
  { id: "oriented", critical: false, title: "Patient Stable and Oriented",
    why: "Alert, understands instructions, able to communicate during the session." },
  { id: "consent", critical: true, title: "Verbal Consent Obtained",
    why: "The patient has agreed to this session." },
];

const BWS_PRESETS = [
  { pct: 0, label: "Full Weight", note: "No offloading" },
  { pct: 20, label: "Light Support", note: "Early mobilisation" },
  { pct: 40, label: "Moderate", note: "Partial weight bearing" },
  { pct: 50, label: "Standard", note: "Half body weight" },
  { pct: 70, label: "High Support", note: "Significant unloading" },
  { pct: 80, label: "Max Unload", note: "Minimal loading" },
];

/**
 * The wizard's steps, in order. Which of them a machine actually shows depends
 * on what is fitted: there is no point walking a therapist through a screen for
 * an actuator the machine does not have, and no reason to stop the session over
 * it either. The load cells and a calibration are the only things a session
 * genuinely needs.
 */
const STEPS = [
  { id: "patient", name: "Patient" },
  { id: "safety", name: "Safety" },
  { id: "weight", name: "Weight" },
  { id: "balloon", name: "Balloon", needs: "belt_height" },
  { id: "offload", name: "Offload" },
  { id: "verify", name: "Verify" },
] as const;

type StepId = (typeof STEPS)[number]["id"];

export interface WizardResult {
  /** The surgeon's weight-bearing limit for the operated leg, kg. */
  weightBearingLimitKg: number | null;
  /** The saved record, or null for a quick session, which creates none. */
  patient: Patient | null;
  /** What the session is recorded under. Always set, record or not. */
  patientName: string;
  /**
   * The weight this session works from, in kg.
   *
   * Taken from the form rather than the saved record, because the record is
   * written on the first step and the deck is read on the third: the patient
   * row still holds whatever was typed or remembered, which is exactly the
   * number the weight step exists to correct.
   */
  bodyWeightKg: number | null;
  bwsPercent: number;
  heightMm: number | null;
  /** Duration, starting speed and incline, and pain before starting. */
  plan?: SessionPlan;
  /** Start with no belt control: chosen on the last step, never assumed. */
  withoutBelt?: boolean;
  /** Therapy, or the assessment being run. */
  kind?: SessionKind;
  /** A game session: the game and how it is played. */
  game?: GameSettings;
}

/** The SpO2 the band measured while the patient was set up (none is taken in the session). */
export function restingSpo2(snapshot: Snapshot): string {
  const b = snapshot.band;
  if (!b?.available || !b.registered) return "— (no band)";
  if (b.spo2_percent != null) return `${vitalView(b, "spo2").value} %`;
  if (!b.connected) return "— (band not connected)";
  if (b.worn === false) return "— (band not worn)";
  return "measuring…";
}

/** The balloon sits at the patient's groin — about 0.47 of standing height. */
export function groinHeightMm(heightCm: number): number {
  return Math.round((heightCm * 10 * 0.47) / 10) * 10;
}

export function Wizard({ snapshot, patient, quick = false, kind = "therapy", game, onCancel, onStart }: {
  snapshot: Snapshot;
  patient: Patient | null;
  /**
   * A quick session: a name and nothing else. No record is created, so there is
   * no history to compare against later and Every
   * measurement, check and report is identical to the full flow .
   */
  quick?: boolean;
  /** An assessment runs the same checks, then a test plan instead of a session plan. */
  kind?: SessionKind;
  /** For a game session: what was chosen on the Games screen. */
  game?: GameSettings;
  onCancel: () => void;
  onStart: (result: WizardResult) => void | Promise<void>;
}) {
  // An older console answering a newer screen would otherwise take the whole
  // app down; assume nothing is fitted, which is the safe reading.
  const caps = snapshot.capabilities
    ?? { belt_height: false, body_weight_support: false, treadmill: false };
  const steps = STEPS.filter((s) => !("needs" in s) || caps[s.needs]);
  const [step, setStep] = useState<StepId>("patient");
  const at = Math.max(0, steps.findIndex((s) => s.id === step));
  const go = (delta: number) => setStep(steps[Math.min(steps.length - 1, Math.max(0, at + delta))].id);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [withoutBelt, setWithoutBelt] = useState(false);
  // SpO2 first: the band measures it while the patient is set up, so the
  // session starts with a value (then every 3 minutes of the session).
  useEffect(() => { postJson("/api/band/spo2").catch(() => undefined); }, []);

  const [form, setForm] = useState({
    name: patient?.name ?? "",
    age: patient?.age ? String(patient.age) : "",
    height_cm: patient?.height_cm ? String(patient.height_cm) : "",
    weight_kg: patient?.weight_kg ? String(patient.weight_kg) : "",
    diagnosis: patient?.diagnosis ?? "",
  });
  const [saved, setSaved] = useState<Patient | null>(patient);
  const [ticked, setTicked] = useState<Set<string>>(new Set());
  const [bws, setBws] = useState(0);
  // A game runs like a test: the same checks, a starting speed, no countdown.
  const test: { name: string; how: string } | null = TESTS.find((t) => t.kind === kind)
    ?? (kind === "game" && game
      ? { name: gameName(game.game) ?? "game", how: `Level ${game.level} · ${game.durationS / 60} min · `
          + `target ${splitText(game.targetRight)} (left / right). Start the belt slowly; the game starts on its own screen.` }
      : null);
  const [plan, setPlan] = useState<SessionPlan>(
    test ? { ...DEFAULT_PLAN, durationMin: null } : DEFAULT_PLAN);
  const [wbLimit, setWbLimit] = useState("");
  /** When this wizard's own calibration was started; only its line is used. */
  const [calStartedAt, setCalStartedAt] = useState<number | null>(null);

  const heightCm = Number(form.height_cm) || 0;
  const targetMm = heightCm ? groinHeightMm(heightCm) : null;
  const criticalDone = CHECKS.filter((c) => c.critical).every((c) => ticked.has(c.id));
  const allDone = ticked.size === CHECKS.length;

  const savePatient = async () => {
    setError(null);
    if (quick) {
      // Nothing to save: the name travels with the session and stops there.
      setStep("safety");
      return;
    }
    setBusy(true);
    try {
      const body = {
        name: form.name.trim(),
        age: form.age ? Number(form.age) : null,
        height_cm: form.height_cm ? Number(form.height_cm) : null,
        weight_kg: form.weight_kg ? Number(form.weight_kg) : null,
        diagnosis: form.diagnosis,
      };
      const result = saved
        ? await postJson<Patient>(`/api/patients/${saved.id}`, body, "PATCH")
        : await postJson<Patient>("/api/patients", body);
      setSaved(result);
      setStep("safety");
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  };

  const cancel = async () => {
    const st = snapshot.bws?.state;
    if (caps.body_weight_support && st && st !== "idle" && st !== "unavailable") {
      try {
        if (st === "calibrating") await postJson("/api/bws/calibrate/abort", {});
        await postJson("/api/bws/vent", {});
      } catch {
        // Leave nothing half-done: carry on out regardless.
      }
    }
    onCancel();
  };

  const head = (title: string, sub: string) => (
    <div className="prod-wizard-head">
      <div style={{ minWidth: 240 }}>
        <h2>{title}</h2>
        <p>{sub}</p>
      </div>
      <Steps current={at + 1} names={[...steps.map((s) => s.name), ...TAIL_STEPS]} />
      <button className="prod-btn ghost" style={{ marginLeft: "auto" }} onClick={() => void cancel()}>Cancel</button>
    </div>
  );

  // ---- 1. who ------------------------------------------------------------

  if (step === "patient" && quick) {
    return (
      <>
        {head("Who is walking?", "A name for the record, and nothing else")}
        <div className="prod-wizard-body" style={{ maxWidth: 680 }}>
          <label className="prod-field">
            <span>Patient name</span>
            <input className="prod-input" value={form.name} maxLength={120} autoFocus
              onChange={(e) => setForm({ ...form, name: e.target.value })} />
          </label>
          <div className="prod-card" style={{ marginTop: 20 }}>
            <div className="prod-eyebrow">What a quick session does and does not do</div>
            <ul className="prod-list">
              <li>
                Measures, records and reports exactly as a full session does. Every
                weight comes from the deck either way.
              </li>
              <li>
                Creates no patient record, so this session has no history to be
                compared against and will not appear under a patient.
              </li>
              <li>
                Is listed under Patients → Quick sessions.
              </li>
            </ul>
            <p className="muted" style={{ fontSize: 12.5, marginBottom: 0 }}>
              Need the history? Cancel and start from New Session.
            </p>
          </div>
        </div>
        {error && <div className="prod-error" style={{ margin: "0 24px" }} role="alert">{error}</div>}
        <div className="prod-wizard-foot">
          <div className="grow" />
          <button className="prod-btn primary big" disabled={!form.name.trim()}
            onClick={savePatient}>
            Continue to safety check →
          </button>
        </div>
      </>
    );
  }

  if (step === "patient") {
    return (
      <>
        {head("Patient Information", saved ? `Editing ${saved.id}` : "New patient record")}
        <div className="prod-wizard-body prod-two">
          <div style={{ display: "grid", gap: 16, alignContent: "start" }}>
            <label className="prod-field">
              <span>Full name</span>
              <input className="prod-input" value={form.name} maxLength={120}
                onChange={(e) => setForm({ ...form, name: e.target.value })} />
            </label>
            <div className="prod-grid-2">
              <TapNumber label="Age (years)" value={form.age} allowDecimal={false}
                onChange={(v) => setForm({ ...form, age: v })} />
              <TapNumber label="Height (cm)" value={form.height_cm}
                onChange={(v) => setForm({ ...form, height_cm: v })} />
            </div>
            <div className="prod-grid-2">
              <TapNumber label="Weight (kg)" value={form.weight_kg}
                onChange={(v) => setForm({ ...form, weight_kg: v })} />
              <label className="prod-field">
                <span>Patient ID</span>
                <div className="prod-input tap" style={{ opacity: .7 }}>
                  {saved?.id ?? "Assigned on save"}
                </div>
              </label>
            </div>
            <p className="muted" style={{ fontSize: 12.5, margin: 0 }}>
              Height sets where the balloon sits{targetMm ? ` — ${targetMm} mm for this patient` : ""}.
              Weight is the reference the offloading works from, so correct it if it has changed.
            </p>
          </div>

          <div style={{ display: "grid", gap: 22, alignContent: "start" }}>
            <div>
              <div className="prod-eyebrow">Diagnosis / indication</div>
              <div className="prod-chips">
                {DIAGNOSES.map((d) => (
                  <button key={d} className={`prod-chip${form.diagnosis === d ? " on" : ""}`}
                    onClick={() => setForm({ ...form, diagnosis: form.diagnosis === d ? "" : d })}>
                    {d}
                  </button>
                ))}
              </div>
            </div>
          </div>
        </div>
        {error && <div className="prod-error" style={{ margin: "0 24px" }} role="alert">{error}</div>}
        <div className="prod-wizard-foot">
          <div className="grow" />
          <button className="prod-btn primary big" disabled={!form.name.trim() || busy}
            onClick={savePatient}>
            {busy ? "Saving…" : "Continue to safety check →"}
          </button>
        </div>
      </>
    );
  }

  // ---- 2. safety ---------------------------------------------------------

  if (step === "safety") {
    return (
      <>
        {head("Safety Checklist", "Every critical item must be confirmed before proceeding")}
        <div className="prod-wizard-body">
          <div style={{ display: "flex", alignItems: "center", gap: 16, marginBottom: 14 }}>
            <span className="muted">{ticked.size} of {CHECKS.length} confirmed</span>
            <div className="prod-progress" style={{ flex: 1 }}>
              <span style={{ width: `${(ticked.size / CHECKS.length) * 100}%` }} />
            </div>
            {criticalDone && <span style={{ color: "var(--accent)", fontSize: 13 }}>Ready to continue</span>}
          </div>
          {CHECKS.map((c) => {
            const on = ticked.has(c.id);
            return (
              <button key={c.id} className={`prod-check${on ? " on" : ""}`}
                onClick={() => setTicked((prev) => {
                  const next = new Set(prev);
                  if (!next.delete(c.id)) next.add(c.id);
                  return next;
                })}>
                <div className="box">{on ? "✓" : ""}</div>
                <div>
                  <div className="title">
                    {c.title}
                    {c.critical && <span className="prod-critical">CRITICAL</span>}
                  </div>
                  <div className="why">{c.why}</div>
                </div>
              </button>
            );
          })}
        </div>
        <div className="prod-wizard-foot">
          <button className="prod-btn" onClick={() => go(-1)}>← Back</button>
          <div className="grow" />
          <button className="prod-btn primary big" disabled={!criticalDone} onClick={() => go(1)}>
            {criticalDone
              ? (allDone ? "Proceed to weight →" : "Proceed to weight (non-critical items unchecked) →")
              : "Confirm the critical items first"}
          </button>
        </div>
      </>
    );
  }

  // ---- 3. weight ---------------------------------------------------------

  if (step === "weight") {
    const weight = snapshot.weight;
    const shownKg = weight ? weight.held_kg ?? weight.average_kg : null;
    return (
      <>
        {head("Weight Measurement", "Stand still on the deck")}
        <div className="prod-wizard-body" style={{ textAlign: "center" }}>
          <div className="prod-card wz-weight">
            <div className="prod-eyebrow">Measured on the deck</div>
            <div className="mono wz-weight-num">
              {shownKg !== null ? fmtNum(shownKg, 1) : "—"}
              <span> kg</span>
            </div>
            <div className="muted">
              {!weight
                ? snapshot.calibration.status === "missing"
                  ? "No coefficients selected, so the deck cannot weigh anyone."
                  : "Waiting for the board…"
                : weight.stable ? "Stable" : "Settling…"}
            </div>
            {shownKg !== null && (
              <button className="prod-btn big" style={{ marginTop: 22 }}
                onClick={() => setForm({ ...form, weight_kg: shownKg.toFixed(1) })}>
                Use {fmtNum(shownKg, 1)} kg as the record weight
              </button>
            )}
          </div>
          <p className="muted wz-weight-rec">Recorded weight: {form.weight_kg || "—"} kg</p>
        </div>
        <div className="prod-wizard-foot">
          <button className="prod-btn" onClick={() => go(-1)}>← Back</button>
          <div className="grow" />
          <button className="prod-btn primary big" onClick={() => go(1)}>
            Continue to {caps.belt_height ? "balloon" : "offloading"} →
          </button>
        </div>
      </>
    );
  }

  // ---- 4. balloon height -------------------------------------------------

  if (step === "balloon") {
    const h = snapshot.height;
    return (
      <>
        {head("Balloon Height", "Positioned from the patient's height")}
        <div className="prod-wizard-body prod-two">
          <div className="prod-card">
            <div className="prod-eyebrow">Target</div>
            <div className="mono" style={{ fontSize: 96, fontWeight: 800, lineHeight: 1.1 }}>
              {targetMm ?? "—"}<span style={{ fontSize: 30, color: "var(--muted)" }}> mm</span>
            </div>
            <p className="muted">
              {heightCm
                ? `Groin height for a ${heightCm} cm patient. The console computes this rather than
                   asking for it, so it cannot be mistyped.`
                : "The balloon sits at the groin, which is about 0.47 of standing height."}
            </p>
            {!heightCm && (
              // Asked here rather than on a form nobody filled in: this is the
              // one screen where the number is actually needed.
              <TapNumber label="Patient height (cm)" value={form.height_cm}
                onChange={(v) => setForm({ ...form, height_cm: v })} />
            )}
          </div>
          <div className="prod-card">
            <div className="prod-eyebrow">Actuator</div>
            <dl className="prod-dl">
              <div><dt>State</dt><dd>{!h.available ? "Not fitted" : h.homed ? (h.moving ? "Moving" : "Ready") : "Not homed"}</dd></div>
              <div><dt>Set to</dt><dd>{h.target_mm === null ? "—" : `${h.target_mm} mm`}</dd></div>
              <div><dt>Travel</dt><dd>{h.min_mm}–{h.max_mm} mm</dd></div>
            </dl>
            <div style={{ display: "flex", gap: 10, marginTop: 16 }}>
              <button className="prod-btn" disabled={!h.available || h.moving}
                onClick={() => postJson("/api/height/home").catch((e) => setError(String(e)))}>
                Home
              </button>
              <button className="prod-btn primary" disabled={!h.can_move || !targetMm}
                onClick={() => postJson("/api/height/move", { mm: targetMm }).catch((e) => setError(String(e)))}>
                Move to {targetMm ?? "—"} mm
              </button>
            </div>
            {!h.homed && h.available && (
              <p className="muted" style={{ fontSize: 12.5 }}>
                The deck must find its end stops before an absolute height means anything.
                Nobody should be on it while it homes.
              </p>
            )}
          </div>
        </div>
        {error && <div className="prod-error" style={{ margin: "0 24px" }}>{error}</div>}
        <div className="prod-wizard-foot">
          <button className="prod-btn" onClick={() => go(-1)}>← Back</button>
          <div className="grow" />
          <button className="prod-btn primary big" onClick={() => go(1)}>Continue to offloading →</button>
        </div>
      </>
    );
  }

  // ---- 5. offload ---------------------------------------------------------

  if (step === "offload") {
    const bodyWeight = Number(form.weight_kg) || 0;
    const skipOffload = async () => {
      setBws(0);
      try {
        const st = snapshot.bws?.state;
        if (st === "calibrating" || st === "taring") await postJson("/api/bws/calibrate/abort", {});
        await postJson("/api/bws/vent", {});
      } catch {
        // Vent never refuses; whatever else failed, the pump is being switched off.
      }
      go(1);
    };
    const ready = caps.body_weight_support
      ? offloadReady(snapshot.bws, bws, calStartedAt)
      : { ok: true, why: "" };
    return (
      <>
        {head(
          caps.body_weight_support ? "Body Weight Support" : "Offloading and Limits",
          caps.body_weight_support
            ? "Calibrate, choose the offload, and let it settle"
            : "Recorded with the session; set the rig by hand",
        )}
        <div className="prod-wizard-body">
          {caps.body_weight_support && (
            <MachineOffload snapshot={snapshot} bws={bws} setBws={setBws}
              calStartedAt={calStartedAt} setCalStartedAt={setCalStartedAt}
              recordKg={bodyWeight > 0 ? bodyWeight : null} />
          )}
          {!caps.body_weight_support && (
            <div className="prod-error" style={{ background: "rgba(245,176,65,.08)", borderColor: "rgba(245,176,65,.4)", color: "var(--warn)" }}>
              This machine has no air pump, pressure sensor or balloon fitted, so the console
              cannot inflate anything. Set the offload on the rig yourself and record it here:
              every weight the session reports is measured at the deck either way, so the
              readings are right whatever drives the balloon.
            </div>
          )}
          {!caps.body_weight_support && (
          <div className="prod-chips" style={{ gap: 14, marginTop: 20 }}>
            {BWS_PRESETS.map((p) => (
              <button key={p.pct} className={`prod-card${bws === p.pct ? "" : ""}`}
                style={{
                  width: 200, textAlign: "left", cursor: "pointer",
                  borderColor: bws === p.pct ? "var(--accent)" : undefined,
                }}
                onClick={() => setBws(p.pct)}>
                <div className="mono" style={{ fontSize: 30, fontWeight: 800, color: bws === p.pct ? "var(--accent)" : undefined }}>
                  {p.pct}%
                </div>
                <strong>{p.label}</strong>
                <div className="muted" style={{ fontSize: 12.5 }}>{p.note}</div>
              </button>
            ))}
          </div>
          )}
          {!caps.body_weight_support && bodyWeight > 0 && (
            <p className="muted" style={{ marginTop: 18 }}>
              At {bws}% support a {bodyWeight} kg patient would carry{" "}
              <strong style={{ color: "var(--fg)" }}>{fmtNum(bodyWeight * (1 - bws / 100), 1)} kg</strong>.
            </p>
          )}

          {/* One row, so the whole offloading step fits the rig's screen. */}
          <div className="wz-wb">
            <div className="wz-wb-text">
              <div className="prod-eyebrow">Weight-bearing limit</div>
              <p className="muted" style={{ margin: 0 }}>
                If the surgeon set a limit for the operated leg, enter it in kilograms. The console
                will count every step that goes over. Leave it blank if the patient is on full
                weight bearing.
              </p>
            </div>
            <div style={{ display: "flex", gap: 16, alignItems: "flex-end", flexWrap: "wrap" }}>
              <TapNumber label="Limit (kg per leg)" value={wbLimit} onChange={setWbLimit} />
              {bodyWeight > 0 && Number(wbLimit) > 0 && (
                <p className="muted" style={{ fontSize: 13, margin: "0 0 10px" }}>
                  {fmtNum((100 * Number(wbLimit)) / bodyWeight, 0)}% of this patient&apos;s body weight.
                  {Number(wbLimit) / bodyWeight < 0.35 && (
                    <strong style={{ color: "var(--warn)", display: "block", marginTop: 4 }}>
                      Limits this low are rarely achievable — in one study of 50 knee-replacement
                      patients, none met a 20 kg limit on the first day.
                    </strong>
                  )}
                </p>
              )}
            </div>
          </div>
        </div>
        <div className="prod-wizard-foot">
          <button className="prod-btn" onClick={() => go(-1)}>← Back</button>
          <div className="grow" />
          {!ready.ok && <span className="muted" style={{ marginRight: 12 }}>{ready.why}</span>}
          {/* The session must never be held hostage by the pump: a failed
              calibration, a stuck sensor or a board that keeps dropping out
              all end here, at full weight, pump off. */}
          {caps.body_weight_support && (!ready.ok || bws > 0) && (
            <button className="prod-btn" style={{ marginRight: 10 }} onClick={() => void skipOffload()}>
              Skip offloading
            </button>
          )}
          <button className="prod-btn primary big" disabled={!ready.ok} onClick={() => go(1)}>
            Continue to verify →
          </button>
        </div>
      </>
    );
  }

  // ---- 6. verify and start ----------------------------------------------

  // The only things a session actually needs are the load cells and a
  // calibration. Anything else that is absent is worth naming, not blocking on.
  const ready = snapshot.calibration.status !== "missing";
  const missing = [
    ...(caps.belt_height ? [] : ["the deck actuator"]),
    ...(caps.body_weight_support ? [] : ["the balloon and pump"]),
  ];
  return (
    <>
      {head(test ? `Verify and start the ${test.name}` : "Verify and Start",
            test ? test.how : "Last look before the belt moves")}
      <div className="prod-wizard-body prod-two">
        <div className="prod-card">
          <div className="prod-eyebrow">Patient</div>
          <dl className="prod-dl">
            <div><dt>Name</dt><dd>{form.name}</dd></div>
            <div>
              <dt>ID</dt>
              <dd className="mono">{saved?.id ?? (quick ? "Quick session, no record" : "—")}</dd>
            </div>
            <div><dt>Age</dt><dd>{form.age || "—"}</dd></div>
            <div><dt>Height</dt><dd>{form.height_cm ? `${form.height_cm} cm` : "—"}</dd></div>
            <div><dt>Weight</dt><dd>{form.weight_kg ? `${form.weight_kg} kg` : "—"}</dd></div>
            <div><dt>Diagnosis</dt><dd>{form.diagnosis || "—"}</dd></div>
            <div><dt>Resting SpO₂</dt><dd>{restingSpo2(snapshot)}</dd></div>
          </dl>
        </div>
        <div className="prod-card">
          <div className="prod-eyebrow">Machine</div>
          <dl className="prod-dl">
            <div><dt>Safety checks</dt><dd>{ticked.size} of {CHECKS.length} confirmed</dd></div>
            <div>
              <dt>Balloon height</dt>
              <dd>
                {targetMm ? `${targetMm} mm` : "—"}
                {targetMm && !caps.belt_height ? " (set by hand)" : ""}
              </dd>
            </div>
            <div>
              <dt>Offloading</dt>
              <dd>
                {bws}%{" "}
                {!caps.body_weight_support ? "(set by hand)"
                  : snapshot.bws.state === "holding" && snapshot.bws.target_offload === bws
                    ? "(held by the machine)"
                    : bws === 0 ? "(pump off)" : "(not applied)"}
              </dd>
            </div>
            <div><dt>Load cells</dt><dd>{snapshot.link.state}</dd></div>
            <div><dt>Treadmill</dt><dd>{snapshot.treadmill.connected ? "connected" : "not connected"}</dd></div>
            <div><dt>Coefficients</dt><dd>{snapshot.calibration.status === "missing" ? "not selected" : "in use"}</dd></div>
          </dl>
          {missing.length > 0 && (
            <p className="muted" style={{ fontSize: 12.5, marginBottom: 0 }}>
              Not fitted on this machine: {missing.join(", ")}. The session records and measures
              everything it normally would; those parts are set by hand.
            </p>
          )}
          <BeltCheck treadmill={snapshot.treadmill} withoutBelt={withoutBelt} onWithoutBelt={setWithoutBelt} />
          <BandCheck band={snapshot.band} />
          {!ready && (
            <div className="prod-error" style={{ marginTop: 14 }}>
              No coefficients are selected, so nothing can be weighed or measured. A technician
              chooses them in the service console.
            </div>
          )}
        </div>
      </div>
      <div className="prod-wizard-body wz-plan" style={{ paddingTop: 0 }}>
        <SessionPlanCard plan={plan} onChange={setPlan}
          minKph={snapshot.treadmill.limits?.min_speed_kph ?? 0.5}
          maxKph={Math.min(snapshot.treadmill.limits?.max_speed_kph ?? 6,
                           kind === "pace-test" ? PACE_LIMIT_KPH : Infinity)}
          stepKph={snapshot.treadmill.limits?.speed_step_kph ?? 0.1} test={test !== null} />
      </div>
      {error && <div className="prod-error" style={{ margin: "0 24px" }} role="alert">{error}</div>}
      <div className="prod-wizard-foot">
        <button className="prod-btn" onClick={() => go(-1)}>← Back</button>
        <div className="grow" />
        <button className="prod-btn primary big"
          disabled={(!saved && !quick) || !form.name.trim() || !ready || busy
            || !beltAllowsStart(snapshot.treadmill, withoutBelt)}
          onClick={() => {
            if (!saved && !quick) return;
            const t = snapshot.treadmill;
            setError(null);
            setBusy(true);
            void Promise.resolve(onStart({
              patient: saved,
              patientName: form.name.trim(),
              bodyWeightKg: Number(form.weight_kg) || null,
              bwsPercent: bws,
              heightMm: targetMm,
              weightBearingLimitKg: Number(wbLimit) > 0 ? Number(wbLimit) : null,
              plan,
              withoutBelt: !t.available || (!(t.connected && t.has_control) && withoutBelt),
              kind,
              game,
            }))
              .catch((e) => setError((e as Error).message))
              .finally(() => setBusy(false));
          }}>
          {kind === "game" ? "Start game session →" : test ? "Start test →" : "Start session →"}
        </button>
      </div>
    </>
  );
}
