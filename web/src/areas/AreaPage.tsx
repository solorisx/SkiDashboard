import { useQuery } from "@tanstack/react-query";
import { type FocusEvent, type PointerEvent, useEffect, useMemo, useRef, useState } from "react";
import { Link, useLocation, useNavigationType, useParams, useSearchParams } from "react-router";

import { allRiddenQuery, areaMapQuery, seasonRiddenQuery } from "../api/areas";
import { ApiError } from "../api/client";
import { meQuery } from "../api/me";
import { NotFoundPage } from "../app/NotFoundPage";
import { Failed, Heading, Loading, Page } from "../app/ui";
import { Up } from "../app/up";
import { Boxes } from "../lines/Boxes";
import { gradeOf, LiftSign, pisteName, PisteSign, schemeAt } from "../lines/signs";
import { textBleed, textPane } from "../map/panes";
import { t, tn } from "../messages";
import { DaysRow } from "./AreaDaysPage";
import { AreaMap, type Point } from "./AreaMap";
import { MapFoot, useOsm } from "./MapProblem";
import { firstRidden, isPast, labelOf, type Period, periodOf, searchOf, short, when } from "./period";
import { groupOf, joinLines, keyOf, LIFT_GROUPS, type Line, middle } from "./pistes";
import { SeasonSelect } from "./SeasonSelect";

type Scheme = ReturnType<typeof schemeAt>;
type Show = "left" | "ridden";

// The order of the grades in the list and the filter; the lift types come first
const GRADE_GROUPS = ["green", "blue", "red", "black", "freeride", "unknown"] as const;
const GROUPS = [...LIFT_GROUPS, ...GRADE_GROUPS];

const isLift = (line: Line) => "lift" in line;
const isRidden = (line: Line) => line.firstRidden !== null;
const nameOf = (line: Line) => ("lift" in line ? line.name : line.name || line.piste.ref ? pisteName(line.piste) : null);
const riddenOf = (lines: Line[]) => lines.filter(isRidden).length;
const byName = (a: Line, b: Line) => (nameOf(a) ?? "").localeCompare(nameOf(b) ?? "", "en", { numeric: true }) || a.id - b.id;

/** The colour of a grade, beside its name. */
const dot = (sign: string) => `size-3.5 shrink-0 rounded-full ${sign} ring-1 ring-on-primary dark:ring-text-muted`;

/** One bar per grade: filled is ridden, empty is left. */
function Grades({ pistes, scheme }: { pistes: Line[]; scheme: Scheme }) {
  const rows = GRADE_GROUPS.map((key) => ({ key, lines: pistes.filter((line) => groupOf(line, scheme) === key) })).filter(
    (row) => row.lines.length,
  );
  return (
    <ul className="grid grid-cols-[auto_1fr_auto] items-center gap-x-3 gap-y-2.5 pt-3 @max-[14rem]:grid-cols-1">
      {rows.map(({ key, lines }) => {
        const ridden = riddenOf(lines);
        const first = lines[0]!;
        const grade = gradeOf("piste" in first ? first.piste.difficulty : null, scheme);
        return (
          <li key={key} className="col-span-3 grid grid-cols-subgrid items-center @max-[14rem]:col-span-1 @max-[14rem]:gap-y-1">
            <span className="flex items-center gap-2 text-sm font-semibold">
              <span aria-hidden="true" className={dot(grade.sign)} />
              <span className={grade.text && "capitalize"}>{grade.text || t("area.noGrade")}</span>
            </span>
            <span aria-hidden="true" data-grade={key} className="h-3 overflow-hidden rounded-full border border-text-faint @max-[14rem]:order-last">
              {ridden > 0 && <span className="block h-full min-w-1.5 bg-text-primary" style={{ width: `${(ridden / lines.length) * 100}%` }} />}
            </span>
            <span className="text-right text-sm text-text-muted tabular-nums @max-[14rem]:text-left">
              {t("area.gradeFigure", { ridden, total: lines.length })}
              <span className="sr-only"> {t("area.gradeRidden")}</span>
            </span>
          </li>
        );
      })}
    </ul>
  );
}

/** How much of the area is ridden: a box per lift, a bar per grade of pistes and the share of their length. */
function Figures({ lines, length, scheme, period }: { lines: Line[]; length: number | null | undefined; scheme: Scheme; period: Period }) {
  const lifts = lines.filter(isLift);
  const pistes = lines.filter((line) => !isLift(line));
  const heading = "text-lg leading-snug font-bold";
  return (
    <div className="mt-4 divide-y divide-border rounded-xl border border-border bg-bg-card">
      <section className="p-4">
        {lifts.length ? (
          <>
            <h2 className={`${heading} pb-3`}>
              {period
                ? tn("area.progressSeason", lifts.length, { ridden: riddenOf(lifts), when: when(period) })
                : tn("area.progress", lifts.length, { ridden: riddenOf(lifts) })}
            </h2>
            <Boxes ridden={riddenOf(lifts)} total={lifts.length} />
          </>
        ) : (
          <h2 className="text-text-muted">{t("area.noLifts")}</h2>
        )}
      </section>
      <section className="@container p-4">
        {pistes.length ? (
          <>
            <h2 className={heading}>
              {period
                ? tn("area.pistesSeason", pistes.length, { ridden: riddenOf(pistes), when: when(period) })
                : tn("area.pistes", pistes.length, { ridden: riddenOf(pistes) })}
            </h2>
            {length != null && <p className="pt-0.5 text-sm text-text-muted tabular-nums">{t("areas.length", { share: length })}</p>}
            <Grades pistes={pistes} scheme={scheme} />
          </>
        ) : (
          <h2 className="text-text-muted">{t("area.noPistes")}</h2>
        )}
      </section>
    </div>
  );
}

/** How far a started piste got, as a short bar like those of the grades. The text beside it says the figure. */
function Share({ share }: { share: number }) {
  return (
    <span aria-hidden="true" data-share className="mt-1 block h-1.5 max-w-24 overflow-hidden rounded-full border border-text-faint">
      <span className="block h-full min-w-1 bg-text-primary" style={{ width: `${share}%` }} />
    </span>
  );
}

function Row({ line, scheme, period }: { line: Line; scheme: Scheme; period: Period }) {
  // The group's heading says the type or the colour; a number too long for the sign stands beside the name
  const number =
    "piste" in line && line.name && line.piste.ref && line.piste.ref.length > 3 ? t("day.pisteNumber", { ref: line.piste.ref }) : "";
  // A started piste that isn't ridden says how far it got
  const part = line.firstRidden ? undefined : line.share;
  const date = line.firstRidden
    ? firstRidden(period, line.firstRidden)
    : part
      ? t("area.share", { share: part })
      : "";
  return (
    // The outline of the first and last row follows the card's corners
    <li data-row data-line={keyOf(line)} className="first:*:rounded-t-xl last:*:rounded-b-xl">
      <Link
        to={`${isLift(line) ? "lifts" : "pistes"}/${line.id}${searchOf(period)}`}
        className="flex min-h-11 items-center gap-3 px-4 py-2.5 focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-link @max-[14rem]:flex-wrap @max-[14rem]:gap-y-1 @max-[14rem]:px-2"
      >
        {"lift" in line ? <LiftSign lift={line.lift} /> : <PisteSign piste={line.piste} scheme={scheme} />}
        <span className="min-w-0 flex-1 @max-[14rem]:order-last @max-[14rem]:basis-full">
          <span className="block font-semibold">{nameOf(line)}</span>
          {(number || date) && <span className="block text-xs text-text-muted">{[number, date].filter(Boolean).join(" · ")}</span>}
          {part && <Share share={part} />}
        </span>
        {/* Says that the row opens a page */}
        <svg aria-hidden="true" viewBox="0 0 24 24" className="size-4 shrink-0 fill-none stroke-current stroke-2 text-text-muted @max-[14rem]:ml-auto" strokeLinecap="round" strokeLinejoin="round">
          <path d="m9 5 7 7-7 7" />
        </svg>
      </Link>
    </li>
  );
}

/** One type of lift or one grade: the named ones by name, then how many have none. */
function Group({ title, lines, scheme, period }: { title: string; lines: Line[]; scheme: Scheme; period: Period }) {
  const named = lines.filter((line) => nameOf(line) !== null).toSorted(byName);
  const unnamed = lines.length - named.length;
  return (
    <section className="@container">
      <h3 className="pt-4 pb-1.5 font-semibold text-text-secondary">
        {title} <span className="font-normal text-text-muted tabular-nums">{lines.length}</span>
      </h3>
      <ul className="divide-y divide-border rounded-xl border border-border bg-bg-card">
        {named.map((line) => (
          <Row key={`${isLift(line)}-${line.id}`} line={line} scheme={scheme} period={period} />
        ))}
        {unnamed > 0 && (
          <li className="px-4 py-3 text-sm text-text-muted">{t(named.length ? "area.moreUnnamed" : "area.unnamed", { count: unnamed })}</li>
        )}
      </ul>
    </section>
  );
}

const choice =
  "min-h-11 flex-1 rounded-lg px-3 text-sm font-semibold whitespace-nowrap text-text-secondary tabular-nums focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-link aria-pressed:bg-btn-primary-bg aria-pressed:text-on-primary";

/** A season that is over opens on what was ridden: nothing is left to ride in it. */
const showOf = (asked: string | null, period: Period): Show =>
  asked === "ridden" || asked === "left" ? asked : isPast(period) ? "ridden" : "left";

/** What the list shows of the lines: by the filter, then left or ridden. */
function pick(lines: Line[], scheme: Scheme, show: Show, kind: string | null) {
  const present = new Set(lines.map((line) => groupOf(line, scheme)));
  const kinds: string[] = [
    ...(lines.some(isLift) ? ["lifts"] : []),
    ...(lines.some((line) => !isLift(line)) ? ["pistes"] : []),
    ...present,
  ];
  // A filter the area doesn't have is none
  const picked = kind !== null && kinds.includes(kind) ? kind : "";
  const matching = lines.filter(
    (line) => !picked || picked === (isLift(line) ? "lifts" : "pistes") || picked === groupOf(line, scheme),
  );
  const left = matching.filter((line) => !isRidden(line));
  const ridden = matching.filter(isRidden);
  // Nothing left in the whole area: there is only what is ridden
  const allRidden = lines.every(isRidden);
  const shown: Show = allRidden ? "ridden" : show;
  return { present, kinds, picked, left, ridden, allRidden, shown, rows: shown === "left" ? left : ridden };
}

/**
 * "Left 12" or "Ridden 3" in the room of the largest count the area can show: a filter then changes no width, and the
 * controls keep their rows. The room is a hidden pseudo-element, so no screen reader hears it.
 */
function Count({ show, count, most }: { show: Show; count: number; most: number }) {
  return (
    <span
      data-widest={t(`area.${show}`, { count: most })}
      className="inline-grid tabular-nums *:[grid-area:1/1] after:invisible after:content-[attr(data-widest)] after:[grid-area:1/1]"
    >
      <span>{t(`area.${show}`, { count })}</span>
    </span>
  );
}

/** What is left or ridden, by name. */
function List({
  lines,
  scheme,
  period,
  show,
  kind,
  choose,
}: {
  lines: Line[];
  scheme: Scheme;
  period: Period;
  show: Show;
  kind: string | null;
  choose: (name: "show" | "kind", value: string) => void;
}) {
  const { present, kinds, picked, left, ridden, allRidden, shown, rows } = pick(lines, scheme, show, kind);
  const empty = shown === "left" ? "area.nothingLeft" : "area.noneRidden";
  const filter =
    picked === "lifts" || picked === "pistes" ? t(`area.kind.${picked}`) : picked && t(`group.${picked as (typeof GROUPS)[number]}`);
  // Under a filter the sentence is about what the filter shows, not about the area
  const emptyText = () => {
    const id = filter ? (`${empty}In` as const) : empty;
    if (!period) return t(id, { filter });
    // Nothing is "left to ride" in a season that is over
    if (isPast(period) && (id === "area.nothingLeft" || id === "area.nothingLeftIn")) return t(`${id}Past`, { filter, season: short(period) });
    return t(`${id}Season`, { filter, when: when(period) });
  };
  const options = (groups: readonly (typeof GROUPS)[number][]) =>
    groups
      .filter((group) => present.has(group))
      .map((group) => (
        <option key={group} value={group}>
          {t(`group.${group}`)}
        </option>
      ));
  const start = useRef<HTMLDivElement>(null);
  /** From far down a long list, another choice goes back to where the new one starts. */
  const change = (name: "show" | "kind", value: string) => {
    if (start.current && start.current.getBoundingClientRect().top < 0) start.current.scrollIntoView();
    choose(name, value);
  };
  return (
    <>
      {!allRidden && <h2 className="sr-only">{t("day.runs")}</h2>}
      <div ref={start} />
      {/* Stays at the top while a long list scrolls */}
      <div className={`sticky top-0 z-[5] mt-4 flex flex-wrap items-center justify-between gap-3 bg-bg-page py-2 ${textBleed}`}>
        {allRidden ? (
          <h2 className="flex min-h-11 items-center gap-2 text-lg font-bold">
            <Count show="ridden" count={ridden.length} most={lines.length} />
            <span className="rounded-sm bg-text-primary px-1.5 py-1 text-xs leading-none text-bg-card">{t("areas.allRidden")}</span>
          </h2>
        ) : (
          <div className="flex flex-wrap rounded-lg bg-bg-card ring-1 ring-border-strong">
            {(["left", "ridden"] as const).map((value) => (
              <button key={value} type="button" aria-pressed={value === shown} onClick={() => change("show", value)} className={choice}>
                <Count show={value} count={value === "left" ? left.length : ridden.length} most={lines.length} />
              </button>
            ))}
          </div>
        )}
        <label className="flex flex-1 items-center justify-end gap-2 text-sm text-text-muted side:min-w-0 side:basis-40 side:flex-wrap">
          <span className="max-sm:sr-only">{t("area.show")}</span>
          <select
            value={picked}
            onChange={(event) => change("kind", event.target.value)}
            className="min-h-11 w-full min-w-[min(9rem,100%)] rounded-lg border border-border-strong bg-bg-card px-2 font-semibold text-text-primary focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-link sm:w-48 side:max-w-full"
          >
            <option value="">{t("area.kind.all")}</option>
            {kinds.includes("lifts") && <option value="lifts">{t("area.kind.lifts")}</option>}
            {kinds.includes("pistes") && <option value="pistes">{t("area.kind.pistes")}</option>}
            {kinds.includes("lifts") && <optgroup label={t("area.kind.types")}>{options(LIFT_GROUPS)}</optgroup>}
            {kinds.includes("pistes") && <optgroup label={t("area.kind.grades")}>{options(GRADE_GROUPS)}</optgroup>}
          </select>
        </label>
      </div>
      {!rows.length && <p className="pt-3 text-text-muted">{emptyText()}</p>}
      {GROUPS.map((group) => {
        const of = rows.filter((line) => groupOf(line, scheme) === group);
        return of.length ? <Group key={group} title={t(`group.${group}`)} lines={of} scheme={scheme} period={period} /> : null;
      })}
    </>
  );
}

// The nearest row from where the event is; a heading and the filter have none
const rowOf = (target: EventTarget) => (target as Element).closest("[data-line]");

/**
 * The map lights the line of the row under a mouse or pen, or reached with the keyboard: the last of the two. No state,
 * so that no row renders for it: a list has hundreds.
 */
function usePointing() {
  const point = useRef<Point>(null);
  const timer = useRef<number>(undefined);
  useEffect(() => () => clearTimeout(timer.current), []);
  const light = (row: Element | null, wait?: number) => {
    clearTimeout(timer.current);
    // Only where the map stands beside the list
    const key = row && matchMedia("(width >= 1100px)").matches ? row.getAttribute("data-line") : null;
    const set = () => point.current?.(key);
    // The pointer on its way down the list: only the row it rests on
    if (key && wait) timer.current = window.setTimeout(set, wait);
    else set();
  };
  const handlers = {
    onPointerOver: (event: PointerEvent) => event.pointerType !== "touch" && light(rowOf(event.target), 50),
    onPointerLeave: (event: PointerEvent) =>
      event.pointerType !== "touch" && light(event.currentTarget.querySelector("li:has(:focus-visible)")),
    // A tap or click that focuses a link shows no focus, and lights nothing
    onFocus: ({ target }: FocusEvent) => target.matches(":focus-visible") && light(rowOf(target)),
    onBlur: () => light(null),
  };
  return [point, handlers] as const;
}

/** What a choice brought, for screen readers. */
function announcement(lines: Line[], scheme: Scheme, period: Period, show: Show, kind: string | null) {
  const { shown, rows } = pick(lines, scheme, show, kind);
  const id = shown === "left" ? "area.countLeft" : "area.countRidden";
  const count = rows.length;
  if (!period) return t(id, { count });
  if (isPast(period) && id === "area.countLeft") return t("area.countLeftPast", { count, season: short(period) });
  return t(`${id}Season`, { count, when: when(period) });
}

/** Filled is ridden, empty is left, as on the map and in the boxes. */
function Legend({ period }: { period: Period }) {
  return (
    <ul className="flex flex-wrap gap-x-4 text-sm whitespace-nowrap text-text-muted">
      <li className="flex items-center gap-2">
        <span aria-hidden="true" className="h-2 w-6 rounded-full bg-text-primary" />
        {t("map.ridden")}
      </li>
      <li className="flex items-center gap-2">
        <span aria-hidden="true" className="h-2 w-6 rounded-full border border-text-faint" />
        {t(isPast(period) ? "map.notRidden" : "map.left")}
      </li>
    </ul>
  );
}

/** Not an area of the app. */
export function NotCovered() {
  return (
    <Page up={{ to: "/areas", label: t("areas.title") }}>
      <Heading title={t("area.title")} className="text-2xl font-bold">
        {t("area.title")}
      </Heading>
      <div className="pt-4">
        <p>{t("area.notCovered")}</p>
      </div>
    </Page>
  );
}

export const isGone = (error: unknown) => error instanceof ApiError && error.status === 404;

/** The choice an announcement belongs to. */
const key = (period: Period, show: Show, kind: string | null) => `${period}|${show}|${kind ?? ""}`;

function AreaView({ id }: { id: number }) {
  const [params, setParams] = useSearchParams();
  const kind = params.get("kind");
  const current = useQuery(meQuery).data?.current_season;
  const asked = periodOf(params.get("season"), current);
  const map = useQuery(areaMapQuery(id));
  const all = useQuery(allRiddenQuery(id));
  useOsm();
  const limited = all.data === null;
  const period = limited ? "this" : asked;
  const show = showOf(params.get("show"), period);
  const label = labelOf(period, current);
  const season = useQuery({ ...seasonRiddenQuery(id, label), enabled: label !== "" });
  // The period whose figures were shown last: only it may stand in for another that is loading
  const [before, setBefore] = useState<Period>();
  const seasonBefore = useQuery({ ...seasonRiddenQuery(id, labelOf(before ?? "", current)), enabled: false });
  // What the last choice on this page asked for. The address follows a render later: until then nothing is announced
  const [wanted, setWanted] = useState<string>();

  // As on the list of areas: a switch of the season marks the entry it replaces
  const location = useLocation();
  const replaced = useNavigationType() === "REPLACE";
  const justSwitched = replaced && location.state?.switched === true;

  const chosen = period ? season : all;
  if (chosen.data && before !== period) setBefore(period);
  // The figures shown before stay only right after a switch, while the chosen ones load for the first time.
  // Their sentences speak of their own period
  const standIn = before === undefined ? undefined : (before ? seasonBefore : all).data;
  const borrowed = justSwitched && !chosen.isFetched ? standIn : undefined;
  const ridden = chosen.data ?? borrowed;
  // Without figures of its own the map keeps what it showed
  const shownPeriod = chosen.data ? period : (before ?? period);
  const scheme = useMemo(() => map.data && schemeAt(...middle(map.data.boundary)), [map.data]);
  const lines = useMemo(() => map.data && ridden && joinLines(map.data, ridden), [map.data, ridden]);
  const drawn = useMemo(() => {
    if (!map.data || !lines || !scheme) return undefined;
    // What the filter shows, left or ridden
    const { left, ridden: done } = pick(lines, scheme, "left", kind);
    return { geometry: map.data, lines, matching: new Set([...left, ...done].map(keyOf)), scheme };
  }, [map.data, lines, scheme, kind]);
  const [noMap, setNoMap] = useState(false);
  const [drawnOnce, setDrawnOnce] = useState(false);
  const [point, handlers] = usePointing();
  if (drawn && !drawnOnce) setDrawnOnce(true);

  // The address follows a choice a moment later: a second choice builds on the first, not on the address still shown
  const pending = useRef<{ from: string; search: string; state: unknown }>(undefined);

  /** The choice goes into the address. Replaced, so that Back leaves the page instead of undoing each choice. */
  const choose = (name: "season" | "show" | "kind", value: string) => {
    const waiting = pending.current?.from === location.key ? pending.current : undefined;
    const from = waiting ?? { search: params.toString(), state: replaced ? location.state : null };
    const next = new URLSearchParams(from.search);
    const periodNow = () => (limited ? "this" : periodOf(next.get("season"), current));
    if (value && !(name === "show" && value === showOf(null, periodNow()))) next.set(name, value);
    else next.delete(name);
    // Another choice keeps the mark of the switch before it, unless the entry was left and come back to
    const state = name === "season" ? { switched: true } : from.state;
    pending.current = { from: location.key, search: next.toString(), state };
    setWanted(key(periodNow(), showOf(next.get("show"), periodNow()), next.get("kind")));
    setParams(next, { replace: true, preventScrollReset: true, state });
  };

  if ((!map.data && isGone(map.error)) || (!chosen.data && isGone(chosen.error))) return <NotCovered />;
  // Nothing until the plan is known: the select would come and go
  if (map.isPending || !all.isFetched) {
    return (
      <Page>
        <Loading />
      </Page>
    );
  }
  const retry = () => {
    if (!map.data) void map.refetch();
    if (!chosen.data) void chosen.refetch();
  };
  if (!map.data || !scheme) {
    return (
      <Page>
        <Failed page error={map.error} retry={retry} texts={{}} />
      </Page>
    );
  }
  // As on the list: nothing to draw is no map, and no failure
  const mapped = !noMap && lines?.length !== 0;
  return (
    <main className="relative mx-auto max-w-2xl wrap-anywhere">
      <Up to="/areas" label={t("areas.title")} map />
      {/* Once drawn, the map stays when the rides of the other period fail: the page says so below */}
      <AreaMap ref={point} data={drawn} queries={drawnOnce ? [map] : [map, chosen]} period={shownPeriod} onFail={setNoMap} />
      {/* A sheet over the foot of the map, or beside it */}
      <div className={`${textPane} ${mapped ? "pt-3" : "pt-4"}`}>
        {mapped && drawnOnce && <Legend period={shownPeriod} />}
        {noMap && <p className="pb-1 text-sm text-text-muted">{t("map.failed")}</p>}
        <Heading title={map.data.name} className="pt-1 text-2xl leading-tight font-extrabold tracking-tight">
          {map.data.name}
        </Heading>
        {/* The Day page counts all time: without this the numbers here would seem wrong */}
        {limited && <p className="pt-1 text-sm text-text-muted">{t("area.planLimit")}</p>}
        {!limited && (
          <div className="flex pt-3">
            <SeasonSelect period={asked} onChange={(value) => choose("season", value)} />
          </div>
        )}
        {/* Says what a choice brought, to screen readers only */}
        <output data-count className="sr-only">
          {chosen.data && lines && wanted === key(period, show, kind) ? announcement(lines, scheme, period, show, kind) : ""}
        </output>
        {/* A failed refetch leaves what is there */}
        {lines ? (
          lines.length ? (
            <>
              <Figures lines={lines} length={ridden?.piste_share} scheme={scheme} period={shownPeriod} />
              <DaysRow areaId={id} days={ridden?.days} period={shownPeriod} search={limited ? "" : searchOf(shownPeriod)} />
              {/* The filter stays at the top only as far as the list goes, and never over the foot of the page */}
              <div {...handlers}>
                <List lines={lines} scheme={scheme} period={shownPeriod} show={show} kind={kind} choose={choose} />
              </div>
            </>
          ) : (
            <p className="pt-4">{t("areas.nothingMapped")}</p>
          )
        ) : chosen.isError ? (
          <Failed error={chosen.error} texts={{ plan: t("area.planLimit") }} retry={retry} />
        ) : (
          <Loading />
        )}
        {/* Not while loading: the list would push it down */}
        <MapFoot problem={(!!lines || chosen.isError) && { at: middle(map.data.boundary) }} />
      </div>
    </main>
  );
}

export function AreaPage() {
  const { id = "" } = useParams();
  return /^\d{1,15}$/.test(id) ? <AreaView key={id} id={Number(id)} /> : <NotFoundPage />;
}
