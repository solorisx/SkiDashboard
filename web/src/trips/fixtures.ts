import type { DayRow } from "../api/days";
import type { Trip, TripRow } from "../api/trips";

// Made-up trips for the tests of these screens
export const tripRow = (change: Partial<TripRow> = {}): TripRow => ({
  id: 5,
  name: null,
  areas: [{ id: 3, name: "Fictive Peak" }],
  start: "2026-02-14",
  end: "2026-02-15",
  season: "2025-2026",
  days: 2,
  descent: 9160,
  ...change,
});

export const ride = (change: Partial<DayRow> = {}): DayRow => ({
  id: 7,
  date: "2026-02-14",
  season: "2025-2026",
  area: { id: 3, name: "Fictive Peak" },
  processed: true,
  lift_rides: 4,
  descent: 3000,
  new: { lifts: 0, pistes: 0 },
  device: null,
  ...change,
});

export const trip = (change: Partial<Trip> = {}): Trip => ({
  ...tripRow(),
  lift_rides: 12,
  new: { lifts: 1, pistes: 2 },
  rides: [
    ride({ id: 9, date: "2026-02-15", descent: 5000 }),
    ride({ id: 8, date: "2026-02-14", descent: 3390 }),
    ride({ id: 7, date: "2026-02-14", descent: 2880 }),
  ],
  ...change,
});
