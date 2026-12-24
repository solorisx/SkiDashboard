import { expect, test } from "vitest";

import type { Season } from "../api/days";
import { range, steps } from "./SeasonLine";

const on = (...days: number[]) => days.map((day) => ({ day, descent: 100 }));
const line = (today: number, now: number[], before: number[]) =>
  ({ today, line: { now: on(...now), before: on(...before) } }) as Season;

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
