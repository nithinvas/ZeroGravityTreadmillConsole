import { useEffect, useRef, useState } from "react";
import { getJson, postJson } from "../api";
import { fmtNum } from "../format";

/**
 * Settings -> COP: the live centre-of-pressure test screen.
 *
 * For checking the deck before the COP feature goes near a patient: is each
 * corner wired where the software thinks it is, does the middle read as the
 * middle, and what does real walking look like on this deck. It runs without a
 * session. Polls the console five times a second for the new trace points.
 */

type Pt = [number, number, number | null, number | null, number];

interface Corner { name: string; where: string; kg: number; share: number | null }
interface Metrics {
  state: "no_data" | "empty" | "standing" | "walking";
  load_kg?: number;
  spread_m?: number;
  centre_x_m?: number;
  centre_y_m?: number;
  left_lane_m?: number;
  right_lane_m?: number;
  right_share?: number;
  crossings?: number;
  crossing_y_m?: number | null;
  steadiness_m?: number | null;
  sway_speed_m_s?: number;
  sway_x_m?: number;
  sway_y_m?: number;
  centred?: boolean;
  off_centre?: boolean;
}
interface Live {
  seq: number;
  points: Pt[];
  corners: Corner[];
  zeroed: boolean;
  deck: { length_m: number; width_m: number };
  metrics: Metrics;
  rate_hz: number | null;
  nominal_rate_hz: number;
  calibrated: boolean;
}

const TRAIL_S = 8;
const RECENT_S = 2;
const POLL_MS = 200;
const cm = (m: number | null | undefined, d = 1) => (m === null || m === undefined ? "—" : fmtNum(m * 100, d));
const side = (m: number) => (Math.abs(m) < 0.005 ? "on the middle line" : `${cm(Math.abs(m))} cm ${m > 0 ? "right" : "left"}`);
const fore = (m: number) => (Math.abs(m) < 0.005 ? "level with the middle" : `${cm(Math.abs(m))} cm ${m > 0 ? "forward" : "back"}`);

export function CopLivePanel() {
  const [live, setLive] = useState<Live | null>(null);
  const [trail, setTrail] = useState<Pt[]>([]);
  const [frozen, setFrozen] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const seq = useRef(0);
  const frozenRef = useRef(false);
  frozenRef.current = frozen;

  useEffect(() => {
    let stop = false;
    let timer: ReturnType<typeof setTimeout>;
    const tick = async () => {
      try {
        const l = await getJson<Live>(`/api/cop/live?since=${seq.current}`);
        if (stop) return;
        // A reconnect starts the console's count again.
        if (l.seq < seq.current) seq.current = 0;
        seq.current = l.seq;
        setError(null);
        if (!frozenRef.current) {
          setLive(l);
          if (l.points.length) {
            setTrail((old) => {
              const all = old.concat(l.points);
              const newest = all[all.length - 1][1];
              return all.filter((p) => p[1] >= newest - TRAIL_S);
            });
          }
        }
      } catch (e) {
        if (!stop) setError((e as Error).message);
      }
      if (!stop) timer = setTimeout(tick, POLL_MS);
    };
    void tick();
    return () => { stop = true; clearTimeout(timer); };
  }, []);

  const act = async (path: string) => {
    setError(null);
    try {
      await postJson(path, {});
      setTrail([]);
    } catch (e) {
      setError((e as Error).message);
    }
  };

  const m = live?.metrics;
  const slow = live?.rate_hz != null && live.rate_hz < 0.8 * live.nominal_rate_hz;

  return (
    <section className="panel cop-live">
      <div className="panel-head">
        <h2>Live centre of pressure (test)</h2>
        <StatePill m={m} />
      </div>

      <Banner m={m} />
      {live && !live.calibrated && (
        <div className="cop-warn">No calibration is selected, so the corners are not in kilograms. Choose one on the Calibration tab.</div>
      )}
      {slow && (
        <div className="cop-warn">
          The board is sending {fmtNum(live!.rate_hz, 0)} samples a second instead of {fmtNum(live!.nominal_rate_hz, 0)} — the trace
          will be coarse until that is fixed.
        </div>
      )}
      {error && <div className="error" role="alert">{error}</div>}

      <div className="cop-grid">
        <div className="cop-deck">
          {live && <DeckTrace live={live} trail={trail} />}
          <div className="actions">
            <button className="btn" onClick={() => setFrozen((f) => !f)}>{frozen ? "Resume" : "Freeze"}</button>
            <button className="btn ghost" onClick={() => setTrail([])}>Clear trace</button>
          </div>
        </div>

        <div className="cop-side">
          <div className="cop-metrics">
            <Tile label="Patient position, sideways"
              value={m?.centre_x_m === undefined ? "—" : side(m.centre_x_m)}
              note={m?.state === "walking" ? "halfway between the two foot lanes" : m?.state === "standing" ? "plain centre of pressure — leaning moves it too" : ""} />
            <Tile label="Forward / back" value={m?.centre_y_m === undefined ? "—" : fore(m.centre_y_m)} />
            <Tile label="Left / right load"
              value={m?.right_share === undefined ? "—" : `${fmtNum((1 - m.right_share) * 100, 0)} / ${fmtNum(m.right_share * 100, 0)} %`}
              note={m?.state === "walking" ? "share each foot carried" : "needs walking"} />
            <Tile label="Crossing point"
              value={m?.crossing_y_m == null ? "—" : fore(m.crossing_y_m)}
              note={m?.state === "walking" ? `${m.crossings ?? 0} crossings in ${TRAIL_S} s` : "needs walking"} />
            <Tile label="Steadiness" value={m?.steadiness_m == null ? (m?.state === "standing" ? `sway ${cm(m.sway_speed_m_s)} cm/s` : "—") : `± ${cm(m.steadiness_m)} cm`}
              note={m?.state === "walking" ? "how much the crossing wanders" : m?.state === "standing" ? "how fast the point wanders" : ""} />
            <Tile label="Foot lanes"
              value={m?.left_lane_m === undefined ? "—" : `${cm(m.left_lane_m, 0)} · ${cm(m.right_lane_m, 0)} cm`}
              note={m?.left_lane_m === undefined ? "needs walking" : `step width ${cm((m.right_lane_m ?? 0) - m.left_lane_m, 0)} cm`} />
            <Tile label="On the deck" value={m?.load_kg === undefined ? "—" : `${fmtNum(m.load_kg, 1)} kg`} />
            <Tile label="Samples a second" value={live?.rate_hz == null ? "—" : fmtNum(live.rate_hz, 0)}
              note={`should be ${fmtNum(live?.nominal_rate_hz ?? 244, 0)}`} />
          </div>

          <h3>Corner check</h3>
          <p className="hint" style={{ marginTop: 0 }}>
            Press or stand on each corner in turn: the highlighted box should be the corner you are on.
            Zero with the deck empty first.
          </p>
          <Corners corners={live?.corners ?? []} />
          <div className="actions">
            <button className="btn primary" onClick={() => void act("/api/cop/zero")}>Zero (deck empty)</button>
            {live?.zeroed && <button className="btn ghost" onClick={() => void act("/api/cop/zero/clear")}>Clear zero</button>}
            <span className="muted" style={{ alignSelf: "center", fontSize: 13 }}>
              {live?.zeroed ? "Zeroed on this screen" : "Not zeroed"}
            </span>
          </div>
        </div>
      </div>
    </section>
  );
}

function StatePill({ m }: { m?: Metrics }) {
  const s = m?.state;
  const [cls, text] = s === "walking" || s === "standing"
    ? m?.off_centre ? ["waiting", "Off-centre"] : m?.centred ? ["streaming", "Centred"] : ["waiting", "Nearly centred"]
    : s === "empty" ? ["disconnected", "Nobody on the deck"] : ["disconnected", "No data"];
  return <div className={`pill pill-${cls}`}><span className="dot" />{text}{s === "walking" ? " · walking" : s === "standing" ? " · standing" : ""}</div>;
}

function Banner({ m }: { m?: Metrics }) {
  if (!m || m.state === "no_data" || m.state === "empty") {
    return <div className="cop-banner">Stand in the middle of the deck.</div>;
  }
  const x = m.centre_x_m ?? 0;
  if (m.off_centre) {
    return (
      <div className="cop-banner warn" role="status">
        {m.state === "walking" ? "Walking" : "Standing"} {cm(Math.abs(x))} cm to the {x > 0 ? "right" : "left"} of the middle —
        move {x > 0 ? "left" : "right"} to the middle of the deck.
      </div>
    );
  }
  return (
    <div className={`cop-banner${m.centred ? " ok" : ""}`}>
      Stand in the middle of the deck. {m.centred ? "Centred ✓" : `${cm(Math.abs(x))} cm ${x > 0 ? "right" : "left"} — nearly there.`}
      {m.state === "standing" && " Standing still, leaning on one leg also moves this: walk or march on the spot for a true centre."}
    </div>
  );
}

function Tile({ label, value, note }: { label: string; value: string; note?: string }) {
  return (
    <div className="cop-tile">
      <div className="metric-label">{label}</div>
      <div className="cop-tile-v">{value}</div>
      {note && <div className="metric-unit">{note}</div>}
    </div>
  );
}

function Corners({ corners }: { corners: Corner[] }) {
  const by = Object.fromEntries(corners.map((c) => [c.name, c]));
  const top = corners.reduce<Corner | null>((a, c) => (a === null || c.kg > a.kg ? c : a), null);
  const loaded = corners.reduce((s, c) => s + c.kg, 0) > 5;
  const box = (name: string) => {
    const c = by[name] as Corner | undefined;
    const on = loaded && top?.name === name;
    return (
      <div className={`cop-corner${on ? " on" : ""}`} key={name}>
        <div className="metric-label">{name} · {c?.where ?? ""}</div>
        <div className="cop-tile-v">{c ? `${fmtNum(c.kg, 1)} kg` : "—"}</div>
        <div className="metric-unit">{c?.share == null ? "" : `${fmtNum(c.share * 100, 0)} %`}</div>
      </div>
    );
  };
  return <div className="cop-corners">{["TL", "TR", "BL", "BR"].map(box)}</div>;
}

/** Top view of the deck with the trace, the middle band, and the lanes when walking. */
function DeckTrace({ live, trail }: { live: Live; trail: Pt[] }) {
  const { length_m: L, width_m: W } = live.deck;
  const s = Math.min(220 / W, 340 / L);
  const w = W * s;
  const h = L * s;
  const ox = 40 + (220 - w) / 2;
  const oy = 30 + (340 - h) / 2;
  const X = (x: number) => ox + w / 2 + x * s;
  const Y = (y: number) => oy + h / 2 - y * s;     // front is up
  const m = live.metrics;

  // Split the trail where nobody was on the deck, and into older / recent.
  const newest = trail.length ? trail[trail.length - 1][1] : 0;
  const runs: { pts: string; recent: boolean }[] = [];
  let cur: string[] = [];
  let curRecent = false;
  for (const p of trail) {
    const recent = p[1] >= newest - RECENT_S;
    if (p[2] === null || p[3] === null || recent !== curRecent) {
      if (cur.length > 1) runs.push({ pts: cur.join(" "), recent: curRecent });
      cur = p[2] === null || p[3] === null ? [] : cur.slice(-1);
      curRecent = recent;
      if (p[2] === null || p[3] === null) continue;
    }
    cur.push(`${X(p[2]).toFixed(1)},${Y(p[3] as number).toFixed(1)}`);
  }
  if (cur.length > 1) runs.push({ pts: cur.join(" "), recent: curRecent });
  const last = [...trail].reverse().find((p) => p[2] !== null);
  const band = 0.03 * s;

  return (
    <svg className="cop-svg" viewBox="0 0 300 400" role="img"
         aria-label="Top view of the deck with the live centre of pressure">
      <rect x={ox - 14} y={oy - 14} width={w + 28} height={h + 28} rx={8} className="cop-outline" />
      <rect x={X(0) - band} y={oy} width={band * 2} height={h} className="cop-band" />
      <line x1={X(0)} y1={oy} x2={X(0)} y2={oy + h} className="cop-mid" />
      <line x1={ox} y1={Y(0)} x2={ox + w} y2={Y(0)} className="cop-mid" />
      <text x={X(0)} y={oy - 20} textAnchor="middle" className="cop-note">front</text>
      <text x={X(0)} y={oy + h + 30} textAnchor="middle" className="cop-note">back</text>
      <text x={ox - 22} y={Y(0) + 4} textAnchor="middle" className="cop-note">L</text>
      <text x={ox + w + 22} y={Y(0) + 4} textAnchor="middle" className="cop-note">R</text>
      {(["TL", "TR", "BL", "BR"] as const).map((n) => (
        <rect key={n} x={(n[1] === "L" ? ox : ox + w) - 5} y={(n[0] === "T" ? oy : oy + h) - 5}
              width={10} height={10} rx={2} className="cop-cell" />
      ))}
      {m.state === "walking" && m.left_lane_m !== undefined && (
        <>
          <line x1={X(m.left_lane_m)} y1={oy} x2={X(m.left_lane_m)} y2={oy + h} className="cop-lane" />
          <line x1={X(m.right_lane_m!)} y1={oy} x2={X(m.right_lane_m!)} y2={oy + h} className="cop-lane" />
        </>
      )}
      {runs.map((r, i) => (
        <polyline key={i} points={r.pts} className={r.recent ? "cop-trail recent" : "cop-trail"} />
      ))}
      {m.state === "walking" && m.centre_x_m !== undefined && m.crossing_y_m != null && (
        <circle cx={X(m.centre_x_m)} cy={Y(m.crossing_y_m)} r={5} className="cop-cross" />
      )}
      {(m.state === "walking" || m.state === "standing") && m.centre_x_m !== undefined && (
        <path d={`M ${X(m.centre_x_m)} ${Y(m.centre_y_m ?? 0) - 7} l 7 7 l -7 7 l -7 -7 z`} className="cop-centre" />
      )}
      {last && <circle cx={X(last[2] as number)} cy={Y(last[3] as number)} r={4} className="cop-dot" />}
    </svg>
  );
}
