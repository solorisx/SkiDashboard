import { expect, test } from "vitest";

import { joinLines } from "../areas/pistes";
import { areaMap, ridden } from "../areas/fixtures";
import { schemeAt } from "../lines/signs";
import { allRidden, highlights, lineName, type NextArea, type Order, rank } from "./rank";

/** `left` of `all`, as lifts first. */
const area = (id: number, name: string, left: number, all: number, change: Partial<NextArea> = {}): NextArea => {
  const lifts = Math.floor(all / 4);
  const riddenAll = all - left;
  const riddenLifts = Math.min(lifts, riddenAll);
  return {
    id,
    name,
    lifts: { ridden: riddenLifts, total: lifts },
    pistes: { ridden: riddenAll - riddenLifts, total: all - lifts },
    last_visit: riddenAll ? "2026-01-10" : null,
    passes: [],
    ...change,
  };
};

// The table of the overview
const table = [
  area(1, "Huge, half ridden", 300, 600),
  area(2, "Large, never visited", 125, 125),
  area(3, "Medium, started", 40, 90),
  area(4, "Small, never visited", 8, 8),
  area(5, "Huge, nearly complete", 3, 600),
];
const names = (areas: NextArea[], order: Order) => rank(areas, order).map(({ name }) => name);

test.each([
  ["most", ["Huge, half ridden", "Large, never visited", "Medium, started", "Small, never visited", "Huge, nearly complete"]],
  ["never", ["Large, never visited", "Small, never visited"]],
  ["nearly", ["Huge, nearly complete", "Medium, started", "Huge, half ridden"]],
] as const)("%s ranks the examples", (order, expected) => {
  expect(names(table, order)).toEqual(expected);
});

test("left is what of lifts and pistes is not ridden", () => {
  const [first] = rank([area(1, "A", 7, 20)], "most");
  expect([first!.left, first!.liftsLeft + first!.pistesLeft]).toEqual([7, 7]);
});

test("a visit without a ride, or a ride from next door, is not never visited", () => {
  const visited = area(1, "Visited", 8, 8, { last_visit: "2026-01-10" });
  const nextDoor = area(2, "Next door", 4, 8, { last_visit: null });
  expect(names([visited, nextDoor], "never")).toEqual([]);
  expect(names([visited, nextDoor], "nearly")).toEqual(["Next door"]);
});

test("ties go to the share, then the name, then the id", () => {
  const same = [area(3, "Beta", 10, 20), area(2, "Alpha", 10, 20), area(1, "Alpha", 10, 20), area(4, "Zulu", 10, 12)];
  expect(rank(same, "most").map(({ id }) => id)).toEqual([4, 1, 2, 3]);
  // Nearly done: the smaller share left first
  expect(rank(same, "nearly").map(({ id }) => id)).toEqual([1, 2, 3, 4]);
  const unvisited = [area(2, "Beta", 8, 8), area(1, "Beta", 8, 8), area(3, "Alpha", 8, 8)];
  expect(rank(unvisited, "never").map(({ id }) => id)).toEqual([3, 1, 2]);
});

test("an area with nothing left is in no order, and is counted", () => {
  const areas = [area(1, "Done", 0, 8), area(2, "Open", 2, 8), area(3, "Nothing to count", 0, 0)];
  for (const order of ["most", "nearly", "never"] as const) expect(names(areas, order)).not.toContain("Done");
  expect(names(areas, "most")).toEqual(["Open"]);
  expect(allRidden(areas.slice(0, 2))).toBe(1);
});

const linesOf = (lifts: Parameters<typeof areaMap>[0], ways: Parameters<typeof areaMap>[1], done = ridden()) =>
  highlights(joinLines(areaMap(lifts, ways), done), schemeAt(8, 47)).map(lineName);

test("the lines named: two lifts by type, then blue, red and black", () => {
  expect(
    linesOf(
      [
        [1, "Drag", "drag_lift"],
        [2, "Chair", "chair_lift"],
        [3, "Gondola", "gondola"],
        [4, null, "cable_car"],
      ],
      [
        [10, 10, "Black", "advanced"],
        [11, 11, "Red", "intermediate"],
        [12, 12, "Blue", "easy"],
        [13, 13, null, "easy"],
      ],
    ),
  ).toEqual(["Gondola", "Chair", "Blue", "Red"]);
});

test("a gap is filled from the rest, and a ridden line is not named", () => {
  const done = ridden({ 1: "2026-01-10" });
  expect(
    linesOf(
      [[1, "Ridden", "gondola"], [2, "Chair", "chair_lift"]],
      [
        [10, 10, "Black", "advanced"],
        [11, 11, "Other black", "advanced"],
        [12, 12, "Green", "novice"],
      ],
      done,
    ),
  ).toEqual(["Chair", "Black", "Green", "Other black"]);
  expect(linesOf([[1, "A", "gondola"], [2, "B", "gondola"], [3, "C", "gondola"]], [])).toEqual(["A", "B", "C"]);
});
