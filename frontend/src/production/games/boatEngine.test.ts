import { describe, expect, it } from "vitest";
import { type BoatConfig, type Input, leanFor, newBoat, step } from "./boatEngine";

const L1: BoatConfig = { level: 1, targetRight: 0.5, band: 0.06, durationS: 120 };
const walking = (shareRight: number, beltKph = 2): Input =>
  ({ shareRight, state: "walking", beltKph, boardOk: true, connected: true });

function play(config: BoatConfig, input: Input, seconds: number, s = newBoat(config)) {
  const events = [];
  for (let t = 0; t < seconds; t += 1 / 30) events.push(...step(s, input, 1 / 30, config));
  return { s, events };
}

describe("balance boat", () => {
  it("is level inside the band and tips outside it", () => {
    expect(leanFor(0.53, L1)).toBe(0);
    expect(leanFor(0.47, L1)).toBe(0);
    expect(leanFor(0.66, L1)).toBeGreaterThan(0.6);
    expect(leanFor(0.2, L1)).toBe(-1);
    // A 60/40 target: 40 % on the right is level, 50 % is not.
    const target = { ...L1, targetRight: 0.4 };
    expect(leanFor(0.4, target)).toBe(0);
    expect(leanFor(0.5, target)).toBeGreaterThan(0);
  });

  it("collects the middle coins when the patient walks evenly", () => {
    const { s } = play(L1, walking(0.51), 30);
    expect(s.coins).toBeGreaterThanOrEqual(12);         // every coin it passed: 3 every 3 m, 16 m
    expect(s.rocks).toBe(0);
    expect(Math.abs(s.boatX)).toBeLessThan(0.05);
  });

  it("drifts to the heavier side, hits rocks and loses coins", () => {
    const { s } = play(L1, walking(0.7), 30);
    expect(s.boatX).toBeGreaterThan(0.6);
    expect(s.rocks).toBeGreaterThan(0);
    expect(s.coins).toBeLessThan(5);
  });

  it("pauses the clock with nobody on the deck, a stuck board or no connection", () => {
    const s = newBoat(L1);
    play(L1, walking(0.5), 5, s);
    const at = s.played;
    play(L1, { ...walking(0.5), state: "empty", shareRight: null }, 3, s);
    expect(s.paused).toBe("empty");
    play(L1, { ...walking(0.5), boardOk: false }, 3, s);
    expect(s.paused).toBe("board");
    play(L1, { ...walking(0.5), connected: false }, 3, s);
    expect(s.paused).toBe("disconnected");
    expect(s.played).toBeCloseTo(at, 5);
    play(L1, walking(0.5), 1, s);
    expect(s.paused).toBeNull();
    expect(s.played).toBeGreaterThan(at);
  });

  it("ends when the time is played, and not before", () => {
    const short = { ...L1, durationS: 10 };
    const { s } = play(short, walking(0.5), 9.5);
    expect(s.finished).toBe(false);
    play(short, walking(0.5), 1, s);
    expect(s.finished).toBe(true);
    expect(s.played).toBe(10);
  });

  it("lays the same river for the same level every time", () => {
    const a = play(L1, walking(0.5), 20).s.items.map((i) => [i.kind, i.x, i.y]);
    const b = play(L1, walking(0.5), 20).s.items.map((i) => [i.kind, i.x, i.y]);
    expect(a).toEqual(b);
    const l3 = play({ ...L1, level: 3, band: 0.04 }, walking(0.5), 20).s.items;
    expect(l3.some((i) => i.kind === "coin" && i.x !== 0)).toBe(true);    // off-middle coins
  });

  it("moves with the belt, and slowly with the belt stopped", () => {
    const fast = play(L1, walking(0.5, 3.6), 10).s.distance;
    const stopped = play(L1, { ...walking(0.5, 0), state: "standing" }, 10).s.distance;
    expect(fast).toBeCloseTo(10, 0);
    expect(stopped).toBeCloseTo(4, 0);
  });
});
