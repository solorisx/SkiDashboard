import { Link } from "react-router";

import type { Day } from "../api/days";
import { link } from "../app/ui";
import { Medal } from "../lines/Medal";
import { t } from "../messages/badges";

type Badge = Day["badges"][number];
type Family = NonNullable<Badge["family"]>;

/** Those the app has words for. The server may send a newer family before the app knows it. */
export const KNOWN = new Set<string>(["visit", "lifts", "pistes", "blue", "red", "black", "network_visited", "network_half"]);

/** Without the area, which stands on its own line. */
export function badgeName(family: Family, step: number | null) {
  return family === "lifts" || family === "pistes"
    ? t(`badges.name.${family}.${step as 25 | 50 | 75 | 100}`)
    : t(`badges.name.${family}`);
}

/** The importer names a nameless area after its number: "Unnamed area 123". */
export const areaName = (name: string) => (/^Unnamed area -?\d+$/.test(name) ? t("badges.unnamed") : name);

/** The end of a stored name of lifts or pistes: "Fictive Peak: 50% of the lifts", "Fictive Peak: all pistes". */
const STEP = /: (?:all|(25|50|75)% of the) (?:lifts|pistes)$/;

/** The name of a badge of an area, or null: then the stored name, which names the area or network itself. */
function shortName({ family, area, name }: Badge) {
  if (!family || !area || !KNOWN.has(family)) return null;
  if (family !== "lifts" && family !== "pistes") return badgeName(family, null);
  // A day's answer has no step
  const found = STEP.exec(name);
  return found && badgeName(family, Number(found[1] ?? 100));
}

function Row({ badge }: { badge: Badge }) {
  const short = shortName(badge);
  return (
    <li className="flex items-center gap-x-4 border-b border-border px-[min(1rem,4vw)] py-3 last:border-0 @max-[14rem]:flex-col @max-[14rem]:gap-y-2 @max-[14rem]:text-center">
      <Medal family={badge.family} rarity={badge.rarity} />
      <span className="flex min-w-0 flex-col">
        <span className="leading-tight font-semibold hyphens-auto">{short ?? badge.name}</span>
        {/* The sentence would say name and area again. An answer kept from before the field existed has none */}
        {short ? (
          <span className="pt-0.5 text-sm hyphens-auto">{areaName(badge.area!.name)}</span>
        ) : (
          badge.description && <span className="pt-0.5 text-sm">{badge.description}</span>
        )}
        <span className="pt-0.5 text-xs text-text-muted">{t(`rarity.${badge.rarity}`)}</span>
      </span>
    </li>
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
          <Row key={index} badge={badge} />
        ))}
      </ul>
      <Link to="/areas/badges" className={`${link} mt-1`}>
        {t("badges.all")}
      </Link>
    </section>
  );
}
