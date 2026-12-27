import { useQuery } from "@tanstack/react-query";
import type { ReactNode } from "react";
import { Link } from "react-router";

import { allAreasQuery, allTotalsQuery } from "../api/areas";
import { columns as sideBySide, Loading } from "../app/ui";
import { short } from "../areas/period";
import { formatNumber, formatShortMonth } from "../format";
import type { components } from "../generated/api";
import { t, tn } from "../messages/season";
import { BestDays } from "./BestDays";
import { Badges, MostRidden } from "./Highlights";

type Recap = components["schemas"]["RecapOut"];
type Season = components["schemas"]["RecapSeason"];

const TOP_AREAS = 5;
/** More months than this don't fit beside each other: the card scrolls sideways. */
const FITTING_MONTHS = 7;

const focus = "focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-link";
// Below each other where there is no room beside, as with large text
const row = "flex min-h-16 items-center gap-3 px-4 py-2 @max-[14rem]:flex-col @max-[14rem]:items-start @max-[14rem]:justify-center @max-[14rem]:gap-1 @max-[14rem]:px-2";

function Arrow({ hidden }: { hidden?: boolean }) {
  return (
    <svg aria-hidden="true" viewBox="0 0 24 24" className={`size-5 shrink-0 fill-none stroke-text-muted stroke-2 @max-[14rem]:hidden ${hidden ? "invisible" : ""}`} strokeLinecap="round" strokeLinejoin="round">
      <path d="m9 6 6 6-6 6" />
    </svg>
  );
}

type AreaRowProps = { name: string; days: number; to: string | null; children?: ReactNode };

/** A ski area with its days; `to` is its page, null for an area without one. */
export function AreaRow({ name, days, to, children }: AreaRowProps) {
  const inner = (
    <>
      <span className="min-w-0 flex-1">
        <span className="block font-semibold">{name || t("days.noArea")}</span>
        {children}
      </span>
      <span className="shrink-0 text-sm text-text-muted">
        <b className="text-lg text-text-primary tabular-nums">{formatNumber(days)}</b> {tn("recap.areaDays", days)}
      </span>
      {/* The room of the arrow also without one, so that the days stand below each other */}
      <Arrow hidden={to === null} />
    </>
  );
  return (
    <li className="@container border-b border-border last:border-0">
      {to === null ? (
        <div className={row}>{inner}</div>
      ) : (
        <Link to={to} className={`${row} ${focus}`}>
          {inner}
        </Link>
      )}
    </li>
  );
}

/** Where a month stands: counted from January of the year in which the season starts. */
const place = (season: string, month: string) => (Number(month.slice(0, 4)) - Number(season.slice(0, 4))) * 12 + Number(month.slice(5, 7)) - 1;

/** "Nov" */
const monthName = (at: number) => formatShortMonth(`2001-${String((((at % 12) + 12) % 12) + 1).padStart(2, "0")}-01`);

/** Days per month and season, newest first; a season leads to its page. */
function Seasons({ seasons }: { seasons: Season[] }) {
  const counted = seasons.map((season) => ({ ...season, months: new Map(season.months.map(({ month, days }) => [place(season.season, month), days])) }));
  const columns = [...new Set(counted.flatMap((season) => [...season.months.keys()]))].toSorted((a, b) => a - b);
  const wide = columns.length > FITTING_MONTHS;
  // The season stays in sight while the months scroll
  // The card's side padding is in the two pinned columns, so that no month shows beside them
  const first = "sticky left-0 bg-bg-card pr-1 pl-3 text-left";
  // The total stays too. In a narrow card, as with large text, both would hide the months: it stands under the season
  const total = "sticky right-0 bg-bg-card pr-3 pl-2 text-right @max-[14rem]:hidden";
  return (
    <div
      {...(wide && { role: "region", "aria-label": t("recap.months"), tabIndex: 0 })}
      className={`@container relative mt-5 overflow-x-auto rounded-xl border border-border bg-bg-card py-2 ${focus}`}
    >
      <table aria-label={t("recap.months")} className="w-full text-center text-sm whitespace-nowrap">
        <thead className="text-xs text-text-muted">
          <tr>
            <th scope="col" className={first}>
              <span className="sr-only">{t("recap.season")}</span>
            </th>
            {columns.map((at) => (
              <th key={at} scope="col" className="py-1 font-normal">
                {monthName(at)}
              </th>
            ))}
            <th scope="col" className={`py-1 font-normal ${total}`}>
              {t("recap.total")}
            </th>
          </tr>
        </thead>
        <tbody>
          {counted.map(({ season, days, months }) => (
            <tr key={season} className="border-t border-border first:border-0">
              <th scope="row" className={first}>
                <Link to={`/season?season=${season}`} className={`flex min-h-12 min-w-11 items-center font-semibold text-link underline ${focus}`}>
                  <span className="sr-only">{t("recap.season")}</span>
                  {short(season).slice(2)}
                </Link>
                <span className="hidden pb-1 text-xs font-normal text-text-muted @max-[14rem]:block">
                  <b className="text-sm text-text-primary tabular-nums">{formatNumber(days)}</b> {tn("recap.areaDays", days)}
                </span>
              </th>
              {columns.map((at) => {
                const count = months.get(at);
                return (
                  <td key={at} className="p-px sm:p-0.5">
                    {count ? (
                      // Six days and more stand out
                      <span className={`flex h-9 items-center justify-center rounded-md px-1 font-bold tabular-nums ${wide ? "min-w-10" : "min-w-6"} ${count > 5 ? "bg-ridden text-on-ridden" : "bg-border-strong text-text-primary"}`}>
                        {count}
                      </span>
                    ) : (
                      <span className={`flex h-9 items-center justify-center ${wide ? "min-w-10" : "min-w-6"}`}>
                        <span aria-hidden="true" className="size-1.5 rounded-full bg-border-strong" />
                        <span className="sr-only">{formatNumber(0)}</span>
                      </span>
                    )}
                  </td>
                );
              })}
              <td className={`text-lg font-bold tabular-nums ${total}`}>{formatNumber(days)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

/** "281 pistes and 136 lifts ridden", as Areas counts them; "" with neither. A kind alone has a sentence of its own. */
export function riddenText(pistes: number, lifts: number) {
  if (pistes > 0 && lifts > 0) {
    return t("recap.ridden.both", { what: t("list.and", { first: tn("recap.pistes", pistes), second: tn("recap.lifts", lifts) }) });
  }
  if (pistes > 0) return tn("recap.ridden.pistes", pistes);
  return lifts > 0 ? tn("recap.ridden.lifts", lifts) : "";
}

/** "187 ski days in 8 seasons and 14 areas" */
export function summary({ days, areas, seasons }: Recap) {
  const skied = tn("recap.days", days);
  const count = seasons?.length ?? 0;
  if (!areas.length) return tn("recap.inSeasons", count, { days: skied });
  return tn("recap.andAreas", areas.length, { days: skied, inSeasons: tn("inSeasons", count) });
}

/** All seasons together; `children` come last. */
export function AllSeasons({ recap, children }: { recap: Recap; children: ReactNode }) {
  const totals = useQuery(allTotalsQuery);
  // The same figures of each area as on Areas
  const completeness = new Map((useQuery(allAreasQuery).data ?? []).map((area) => [area.id, area]));
  if (totals.isLoading) return <Loading />;
  const ridden = totals.data ? riddenText(totals.data.pistes.ridden, totals.data.lifts.ridden) : "";
  const link = `flex min-h-14 items-center justify-between gap-3 px-4 py-2 font-semibold ${focus}`;
  return (
    <div className={sideBySide.equal}>
      <div>
        {ridden && (
          <p className="pt-5 text-2xl leading-relaxed font-bold text-balance">
            {ridden}
          </p>
        )}
        <p className={`text-lg leading-snug text-text-secondary ${ridden ? "pt-2" : "pt-5"}`}>{summary(recap)}</p>
        <Seasons seasons={recap.seasons ?? []} />
        <BestDays best={recap.best} year />
      </div>
      <div>
        <MostRidden period="" label="" />
        <Badges />
        <section aria-labelledby="recap-areas">
          <div className="flex flex-wrap items-baseline justify-between gap-x-3 pt-7 pb-2">
            <h2 id="recap-areas" className="text-lg font-bold">
              {t("recap.areas")}
            </h2>
            {recap.areas.length > 1 && <span className="text-sm text-text-muted">{t("recap.mostDays")}</span>}
          </div>
          <ul className="rounded-xl border border-border bg-bg-card">
            {recap.areas.slice(0, TOP_AREAS).map((area) => {
              const found = completeness.get(area.id);
              const lines = found
                ? [
                    found.lifts.total > 0 && t("recap.ofLifts", { ridden: found.lifts.ridden, total: found.lifts.total }),
                    found.pistes.total > 0 && t("recap.ofPistes", { ridden: found.pistes.ridden, total: found.pistes.total }),
                  ].filter(Boolean)
                : [];
              return (
                <AreaRow key={area.id} name={area.name} days={area.days} to={area.page ? `/areas/${area.id}` : null}>
                  {lines.length > 0 && <span className="block text-sm text-text-muted">{lines.join(" · ")}</span>}
                </AreaRow>
              );
            })}
            <li>
              <Link to="/areas" className={link}>
                {t("areas.title")}
                <Arrow />
              </Link>
            </li>
          </ul>
          {recap.days_without_area > 0 && <p className="pt-2 text-sm text-text-muted">{tn("recap.withoutArea", recap.days_without_area)}</p>}
        </section>
        {children}
      </div>
    </div>
  );
}
