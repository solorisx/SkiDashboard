import { useQuery } from "@tanstack/react-query";

import { seasonsQuery } from "../api/days";
import { meQuery } from "../api/me";
import { t } from "../messages";
import { isPast, type Period, short } from "./period";

/**
 * All time, this season or an earlier one with a ski day. The phone's own list opens for it. While the seasons load,
 * and where they don't, it has all time, this season and the one shown.
 */
export function SeasonSelect({ period, onChange, className = "" }: { period: Period; onChange: (period: Period) => void; className?: string }) {
  const current = useQuery(meQuery).data?.current_season;
  const found = useQuery(seasonsQuery).data?.seasons ?? [];
  const earlier = current === undefined ? [] : found.filter((season) => season < current);
  if (isPast(period) && !earlier.includes(period)) earlier.push(period);
  return (
    <label className={`flex max-w-full items-center gap-2 text-sm text-text-muted ${className}`}>
      <span className="max-sm:sr-only">{t("season.period")}</span>
      <select
        value={period}
        onChange={(event) => onChange(event.target.value)}
        className="min-h-11 min-w-[min(9rem,100%)] rounded-lg border border-border-strong bg-bg-card px-2 font-semibold text-text-primary focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-link max-sm:w-full max-sm:min-w-[min(8.5rem,100%)]"
      >
        <option value="">{t("areas.allTime")}</option>
        <option value="this">{t("areas.thisSeason")}</option>
        {earlier.length > 0 && (
          <optgroup label={t("season.earlier")}>
            {earlier
              .toSorted()
              .toReversed()
              .map((season) => (
                <option key={season} value={season}>
                  {short(season)}
                </option>
              ))}
          </optgroup>
        )}
      </select>
    </label>
  );
}
