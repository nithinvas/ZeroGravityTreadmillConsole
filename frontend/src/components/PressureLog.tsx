import { useEffect, useRef, useState } from "react";
import { getJson } from "../api";
import { fmtNum } from "../format";

/**
 * Every pressure packet the board sends, as it arrives.
 *
 * For the dropouts: the sensor goes quiet for anything from a third of a second
 * to good, and the question "what was it doing just before?" needs the rows
 * themselves. Gaps are measured on the board's own clock, so a slow USB link
 * cannot fake one. Each day is also saved as a CSV on the console, downloadable
 * below, for the firmware team.
 */

export interface PressureRow {
  seq: number;
  /** Wall-clock seconds on the console when it arrived. */
  at: number;
  board_ms: number;
  absolute_psi: number;
  gauge_psi: number | null;
  /** False when the board re-sent the previous packet's timestamp. */
  new: boolean;
  /** Board clock since the previous new measurement. */
  gap_ms: number | null;
  /** Thrown away by the pump controller as impossible (e.g. above the sensor's range). */
  ignored?: boolean;
}

interface LogReply {
  rows: PressureRow[];
  last_seq: number;
  now: number;
  silent_s: number | null;
  files: { day: string; bytes: number }[];
}

const KEEP = 1200;          // about a minute at 20 packets a second
const POLL_MS = 500;
/**
 * The board sends a packet every ~50 ms, each with its own clock. Past this it
 * is a gap -- the same threshold the console's own pressure-gap counter uses.
 */
export const GAP_MS = 250;
/** Past this the console used to switch the pump off. */
export const LONG_GAP_MS = 2500;

export function PressureLog() {
  const [rows, setRows] = useState<PressureRow[]>([]);
  const [silent, setSilent] = useState<number | null>(null);
  const [files, setFiles] = useState<LogReply["files"]>([]);
  const [error, setError] = useState<string | null>(null);
  const [paused, setPaused] = useState(false);
  const [onlyNew, setOnlyNew] = useState(false);
  const seq = useRef(0);
  const pausedRef = useRef(paused);
  pausedRef.current = paused;

  useEffect(() => {
    let stop = false;
    const poll = async () => {
      try {
        const r = await getJson<LogReply>(`/api/bws/pressure-log?after=${seq.current}&limit=${KEEP}`);
        if (stop) return;
        setError(null);
        setSilent(r.silent_s);
        setFiles(r.files);
        // The console restarted and its count began again: follow it.
        if (r.last_seq < seq.current) seq.current = 0;
        if (!pausedRef.current && r.rows.length) {
          seq.current = r.rows[r.rows.length - 1].seq;
          setRows((old) => [...old, ...r.rows].slice(-KEEP));
        }
      } catch (e) {
        if (!stop) setError((e as Error).message);
      }
    };
    void poll();
    const id = window.setInterval(() => void poll(), POLL_MS);
    return () => { stop = true; window.clearInterval(id); };
  }, []);

  const fresh = rows.filter((r) => r.new);
  const gaps = fresh.filter((r) => (r.gap_ms ?? 0) > GAP_MS);
  const ignored = rows.filter((r) => r.ignored).length;
  const shown = (onlyNew ? fresh : rows).slice(-300).reverse();
  const quiet = silent !== null && silent > 1;

  return (
    <div className="plog">
      <div className="row" style={{ flexWrap: "wrap", gap: 10 }}>
        <span className={`pill ${quiet ? "pill-disconnected" : "pill-streaming"}`} role="status">
          <span className="dot" />
          {silent === null ? "No packets yet"
            : quiet ? `No packets for ${fmtNum(silent, 0)} s` : "Packets arriving"}
        </span>
        <span className="muted" style={{ fontSize: 12.5 }}>
          Last minute: {rows.length} packets · {fresh.length} new readings ·{" "}
          <span style={{ color: gaps.length ? "var(--warn, #b4690e)" : undefined }}>
            {gaps.length} gap{gaps.length === 1 ? "" : "s"} over {GAP_MS} ms
          </span>
          {" · "}
          <span style={{ color: ignored ? "var(--danger, #e5534b)" : undefined }}>
            {ignored} impossible reading{ignored === 1 ? "" : "s"} ignored
          </span>
        </span>
        <span style={{ marginLeft: "auto", display: "flex", gap: 8 }}>
          <label className="row" style={{ gap: 6, fontSize: 13 }}>
            <input type="checkbox" checked={onlyNew} onChange={(e) => setOnlyNew(e.target.checked)} />
            New readings only
          </label>
          <button className="btn" onClick={() => setPaused((p) => !p)}>{paused ? "Resume" : "Pause"}</button>
          <button className="btn" onClick={() => { setRows([]); }}>Clear</button>
        </span>
      </div>

      {error && <div className="prod-error" role="alert">{error}</div>}

      <Trace rows={fresh} />

      <div className="plog-table" role="region" aria-label="Pressure packets" tabIndex={0}>
        <table className="grid">
          <thead>
            <tr><th>Arrived</th><th>Board clock</th><th>Absolute</th><th>Chamber</th><th>Reading</th><th>Gap</th></tr>
          </thead>
          <tbody>
            {shown.length === 0 && (
              <tr><td colSpan={6} className="muted">Nothing received yet.</td></tr>
            )}
            {shown.map((r) => {
              const g = r.gap_ms ?? 0;
              const tone = r.ignored || g > LONG_GAP_MS ? "bad" : g > GAP_MS ? "warn" : "";
              return (
                <tr key={r.seq} className={`${r.new ? "" : "rep"} ${tone}`}>
                  <td className="mono">{clock(r.at)}</td>
                  <td className="mono">{r.board_ms}</td>
                  <td className="mono">{r.absolute_psi.toFixed(3)} psi</td>
                  <td className="mono">{r.gauge_psi === null ? "—" : `${r.gauge_psi.toFixed(3)} psi`}</td>
                  <td>{r.ignored ? "IGNORED" : r.new ? "new" : "repeat"}</td>
                  <td className="mono">{r.gap_ms === null ? "" : `${r.gap_ms} ms`}</td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>

      {files.length > 0 && (
        <p className="muted" style={{ fontSize: 12.5, marginTop: 8 }}>
          Saved on this console, every packet, one file a day (kept 14 days):{" "}
          {files.slice(0, 7).map((f, i) => (
            <span key={f.day}>
              {i > 0 && " · "}
              <a href={`/api/bws/pressure-log/${f.day}.csv`} download>
                {f.day.slice(6, 8)}/{f.day.slice(4, 6)}
              </a>{" "}
              <span className="mono">({fmtNum(f.bytes / 1e6, 1)} MB)</span>
            </span>
          ))}
        </p>
      )}
    </div>
  );
}

function clock(at: number): string {
  const d = new Date(at * 1000);
  const p = (n: number, w = 2) => String(n).padStart(w, "0");
  return `${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}.${p(d.getMilliseconds(), 3)}`;
}

/** Absolute pressure over the last minute, with gaps drawn as breaks. */
function Trace({ rows }: { rows: PressureRow[] }) {
  if (rows.length < 2) return null;
  const t0 = rows[0].at, t1 = rows[rows.length - 1].at;
  const vals = rows.map((r) => r.absolute_psi);
  const lo = Math.min(...vals), hi = Math.max(...vals);
  const w = 600, h = 70;
  const x = (t: number) => ((t - t0) / (t1 - t0 || 1)) * w;
  const y = (v: number) => h - 4 - ((v - lo) / (hi - lo || 0.01)) * (h - 8);
  let d = "";
  rows.forEach((r, i) => {
    const broken = i === 0 || (r.gap_ms ?? 0) > GAP_MS;
    d += `${broken ? "M" : "L"}${x(r.at).toFixed(1)},${y(r.absolute_psi).toFixed(1)} `;
  });
  return (
    <div style={{ margin: "10px 0" }}>
      <svg viewBox={`0 0 ${w} ${h}`} preserveAspectRatio="none" role="img"
           aria-label="Absolute pressure over the last minute" style={{ width: "100%", height: 70, display: "block" }}>
        <path d={d} fill="none" stroke="var(--accent, #19e5a5)" strokeWidth="1.5" vectorEffect="non-scaling-stroke" />
      </svg>
      <div className="muted mono" style={{ fontSize: 11, display: "flex", justifyContent: "space-between" }}>
        <span>{lo.toFixed(3)} – {hi.toFixed(3)} psi absolute</span>
        <span>breaks are gaps over {GAP_MS} ms</span>
      </div>
    </div>
  );
}
