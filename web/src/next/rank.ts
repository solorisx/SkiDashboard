/** The three orders of "Where next": which areas are ranked, and by what. */
import { groupOf, LIFT_GROUPS, type Line } from "../areas/pistes";
import { isVisited, ridden, total } from "../areas/Totals";
import type { components } from "../generated/api";
import { pisteName, type schemeAt } from "../lines/signs";

export type NextArea = components["schemas"]["NextArea"];
export type Order = "most" | "never" | "nearly";
export type Ranked = NextArea & { left: number; liftsLeft: number; pistesLeft: number };

const share = (area: Ranked) => area.left / total(area);
const byName = (a: Ranked, b: Ranked) => a.name.localeCompare(b.name, "en") || a.id - b.id;

const ORDERS: Record<Order, { takes: (area: Ranked) => boolean; compare: (a: Ranked, b: Ranked) => number }> = {
  most: { takes: () => true, compare: (a, b) => b.left - a.left || share(b) - share(a) || byName(a, b) },
  never: { takes: (area) => !isVisited(area), compare: (a, b) => b.left - a.left || byName(a, b) },
  nearly: { takes: (area) => ridden(area) > 0, compare: (a, b) => a.left - b.left || share(a) - share(b) || byName(a, b) },
};

const withLeft = (area: NextArea): Ranked => {
  const liftsLeft = area.lifts.total - area.lifts.ridden;
  const pistesLeft = area.pistes.total - area.pistes.ridden;
  return { ...area, liftsLeft, pistesLeft, left: liftsLeft + pistesLeft };
};

/** The areas of the order, the best first. An area with nothing left is in none. */
export const rank = (areas: NextArea[], order: Order): Ranked[] =>
  areas
    .map(withLeft)
    .filter((area) => area.left > 0 && ORDERS[order].takes(area))
    .toSorted(ORDERS[order].compare);

export const allRidden = (areas: NextArea[]) => areas.map(withLeft).filter((area) => area.left === 0).length;

const GROUPS: string[] = [...LIFT_GROUPS, "green", "blue", "red", "black", "freeride", "unknown"];
export const lineName = (line: Line) =>
  "lift" in line ? line.name : line.name || line.piste.ref ? pisteName(line.piste) : null;

/**
 * Up to four lines that are left, by name: two lifts, the ones that carry furthest first, then a blue, a red and a
 * black piste. Where one is missing, the next lift or piste takes its place.
 */
export function highlights(lines: Line[], scheme: ReturnType<typeof schemeAt>): Line[] {
  const open = lines
    .filter((line) => line.firstRidden === null && lineName(line))
    .toSorted(
      (a, b) =>
        GROUPS.indexOf(groupOf(a, scheme)) - GROUPS.indexOf(groupOf(b, scheme)) ||
        lineName(a)!.localeCompare(lineName(b)!, "en", { numeric: true }) ||
        a.id - b.id,
    );
  const lifts = open.filter((line) => "lift" in line).slice(0, 2);
  const pistes = ["blue", "red", "black"].flatMap(
    (colour) => open.find((line) => "piste" in line && groupOf(line, scheme) === colour) ?? [],
  );
  const first = [...lifts, ...pistes];
  return [...first, ...open.filter((line) => !first.includes(line))].slice(0, 4);
}
