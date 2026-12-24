import { describe, expect, it } from "vitest";
import {
  LEVEL_RULES, type StarConfig, type StarInput, type StarState, newStars, starDetail, stepStars,
} from "./starEngine";

const config: StarConfig = { level: 1, durationS: 120 };
const standing = (shareRight: number | null, extra: Partial<StarInput> = {}): StarInput => ({
  shareRight, state: shareRight === null ? "empty" : "standing", beltKph: 0, boardOk: true, connected: true, ...extra,
});

function run(s: StarState, input: StarInput | (() => StarInput), seconds: number, c: StarConfig = config) {
  const events = [];
  for (let t = 0; t < seconds; t += 0.05) {
    events.push(...stepStars(s, typeof input === "function" ? input() : input, 0.05, c));
  }
  return events;
}

/** The share that puts the catcher under the falling star (even when there is none). */
const underStar = (s: StarState) => () => standing(s.star ? 0.5 + s.star.x / 2 : 0.5);

describe("star reach", () => {
  it("stars appear at the top and fall toward the catcher", () => {
    const s = newStars(config);
    const events = run(s, standing(0.5), 2);
    expect(events.map((e) => e.kind)).toEqual(["appeared"]);
    expect(Math.abs(s.star!.x)).toBeCloseTo(LEVEL_RULES[1].distances[0]);
    const y = s.star!.y;
    run(s, standing(0.5), 1);
    expect(s.star!.y).toBeGreaterThan(y);
  });

  it("shifting onto the star's leg puts the catcher under it, and catches it", () => {
    const s = newStars(config);
    run(s, standing(0.5), 1.6);                      // the star appears
    const side = s.star!.side;
    run(s, standing(0.5), 1.0);                      // a second's hesitation
    const events = run(s, underStar(s), LEVEL_RULES[1].fallS);
    expect(events.map((e) => e.kind)).toContain("caught");
    const tally = side === "left" ? s.left : s.right;
    expect(tally.caught).toBe(1);
    expect(tally.reachTotalS).toBeGreaterThan(0.9);
    expect(tally.reachTotalS).toBeLessThan(1.5);
  });

  it("a star that lands away from the catcher is missed", () => {
    const s = newStars(config);
    const events = run(s, standing(0.5), 1.5 + LEVEL_RULES[1].fallS + 0.2);
    expect(events.map((e) => e.kind)).toContain("missed");
    expect(s.left.missed + s.right.missed).toBe(1);
  });

  it("leaning early and staying there does not catch the star until it lands", () => {
    const s = newStars(config);
    run(s, standing(0.5), 1.6);
    const events = run(s, underStar(s), LEVEL_RULES[1].fallS * 0.5);
    expect(events.map((e) => e.kind)).not.toContain("caught");
  });

  it("waits while the belt is moving, and while nobody is on the deck", () => {
    const s = newStars(config);
    run(s, standing(0.5, { beltKph: 1.5 }), 5);
    expect(s.paused).toBe("belt");
    expect(s.played).toBe(0);
    expect(s.star).toBeNull();
    run(s, standing(null), 2);
    expect(s.paused).toBe("empty");
    run(s, standing(0.5), 1);
    expect(s.paused).toBeNull();
    expect(s.played).toBeCloseTo(1, 1);
  });

  it("both sides come up, never more than two in a row on one side", () => {
    const c: StarConfig = { level: 3, durationS: 600 };
    const s = newStars(c);
    const sides: string[] = [];
    while (s.count < 20) {
      const before = s.count;
      run(s, underStar(s), 0.1, c);
      if (s.count > before) sides.push(s.star!.side);
    }
    run(s, underStar(s), 4, c);
    expect(sides.filter((x) => x === "left").length).toBeGreaterThanOrEqual(8);
    expect(sides.join(",")).not.toMatch(/(left,left,left|right,right,right)/);
    const detail = starDetail(s);
    expect(detail.caught_left + detail.caught_right).toBe(20);
  });

  it("finishes at the end of its time", () => {
    const s = newStars({ level: 1, durationS: 30 });
    run(s, standing(0.5), 31, { level: 1, durationS: 30 });
    expect(s.finished).toBe(true);
  });
});
