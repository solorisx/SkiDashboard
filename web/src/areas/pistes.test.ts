import { expect, test } from "vitest";

import { areaMap, ridden } from "./fixtures";
import { joinLines, middle } from "./pistes";

const pistes = (...args: Parameters<typeof joinLines>) => joinLines(...args).filter((line) => "piste" in line);

test("ways of one piste are one line, first ridden on the earliest day of a way", () => {
  const map = areaMap([], [
    [11, 11, "Long", "easy"],
    [12, 11, "Long", "easy", { ref: "7" }],
    [13, 11, "Long", "easy"],
    [14, 14, "Other", "easy"],
  ]);
  expect(pistes(map, ridden({}, { 12: "2026-02-01", 13: "2026-01-05" }))).toEqual([
    { id: 11, name: "Long", firstRidden: "2026-01-05", piste: { name: "Long", ref: "7", difficulty: "easy" } },
    { id: 14, name: "Other", firstRidden: null, piste: { name: "Other", ref: null, difficulty: "easy" } },
  ]);
});

test("a connection way is neither listed nor counted, and riding it doesn't ride the piste", () => {
  const map = areaMap([], [
    [21, 21, "Link", null, { counted: false }],
    [22, 22, "Run", "easy"],
    [23, 22, "Run", "easy", { counted: false }],
  ]);
  const found = pistes(map, ridden({}, { 21: "2026-01-01", 23: "2026-01-01" }));
  expect(found.map(({ name, firstRidden }) => [name, firstRidden])).toEqual([["Run", null]]);
});

test("a part with only the number takes the name of its piste, whichever comes first", () => {
  const map = areaMap([], [
    [1, 1, null, "easy", { ref: "5" }],
    [2, 1, "Named", "easy", { ref: "5", counted: false }],
  ]);
  expect(pistes(map, ridden())).toEqual([{ id: 1, name: "Named", firstRidden: null, piste: { name: "Named", ref: "5", difficulty: "easy" } }]);
});

test("an empty name or number is none", () => {
  const map = areaMap([], [[1, 1, "", "easy", { ref: "" }]]);
  expect(pistes(map, ridden())[0]).toMatchObject({ name: null, piste: { name: null, ref: null } });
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
