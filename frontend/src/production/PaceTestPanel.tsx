import { useEffect, useState } from "react";
import { getJson, postJson } from "../api";
import { fmtNum } from "../format";
import { PACE_LIMIT_KPH } from "./assessments";
import type { PaceSaved, PaceTestLive } from "../types";

const POLL_MS = 700;

function day(iso: string | null): string {
  if (!iso) return "";
  return new Date(iso).toLocaleDateString(undefined, { day: "numeric", month: "short" });
}

/**
 * The comfortable speed test, as it runs.
 *
 * One card that always says, in a line, what is happening and what to do next.
 * Automatic (the default): the walker steers the belt from where they walk:
 * ahead of the centre line it speeds up, behind it slows, on it it holds. A
 * live bar shows where they are. A speed change by hand pauses it. Suggestions only: the console suggests and
 * a speed reaches the belt when somebody taps Apply.
 */
export function PaceTestPanel({ onFound }: {
  /** Told whether the test has its result, so the screen can stop offering to throw it away. */
  onFound?: (found: boolean) => void;
} = {}) {
  const [live, setLive] = useState<PaceTestLive | null>(null);
  const found = live?.state === "found" && live.result !== null;
  useEffect(() => { onFound?.(found); }, [found, onFound]);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    let stop = false;
    let timer: ReturnType<typeof setTimeout>;
    const tick = async () => {
      try {
        const l = await getJson<PaceTestLive | null>("/api/sessions/current/pace-test");
        if (!stop) { setLive(l); setError(null); }
      } catch (e) {
        if (!stop) setError((e as Error).message);
      }
      if (!stop) timer = setTimeout(tick, POLL_MS);
    };
    void tick();
    return () => { stop = true; clearTimeout(timer); };
  }, []);

  const send = async (path: string, body: unknown) => {
    setBusy(true);
    setError(null);
    try {
      setLive(await postJson<PaceTestLive>(path, body));
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  };
  const apply = (kph: number) => send("/api/sessions/current/pace-test/apply", { kph });
  const setAuto = (auto: boolean) => send("/api/sessions/current/pace-test/mode", { auto });

  return (
    <div className="pace">
      <div className="cop-banner" role="note">
        {live?.auto === false
          ? <>Walk naturally in the middle of the deck and look straight ahead. Don't try to push
              ahead or hold back: just walk the way that feels comfortable.</>
          : <>Steer the belt with where you walk: <strong>step ahead of the centre line to go
              faster, ease back to go slower</strong>, and stay on the line when the speed feels
              right.</>}
      </div>
      {live?.warning && (
        <div className={`pace-warn ${live.warning.kind === "back" ? "soft" : ""}`} role="alert">
          <strong>{live.warning.text}</strong> <span>{live.warning.todo}</span>
        </div>
      )}
      {error && <div className="prod-error" role="alert">{error}</div>}
      {live ? <PaceCard live={live} busy={busy} onApply={apply} onAuto={setAuto} />
            : <div className="prod-card pace-card"><p className="muted">Getting ready…</p></div>}
    </div>
  );
}

function PaceCard({ live, busy, onApply, onAuto }: {
  live: PaceTestLive; busy: boolean; onApply: (kph: number) => void; onAuto: (auto: boolean) => void;
}) {
  const belt = live.belt_kph === null ? "—" : fmtNum(live.belt_kph, 1);
  // The belt's speed, big enough to read from the deck.
  const now = (
    <div className="pace-now" aria-label={`Belt speed ${belt} km/h`}>
      <span className="pace-label">Belt speed</span>
      <span className="pace-now-val">{belt}<small> km/h</small></span>
    </div>
  );
  const foot = (
    <div className="pace-foot muted">
      <span>Belt {belt} km/h · this test never goes above {live.limit_kph} km/h</span>
      {live.state !== "found" && (
        <button className="prod-btn ghost pace-mode" disabled={busy} onClick={() => onAuto(!live.auto)}>
          {live.auto ? "Switch to suggestions only" : "Let the belt follow the walker"}
        </button>
      )}
    </div>
  );

  if (live.state === "waiting") {
    return (
      <div className="prod-card pace-card">
        <div className="pace-step">Step 1 of 2 · Getting started</div>
        {now}
        <h2>Start the belt and begin walking</h2>
        <p className="muted">
          The test starts a few seconds after the first steps on the deck.
        </p>
        {foot}
      </div>
    );
  }

  if (live.state === "warmup") {
    const done = Math.max(0, Math.min(1, 1 - live.warmup_left_s / live.warmup_s));
    return (
      <div className="prod-card pace-card">
        <div className="pace-step">Step 1 of 2 · Getting started</div>
        {now}
        <h2>Starting in {Math.ceil(live.warmup_left_s)} s</h2>
        <p className="muted">
          {live.warmup_restarted
            ? "The speed changed, so it is starting again."
            : live.auto
              ? "Reading the first steps. Then the belt follows where the walker goes."
              : "Reading the first steps. Then the suggestions start."}
        </p>
        <div className="prod-progress"><span style={{ width: `${done * 100}%` }} /></div>
        {foot}
      </div>
    );
  }

  if (live.state === "found" && live.result) {
    const r = live.result;
    return (
      <div className="prod-card pace-card found">
        <div className="pace-step">Result</div>
        <div className="pace-label">Comfortable speed</div>
        <div className="pace-big">{fmtNum(r.kph, 1)} <small>km/h</small></div>
        {r.capped && (
          <p className="pace-note">The walker wanted to go faster, but this test stops at {live.limit_kph} km/h.</p>
        )}
        {live.last?.kph != null && (
          <p className="muted">Last time: {fmtNum(live.last.kph, 1)} km/h on {day(live.last.started_at)}.</p>
        )}
        <p className="muted">
          {live.auto ? `The belt stays at ${fmtNum(r.kph, 1)} km/h. ` : ""}
          The result is kept even if the belt stops. Tap <strong>End test and save</strong> to finish.
        </p>
        {foot}
      </div>
    );
  }

  if (live.auto) {
    return (
      <div className="prod-card pace-card">
        <div className="pace-step">Step 2 of 2 · The belt follows the walker</div>
        {now}
        <AutoBody live={live} busy={busy} onAuto={onAuto} />
        {foot}
      </div>
    );
  }

  // Finding: one of settling, measuring, a suggestion, or holding a good speed.
  const s = live.suggestion;
  let body;
  if (live.settling) {
    body = <>
      <h2>Getting used to the speed…</h2>
      <p className="muted">Give it a few steps before anything is suggested.</p>
    </>;
  } else if (s) {
    body = <>
      <h2>{s.change === "faster" ? "Walking faster than the belt" : "Walking slower than the belt"}</h2>
      <div className="pace-try">
        <div>
          <div className="pace-label">Try</div>
          <div className="pace-big">{fmtNum(s.kph, 1)} <small>km/h</small></div>
        </div>
        <button className="prod-btn primary pace-apply" disabled={busy} onClick={() => onApply(s.kph)}>
          {busy ? "Applying…" : `Apply ${fmtNum(s.kph, 1)} km/h`}
        </button>
      </div>
      {s.limited && <p className="pace-note">This test stops at {live.limit_kph} km/h.</p>}
      <p className="muted">The belt only changes when you tap Apply.</p>
    </>;
  } else if (live.matched_s !== null) {
    const left = Math.max(0, live.match_needed_s - live.matched_s);
    body = <>
      <h2>The speed looks right</h2>
      <p className="muted">Keep walking. Confirming for {Math.ceil(left)} more seconds…</p>
      <div className="prod-progress">
        <span style={{ width: `${Math.min(100, (live.matched_s / live.match_needed_s) * 100)}%` }} />
      </div>
    </>;
  } else {
    body = <>
      <h2>Measuring the walker's pace…</h2>
      <p className="muted">{Math.min(live.measured_steps, live.needed_steps)} of {live.needed_steps} steps</p>
    </>;
  }
  return (
    <div className="prod-card pace-card">
      <div className="pace-step">Step 2 of 2 · Finding the speed</div>
      {now}
      {body}
      {foot}
    </div>
  );
}

function AutoBody({ live, busy, onAuto }: {
  live: PaceTestLive; busy: boolean; onAuto: (auto: boolean) => void;
}) {
  if (live.paused) {
    return <>
      <h2>Automatic paused</h2>
      <p className="muted">The speed was changed by hand, so the belt stays where you put it.</p>
      <button className="prod-btn primary pace-apply" disabled={busy} onClick={() => onAuto(true)}>
        Resume automatic
      </button>
    </>;
  }
  if (live.belt_kph === null) {
    return <>
      <h2>The belt is stopped</h2>
      <p className="muted">Start the belt to carry on. Automatic never starts it by itself.</p>
    </>;
  }
  if (live.settling || live.action === null) {
    return <div className="pace-auto">
      <div>
        <h2>Reading the walker's steps…</h2>
        <p className="muted">A few seconds, then the belt follows where the walker goes.</p>
      </div>
      <DeckPosition pos={live.pos_m} back={live.zone_back_m} front={live.zone_front_m} />
    </div>;
  }
  if (live.at_start && live.action === "holding") {
    return <div className="pace-auto">
      <div>
        <h2>Step ahead of the line to start</h2>
        <p className="muted">Step forward past the line and the belt speeds up. Walking on the line at
          this speed for {live.steady_needed_s} seconds makes it the comfortable speed.</p>
      </div>
      <DeckPosition pos={live.pos_m} back={live.zone_back_m} front={live.zone_front_m} />
    </div>;
  }
  const steady = live.steady_s ?? 0;
  const left = Math.max(0, live.steady_needed_s - steady);
  const heading = live.action === "faster" ? "Speeding up"
    : live.action === "slower" ? "Slowing down" : "Holding this speed";
  const why = live.action === "faster" ? "The walker is ahead of the centre line."
    : live.action === "slower" ? "The walker is behind the centre line."
    : "The walker is on the centre line.";
  return <div className="pace-auto">
    <div>
      <h2>{heading}</h2>
      <p className="muted">{why} Result when the speed has held for {live.steady_needed_s} seconds
        with the walker on the line: {Math.ceil(left)} s to go.</p>
      <div className="prod-progress">
        <span style={{ width: `${Math.min(100, (steady / live.steady_needed_s) * 100)}%` }} />
      </div>
    </div>
    <DeckPosition pos={live.pos_m} back={live.zone_back_m} front={live.zone_front_m} />
  </div>;
}

/** Where the walker is on the deck, front at the top: the centre line, its still zone, and a dot. */
export function DeckPosition({ pos, back, front }: { pos: number | null; back: number; front: number }) {
  const RANGE = 0.3;                                   // m either side of the middle shown
  const at = (m: number) => 50 - (Math.max(-RANGE, Math.min(RANGE, m)) / RANGE) * 50;   // % from the top
  const inZone = pos !== null && pos >= -back && pos <= front;
  const where = pos === null ? "no steps yet"
    : pos > front ? "ahead of the line" : pos < -back ? "behind the line" : "on the line";
  return (
    <div className="pace-deck" role="img" aria-label={`Walker position: ${where}`}>
      <span className="pace-deck-end">Front · faster</span>
      <div className="pace-deck-bar">
        <div className="pace-deck-zone" style={{ top: `${at(front)}%`, bottom: `${100 - at(-back)}%` }} />
        <div className="pace-deck-line" />
        {pos !== null && (
          <div className={`pace-deck-dot ${inZone ? "in" : ""}`} style={{ top: `${at(pos)}%` }} />
        )}
      </div>
      <span className="pace-deck-end">Back · slower</span>
    </div>
  );
}

/** The saved result, on the session's report. */
export function PaceReport({ saved }: { saved: PaceSaved }) {
  const r = saved.result;
  return (
    <div className="prod-card pace-card found" style={{ flex: "none" }}>
      <div className="pace-label">Comfortable speed</div>
      {r ? (
        <>
          <div className="pace-big">{fmtNum(r.kph, 1)} <small>km/h</small></div>
          <p className="muted" style={{ margin: 0 }}>
            {r.offload_percent != null ? `At ${fmtNum(r.offload_percent, 0)}% offload. ` : ""}
            {saved.mode === "automatic"
              ? `Found automatically${saved.auto_changes?.length
                  ? ` after ${saved.auto_changes.length} small speed change${saved.auto_changes.length === 1 ? "" : "s"}`
                  : ""}.`
              : saved.applies.length === 0 ? "Found without changing the speed."
              : `Found after ${saved.applies.length} speed change${saved.applies.length === 1 ? "" : "s"}.`}
            {r.capped ? ` Stopped at the test's ${PACE_LIMIT_KPH} km/h limit.` : ""}
          </p>
        </>
      ) : (
        <p className="muted" style={{ margin: 0 }}>
          Not found: the test ended before the speed settled.
        </p>
      )}
    </div>
  );
}
