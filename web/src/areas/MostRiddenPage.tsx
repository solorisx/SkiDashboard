import { useQuery } from "@tanstack/react-query";
import type { ReactNode } from "react";
import { Link, useSearchParams } from "react-router";

import { allMostRiddenQuery, type MostRidden, seasonMostRiddenQuery } from "../api/areas";
import { meQuery } from "../api/me";
import { columns, Failed, Heading, Loading, Page } from "../app/ui";
import { beside, gradeOf, LiftSign, liftType, pisteName, PisteSign, schemeAt } from "../lines/signs";
import { t, tn } from "../messages";
import { labelOf, type Period, periodOf, searchOf, when } from "./period";
import { SeasonSelect } from "./SeasonSelect";
import { Chevron } from "./Totals";

type Line = MostRidden["lifts"]["items"][number] | MostRidden["pistes"]["items"][number];

const isLift = (line: Line) => "type" in line;

/** The line's own page, in the area it is listed under and of the same period. A line gone from the map has none. */
const pageOf = (line: Line, period: Period) =>
  line.area && !line.gone ? `/areas/${line.area.id}/${isLift(line) ? "lifts" : "pistes"}/${line.id}${searchOf(period)}` : null;

/** The name, the sign and what the line is in words. */
function describe(line: Line) {
  if ("type" in line) {
    return { name: line.name, type: liftType(line).text, sign: <LiftSign lift={line} />, large: <LiftSign lift={line} size="md" /> };
  }
  const scheme = schemeAt(line.lon, line.lat);
  const { key } = gradeOf(line.difficulty, scheme);
  return {
    name: pisteName(line),
    type: key === "unknown" ? t("area.noGrade") : t(`line.grade.${key}`),
    sign: <PisteSign piste={line} scheme={scheme} />,
    large: <PisteSign piste={line} scheme={scheme} size="md" />,
  };
}

/** The area, a number that doesn't fit the sign, and that the line is gone. */
function whereabouts(line: Line) {
  const area = [line.area?.name, line.gone ? t("most.gone") : ""].filter(Boolean).join(" · ");
  return "type" in line ? area : beside(area, line);
}

const focus = "focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-link";

/** A link to the line's page where it has one. */
function Target({ line, period, className, children }: { line: Line; period: Period; className: string; children: ReactNode }) {
  const to = pageOf(line, period);
  return to ? (
    <Link to={to} className={`${className} ${focus}`}>
      {children}
    </Link>
  ) : (
    <div className={className}>{children}</div>
  );
}

/** The first of a list, large. */
function First({ line, period }: { line: Line; period: Period }) {
  const { name, type, large } = describe(line);
  const where = whereabouts(line);
  const words = tn(isLift(line) ? "most.ridesOn" : "most.runsOn", line.count, { onDays: tn("onDays", line.days) });
  // The space is for a screen reader, which would else run the figure into the words
  const said = ` ${words}`;
  return (
    <Target line={line} period={period} className="block rounded-t-xl px-4 py-4">
      <span className="flex items-center gap-3 @max-[14rem]:flex-wrap">
        <span className="grid size-12 shrink-0 place-items-center">
          <span className="flex scale-150">{large}</span>
        </span>
        <span className="min-w-0 flex-1 @max-[14rem]:basis-32">
          <span className="block text-xl leading-tight font-extrabold tracking-tight hyphens-auto">{name}</span>
          <span className="block text-sm text-text-muted first-letter:uppercase">{[type, where].filter(Boolean).join(" · ")}</span>
        </span>
        {/* With large text on a small phone the name has the room; the whole card is the link */}
        {pageOf(line, period) && (
          <span className="flex @max-[14rem]:hidden">
            <Chevron />
          </span>
        )}
      </span>
      <span className="flex flex-wrap items-baseline gap-x-2 pt-3">
        <span className="text-[2.5rem] leading-none font-extrabold whitespace-nowrap tabular-nums @max-[14rem]:text-3xl">{line.count}</span>
        <span className="text-sm font-semibold">{said}</span>
      </span>
    </Target>
  );
}

function Row({ line, place, period }: { line: Line; place: number; period: Period }) {
  const { name, type, sign } = describe(line);
  const where = whereabouts(line);
  const kind = type && `${type}, `;
  const word = ` ${tn(isLift(line) ? "most.rides" : "most.runs", line.count)}`;
  return (
    <Target line={line} period={period} className="flex min-h-14 items-center gap-x-3 rounded-[inherit] px-4 py-2 @max-[14rem]:flex-wrap @max-[14rem]:px-2">
      <span className="min-w-5 text-sm text-text-muted tabular-nums">{place}</span>
      {sign}
      {/* The sign says it to the eye only */}
      <span className="min-w-0 flex-1 @max-[14rem]:basis-32">
        <span className="block leading-tight font-semibold hyphens-auto">{name}</span>
        {kind && <span className="sr-only">{kind}</span>}
        {where && <span className="block text-xs text-text-muted">{where}</span>}
      </span>
      <span className="ml-auto shrink-0 text-right leading-tight">
        <span className="block text-sm text-text-muted">
          <span className="text-lg font-extrabold text-text-primary tabular-nums">{line.count}</span>
          {word}
        </span>
        <span className="block pt-0.5 text-xs text-text-muted tabular-nums">{tn("line.days", line.days)}</span>
      </span>
      {/* Keeps the figures of a row without a page in line with the others */}
      {pageOf(line, period) ? <Chevron /> : <span className="size-4 shrink-0 @max-[14rem]:hidden" />}
    </Target>
  );
}

/** The ten of one kind. Equal counts share a place. */
function List({ title, lines, period, empty, unnamed }: { title: string; lines: Line[]; period: Period; empty: string; unnamed: string }) {
  const [first, ...rest] = lines;
  const placeOf = (line: Line) => lines.findIndex((other) => other.count === line.count) + 1;
  return (
    <section>
      <h2 className="pt-6 pb-2 font-semibold text-text-secondary">{title}</h2>
      {first ? (
        <ol className="@container rounded-xl border border-border bg-bg-card">
          <li>
            <First line={first} period={period} />
          </li>
          {rest.map((line) => (
            <li key={line.id} className="border-t border-border last:rounded-b-xl">
              <Row line={line} place={placeOf(line)} period={period} />
            </li>
          ))}
        </ol>
      ) : (
        <p className="rounded-xl border border-border bg-bg-card px-4 py-3 text-text-muted">{empty}</p>
      )}
      {unnamed && <p className="px-4 pt-2 text-sm text-text-muted">{unnamed}</p>}
    </section>
  );
}

/** The lifts and pistes ridden most, over all areas. */
export function MostRiddenPage() {
  const [params, setParams] = useSearchParams();
  const current = useQuery(meQuery).data?.current_season;
  const asked = periodOf(params.get("season"), current);
  const all = useQuery(allMostRiddenQuery);
  const limited = all.data === null;
  const period = limited ? "this" : asked;
  const label = labelOf(period, current);
  const season = useQuery({ ...seasonMostRiddenQuery(label), enabled: label !== "" });
  const chosen = period ? season : all;
  const found = chosen.data;
  return (
    <Page wide>
      <Heading title={t("most.title")} className="text-2xl font-bold">
        {t("most.title")}
      </Heading>
      <p className="pt-1 pb-3 text-sm text-text-muted">{t("most.intro")}</p>
      {limited && <p className="pb-3 text-sm text-text-muted">{t("area.planLimit")}</p>}
      {/* Nothing until the plan is known: the select would come and go */}
      {all.isFetched && !limited && (
        <div className="flex">
          <SeasonSelect
            period={asked}
            onChange={(value) => setParams(value ? { season: value } : {}, { replace: true, preventScrollReset: true })}
          />
        </div>
      )}
      {found ? (
        <div className={columns.equal}>
          <List
            title={t("most.lifts")}
            lines={found.lifts.items}
            period={period}
            empty={period ? t("most.noLiftsSeason", { when: when(period) }) : t("most.noLifts")}
            unnamed={found.lifts.unnamed ? t("most.unnamedLifts") : ""}
          />
          <List
            title={t("most.pistes")}
            lines={found.pistes.items}
            period={period}
            empty={period ? t("most.noPistesSeason", { when: when(period) }) : t("most.noPistes")}
            unnamed={found.pistes.unnamed ? t("most.unnamedPistes") : ""}
          />
        </div>
      ) : chosen.isError ? (
        <Failed error={chosen.error} texts={{ plan: t("area.planLimit") }} retry={() => void chosen.refetch()} />
      ) : (
        <Loading />
      )}
    </Page>
  );
}
