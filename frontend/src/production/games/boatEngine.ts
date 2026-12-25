/**
 * Balance boat, the game itself: pure and deterministic, so it is tested
 * without a browser and the canvas only draws what this says.
 *
 * The river runs up the screen. The boat sits near the bottom; coins and rocks
 * come toward it at the belt's speed. Where the boat goes across the river is
 * the patient's left/right weight share against the target:
 *
 * - Within the band (level), the boat is "level": it eases back to the middle
 *   of the river, where the coins are.
 * - Outside it, the boat tips and drifts toward the heavier side, faster the
 *   further off the share is, toward the rocks by the banks.
 *
 * Nothing ends the game early. A rock bumps the boat back toward the middle
 * and costs a coin. The clock only runs while someone is on the deck, the board
 * is delivering, and the screen is connected.
 */

export interface BoatConfig {
  level: 1 | 2 | 3;
  targetRight: number;
  /** ± share that still counts as level. */
  band: number;
  durationS: number;
}

export interface Input {
  shareRight: number | null;
  state: "walking" | "standing" | "empty";
  beltKph: number | null;
  boardOk: boolean;
  connected: boolean;
}

export type PauseReason = "empty" | "board" | "disconnected";

export interface Item {
  id: number;
  kind: "coin" | "rock";
  /** Across the river: -1 left bank, 0 middle, +1 right bank. */
  x: number;
  /** Along the river, in metres. */
  y: number;
  done: boolean;
}

export interface BoatState {
  /** Seconds played (paused time not counted). */
  played: number;
  /** How far the boat has come down the river, metres. */
  distance: number;
  boatX: number;
  /** -1 (tipped hard left) .. +1 (hard right); 0 is level. */
  lean: number;
  coins: number;
  rocks: number;
  items: Item[];
  paused: PauseReason | null;
  finished: boolean;
  /** Seconds left of the bump after hitting a rock. */
  bump: number;
  /** How far ahead the river has been laid out, metres. */
  laidTo: number;
  nextId: number;
  seed: number;
}

export type BoatEvent = { kind: "coin" | "rock"; id: number };

/** River speed with the belt stopped: still moving, for standing practice. */
export const STANDING_SPEED_M_S = 0.4;
/** Across-river speed at full lean, river widths a second. */
export const DRIFT_PER_S = 0.55;
/** How fast a level boat returns to the middle (per second). */
export const RECENTRE_PER_S = 1.4;
/**
 * Share off the target that makes a full lean. Counted from the target, not the
 * band's edge: in the simulator, counting from the edge left a clear 42 / 58
 * walk drifting 7 cm a second, too gentle for anyone to notice and correct.
 */
export const FULL_LEAN_SHARE = 0.12;
/** Half the boat's width, as a fraction of the river's half-width. */
export const BOAT_HALF_WIDTH = 0.16;
/** The boat's reach along the river, metres. */
export const BOAT_REACH_M = 0.35;
export const BANK_LIMIT = 0.9;
/** River laid out this far ahead of the boat. */
const LOOKAHEAD_M = 14;
const BUMP_S = 0.6;

/** A small seeded random generator (mulberry32): the same level plays the same river. */
export function random(seed: number): [number, number] {
  let t = (seed + 0x6d2b79f5) | 0;
  t = Math.imul(t ^ (t >>> 15), t | 1);
  t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
  const value = ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  return [value, (seed + 0x6d2b79f5) | 0];
}

export function newBoat(config: BoatConfig): BoatState {
  const s: BoatState = {
    played: 0, distance: 0, boatX: 0, lean: 0, coins: 0, rocks: 0, items: [],
    paused: null, finished: false, bump: 0, laidTo: 3, nextId: 1, seed: 1000 + config.level,
  };
  layRiver(s, config);
  return s;
}

/** Puts coins and rocks on the river ahead, in 3 m stretches. */
function layRiver(s: BoatState, config: BoatConfig): void {
  while (s.laidTo < s.distance + LOOKAHEAD_M) {
    const y0 = s.laidTo;
    let r: number;
    [r, s.seed] = random(s.seed);
    // Coins: three in a row. In the middle, or (level 3, one stretch in three) off to a side.
    let coinX = 0;
    if (config.level === 3 && r < 0.34) {
      let side: number;
      [side, s.seed] = random(s.seed);
      coinX = side < 0.5 ? -0.42 : 0.42;
    }
    for (let i = 0; i < 3; i++) {
      s.items.push({ id: s.nextId++, kind: "coin", x: coinX, y: y0 + 0.6 + i * 0.55, done: false });
    }
    // A rock near one bank, alternating at random.
    let rr: number;
    [rr, s.seed] = random(s.seed);
    s.items.push({ id: s.nextId++, kind: "rock", x: rr < 0.5 ? -0.72 : 0.72, y: y0 + 2.6, done: false });
    // From level 2, sometimes a second rock nearer the middle.
    if (config.level >= 2) {
      let r2: number;
      [r2, s.seed] = random(s.seed);
      if (r2 < 0.3) {
        s.items.push({ id: s.nextId++, kind: "rock", x: r2 < 0.15 ? -0.5 : 0.5, y: y0 + 1.4, done: false });
      }
    }
    s.laidTo += 3;
  }
  // Forget what is well behind the boat.
  s.items = s.items.filter((it) => it.y > s.distance - 2);
}

/** How far the boat tips for a share: 0 inside the band, up to ±1 outside it. */
export function leanFor(shareRight: number, config: BoatConfig): number {
  const off = shareRight - config.targetRight;
  if (Math.abs(off) <= config.band) return 0;
  return Math.sign(off) * Math.min(1, Math.abs(off) / FULL_LEAN_SHARE);
}

export function pauseFor(input: Input): PauseReason | null {
  if (!input.connected) return "disconnected";
  if (!input.boardOk) return "board";
  if (input.state === "empty" || input.shareRight === null) return "empty";
  return null;
}

/** Advances the game by dt seconds. Mutates and returns the state, and what happened. */
export function step(s: BoatState, input: Input, dt: number, config: BoatConfig): BoatEvent[] {
  const events: BoatEvent[] = [];
  if (s.finished) return events;
  s.paused = pauseFor(input);
  if (s.paused || dt <= 0) return events;
  dt = Math.min(dt, 0.25);         // a stalled tab must not teleport the boat

  s.played = Math.min(config.durationS, s.played + dt);
  const speed = input.beltKph && input.beltKph > 0 ? input.beltKph / 3.6 : STANDING_SPEED_M_S;
  s.distance += speed * dt;

  const target = leanFor(input.shareRight as number, config);
  // The boat tips over a quarter of a second rather than snapping.
  s.lean += (target - s.lean) * Math.min(1, dt / 0.25);
  if (s.bump > 0) {
    s.bump = Math.max(0, s.bump - dt);
    s.boatX -= Math.sign(s.boatX) * 0.9 * dt;     // pushed back toward the middle
  } else if (target === 0) {
    s.boatX -= s.boatX * Math.min(1, RECENTRE_PER_S * dt);
  } else {
    s.boatX += s.lean * DRIFT_PER_S * dt;
  }
  s.boatX = Math.max(-BANK_LIMIT, Math.min(BANK_LIMIT, s.boatX));

  for (const it of s.items) {
    if (it.done || Math.abs(it.y - s.distance) > BOAT_REACH_M) continue;
    const reach = it.kind === "coin" ? BOAT_HALF_WIDTH + 0.06 : BOAT_HALF_WIDTH + 0.1;
    if (Math.abs(it.x - s.boatX) > reach) continue;
    it.done = true;
    if (it.kind === "coin") {
      s.coins += 1;
    } else {
      s.rocks += 1;
      s.coins = Math.max(0, s.coins - 1);
      s.bump = BUMP_S;
    }
    events.push({ kind: it.kind, id: it.id });
  }
  layRiver(s, config);
  if (s.played >= config.durationS) s.finished = true;
  return events;
}
