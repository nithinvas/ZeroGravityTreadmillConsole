/**
 * Star reach, the standing game: pure and deterministic, so it is tested
 * without a browser and the canvas only draws what this says.
 *
 * The patient stands still with the belt stopped. The night sky scrolls down
 * past them and stars fall from the top, each in a lane to the left or the
 * right. At the bottom is a catcher that moves with their weight: in the middle
 * when it is even, out to the side as they shift onto that leg (all the way
 * out at their comfortable lean, once their reach is taken). Shift onto the
 * star's leg so the catcher is under it when it lands, and it is caught.
 *
 * Every star records which side it fell on and how long the shift took (from
 * the star appearing to the catcher reaching its lane), so the report shows
 * whether one side is slower or harder to reach than the other.
 *
 * The clock and the stars only move while someone stands on a stopped belt,
 * the board is delivering and the screen is connected. Nothing ends the game
 * early.
 */

export interface StarConfig {
  level: 1 | 2 | 3;
  durationS: number;
}

export interface StarInput {
  /** Share of the weight on the right, 0-1 (0.5 even); null with nobody on. */
  shareRight: number | null;
  state: "walking" | "standing" | "empty";
  beltKph: number | null;
  boardOk: boolean;
  connected: boolean;
}

export type StarPause = "empty" | "belt" | "board" | "disconnected";

export interface Star {
  side: "left" | "right";
  /** Across the screen: -1 the left edge, 0 the middle, +1 the right edge. */
  x: number;
  /** Down the screen: 0 the top, 1 the catcher. */
  y: number;
  /** Seconds since it appeared. */
  age: number;
  /** Seconds until the catcher first reached its lane; null until then. */
  reachedAt: number | null;
}

export interface SideTally {
  caught: number;
  missed: number;
  /** Sum of the times to reach caught stars, s: the mean is this / caught. */
  reachTotalS: number;
}

export interface StarState {
  played: number;
  /** Where the catcher is: -1 .. +1. */
  catcherX: number;
  star: Star | null;
  /** Seconds until the next star appears. */
  nextIn: number;
  left: SideTally;
  right: SideTally;
  paused: StarPause | null;
  finished: boolean;
  /** The last star's outcome, for a moment on screen. */
  flash: { kind: "caught" | "missed"; side: "left" | "right"; x: number; age: number } | null;
  /** How far the sky has scrolled, in screen heights: only for drawing. */
  scroll: number;
  /** How many stars have appeared, and the side of the last one. */
  count: number;
  lastSide: "left" | "right" | null;
  seed: number;
}

export type StarEvent = { kind: "caught" | "missed" | "appeared"; side: "left" | "right" };

/** How near the star's lane the catcher must be, as a fraction of the half-width. */
export const CATCH_RADIUS = 0.14;
/** A star can be caught over the last part of its fall, from here to the catcher. */
export const CATCH_FROM_Y = 0.86;
/** The pause between one star landing and the next appearing. */
export const GAP_S = 0.9;
/** Belt faster than this is moving: the game waits for it to stop. */
export const BELT_MOVING_KPH = 0.2;
/** The sky scrolls this many screen heights a second. */
export const SKY_SPEED = 0.12;

/** Per level: where the lanes are (fraction of the reach) and how long a star takes to fall. */
export const LEVEL_RULES: Record<StarConfig["level"], { distances: number[]; fallS: number }> = {
  1: { distances: [0.4], fallS: 5.0 },
  2: { distances: [0.55, 0.65], fallS: 4.0 },
  3: { distances: [0.45, 0.6, 0.75, 0.85], fallS: 3.0 },
};

/** mulberry32, as in the boat: the same level plays the same stars. */
function random(seed: number): [number, number] {
  let t = (seed + 0x6d2b79f5) | 0;
  t = Math.imul(t ^ (t >>> 15), t | 1);
  t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
  return [((t ^ (t >>> 14)) >>> 0) / 4294967296, (seed + 0x6d2b79f5) | 0];
}

export function newStars(config: StarConfig): StarState {
  const tally = () => ({ caught: 0, missed: 0, reachTotalS: 0 });
  return {
    played: 0, catcherX: 0, star: null, nextIn: 1.5, left: tally(), right: tally(),
    paused: null, finished: false, flash: null, scroll: 0, count: 0, lastSide: null,
    seed: 2000 + config.level,
  };
}

/** The catcher's place for a share: the middle at 50 / 50, the edges at 0 and 1. */
export function catcherFor(shareRight: number): number {
  return Math.max(-1, Math.min(1, (shareRight - 0.5) * 2));
}

export function starPauseFor(input: StarInput): StarPause | null {
  if (!input.connected) return "disconnected";
  if (!input.boardOk) return "board";
  if (input.beltKph != null && input.beltKph > BELT_MOVING_KPH) return "belt";
  if (input.state === "empty" || input.shareRight === null) return "empty";
  return null;
}

/**
 * Every pair of stars is one left and one right, in a random order: both legs
 * get the same practice, never more than two in a row on one side, and the
 * patient cannot simply guess the next one.
 */
function nextStar(s: StarState, config: StarConfig): Star {
  let r: number;
  [r, s.seed] = random(s.seed);
  const side: Star["side"] = s.count % 2 === 1 && s.lastSide
    ? (s.lastSide === "left" ? "right" : "left")
    : (r < 0.5 ? "left" : "right");
  s.lastSide = side;
  const distances = LEVEL_RULES[config.level].distances;
  let d: number;
  [d, s.seed] = random(s.seed);
  const distance = distances[Math.floor(d * distances.length)];
  s.count += 1;
  return { side, x: side === "left" ? -distance : distance, y: 0, age: 0, reachedAt: null };
}

export function meanReach(t: SideTally): number | null {
  return t.caught ? t.reachTotalS / t.caught : null;
}

/** Advances the game by dt seconds. Mutates and returns the state, and what happened. */
export function stepStars(s: StarState, input: StarInput, dt: number, config: StarConfig): StarEvent[] {
  const events: StarEvent[] = [];
  if (s.finished) return events;
  s.paused = starPauseFor(input);
  if (s.paused || dt <= 0) return events;
  dt = Math.min(dt, 0.25);

  s.played = Math.min(config.durationS, s.played + dt);
  s.scroll += SKY_SPEED * dt;
  // The catcher follows the weight over a tenth of a second: steady, not laggy.
  s.catcherX += (catcherFor(input.shareRight as number) - s.catcherX) * Math.min(1, dt / 0.1);
  if (s.flash) {
    s.flash.age += dt;
    if (s.flash.age > 1.2) s.flash = null;
  }

  if (!s.star) {
    s.nextIn -= dt;
    if (s.nextIn <= 0) {
      s.star = nextStar(s, config);
      events.push({ kind: "appeared", side: s.star.side });
    }
  } else {
    const star = s.star;
    star.age += dt;
    star.y += dt / LEVEL_RULES[config.level].fallS;
    const under = Math.abs(s.catcherX - star.x) <= CATCH_RADIUS;
    if (under && star.reachedAt === null) star.reachedAt = star.age;
    const tally = star.side === "left" ? s.left : s.right;
    if (under && star.y >= CATCH_FROM_Y) {
      tally.caught += 1;
      tally.reachTotalS += star.reachedAt ?? star.age;
      s.flash = { kind: "caught", side: star.side, x: star.x, age: 0 };
      events.push({ kind: "caught", side: star.side });
      s.star = null;
      s.nextIn = GAP_S;
    } else if (star.y >= 1) {
      tally.missed += 1;
      s.flash = { kind: "missed", side: star.side, x: star.x, age: 0 };
      events.push({ kind: "missed", side: star.side });
      s.star = null;
      s.nextIn = GAP_S;
    }
  }
  if (s.played >= config.durationS) s.finished = true;
  return events;
}

/** The per-side figures the console saves with the game. */
export function starDetail(s: StarState): Record<string, number> {
  const out: Record<string, number> = {
    caught_left: s.left.caught, caught_right: s.right.caught,
    missed_left: s.left.missed, missed_right: s.right.missed,
  };
  const l = meanReach(s.left);
  const r = meanReach(s.right);
  if (l != null) out.reach_time_left_s = Math.round(l * 100) / 100;
  if (r != null) out.reach_time_right_s = Math.round(r * 100) / 100;
  return out;
}
