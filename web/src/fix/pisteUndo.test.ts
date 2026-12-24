import { expect, test } from "vitest";

import type { Rides, RunPiste } from "../api/rides";
import { rides, run, runPiste } from "./fixtures";
import { type PisteAction, pisteUndo, sameWays, waysOf } from "./useFix";

// A piste of the map has the ways that the picker offers, and ones of the same name that it doesn't: a connection, a
// short way. The run shows them all as one item
const PISTES = [
  { offered: [1, 2, 3], others: [4, 5] },
  { offered: [11, 12], others: [13] },
  { offered: [21], others: [] },
];
const WAYS = PISTES.flatMap(({ offered, others }) => [...offered, ...others]);
const pisteOf = (way: number) => PISTES.findIndex(({ offered, others }) => [...offered, ...others].includes(way));

/** The day with one run that has these ways ridden, as the server lists it. */
function day(ways: number[]): Rides {
  const items: RunPiste[] = PISTES.flatMap((_, piste) => {
    const own = ways.filter((way) => pisteOf(way) === piste).toSorted((a, b) => a - b);
    return own.length ? [runPiste({ piste_ids: own })] : [];
  });
  return rides({ runs: [run({ pistes: items })] });
}

/** The server's writes, as far as they change the ways. Null where it refuses. */
function write(ways: number[], action: PisteAction): number[] | null {
  const itemOf = (way: number) => ways.filter((other) => pisteOf(other) === pisteOf(way));
  if (action.type === "piste") return ways.filter((way) => !itemOf(action.pisteId).includes(way));
  const wanted = action.body.piste_ids;
  const old = action.type === "swapPiste" ? itemOf(action.pisteId) : [];
  const elsewhere = ways.filter((way) => !old.includes(way));
  const added = wanted.filter((way) => !elsewhere.includes(way));
  if (!added.length || sameWays(added.toSorted(), old.toSorted())) return null;
  return [...elsewhere, ...added];
}

/** Numbers from 0 to below `count`, the same in every run. */
function dice(seed: number) {
  let state = seed;
  return (count: number) => {
    state = (state * 48_271) % 2_147_483_647;
    return state % count;
  };
}

function step(roll: (count: number) => number) {
  const ways = WAYS.filter(() => roll(3) === 0);
  const before = day(ways);
  const items = before.runs[0]!.pistes;
  const item = items[roll(items.length || 1)]?.piste_ids;
  const piste_ids = PISTES[roll(PISTES.length)]!.offered;
  const revision = before.revision;
  const kind = item ? roll(3) : 0;
  const action: PisteAction =
    kind === 0
      ? { type: "addPiste", body: { run_id: 100, piste_ids, revision } }
      : kind === 1
        ? { type: "swapPiste", runId: 100, pisteId: item![0]!, body: { piste_ids, revision } }
        : { type: "piste", runId: 100, pisteId: item![0]!, revision };
  const after = write(ways, action);
  if (!after) return null;
  const back = pisteUndo(action, before, day(after));
  if (!back) return { kind: action.type, undone: false };
  const restored = write(after, back as PisteAction);
  expect([action, restored && waysOf(day(restored), 100)]).toEqual([action, waysOf(before, 100)]);
  return { kind: action.type, undone: true };
}

test("every Undo of a random write gives the ways of before", () => {
  const roll = dice(389);
  const steps = Array.from({ length: 3000 }, () => step(roll)).filter((done) => done !== null);
  for (const kind of ["addPiste", "swapPiste", "piste"]) {
    expect(steps.filter((done) => done.kind === kind && done.undone).length).toBeGreaterThan(100);
  }
  // Only a change into a piste that the run has a part of is left without
  expect(steps.filter((done) => !done.undone).every((done) => done.kind === "swapPiste")).toBe(true);
});
