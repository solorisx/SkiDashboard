import type { Day } from "../api/days";
import { formatNumber } from "../format";
import { t } from "../messages";

/** Kilometres with one decimal, or null when that is zero. */
const km = (metres: number | null) =>
  metres && Math.round(metres / 100) ? t("stat.kilometres", { kilometres: formatNumber(metres / 1000, 1) }) : null;

/** The figures of a day that has been analysed: the descent large, the others beside it. Unknown or zero is left out. */
export function Stats({ day }: { day: Day }) {
  const descent = Math.round(day.descent ?? 0);
  const rest = [
    [km(day.distance), t("stat.distance")],
    [km(day.longest_run), t("stat.longestRun")],
    [day.lift_rides ? formatNumber(day.lift_rides) : null, t("stat.liftRides")],
    [formatNumber(day.season_day), t("stat.seasonDay")],
  ].filter(([value]) => value);
  return (
    <section aria-label={t("stat.title")} className="@container mt-7 flex flex-wrap items-center gap-5 border-y border-border py-4">
      {descent > 0 && (
        <p className="border-r border-border pr-5 @max-[14rem]:border-r-0">
          <strong className="block text-4xl leading-none font-extrabold tracking-tight tabular-nums">{formatNumber(descent)}</strong>
          <span className="block pt-1.5 text-sm text-text-muted">{t("stat.descent")}</span>
        </p>
      )}
      <dl className="flex-1 space-y-1.5 text-sm @max-[14rem]:basis-full">
        {rest.map(([value, label]) => (
          <div key={label} className="flex items-baseline justify-between gap-3">
            <dt className="wrap-normal text-text-muted">{label}</dt>
            <dd className="font-bold whitespace-nowrap tabular-nums">{value}</dd>
          </div>
        ))}
      </dl>
    </section>
  );
}
