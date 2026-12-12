import type { CopKde, CopPlot } from "../../types";

/**
 * The butterfly, drawn relative to the patient.
 *
 * Sideways is measured from the middle of their own two foot lanes and
 * front/back from their own average, so a patient walking near the back or
 * off to one side draws the same picture as one in the middle. Front is up.
 * With a KDE the crossing points get the density cloud behind them (the
 * published "intersection variability" picture).
 */
export function ButterflyPlot({ plot, kde, height = 360, showCrossings = true }: {
  plot: CopPlot;
  kde?: CopKde | null;
  height?: number;
  showCrossings?: boolean;
}) {
  const pts = plot.trace.filter((p): p is [number, number, number] => p !== null);
  const W = 300;
  const H = 400;
  // Fixed scale so tests are comparable at a glance; widened only if the walk is bigger.
  const maxX = Math.max(14, ...pts.map((p) => Math.abs(p[1]))) * 1.1;
  const maxY = Math.max(20, ...pts.map((p) => Math.abs(p[2]))) * 1.1;
  const s = Math.min((W / 2 - 16) / maxX, (H / 2 - 22) / maxY);
  const X = (x: number) => W / 2 + x * s;
  const Y = (y: number) => H / 2 - y * s;

  const runs: string[] = [];
  let cur: string[] = [];
  for (const p of plot.trace) {
    if (p === null) {
      if (cur.length > 1) runs.push(cur.join(" "));
      cur = [];
      continue;
    }
    cur.push(`${X(p[1]).toFixed(1)},${Y(p[2]).toFixed(1)}`);
  }
  if (cur.length > 1) runs.push(cur.join(" "));

  const xs = plot.crossings ?? [];
  const cx = xs.length ? xs.reduce((a, c) => a + c[0], 0) / xs.length : 0;
  const cy = xs.length ? xs.reduce((a, c) => a + c[1], 0) / xs.length : 0;
  const cloud = kde && kde.grid.length ? kdeCells(kde, cx, cy, X, Y) : null;

  return (
    <svg className="cop-fly" viewBox={`0 0 ${W} ${H}`} style={{ height, width: "100%" }} role="img"
         aria-label="Butterfly: the centre-of-pressure path relative to the patient's own feet">
      <line x1={W / 2} y1={8} x2={W / 2} y2={H - 8} className="cop-fly-axis" />
      <line x1={8} y1={H / 2} x2={W - 8} y2={H / 2} className="cop-fly-axis" />
      <text x={W / 2} y={14} textAnchor="middle" className="cop-fly-note">front</text>
      <text x={W / 2} y={H - 4} textAnchor="middle" className="cop-fly-note">back</text>
      <text x={10} y={H / 2 - 6} className="cop-fly-note">L</text>
      <text x={W - 18} y={H / 2 - 6} className="cop-fly-note">R</text>
      {cloud}
      {/* With the density cloud, the path steps back so the cloud can be read. */}
      {runs.map((r, i) => <polyline key={i} points={r} className={`cop-fly-trace${cloud ? " faint" : ""}`} />)}
      {showCrossings && xs.map((c, i) => (
        <circle key={i} cx={X(c[0])} cy={Y(c[1])} r={2.4} className="cop-fly-cross" />
      ))}
      <Scale s={s} x={W - 70} y={H - 20} />
    </svg>
  );
}

function Scale({ s, x, y }: { s: number; x: number; y: number }) {
  const len = 5 * s;
  return (
    <g className="cop-fly-scale">
      <line x1={x} y1={y} x2={x + len} y2={y} />
      <text x={x + len / 2} y={y - 4} textAnchor="middle">5 cm</text>
    </g>
  );
}

function kdeCells(kde: CopKde, cx: number, cy: number, X: (v: number) => number, Y: (v: number) => number) {
  const n = kde.grid.length;
  const step = (2 * kde.half_cm) / (n - 1);
  const cells = [];
  for (let j = 0; j < n; j++) {
    for (let i = 0; i < n; i++) {
      const v = kde.grid[j][i];
      if (v < 0.05) continue;
      const gx = cx - kde.half_cm + i * step;
      const gy = cy - kde.half_cm + j * step;
      const x0 = X(gx - step / 2);
      const y0 = Y(gy + step / 2);
      cells.push(
        <rect key={`${i}-${j}`} x={x0} y={y0} width={X(gx + step / 2) - x0 + 0.3}
              height={Y(gy - step / 2) - y0 + 0.3} fill={kdeColour(v)} />,
      );
    }
  }
  return <g className="cop-fly-kde">{cells}</g>;
}

/** Dark blue (sparse) through teal and yellow to red (dense), as in the papers' heat maps. */
function kdeColour(v: number): string {
  const stops: [number, [number, number, number]][] = [
    [0, [30, 60, 140]], [0.35, [25, 170, 190]], [0.65, [230, 210, 60]], [1, [235, 70, 60]],
  ];
  let k = 0;
  while (k < stops.length - 2 && v > stops[k + 1][0]) k++;
  const [a, ca] = stops[k];
  const [b, cb] = stops[k + 1];
  const f = Math.min(1, Math.max(0, (v - a) / (b - a)));
  const c = ca.map((x, i) => Math.round(x + (cb[i] - x) * f));
  return `rgba(${c[0]},${c[1]},${c[2]},${(0.35 + 0.5 * v).toFixed(2)})`;
}

/** One coloured tick per hand-over: walking, jogging or unclear. */
export function StepStrip({ steps }: { steps: CopPlot["steps"] }) {
  if (!steps.length) return null;
  const t0 = steps[0][0];
  const t1 = Math.max(t0 + 1, steps[steps.length - 1][0]);
  return (
    <div className="cop-strip" aria-label="Each step: walking, jogging or unclear">
      {steps.map((st, i) => (
        <span key={i} className={`cop-strip-tick ${st[1]}${st[3] ? "" : " out"}`}
              style={{ left: `${((st[0] - t0) / (t1 - t0)) * 100}%` }} />
      ))}
    </div>
  );
}
