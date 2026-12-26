import { Link } from "react-router";

import type { Day } from "../api/days";
import { link } from "../app/ui";
import { formatDate } from "../format";
import { Medal } from "../lines/Medal";
import { t } from "../messages/badges";
import { LANGUAGE } from "../messages/language";

type Badge = Day["badges"][number];
type Family = NonNullable<Badge["family"]>;

/** Those the app has words for. The server may send a newer family before the app knows it. */
export const KNOWN = new Set<string>(["visit", "lifts", "pistes", "blue", "red", "black", "network_visited", "network_half", "region", "country"]);

export const isPlaces = ({ family }: { family?: string | null }) => family === "region" || family === "country";

/** Where the map's English name differs from the one in use. */
const NAMES: Record<string, string> = { CZ: "Czech Republic" };
/** A country or region in the app's language. */
export const placeName = ({ code, name_en, name_de, name_fr }: NonNullable<Badge["place"]>, language = LANGUAGE) =>
  language === "en" ? (NAMES[code] ?? name_en) : { de: name_de, fr: name_fr }[language] || name_en;
/** These read with an article in a sentence: "the Netherlands", "the Aosta Valley", "the Vosges". */
const WITH_ARTICLE = new Set(["AE", "CZ", "GB", "NL", "US", "IT-23", "FR-05", "FR-06", "FR-39", "FR-64", "FR-65", "FR-66", "FR-88"]);

/** Without the area of an area's badge, which stands on its own line; with the country or region, which has none. */
export function badgeName({ family, step, place }: { family: Family; step?: number | null; place?: Badge["place"] }) {
  if (family === "region" || family === "country") {
    const name = placeName(place!);
    // A language whose sentences need no article here has no text for it
    const said = (WITH_ARTICLE.has(place!.code) && t("badges.the", { place: name })) || name;
    return t(`badges.name.places.${step as 25 | 50 | 100}`, { place: said });
  }
  return family === "lifts" || family === "pistes"
    ? t(`badges.name.${family}.${step as 25 | 50 | 75 | 100}`)
    : t(`badges.name.${family}`);
}

/** The importer names a nameless area after its number: "Unnamed area 123". */
export const areaName = (name: string) => (/^Unnamed area -?\d+$/.test(name) ? t("badges.unnamed") : name);

/**
 * The name put together here, or null: then the stored name, which names the area or network itself. So also an answer
 * kept from before it said the step or the place.
 */
function shortName({ family, step, area, place }: Badge) {
  if (!family || !KNOWN.has(family)) return null;
  if (isPlaces({ family })) return step && place ? badgeName({ family, step, place }) : null;
  if (!area || ((family === "lifts" || family === "pistes") && !step)) return null;
  return badgeName({ family, step: step ?? null });
}

/** One badge in a list that is a `@container`. */
export const badgeRow =
  "flex items-center gap-x-4 border-b border-border px-[min(1rem,4vw)] py-3 last:border-0 @max-[14rem]:flex-col @max-[14rem]:gap-y-2 @max-[14rem]:text-center";

/** With `date`, the day it was earned stands beside the level. */
export function Row({ badge, date }: { badge: Badge; date?: string }) {
  const short = shortName(badge);
  const level = t(`rarity.${badge.rarity}`);
  return (
    <li className={badgeRow}>
      <Medal family={badge.family} rarity={badge.rarity} />
      <span className="flex min-w-0 flex-col">
        <span className="leading-tight font-semibold hyphens-auto">{short ?? badge.name}</span>
        {/* The sentence would say name and area again. An answer kept from before the field existed has none */}
        {short ? (
          badge.area && <span className="pt-0.5 text-sm hyphens-auto">{areaName(badge.area.name)}</span>
        ) : (
          badge.description && <span className="pt-0.5 text-sm">{badge.description}</span>
        )}
        <span className="pt-0.5 text-xs text-text-muted">{date ? t("badges.when", { level, date: formatDate(date, "UTC") }) : level}</span>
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
