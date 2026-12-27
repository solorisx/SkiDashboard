import type { Day } from "../api/days";
import type { AddedLap, FixRun, NearbyLift, NearbyPiste, Ride, Rides, RunPiste } from "../api/rides";

export const fixDay = (change: Partial<Day> = {}): Day => ({
  id: 7,
  date: "2026-01-10",
  season: "2025-2026",
  area: { id: 3, name: "Fictive Peak" },
  processed: true,
  lift_rides: 2,
  new: { lifts: 0, pistes: 0 },
  time_zone: "Europe/Zurich",
  started_at: "2026-01-10T08:00:00Z",
  ended_at: "2026-01-10T14:30:00Z",
  other_areas: [],
  new_in_season: { lifts: 0, pistes: 0 },
  descent: 4520,
  distance: 23_460,
  longest_run: 2140,
  season_day: 4,
  area_lifts: null,
  runs: [],
  badges: [],
  season_pass: null,
  season_pass_id: null,
  corrected: false,
  from_polar: false,
  strava_url: null,
  uncovered_start: null,
  device: null,
  ...change,
});

export const ride = (change: Partial<Ride> = {}): Ride => ({
  ride_id: 11,
  lift_id: 1,
  name: "Sunny Chair",
  type: "chair_lift",
  at: "2026-01-10T08:05:42Z",
  uphill: true,
  corrected: false,
  ...change,
});

export const runPiste = (change: Partial<RunPiste> = {}): RunPiste => ({
  piste_ids: [5],
  ride_ids: [21],
  name: null,
  ref: "5",
  difficulty: "intermediate",
  is_new_ever: false,
  is_new_season: false,
  listed: true,
  ...change,
});

export const run = (change: Partial<FixRun> = {}): FixRun => ({
  id: 100,
  from: "2026-01-10T08:00:00Z",
  started_at: "2026-01-10T08:14:00Z",
  until: "2026-01-10T08:20:00Z",
  add_at: "2026-01-10T08:12:00Z",
  start: { lat: 47.012, lon: 8.034 },
  lifts: [ride()],
  pistes: [runPiste()],
  ...change,
});

/** Two runs: one with a lift and a piste, one with nothing found. */
export const rides = (change: Partial<Rides> = {}): Rides => ({
  laps: [],
  revision: "1-0",
  runs: [
    run(),
    run({ id: 101, from: "2026-01-10T08:20:00Z", started_at: "2026-01-10T08:30:00Z", until: "2026-01-10T09:00:00Z", add_at: "2026-01-10T08:20:00Z", lifts: [], pistes: [] }),
  ],
  ...change,
});

export const nearby = (change: Partial<NearbyLift> = {}): NearbyLift => ({
  id: 2,
  name: "Far Gondola",
  type: "gondola",
  metres: 40,
  counts: true,
  ...change,
});

export const nearbyPiste = (change: Partial<NearbyPiste> = {}): NearbyPiste => ({
  piste_ids: [8, 9],
  name: "Long Run",
  ref: "8",
  difficulty: "easy",
  metres: 30,
  ...change,
});

/** At 08:40, before the runs of `rides`. */
export const addedLap = (change: Partial<AddedLap> = {}): AddedLap => ({
  at: Date.parse("2026-01-10T07:40:00Z") / 1000,
  lifts: [ride({ ride_id: 61, lift_id: 2, name: "Far Gondola", type: "gondola", at: "2026-01-10T07:40:00Z", corrected: true })],
  pistes: [runPiste({ piste_ids: [8, 9], ride_ids: [71, 72], name: "Long Run", ref: "8", difficulty: "easy" })],
  ...change,
});
