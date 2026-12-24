/**
 * Icons drawn as SVG, never as characters.
 *
 * These were Unicode symbols -- "＋", "⏻", "⌕" -- and the console's own browser
 * has no font with those in it, so on the rig they came out as empty
 * rectangles: New Session and the Stop button both showed a blank box. A path
 * draws the same on every machine, whatever fonts it has.
 */

export type IconName = "plus" | "search" | "archive" | "person" | "settings" | "power" | "check" | "cross" | "spark" | "boat";

const PATHS: Record<IconName, React.ReactNode> = {
  plus: <path d="M12 5v14M5 12h14" />,
  check: <path d="M5 12.5l4.5 4.5L19 7.5" />,
  spark: <path d="M12 3l1.9 5.6L19.5 10l-5.6 1.9L12 17.5l-1.9-5.6L4.5 10l5.6-1.4z M18.5 15.5l.8 2.2 2.2.8-2.2.8-.8 2.2-.8-2.2-2.2-.8 2.2-.8z" />,
  cross: <path d="M6.5 6.5l11 11M17.5 6.5l-11 11" />,
  boat: (
    <>
      <path d="M12 3.5v11" />
      <path d="M12 4.5l6 9h-6" />
      <path d="M3.5 16.5h17l-2.5 4h-12z" />
    </>
  ),
  search: (
    <>
      <circle cx="11" cy="11" r="6.5" />
      <path d="M16 16l4.5 4.5" />
    </>
  ),
  archive: (
    <>
      <rect x="4" y="4" width="16" height="16" rx="2" />
      <path d="M8 9h8M8 12h8M8 15h8" />
    </>
  ),
  person: (
    <>
      <circle cx="12" cy="12" r="8.5" />
      <path d="M8.5 14.2c.9 1.3 2.1 2 3.5 2s2.6-.7 3.5-2" />
      <path d="M9.2 9.6h.01M14.8 9.6h.01" strokeWidth="2.6" />
    </>
  ),
  settings: (
    <>
      <path d="M18.79 10.31 L21.10 10.63 L21.10 13.37 L18.79 13.69 L18.00 15.61 L19.40 17.47 L17.47 19.40 L15.61 18.00 L13.69 18.79 L13.37 21.10 L10.63 21.10 L10.31 18.79 L8.39 18.00 L6.53 19.40 L4.60 17.47 L6.00 15.61 L5.21 13.69 L2.90 13.37 L2.90 10.63 L5.21 10.31 L6.00 8.39 L4.60 6.53 L6.53 4.60 L8.39 6.00 L10.31 5.21 L10.63 2.90 L13.37 2.90 L13.69 5.21 L15.61 6.00 L17.47 4.60 L19.40 6.53 L18.00 8.39 Z" />
      <circle cx="12" cy="12" r="3" />
    </>
  ),
  power: (
    <>
      <path d="M12 3.5v8" />
      <path d="M7.2 6.6a7 7 0 1 0 9.6 0" />
    </>
  ),
};

export function Icon({ name, size = 24 }: { name: IconName; size?: number }) {
  return (
    <svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor"
      strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"
      focusable="false" data-icon={name}>
      {PATHS[name]}
    </svg>
  );
}
