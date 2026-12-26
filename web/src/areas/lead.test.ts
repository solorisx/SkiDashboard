import { expect, test } from "vitest";

import type { Area } from "../api/areas";
import { areaLead } from "./lead";

const area = (id: number, name: string, ridden: number, total: number, last_visit: string | null = "2026-01-10"): Area => ({
  id,
  name,
  country: null,
  lifts: { ridden, total },
  pistes: { ridden: 0, total: 0 },
  last_visit,
  on_pass: false,
});

test.each([
  ["", "All of Sampletal ridden"],
  ["this", "All of Sampletal ridden this season"],
  ["2024-2025", "All of Sampletal ridden in 2024/25"],
])("the area visited last is complete, period %j", (period, text) => {
  expect(areaLead([area(1, "Probehorn", 3, 9, "2025-12-01"), area(2, "Sampletal", 5, 5)], period)).toEqual({ text });
});

test("an area of four lines is never said to be complete", () => {
  expect(areaLead([area(1, "Sampletal", 4, 4)], "")).toEqual({ text: "You have skied in 1 area" });
});

test("in all time only the visit just made counts, in a season the last visited complete one", () => {
  const areas = [area(1, "Probehorn", 2, 9, "2026-02-01"), area(2, "Sampletal", 5, 5, "2026-01-01"), area(3, "Testalp", 6, 6, "2025-12-01")];
  expect(areaLead(areas, "")?.text).toBe("You have skied in 3 areas");
  expect(areaLead(areas, "this")?.text).toBe("All of Sampletal ridden this season");
});

test.each([
  ["", "Only 3 left to ride in Musterberg", "/areas/2?show=left"],
  ["this", "Only 3 left to ride in Musterberg this season", "/areas/2?season=this&show=left"],
])("few left leads to what is left, period %j", (period, text, to) => {
  const areas = [area(1, "Probehorn", 2, 9, "2026-02-01"), area(2, "Musterberg", 9, 12)];
  expect(areaLead(areas, period)).toEqual({ text, to });
});

test("few left: the fewest first, then the last visited; one is enough", () => {
  const areas = [area(1, "Probehorn", 18, 20, "2026-02-01"), area(2, "Musterberg", 7, 8, "2026-01-01"), area(3, "Testalp", 7, 8, "2026-01-05")];
  expect(areaLead(areas, "")?.text).toBe("Only 1 left to ride in Testalp");
});

test("5 left are still few", () => {
  expect(areaLead([area(1, "Probehorn", 15, 20)], "")?.text).toBe("Only 5 left to ride in Probehorn");
});

test.each([
  [14, 20, "6 left are too many"],
  [2, 4, "half ridden is not nearly all"],
])("%i of %i: %s", (ridden, total) => {
  expect(areaLead([area(1, "Probehorn", ridden, total)], "")?.text).toBe("You have skied in 1 area");
});

test("a past season has nothing left to ride, and counts in the past", () => {
  const areas = [area(1, "Musterberg", 9, 12), area(2, "Probehorn", 1, 12)];
  expect(areaLead(areas, "2024-2025")).toEqual({ text: "You skied in 2 areas in 2024/25" });
  expect(areaLead(areas, "this")?.text).toBe("Only 3 left to ride in Musterberg this season");
});

test("an area never skied in does not count, and without a visited one there is no sentence", () => {
  const unvisited = area(2, "Probehorn", 0, 9, null);
  expect(areaLead([area(1, "Testalp", 1, 9), unvisited], "")?.text).toBe("You have skied in 1 area");
  expect(areaLead([unvisited], "")).toBeNull();
  expect(areaLead([], "this")).toBeNull();
});
