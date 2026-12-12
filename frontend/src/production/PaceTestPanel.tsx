import { useEffect, useState } from "react";
import { getJson, postJson } from "../api";
import { fmtNum } from "../format";
import type { PaceSaved, PaceTestLive } from "../types";

const POLL_MS = 700;

function mmss(s: number): string {
  const m = Math.floor(s / 60);
  return `${m}:${String(Math.round(s % 60)).padStart(2, "0")}`;
}

function day(iso: string | null): string {
  if (!iso) return "";
  return new Date(iso).toLocaleDateString(undefined, { day: "numeric", month: "short" });
}

/**
 * The comfortable speed test, as it runs.
 *
 * One card that always says, in a line, what is happening and what to do next:
 * warm up, wait, try this speed, hold it, or here is the result. The console
 * only suggests; a speed reaches the belt when somebody taps Apply.
 */
export function PaceTestPanel() {
  const [live, setLive] = useState<PaceTestLive | null>(null);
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

  const apply = async (kph: number) => {
    setBusy(true);
    setError(null);
    try {
      setLive(await postJson<PaceTestLive>("/api/sessions/current/pace-test/apply", { kph }));
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="pace">
      <div className="cop-banner" role="note">
        Walk in the middle of the deck at a speed that feels natural, and look straight ahead.
      </div>
      {live?.warning && (
        <div className={`pace-warn ${live.warning.kind === "back" ? "soft" : ""}`} role="alert">
          <strong>{live.warning.text}</strong> <span>{live.warning.todo}</span>
        </div>
      )}
      {error && <div className="prod-error" role="alert">{error}</div>}
      {live ? <PaceCard live={live} busy={busy} onApply={apply} />
            : <div className="prod-card pace-card"><p className="muted">Getting ready…</p></div>}
    </div>
  );
}

function PaceCard({ live, busy, onApply }: {
  live: PaceTestLive; busy: boolean; onApply: (kph: number) => void;
}) {
  const belt = live.belt_kph === null ? "—" : fmtNum(live.belt_kph, 1);
  const foot = (
    <div className="pace-foot muted">
      Belt {belt} km/h · this test never goes above {live.limit_kph} km/h
    </div>
  );

  if (live.state === "waiting") {
    return (
      <div className="prod-card pace-card">
        <div className="pace-step">Step 1 of 2 · Warm-up</div>
        <h2>Start the belt and begin walking</h2>
        <p className="muted">The warm-up starts as soon as steps are seen on the deck.</p>
        {foot}
      </div>
    );
  }

  if (live.state === "warmup") {
    const done = Math.max(0, Math.min(1, 1 - live.warmup_left_s / 60));
    return (
      <div className="prod-card pace-card">
        <div className="pace-step">Step 1 of 2 · Warm-up</div>
        <h2>Warm-up: {mmss(live.warmup_left_s)} left</h2>
        <p className="muted">
          {live.warmup_restarted
            ? "The speed changed, so the warm-up started again. Keep one speed until it finishes."
            : "Keep this speed while the walker settles in. Suggestions start after the warm-up."}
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
          Tap <strong>End test and save</strong> to keep this result. Walking on keeps checking it.
        </p>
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
      {body}
      {foot}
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
            {saved.applies.length === 0 ? "Found without changing the speed."
              : `Found after ${saved.applies.length} speed change${saved.applies.length === 1 ? "" : "s"}.`}
            {r.capped ? " Stopped at the test's 5 km/h limit." : ""}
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
