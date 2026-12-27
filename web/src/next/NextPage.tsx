import { useQuery } from "@tanstack/react-query";
import { type ReactNode, useEffect, useMemo, useRef, useState } from "react";
import { Link, useLocation, useSearchParams } from "react-router";

import { allNextQuery, allRiddenQuery, areaMapQuery, type Next, seasonNextQuery, seasonRiddenQuery } from "../api/areas";
import { meQuery } from "../api/me";
import { Lead } from "../app/look";
import { SIGNPOST } from "../app/Nav";
import { action, columns, Failed, Heading, link, Loading, Page } from "../app/ui";
import { joinLines, type Line, middle } from "../areas/pistes";
import { formatDate } from "../format";
import { Boxes } from "../lines/Boxes";
import { gradeOf, LiftSign, liftType, PisteSign, schemeAt } from "../lines/signs";
import { t, tn } from "../messages";
import { allRidden, highlights, lineName, type Order, rank, type Ranked } from "./rank";

const ORDERS: Order[] = ["most", "never", "nearly"];
/** Rows under the card before "Show all". */
const ROWS = 10;
/** Up to here "finish it" is a fair thing to say. */
const FINISHABLE = 10;

const two = (value: number) => String(value).padStart(2, "0");

/** Tomorrow by the phone's date, not UTC's. */
function tomorrow() {
  const day = new Date();
  day.setDate(day.getDate() + 1);
  return `${day.getFullYear()}-${two(day.getMonth() + 1)}-${two(day.getDate())}`;
}

/** A date that exists. Not before 2000: a year is typed one digit at a time. */
const isDay = (value: string | null): value is string =>
  value !== null &&
  /^[2-9]\d{3}-\d{2}-\d{2}$/.test(value) &&
  !Number.isNaN(Date.parse(value)) &&
  new Date(value).toISOString().startsWith(value);

const day = (date: string) => formatDate(date, "UTC");

/** The native date field. It keeps what is being typed until that is a day. */
function DayField({ date, choose }: { date: string; choose: (date: string) => void }) {
  const [field, setField] = useState({ date, value: date });
  if (field.date !== date) setField({ date, value: date });
  return (
    <label className="ml-auto max-w-full">
      <span className="sr-only">{t("next.day")}</span>
      <input
        type="date"
        value={field.value}
        onChange={(event) => {
          const { value } = event.target;
          setField({ date, value });
          if (isDay(value)) choose(value);
        }}
        onBlur={() => setField({ date, value: date })}
        className="min-h-11 max-w-full rounded-lg border border-border-strong bg-bg-card px-2 font-semibold text-text-primary focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-link"
      />
    </label>
  );
}

/** Which passes cover the area, when there are several, and the days they allow there. */
function passText(area: Ranked, several: boolean) {
  if (several) {
    return area.passes
      .map(({ name, max_days }) => (max_days === null ? name : tn("next.passLimit", max_days, { pass: name })))
      .join(" · ");
  }
  const limit = area.passes[0]?.max_days;
  return limit ? tn("next.limit", limit) : "";
}

const lineRow = "flex h-8 items-center gap-3 @max-[14rem]:h-auto @max-[14rem]:flex-col @max-[14rem]:items-start @max-[14rem]:gap-1 @max-[14rem]:py-1";

/** Four of the lines left in the area, by name. Their room is kept while they load; if that fails they are left out. */
function Lines({ id, season }: { id: number; season: string }) {
  const map = useQuery(areaMapQuery(id));
  const all = useQuery({ ...allRiddenQuery(id), enabled: !season });
  const ofSeason = useQuery({ ...seasonRiddenQuery(id, season), enabled: Boolean(season) });
  const ridden = season ? ofSeason : all;
  const scheme = useMemo(() => map.data && schemeAt(...middle(map.data.boundary)), [map.data]);
  const lines = useMemo(
    () => (map.data && ridden.data && scheme ? highlights(joinLines(map.data, ridden.data), scheme) : undefined),
    [map.data, ridden.data, scheme],
  );
  if ((!map.data && map.isError) || (!ridden.data && ridden.isError) || ridden.data === null) return null;
  if (!lines || !scheme) {
    return (
      <div aria-hidden="true" data-room className="pt-3">
        {[0, 1, 2, 3].map((i) => (
          <div key={i} className={lineRow}>
            <span className="size-6 rounded-full bg-border" />
            <span className="h-3 w-40 max-w-full rounded-full bg-border" />
          </div>
        ))}
      </div>
    );
  }
  const what = (line: Line) => ("lift" in line ? liftType(line.lift).text : gradeOf(line.piste.difficulty, scheme).text);
  return (
    <>
      <h3 className="sr-only">{t("next.lines")}</h3>
      <ul data-lines className="@container pt-3">
        {lines.map((line) => (
          <li key={`${"lift" in line}-${line.id}`} className={lineRow}>
            {"lift" in line ? <LiftSign lift={line.lift} /> : <PisteSign piste={line.piste} scheme={scheme} />}
            <span className="min-w-0 truncate font-semibold @max-[14rem]:whitespace-normal">
              <span className="sr-only">{what(line)} </span>
              {lineName(line)}
            </span>
          </li>
        ))}
      </ul>
    </>
  );
}

type Shown = { area: Ranked; search: string; season: string; several: boolean };

/** The first of the order: what is left there, why it is first, and some of it by name. */
function Card({ area, search, season, several, reason }: Shown & { reason: string }) {
  const parts = [
    area.liftsLeft ? tn("count.lifts", area.liftsLeft) : "",
    area.pistesLeft ? tn("count.pistes", area.pistesLeft) : "",
  ].filter(Boolean);
  const passes = passText(area, several);
  return (
    <section data-card className="mt-2 rounded-xl border border-border bg-bg-card px-4 py-3">
      <h2 className="text-2xl leading-tight font-extrabold tracking-tight">{area.name}</h2>
      {/* The words stand beside the figure, on two lines if need be, unless large text leaves no room */}
      <p className="flex flex-wrap items-center gap-x-3 py-1">
        <span className="text-[2.5rem] leading-none font-extrabold tabular-nums">{area.left}</span>
        <span className="min-w-0 flex-1 basis-32 text-sm leading-snug font-semibold">
          {t(season ? "next.leftSeason" : "next.left", { what: parts.join(t("list.separator")) })}
        </span>
      </p>
      {/* In one paragraph: the second sentence starts where the first ends, and the button stays higher */}
      <p className="text-sm text-text-secondary">
        {reason} {passes && <span className="text-text-muted">{passes}</span>}
      </p>
      <div className="pt-3">
        <Boxes ridden={area.lifts.ridden} total={area.lifts.total} />
        <p className="pt-1 text-xs text-text-muted">{tn("next.liftsRidden", area.lifts.total, { ridden: area.lifts.ridden })}</p>
      </div>
      <Lines key={area.id} id={area.id} season={season} />
      <Link to={`/areas/${area.id}${search}`} className={`${action} mt-3 w-full justify-center`}>
        {tn("next.seeAll", area.left)}
      </Link>
    </section>
  );
}

function Row({ area, place, search, season, several }: Shown & { place: number }) {
  const ridden = area.lifts.ridden + area.pistes.ridden;
  const visit = area.last_visit
    ? t("areas.lastVisit", { date: day(area.last_visit) })
    : ridden
      ? t("next.someRidden", { count: ridden })
      : t(season ? "areas.notVisitedSeason" : "next.neverVisited");
  const passes = passText(area, several);
  return (
    <li className="border-b border-border first:*:rounded-t-xl last:border-0 last:*:rounded-b-xl">
      <Link
        to={`/areas/${area.id}${search}`}
        className="flex min-h-14 flex-wrap items-center gap-x-3 px-4 py-2 focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-link"
      >
        <span className="min-w-5 text-sm text-text-muted tabular-nums">{place}</span>
        <span className="min-w-0 flex-1 basis-32">
          <span className="block leading-tight font-bold">{area.name}</span>
          <span className="block text-xs text-text-muted">{[visit, passes].filter(Boolean).join(" · ")}</span>
        </span>
        <span className="ml-auto shrink-0 text-sm text-text-muted">
          <span className="text-lg font-extrabold text-text-primary tabular-nums">{area.left}</span> {t("next.rowLeft")}
        </span>
      </Link>
    </li>
  );
}

/** What the page says where there is no ranking to show, or above one that is not the passes'. */
function Note({ children }: { children: ReactNode }) {
  return (
    <div data-note className="mt-3 flex gap-3 rounded-xl border border-border bg-bg-card p-4">
      <svg aria-hidden="true" viewBox="0 0 24 24" className="size-6 shrink-0 fill-none stroke-current stroke-2 text-text-muted" strokeLinecap="round" strokeLinejoin="round">
        <path d={SIGNPOST} />
      </svg>
      <div className="min-w-0 flex-1">{children}</div>
    </div>
  );
}

/** What stands above the ranking when no pass is valid on the day. */
function NoPass({ data, date, go }: { data: Next; date: string; go: (date: string) => void }) {
  const known = data.areas.length > 0;
  const { upcoming } = data;
  const addPass = (
    <Link className={known ? link : action} to="/passes/new">
      {t("next.addPass")}
    </Link>
  );
  if (upcoming) {
    return (
      <Note>
        <p className="pb-3">
          {t("next.later", { pass: upcoming.name || t("next.aPass"), date: day(upcoming.valid_from) })}
          {known && ` ${t("next.areasKnown")}`}
        </p>
        <button type="button" className={action} onClick={() => go(upcoming.valid_from)}>
          {t("next.goTo", { date: day(upcoming.valid_from) })}
        </button>
      </Note>
    );
  }
  return (
    <Note>
      {known ? (
        <>
          <p>
            {t("next.noPass", { date: day(date) })} {t("next.areasKnown")}
          </p>
          {addPass}
        </>
      ) : (
        <>
          <p className="pb-3">{t("next.start")}</p>
          {addPass}
          <Link className={`${link} mt-2 flex`} to="/import">
            {t("days.import")}
          </Link>
        </>
      )}
    </Note>
  );
}

/** Why the first area is first. */
export function reasonOf(ranked: Ranked[], order: Order, data: Next, several: boolean, season: string) {
  const first = ranked[0]!;
  const count = ranked.length;
  if (order === "nearly") return first.left <= FINISHABLE ? t("next.nearly", { count: first.left }) : t("next.closest");
  if (order === "never") {
    if (count === 1) return t(season ? "next.neverOnlySeason" : "next.neverOnly");
    return t(season ? "next.neverSeason" : "next.never", { count });
  }
  if (!data.on_pass) return tn("next.most.known", count);
  if (several) return tn("next.most.passes", count);
  const pass = first.passes[0]?.name;
  // A pass for one area has that area's name: "on your pass" says it
  return pass && pass !== first.name ? tn("next.most.pass", count, { pass }) : tn("next.most.ownPass", count);
}

function Answer({
  data,
  order,
  date,
  season,
  go,
  wide,
}: {
  data: Next;
  order: Order;
  date: string;
  season: string;
  go: (date: string) => void;
  wide: boolean;
}) {
  const [params, setParams] = useSearchParams();
  // Kept with the history entry, so that Back from an area finds the long list again
  const all = useLocation().state?.all === true;
  const list = useRef<HTMLOListElement>(null);
  const expanded = useRef(false);
  useEffect(() => {
    if (!expanded.current || !all) return;
    expanded.current = false;
    list.current?.children[ROWS]?.querySelector("a")?.focus({ preventScroll: true });
  }, [all]);

  const ranked = rank(data.areas, order);
  const nothingLeft = data.areas.length > 0 && rank(data.areas, "most").length === 0;
  const several = new Set(data.areas.flatMap((area) => area.passes.map((pass) => pass.name))).size > 1;
  const done = allRidden(data.areas);
  const search = season ? "?season=this" : "";
  const unmapped = data.unmapped > 0 ? tn(data.on_pass ? "next.unmapped" : "next.unmappedKnown", data.unmapped) : "";
  // Nothing else says anything: this is then what the page has to say
  const onlyUnmapped = data.on_pass && data.areas.length === 0 && unmapped !== "";
  const shown = { search, season, several };
  return (
    <>
      {season && <p className="pt-3 text-sm text-text-muted">{t("area.planLimit")}</p>}
      {!data.on_pass && <NoPass data={data} date={date} go={go} />}
      {ranked.length > 0 ? (
        <div className={wide ? columns.equal : undefined}>
          <Card area={ranked[0]!} {...shown} reason={reasonOf(ranked, order, data, several, season)} />
          {ranked.length > 1 && (
            <div>
              <h2 className="pt-4 pb-1.5 font-semibold text-text-secondary">{t("next.then")}</h2>
              <ol ref={list} start={2} className="rounded-xl border border-border bg-bg-card">
                {ranked.slice(1, all ? undefined : ROWS + 1).map((area, i) => (
                  <Row key={area.id} area={area} place={i + 2} {...shown} />
                ))}
              </ol>
              {!all && ranked.length > ROWS + 1 && (
                <button
                  type="button"
                  className={`${action} mt-3 w-full justify-center`}
                  onClick={() => {
                    expanded.current = true;
                    setParams(params, { replace: true, preventScrollReset: true, state: { all: true } });
                  }}
                >
                  {t("next.showAll", { count: ranked.length })}
                </button>
              )}
            </div>
          )}
        </div>
      ) : onlyUnmapped ? (
        <Note>
          <p>{unmapped}</p>
        </Note>
      ) : (
        data.areas.length > 0 && (
          <Note>
            <p>
              {nothingLeft
                ? t(data.on_pass ? "next.allRidden" : "next.allRiddenKnown")
                : // An area with all ridden was started, but is in no order
                  t(order === "never" ? "next.noneNever" : done ? "next.noneNearlyOther" : "next.noneNearly")}
            </p>
          </Note>
        )
      )}
      <div className="space-y-2 pt-5 text-sm text-text-muted">
        {done > 0 && !nothingLeft && <p>{tn("next.allRiddenCount", done)}</p>}
        {unmapped && !onlyUnmapped && <p>{unmapped}</p>}
        {(data.areas.length > 0 || data.unmapped > 0) && <p>{t("next.notOpen")}</p>}
      </div>
      {ranked.length > 0 && <p className="mt-6 border-t border-border pt-4 text-sm text-text-muted">{t("day.osm")}</p>}
    </>
  );
}

export function NextPage() {
  const [params, setParams] = useSearchParams();
  const asked = params.get("date");
  const date = isDay(asked) ? asked : tomorrow();
  const wanted = ORDERS.find((order) => order === params.get("order")) ?? "most";
  const current = useQuery(meQuery).data?.current_season;
  const all = useQuery(allNextQuery(date));
  const limited = all.data === null;
  const ofSeason = useQuery({ ...seasonNextQuery(date, current ?? ""), enabled: limited && current !== undefined });
  const chosen = limited ? ofSeason : all;
  // Only this day's answer: the queries are by day, so a late one for another day lands elsewhere
  const data = chosen.data ?? undefined;
  // Without a pass the areas are the visited ones: none of them was never visited
  const never = data?.on_pass !== false;
  const order = wanted === "never" && !never ? "most" : wanted;
  const [picked, setPicked] = useState(false);

  /** The choice goes into the address. Replaced, so that Back leaves the page instead of undoing each choice. */
  const choose = (name: "date" | "order", value: string) => {
    setPicked(true);
    setParams(
      (old) => {
        const next = new URLSearchParams(old);
        if (name === "order" && value === "most") next.delete(name);
        else next.set(name, value);
        return next;
      },
      { replace: true, preventScrollReset: true },
    );
  };

  const first = data && rank(data.areas, order)[0];
  // Two columns with a second area, whatever the order shows; while loading as before, or the choice above would move
  const [second, setSecond] = useState(true);
  if (data && second !== rank(data.areas, "most").length > 1) setSecond(!second);
  return (
    <Page wide={second}>
      <Lead>
        <div className="flex flex-wrap items-center justify-between gap-2">
          <Heading title={t("next.title")} className="text-2xl font-bold">
            {t("next.title")}
          </Heading>
          <DayField date={date} choose={(value) => choose("date", value)} />
        </div>
      </Lead>
      {/* With large text the buttons go on two rows */}
      {/* There while loading; gone once it is known that no area has anything left */}
      {(!data || rank(data.areas, "most").length > 0) && (
        <fieldset className="min-w-0 sm:mt-3">
          <legend className="sr-only">{t("next.order")}</legend>
          <div className="flex flex-wrap rounded-lg bg-bg-card ring-1 ring-border-strong">
            {ORDERS.filter((value) => value !== "never" || never).map((value) => (
              <button
                key={value}
                type="button"
                aria-pressed={value === order}
                onClick={() => choose("order", value)}
                className="min-h-11 flex-1 rounded-lg px-1.5 text-sm font-semibold whitespace-nowrap text-text-secondary focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-link aria-pressed:bg-btn-primary-bg aria-pressed:text-on-primary"
              >
                {t(value === "never" && limited ? "next.order.neverSeason" : `next.order.${value}`)}
              </button>
            ))}
          </div>
        </fieldset>
      )}
      {/* Says what a choice brought, to screen readers only */}
      <output data-count className="sr-only">
        {picked && first ? t("next.chosen", { area: first.name, count: first.left }) : ""}
      </output>
      {data ? (
        <Answer data={data} order={order} date={date} season={limited ? (current ?? "") : ""} go={(value) => choose("date", value)} wide={second} />
      ) : chosen.isError ? (
        <Failed error={chosen.error} texts={{ plan: t("area.planLimit") }} retry={() => void chosen.refetch()} />
      ) : (
        <Loading />
      )}
    </Page>
  );
}
