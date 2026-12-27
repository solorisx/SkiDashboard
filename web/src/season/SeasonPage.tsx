import { useQuery } from "@tanstack/react-query";
import { useSearchParams } from "react-router";

import { recapQuery } from "../api/days";
import { meQuery } from "../api/me";
import { columns, Failed, Heading, Loading, Page } from "../app/ui";
import { labelOf, type Period, periodOf, searchOf, short } from "../areas/period";
import { SeasonSelect } from "../areas/SeasonSelect";
import { newText } from "../days/newText";
import { formatDate, formatDateRange, formatNumber } from "../format";
import type { components } from "../generated/api";
import { NewChip } from "../lines/NewChip";
import { t, tn } from "../messages/season";
import { AllSeasons, AreaRow } from "./AllSeasons";
import { BestDays } from "./BestDays";
import { Cost } from "./Cost";
import { Badges, MostRidden } from "./Highlights";
import { SeasonPicture } from "./SeasonPicture";
import { SkiDays } from "./SkiDays";

type Recap = components["schemas"]["RecapOut"];
type Area = components["schemas"]["RecapArea"];

/** "45 ski days in 6 areas, 2 of them for the first time" */
export function summary({ days, areas }: Recap): string {
  const skied = tn("recap.days", days);
  if (!areas.length) return skied;
  const first = areas.filter((area) => area.first_time).length;
  if (!first) return tn("recap.in", areas.length, { days: skied });
  // Some of them: then there are at least two areas
  if (first < areas.length) return t("recap.firstSome", { days: skied, areas: areas.length, count: first });
  return t(first === 1 ? "recap.firstOnly" : "recap.firstAll", { days: skied, count: areas.length });
}

/** An area in one season: what was new there, and whether it was the first time. */
function SeasonArea({ area, search }: { area: Area; search: string }) {
  const isNew = area.new ? newText(area.new) : "";
  return (
    <AreaRow name={area.name} days={area.days} to={area.page ? `/areas/${area.id}${search}` : null}>
      {(area.first_time || isNew) && (
        <span className="block text-sm">
          {area.first_time && <b className="font-semibold">{t("recap.firstTime")}</b>}
          {area.first_time && isNew && " · "}
          {isNew && <NewChip>{isNew}</NewChip>}
        </span>
      )}
    </AreaRow>
  );
}

/** Metres and distance come last, and small. */
function Figures({ season, label }: { season: Recap; label: string }) {
  const figures = [
    [season.lift_rides, formatNumber(season.lift_rides), tn("recap.liftRides", season.lift_rides)],
    [Math.round(season.descent), t("recap.metres", { metres: formatNumber(season.descent) }), t("recap.down")],
    [Math.round(season.distance / 1000), t("stat.kilometres", { kilometres: formatNumber(season.distance / 1000) }), t("recap.skied")],
  ] as const;
  if (!figures.some(([value]) => value)) return null;
  return (
    <ul aria-label={label} className="mt-8 flex flex-wrap gap-x-6 gap-y-1 border-t border-border pt-3 text-sm text-text-muted">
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

function Empty({ text }: { text: string }) {
  return <p className="mt-4 rounded-xl border border-border bg-bg-card px-4 py-6 text-center text-lg font-semibold">{text}</p>;
}

function Season({ season, period, label }: { season: Recap; period: Period; label: string }) {
  const cost = <Cost season={label} soFar={period === "this"} />;
  // A pass bought for a season without a day is still named
  if (!season.days) {
    return (
      <>
        <Empty text={t("recap.none")} />
        {cost}
      </>
    );
  }
  const isNew = season.new ? newText(season.new) : "";
  return (
    <div className={columns.equal}>
      <div>
        {isNew && (
          <p className="pt-5 text-2xl leading-relaxed font-bold text-balance">
            <mark className="box-decoration-clone bg-new px-1.5 py-0.5 text-on-new">{isNew}</mark>
          </p>
        )}
        <p className={`text-lg leading-snug text-text-secondary ${isNew ? "pt-2" : "pt-5"}`}>{summary(season)}</p>
        <SeasonPicture key={label} label={label} season={season} soFar={period === "this"} />
        <SkiDays dates={season.dates} />
        <BestDays best={season.best} />
      </div>
      <div>
        <MostRidden period={period} label={label} />
        <Badges range={{ first: season.first ?? "", last: season.last ?? "" }} />
        {season.areas.length > 0 && (
          <section aria-labelledby="recap-areas">
            <h2 id="recap-areas" className="pt-7 pb-2 text-lg font-bold">
              {t("recap.areas")}
            </h2>
            <ul className="rounded-xl border border-border bg-bg-card">
              {season.areas.map((area) => (
                <SeasonArea key={area.id} area={area} search={searchOf(period)} />
              ))}
            </ul>
            {season.days_without_area > 0 && <p className="pt-2 text-sm text-text-muted">{tn("recap.withoutArea", season.days_without_area)}</p>}
          </section>
        )}
        {cost}
        <Figures season={season} label={t("recap.figures")} />
      </div>
    </div>
  );
}

function All({ recap }: { recap: Recap }) {
  if (!recap.days) return <Empty text={t("recap.noneYet")} />;
  return (
    <AllSeasons recap={recap}>
      <Figures season={recap} label={t("recap.allFigures")} />
    </AllSeasons>
  );
}

/** "22 Nov 2025 – 12 Apr 2026"; while the season runs "So far, until 20 Dec 2026", its last ski day */
function dates({ first, last }: Recap, period: Period) {
  if (!first || !last) return "";
  return period === "this" ? t("recap.soFar", { date: formatDate(last, "UTC") }) : formatDateRange(first, last);
}

/** "Since 2019/20", the first season with a ski day */
function since({ seasons }: Recap) {
  const oldest = seasons?.at(-1);
  return oldest ? t("recap.since", { season: short(oldest.season) }) : "";
}

export function SeasonPage() {
  const [params, setParams] = useSearchParams();
  const current = useQuery(meQuery).data?.current_season;
  // Without one, or with anything that isn't a season, it is the running one
  const asked = params.get("season");
  const period = asked === "all" ? "" : periodOf(asked, current) || "this";
  const all = period === "";
  // "" while the running season isn't known yet
  const label = all ? "all" : labelOf(period, current);
  const query = useQuery({ ...recapQuery(label), enabled: label !== "" });
  const title = all ? t("recap.allSeasons") : label ? t("days.season", { season: short(label) }) : t("recap.name");
  const under = query.data && (all ? since(query.data) : dates(query.data, period));
  // Without a ski day there is one thing on the page
  return (
    <Page wide={!!query.data?.days}>
      <Heading title={title} className="text-2xl font-bold">
        {title}
      </Heading>
      {under && <p className="text-sm text-text-muted">{under}</p>}
      <SeasonSelect period={period} onChange={(season) => setParams({ season: season || "all" }, { replace: true, preventScrollReset: true })} className="mt-3" />
      {query.data ? (
        all ? <All recap={query.data} /> : <Season season={query.data} period={period} label={label} />
      ) : query.isError ? (
        <Failed error={query.error} retry={() => void query.refetch()} texts={{ plan: t("area.planLimit") }} />
      ) : (
        <Loading />
      )}
    </Page>
  );
}
