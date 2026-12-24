import { useEffect, useRef, useState } from "react";
import {
  CATCH_FROM_Y, CATCH_RADIUS, type StarConfig, type StarEvent, type StarInput, type StarState,
  meanReach, newStars, stepStars,
} from "./starEngine";

/**
 * Star reach, drawn on a canvas sixty times a second from `starEngine`. A night
 * sky scrolling down, stars falling from the top, and a glowing catcher at the
 * bottom that moves with the patient's weight. Drawn in code: nothing to load.
 *
 * The words a patient needs are large and few: where to go next, and how many
 * stars so far. The per-side tally is for the therapist.
 */
const SCORE_EVERY_MS = 5000;

export function StarReach({ config, input, sound, onFinished, onScore, resume }: {
  config: StarConfig;
  /** The latest input; read every frame, so a ref rather than a prop. */
  input: React.MutableRefObject<StarInput>;
  sound: boolean;
  onFinished: (state: StarState) => void;
  onScore?: (state: StarState) => void;
  /** Time already played, when the screen was reloaded mid-game. Read once. */
  resume?: { played_s: number };
}) {
  const wrap = useRef<HTMLDivElement>(null);
  const canvas = useRef<HTMLCanvasElement>(null);
  const game = useRef<StarState>({
    ...newStars(config),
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
    const audio = new Bells();
    const tick = (now: number) => {
      const dt = (now - last) / 1000;
      last = now;
      const s = game.current;
      const events = stepStars(s, input.current, dt, config);
      if (soundOn.current) audio.play(events);
      const scoring = events.some((e) => e.kind !== "appeared");
      if (!s.finished && (scoring || now - lastScore > SCORE_EVERY_MS)) {
        lastScore = now;
        scored.current?.(s);
      }
      draw(canvas.current, s, now / 1000);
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

  const right = hud.share === null ? null : Math.round(hud.share * 100);
  const lt = meanReach(hud.left);
  const rt = meanReach(hud.right);
  return (
    <div className="boat star" ref={wrap}>
      <canvas ref={canvas} className="boat-canvas" aria-label="Star reach sky" />
      <div className="boat-hud-top">
        <div className="boat-stat"><span>Stars</span><strong data-testid="star-count">{hud.left.caught + hud.right.caught}</strong></div>
        <div className="star-prompt" role="status">{hud.prompt}</div>
        <div className="boat-stat right">
          <span>Time left</span>
          <strong className="mono">{clock(config.durationS - hud.played)}</strong>
        </div>
      </div>
      {hud.paused && (
        <div className="boat-paused" role="status">
          {hud.paused === "empty" && "Paused: nobody standing on the deck"}
          {hud.paused === "belt" && "Paused: stop the belt. Star reach is played standing still."}
          {hud.paused === "board" && "Paused: the load-cell board is slow. Replug the board."}
          {hud.paused === "disconnected" && "Paused: no connection to the console"}
        </div>
      )}
      <div className="boat-balance star-tally" aria-label="Stars and times per side">
        <div>
          <span className="muted">Left leg</span>
          <strong>{hud.left.caught}</strong>
          <small className="muted">{lt == null ? "" : `${lt.toFixed(1)} s to reach`}{hud.left.missed ? ` · ${hud.left.missed} missed` : ""}</small>
        </div>
        <div className="star-split">
          <span>L <strong>{right === null ? "—" : `${100 - right} %`}</strong></span>
          <span>R <strong>{right === null ? "—" : `${right} %`}</strong></span>
        </div>
        <div className="r">
          <span className="muted">Right leg</span>
          <strong>{hud.right.caught}</strong>
          <small className="muted">{rt == null ? "" : `${rt.toFixed(1)} s to reach`}{hud.right.missed ? ` · ${hud.right.missed} missed` : ""}</small>
        </div>
      </div>
    </div>
  );
}

interface Hud {
  played: number;
  paused: StarState["paused"];
  share: number | null;
  left: StarState["left"];
  right: StarState["right"];
  prompt: string;
}

function hudOf(s: StarState, input: StarInput): Hud {
  let prompt = "Stand even…";
  if (s.flash?.kind === "caught") prompt = "Caught it!";
  else if (s.flash?.kind === "missed") prompt = "Missed: the next one…";
  else if (s.star) prompt = `Catch it with your ${s.star.side} leg`;
  return { played: s.played, paused: s.paused, share: input.shareRight,
           left: { ...s.left }, right: { ...s.right }, prompt };
}

function clock(seconds: number): string {
  const s = Math.max(0, Math.ceil(seconds));
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
}

// ---- drawing -------------------------------------------------------------------

const ACCENT = "#19e5a5";
const GOLD = "#ffd166";

/** A fixed scatter of background stars, the same every frame. */
const SKY = Array.from({ length: 90 }, (_, i) => {
  const a = Math.sin(i * 12.9898) * 43758.5453;
  const b = Math.sin(i * 78.233) * 12345.6789;
  return { x: a - Math.floor(a), y: b - Math.floor(b), r: 0.6 + ((i * 7) % 5) * 0.3, p: i * 0.7 };
});

function starPath(ctx: CanvasRenderingContext2D, cx: number, cy: number, outer: number, inner: number) {
  ctx.beginPath();
  for (let i = 0; i < 10; i++) {
    const r = i % 2 === 0 ? outer : inner;
    const a = -Math.PI / 2 + (i * Math.PI) / 5;
    ctx.lineTo(cx + r * Math.cos(a), cy + r * Math.sin(a));
  }
  ctx.closePath();
}

/** A basket-like catcher: a curved bowl with a glow, centred on (cx, cy). */
function catcherPath(ctx: CanvasRenderingContext2D, cx: number, cy: number, half: number, depth: number) {
  ctx.beginPath();
  ctx.moveTo(cx - half, cy - depth * 0.35);
  ctx.quadraticCurveTo(cx - half * 0.9, cy + depth, cx, cy + depth);
  ctx.quadraticCurveTo(cx + half * 0.9, cy + depth, cx + half, cy - depth * 0.35);
  ctx.lineTo(cx + half * 0.78, cy - depth * 0.35);
  ctx.quadraticCurveTo(cx + half * 0.7, cy + depth * 0.6, cx, cy + depth * 0.6);
  ctx.quadraticCurveTo(cx - half * 0.7, cy + depth * 0.6, cx - half * 0.78, cy - depth * 0.35);
  ctx.closePath();
}

function draw(c: HTMLCanvasElement | null, s: StarState, time: number): void {
  const ctx = c?.getContext("2d");
  if (!c || !ctx) return;
  const w = c.width;
  const h = c.height;
  const sky = ctx.createLinearGradient(0, 0, 0, h);
  sky.addColorStop(0, "#070b1d");
  sky.addColorStop(1, "#14244a");
  ctx.fillStyle = sky;
  ctx.fillRect(0, 0, w, h);

  // The sky scrolls down past the patient: three layers at different speeds.
  for (const p of SKY) {
    const depth = 0.5 + (p.r - 0.6) / 1.2;          // bigger stars nearer, so faster
    const y = ((p.y + s.scroll * depth) % 1) * h;
    ctx.globalAlpha = 0.3 + 0.35 * Math.sin(time * 1.3 + p.p);
    ctx.fillStyle = "#ffffff";
    ctx.beginPath();
    ctx.arc(p.x * w, y, p.r * (w / 1200), 0, Math.PI * 2);
    ctx.fill();
  }
  ctx.globalAlpha = 1;

  const half = w * 0.42;               // -1 .. +1 across the screen
  const cx = w / 2;
  const at = (x: number) => cx + x * half;
  const unit = Math.min(w, h * 1.6) / 1000;
  const top = h * 0.12;                // where stars appear
  const floor = h * 0.68;              // the catcher's line, above the tally
  const yAt = (y: number) => top + y * (floor - top);

  // Left and right, and the middle (even).
  ctx.fillStyle = "rgba(255,255,255,.4)";
  ctx.font = `600 ${24 * unit}px system-ui, sans-serif`;
  ctx.textAlign = "center";
  // Beside the catcher, not below it: the tally box sits under the floor line.
  ctx.textAlign = "left";
  ctx.fillText("LEFT", at(-1), floor - 18 * unit);
  ctx.textAlign = "right";
  ctx.fillText("RIGHT", at(1), floor - 18 * unit);
  ctx.textAlign = "center";
  ctx.strokeStyle = "rgba(255,255,255,.14)";
  ctx.lineWidth = 4 * unit;
  ctx.lineCap = "round";
  ctx.beginPath();
  ctx.moveTo(at(-1), floor + 8 * unit);
  ctx.lineTo(at(1), floor + 8 * unit);
  ctx.stroke();
  ctx.strokeStyle = "rgba(25,229,165,.5)";
  ctx.beginPath();
  ctx.moveTo(cx, floor - 4 * unit);
  ctx.lineTo(cx, floor + 20 * unit);
  ctx.stroke();

  // The falling star, with a faint trail and a glow on its lane where it will land.
  if (s.star) {
    const sx = at(s.star.x);
    const sy = yAt(s.star.y);
    const lane = ctx.createLinearGradient(0, top, 0, floor);
    lane.addColorStop(0, "rgba(255,209,102,0)");
    lane.addColorStop(1, "rgba(255,209,102,.12)");
    ctx.fillStyle = lane;
    ctx.fillRect(sx - CATCH_RADIUS * half, top, CATCH_RADIUS * half * 2, floor - top + 30 * unit);
    const trail = ctx.createLinearGradient(0, sy - 120 * unit, 0, sy);
    trail.addColorStop(0, "rgba(255,209,102,0)");
    trail.addColorStop(1, "rgba(255,209,102,.55)");
    ctx.strokeStyle = trail;
    ctx.lineWidth = 10 * unit;
    ctx.beginPath();
    ctx.moveTo(sx, Math.max(top, sy - 120 * unit));
    ctx.lineTo(sx, sy);
    ctx.stroke();
    const spin = time * 1.5;
    ctx.save();
    ctx.translate(sx, sy);
    ctx.rotate(spin);
    ctx.shadowColor = GOLD;
    ctx.shadowBlur = 30 * unit;
    ctx.fillStyle = GOLD;
    starPath(ctx, 0, 0, 44 * unit, 19 * unit);
    ctx.fill();
    ctx.restore();
    // Where it can be caught: the last part of the fall.
    if (s.star.y >= CATCH_FROM_Y - 0.15) {
      ctx.globalAlpha = 0.5;
      ctx.strokeStyle = GOLD;
      ctx.lineWidth = 3 * unit;
      ctx.setLineDash([8 * unit, 8 * unit]);
      ctx.beginPath();
      ctx.arc(sx, floor + 10 * unit, CATCH_RADIUS * half * 0.7, Math.PI, 0);
      ctx.stroke();
      ctx.setLineDash([]);
      ctx.globalAlpha = 1;
    }
  }

  // A caught star bursts into sparks; a missed one drops away and fades.
  if (s.flash) {
    const k = s.flash.age / 1.2;
    const fx = at(s.flash.x);
    ctx.globalAlpha = Math.max(0, 1 - k);
    if (s.flash.kind === "caught") {
      ctx.fillStyle = GOLD;
      for (let i = 0; i < 10; i++) {
        const a = (i / 10) * Math.PI * 2;
        const r = k * 140 * unit;
        starPath(ctx, fx + Math.cos(a) * r, floor - Math.sin(a) * r * 0.8, 12 * unit, 5 * unit);
        ctx.fill();
      }
    } else {
      ctx.fillStyle = "rgba(255,209,102,.5)";
      starPath(ctx, fx, floor + k * 160 * unit, 30 * unit, 13 * unit);
      ctx.fill();
    }
    ctx.globalAlpha = 1;
  }

  // The catcher: follows the patient's weight.
  const kx = at(s.catcherX);
  const kHalf = CATCH_RADIUS * half;
  ctx.shadowColor = ACCENT;
  ctx.shadowBlur = 30 * unit;
  ctx.fillStyle = s.paused ? "rgba(200,200,200,.55)" : ACCENT;
  catcherPath(ctx, kx, floor, kHalf, 34 * unit);
  ctx.fill();
  ctx.shadowBlur = 0;
}

/** Two notes, made on the spot: a bright chime for a star caught, a soft low one for a miss. */
class Bells {
  private ctx: AudioContext | null = null;

  play(events: StarEvent[]): void {
    for (const e of events) {
      if (e.kind === "appeared") continue;
      if (!this.ctx) {
        try { this.ctx = new AudioContext(); } catch { return; }
      }
      const ctx = this.ctx;
      const t = ctx.currentTime;
      const notes = e.kind === "caught" ? [988, 1319] : [220];
      notes.forEach((f, i) => {
        const osc = ctx.createOscillator();
        const gain = ctx.createGain();
        osc.type = e.kind === "caught" ? "sine" : "triangle";
        osc.frequency.setValueAtTime(f, t + i * 0.09);
        gain.gain.setValueAtTime(0.0001, t + i * 0.09);
        gain.gain.exponentialRampToValueAtTime(0.14, t + i * 0.09 + 0.01);
        gain.gain.exponentialRampToValueAtTime(0.001, t + i * 0.09 + 0.35);
        osc.connect(gain).connect(ctx.destination);
        osc.start(t + i * 0.09);
        osc.stop(t + i * 0.09 + 0.4);
      });
    }
  }

  close(): void {
    void this.ctx?.close().catch(() => undefined);
    this.ctx = null;
  }
}
