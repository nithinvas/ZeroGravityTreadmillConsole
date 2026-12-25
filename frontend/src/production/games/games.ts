/** The games this console can play, and the settings a game session starts with. */

export interface GameInfo {
  id: "balance-boat" | "star-reach";
  name: string;
  /** One line on what it trains. */
  what: string;
  /** How the patient plays it. */
  how: string;
  /** Played standing still with the belt stopped. */
  standing?: boolean;
}

export const GAMES: GameInfo[] = [
  {
    id: "balance-boat",
    name: "Balance boat",
    what: "Even weight bearing: the boat sails straight while both legs carry their share.",
    how: "Walk or stand on the deck. Leaning on one leg tips the boat toward that bank; "
      + "even weight keeps it in the middle, where the coins are.",
  },
  {
    id: "star-reach",
    name: "Star reach",
    what: "Standing weight shifts: catching falling stars by moving the weight onto each leg on purpose.",
    how: "Stand still with the belt stopped. Stars fall from the top, to the left or the right: "
      + "shift onto that leg so the catcher at the bottom is under the star when it lands.",
    standing: true,
  },
];

export interface GameSettings {
  game: GameInfo["id"];
  level: 1 | 2 | 3;
  durationS: number;
  /** Share of the weight the right leg should carry, 0.2-0.8; 0.5 is even. */
  targetRight: number;
}

export const DEFAULT_GAME: GameSettings = { game: "balance-boat", level: 1, durationS: 180, targetRight: 0.5 };

export const DURATIONS_S = [120, 180, 300];

export const LEVELS: { level: GameSettings["level"]; name: string; what: string }[] = [
  { level: 1, name: "Level 1", what: "Wide band: ±6 % still counts as level." },
  { level: 2, name: "Level 2", what: "Narrower band: ±4 %." },
  { level: 3, name: "Level 3", what: "±4 %, and some coins sit off the middle: shift on purpose, then back." },
];

export const STAR_LEVELS: typeof LEVELS = [
  { level: 1, name: "Level 1", what: "Stars fall 40 % of the way to each side, taking 5 s to land." },
  { level: 2, name: "Level 2", what: "Stars 55–65 % of the way; 4 s to land." },
  { level: 3, name: "Level 3", what: "Stars from 45 % to 85 % of the way; 3 s to land." },
];

export function levelsFor(game: GameInfo["id"]): typeof LEVELS {
  return game === "star-reach" ? STAR_LEVELS : LEVELS;
}

export function isStanding(game: string | null | undefined): boolean {
  return !!GAMES.find((g) => g.id === game)?.standing;
}

export function gameName(id: string | null | undefined): string | null {
  return GAMES.find((g) => g.id === id)?.name ?? null;
}

/** "50 / 50", as left / right percentages, from the share on the right. */
export function splitText(targetRight: number): string {
  const right = Math.round(targetRight * 100);
  return `${100 - right} / ${right}`;
}
