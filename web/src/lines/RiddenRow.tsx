/** A ridden lift or piste as a row, on "Most ridden" and on the season's page. */
import type { ReactNode } from "react";
import { Link } from "react-router";

import type { MostRidden } from "../api/areas";
import { type Period, searchOf } from "../areas/period";
import { Chevron } from "../areas/Totals";
import { formatNumber } from "../format";
import { t, tn } from "../messages";
import { beside, gradeOf, LiftSign, liftType, pisteName, PisteSign, schemeAt } from "./signs";

export type Line = MostRidden["lifts"]["items"][number] | MostRidden["pistes"]["items"][number];

export const isLift = (line: Line) => "type" in line;

/** The place in its list: equal figures share one. Pistes go by metres, lifts by rides. */
export function placeOf(lines: Line[], line: Line) {
  const figure = (of: Line) => ("metres" in of ? of.metres : of.count);
  return lines.findIndex((other) => figure(other) === figure(line)) + 1;
}

/** "38.6 km" of a piste; a lift has none. */
export const distanceOf = (line: Line) =>
  "metres" in line ? t("stat.kilometres", { kilometres: formatNumber(line.metres / 1000, 1) }) : null;

/** The line's own page, in the area it is listed under and of the same period. A line gone from the map has none. */
export const pageOf = (line: Line, period: Period) =>
  line.area && !line.gone ? `/areas/${line.area.id}/${isLift(line) ? "lifts" : "pistes"}/${line.id}${searchOf(period)}` : null;

/** The name, the sign and what the line is in words. */
export function describe(line: Line) {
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
export function whereabouts(line: Line) {
  const area = [line.area?.name, line.gone ? t("most.gone") : ""].filter(Boolean).join(" · ");
  return "type" in line ? area : beside(area, line);
}

const focus = "focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-link";

/** A link to the line's page where it has one. */
export function Target({ line, period, className, children }: { line: Line; period: Period; className: string; children: ReactNode }) {
  const to = pageOf(line, period);
  return to ? (
    <Link to={to} className={`${className} ${focus}`}>
      {children}
    </Link>
  ) : (
    <div className={className}>{children}</div>
  );
}

const COMMA = ", ";

/** Between a distance and the runs, which a screen reader would else run together. */
export const Pause = () => <span className="sr-only">{COMMA}</span>;

/** A line by its place: the name with its sign, then how often a lift was ridden and on how many days, or how far a
 * piste was and in how many runs.
 */
export function Row({ line, place, period }: { line: Line; place: number; period: Period }) {
  const { name, type, sign } = describe(line);
  const where = whereabouts(line);
  const kind = type && `${type}, `;
  const word = ` ${tn(isLift(line) ? "most.rides" : "most.runs", line.count)}`;
  const distance = distanceOf(line);
  // A distance takes more room than a count: it goes below the name sooner, so that names stay whole
  const [wrap, basis] = distance ? ["@max-[20rem]:flex-wrap", "@max-[20rem]:basis-32"] : ["", ""];
  return (
    <Target line={line} period={period} className={`flex min-h-14 items-center gap-x-3 rounded-[inherit] px-4 py-2 @max-[14rem]:flex-wrap @max-[14rem]:px-2 ${wrap}`}>
      <span className="min-w-5 text-sm text-text-muted tabular-nums">{place}</span>
      {sign}
      {/* The sign says it to the eye only */}
      <span className={`min-w-0 flex-1 @max-[14rem]:basis-32 ${basis}`}>
        <span className="block leading-tight font-semibold hyphens-auto">{name}</span>
        {kind && <span className="sr-only">{kind}</span>}
        {where && <span className="block text-xs text-text-muted">{where}</span>}
      </span>
      <span className="ml-auto shrink-0 text-right leading-tight">
        <span className="block text-sm text-text-muted">
          <span className="text-lg font-extrabold whitespace-nowrap text-text-primary tabular-nums">{distance ?? line.count}</span>
          {distance ? <Pause /> : word}
        </span>
        <span className="block pt-0.5 text-xs text-text-muted tabular-nums">
          {distance ? `${line.count}${word}` : tn("line.days", line.days)}
        </span>
      </span>
      {/* Keeps the figures of a row without a page in line with the others */}
      {pageOf(line, period) ? <Chevron /> : <span className="size-4 shrink-0 @max-[14rem]:hidden" />}
    </Target>
  );
}
