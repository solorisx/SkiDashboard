import type { UseQueryResult } from "@tanstack/react-query";
import { Link } from "react-router";

import type { Season } from "../api/days";
import { action, link } from "../app/ui";
import { formatDayMonth, formatNumber } from "../format";
import { t, tn } from "../messages";
import { SeasonLine } from "./SeasonLine";

const day = (date: string) => formatDayMonth(date, "UTC");

/** "+2", "−3 200", "±0" */
const signed = (change: number) => `${change > 0 ? "+" : change < 0 ? "−" : "±"}${formatNumber(Math.abs(change))}`;

function headline({ now, before, until, first_before }: Season): string {
  const date = day(until);
  if (!now.days) {
    if (before?.days) return t("season.notYet", { count: before.days, date });
    return t("season.notYetFirst", { date: day(first_before ?? until) });
  }
  if (!before) return tn("season.soFar", now.days);
  if (!before.days) return t("season.noneByThen", { date });
  const more = now.days - before.days;
  if (!more) return t("season.same", { date });
  return tn(more > 0 ? "season.more" : "season.fewer", Math.abs(more), { date });
}

function Figures({ season: { now, before } }: { season: Season }) {
  // Only with a ski day by then is there something to compare with; a figure that was 0 by then has no change
  const change = (value: number, then: number | undefined) =>
    before?.days && then ? signed(Math.round(value) - Math.round(then)) : null;
  const figures = [
    [t("season.days"), formatNumber(now.days), change(now.days, before?.days)],
    [t("season.descent"), formatNumber(now.descent), change(now.descent, before?.descent)],
    [t("season.new"), formatNumber(now.new.lifts + now.new.pistes), null],
  ] as const;
  // Side by side where they fit, else below each other: a number is never broken, so large text takes more rows
  return (
    <dl className="mt-3 flex flex-wrap gap-x-3 gap-y-2 border-t border-border pt-2">
      {figures.map(([label, value, difference]) => (
        <div key={label} className="flex flex-1 basis-18 flex-col">
          <dt className="order-last text-xs wrap-normal text-text-muted">{label}</dt>
          <dd className="flex flex-wrap items-baseline gap-x-1.5">
            <strong className="text-xl whitespace-nowrap tabular-nums">{value}</strong>
            {difference && <span className="text-sm whitespace-nowrap text-text-secondary tabular-nums">{difference}</span>}
          </dd>
        </div>
      ))}
    </dl>
  );
}

const card = "mb-1 rounded-xl border border-border bg-bg-card p-4";

/** This season so far, against last season by the same day. Above the list of days. */
export function SeasonCard({ query }: { query: UseQueryResult<Season> }) {
  const season = query.data;
  // The room of the card, so that the list doesn't jump. Below 992 px it has no link at its end
  if (query.isPending) return <div data-season="loading" className={`${card} h-72 sm:max-[992px]:h-62 min-[992px]:h-70`} aria-hidden="true" />;
  if (!season) {
    return (
      <div role="alert" className={card}>
        <p className="pb-2">{t("season.error")}</p>
        <button type="button" className={action} onClick={() => void query.refetch()}>
          {t("app.retry")}
        </button>
      </div>
    );
  }
  if (!season.now.days && !season.before) return null;
  return (
    <section aria-labelledby="season-title" className={card}>
      <h2 id="season-title" className="text-sm font-semibold text-text-secondary">
        {t("season.title")}
      </h2>
      <p className="pt-1 text-lg leading-snug font-semibold text-balance">
        {headline(season)}
      </p>
      <SeasonLine season={season} />
      {season.now.days > 0 && <Figures season={season} />}
      {season.now.days > 0 && (
        <Link to="/season" className={`${link} -mb-3 font-semibold max-[992px]:hidden`}>
          {t("season.inFull")}
        </Link>
      )}
    </section>
  );
}
