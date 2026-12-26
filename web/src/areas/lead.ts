import type { Area } from "../api/areas";
import { t, tn } from "../messages/areaLead";
import { isPast, type Period, searchOf, when } from "./period";
import { isVisited, ridden, total } from "./Totals";

/** An area this small is soon complete and says nothing. */
const LINES_FOR_ALL = 5;
/** "Only n left" up to this many, of an area ridden this far. */
const FEW_LEFT = 5;
const NEARLY = 0.75;

const left = (area: Area) => total(area) - ridden(area);
const lastFirst = (a: Area, b: Area) => (b.last_visit ?? "").localeCompare(a.last_visit ?? "") || a.id - b.id;
const complete = (area: Area) => total(area) >= LINES_FOR_ALL && left(area) === 0;

/** The one sentence Areas opens with, of the areas of the shown period; `to` where it leads somewhere. */
export function areaLead(areas: Area[], period: Period): { text: string; to?: string } | null {
  const visited = areas.filter(isVisited).toSorted(lastFirst);
  if (!visited.length) return null;
  const inPeriod = (text: string) => (period ? `${text} ${when(period)}` : text);

  // In all time only for the visit just made: an area completed long ago would stand here for ever
  const all = (period ? visited : visited.filter((area) => area.last_visit === visited[0]!.last_visit)).find(complete);
  if (all) return { text: inPeriod(t("lead.all", { area: all.name })) };

  if (!isPast(period)) {
    const [near] = visited
      .filter((area) => left(area) >= 1 && left(area) <= FEW_LEFT && ridden(area) / total(area) >= NEARLY)
      .toSorted((a, b) => left(a) - left(b) || lastFirst(a, b));
    if (near) {
      const search = new URLSearchParams(searchOf(period));
      search.set("show", "left");
      return { text: inPeriod(tn("lead.left", left(near), { area: near.name })), to: `/areas/${near.id}?${search}` };
    }
  }
  return { text: inPeriod(tn(isPast(period) ? "lead.areasPast" : "lead.areas", visited.length)) };
}
