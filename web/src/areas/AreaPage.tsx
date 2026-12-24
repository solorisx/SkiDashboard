import { useQuery } from "@tanstack/react-query";
import { type ComponentType, lazy, Suspense, useMemo, useRef, useState } from "react";
import { Link, useLocation, useNavigationType, useParams, useSearchParams } from "react-router";

import { allRiddenQuery, areaMapQuery, seasonRiddenQuery } from "../api/areas";
import { ApiError } from "../api/client";
import { meQuery } from "../api/me";
import { NotFoundPage } from "../app/NotFoundPage";
import { Failed, Heading, link, Loading, Page } from "../app/ui";
import { formatDate } from "../format";
import { Boxes } from "../lines/Boxes";
import { gradeOf, LiftSign, pisteName, PisteSign, schemeAt } from "../lines/signs";
import { t, tn } from "../messages";
import { AreaMap } from "./AreaMap";
import type { Props as ProblemProps } from "./MapProblem";
import { groupOf, joinLines, keyOf, LIFT_GROUPS, type Line, middle } from "./pistes";
import { SeasonSwitch } from "./SeasonSwitch";

type Scheme = ReturnType<typeof schemeAt>;
type Show = "left" | "ridden";

// Fetched as the app starts, but no part of its first load. Should that fail, there are only the credits
const loading: Promise<{ default: ComponentType<ProblemProps> }> = import("./MapProblem").catch(() => ({ default: () => null }));
const MapProblem = lazy(() => loading);

/** The foot of the page of an area or a line: where to report what is wrong on the map, above the credits. */
export function MapFoot({ problem }: { problem: ProblemProps | false }) {
  return (
    <footer className="mt-8 border-t border-border pt-4 text-sm text-text-muted">
      <Suspense>{problem && <MapProblem {...problem} />}</Suspense>
      <p>{t("day.osm")}</p>
    </footer>
  );
}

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
    <ul className="grid grid-cols-[auto_1fr_auto] items-center gap-x-3 gap-y-2.5 pt-3">
      {rows.map(({ key, lines }) => {
        const ridden = riddenOf(lines);
        const first = lines[0]!;
        const grade = gradeOf("piste" in first ? first.piste.difficulty : null, scheme);
        return (
          <li key={key} className="col-span-3 grid grid-cols-subgrid items-center">
            <span className="flex items-center gap-2 text-sm font-semibold">
              <span aria-hidden="true" className={dot(grade.sign)} />
              <span className={grade.text && "capitalize"}>{grade.text || t("area.noGrade")}</span>
            </span>
            <span aria-hidden="true" data-grade={key} className="h-3 overflow-hidden rounded-full border border-text-faint">
              {ridden > 0 && <span className="block h-full min-w-1.5 bg-text-primary" style={{ width: `${(ridden / lines.length) * 100}%` }} />}
            </span>
            <span className="text-right text-sm text-text-muted tabular-nums">
              {t("area.gradeFigure", { ridden, total: lines.length })}
              <span className="sr-only"> {t("area.gradeRidden")}</span>
            </span>
          </li>
        );
      })}
    </ul>
  );
}

/** How much of the area is ridden: a box per lift, a bar per grade of pistes. */
function Figures({ lines, scheme, thisSeason }: { lines: Line[]; scheme: Scheme; thisSeason: boolean }) {
  const lifts = lines.filter(isLift);
  const pistes = lines.filter((line) => !isLift(line));
  const heading = "text-lg leading-snug font-bold";
  return (
    <div className="mt-4 divide-y divide-border rounded-xl border border-border bg-bg-card">
      <section className="p-4">
        {lifts.length ? (
          <>
            <h2 className={`${heading} pb-3`}>
              {tn(thisSeason ? "area.progressSeason" : "area.progress", lifts.length, { ridden: riddenOf(lifts) })}
            </h2>
            <Boxes ridden={riddenOf(lifts)} total={lifts.length} />
          </>
        ) : (
          <h2 className="text-text-muted">{t("area.noLifts")}</h2>
        )}
      </section>
      <section className="p-4">
        {pistes.length ? (
          <>
            <h2 className={heading}>
              {tn(thisSeason ? "area.pistesSeason" : "area.pistes", pistes.length, { ridden: riddenOf(pistes) })}
            </h2>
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

function Row({ line, scheme, thisSeason }: { line: Line; scheme: Scheme; thisSeason: boolean }) {
  // The group's heading says the type or the colour; a number too long for the sign stands beside the name
  const number =
    "piste" in line && line.name && line.piste.ref && line.piste.ref.length > 3 ? t("day.pisteNumber", { ref: line.piste.ref }) : "";
  // A started piste that isn't ridden says how far it got
  const part = line.firstRidden ? undefined : line.share;
  const date = line.firstRidden
    ? t(thisSeason ? "area.firstSeason" : "area.first", { date: formatDate(line.firstRidden, "UTC") })
    : part
      ? t("area.share", { share: part })
      : "";
  return (
    // The outline of the first and last row follows the card's corners
    <li data-row className="first:*:rounded-t-xl last:*:rounded-b-xl">
      <Link
        to={`${isLift(line) ? "lifts" : "pistes"}/${line.id}`}
        className="flex min-h-11 items-center gap-3 px-4 py-2.5 focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-link"
      >
        {"lift" in line ? <LiftSign lift={line.lift} /> : <PisteSign piste={line.piste} scheme={scheme} />}
        <span className="min-w-0 flex-1">
          <span className="block font-semibold">{nameOf(line)}</span>
          {(number || date) && <span className="block text-xs text-text-muted">{[number, date].filter(Boolean).join(" · ")}</span>}
          {part && <Share share={part} />}
        </span>
        {/* Says that the row opens a page */}
        <svg aria-hidden="true" viewBox="0 0 24 24" className="size-4 shrink-0 fill-none stroke-current stroke-2 text-text-muted" strokeLinecap="round" strokeLinejoin="round">
          <path d="m9 5 7 7-7 7" />
        </svg>
      </Link>
    </li>
  );
}

/** One type of lift or one grade: the named ones by name, then how many have none. */
function Group({ title, lines, scheme, thisSeason }: { title: string; lines: Line[]; scheme: Scheme; thisSeason: boolean }) {
  const named = lines.filter((line) => nameOf(line) !== null).toSorted(byName);
  const unnamed = lines.length - named.length;
  return (
    <section>
      <h3 className="pt-4 pb-1.5 font-semibold text-text-secondary">
        {title} <span className="font-normal text-text-muted tabular-nums">{lines.length}</span>
      </h3>
      <ul className="divide-y divide-border rounded-xl border border-border bg-bg-card">
        {named.map((line) => (
          <Row key={`${isLift(line)}-${line.id}`} line={line} scheme={scheme} thisSeason={thisSeason} />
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
  thisSeason,
  show,
  kind,
  choose,
}: {
  lines: Line[];
  scheme: Scheme;
  thisSeason: boolean;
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
    return t(thisSeason ? `${id}Season` : id, { filter });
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
      <div className="sticky top-0 z-[5] -mx-4 mt-4 flex flex-wrap items-center justify-between gap-3 bg-bg-page px-4 py-2">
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
        <label className="flex flex-1 items-center justify-end gap-2 text-sm text-text-muted">
          <span className="max-sm:sr-only">{t("area.show")}</span>
          <select
            value={picked}
            onChange={(event) => change("kind", event.target.value)}
            className="min-h-11 w-full min-w-[min(9rem,100%)] rounded-lg border border-border-strong bg-bg-card px-2 font-semibold text-text-primary focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-link sm:w-48"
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
        return of.length ? <Group key={group} title={t(`group.${group}`)} lines={of} scheme={scheme} thisSeason={thisSeason} /> : null;
      })}
    </>
  );
}

/** What a choice brought, for screen readers. */
function announcement(lines: Line[], scheme: Scheme, thisSeason: boolean, show: Show, kind: string | null) {
  const { shown, rows } = pick(lines, scheme, show, kind);
  const id = shown === "left" ? "area.countLeft" : "area.countRidden";
  return t(thisSeason ? `${id}Season` : id, { count: rows.length });
}

/** Filled is ridden, empty is left, as on the map and in the boxes. */
function Legend() {
  return (
    <ul className="flex flex-wrap gap-x-4 text-sm whitespace-nowrap text-text-muted">
      <li className="flex items-center gap-2">
        <span aria-hidden="true" className="h-2 w-6 rounded-full bg-text-primary" />
        {t("map.ridden")}
      </li>
      <li className="flex items-center gap-2">
        <span aria-hidden="true" className="h-2 w-6 rounded-full border border-text-faint" />
        {t("map.left")}
      </li>
    </ul>
  );
}

/** Not an area of the app: the current app may still have it. */
export function NotCovered({ id }: { id: number }) {
  return (
    <Page>
      <Heading title={t("area.title")} className="text-2xl font-bold">
        {t("area.title")}
      </Heading>
      <div className="pt-4">
        <p>{t("area.notCovered")}</p>
        <a className={link} href={`/activities/skiarea/${id}/`}>
          {t("area.oldPage")}
        </a>
      </div>
    </Page>
  );
}

export const isGone = (error: unknown) => error instanceof ApiError && error.status === 404;

function AreaView({ id }: { id: number }) {
  const [params, setParams] = useSearchParams();
  const show: Show = params.get("show") === "ridden" ? "ridden" : "left";
  const kind = params.get("kind");
  const asked = params.get("season") === "this";
  const current = useQuery(meQuery).data?.current_season;
  const map = useQuery(areaMapQuery(id));
  const all = useQuery(allRiddenQuery(id));
  const limited = all.data === null;
  const thisSeason = asked || limited;
  const season = useQuery({ ...seasonRiddenQuery(id, current ?? ""), enabled: thisSeason && current !== undefined });
  // What the last choice on this page asked for. The address follows a render later: until then nothing is announced
  const [wanted, setWanted] = useState<string>();

  // As on the list of areas: a switch of the season marks the entry it replaces
  const location = useLocation();
  const replaced = useNavigationType() === "REPLACE";
  const justSwitched = replaced && location.state?.switched === true;

  const chosen = thisSeason ? season : all;
  // The other period's figures stay only right after a switch, while the chosen one loads for the first time.
  // Their sentences speak of their own period
  const borrowed = justSwitched && !chosen.isFetched ? (thisSeason ? all : season).data : undefined;
  const ridden = chosen.data ?? borrowed;
  const shownSeason = chosen.data ? thisSeason : !thisSeason;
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
  if (drawn && !drawnOnce) setDrawnOnce(true);

  // The address follows a choice a moment later: a second choice builds on the first, not on the address still shown
  const pending = useRef<{ from: string; search: string; state: unknown }>(undefined);

  const key = (asSeason: boolean, asShow: Show, asKind: string | null) => `${asSeason}|${asShow}|${asKind ?? ""}`;
  /** The choice goes into the address. Replaced, so that Back leaves the page instead of undoing each choice. */
  const choose = (name: "season" | "show" | "kind", value: string) => {
    const waiting = pending.current?.from === location.key ? pending.current : undefined;
    const from = waiting ?? { search: params.toString(), state: replaced ? location.state : null };
    const next = new URLSearchParams(from.search);
    if (value && value !== "left") next.set(name, value);
    else next.delete(name);
    // Another choice keeps the mark of the switch before it, unless the entry was left and come back to
    const state = name === "season" ? { switched: true } : from.state;
    pending.current = { from: location.key, search: next.toString(), state };
    setWanted(key(next.get("season") === "this" || limited, next.get("show") === "ridden" ? "ridden" : "left", next.get("kind")));
    setParams(next, { replace: true, preventScrollReset: true, state });
  };

  if ((!map.data && isGone(map.error)) || (!chosen.data && isGone(chosen.error))) return <NotCovered id={id} />;
  // Nothing until the plan is known: the switch would come and go
  if (map.isPending || !all.isFetched) return <Loading />;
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
    <main className="mx-auto max-w-2xl wrap-anywhere">
      {/* Once drawn, the map stays when the rides of the other period fail: the page says so below */}
      <AreaMap data={drawn} queries={drawnOnce ? [map] : [map, chosen]} thisSeason={shownSeason} onFail={setNoMap} />
      {/* A sheet over the foot of the map */}
      <div className={`relative rounded-t-2xl bg-bg-page px-4 pb-12 ${mapped ? "pt-3" : "pt-4"}`}>
        {mapped && drawnOnce && <Legend />}
        {noMap && <p className="pb-1 text-sm text-text-muted">{t("map.failed")}</p>}
        <Heading title={map.data.name} className="pt-1 text-2xl leading-tight font-extrabold tracking-tight">
          {map.data.name}
        </Heading>
        {/* The Day page counts all time: without this the numbers here would seem wrong */}
        {limited && <p className="pt-1 text-sm text-text-muted">{t("area.planLimit")}</p>}
        {!limited && (
          <div className="flex pt-3">
            <SeasonSwitch thisSeason={asked} onChange={(value) => choose("season", value ? "this" : "")} />
          </div>
        )}
        {/* Says what a choice brought, to screen readers only */}
        <output data-count className="sr-only">
          {chosen.data && lines && wanted === key(thisSeason, show, kind) ? announcement(lines, scheme, thisSeason, show, kind) : ""}
        </output>
        {/* A failed refetch leaves what is there */}
        {lines ? (
          lines.length ? (
            <>
              <Figures lines={lines} scheme={scheme} thisSeason={shownSeason} />
              <List lines={lines} scheme={scheme} thisSeason={shownSeason} show={show} kind={kind} choose={choose} />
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
