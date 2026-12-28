import { expect, test } from "vitest";

import { areaMap, ridden } from "./fixtures";
import { joinLines, middle } from "./pistes";

const pistes = (...args: Parameters<typeof joinLines>) => joinLines(...args).filter((line) => "piste" in line);

test("ways of one piste are one line, with the figures the server gives for it", () => {
  const map = areaMap([], [
    [11, 11, "Long", "easy"],
    [12, 11, "Long", "easy", { ref: "7" }],
    [13, 11, "Long", "easy"],
    [14, 14, "Other", "easy"],
  ]);
  expect(pistes(map, ridden({}, { 11: "2026-01-05" }))).toEqual([
    { id: 11, name: "Long", firstRidden: "2026-01-05", started: "2026-01-05", share: 100, piste: { name: "Long", ref: "7", difficulty: "easy" } },
    { id: 14, name: "Other", firstRidden: null, piste: { name: "Other", ref: null, difficulty: "easy" } },
  ]);
});

test("a started piste is not ridden, and a piste without a counted way is not listed", () => {
  const map = areaMap([], [
    [21, 21, "Link", null, { counted: false }],
    [22, 22, "Run", "easy"],
    [23, 22, "Run", "easy", { counted: false }],
  ]);
  const found = pistes(map, ridden({}, { 21: "2026-01-01", 22: { share: 40, started: "2026-01-01" } }));
  expect(found.map(({ name, firstRidden, share }) => [name, firstRidden, share])).toEqual([["Run", null, 40]]);
});

test("a part with only the number takes the name of its piste, whichever comes first", () => {
  const map = areaMap([], [
    [1, 1, null, "easy", { ref: "5" }],
    [2, 1, "Named", "easy", { ref: "5", counted: false }],
  ]);
  expect(pistes(map, ridden())).toEqual([{ id: 1, name: "Named", firstRidden: null, piste: { name: "Named", ref: "5", difficulty: "easy" } }]);
});

test("a piste takes the grade shown for it, and that of its first way in a document stored without it", () => {
  const map = areaMap([], [
    [1, 1, "Long Run", "easy", { piste_difficulty: "advanced" }],
    [2, 1, "Long Run", "advanced", { piste_difficulty: "advanced" }],
  ]);
  expect(pistes(map, ridden())).toMatchObject([{ id: 1, piste: { difficulty: "advanced" } }]);
  for (const { properties } of map.pistes.features) delete (properties as Partial<typeof properties>).piste_difficulty;
  expect(pistes(map, ridden())).toMatchObject([{ id: 1, piste: { difficulty: "easy" } }]);
});

test("an empty name or number is none", () => {
  const map = areaMap([], [[1, 1, "", "easy", { ref: "" }]]);
  expect(pistes(map, ridden())[0]).toMatchObject({ name: null, piste: { name: null, ref: null } });
});

test("a piste without name and number keeps the lift it is called after and its length", () => {
  const unnamed = { place: { kind: "from" as const, lift: "Sonnbahn" }, length: 2100 };
  const map = areaMap([], [
    [11, 11, null, "easy", unnamed],
    [12, 12, null, "easy"],
  ]);
  expect(pistes(map, ridden({}, {})).map((line) => "piste" in line && line.piste)).toEqual([
    { name: null, ref: null, difficulty: "easy", ...unnamed },
    { name: null, ref: null, difficulty: "easy" },
  ]);
});

test("lifts of the types the user leaves out are left out", () => {
  const map = areaMap(
    [
      [1, "Chair", "chair_lift"],
      [2, "Carpet", "magic_carpet"],
    ],
    [],
  );
  const found = joinLines(map, ridden({ 1: "2026-01-02" }, {}, ["magic_carpet"]));
  expect(found).toEqual([{ id: 1, name: "Chair", firstRidden: "2026-01-02", lift: { type: "chair_lift" } }]);
});

test("the middle of a boundary of several parts", () => {
  const { boundary } = areaMap([], []);
  boundary.coordinates.push([[[9, 46], [9.4, 46.2], [9, 46]]]);
  expect(middle(boundary)).toEqual([8.7, 46.55]);
});
