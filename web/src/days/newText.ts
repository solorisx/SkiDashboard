import type { Day } from "../api/days";
import { t, tn } from "../messages";

type Counts = Day["new"];

const join = (parts: (string | 0)[]) => parts.filter(Boolean).join(t("list.separator"));

/** "3 new pistes, 1 new lift", or "" */
export const newText = ({ lifts, pistes }: Counts) =>
  join([pistes && tn("new.pistes", pistes), lifts && tn("new.lifts", lifts)]);

/** The headline of a day with nothing new ever: "First this season: 2 pistes, 1 lift", else "6 runs, 3 lifts" */
export function plainText(day: Day): string {
  const { lifts, pistes } = day.new_in_season;
  const what = join([pistes && tn("count.pistes", pistes), lifts && tn("count.lifts", lifts)]);
  if (what) return t("day.seasonFirsts", { what });
  const ridden = new Set(day.runs.flatMap((run) => run.lifts.map((lift) => lift.lift_id))).size;
  return join([tn("count.runs", day.runs.length), ridden && tn("count.lifts", ridden)]);
}
