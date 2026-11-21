/**
 * What to do before pressing Calibrate, as three small pictures.
 *
 * The step fails if the patient is not on the deck ("The deck is only carrying
 * 0.5 kg") or moves during the two seconds it weighs them, and a sentence of
 * instructions above a button is the thing nobody reads. So: zip the shorts,
 * stand in the middle, hands off the rails -- drawn, gently animated, and
 * drawn in code rather than as image files so they render the same on the
 * console's own browser, which has already shown it lacks fonts we assumed.
 */

const STROKE = { fill: "none", stroke: "currentColor", strokeWidth: 3, strokeLinecap: "round" as const,
                 strokeLinejoin: "round" as const };

function Zip() {
  return (
    <svg viewBox="0 0 160 130" role="img" aria-label="Zip the shorts all the way round">
      {/* Legs and the shorts that seal into the chamber */}
      <path d="M48 18 H112 L120 78 H88 L80 46 L72 78 H40 Z" {...STROKE} />
      <path d="M44 78 V118 M76 78 V118 M84 78 V118 M116 78 V118" {...STROKE} strokeWidth={2.5} opacity={0.55} />
      {/* The waist zip: closed behind the pull, open ahead of it */}
      <path className="cg-zip-closed" d="M46 32 H114" stroke="var(--accent)" strokeWidth={5} strokeLinecap="round" />
      <path d="M46 32 H114" stroke="currentColor" strokeWidth={2} strokeDasharray="3 4" opacity={0.6} />
      <g className="cg-zip-pull">
        <rect x={-5} y={25} width={10} height={14} rx={3} fill="var(--accent)" />
        <rect x={-2} y={38} width={4} height={8} rx={2} fill="var(--accent)" />
      </g>
    </svg>
  );
}

function Middle() {
  return (
    <svg viewBox="0 0 160 130" role="img" aria-label="Stand in the middle of the deck">
      {/* The deck from above, with its centre marked */}
      <rect x={28} y={10} width={104} height={110} rx={10} {...STROKE} />
      <path d="M80 18 V112 M36 65 H124" stroke="currentColor" strokeWidth={1.5} strokeDasharray="4 5" opacity={0.4} />
      <circle className="cg-target" cx={80} cy={65} r={26} fill="none" stroke="var(--accent)" strokeWidth={2.5} />
      {/* Two feet, side by side, on the centre */}
      <g fill="var(--accent)">
        <ellipse cx={70} cy={66} rx={7} ry={14} />
        <ellipse cx={90} cy={66} rx={7} ry={14} />
        <circle cx={70} cy={48} r={3.2} />
        <circle cx={90} cy={48} r={3.2} />
      </g>
    </svg>
  );
}

function Still() {
  return (
    <svg viewBox="0 0 160 130" role="img" aria-label="Hands off the rails, and stand still">
      {/* The rails either side */}
      <path d="M18 52 H44 M116 52 H142 M24 52 V112 M136 52 V112" {...STROKE} opacity={0.55} />
      {/* The patient, arms relaxed and clear of the rails */}
      <g className="cg-person">
        <circle cx={80} cy={22} r={10} {...STROKE} />
        <path d="M80 32 V78 M80 78 L68 114 M80 78 L92 114" {...STROKE} />
        <path d="M80 42 L64 70 M80 42 L96 70" {...STROKE} />
      </g>
      {/* Gaps between hands and rails */}
      <path d="M52 70 L58 64 M52 64 L58 70 M102 70 L108 64 M102 64 L108 70" stroke="var(--warn)"
            strokeWidth={2.5} strokeLinecap="round" />
      {/* The deck */}
      <path d="M10 116 H150" {...STROKE} />
    </svg>
  );
}

export function CalibrateGuide() {
  const steps = [
    { pic: <Zip />, title: "Zip the shorts", note: "All the way round the waist." },
    { pic: <Middle />, title: "Stand in the middle", note: "Both feet flat on the deck." },
    { pic: <Still />, title: "Hands off, stand still", note: "Don't hold the rails or lean on the shorts." },
  ];
  return (
    <div className="cg" aria-label="Before calibrating">
      {steps.map((st, i) => (
        <figure key={i} className="cg-step">
          <div className="cg-pic">{st.pic}</div>
          <figcaption>
            <strong><span className="cg-n">{i + 1}</span>{st.title}</strong>
            <span>{st.note}</span>
          </figcaption>
        </figure>
      ))}
    </div>
  );
}
