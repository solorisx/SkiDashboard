import { useQuery } from "@tanstack/react-query";
import { Link, useSearchParams } from "react-router";

import { recapQuery } from "../api/days";
import { meQuery } from "../api/me";
import { Failed, Heading, Loading, Page } from "../app/ui";
import { labelOf, type Period, periodOf, searchOf, short } from "../areas/period";
import { SeasonSelect } from "../areas/SeasonSelect";
import { newText } from "../days/newText";
import { formatDate, formatDateRange, formatNumber } from "../format";
import type { components } from "../generated/api";
import { t, tn } from "../messages/season";

type Recap = components["schemas"]["RecapOut"];
type Area = components["schemas"]["RecapArea"];

/** "45 ski days in 6 areas, 2 of them for the first time" */
function summary({ days, areas }: Recap): string {
  const skied = tn("recap.days", days);
  if (!areas.length) return skied;
  const text = tn("recap.in", areas.length, { days: skied });
  const first = areas.filter((area) => area.first_time).length;
  if (!first) return text;
  if (first < areas.length) return t("recap.firstSome", { summary: text, count: first });
  return t(first === 1 ? "recap.firstOnly" : "recap.firstAll", { summary: text });
}

function AreaRow({ area, search }: { area: Area; search: string }) {
  const isNew = newText(area.new);
  // Below each other where there is no room beside, as with large text
  const inner = (
    <>
      <span className="min-w-0 flex-1">
        <span className="block font-semibold">{area.name || t("days.noArea")}</span>
        {(area.first_time || isNew) && (
          <span className="block text-sm">
            {area.first_time && <b className="font-semibold">{t("recap.firstTime")}</b>}
            {area.first_time && isNew && " · "}
            {isNew && <span className="font-semibold text-link">{isNew}</span>}
          </span>
        )}
      </span>
      <span className="shrink-0 text-sm text-text-muted">
        <b className="text-lg text-text-primary tabular-nums">{formatNumber(area.days)}</b> {tn("recap.areaDays", area.days)}
      </span>
      {/* The room of the arrow also without one, so that the days stand below each other */}
      <svg aria-hidden="true" viewBox="0 0 24 24" className={`size-5 shrink-0 fill-none stroke-text-muted stroke-2 @max-[14rem]:hidden ${area.page ? "" : "invisible"}`} strokeLinecap="round" strokeLinejoin="round">
        <path d="m9 6 6 6-6 6" />
      </svg>
    </>
  );
  const row = "flex min-h-16 items-center gap-3 px-4 py-2 @max-[14rem]:flex-col @max-[14rem]:items-start @max-[14rem]:justify-center @max-[14rem]:gap-1 @max-[14rem]:px-2";
  return (
    <li className="@container border-b border-border last:border-0">
      {area.page ? (
        <Link to={`/areas/${area.id}${search}`} className={`${row} focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-link`}>
          {inner}
        </Link>
      ) : (
        <div className={row}>{inner}</div>
      )}
    </li>
  );
}

/** Metres and distance come last, and small. */
function Figures({ season }: { season: Recap }) {
  const figures = [
    [season.lift_rides, formatNumber(season.lift_rides), tn("recap.liftRides", season.lift_rides)],
    [Math.round(season.descent), t("recap.metres", { metres: formatNumber(season.descent) }), t("recap.down")],
    [Math.round(season.distance / 1000), t("stat.kilometres", { kilometres: formatNumber(season.distance / 1000) }), t("recap.skied")],
  ] as const;
  if (!figures.some(([value]) => value)) return null;
  return (
    <ul aria-label={t("recap.figures")} className="mt-8 flex flex-wrap gap-x-6 gap-y-1 border-t border-border pt-3 text-sm text-text-muted">
      {figures.map(
        ([value, number, word]) =>
          value > 0 && (
            <li key={word}>
              <b className="text-text-primary tabular-nums">{number}</b> {word}
            </li>
          ),
      )}
    </ul>
  );
}

function Season({ season, period }: { season: Recap; period: Period }) {
  if (!season.days) {
    return <p className="mt-4 rounded-xl border border-border bg-bg-card px-4 py-6 text-center text-lg font-semibold">{t("recap.none")}</p>;
  }
  const isNew = newText(season.new);
  return (
    <>
      {isNew && (
        <p className="pt-5 text-2xl leading-relaxed font-bold text-balance">
          <mark className="box-decoration-clone bg-new px-1.5 py-0.5 text-on-new">{isNew}</mark>
        </p>
      )}
      <p className={`text-lg leading-snug text-text-secondary ${isNew ? "pt-2" : "pt-5"}`}>{summary(season)}</p>
      {season.areas.length > 0 && (
        <section aria-labelledby="recap-areas">
          <h2 id="recap-areas" className="pt-7 pb-2 text-lg font-bold">
            {t("recap.areas")}
          </h2>
          <ul className="rounded-xl border border-border bg-bg-card">
            {season.areas.map((area) => (
              <AreaRow key={area.id} area={area} search={searchOf(period)} />
            ))}
          </ul>
          {season.days_without_area > 0 && <p className="pt-2 text-sm text-text-muted">{tn("recap.withoutArea", season.days_without_area)}</p>}
        </section>
      )}
      <Figures season={season} />
    </>
  );
}

/** "22 Nov 2025 – 12 Apr 2026"; while the season runs "So far, until 20 Dec 2026", its last ski day */
function dates({ first, last }: Recap, period: Period) {
  if (!first || !last) return "";
  return period === "this" ? t("recap.soFar", { date: formatDate(last, "UTC") }) : formatDateRange(first, last);
}

export function SeasonPage() {
  const [params, setParams] = useSearchParams();
  const current = useQuery(meQuery).data?.current_season;
  // Without one, or with anything that isn't a season, it is the running one
  const period = periodOf(params.get("season"), current) || "this";
  const label = labelOf(period, current);
  const query = useQuery({ ...recapQuery(label), enabled: label !== "" });
  const title = label ? t("days.season", { season: short(label) }) : t("recap.name");
  const when = query.data && dates(query.data, period);
  return (
    <Page>
      <Heading title={title} className="text-2xl font-bold">
        {title}
      </Heading>
      {when && <p className="text-sm text-text-muted">{when}</p>}
      <SeasonSelect period={period} noAllTime onChange={(season) => setParams({ season }, { replace: true, preventScrollReset: true })} className="mt-3" />
      {query.data ? (
        <Season season={query.data} period={period} />
      ) : query.isError ? (
        <Failed error={query.error} retry={() => void query.refetch()} texts={{ plan: t("area.planLimit") }} />
      ) : (
        <Loading />
      )}
    </Page>
  );
}
