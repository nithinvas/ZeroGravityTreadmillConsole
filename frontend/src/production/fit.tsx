import { type ReactNode, useEffect, useLayoutEffect, useState } from "react";
import { LineChart } from "../components/LineChart";

/**
 * Nothing in the clinic screens scrolls: everything is laid out to fit the
 * screen it is on. These are the two pieces that make that work for content
 * of unknown length.
 *
 * - FitList shows as many rows as fit the space it is given and pages through
 *   the rest with ‹ ›. A bigger screen simply shows more rows per page.
 * - FitChart draws a line chart exactly as tall as the space left for it.
 *
 * Both measure with ResizeObserver. Where nothing has been laid out yet (in
 * tests, or for the first frame) FitList shows everything, so no row is ever
 * hidden for want of a measurement.
 */

/**
 * The size of an element's box, kept up to date.
 *
 * Returns a callback ref rather than a ref object, so it starts measuring
 * whenever the element appears -- including one that is only rendered after
 * its data has loaded.
 */
export function useBoxSize<T extends HTMLElement>(): [(el: T | null) => void, { w: number; h: number }, T | null] {
  const [el, setEl] = useState<T | null>(null);
  const [size, setSize] = useState({ w: 0, h: 0 });
  useLayoutEffect(() => {
    if (!el) return;
    const read = () => setSize((s) => (s.w === el.clientWidth && s.h === el.clientHeight
      ? s : { w: el.clientWidth, h: el.clientHeight }));
    read();
    if (typeof ResizeObserver === "undefined") return;
    const ro = new ResizeObserver(read);
    ro.observe(el);
    return () => ro.disconnect();
  }, [el]);
  return [setEl, size, el];
}

export function FitList<T>({ items, render, keyOf, gap = 10, columns = 1, empty = null,
                             label = "Pages", resetKey }: {
  items: T[];
  render: (item: T) => ReactNode;
  keyOf: (item: T) => string;
  gap?: number;
  /** Rows of this many items; each page holds rows × columns. */
  columns?: number;
  empty?: ReactNode;
  label?: string;
  /** Change this (a search string, say) to go back to the first page. */
  resetKey?: unknown;
}) {
  const [boxRef, box, boxEl] = useBoxSize<HTMLDivElement>();
  const [rowH, setRowH] = useState(0);
  const [page, setPage] = useState(0);

  useEffect(() => { setPage(0); }, [resetKey]);

  // One rendered row tells us how tall rows are on this screen.
  useLayoutEffect(() => {
    const first = boxEl?.firstElementChild as HTMLElement | null;
    if (first) {
      const h = first.getBoundingClientRect().height;
      if (h > 0 && Math.abs(h - rowH) > 0.5) setRowH(h);
    }
  });

  const measured = box.h > 0 && rowH > 0;
  const rows = measured ? Math.max(1, Math.floor((box.h + gap) / (rowH + gap))) : Infinity;
  const per = Number.isFinite(rows) ? rows * columns : items.length || 1;
  const pages = Math.max(1, Math.ceil(items.length / per));
  const p = Math.min(page, pages - 1);
  const shown = items.slice(p * per, p * per + per);

  return (
    <div className="fit-list">
      <div ref={boxRef} className="fit-list-body"
           style={{ gap, gridTemplateColumns: `repeat(${columns}, minmax(0, 1fr))` }}>
        {items.length === 0 ? empty : shown.map((it) => <div key={keyOf(it)} className="fit-row">{render(it)}</div>)}
      </div>
      {pages > 1 && (
        <div className="fit-pager" role="navigation" aria-label={label}>
          <button className="prod-btn" aria-label="Previous page" disabled={p === 0}
                  onClick={() => setPage(p - 1)}>‹</button>
          <span className="muted mono">{p + 1} / {pages}</span>
          <button className="prod-btn" aria-label="Next page" disabled={p >= pages - 1}
                  onClick={() => setPage(p + 1)}>›</button>
          <span className="muted" style={{ fontSize: 12.5 }}>
            {p * per + 1}–{Math.min(items.length, p * per + per)} of {items.length}
          </span>
        </div>
      )}
    </div>
  );
}

type ChartProps = Parameters<typeof LineChart>[0];

/** A LineChart drawn to the height of the space it is placed in. */
export function FitChart(props: Omit<ChartProps, "height">) {
  const [ref, box] = useBoxSize<HTMLDivElement>();
  // The chart's own viewBox is 1000 wide and scales to the box's width, so
  // its height in viewBox units is the box's aspect ratio times 1000. The
  // legend above it takes about 30 px.
  const usable = Math.max(0, box.h - 34);
  const height = box.w > 0 && usable > 0 ? Math.max(120, Math.round((1000 * usable) / box.w)) : 220;
  return (
    <div ref={ref} className="fit-chart">
      <LineChart {...props} height={height} />
    </div>
  );
}
