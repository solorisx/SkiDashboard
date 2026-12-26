import { queryOptions, useQuery } from "@tanstack/react-query";
import { useCallback, useEffect, useState } from "react";
import { Link, useLocation, useNavigationType, useSearchParams } from "react-router";

import { allAreasQuery, allTotalsQuery, type Area, searched, seasonAreasQuery, seasonTotalsQuery } from "../api/areas";
import { reloadOnceAnswered } from "../api/client";
import { meQuery } from "../api/me";
import { Lead } from "../app/look";
import { columns, Failed, Heading, link, Loading, Page } from "../app/ui";
import { formatDate } from "../format";
import { t, tn } from "../messages";
import { areaLead } from "./lead";
import { MovedNote } from "./MovedNote";
import { isPast, labelOf, type Period, periodOf, searchOf, short, when } from "./period";
import { SeasonSelect } from "./SeasonSelect";
import { AllRidden, Bar, isVisited, ridden, share, total, Totals } from "./Totals";

// Fetched when the page is first shown, not with the app
const searchScreen = queryOptions({
  queryKey: ["screen", "area-search"],
  queryFn: () => import("./AreaSearch"),
  staleTime: Infinity,
  gcTime: Infinity,
  structuralSharing: false,
  retry: false,
});

/** In the room of the search field, while it loads and where it didn't: nothing below moves. */
function SearchRoom({ failed, searching }: { failed: boolean; searching: boolean }) {
  return (
    <>
      <div className="pb-3 max-sm:pb-2">
        <div className={`rounded-xl border ${failed ? "border-border bg-bg-card" : "border-transparent"}`}>
          {failed ? (
            <div role="alert" className="flex min-h-11 flex-wrap items-center justify-between gap-x-3 px-3">
              <p>{t("search.failed")}</p>
              <button type="button" className={link} onClick={() => void reloadOnceAnswered()}>
                {t("app.retry")}
              </button>
            </div>
          ) : (
            <div className="min-h-11" />
          )}
        </div>
      </div>
      {!failed && searching && <Loading />}
    </>
  );
}

const byName = (a: Area, b: Area) => a.name.localeCompare(b.name, "en") || a.id - b.id;

const ORDERS = {
  recent: {
    label: t("areas.order.recent"),
    // Never visited last
    compare: (a: Area, b: Area) => (b.last_visit ?? "").localeCompare(a.last_visit ?? "") || byName(a, b),
  },
  complete: { label: t("areas.order.complete"), compare: (a: Area, b: Area) => share(b) - share(a) || byName(a, b) },
  name: { label: t("areas.order.name"), compare: byName },
};
type Order = keyof typeof ORDERS;
const isOrder = (value: string | null): value is Order => value !== null && Object.hasOwn(ORDERS, value);

const countries = new Intl.DisplayNames(["en"], { type: "region" });
const countryName = (code: string | null) => (code && /^[A-Z]{2}$/.test(code) ? countries.of(code) : null);

function Row({ area, unvisited, search }: { area: Area; unvisited: string; search: string }) {
  const country = countryName(area.country);
  const lines = [
    area.lifts.total ? tn("areas.lifts", area.lifts.total, { ridden: area.lifts.ridden }) : "",
    area.pistes.total ? tn("areas.pistes", area.pistes.total, { ridden: area.pistes.ridden }) : "",
  ].filter(Boolean);
  // Ridden from a day next door counts as a visit, without a date
  const visit = area.last_visit ? t("areas.lastVisit", { date: formatDate(area.last_visit, "UTC") }) : ridden(area) ? "" : unvisited;
  return (
    <li className="border-b border-border last:border-0">
      <Link
        to={`/areas/${area.id}${search}`}
        className="block px-4 py-3 focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-link"
      >
        {/* With large text the badge goes below the name instead of squeezing it */}
        <span className="flex flex-wrap items-start justify-between gap-x-3 gap-y-1">
          <span className="min-w-0 flex-1 basis-40">
            <span className="block text-lg leading-tight font-bold">{area.name}</span>
            {country && <span className="block text-xs text-text-muted">{country}</span>}
          </span>
          <AllRidden of={area} />
        </span>
        {total(area) ? (
          <>
            <span className="block pt-2 text-sm font-semibold tabular-nums">{lines.join(" · ")}</span>
            <Bar of={area} />
          </>
        ) : (
          <span className="block pt-2 text-sm text-text-muted">{t("areas.nothingMapped")}</span>
        )}
        {/* Not at 0, which says nothing in a row. A stored answer can be older than the share */}
        {area.pistes.share ? (
          <span className="flex flex-wrap justify-between gap-x-3 pt-2 text-xs text-text-muted">
            <span className="text-text-secondary tabular-nums">{t("areas.length", { share: area.pistes.share })}</span>
            {visit && <span>{visit}</span>}
          </span>
        ) : (
          visit && <span className="block pt-2 text-xs text-text-muted">{visit}</span>
        )}
      </Link>
    </li>
  );
}

function Group({ title, areas, search, unvisited = "" }: { title: string; areas: Area[]; search: string; unvisited?: string }) {
  return (
    <>
      {title && <h2 className="pt-5 pb-2 max-sm:pt-4 font-semibold text-text-secondary">{title}</h2>}
      <ul className={`rounded-xl border border-border bg-bg-card ${title ? "" : "mt-4"}`}>
        {areas.map((area) => (
          <Row key={area.id} area={area} unvisited={unvisited} search={search} />
        ))}
      </ul>
    </>
  );
}

const notVisited = (period: Period) => (period ? t("areas.notVisitedSeason", { when: when(period) }) : t("areas.notVisited"));

/**
 * Visited areas first, then those a pass covers. One group alone has no heading of its own, so its rows say what they
 * are; `alone` is its heading where something else stands above it.
 */
function List({ areas, order, period, alone }: { areas: Area[]; order: Order; period: Period; alone: string }) {
  const sorted = areas.toSorted(ORDERS[order].compare);
  const visited = sorted.filter(isVisited);
  const rest = sorted.filter((area) => !isVisited(area));
  const both = visited.length > 0 && rest.length > 0;
  // The area's page shows the period of the row
  const search = searchOf(period);
  return (
    <>
      {visited.length > 0 && <Group title={both ? t("areas.visited") : alone} areas={visited} search={search} />}
      {rest.length > 0 && (
        <Group
          title={both ? (period ? t("areas.onPassSeason", { when: when(period) }) : t("areas.onPass")) : alone}
          areas={rest}
          search={search}
          unvisited={both ? "" : notVisited(period)}
        />
      )}
    </>
  );
}

/** How long the list waits for its totals before it shows without them. */
const TOTALS_WAIT_MS = 1000;

/** True once a wait for the same thing has lasted that long. */
function useOverdue(what: string, waiting: boolean) {
  const [overdue, setOverdue] = useState<string>();
  useEffect(() => {
    if (!waiting) return;
    const timer = setTimeout(() => setOverdue(what), TOTALS_WAIT_MS);
    return () => clearTimeout(timer);
  }, [what, waiting]);
  return waiting && overdue === what;
}

/** The choice of season and pass an announcement belongs to. */
const choiceKey = (period: Period, pass: string | null) => `${period}|${pass ?? ""}`;

export function AreasPage() {
  const [params, setParams] = useSearchParams();
  const sort = params.get("sort");
  const order: Order = isOrder(sort) ? sort : "recent";
  const pass = params.get("pass");
  const current = useQuery(meQuery).data?.current_season;
  const asked = periodOf(params.get("season"), current);
  const all = useQuery(allAreasQuery);
  const limited = all.data === null;
  // A limited plan has this season only, whatever the address says
  const period = limited ? "this" : asked;
  const seasonLabel = labelOf(period, current);
  const forSeason = seasonLabel !== "";
  const season = useQuery({ ...seasonAreasQuery(seasonLabel), enabled: forSeason });
  const allTotals = useQuery({ ...allTotalsQuery, enabled: period === "" });
  const seasonTotals = useQuery({ ...seasonTotalsQuery(seasonLabel), enabled: forSeason });
  // The periods whose rows and whose totals were shown last: only these may stand in for another that is loading
  const [rowsBefore, setRowsBefore] = useState<Period>();
  const [totalsBefore, setTotalsBefore] = useState<Period>();
  const seasonRowsBefore = useQuery({ ...seasonAreasQuery(labelOf(rowsBefore ?? "", current)), enabled: false });
  const seasonOfRowsTotals = useQuery({ ...seasonTotalsQuery(labelOf(rowsBefore ?? "", current)), enabled: false });
  const seasonTotalsBefore = useQuery({ ...seasonTotalsQuery(labelOf(totalsBefore ?? "", current)), enabled: false });
  // What the last choice on this page asked for. The address follows a render later: until then nothing is announced
  const [wanted, setWanted] = useState<string>();

  // A switch marks the entry it replaces. A load, reload, Back or Forward is no replacement, whatever the entry holds
  const location = useLocation();
  const replaced = useNavigationType() === "REPLACE";
  const justSwitched = replaced && location.state?.switched === true;

  /** The choice goes into the address. Replaced, so that Back leaves the list instead of undoing each choice. */
  const choose = useCallback(
    (name: string, value: string) =>
      setParams(
        (old) => {
          const next = new URLSearchParams(old);
          if (value) next.set(name, value);
          else next.delete(name);
          return next;
        },
        // Another choice keeps the mark of the switch before it, unless the entry was left and come back to
        { replace: true, preventScrollReset: true, state: name === "season" ? { switched: true } : replaced ? location.state : null },
      ),
    [setParams, replaced, location.state],
  );
  const search = useCallback((text: string) => choose("q", text), [choose]);

  // What an old address left for this opening. It goes out of the address, so that a reload or Back finds none
  const [moved] = useState(() => params.getAll("from").join() === "statistics");
  useEffect(() => {
    if (params.has("from")) choose("from", "");
  }, [params, choose]);

  const q = searched(params.get("q") ?? "");
  const searchModule = useQuery(searchScreen);

  // The rows and totals of a period come as one: neither moves the other, and both are of the same period. Totals
  // that fail or take long don't hold the rows back
  const chosen = period ? season : all;
  const chosenTotals = period ? seasonTotals : allTotals;
  const unanswered = !chosenTotals.isFetched && chosenTotals.failureCount === 0;
  const late = useOverdue(period, Boolean(chosen.data) && unanswered);
  const waiting = unanswered && !late;
  const ready = Boolean(chosen.data) && !waiting;
  if (ready && rowsBefore !== period) setRowsBefore(period);
  if (ready && chosenTotals.data && totalsBefore !== period) setTotalsBefore(period);
  // Those shown before stand in only right after a switch, while the chosen ones load for the first time
  const loading = !chosen.isFetched || (Boolean(chosen.data) && waiting);
  const other = rowsBefore === "" ? all : seasonRowsBefore;
  const borrow = !ready && justSwitched && loading && rowsBefore !== undefined && Boolean(other.data);
  const shownPeriod = borrow ? rowsBefore! : period;
  const areas = borrow ? other.data : ready ? chosen.data : undefined;
  const totals = !borrow ? chosenTotals : rowsBefore === "" ? allTotals : seasonOfRowsTotals;
  // While the totals of the shown period aren't there, those shown before keep their room: the headline and the cards
  // of the passes stay where they are, with none of the figures. A chosen pass stays chosen
  const room = totals.data ?? (totalsBefore === "" ? allTotals : seasonTotalsBefore).data ?? undefined;
  const pending = !totals.data && room !== undefined;
  // A pass whose network has no covered area has nothing to show
  const passes = room?.passes.filter((found) => found.area_ids.length > 0) ?? [];
  // An unknown name, or one of another period, shows all
  const chosenPass = passes.some((found) => found.name === pass) ? pass : null;
  const onPass = new Set(passes.filter((found) => found.name === chosenPass).flatMap((found) => found.area_ids));
  const shown = chosenPass === null ? areas : areas?.filter((area) => onPass.has(area.id));

  // Totals and passes stand beside the list, also while they load or failed. Without them the list is all there is
  const beside = room ? total(room) > 0 || passes.length > 0 : chosenTotals.isFetching || chosenTotals.isError;
  // A season without areas keeps the width of all time, or the choice above the list would move under the mouse
  const wide = !areas || (areas.length ? beside : Boolean(all.data?.length));

  // Of all areas of the period, whichever pass is chosen
  const lead = areas ? areaLead(areas, shownPeriod) : null;
  const leadLoading = !areas && !chosen.isError;

  let count = "";
  // With a pass chosen, only its totals say which areas to count
  if (!q && ready && shown && wanted === choiceKey(period, pass) && (pass === null || (chosenTotals.isFetched && !pending))) {
    const found = chosenPass === null ? "" : "Pass";
    count = period
      ? tn(`areas.count${found}Season`, shown.length, { pass: chosenPass ?? "", when: when(period) })
      : tn(chosenPass === null ? "areas.countAll" : "areas.countPass", shown.length, { pass: chosenPass ?? "" });
  }
  return (
    <Page wide={wide}>
      <Lead>
        <Heading title={t("areas.title")} className="text-base font-semibold text-text-muted">
          {t("areas.title")}
        </Heading>
        {lead || leadLoading ? (
          // While loading, the room of the lines most sentences take: two on a phone
          <p data-lead className={`box-content min-h-[1lh] pt-1 sm:pb-3 ${lead ? "" : "max-sm:min-h-[2lh]"} text-[length:max(1rem,min(1.75rem,9vw))] leading-tight font-extrabold tracking-tight text-balance wrap-break-word hyphens-auto`}>
            {lead?.to ? (
              <Link to={lead.to} className="underline decoration-border-strong decoration-2 underline-offset-4 focus-visible:outline-2 focus-visible:outline-link">
                {lead.text}
              </Link>
            ) : (
              lead?.text
            )}
          </p>
        ) : (
          <p className="pt-1 text-sm text-text-muted sm:pb-3">{t("areas.intro")}</p>
        )}
      </Lead>
      {moved && <MovedNote />}
      {searchModule.data ? (
        <searchModule.data.default
          q={q}
          search={search}
          // All time, or this season where the plan has no all time: not what the switch says
          season={!all.isFetched ? undefined : limited ? current : ""}
          renderRows={(hits) => <Group title="" areas={hits} search={limited ? "?season=this" : ""} unvisited={notVisited(limited ? "this" : "")} />}
        />
      ) : (
        <SearchRoom failed={searchModule.isError} searching={q !== ""} />
      )}
      {/* Says what a choice of the season or a pass brought, to screen readers only */}
      <output data-count className="sr-only">
        {count}
      </output>
      {/* Nothing until the plan is known: the switch would come and go. A search takes the place of all of it */}
      {q ? null : !all.isFetched ? (
        <Loading />
      ) : (
        <>
          {/* On a phone in one row, where they fit: the list should start high up */}
          <div className="flex flex-wrap items-center justify-between gap-3 max-sm:gap-2">
            {!limited && (
              <SeasonSelect
                className="max-sm:flex-[1_1_8.5rem]"
                period={asked}
                onChange={(value) => {
                  setWanted(choiceKey(value, pass));
                  choose("season", value);
                }}
              />
            )}
            <label className="flex max-w-full items-center justify-end gap-2 text-sm text-text-muted max-sm:flex-[1_1_8.5rem]">
              <span className="max-sm:sr-only">{t("areas.order")}</span>
              <select
                value={order}
                onChange={(event) => choose("sort", event.target.value === "recent" ? "" : event.target.value)}
                className="min-h-11 rounded-lg border border-border-strong bg-bg-card px-2 max-sm:w-full max-sm:min-w-[min(8.5rem,100%)] font-semibold text-text-primary focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-link"
              >
                {Object.entries(ORDERS).map(([value, { label }]) => (
                  <option key={value} value={value}>
                    {label}
                  </option>
                ))}
              </select>
            </label>
          </div>
          {/* A failed refetch leaves the list that is there */}
          {areas && shown ? (
            areas.length ? (
              <div className={wide ? columns.areas : undefined}>
                <div>
                <Totals
                  totals={room}
                  pending={pending}
                  passes={passes}
                  chosen={chosenPass}
                  period={shownPeriod}
                  failed={totals.isError}
                  fetching={totals.isFetching}
                  retry={() => void totals.refetch()}
                  choose={(name) => {
                    setWanted(choiceKey(period, name));
                    choose("pass", name ?? "");
                  }}
                />
                </div>
                <div>
                <List
                  areas={shown}
                  order={order}
                  period={shownPeriod}
                  // Under the cards of the passes the rows would look like one more of them
                  alone={passes.length ? t(chosenPass === null ? "areas.yours" : "areas.onThisPass") : ""}
                />
                </div>
              </div>
            ) : (
              <div className="pt-4">
                <p>
                  {isPast(shownPeriod) ? t("areas.emptyPast", { season: short(shownPeriod) }) : t(shownPeriod ? "areas.emptySeason" : "areas.empty")}
                </p>
                <Link className={link} to="/import">
                  {t("days.import")}
                </Link>
              </div>
            )
          ) : chosen.isError && !chosen.data ? (
            <Failed error={chosen.error} texts={{}} retry={() => void chosen.refetch()} />
          ) : (
            <Loading />
          )}
        </>
      )}
    </Page>
  );
}
