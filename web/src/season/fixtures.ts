import type { components } from "../generated/api";

export type Recap = components["schemas"]["RecapOut"];
export type RecapArea = components["schemas"]["RecapArea"];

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
