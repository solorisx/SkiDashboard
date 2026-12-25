import { TICKET } from "../app/Nav";
import type { components } from "../generated/api";
import { LIFTS, TRACK } from "./signs";

type Rarity = components["schemas"]["BadgeOut"]["rarity"];

const DISC: Record<Rarity, string> = {
  bronze: "fill-rarity-bronze",
  silver: "fill-rarity-silver",
  gold: "fill-rarity-gold",
  platinum: "fill-rarity-platinum",
  legendary: "fill-rarity-legendary",
};

// Drawn for Slopelog on a 24 px grid
export const FLAG = "M6.5 21.5v-19M6.5 4h12l-3.5 4.5 3.5 4.5h-12";
export const PIN = "M12 21.5C8 17.5 5 13.5 5 9.5a7 7 0 0 1 14 0c0 4-3 8-7 12ZM9.5 9.5a2.5 2.5 0 1 0 5 0a2.5 2.5 0 1 0-5 0";

/** In the ring of a family without a sign. */
const MOUNTAIN = "M3 19 9.5 7l4.5 8 2.5-4L21 19Z";

/** What a family is for. `disc`: the track stands on the colour of the pistes. */
const SIGNS: Record<string, { path: string; disc?: string }> = {
  lifts: { path: LIFTS.cabin },
  pistes: { path: TRACK },
  blue: { path: TRACK, disc: "fill-sign-blue" },
  red: { path: TRACK, disc: "fill-sign-red" },
  black: { path: TRACK, disc: "fill-sign-black" },
  network_visited: { path: TICKET },
  network_half: { path: TICKET },
  visit: { path: FLAG },
  region: { path: PIN },
  country: { path: PIN },
};

/** The family's sign around (x, y), `scale` times its 24 px grid. A coloured disc has a light rim on every ground. */
function Sign({ path, disc, x, y, scale, stroke }: { path: string; disc?: string; x: number; y: number; scale: number; stroke: string }) {
  // On a disc the track is white and a bit smaller
  const size = disc ? scale * 0.8 : scale;
  return (
    <>
      {disc && <circle data-disc cx={x} cy={y} r={scale * 12.5} className={`${disc} stroke-on-primary`} strokeWidth={scale * 1.4} />}
      <path
        data-sign
        d={path}
        transform={`translate(${x - 12 * size} ${y - 12 * size}) scale(${size})`}
        className={`fill-none ${disc ? "stroke-on-primary" : stroke}`}
        strokeWidth="2.25"
        strokeLinecap="round"
        strokeLinejoin="round"
      />
    </>
  );
}

/** How much of the ring is filled, of 100: any share shows, and only a full one closes it. */
const arc = (share: number) => (share >= 1 ? 100 : Math.min(Math.max(share * 100, 3), 93));

/**
 * The sign says what the badge is for; a family without one has the mountain. Earned: on a disc of the metal and its
 * ribbon, and the text beside it says the metal as a word. With `share`, not yet earned: in a ring filled that far.
 */
export function Medal({ family, rarity, share }: { family?: string | null | undefined; rarity: Rarity; share?: number | undefined }) {
  const sign = family && Object.hasOwn(SIGNS, family) ? SIGNS[family] : undefined;
  if (share !== undefined) {
    return (
      <svg aria-hidden="true" data-ring viewBox="0 0 44 44" className="size-11 shrink-0">
        <g transform="rotate(-90 22 22)" className="fill-none" strokeWidth="4">
          <circle cx="22" cy="22" r="19" className="stroke-border" />
          {share > 0 && (
            <circle cx="22" cy="22" r="19" className="stroke-text-primary" pathLength="100" strokeDasharray={`${arc(share)} 100`} />
          )}
        </g>
        <Sign {...(sign ?? { path: MOUNTAIN })} x={22} y={22} scale={0.95} stroke="stroke-text-secondary" />
      </svg>
    );
  }
  // Dark on the four light metals, white on the purple
  const legendary = rarity === "legendary";
  const [mark, snow] = legendary ? ["fill-on-primary", "fill-rarity-legendary"] : ["fill-on-new", "fill-on-primary"];
  return (
    <svg aria-hidden="true" viewBox="0 0 72 94" className="h-14 shrink-0">
      <path d="M12 0h20l9 32-14 8ZM60 0H40l-9 32 14 8Z" className="fill-sign-red" />
      <path d="M20 0h4l11 34-3.5 2ZM52 0h-4L37 34l3.5 2Z" className="fill-on-primary" />
      <circle cx="36" cy="61" r="31" className={`${DISC[rarity]} stroke-text-faint`} strokeWidth="1.5" />
      {sign ? (
        <Sign {...sign} x={36} y={61} scale={1.8} stroke={legendary ? "stroke-on-primary" : "stroke-on-new"} />
      ) : (
        <>
          <path d="M13 73 29.5 48l7 10.5L41 52l18 21a26 26 0 0 1-46 0Z" className={mark} />
          <path d="m29.5 48-5.3 8 3.5-1 2.3 3 2.5-3.2 1.5.2Z" className={snow} />
        </>
      )}
    </svg>
  );
}
