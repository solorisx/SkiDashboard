import type { Day } from "../api/days";
import { formatNumber } from "../format";
import { t } from "../messages";

const km = (metres: number) => t("stat.kilometres", { kilometres: formatNumber(metres / 1000, 1) });

/** The figures of a day that has been analysed. One that is unknown or zero is left out. */
export function Stats({ day }: { day: Day }) {
  const stats = [
    day.descent ? [t("stat.metres", { metres: formatNumber(day.descent) }), t("stat.descent")] : null,
    day.distance ? [km(day.distance), t("stat.distance")] : null,
    day.longest_run ? [km(day.longest_run), t("stat.longestRun")] : null,
    day.lift_rides ? [formatNumber(day.lift_rides), t("stat.liftRides")] : null,
    [t("stat.day", { count: day.season_day }), t("stat.seasonDay")],
    day.area_lifts ? [t("stat.ofTotal", day.area_lifts), t("stat.areaLifts")] : null,
  ].filter((stat) => stat !== null);
  return (
    <section aria-label={t("stat.title")} className="my-3 rounded-xl border border-border bg-bg-card px-3 py-2">
      <dl className="grid grid-cols-3 gap-x-3 gap-y-2">
        {stats.map(([value, label]) => (
          <div key={label} className="flex flex-col-reverse justify-end">
            <dt className="text-xs text-text-muted">{label}</dt>
            <dd className="font-semibold tabular-nums">{value}</dd>
          </div>
        ))}
      </dl>
    </section>
  );
}
