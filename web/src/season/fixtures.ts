import type { components } from "../generated/api";

export type Recap = components["schemas"]["RecapOut"];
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
});
