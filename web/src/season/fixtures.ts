import type { components } from "../generated/api";

export type Recap = components["schemas"]["RecapOut"];
export type SeasonCost = components["schemas"]["CostOut"];
export type RecapArea = components["schemas"]["RecapArea"];
export type BestDay = components["schemas"]["BestDay"];

export const recapArea = (id: number, name: string, days: number, change: Partial<RecapArea> = {}): RecapArea => ({
  id,
  name,
  page: true,
  days,
  new: { lifts: 1, pistes: 5 },
  first_time: false,
  ...change,
});

/** Made-up ski days: per month its dates, those with something new marked "*" */
const MONTHS = [
  ["2025-11", "22* 23 29 30"],
  ["2025-12", "6* 7 13* 20* 27* 28* 29* 30* 31"],
  ["2026-01", "1 2* 10 11 17* 24* 25 31"],
  ["2026-02", "1 7 8 14* 15* 16* 17* 19* 20* 21* 28"],
  ["2026-03", "1 7* 8 14* 15 21* 28 29"],
  ["2026-04", "3* 4 5 11 12"],
] as const;
/** The days the best days lead to */
const RECORDS: Record<string, number> = { "2026-02-14": 41, "2026-02-15": 42, "2026-02-17": 43 };

/** The 45 days of `recap`: 22 lifts and pistes new on 14 February, 83 on the other marked days */
export const skiDates: NonNullable<Recap["dates"]> = MONTHS.flatMap(([month, days]) =>
  days.split(" ").map((day) => ({ date: `${month}-${day.replace("*", "").padStart(2, "0")}`, fresh: day.endsWith("*") })),
).map(({ date, fresh }, i, all) => {
  const others = all.filter((day) => day.fresh && day.date !== "2026-02-14");
  const at = others.findIndex((day) => day.date === date);
  return {
    date,
    day_id: RECORDS[date] ?? 100 + i,
    area: date === "2026-02-17" ? null : "Fictive Peak",
    new: !fresh ? 0 : date === "2026-02-14" ? 22 : at < 20 ? 4 : 3,
  };
});

/** A made-up season that is over */
export const recap: Recap = {
  season: "2025-2026",
  first: "2025-11-22",
  last: "2026-04-12",
  days: 45,
  new: { lifts: 31, pistes: 74 },
  areas: [
    recapArea(1, "Fictive Peak", 16),
    recapArea(2, "Beispielalp", 11, { new: { lifts: 1, pistes: 4 } }),
    recapArea(3, "Musterberg", 7, { new: { lifts: 3, pistes: 12 } }),
    recapArea(4, "Grand Exemple – Les Quatre Vallons", 7, { new: { lifts: 21, pistes: 42 }, first_time: true }),
    recapArea(5, "Sampletal", 3, { new: { lifts: 0, pistes: 0 } }),
    recapArea(6, "Probehorn", 1, { new: { lifts: 4, pistes: 6 }, first_time: true, page: false }),
  ],
  days_without_area: 0,
  lift_rides: 592,
  descent: 219_060,
  distance: 1_711_200,
  best: [
    { kind: "lift_rides", value: 24, date: "2026-02-14", day_id: 41, area: "Fictive Peak" },
    { kind: "pistes", value: 19, date: "2026-02-15", day_id: 42, area: "Fictive Peak" },
    { kind: "new", value: 22, date: "2026-02-14", day_id: 41, area: "Fictive Peak" },
    { kind: "descent", value: 8260, date: "2026-02-17", day_id: 43, area: null },
  ],
  dates: skiDates,
};

/** Days of the months from November, of the season starting in `year`; 0 leaves a month out */
const seasonDays = (year: number, months: number[]) => ({
  season: `${year}-${year + 1}`,
  days: months.reduce((sum, days) => sum + days, 0),
  months: months.flatMap((days, i) => (days ? [{ month: `${i < 2 ? year : year + 1}-${String(((10 + i) % 12) + 1).padStart(2, "0")}-01`, days }] : [])),
});

const allArea = (id: number, name: string, days: number, page = true) => recapArea(id, name, days, { new: null, first_time: null, page });

/** Made-up seasons together */
export const allSeasons: Recap = {
  season: null,
  dates: null,
  first: "2019-12-21",
  last: "2026-12-20",
  days: 187,
  new: null,
  areas: [
    allArea(1, "Fictive Peak", 82),
    allArea(2, "Beispielalp", 37),
    allArea(3, "Musterberg", 24),
    allArea(4, "Sampletal", 16),
    allArea(5, "Grand Exemple – Les Quatre Vallons", 7),
    allArea(6, "Probehorn", 1, false),
  ],
  days_without_area: 0,
  lift_rides: 2431,
  descent: 934_210,
  distance: 7_296_000,
  best: [
    { kind: "lift_rides", value: 27, date: "2024-03-02", day_id: 11, area: "Fictive Peak" },
    { kind: "pistes", value: 19, date: "2026-02-15", day_id: 42, area: "Fictive Peak" },
    { kind: "new", value: 22, date: "2026-02-14", day_id: 41, area: "Fictive Peak" },
    { kind: "descent", value: 9870, date: "2024-03-02", day_id: 11, area: "Fictive Peak" },
  ],
  seasons: [
    seasonDays(2026, [0, 3]),
    seasonDays(2025, [4, 9, 8, 11, 8, 5]),
    seasonDays(2024, [2, 8, 9, 9, 7, 3]),
    seasonDays(2023, [4, 6, 7, 6, 6, 2]),
    seasonDays(2022, [0, 7, 6, 8, 5, 1]),
    seasonDays(2021, [2, 5, 5, 6, 4]),
    seasonDays(2020, [0, 1, 3, 5, 3]),
    seasonDays(2019, [0, 2, 3, 3, 1]),
  ],
};

export const noRecap = (season: string): Recap => ({
  ...recap,
  season,
  first: null,
  last: null,
  days: 0,
  new: { lifts: 0, pistes: 0 },
  areas: [],
  lift_rides: 0,
  descent: 0,
  distance: 0,
  dates: [],
});

/** What the season of `recap` cost, on the pass of `seasonPass` */
export const seasonCost = (change: Partial<SeasonCost> = {}): SeasonCost => ({
  per_day: { amount: "41.09", currency: "CHF" },
  reason: null,
  from_lowest: false,
  passes: [{ amount: "890.00", currency: "CHF" }],
  tickets: [{ amount: "959.00", currency: "CHF" }],
  pass_ids: [1],
  unused_pass_ids: [],
  days: 45,
  ticket_days: 15,
  unpriced_days: 0,
  days_without_area: 0,
  ...change,
});

/** No pass and no day ticket: the page has no card */
export const noCost = seasonCost({ per_day: null, passes: [], tickets: [], pass_ids: [], ticket_days: 0 });

type MostRidden = components["schemas"]["MostRiddenOut"];
type Badges = components["schemas"]["BadgesOut"];

const where = { id: 1, name: "Mount Sample" };
const ridden = (id: number, name: string, count: number) => ({ id, name, area: where, gone: false, count, days: 4 });

/** Made-up lifts and pistes, four of each: the season's page shows three */
export const mostRidden: MostRidden = {
  lifts: {
    items: [ridden(11, "Alpha Gondola", 24), ridden(12, "Beta Chair", 18), ridden(13, "Gamma T-bar", 18), ridden(14, "Delta Lift", 2)].map(
      (line) => ({ ...line, type: "chair_lift" }),
    ),
    unnamed: false,
  },
  pistes: {
    items: (
      [
        [ridden(21, "Bravo Red", 19), "intermediate", 38_600],
        [ridden(22, "Charlie Blue", 12), "easy", 14_200],
        [ridden(23, "Echo Black", 12), "advanced", 9_100],
        [ridden(24, "Foxtrot", 1), "intermediate", 900],
      ] as const
    ).map(([line, difficulty, metres]) => ({
      ...line,
      metres,
      ref: null,
      difficulty,
      lon: 8,
      lat: 47,
    })),
    unnamed: false,
  },
};

type Earned = Badges["earned"][number];

export const earnedBadge = (family: Earned["family"], date: string, change: Partial<Earned> = {}): Earned => ({
  family,
  step: family === "lifts" || family === "pistes" ? 50 : null,
  rarity: "silver",
  name: "",
  description: "",
  day_id: 41,
  date,
  area: { id: 1, name: "Mount Sample", country: "CH", has_page: true },
  network: null,
  place: null,
  new_since: 0,
  ...change,
});

/** Made-up badges, newest first: one of 2026/27, then four of the season of `recap`, then an older one */
export const badges: Badges = {
  earned: [
    earnedBadge("black", "2026-12-20"),
    earnedBadge("lifts", "2026-04-12", { rarity: "gold" }),
    earnedBadge("pistes", "2026-02-14"),
    earnedBadge("red", "2026-01-10", { rarity: "gold" }),
    earnedBadge("visit", "2025-11-22", { rarity: "bronze" }),
    earnedBadge("visit", "2024-12-14", { rarity: "bronze", area: { id: 2, name: "Beispielalp", country: "CH", has_page: true } }),
  ],
  next: [],
};
