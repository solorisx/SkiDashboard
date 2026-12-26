import { expect, test, vi } from "vitest";

import type { Area } from "../api/areas";
import { mistakes } from "../messages/check";
import { areaLead } from "./lead";

const german = vi.hoisted(() => ({
  "lead.all": "Alles in {area} gefahren",
  "lead.all.this": "Diese Saison alles in {area} gefahren",
  "lead.all.season": "In {season} alles in {area} gefahren",
  "lead.left.one": "Nur noch {count} Linie in {area}",
  "lead.left.other": "Nur noch {count} Linien in {area}",
  "lead.left.this.one": "Diese Saison nur noch {count} Linie in {area}",
  "lead.left.this.other": "Diese Saison nur noch {count} Linien in {area}",
  "lead.areas.one": "Du warst in {count} Gebiet",
  "lead.areas.other": "Du warst in {count} Gebieten",
  "lead.areas.this.one": "Diese Saison warst du in {count} Gebiet",
  "lead.areas.this.other": "Diese Saison warst du in {count} Gebieten",
  "lead.areasPast.one": "In {season} warst du in {count} Gebiet",
  "lead.areasPast.other": "In {season} warst du in {count} Gebieten",
}));
vi.mock("../messages/en/areaLead", () => ({ areaLead: german }));

const area = (id: number, ridden: number, total: number): Area => ({
  id,
  name: "Sampletal",
  country: null,
  lifts: { ridden, total },
  pistes: { ridden: 0, total: 0 },
  last_visit: "2026-01-10",
  on_pass: false,
});
const areas = (count: number) => Array.from({ length: count }, (_, i) => area(i + 1, 1, 9));

test("the made-up catalogue could be a real one", async () => {
  const { areaLead: english } = await vi.importActual<typeof import("../messages/en/areaLead")>("../messages/en/areaLead");
  expect(Object.keys(german).toSorted()).toEqual(Object.keys(english).toSorted());
  expect(mistakes(english, german, "de")).toEqual([]);
});

test.each([
  ["", "Alles in Sampletal gefahren"],
  ["this", "Diese Saison alles in Sampletal gefahren"],
  ["2024-2025", "In 2024/25 alles in Sampletal gefahren"],
])("a complete area, period %j", (period, text) => {
  expect(areaLead([area(1, 5, 5)], period)?.text).toBe(text);
});

test.each([
  [1, "", "Nur noch 1 Linie in Sampletal"],
  [3, "", "Nur noch 3 Linien in Sampletal"],
  [1, "this", "Diese Saison nur noch 1 Linie in Sampletal"],
  [3, "this", "Diese Saison nur noch 3 Linien in Sampletal"],
])("%i left, period %j", (left, period, text) => {
  expect(areaLead([area(1, 12 - left, 12)], period)?.text).toBe(text);
});

test.each([
  [1, "", "Du warst in 1 Gebiet"],
  [3, "", "Du warst in 3 Gebieten"],
  [1, "this", "Diese Saison warst du in 1 Gebiet"],
  [3, "this", "Diese Saison warst du in 3 Gebieten"],
  [1, "2024-2025", "In 2024/25 warst du in 1 Gebiet"],
  [3, "2024-2025", "In 2024/25 warst du in 3 Gebieten"],
])("%i areas, period %j", (count, period, text) => {
  expect(areaLead(areas(count), period)?.text).toBe(text);
});

test("with no area there is no sentence", () => {
  expect(areaLead([], "")).toBeNull();
});
