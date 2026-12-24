import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { postJson } from "../../api";
import { fmtNum } from "../../format";
import { useSocket } from "../../useSocket";
import type { GameInput, GameLive, GameSaved, SessionLive, Snapshot } from "../../types";
import { BalanceBoat, inputFrom, type SteerInput } from "./BalanceBoat";
import type { BoatConfig, BoatState } from "./boatEngine";
import { gameName, isStanding, splitText } from "./games";
import { StarReach } from "./StarReach";
import { type StarConfig, type StarInput, type StarState, starDetail } from "./starEngine";

const SOUND_KEY = "treadmill.game.sound";
/** The game feed counts as gone after this long without a message. */
const STALE_MS = 1000;

/**
 * A game session's screen, between the top bar and the belt dock.
 *
 * Setting up: the patient walks (or stands) evenly for ten seconds so the
 * console knows their balance point, then the therapist starts the game. The
 * game never touches the belt, the incline or the offload: the dock below is
 * the only way to change those, exactly as in therapy.
 */
export function GamePanel({ snapshot, session }: { snapshot: Snapshot; session: SessionLive }) {
  const [live, setLive] = useState<GameLive | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [sound, setSound] = useState(() => localStorage.getItem(SOUND_KEY) !== "off");
  const [result, setResult] = useState<GameSaved | null>(null);
  const lastMessage = useRef(0);
  const steer = useRef<SteerInput>(inputFrom(null, null, true, false));
  const stars = useRef<StarInput>(steer.current);
  const latest = useRef<GameInput | null>(null);
  const [beltKph, setBeltKph] = useState<number | null>(null);

  const onMessage = useCallback((m: GameInput) => {
    lastMessage.current = performance.now();
    latest.current = m;
    steer.current = inputFrom(m.game, m.belt_kph, m.board_ok, true);
    stars.current = steer.current;
    setLive(m.game);
    setBeltKph(m.belt_kph);
  }, []);
  const status = useSocket<GameInput>("/ws/game", onMessage);

  // A dropped feed pauses the boat rather than steering on the last value.
  useEffect(() => {
    const timer = setInterval(() => {
      if (performance.now() - lastMessage.current > STALE_MS || status !== "open") {
        steer.current = { ...steer.current, connected: false };
        stars.current = steer.current;
      }
    }, 250);
    return () => clearInterval(timer);
  }, [status]);

  const d = session.details;
  const standing = isStanding(d.game);
  const starConfig: StarConfig = useMemo(() => ({
    level: (d.game_level ?? 1) as StarConfig["level"],
    durationS: d.game_duration_s ?? 180,
  }), [d.game_level, d.game_duration_s]);
  const config: BoatConfig = useMemo(() => ({
    level: (d.game_level ?? 1) as BoatConfig["level"],
    targetRight: d.game_target_right ?? 0.5,
    band: live?.band ?? ((d.game_level ?? 1) === 1 ? 0.06 : 0.04),
    durationS: d.game_duration_s ?? 180,
  }), [d.game_level, d.game_target_right, d.game_duration_s, live?.band]);

  const send = async <T,>(path: string, body?: object): Promise<T | null> => {
    setError(null);
    try {
      return await postJson<T>(path, body ?? {});
    } catch (e) {
      setError((e as Error).message);
      return null;
    }
  };

  const onFinished = useCallback((s: BoatState) => {
    void postJson<GameSaved>("/api/sessions/current/game/finish",
      { coins: s.coins, rocks: s.rocks, played_s: Math.round(s.played * 10) / 10 })
      .then(setResult, (e) => setError((e as Error).message));
  }, []);

  // Best effort: a lost update only matters if the game is then ended from the top bar.
  const onScore = useCallback((s: BoatState) => {
    void postJson("/api/sessions/current/game/score",
      { coins: s.coins, rocks: s.rocks, played_s: Math.round(s.played * 10) / 10 }).catch(() => undefined);
  }, []);

  // Star reach: stars caught count as coins, missed as rocks, and the per-side figures go along.
  const starBody = (s: StarState) => ({
    coins: s.left.caught + s.right.caught, rocks: s.left.missed + s.right.missed,
    played_s: Math.round(s.played * 10) / 10, detail: starDetail(s),
  });
  const onStarsFinished = useCallback((s: StarState) => {
    void postJson<GameSaved>("/api/sessions/current/game/finish", starBody(s))
      .then(setResult, (e) => setError((e as Error).message));
  }, []);
  const onStarsScore = useCallback((s: StarState) => {
    void postJson("/api/sessions/current/game/score", starBody(s)).catch(() => undefined);
  }, []);

  useSimulatorKeys(!!snapshot.simulator, standing);

  const toggleSound = () => {
    localStorage.setItem(SOUND_KEY, sound ? "off" : "on");
    setSound(!sound);
  };

  const phase = live?.phase ?? "setup";
  const name = gameName(d.game) ?? "Game";
  const shareText = live?.share_right == null ? "—"
    : `Left ${Math.round((1 - live.share_right) * 100)} % · Right ${Math.round(live.share_right * 100)} %`;
  const saved = result ?? live?.result ?? null;

  return (
    <div className="game-panel">
      {error && <div className="prod-error" role="alert">{error}</div>}

      {standing && (phase === "setup" || phase === "neutral" || phase === "ready") && (
        <StandingSetup live={live} beltKph={beltKph} name={name} level={starConfig.level}
          boardOk={latest.current?.board_ok ?? true} send={send} />
      )}

      {!standing && (phase === "setup" || phase === "neutral" || phase === "ready") && (
        <div className="game-setup prod-card">
          <div className="prod-eyebrow">{name} · level {config.level} · target {splitText(config.targetRight)}</div>
          <h2>Get ready</h2>
          <ol className="game-steps">
            <li className={phase !== "setup" ? "done" : ""}>
              Patient on the deck, in the middle, walking (or standing) as evenly as they can.
              Then set their balance point: ten seconds.
            </li>
            <li className={phase === "ready" ? "now" : ""}>Start the game. The boat follows their weight.</li>
          </ol>
          <div className="game-live">
            <span className="muted">On the deck now</span>
            <strong>{live ? `${fmtNum(live.load_kg, 0)} kg` : "—"}</strong>
            <span className="muted">{live?.state === "walking" ? "walking" : live?.state === "standing" ? "standing" : "nobody on the deck"}</span>
            <strong>{shareText}</strong>
          </div>
          {phase === "neutral" && (
            <div className="prod-progress" aria-label="Taking the balance point">
              <span style={{ width: `${(live?.neutral_progress ?? 0) * 100}%` }} />
            </div>
          )}
          {live?.neutral?.ok === false && <div className="prod-error">{live.neutral.reason}</div>}
          {phase === "ready" && live?.neutral?.ok && (
            <p className="muted">Balance point set{live.neutral.walking ? " while walking" : " standing"}.</p>
          )}
          <div className="game-actions">
            <button className="prod-btn big" disabled={phase === "neutral" || !live || live.state === "empty"}
              onClick={() => void send("/api/sessions/current/game/neutral")}>
              {phase === "neutral" ? "Hold steady…" : phase === "ready" ? "Set it again" : "Set balance point"}
            </button>
            <button className={`prod-btn big${phase === "ready" ? " primary" : ""}`}
              disabled={!live || phase === "neutral"}
              onClick={() => void send("/api/sessions/current/game/start")}>
              {phase === "ready" ? "Start game →" : "Start without it"}
            </button>
          </div>
          {!latest.current?.board_ok && latest.current && (
            <div className="prod-error">The load-cell board is slow (stuck pressure sensor). Replug the board before playing.</div>
          )}
        </div>
      )}

      {phase === "playing" && (
        <div className={`game-play${standing ? " standing" : ""}`}>
          {standing ? (
            <StarReach config={starConfig} input={stars} sound={sound} onFinished={onStarsFinished}
              onScore={onStarsScore} resume={live?.score} />
          ) : (
            <BalanceBoat config={config} input={steer} sound={sound} onFinished={onFinished}
              onScore={onScore} resume={live?.score} />
          )}
          <button className="prod-btn ghost game-sound" onClick={toggleSound} aria-pressed={sound}>
            Sound {sound ? "on" : "off"}
          </button>
          {!!snapshot.simulator && (
            <span className="game-sim-hint muted">Simulator: ← → shift the {standing ? "person's" : "walker's"} weight</span>
          )}
        </div>
      )}

      {phase === "finished" && (
        <div className="game-setup prod-card">
          <div className="prod-eyebrow">{name} · finished</div>
          <h2>Well done</h2>
          {saved ? <GameResultTiles saved={saved} /> : <p className="muted">Saving…</p>}
          <p className="muted">Tap <strong>End game and save</strong> at the top to see the report.</p>
        </div>
      )}
    </div>
  );
}

/** The figures of a finished game: on the panel at the end, and in the report. */
export function GameResultTiles({ saved }: { saved: GameSaved }) {
  const mean = saved.mean_share_right;
  if (saved.game === "star-reach") return <StarResultTiles saved={saved} />;
  return (
    <div className="prod-summary game-tiles">
      <Tile label="Coins" value={String(saved.coins)} />
      <Tile label="Time level" value={saved.time_in_band_percent == null ? "—" : `${fmtNum(saved.time_in_band_percent, 0)} %`} />
      <Tile label="Average split (L / R)" value={mean == null ? "—" : splitText(mean)} />
      <Tile label="Target (L / R)" value={splitText(saved.target_right)} />
      <Tile label="Rocks hit" value={String(saved.rocks)} />
      <Tile label="Played" value={`${Math.floor(saved.played_s / 60)}:${String(Math.round(saved.played_s % 60)).padStart(2, "0")}`} />
    </div>
  );
}

function StarResultTiles({ saved }: { saved: GameSaved }) {
  const d = saved.detail ?? {};
  const side = (s: "left" | "right") => {
    const time = d[`reach_time_${s}_s`];
    const missed = d[`missed_${s}`] ?? 0;
    return `${d[`caught_${s}`] ?? 0}${time != null ? ` · ${fmtNum(time, 1)} s` : ""}${missed ? ` · ${missed} missed` : ""}`;
  };
  const played = `${Math.floor(saved.played_s / 60)}:${String(Math.round(saved.played_s % 60)).padStart(2, "0")}`;
  return (
    <div className="prod-summary game-tiles">
      <Tile label="Stars caught" value={String(saved.coins)} />
      <Tile label="Left leg: stars · time to reach" value={side("left")} />
      <Tile label="Right leg: stars · time to reach" value={side("right")} />
      <Tile label="Missed" value={String(saved.rocks)} />
      <Tile label="Average split (L / R)" value={saved.mean_share_right == null ? "—" : splitText(saved.mean_share_right)} />
      <Tile label="Played" value={played} />
    </div>
  );
}

/**
 * Star reach's set-up, standing still: the belt stopped, the balance point
 * (even standing), then how far they can lean each way, so the stars sit
 * within their own reach. The reach is optional: without it the edges of the
 * screen are all the weight on one leg.
 */
function StandingSetup({ live, beltKph, name, level, boardOk, send }: {
  live: GameLive | null;
  beltKph: number | null;
  name: string;
  level: number;
  boardOk: boolean;
  send: <T>(path: string, body?: object) => Promise<T | null>;
}) {
  const phase = live?.phase ?? "setup";
  const moving = beltKph != null && beltKph > 0.2;
  const reach = live?.reach ?? null;
  const capturing = reach?.capturing ?? null;
  const busy = phase === "neutral" || capturing !== null;
  const balanceSet = !!live?.balance_set;
  const cm = (m: number | null | undefined) => (m == null ? "—" : `${fmtNum(m * 100, 1)} cm`);
  const shareText = live?.share_right == null ? "—"
    : `Left ${Math.round((1 - live.share_right) * 100)} % · Right ${Math.round(live.share_right * 100)} %`;
  const reachDone = reach?.left_m != null && reach?.right_m != null;
  return (
    <div className="game-setup prod-card">
      <div className="prod-eyebrow">{name} · level {level} · standing</div>
      <h2>Get ready</h2>
      <ol className="game-steps">
        <li className={!moving ? "done" : "now"}>Stop the belt. This game is played standing still.</li>
        <li className={balanceSet ? "done" : !moving ? "now" : ""}>
          Patient in the middle of the deck, feet apart, weight even. Set their balance point: ten seconds standing still.
        </li>
        <li className={reachDone ? "done" : balanceSet ? "now" : ""}>
          Optional: their reach. Lean as far left as is comfortable and hold, then the same to the right.
        </li>
        <li className={balanceSet ? "now" : ""}>Start the game.</li>
      </ol>
      <div className="game-live">
        <span className="muted">On the deck now</span>
        <strong>{live ? `${fmtNum(live.load_kg, 0)} kg` : "—"}</strong>
        <span className="muted">{live?.state === "empty" || !live ? "nobody on the deck" : "standing"}</span>
        <strong>{shareText}</strong>
        {reach && (reach.left_m != null || reach.right_m != null) && (<>
          <span className="muted">Reach</span>
          <strong>left {cm(reach.left_m)} · right {cm(reach.right_m)}</strong>
        </>)}
      </div>
      {(phase === "neutral" || capturing) && (
        <div className="prod-progress" aria-label={capturing ? `Taking the ${capturing} reach` : "Taking the balance point"}>
          <span style={{ width: `${((capturing ? reach?.progress : live?.neutral_progress) ?? 0) * 100}%` }} />
        </div>
      )}
      {live?.neutral?.ok === false && <div className="prod-error">{live.neutral.reason}</div>}
      {reach?.reason && <div className="prod-error">{reach.reason}</div>}
      {moving && <div className="prod-error">The belt is moving: stop it with the dock below first.</div>}
      <div className="game-actions">
        <button className={`prod-btn big${!balanceSet ? " primary" : ""}`}
          disabled={busy || moving || !live || live.state === "empty"}
          onClick={() => void send("/api/sessions/current/game/neutral")}>
          {phase === "neutral" ? "Stand still…" : balanceSet ? "Set balance point again" : "Set balance point"}
        </button>
        <button className="prod-btn big" disabled={!balanceSet || busy || moving}
          onClick={() => void send("/api/sessions/current/game/reach", { side: "left" })}>
          {capturing === "left" ? "Leaning left…" : reach?.left_m != null ? "Left reach again" : "Lean left"}
        </button>
        <button className="prod-btn big" disabled={!balanceSet || busy || moving}
          onClick={() => void send("/api/sessions/current/game/reach", { side: "right" })}>
          {capturing === "right" ? "Leaning right…" : reach?.right_m != null ? "Right reach again" : "Lean right"}
        </button>
        <button className={`prod-btn big${balanceSet ? " primary" : ""}`} disabled={!balanceSet || busy}
          onClick={() => void send("/api/sessions/current/game/start")}>
          Start game →
        </button>
      </div>
      {!boardOk && (
        <div className="prod-error">The load-cell board is slow (stuck pressure sensor). Replug the board before playing.</div>
      )}
    </div>
  );
}

function Tile({ label, value }: { label: string; value: string }) {
  return (
    <div className="prod-stat">
      <div className="n">{value}</div>
      <div className="l">{label}</div>
    </div>
  );
}

/**
 * On the simulator only: the arrow keys lean the simulated walker, so the game
 * can be played from a laptop with nobody on a deck.
 */
function useSimulatorKeys(enabled: boolean, standing = false) {
  const lean = useRef(0);
  useEffect(() => {
    if (!enabled) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== "ArrowLeft" && e.key !== "ArrowRight") return;
      e.preventDefault();
      lean.current = Math.max(-0.8, Math.min(0.8, lean.current + (e.key === "ArrowRight" ? 0.1 : -0.1)));
      if (standing) {
        // A person standing still, their weight shifted sideways: 0.1 is about 1.5 cm.
        void postJson("/api/simulator/load", { mode: "static", kg: 60, x: 0.5 + lean.current * 0.32, y: 0.5 })
          .catch(() => undefined);
        return;
      }
      void postJson("/api/simulator/gait", {
        left_load: Math.round((1 - lean.current) * 100) / 100,
        right_load: Math.round((1 + lean.current) * 100) / 100,
      }).catch(() => undefined);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [enabled, standing]);
}
