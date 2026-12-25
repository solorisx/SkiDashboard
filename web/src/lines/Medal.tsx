import type { components } from "../generated/api";

type Rarity = components["schemas"]["BadgeOut"]["rarity"];

const DISC: Record<Rarity, string> = {
  bronze: "fill-rarity-bronze",
  silver: "fill-rarity-silver",
  gold: "fill-rarity-gold",
  platinum: "fill-rarity-platinum",
  legendary: "fill-rarity-legendary",
};

/** A medal on its ribbon. The disc has the colour of the rarity, which the text beside it says as a word. */
export function Medal({ rarity }: { rarity: Rarity }) {
  // Dark on the four light metals, white on the purple
  const [mark, snow] = rarity === "legendary" ? ["fill-on-primary", "fill-rarity-legendary"] : ["fill-on-new", "fill-on-primary"];
  return (
    <svg aria-hidden="true" viewBox="0 0 72 94" className="h-14 shrink-0">
      <path d="M12 0h20l9 32-14 8ZM60 0H40l-9 32 14 8Z" className="fill-sign-red" />
      <path d="M20 0h4l11 34-3.5 2ZM52 0h-4L37 34l3.5 2Z" className="fill-on-primary" />
      <circle cx="36" cy="61" r="31" className={`${DISC[rarity]} stroke-text-faint`} strokeWidth="1.5" />
      <path d="M13 73 29.5 48l7 10.5L41 52l18 21a26 26 0 0 1-46 0Z" className={mark} />
      <path d="m29.5 48-5.3 8 3.5-1 2.3 3 2.5-3.2 1.5.2Z" className={snow} />
    </svg>
  );
}
