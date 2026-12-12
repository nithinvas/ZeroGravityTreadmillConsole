import { useEffect, useState } from "react";
import { getJson, postJson } from "../api";
import { fmtNum } from "../format";

/**
 * Settings → COP: the distance between the deck's load cells.
 *
 * The four corner readings give the centre of pressure only as a fraction of
 * the way across the deck. These two distances turn it into centimetres, and
 * the left/right foot split leans on them too. They belong to the machine, not
 * to a patient, so they are set once here and used for everybody.
 */

export interface DeckGeometry {
  length_m: number;
  width_m: number;
  length_cm: number;
  width_cm: number;
  set_at: string | null;
  is_default: boolean;
}

export function DeckPanel() {
  const [deck, setDeck] = useState<DeckGeometry | null>(null);
  const [length, setLength] = useState("");
  const [width, setWidth] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [saved, setSaved] = useState(false);

  const show = (d: DeckGeometry) => {
    setDeck(d);
    setLength(String(d.length_cm));
    setWidth(String(d.width_cm));
  };

  useEffect(() => {
    getJson<DeckGeometry>("/api/deck").then(show, (e: Error) => setError(e.message));
  }, []);

  const l = Number(length);
  const w = Number(width);
  const valid = length.trim() !== "" && width.trim() !== "" && Number.isFinite(l) && Number.isFinite(w)
    && l > 0 && w > 0;
  const changed = deck !== null && (l !== deck.length_cm || w !== deck.width_cm);

  const save = async () => {
    if (!valid) {
      setError("Enter both distances in centimetres.");
      return;
    }
    setBusy(true);
    setError(null);
    setSaved(false);
    try {
      show(await postJson<DeckGeometry>("/api/deck", { length_cm: l, width_cm: w }));
      setSaved(true);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  };

  return (
    <section className="panel deck-panel">
      <div className="panel-head">
        <h2>Centre of pressure: deck size</h2>
        {deck && (
          <div className={`pill pill-${deck.is_default ? "waiting" : "streaming"}`}>
            <span className="dot" />
            {deck.is_default ? "Not measured yet" : "Measured"}
          </div>
        )}
      </div>

      <p className="muted">
        Measure the distance between the <strong>centres of the load cells</strong>, not the
        outside of the deck — the cells sit under the frame's feet, usually inside its edge.
        These two numbers are used for every patient on this machine.
      </p>

      <div className="deck-layout">
        <DeckDrawing length={valid ? l : deck?.length_cm ?? 78} width={valid ? w : deck?.width_cm ?? 46} />
        <div className="deck-fields">
          <label className="deck-field" htmlFor="deck-length">
            <span>Front to back <small>(length)</small></span>
            <span className="deck-input">
              <input id="deck-length" inputMode="decimal" value={length} disabled={busy}
                onChange={(e) => { setLength(e.target.value); setSaved(false); setError(null); }}
                onKeyDown={(e) => e.key === "Enter" && void save()} />
              cm
            </span>
          </label>
          <label className="deck-field" htmlFor="deck-width">
            <span>Left to right <small>(breadth)</small></span>
            <span className="deck-input">
              <input id="deck-width" inputMode="decimal" value={width} disabled={busy}
                onChange={(e) => { setWidth(e.target.value); setSaved(false); setError(null); }}
                onKeyDown={(e) => e.key === "Enter" && void save()} />
              cm
            </span>
          </label>
          <div className="actions">
            <button className="btn primary" disabled={busy || !changed} onClick={() => void save()}>
              {busy ? "Saving…" : "Save"}
            </button>
          </div>
          {error && <div className="error" role="alert">{error}</div>}
          {saved && <div className="ok" role="status">Saved. New sessions use these distances.</div>}
        </div>
      </div>

      {deck && (
        <p className="hint">
          {deck.is_default
            ? `Using the factory figure of ${fmtNum(deck.length_cm, 0)} × ${fmtNum(deck.width_cm, 0)} cm until this machine is measured.`
            : `Set ${new Date(deck.set_at as string).toLocaleString()}.`}
          {" "}A wrong distance does not change the shape of the butterfly or the left/right shares; it
          makes every centimetre figure — crossing point, sway, steadiness — too big or too small by the
          same proportion. Each session keeps the distances it was recorded with, so changing them here
          does not alter past reports. They cannot be changed while a session is running.
        </p>
      )}
    </section>
  );
}

/** Top view of the deck: the four cells and the two distances being asked for. */
function DeckDrawing({ length, width }: { length: number; width: number }) {
  // Keep the drawing's proportions, inside a fixed box.
  const H = 240;
  const scale = Math.min(140 / Math.max(width, 1), 160 / Math.max(length, 1));
  const w = width * scale;
  const h = length * scale;
  const x0 = 40 + (140 - w) / 2;
  const y0 = 36 + (160 - h) / 2;
  const cell = (cx: number, cy: number, name: string) => (
    <g key={name}>
      <rect x={cx - 9} y={cy - 9} width={18} height={18} rx={3} className="deck-cell" />
      <text x={cx} y={cy + 4} textAnchor="middle" className="deck-cell-label">{name}</text>
    </g>
  );
  return (
    <svg className="deck-drawing" viewBox={`0 0 260 ${H}`} role="img"
         aria-label={`Load cells ${fmtNum(length, 0)} cm front to back and ${fmtNum(width, 0)} cm left to right`}>
      <rect x={x0 - 18} y={y0 - 18} width={w + 36} height={h + 36} rx={8} className="deck-outline" />
      <text x={x0 + w / 2} y={y0 - 24} textAnchor="middle" className="deck-note">front</text>
      {cell(x0, y0, "FL")}{cell(x0 + w, y0, "FR")}{cell(x0, y0 + h, "BL")}{cell(x0 + w, y0 + h, "BR")}
      {/* width */}
      <line x1={x0} y1={y0 + h + 26} x2={x0 + w} y2={y0 + h + 26} className="deck-dim" />
      <text x={x0 + w / 2} y={y0 + h + 42} textAnchor="middle" className="deck-dim-label">
        {fmtNum(width, 0)} cm
      </text>
      {/* length */}
      <line x1={x0 + w + 30} y1={y0} x2={x0 + w + 30} y2={y0 + h} className="deck-dim" />
      <text x={x0 + w + 36} y={y0 + h / 2 + 4} className="deck-dim-label">{fmtNum(length, 0)} cm</text>
    </svg>
  );
}
