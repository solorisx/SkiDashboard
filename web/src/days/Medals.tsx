import { Link } from "react-router";

import type { Day } from "../api/days";
import { link } from "../app/ui";
import { Medal } from "../lines/Medal";
import { t } from "../messages/badges";

type Badge = Day["badges"][number];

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
      <Link to="/areas/badges" className={`${link} mt-1`}>
        {t("badges.all")}
      </Link>
    </section>
  );
}
