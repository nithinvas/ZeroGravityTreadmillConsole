import type { BalanceLive } from "../../types";

/**
 * Left / right balance: the share of the weight each side carries over the
 * last few strides, as two percentages that add up to 100.
 *
 * Measured against the patient's own two foot lanes, not the deck's halves, so
 * walking on one side of the belt does not read as leaning on that leg. Unlike
 * the peak load per leg it needs no moment with one foot in the air, so it
 * works for heavy offload, shuffling steps and standing too.
 */
export function BalancePanel({ balance }: { balance?: BalanceLive }) {
  const share = balance?.share_right ?? null;
  const right = share == null ? null : Math.round(share * 100);
  const left = right == null ? null : 100 - right;
  const heavier = share == null || !balance?.uneven ? null : share > 0.5 ? "right" : "left";
  const session = balance?.session_share_right ?? null;

  return (
    <div className="prod-balance" aria-label="Left and right balance">
      <div className="prod-eyebrow" style={{ margin: 0 }}>Left / right balance</div>
      <div className="prod-balance-split">
        <div className={heavier === "left" ? "heavier" : ""}>
          <span className="l">Left</span>
          <strong>{left == null ? "—" : `${left}`}<small>%</small></strong>
        </div>
        <div className={heavier === "right" ? "heavier" : ""}>
          <span className="l">Right</span>
          <strong>{right == null ? "—" : `${right}`}<small>%</small></strong>
        </div>
      </div>
      <div className="prod-balance-bar" role="img"
        aria-label={share == null ? "No balance reading" : `Balance marker at ${right} percent right`}>
        <span className="even" />
        <span className="mid" />
        {share != null && <i style={{ left: `${Math.min(100, Math.max(0, share * 100))}%` }} />}
      </div>
      <div className="prod-balance-note">
        {balance == null || balance.state === "empty"
          ? "Nobody on the deck."
          : share == null
            ? "Settling…"
            : heavier
              ? <strong>More weight on the {heavier} leg</strong>
              : <span>Even: within 5 points of 50 / 50</span>}
        {balance?.variation != null && share != null && (
          <span className="muted"> · varies ±{Math.round(balance.variation * 100)} %</span>
        )}
      </div>
      {balance?.state === "standing" && share != null && (
        <p className="muted prod-balance-small">Standing still: approximate, measured from the deck's middle.</p>
      )}
      {session != null && (
        <p className="muted prod-balance-small">
          Session so far: {100 - Math.round(session * 100)} / {Math.round(session * 100)} over {Math.round(balance?.walking_s ?? 0)} s of walking
        </p>
      )}
    </div>
  );
}
