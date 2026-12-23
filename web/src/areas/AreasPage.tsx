import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { Link, useLocation, useNavigationType, useSearchParams } from "react-router";

import { allAreasQuery, type Area, seasonAreasQuery } from "../api/areas";
import { meQuery } from "../api/me";
import { Failed, Heading, link, Loading, Page } from "../app/ui";
import { formatDate } from "../format";
import { t, tn } from "../messages";
import { SeasonSwitch } from "./SeasonSwitch";

const ridden = ({ lifts, pistes }: Area) => lifts.ridden + pistes.ridden;
const total = ({ lifts, pistes }: Area) => lifts.total + pistes.total;
/** Areas with nothing mapped come after those with nothing ridden. */
const share = (area: Area) => (total(area) ? ridden(area) / total(area) : -1);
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

/** Filled is ridden, empty is left. The sentence above says the same. */
function Bar({ area }: { area: Area }) {
  return (
    <span aria-hidden="true" data-bar className="mt-2 block h-2.5 overflow-hidden rounded-full border border-text-faint">
      {ridden(area) > 0 && <span className="block h-full min-w-1.5 bg-text-primary" style={{ width: `${share(area) * 100}%` }} />}
    </span>
  );
}

function Row({ area, unvisited, search }: { area: Area; unvisited: string; search: string }) {
  const country = countryName(area.country);
  const lines = [
    area.lifts.total ? tn("areas.lifts", area.lifts.total, { ridden: area.lifts.ridden }) : "",
    area.pistes.total ? tn("areas.pistes", area.pistes.total, { ridden: area.pistes.ridden }) : "",
  ].filter(Boolean);
  const visit = area.last_visit ? t("areas.lastVisit", { date: formatDate(area.last_visit, "UTC") }) : unvisited;
  return (
    <li className="border-b border-border last:border-0">
      <Link
        to={`/areas/${area.id}${search}`}
        className="block px-4 py-3 focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-link"
      >
        <span className="flex items-start justify-between gap-3">
          <span className="min-w-0">
            <span className="block text-lg leading-tight font-bold">{area.name}</span>
            {country && <span className="block text-xs text-text-muted">{country}</span>}
          </span>
          {total(area) > 0 && ridden(area) === total(area) && (
            <span className="shrink-0 rounded-sm bg-text-primary px-1.5 py-1 text-xs leading-none font-bold text-bg-card">
              {t("areas.allRidden")}
            </span>
          )}
        </span>
        {total(area) ? (
          <>
            <span className="block pt-2 text-sm font-semibold tabular-nums">{lines.join(" · ")}</span>
            <Bar area={area} />
          </>
        ) : (
          <span className="block pt-2 text-sm text-text-muted">{t("areas.nothingMapped")}</span>
        )}
        {visit && <span className="block pt-2 text-xs text-text-muted">{visit}</span>}
      </Link>
    </li>
  );
}

function Group({ title, areas, search, unvisited = "" }: { title: string; areas: Area[]; search: string; unvisited?: string }) {
  return (
    <>
      {title && <h2 className="pt-5 pb-2 font-semibold text-text-secondary">{title}</h2>}
      <ul className={`rounded-xl border border-border bg-bg-card ${title ? "" : "mt-4"}`}>
        {areas.map((area) => (
          <Row key={area.id} area={area} unvisited={unvisited} search={search} />
        ))}
      </ul>
    </>
  );
}

/** A line ridden from a day next door counts as a visit: the area is not one that is still to visit. */
const isVisited = (area: Area) => area.last_visit !== null || ridden(area) > 0;

/** Visited areas first, then those a pass covers. One group alone has no heading, so its rows say what they are. */
function List({ areas, order, thisSeason }: { areas: Area[]; order: Order; thisSeason: boolean }) {
  const sorted = areas.toSorted(ORDERS[order].compare);
  const visited = sorted.filter(isVisited);
  const rest = sorted.filter((area) => !isVisited(area));
  const both = visited.length > 0 && rest.length > 0;
  // The area's page shows the period of the row
  const search = thisSeason ? "?season=this" : "";
  return (
    <>
      {visited.length > 0 && <Group title={both ? t("areas.visited") : ""} areas={visited} search={search} />}
      {rest.length > 0 && (
        <Group
          title={both ? t(thisSeason ? "areas.onPassSeason" : "areas.onPass") : ""}
          areas={rest}
          search={search}
          unvisited={both ? "" : t(thisSeason ? "areas.notVisitedSeason" : "areas.notVisited")}
        />
      )}
    </>
  );
}

export function AreasPage() {
  const [params, setParams] = useSearchParams();
  const sort = params.get("sort");
  const order: Order = isOrder(sort) ? sort : "recent";
  const asked = params.get("season") === "this";
  const current = useQuery(meQuery).data?.current_season;
  const all = useQuery(allAreasQuery);
  const limited = all.data === null;
  const thisSeason = asked || limited;
  const season = useQuery({ ...seasonAreasQuery(current ?? ""), enabled: thisSeason && current !== undefined });
  // The period a switch asked for. The address follows a render later: until then nothing is announced
  const [switchedTo, setSwitchedTo] = useState<boolean>();

  // A switch marks the entry it replaces. A load, reload, Back or Forward is no replacement, whatever the entry holds
  const location = useLocation();
  const replaced = useNavigationType() === "REPLACE";
  const justSwitched = replaced && location.state?.switched === true;

  /** The choice goes into the address. Replaced, so that Back leaves the list instead of undoing each choice. */
  const choose = (name: string, value: string) =>
    setParams(
      (old) => {
        const next = new URLSearchParams(old);
        if (value) next.set(name, value);
        else next.delete(name);
        return next;
      },
      // A change of the order keeps the mark of the switch before it, unless the entry was left and come back to
      { replace: true, preventScrollReset: true, state: name === "season" ? { switched: true } : replaced ? location.state : null },
    );

  const chosen = thisSeason ? season : all;
  // The other period's rows stand in only right after a switch, while the chosen one loads for the first time
  const borrowed = justSwitched && !chosen.isFetched ? (thisSeason ? all : season).data : undefined;
  const areas = chosen.data ?? borrowed;
  return (
    <Page>
      <Heading title={t("areas.title")} className="text-2xl font-bold">
        {t("areas.title")}
      </Heading>
      <p className="pt-1 pb-3 text-sm text-text-muted">{t("areas.intro")}</p>
      {/* Says what a switch of the season brought, to screen readers only */}
      <output data-count className="sr-only">
        {switchedTo === thisSeason && chosen.data ? tn(thisSeason ? "areas.countSeason" : "areas.countAll", chosen.data.length) : ""}
      </output>
      {/* Nothing until the plan is known: the switch would come and go */}
      {!all.isFetched ? (
        <Loading />
      ) : (
        <>
          <div className="flex flex-wrap items-center justify-between gap-3">
            {!limited && (
              <SeasonSwitch
                thisSeason={asked}
                onChange={(value) => {
                  setSwitchedTo(value);
                  choose("season", value ? "this" : "");
                }}
              />
            )}
            <label className="flex items-center gap-2 text-sm text-text-muted">
              {t("areas.order")}
              <select
                value={order}
                onChange={(event) => choose("sort", event.target.value === "recent" ? "" : event.target.value)}
                className="min-h-11 rounded-lg border border-border-strong bg-bg-card px-2 font-semibold text-text-primary focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-link"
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
          {areas ? (
            areas.length ? (
              <List areas={areas} order={order} thisSeason={thisSeason} />
            ) : (
              <div className="pt-4">
                <p>{t(thisSeason ? "areas.emptySeason" : "areas.empty")}</p>
                <a className={link} href="/activities/">
                  {t("days.import")}
                </a>
              </div>
            )
          ) : chosen.isError ? (
            <Failed error={chosen.error} texts={{}} retry={() => void chosen.refetch()} />
          ) : (
            <Loading />
          )}
        </>
      )}
    </Page>
  );
}
