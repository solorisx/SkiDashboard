import { useQuery } from "@tanstack/react-query";
import { Link, useParams, useSearchParams } from "react-router";

import { allRiddenQuery, areaMapQuery, seasonRiddenQuery } from "../api/areas";
import { areaDaysQuery } from "../api/days";
import { meQuery } from "../api/me";
import { NotFoundPage } from "../app/NotFoundPage";
import { action, Failed, Heading, link, Loading, Page } from "../app/ui";
import { DayList, useDayList } from "../days/DaysPage";
import { t, tn } from "../messages";
import { isGone, NotCovered } from "./AreaPage";
import { labelOf, type Period, periodOf, searchOf, when } from "./period";

/** On the area page: how many days were skied there, leading to them. Nothing without one. */
export function DaysRow({ areaId, days, period, search }: { areaId: number; days: number | undefined; period: Period; search: string }) {
  // An answer stored before the field has none
  if (!days) return null;
  return (
    <Link
      to={`/areas/${areaId}/days${search}`}
      data-days
      className="mt-3 flex min-h-11 items-center justify-between gap-2 rounded-xl border border-border bg-bg-card px-4 py-2 font-semibold tabular-nums focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-link"
    >
      <span className="min-w-0">{period ? tn("area.daysHereSeason", days, { when: when(period) }) : tn("area.daysHere", days)}</span>
      <svg aria-hidden="true" viewBox="0 0 24 24" className="size-5 shrink-0 fill-none stroke-link stroke-2" strokeLinecap="round" strokeLinejoin="round">
        <path d="m9 6 6 6-6 6" />
      </svg>
    </Link>
  );
}

function AreaDaysView({ id }: { id: number }) {
  const [params] = useSearchParams();
  const current = useQuery(meQuery).data?.current_season;
  const asked = periodOf(params.get("season"), current);
  const map = useQuery(areaMapQuery(id));
  const all = useQuery(allRiddenQuery(id));
  // A limited plan shows this season, as the area page does
  const limited = all.data === null;
  const period = limited ? "this" : asked;
  const label = labelOf(period, current);
  const season = useQuery({ ...seasonRiddenQuery(id, label), enabled: label !== "" });
  const chosen = period ? season : all;
  // A limited plan's days are those of its season without one being named
  const days = useDayList(areaDaysQuery(id, limited ? "" : label), all.isFetched && (period === "" || limited || label !== ""));

  if ((!map.data && isGone(map.error)) || (!chosen.data && isGone(chosen.error))) return <NotCovered />;
  // Back to the area in the same period
  const areaPath = `/areas/${id}${limited ? "" : searchOf(asked)}`;
  const up = { to: areaPath, label: map.data?.name ?? t("area.title") };
  // Nothing until the plan is known: its sentence would push the page down
  if (map.isPending || !all.isFetched) {
    return (
      <Page up={up}>
        <Loading />
      </Page>
    );
  }
  if (!map.data) {
    return (
      <Page up={up}>
        <Failed page error={map.error} retry={() => void map.refetch()} texts={{}} />
      </Page>
    );
  }
  const title = t("areaDays.title", { area: map.data.name });
  const first = days.data?.pages[0];
  // The number and the days come together, so that nothing moves under the reader
  const ready = chosen.data && first ? { count: chosen.data.days, rows: days.data!.pages.at(-1)!.count } : undefined;
  const error = !chosen.data && chosen.isError ? chosen.error : !first && days.isError ? days.error : undefined;
  const retry = () => {
    if (!chosen.data) void chosen.refetch();
    if (!first) void days.refetch();
  };
  const sentence = ({ count, rows }: NonNullable<typeof ready>) => {
    if (!rows) return period ? t("areaDays.noneSeason", { when: when(period) }) : t("areaDays.none");
    // An answer stored before the field has no number
    if (!count) return "";
    return period ? tn("areaDays.countSeason", count, { when: when(period) }) : tn("areaDays.count", count);
  };
  return (
    <Page up={up}>
      {/* The Day page counts all time: without this the numbers here would seem wrong */}
      {limited && <p className="pb-3 text-sm text-text-muted">{t("area.planLimit")}</p>}
      <Heading title={title} className="text-2xl leading-tight font-extrabold tracking-tight wrap-anywhere hyphens-auto">
        {title}
      </Heading>
      {ready ? (
        <p data-figures className="pt-1 pb-1 text-text-muted tabular-nums">
          {sentence(ready)}
        </p>
      ) : error ? (
        <Failed error={error} texts={{ plan: t("area.planLimit") }} retry={retry} />
      ) : (
        <Loading />
      )}
      {/* Replaces the address, so that Back still leads to where the page was opened from */}
      {period !== "" && !limited && (
        <p>
          <Link className={link} to={{ search: "" }} replace>
            {t("line.allTime")}
          </Link>
        </p>
      )}
      {ready && ready.rows > 0 && <DayList query={days} area={id} />}
      {ready && !ready.rows && period === "" && (
        <Link className={`${action} mt-4 py-2`} to={areaPath}>
          {t("area.see")}
        </Link>
      )}
    </Page>
  );
}

export function AreaDaysPage() {
  const { id = "" } = useParams();
  return /^\d{1,15}$/.test(id) ? <AreaDaysView key={id} id={Number(id)} /> : <NotFoundPage />;
}
