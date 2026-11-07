import { render } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { LineChart } from "./LineChart";

/**
 * Axis labels on a short or flat trace. A three-second session was printing
 * "5 6 6 7 7 8" along the bottom and a steady cadence printed "105.0" five
 * times up the side: six evenly spaced ticks say nothing once rounding has
 * collapsed them onto each other.
 */

function labels(container: HTMLElement) {
  return [...container.querySelectorAll("text")].map((t) => t.textContent ?? "");
}

const line = (points: [number, number][]) => [
  { name: "cadence", colour: "#19e5a5", points },
];

describe("LineChart axes", () => {
  it("does not repeat a tick label on a short span", () => {
    // Three seconds wide: integer ticks would collapse to 5,6,6,7,7,8.
    const { container } = render(
      <LineChart series={line([[5, 100], [6.5, 110], [8, 100]])} yLabel="steps/min" />,
    );
    const shown = labels(container);
    expect(new Set(shown).size).toBe(shown.length);
  });

  it("does not repeat a tick label on a flat trace", () => {
    const { container } = render(
      <LineChart series={line([[0, 105], [1, 105], [2, 105]])} yLabel="steps/min" />,
    );
    const shown = labels(container);
    expect(new Set(shown).size).toBe(shown.length);
  });

  it("still labels a long session in whole seconds", () => {
    const points = Array.from({ length: 50 }, (_, i): [number, number] => [i * 12, 100 + i]);
    const { container } = render(<LineChart series={line(points)} yLabel="steps/min" />);
    // 600 s wide: nothing here needs a decimal point.
    expect(labels(container).some((l) => l.includes("."))).toBe(false);
  });
});
