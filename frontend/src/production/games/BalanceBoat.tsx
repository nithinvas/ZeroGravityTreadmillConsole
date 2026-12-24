import { useEffect, useRef, useState } from "react";
import type { GameLive } from "../../types";
import {
  BOAT_HALF_WIDTH, type BoatConfig, type BoatEvent, type BoatState, type Input, newBoat, step,
} from "./boatEngine";

/**
 * The river, drawn on a canvas sixty times a second from `boatEngine`. Every
 * shape is drawn in code: no pictures to load, nothing from the internet.
 * The figures a therapist reads (coins, time, the left/right split) are plain
 * text over it, large enough to read from beside the treadmill.
 */
/** How often the running score goes to the server when nothing is won or hit. */
const SCORE_EVERY_MS = 5000;

export function BalanceBoat({ config, input, sound, onFinished, onScore, resume }: {
  config: BoatConfig;
  /** The score already won, when the screen was reloaded mid-game. Read once. */
  resume?: { coins: number; rocks: number; played_s: number };
  /** Called on every coin or rock, and every few seconds: the server keeps the score. */
  onScore?: (state: BoatState) => void;
  /** The latest steering input; read every frame, so a ref rather than a prop that re-renders. */
  input: React.MutableRefObject<SteerInput>;
  sound: boolean;
  onFinished: (state: BoatState) => void;
}) {
  const wrap = useRef<HTMLDivElement>(null);
  const canvas = useRef<HTMLCanvasElement>(null);
  const game = useRef<BoatState>({
    ...newBoat(config),
    coins: resume?.coins ?? 0,
    rocks: resume?.rocks ?? 0,
    played: Math.min(resume?.played_s ?? 0, config.durationS),
  });
  const soundOn = useRef(sound);
  soundOn.current = sound;
  const finished = useRef(onFinished);
  finished.current = onFinished;
  const scored = useRef(onScore);
  scored.current = onScore;
  const [hud, setHud] = useState(() => hudOf(game.current, input.current));

  useEffect(() => {
    let frame = 0;
    let last = performance.now();
    let lastHud = 0;
    let lastScore = performance.now();
    let reported = false;
    const audio = new Chimes();
    const tick = (now: number) => {
      const dt = (now - last) / 1000;
      last = now;
      const s = game.current;
      const events = step(s, input.current, dt, config);
      if (soundOn.current) audio.play(events);
      if (!s.finished && (events.length > 0 || now - lastScore > SCORE_EVERY_MS)) {
        lastScore = now;
        scored.current?.(s);
      }
      draw(canvas.current, s, config);
      if (now - lastHud > 150) {
        lastHud = now;
        setHud(hudOf(s, input.current));
      }
      if (s.finished && !reported) {
        reported = true;
        setHud(hudOf(s, input.current));
        finished.current(s);
      }
      frame = requestAnimationFrame(tick);
    };
    frame = requestAnimationFrame(tick);
    return () => { cancelAnimationFrame(frame); audio.close(); };
  }, [config, input]);

  // The canvas matches its box, in device pixels, whatever the screen.
  useEffect(() => {
    const el = wrap.current;
    const c = canvas.current;
    if (!el || !c) return;
    const fit = () => {
      const dpr = window.devicePixelRatio || 1;
      c.width = Math.max(1, Math.round(el.clientWidth * dpr));
      c.height = Math.max(1, Math.round(el.clientHeight * dpr));
    };
    fit();
    const ro = new ResizeObserver(fit);
    ro.observe(el);
    return () => ro.disconnect();
  }, []);

  const left = hud.share === null ? null : Math.round((1 - hud.share) * 100);
  const lo = (config.targetRight - config.band) * 100;
  const hi = (config.targetRight + config.band) * 100;
  return (
    <div className="boat" ref={wrap}>
      <canvas ref={canvas} className="boat-canvas" aria-label="Balance boat river" />
      <div className="boat-hud-top">
        <div className="boat-stat"><span>Coins</span><strong data-testid="boat-coins">{hud.coins}</strong></div>
        <div className="boat-stat right">
          <span>Time left</span>
          <strong className="mono">{clock(config.durationS - hud.played)}</strong>
        </div>
      </div>
      {hud.paused && (
        <div className="boat-paused" role="status">
          {hud.paused === "empty" && "Paused: nobody on the deck"}
          {hud.paused === "board" && "Paused: the load-cell board is slow. Replug the board."}
          {hud.paused === "disconnected" && "Paused: no connection to the console"}
        </div>
      )}
      <div className="boat-balance" aria-label="Left and right weight">
        <div className="boat-split">
          <span>Left <strong>{left === null ? "—" : `${left} %`}</strong></span>
          <span className={hud.inBand ? "ok" : "off"}>{hud.inBand ? "Level" : hud.share === null ? "" : "Tipping"}</span>
          <span>Right <strong>{left === null ? "—" : `${100 - left} %`}</strong></span>
        </div>
        <div className="boat-bar">
          <span className="zone" style={{ left: `${lo}%`, width: `${hi - lo}%` }} />
          {hud.share !== null && <span className="mark" style={{ left: `${hud.share * 100}%` }} />}
        </div>
      </div>
    </div>
  );
}

interface Hud {
  coins: number;
  played: number;
  paused: BoatState["paused"];
  share: number | null;
  inBand: boolean;
}

function hudOf(s: BoatState, input: SteerInput): Hud {
  return { coins: s.coins, played: s.played, paused: s.paused, share: input.shareRight,
           inBand: input.inBand };
}

/** The engine's input, plus whether the console counts the split as level. */
export type SteerInput = Input & { inBand: boolean };

function clock(seconds: number): string {
  const s = Math.max(0, Math.ceil(seconds));
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
}

/** The steering input from the console's game feed. */
export function inputFrom(live: GameLive | null, beltKph: number | null, boardOk: boolean,
                          connected: boolean): SteerInput {
  return {
    shareRight: live?.share_right ?? null,
    state: live?.state ?? "empty",
    beltKph,
    boardOk,
    connected,
    inBand: live?.in_band ?? false,
  };
}

// ---- drawing -------------------------------------------------------------------

const GRASS = "#13301f";
const GRASS_STRIPE = "#183b27";
const WATER_TOP = "#0b3550";
const WATER_BOTTOM = "#0d5a80";

function draw(c: HTMLCanvasElement | null, s: BoatState, config: BoatConfig): void {
  const ctx = c?.getContext("2d");
  if (!c || !ctx) return;
  const W = c.width;
  const H = c.height;
  const pxPerM = H / 8;
  const riverHalf = W * 0.28;
  const mid = W / 2;
  const boatY = H * 0.74;
  const scroll = s.distance * pxPerM;
  const toX = (x: number) => mid + x * riverHalf;
  const toY = (y: number) => boatY - (y - s.distance) * pxPerM;

  // Banks, with stripes that move so the patient sees the river flowing.
  ctx.fillStyle = GRASS;
  ctx.fillRect(0, 0, W, H);
  ctx.fillStyle = GRASS_STRIPE;
  const stripe = pxPerM * 0.8;
  for (let y = (scroll % (stripe * 2)) - stripe * 2; y < H; y += stripe * 2) {
    ctx.fillRect(0, y, mid - riverHalf * 1.08, stripe);
    ctx.fillRect(mid + riverHalf * 1.08, y, W, stripe);
  }

  // The water, and its sandy edges.
  ctx.fillStyle = "#3a3324";
  ctx.fillRect(mid - riverHalf * 1.08, 0, riverHalf * 2.16, H);
  const water = ctx.createLinearGradient(0, 0, 0, H);
  water.addColorStop(0, WATER_TOP);
  water.addColorStop(1, WATER_BOTTOM);
  ctx.fillStyle = water;
  ctx.fillRect(mid - riverHalf, 0, riverHalf * 2, H);

  // The level lane: where the coins are when both legs share the weight.
  ctx.fillStyle = "rgba(25, 229, 165, 0.07)";
  ctx.fillRect(toX(-0.2), 0, riverHalf * 0.4, H);

  // Ripples drifting down.
  ctx.strokeStyle = "rgba(255,255,255,0.10)";
  ctx.lineWidth = Math.max(2, W / 640);
  const gap = pxPerM * 0.9;
  for (let y = (scroll % gap) - gap; y < H; y += gap) {
    for (const x of [-0.75, -0.3, 0.15, 0.6]) {
      const wobble = Math.sin((y + x * 300) / 90) * riverHalf * 0.04;
      ctx.beginPath();
      ctx.moveTo(toX(x) + wobble, y);
      ctx.lineTo(toX(x) + wobble + riverHalf * 0.14, y);
      ctx.stroke();
    }
  }

  // Rocks and coins.
  const unit = Math.min(W, H) / 1080;
  for (const it of s.items) {
    if (it.done) continue;
    const x = toX(it.x);
    const y = toY(it.y);
    if (y < -60 || y > H + 60) continue;
    if (it.kind === "rock") {
      ctx.fillStyle = "#56616c";
      ctx.beginPath();
      ctx.ellipse(x, y, 48 * unit, 34 * unit, 0, 0, Math.PI * 2);
      ctx.fill();
      ctx.fillStyle = "#7a8794";
      ctx.beginPath();
      ctx.ellipse(x - 10 * unit, y - 9 * unit, 26 * unit, 16 * unit, 0, 0, Math.PI * 2);
      ctx.fill();
    } else {
      ctx.fillStyle = "#c8901c";
      ctx.beginPath();
      ctx.arc(x, y, 24 * unit, 0, Math.PI * 2);
      ctx.fill();
      ctx.fillStyle = "#f5c542";
      ctx.beginPath();
      ctx.arc(x, y, 19 * unit, 0, Math.PI * 2);
      ctx.fill();
      ctx.strokeStyle = "#c8901c";
      ctx.lineWidth = 3 * unit;
      ctx.beginPath();
      ctx.arc(x, y, 11 * unit, 0, Math.PI * 2);
      ctx.stroke();
    }
  }

  // The boat: tips with the lean, and flashes red after a rock.
  const half = BOAT_HALF_WIDTH * riverHalf;
  ctx.save();
  ctx.translate(toX(s.boatX), boatY);
  ctx.rotate(s.lean * 0.35);
  ctx.fillStyle = "rgba(0,0,0,0.25)";
  ctx.beginPath();
  ctx.ellipse(6 * unit, 10 * unit, half * 1.05, half * 0.55, 0, 0, Math.PI * 2);
  ctx.fill();
  ctx.fillStyle = s.bump > 0 ? "#e05a4f" : "#e8f0f7";
  ctx.beginPath();
  ctx.moveTo(-half, -half * 0.25);
  ctx.lineTo(half, -half * 0.25);
  ctx.lineTo(half * 0.7, half * 0.35);
  ctx.lineTo(-half * 0.7, half * 0.35);
  ctx.closePath();
  ctx.fill();
  ctx.fillStyle = "#8a5a2b";
  ctx.fillRect(-3 * unit, -half * 1.6, 6 * unit, half * 1.4);
  ctx.fillStyle = config.level === 3 ? "#f5b041" : "#19e5a5";
  ctx.beginPath();
  ctx.moveTo(4 * unit, -half * 1.55);
  ctx.lineTo(half * 0.85, -half * 0.4);
  ctx.lineTo(4 * unit, -half * 0.4);
  ctx.closePath();
  ctx.fill();
  ctx.restore();
}

// ---- sound -----------------------------------------------------------------------

/** A soft chime for a coin and a low knock for a rock, made in code. */
class Chimes {
  private ctx: AudioContext | null = null;

  play(events: BoatEvent[]): void {
    if (!events.length) return;
    try {
      this.ctx ??= new AudioContext();
    } catch {
      return;          // no audio device: the game plays on silently
    }
    for (const e of events) {
      const ctx = this.ctx;
      const osc = ctx.createOscillator();
      const gain = ctx.createGain();
      const t = ctx.currentTime;
      if (e.kind === "coin") {
        osc.type = "sine";
        osc.frequency.setValueAtTime(880, t);
        osc.frequency.exponentialRampToValueAtTime(1320, t + 0.08);
        gain.gain.setValueAtTime(0.12, t);
      } else {
        osc.type = "triangle";
        osc.frequency.setValueAtTime(150, t);
        osc.frequency.exponentialRampToValueAtTime(70, t + 0.2);
        gain.gain.setValueAtTime(0.2, t);
      }
      gain.gain.exponentialRampToValueAtTime(0.001, t + 0.3);
      osc.connect(gain).connect(ctx.destination);
      osc.start(t);
      osc.stop(t + 0.3);
    }
  }

  close(): void {
    void this.ctx?.close().catch(() => undefined);
    this.ctx = null;
  }
}
