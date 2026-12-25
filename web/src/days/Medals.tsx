import type { Day } from "../api/days";
import { t } from "../messages";

type Badge = Day["badges"][number];

const DISC: Record<Badge["rarity"], string> = {
  bronze: "fill-rarity-bronze",
  silver: "fill-rarity-silver",
  gold: "fill-rarity-gold",
  platinum: "fill-rarity-platinum",
  legendary: "fill-rarity-legendary",
};

/** A medal on its ribbon. The disc has the colour of the rarity, which stands below as a word too. */
function Medal({ rarity }: { rarity: Badge["rarity"] }) {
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

export function Medals({ badges }: { badges: Badge[] }) {
  if (!badges.length) return null;
  return (
    <section aria-labelledby="badges" className="@container">
      <h2 id="badges" className="pt-8 pb-3 text-xl font-bold">
        {t("day.badges")}
      </h2>
      <ul className="rounded-xl border border-border bg-bg-card">
        {badges.map((badge, index) => (
          <li
            key={index}
            className="flex items-center gap-x-4 border-b border-border px-[min(1rem,4vw)] py-3 last:border-0 @max-[14rem]:flex-col @max-[14rem]:gap-y-2 @max-[14rem]:text-center"
          >
            <Medal rarity={badge.rarity} />
            <span className="flex min-w-0 flex-col">
              <span className="leading-tight font-semibold">{badge.name}</span>
              {/* An answer kept from before the field existed has none */}
              {badge.description && <span className="pt-0.5 text-sm">{badge.description}</span>}
              <span className="pt-0.5 text-xs text-text-muted">{t(`rarity.${badge.rarity}`)}</span>
            </span>
          </li>
        ))}
      </ul>
    </section>
  );
}
