import { useQuery } from "@tanstack/react-query";
import { useSearchParams } from "react-router";

import { type Area, areasQuery } from "../api/areas";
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

function Row({ area, unvisited }: { area: Area; unvisited: string }) {
  const country = countryName(area.country);
  const lines = [
    area.lifts.total ? tn("areas.lifts", area.lifts.total, { ridden: area.lifts.ridden }) : "",
    area.pistes.total ? tn("areas.pistes", area.pistes.total, { ridden: area.pistes.ridden }) : "",
  ].filter(Boolean);
  const visit = area.last_visit ? t("areas.lastVisit", { date: formatDate(area.last_visit, "UTC") }) : unvisited;
  return (
    <li className="border-b border-border last:border-0">
      {/* Until the area has its page here */}
      <a
        href={`/activities/skiarea/${area.id}/`}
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
      </a>
    </li>
  );
}

function Group({ title, areas, unvisited = "" }: { title: string; areas: Area[]; unvisited?: string }) {
  return (
    <>
      {title && <h2 className="pt-5 pb-2 font-semibold text-text-secondary">{title}</h2>}
      <ul className={`rounded-xl border border-border bg-bg-card ${title ? "" : "mt-4"}`}>
        {areas.map((area) => (
          <Row key={area.id} area={area} unvisited={unvisited} />
        ))}
      </ul>
    </>
  );
}

/** Visited areas first, then those a pass covers. One group alone has no heading, so its rows say what they are. */
function List({ areas, order, thisSeason }: { areas: Area[]; order: Order; thisSeason: boolean }) {
  const sorted = areas.toSorted(ORDERS[order].compare);
  const visited = sorted.filter((area) => area.last_visit);
  const rest = sorted.filter((area) => !area.last_visit);
  const both = visited.length > 0 && rest.length > 0;
  return (
    <>
      {visited.length > 0 && <Group title={both ? t("areas.visited") : ""} areas={visited} />}
      {rest.length > 0 && (
        <Group
          title={both ? t("areas.onPass") : ""}
          areas={rest}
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
  const query = useQuery({ ...areasQuery(asked, current ?? ""), enabled: current !== undefined });
  const limited = query.data?.limited ?? false;

  /** The choice goes into the address. Replaced, so that Back leaves the list instead of undoing each choice. */
  const choose = (name: string, value: string) =>
    setParams(
      (old) => {
        const next = new URLSearchParams(old);
        if (value) next.set(name, value);
        else next.delete(name);
        return next;
      },
      { replace: true, preventScrollReset: true },
    );

  const areas = query.data?.areas;
  return (
    <Page>
      <Heading title={t("areas.title")} className="text-2xl font-bold">
        {t("areas.title")}
      </Heading>
      <p className="pt-1 pb-3 text-sm text-text-muted">{t("areas.intro")}</p>
      <div className="flex flex-wrap items-center justify-between gap-3">
        {!limited && <SeasonSwitch thisSeason={asked} onChange={(value) => choose("season", value ? "this" : "")} />}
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
      {query.isError ? (
        <Failed error={query.error} texts={{}} retry={() => void query.refetch()} />
      ) : !areas ? (
        <Loading />
      ) : areas.length ? (
        <List areas={areas} order={order} thisSeason={asked || limited} />
      ) : (
        <div className="pt-4">
          <p>{t(asked || limited ? "areas.emptySeason" : "areas.empty")}</p>
          <a className={link} href="/activities/">
            {t("days.import")}
          </a>
        </div>
      )}
    </Page>
  );
}
