import { useEffect, useState } from "react";
import { getJson } from "../../api";
import { LineChart } from "../../components/LineChart";
import { fmtNum } from "../../format";
import type { GameHistoryRow, GameSaved } from "../../types";
import { GameResultTiles } from "./GamePanel";
import { gameName, splitText } from "./games";

/** A game on its session's report: the figures, the split over time, and earlier games. */
export function GameReport({ saved, patientId, sessionId }: {
  saved: GameSaved;
  patientId: string;
  sessionId: string;
}) {
  const [history, setHistory] = useState<GameHistoryRow[]>([]);
  useEffect(() => {
    if (!patientId) return;
    getJson<GameHistoryRow[]>(`/api/patients/${encodeURIComponent(patientId)}/games`)
      .then(setHistory, () => setHistory([]));
  }, [patientId]);

  const timeline = saved.timeline ?? [];
  const end = timeline.length ? timeline[timeline.length - 1][0] : saved.played_s;
  const right = (v: number) => Math.round(v * 1000) / 10;
  const stars = saved.game === "star-reach";
  const series = [
    { name: "Right leg share", colour: "#19e5a5", points: timeline.map(([t, s]) => [t, right(s)] as [number, number]) },
    ...(stars ? [] : [{ name: "Target", colour: "#f5b041",
      points: [[0, right(saved.target_right)], [end, right(saved.target_right)]] as [number, number][] }]),
  ];
  const earlier = history.filter((h) => h.session_id !== sessionId && h.game === saved.game).slice(-5);
  const reach = saved.reach_m;

  return (
    <div className="prod-card game-report" style={{ flex: "none" }}>
      <div className="prod-eyebrow">
        {gameName(saved.game) ?? "Game"} · level {saved.level}
        {saved.status !== "complete" ? ` · ${saved.status}` : ""}
      </div>
      <GameResultTiles saved={saved} />
      {stars && (
        <p className="muted" style={{ margin: 0 }}>
          {reach?.left != null && reach?.right != null
            ? `Stars placed within the patient's own reach: ${fmtNum(reach.left * 100, 1)} cm left, ${fmtNum(reach.right * 100, 1)} cm right of their balance point.`
            : "No reach was taken: the edges of the screen were all the weight on one leg."}
          {" "}A slower time to reach on one side shows the shift that side finds harder.
        </p>
      )}
      {timeline.length > 1 && (
        <LineChart series={series} yLabel="% of weight on the right leg" height={200} />
      )}
      {stars && earlier.length > 0 && (
        <table className="prod-table game-history">
          <thead>
            <tr><th>Earlier games</th><th>Level</th><th>Stars</th><th>Left: time to reach</th><th>Right: time to reach</th><th>Missed</th></tr>
          </thead>
          <tbody>
            {earlier.map((h) => (
              <tr key={h.session_id}>
                <td>{h.started_at ? new Date(h.started_at).toLocaleDateString() : "—"}</td>
                <td>{h.level}</td>
                <td>{h.coins}</td>
                <td>{h.detail?.reach_time_left_s == null ? "—" : `${fmtNum(h.detail.reach_time_left_s, 1)} s`}</td>
                <td>{h.detail?.reach_time_right_s == null ? "—" : `${fmtNum(h.detail.reach_time_right_s, 1)} s`}</td>
                <td>{h.rocks}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      {!stars && earlier.length > 0 && (
        <table className="prod-table game-history">
          <thead>
            <tr><th>Earlier games</th><th>Level</th><th>Target L / R</th><th>Average L / R</th><th>Time level</th><th>Coins</th></tr>
          </thead>
          <tbody>
            {earlier.map((h) => (
              <tr key={h.session_id}>
                <td>{h.started_at ? new Date(h.started_at).toLocaleDateString() : "—"}</td>
                <td>{h.level}</td>
                <td>{splitText(h.target_right)}</td>
                <td>{h.mean_share_right == null ? "—" : splitText(h.mean_share_right)}</td>
                <td>{h.time_in_band_percent == null ? "—" : `${fmtNum(h.time_in_band_percent, 0)} %`}</td>
                <td>{h.coins}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </div>
  );
}
