import type { Day } from "../api/days";

/** The ids of the lines that were ridden for the first time ever. */
export function newLines(runs: Day["runs"]) {
  return {
    lifts: new Set(runs.flatMap((run) => run.lifts.filter((lift) => lift.is_new_ever).map((lift) => lift.lift_id))),
    pistes: new Set(runs.flatMap((run) => run.pistes.filter((piste) => piste.is_new_ever).flatMap((piste) => piste.piste_ids))),
  };
}
