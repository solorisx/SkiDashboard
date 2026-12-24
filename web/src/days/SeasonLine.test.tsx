import { expect, test } from "vitest";

import type { Season } from "../api/days";
import { range, steps } from "./SeasonLine";

const on = (...days: number[]) => days.map((day) => ({ day, descent: 100 }));
const line = (end: number, now: number[], before: number[], before_until = end) =>
  ({ line: { now: on(...now), before: on(...before), end, before_until } }) as Season;

test("from 3 days before the first day of either season to today, at most 7 days after the last", () => {
  expect(range(line(176, [170], [150, 300]))).toEqual([147, 176]);
  expect(range(line(200, [170], [150, 300]))).toEqual([147, 177]);
  expect(range(line(176, [140, 172], [150]))).toEqual([137, 176]);
});

test("without a day this season, last season in full", () => {
  expect(range(line(40, [], [150, 300]))).toEqual([147, 307]);
});

test("steps end at the last day shown, and leave out what comes later", () => {
  expect(steps(on(150, 160, 300), [147, 176])).toEqual([
    [147, 0],
    [150, 0],
    [150, 100],
    [160, 100],
    [160, 200],
    [176, 200],
  ]);
});

test("last season ends on the day its figure does, also where a 29 February lies between", () => {
  // Day 244 of the season before is one past what counts: it neither widens the line nor adds to it
  expect(range(line(244, [200], [150, 244], 243))).toEqual([147, 207]);
  expect(steps(on(150, 244), [147, 244], 243).at(-1)).toEqual([244, 100]);
  // The other way round it counts, and is drawn at the end
  expect(steps(on(150, 244), [147, 243], 244).slice(-2)).toEqual([
    [243, 200],
    [243, 200],
  ]);
});

test("a day ahead of today is drawn, also as the only one", () => {
  expect(range(line(177, [177], []))).toEqual([174, 177]);
  expect(steps(on(177), [174, 177])).toEqual([
    [174, 0],
    [177, 0],
    [177, 100],
    [177, 100],
  ]);
});
