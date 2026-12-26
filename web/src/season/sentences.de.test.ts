import { expect, test, vi } from "vitest";

import { mistakes } from "../messages/check";
import { chf } from "../passes/fixtures";
import { riddenText, summary as allSummary } from "./AllSeasons";
import { aDay, partsOf } from "./Cost";
import { recap, recapArea, seasonCost } from "./fixtures";
import { summary } from "./SeasonPage";
import { altText } from "./SeasonPicture";

const german = vi.hoisted(() => ({
  "recap.days.one": "{count} Skitag",
  "recap.days.other": "{count} Skitage",
  "recap.in.one": "{days} in {count} Gebiet",
  "recap.in.other": "{days} in {count} Gebieten",
  "recap.firstOnly": "{days} in {count} Gebiet, zum ersten Mal",
  "recap.firstAll": "{days} in {count} Gebieten, alle zum ersten Mal",
  "recap.firstSome": "{days} in {areas} Gebieten, davon {count} zum ersten Mal",
  "recap.pistes.one": "{count} Piste",
  "recap.pistes.other": "{count} Pisten",
  "recap.lifts.one": "{count} Lift",
  "recap.lifts.other": "{count} Lifte",
  "recap.ridden.both": "{what} gefahren",
  "recap.ridden.pistes.one": "{count} Piste befahren",
  "recap.ridden.pistes.other": "{count} Pisten befahren",
  "recap.ridden.lifts.one": "{count} Lift gefahren",
  "recap.ridden.lifts.other": "{count} Lifte gefahren",
  "recap.inSeasons.one": "{days} in {count} Saison",
  "recap.inSeasons.other": "{days} in {count} Saisons",
  "recap.andAreas.one": "{days} {inSeasons} und {count} Gebiet",
  "recap.andAreas.other": "{days} {inSeasons} und {count} Gebieten",
  "inSeasons.one": "in {count} Saison",
  "inSeasons.other": "in {count} Saisons",
  "recap.picture.alt": "Bild der Saison {season}",
  "recap.picture.altSoFar": "Bild der Saison {season}, bisher",
  "recap.cost.aDay": "{amount} pro Skitag",
  "recap.cost.aDay.soFar": "Bisher {amount} pro Skitag",
  "recap.cost.aDay.atLeast": "Mindestens {amount} pro Skitag",
  "recap.cost.aDay.atLeastSoFar": "Bisher mindestens {amount} pro Skitag",
  "recap.cost.passes.one": "Pass {amount}",
  "recap.cost.passes.other": "Pässe {amount}",
  "recap.cost.tickets.one": "Tageskarten {amount} an {count} Tag",
  "recap.cost.tickets.other": "Tageskarten {amount} an {count} Tagen",
  "recap.cost.ticketsOnly.one": "Tageskarten {amount} an {count} Tag",
  "recap.cost.ticketsOnly.other": "Tageskarten {amount} an {count} Tagen",
  "recap.cost.tickets.atLeast.one": "Tageskarten mindestens {amount} an {count} Tag",
  "recap.cost.tickets.atLeast.other": "Tageskarten mindestens {amount} an {count} Tagen",
  "recap.cost.ticketsOnly.atLeast.one": "Tageskarten mindestens {amount} an {count} Tag",
  "recap.cost.ticketsOnly.atLeast.other": "Tageskarten mindestens {amount} an {count} Tagen",
}));
vi.mock("../messages/en/season", async (original) => {
  const { season } = await original<typeof import("../messages/en/season")>();
  return { season: { ...season, ...german } };
});
vi.mock("../messages/en/app", async (original) => {
  const { app } = await original<typeof import("../messages/en/app")>();
  return { app: { ...app, "list.and": "{first} und {second}" } };
});

/** `count` areas, the first `first` of them new. */
const skied = (days: number, count: number, first = 0, seasons = 0) => ({
  ...recap,
  days,
  areas: Array.from({ length: count }, (_, i) => recapArea(i + 1, `Area ${i + 1}`, 1, { first_time: i < first })),
  seasons: Array.from({ length: seasons }, () => ({ season: "2025-2026", days, months: [] })),
});

test("the made-up catalogue could be a real one", async () => {
  const { season } = await vi.importActual<typeof import("../messages/en/season")>("../messages/en/season");
  expect(mistakes(season, german, "de")).toEqual([]);
});

test.each([
  [0, 0, 0, "0 Skitage"],
  [1, 1, 0, "1 Skitag in 1 Gebiet"],
  [3, 3, 0, "3 Skitage in 3 Gebieten"],
  [1, 1, 1, "1 Skitag in 1 Gebiet, zum ersten Mal"],
  [3, 3, 3, "3 Skitage in 3 Gebieten, alle zum ersten Mal"],
  [3, 3, 1, "3 Skitage in 3 Gebieten, davon 1 zum ersten Mal"],
])("a season of %i days in %i areas, %i new", (days, areas, first, text) => {
  expect(summary(skied(days, areas, first))).toBe(text);
});

test.each([
  [0, 0, 0, "0 Skitage in 0 Saisons"],
  [1, 1, 1, "1 Skitag in 1 Saison und 1 Gebiet"],
  [3, 3, 3, "3 Skitage in 3 Saisons und 3 Gebieten"],
  [3, 1, 0, "3 Skitage in 1 Saison"],
])("all seasons: %i days, %i seasons, %i areas", (days, seasons, areas, text) => {
  expect(allSummary(skied(days, areas, 0, seasons))).toBe(text);
});

test.each([
  [0, 0, ""],
  [1, 0, "1 Piste befahren"],
  [3, 0, "3 Pisten befahren"],
  [0, 1, "1 Lift gefahren"],
  [0, 3, "3 Lifte gefahren"],
  [1, 3, "1 Piste und 3 Lifte gefahren"],
])("%i pistes and %i lifts ridden", (pistes, lifts, text) => {
  expect(riddenText(pistes, lifts)).toBe(text);
});

test.each([
  [false, false, "CHF\u00a041.09 pro Skitag"],
  [false, true, "Bisher CHF\u00a041.09 pro Skitag"],
  [true, false, "Mindestens CHF\u00a041.09 pro Skitag"],
  [true, true, "Bisher mindestens CHF\u00a041.09 pro Skitag"],
])("the cost of a day: at least %s, so far %s", (from_lowest, soFar, text) => {
  expect(aDay(seasonCost({ from_lowest }), soFar)).toBe(text);
});

test.each([
  [0, "Tageskarten CHF\u00a060 an 0 Tagen"],
  [1, "Tageskarten CHF\u00a060 an 1 Tag"],
  [3, "Tageskarten CHF\u00a060 an 3 Tagen"],
])("day tickets alone, for %i days", (ticket_days, text) => {
  const cost = seasonCost({ pass_ids: [], passes: [], tickets: [chf("60.00")], ticket_days, unpriced_days: 0 });
  expect(partsOf(cost)).toBe(text);
});

test.each([
  [0, ""],
  [1, "Pass CHF\u00a0890"],
  [3, "Pässe CHF\u00a0890"],
])("%i passes", (count, text) => {
  const cost = seasonCost({ pass_ids: Array(count).fill(1), passes: count ? [chf("890.00")] : [], tickets: [] });
  expect(partsOf(cost)).toBe(text);
});

test.each([
  [1, "an 1 Tag"],
  [3, "an 3 Tagen"],
])("tickets of which some cost more, for %i days, alone and after a pass", (ticket_days, days) => {
  const change = { tickets: [chf("60.00")], ticket_days, unpriced_days: 0, from_lowest: true };
  expect(partsOf(seasonCost({ ...change, pass_ids: [], passes: [] }))).toBe(`Tageskarten mindestens CHF\u00a060 ${days}`);
  expect(partsOf(seasonCost({ ...change, pass_ids: [1], passes: [chf("890.00")] }))).toBe(
    `Pass CHF\u00a0890 · Tageskarten mindestens CHF\u00a060 ${days}`,
  );
});

test.each([
  [false, false, "Bild der Saison 2025/26. 3 Skitage. CHF\u00a041.09 pro Skitag"],
  [true, false, "Bild der Saison 2025/26, bisher. 3 Skitage. CHF\u00a041.09 pro Skitag"],
  [false, true, "Bild der Saison 2025/26. 3 Skitage. Mindestens CHF\u00a041.09 pro Skitag"],
])("what the picture says: so far %s, at least %s", (soFar, from_lowest, text) => {
  const season = { ...recap, days: 3, areas: [], new: null, descent: 0 };
  expect(altText("2025-2026", season, soFar, seasonCost({ from_lowest }))).toBe(text);
});
