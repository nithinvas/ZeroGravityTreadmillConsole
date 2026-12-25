import { useEffect, useState } from "react";
import { getJson } from "../../api";
import { FitList } from "../fit";
import type { Patient } from "../HomeScreen";
import { Icon } from "../Icon";
import { initials } from "../parts";
import { DEFAULT_GAME, DURATIONS_S, GAMES, type GameSettings, isStanding, levelsFor, splitText } from "./games";

/**
 * The Games tile: choose the game and how it is played, then who is playing.
 * Each game is a short session of its own, with the same safety checks,
 * weighing and offload as therapy, and its own report and history.
 */
export function GamesScreen({ onRun, onBack }: {
  onRun: (settings: GameSettings, patient: Patient | null) => void;
  onBack: () => void;
}) {
  const [settings, setSettings] = useState<GameSettings>(DEFAULT_GAME);
  const [patients, setPatients] = useState<Patient[] | null>(null);
  const [query, setQuery] = useState("");
  const set = (change: Partial<GameSettings>) => setSettings({ ...settings, ...change });

  useEffect(() => {
    const path = query.trim() ? `/api/patients?q=${encodeURIComponent(query.trim())}` : "/api/patients/recent";
    const timer = setTimeout(() => {
      getJson<Patient[]>(path).then(setPatients, () => setPatients([]));
    }, 200);
    return () => clearTimeout(timer);
  }, [query]);

  const target = Math.round(settings.targetRight * 100);
  const levels = levelsFor(settings.game);
  const standing = isStanding(settings.game);
  return (
    <div className="prod-home" style={{ gridTemplateRows: "minmax(0, 1fr)" }}>
      <div style={{ display: "flex", flexDirection: "column", minHeight: 0, gap: 14 }}>
        <div style={{ display: "flex", alignItems: "center", gap: 14 }}>
          <button className="prod-btn" onClick={onBack}>← Back</button>
          <div className="prod-eyebrow" style={{ margin: 0 }}>Games</div>
        </div>
        <div className="diag-tests games-list" role="radiogroup" aria-label="Game">
          {GAMES.map((g) => (
            <button key={g.id} role="radio" aria-checked={settings.game === g.id}
              className={`prod-card diag-test${settings.game === g.id ? " on" : ""}`}
              onClick={() => set({ game: g.id, ...(g.standing ? { targetRight: 0.5 } : {}) })}>
              <strong>{g.name}</strong>
              <span>{g.what}</span>
              <small className="muted">{g.how}</small>
            </button>
          ))}
        </div>

        <div className="prod-card game-settings">
          <div className="game-setting">
            <span className="plan-l">Length</span>
            <div className="game-chips">
              {DURATIONS_S.map((s) => (
                <button key={s} className={`prod-chip${settings.durationS === s ? " on" : ""}`}
                  aria-pressed={settings.durationS === s} onClick={() => set({ durationS: s })}>
                  {s / 60} min
                </button>
              ))}
            </div>
          </div>
          <div className="game-setting">
            <span className="plan-l">Level</span>
            <div className="game-chips">
              {levels.map((l) => (
                <button key={l.level} className={`prod-chip${settings.level === l.level ? " on" : ""}`}
                  aria-pressed={settings.level === l.level} onClick={() => set({ level: l.level })}>
                  {l.level}
                </button>
              ))}
            </div>
            <small className="muted">{levels.find((l) => l.level === settings.level)?.what}</small>
          </div>
          {!standing && <div className="game-setting">
            <span className="plan-l">Target split (left / right)</span>
            <div className="game-chips">
              <button className="prod-chip" aria-label="More on the left" disabled={target <= 20}
                onClick={() => set({ targetRight: (target - 5) / 100 })}>−</button>
              <strong className="mono game-split" data-testid="target-split">{splitText(settings.targetRight)}</strong>
              <button className="prod-chip" aria-label="More on the right" disabled={target >= 80}
                onClick={() => set({ targetRight: (target + 5) / 100 })}>+</button>
              {target !== 50 && (
                <button className="prod-btn ghost" onClick={() => set({ targetRight: 0.5 })}>Even</button>
              )}
            </div>
            <small className="muted">
              Even (50 / 50) unless a leg must carry less, e.g. a surgeon's weight-bearing limit.
            </small>
          </div>}
        </div>
      </div>

      <div style={{ minWidth: 0, minHeight: 0, display: "flex", flexDirection: "column" }}>
        <div style={{ display: "flex", alignItems: "center", gap: 12, marginBottom: 12 }}>
          <div className="prod-eyebrow" style={{ margin: 0 }}>Who is playing?</div>
          <button className="prod-btn" style={{ marginLeft: "auto" }} onClick={() => onRun(settings, null)}>
            <Icon name="plus" size={16} /> New patient
          </button>
        </div>
        <input className="prod-input" style={{ marginBottom: 14 }} placeholder="Name or patient ID"
          aria-label="Search patients" value={query} onChange={(e) => setQuery(e.target.value)} />
        {patients === null ? <div className="prod-empty">Loading…</div> : (
          <FitList items={patients} keyOf={(p) => p.id} gap={12} resetKey={query} label="Patient pages"
            empty={<div className="prod-empty">{query ? "Nobody matches that." : "No patients yet."}</div>}
            render={(p) => (
              <button className="prod-patient" onClick={() => onRun(settings, p)}>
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
