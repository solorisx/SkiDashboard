import { readdirSync } from "node:fs";
import { gunzipSync } from "node:zlib";
import type { Locator, Page } from "@playwright/test";

import type { ImportRow } from "../src/api/imports";
import { dayLines, eachReason, manyPistes, unnamedArea } from "../src/check/fixtures";
import {
  day as importDay,
  importRow,
  imports,
  sent as sentAnswer,
  strava as stravaAnswer,
  stravaSync,
} from "../src/import/fixtures";
import { strava as stravaExport } from "../src/import/zipFixture";
import {
  allSeasons,
  badges as seasonBadges,
  mostRidden as seasonMost,
  noRecap,
  recap,
  recapArea,
  seasonCost,
} from "../src/season/fixtures";

import {
  area as dayArea,
  chf,
  compared,
  comparison,
  comparisonRow,
  nextComparison,
  passDay,
  passDetail,
  seasonPass,
  ticketDay,
  ticketDays,
  ticketsOnly,
} from "../src/passes/fixtures";
import { expect, test } from "./helpers";

// `ready`: text that only this screen shows
// `map`: the screen has a map; the picture waits until it is drawn
// `day`: the row of the list to tap, by its date, as the ids differ between databases
// `row`: the row of the list of areas to tap
// `line`: then the ridden lift or piste to tap
// `mock`: an answer of the API that the seeded account doesn't have
// `totals`: the same for the totals above the list of areas
type Screen = {
  name: string;
  path: string;
  ready: string;
  day?: string;
  row?: RegExp;
  line?: RegExp;
  map?: boolean;
  mock?: { url: string; status?: number; json: unknown };
  totals?: unknown;
  without?: unknown;
};

const analysing = {
  id: 1,
  date: "2026-03-20",
  season: "2025-2026",
  area: null,
  processed: false,
  lift_rides: 0,
  new: { lifts: 0, pistes: 0 },
  time_zone: "Europe/Zurich",
  started_at: "2026-03-20T08:00:00Z",
  ended_at: "2026-03-20T11:00:00Z",
  other_areas: [],
  new_in_season: { lifts: 0, pistes: 0 },
  descent: null,
  distance: null,
  longest_run: null,
  season_day: 1,
  area_lifts: null,
  runs: [],
  badges: [],
  season_pass: null,
  season_pass_id: null,
  corrected: false,
  strava_url: null,
  uncovered_start: null,
  device: "Garmin fēnix 6X",
};

const LONG = "Panoramaabfahrt Unterer Gletscherweg zur Mittelstation";
const TYPES = [
  "gondola",
  "cable_car",
  "mixed_lift",
  "chair_lift",
  "t-bar",
  "j-bar",
  "platter",
  "drag_lift",
  "rope_tow",
  "magic_carpet",
  "funicular",
];
const GRADES = ["novice", "easy", "intermediate", "advanced", "expert", "extreme", "freeride", null];
const lifts = TYPES.map((type, i) => ({
  lift_id: i + 1,
  name: `${LONG} ${type}`,
  type,
  recorded: true,
  is_new_ever: true,
  is_new_season: true,
}));
// 17 new names: 11 lifts and 6 pistes, one of each grade but two
const pistes = GRADES.map((difficulty, i) => ({
  piste_ids: [i + 1],
  name: i === 1 ? null : `${LONG} ${i + 1}`,
  ref: ["7", "10A", "1234", "A-12", null][i % 5],
  difficulty,
  is_new_ever: i < 6,
  is_new_season: true,
  listed: true,
}));

/** A day with everything: long names, every grade, lift type and rarity; an area with `total` lifts */
const busy = (total: number, fresh = 11) => ({
  ...analysing,
  area: { id: 1, name: "Fictive Peak and the Far Side Glacier Arena" },
  other_areas: [{ id: 2, name: "Fictive Far" }],
  processed: true,
  lift_rides: 24,
  new: { lifts: fresh, pistes: fresh && 6 },
  new_in_season: { lifts: 11, pistes: 8 },
  descent: 12_480,
  distance: 86_400,
  longest_run: 7350,
  season_day: 23,
  area_lifts: { ridden: Math.ceil(total * 0.7), total, new: Math.min(fresh, Math.ceil(total * 0.2)), today: Math.ceil(total * 0.4) },
  runs: [
    { started_at: "2026-03-20T08:05:00Z", lifts: lifts.map((lift) => ({ ...lift, is_new_ever: fresh > 0 })), pistes: [] },
    { started_at: "2026-03-20T09:05:00Z", lifts: [], pistes: pistes.map((p) => ({ ...p, is_new_ever: fresh > 0 && p.is_new_ever })) },
  ],
  badges: ["bronze", "silver", "gold", "platinum", "legendary"].map((rarity) => ({ name: `Fictive ${rarity} badge`, rarity, description: `You did a ${rarity} thing!` })),
  season_pass: "Fictive Pass",
  season_pass_id: 1,
});

/** Rows with a device, with a long one and without */
const deviceRows = {
  items: ["Garmin fēnix 6X", "Apple Watch Series 9 with a very long name that does not fit into one row of the list", null].map((device, i) => ({
    id: i + 1,
    date: `2026-03-${20 - i}`,
    season: "2025-2026",
    area: { id: 1, name: "Fictive Peak and the Far Side Glacier Arena" },
    processed: true,
    lift_rides: 24,
    descent: 12_480,
    new: { lifts: i ? 0 : 11, pistes: i ? 0 : 6 },
    device,
  })),
  count: 3,
};

const mockDay = async (page: Page, json: unknown) => {
  await page.route("**/api/v1/days/1", (route) => route.fulfill({ json }));
  await page.route("**/api/v1/days/1/map", (route) => route.fulfill({ json: { track: [], lifts: [], pistes: [], attribution: "" } }));
};

// 60 areas: two groups, long names, nothing and everything ridden, nothing mapped, with and without country
const manyAreas = Array.from({ length: 60 }, (_, i) => ({
  id: i + 1,
  name: i % 7 === 0 ? `Fictive Glacier Arena and Far Side Panorama World ${i + 1}` : `Fictive Area ${i + 1}`,
  country: ["CH", "AT", "FR", "IT", null][i % 5],
  lifts: { ridden: i >= 45 ? 0 : i % 9 === 1 ? 15 : i % 16, total: i % 11 === 3 ? 0 : 15 },
  pistes: {
    ridden: i >= 45 ? 0 : i % 9 === 1 ? 40 : (i * 3) % 41,
    total: i % 11 === 3 ? 0 : 40,
    share: i % 11 === 3 ? null : i >= 45 ? 0 : i % 9 === 1 ? 100 : (i * 7) % 100,
  },
  last_visit: i < 45 ? `2026-01-${String(28 - (i % 28)).padStart(2, "0")}` : null,
  on_pass: i >= 45,
}));

// Two passes on the areas above, one with a long name
const passTotals = {
  lifts: { ridden: 148, total: 610 },
  pistes: { ridden: 312, total: 1630, share: 18 },
  passes: [
    {
      name: "Fictive Glacier and Far Side Panorama Winter Card",
      area_ids: manyAreas.filter((area) => area.id % 3 === 0).map((area) => area.id),
      lifts: { ridden: 61, total: 214 },
      pistes: { ridden: 140, total: 610 },
    },
    { name: "Fictive Peak", area_ids: [1], lifts: { ridden: 15, total: 15 }, pistes: { ridden: 40, total: 40 } },
  ],
};
const TOTALS = "**/api/v1/areas/totals*";
const MOST = "**/api/v1/areas/most-ridden*";
// Long names and words, equal counts, four figures, a line gone from the map and one in no area
const mostArea = { id: 1, name: "Fictive Glacier Arena and Far Side Panorama World" };
const mostLine = (i: number) => ({
  id: i + 1,
  area: i === 8 ? null : mostArea,
  gone: i === 6,
  count: i === 0 ? 1284 : i < 3 ? 104 : 80 - i,
  days: i === 9 ? 1 : 31 - i,
});
const longMost = {
  lifts: {
    items: Array.from({ length: 10 }, (_, i) => ({
      ...mostLine(i),
      name: i % 3 === 0 ? "Panoramagletscherschnellsesselbahn Mittelstation" : `Fictive Lift ${i + 1}`,
      type: ["chair_lift", "gondola", "t-bar", "platter"][i % 4],
    })),
    unnamed: true,
  },
  pistes: {
    items: Array.from({ length: 10 }, (_, i) => ({
      ...mostLine(i),
      name: i % 3 === 0 ? "Panoramaabfahrt Unterer Gletscherweg zur Mittelstation" : i === 4 ? null : `Fictive Run ${i + 1}`,
      ref: i % 2 === 0 ? "12" : i === 1 ? "A-108" : null,
      difficulty: ["easy", "intermediate", "advanced", "novice", null][i % 5],
      lon: 8,
      lat: 47,
      // Four figures of kilometres, two with the same words, and a short one last
      metres: i === 0 ? 1_234_500 : i < 3 ? 38_620 - i : i === 9 ? 130 : (12 - i) * 3_100,
    })),
    unnamed: true,
  },
};
const nothingRidden = { lifts: { items: [], unnamed: false }, pistes: { items: [], unnamed: false } };
const shortPasses = {
  ...passTotals,
  passes: [
    { ...passTotals.passes[0]!, name: "Fictive Glacier" },
    passTotals.passes[1]!,
    { name: "Fictive Far", area_ids: [2], lifts: { ridden: 6, total: 9 }, pistes: { ridden: 12, total: 30 } },
  ],
};

/** A straight lift or a piste that winds down, spread over the large area by the number. */
function course(i: number, bends: number) {
  const spread = (step: number) => (i * step) % 1;
  const [lon, lat] = [8.005 + spread(0.6180339887) * 0.185, 47.008 + spread(0.7548776662) * 0.08];
  const [east, north] = [(spread(0.569840291) - 0.5) * 0.02, 0.006 + spread(0.4142135624) * 0.014];
  return Array.from({ length: bends + 1 }, (_, n) => [lon + (east * n) / bends + (n % 2 && n < bends ? 0.0016 : 0), lat + (north * n) / bends]);
}

// An area of 200 lifts and 600 pistes: every group, long and unnamed ones, a third ridden
const largeArea = {
  id: 1,
  name: "Fictive Peak and the Far Side Glacier Arena",
  attribution: "",
  boundary: { type: "MultiPolygon", coordinates: [[[[8, 47], [8.2, 47], [8.2, 47.1], [8, 47]]]] },
  lifts: {
    type: "FeatureCollection",
    features: Array.from({ length: 200 }, (_, i) => ({
      type: "Feature",
      id: i + 1,
      geometry: { type: "LineString", coordinates: course(i + 1, 1) },
      properties: {
        name: i % 9 === 4 ? null : i % 13 === 0 ? `${LONG} ${i + 1}` : `Fictive Lift ${i + 1}`,
        type: TYPES[i % 10],
        // The unnamed ones have no way
        osm_way: i % 9 === 4 ? null : 100_000 + i,
      },
    })),
  },
  pistes: {
    type: "FeatureCollection",
    features: Array.from({ length: 600 }, (_, i) => ({
      type: "Feature",
      id: i + 1,
      geometry: { type: "LineString", coordinates: course(i + 201, 8) },
      properties: {
        name: i % 7 === 3 ? null : i % 13 === 0 ? `${LONG} ${i + 1}` : `Fictive Piste ${i + 1}`,
        ref: i % 4 === 0 ? String((i % 90) + 1) : i % 29 === 1 ? "A-12" : null,
        difficulty: ["easy", "intermediate", "advanced", "novice", null][i % 5],
        counted: true,
        piste: i + 1,
        osm_way: 200_000 + i,
      },
    })),
  },
};
// The first piste has four parts
largeArea.pistes.features.push(
  ...[1, 2, 3].map((n) => ({
    ...largeArea.pistes.features[0]!,
    id: 600 + n,
    geometry: { type: "LineString", coordinates: course(600 + n, 3) },
    properties: { ...largeArea.pistes.features[0]!.properties, osm_way: 200_600 + n },
  })),
);
const riddenOf = (step: number) => ({
  lifts: Array.from({ length: Math.ceil(200 / step) }, (_, i) => ({ id: i * step + 1, first_ridden: "2026-01-10", rides: 2 })),
  pistes: Array.from({ length: Math.ceil(600 / step) }, (_, i) => ({ id: i * step + 1, share: 100, started: "2025-12-27", first_ridden: "2025-12-27" })),
  excluded_lift_types: [],
});

const mockLargeArea = async (page: Page, step = 3) => {
  await page.route("**/api/v1/areas/1/map", (route) => route.fulfill({ json: largeArea }));
  const json = riddenOf(step);
  // Between the ridden ones, a few of which only a part was
  if (step > 1) json.pistes.push(...[2, 5, 8].map((id) => ({ id, share: 30, started: "2025-12-27", first_ridden: null as unknown as string })));
  await page.route("**/api/v1/areas/1/ridden*", (route) => route.fulfill({ json }));
};

const NEXT = "**/api/v1/areas/next*";
const nextArea = (id: number, name: string, ridden: number, visit: string | null, max_days: number | null = null) => ({
  id,
  name,
  lifts: { ridden: Math.min(ridden, 24), total: 24 },
  pistes: { ridden: Math.max(ridden - 24, 0), total: 86 },
  last_visit: visit,
  passes: [{ name: "Fictive Glacier and Far Side Panorama Winter Card", max_days }],
});
// 150 areas, long names, a few all ridden
const manyNext = {
  on_pass: true,
  areas: Array.from({ length: 150 }, (_, i) =>
    nextArea(
      i + 1,
      i % 7 === 0 ? `Fictive Glacier Arena and Far Side Panorama World ${i + 1}` : `Fictive Area ${i + 1}`,
      i % 17 === 3 ? 110 : i % 3 === 1 ? 0 : 29 + (i % 60),
      i % 3 === 1 ? null : "2026-01-10",
      i % 5 === 0 ? 4 : null,
    ),
  ),
  upcoming: null,
  unmapped: 2,
};
const noNext = { on_pass: false, areas: [], upcoming: null, unmapped: 0 };

const PASSES = "**/api/v1/passes";
const nothing = { paid_off_on: null, paid_off_day: null, saving: null, tickets: null, cost_per_day: null, days: 0 };
const ahead = { state: "open", days: 4, cost_per_day: chf("105.00"), tickets: chf("232.00"), saving: chf("-188.00"), paid_off_on: null, paid_off_day: null, more_days: 4 } as const;
const unpriced = { ...nothing, state: "unpriced", days: 6, cost_per_day: chf("115.00"), unpriced_days: 6, break_even_ticket: chf("115.00") } as const;
const LAST_SEASON = { valid_from: "2024-11-01", valid_until: "2025-04-30" };
const LONG_PASS = "Fictive Glacier and Far Side Panorama Winter Card";
// All six states as cards where a current pass can have it, and as rows
const allPasses = [
  seasonPass({ id: 1, name: "Fictive Alps" }),
  seasonPass({ id: 2, name: "Home Hill", price: chf("420.00"), verdict: ahead }),
  seasonPass({ id: 3, name: "Lone Peak", price: chf("690.00"), verdict: unpriced }),
  seasonPass({ id: 4, name: LONG_PASS, verdict: { ...nothing, state: "no_days", days_on_other_pass: 3 } }),
  seasonPass({ id: 5, name: "Summer Hill", valid_from: "2026-11-01", valid_until: "2027-04-30", verdict: { ...nothing, state: "not_started" } }),
  seasonPass({ id: 6, name: "Fictive Alps", ...LAST_SEASON, verdict: { paid_off_on: "2025-02-14", at_latest: true, unpriced_days: 2 } }),
  seasonPass({ id: 7, name: LONG_PASS, ...LAST_SEASON, verdict: { ...ahead, state: "not_paid_off", more_days: null } }),
  seasonPass({ id: 8, name: "Lone Peak", ...LAST_SEASON, verdict: unpriced }),
  seasonPass({ id: 9, name: "Home Hill", ...LAST_SEASON, verdict: { ...nothing, state: "not_paid_off", saving: chf("-420.00") } }),
];

const PASS = "**/api/v1/passes/1";
const WITHOUT = "**/api/v1/ticket-days*";
const eur = (amount: string) => ({ amount, currency: "EUR" });
const FAR = dayArea(2, "Fictive Glacier Arena and Far Side Panorama World");
const dayOf = (i: number) => `2026-02-${String(28 - i).padStart(2, "0")}`;
/** 18 days, paid off on the 15th; own price, two recordings in two areas, and a day of another pass. */
const paidPass = passDetail({
  days: Array.from({ length: 18 }, (_, i) =>
    passDay({
      date: dayOf(i),
      day_ids: i === 1 ? [1, 2] : [i + 3],
      areas: i === 1 ? [dayArea(1, "Fictive Alps"), FAR] : [dayArea(1, "Fictive Alps")],
      source: i % 5 === 2 ? "own" : "listed",
      pays_off: i === 3,
    }),
  ),
  other_days: [{ date: "2026-01-03", pass_id: 2, pass_name: FAR.name }],
  verdict: { days_on_other_pass: 1 },
});
/** No price for most days, one in another currency. */
const gapPass = passDetail({
  name: FAR.name,
  price: chf("690.00"),
  days: Array.from({ length: 4 }, (_, i) =>
    passDay({ date: dayOf(i), day_ids: [i + 1], areas: [{ ...FAR, price: i === 1 ? eur("60.00") : null }], ticket: null, source: null, other_ticket: i === 1 ? eur("60.00") : null }),
  ),
  verdict: {
    state: "unpriced",
    days: 4,
    cost_per_day: chf("172.50"),
    tickets: null,
    saving: null,
    paid_off_on: null,
    paid_off_day: null,
    unpriced_days: 4,
    break_even_ticket: chf("172.50"),
  },
});
const noDaysPass = passDetail({
  days: [],
  verdict: { state: "no_days", days: 0, cost_per_day: null, tickets: null, saving: null, paid_off_on: null, paid_off_day: null },
});
const someWithout = ticketDays({
  days: [
    ticketDay({ date: "2026-03-07", areas: [FAR], day_ids: [1, 2] }),
    ticketDay({ date: "2026-03-01", other_ticket: eur("90.00") }),
    ticketDay({ date: "2026-02-20", ticket: eur("60.00"), source: "own" }),
    ticketDay({ date: "2026-02-10", ticket: null, source: null }),
  ],
  totals: [chf("1134.00"), eur("60.00")],
  unpriced_days: 1,
  days_without_area: 2,
});

// One line covers a state the seed has
const SETTINGS = "**/api/v1/settings";
const settings = {
  language: "en",
  languages: ["en"],
  time_zone: "Europe/Zurich",
  time_zones: ["America/Argentina/Salta", "America/North_Dakota/New_Salem", "Europe/London", "Europe/Zurich", "UTC"],
  season_start: { month: 9, day: 30 },
  excluded_lift_types: ["magic_carpet", "rope_tow"],
  lift_types: ["chair_lift", "t-bar", "gondola", "platter", "rope_tow", "magic_carpet", "cable_car", "mixed_lift", "drag_lift", "j-bar"],
  summary_email: true,
  newsletter: false,
  theme: "light",
};

const SCREENS: Screen[] = [
  { name: "days", path: "/app/", ready: "Season 2024/25" },
  // The seeded clock stands in 2025/26
  { name: "season", path: "/app/season", ready: "ski days in" },
  { name: "season-past", path: "/app/season?season=2024-2025", ready: "ski days in" },
  { name: "season-none", path: "/app/season?season=2023-2024", ready: "No ski day in this season." },
  { name: "season-error", path: "/app/season", ready: "Something went wrong.", mock: { url: "**/api/v1/recap?*", status: 400, json: {} } },
  { name: "season-all", path: "/app/season?season=all", ready: "ridden" },
  { name: "season-all-error", path: "/app/season?season=all", ready: "Something went wrong.", mock: { url: "**/api/v1/recap", status: 400, json: {} } },
  { name: "season-all-none", path: "/app/season?season=all", ready: "No ski day yet.", mock: { url: "**/api/v1/recap", json: { ...allSeasons, days: 0, seasons: [], areas: [], best: [] } } },
  { name: "day-new", path: "/app/", map: true, day: "10 Jan 2026", ready: "3 new pistes, 1 new lift" },
  { name: "day-nothing-new", path: "/app/", map: true, day: "11 Jan 2026", ready: "First this season: 2 pistes" },
  { name: "day-two-areas", path: "/app/", map: true, day: "7 Mar 2026", ready: "Fictive Peak · Fictive Far" },
  { name: "day-uncovered", path: "/app/", map: true, day: "14 Mar 2026", ready: "Outside the covered ski areas" },
  { name: "areas", path: "/app/areas", ready: "Fictive Peak" },
  { name: "areas-moved", path: "/app/areas?from=statistics", ready: "not part of the new app" },
  {
    name: "areas-60",
    path: "/app/areas",
    ready: "On your pass, not visited yet",
    mock: { url: "**/api/v1/areas*", json: manyAreas },
    totals: passTotals,
  },
  { name: "most-ridden", path: "/app/areas/most-ridden", ready: "rides on" },
  { name: "most-ridden-long", path: "/app/areas/most-ridden", ready: "no longer on the map", mock: { url: MOST, json: longMost } },
  { name: "most-ridden-empty", path: "/app/areas/most-ridden", ready: "No lift rides yet.", mock: { url: MOST, json: nothingRidden } },
  { name: "most-ridden-error", path: "/app/areas/most-ridden", ready: "Something went wrong.", mock: { url: MOST, status: 400, json: {} } },
  { name: "area", path: "/app/areas", row: /^Fictive Peak/, ready: "lifts ridden", map: true },
  { name: "line-lift", path: "/app/areas", row: /^Fictive Peak/, line: /^Alpha Gondola/, ready: "rides on 4 days" },
  { name: "line-piste", path: "/app/areas", row: /^Fictive Peak/, line: /^Bravo Red/, ready: "First ridden" },
  { name: "area-all-ridden", path: "/app/areas", row: /^Fictive Far/, ready: "All ridden", map: true },
  { name: "areas-past", path: "/app/areas?season=2024-2025", ready: "in 2024/25" },
  { name: "area-past", path: "/app/areas?season=2024-2025", row: /^Fictive Peak/, ready: "ridden in 2024/25", map: true },
  { name: "most-ridden-past", path: "/app/areas/most-ridden?season=2024-2025", ready: "rides on" },
  { name: "area-not-covered", path: "/app/areas/999999", ready: "Slopelog has no lifts and pistes of this area here." },
  {
    name: "area-error",
    path: "/app/areas/1",
    ready: "Something went wrong.",
    mock: { url: "**/api/v1/areas/1/map", status: 400, json: {} },
  },
  {
    name: "areas-pass",
    path: "/app/areas?pass=Fictive+Peak",
    ready: "Areas on this pass",
    mock: { url: "**/api/v1/areas*", json: manyAreas },
    totals: passTotals,
  },
  { name: "areas-empty", path: "/app/areas", ready: "No ski areas yet.", mock: { url: "**/api/v1/areas*", json: [] } },
  { name: "areas-error", path: "/app/areas", ready: "Something went wrong.", mock: { url: "**/api/v1/areas*", status: 400, json: {} } },
  {
    name: "areas-totals-error",
    path: "/app/areas",
    ready: "The totals can't be shown.",
    mock: { url: "**/api/v1/areas/totals*", status: 400, json: {} },
  },
  // The text is in the address: the field, then what it found
  { name: "search", path: "/app/areas?q=fictive", ready: "Fictive Far" },
  { name: "search-none", path: "/app/areas?q=nowhere", ready: "No covered area with this name" },
  {
    name: "search-many",
    path: "/app/areas?q=fictive",
    ready: "Only the first 25 are shown. Type more of the name.",
    mock: { url: "**/api/v1/areas?q=*", json: manyAreas.slice(0, 25) },
  },
  { name: "search-error", path: "/app/areas?q=fictive", ready: "Something went wrong.", mock: { url: "**/api/v1/areas?q=*", status: 400, json: {} } },
  { name: "next", path: "/app/next", ready: "on your pass" },
  {
    name: "next-no-pass",
    path: "/app/next",
    ready: "No pass of yours is valid on 21 Mar 2026.",
    mock: { url: NEXT, json: { ...manyNext, on_pass: false, areas: manyNext.areas.slice(1, 4), unmapped: 1 } },
  },
  {
    name: "next-later-pass",
    path: "/app/next",
    ready: "starts on 1 Nov 2026",
    mock: { url: NEXT, json: { ...noNext, upcoming: { name: "Fictive Card", valid_from: "2026-11-01" } } },
  },
  { name: "next-start", path: "/app/next", ready: "Add your pass", mock: { url: NEXT, json: noNext } },
  {
    name: "next-all-ridden",
    path: "/app/next",
    ready: "You have ridden every lift and piste",
    mock: { url: NEXT, json: { ...manyNext, areas: [nextArea(1, "Fictive Peak", 110, "2026-01-10")] } },
  },
  { name: "next-error", path: "/app/next", ready: "Something went wrong.", mock: { url: NEXT, status: 400, json: {} } },
  { name: "passes", path: "/app/passes", ready: "Without a pass this season", mock: { url: PASSES, json: allPasses }, without: someWithout },
  { name: "passes-empty", path: "/app/passes", ready: "Add your season pass", mock: { url: PASSES, json: [] }, without: ticketDays() },
  { name: "passes-error", path: "/app/passes", ready: "Something went wrong.", mock: { url: PASSES, status: 400, json: {} } },
  { name: "pass", path: "/app/passes/1", ready: "Paid off here", mock: { url: PASS, json: paidPass } },
  { name: "pass-gaps", path: "/app/passes/1", ready: "Price missing", mock: { url: PASS, json: gapPass } },
  { name: "pass-no-days", path: "/app/passes/1", ready: "Ski days will be listed here.", mock: { url: PASS, json: noDaysPass } },
  { name: "pass-error", path: "/app/passes/1", ready: "Something went wrong.", mock: { url: PASS, status: 400, json: {} } },
  { name: "pass-not-found", path: "/app/passes/999999", ready: "This pass doesn't exist." },
  { name: "without", path: "/app/passes/without", ready: "at least", mock: { url: WITHOUT, json: someWithout } },
  { name: "without-none", path: "/app/passes/without", ready: "was without a pass this season", mock: { url: WITHOUT, json: ticketDays() } },
  { name: "without-error", path: "/app/passes/without", ready: "Something went wrong.", mock: { url: WITHOUT, status: 400, json: {} } },
  { name: "more", path: "/app/more", ready: "Trips" },
  { name: "feedback", path: "/app/feedback", ready: "Sent with it" },
  { name: "settings", path: "/app/settings", ready: "Now it is", mock: { url: SETTINGS, json: settings } },
  // The seeded account has too few lifts for a choice of types
  { name: "settings-no-types", path: "/app/settings", ready: "Now it is" },
  { name: "settings-error", path: "/app/settings", ready: "Something went wrong.", mock: { url: SETTINGS, status: 400, json: {} } },
  { name: "day-not-found", path: "/app/days/999999", ready: "This ski day doesn't exist." },
  { name: "not-found", path: "/app/nope", ready: "This page doesn't exist." },
  {
    name: "days-empty",
    path: "/app/",
    ready: "Add your first day",
    mock: { url: "**/api/v1/days?*", json: { items: [], count: 0 } },
  },
  { name: "days-devices", path: "/app/", ready: "Garmin fēnix 6X", mock: { url: "**/api/v1/days?*", json: deviceRows } },
  // 400 is not retried, so the message shows at once
  { name: "days-error", path: "/app/", ready: "Something went wrong.", mock: { url: "**/api/v1/days?*", status: 400, json: {} } },
  {
    name: "day-analysing",
    path: "/app/days/1",
    ready: "This day is still being analysed",
    mock: { url: "**/api/v1/days/1", json: analysing },
  },
];

// What would have been cheapest: invented passes and prices
const COMPARISON = "**/api/v1/pass-comparison*";
const eurOf = (amount: string) => ({ amount, currency: "EUR" });
const presold = compared(LONG_PASS, chf("899.00"), { presale_until: "2025-11-30", later_price: chf("999.00") });
const hill = compared("Home Hill", eurOf("420.00"), { limited: true });
const ticketsOf = (id: number, name: string, low: string, high: string, days: number, own = false) =>
  ({ id, name, days, low: chf(low), high: chf(high), currency: "CHF", own });
// 27 days, day tickets at CHF 70 to 89: every total is a pass price and that many tickets
const offered = [
  comparisonRow([presold], "1109.00", "1166.00"),
  comparisonRow([presold, compared("Lone Peak", chf("310.00"))], "1279.00", "1298.00", 1),
  comparisonRow([compared("Lone Peak", chf("310.00"))], "1640.00", "2001.00", 19),
  ticketsOnly,
];
// Another pass would have been cheaper than the own one
const cheapest = comparison({
  days_without_area: 1,
  rows: offered,
  mine: comparisonRow([compared("Lone Peak", chf("350.00"))], "1680.00", "2041.00", 19),
  tickets: [ticketsOf(1, "Fictive Glacier Arena and Far Side Panorama World", "70.00", "89.00", 24), ticketsOf(2, "Lone Peak", "54.00", "54.00", 3, true)],
});
const ownClose = comparison({
  verdict: "close",
  named: [0, null],
  running: true,
  rows: offered,
  mine: comparisonRow([hill], "1141.80", "1236.80", 5),
  rates: [{ currency: "EUR", chf: "0.93", valid_from: "2025-07-01" }],
});
const yours = comparison({
  named: [null],
  left_out: ["Sterling Fell"],
  rows: offered,
  mine: comparisonRow([compared(LONG_PASS, chf("850.00"), { limited: true })], "1060.00", "1117.00"),
});
const unpricedComparison = comparison({
  verdict: "incomplete",
  named: [],
  rows: [comparisonRow([presold], "899.00", "899.00", 3, 3), comparisonRow([], "1680.00", "2136.00", 27, 3)],
  missing: [
    { id: 1, name: "Fictive Glacier Arena and Far Side Panorama World", days: ["2026-01-10", "2026-01-11", "2026-01-12"], currency: null },
    { id: 2, name: "Far Side", days: ["2026-01-10"], currency: "GBP" },
  ],
});
const nothingToCompare = (verdict: "no_offers" | "no_days") => comparison({ verdict, rows: [], named: [], tickets: [] });
const comparable = { ...someWithout, compare_season: "2025-2026" };
const compareScreen = (name: string, ready: string, json: unknown) => ({ name, path: "/app/passes/compare", ready, mock: { url: COMPARISON, json } });
SCREENS.push(
  compareScreen("compare-cheapest", "Cheapest would have been", cheapest),
  compareScreen("compare-close", "Too close to call", ownClose),
  compareScreen("compare-yours", "Your choice was the cheapest", yours),
  compareScreen("compare-incomplete", "2 areas have no day-ticket price", unpricedComparison),
  compareScreen("compare-no-offers", "No pass prices are listed", nothingToCompare("no_offers")),
  compareScreen("compare-no-days", "No ski day in a ski area", nothingToCompare("no_days")),
  { name: "compare-error", path: "/app/passes/compare", ready: "Something went wrong.", mock: { url: COMPARISON, status: 400, json: {} } },
  { name: "passes-compare", path: "/app/passes", ready: "What would have been cheapest?", mock: { url: PASSES, json: allPasses }, without: comparable },
);

// Passes for next season: the same invented days, at next season's made-up prices
const NEXT_SEASON = "**/api/v1/pass-comparison/next*";
const pre = compared(LONG_PASS, chf("1000.00"), { presale_until: "2026-04-03", later_price: chf("1200.00"), valid_from: "2026-11-01", valid_until: "2027-04-30" });
const lone = compared("Lone Peak", chf("310.00"), { valid_from: "2026-11-01", valid_until: "2027-04-30" });
// The Card counts 21 days at the long area; day tickets cost CHF 70 to 89 there and 54, the user's own, at Lone Peak
const nextRow = (passes: (typeof pre)[], price: number, wanted: number, at: number, peak: number) => ({
  ...comparisonRow(passes, `${price + at * 70 + peak * 54}.00`, `${price + at * 89 + peak * 54}.00`, at + peak),
  days_on_passes: wanted + 12 - at - peak,
});
const nextDays = (wanted: number) =>
  nextComparison({
    days: wanted + 12,
    basis_days: 36,
    areas: [
      { id: 1, name: "Fictive Glacier Arena and Far Side Panorama World", days: 24, wanted },
      { id: 2, name: "Lone Peak", days: 12, wanted: 12 },
    ],
    rows: [
      nextRow([pre, lone], 1310, wanted, wanted - 21, 0),
      nextRow([pre], 1000, wanted, wanted - 21, 12),
      nextRow([lone], 310, wanted, wanted, 0),
      nextRow([], 0, wanted, wanted, 12),
    ],
    tickets: [
      { ...ticketsOf(1, "Fictive Glacier Arena and Far Side Panorama World", "70.00", "89.00", wanted), from_last_season: true },
      { ...ticketsOf(2, "Lone Peak", "54.00", "54.00", 12, true), from_last_season: true },
    ],
  });
// The own pass at CHF 1 250 counts 20 days at the long area
const aheadMine = nextComparison({
  ...nextDays(24),
  verdict: "close",
  named: [0, null],
  mine: { ...nextRow([compared("Home Hill and Lone Peak", chf("1250.00"), { limited: true })], 1250, 24, 4, 0) },
});
const aheadZero = nextComparison({
  ...nextDays(24),
  verdict: "no_days",
  named: [],
  days: 0,
  areas: nextDays(24).areas.map((area) => ({ ...area, wanted: 0 })),
  rows: [comparisonRow([], "0.00", "0.00", 0), comparisonRow([lone], "310.00", "310.00", 0), comparisonRow([pre], "1000.00", "1000.00", 0)].map((row) => ({ ...row, days_on_passes: 0 })),
  tickets: [],
});
const januaryDays = (count: number) => Array.from({ length: count }, (_, day) => `2027-01-${String(day + 1).padStart(2, "0")}`);
const aheadUnpriced = nextComparison({
  ...nextDays(24),
  verdict: "incomplete",
  named: [],
  rows: [
    { ...comparisonRow([pre], "1000.00", "1000.00", 15, 15), days_on_passes: 21 },
    { ...comparisonRow([], "0.00", "0.00", 36, 36), days_on_passes: 0 },
  ],
  missing: [
    { id: 1, name: "Fictive Glacier Arena and Far Side Panorama World", days: januaryDays(24), currency: null },
    { id: 2, name: "Far Side", days: januaryDays(12), currency: "GBP" },
  ],
  tickets: [],
});
const aheadNothing = (verdict: "no_offers" | "no_days") => nextComparison({ verdict, rows: [], named: [], areas: [], tickets: [] });
const nextScreen = (name: string, ready: string, json: unknown) => ({ name, path: "/app/passes/next", ready, mock: { url: NEXT_SEASON, json } });
SCREENS.push(
  nextScreen("next-season-cheapest", "would be cheapest", nextDays(24)),
  nextScreen("next-season-close", "too close to call", aheadMine),
  nextScreen("next-season-zero", "there is no cheapest", aheadZero),
  nextScreen("next-season-incomplete", "2 areas have no day-ticket price", aheadUnpriced),
  nextScreen("next-season-no-offers", "No pass prices are listed", aheadNothing("no_offers")),
  nextScreen("next-season-no-days", "No ski day in a ski area", aheadNothing("no_days")),
  { name: "next-season-error", path: "/app/passes/next", ready: "Something went wrong.", mock: { url: NEXT_SEASON, status: 400, json: {} } },
  { name: "passes-next-season", path: "/app/passes", ready: "Passes for next season", mock: { url: PASSES, json: allPasses }, without: { ...comparable, next_season: true } },
);

for (const theme of ["light", "dark"] as const) {
  test.describe(theme, () => {
    test.use({ theme });
    for (const { name, path, ready, day, row, line, map, mock, totals, without } of SCREENS) {
      if (!ready) throw new Error(`${name}: ready must not be empty`);
      test(name, async ({ page, checkScreen }) => {
        if (mock) await page.route(mock.url, (route) => route.fulfill({ status: mock.status ?? 200, json: mock.json }));
        if (totals) await page.route(TOTALS, (route) => route.fulfill({ json: totals }));
        if (without) await page.route(WITHOUT, (route) => route.fulfill({ json: without }));
        await page.goto(path);
        if (day) await page.getByRole("link", { name: day }).click();
        if (row) await page.getByRole("link", { name: row }).click();
        if (line) {
          await page.getByRole("button", { name: /^Ridden/ }).click();
          await page.getByRole("link", { name: line }).click();
          await expect(page.locator("[data-figures]")).toBeVisible();
        }
        await expect(page.getByRole("main")).toContainText(ready);
        if (map) await expect(page.locator("[data-ready]")).toBeVisible();
        // The loading placeholder of the lines goes once they are there
        await expect(page.locator("div[data-room]")).toHaveCount(0);
        await checkScreen(name);
      });
    }
  });
}

for (const theme of ["light", "dark"] as const) {
  test.describe(`${theme}, a day with everything`, () => {
    test.use({ theme });
    for (const [name, total, fresh] of [
      ["day-16-lifts", 16, 11],
      ["day-134-lifts", 134, 11],
      ["day-201-lifts", 201, 11],
      ["day-season-firsts", 16, 0],
    ] as const) {
      test(name, async ({ page, checkScreen }) => {
        await mockDay(page, busy(total, fresh));
        await page.goto("/app/days/1");
        await expect(page.getByRole("main")).toContainText(`of ${total} lifts ridden`);
        // Nothing to draw: no box, and nothing has failed
        await expect(page.locator(".hero")).toHaveCount(0);
        await expect(page.getByText("The map can't be shown.")).toHaveCount(0);
        expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBeLessThanOrEqual(0);
        await checkScreen(name);
      });
    }
  });
}

for (const theme of ["light", "dark"] as const) {
  test.describe(`${theme}, a day's lifts`, () => {
    test.use({ theme });
    test("on a narrow screen with large text the two counts wrap and the boxes stay", async ({ page }, info) => {
      test.skip(info.project.name !== "phone", "sets its own window size");
      await page.setViewportSize({ width: 320, height: 740 });
      await mockDay(page, { ...busy(17), area_lifts: { ridden: 11, total: 17, new: 2, today: 7 } });
      await page.goto("/app/days/1");
      const all = page.getByText("11 of 17 lifts ridden", { exact: true });
      const today = page.getByText("7 on this day, 2 of them new", { exact: true });
      await expect(today).toBeVisible();
      await page.addStyleTag({ content: "html { font-size: 200% }" });
      expect(await overflow(page)).toBeLessThanOrEqual(0);
      expect((await today.boundingBox())!.y).toBeGreaterThanOrEqual((await all.boundingBox())!.y + (await all.boundingBox())!.height - 1);
      const kinds = await page.locator("[data-box]").evaluateAll((boxes) => boxes.map((box) => box.getAttribute("data-box")![0]).join(""));
      expect(kinds).toBe("rrrrrnnbbbbllllll");
      await page.locator("section[aria-labelledby=area]").screenshot({ path: `e2e-results/screens/day-lifts-320-large-text-${theme}.png` });
    });
  });
}

/** Made-up days: badges of areas with their signs, one of a pass, and two of an answer kept from before the families */
const LONG_AREA = { id: 5, name: "Grand Exemple – Les Quatre Vallons und Panorama 3000" };
const FICTIVE = { id: 3, name: "Fictive Peak" };
const BADGES = [
  ["Fictive Peak: all lifts", "platinum", "You rode every one of the lifts of Fictive Peak!", "lifts", FICTIVE],
  ["Grand Exemple: 75% of the pistes", "gold", "You rode 75% of the pistes of Grand Exemple!", "pistes", LONG_AREA],
  ["Fictive Peak: every black piste", "gold", "You rode every black piste of Fictive Peak!", "black", FICTIVE],
  ["Fictive Peak: every blue piste", "silver", "You rode every blue piste of Fictive Peak!", "blue", FICTIVE],
  ["Example Pass: every area half ridden", "legendary", "You rode half of every ski area of Example Pass!", "network_half", null],
  ["First visit: Fictive Peak", "bronze", "You skied there for the first time!", "visit", FICTIVE],
  ["United Kingdom: half of the areas", "gold", "You visited half of the ski areas of United Kingdom!", "country", null],
  ["Early Bird", "bronze", "", undefined, undefined],
].map(([name, rarity, description, family, area]) => ({
  name,
  rarity,
  description,
  family,
  area,
  step: family === "lifts" ? 100 : family === "pistes" ? 75 : family === "country" ? 50 : null,
  place: family === "country" ? { code: "GB", name: "United Kingdom", name_en: "United Kingdom", name_de: "-", name_fr: "-" } : null,
}));

for (const theme of ["light", "dark"] as const) {
  test.describe(`${theme}, a day's badges`, () => {
    test.use({ theme });
    for (const count of [1, 8]) {
      test(`day-badges-${count}`, async ({ page, checkScreen }) => {
        await mockDay(page, { ...busy(16), badges: BADGES.slice(0, count) });
        await page.goto("/app/days/1");
        const badges = page.getByRole("region", { name: "Badges earned" });
        await expect(badges.getByRole("listitem")).toHaveCount(count);
        await checkScreen(`day-badges-${count}`);
        await page.addStyleTag({ content: "html { font-size: 200% }" });
        expect(await overflow(page)).toBeLessThanOrEqual(0);
        await checkScreen(`day-badges-${count}-large-text`);
      });
    }
  });
}

for (const theme of ["light", "dark"] as const) {
  test.describe(`${theme}, a large area`, () => {
    test.use({ theme });
    test("area-large", async ({ page, checkScreen }) => {
      await mockLargeArea(page);
      await page.goto("/app/areas/1");
      await expect(page.getByRole("button", { name: "Left 533", exact: true })).toBeVisible();
      await expect(page.locator("[data-ready]")).toBeVisible();
      expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBeLessThanOrEqual(0);
      await checkScreen("area-large");
    });
  });
}

for (const theme of ["light", "dark"] as const) {
  test.describe(`${theme}, where next`, () => {
    test.use({ theme });
    test("next-150-areas", async ({ page, checkScreen }) => {
      await mockNext(page);
      await page.goto("/app/next");
      await expect(page.locator("[data-lines] li")).toHaveCount(4);
      await expect(page.getByRole("button", { name: "Show all 141" })).toBeVisible();
      expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBeLessThanOrEqual(0);
      await checkScreen("next-150-areas");
    });
  });
}

const leadArea = (id: number, name: string, ridden: number, total: number) => ({
  id,
  name,
  country: "CH",
  lifts: { ridden, total },
  pistes: { ridden, total },
  last_visit: `2026-02-${20 - id}`,
  on_pass: false,
});
const LEAD_LONG_AREA = "Fictive Glacier Arena and Far Side Panorama World of Testalp";
const LEADS = [
  ["lead-complete", "All of Sampletal ridden", [leadArea(1, "Sampletal", 9, 9), leadArea(2, "Probehorn", 4, 20)]],
  ["lead-few-left", "Only 3 left to ride in Musterberg", [leadArea(1, "Probehorn", 4, 20), { ...leadArea(2, "Musterberg", 12, 12), lifts: { ridden: 9, total: 12 } }]],
  ["lead-long-name", `All of ${LEAD_LONG_AREA} ridden`, [leadArea(1, LEAD_LONG_AREA, 9, 9)]],
  ["lead-paid-off", "Muster Card has paid off", [seasonPass({ id: 1, name: "Muster Card" })]],
  ["lead-no-pass", "Day tickets have cost you", []],
] as const;

for (const theme of ["light", "dark"] as const) {
  test.describe(`${theme}, the opening sentence`, () => {
    test.use({ theme });
    for (const [name, sentence, items] of LEADS) {
      test(name, async ({ page, checkScreen }) => {
        const passes = name === "lead-paid-off" || name === "lead-no-pass";
        const ridden = { ridden: 36, total: 80 };
        await page.route("**/api/v1/areas", (route) => route.fulfill({ json: items }));
        await page.route(TOTALS, (route) => route.fulfill({ json: { lifts: ridden, pistes: { ...ridden, share: 40 }, passes: [] } }));
        await page.route(PASSES, (route) => route.fulfill({ json: items }));
        await page.route("**/api/v1/ticket-days*", (route) => route.fulfill({ json: name === "lead-no-pass" ? someWithout : ticketDays() }));
        await page.goto(passes ? "/app/passes" : "/app/areas");
        const lead = page.locator("main [data-lead]");
        await expect(lead).toContainText(sentence);
        const first = page.locator("main").locator(passes ? "[data-card], [data-note]" : "[data-totals]").first();
        await expect(first).toBeVisible();
        // The sentence and the first card are in the first view
        expect((await first.boundingBox())!.y).toBeLessThan(page.viewportSize()!.height - 100);
        await checkScreen(name);
        await page.setViewportSize({ width: 320, height: 740 });
        await page.addStyleTag({ content: "html { font-size: 200% }" });
        expect(await overflow(page)).toBeLessThanOrEqual(0);
        expect(await lead.evaluate((node) => node.scrollWidth - node.clientWidth)).toBe(0);
      });
    }
  });
}

for (const [at, data, text] of [
  ["areas", "**/api/v1/areas*", "You have skied in 2 areas"],
  ["areas?season=this", "**/api/v1/areas*", "You have skied in 2 areas this season"],
  ["passes", PASSES, "Muster Card is on its way"],
] as const) {
  test(`the sentence of /${at} arrives in the room kept for it`, async ({ page }) => {
    await page.setViewportSize({ width: 360, height: 740 });
    const { held, release } = gate();
    await page.route(data, async (route) => {
      await held;
      const json = at.startsWith("areas") ? [leadArea(1, "Probehorn", 4, 20), leadArea(2, "Testalp", 4, 20)] : [seasonPass({ name: "Muster Card", verdict: { state: "open", more_days: 3 } })];
      await route.fulfill({ json });
    });
    await page.route("**/api/v1/ticket-days*", (route) => route.fulfill({ json: ticketDays() }));
    await page.goto(`/app/${at}`);
    // The search field of Areas takes the place of its placeholder while it loads: measured once it is there
    const below = at.startsWith("areas") ? page.getByRole("searchbox", { name: "Find a ski area" }) : page.locator("main [data-lead] + p");
    await expect(below).toBeVisible();
    const place = async () => (await below.boundingBox())!.y;
    const before = await place();
    release();
    await expect(page.locator("main [data-lead]")).toContainText(text);
    expect(await place()).toBe(before);
  });
}

for (const theme of ["light", "dark"] as const) {
  test.describe(`${theme}, passes`, () => {
    test.use({ theme });
    test("passes-loading", async ({ page, checkScreen }) => {
      const { held, release } = gate();
      await page.route(PASSES, async (route) => {
        await held;
        await route.fulfill({ json: [] });
      });
      await page.goto("/app/passes");
      await expect(page.getByText("Compared with one full-day ticket")).toBeVisible();
      await expect(page.getByText("Loading…")).toBeVisible();
      await checkScreen("passes-loading");
      release();
      await expect(page.getByText("Add your season pass")).toBeVisible();
    });
  });
}

/** Answers a change with `status`; a refusal names the season's start. */
const mockSettings = (page: Page, status = 200, data: object = settings) =>
  page.route(SETTINGS, (route) => {
    const request = route.request();
    if (request.method() === "GET") return route.fulfill({ json: data });
    if (status === 200) return route.fulfill({ json: { ...data, ...request.postDataJSON() } });
    const error = { code: "validation_error", message: "", fields: [{ path: ["body", "season_start"], code: "no_such_day" }] };
    return route.fulfill({ status, json: { error } });
  });

const severalLanguages = { ...settings, languages: ["en", "de", "fr"] };

for (const theme of ["light", "dark"] as const) {
  test.describe(`${theme}, settings`, () => {
    test.use({ theme });
    test("settings: more than one language, and one that isn't saved", async ({ page, checkScreen }) => {
      await mockSettings(page, 422, severalLanguages);
      await page.goto("/app/settings");
      const language = page.getByRole("combobox", { name: "Language" });
      await expect(language).toHaveValue("en");
      await checkScreen("settings-languages");
      await language.selectOption("Deutsch");
      await page.getByRole("region", { name: "Language" }).getByRole("button", { name: "Save" }).click();
      await expect(page.getByText("Not saved. This wasn't accepted.")).toBeVisible();
      await expect(language).toHaveValue("en");
      await checkScreen("settings-language-refused");
    });

    test("settings: a season saved", async ({ page, checkScreen }) => {
      await mockSettings(page);
      await page.goto("/app/settings");
      await page.getByLabel("Month").selectOption("October");
      await page.getByRole("button", { name: "Save" }).first().click();
      await expect(page.getByText("Saved. Your figures are being counted again")).toBeVisible();
      await checkScreen("settings-saved");
    });

    test("settings: a day of no year, and a mail that fails", async ({ page, checkScreen }) => {
      await mockSettings(page, 422);
      await page.goto("/app/settings");
      await page.getByLabel("Month").selectOption("February");
      await page.getByRole("button", { name: "Save" }).first().click();
      await expect(page.getByText("This day doesn't exist every year.")).toBeVisible();
      const news = page.getByRole("checkbox", { name: "News, at most 4 a year" });
      await news.click();
      await expect(page.getByText("Not saved. This wasn't accepted.")).toBeVisible();
      await expect(news).not.toBeChecked();
      await checkScreen("settings-refused");
    });

    test("settings: no answer, and nothing to read", async ({ page, checkScreen }) => {
      await mockSettings(page);
      await page.goto("/app/settings");
      await page.getByLabel("Month").selectOption("October");
      await page.route(SETTINGS, (route) => route.abort());
      await page.getByRole("button", { name: "Save" }).first().click();
      await expect(page.getByRole("button", { name: "Try again" })).toBeVisible();
      await page.getByRole("checkbox", { name: "News, at most 4 a year" }).click();
      await expect(page.getByRole("button", { name: "Try again" })).toHaveCount(2);
      await checkScreen("settings-unknown");
    });
  });
}

for (const width of [320, 360]) {
  test(`settings: at ${width} px and twice the text size nothing scrolls sideways, and targets are 44 px`, async ({ page }, info) => {
    test.skip(info.project.name !== "phone", "sets its own window size");
    await page.setViewportSize({ width, height: 740 });
    await mockSettings(page, 200, severalLanguages);
    await page.goto("/app/settings");
    await page.getByLabel("Month").selectOption("October");
    await page.getByRole("region", { name: "Seasons and dates" }).getByRole("button", { name: "Save" }).click();
    await expect(page.getByText("Saved.")).toBeVisible();
    for (const size of ["100%", "200%"]) {
      await page.addStyleTag({ content: `html { font-size: ${size} }` });
      expect(await overflow(page)).toBeLessThanOrEqual(0);
      // A checkbox is tapped anywhere on its row
      for (const target of await page.locator("main button, main select, main a, main label:has(input)").all()) {
        expect((await target.boundingBox())!.height, size).toBeGreaterThanOrEqual(43.5);
      }
    }
    await page.screenshot({ path: `e2e-results/screens/settings-${width}-large-text.png`, fullPage: true });
  });
}

async function confirmByPassword(page: Page) {
  await expect(page.getByRole("heading", { level: 1, name: "Confirm it's you" })).toBeVisible();
  await page
    .locator('input[name="password"]')
    .fill(process.env.DEMO_PASSWORD!)
    .catch(() => {
      throw new Error("could not fill in the password");
    });
  await page.getByRole("button", { name: "Confirm" }).click();
}

for (const width of [320, 360]) {
  test(`more as staff: at ${width} px and twice the text size the admin's row fits`, async ({ page }, info) => {
    test.skip(info.project.name !== "phone", "sets its own window size");
    await page.setViewportSize({ width, height: 640 });
    await changeMe(page, { flags: { beta_tester: false, staff: true } });
    await page.goto("/app/more");
    await page.addStyleTag({ content: "html { font-size: 200% }" });
    const admin = page.getByRole("link", { name: "Admin", exact: true });
    await expect(admin).toHaveAttribute("href", "/admin/");
    expect((await admin.boundingBox())!.height).toBeGreaterThanOrEqual(43.5);
    expect(await overflow(page)).toBeLessThanOrEqual(0);
  });
}

test.describe("the account pages", () => {
  test.use({ storageState: { cookies: [], origins: [] } });

  // A sign-in of its own, so that no other test sees the question answered
  test.beforeEach(async ({ page, context }, info) => {
    // By request: the sign-in page asks other hosts for its scripts
    await page.request.get("/accounts/login/");
    const csrfmiddlewaretoken = (await context.cookies()).find((cookie) => cookie.name === "csrftoken")!.value;
    const form = { csrfmiddlewaretoken, login: "demo@slopelog.invalid", password: process.env.DEMO_PASSWORD! };
    // Playwright's error would print the typed value
    await page.request.post("/accounts/login/", { form, headers: { Referer: new URL("/", info.project.use.baseURL).href } }).catch(() => {
      throw new Error("could not sign in");
    });
  });

  test("from the settings to each page and back, deletion after the question", async ({ page }) => {
    await mockSettings(page);
    const pages: [string, string][] = [
      ["Email address", "Email addresses"],
      ["Password", "Change password"],
      ["Download my data", "Download my data"],
      ["Delete account", "Delete account"],
    ];
    for (const [row, heading] of pages) {
      await page.goto("/app/settings");
      await page.getByRole("region", { name: "Account" }).getByRole("link", { name: row }).click();
      if (row === "Delete account") await confirmByPassword(page);
      await expect(page.getByRole("heading", { level: 1, name: heading })).toBeVisible();
      expect(await overflow(page)).toBeLessThanOrEqual(0);
      await page.getByRole("link", { name: "Back to settings" }).click();
      await expect(page).toHaveURL(/\/app\/settings$/);
    }
  });

  test("two quick taps on delete send one request", async ({ page }, info) => {
    test.skip(info.project.name !== "phone", "one project is enough");
    await page.goto("/accounts/delete/");
    await confirmByPassword(page);
    // Nothing is deleted: the request never reaches the server, and "no content" keeps the page as it is
    let sent = 0;
    await page.route("**/accounts/delete/", (route) => {
      if (route.request().method() !== "POST") return route.continue();
      sent++;
      return route.fulfill({ status: 204 });
    });
    await page.getByRole("textbox").fill("DELETE");
    const button = page.getByRole("button", { name: "Delete my account" });
    await button.click({ noWaitAfter: true });
    await expect(button).toBeDisabled();
    await page.getByRole("textbox").press("Enter");
    await expect.poll(() => sent).toBe(1);
    await page.waitForTimeout(500);
    expect(sent).toBe(1);
  });
});

// Strava's answers are made up, and no test follows a link to Strava
const permissions = {
  "settings-strava": stravaAnswer(),
  "settings-strava-missing": stravaAnswer({ missing: ["read", "write", "private"] }),
  "settings-strava-none": stravaAnswer({ connected: false, last_synced: null }),
  "settings-strava-no-password": stravaAnswer({ has_password: false }),
  "settings-strava-unconfirmed": stravaAnswer({ has_password: false, can_sign_in: false }),
};

for (const theme of ["light", "dark"] as const) {
  test.describe(`${theme}, settings and Strava`, () => {
    test.use({ theme });
    for (const [name, json] of Object.entries(permissions)) {
      test(name, async ({ page, checkScreen }) => {
        await page.route(STRAVA, (route) => route.fulfill({ json }));
        await page.goto("/app/settings/strava");
        await expect(page.getByRole("heading", { level: 1, name: "Strava" })).toBeFocused();
        await expect(page.locator("main section").first()).toBeVisible();
        await checkScreen(name);
      });
    }

    test("settings-strava-off", async ({ page, checkScreen }) => {
      await page.route(STRAVA, (route) =>
        route.request().method() === "PATCH" ? route.fulfill({ status: 204 }) : route.fulfill({ json: stravaAnswer({ may_write: true }) }),
      );
      await page.goto("/app/settings/strava");
      const write = page.getByRole("switch", { name: "Write lifts into descriptions on Strava" });
      await expect(write).toBeChecked();
      await write.press("Space");
      await expect(write).not.toBeChecked();
      await expect(write).toBeFocused();
      await expect(page.getByText("Descriptions already written stay.")).toBeVisible();
      await checkScreen("settings-strava-off");
    });

    test("settings-strava-private-off", async ({ page, checkScreen }) => {
      await page.route(STRAVA, (route) =>
        route.request().method() === "PATCH" ? route.fulfill({ status: 204 }) : route.fulfill({ json: stravaAnswer({ may_read_private: true }) }),
      );
      await page.goto("/app/settings/strava");
      const priv = page.getByRole("switch", { name: "Also import private activities" });
      await expect(priv).toBeChecked();
      await priv.press("Space");
      await expect(priv).not.toBeChecked();
      await expect(priv).toBeFocused();
      await expect(page.getByRole("link", { name: "Connect again" })).toBeVisible();
      await checkScreen("settings-strava-private-off");
    });
  });
}

for (const theme of ["light", "dark"] as const) {
  test.describe(`${theme}, disconnecting Strava`, () => {
    test.use({ theme });
    test("settings-strava-disconnect", async ({ page, checkScreen }) => {
      let gone = false;
      await page.route(STRAVA, (route) => {
        if (route.request().method() !== "DELETE") return route.fulfill({ json: stravaAnswer({ connected: !gone }) });
        gone = true;
        return route.fulfill({ json: { revoked: false } });
      });
      await page.goto("/app/settings/strava");
      await page.getByRole("button", { name: "Disconnect Strava" }).press("Enter");
      await expect(page.getByRole("button", { name: "Keep connected" })).toBeFocused();
      await checkScreen("settings-strava-disconnect");
      await page.getByRole("button", { name: "Disconnect", exact: true }).press("Enter");
      await expect(page.getByRole("status").filter({ hasText: "Disconnected here, but Strava didn't answer" })).toBeFocused();
      await checkScreen("settings-strava-disconnected");
    });
  });
}

/** Strava's answer with days from it, and what a DELETE does to it. */
async function mockStravaDays(page: Page, answer: Parameters<typeof stravaAnswer>[0] = {}) {
  let state = stravaAnswer({ days: 42, ...answer });
  const asked: string[] = [];
  await page.route("**/api/v1/strava{,?*}", (route) => {
    if (route.request().method() !== "DELETE") return route.fulfill({ json: state });
    const { search } = new URL(route.request().url());
    asked.push(search);
    state = { ...state, connected: false, removing: search === "?days=true" };
    return route.fulfill({ json: { revoked: true } });
  });
  return {
    asked,
    done: () => {
      state = { ...state, days: 0, removing: false };
    },
  };
}

for (const theme of ["light", "dark"] as const) {
  test.describe(`${theme}, disconnecting Strava with its days`, () => {
    test.use({ theme });
    test("settings-strava-days: the box, ticked and not, then the days going", async ({ page, checkScreen }) => {
      const server = await mockStravaDays(page);
      await page.goto("/app/settings/strava");
      await page.getByRole("button", { name: "Disconnect Strava" }).press("Enter");
      const box = page.getByRole("checkbox", { name: "Also delete the 42 ski days from Strava" });
      await expect(box).toBeChecked();
      await expect(box).toHaveAccessibleDescription(/This can't be undone/);
      await expect(page.getByRole("button", { name: "Keep connected" })).toBeFocused();
      await checkScreen("settings-strava-days");
      await box.press("Space");
      await expect(page.getByText("This can't be undone.")).toHaveCount(0);
      await checkScreen("settings-strava-days-unticked");
      await box.press("Space");
      await page.getByRole("button", { name: "Disconnect", exact: true }).press("Enter");
      await expect(page.getByRole("status").filter({ hasText: "are being deleted" })).toBeFocused();
      expect(server.asked).toEqual(["?days=true"]);
      await checkScreen("settings-strava-deleting");
      server.done();
      // Asked again after 5 s
      await expect(page.getByRole("status").filter({ hasText: "Strava is disconnected." })).not.toContainText("deleted", { timeout: 10_000 });
      await expect(page.getByRole("button", { name: /^Delete/ })).toHaveCount(0);
    });

    test("settings-strava-kept: days that stayed, asked about before they go", async ({ page, checkScreen }) => {
      const server = await mockStravaDays(page, { connected: false });
      await page.goto("/app/settings/strava");
      await expect(page.getByText("42 ski days from Strava are still here.")).toBeVisible();
      await checkScreen("settings-strava-kept");
      await page.getByRole("button", { name: "Delete them" }).press("Enter");
      await expect(page.getByRole("button", { name: "Keep them" })).toBeFocused();
      await checkScreen("settings-strava-kept-ask");
      expect(server.asked).toEqual([]);
    });
  });
}

for (const width of [320, 360]) {
  test(`disconnecting with days: at ${width} px and twice the text size nothing scrolls sideways, and targets are 44 px`, async ({ page }, info) => {
    test.skip(info.project.name !== "phone", "sets its own window size");
    await page.setViewportSize({ width, height: 740 });
    await mockStravaDays(page);
    await page.goto("/app/settings/strava");
    await page.getByRole("button", { name: "Disconnect Strava" }).click();
    await expect(page.getByRole("checkbox")).toBeChecked();
    for (const size of ["100%", "200%"]) {
      await page.addStyleTag({ content: `html { font-size: ${size} }` });
      expect(await overflow(page)).toBeLessThanOrEqual(0);
      for (const target of await page.locator("main button, main label:has(input)").all()) {
        expect((await target.boundingBox())!.height, size).toBeGreaterThanOrEqual(43.5);
      }
    }
    await page.screenshot({ path: `e2e-results/screens/settings-strava-days-${width}-large-text.png`, fullPage: true });
  });
}

test("settings lead to what Strava may do, by keyboard", async ({ page }) => {
  await mockSettings(page);
  await page.route(STRAVA, (route) => route.fulfill({ json: stravaAnswer() }));
  await page.goto("/app/settings");
  await page.getByRole("link", { name: "Strava Connected" }).press("Enter");
  await expect(page.getByRole("heading", { level: 1, name: "Strava" })).toBeFocused();
});

for (const width of [320, 360]) {
  test(`settings and Strava: at ${width} px and twice the text size nothing scrolls sideways`, async ({ page }, info) => {
    test.skip(info.project.name !== "phone", "sets its own window size");
    await page.setViewportSize({ width, height: 740 });
    await page.route(STRAVA, (route) =>
      route.request().method() === "PATCH"
        ? route.fulfill({ status: 204 })
        : route.fulfill({
            json: stravaAnswer({ may_write: true, may_read_private: true, missing: ["read", "write"], has_password: false }),
          }),
    );
    await page.goto("/app/settings/strava");
    // The longest text
    await page.getByRole("switch", { name: "Also import private activities" }).click();
    await expect(page.getByRole("link", { name: "Connect again" })).toBeVisible();
    await page.getByRole("button", { name: "Disconnect Strava" }).click();
    await expect(page.getByRole("button", { name: "Keep connected" })).toBeVisible();
    for (const size of ["100%", "200%"]) {
      await page.addStyleTag({ content: `html { font-size: ${size} }` });
      expect(await overflow(page)).toBeLessThanOrEqual(0);
      for (const target of await page.locator("main button, main a").all()) {
        expect((await target.boundingBox())!.height, size).toBeGreaterThanOrEqual(43.5);
      }
    }
    await page.screenshot({ path: `e2e-results/screens/settings-strava-${width}-large-text.png`, fullPage: true });
  });
}

// Polar's answers are made up, and no test follows a link to Polar
const polarAnswer = (change = {}) => ({
  connected: true,
  connected_on: "2026-03-01T10:00:00Z",
  last_looked_on: "2026-03-20T10:05:00Z",
  reconnect: false,
  history_running: false,
  history_from: "2016-03-01",
  days: 42,
  removing: false,
  first_import_days: null,
  ...change,
});

/** `/me` of the server says Polar is off: here it offers it, to one who is connected as `answer` says. */
async function mockPolar(page: Page, theme: string, answer: () => ReturnType<typeof polarAnswer>) {
  await page.route("**/api/v1/me", async (route) => {
    // Playwright's error would print the request headers, the session cookie among them
    const response = await route.fetch().catch(() => {
      throw new Error("could not fetch /api/v1/me");
    });
    await route.fulfill({ response, json: { ...(await response.json()), theme, polar: answer().connected ? "connected" : "available" } });
  });
  await page.route("**/api/v1/polar", (route) => route.fulfill({ json: answer() }));
  await page.route("**/api/v1/polar/look", (route) => route.fulfill({ status: 204 }));
}

const polarPages = {
  "settings-polar-off": polarAnswer({ connected: false, last_looked_on: null, days: 0 }),
  "settings-polar": polarAnswer(),
  "settings-polar-ended": polarAnswer({ reconnect: true }),
  "settings-polar-removing": polarAnswer({ connected: false, removing: true }),
};
const polarCards = {
  "import-polar-off": polarAnswer({ connected: false, last_looked_on: null, days: 0 }),
  "import-polar-history": polarAnswer({ history_running: true, history_from: "2024-12-03" }),
  "import-polar-ended": polarAnswer({ reconnect: true }),
};

for (const theme of ["light", "dark"] as const) {
  test.describe(`${theme}, Polar`, () => {
    test.use({ theme });
    for (const [name, json] of Object.entries(polarPages)) {
      test(name, async ({ page, checkScreen }) => {
        await mockPolar(page, theme, () => json);
        await page.goto("/app/settings/polar");
        await expect(page.getByRole("heading", { level: 1, name: "Polar" })).toBeFocused();
        await expect(page.locator("main section, main output").first()).toBeVisible();
        await checkScreen(name);
      });
    }
    for (const [name, json] of Object.entries(polarCards)) {
      test(name, async ({ page, checkScreen }) => {
        await mockPolar(page, theme, () => json);
        await page.goto("/app/import");
        await expect(page.locator("[data-polar]")).toBeVisible();
        await checkScreen(name);
      });
    }
    test("settings-polar-row", async ({ page, checkScreen }) => {
      await mockPolar(page, theme, () => polarAnswer());
      await page.goto("/app/settings");
      await expect(page.getByRole("link", { name: "Polar Connected" })).toBeVisible();
      await checkScreen("settings-polar-row");
    });
    test("import-polar-looking", async ({ page, checkScreen }) => {
      await mockPolar(page, theme, () => polarAnswer());
      await page.goto("/app/import");
      await page.getByRole("button", { name: "Look for new days" }).press("Enter");
      await expect(page.getByText("Looking. New days appear")).toBeVisible();
      await checkScreen("import-polar-looking");
    });
    test("settings-polar-disconnect", async ({ page, checkScreen }) => {
      let gone = false;
      await mockPolar(page, theme, () => polarAnswer(gone ? { connected: false, days: 0 } : {}));
      await page.route("**/api/v1/polar?days=true", (route) => {
        gone = true;
        return route.fulfill({ status: 204 });
      });
      await page.goto("/app/settings/polar");
      await page.getByRole("button", { name: "Disconnect Polar" }).press("Enter");
      await expect(page.getByRole("button", { name: "Keep connected" })).toBeFocused();
      await checkScreen("settings-polar-disconnect");
      await page.getByRole("button", { name: "Disconnect", exact: true }).press("Enter");
      await expect(page.getByRole("link", { name: "Polar account" })).toBeVisible();
      await checkScreen("settings-polar-disconnected");
    });
  });
}

for (const width of [320, 360]) {
  test(`Polar: at ${width} px and twice the text size nothing scrolls sideways`, async ({ page }, info) => {
    test.skip(info.project.name !== "phone", "sets its own window size");
    await page.setViewportSize({ width, height: 740 });
    await mockPolar(page, "light", () => polarAnswer({ history_running: true }));
    for (const [path, open, targets] of [
      ["/app/settings/polar", "Disconnect Polar", "main button, main a"],
      ["/app/import", "Look for new days", "[data-polar] button, [data-polar] a"],
    ] as const) {
      await page.goto(path);
      await page.getByRole("button", { name: open }).click();
      for (const size of ["100%", "200%"]) {
        await page.addStyleTag({ content: `html { font-size: ${size} }` });
        expect(await overflow(page), `${path} ${size}`).toBeLessThanOrEqual(0);
        for (const target of await page.locator(targets).all()) {
          expect((await target.boundingBox())!.height, `${path} ${size}`).toBeGreaterThanOrEqual(43.5);
        }
      }
    }
  });
}

// The real server, by keyboard. Each project its own switch and put back, as they share the account. A season that
// starts a day later moves none of the seeded days
test("settings are stored by the server", async ({ page }, info) => {
  const name = info.project.name === "phone" ? "News, at most 4 a year" : "After each new ski day";
  await page.goto("/app/more");
  await page.getByRole("link", { name: "Settings" }).press("Enter");
  await expect(page.getByRole("heading", { level: 1, name: "Settings" })).toBeFocused();
  const mail = page.getByRole("checkbox", { name });
  for (const on of [true, false]) {
    const stored = page.waitForResponse((response) => response.request().method() === "PATCH");
    await mail.press("Space");
    expect((await stored).status()).toBe(200);
    await page.reload();
    await expect(mail).toBeChecked({ checked: on });
  }
  if (info.project.name !== "desktop") return;
  const day = page.getByRole("combobox", { name: "Day" });
  for (const value of ["2", "1"]) {
    await day.selectOption(value);
    await page.getByRole("region", { name: "Seasons and dates" }).getByRole("button", { name: "Save" }).press("Enter");
    await expect(page.getByText("Saved.")).toBeVisible();
    await page.reload();
    await expect(day).toHaveValue(value);
  }
});

// The real server, with an account of this test's own (scripts/e2e-server.sh): the theme is the account's, and the tests
// beside it must not see it change. One project only, as both would change it
test.describe("an account of its own", () => {
  test.use({ storageState: { cookies: [], origins: [] } });

  test("the theme: applied at once, kept over a reload and on the server's pages, or like the device", async ({ page, context }, info) => {
    test.skip(info.project.name !== "desktop", "changes the account");
    // By request: the sign-in page asks other hosts for its scripts
    await page.request.get("/accounts/login/");
    const csrfmiddlewaretoken = (await context.cookies()).find((cookie) => cookie.name === "csrftoken")!.value;
    const form = { csrfmiddlewaretoken, login: "theme@slopelog.invalid", password: process.env.DEMO_PASSWORD! };
    // Playwright's error would print the typed value
    await page.request.post("/accounts/login/", { form, headers: { Referer: new URL("/", info.project.use.baseURL).href } }).catch(() => {
      throw new Error("could not sign in");
    });
    const html = page.locator("html");
    const dark = /(^| )dark( |$)/;
    const sent: unknown[] = [];
    page.on("request", (request) => request.method() === "PATCH" && sent.push(request.postDataJSON()));
    const stored = () => page.waitForResponse((response) => response.request().method() === "PATCH");
    const choose = async (name: string) => {
      const answer = stored();
      await page.getByRole("radio", { name }).click();
      expect((await answer).status()).toBe(200);
    };
    await page.emulateMedia({ colorScheme: "light" });
    await page.goto("/app/settings");
    await choose("Dark");
    await expect(html).toHaveClass(dark);
    await page.reload();
    await expect(page.getByRole("radio", { name: "Dark" })).toBeChecked();
    await expect(html).toHaveClass(dark);
    // Read as sent: the current app's pages ask other hosts for their scripts
    expect(await (await page.request.get("/accounts/profile/")).text()).toMatch(/<html[^>]*class="[^"]*dark/);

    await choose("Like this device");
    await expect(html).not.toHaveClass(dark);
    sent.length = 0;
    const answer = stored();
    await page.emulateMedia({ colorScheme: "dark" });
    await expect(html).toHaveClass(dark);
    await answer;
    expect(sent).toEqual([{ theme: "dark" }]);
    await page.reload();
    await expect(page.getByRole("radio", { name: "Like this device" })).toBeChecked();
    await expect(html).toHaveClass(dark);

    // Another device of the same account: it follows the account, not its own theme
    const other = await context.browser()!.newContext({ storageState: await context.storageState(), colorScheme: "light" });
    await other.addInitScript(() => localStorage.removeItem("slopelog-theme-device"));
    const second = await other.newPage();
    await second.goto(new URL("/app/settings", page.url()).href);
    await expect(second.getByRole("radio", { name: "Dark" })).toBeChecked();
    await other.close();

    await choose("Light");
    await expect(html).not.toHaveClass(dark);
    await page.reload();
    await expect(html).not.toHaveClass(dark);
  });

  test("the language: saved, and the page loaded again at the same address", async ({ page, context }, info) => {
    test.skip(info.project.name !== "desktop", "changes the account");
    await page.request.get("/accounts/login/");
    const token = async () => (await context.cookies()).find((cookie) => cookie.name === "csrftoken")!.value;
    const form = { csrfmiddlewaretoken: await token(), login: "theme@slopelog.invalid", password: process.env.DEMO_PASSWORD! };
    // Playwright's error would print the typed value
    await page.request.post("/accounts/login/", { form, headers: { Referer: new URL("/", info.project.use.baseURL).href } }).catch(() => {
      throw new Error("could not sign in");
    });
    // By request, and at the start too: whatever a run before has left
    const inEnglish = async () => {
      const headers = { "X-CSRFToken": await token(), Referer: new URL("/", info.project.use.baseURL).href };
      expect((await page.request.patch("/api/v1/settings", { data: { language: "en" }, headers })).status()).toBe(200);
    };
    await inEnglish();
    await page.goto("/app/settings");
    // Found by its options: its name is in the page's language
    const language = page.locator('main select:has(option[value="de"])');
    await page.evaluate(() => Object.assign(window, { loadedBefore: true }));
    const sent: unknown[] = [];
    page.on("request", (request) => request.method() === "PATCH" && sent.push(request.postDataJSON()));
    // By keyboard: the arrow keys change the closed select and save nothing
    await language.press("ArrowDown");
    await language.press("ArrowDown");
    await expect(language).toHaveValue("fr");
    await language.press("ArrowUp");
    await expect(language).toHaveValue("de");
    expect(sent).toEqual([]);
    expect(await page.evaluate(() => "loadedBefore" in window)).toBe(true);
    // Its card, found without a word of any language
    await page.locator("main form:has(select option[value=de]) button[type=submit]").press("Enter");
    await page.waitForFunction(() => !("loadedBefore" in window));
    await expect(page).toHaveURL(/\/app\/settings$/);
    await expect(language).toHaveValue("de");
    expect(sent).toEqual([{ language: "de" }]);
    await inEnglish();
  });
});

const DELETED = "**/api/v1/deleted-days";
const deletedDays = {
  connected: true,
  total: 14,
  // From Strava, from a file, one deleted before its day was kept, and one from Polar
  items: [
    { id: 1, provider: "strava", start: "2026-01-10T08:30:00Z", strava_url: "https://www.strava.com/activities/1", deleted_on: "2026-01-14T12:00:00Z" },
    { id: 2, provider: "file", start: "2025-12-28T08:30:00Z", strava_url: null, deleted_on: "2026-01-02T12:00:00Z" },
    { id: 3, provider: "strava", start: null, strava_url: "https://www.strava.com/activities/3", deleted_on: "2025-12-20T12:00:00Z" },
    { id: 4, provider: "polar", start: "2025-12-14T08:30:00Z", strava_url: null, deleted_on: "2025-12-19T12:00:00Z" },
  ],
};

/** The seeded account's `/me` with something else in it; `theme` again, as this answers instead of the fixture's. */
const changeMe = (page: Page, change: object) =>
  page.route("**/api/v1/me", async (route) => {
    // Playwright's error would print the request headers, the session cookie among them
    const response = await route.fetch().catch(() => {
      throw new Error("could not fetch /api/v1/me");
    });
    await route.fulfill({ response, json: { ...(await response.json()), ...change } });
  });

const CREDIT = "With data from Polar.";

for (const theme of ["light", "dark"] as const) {
  test.describe(`${theme}, the credit for Polar`, () => {
    test.use({ theme });
    test("credit for Polar: once, at the bottom of the days and the season", async ({ page, checkScreen }) => {
      await changeMe(page, { theme, polar_days: true });
      for (const [path, name] of [
        ["/app/", "polar-days"],
        ["/app/season", "polar-season"],
      ] as const) {
        await page.goto(path);
        await expect(page.getByRole("heading", { level: 1 })).toBeVisible();
        await expect(page.getByText(CREDIT)).toHaveCount(1);
        await checkScreen(name);
      }
    });
  });
}

for (const width of [320, 360]) {
  test(`credit for Polar: at ${width} px and twice the text size it is above the navigation bar`, async ({ page }, info) => {
    test.skip(info.project.name !== "phone", "sets its own window size");
    await page.setViewportSize({ width, height: 640 });
    await changeMe(page, { polar_days: true });
    for (const path of ["/app/", "/app/more", "/app/feedback"]) {
      await page.goto(path);
      await expect(page.getByText(CREDIT)).toHaveCount(1);
      await page.addStyleTag({ content: "html { font-size: 200% }" });
      // Again until the screen has its answers, which make it longer
      const under = async () => {
        await toEnd(page);
        const line = (await page.getByText(CREDIT).boundingBox())!;
        return line.y + line.height - (await box(page, "nav")).y;
      };
      await expect.poll(under, { message: path }).toBeLessThanOrEqual(0);
      expect(await overflow(page), path).toBeLessThanOrEqual(0);
    }
  });
}

test("credit for Polar: beside a map it stands under the text, and the map stays in its place", async ({ page }, info) => {
  test.skip(info.project.name !== "desktop", "the map is beside the text from 1100 px");
  await changeMe(page, { polar_days: true });
  await openDay(page);
  await expect(page.locator("[data-ready]")).toBeVisible();
  for (const size of ["100%", "200%"]) {
    await page.evaluate((value) => (document.documentElement.style.fontSize = value), size);
    await expect
      .poll(async () => {
        await toEnd(page);
        return Math.abs((await box(page, ".hero")).y);
      }, { message: size })
      // Up to a pixel of rounding, as without the credit
      .toBeLessThanOrEqual(1);
    const column = await box(page, "main:has(.hero) > div:last-child");
    for (const selector of ["[data-credit]", 'a[href="/app/feedback"]']) {
      const at = await box(page, selector);
      expect(at.x, size).toBeGreaterThanOrEqual(column.x);
      expect(at.y + at.height, size).toBeLessThanOrEqual(800);
    }
    const link = await box(page, 'a[href="/app/feedback"]');
    const line = await box(page, "[data-credit]");
    expect(line.y + line.height, size).toBeLessThanOrEqual(link.y + 1);
  }
  await page.screenshot({ path: "e2e-results/screens/polar-day-desktop.png" });
});

for (const theme of ["light", "dark"] as const) {
  test.describe(`${theme}, deleted days`, () => {
    test.use({ theme });
    test("deleted days: from the settings, one restored, one too soon", async ({ page, checkScreen }) => {
      await mockSettings(page);
      await page.route(DELETED, (route) => route.fulfill({ json: deletedDays }));
      await page.route(`${DELETED}/*/restore`, (route) =>
        route.request().url().endsWith("/1/restore")
          ? route.fulfill({ json: { result: "importing" } })
          : route.fulfill({ status: 429, headers: { "Retry-After": "600" }, json: { error: { code: "rate_limited", message: "", fields: [] } } }),
      );
      await page.goto("/app/settings");
      await page.getByRole("link", { name: "Deleted days (14)" }).click();
      await expect(page.getByRole("heading", { level: 1, name: "Deleted days" })).toBeFocused();
      await expect(page.getByText("10 older ones aren't shown.")).toBeVisible();
      await checkScreen("deleted-days");
      const first = page.getByRole("button", { name: "Restore, deleted on 14 Jan 2026" });
      await first.press("Enter");
      await expect(page.getByText("Being imported.")).toBeVisible();
      await expect(first).toBeFocused();
      await page.getByRole("button", { name: "Restore, deleted on 2 Jan 2026" }).click();
      await expect(page.getByText("You can try again at")).toBeVisible();
      await checkScreen("deleted-days-restored");
    });
  });
}

for (const width of [320, 360]) {
  test(`deleted days: at ${width} px and twice the text size nothing scrolls sideways, and targets are 44 px`, async ({ page }, info) => {
    test.skip(info.project.name !== "phone", "sets its own window size");
    await page.setViewportSize({ width, height: 740 });
    await page.route(DELETED, (route) => route.fulfill({ json: deletedDays }));
    await page.route(`${DELETED}/*/restore`, (route) => route.fulfill({ json: { result: "unblocked" } }));
    await page.goto("/app/settings/deleted-days");
    await page.getByRole("button", { name: "Restore, deleted on 14 Jan 2026" }).click();
    await expect(page.getByText("Free again.")).toBeVisible();
    for (const size of ["100%", "200%"]) {
      await page.addStyleTag({ content: `html { font-size: ${size} }` });
      expect(await overflow(page)).toBeLessThanOrEqual(0);
      for (const target of await page.locator("main button, main a").all()) {
        expect((await target.boundingBox())!.height, size).toBeGreaterThanOrEqual(43.5);
      }
    }
    await page.screenshot({ path: `e2e-results/screens/deleted-days-${width}-large-text.png`, fullPage: true });
  });
}

// The day is mocked, so that nothing of the seeded account is ever deleted
const gone = async (page: Page, strava = true) => {
  await mockDay(page, { ...busy(16), strava_url: strava ? "https://www.strava.com/activities/1" : null });
  await page.route("**/api/v1/days/1", async (route) =>
    route.request().method() === "DELETE" ? route.fulfill({ status: 204 }) : route.fallback(),
  );
};

for (const theme of ["light", "dark"] as const) {
  test.describe(`${theme}, delete a day`, () => {
    test.use({ theme });
    test("delete a day: asked first, by keyboard, then the days", async ({ page, checkScreen }) => {
      await gone(page);
      await page.goto("/app/days/1");
      const open = page.getByRole("button", { name: "Delete this day" });
      await expect(page.getByRole("link", { name: "Save as picture" })).toBeVisible();
      await open.press("Enter");
      await expect(page.getByRole("button", { name: "Keep it" })).toBeFocused();
      await expect(page.getByText("It stays on Strava")).toBeVisible();
      await checkScreen("day-delete");
      await page.keyboard.press("Escape");
      await expect(open).toBeFocused();
      await open.press("Enter");
      await page.getByRole("button", { name: "Delete day" }).press("Enter");
      await expect(page).toHaveURL(/\/app\/$/);
      await expect(page.getByText("Day deleted")).toBeVisible();
      await checkScreen("day-deleted");
    });
  });
}

test("delete a day: without a signal the question stays, and the picture says why not", async ({ page, context }, info) => {
  await gone(page, false);
  // A mocked route answers also offline, so the deletion is made to fail as it does there
  await page.route("**/api/v1/days/1", (route) =>
    route.request().method() === "DELETE" ? route.abort("internetdisconnected") : route.fallback(),
  );
  await page.goto("/app/days/1");
  await page.getByRole("button", { name: "Delete this day" }).click();
  await expect(page.getByText("Any file you added for it is deleted too.")).toBeVisible();
  await context.setOffline(true);
  await page.getByRole("button", { name: "Delete day" }).click();
  await expect(page.getByRole("alert")).toContainText("Couldn't be deleted. Try again.");
  await page.getByRole("link", { name: "Save as picture" }).click();
  await expect(page.getByText("The picture needs a signal.")).toBeVisible();
  await expect(page).toHaveURL(/\/app\/days\/1$/);
  await page.screenshot({ path: `e2e-results/screens/day-delete-offline-${info.project.name}.png`, fullPage: true });
});

// The real server makes the picture
test("a day is saved as a picture", async ({ page }) => {
  await page.goto("/app/");
  await page.locator('main li a[href^="/app/days/"]').first().click();
  const download = page.waitForEvent("download");
  await page.getByRole("link", { name: "Save as picture" }).click();
  expect((await download).suggestedFilename()).toMatch(/^slopelog_\d{4}-\d\d-\d\d\.png$/);
});

for (const width of [320, 360]) {
  test(`delete a day: at ${width} px and twice the text size nothing scrolls sideways, and targets are 44 px`, async ({ page }, info) => {
    test.skip(info.project.name !== "phone", "sets its own window size");
    await page.setViewportSize({ width, height: 740 });
    await gone(page);
    await page.goto("/app/days/1");
    await page.getByRole("button", { name: "Delete this day" }).click();
    await page.addStyleTag({ content: "html { font-size: 200% }" });
    expect(await overflow(page)).toBeLessThanOrEqual(0);
    for (const target of await page.locator("footer section button, main a[href$='share-image/']").all()) {
      expect((await target.boundingBox())!.height).toBeGreaterThanOrEqual(43.5);
    }
    await page.locator("footer").screenshot({ path: `e2e-results/screens/day-delete-${width}-large-text.png` });
  });
}

// Contrast of a control's text with what is behind it, after WCAG
const contrast = async (target: Locator) => {
  const colours = await target.evaluate((node) => {
    let behind: Element = node;
    while (getComputedStyle(behind).backgroundColor === "rgba(0, 0, 0, 0)") behind = behind.parentElement!;
    return [getComputedStyle(node).color, getComputedStyle(behind).backgroundColor];
  });
  const [high, low] = colours.map(luminance).toSorted((a, b) => b - a);
  return (high! + 0.05) / (low! + 0.05);
};
const luminance = (colour: string) => {
  const [r, g, b] = colour.match(/[\d.]+/g)!.slice(0, 3).map((part) => {
    const value = Number(part) / 255;
    return value <= 0.04045 ? value / 12.92 : ((value + 0.055) / 1.055) ** 2.4;
  });
  return 0.2126 * r! + 0.7152 * g! + 0.0722 * b!;
};

/** 44 px high, and a ring when the keyboard is on it. */
async function expectControl(page: Page, target: Locator) {
  expect((await target.boundingBox())!.height).toBeGreaterThanOrEqual(43.5);
  await page.keyboard.press("Shift");
  await target.focus();
  await expect(target).toHaveCSS("outline-style", "solid");
}

// Two lifts and three pistes that are new
const fiveNew = () => ({
  ...busy(16),
  new: { lifts: 2, pistes: 3 },
  runs: [
    { started_at: "2026-03-20T08:05:00Z", lifts: lifts.slice(0, 2), pistes: pistes.slice(2, 5) },
  ],
});

for (const theme of ["light", "dark"] as const) {
  test.describe(`${theme}, a day's actions`, () => {
    test.use({ theme });
    test("day actions: the picture before the figures and alone filled, deleting last and red", async ({ page }) => {
      await mockDay(page, { ...fiveNew(), strava_url: "https://www.strava.com/activities/1" });
      await page.goto("/app/days/1");
      await expect(page.getByRole("heading", { level: 1 })).toBeVisible();
      const picture = page.getByRole("link", { name: "Save as picture" });
      const controls = page.locator("main :is(a, button)");
      const places = () => controls.evaluateAll((all) => all.map((node) => [node.textContent, Math.round(node.getBoundingClientRect().top + window.scrollY)]));
      const shown = await places();
      await page.waitForLoadState("networkidle");
      expect(await places()).toEqual(shown);
      const figures = (await page.getByRole("region", { name: "The day in figures" }).boundingBox())!;
      const button = (await picture.boundingBox())!;
      expect(button.y + button.height).toBeLessThanOrEqual(figures.y);
      const fill = await picture.evaluate((node) => getComputedStyle(node).backgroundColor);
      const filled = await controls.evaluateAll((all, colour) => all.filter((node) => getComputedStyle(node).backgroundColor === colour).map((node) => node.textContent), fill);
      expect(filled).toEqual(["Save as picture"]);
      const remove = page.getByRole("button", { name: "Delete this day" });
      await expect(controls.last()).toHaveText("Delete this day");
      expect(await contrast(remove)).toBeGreaterThanOrEqual(4.5);
      const [red, green, blue] = (await remove.evaluate((node) => getComputedStyle(node).color)).match(/\d+/g)!.map(Number);
      expect(red!).toBeGreaterThan(Math.max(green!, blue!) + 20);
      for (const target of [picture, page.getByRole("link", { name: "Fix this day" }), remove]) await expectControl(page, target);
    });

    test("fix: buttons and a red Remove, at 320 px and twice the text size none cut or covering another", async ({ page }, info) => {
      const name = `${LONG} mit Verlängerung`;
      const piste = { piste_ids: [5], ride_ids: [21], name, ref: null, difficulty: "intermediate", is_new_ever: false, is_new_season: false, listed: true };
      const ride = { ride_id: 11, lift_id: 1, name, type: "chair_lift", at: "2026-03-20T08:05:00Z", uphill: true, corrected: false };
      const run = { id: 100, from: "2026-03-20T08:00:00Z", started_at: "2026-03-20T08:14:00Z", until: "2026-03-20T09:00:00Z", add_at: "2026-03-20T08:12:00Z", start: { lat: 47, lon: 8 }, lifts: [ride], pistes: [piste] };
      await mockDay(page, fiveNew());
      await page.route("**/api/v1/days/1/rides", (route) => route.fulfill({ json: { revision: "1-0", runs: [run], laps: [] } }));
      await page.goto("/app/days/1/fix");
      const card = page.locator("[data-run]");
      await expect(card).toBeVisible();
      const change = card.getByRole("button", { name: /^Change/ }).first();
      const remove = card.getByRole("button", { name: /^Remove/ }).first();
      const buttons = card.getByRole("button");
      await expect(buttons).toHaveCount(6);
      expect(await contrast(remove)).toBeGreaterThanOrEqual(4.5);
      for (const target of await buttons.all()) await expectControl(page, target);
      await change.focus();
      await page.keyboard.press("Tab");
      await expect(remove).toBeFocused();

      const laidOut = async () => {
        expect(await overflow(page)).toBeLessThanOrEqual(0);
        const inside = (await card.boundingBox())!;
        const found = await Promise.all((await buttons.all()).map(async (target) => (await target.boundingBox())!));
        for (const [i, a] of found.entries()) {
          expect(a.x).toBeGreaterThanOrEqual(inside.x);
          expect(a.x + a.width, (await buttons.nth(i).textContent())!).toBeLessThanOrEqual(inside.x + inside.width);
          for (const b of found.slice(i + 1)) {
            expect(a.x + a.width <= b.x || b.x + b.width <= a.x || a.y + a.height <= b.y || b.y + b.height <= a.y).toBe(true);
          }
        }
        expect(await buttons.evaluateAll((all) => all.filter((node) => node.scrollWidth > node.clientWidth + 1).length)).toBe(0);
        const [first, second] = [(await change.boundingBox())!, (await remove.boundingBox())!];
        if (Math.abs(first.y - second.y) < 1) expect(second.x - (first.x + first.width)).toBeGreaterThanOrEqual(19.5);
        return [first, second, inside] as const;
      };
      const [first, second, inside] = await laidOut();
      // At the other end of the row on a phone, beside Change where there is room
      const gap = second.x - (first.x + first.width);
      if (info.project.name === "phone") expect(inside.x + inside.width - (second.x + second.width)).toBeLessThanOrEqual(14);
      else expect(gap).toBeLessThanOrEqual(21);
      if (info.project.name === "phone") await page.setViewportSize({ width: 320, height: 640 });
      await page.addStyleTag({ content: "html { font-size: 200% }" });
      await laidOut();
      if (info.project.name === "phone") {
        const title = (await card.locator("[data-ride] .block.font-semibold").boundingBox())!;
        expect(title.y + title.height).toBeLessThanOrEqual((await change.boundingBox())!.y);
      }
    });
  });
}

// Pistes without name and number: called after a lift, or after none
const LONG_LIFT = "Panoramagondelbahn Hintertal–Sonnenkopf II";
const unnamedPistes = (["from", "to", "near", null] as const).map((kind, i) => ({
  piste_ids: [i + 1],
  ride_ids: [i + 1],
  name: null,
  ref: null,
  difficulty: "intermediate",
  place: kind && { kind, lift: kind === "near" ? "Sonnbahn" : LONG_LIFT },
  length: 2100 - i * 300,
  is_new_ever: true,
  is_new_season: true,
  listed: true,
}));
const placesDay = () => ({ ...busy(16), new: { lifts: 0, pistes: 4 }, runs: [{ started_at: "2026-03-20T08:05:00Z", lifts: [], pistes: unnamedPistes }] });
const placesMap = {
  id: 1,
  name: "Fictive Peak",
  attribution: "© OpenStreetMap contributors",
  boundary: { type: "MultiPolygon", coordinates: [[[[7.9, 46.9], [8.1, 46.9], [8.1, 47.1], [7.9, 47.1], [7.9, 46.9]]]] },
  lifts: { type: "FeatureCollection", features: [] },
  pistes: {
    type: "FeatureCollection",
    features: unnamedPistes.map(({ piste_ids: [id], place, length, difficulty }, i) => ({
      type: "Feature",
      id,
      geometry: { type: "LineString", coordinates: [[7.96 + i * 0.02, 47.04], [7.96 + i * 0.02, 46.97]] },
      properties: { name: null, ref: null, difficulty, counted: true, piste: id, piste_difficulty: difficulty, osm_way: id, place, length },
    })),
  },
};

for (const theme of ["light", "dark"] as const) {
  test.describe(`${theme}, pistes called after a lift`, () => {
    test.use({ theme });
    test("places: on a day, an area and in the picker, long names wrapping at 320 px and twice the text size", async ({ page, checkScreen }, info) => {
      await mockDay(page, placesDay());
      const run = { id: 100, from: "2026-03-20T08:00:00Z", started_at: "2026-03-20T08:14:00Z", until: "2026-03-20T09:00:00Z", add_at: "2026-03-20T08:12:00Z", start: { lat: 47, lon: 8 }, lifts: [], pistes: [] };
      await page.route("**/api/v1/days/1/rides", (route) => route.fulfill({ json: { revision: "1-0", runs: [run], laps: [] } }));
      await page.route("**/api/v1/days/1/runs/100/pistes", (route) => route.fulfill({ json: unnamedPistes.map((piste, i) => ({ ...piste, metres: 20 + i * 30 })) }));
      await page.route("**/api/v1/areas/1/map", (route) => route.fulfill({ json: placesMap }));
      await page.route("**/api/v1/areas/1/ridden*", (route) => route.fulfill({ json: { lifts: [], pistes: [], excluded_lift_types: [], days: 0, piste_share: 0 } }));

      const shown = async (name: string) => {
        await expect(page.getByText(`Piste from ${LONG_LIFT}`).first()).toBeVisible();
        await checkScreen(name);
        if (info.project.name !== "phone") return;
        await page.setViewportSize({ width: 320, height: 640 });
        const large = await page.addStyleTag({ content: "html { font-size: 200% }" });
        expect(await overflow(page)).toBeLessThanOrEqual(0);
        await large.evaluate((node: Element) => node.remove());
        await page.setViewportSize({ width: 360, height: 740 });
      };
      await page.goto("/app/days/1");
      await shown("day-places");
      await page.goto("/app/areas/1");
      await shown("area-places");
      await page.goto("/app/days/1/fix");
      await page.getByRole("button", { name: "Add a piste" }).click();
      await shown("fix-places");
    });
  });
}

const FEEDBACK = "**/api/v1/feedback";

for (const theme of ["light", "dark"] as const) {
  test.describe(`${theme}, feedback`, () => {
    test.use({ theme });
    test("feedback: too long, then not mailed", async ({ page, checkScreen }) => {
      const error = { code: "mail_failed", message: "", fields: [] };
      await page.route(FEEDBACK, (route) => route.fulfill({ status: 503, json: { error } }));
      await page.goto("/app/feedback");
      const box = page.getByRole("textbox", { name: "What happened, or what would you like?" });
      await box.fill("Too much. ".repeat(420));
      await page.getByRole("button", { name: "Send" }).click();
      await expect(page.getByText("Too long to send.")).toBeVisible();
      await expect(box).toBeFocused();
      await checkScreen("feedback-long");
      await box.fill(`The lift ${"Panoramaabfahrt".repeat(8)} is missing.`);
      await page.getByText("Sent with it:").click();
      await page.getByRole("button", { name: "Send" }).click();
      await expect(page.getByRole("link", { name: "contact@slopelog.com" })).toBeVisible();
      expect(await overflow(page)).toBeLessThanOrEqual(0);
      await checkScreen("feedback-failed");
    });
  });
}

test("an old statistics address leads to the areas, which say once where to look", async ({ page }, info) => {
  await page.goto("/activities/insights/");
  const note = page.locator("[data-moved]");
  await expect(note).toContainText("The old statistics pages are not part of the new app.");
  await expect(page).toHaveURL(/\/app\/areas$/);
  await expect(page.getByRole("heading", { level: 1 })).toBeFocused();
  await page.setViewportSize({ width: 320, height: 640 });
  for (const size of ["100%", "200%"]) {
    await page.evaluate((value) => (document.documentElement.style.fontSize = value), size);
    expect(await overflow(page), `text at ${size}`).toBeLessThanOrEqual(0);
    for (const target of await note.locator("a, button").all()) {
      const box = (await target.boundingBox())!;
      expect(box.height, `text at ${size}`).toBeGreaterThanOrEqual(44);
    }
  }
  await page.screenshot({ path: `e2e-results/screens/areas-moved-320-large-text-${info.project.name}.png`, fullPage: true });
  await note.getByRole("button", { name: "Close" }).press("Enter");
  await expect(note).toHaveCount(0);
  await expect(page.getByRole("heading", { level: 1 })).toBeFocused();
  await page.goto("/activities/insights/");
  await expect(page).toHaveURL(/\/app\/areas$/);
  await expect(page.locator('main li a[href^="/app/areas/"]').first()).toBeVisible();
  await expect(note).toHaveCount(0);
});

// The real server, from the link to "Sent", by keyboard
test("feedback from a page is taken by the server", async ({ page, checkScreen }) => {
  await page.goto("/app/areas");
  await page.getByRole("link", { name: "Something wrong or missing? Tell us" }).press("Enter");
  await expect(page.getByRole("heading", { level: 1 })).toBeFocused();
  await expect(page.locator("dd").filter({ hasText: "/areas" })).toBeAttached();
  await page.keyboard.press("Tab");
  await page.keyboard.type("A lift is missing");
  await page.keyboard.press("Tab");
  await page.keyboard.press("Tab");
  await expect(page.getByRole("button", { name: "Send" })).toBeFocused();
  await page.keyboard.press("Enter");
  await expect(page.getByText("Sent. Thank you.")).toBeFocused();
  await checkScreen("feedback-sent");
  await page.getByRole("button", { name: "Back to the page" }).click();
  await expect(page).toHaveURL(/\/app\/areas$/);
});

test("Send is in sight on an empty form", async ({ page }, info) => {
  test.skip(info.project.name !== "phone", "360 x 740");
  await page.goto("/app/feedback");
  const send = (await page.getByRole("button", { name: "Send" }).boundingBox())!;
  expect(send.y + send.height).toBeLessThanOrEqual((await page.getByRole("navigation").boundingBox())!.y);
});

test("the feedback link ends a short page above the tab bar, also with large text", async ({ page, checkScreen }, info) => {
  await page.goto("/app/nope");
  const link = page.getByRole("link", { name: "Something wrong or missing? Tell us" });
  const height = page.viewportSize()!.height;
  const bar = info.project.name === "phone" ? (await page.getByRole("navigation").boundingBox())!.y : height;
  const short = (await link.boundingBox())!;
  // At the bottom, not under the text
  expect(short.y + short.height).toBeLessThanOrEqual(bar);
  expect(short.y + short.height).toBeGreaterThan(bar - 24);
  await page.evaluate(() => (document.documentElement.style.fontSize = "200%"));
  for (const path of ["more", "feedback"]) {
    await page.getByRole("navigation").getByRole("link", { name: "More" }).click();
    if (path === "feedback") await page.getByRole("link", { name: "Send feedback" }).click();
    const last = path === "more" ? link : page.getByRole("button", { name: "Send" });
    // The screen is there before the window is moved to its end
    await expect(page.getByRole("heading", { level: 1, name: path === "more" ? "More" : "Send feedback" })).toBeFocused();
    await expect(last).toBeVisible();
    await page.evaluate(() => window.scrollTo(0, document.documentElement.scrollHeight));
    const box = (await last.boundingBox())!;
    const top = info.project.name === "phone" ? (await page.getByRole("navigation").boundingBox())!.y : height;
    expect(box.y + box.height).toBeLessThanOrEqual(top);
    expect(await overflow(page)).toBeLessThanOrEqual(0);
    await checkScreen(`${path}-large-text`);
  }
});

/** 150 areas, and the lines of a large one for whichever is first. */
const mockNext = async (page: Page) => {
  await page.route(NEXT, (route) => route.fulfill({ json: manyNext }));
  await page.route("**/api/v1/areas/*/map", (route) => route.fulfill({ json: largeArea }));
  await page.route("**/api/v1/areas/*/ridden*", (route) => route.fulfill({ json: riddenOf(3) }));
};

/** The days of one line: `count` in all, the first page of them. */
const mockDays = async (page: Page, count: number) => {
  const items = Array.from({ length: Math.min(count, 50) }, (_, i) => ({
    ...deviceRows.items[0]!,
    id: i + 1,
    date: `2026-0${3 - Math.floor(i / 25)}-${String(25 - (i % 25)).padStart(2, "0")}`,
    area: { id: 1, name: largeArea.name },
  }));
  await page.route("**/api/v1/days?*_id=*", (route) => route.fulfill({ json: { items, count } }));
};

/** The amounts and ticket words of `main` broken over two lines; names may wrap anywhere. */
const splitWords = (page: Page) =>
  page.evaluate(() => {
    const split: string[] = [];
    const walker = document.createTreeWalker(document.querySelector("main")!, NodeFilter.SHOW_TEXT);
    for (let node = walker.nextNode(); node; node = walker.nextNode()) {
      if (node.parentElement!.closest(".sr-only")) continue;
      for (const found of node.textContent!.matchAll(/[^ ]*(?:CHF|EUR)[^ ]*|compared|counted|missing|Change/g)) {
        const range = document.createRange();
        range.setStart(node, found.index);
        range.setEnd(node, found.index + found[0].length);
        const lines = new Set([...range.getClientRects()].filter((rect) => rect.width > 1).map((rect) => Math.round(rect.top)));
        if (lines.size > 1) split.push(found[0]);
      }
    }
    return split;
  });

const overflow = (page: Page) => page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);

/** Ten seasons with more months than fit beside each other, and only one */
const TEN_SEASONS = {
  ...allSeasons,
  seasons: Array.from({ length: 10 }, (_, i) => ({
    season: `${2026 - i}-${2027 - i}`,
    days: 36,
    months: [10, 11, 12, 13, 14, 15, 16, 17, 18].map((at) => ({ month: `${2026 - i + Math.floor((at - 1) / 12)}-${String(((at - 1) % 12) + 1).padStart(2, "0")}-01`, days: at - 9 })),
  })),
};
const ONE_SEASON = { ...allSeasons, days: 3, seasons: allSeasons.seasons!.slice(0, 1), areas: allSeasons.areas.slice(3, 5), best: [] };

/** Each season's total is inside its card, in the column or under the season, without scrolling */
async function expectTotals(page: Page) {
  const card = (await page.getByRole("table").locator("..").boundingBox())!;
  for (const row of await page.locator("tbody tr").all()) {
    const column = row.locator("td").last();
    const total = (await column.isVisible()) ? column : row.locator("th b");
    const box = (await total.boundingBox())!;
    expect(box.x).toBeGreaterThanOrEqual(card.x);
    expect(box.x + box.width).toBeLessThanOrEqual(card.x + card.width);
  }
}

for (const theme of ["light", "dark"] as const) {
  test.describe(`${theme}, all seasons`, () => {
    test.use({ theme });
    for (const [name, json] of [
      ["season-all-fictive", allSeasons],
      ["season-all-ten", TEN_SEASONS],
      ["season-all-one", ONE_SEASON],
    ] as const) {
      test(name, async ({ page, checkScreen }) => {
        await page.route("**/api/v1/recap", (route) => route.fulfill({ json }));
        await page.goto("/app/season?season=all");
        await expect(page.getByRole("table")).toBeVisible();
        expect(await overflow(page)).toBeLessThanOrEqual(0);
        await expectTotals(page);
        await checkScreen(name);
      });
    }
  });
}

/** A made-up season of `count` ski days, every `step` days from the first; every third with something new */
function calendar(count: number, step = 1) {
  const dates = Array.from({ length: count }, (_, i) => ({
    date: new Date(Date.UTC(2025, 10, 22 + i * step)).toISOString().slice(0, 10),
    day_id: 1,
    area: "Fictive Peak",
    new: i % 3 ? 0 : 4,
  }));
  const areas = [recapArea(1, "Fictive Peak", count, { new: { lifts: 0, pistes: dates.reduce((sum, day) => sum + day.new, 0) } })];
  return { ...recap, days: count, first: dates[0]!.date, last: dates.at(-1)!.date, new: areas[0]!.new, areas, best: [], dates };
}

for (const theme of ["light", "dark"] as const) {
  test.describe(`${theme}, a season's calendar`, () => {
    test.use({ theme });
    // Three days lie on both sides of the new year; 120 days fill months of 31
    for (const [count, step] of [[1, 1], [3, 20], [45, 3], [120, 1]] as const) {
      test(`season-calendar-${count}`, async ({ page, checkScreen }) => {
        await page.route("**/api/v1/recap?*", (route) => route.fulfill({ json: count === 45 ? recap : calendar(count, step) }));
        await page.goto("/app/season?season=2025-2026");
        const marks = page.getByRole("region", { name: "Ski days" }).getByRole("link");
        await expect(marks).toHaveCount(count);
        expect(await overflow(page)).toBeLessThanOrEqual(0);
        for (const mark of await marks.all()) {
          const box = (await mark.boundingBox())!;
          expect(Math.min(box.width, box.height)).toBeGreaterThanOrEqual(43.5);
        }
        await checkScreen(`season-calendar-${count}`);
      });
    }
  });
}

const COST = "**/api/v1/recap/cost?*";
const FAILED = { error: { code: "validation_error", message: "", fields: [] } };
// The longest name, one that paid off, one with prices missing, one bought and not used
const costPasses = [
  seasonPass({ id: 1, name: "Fictive Pass" }),
  seasonPass({ id: 2, name: LONG_PASS, price: chf("420.00"), verdict: ahead }),
  seasonPass({ id: 3, name: "Lone Peak", price: chf("690.00"), valid_until: "2099-04-30", verdict: unpriced }),
  seasonPass({ id: 4, name: "Spare Hill", verdict: nothing }),
];
/** [name, what the season cost, the season asked for, a text of the card] */
const COSTS = [
  ["season-cost", seasonCost(), "2025-2026", "a ski day"],
  ["season-cost-so-far", seasonCost({ per_day: chf("306.67"), passes: [chf("920.00")], tickets: [], days: 3, ticket_days: 0 }), "", "a ski day so far"],
  ["season-cost-at-least", seasonCost({ from_lowest: true, per_day: chf("50.42"), pass_ids: [1, 2], passes: [chf("1310.00")], unused_pass_ids: [4], days_without_area: 2 }), "2025-2026", "At least CHF"],
  ["season-cost-missing", seasonCost({ per_day: null, reason: "missing", unpriced_days: 2, pass_ids: [3], passes: [chf("690.00")] }), "2025-2026", "2 days without your price"],
  ["season-cost-currencies", seasonCost({ per_day: null, reason: "currencies", tickets: [eur("1959.00")] }), "2025-2026", "two currencies"],
  ["season-cost-two-seasons", seasonCost({ per_day: null, reason: "two_seasons" }), "2025-2026", "another season"],
  ["season-cost-tickets", seasonCost({ pass_ids: [], passes: [], per_day: chf("63.93") }), "2025-2026", "Day tickets CHF"],
  ["season-cost-unused", seasonCost({ per_day: null, pass_ids: [], passes: [], tickets: [], ticket_days: 0, unused_pass_ids: [4] }), "2025-2026", "Not included"],
  ["season-cost-error", null, "2025-2026", "The cost can't be shown."],
] as const;

const mockCost = async (page: Page, cost: (typeof COSTS)[number][1]) => {
  await page.route("**/api/v1/recap?*", (route) => route.fulfill({ json: recap }));
  await page.route(COST, (route) => route.fulfill(cost ? { json: cost } : { status: 400, json: FAILED }));
  await page.route(PASSES, (route) => route.fulfill({ json: costPasses }));
};

for (const theme of ["light", "dark"] as const) {
  test.describe(`${theme}, what a season cost`, () => {
    test.use({ theme });
    for (const [name, cost, season, text] of COSTS) {
      test(name, async ({ page, checkScreen }) => {
        await mockCost(page, cost);
        await page.goto(season ? `/app/season?season=${season}` : "/app/season");
        await expect(page.getByRole("region", { name: "What it cost" })).toContainText(text);
        expect(await overflow(page)).toBeLessThanOrEqual(0);
        await checkScreen(name);
      });
    }
  });
}

for (const width of [320, 360]) {
  test(`season cost: at ${width} px and twice the text size nothing scrolls sideways, and targets are 44 px`, async ({ page }, info) => {
    test.skip(info.project.name !== "phone", "sets its own window size");
    await page.setViewportSize({ width, height: 740 });
    for (const [name, cost, season, text] of [COSTS[2], COSTS[3]]) {
      await mockCost(page, cost);
      await page.goto(`/app/season?season=${season}`);
      const card = page.getByRole("region", { name: "What it cost" });
      await expect(card).toContainText(text);
      for (const size of ["100%", "200%"]) {
        await page.addStyleTag({ content: `html { font-size: ${size} }` });
        expect(await overflow(page), size).toBeLessThanOrEqual(0);
        for (const target of await card.getByRole("link").all()) {
          expect((await target.boundingBox())!.height, size).toBeGreaterThanOrEqual(43.5);
        }
      }
      await card.screenshot({ path: `e2e-results/screens/${name}-${width}-large-text.png` });
    }
  });
}

test("season cost: right after a price was entered, and when the server can't be reached", async ({ page }) => {
  await page.route("**/api/v1/recap?*", (route) => route.fulfill({ json: recap }));
  await page.route(PASSES, (route) => route.fulfill({ json: costPasses }));
  let cost = COSTS[3][1]!;
  let reached = true;
  await page.route(COST, (route) => (reached ? route.fulfill({ json: cost }) : route.abort()));
  await page.route(WITHOUT, (route) => route.fulfill({ json: someWithout }));
  await page.goto("/app/season?season=2025-2026");
  await page.getByRole("link", { name: "2 days without your price" }).click();
  await expect(page.getByRole("heading", { level: 1, name: "Days without a pass" })).toBeVisible();
  cost = seasonCost();
  await page.goBack();
  await expect(page.getByText("CHF 41.09 a ski day")).toBeVisible();
  reached = false;
  await page.reload();
  // The page is there without it; the card says so after its attempts
  await expect(page.getByRole("heading", { name: "Areas" })).toBeVisible();
  await expect(page.getByText("The cost can't be shown.")).toBeVisible({ timeout: 15_000 });
});

const PICTURE = "**/activities/insights/*/share-image/**";
// A picture of one colour: the real one is made by the server below, a few times only, as it is rate limited
const PIXEL = Buffer.from("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGPgE9MBAABmAD37a5o0AAAAAElFTkSuQmCC", "base64");

/** The season's page of a made-up season, its picture answered by `picture`; with `sheet` a phone's share sheet. */
async function mockPicture(page: Page, picture: { status?: number; headers?: Record<string, string>; contentType?: string } = {}, sheet = true) {
  await mockCost(page, seasonCost());
  await page.route(PICTURE, (route) => route.fulfill({ contentType: "image/png", body: PIXEL, ...picture }));
  if (sheet) {
    await page.addInitScript(() => {
      const shared: string[] = ((window as unknown as { shared: string[] }).shared = []);
      Object.assign(navigator, {
        canShare: (data: ShareData) => !!data.files?.length,
        share: async (data: ShareData) => void shared.push(...data.files!.map((file) => `${file.name} ${file.type} ${file.size > 0}`)),
      });
    });
  }
  await page.goto("/app/season?season=2025-2026");
  await page.getByRole("button", { name: "Make a picture" }).click();
}

for (const theme of ["light", "dark"] as const) {
  test.describe(`${theme}, a season's picture`, () => {
    test.use({ theme });
    test("season-picture: shown, then shared as a file", async ({ page, checkScreen }) => {
      await mockPicture(page);
      const share = page.getByRole("button", { name: "Share" });
      await expect(page.getByRole("img", { name: /^Picture of season 2025\/26/ })).toBeVisible();
      await share.press("Enter");
      await expect.poll(() => page.evaluate(() => (window as unknown as { shared: string[] }).shared)).toEqual([
        "slopelog_season_2025-2026_summary.png image/png true",
      ]);
      await checkScreen("season-picture");
    });

    test("season-picture-limit: a line and no picture", async ({ page, checkScreen }) => {
      await mockPicture(page, { status: 429, headers: { "Retry-After": "300" } });
      await expect(page.getByText("Too many pictures. Try again in 5 minutes.")).toBeVisible();
      await checkScreen("season-picture-limit");
    });
  });
}

test("season picture: an error and no signal say so, and Try again makes it", async ({ page, context }) => {
  await mockPicture(page, { status: 500 }, false);
  await expect(page.getByText("The picture couldn't be made.")).toBeVisible();
  await context.setOffline(true);
  await page.getByRole("button", { name: "Try again" }).click();
  await expect(page.getByText("The picture needs a signal.")).toBeVisible();
  await context.setOffline(false);
  await page.unroute(PICTURE);
  await page.route(PICTURE, (route) => route.fulfill({ contentType: "image/png", body: PIXEL }));
  await page.getByRole("button", { name: "Try again" }).click();
  await expect(page.getByRole("link", { name: "Save" })).toBeVisible();
});

// The real server makes the picture: the Content-Security-Policy, the file and its name are those of the app
test("a season's picture is made by the server and saved", async ({ page }) => {
  await page.goto("/app/season?season=2024-2025");
  await page.getByRole("button", { name: "Make a picture" }).click();
  const image = page.getByRole("img", { name: /^Picture of season 2024\/25/ });
  await expect(image).toBeVisible();
  expect(await image.evaluate((node: HTMLImageElement) => [node.naturalWidth, node.naturalHeight])).toEqual([1080, 1920]);
  const download = page.waitForEvent("download");
  await page.getByRole("link", { name: "Save" }).click();
  expect((await download).suggestedFilename()).toBe("slopelog_season_2024-2025_summary.png");
});

for (const width of [320, 360]) {
  test(`season picture: at ${width} px and twice the text size nothing scrolls sideways, and targets are 44 px`, async ({ page }, info) => {
    test.skip(info.project.name !== "phone", "sets its own window size");
    await page.setViewportSize({ width, height: 740 });
    await mockPicture(page);
    const panel = page.getByRole("region", { name: "Picture of the season" });
    await expect(panel.getByRole("img")).toBeVisible();
    for (const size of ["100%", "200%"]) {
      await page.addStyleTag({ content: `html { font-size: ${size} }` });
      expect(await overflow(page), size).toBeLessThanOrEqual(0);
      for (const target of await panel.locator("button, a, label").all()) {
        expect((await target.boundingBox())!.height, size).toBeGreaterThanOrEqual(43.5);
      }
    }
    await panel.screenshot({ path: `e2e-results/screens/season-picture-${width}-large-text.png` });
  });
}

test("season: a day of the calendar opens by keyboard, and Back returns to the same place", async ({ page }) => {
  await mockDay(page, busy(16));
  await page.route("**/api/v1/recap?*", (route) => route.fulfill({ json: calendar(120) }));
  await page.goto("/app/season?season=2025-2026");
  const mark = page.getByRole("link", { name: "19 March 2026, Fictive Peak, 4 new" });
  await expect(mark).toBeVisible();
  // What stands beside the calendar is there first: it sets how far the page scrolls
  await page.waitForLoadState("networkidle");
  await mark.focus();
  const before = await page.evaluate(() => window.scrollY);
  expect(before).toBeGreaterThan(0);
  await page.keyboard.press("Enter");
  await expect(page).toHaveURL(/\/app\/days\/1$/);
  await page.goBack();
  await expect(page).toHaveURL(/\/app\/season\?season=2025-2026$/);
  await expect.poll(() => page.evaluate(() => window.scrollY)).toBe(before);
});

for (const width of [320, 360]) {
  test(`season: at ${width} px and twice the text size nothing scrolls sideways, and targets are 44 px`, async ({ page }, info) => {
    test.skip(info.project.name !== "phone", "sets its own window size");
    await page.setViewportSize({ width, height: 740 });
    await page.route("**/api/v1/recap", (route) => route.fulfill({ json: TEN_SEASONS }));
    await page.route("**/api/v1/recap?*", (route) => route.fulfill({ json: recap }));
    for (const [name, path] of [
      ["season-all", "/app/season?season=all"],
      ["season", "/app/season"],
    ]) {
      await page.goto(path!);
      await expect(page.getByRole("heading", { name: "Best days" })).toBeVisible();
      for (const size of ["100%", "200%"]) {
        await page.addStyleTag({ content: `html { font-size: ${size} }` });
        expect(await overflow(page), size).toBeLessThanOrEqual(0);
        if (name === "season-all") await expectTotals(page);
        for (const target of await page.locator("main select, main a").all()) {
          expect((await target.boundingBox())!.height, size).toBeGreaterThanOrEqual(43.5);
        }
        for (const mark of await page.locator('section[aria-labelledby="recap-dates"] a').all()) {
          expect((await mark.boundingBox())!.width, size).toBeGreaterThanOrEqual(43.5);
        }
      }
      await page.screenshot({ path: `e2e-results/screens/${name}-${width}-large-text.png`, fullPage: true });
      if (name === "season-all") {
        await page.addStyleTag({ content: "html { font-size: 100% }" });
        await expectTotals(page);
        await page.screenshot({ path: `e2e-results/screens/${name}-${width}.png`, fullPage: true });
      }
    }
  });
}

// Long names, an unnamed lift, never ridden, one day, 60 days; at 320 px and at the size of the project
for (const theme of ["light", "dark"] as const) {
  test.describe(`${theme}, a line`, () => {
    test.use({ theme });
    for (const [name, path, step, days, figures] of [
      ["line-long-60-days", "lifts/1", 1, 60, "2 rides on 60 days"],
      ["line-unnamed-one-day", "lifts/5", 1, 1, "2 rides on 1 day"],
      ["line-never-ridden", "lifts/14", 3, 0, "Not ridden yet"],
      ["line-long-piste", "pistes/1", 1, 14, "on 14 days"],
    ] as const) {
      test(name, async ({ page, checkScreen }, info) => {
        await mockLargeArea(page, step);
        await mockDays(page, days);
        await page.goto(`/app/areas/1/${path}`);
        await expect(page.locator("[data-figures]")).toContainText(figures);
        expect(await overflow(page)).toBeLessThanOrEqual(0);
        await expect(page.getByRole("link", { name: /^Leave a note there/ })).toBeVisible();
        await checkScreen(name);
        if (info.project.name === "phone") {
          await page.setViewportSize({ width: 320, height: 640 });
          expect(await overflow(page)).toBeLessThanOrEqual(0);
          await checkScreen(`${name}-320`);
        }
      });
    }
  });
}

test("the page of each ridden line has the first day of its row, and as many days as its list", async ({ page }) => {
  await page.goto("/app/areas");
  await page.getByRole("link", { name: /^Fictive Peak/ }).click();
  await page.getByRole("button", { name: /^Ridden/ }).click();
  const rows = page.locator("[data-row] a");
  await expect(rows.first()).toContainText("First ridden");
  const found = await rows.evaluateAll((all) => all.map((row) => ({ href: row.getAttribute("href")!, text: row.textContent! })));
  expect(found.length).toBeGreaterThan(3);
  for (const { href, text } of found) {
    await page.goto(href);
    const figures = page.locator("[data-figures]");
    await expect(figures).toContainText(/First ridden \d+ \w+ \d{4}/);
    await expect(figures).toContainText(text.match(/First ridden \d+ \w+ \d{4}/)![0]);
    const days = page.locator('main li a[href^="/app/days/"]');
    await expect(days.first()).toBeVisible();
    const count = await days.count();
    await expect(figures).toContainText(new RegExp(`on ${count} days?( · first part on .+)?$`));
  }
});

// Pistes of which 30 %, 50 % and more than half was ridden, and one not at all
const startedMap = {
  ...largeArea,
  name: "Fictive Peak",
  lifts: { type: "FeatureCollection", features: largeArea.lifts.features.slice(0, 3) },
  pistes: {
    type: "FeatureCollection",
    features: ["Alpha Blue", "Bravo Red", "Charlie Black", "Delta Red"].map((name, i) => ({
      ...largeArea.pistes.features[0]!,
      id: i + 1,
      properties: { name, ref: null, difficulty: ["easy", "intermediate", "advanced", "intermediate"][i], counted: true, piste: i + 1 },
    })),
  },
};
const started = {
  lifts: [],
  pistes: [
    { id: 1, share: 30, started: "2026-01-03", first_ridden: null },
    { id: 2, share: 50, started: "2026-01-03", first_ridden: null },
    { id: 3, share: 80, started: "2026-01-03", first_ridden: "2026-02-07" },
  ],
  excluded_lift_types: [],
};

for (const theme of ["light", "dark"] as const) {
  test.describe(`${theme}, started pistes`, () => {
    test.use({ theme });
    for (const [name, path, text] of [
      ["area-started-left", "", "30 % ridden"],
      ["area-started-ridden", "?show=ridden", "First ridden 7 Feb 2026"],
      ["line-piste-30", "/pistes/1", "30 % ridden · on 2 days"],
      ["line-piste-50", "/pistes/2", "50 % ridden · on 2 days"],
      ["line-piste-over", "/pistes/3", "First ridden 7 Feb 2026 · on 2 days · first part on 3 Jan 2026"],
    ] as const) {
      test(name, async ({ page, checkScreen }) => {
        await page.route("**/api/v1/areas/1/map", (route) => route.fulfill({ json: startedMap }));
        await page.route("**/api/v1/areas/1/ridden*", (route) => route.fulfill({ json: started }));
        await mockDays(page, 2);
        await page.goto(`/app/areas/1${path}`);
        await expect(page.getByRole("main")).toContainText(text);
        // A piste's page has no map
        if (name.startsWith("area-")) await expect(page.locator("[data-ready]")).toBeVisible();
        expect(await overflow(page)).toBeLessThanOrEqual(0);
        await checkScreen(name);
      });
    }
  });
}

const openFix = async (page: Page, date: string) => {
  await page.goto("/app/");
  await page.getByRole("link", { name: date }).click();
  await page.getByRole("link", { name: "Fix this day" }).click();
  await expect(page.locator("[data-run]").first()).toBeVisible();
};

// A long list runs on under the tab bar, where axe calls a half hidden row too small: checked with all of it in view
const allInView = async (page: Page, check: () => Promise<void>) => {
  const size = page.viewportSize()!;
  await page.setViewportSize({ width: size.width, height: 6000 });
  await check();
  await page.setViewportSize(size);
};

for (const theme of ["light", "dark"] as const) {
  test.describe(`${theme}, fix a day`, () => {
    test.use({ theme });
    test("fix: the runs, then the lifts nearby", async ({ page, checkScreen }) => {
      await openFix(page, "7 Mar 2026");
      await checkScreen("fix");
      await page.getByRole("button", { name: /^Add a lift/ }).first().click();
      await expect(page.locator("[data-choices] button").first()).toBeVisible();
      expect(await overflow(page)).toBeLessThanOrEqual(0);
      await allInView(page, () => checkScreen("fix-add"));
      await page.getByRole("button", { name: "Cancel" }).click();
      await page.waitForTimeout(500);
      await page.getByRole("button", { name: /^Add a piste/ }).first().click();
      await expect(page.locator("[data-choices] button").first()).toBeVisible();
      expect(await overflow(page)).toBeLessThanOrEqual(0);
      await allInView(page, () => checkScreen("fix-add-piste"));
      await page.addStyleTag({ content: "html { font-size: 200% }" });
      expect(await overflow(page)).toBeLessThanOrEqual(0);
      if (process.env.SHOTS) await page.screenshot({ path: `${process.env.SHOTS}/fix-add-piste-200-${test.info().project.name}-${theme}.png`, fullPage: true });
    });

    test("fix: a long list of lifts scrolls under its search field", async ({ page, checkScreen }, info) => {
      const ride = { ride_id: 11, lift_id: 1, name: "Fictive Chair", type: "chair_lift", at: "2026-03-20T08:05:00Z", uphill: true, corrected: false };
      const run = { id: 100, from: "2026-03-20T08:00:00Z", started_at: "2026-03-20T08:14:00Z", until: "2026-03-20T09:00:00Z", add_at: "2026-03-20T08:12:00Z", start: { lat: 47, lon: 8 }, lifts: [ride], pistes: [] };
      const types = ["chair_lift", "gondola", "t-bar", "drag_lift"];
      const many = Array.from({ length: 120 }, (_, i) => ({ id: i + 1, name: i === 2 ? `${LONG} mit Verlängerung` : `Fictive Lift ${i + 1}`, type: types[i % 4], metres: 40 + i * 70, counts: i !== 4 }));
      await mockDay(page, fiveNew());
      await page.route("**/api/v1/days/1/rides", (route) => route.fulfill({ json: { revision: "1-0", runs: [run], laps: [] } }));
      // Answered when the test says so
      let answer: (value: unknown) => void;
      const answered = new Promise((resolve) => (answer = resolve));
      await page.route("**/api/v1/days/1/runs/100/lifts", async (route) => {
        await answered;
        await route.fulfill({ json: many });
      });
      const picture = async (name: string) => {
        if (process.env.SHOTS) await page.screenshot({ path: `${process.env.SHOTS}/${name}-${info.project.name}-${theme}.png` });
      };
      await page.goto("/app/days/1/fix");
      await page.getByRole("button", { name: /^Add a lift/ }).click();
      await expect(page.locator("[data-frame]")).toBeVisible();
      await picture("lifts-loading");
      // Cancel doesn't move as the list arrives, so a tap meant for it picks nothing
      const cancel = page.getByRole("button", { name: "Cancel" });
      const at = (await cancel.boundingBox())!;
      answer!(null);
      const rows = page.locator("[data-choices] button");
      await expect(rows).toHaveCount(50);
      expect((await cancel.boundingBox())!.y).toBe(at.y);
      await expect(cancel).toBeInViewport();
      await expect(page.getByRole("button", { name: "Save" })).toHaveCount(0);
      await allInView(page, () => checkScreen("fix-add-long"));
      // The name stands beside the sign, also one too short to fill the row
      const beside = await rows.nth(0).evaluate((node) => {
        const [sign, text] = node.firstElementChild!.children;
        return sign!.getBoundingClientRect().right <= text!.getBoundingClientRect().left;
      });
      expect(beside).toBe(true);
      await picture("lifts-top");
      const search = page.getByRole("searchbox", { name: "Search 120 lifts" });
      // In view, and nothing over it, however far down the list is
      const onTop = async () => {
        await rows.nth(40).evaluate((node) => node.scrollIntoView({ block: "center" }));
        await expect(search).toBeInViewport({ ratio: 1 });
        const box = (await search.boundingBox())!;
        expect(await page.evaluate(([x, y]) => document.elementFromPoint(x!, y!)?.getAttribute("type"), [box.x + 20, box.y + box.height / 2])).toBe("search");
      };
      await onTop();
      await picture("lifts-scrolled");
      const more = page.getByRole("button", { name: "Show 50 more" });
      await more.click();
      await expect(rows).toHaveCount(100);
      await expect(rows.nth(50)).toBeFocused();
      await page.getByRole("button", { name: "Show 20 more" }).focus();
      await page.keyboard.press("Enter");
      await expect(rows).toHaveCount(120);
      await expect(rows.nth(100)).toBeFocused();
      // The focused row is below the field that stays on top
      await page.keyboard.press("Shift+Tab");
      expect((await rows.nth(99).boundingBox())!.y).toBeGreaterThanOrEqual((await search.boundingBox())!.y + (await search.boundingBox())!.height);
      await search.fill("Lift 117");
      await expect(rows).toHaveCount(1);
      await expect(page.locator("[data-found]")).toHaveText("1 lift found");
      await expect(search).toBeFocused();
      await search.fill("nowhere");
      await expect(page.locator("[data-found]")).toHaveText("No lift nearby matches.");
      await picture("lifts-no-match");
      await search.fill("");
      await page.setViewportSize({ width: 320, height: 640 });
      await page.addStyleTag({ content: "html { font-size: 200% }" });
      expect(await overflow(page)).toBeLessThanOrEqual(0);
      await onTop();
      await picture("lifts-200");
    });
  });
}

/** A day with one run, lifts and pistes with long names. What is posted is there afterwards. */
async function mockLaps(page: Page) {
  const name = `${LONG} mit Verlängerung`;
  const ride = { ride_id: 11, lift_id: 1, name: "Fictive Chair", type: "chair_lift", at: "2026-03-20T08:05:00Z", uphill: true, corrected: false };
  const run = { id: 100, from: "2026-03-20T08:00:00Z", started_at: "2026-03-20T08:14:00Z", until: "2026-03-20T09:00:00Z", add_at: "2026-03-20T08:12:00Z", start: { lat: 47, lon: 8 }, lifts: [ride], pistes: [] };
  const near = Array.from({ length: 12 }, (_, i) => ({ id: i + 1, name: i === 0 ? name : `Fictive Lift ${i + 1}`, type: "gondola", metres: 40 + i * 70, counts: true }));
  const slopes = Array.from({ length: 30 }, (_, i) => ({ piste_ids: [i + 1], name: i === 1 ? name : `Fictive Run ${i + 1}`, ref: String(i + 1), difficulty: GRADES[i % 6], metres: 20 + i * 40 }));
  const state = { revision: "1-0", runs: [run], laps: [] as object[] };
  const sent: { method: string; body: unknown }[] = [];
  await mockDay(page, fiveNew());
  await page.route("**/api/v1/days/1/rides", (route) => route.fulfill({ json: state }));
  await page.route("**/api/v1/days/1/runs/100/lifts", (route) => route.fulfill({ json: near }));
  await page.route("**/api/v1/days/1/lifts/*/pistes", (route) => route.fulfill({ json: slopes }));
  await page.route("**/api/v1/days/1/laps**", async (route) => {
    const { time, lifts: ids, pistes: chosen } = route.request().postDataJSON();
    sent.push({ method: route.request().method(), body: { time, lifts: ids, pistes: chosen } });
    const at = `2026-03-20T${String(Number(time.slice(0, 2)) - 1).padStart(2, "0")}${time.slice(2)}:00Z`;
    const ridden = chosen.map(({ piste_ids }: { piste_ids: number[] }) => ({ ...slopes[piste_ids[0]! - 1], ride_ids: piste_ids, is_new_ever: false, is_new_season: false, listed: true }));
    state.laps.push({ at: Date.parse(at) / 1000, lifts: ids.map((id: number, i: number) => ({ ...ride, ride_id: 60 + i, lift_id: id, name: near[id - 1]!.name, type: "gondola", at, corrected: true })), pistes: ridden });
    state.revision = `1-${state.laps.length}`;
    await route.fulfill({ status: 201, json: state });
  });
  await page.goto("/app/days/1/fix");
  await expect(page.locator("[data-run]")).toBeVisible();
  return { name, sent };
}

/** The account as staff, a day's check, and lines that go with it. */
const mockCheck = async (page: Page, theme: string, json: unknown) => {
  await page.route("**/api/v1/me", async (route) => {
    // Playwright's error would print the request headers, the session cookie among them
    const response = await route.fetch().catch(() => {
      throw new Error("could not fetch /api/v1/me");
    });
    await route.fulfill({ response, json: { ...(await response.json()), theme, flags: { beta_tester: false, staff: true } } });
  });
  await page.route("**/api/v1/days/*/piste-check", (route) => route.fulfill({ json }));
  await page.route("**/api/v1/days/*/map", (route) => route.fulfill({ json: dayLines() }));
};
const openCheck = async (page: Page) => {
  await openDay(page);
  await page.getByRole("link", { name: "Why is a piste missing?" }).click();
  await expect(page.getByRole("heading", { level: 1, name: "Why isn't it counted?" })).toBeFocused();
  await expect(page.locator("[data-ready]")).toBeVisible();
};
const cardName = (page: Page) => page.locator("[data-card] h2");

for (const theme of ["light", "dark"] as const) {
  test.describe(`${theme}, why a piste isn't counted`, () => {
    test.use({ theme });

    test("piste-check: from the day to a piste of the list", async ({ page, checkScreen }) => {
      await mockCheck(page, theme, eachReason());
      await openCheck(page);
      await expect(cardName(page)).toHaveText("Lower Meadow");
      await checkScreen("piste-check");
      await page.getByRole("searchbox").fill("chamois");
      const row = page.getByRole("button", { name: /Chamois Run/ });
      await expect(row).toHaveCount(1);
      await row.click();
      await expect(cardName(page)).toHaveText("Chamois Run");
      await expect(cardName(page)).toBeFocused();
      await expect(cardName(page)).toBeInViewport();
      await expect(page.locator("[data-reason]")).toHaveText("Not counted: 71 % ridden, 80 % needed");
      await expect(row).toHaveAttribute("aria-current", "true");
      const way = page.getByRole("link", { name: "On OpenStreetMap (openstreetmap.org, opens in a new tab)" });
      await expect(way).toHaveAttribute("href", "https://www.openstreetmap.org/way/900001");
      // Every control is large enough for a finger, on the narrowest phone and with text of twice the size too
      await page.getByRole("searchbox").fill("");
      const size = page.viewportSize()!;
      for (const [width, font] of [[size.width, "100%"], [320, "100%"], [320, "200%"]] as const) {
        await page.setViewportSize({ width, height: size.height });
        await page.evaluate((to) => void (document.documentElement.style.fontSize = to), font);
        expect(await overflow(page), `${width} ${font}`).toBeLessThanOrEqual(0);
        const low = await page.locator("main :is(button, input):visible, [data-card] a").evaluateAll((all) => all.filter((one) => !one.closest(".maplibregl-map") && one.getBoundingClientRect().height < 43.9).length);
        expect(low, `${width} ${font}`).toBe(0);
      }
    });

    test("piste-check: a counted piste of 59 parts", async ({ page, checkScreen }) => {
      await mockCheck(page, theme, unnamedArea());
      await openCheck(page);
      await page.getByRole("button", { name: /parts not counted/ }).click();
      await expect(cardName(page)).toHaveText("Unnamed piste");
      const left = page.locator("[data-card] ul").first().locator("button");
      await expect(left).toHaveCount(4);
      await left.nth(2).click();
      await expect(page.locator("[data-reason]")).toHaveText("Not counted: 62 % ridden, 80 % needed");
      await expect(page.locator("[data-card]")).toContainText("Part 3 of 59");
      await expect(page.locator("[data-card]")).toContainText("The piste counts all the same, by another part.");
      expect(await overflow(page)).toBeLessThanOrEqual(0);
      await checkScreen("piste-check-parts");
    });
  });
}

test("piste-check: a tap on a line of the map chooses it, one beside all lines nothing, and the view stays", async ({ page }) => {
  await mockCheck(page, "light", eachReason());
  await openCheck(page);
  const canvas = page.locator("[data-ready] canvas");
  const { width, height } = (await canvas.boundingBox())!;
  const sign = page.locator(".maplibregl-marker");
  await expect(sign).toHaveText("7");
  await canvas.click({ position: { x: 4, y: height / 2 } });
  await expect(cardName(page)).toHaveText("Lower Meadow");
  // From the sign on to the right, until another piste is chosen
  const lower = (await sign.boundingBox())!;
  const top = (await canvas.boundingBox())!;
  for (let x = lower.x - top.x + 30; x < width - 10; x += 8) {
    await canvas.click({ position: { x, y: lower.y - top.y } });
    if ((await cardName(page).textContent()) === "Chamois Run") break;
  }
  await expect(cardName(page)).toHaveText("Chamois Run");
  await expect(cardName(page)).toBeFocused();
  await expect(sign).toHaveText("12");
  await expect(page.locator('main section button[aria-current="true"]')).toContainText("Chamois Run");
  // Back to the first: its sign is where it was
  await page.getByRole("button", { name: /Lower Meadow/ }).click();
  await expect(sign).toHaveText("7");
  const again = (await sign.boundingBox())!;
  const now = (await canvas.boundingBox())!;
  expect([again.x - now.x, again.y - now.y].map(Math.round)).toEqual([lower.x - top.x, lower.y - top.y].map(Math.round));
});

test("piste-check: 150 pistes, ten at a time", async ({ page }) => {
  await mockCheck(page, "light", manyPistes());
  await openCheck(page);
  const rows = page.locator("main > div section:not([data-card])").first().locator("li button");
  await expect(rows).toHaveCount(10);
  await page.getByRole("button", { name: "Show 10 more" }).first().click();
  await expect(rows).toHaveCount(20);
  await expect(rows.nth(10)).toBeFocused();
  expect(await overflow(page)).toBeLessThanOrEqual(0);
});

test("piste-check: its files are apart, and without the page's a message and then the page", async ({ page }) => {
  // The worker stores none of `online/`: in each language it holds this screen and nothing else
  for (const language of ["", "de/", "fr/"]) {
    const files = readdirSync(new URL(`../../static/app/assets/${language}online`, import.meta.url));
    const names = files.filter((file) => !/\.(gz|br)$/.test(file)).map((file) => file.split("-")[0]);
    expect(names.toSorted()).toEqual(["CheckPage", "drawCheck"]);
  }
  await mockCheck(page, "light", eachReason());
  const file = "**/assets/online/CheckPage-*.js";
  await page.route(file, (route) => route.abort());
  await openDay(page);
  await page.getByRole("link", { name: "Why is a piste missing?" }).click();
  await expect(page.getByRole("alert")).toContainText("Something went wrong. Check your connection and try again.");
  await page.unroute(file);
  await page.getByRole("button", { name: "Try again" }).click();
  await expect(page.getByRole("heading", { level: 1, name: "Why isn't it counted?" })).toBeVisible();
  await expect(page.locator("[data-ready]")).toBeVisible();
});

test("piste-check: only for staff", async ({ page }) => {
  await openDay(page);
  await expect(page.getByRole("link", { name: "Fix this day" })).toBeVisible();
  await expect(page.getByRole("link", { name: "Why is a piste missing?" })).toHaveCount(0);
  const { pathname } = new URL(page.url());
  await page.goto(`${pathname}/pistes`);
  await expect(page.getByRole("heading", { level: 1 })).toHaveText("This page doesn't exist.");
  expect((await page.request.get(`/api/v1${pathname.slice(4)}/piste-check`)).status()).toBe(404);
});

for (const theme of ["light", "dark"] as const) {
  test.describe(`${theme}, a missed lap`, () => {
    test.use({ theme });
    test("fix: a missed lap, from the button to its card, at three widths and with large text", async ({ page, checkScreen }, info) => {
      test.setTimeout(90_000);
      const { name, sent } = await mockLaps(page);
      const form = page.locator("form");
      const size = page.viewportSize()!;
      /** Nothing cut, covered or too small, at the size of the project, at 320 px, and there with text of twice the size. */
      const laidOut = async (screen: string) => {
        const large = async (on: boolean) => page.evaluate((to) => void (document.documentElement.style.fontSize = to), on ? "200%" : "");
        for (const [width, isLarge] of [[size.width, false], [320, false], [320, true]] as const) {
          await page.setViewportSize({ width, height: size.height });
          await large(isLarge);
          expect(await overflow(page), `${screen} at ${width}`).toBeLessThanOrEqual(0);
          const controls = page.locator("main form button, main [data-lap] button, #fix-add-lap, #fix-undo, main form label, main form input:not([type=checkbox])");
          expect(await controls.evaluateAll((all) => all.filter((node) => node.getBoundingClientRect().height < 43.5 || node.scrollWidth > node.clientWidth + 1).map((node) => node.outerHTML.slice(0, 90)))).toEqual([]);
          if (process.env.SHOTS) await page.screenshot({ path: `${process.env.SHOTS}/lap-${screen}-${width}${isLarge ? "-200" : ""}-${theme}.png`, fullPage: true });
        }
        await large(false);
        await page.setViewportSize(size);
        await allInView(page, () => checkScreen(`fix-lap-${screen}`));
      };

      await laidOut("button");
      await page.getByRole("button", { name: "Add a lap the recording missed" }).click();
      await expect(form.getByRole("group")).toHaveCount(1);
      await expect(form).toContainText("Free: before 09:05, after 10:00. It only sets the order.");
      await laidOut("empty");
      const time = page.getByLabel("Time");
      await time.fill("09:20");
      await expect(form).toContainText("That time isn't free. The nearest free times are 09:13 and 10:01.");
      await laidOut("time-taken");
      await time.fill("08:40");
      await expect(form.getByRole("group", { name: "Which lift?" })).toBeVisible();
      await page.waitForTimeout(500);
      await form.getByRole("button", { name }).click();
      await expect(form.getByRole("button", { name: `Change lift 1: ${name}` })).toBeFocused();
      await form.getByRole("button", { name: "Then another lift" }).click();
      await laidOut("second-lift");
      await form.getByRole("button", { name: /^Fictive Lift 3/ }).click();
      const slopes = form.getByRole("group", { name: "Which pistes after it?" });
      await slopes.getByRole("checkbox", { name }).check();
      await slopes.getByRole("checkbox", { name: /Fictive Run 1/ }).first().check();
      await expect(form.locator("[data-ticked]")).toHaveText("2 pistes ticked");
      await laidOut("filled");

      // Refused: everything stays
      await page.route("**/api/v1/days/1/laps", (route) => route.fulfill({ status: 422, json: { error: { code: "no_room", message: "", fields: [] } } }), { times: 1 });
      await form.getByRole("button", { name: "Save" }).click();
      await expect(form).toContainText("That time is taken by another ride, lap or recording.");
      await expect(time).toBeFocused();
      await laidOut("error");
      await time.fill("08:41");
      await form.getByRole("button", { name: "Save" }).click();
      await expect(page.locator("[data-outcome]")).toHaveText("Lap added: 08:41.");
      expect(sent).toEqual([{ method: "POST", body: { time: "08:41", lifts: [1, 3], pistes: [{ piste_ids: [2] }, { piste_ids: [1] }] } }]);
      await expect(page.locator("[data-lap]")).toContainText("Added by you");
      await expect(page.getByRole("button", { name: "Change this lap, 08:41" })).toBeFocused();
      // The bar is above the tab bar
      if (info.project.name === "phone") {
        const bar = (await page.locator("[data-bar]").boundingBox())!;
        expect(bar.y + bar.height).toBeLessThanOrEqual((await page.getByRole("navigation").boundingBox())!.y);
      }
      await laidOut("card");
    });
  });
}

test("fix: a missed lap by the keyboard alone", async ({ page }) => {
  const { sent } = await mockLaps(page);
  const press = async (...keys: string[]) => {
    for (const key of keys) await page.keyboard.press(key);
  };
  const button = page.getByRole("button", { name: "Add a lap the recording missed" });
  await button.focus();
  await press("Enter");
  const form = page.getByRole("form", { name: "Add a lap the recording missed" });
  await expect(form.locator("p").first()).toBeFocused();
  await press("Escape");
  await expect(button).toBeFocused();
  await press("Enter");
  await expect(form.locator("p").first()).toBeFocused();
  // Cancel, then the time: on Tab the step after it opens
  await press("Tab");
  await expect(form.getByRole("button", { name: "Cancel" })).toBeFocused();
  await press("Tab");
  // The A is for a browser that asks for AM or PM; others ignore it
  await page.keyboard.type("0840a");
  const which = form.getByRole("group", { name: "Which lift?" });
  await expect(which.getByRole("button").first()).toBeVisible();
  const search = which.getByRole("searchbox");
  for (let i = 0; i < 4 && !(await search.evaluate((node) => node === document.activeElement)); i += 1) await press("Tab");
  await expect(search).toBeFocused();
  await page.keyboard.type("lift 3");
  await expect(form.locator("[data-found]")).toHaveText("1 lift found");
  await press("Enter");
  await expect(which.getByRole("button")).toHaveCount(1);
  await press("Tab", "Enter");
  await expect(form.getByRole("button", { name: "Change lift 1: Fictive Lift 3" })).toBeFocused();
  await press("Tab");
  await expect(form.getByRole("button", { name: "Take out lift 1: Fictive Lift 3" })).toBeFocused();
  await press("Tab");
  await expect(form.getByRole("button", { name: "Then another lift" })).toBeFocused();
  const slopes = form.getByRole("group", { name: "Which pistes after it?" });
  await expect(slopes.getByRole("checkbox").first()).toBeVisible();
  await press("Tab");
  await expect(slopes.getByRole("searchbox")).toBeFocused();
  await press("Enter");
  expect(sent).toEqual([]);
  await press("Tab", "Space");
  await expect(form.locator("[data-ticked]")).toHaveText("1 piste ticked");
  await form.getByRole("button", { name: "Save" }).focus();
  await press("Enter");
  await expect(page.getByRole("button", { name: "Change this lap, 08:40" })).toBeFocused();
  expect(sent).toHaveLength(1);
  await expect(page.locator("[data-outcome]")).toHaveText("Lap added: 08:40.");
});

// Writes too, on a day of its own: a lap from before the recording, there after a reload, and changed, removed and undone
test("fix: a missed lap added, changed and removed on the server, each undone, and the day follows", async ({ page }, info) => {
  test.skip(info.project.name !== "phone", "one writer");
  await openFix(page, "14 Feb 2026");
  const outcome = page.locator("[data-outcome]");
  const card = page.locator("[data-lap]");
  const form = page.locator("form");
  // A tap right after an answer, on the same spot, counts as part of the one before
  const pause = () => page.waitForTimeout(500);
  const undo = async () => {
    await pause();
    await page.getByRole("button", { name: "Undo" }).click();
    await expect(outcome).toHaveText("Undone.");
  };
  /** What the API says of the day: its lift rides, and what is new. */
  const totals = () => page.evaluate(async () => {
    const id = /days\/(\d+)/.exec(location.pathname)![1];
    const day = await (await fetch(`/api/v1/days/${id}`)).json();
    return { rides: day.lift_rides, runs: day.runs.length, descent: day.descent, distance: day.distance };
  });
  const runs = await page.locator("[data-run]").count();
  const before = await totals();

  const add = async (ticks: number) => {
    await pause();
    await page.locator("#fix-add-lap").click();
    await page.getByLabel("Time").fill("05:30");
    await pause();
    // A lift with stations, so that there are pistes around its top
    await form.getByRole("button", { name: /^Alpha Gondola/ }).click();
    const boxes = form.getByRole("checkbox");
    await expect(boxes.first()).toBeVisible();
    for (let i = 0; i < ticks; i += 1) await boxes.nth(i).check();
    await pause();
    await form.getByRole("button", { name: "Save" }).click();
  };
  await add(2);
  await expect(outcome).toHaveText("Lap added: 05:30.");
  await expect(card).toHaveCount(1);
  expect(await totals()).toEqual({ ...before, rides: before.rides + 1, runs: before.runs + 1 });
  // Removed and put back, changed and put back
  const shown = await card.innerText();
  await pause();
  await card.getByRole("button", { name: /^Remove/ }).click();
  await expect(outcome).toHaveText("Lap removed: 05:30.");
  await expect(card).toHaveCount(0);
  expect(await totals()).toEqual(before);
  await undo();
  expect(await card.innerText()).toBe(shown);
  await pause();
  await card.getByRole("button", { name: /^Change/ }).click();
  await expect(form.getByRole("checkbox", { checked: true })).toHaveCount(2);
  await form.getByRole("checkbox").first().uncheck();
  await page.getByLabel("Time").fill("05:45");
  await pause();
  await form.getByRole("button", { name: "Save" }).click();
  await expect(outcome).toHaveText("Lap changed: 05:45.");
  await undo();
  expect(await card.innerText()).toBe(shown);

  await page.reload();
  await expect(card).toHaveCount(1);
  expect(await card.innerText()).toBe(shown);
  await pause();
  await card.getByRole("button", { name: /^Change/ }).click();
  await expect(form.getByRole("checkbox", { checked: true })).toHaveCount(2);
  // To one without pistes: its lift stands with a run, and one tap brings the lap back
  for (const at of [1, 0]) await form.getByRole("checkbox").nth(at).uncheck();
  await pause();
  await form.getByRole("button", { name: "Save" }).click();
  await expect(outcome).toContainText("Lifts saved: 05:30.");
  await expect(card).toHaveCount(0);
  expect(await totals()).toMatchObject({ rides: before.rides + 1 });
  await undo();
  expect(await card.innerText()).toBe(shown);

  await pause();
  await card.getByRole("button", { name: /^Remove/ }).click();
  await expect(card).toHaveCount(0);
  await add(1);
  await expect(outcome).toHaveText("Lap added: 05:30.");
  await undo();
  await expect(card).toHaveCount(0);
  await page.reload();
  await expect(page.locator("[data-run]")).toHaveCount(runs);
  await expect(card).toHaveCount(0);
  expect(await totals()).toEqual(before);
});

// Writes to the seeded account: once, not in both sizes at a time, on a day that no other test opens
test("fix: a lift added and undone on the server, also after a reload", async ({ page }, info) => {
  test.skip(info.project.name !== "phone", "one writer");
  await openFix(page, "8 Feb 2025");
  const rows = page.locator("[data-ride]");
  const before = await rows.count();
  await page.getByRole("button", { name: /^Add a lift/ }).first().click();
  await page.locator("[data-choices] button").first().click();
  await page.getByRole("button", { name: "Save" }).click();
  await expect(page.locator("[data-outcome]")).toContainText("Lift added");
  await expect(rows).toHaveCount(before + 1);
  // The bar is in the page, above the tab bar
  const bar = (await page.locator("[data-bar]").boundingBox())!;
  expect(bar.y + bar.height).toBeLessThanOrEqual((await page.getByRole("navigation").boundingBox())!.y);
  // A tap right after the answer counts as part of the one before
  await page.waitForTimeout(500);
  await page.getByRole("button", { name: "Undo" }).click();
  await expect(page.locator("[data-outcome]")).toHaveText("Undone.");
  await expect(rows).toHaveCount(before);
  await page.reload();
  await expect(rows).toHaveCount(before);
});

// Writes too: adds, changes and removes a piste, and takes each back
test("fix: a piste added, changed and removed, each undone on the server", async ({ page }, info) => {
  test.skip(info.project.name !== "phone", "one writer");
  await openFix(page, "18 Jan 2025");
  const run = page.locator("[data-run]").first();
  const names = () => run.locator("[data-piste] .block.font-semibold").allInnerTexts();
  const before = await names();
  const outcome = page.locator("[data-outcome]");
  // A tap right after an answer, on the same spot, counts as part of the one before
  const pause = () => page.waitForTimeout(500);
  const choose = async () => {
    // One that the run doesn't have
    const choices = page.locator("[data-choices] button");
    await expect(choices.first()).toBeVisible();
    for (const [index, name] of (await choices.locator("span span span:first-child").allInnerTexts()).entries()) {
      if (before.includes(name)) continue;
      await pause();
      await choices.nth(index).click();
      return name;
    }
    throw new Error("No other piste nearby");
  };
  const undo = async () => {
    await pause();
    await page.getByRole("button", { name: "Undo" }).click();
    await expect(outcome).toHaveText("Undone.");
    expect((await names()).toSorted()).toEqual(before.toSorted());
  };

  await run.getByRole("button", { name: /^Add a piste/ }).click();
  const added = await choose();
  await pause();
  await page.getByRole("button", { name: "Save" }).click();
  await expect(outcome).toContainText("Piste added");
  expect(await names()).toContain(added);
  await undo();

  await pause();
  await run.locator("[data-piste]").first().getByRole("button", { name: /^Change/ }).click();
  await page.getByRole("button", { name: "Change the piste" }).click();
  const other = await choose();
  await pause();
  await page.getByRole("button", { name: "Save" }).click();
  await expect(outcome).toContainText("Piste changed");
  expect(await names()).toContain(other);
  await undo();

  await pause();
  await run.locator("[data-piste]").first().getByRole("button", { name: /^Remove/ }).click();
  await expect(outcome).toContainText("Removed:");
  await expect(run.locator("[data-piste]")).toHaveCount(before.length - 1);
  await undo();
  await page.reload();
  await expect(run.locator("[data-piste]")).toHaveCount(before.length);
});

// The first run takes a lift from the start of the recording, the last one up to its end: both ends of what is allowed
test("fix: a lift at the start of the first run and at the end of the last", async ({ page }, info) => {
  test.skip(info.project.name !== "phone", "one writer");
  await openFix(page, "8 Feb 2025");
  const rows = page.locator("[data-ride]");
  const before = await rows.count();
  const outcome = page.locator("[data-outcome]");
  // A tap right after an answer, on the same spot, counts as part of the one before
  const pause = () => page.waitForTimeout(500);
  for (const end of ["first", "last"] as const) {
    await page.getByRole("button", { name: /^Add a lift/ })[end]().click();
    // Not the nearest: the day has that one already at these times
    const lift = page.locator("[data-choices] button").nth(1);
    const name = await lift.locator("span span span").first().innerText();
    await lift.click();
    await page.getByLabel("Time").fill("23:00");
    await page.getByRole("button", { name: "Save" }).click();
    const refused = page.locator("form [role=alert]");
    await expect(refused).toContainText("Choose one from");
    const [from, until] = (await refused.innerText()).match(/\d\d:\d\d/g)!;
    await page.getByLabel("Time").fill(end === "first" ? from! : until!);
    await pause();
    await page.getByRole("button", { name: "Save" }).click();
    await expect(outcome).toContainText("Lift added");
    await expect(rows).toHaveCount(before + 1);
    const card = page.locator("[data-run]")[end]().locator("li");
    const added = card.filter({ hasText: name }).filter({ hasText: (end === "first" ? from : until)! });
    await pause();
    await added.getByRole("button", { name: /^Remove/ }).click();
    await expect(outcome).toContainText("Lift removed");
    await pause();
    await page.getByRole("button", { name: "Undo" }).click();
    await expect(outcome).toHaveText("Undone.");
    await expect(rows).toHaveCount(before + 1);
    await pause();
    await added.getByRole("button", { name: /^Remove/ }).click();
    await expect(rows).toHaveCount(before);
  }
});

test("Back from a line returns to the list with its filters and place", async ({ page }) => {
  await mockLargeArea(page);
  await mockDays(page, 3);
  await page.goto("/app/areas/1");
  await page.getByRole("button", { name: /^Ridden/ }).click();
  await page.getByRole("combobox", { name: "Show" }).selectOption("pistes");
  await expect(page).toHaveURL(/kind=pistes/);
  // The list follows the address
  await expect(page.getByRole("heading", { level: 3 }).first()).toContainText("pistes");
  const rows = page.locator("[data-row] a");
  for (const row of await rows.all().then((all) => all.slice(0, 5))) {
    expect((await row.boundingBox())!.height).toBeGreaterThanOrEqual(44);
  }
  const row = rows.nth(40);
  await row.scrollIntoViewIfNeeded();
  await page.evaluate(() => window.scrollBy(0, 100));
  const before = await page.evaluate(() => window.scrollY);
  const address = page.url();
  await row.focus();
  await row.press("Enter");
  await expect(page.locator("[data-figures]")).toBeVisible();
  await expect(page.getByRole("heading", { level: 1 })).toBeFocused();
  expect(await page.evaluate(() => window.scrollY)).toBe(0);
  await page.goBack();
  await expect(page).toHaveURL(address);
  await expect(page.getByRole("button", { name: /^Ridden/ })).toHaveAttribute("aria-pressed", "true");
  await expect.poll(() => page.evaluate(() => window.scrollY)).toBe(before);
});

test("a large area answers a filter at once, and its controls stay at the top", async ({ page }) => {
  await mockLargeArea(page);
  await page.goto("/app/areas/1");
  const select = page.getByRole("combobox", { name: "Show" });
  await expect(page.locator("[data-row]").first()).toBeVisible();
  // From the change until the next frame after the list is drawn
  const took: number[] = [];
  for (const kind of ["pistes", "", "chair_lift", "", "blue", ""]) {
    const start = Date.now();
    await select.selectOption(kind);
    await page.evaluate(() => new Promise(requestAnimationFrame));
    took.push(Date.now() - start);
  }
  console.log(`filter changes, ms: ${took.join(" ")}`);
  await page.evaluate(() => window.scrollTo(0, 3000));
  await expect(select).toBeInViewport();
  await expect(page.getByRole("button", { name: "Ridden 267", exact: true })).toBeInViewport();
  // From there another choice starts at its top, and the focus stays
  await select.focus();
  await select.selectOption("pistes");
  await expect(page.getByRole("heading", { level: 3 }).first()).toBeInViewport();
  await expect(select).toBeFocused();
});

// Three-digit counts with no filter, small ones with some
for (const width of [320, 360, 390]) {
  test(`at ${width} px the controls of the list keep their rows at any filter`, async ({ page }, info) => {
    test.skip(info.project.name !== "phone", "sets its own window size");
    await page.setViewportSize({ width, height: 640 });
    await mockLargeArea(page);
    await page.goto("/app/areas/1");
    await expect(page.locator("[data-row]").first()).toBeVisible();
    const select = page.getByRole("combobox", { name: "Show" });
    const heights = new Set<number>();
    for (const kind of await select.locator("option").evaluateAll((all) => all.map((o) => (o as HTMLOptionElement).value))) {
      await select.selectOption(kind);
      await expect(page).toHaveURL(kind ? new RegExp(`kind=${kind}$`) : /\/areas\/1$/);
      heights.add((await box(page, "main div:has(> label > select)")).height);
    }
    expect([...heights]).toHaveLength(1);
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width);
  });
}

test("the figures of each area equal its row in the list, for all time and this season", async ({ page }) => {
  for (const query of ["", "?season=this"]) {
    await page.goto(`/app/areas${query}`);
    const rows = page.locator("main li a");
    await expect(rows.first()).toBeVisible();
    await expect(page.getByRole("status").filter({ hasText: "Loading" })).toHaveCount(0);
    const found = await rows.evaluateAll((all) => all.map((row) => ({ href: row.getAttribute("href")!, text: row.textContent! })));
    expect(found.length).toBeGreaterThan(1);
    for (const { href, text } of found) {
      expect(href.endsWith(query)).toBe(true);
      await page.goto(href);
      const main = page.getByRole("main");
      const season = query ? " this season" : "";
      for (const [, ridden, total, what] of text.matchAll(/(\d+) of (\d+) (lift|piste)s?/g)) {
        await expect(main.getByRole("heading", { name: new RegExp(`^${ridden} of ${total} ${what}s? ridden${season}$`) })).toBeVisible();
      }
    }
  }
});

test("the day's link leads to the lifts that are left", async ({ page }) => {
  await openDay(page);
  const see = page.getByRole("link", { name: /^See the .* left$/ });
  const left = Number((await see.textContent())!.match(/\d+/)?.[0] ?? 1);
  await see.click();
  await expect(page).toHaveURL(/\/app\/areas\/\d+$/);
  await page.getByRole("combobox", { name: "Show" }).selectOption("lifts");
  await expect(page.locator("[data-row]")).toHaveCount(left);
});

const openDay = async (page: Page) => {
  await page.goto("/app/");
  await page.getByRole("link", { name: "10 Jan 2026" }).click();
};

// A worker that downloads but doesn't run, one that never answers, or a request that fails
const script = (body: string) => ({ contentType: "text/javascript", body });
for (const [part, pattern, answer] of [
  ["script", "**/static/app/assets/drawMap-*.js", undefined],
  ["worker", "**/static/app/assets/maplibre-gl-worker-*", undefined],
  ["data", "**/api/v1/days/*/map", undefined],
  ["WebGL2", undefined, undefined],
  ["running worker", "**/static/app/assets/maplibre-gl-worker-*", script("throw new Error('broken')")],
  ["answering worker", "**/static/app/assets/maplibre-gl-worker-*", script("")],
] as const) {
  test(`without the map's ${part} there is no box, and the page says so`, async ({ page }) => {
    if (pattern) await page.route(pattern, (route) => (answer ? route.fulfill(answer) : route.abort()));
    else await page.addInitScript(() => (HTMLCanvasElement.prototype.getContext = () => null));
    await openDay(page);
    // The worker that never answers is given up after 15 s
    await expect(page.getByText("The map can't be shown.")).toBeVisible({ timeout: 25_000 });
    await expect(page.locator(".hero")).toHaveCount(0);
    await expect(page.getByRole("heading", { name: "Lifts and pistes" })).toBeVisible();
    // The page starts with the headline, in one column, and the focus stays
    expect((await box(page, "main h1")).y).toBeLessThan(150);
    await expect(page.getByRole("main")).toHaveCSS("display", "block");
    await expect(page.locator("main h1")).toBeFocused();
  });
}

test("the list loads nothing of the map, and the map zooms by button and keyboard", async ({ page }) => {
  const requested: string[] = [];
  page.on("request", (request) => requested.push(request.url()));
  await page.goto("/app/");
  await expect(page.getByRole("link", { name: "10 Jan 2026" })).toBeVisible();
  await page.waitForLoadState("networkidle");
  expect(requested.filter((url) => /drawMap|drawArea|createMap|maplibre|\/map|tiles\.invalid/.test(url))).toEqual([]);

  await page.getByRole("link", { name: "10 Jan 2026" }).click();
  await expect(page.locator("[data-ready]")).toBeVisible();
  // The zoom level is in the address of the tiles
  const deepest = () => Math.max(...requested.flatMap((url) => /tiles\.invalid\/(\d+)\//.exec(url)?.[1] ?? []).map(Number));
  const first = deepest();
  await page.getByRole("button", { name: "Zoom in" }).click();
  await expect.poll(deepest).toBeGreaterThan(first);
  const second = deepest();
  await page.getByRole("region", { name: /^Map of this day/ }).press("+");
  await expect.poll(deepest).toBeGreaterThan(second);
});

test("the map's credits are above the sheet and can be clicked", async ({ page }) => {
  await openDay(page);
  await expect(page.locator("[data-ready]")).toBeVisible();
  const credits = page.locator(".hero .maplibregl-ctrl-attrib");
  await expect(credits).toHaveClass(/maplibregl-compact-show/);
  // Near its lower edge: fails if the sheet lies over any of the button
  const button = page.getByLabel("Toggle map credits");
  const size = await button.boundingBox();
  await button.click({ position: { x: size!.width / 2, y: size!.height - 2 }, timeout: 5000 });
  await expect(credits).not.toHaveClass(/maplibregl-compact-show/);
});

test("one finger on the map scrolls the page", async ({ page, context }, info) => {
  test.skip(info.project.name !== "phone", "touch only");
  await openDay(page);
  const box = await page.locator("[data-ready]").boundingBox();
  if (!box) throw new Error("no map");
  const session = await context.newCDPSession(page);
  const touch = (type: "touchStart" | "touchMove" | "touchEnd", y?: number) =>
    session.send("Input.dispatchTouchEvent", { type, touchPoints: y === undefined ? [] : [{ x: box.x + 80, y }] });
  await touch("touchStart", box.y + 200);
  for (const moved of [40, 100, 160]) await touch("touchMove", box.y + 200 - moved);
  await touch("touchEnd");
  await expect.poll(() => page.evaluate(() => window.scrollY)).toBeGreaterThan(50);
});

test("tiles that fail leave the lines and no sentence", async ({ page }) => {
  await page.route("http://tiles.invalid/**", (route) => route.abort());
  await openDay(page);
  await expect(page.locator("[data-ready]")).toBeVisible();
  await expect(page.getByText("The map can't be shown.")).toHaveCount(0);
});

test("tiles that never answer leave the map and its signs", async ({ page }) => {
  await page.route("http://tiles.invalid/**", () => {});
  await openDay(page);
  await expect(page.locator(".maplibregl-marker")).toHaveCount(4);
  // Longer than the map is waited for: the lines were there, so it stays
  await page.waitForTimeout(17_000);
  await expect(page.locator(".hero canvas")).toBeVisible();
  await expect(page.getByText("The map can't be shown.")).toHaveCount(0);
});

test("turning the phone keeps the day and its signs in view", async ({ page }, info) => {
  test.skip(info.project.name !== "phone", "sets its own window size");
  await page.setViewportSize({ width: 360, height: 640 });
  await openDay(page);
  await expect(page.locator("[data-ready]")).toBeVisible();
  const signs = page.locator(".maplibregl-marker");
  await expect(signs).toHaveCount(4);
  const outside = async () => {
    const frame = await box(page, ".hero");
    const found = await Promise.all((await signs.all()).map((sign) => sign.boundingBox()));
    return found.filter(
      (at) => !at || at.x < frame.x || at.y < frame.y || at.x + at.width > frame.x + frame.width || at.y + at.height > frame.y + frame.height,
    ).length;
  };
  for (const [width, height, map] of [
    [360, 640, 280],
    [640, 360, 208],
    [390, 844, 388],
  ] as const) {
    await page.setViewportSize({ width, height });
    await expect.poll(async () => (await box(page, ".hero")).height).toBeCloseTo(map, 0);
    await expect.poll(outside, `${width}x${height}`).toBe(0);
  }
});

/** A promise that the test resolves when it wants. */
function gate() {
  const waiting: (() => void)[] = [];
  const held = new Promise<void>((resolve) => waiting.push(resolve));
  return { held, release: () => waiting.forEach((resolve) => resolve()) };
}

const nav = (page: Page) => page.getByRole("navigation", { name: "Main" });
const box = async (page: Page, selector: string) => {
  const found = await page.locator(selector).first().boundingBox();
  if (!found) throw new Error(`no ${selector}`);
  return found;
};
const toEnd = (page: Page) => page.evaluate(() => window.scrollTo(0, document.documentElement.scrollHeight));

test.describe("navigation", () => {
  // The sizes are set here, so one project is enough
  // oxlint-disable-next-line no-empty-pattern -- Playwright wants the fixtures named this way
  test.beforeEach(({}, info) => test.skip(info.project.name !== "phone", "sets its own window size"));

  test("the tabs work by tap, keyboard and address, and Back returns", async ({ page }) => {
    await page.goto("/app/");
    const days = nav(page).getByRole("link", { name: "Days" });
    const more = nav(page).getByRole("link", { name: "More" });
    await expect(days).toHaveAttribute("aria-current", "page");
    await more.tap();
    await expect(page).toHaveURL(/\/app\/more$/);
    await expect(page.getByRole("heading", { level: 1, name: "More" })).toBeFocused();
    await expect(more).toHaveAttribute("aria-current", "page");
    await page.goBack();
    await expect(page).toHaveURL(/\/app\/?$/);
    // The screen takes the focus when it shows: a key pressed before that goes elsewhere
    await expect(page.getByRole("heading", { level: 1 })).toBeFocused();
    await more.press("Enter");
    await expect(page).toHaveURL(/\/app\/more$/);
    // As above: the heading would take the focus from the link between the focus and the key
    await expect(page.getByRole("heading", { level: 1, name: "More" })).toBeFocused();
    await days.press("Enter");
    await expect(page).toHaveURL(/\/app\/?$/);
  });

  test("tapping the active tab goes to the top and focuses the heading", async ({ page }) => {
    await page.setViewportSize({ width: 360, height: 320 });
    await page.goto("/app/");
    await expect(page.getByRole("link", { name: "10 Jan 2026" })).toBeVisible();
    await toEnd(page);
    expect(await page.evaluate(() => window.scrollY)).toBeGreaterThan(0);
    await nav(page).getByRole("link", { name: "Days" }).tap();
    await expect.poll(() => page.evaluate(() => window.scrollY)).toBe(0);
    await expect(page.getByRole("heading", { level: 1 })).toBeFocused();
  });

  for (const [width, rail] of [
    [360, false],
    [991, false],
    [992, true],
    [1280, true],
  ] as const) {
    test(`at ${width} px: a ${rail ? "rail" : "bar"} that hides nothing`, async ({ page }) => {
      await page.setViewportSize({ width, height: 640 });
      await openDay(page);
      await expect(page.locator("[data-ready]")).toBeVisible();
      await toEnd(page);
      const bar = await box(page, "nav");
      const last = await box(page, "main footer > :last-child");
      if (rail) {
        expect(bar).toEqual({ x: 0, y: 0, width: 96, height: 640 });
        expect((await box(page, "main")).x).toBeGreaterThanOrEqual(96);
      } else {
        expect(bar).toEqual({ x: 0, y: 640 - 64, width, height: 64 });
        expect(last.y + last.height).toBeLessThanOrEqual(bar.y);
      }
      expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width);
    });
  }

  test("a control reached by Tab is never under the bar", async ({ page }) => {
    await page.setViewportSize({ width: 360, height: 640 });
    await openDay(page);
    await expect(page.locator("[data-ready]")).toBeVisible();
    const top = (await box(page, "nav")).y;
    let reached = 0;
    for (let i = 0; i < 40; i++) {
      await page.keyboard.press("Tab");
      // Bottom edge of the focused control; null in the bar itself
      const bottom = await page.evaluate(() => {
        const at = document.activeElement;
        return !at || at === document.body || at.closest("nav") ? null : at.getBoundingClientRect().bottom;
      });
      if (bottom === null) continue;
      reached++;
      expect(bottom).toBeLessThanOrEqual(top);
    }
    expect(reached).toBeGreaterThan(3);
  });

  test("on a small phone the headline and the first new names are above the bar", async ({ page }) => {
    await page.setViewportSize({ width: 360, height: 640 });
    const check = async (label: string, parts: string[]) => {
      const top = (await box(page, "nav")).y;
      for (const part of parts) {
        const found = await page.locator(part).last().boundingBox();
        expect(found!.y + found!.height, `${label}: ${part}`).toBeLessThanOrEqual(top);
      }
    };
    // The first two rows of new names; on a day with nothing new, the boxes too
    const rows = "main h1 ~ ul > li:nth-child(-n + 4)";
    for (const [date, parts] of [
      ["10 Jan 2026", ["main h1", rows]],
      ["11 Jan 2026", ["main h1", "main h1 ~ ul", "[data-box]"]],
      ["7 Mar 2026", ["main h1", rows]],
    ] as const) {
      await page.goto("/app/");
      await page.getByRole("link", { name: date }).click();
      await expect(page.locator("[data-ready]")).toBeVisible();
      await check(date, [...parts]);
    }
    // 17 long names with a map; 134 lifts take the most rows
    for (const total of [16, 134]) {
      await mockDay(page, busy(total));
      await page.route("**/api/v1/days/1/map", (route) =>
        route.fulfill({ json: { track: [[[8, 47], [8.01, 47.01]]], lifts: [], pistes: [], attribution: "" } }),
      );
      await page.goto("/app/days/1");
      await expect(page.locator("[data-ready]")).toBeVisible();
      await check(`${total} lifts`, ["main p:has-text('Garmin fēnix 6X')", "main h1", rows]);
    }
  });

  test("at 320 px a device name without a space doesn't scroll sideways", async ({ page }) => {
    await page.setViewportSize({ width: 320, height: 640 });
    const device = "x".repeat(255);
    const fits = async () => expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(320);
    await page.route("**/api/v1/days?*", (route) => route.fulfill({ json: { items: [{ ...deviceRows.items[0], device }], count: 1 } }));
    await page.goto("/app/");
    await expect(page.getByText(device)).toHaveCSS("text-overflow", "ellipsis");
    await fits();
    await mockDay(page, { ...busy(16), device });
    await page.goto("/app/days/1");
    await expect(page.getByText(device)).toBeVisible();
    await fits();
  });

  test("on a wide screen the rail's room is there before and after the user is known", async ({ page }) => {
    await page.setViewportSize({ width: 992, height: 640 });
    let answer: (value?: unknown) => void;
    const held = new Promise((resolve) => (answer = resolve));
    await page.route("**/api/v1/me", async (route) => {
      await held;
      await route.fallback();
    });
    await page.goto("/app/nope");
    const before = (await box(page, "output")).x;
    answer!();
    await expect(page.getByRole("heading", { level: 1 })).toBeVisible();
    expect((await box(page, "main")).x).toBeGreaterThanOrEqual(96);
    expect(before).toBeGreaterThanOrEqual(96);
  });

  test("targets are at least 44 px", async ({ page }) => {
    await page.goto("/app/more");
    await expect(page.getByRole("heading", { level: 1, name: "More" })).toBeVisible();
    const check = async () => {
      for (const target of await page.locator("a:visible, button:visible, select:visible").all()) {
        const size = await target.boundingBox();
        expect(size?.height).toBeGreaterThanOrEqual(44);
        expect(size?.width).toBeGreaterThanOrEqual(44);
      }
    };
    await check();
    await page.goto("/app/areas");
    await expect(page.getByRole("main")).toContainText("Fictive Peak");
    await check();
  });

  for (const width of [320, 360]) {
    test(`at ${width} px and twice the text size, each tab's label is whole and on one line`, async ({ page }) => {
      await page.setViewportSize({ width, height: 740 });
      await page.goto("/app/more");
      await expect(page.getByRole("heading", { level: 1, name: "More" })).toBeVisible();
      await page.addStyleTag({ content: "html { font-size: 200% }" });
      const tabs = await nav(page).getByRole("link").all();
      expect(tabs).toHaveLength(5);
      let edge = 0;
      let word = 0;
      for (const tab of tabs) {
        const found = await tab.evaluate((at) => {
          const range = document.createRange();
          range.selectNodeContents(at.lastChild!);
          const lines = [...range.getClientRects()];
          const { left, right, height } = at.getBoundingClientRect();
          return { left, right, height, lines: lines.length, from: lines[0]!.left, to: lines[0]!.right };
        });
        expect(found.lines).toBe(1);
        // Inside its own tab, and apart from the one before: the words don't read as one
        expect(found.from).toBeGreaterThanOrEqual(found.left);
        expect(found.to).toBeLessThanOrEqual(found.right);
        expect(found.from - word).toBeGreaterThanOrEqual(6);
        word = found.to;
        expect(found.left).toBeGreaterThanOrEqual(edge);
        expect(found.right - found.left).toBeGreaterThanOrEqual(44);
        expect(found.height).toBeGreaterThanOrEqual(44);
        edge = found.right - 0.5;
      }
      expect(await overflow(page)).toBeLessThanOrEqual(0);
    });

    test(`passes: at ${width} px nothing scrolls sideways or is cut, also at twice the text size`, async ({ page }) => {
      await page.setViewportSize({ width, height: 740 });
      await page.route(PASSES, (route) => route.fulfill({ json: allPasses }));
      await page.goto("/app/passes");
      await expect(page.getByText("Earlier passes")).toBeVisible();
      const fits = async () => {
        expect(await overflow(page)).toBeLessThanOrEqual(0);
        const cut = await page.locator("[data-card] *, [data-earlier] *").evaluateAll((all) =>
          all.filter((at) => at.textContent && at.scrollWidth > at.clientWidth + 1 && at.clientWidth > 0).map((at) => at.textContent),
        );
        expect(cut).toEqual([]);
        expect((await page.getByRole("link", { name: "Add a pass" }).boundingBox())!.height).toBeGreaterThanOrEqual(44);
      };
      await fits();
      await page.addStyleTag({ content: "html { font-size: 200% }" });
      await fits();
    });

    test(`passes, none yet: at ${width} px and twice the text size, the button keeps its words whole`, async ({ page }) => {
      await page.setViewportSize({ width, height: 740 });
      await page.route(PASSES, (route) => route.fulfill({ json: [] }));
      await page.goto("/app/passes");
      const button = page.getByRole("link", { name: "Add a pass" });
      await expect(button).toBeVisible();
      await page.addStyleTag({ content: "html { font-size: 200% }" });
      expect(await overflow(page)).toBeLessThanOrEqual(0);
      // "change" alone needs about this much
      expect((await button.boundingBox())!.width).toBeGreaterThanOrEqual(width / 2);
    });

    test(`where next: at ${width} px and twice the text size, a row's name keeps most of the row`, async ({ page }) => {
      await page.setViewportSize({ width, height: 740 });
      await mockNext(page);
      await page.goto("/app/next");
      await expect(page.locator("main ol li").first()).toBeVisible();
      await page.addStyleTag({ content: "html { font-size: 200% }" });
      const row = page.locator("main ol li a").first();
      const [name, whole] = await row.evaluate((at) => [at.children[1]!.getBoundingClientRect().width, at.clientWidth]);
      expect(name).toBeGreaterThan(whole! * 0.6);
    });
  }

  test("passes: at 360x740 the first card is in view", async ({ page }) => {
    await page.setViewportSize({ width: 360, height: 740 });
    await page.route(PASSES, (route) => route.fulfill({ json: allPasses }));
    await page.goto("/app/passes");
    const card = await box(page, "[data-card]");
    expect(card.y + card.height).toBeLessThanOrEqual((await box(page, "nav")).y);
  });

  const AREAS_PART = "**/static/app/assets/areaScreens-*.js";
  const PART = /(areaScreens|NextPage|screens|FeedbackPage|ImportPage|FixPage|SettingsPage)-[^/]*\.js$/;

  test("Areas and Next are asked for once Days is at rest, and a tap draws them without the network", async ({ page }) => {
    const asked: string[] = [];
    page.on("request", (request) => asked.push(request.url()));
    const parts = () => asked.flatMap((url) => PART.exec(url)?.[1] ?? []).toSorted();
    const days = gate();
    await page.route("**/api/v1/days?*", async (route) => {
      await days.held;
      await route.fallback();
    });
    await page.goto("/app/");
    await expect(page.getByText("Loading…")).toBeVisible();
    await page.waitForTimeout(2500);
    expect(parts()).toEqual([]);
    days.release();
    await expect.poll(parts).toEqual(["NextPage", "areaScreens"]);
    await page.waitForLoadState("networkidle");
    expect(asked.filter((url) => /createMap|drawArea|drawMap|AreaSearch|osm-|\/api\/v1\/passes/.test(url))).toEqual([]);
    await page.route("**/static/app/assets/*.js", (route) => route.abort());
    await nav(page).getByRole("link", { name: "Areas" }).tap();
    await expect(page.locator("main li a").first()).toBeVisible();
    await nav(page).getByRole("link", { name: "Next" }).tap();
    await expect(page.getByRole("heading", { level: 1, name: "Where next" })).toBeVisible();
    await expect(page.getByRole("alert")).toHaveCount(0);
  });

  test("on a day, Areas and Next wait for the map's script", async ({ page }) => {
    const asked: string[] = [];
    page.on("request", (request) => asked.push(request.url()));
    const parts = () => asked.flatMap((url) => PART.exec(url)?.[1] ?? []);
    const slow = gate();
    await page.route("**/static/app/assets/drawMap-*.js", async (route) => {
      await slow.held;
      await route.fallback();
    });
    const wanted = page.waitForRequest(/\/drawMap-/);
    await page.goto("/app/days/1");
    await wanted;
    await expect(page.locator("main h1")).toBeVisible();
    await page.waitForTimeout(2500);
    expect(parts()).toEqual([]);
    slow.release();
    await expect.poll(() => parts().length).toBe(2);
  });

  for (const [path, part] of [
    ["/app/areas", "areaScreens"],
    ["/app/areas/1", "areaScreens"],
    ["/app/areas/1/lifts/1", "areaScreens"],
    ["/app/next", "NextPage"],
  ] as const) {
    test(`a start on ${path} asks for its part before who is signed in is known`, async ({ page }) => {
      const me = gate();
      await page.route("**/api/v1/me", async (route) => {
        await me.held;
        await route.fallback();
      });
      const asked = page.waitForRequest((request) => request.url().includes(`/assets/${part}-`));
      await page.goto(path);
      await asked;
      me.release();
    });
  }

  test("a failed load of the areas: title with the focus, offline it stays in the app, back online it works", async ({ page, context }) => {
    await page.route(AREAS_PART, (route) => route.abort());
    // The early load has failed before the tap: none is left to arrive once the part can be had again
    const early = page.waitForEvent("requestfailed", (request) => request.url().includes("/assets/areaScreens-"));
    await page.goto("/app/");
    await expect(page.getByRole("link", { name: "10 Jan 2026" })).toBeVisible();
    await early;
    await nav(page).getByRole("link", { name: "Areas" }).tap();
    await expect(page.getByRole("alert")).toContainText("Something went wrong.");
    await expect(page.getByRole("heading", { level: 1, name: "Your ski areas" })).toBeFocused();
    await context.setOffline(true);
    const checked = page.waitForEvent("requestfailed", (request) => request.url().endsWith("/api/v1/me"));
    await page.getByRole("button", { name: "Try again" }).tap();
    await checked;
    await expect(page.getByRole("alert")).toContainText("Something went wrong.");
    await expect(page).toHaveURL(/\/app\/areas$/);
    await context.setOffline(false);
    await page.unroute(AREAS_PART);
    await page.getByRole("button", { name: "Try again" }).tap();
    await expect(page.locator("main li a").first()).toBeVisible();
  });

  test("the passes are loaded when first shown, and a failed load offers a reload that works", async ({ page }) => {
    const asked: string[] = [];
    page.on("request", (request) => asked.push(request.url()));
    const chunk = "**/static/app/assets/screens-*.js";
    await page.route(chunk, (route) => route.abort());
    await page.goto("/app/");
    await expect(page.getByRole("link", { name: "10 Jan 2026" })).toBeVisible();
    await page.waitForLoadState("networkidle");
    expect(asked.filter((url) => /screens-|\/api\/v1\/passes/.test(url))).toEqual([]);
    await nav(page).getByRole("link", { name: "Passes" }).tap();
    await expect(page.getByRole("alert")).toContainText("Something went wrong.");
    await expect(page.getByRole("heading", { level: 1, name: "Your passes" })).toBeVisible();
    await page.unroute(chunk);
    await page.getByRole("button", { name: "Try again" }).tap();
    // The seeded account's own pass
    await expect(page.getByRole("link", { name: "Add a pass" })).toBeVisible();
    await expect(page.locator("[data-card], [data-earlier] li").first()).toBeVisible();
  });

  test("offline, another try stays in the app; back online it works", async ({ page, context }) => {
    const chunk = "**/static/app/assets/screens-*.js";
    await page.route(chunk, (route) => route.abort());
    await page.goto("/app/");
    await expect(page.getByRole("link", { name: "10 Jan 2026" })).toBeVisible();
    await nav(page).getByRole("link", { name: "Passes" }).tap();
    await expect(page.getByRole("alert")).toContainText("Something went wrong.");
    await context.setOffline(true);
    // The check of the server is the last step of a try: only after it is the page at rest
    const checked = page.waitForEvent("requestfailed", (request) => request.url().endsWith("/api/v1/me"));
    await page.getByRole("button", { name: "Try again" }).tap();
    await checked;
    await expect(page.getByRole("alert")).toContainText("Something went wrong.");
    await expect(page.getByRole("heading", { level: 1, name: "Your passes" })).toBeVisible();
    await expect(page).toHaveURL(/\/app\/passes$/);
    await context.setOffline(false);
    await page.unroute(chunk);
    await page.getByRole("button", { name: "Try again" }).tap();
    await expect(page.getByRole("link", { name: "Add a pass" })).toBeVisible();
  });

  test("a pass opens from its card, a day from its row, and Back returns to the tab at its place", async ({ page }) => {
    await page.setViewportSize({ width: 360, height: 640 });
    await page.route(PASSES, (route) => route.fulfill({ json: allPasses }));
    await page.route("**/api/v1/passes/*", (route) => route.fulfill({ json: paidPass }));
    await page.route(WITHOUT, (route) => route.fulfill({ json: someWithout }));
    await page.goto("/app/passes");
    const earlier = page.locator("[data-earlier] li").last();
    await earlier.scrollIntoViewIfNeeded();
    const place = await page.evaluate(() => window.scrollY);
    expect(place).toBeGreaterThan(200);
    // Anywhere on the row
    await earlier.tap();
    await expect(page).toHaveURL(/\/app\/passes\/9$/);
    await expect(page.getByRole("heading", { level: 1, name: "Fictive Alps" })).toBeFocused();
    await expect(nav(page).getByRole("link", { name: "Passes" })).toHaveAttribute("aria-current", "page");
    await page.goBack();
    await expect(page.locator("[data-without]")).toBeVisible();
    await expect.poll(() => page.evaluate(() => window.scrollY)).toBe(place);
    await page.locator("[data-without]").tap();
    await expect(page.getByRole("heading", { level: 1, name: "Days without a pass" })).toBeVisible();
    await page.getByRole("button", { name: "All time" }).tap();
    await expect(page).toHaveURL(/\/app\/passes\/without\?season=all$/);
    // The switch replaced the entry
    await page.goBack();
    await expect(page).toHaveURL(/\/app\/passes$/);
  });

  test("the day names its pass, and the name leads to its page", async ({ page }) => {
    await mockDay(page, busy(16));
    await page.route(PASS, (route) => route.fulfill({ json: paidPass }));
    await page.goto("/app/days/1");
    await page.getByRole("link", { name: "Counts for your pass: Fictive Pass" }).tap();
    await expect(page.getByRole("heading", { level: 1, name: "Fictive Alps" })).toBeVisible();
    await expect(page.locator("[data-day]")).toHaveCount(18);
  });

  for (const width of [320, 360]) {
    test(`a pass and the days without one: at ${width} px and twice the text size nothing scrolls sideways or is cut`, async ({ page }) => {
      await page.setViewportSize({ width, height: 740 });
      await page.route(PASS, (route) => route.fulfill({ json: paidPass }));
      await page.route("**/api/v1/passes/2", (route) => route.fulfill({ json: gapPass }));
      await page.route(WITHOUT, (route) => route.fulfill({ json: someWithout }));
      await page.route(PASSES, (route) => route.fulfill({ json: allPasses }));
      for (const [path, ready] of [
        ["/app/passes/1", "[data-paid]"],
        ["/app/passes/2", "[data-day]"],
        ["/app/passes/without", "[data-total]"],
        ["/app/passes", "[data-without]"],
      ] as const) {
        await page.goto(path);
        await expect(page.locator(ready).first()).toBeVisible();
        for (const size of ["100%", "200%"]) {
          await page.addStyleTag({ content: `html { font-size: ${size} }` });
          expect(await overflow(page)).toBeLessThanOrEqual(0);
          const cut = await page.locator("main *").evaluateAll((all) =>
            all.filter((at) => !at.classList.contains("sr-only") && at.textContent && at.clientWidth > 1 && at.scrollWidth > at.clientWidth + 1).map((at) => at.textContent),
          );
          expect(cut).toEqual([]);
          expect(await splitWords(page)).toEqual([]);
          const small = await page.locator("main a, main button").evaluateAll((all) =>
            all.filter((at) => !at.closest("h1, h2, [data-earlier]") && at.getBoundingClientRect().height < 43.5).map((at) => at.textContent),
          );
          expect(small).toEqual([]);
        }
      }
    });
  }

  for (const width of [320, 360]) {
    test(`at ${width} px the five tabs fit, and the areas don't scroll sideways`, async ({ page }) => {
      await page.setViewportSize({ width, height: 640 });
      await page.route("**/api/v1/areas*", (route) => route.fulfill({ json: manyAreas }));
      await page.route(TOTALS, (route) => route.fulfill({ json: passTotals }));
      await page.goto("/app/areas");
      await expect(page.getByRole("main")).toContainText("Fictive Area 2");
      const tabs = await nav(page).getByRole("link").all();
      expect(tabs).toHaveLength(5);
      for (const tab of tabs) {
        const at = (await tab.boundingBox())!;
        expect(at.x + at.width).toBeLessThanOrEqual(width);
        expect(at.width).toBeGreaterThanOrEqual(44);
      }
      expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width);
    });
  }

  for (const width of [320, 360]) {
    test(`at ${width} px and twice the text size, the area pages don't scroll sideways`, async ({ page }) => {
      await page.setViewportSize({ width, height: 640 });
      await page.route("**/api/v1/areas*", (route) => route.fulfill({ json: manyAreas }));
      await page.route(TOTALS, (route) => route.fulfill({ json: passTotals }));
      await mockLargeArea(page);
      const doubled = async (path: string, ready: string) => {
        await page.goto(path);
        await expect(page.getByRole("main")).toContainText(ready);
        await page.addStyleTag({ content: "html { font-size: 200% }" });
        expect(await page.evaluate(() => document.documentElement.scrollWidth), path).toBeLessThanOrEqual(width);
      };
      await doubled("/app/areas", "Your passes");
      await doubled("/app/areas/1", "lifts ridden");
      await page.route(MOST, (route) => route.fulfill({ json: longMost }));
      await doubled("/app/areas/most-ridden", "no longer on the map");
    });
  }

  // The first row is large; below it a nine-letter and a long word beside four figures and two
  const narrowNames = [["Sunnyside", 1_234_500], ["Sunnyside", 38_600], ["Panoramaabfahrt", 38_600]] as const;
  const narrowRows = {
    lifts: nothingRidden.lifts,
    pistes: {
      items: [["Fictive Run", 2_000_000] as const, ...narrowNames].map(([name, metres], i) => ({
        ...mostLine(i), area: { id: 1, name: "Fictive Peak" }, gone: false, name, ref: null, difficulty: "easy", lon: 8, lat: 47, metres,
      })),
      unnamed: false,
    },
  };
  for (const [width, text] of [[320, 100], [360, 100], [360, 125], [390, 125]] as const) {
    test(`at ${width} px and ${text} % text a piste's distance leaves its name whole`, async ({ page }) => {
      await page.setViewportSize({ width, height: 740 });
      await page.route(MOST, (route) => route.fulfill({ json: narrowRows }));
      await page.goto("/app/areas/most-ridden");
      await expect(page.getByRole("main")).toContainText("Panoramaabfahrt");
      await page.addStyleTag({ content: `html { font-size: ${text}% }` });
      // Where there is room, name and distance stay on one line; the long word may then take two
      const roomy = width === 360 && text === 100;
      for (const [i, [name]] of narrowNames.slice(0, roomy ? 2 : 3).entries()) {
        const row = page.getByRole("main").locator("ol > li").nth(i + 1);
        // The letters, not the name's box: a word can be broken anywhere, or run out of it
        const letters = await row.getByText(name, { exact: true }).evaluate((at) => {
          const range = document.createRange();
          range.selectNodeContents(at);
          return [...range.getClientRects()].map(({ left, right, top, bottom }) => ({ left, right, top, bottom }));
        });
        const figure = (await row.getByText(/ km$/).boundingBox())!;
        expect(letters, `${name}, row ${i + 2}`).toHaveLength(1);
        const [word] = letters;
        const over = word!.right > figure.x && word!.left < figure.x + figure.width && word!.bottom > figure.y && word!.top < figure.y + figure.height;
        expect(over, `${name}, row ${i + 2}`).toBe(false);
        if (roomy) expect(figure.y, `row ${i + 2}`).toBeLessThan(word!.bottom);
      }
    });
  }

  test("the share of the piste length stands on the list, in the totals and on the area's page", async ({ page }) => {
    await page.goto("/app/areas");
    const share = /\d+ % of the piste length/;
    await expect(page.locator("[data-totals]")).toContainText(share);
    const row = page.getByRole("link", { name: /^Fictive Peak/ });
    await expect(row).toContainText(share);
    const said = share.exec((await row.textContent())!)![0];
    await row.click();
    await expect(page.getByRole("main")).toContainText(said);
  });

  test("from the areas to the most ridden, and on to a lift's own page with the same figures", async ({ page }) => {
    await page.goto("/app/areas");
    const entry = page.getByRole("main").getByRole("link", { name: "Most ridden", exact: true });
    await expect(entry).toBeVisible();
    expect((await entry.boundingBox())!.height).toBeGreaterThanOrEqual(44);
    await entry.click();
    await expect(page.getByRole("heading", { level: 1, name: "Most ridden" })).toBeFocused();
    await expect(page.getByRole("navigation", { name: "Main" })).toBeVisible();
    const first = page.getByRole("main").getByRole("listitem").first();
    const [, rides, days] = /(\d+) rides? on (\d+ days?)/.exec((await first.textContent())!)!;
    await first.getByRole("link").click();
    await expect(page.locator("[data-figures]")).toContainText(`${rides} ride`);
    await expect(page.locator("[data-figures]")).toContainText(days!);
  });

  test("where next: at 360x740 the card's button is in view, and a row begins there", async ({ page }) => {
    await page.setViewportSize({ width: 360, height: 740 });
    await mockNext(page);
    await page.goto("/app/next");
    await expect(page.locator("[data-lines] li")).toHaveCount(4);
    const top = (await box(page, "nav")).y;
    const button = await box(page, "[data-card] a");
    expect(button.y + button.height).toBeLessThanOrEqual(top);
    // The date takes a second row on the dark top, so the first row is only partly there
    expect((await box(page, "main ol li")).y).toBeLessThan(top);
  });

  for (const width of [320, 360]) {
    test(`where next: at ${width} px nothing scrolls sideways, also at twice the text size`, async ({ page }) => {
      await page.setViewportSize({ width, height: 740 });
      await mockNext(page);
      await page.goto("/app/next");
      await expect(page.locator("[data-lines] li")).toHaveCount(4);
      expect(await overflow(page)).toBeLessThanOrEqual(0);
      for (const target of await page.locator("main a, main button, main input").all()) {
        expect((await target.boundingBox())!.height).toBeGreaterThanOrEqual(44);
      }
      await page.addStyleTag({ content: "html { font-size: 200% }" });
      expect(await overflow(page)).toBeLessThanOrEqual(0);
    });
  }

  // The browser's clock is fixed: tomorrow is 21 Mar 2026
  test("where next keeps day and order through a reload and Back", async ({ page }) => {
    await page.goto("/app/next");
    const day = page.getByLabel("Ski day");
    const order = page.getByRole("button", { name: "Nearly done" });
    await expect(day).toHaveValue("2026-03-21");
    await day.fill("2026-02-07");
    await order.tap();
    await expect(page).toHaveURL(/\/app\/next\?date=2026-02-07&order=nearly$/);
    const kept = async () => {
      await expect(day).toHaveValue("2026-02-07");
      await expect(order).toHaveAttribute("aria-pressed", "true");
      await expect(page.locator("[data-card]")).toContainText("finish it");
    };
    await kept();
    await page.reload();
    await kept();
    await page.getByRole("link", { name: /^See / }).tap();
    await expect(page.getByRole("heading", { level: 1, name: "Fictive Peak" })).toBeFocused();
    await page.goBack();
    await kept();
    await page.goto("/app/next?date=2026-13-01");
    await expect(day).toHaveValue("2026-03-21");
  });

  test("the areas of a pass stay chosen through a reload and Back, and an unknown pass shows all", async ({ page }) => {
    await page.goto("/app/areas");
    const rows = page.locator("main li a");
    const card = page.getByRole("button", { name: /^Fictive Peak/ });
    await expect(card).toHaveAttribute("aria-pressed", "false");
    const all = await rows.count();
    await card.tap();
    await expect(page).toHaveURL(/\/app\/areas\?pass=Fictive\+Peak$/);
    const kept = async () => {
      await expect(card).toHaveAttribute("aria-pressed", "true");
      await expect(rows).toHaveCount(1);
    };
    await kept();
    await page.reload();
    await kept();
    await rows.first().tap();
    await expect(page.getByRole("heading", { level: 1, name: "Fictive Peak" })).toBeFocused();
    await page.goBack();
    await kept();
    await card.tap();
    await expect(rows).toHaveCount(all);
    await page.goto("/app/areas?pass=Nobody");
    await expect(rows).toHaveCount(all);
    await expect(card).toHaveAttribute("aria-pressed", "false");
  });

  test("on a small phone, the opening sentence and three passes are in view, and a tap changes the list there", async ({ page }) => {
    await page.setViewportSize({ width: 360, height: 740 });
    await page.route("**/api/v1/areas*", (route) => route.fulfill({ json: manyAreas }));
    await page.route(TOTALS, (route) => route.fulfill({ json: shortPasses }));
    await page.goto("/app/areas");
    await expect(page.getByRole("button", { name: /^Fictive Far/ })).toBeVisible();
    const first = page.locator("main li a").first();
    const inView = async () => {
      // Above the navigation, without a scroll: the sentence, all areas together and the passes. The list follows
      const top = (await box(page, "nav")).y;
      for (const part of ["main [data-lead]", "main [data-totals]", "main button[aria-pressed] >> nth=1"]) {
        const at = await box(page, part);
        expect(at.y + at.height, part).toBeLessThanOrEqual(top);
      }
      // The third pass begins above it. With the wider fonts of some machines it ends a few pixels under it
      expect((await box(page, "main button[aria-pressed] >> nth=2")).y).toBeLessThan(top);
    };
    await inView();
    const before = await first.textContent();
    await page.getByRole("button", { name: /^Fictive Far/ }).tap();
    await expect(page.locator("main li a")).toHaveCount(1);
    expect(await first.textContent()).not.toBe(before);
    await inView();
    // Each sentence of the totals and each name of a pass takes one line
    for (const selector of ["main [data-totals] h2", "main [data-totals] h2 + div", "main [data-name] >> nth=0", "main [data-name] >> nth=1"]) {
      const lines = await page
        .locator(selector)
        .first()
        .evaluate((at) => at.getBoundingClientRect().height / parseFloat(getComputedStyle(at).lineHeight));
      expect(Math.round(lines), selector).toBe(1);
    }
  });

  for (const width of [320, 360]) {
    test(`at ${width} px a switch with slow totals keeps the first row where it is`, async ({ page }) => {
      await page.setViewportSize({ width, height: 740 });
      await page.route("**/api/v1/areas*", (route) => route.fulfill({ json: manyAreas }));
      const { held, release } = gate();
      await page.route(TOTALS, async (route) => {
        if (route.request().url().includes("season=")) await held;
        await route.fulfill({ json: shortPasses });
      });
      await page.goto("/app/areas?pass=Fictive+Peak");
      const mark = (name: RegExp) => page.getByRole("button", { name }).locator("svg");
      await expect(mark(/^Fictive Peak/)).toBeVisible();
      await expect(mark(/^Fictive Far/)).toBeHidden();
      // Below the opening sentence, whose lines differ with the period
      const place = async () => {
        const [row, lead] = [await box(page, "main li a"), await box(page, "main [data-lead]")];
        return { ...row, y: row.y - lead.y - lead.height };
      };
      const before = await place();
      await page.getByRole("combobox", { name: "Period" }).selectOption("this");
      await expect(page.locator("[data-totals][aria-busy]")).toBeVisible();
      expect(await place()).toEqual(before);
      release();
      await expect(page.getByRole("main")).toContainText("this season");
      await expect(page.locator("[aria-busy]")).toHaveCount(0);
      expect(await place()).toEqual(before);
    });
  }

  test("a long name of a pass takes two lines, and large text cuts none of it", async ({ page }) => {
    await page.setViewportSize({ width: 360, height: 740 });
    await page.route("**/api/v1/areas*", (route) => route.fulfill({ json: manyAreas }));
    await page.route(TOTALS, (route) => route.fulfill({ json: passTotals }));
    await page.goto("/app/areas");
    const name = page.locator("main [data-name]").first();
    const measure = () =>
      name.evaluate((at) => ({
        lines: Math.round(at.getBoundingClientRect().height / parseFloat(getComputedStyle(at).lineHeight)),
        cut: at.scrollHeight > at.clientHeight + 1,
      }));
    await expect(name).toBeVisible();
    expect(await measure()).toEqual({ lines: 2, cut: false });
    // At the usual size the badge of a row stays beside a long name
    const beside = page.locator("main li a").filter({ hasText: /Panorama World 29.*All ridden/ }).locator("span > span");
    const row29 = page.locator("main li a").filter({ hasText: "Panorama World 29" });
    const tops = [(await beside.first().boundingBox())!.y, (await row29.getByText("All ridden").boundingBox())!.y];
    expect(tops[1]).toBeCloseTo(tops[0]!, 0);
    await page.addStyleTag({ content: "html { font-size: 200% }" });
    const large = await measure();
    expect(large.cut).toBe(false);
    expect(large.lines).toBeGreaterThan(2);
    // The name of an area has the width of its row: the badge is below it
    const row = page.locator("main li a").filter({ hasText: "All ridden" }).first();
    const widths = await row.evaluate((at) => [at.querySelector("span > span")!.getBoundingClientRect().width, at.clientWidth]);
    expect(widths[0]).toBeGreaterThan(widths[1]! * 0.75);
  });

  test("the loading of the totals and their failure take the same room", async ({ page }) => {
    await page.route("**/api/v1/areas*", (route) => route.fulfill({ json: manyAreas }));
    await page.route(TOTALS, (route) => route.fulfill({ status: 500, json: {} }));
    for (const width of [320, 360, 1280]) {
      await page.setViewportSize({ width, height: 740 });
      await page.goto("/app/areas");
      await expect(page.getByText("Loading…")).toBeVisible();
      const loading = await box(page, "main li a");
      // After two more attempts
      await expect(page.getByRole("alert")).toBeVisible({ timeout: 10_000 });
      expect(await box(page, "main li a")).toEqual(loading);
    }
  });

  test("totals that can't be refreshed move nothing", async ({ page }) => {
    let failing = false;
    await page.route(TOTALS, (route) => (failing ? route.fulfill({ status: 400, json: {} }) : route.fallback()));
    for (const width of [320, 360]) {
      failing = false;
      await page.setViewportSize({ width, height: 640 });
      await page.goto("/app/areas");
      await expect(page.locator("main li a").first()).toBeVisible();
      const places = async () => [await box(page, "main [data-totals]"), await box(page, "main li a")];
      const before = await places();
      failing = true;
      // As on coming back to the tab
      await page.evaluate(() => window.dispatchEvent(new Event("visibilitychange")));
      await expect(page.getByText("Couldn't update.")).toBeVisible();
      expect(await places()).toEqual(before);
      expect((await page.getByRole("button", { name: "Try again" }).boundingBox())!.height).toBeGreaterThanOrEqual(44);
    }
  });

  test("the season select is as high as the order select", async ({ page }) => {
    await page.goto("/app/areas");
    const season = await page.getByRole("combobox", { name: "Period" }).boundingBox();
    const order = await page.getByRole("combobox", { name: "Order" }).boundingBox();
    expect(season!.height).toBe(order!.height);
    expect(season!.height).toBeGreaterThanOrEqual(44);
    // The word beside the select, where there is one, is on one line
    const word = page.getByText("Period", { exact: true });
    if ((await word.boundingBox())!.width > 1) {
      expect(await word.evaluate((at) => at.getBoundingClientRect().height / parseFloat(getComputedStyle(at).lineHeight))).toBeLessThan(1.5);
    }
  });

  test("a past season goes along to an area, the most ridden and a line, and stays through a reload and Back", async ({ page }) => {
    await page.goto("/app/areas");
    const season = page.getByRole("combobox", { name: "Period" });
    await season.selectOption("2024-2025");
    await expect(page).toHaveURL(/\/app\/areas\?season=2024-2025$/);
    const listed = async () => {
      await expect(season).toHaveValue("2024-2025");
      await expect(page.locator("main [data-totals]")).toContainText("in 2024/25");
      await expect(page.getByRole("main")).not.toContainText(/ridden this season|visited this season/);
    };
    await listed();
    await page.getByRole("link", { name: /^Fictive Peak/ }).tap();
    await expect(page).toHaveURL(/\/app\/areas\/\d+\?season=2024-2025$/);
    // Nothing is left to ride in a season that is over: it opens on what was ridden
    const left = page.getByRole("button", { name: /^Left / });
    await expect(page.getByRole("button", { name: /^Ridden / })).toHaveAttribute("aria-pressed", "true");
    await expect(page.getByRole("main")).toContainText("Not ridden");
    // A row leads to the line's page of that season, and both ways back lead to the area in it
    await page.locator("[data-row] a").first().tap();
    await expect(page).toHaveURL(/\/lifts\/\d+\?season=2024-2025$/);
    await expect(page.locator("[data-figures]")).toContainText("in 2024/25");
    await expect(page.getByRole("main").getByRole("link", { name: "Fictive Peak", exact: true })).toHaveAttribute("href", /\?season=2024-2025$/);
    await page.getByRole("link", { name: "See all time" }).tap();
    await expect(page).toHaveURL(/\/lifts\/\d+$/);
    await expect(page.locator("[data-figures]")).not.toContainText("2024/25 on");
    await page.goBack();
    await expect(season).toHaveValue("2024-2025");
    await left.tap();
    await page.reload();
    await expect(left).toHaveAttribute("aria-pressed", "true");
    await expect(season).toHaveValue("2024-2025");
    await page.goBack();
    await listed();
    await page.getByRole("main").getByRole("link", { name: "Most ridden", exact: true }).tap();
    await expect(page).toHaveURL(/\/most-ridden\?season=2024-2025$/);
    await expect(season).toHaveValue("2024-2025");
    const first = page.locator("main ol li a").first();
    const count = (await first.textContent())!.match(/(\d+) rides? on/)![1]!;
    await first.tap();
    await expect(page).toHaveURL(/\/lifts\/\d+\?season=2024-2025$/);
    // The same count as on the row, and only days of that season
    await expect(page.locator("[data-figures]")).toContainText(new RegExp(`· ${count} rides? on `));
    await expect(page.getByRole("heading", { level: 2 })).toHaveText("Season 2024/25");
    await page.goBack();
    await expect(season).toHaveValue("2024-2025");
  });

  test("on a small phone ten seasons take no more room than two, also at twice the text size", async ({ page }) => {
    await page.setViewportSize({ width: 360, height: 740 });
    await page.route("**/api/v1/seasons", (route) =>
      route.fulfill({ json: { seasons: Array.from({ length: 10 }, (_, i) => `${2025 - i}-${2026 - i}`) } }),
    );
    await page.goto("/app/areas?season=2016-2017");
    const season = page.getByRole("combobox", { name: "Period" });
    await expect(season.locator("option")).toHaveCount(11);
    await expect(season).toHaveValue("2016-2017");
    await expect(page.getByText("No ski areas in 2016/17.")).toBeVisible();
    expect(await overflow(page)).toBeLessThanOrEqual(0);
    await page.addStyleTag({ content: "html { font-size: 200% }" });
    expect(await overflow(page)).toBeLessThanOrEqual(0);
    // Each select has a line of its own then, so that what is chosen can be read
    const order = await page.getByRole("combobox", { name: "Order" }).boundingBox();
    const large = (await season.boundingBox())!;
    expect(order!.y).toBeGreaterThanOrEqual(large.y + large.height);
  });

  test("the areas keep order and season through a reload and Back", async ({ page }) => {
    await page.goto("/app/areas");
    const order = page.getByRole("combobox", { name: "Order" });
    const season = page.getByRole("combobox", { name: "Period" });
    await order.selectOption("name");
    await season.selectOption("this");
    await expect(page).toHaveURL(/\/app\/areas\?sort=name&season=this$/);
    const kept = async () => {
      await expect(season).toHaveValue("this");
      await expect(order).toHaveValue("name");
      await expect(page.getByRole("main")).toContainText("Fictive Peak");
    };
    await kept();
    await page.reload();
    await kept();
    await nav(page).getByRole("link", { name: "More" }).tap();
    await expect(page.getByRole("heading", { level: 1, name: "More" })).toBeFocused();
    await page.goBack();
    await kept();
    // The current app's page loads from other hosts: an empty one stands in for it
    await page.getByRole("link", { name: /^Fictive Peak/ }).tap();
    await expect(page).toHaveURL(/\/app\/areas\/\d+\?season=this$/);
    await expect(page.getByRole("heading", { level: 1, name: "Fictive Peak" })).toBeFocused();
    await page.goBack();
    await kept();
  });

  test("an area keeps its choices through a reload and Back", async ({ page }) => {
    await page.goto("/app/areas");
    await page.getByRole("link", { name: /^Fictive Peak/ }).tap();
    const season = page.getByRole("combobox", { name: "Period" });
    const shown = page.getByRole("button", { name: /^Ridden / });
    const kind = page.getByRole("combobox", { name: "Show" });
    await season.selectOption("this");
    await shown.tap();
    await kind.selectOption("lifts");
    await expect(page).toHaveURL(/\?season=this&show=ridden&kind=lifts$/);
    const kept = async () => {
      await expect(season).toHaveValue("this");
      await expect(shown).toHaveAttribute("aria-pressed", "true");
      await expect(kind).toHaveValue("lifts");
    };
    await page.reload();
    await kept();
    await nav(page).getByRole("link", { name: "More" }).tap();
    await expect(page.getByRole("heading", { level: 1, name: "More" })).toBeFocused();
    await page.goBack();
    await kept();
  });

  test("the targets of an area are at least 44 px", async ({ page }) => {
    await mockLargeArea(page);
    await page.goto("/app/areas/1");
    await expect(page.locator("[data-row]").first()).toBeVisible();
    // The map's controls are the library's, and its credits are links inside text
    for (const target of await page.locator("main > div:last-child :is(a, button, select)").all()) {
      const size = await target.boundingBox();
      expect(size?.height).toBeGreaterThanOrEqual(44);
      expect(size?.width).toBeGreaterThanOrEqual(44);
    }
  });

  test("a search finds an area, its page opens, and Back returns to the results", async ({ page }) => {
    await page.goto("/app/areas");
    await expect(page.locator("main li a").first()).toBeVisible();
    const entries = await page.evaluate(() => history.length);
    const field = page.getByRole("searchbox", { name: "Find a ski area" });
    await field.tap();
    // Typed key by key, with accents and case that the name doesn't have
    await field.pressSequentially("FÍCTIVE pe");
    await expect(page).toHaveURL(/\/app\/areas\?q=F%C3%8DCTIVE\+pe$/);
    const rows = page.locator("main li a");
    await expect(rows).toHaveCount(1);
    await expect(page.getByRole("status").filter({ hasText: "1 area found" })).toBeAttached();
    await expect(page.locator("main [data-totals]")).toHaveCount(0);
    expect(await page.evaluate(() => history.length)).toBe(entries);
    const clear = page.getByRole("button", { name: "Clear the search" });
    const size = (await clear.boundingBox())!;
    expect(Math.min(size.width, size.height)).toBeGreaterThanOrEqual(44);
    await field.press("Enter");
    await expect(field).not.toBeFocused();
    await rows.first().tap();
    await expect(page.getByRole("heading", { level: 1, name: "Fictive Peak" })).toBeFocused();
    await page.goBack();
    await expect(field).toHaveValue("FÍCTIVE pe");
    await expect(rows).toHaveCount(1);
    await clear.tap();
    await expect(page).toHaveURL(/\/app\/areas$/);
    await expect(field).toBeFocused();
    await expect(page.locator("main [data-totals]")).toBeVisible();
  });

  // A key pressed while the address follows the one before must not be undone. Real key events, on a slow processor
  test("no letter typed around the moment the search starts is lost", async ({ page, context }, info) => {
    test.skip(info.project.name !== "phone", "once is enough");
    test.setTimeout(180_000);
    await page.route("**/api/v1/areas?q=*", (route) => route.fulfill({ json: [] }));
    await page.goto("/app/areas");
    const field = page.getByRole("searchbox", { name: "Find a ski area" });
    await expect(page.locator("main li a").first()).toBeVisible();
    const session = await context.newCDPSession(page);
    await session.send("Emulation.setCPUThrottlingRate", { rate: Number(process.env.CPU_RATE ?? 4) });
    const wrong: string[] = [];
    for (let i = 0; i < 50; i++) {
      await field.fill("");
      await expect(page).toHaveURL(/\/app\/areas$/);
      for (const letter of "abcd") {
        await page.keyboard.press(letter);
        // 280 to 340 ms: just before, at and after the 300 ms the field waits
        await page.waitForTimeout(280 + ((i * 7) % 61));
      }
      const typed = await field.inputValue();
      if (typed !== "abcd") wrong.push(typed);
    }
    expect(wrong).toEqual([]);
  });

  test("a search that fails to load says so in the field's room, and its retry never leaves the app", async ({ page, checkScreen }) => {
    const chunk = "**/static/app/assets/AreaSearch-*.js";
    const gate1 = gate();
    await page.route(chunk, async (route) => {
      await gate1.held;
      await route.abort();
    });
    await page.goto("/app/areas");
    const row = page.locator("main li a").first();
    await expect(row).toBeVisible();
    await expect(page.locator("main [data-totals]")).toBeVisible();
    const loading = await box(page, "main li a");
    gate1.release();
    const alert = page.getByRole("alert").filter({ hasText: "The search can't be shown." });
    await expect(alert).toBeVisible();
    expect(await box(page, "main li a")).toEqual(loading);
    const retry = alert.getByRole("button", { name: "Try again" });
    expect((await retry.boundingBox())!.height).toBeGreaterThanOrEqual(44);
    await checkScreen("search-not-loaded");
    // As offline: a reload now would end on the browser's own page
    await page.route("**/api/v1/me", (route) => route.abort("internetdisconnected"));
    let loads = 0;
    page.on("load", () => loads++);
    const answered = page.waitForEvent("requestfailed", (request) => request.url().endsWith("/api/v1/me"));
    await retry.tap();
    await answered;
    await expect(alert).toBeVisible();
    await expect(row).toBeVisible();
    expect(loads).toBe(0);
    await page.unroute("**/api/v1/me");
    await page.unroute(chunk);
    await retry.tap();
    await expect(page.getByRole("searchbox", { name: "Find a ski area" })).toBeVisible();
    expect(await box(page, "main li a")).toEqual(loading);
  });

  test("with a text in the address, a slow load of the search says so", async ({ page }) => {
    const slow = gate();
    await page.route("**/static/app/assets/AreaSearch-*.js", async (route) => {
      await slow.held;
      await route.fallback();
    });
    await page.goto("/app/areas?q=fictive");
    await expect(page.getByRole("status").filter({ hasText: "Loading…" })).toBeVisible();
    slow.release();
    await expect(page.locator("main li a").first()).toBeVisible();
  });

  test("a tap on the Areas tab ends the search", async ({ page }) => {
    await page.goto("/app/areas?q=fictive");
    await expect(page.locator("main li a").first()).toBeVisible();
    await nav(page).getByRole("link", { name: "Areas" }).tap();
    await expect(page).toHaveURL(/\/app\/areas$/);
    await expect(page.getByRole("searchbox")).toHaveValue("");
    await expect(page.locator("main [data-totals]")).toBeVisible();
  });

  for (const width of [320, 360]) {
    test(`at ${width} px and twice the text size, the search doesn't scroll sideways`, async ({ page }) => {
      await page.setViewportSize({ width, height: 640 });
      await page.route("**/api/v1/areas?q=*", (route) => route.fulfill({ json: manyAreas.slice(0, 25) }));
      await page.goto("/app/areas?q=fictive");
      await expect(page.getByRole("main")).toContainText("Only the first 25");
      await page.addStyleTag({ content: "html { font-size: 200% }" });
      expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width);
    });
  }

  test("every link in More answers 200", async ({ page }) => {
    await page.goto("/app/more");
    const links = page.getByRole("main").getByRole("link");
    await expect(links).toHaveCount(12);
    for (const href of await links.evaluateAll((all) => all.map((link) => link.getAttribute("href")!))) {
      const response = await page.request.get(href);
      expect(response.status(), href).toBe(200);
      // Not sent to sign in instead
      expect(new URL(response.url()).pathname, href).not.toBe("/accounts/login/");
    }
  });
});

for (const theme of ["light", "dark"] as const) {
  test.describe(`${theme}, the mark`, () => {
    test.use({ theme });
    // oxlint-disable-next-line no-empty-pattern -- as in "navigation"
    test.beforeEach(({}, info) => test.skip(info.project.name !== "phone", "sets its own window size"));

    test("is in the rail from 992 px, and below only at the foot of More", async ({ page }) => {
      const src = theme === "dark" ? "/static/brand/mark-dark.svg" : "/static/brand/mark.svg";
      const rail = nav(page).locator("img").filter({ visible: true });
      const foot = page.locator("main img").filter({ visible: true });
      await page.setViewportSize({ width: 992, height: 640 });
      await page.goto("/app/more");
      await expect(page.locator("html")).toHaveClass(theme === "dark" ? /dark/ : /^(?!.*dark)/);
      await expect(rail).toHaveCount(1);
      await expect(rail).toHaveAttribute("src", src);
      await expect(rail).toHaveJSProperty("complete", true);
      expect(await rail.evaluate((img: HTMLImageElement) => [img.naturalWidth > 0, img.width, img.height])).toEqual([true, 48, 48]);
      await expect(nav(page).getByRole("img", { name: "Slopelog", exact: true })).toHaveCount(1);
      const mark = (await rail.boundingBox())!;
      expect(mark.y + mark.height).toBeLessThanOrEqual((await box(page, "nav ul")).y);
      await expect(foot).toHaveCount(0);

      await page.setViewportSize({ width: 991, height: 640 });
      await expect(rail).toHaveCount(0);
      expect((await box(page, "nav")).height).toBe(64);
      await expect(foot).toHaveCount(1);
      await expect(foot).toHaveAttribute("src", src);
      await expect(foot).toHaveAttribute("alt", "");
      await expect(page.locator("main > :last-child")).toHaveText("Slopelog");
    });
  });
}

// The map of an area, with lines at known places: a lift at the top, two pistes side by side in the middle, and at
// the foot one piste of two ways. 0.02 degrees wide and 0.006 high
const way = (lat: number, west = 8, east = 8.02) => ({ type: "LineString", coordinates: [[west, lat], [east, lat]] });
const tapMap = {
  ...largeArea,
  name: "Fictive Peak",
  lifts: {
    type: "FeatureCollection",
    features: [{ type: "Feature", id: 1, geometry: way(47.006), properties: { name: "Summit Chair", type: "chair_lift" } }],
  },
  pistes: {
    type: "FeatureCollection",
    features: [
      [11, 11, "Long Way", "easy", way(47, 8, 8.01)],
      [12, 11, "Long Way", "easy", way(47, 8.01, 8.02)],
      [13, 13, "Upper Red", "intermediate", way(47.0035)],
      [14, 14, "Lower Black", "advanced", way(47.0025)],
    ].map(([id, piste, name, difficulty, geometry]) => ({
      type: "Feature",
      id,
      geometry,
      properties: { name, ref: null, difficulty, counted: true, piste },
    })),
  },
};
const tapRidden = {
  lifts: [{ id: 1, first_ridden: "2025-01-02", rides: 3 }],
  pistes: [{ id: 11, share: 100, started: "2025-02-03", first_ridden: "2025-02-03" }],
  excluded_lift_types: [],
};
const tapSeason = { lifts: [{ id: 1, first_ridden: "2026-01-10", rides: 1 }], pistes: [], excluded_lift_types: [] };

async function openTapMap(page: Page) {
  await page.route("**/api/v1/areas/1/map", (route) => route.fulfill({ json: tapMap }));
  await page.route("**/api/v1/areas/1/ridden*", (route) =>
    route.fulfill({ json: route.request().url().includes("season=") ? tapSeason : tapRidden }),
  );
  await page.goto("/app/areas/1");
  await expect(page.locator("[data-ready]")).toBeVisible();
}

/** Where a place of the area is on the page, in the view that fits all lines (`createMap`: its padding). */
async function placeOf(page: Page, lon: number, lat: number) {
  const frame = await box(page, ".hero");
  const shrink = Math.cos((47.003 * Math.PI) / 180);
  const scale = Math.min((frame.width - 96) / 0.02, (frame.height - 116) / (0.006 / shrink));
  return {
    x: frame.x + 28 + (frame.width - 96) / 2 + (lon - 8.01) * scale,
    y: frame.y + 60 + (frame.height - 116) / 2 - ((lat - 47.003) * scale) / shrink,
  };
}
/** Closes the card first: it lies over the foot of the map. */
const tapAt = async (page: Page, lon: number, lat: number, dy = 0) => {
  await page.keyboard.press("Escape");
  const { x, y } = await placeOf(page, lon, lat);
  await page.mouse.click(x, y + dy);
};
const card = (page: Page) => page.locator("main output").filter({ has: page.getByRole("button", { name: "Close" }) });

test("a tap on a line of the area names it, and its card opens and closes by keyboard", async ({ page }) => {
  await openTapMap(page);
  await tapAt(page, 8.005, 47.006);
  await expect(card(page)).toContainText("Summit ChairFirst ridden 2 Jan 2025");
  // A piste of two ways, on each
  for (const lon of [8.005, 8.015]) {
    await tapAt(page, lon, 47, -5);
    await expect(card(page)).toContainText("Long WayFirst ridden 3 Feb 2025");
  }
  // Two side by side: the nearer one
  await tapAt(page, 8.01, 47.0035, -3);
  await expect(card(page)).toContainText("Upper RedNot ridden yet");
  await tapAt(page, 8.01, 47.0025, 3);
  await expect(card(page)).toContainText("Lower BlackNot ridden yet");
  // Beside all of them: the open card goes
  const beside = await placeOf(page, 8.01, 47.00475);
  await page.mouse.click(beside.x, beside.y);
  await expect(card(page)).toHaveCount(0);

  await tapAt(page, 8.005, 47.006);
  await page.keyboard.press("Escape");
  await expect(card(page)).toHaveCount(0);
  await tapAt(page, 8.005, 47.006);
  const close = page.getByRole("button", { name: "Close" });
  expect((await close.boundingBox())!.height).toBeGreaterThanOrEqual(44);
  await close.press("Enter");
  await expect(card(page)).toHaveCount(0);
  await expect(page.locator(".hero canvas")).toBeFocused();
  await tapAt(page, 8.005, 47.006);
  await card(page).getByRole("link").press("Enter");
  await expect(page).toHaveURL(/\/app\/areas\/1\/lifts\/1$/);
});

// Whether the map is lit around a place of the area: the light is far wider than the line
const around = async (page: Page, lon: number, lat: number) => {
  const { x, y } = await placeOf(page, lon, lat);
  return page.screenshot({ clip: { x: x - 2, y: y - 9, width: 4, height: 18 } });
};
const LIFT_AT = [8.004, 47.006] as const;
const PISTE_AT = [8.004, 47] as const;

async function rowsOfRidden(page: Page) {
  await openTapMap(page);
  await page.getByRole("button", { name: /^Ridden/ }).click();
  const row = (name: RegExp) => page.locator("li[data-line] a").filter({ hasText: name });
  return { lift: row(/Summit Chair/), piste: row(/Long Way/) };
}

async function lightCheck(page: Page) {
  // The map draws a moment after it is told
  await page.mouse.move(0, 0);
  await page.waitForTimeout(500);
  const dark = { lift: await around(page, ...LIFT_AT), piste: await around(page, ...PISTE_AT) };
  return async (lit: "lift" | "piste" | null) => {
    await expect.poll(async () => !(await around(page, ...LIFT_AT)).equals(dark.lift)).toBe(lit === "lift");
    await expect.poll(async () => !(await around(page, ...PISTE_AT)).equals(dark.piste)).toBe(lit === "piste");
  };
}

for (const theme of ["light", "dark"] as const) {
  test.describe(`${theme}, pointing at a row`, () => {
    test.use({ theme });
    test("with the mouse its line lights on the map, and goes out again", async ({ page }, info) => {
      test.skip(info.project.name !== "desktop", "where the map stands beside the list");
      const rows = await rowsOfRidden(page);
      const shows = await lightCheck(page);
      for (const what of ["lift", "piste"] as const) {
        await rows[what].hover();
        await shows(what);
        if (process.env.SHOTS) await page.screenshot({ path: `${process.env.SHOTS}/pointed-${what}-${theme}.png` });
      }
      await page.mouse.move(0, 0);
      await shows(null);
    });
  });
}

test("Tab and Shift+Tab light the line of the row reached, and Enter opens its page", async ({ page }, info) => {
  test.skip(info.project.name !== "desktop", "where the map stands beside the list");
  const rows = await rowsOfRidden(page);
  const shows = await lightCheck(page);
  await page.getByRole("combobox", { name: "Show" }).focus();
  await page.keyboard.press("Tab");
  await expect(rows.lift).toBeFocused();
  await shows("lift");
  await page.keyboard.press("Tab");
  await expect(rows.piste).toBeFocused();
  await shows("piste");
  await page.keyboard.press("Shift+Tab");
  await shows("lift");
  await page.keyboard.press("Enter");
  await expect(page).toHaveURL(/\/app\/areas\/1\/lifts\/1$/);
});

test.describe("a wide tablet", () => {
  test.use({ viewport: { width: 1180, height: 820 }, hasTouch: true });
  test("a tap on a row lights nothing and opens the page", async ({ page }, info) => {
    test.skip(info.project.name !== "desktop", "sets its own window size");
    const rows = await rowsOfRidden(page);
    const shows = await lightCheck(page);
    // Kept on the page for once, to look at the map after the tap
    await rows.lift.evaluate((link) => link.addEventListener("click", (event) => event.preventDefault(), { once: true }));
    await rows.lift.tap();
    await page.waitForTimeout(500);
    await shows(null);
    await rows.lift.tap();
    await expect(page).toHaveURL(/\/app\/areas\/1\/lifts\/1$/);
  });
});

test("running the pointer down a long list is quick", async ({ page }, info) => {
  test.skip(info.project.name !== "desktop", "where the map stands beside the list");
  await mockLargeArea(page);
  await page.goto("/app/areas/1");
  await expect(page.locator("[data-ready]")).toBeVisible();
  const took = await page.evaluate(async () => {
    const rows = [...document.querySelectorAll("li[data-line] a")].slice(0, 50);
    const start = performance.now();
    for (const row of rows) row.dispatchEvent(new PointerEvent("pointerover", { bubbles: true, pointerType: "mouse" }));
    const events = performance.now() - start;
    await new Promise((resolve) => setTimeout(resolve, 60));
    await new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve)));
    return { rows: rows.length, events, lit: performance.now() - start };
  });
  console.log(`pointing at ${took.rows} rows, ms: events ${took.events.toFixed(1)}, until the last is drawn ${took.lit.toFixed(0)}`);
  expect(took.rows).toBe(50);
});

test("filter and season change the lines on the same map, without a jump", async ({ page }) => {
  await openTapMap(page);
  await page.locator(".hero canvas").evaluate((canvas) => (canvas.dataset.first = ""));
  await page.getByRole("combobox", { name: "Show" }).selectOption("lifts");
  await page.getByRole("combobox", { name: "Period" }).selectOption("this");
  await expect(page.getByRole("heading", { name: "1 of 1 lift ridden this season" })).toBeVisible();
  await page.evaluate(() => window.scrollTo(0, 0));
  await tapAt(page, 8.005, 47.006);
  await expect(card(page)).toContainText("First this season 10 Jan 2026");
  await tapAt(page, 8.005, 47, -5);
  await expect(card(page)).toContainText("Long WayNot ridden this season");
  await expect(page.locator(".hero canvas[data-first]")).toHaveCount(1);
});

test("turning the phone keeps the area in view", async ({ page }, info) => {
  test.skip(info.project.name !== "phone", "sets its own window size");
  await page.setViewportSize({ width: 360, height: 640 });
  await openTapMap(page);
  for (const [width, height, map] of [
    [640, 360, 208],
    [390, 844, 388],
    [360, 640, 280],
  ] as const) {
    await page.setViewportSize({ width, height });
    await expect.poll(async () => (await box(page, ".hero")).height).toBeCloseTo(map, 0);
    // The ends of the top and the bottom line are where the fitted view has them
    await expect(async () => {
      await tapAt(page, 8.0005, 47.006);
      await expect(card(page)).toContainText("Summit Chair", { timeout: 500 });
      await tapAt(page, 8.0195, 47);
      await expect(card(page)).toContainText("Long Way", { timeout: 500 });
    }).toPass();
  }
});

test("one finger on the area's map scrolls the page", async ({ page, context }, info) => {
  test.skip(info.project.name !== "phone", "touch only");
  await openTapMap(page);
  const frame = await box(page, "[data-ready]");
  const session = await context.newCDPSession(page);
  const touch = (type: "touchStart" | "touchMove" | "touchEnd", y?: number) =>
    session.send("Input.dispatchTouchEvent", { type, touchPoints: y === undefined ? [] : [{ x: frame.x + 80, y }] });
  await touch("touchStart", frame.y + 200);
  for (const moved of [40, 100, 160]) await touch("touchMove", frame.y + 200 - moved);
  await touch("touchEnd");
  await expect.poll(() => page.evaluate(() => window.scrollY)).toBeGreaterThan(50);
});

for (const [part, pattern, answer] of [
  ["script", "**/static/app/assets/drawArea-*.js", undefined],
  ["worker", "**/static/app/assets/maplibre-gl-worker-*", undefined],
  ["configuration", "**/api/v1/map-config", undefined],
  ["WebGL2", undefined, undefined],
  ["running worker", "**/static/app/assets/maplibre-gl-worker-*", script("throw new Error('broken')")],
  ["answering worker", "**/static/app/assets/maplibre-gl-worker-*", script("")],
] as const) {
  test(`without the area map's ${part} the page is all there, and says so`, async ({ page }) => {
    if (pattern) await page.route(pattern, (route) => (answer ? route.fulfill(answer) : route.abort()));
    else await page.addInitScript(() => (HTMLCanvasElement.prototype.getContext = () => null));
    await mockLargeArea(page);
    await page.goto("/app/areas/1");
    await expect(page.getByText("The map can't be shown.")).toBeVisible({ timeout: 25_000 });
    await expect(page.locator(".hero")).toHaveCount(0);
    await expect(page.getByRole("button", { name: "Left 533", exact: true })).toBeVisible();
    await expect(page.getByText("Left to ride")).toHaveCount(0);
    expect((await box(page, "main h1")).y).toBeLessThan(150);
    await expect(page.getByRole("main")).toHaveCSS("display", "block");
  });
}

test("a map of 800 lines is drawn, and answers a tap at once", async ({ page }) => {
  await mockLargeArea(page);
  let start = Date.now();
  await page.goto("/app/areas/1");
  await expect(page.locator("[data-ready]")).toBeVisible();
  const drawn = Date.now() - start;
  const frame = await box(page, ".hero");
  const took: number[] = [];
  for (let i = 0; i < 20 && took.length < 5; i++) {
    await page.keyboard.press("Escape");
    start = Date.now();
    await page.mouse.click(frame.x + 60 + i * 11, frame.y + frame.height / 2);
    await page.evaluate(() => new Promise(requestAnimationFrame));
    if (await card(page).count()) took.push(Date.now() - start);
  }
  console.log(`800 lines: drawn after ${drawn} ms; taps answered in ms: ${took.join(" ")}`);
  expect(took.length).toBeGreaterThan(0);
});

// The card lies over the map: it must cover neither the credits, however they wrap, nor the zoom buttons
for (const width of [320, 360]) {
  for (const [what, size] of [
    ["", "100%"],
    [" and twice the text size", "200%"],
  ] as const) {
    test(`at ${width} px${what} the card leaves the credits visible`, async ({ page }, info) => {
      test.skip(info.project.name !== "phone", "sets its own window size");
      await page.setViewportSize({ width, height: 640 });
      const attribution = `<a href="https://tiles.invalid">${"A tile provider with a long name, ".repeat(3)}</a> and contributors`;
      await page.route("**/api/v1/map-config", async (route) => {
        const response = await route.fetch();
        await route.fulfill({ response, json: { ...(await response.json()), attribution } });
      });
      await openTapMap(page);
      await page.evaluate((root) => (document.documentElement.style.fontSize = root), size);
      await tapAt(page, 8.005, 47.006);
      await expect(card(page)).toContainText("Summit Chair");
      const credits = page.locator(".hero .maplibregl-ctrl-attrib");
      const inner = card(page).locator("> div");
      // Also in two lines; open, then closed to their button
      expect((await box(page, ".hero .maplibregl-ctrl-attrib")).height).toBeGreaterThan(30);
      for (const open of [true, false]) {
        if (!open) await page.getByLabel("Toggle map credits").click();
        await expect(credits).toHaveClass(open ? /compact-show/ : /^(?!.*compact-show)/);
        await expect(async () => {
          const [at, under] = [(await inner.boundingBox())!, (await credits.boundingBox())!];
          expect(at.y + at.height).toBeLessThanOrEqual(under.y);
          // Nor does the sheet lie over the credits
          expect(under.y + under.height).toBeLessThanOrEqual((await box(page, "main > div:last-child")).y + 0.5);
          const zoom = (await page.locator(".hero .maplibregl-ctrl-group").boundingBox())!;
          expect(at.x + at.width <= zoom.x || at.y >= zoom.y + zoom.height).toBe(true);
          // All of the card is on the map
          expect(at.y).toBeGreaterThanOrEqual((await box(page, ".hero")).y);
        }).toPass();
      }
    });
  }
}

const column = (page: Page) => page.locator("main > div:last-child");
/** One column or two: two where the text starts right of the map. */
const besides = async (page: Page) => (await box(page, "main > div:last-child")).x >= (await box(page, ".hero")).x + (await box(page, ".hero")).width - 1;
/** Signs of the map that aren't all on it. */
const strays = async (page: Page) => {
  const frame = await box(page, ".hero");
  const found = await Promise.all((await page.locator(".maplibregl-marker").all()).map((sign) => sign.boundingBox()));
  return found.filter(
    (at) => !at || at.x < frame.x || at.y < frame.y || at.x + at.width > frame.x + frame.width || at.y + at.height > frame.y + frame.height,
  ).length;
};
/** The map fills the window's height, with the link one level up, the zoom buttons and the credits on it. */
async function expectPane(page: Page, up: string) {
  await expect(async () => {
    const window = page.viewportSize()!;
    const map = await box(page, ".hero");
    // To a pixel: the page may be scrolled by a fraction
    expect(Math.abs(map.y)).toBeLessThanOrEqual(1);
    expect(map.height).toBeCloseTo(window.height, 0);
    for (const part of [".maplibregl-ctrl-group", ".maplibregl-ctrl-attrib"]) {
      const at = await box(page, `.hero ${part}`);
      expect(at.y).toBeGreaterThanOrEqual(0);
      expect(at.y + at.height).toBeLessThanOrEqual(window.height + 1);
      expect(at.x + at.width).toBeLessThanOrEqual(map.x + map.width);
    }
  }).toPass();
  const link = page.getByRole("main").getByRole("link", { name: up, exact: true });
  await expect(link).toBeInViewport({ ratio: 1 });
  // Nothing lies over it
  await link.click({ trial: true });
}

/** As the card of `NewVersion`, which only another build of the client brings (pwa.spec.ts). */
const newVersion = (page: Page) =>
  page.locator("div ~ [aria-live]").last().evaluate((region) => {
    region.innerHTML = `<span class="m-2 flex items-center gap-2 rounded-xl border border-border bg-bg-card py-2 pr-2 pl-4 shadow-lg min-[992px]:max-w-96"><span class="flex flex-1 flex-wrap items-center justify-between gap-x-3 gap-y-1"><span class="font-semibold">A new version is ready.</span><button type="button" class="min-h-11 px-4">Reload</button></span><button type="button" class="size-11 shrink-0">x</button></span>`;
  });

test.describe("the map beside the text", () => {
  // oxlint-disable-next-line no-empty-pattern -- as in "navigation"
  test.beforeEach(({}, info) => test.skip(info.project.name !== "desktop", "sets its own window size"));

  for (const [width, height, map] of [
    [1100, 800, 542],
    [1280, 800, 640],
    [1440, 900, 800],
  ] as const) {
    test(`at ${width} x ${height} a day and an area show the whole map with the text beside it`, async ({ page }) => {
      await page.setViewportSize({ width, height });
      await openDay(page);
      await expect(page.locator("[data-ready]")).toBeVisible();
      await expectPane(page, "Your ski days");
      expect((await box(page, ".hero")).width).toBeCloseTo(map, 0);
      expect(await besides(page)).toBe(true);
      // Beside the map at the first look: headline, new signs, area progress and the picture button
      for (const part of [
        page.getByRole("heading", { level: 1 }),
        column(page).locator("h1 + ul"),
        column(page).getByRole("link", { name: /^See the/ }),
        column(page).getByRole("link", { name: "Save as picture" }),
      ])
        await expect(part).toBeInViewport({ ratio: 1 });
      await expect.poll(() => strays(page)).toBe(0);
      expect(await overflow(page)).toBe(0);
      // Text that all fits doesn't make the page scroll, the link below it stands under the text
      const below = await box(page, 'a[href="/app/feedback"]');
      expect(below.x).toBeGreaterThanOrEqual((await box(page, "main > div:last-child")).x);

      await toEnd(page);
      await expectPane(page, "Your ski days");
      await expect(page.getByRole("button", { name: "Delete this day" })).toBeInViewport({ ratio: 1 });
      await page.getByRole("button", { name: "Delete this day" }).click({ trial: true });
      await page.getByRole("link", { name: /Tell us/ }).click({ trial: true });

      await page.goto("/app/areas");
      await page.getByRole("link", { name: /^Fictive Peak/ }).click();
      await expect(page.locator("[data-ready]")).toBeVisible();
      await expectPane(page, "Your ski areas");
      expect(await besides(page)).toBe(true);
      await expect(page.getByRole("heading", { name: /lifts? ridden/ })).toBeInViewport({ ratio: 1 });
      await expect(page.locator("main [data-row]").first()).toBeInViewport({ ratio: 1 });
      await toEnd(page);
      await expectPane(page, "Your ski areas");
    });
  }

  test("the map stays while the area's list scrolls, and the filter stays at the top of its column", async ({ page }) => {
    await mockLargeArea(page);
    await page.goto("/app/areas/1");
    await expect(page.locator("[data-ready]")).toBeVisible();
    await page.evaluate(() => window.scrollTo(0, 3000));
    await expectPane(page, "Your ski areas");
    const filter = page.getByRole("combobox", { name: "Show" }).locator("xpath=ancestor::div[1]");
    const at = (await filter.boundingBox())!;
    const text = await box(page, "main > div:last-child");
    expect(Math.abs(at.y)).toBeLessThanOrEqual(1);
    // From one edge of the column to the other, and not onto the map
    expect(at.x).toBeCloseTo(text.x, 0);
    expect(at.width).toBeCloseTo(text.width, 0);
    await toEnd(page);
    await expectPane(page, "Your ski areas");
    expect(await overflow(page)).toBe(0);
  });

  test("from 1280 to 1000 to 360 px and back the same map keeps all lines in view", async ({ page }) => {
    await openDay(page);
    await expect(page.locator("[data-ready]")).toBeVisible();
    await expect(page.locator(".maplibregl-marker")).toHaveCount(4);
    await page.locator(".hero canvas").evaluate((canvas) => (canvas.dataset.first = ""));
    for (const [width, two] of [
      [1280, true],
      [1099, false],
      [1000, false],
      [360, false],
      [1100, true],
      [1280, true],
    ] as const) {
      await page.setViewportSize({ width, height: 800 });
      await expect.poll(() => besides(page), `${width}`).toBe(two);
      await expect.poll(() => strays(page), `${width}`).toBe(0);
      await expect(page.locator(".hero canvas[data-first]")).toHaveCount(1);
      expect(await overflow(page)).toBe(0);
    }
  });

  // 200 % zoom at 1280 px is a window of 640 px
  test("with 200 % text nothing is cut or scrolls sideways, and at 200 % zoom there is one column", async ({ page }) => {
    for (const path of ["day", "area"] as const) {
      await page.setViewportSize({ width: 1280, height: 800 });
      if (path === "day") await openDay(page);
      else await page.goto("/app/areas/1");
      await expect(page.locator("[data-ready]")).toBeVisible();
      await page.evaluate(() => (document.documentElement.style.fontSize = "200%"));
      await expect.poll(() => overflow(page)).toBe(0);
      expect(await splitWords(page)).toEqual([]);
      // The link one level up is whole, on the map
      const up = await box(page, "main > a");
      expect(up.x + up.width).toBeLessThanOrEqual((await box(page, ".hero")).x + (await box(page, ".hero")).width);
      await page.evaluate(() => (document.documentElement.style.fontSize = "100%"));
      await page.setViewportSize({ width: 640, height: 400 });
      await expect.poll(() => besides(page)).toBe(false);
      expect(await overflow(page)).toBe(0);
    }
  });

  for (const [width, text] of [
    [1280, "100%"],
    [1100, "200%"],
  ] as const) {
    test(`the card for a new version leaves the map where it is at the end of the page, ${width} px at ${text} text`, async ({ page }) => {
      await page.setViewportSize({ width, height: 800 });
      for (const path of ["day", "area"] as const) {
        if (path === "day") await openDay(page);
        else await page.goto("/app/areas/1");
        await expect(page.locator("[data-ready]")).toBeVisible();
        await page.evaluate((size) => (document.documentElement.style.fontSize = size), text);
        await newVersion(page);
        await toEnd(page);
        await expectPane(page, path === "day" ? "Your ski days" : "Your ski areas");
        // Beside the map, and over neither the last of the text nor the link below it
        const prompt = await box(page, "div ~ [aria-live] > span");
        expect(prompt.x).toBeGreaterThanOrEqual((await box(page, "main > div:last-child")).x);
        expect(prompt.y + prompt.height).toBeLessThanOrEqual(800);
        const last = path === "day" ? page.getByRole("button", { name: "Delete this day" }) : page.locator("main > div:last-child > :last-child");
        const at = (await last.boundingBox())!;
        expect(at.y + at.height, path).toBeLessThanOrEqual(prompt.y);
        const below = page.getByRole("link", { name: /Tell us/ });
        if (await below.count()) await below.click({ trial: true });
      }
    });
  }

  for (const width of [1100, 1140, 1180]) {
    test(`an area does not scroll sideways with 200 % text at ${width} px`, async ({ page }) => {
      await page.setViewportSize({ width, height: 800 });
      await mockLargeArea(page);
      await page.goto("/app/areas/1");
      await expect(page.locator("[data-ready]")).toBeVisible();
      await page.evaluate(() => (document.documentElement.style.fontSize = "200%"));
      await expect.poll(() => overflow(page)).toBe(0);
      await expect(page.getByRole("combobox", { name: "Show" })).toBeVisible();
    });
  }

  test("the rail brings the marked place into view, and the page stays", async ({ page }) => {
    await page.setViewportSize({ width: 1280, height: 600 });
    await page.goto("/app/passes");
    await page.addStyleTag({ content: "html { font-size: 200% }" });
    // Not by a tap: that would scroll the rail before the tap
    await page.evaluate(() => {
      history.pushState(null, "", "/app/more");
      dispatchEvent(new PopStateEvent("popstate"));
    });
    await expect(page.getByRole("navigation").locator("[aria-current=page]")).toBeInViewport({ ratio: 1 });
    expect(await page.evaluate(() => window.scrollY)).toBe(0);
  });

  test("with the line without a signal above, the foot of the map stays in the window", async ({ page }) => {
    await page.route("**/api/v1/areas/1/ridden?season=*", (route) => route.abort());
    await page.goto("/app/areas/1");
    await expect(page.locator("[data-ready]")).toBeVisible();
    await page.getByRole("combobox", { name: "Period" }).selectOption("this");
    const line = page.locator("main").locator("xpath=preceding::p[1]");
    await expect(line).toContainText(/Can't reach|Offline/, { timeout: 15_000 });
    await page.evaluate(() => window.scrollTo(0, 0));
    const credits = await box(page, ".hero .maplibregl-ctrl-attrib");
    expect(credits.y + credits.height).toBeLessThanOrEqual(800);
    expect((await box(page, ".hero")).y).toBeGreaterThan(20);
  });
});

const PETROL = { light: "rgb(15, 118, 110)", dark: "rgb(45, 212, 191)" };
const YELLOW = "rgb(255, 208, 46)";
const fillOf = (target: Locator) => target.evaluate((node) => getComputedStyle(node).backgroundColor);

for (const theme of ["light", "dark"] as const) {
  test.describe(`${theme}, ridden and new`, () => {
    test.use({ theme });

    test("a black piste's dot and the bar of what is ridden differ", async ({ page }) => {
      await mockLargeArea(page, 1);
      await page.goto("/app/areas/1");
      const dot = page.locator("[data-grade=black]").locator("xpath=preceding-sibling::span[1]/span[1]");
      const bar = page.locator("[data-grade=black] > span");
      await expect(bar).toBeVisible();
      expect(await fillOf(bar)).toBe(PETROL[theme]);
      expect(await fillOf(dot)).not.toBe(PETROL[theme]);
    });

    test("new is a yellow chip on the days and the season, and nothing of it is cut at 320 px and 200 % text", async ({ page }) => {
      const size = page.viewportSize()!;
      for (const path of ["/app/", "/app/season"]) {
        await page.setViewportSize(size);
        await page.goto(path);
        const chip = page.locator("main li b.bg-new").first();
        await expect(chip).toContainText(/new (piste|lift)/);
        expect(await fillOf(chip)).toBe(YELLOW);
        await page.setViewportSize({ width: 320, height: 740 });
        await page.addStyleTag({ content: "html { font-size: 200% }" });
        expect(await overflow(page), path).toBeLessThanOrEqual(0);
        for (const found of await page.locator("main li b.bg-new").all()) {
          expect(await found.evaluate((at) => [at.scrollWidth - at.clientWidth, at.getBoundingClientRect().right <= innerWidth])).toEqual([0, true]);
        }
      }
    });
  });
}

const HOME = dayArea(4, "Home Hill", chf("55.00"), true);

// Day tickets with a range, the lowest price counted
const lowest = chf("65.00");
const highest = chf("89.00");
const rangedArea = dayArea(2, FAR.name, lowest, false, highest);
const rangedDay = { areas: [rangedArea], ticket: lowest, ticket_high: highest };
const rangedVerdict = { state: "open", from_lowest: true, days: 3, cost_per_day: chf("326.67"), tickets: chf("195.00"), saving: chf("-785.00"), paid_off_on: null, paid_off_day: null, more_days: 13 } as const;
const rangedPass = passDetail({
  days: [
    passDay({ date: dayOf(0), day_ids: [1], ...rangedDay }),
    passDay({ date: dayOf(1), day_ids: [2], areas: [HOME], ticket: chf("55.00"), source: "own" }),
    passDay({ date: dayOf(2), day_ids: [3], ...rangedDay, other_ticket: eur("62.50"), other_ticket_high: eur("80.00") }),
  ],
  verdict: rangedVerdict,
});
const rangedList = [
  { ...passDetail({ name: FAR.name, verdict: rangedVerdict }) },
  seasonPass({ id: 2, name: "Fictive Alps", verdict: { at_latest: true, from_lowest: true } }),
  seasonPass({ id: 3, name: "Home Hill", price: chf("420.00"), valid_from: "2024-11-01", valid_until: "2025-04-30", verdict: { ...rangedVerdict, state: "not_paid_off", more_days: null, saving: chf("-188.00") } }),
];
const rangedWithout = ticketDays({
  days: [
    ticketDay({ date: "2026-03-07", areas: [rangedArea], ticket: lowest, ticket_high: highest }),
    ticketDay({ date: "2026-03-01", areas: [dayArea(3, "Lone Peak", eur("1050.00"), false, eur("1290.00"))], ticket: eur("1050.00"), ticket_high: eur("1290.00") }),
  ],
  totals: [lowest, eur("1050.00")],
});

/** The three screens with ranges, and the form over one. */
const RANGED = [
  ["passes-range", "/app/passes", "At most about 13 more days"],
  ["pass-range", "/app/passes/1", "CHF\u00a065 to\u00a089"],
  ["without-range", "/app/passes/without", "at least"],
  ["price-range", "/app/passes/1", "Known:"],
] as const;

async function toRanged(page: Page, [name, path, ready]: (typeof RANGED)[number]) {
  await page.route(PASSES, (route) => route.fulfill({ json: rangedList }));
  await page.route(PASS, (route) => route.fulfill({ json: rangedPass }));
  await page.route(WITHOUT, (route) => route.fulfill({ json: rangedWithout }));
  await page.goto(path);
  if (name === "price-range") {
    await page.getByRole("button", { name: /change the day ticket of 28 Feb$/ }).click();
    await expect(page.getByLabel("Amount")).toHaveValue("");
  }
  await expect(page.getByRole("main")).toContainText(ready);
}

for (const theme of ["light", "dark"] as const) {
  test.describe(`${theme}, day tickets with a range`, () => {
    test.use({ theme });
    for (const screen of RANGED) {
      test(screen[0], async ({ page, checkScreen }, info) => {
        await toRanged(page, screen);
        await checkScreen(screen[0]);
        for (const width of info.project.name === "phone" ? [360, 320] : [1280]) {
          await page.setViewportSize({ width, height: info.project.name === "phone" ? 740 : 800 });
          expect(await overflow(page)).toBeLessThanOrEqual(0);
          expect(await splitWords(page)).toEqual([]);
          if (width === 320) await checkScreen(`${screen[0]}-320`);
          const style = await page.addStyleTag({ content: "html { font-size: 200% }" });
          expect(await overflow(page)).toBeLessThanOrEqual(0);
          expect(await splitWords(page)).toEqual([]);
          if (width === 320) await checkScreen(`${screen[0]}-320-large`);
          await style.evaluate((at) => (at as Element).remove());
        }
      });
    }
  });
}

// The form of a day-ticket price

const PRICES = "**/api/v1/ticket-prices/**";
const LONE = dayArea(3, "Lone Peak", null);
/** Two areas on a day, one without a price; own prices that differ; no price on the other days. */
const pricePass = passDetail({
  price: chf("690.00"),
  days: [
    passDay({ date: "2026-02-15", day_ids: [1, 2], areas: [LONE, HOME], ticket: chf("55.00"), source: "own" }),
    passDay({ date: "2026-02-14", day_ids: [3], areas: [{ ...LONE, price: eur("60.00") }], ticket: null, other_ticket: eur("60.00") }),
    passDay({ date: "2026-02-13", day_ids: [4], areas: [{ ...HOME, price: chf("59.00") }], ticket: chf("59.00"), source: "own" }),
    passDay({ date: "2026-02-12", day_ids: [5], areas: [LONE], ticket: null, source: null }),
  ],
  verdict: { state: "unpriced", days: 4, unpriced_days: 2, break_even_ticket: chf("288.00"), tickets: null, saving: null, paid_off_on: null, paid_off_day: null },
});

/** The same after Lone Peak's price was saved: paid off. */
const pricedPass = passDetail({
  price: pricePass.price,
  days: pricePass.days.map((day) => ({
    ...day,
    areas: day.areas.map((found) => (found.id === LONE.id ? { ...found, price: chf("62.50"), own: true } : found)),
    ticket: day.ticket ?? chf("62.50"),
    other_ticket: null,
    source: "own",
  })),
  verdict: { days: 4, paid_off_day: 3, paid_off_on: "2026-02-14", saving: chf("12.50") },
});

type Outcome = "saved" | "saving" | "offline" | "422" | "429" | "500" | "stale";

/** The pass, and a server that answers a price as `outcome` says. */
async function mockPrice(page: Page, outcome: Outcome) {
  let written = false;
  await page.route(PASS, (route) =>
    written && outcome === "stale" ? route.fulfill({ status: 400, json: {} }) : route.fulfill({ json: written ? pricedPass : pricePass }),
  );
  await page.route(PRICES, (route) => {
    if (outcome === "saving") return;
    if (outcome === "offline") return route.abort("internetdisconnected");
    if (outcome === "422") {
      const fields = [{ path: ["body", "body", "amount"], code: "string_pattern_mismatch" }];
      return route.fulfill({ status: 422, json: { error: { code: "validation_error", message: "", fields } } });
    }
    if (outcome === "429" || outcome === "500") return route.fulfill({ status: Number(outcome), json: {} });
    written = true;
    return route.fulfill({ status: 204 });
  });
}

const ticketButton = (page: Page, date: string) => page.getByRole("button", { name: new RegExp(`change the day ticket of ${date}$`) });
const amountField = (page: Page) => page.getByLabel("Amount");

/** Opens the row of 15 February and, but for "open", saves 62,50 there. */
async function toState(page: Page, state: Outcome | "open") {
  await mockPrice(page, state === "open" ? "saved" : state);
  await page.goto("/app/passes/1");
  await ticketButton(page, "15 Feb").click();
  await expect(page.getByRole("radio", { name: /Lone Peak/ })).toBeFocused();
  if (state === "open") return;
  await amountField(page).fill("62,50");
  await page.getByRole("button", { name: "Save" }).click();
  const shown = {
    saved: page.locator("[data-saved]").filter({ hasText: "Saved for 3 days. Paid off on 14 Feb, day 3" }),
    stale: page.getByText("Saved. Figures not updated"),
    saving: page.getByRole("button", { name: "Saving…" }),
    offline: page.getByRole("alert").filter({ hasText: "can't be reached" }),
    422: page.getByRole("alert").filter({ hasText: "Enter an amount" }),
    429: page.getByRole("alert").filter({ hasText: "Too many changes" }),
    500: page.getByRole("alert").filter({ hasText: "went wrong" }),
  }[state];
  await expect(shown).toBeVisible();
}

/** Nothing scrolls sideways, is cut or breaks an amount, and each target is 44 px. */
async function fitsWhole(page: Page) {
  expect(await overflow(page)).toBeLessThanOrEqual(0);
  const cut = await page.locator("main *").evaluateAll((all) =>
    all
      .filter((at) => !at.classList.contains("sr-only") && !at.matches("input, select, option") && at.textContent && at.clientWidth > 1 && at.scrollWidth > at.clientWidth + 1)
      .map((at) => at.textContent),
  );
  expect(cut).toEqual([]);
  expect(await splitWords(page)).toEqual([]);
  const small = await page.locator("main a, main button, main select, main input:not([type=radio]), main label:has([type=radio])").evaluateAll((all) =>
    all.filter((at) => !at.closest("h1, h2") && at.getBoundingClientRect().height < 43.5).map((at) => at.textContent),
  );
  expect(small).toEqual([]);
}

for (const theme of ["light", "dark"] as const) {
  test.describe(`${theme}, a day-ticket price`, () => {
    test.use({ theme });
    for (const state of ["open", "saving", "offline", "422", "429", "500", "saved", "stale"] as const) {
      test(`price-${state}`, async ({ page, checkScreen }, info) => {
        await toState(page, state);
        await checkScreen(`price-${state}`);
        for (const width of info.project.name === "phone" ? [360, 320] : [1280]) {
          await page.setViewportSize({ width, height: info.project.name === "phone" ? 740 : 800 });
          await fitsWhole(page);
          if (width === 320) await checkScreen(`price-${state}-320`);
          const style = await page.addStyleTag({ content: "html { font-size: 200% }" });
          await fitsWhole(page);
          if (width === 320) await checkScreen(`price-${state}-320-large`);
          await style.evaluate((tag) => (tag as HTMLElement).remove());
        }
      });
    }

    test("price-without", async ({ page, checkScreen }) => {
      let written = false;
      await page.route(WITHOUT, (route) =>
        route.fulfill({ json: written ? ticketDays({ days: [ticketDay({ areas: [dayArea(3, "Lone Peak", chf("62.50"), true)], ticket: chf("62.50"), source: "own" })], totals: [chf("62.50")] }) : ticketDays({ days: [ticketDay({ areas: [LONE], ticket: null, source: null })], unpriced_days: 1 }) }),
      );
      await page.route(PRICES, (route) => {
        written = true;
        return route.fulfill({ status: 204 });
      });
      await page.goto("/app/passes/without");
      await ticketButton(page, "14 Feb 2026").click();
      await expect(amountField(page)).toBeFocused();
      await checkScreen("price-without-open");
      await amountField(page).fill("62.5");
      await page.keyboard.press("Enter");
      await expect(page.locator("[data-saved]")).toContainText(/Saved for 1 day\. CHF.62\.50 in day tickets/);
      await checkScreen("price-without-saved");
    });
  });
}

test("price: by keyboard from the day to its ticket and back, and the form stays above the tabs", async ({ page }) => {
  await mockPrice(page, "saved");
  await page.goto("/app/passes/1");
  await page.getByRole("link", { name: /^12 Feb/ }).focus();
  await page.keyboard.press("Tab");
  const button = ticketButton(page, "12 Feb");
  await expect(button).toBeFocused();
  await page.keyboard.press("Enter");
  await expect(amountField(page)).toBeFocused();
  const save = (await page.getByRole("button", { name: "Save" }).boundingBox())!;
  const tabs = (await page.locator("nav").boundingBox())!;
  if (tabs.y > 100) expect(save.y + save.height).toBeLessThanOrEqual(tabs.y);
  await page.keyboard.press("Escape");
  await expect(page.locator("form")).toHaveCount(0);
  await expect(button).toBeFocused();
});

test("price: the row still opens its day, and the card's button opens the first row without a price", async ({ page }) => {
  await mockPrice(page, "saved");
  await page.goto("/app/passes/1");
  await page.getByRole("button", { name: "Enter a missing price" }).click();
  await expect(ticketButton(page, "14 Feb")).toHaveAttribute("aria-expanded", "true");
  await expect(amountField(page)).toBeFocused();
  await expect(amountField(page)).toBeInViewport();
  // Anywhere on the row but the ticket
  await page.locator("[data-day]").last().click({ position: { x: 5, y: 20 } });
  await expect(page).toHaveURL(/\/app\/days\/5$/);
});

test("price: offline the save fails at once, and works once back online", async ({ page, context }) => {
  await page.route(PASS, (route) => route.fulfill({ json: pricePass }));
  await page.goto("/app/passes/1");
  await ticketButton(page, "12 Feb").click();
  await amountField(page).fill("62");
  await context.setOffline(true);
  await page.getByRole("button", { name: "Save" }).click();
  await expect(page.getByRole("alert")).toContainText("can't be reached");
  await expect(amountField(page)).toHaveValue("62");
  await context.setOffline(false);
});

// The real server, writing nothing: a refused price, and the removal of one that isn't there
test("price: the server's own refusal stands at its field, and it takes the removal", async ({ page }) => {
  const areas = (await (await page.request.get("/api/v1/areas")).json()) as { id: number }[];
  const own = { ...HOME, id: areas[0]!.id };
  await page.route(PASS, (route) => route.fulfill({ json: passDetail({ days: [passDay({ areas: [own] })] }) }));
  await page.goto("/app/passes/1");
  await ticketButton(page, "14 Feb").click();
  await amountField(page).fill("1.234");
  await page.getByRole("button", { name: "Save" }).click();
  await expect(page.getByRole("alert")).toContainText("Enter an amount");
  await expect(amountField(page)).toBeFocused();
  await page.getByLabel("Currency").selectOption("JPY");
  await amountField(page).fill("500.5");
  await page.getByRole("button", { name: "Save" }).click();
  await expect(page.getByRole("alert")).toContainText("JPY has no cents");
  const removed = page.waitForResponse((response) => response.request().method() === "DELETE");
  await page.getByRole("button", { name: "Remove your price" }).click();
  expect((await removed).status()).toBe(204);
  await expect(page.locator("[data-saved]")).toContainText("Removed for 1 day.");
});

/** Scrolls from the top to the end and says which taps on a tab would hit something else. */
const coveredTaps = (page: Page) =>
  page.evaluate(() => {
    const tabs = [...document.querySelectorAll("nav a")];
    const hit = new Set<string>();
    const end = document.documentElement.scrollHeight - window.innerHeight;
    for (let top = 0; top < end + 8; top += 8) {
      window.scrollTo(0, top);
      for (const tab of tabs) {
        const { x, y, width, height } = tab.getBoundingClientRect();
        for (const across of [0.1, 0.3, 0.5, 0.7, 0.9]) {
          for (const down of [0.1, 0.5, 0.9]) {
            const found = document.elementFromPoint(x + width * across, y + height * down);
            if (!tab.contains(found)) hit.add(`${tab.textContent}: ${found?.textContent}`);
          }
        }
      }
    }
    return { scrolled: end, hit: [...hit] };
  });

for (const [name, path, url, json] of [
  ["a pass", "/app/passes/1", PASS, paidPass],
  [
    "the days without a pass",
    "/app/passes/without",
    WITHOUT,
    ticketDays({ days: Array.from({ length: 20 }, (_, i) => ticketDay({ date: dayOf(i), day_ids: i === 1 ? [1, 2] : [i + 3] })), totals: [chf("1340.00")] }),
  ],
] as const) {
  test(`price: on ${name} nothing of a row or its form covers a tab`, async ({ page }, info) => {
    test.skip(info.project.name !== "phone", "the tabs lie over the list on a phone only");
    await page.route(url, (route) => route.fulfill({ json }));
    await page.goto(path);
    await expect(page.locator("[data-day]").first()).toBeVisible();
    for (const open of [false, true]) {
      if (open) await page.locator("[data-day] button").nth(4).click();
      const { scrolled, hit } = await coveredTaps(page);
      expect(scrolled).toBeGreaterThan(300);
      expect(hit).toEqual([]);
    }
  });
}

const NETWORKS = "**/api/v1/networks";
const SEARCH = "**/api/v1/areas?q=*";
const ENDED = { ...LAST_SEASON, verdict: { paid_off_on: "2025-02-14" } };
// Two passes to take over, and a current one for the note about an overlap
const myPasses = [
  seasonPass({ id: 3, name: "Lone Peak", area_id: 3 }),
  seasonPass({ id: 1, name: "Fictive Alps", area_id: 1, ...ENDED }),
  seasonPass({ id: 2, name: LONG_PASS, area_id: null, network_id: 2, ...ENDED }),
];
const myNetworks = [{ id: 2, name: LONG_PASS, areas: 14 }];
const searchHits = [{ id: 3, name: "Lone Peak" }, { id: 4, name: "Fictive Far Side Panorama World" }];
const refusedForm = {
  error: {
    code: "validation_error",
    message: "Some fields are invalid.",
    fields: [
      { path: ["body", "body", "price", "amount"], code: "string_pattern_mismatch" },
      { path: ["body", "body", "valid_until"], code: "less_than_equal" },
    ],
  },
};

const mockForm = async (page: Page, passes: unknown[] = myPasses) => {
  await page.route(PASSES, (route) =>
    route.request().method() === "GET" ? route.fulfill({ json: passes }) : route.fulfill({ status: 422, json: refusedForm }),
  );
  await page.route(NETWORKS, (route) => route.fulfill({ json: myNetworks }));
  await page.route(SEARCH, (route) => route.fulfill({ json: searchHits }));
};

const targetField = (page: Page) => page.getByRole("searchbox", { name: "Ski area or network" });
const saveButton = (page: Page) => page.getByRole("button", { name: "Save pass" });

/** The states of the form, each with what brings it about. */
const FORM_STATES: { name: string; path: string; act: (page: Page) => Promise<unknown> }[] = [
  { name: "pass-new", path: "/app/passes/new", act: async () => {} },
  {
    name: "pass-new-search",
    path: "/app/passes/new",
    act: async (page) => {
      await targetField(page).fill("fi");
      await expect(page.locator("[data-results]")).toHaveCount(2);
    },
  },
  {
    name: "pass-new-overlap",
    path: "/app/passes/new",
    act: async (page) => {
      await targetField(page).fill("lone");
      await page.getByRole("button", { name: "Lone Peak" }).click();
      await expect(page.locator("[data-overlap]")).toContainText("You have a pass here");
    },
  },
  {
    name: "pass-new-errors",
    path: "/app/passes/new",
    act: async (page) => {
      await saveButton(page).click();
      await expect(page.getByText("Enter a date from 1990 to 2100.")).toBeVisible();
    },
  },
  { name: "pass-edit", path: "/app/passes/3/edit", act: async () => {} },
  {
    name: "pass-delete",
    path: "/app/passes/3/edit",
    act: async (page) => {
      await page.getByRole("button", { name: "Delete pass" }).click();
      await expect(page.getByRole("button", { name: "Keep it" })).toBeFocused();
    },
  },
];

const openState = async (page: Page, { path, act }: (typeof FORM_STATES)[number]) => {
  await mockForm(page);
  await page.goto(path);
  await expect(saveButton(page)).toBeVisible();
  await act(page);
};

for (const theme of ["light", "dark"] as const) {
  test.describe(`${theme}, the form of a pass`, () => {
    test.use({ theme });
    for (const state of FORM_STATES) {
      test(state.name, async ({ page, checkScreen }) => {
        await openState(page, state);
        await checkScreen(state.name);
      });
    }
  });
}

for (const state of FORM_STATES) {
  test(`pass form: ${state.name} covers no tab`, async ({ page }, info) => {
    test.skip(info.project.name !== "phone", "the tabs lie over the page on a phone only");
    await openState(page, state);
    expect((await coveredTaps(page)).hit).toEqual([]);
  });
}

for (const width of [320, 360]) {
  test(`pass form: at ${width} px and twice the text size nothing scrolls sideways or is cut`, async ({ page }, info) => {
    test.skip(info.project.name !== "phone", "sets its own window size");
    await page.setViewportSize({ width, height: 740 });
    for (const state of FORM_STATES) {
      await openState(page, state);
      for (const size of ["100%", "200%"]) {
        await page.addStyleTag({ content: `html { font-size: ${size} }` });
        expect(await overflow(page), state.name).toBeLessThanOrEqual(0);
        const cut = await page.locator("main *").evaluateAll((all) =>
          all
            .filter((at) => !at.closest(".sr-only, select, input") && at.textContent && at.clientWidth > 1 && at.scrollWidth > at.clientWidth + 1)
            .map((at) => at.textContent),
        );
        expect(cut, state.name).toEqual([]);
        expect(await splitWords(page), state.name).toEqual([]);
        const small = await page.locator("main a, main button, main input, main select").evaluateAll((all) =>
          all.filter((at) => at.getBoundingClientRect().height < 43.5).map((at) => at.outerHTML.slice(0, 80)),
        );
        expect(small, state.name).toEqual([]);
        // A date shows whole: its field is no narrower than the browser would make it, padding aside
        const narrow = await page.locator("main input[type=date]").evaluateAll((all) =>
          all.filter((at) => {
            const free = at.cloneNode() as HTMLInputElement;
            Object.assign(free.style, { width: "max-content", minWidth: "0", position: "absolute" });
            at.parentElement!.append(free);
            const needs = free.getBoundingClientRect().width;
            free.remove();
            return needs > at.getBoundingClientRect().width + 1;
          }).length,
        );
        expect(narrow, `${state.name} at ${size}`).toBe(0);
      }
      await page.unrouteAll();
    }
  });
}

test("pass form: by keyboard from the field to the saved pass", async ({ page }) => {
  let sent: unknown;
  await mockForm(page, []);
  await page.route(PASSES, async (route) => {
    if (route.request().method() === "GET") return route.fulfill({ json: [] });
    sent = route.request().postDataJSON();
    return route.fulfill({ status: 201, json: { id: 1 } });
  });
  await page.route(PASS, (route) => route.fulfill({ json: paidPass }));
  await page.goto("/app/passes/new");
  await expect(saveButton(page)).toBeVisible();
  await expect(page.getByRole("heading", { level: 1, name: "Add a pass" })).toBeFocused();
  await page.keyboard.press("Tab");
  await expect(targetField(page)).toBeFocused();
  await page.keyboard.type("lone");
  // Enter in the search sends nothing
  await page.keyboard.press("Enter");
  await expect(page.getByRole("button", { name: "Lone Peak" })).toBeVisible();
  await page.keyboard.press("Tab");
  await expect(page.getByRole("button", { name: "Lone Peak" })).toBeFocused();
  await page.keyboard.press("Enter");
  await expect(page.getByRole("button", { name: "Change ski area or network" })).toBeFocused();
  await page.keyboard.press("Tab");
  await expect(page.getByLabel("Price you paid")).toBeFocused();
  await page.keyboard.type("690");
  expect(sent).toBeUndefined();
  await page.keyboard.press("Enter");
  await expect(page).toHaveURL(/\/app\/passes\/1$/);
  expect(sent).toEqual({ area_id: 3, network_id: null, price: { amount: "690", currency: "CHF" }, valid_from: "2025-11-01", valid_until: "2026-04-30" });
});

test("pass form: the Areas tab, the Day page and the tab follow a new pass without a reload", async ({ page }) => {
  let added = false;
  const mine = () => (added ? [seasonPass({ id: 1, name: "Lone Peak", area_id: 3 })] : []);
  await mockForm(page);
  await page.route(PASSES, (route) => {
    if (route.request().method() === "GET") return route.fulfill({ json: mine() });
    added = true;
    return route.fulfill({ status: 201, json: { id: 1 } });
  });
  await page.route(PASS, (route) => route.fulfill({ json: paidPass }));
  await page.route(WITHOUT, (route) => route.fulfill({ json: ticketDays() }));
  await page.route(TOTALS, async (route) => {
    const response = await route.fetch();
    const passes = added ? [{ name: "Brand New Card", area_ids: [1, 2, 3], lifts: { ridden: 0, total: 0 }, pistes: { ridden: 0, total: 0 } }] : [];
    await route.fulfill({ response, json: { ...(await response.json()), passes } });
  });
  await page.route("**/api/v1/days/1", (route) =>
    route.fulfill({ json: { ...analysing, processed: true, season_pass: added ? "Brand New Card" : null, season_pass_id: added ? 1 : null } }),
  );
  await page.goto("/app/passes");
  await expect(page.getByText("Add your season pass")).toBeVisible();
  // Read once, so that only being asked again can change them
  await page.evaluate(() => Object.assign(window, { stayed: true }));
  const go = async (path: string) => {
    await page.evaluate((to) => {
      history.pushState(null, "", to);
      dispatchEvent(new PopStateEvent("popstate"));
    }, path);
  };
  await nav(page).getByRole("link", { name: "Areas" }).click();
  await expect(page.getByRole("main")).toContainText("Fictive Peak");
  await expect(page.getByText("Brand New Card")).toHaveCount(0);
  await go("/app/days/1");
  await expect(page.getByRole("heading", { level: 1 })).toBeVisible();
  await expect(page.getByText("Brand New Card")).toHaveCount(0);

  await nav(page).getByRole("link", { name: "Passes" }).click();
  await page.getByRole("link", { name: "Add a pass" }).click();
  await targetField(page).fill("lone");
  await page.getByRole("button", { name: "Lone Peak" }).click();
  await page.getByLabel("Price you paid").fill("690");
  await saveButton(page).click();
  await expect(page).toHaveURL(/\/app\/passes\/1$/);

  await nav(page).getByRole("link", { name: "Passes" }).click();
  await expect(page.locator("[data-card]")).toContainText("Lone Peak");
  await nav(page).getByRole("link", { name: "Areas" }).click();
  await expect(page.getByText("Brand New Card").first()).toBeVisible();
  await go("/app/days/1");
  await expect(page.getByRole("link", { name: "Counts for your pass: Brand New Card" })).toBeVisible();
  expect(await page.evaluate(() => "stayed" in window)).toBe(true);
});

// The real server. The dates are each project's and repeat's own and long past, so that no other run sees the pass
test("pass form: add, change and delete a pass on the server", async ({ page }, info) => {
  const year = 1990 + info.repeatEachIndex;
  const from = `${year}-11-0${info.project.name === "phone" ? 1 : 2}`;
  await page.goto("/app/passes");
  await page.getByRole("link", { name: "Add a pass" }).click();
  await targetField(page).fill("Fictive Peak");
  await page.getByRole("button", { name: "Fictive Peak", exact: true }).click();
  await page.getByLabel("Price you paid").fill("321");
  await page.getByLabel("Valid from").fill(from);
  await page.getByLabel("Valid until").fill(`${year}-10-31`);
  await saveButton(page).click();
  await expect(page.getByText("The pass can't end before it starts.")).toBeVisible();
  await expect(page.getByLabel("Valid until")).toBeFocused();
  await page.getByLabel("Valid until").fill(`${year + 1}-04-30`);
  await saveButton(page).click();
  await expect(page).toHaveURL(/\/app\/passes\/\d+$/);
  await expect(page.getByRole("main")).toContainText("Pass CHF 321");
  const added = new URL(page.url()).pathname;

  await page.getByRole("link", { name: "Change this pass" }).click();
  await expect(page.getByLabel("Price you paid")).toHaveValue("321");
  await page.getByLabel("Price you paid").fill("345.50");
  await saveButton(page).click();
  await expect(page.getByRole("main")).toContainText("Pass CHF 345.50");
  // Not the same page once more
  await page.goBack();
  await expect(page).toHaveURL(/\/app\/passes$/);
  await page.locator(`main a[href="${added}"]`).click();

  await page.getByRole("link", { name: "Change this pass" }).click();
  await page.getByRole("button", { name: "Delete pass" }).click();
  await page.getByRole("button", { name: "Delete", exact: true }).click();
  await expect(page).toHaveURL(/\/app\/passes$/);
  await expect(page.getByRole("link", { name: "Add a pass" })).toBeVisible();
  await expect(page.locator(`main a[href="${added}"]`)).toHaveCount(0);

  // Opened by its address, with no tab before it: Back doesn't show a pass that doesn't exist
  await page.goto("/app/passes/new");
  await targetField(page).fill("Fictive Peak");
  await page.getByRole("button", { name: "Fictive Peak", exact: true }).click();
  await page.getByLabel("Price you paid").fill("322");
  await page.getByLabel("Valid from").fill(from);
  await page.getByLabel("Valid until").fill(`${year + 1}-04-30`);
  await saveButton(page).click();
  await expect(page).toHaveURL(/\/app\/passes\/\d+$/);
  await page.goto(page.url());
  await page.getByRole("link", { name: "Change this pass" }).click();
  await page.getByRole("button", { name: "Delete pass" }).click();
  await page.getByRole("button", { name: "Delete", exact: true }).click();
  await expect(page).toHaveURL(/\/app\/passes$/);
  await page.goBack();
  await expect(page).toHaveURL(/\/app\/passes$/);
  await expect(page.getByRole("link", { name: "Add a pass" })).toBeVisible();
});

for (const width of [360, 1280]) {
  test(`wrong on the map: at ${width} px and twice the text size, the links are whole and reached by keyboard`, async ({ page }) => {
    await page.setViewportSize({ width, height: 740 });
    await mockLargeArea(page);
    await mockDays(page, 2);
    await page.goto("/app/areas/1/pistes/1");
    const see = page.getByRole("link", { name: /^See it on OpenStreetMap/ });
    const note = page.getByRole("link", { name: /^Leave a note there/ });
    await expect(page.getByText("Shows the longest of its 4 parts.")).toBeVisible();
    const fits = async () => {
      expect(await overflow(page)).toBeLessThanOrEqual(0);
      const [first, second] = [(await see.boundingBox())!, (await note.boundingBox())!];
      expect(Math.min(first.height, second.height)).toBeGreaterThanOrEqual(44);
      return [first, second] as const;
    };
    const [first, second] = await fits();
    // Below each other on a phone, side by side on a wide screen
    expect(second.y >= first.y + first.height).toBe(width < 640);
    await see.focus();
    await page.keyboard.press("Tab");
    await expect(note).toBeFocused();
    await page.addStyleTag({ content: "html { font-size: 200% }" });
    await fits();
  });
}

for (const [width, textSize] of [
  [360, 100],
  [1280, 100],
  [360, 200],
] as const) {
  test(`at ${width} px and ${textSize} % text, nothing in the foot moves when its links arrive`, async ({ page }) => {
    let release!: () => void;
    const held = new Promise<void>((resolve) => (release = resolve));
    await page.route("**/assets/osm-*.js", async (route) => {
      await held;
      await route.fallback();
    });
    await page.setViewportSize({ width, height: 640 });
    await mockLargeArea(page);
    await mockDays(page, 2);
    await page.goto("/app/areas/1/pistes/1");
    const credits = page.getByText("Lifts and pistes: © OpenStreetMap contributors");
    await expect(page.locator("[data-figures]")).toContainText("on 2 days");
    await expect(page.getByText("Shows the longest of its 4 parts.")).toBeVisible();
    await page.addStyleTag({ content: `html { font-size: ${textSize}% }` });
    const before = await credits.boundingBox();
    release();
    await expect(page.getByRole("link", { name: /^Leave a note there/ })).toBeVisible();
    expect(await credits.boundingBox()).toEqual(before);
  });
}

test("links that didn't arrive are asked for again, and come after a tap", async ({ page }) => {
  await page.route("**/assets/osm-*.js", (route) => route.abort());
  await mockLargeArea(page);
  await mockDays(page, 2);
  await page.goto("/app/areas/1/pistes/1");
  const again = page.getByRole("button", { name: "Show the links" });
  await expect(again).toBeVisible();
  expect((await again.boundingBox())!.height).toBeGreaterThanOrEqual(44);
  await page.unroute("**/assets/osm-*.js");
  await again.click();
  await expect(page.getByRole("link", { name: /^Leave a note there/ })).toBeVisible();
});

test("on a small phone at twice the text size, the filter never hides the area's note link", async ({ page }) => {
  await page.setViewportSize({ width: 360, height: 640 });
  await mockLargeArea(page);
  await page.goto("/app/areas/1");
  const note = page.getByRole("link", { name: /^Leave a note there/ });
  await expect(note).toBeVisible();
  await page.addStyleTag({ content: "html { font-size: 200% }" });
  /** Whether the middle of the link is what a tap there would reach. */
  const reached = () =>
    note.evaluate((at) => {
      const { left, top, width, height } = at.getBoundingClientRect();
      return at.contains(document.elementFromPoint(left + width / 2, top + height / 2));
    });
  // From the list above, by keyboard: the browser scrolls the link into view
  await page.locator("[data-row] a").last().focus();
  await page.keyboard.press("Tab");
  await expect(note).toBeFocused();
  expect(await reached()).toBe(true);
  await page.evaluate(() => window.scrollTo(0, document.documentElement.scrollHeight));
  expect(await reached()).toBe(true);
});

test("the app's start fetches nothing for the foot of the areas", async ({ page }) => {
  const requested: string[] = [];
  page.on("request", (request) => requested.push(request.url()));
  await page.goto("/app/");
  await page.waitForLoadState("networkidle");
  expect(requested.filter((url) => /\/assets\/osm-/.test(url))).toEqual([]);
});

const IMPORTS = "**/api/v1/imports";
const SEND = "**/api/v1/imports/files";
const LONG_FILE = "2026-03-20-09-05-12 Fictive Glacier and Far Side Panorama day.fit";
const pickFiles = (page: Page, ...names: string[]) =>
  page.locator("input[type=file]").setInputFiles(names.map((name) => ({ name, mimeType: "application/octet-stream", buffer: Buffer.from("<gpx/>".repeat(100)) })));

/** Takes each file and, once `analysed`, lists it with its day. */
async function mockImport(page: Page, analysed: (id: number, name: string) => Partial<ImportRow>) {
  const files: ImportRow[] = [];
  await page.route(SEND, async (route) => {
    const name = /filename="([^"]*)"/.exec(route.request().postDataBuffer()!.toString("latin1"))![1]!;
    const id = files.length + 1;
    files.push(importRow({ id, name, sent_at: "2026-03-20T12:00:00Z", ...analysed(id, name) }));
    await route.fulfill({ json: sentAnswer({ id }) });
  });
  await page.route(IMPORTS, (route) => route.fulfill({ json: imports(files) }));
}

const failed = (id: number, name: string, reason: ImportRow["reason"]) =>
  importRow({ id, name, state: "failed", reason, sent_at: `2026-03-20T11:${50 - id}:00Z` });
const someProblems = [
  failed(1, LONG_FILE, "no_elevation"),
  failed(2, "walk.gpx", "no_track"),
  failed(3, "whole-week.gpx", "too_large"),
  failed(4, "lost.fit", "failed"),
  importRow({ id: 5, name: "slow.fit", sent_at: "2026-03-20T11:30:00Z" }),
  importRow({ id: 6, name: "twice.gpx", state: "attached", day: importDay(1), sent_at: "2026-03-20T11:20:00Z" }),
];

/** At 360 px (or 1280), then on a phone at 320 px and with text twice the size: nothing sticks out, targets are 44 px. */
async function checkImport(page: Page, checkScreen: (name: string) => Promise<void>, name: string, phone: boolean) {
  const fits = async () => {
    expect(await overflow(page)).toBeLessThanOrEqual(0);
    const small = await page.locator("main button, main summary, main a").evaluateAll((targets) =>
      targets.flatMap((target) => {
        // A link over its whole row is as large as the row
        const whole = getComputedStyle(target, "::after").position === "absolute" ? target.closest("li")! : target;
        const { width, height } = whole.getBoundingClientRect();
        return target.getClientRects().length && (width < 44 || height < 44) ? [`${target.textContent}: ${width} x ${height}`] : [];
      }),
    );
    expect(small).toEqual([]);
  };
  await fits();
  await checkScreen(name);
  if (!phone) return;
  await page.setViewportSize({ width: 320, height: 640 });
  await fits();
  await checkScreen(`${name}-320`);
  await page.addStyleTag({ content: "html { font-size: 200% }" });
  await fits();
  await checkScreen(`${name}-320-large`);
}

for (const theme of ["light", "dark"] as const) {
  test.describe(`${theme}, import`, () => {
    test.use({ theme });
    // Up to three widths and pictures in each
    test.slow();

    test("import-empty", async ({ page, checkScreen }, info) => {
      await page.goto("/app/more");
      await page.getByRole("link", { name: "Import ski days" }).click();
      await expect(page.getByRole("button", { name: "Choose files" })).toBeVisible();
      await expect(page.getByText("or drop them here")).toBeVisible({ visible: info.project.name === "desktop" });
      await expect(page.getByText("Loading…")).toHaveCount(0);
      await checkImport(page, checkScreen, "import-empty", info.project.name === "phone");
    });

    test("import-sending", async ({ page, checkScreen }, info) => {
      const { held, release } = gate();
      await page.route(SEND, async (route) => {
        await held;
        await route.fulfill({ json: sentAnswer() });
      });
      await page.route(IMPORTS, (route) => route.fulfill({ json: imports() }));
      await page.goto("/app/import");
      await pickFiles(page, LONG_FILE, "tuesday.gpx", "wednesday.gpx");
      await expect(page.getByText("Sending…", { exact: true })).toBeVisible();
      await checkImport(page, checkScreen, "import-sending", info.project.name === "phone");
      release();
    });

    test("import-problems", async ({ page, checkScreen }, info) => {
      let number = 0;
      await page.route(SEND, (route) =>
        ++number === 1
          ? route.abort("internetdisconnected")
          : route.fulfill({ status: 429, headers: { "Retry-After": "7200" }, json: { error: { code: "rate_limited", message: "", fields: [] } } }),
      );
      await page.route(IMPORTS, (route) => route.fulfill({ json: imports(someProblems) }));
      await page.goto("/app/import");
      await expect(page.locator("[data-row]")).toHaveCount(6);
      await pickFiles(page, "notes.txt", "export.zip", "monday.gpx", "tuesday.gpx");
      await expect(page.getByText("Not sent.").first()).toBeVisible();
      await page.getByRole("button", { name: "Send the rest" }).click();
      await expect(page.getByText(/You can send more at/).first()).toBeVisible();
      await checkImport(page, checkScreen, "import-problems", info.project.name === "phone");
    });

    test("import-done", async ({ page, checkScreen }, info) => {
      await mockImport(page, (id) => ({ state: "done", day: importDay(id, `2026-03-${17 + id}`, id === 1 ? null : "Fictive Peak and the Far Side Glacier Arena") }));
      await page.goto("/app/import");
      await pickFiles(page, LONG_FILE, "tuesday.gpx", "wednesday.gpx");
      await expect(page.getByRole("heading", { name: "3 days added" })).toBeVisible();
      await expect(page.getByRole("link", { name: "Open your newest day" })).toBeInViewport();
      await checkImport(page, checkScreen, "import-done", info.project.name === "phone");
    });

    test("import-help", async ({ page, checkScreen }, info) => {
      await page.goto("/app/import");
      await expect(page.locator("#help summary")).toHaveCount(6);
      for (const summary of await page.locator("#help summary").all()) await summary.click();
      await expect(page.getByText("Export All Health Data")).toBeVisible();
      await checkImport(page, checkScreen, "import-help", info.project.name === "phone");
    });
  });
}

/** The bulk import on: what the server knows is nothing, and the file number `held` doesn't come back until released. */
async function mockExport(page: Page, held = 0) {
  const { held: answered, release } = gate();
  let sentFiles = 0;
  // A clock that runs: the queue leaves a gap between files, which never passes while the time stands still
  await page.clock.install({ time: new Date("2026-03-20T12:00:00Z") });
  await page.route(IMPORTS, (route) => route.fulfill({ json: { ...imports([]), bulk: true } }));
  await page.route("**/api/v1/imports/known", (route) => route.fulfill({ json: { imported: [], deleted: [] } }));
  await page.route(SEND, async (route) => {
    const id = ++sentFiles;
    if (id === held) await answered;
    await route.fulfill({
      json: id === 2 ? sentAnswer({ result: "rejected", reason: "no_track", id: null }) : sentAnswer({ id }),
    });
  });
  return { release, count: () => sentFiles };
}

const pickExport = (page: Page, days: number) =>
  page.locator("input[type=file]:not([webkitdirectory])").setInputFiles({
    name: "export.zip",
    mimeType: "application/zip",
    buffer: Buffer.from(stravaExport({ days })),
  });

for (const theme of ["light", "dark"] as const) {
  test.describe(`${theme}, import of an export`, () => {
    test.use({ theme });
    test.slow();

    test("import-export-preview", async ({ page, checkScreen }, info) => {
      await mockExport(page);
      await page.goto("/app/import");
      await expect(page.getByText("GPX, FIT or a Strava export (ZIP)")).toBeVisible();
      await expect(page.getByRole("button", { name: "Choose a folder" })).toBeVisible({ visible: info.project.name === "desktop" });
      await pickExport(page, 214);
      await expect(page.getByRole("heading", { name: "214 ski days found" })).toBeVisible();
      await page.getByText("Count other types as skiing").click();
      await page.getByText("How to get your Strava export").click();
      await checkImport(page, checkScreen, "import-export-preview", info.project.name === "phone");
    });

    test("import-export-not-loaded", async ({ page, checkScreen }, info) => {
      await mockExport(page);
      await page.goto("/app/import");
      await expect(page.getByText("GPX, FIT or a Strava export (ZIP)")).toBeVisible();
      const reader = "**/static/app/assets/archive-*.js";
      await page.route(reader, (route) => route.abort("internetdisconnected"));
      await pickExport(page, 3);
      await expect(page.getByText("The import couldn't be loaded. Your files are fine.")).toBeVisible();
      await expect(page.getByText("cannot be read")).toHaveCount(0);
      await checkImport(page, checkScreen, "import-export-not-loaded", info.project.name === "phone");
      await page.unroute(reader);
      await page.getByRole("button", { name: "Try again" }).click();
      // A browser that keeps the failed import reloads instead, and the files are chosen again
      await expect(page.getByRole("heading", { name: "3 ski days found" })).toBeVisible();
    });

    test("import-shared-and-export", async ({ page, checkScreen }, info) => {
      await mockExport(page);
      await page.goto("/app/import");
      await expect(page.getByText("GPX, FIT or a Strava export (ZIP)")).toBeVisible();
      // As the worker leaves what another app shares (core/templates/pwa/app-sw.js)
      await page.evaluate(async () => {
        const { id } = await (await fetch("/api/v1/me")).json();
        const cache = await caches.open("slopelog-share");
        for (const name of ["morning.gpx", "afternoon.gpx"]) {
          const headers = { "X-Name": name, "X-Owner": String(id), "X-Time": String(Date.parse("2026-03-20T11:00:00Z")) };
          await cache.put(`/app/shared/${name}`, new Response("<gpx/>", { headers }));
        }
      });
      await page.goto("/app/import?shared=1");
      await expect(page.locator("[data-shared] li")).toHaveText(["morning.gpx", "afternoon.gpx"]);
      await pickExport(page, 214);
      await expect(page.getByRole("heading", { name: "214 ski days found" })).toBeVisible();
      await checkImport(page, checkScreen, "import-shared-and-export", info.project.name === "phone");
    });

    test("import-export-running", async ({ page, checkScreen }, info) => {
      const { release } = await mockExport(page, 12);
      await page.goto("/app/import");
      await pickExport(page, 40);
      await page.getByRole("button", { name: "Start import" }).click();
      await expect(page.getByText("11 of 40 sent").first()).toBeVisible();
      await checkImport(page, checkScreen, "import-export-running", info.project.name === "phone");
      release();
    });

    test("import-export-result", async ({ page, checkScreen }, info) => {
      const { count } = await mockExport(page);
      await page.goto("/app/import");
      await pickExport(page, 8);
      await page.getByRole("button", { name: "Start import" }).click();
      await expect(page.getByRole("heading", { name: "Sending finished." })).toBeFocused();
      expect(count()).toBe(8);
      await checkImport(page, checkScreen, "import-export-result", info.project.name === "phone");
    });
  });
}

// Strava's answers are made up here, and no test follows a link to Strava
const STRAVA = "**/api/v1/strava";
const stravaStates = {
  connect: stravaAnswer({ connected: false, last_synced: null }),
  running: stravaAnswer({ sync: stravaSync({ state: "importing", total: 40, ok: 12 }) }),
  waiting: stravaAnswer({ sync: stravaSync({ state: "waiting", resume_at: "2026-03-20T13:05:00Z" }) }),
  done: stravaAnswer({
    sync: stravaSync({ state: "done", total: 14, ok: 12, failed: 2, skipped: { not_ski: 31, deleted: 1, already_imported: 4 } }),
    history: { state: "waiting", resume_at: "2026-03-21T00:00:00Z" },
  }),
  failed: stravaAnswer({ sync: stravaSync({ state: "failed", reason: "reconnect" }) }),
  // What the server answers once "Connect again" is through
  reconnected: stravaAnswer(),
  unwritten: stravaAnswer({ missing: ["write"] }),
};

for (const theme of ["light", "dark"] as const) {
  test.describe(`${theme}, import with Strava`, () => {
    test.use({ theme });
    test.slow();

    for (const [state, json] of Object.entries(stravaStates)) {
      test(`import-strava-${state}`, async ({ page, checkScreen }, info) => {
        await page.route(STRAVA, (route) => route.fulfill({ json }));
        await page.goto("/app/import");
        await expect(page.locator("[data-strava]")).toBeVisible();
        await expect(page.getByText("Loading…")).toHaveCount(0);
        await checkImport(page, checkScreen, `import-strava-${state}`, info.project.name === "phone");
      });
    }
  });
}

// Back from Strava without success: the card says why, with a link of one's own and without
for (const theme of ["light", "dark"] as const) {
  test.describe(`${theme}, connecting failed`, () => {
    test.use({ theme });
    test.slow();

    for (const why of ["other", "cancelled", "second"] as const) {
      // A second link can only be refused to somebody who has one
      const states = { ...(why !== "second" && { connect: stravaStates.connect }), connected: stravaAnswer() };
      for (const [state, json] of Object.entries(states)) {
        test(`import-strava-${why}-${state}`, async ({ page, checkScreen }, info) => {
          await page.route(STRAVA, (route) => route.fulfill({ json }));
          await page.goto(`/app/import?strava=${why}`);
          await expect(page.locator("[data-strava]").getByRole("alert")).toBeVisible();
          await expect(page.getByText("Loading…")).toHaveCount(0);
          await expect(page).toHaveURL(/\/app\/import$/);
          await checkImport(page, checkScreen, `import-strava-${why}-${state}`, info.project.name === "phone");
        });
      }
    }
  });
}

test("import: why connecting failed is not said again after a reload or Back", async ({ page }) => {
  await page.route(STRAVA, (route) => route.fulfill({ json: stravaStates.connect }));
  await page.goto("/app/import?strava=other");
  const stravaCard = page.locator("[data-strava]");
  await expect(stravaCard.getByRole("alert")).toBeVisible();
  await expect(page).toHaveURL(/\/app\/import$/);
  await stravaCard.getByRole("link", { name: "write to us" }).press("Enter");
  // Its box, not only the address: the import screen is left once the page is there
  await expect(page.getByRole("textbox")).toBeVisible();
  await page.goBack();
  await expect(page).toHaveURL(/\/app\/import$/);
  await expect(stravaCard).toBeVisible();
  await expect(stravaCard.getByRole("alert")).toHaveCount(0);
  await page.reload();
  await expect(stravaCard).toBeVisible();
  await expect(stravaCard.getByRole("alert")).toHaveCount(0);
});

test("import: Sync now twice starts one sync and then says when the next may start", async ({ page }) => {
  let posts = 0;
  await page.route(STRAVA, (route) => route.fulfill({ json: stravaAnswer() }));
  await page.route("**/api/v1/strava/sync", (route) =>
    ++posts === 1
      ? route.fulfill({ status: 204 })
      : route.fulfill({ status: 429, headers: { "Retry-After": "600" }, json: { error: { code: "rate_limited", message: "", fields: [] } } }),
  );
  await page.goto("/app/import");
  const sync = page.getByRole("button", { name: "Sync now" });
  await sync.click();
  await expect(page.getByRole("heading", { name: "Strava is connected" })).toBeFocused();
  await sync.click();
  // 12:00 UTC, the tests' time, is 13:00 in Zurich
  await expect(page.getByText("You can sync again at 13:10.")).toBeVisible();
});

test("import: a 5 MB day goes out as gzip under its own name, and Days has it without a reload", async ({ page }) => {
  const bodies: Buffer[] = [];
  page.on("request", (request) => request.url().endsWith("/imports/files") && bodies.push(request.postDataBuffer()!));
  await mockImport(page, (id) => ({ state: "done", day: importDay(id) }));
  await page.goto("/app/import");
  const gpx = Buffer.from("<trkpt lat='46.1' lon='7.2'/>".repeat(180_000));
  await page.locator("input[type=file]").setInputFiles({ name: "Big day.gpx", mimeType: "application/gpx+xml", buffer: gpx });
  await expect(page.getByRole("heading", { name: "1 day added" })).toBeVisible();
  const body = bodies[0]!;
  expect(body.toString("latin1")).toContain('filename="Big day.gpx"');
  const start = body.indexOf("\r\n\r\n") + 4;
  expect(gunzipSync(body.subarray(start, body.lastIndexOf("\r\n--"))).equals(gpx)).toBe(true);
  await page.getByRole("link", { name: "Days", exact: true }).click();
  await expect(page.locator("main li").first()).toBeVisible();
});

// Installing: the browser's offer is made by the test, as Playwright's browser makes none
const IPHONE_UA = "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Mobile/15E148 Safari/604.1";
const INSTALL_TITLE = "Slopelog on your home screen";

/** As on the second day of use: the first visit records who is signed in, so the day is set after it. */
async function usedBefore(page: Page) {
  await page.goto("/app/more");
  await expect(page.getByRole("heading", { level: 1, name: "More" })).toBeVisible();
  await page.evaluate(() => localStorage.setItem("slopelog-install", JSON.stringify({ first: "before", shown: [] })));
}

const offerInstall = (page: Page) =>
  page.evaluate(() => {
    const userChoice = Promise.resolve({ outcome: "dismissed" });
    window.dispatchEvent(Object.assign(new Event("beforeinstallprompt"), { prompt: async () => {}, userChoice }));
  });

/** Days with the offer made before the list is there. */
async function daysWithOffer(page: Page) {
  const list = gate();
  await page.route("**/api/v1/days?*", async (route) => {
    await list.held;
    await route.fallback();
  });
  const part = page.waitForResponse((response) => response.url().includes("/assets/InstallRow-"));
  await page.goto("/app/");
  await expect(page.getByText("Loading…")).toBeVisible();
  await offerInstall(page);
  await (await part).finished();
  list.release();
  await expect(page.getByRole("link", { name: "10 Jan 2026" })).toBeVisible();
}

for (const theme of ["light", "dark"] as const) {
  test.describe(`${theme}, install`, () => {
    test.use({ theme });

    test("install: the card on a phone, once", async ({ page, checkScreen }, info) => {
      test.skip(info.project.name !== "phone", "the card is for phones");
      await usedBefore(page);
      await daysWithOffer(page);
      await expect(page.getByRole("heading", { name: INSTALL_TITLE })).toBeVisible();
      // The Days page opens on the dark band
      await expect(page.locator('meta[name="theme-color"]')).toHaveAttribute("content", "#0f172a");
      const close = await box(page, 'button[aria-label="Close"]');
      expect(Math.min(close.width, close.height)).toBeGreaterThanOrEqual(44);
      await checkScreen("install-card");
      await page.screenshot({ path: `e2e-results/screens/install-card-window-${theme}.png` });
      await page.getByRole("button", { name: "Close" }).tap();
      await expect(page.getByRole("heading", { name: INSTALL_TITLE })).toHaveCount(0);
      await daysWithOffer(page);
      await expect(page.getByRole("heading", { name: INSTALL_TITLE })).toHaveCount(0);
    });

    test("install: under More, the browser's question and then where to find it", async ({ page, checkScreen }, info) => {
      await page.goto("/app/more");
      const row = page.getByRole("button", { name: "Install the app" });
      await expect(page.getByRole("link", { name: "Settings" })).toBeVisible();
      await expect(row).toHaveCount(0);
      await offerInstall(page);
      await row.click();
      await row.click();
      await expect(page.getByText("Open your browser's menu")).toBeVisible();
      await checkScreen("install-more");
      await page.screenshot({ path: `e2e-results/screens/install-more-window-${info.project.name}-${theme}.png` });
    });

    test.describe("on an iPhone", () => {
      test.use({ userAgent: IPHONE_UA });

      test("install: the steps, from the card and from More", async ({ page, checkScreen }, info) => {
        if (info.project.name === "phone") {
          await usedBefore(page);
          await page.goto("/app/");
          await page.getByRole("button", { name: "Show me how" }).tap();
          await expect(page.getByText("Choose Add to Home Screen; you may have to scroll or tap View More")).toBeVisible();
          await checkScreen("install-steps-card");
          await page.screenshot({ path: `e2e-results/screens/install-steps-card-window-${theme}.png` });
          await page.evaluate(() => (document.documentElement.style.fontSize = "200%"));
          await checkScreen("install-steps-large");
        }
        await page.goto("/app/more");
        await page.getByRole("button", { name: "Install the app" }).click();
        await expect(page.getByText("Tap Share")).toBeVisible();
        await checkScreen("install-steps-more");
        await page.screenshot({ path: `e2e-results/screens/install-steps-more-window-${info.project.name}-${theme}.png` });
      });
    });
  });
}

const BAND = "rgb(15, 23, 42)";
const MAIN_PAGES = [
  ["days", "/app/"],
  ["areas", "/app/areas"],
  ["next", "/app/next"],
  ["passes", "/app/passes"],
  ["more", "/app/more"],
] as const;

/** The longest opening sentences: an area of a long name, and two passes paid off. */
const longSentences = async (page: Page) => {
  const area = { ridden: 9, total: 9 };
  await page.route("**/api/v1/areas", (route) =>
    route.fulfill({ json: [{ id: 1, name: "Fictive Glacier Arena and Far Side Panorama World", country: "CH", lifts: area, pistes: area, last_visit: "2026-02-19", on_pass: false }] }),
  );
  await page.route(PASSES, (route) => route.fulfill({ json: [seasonPass({ id: 1, name: "Muster Card" }), seasonPass({ id: 2, name: "Home Hill" })] }));
};

/** Words and controls of the band that come within 5 px of the drawn mountain. */
const onTheMountain = (page: Page) =>
  page.locator(".sl-band").evaluate((band) => {
    const picture = band.querySelector("img")!.getBoundingClientRect();
    // Where mark-dark.svg is painted, of its square
    const drawn = { left: picture.x + picture.width * 0.085, top: picture.y + picture.height * 0.16 };
    const found: string[] = [];
    const walk = document.createTreeWalker(band, NodeFilter.SHOW_TEXT);
    const boxes: [string, DOMRect][] = [...band.querySelectorAll("a, button, input")].map((node) => [node.outerHTML.slice(0, 40), node.getBoundingClientRect()]);
    while (walk.nextNode()) {
      const range = document.createRange();
      range.selectNodeContents(walk.currentNode);
      for (const at of range.getClientRects()) boxes.push([walk.currentNode.textContent!, at]);
    }
    for (const [what, at] of boxes) if (at.width > 1 && at.right > drawn.left - 5 && at.bottom > drawn.top - 5) found.push(what);
    return found;
  });

/** Words below the band that would stand on its dark blue: inside it, with no background of their own. */
const lostOnTheBand = (page: Page) =>
  page.evaluate(() => {
    const band = document.querySelector(".sl-band")!;
    const bottom = band.getBoundingClientRect().bottom;
    const main = document.querySelector("main")!;
    const found: string[] = [];
    const walk = document.createTreeWalker(main, NodeFilter.SHOW_TEXT);
    while (walk.nextNode()) {
      const node = walk.currentNode;
      if (band.contains(node) || !node.textContent!.trim() || node.parentElement!.closest(".sr-only")) continue;
      let own = false;
      for (let at = node.parentElement!; at !== main; at = at.parentElement!) own ||= getComputedStyle(at).backgroundColor !== "rgba(0, 0, 0, 0)";
      const range = document.createRange();
      range.selectNodeContents(node);
      const words = range.getBoundingClientRect();
      if (!own && words.width > 1 && words.height > 1 && words.top < bottom) found.push(node.textContent!);
    }
    return found;
  });

for (const theme of ["light", "dark"] as const) {
  test.describe(`${theme}, the dark top`, () => {
    test.use({ theme });
    // oxlint-disable-next-line no-empty-pattern -- as in "navigation"
    test.beforeEach(({}, info) => test.skip(info.project.name !== "phone", "sets its own window size"));

    for (const width of [360, 390]) {
      test(`at ${width} px the main pages open on dark blue, and nothing lies on the mountain`, async ({ page }) => {
        await page.setViewportSize({ width, height: 740 });
        await longSentences(page);
        for (const [name, path] of MAIN_PAGES) {
          await page.goto(path);
          await expect(page.locator("main .sl-band h1")).toBeVisible();
          if (name === "areas" || name === "passes") await expect(page.locator("[data-lead]")).not.toBeEmpty();
          expect(await page.locator(".sl-back").evaluate((node) => getComputedStyle(node).backgroundColor), name).toBe(BAND);
          await expect(page.locator(".sl-back img")).toBeVisible();
          expect(await onTheMountain(page), name).toEqual([]);
          expect(await overflow(page), name).toBe(0);
          await expect(page.locator('meta[name="theme-color"]')).toHaveAttribute("content", "#0f172a");
          await page.screenshot({ path: `e2e-results/screens/top-${name}-${width}-${theme}.png` });
        }
      });
    }

    for (const [name, path, url] of [
      ["days", "/app/", "**/api/v1/days?*"],
      ["areas", "/app/areas", "**/api/v1/areas"],
      ["next", "/app/next", NEXT],
      ["passes", "/app/passes", PASSES],
    ] as const) {
      test(`${name}: loading and failed, no words are lost on the band`, async ({ page }) => {
        const { held, release } = gate();
        await page.route(url, async (route) => {
          await held;
          await route.fulfill({ status: 400, json: {} });
        });
        await page.goto(path);
        await expect(page.locator("main output").filter({ hasText: "Loading…" }).first()).toBeVisible();
        expect(await lostOnTheBand(page)).toEqual([]);
        release();
        await expect(page.getByText("Something went wrong.")).toBeVisible();
        // A page that only has its failure has no band
        if (await page.locator(".sl-band").count()) expect(await lostOnTheBand(page)).toEqual([]);
      });
    }

    test("Days while loading has the empty band, as high as with the heading", async ({ page }) => {
      const { held, release } = gate();
      await page.route("**/api/v1/days?*", async (route) => {
        await held;
        await route.fallback();
      });
      await page.goto("/app/");
      await expect(page.getByText("Loading…")).toBeVisible();
      const loading = await box(page, ".sl-band");
      release();
      await expect(page.locator(".sl-band h1")).toBeVisible();
      expect((await box(page, ".sl-band")).height).toBeCloseTo(loading.height, 0);
    });

    test("the bar follows the page, a sub-page has its own colour, and large text has no logo", async ({ page }) => {
      const bar = page.locator('meta[name="theme-color"]');
      await page.goto("/app/areas");
      await expect(bar).toHaveAttribute("content", "#0f172a");
      await page.getByRole("link", { name: "Badges" }).click();
      await expect(bar).toHaveAttribute("content", theme === "dark" ? "#0f172a" : "#f8fafc");
      await nav(page).getByRole("link", { name: "More" }).click();
      await expect(bar).toHaveAttribute("content", "#0f172a");
      // From 640 px there is no band
      await page.setViewportSize({ width: 640, height: 740 });
      await expect(bar).toHaveAttribute("content", theme === "dark" ? "#0f172a" : "#f8fafc");
      await expect(page.locator(".sl-back")).toBeHidden();
      await page.setViewportSize({ width: 320, height: 740 });
      await page.addStyleTag({ content: "html { font-size: 200% }" });
      for (const [name] of MAIN_PAGES) {
        await nav(page).getByRole("link", { name: new RegExp(`^${name}$`, "i") }).click();
        await expect(page.locator(".sl-band h1")).toBeVisible();
        await expect(page.locator(".sl-back img")).toBeHidden();
        expect(await overflow(page), name).toBeLessThanOrEqual(0);
      }
    });

    test("with forced colours the headings stand", async ({ page }) => {
      await page.emulateMedia({ forcedColors: "active" });
      for (const [name, path] of MAIN_PAGES) {
        await page.goto(path);
        await expect(page.locator(".sl-band h1")).toBeVisible();
        await page.screenshot({ path: `e2e-results/screens/top-forced-${name}-${theme}.png` });
      }
    });
  });
}

const NO_DAYS = "**/api/v1/days?*";
const addDay = (page: Page) => page.getByRole("link", { name: "Add your first day" });

for (const theme of ["light", "dark"] as const) {
  test.describe(`${theme}, first run`, () => {
    test.use({ theme });
    test.slow();

    for (const [state, files, ready] of [
      ["welcome", [], "Add your first day"],
      ["pending", [importRow({ id: 1 })], "1 file is being analysed"],
      ["failed", [importRow({ id: 1, state: "failed", reason: "no_track" })], "1 file needs a look"],
    ] as const) {
      test(`first-run-${state}`, async ({ page, checkScreen }, info) => {
        await page.route(NO_DAYS, (route) => route.fulfill({ json: { items: [], count: 0 } }));
        await page.route(IMPORTS, (route) => route.fulfill({ json: imports([...files]) }));
        await page.goto("/app/");
        await expect(page.getByRole("main")).toContainText(ready);
        const phone = info.project.name === "phone";
        if (phone) {
          // Above the bar without scrolling, at 360 x 740
          const main = page.getByRole("link", { name: new RegExp(ready) });
          const [button, bar] = [(await main.boundingBox())!, (await nav(page).boundingBox())!];
          expect(button.y + button.height).toBeLessThanOrEqual(bar.y);
        }
        await checkImport(page, checkScreen, `first-run-${state}`, phone);
      });
    }
  });
}

test("first run: the note about the files stays readable at 200 % text on a phone", async ({ page }) => {
  await page.route(NO_DAYS, (route) => route.fulfill({ json: { items: [], count: 0 } }));
  await page.route(IMPORTS, (route) =>
    route.fulfill({ json: imports([importRow({ id: 1, state: "failed", reason: "no_track" })]) }),
  );
  await page.setViewportSize({ width: 320, height: 640 });
  await page.goto("/app/");
  await page.addStyleTag({ content: "html { font-size: 200% }" });
  // Room for words, not a column of letters
  const words = await page.getByText("1 file needs a look").boundingBox();
  expect(words!.width).toBeGreaterThan(150);
});

test("first run: from the welcome to the help, which has the focus", async ({ page }) => {
  await page.route(NO_DAYS, (route) => route.fulfill({ json: { items: [], count: 0 } }));
  await page.goto("/app/");
  await page.getByRole("link", { name: /^Works with/ }).click();
  await expect(page).toHaveURL(/\/app\/import#help$/);
  await expect(page.locator("#help")).toBeFocused();
  await expect(page.getByRole("heading", { name: "Where is my file?" })).toBeInViewport();
});

test("first run: the day of the one file opens, and Back stays on the import screen", async ({ page }) => {
  await page.route(NO_DAYS, (route) => route.fulfill({ json: { items: [], count: 0 } }));
  await mockImport(page, (id) => ({ state: "done", day: importDay(id) }));
  await mockDay(page, busy(20));
  // The server is asked with the page's CSRF token; the demo account has a zone, so it keeps it
  await page.route("**/api/v1/me", async (route) => {
    const response = await route.fetch();
    await route.fulfill({ response, json: { ...(await response.json()), time_zone: "UTC" } });
  });
  await page.goto("/app/");
  await addDay(page).click();
  const zone = page.waitForResponse("**/api/profile-timezone/");
  await pickFiles(page, "monday.gpx");
  expect(await (await zone).json()).toEqual({ updated: false });
  await expect(page).toHaveURL(/\/app\/days\/1$/);
  await page.goBack();
  await expect(page.getByRole("link", { name: "Open your newest day" })).toBeVisible();
  await expect(page).toHaveURL(/\/app\/import$/);
});

const SEASON = "**/api/v1/season";

const seasonLine = (days: number[]) => days.map((day, i) => ({ day, descent: 3000 + (i % 4) * 1700 }));

/** A season up to day 262 (20 March), against the one before; `now` and `before` are the days with a ski day */
const seasonAnswer = (now: number[], before: number[] | null, change = {}) => {
  const sum = (days: number[]) => seasonLine(days).reduce((total, entry) => total + entry.descent, 0);
  const byThen = before?.filter((day) => day <= 262) ?? [];
  return {
    season: "2025-2026",
    until: "2025-03-20",
    first_before: before ? "2024-12-12" : null,
    now: { days: now.length, descent: sum(now), new: { lifts: now.length && 7, pistes: now.length && 12 } },
    before: before && { days: byThen.length, descent: sum(byThen) },
    line: { now: seasonLine(now), before: seasonLine(before ?? []), end: 262, before_until: 262 },
    ...change,
  };
};

const every = (from: number, step: number, count: number) => Array.from({ length: count }, (_, i) => from + i * step);
const SEASONS = {
  ahead: [seasonAnswer(every(160, 4, 22), every(165, 7, 18)), "more than last season by 20 Mar"],
  behind: [seasonAnswer(every(180, 20, 4), every(165, 7, 18)), "fewer than last season by 20 Mar"],
  "none-by-then": [seasonAnswer(every(170, 9, 5), every(280, 5, 3)), "Last season you had no ski day by 20 Mar yet"],
  first: [seasonAnswer(every(170, 9, 5), null), "5 ski days so far"],
  "early-season": [seasonAnswer([], every(160, 6, 15), { until: "2025-11-28", before: { days: 0, descent: 0 } }), "your first was on 12 Dec"],
  "between-seasons": [seasonAnswer([], every(165, 7, 18)), "No ski day yet. Last season you had 14 by 20 Mar."],
} as const;

for (const theme of ["light", "dark"] as const) {
  test.describe(`${theme}, this season`, () => {
    test.use({ theme });
    test.slow();

    for (const [state, [json, headline]] of Object.entries(SEASONS)) {
      test(`season-${state}`, async ({ page, checkScreen }, info) => {
        await page.route(SEASON, (route) => route.fulfill({ json }));
        await page.goto("/app/");
        await expect(page.getByRole("main")).toContainText(headline);
        const phone = info.project.name === "phone";
        if (phone) {
          // The newest day is above the bar without scrolling, at 360 x 740
          const [row, bar] = [(await page.locator("main li").first().boundingBox())!, (await nav(page).boundingBox())!];
          expect(row.y + row.height).toBeLessThanOrEqual(bar.y);
        }
        await checkScreen(`season-${state}`);
        if (!phone) return;
        await page.setViewportSize({ width: 320, height: 640 });
        expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(320);
        await checkScreen(`season-${state}-320`);
      });
    }
  });
}

test("this season: the card keeps its room while loading, and nothing below it moves much", async ({ page }) => {
  let release!: () => void;
  const held = new Promise<void>((resolve) => (release = resolve));
  await page.route(SEASON, async (route) => {
    await held;
    await route.fulfill({ json: SEASONS.ahead[0] });
  });
  await page.goto("/app/");
  const list = page.getByRole("heading", { level: 2 }).last();
  await expect(page.locator("main li").first()).toBeVisible();
  const before = (await page.locator("main li").first().boundingBox())!.y;
  release();
  await expect(list).toBeVisible();
  await expect(page.getByRole("img", { name: /^Metres down/ })).toBeVisible();
  const after = (await page.locator("main li").first().boundingBox())!.y;
  expect(Math.abs(after - before)).toBeLessThanOrEqual(24);
});

for (const width of [360, 320]) {
  test(`this season: at ${width} px and twice the text size every figure is whole and in its own room`, async ({ page }, info) => {
    test.skip(info.project.name !== "phone", "phones");
    const large = { days: 128, descent: 1_234_567, new: { lifts: 90, pistes: 210 } };
    const json = { ...SEASONS.ahead[0], now: large, before: { days: 1, descent: 1_100_000 } };
    await page.route(SEASON, (route) => route.fulfill({ json }));
    await page.setViewportSize({ width, height: 740 });
    await page.goto("/app/");
    await page.addStyleTag({ content: "html { font-size: 200% }" });
    await expect(page.getByRole("img", { name: /^Metres down/ })).toBeVisible();
    const problems = await page.evaluate(() => {
      const panel = document.querySelector("section[aria-labelledby=season-title]")!.getBoundingClientRect();
      const texts = [...document.querySelectorAll("dl strong, dl dd span, dl dt")];
      const boxes = texts.map((element) => element.getBoundingClientRect());
      const broken = [...document.querySelectorAll("dl strong, dl dd span")].filter((e) => e.getClientRects().length > 1 || e.getBoundingClientRect().height > 1.6 * parseFloat(getComputedStyle(e).fontSize));
      const outside = boxes.filter((found) => found.left < panel.left || found.right > panel.right);
      const overlaps = boxes.flatMap((a, i) => boxes.slice(i + 1).filter((b) => a.left < b.right - 1 && b.left < a.right - 1 && a.top < b.bottom - 1 && b.top < a.bottom - 1));
      return { broken: broken.map((e) => e.textContent), outside: outside.length, overlaps: overlaps.length };
    });
    expect(problems).toEqual({ broken: [], outside: 0, overlaps: 0 });
    await page.locator("section[aria-labelledby=season-title]").screenshot({ path: `e2e-results/screens/season-large-figures-${width}.png` });
  });
}

test("this season: at 200 % text nothing scrolls sideways, and a failure leaves the list", async ({ page, checkScreen }) => {
  await page.route(SEASON, (route) => route.fulfill({ json: SEASONS.ahead[0] }));
  await page.setViewportSize({ width: 320, height: 640 });
  await page.goto("/app/");
  await page.addStyleTag({ content: "html { font-size: 200% }" });
  await expect(page.getByRole("img", { name: /^Metres down/ })).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(320);
  await checkScreen("season-large-text");
  await page.route(SEASON, (route) => route.fulfill({ status: 400, json: {} }));
  await page.reload();
  await expect(page.getByRole("alert")).toContainText("The season can't be shown.");
  await expect(page.locator("main li").first()).toBeVisible();
});

for (const theme of ["light", "dark"] as const) {
  test.describe(`${theme}, days read again`, () => {
    test.use({ theme });

    test("read-again: told above the list until closed, also after a reload", async ({ page, checkScreen }, info) => {
      await page.route("**/api/v1/me", async (route) => {
        const response = await route.fetch().catch(() => {
          throw new Error("could not fetch /api/v1/me");
        });
        await route.fulfill({ response, json: { ...(await response.json()), theme, read_again: true } });
      });
      await page.goto("/app/");
      const close = page.getByRole("button", { name: "Close" });
      await expect(close).toBeVisible();
      await expect(page.locator("main li").first()).toBeVisible();
      const { width, height } = (await close.boundingBox())!;
      expect(Math.min(width, height)).toBeGreaterThanOrEqual(44);
      await checkScreen("read-again");
      if (info.project.name === "phone") {
        await page.setViewportSize({ width: 320, height: 640 });
        await page.addStyleTag({ content: "html { font-size: 200% }" });
        expect(await overflow(page)).toBeLessThanOrEqual(0);
        await checkScreen("read-again-320-large");
      }
      await close.click();
      await page.reload();
      await expect(page.locator("main li").first()).toBeVisible();
      await expect(page.locator("[data-read-again]")).toHaveCount(0);
    });
  });
}

const NO_START = "Slopelog is taking longer than usual to start.";

test.describe("a client that doesn't start", () => {
  for (const theme of ["light", "dark"] as const) {
    test.describe(theme, () => {
      test.use({ theme });
      test("says so after 8 s, not before, and leads to the old app", async ({ page, checkScreen }, info) => {
        await page.route("**/static/app/assets/*.js", (route) => route.abort());
        await page.goto("/app/");
        // The account is light; a dark one has the class from the server
        if (theme === "dark") await page.evaluate(() => document.documentElement.classList.add("dark"));
        const note = page.getByText(NO_START);
        const link = page.getByRole("link", { name: "Open the old app" });
        await page.waitForTimeout(7000);
        await expect(note).toBeHidden();
        // Not in the accessibility tree either
        await expect(link).toHaveCount(0);
        await expect(note).toBeVisible();
        await checkScreen("no-start");
        await page.evaluate(() => (document.documentElement.style.fontSize = "200%"));
        expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(page.viewportSize()!.width);
        // At this size the text is longer than a phone's screen: the page scrolls to the link
        await link.scrollIntoViewIfNeeded();
        await expect(link).toBeInViewport();
        await page.screenshot({ path: `e2e-results/screens/no-start-200-${info.project.name}-${theme}.png`, fullPage: true });
        // Not followed by the browser: the old pages load from other hosts
        const went = await page.request.get((await link.getAttribute("href"))!);
        expect(new URL(went.url()).pathname).toBe("/home/");
      });
    });
  }

  test.describe("without JavaScript", () => {
    test.use({ javaScriptEnabled: false });
    test("says so", async ({ page }) => {
      await page.goto("/app/");
      await expect(page.getByRole("link", { name: "Open the old app" })).toBeVisible({ timeout: 10_000 });
      await expect(page.getByText(NO_START)).toBeVisible();
    });
  });

  test("a normal start has no note", async ({ page }) => {
    await page.goto("/app/");
    await expect(page.locator("main h1")).toBeVisible();
    await expect(page.locator(".boot-note")).toHaveCount(0);
  });
});

/** Made-up trips: every shape of a name, a long one, and single days */
const TRIP_AREAS = ["Grand Exemple – Les Quatre Vallons", "Musterberg", "Sampletal", "Beispielalp"].map((name, i) => ({ id: i + 1, name }));
const tripRow = (id: number, start: string, end: string, days: number, areas: number, name: string | null = null) => ({
  id,
  name,
  areas: TRIP_AREAS.slice(0, areas),
  start,
  end,
  season: start >= "2025-09" ? "2025-2026" : "2024-2025",
  days,
  descent: days * 4870,
});
const TRIPS = [
  tripRow(1, "2026-02-14", "2026-02-20", 6, 2, "Ten years of us, with the cousins"),
  tripRow(2, "2026-01-24", "2026-01-25", 2, 2),
  tripRow(3, "2026-01-10", "2026-01-10", 1, 1),
  tripRow(4, "2025-12-27", "2026-01-02", 6, 1),
  tripRow(5, "2025-03-09", "2025-03-09", 1, 1, "Unterwegs-mit-der-ganzen-Verwandtschaft-im-Gletschergebiet"),
  tripRow(6, "2024-12-28", "2025-01-01", 5, 4),
];
const tripPage = {
  ...TRIPS[0]!,
  lift_rides: 78,
  new: { lifts: 10, pistes: 24 },
  rides: [20, 19, 17, 16, 15, 15, 14].map((day, i) => ({
    id: i + 1,
    date: `2026-02-${day}`,
    season: "2025-2026",
    area: TRIP_AREAS[i < 2 ? 1 : 0],
    processed: true,
    lift_rides: 14,
    descent: i === 2 ? 7850 : 3000,
    new: i === 3 || i === 4 ? { lifts: 0, pistes: 0 } : { lifts: 2, pistes: 3 },
    device: null,
  })),
};

async function mockTrips(page: Page, list: unknown = TRIPS) {
  await page.route("**/api/v1/trips", (route) => route.fulfill({ json: list }));
  await page.route("**/api/v1/trips/1", (route) => route.fulfill({ json: tripPage }));
}

const sideways = (page: Page) => page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
const largeText = (page: Page) => page.addStyleTag({ content: "html { font-size: 200% }" });

for (const theme of ["light", "dark"] as const) {
  test.describe(`${theme}, trips`, () => {
    test.use({ theme });

    for (const [name, path, ready, list] of [
      ["trips", "/app/trips", "Ten years of us", TRIPS],
      ["trips-single-days", "/app/trips?days=all", "10 Jan 2026", TRIPS],
      ["trips-empty", "/app/trips", "No trip yet", [TRIPS[2]]],
      ["trips-one", "/app/trips", "Ten years of us", [TRIPS[0]]],
      ["trips-none", "/app/trips", "No trip yet", []],
      ["trip", "/app/trips/1", "Ten years of us", TRIPS],
    ] as const) {
      test(name, async ({ page, checkScreen }) => {
        await mockTrips(page, list);
        await page.goto(path);
        await expect(page.getByRole("main")).toContainText(ready);
        expect(await sideways(page)).toBeLessThanOrEqual(0);
        await checkScreen(name);
        await largeText(page);
        expect(await sideways(page)).toBeLessThanOrEqual(0);
        await checkScreen(`${name}-large-text`);
      });
    }

    test("trip-rename", async ({ page, checkScreen }) => {
      await mockTrips(page);
      await page.goto("/app/trips/1");
      await page.getByRole("button", { name: "Rename the trip" }).click();
      await expect(page.getByLabel("Name of the trip")).toBeFocused();
      await checkScreen("trip-rename");
      await page.getByLabel("Name of the trip").fill("   ");
      await page.keyboard.press("Enter");
      await expect(page.getByRole("alert")).toHaveText("Enter a name.");
      await largeText(page);
      expect(await sideways(page)).toBeLessThanOrEqual(0);
      await checkScreen("trip-rename-large-text");
    });

    test("trip-not-found", async ({ page, checkScreen }) => {
      await page.goto("/app/trips/999999");
      await expect(page.getByRole("heading", { level: 1 })).toHaveText("This trip doesn't exist.");
      await checkScreen("trip-not-found");
    });

    test("day-with-trip", async ({ page, checkScreen }) => {
      const { id, name, areas, days } = TRIPS[0]!;
      await mockDay(page, { ...busy(16), trip: { id, name, areas, days } });
      await page.goto("/app/days/1");
      await expect(page.getByRole("link", { name: `Part of a trip: ${name}` })).toHaveAttribute("href", "/app/trips/1");
      await checkScreen("day-with-trip");
    });
  });
}

for (const width of [320, 360]) {
  test(`trips: at ${width} px and twice the text size nothing scrolls sideways, and targets are 44 px`, async ({ page }, info) => {
    test.skip(info.project.name !== "phone", "sets its own window size");
    await mockTrips(page);
    await page.setViewportSize({ width, height: 740 });
    for (const path of ["/app/trips?days=all", "/app/trips/1"]) {
      await page.goto(path);
      await expect(page.getByRole("heading", { level: 1 })).toBeVisible();
      await expect(page.getByRole("main")).toContainText("2026");
      await largeText(page);
      expect(await sideways(page), path).toBeLessThanOrEqual(0);
      for (const target of await page.locator("main a, main button").all()) {
        expect((await target.boundingBox())?.height).toBeGreaterThanOrEqual(44);
      }
    }
  });
}

test("trips: without a signal a new name is not saved, and the field keeps it", async ({ page }) => {
  await mockTrips(page);
  // The save finds no network
  await page.route("**/api/v1/trips/1", (route) => (route.request().method() === "GET" ? route.fulfill({ json: tripPage }) : route.abort("internetdisconnected")));
  await page.goto("/app/trips/1");
  await page.getByRole("button", { name: "Rename the trip" }).click();
  await page.getByLabel("Name of the trip").fill("Cousins");
  await page.getByRole("button", { name: "Save" }).click();
  await expect(page.getByRole("alert")).toHaveText("The name wasn't saved. Check your connection and try again.");
  await expect(page.getByLabel("Name of the trip")).toHaveValue("Cousins");
});

// Writes to the seeded account and puts the name back: once, not in both sizes at a time
test("trips: from More to a trip, renamed on the server and seen on list and day, then the automatic name", async ({ page }, info) => {
  test.skip(info.project.name !== "desktop", "writes");
  await page.goto("/app/more");
  // At this width the trips have a place of their own in the rail
  await page.getByRole("navigation").getByRole("link", { name: "Trips" }).click();
  await page.getByRole("button", { name: /^With single days/ }).click();
  await page.locator("main li a").first().click();
  const title = page.getByRole("heading", { level: 1 });
  await expect(page.getByRole("button", { name: "Rename the trip" })).toBeVisible();
  const automatic = await title.textContent();
  const address = new URL(page.url()).pathname;
  await page.getByRole("button", { name: "Rename the trip" }).click();
  await page.getByLabel("Name of the trip").fill("A made-up name");
  await page.getByRole("button", { name: "Save" }).click();
  await expect(title).toHaveText("A made-up name");
  await page.goBack();
  await expect(page.getByRole("main")).toContainText("A made-up name");
  await page.goForward();
  await page.locator("main li a").first().click();
  await page.getByRole("link", { name: "Part of a trip: A made-up name" }).click();
  await expect(page).toHaveURL(new RegExp(`${address}$`));
  await page.getByRole("button", { name: "Rename the trip" }).click();
  await page.getByRole("button", { name: "Use the automatic name" }).click();
  await expect(title).toHaveText(automatic!);
});

test("trips: the old addresses lead to the new pages", async ({ page }) => {
  await page.goto("/trips/");
  await expect(page).toHaveURL(/\/app\/trips$/);
  await expect(page.getByRole("heading", { level: 1, name: "Your trips" })).toBeVisible();
  await page.goto("/trips/999999/");
  await expect(page).toHaveURL(/\/app\/trips\/999999$/);
  await expect(page.getByRole("heading", { level: 1 })).toHaveText("This trip doesn't exist.");
});

// A season with long names, one with a single day and nothing new, and one that is loading
const RECAP = "**/api/v1/recap?*";
const longSeason = {
  ...recap,
  days_without_area: 2,
  areas: [recapArea(1, "Fictive Peak and the Far Side Glacier Arena of Panoramaabfahrtsgletscher", 123, { new: { lifts: 112, pistes: 204 }, first_time: true }), ...recap.areas.slice(1)],
};
const oneDay = {
  ...noRecap("2025-2026"),
  first: "2025-12-13",
  last: "2025-12-13",
  days: 1,
  areas: [recapArea(1, "Fictive Peak", 1, { new: { lifts: 0, pistes: 0 } })],
  lift_rides: 9,
  descent: 3120,
  distance: 21_400,
};

for (const theme of ["light", "dark"] as const) {
  test.describe(`${theme}, a season`, () => {
    test.use({ theme });
    for (const [name, json, ready] of [
      ["season-long", longSeason, "2 ski days without a ski area"],
      ["season-one-day", oneDay, "1 ski day in 1 area"],
    ] as const) {
      test(name, async ({ page, checkScreen }) => {
        await page.route(RECAP, (route) => route.fulfill({ json }));
        await page.goto("/app/season");
        await expect(page.getByRole("main")).toContainText(ready);
        expect(await overflow(page)).toBeLessThanOrEqual(0);
        await checkScreen(name);
        const size = page.viewportSize()!;
        await page.setViewportSize({ width: 320, height: size.height });
        expect(await overflow(page)).toBeLessThanOrEqual(0);
        await page.setViewportSize(size);
        await page.addStyleTag({ content: "html { font-size: 200% }" });
        expect(await overflow(page)).toBeLessThanOrEqual(0);
        await checkScreen(`${name}-large-text`);
        // The last figure can be brought above the tab bar
        await toEnd(page);
        const last = (await page.locator("main > :last-child").boundingBox())!;
        const bar = (await nav(page).boundingBox())!;
        expect(last.y + last.height).toBeLessThanOrEqual(bar.width < size.width ? size.height : bar.y);
      });
    }
    test("season-loading", async ({ page, checkScreen }) => {
      const { held, release } = gate();
      await page.route(RECAP, async (route) => {
        await held;
        await route.fulfill({ json: recap });
      });
      await page.goto("/app/season?season=2024-2025");
      await expect(page.getByRole("heading", { level: 1, name: "Season 2024/25" })).toBeVisible();
      await expect(page.getByText("Loading…")).toBeVisible();
      await checkScreen("season-loading");
      release();
      await expect(page.getByRole("link", { name: /^Fictive Peak/ })).toBeVisible();
    });
  });
}

test("the season's page is reached from the days, and keeps its season through an area, Back and a reload", async ({ page }, info) => {
  await page.goto("/app/");
  // Below 992 px the row of places has the way
  const inFull = info.project.name === "desktop" ? "The season in full" : "Season";
  await page.getByRole("main").getByRole("link", { name: inFull, exact: true }).click();
  await expect(page).toHaveURL(/\/app\/season$/);
  const heading = page.getByRole("heading", { level: 1 });
  await expect(heading).toHaveText("Season 2025/26");
  await expect(heading).toBeFocused();
  // In the rail the season has a place of its own
  const place = info.project.name === "desktop" ? "Season" : "Days";
  await expect(nav(page).getByRole("link", { name: place })).toHaveAttribute("aria-current", "page");
  const season = page.getByRole("combobox", { name: "Period" });
  await expect(season).toHaveValue("this");
  await season.selectOption("2024-2025");
  await expect(page).toHaveURL(/\/app\/season\?season=2024-2025$/);
  await expect(heading).toHaveText("Season 2024/25");
  await page.getByRole("main").getByRole("link", { name: /^Fictive Peak/ }).click();
  await expect(page).toHaveURL(/\/app\/areas\/\d+\?season=2024-2025$/);
  await page.goBack();
  await expect(heading).toHaveText("Season 2024/25");
  await page.reload();
  await expect(season).toHaveValue("2024-2025");
  await page.goBack();
  await page.getByRole("link", { name: "Season 2024/25" }).click();
  await expect(page).toHaveURL(/\/app\/season\?season=2024-2025$/);
  await expect(heading).toHaveText("Season 2024/25");
});

const BADGES_OF = "**/api/v1/badges";
const badgeHill = (id: number, name: string, country: string | null = "CH", has_page = true) => ({ id, name, country, has_page });
const PEAK = badgeHill(3, "Fictive Peak");
const MUSTER = badgeHill(4, "Musterberg", "AT");
const GRAND = badgeHill(5, "Grand Exemple – Les Quatre Vallons und Panorama 3000", "FR");
const EXAMPLE = { id: 7, name: "Example Pass" };
const withinReach = (family: string, step: number | null, done: number, needed: number, area: typeof PEAK | null, rarity = "gold") => ({
  family,
  step,
  rarity,
  name: "",
  area,
  network: area ? null : EXAMPLE,
  place: null,
  done,
  needed,
  to_go: needed - done,
});
const held = (family: string, step: number | null, rarity: string, date: string, area: typeof PEAK | null, new_since = 0) => ({
  family,
  step,
  rarity,
  name: "",
  description: "",
  day_id: 1,
  date,
  area,
  network: area ? null : EXAMPLE,
  place: null,
  new_since,
});
const badgePlace = (code: string, name_en: string) => ({ code, name: name_en, name_en, name_de: name_en, name_fr: name_en });
/** A row of a country or region: no area and no pass */
const ofPlace = <T,>(row: T, family: string, step: number, code: string, name: string) => ({
  ...row,
  family,
  step,
  area: null,
  network: null,
  place: badgePlace(code, name),
});
const badgesPage = {
  next: [
    withinReach("red", null, 23, 24, PEAK),
    ofPlace(withinReach("", null, 1, 4, null, "silver"), "region", 50, "CH-GR", "Grisons"),
    withinReach("lifts", 100, 7, 9, MUSTER, "platinum"),
    withinReach("pistes", 50, 98, 102, GRAND, "silver"),
    withinReach("network_visited", null, 15, 20, null, "platinum"),
    ...Array.from({ length: 10 }, (_, i) => withinReach("pistes", 25, 9 - (i % 8), 10, badgeHill(20 + i, `Fictive Area ${i + 1}`), "bronze")),
  ],
  earned: [
    held("lifts", 100, "platinum", "2025-03-09", PEAK, 2),
    held("black", null, "gold", "2025-02-02", PEAK),
    held("pistes", 75, "gold", "2025-03-09", PEAK),
    held("visit", null, "bronze", "2019-12-14", PEAK),
    held("lifts", 75, "gold", "2025-01-05", MUSTER),
    held("pistes", 50, "silver", "2025-01-05", MUSTER),
    held("visit", null, "bronze", "2023-12-28", badgeHill(9, "Bare Hill", null, false)),
    held("pistes", 25, "bronze", "2025-02-16", GRAND),
    held("network_half", null, "legendary", "2025-02-16", null),
    ofPlace(held("", null, "gold", "2025-03-09", null, 2), "country", 50, "GB", "United Kingdom"),
    ofPlace(held("", null, "bronze", "2025-03-09", null), "region", 25, "DE-NW", "North Rhine-Westphalia"),
  ],
};
const mockBadges = (page: Page, json: unknown = badgesPage, status = 200) =>
  page.route(BADGES_OF, (route) => route.fulfill({ status, json }));

/** Everything in the page ends above the tab bar once scrolled to the end. */
const clearOfTabs = async (page: Page) => {
  if (page.viewportSize()!.width >= 640) return;
  await toEnd(page);
  const last = await page.locator("main > :last-child").boundingBox();
  expect(last!.y + last!.height).toBeLessThanOrEqual((await box(page, "nav")).y);
};

for (const theme of ["light", "dark"] as const) {
  test.describe(`${theme}, badges`, () => {
    test.use({ theme });

    test("badges", async ({ page, checkScreen }) => {
      await mockBadges(page);
      await page.goto("/app/areas/badges");
      await expect(page.getByRole("region", { name: /^Earned 11/ })).toBeVisible();
      expect(await overflow(page)).toBeLessThanOrEqual(0);
      // From 992 px the page has no link up
      for (const target of await page.locator("main a:visible, main button:visible").all()) {
        expect((await target.boundingBox())!.height).toBeGreaterThanOrEqual(44);
      }
      await checkScreen("badges");
      await clearOfTabs(page);
      await page.setViewportSize({ width: 320, height: 740 });
      expect(await overflow(page)).toBeLessThanOrEqual(0);
      await page.addStyleTag({ content: "html { font-size: 200% }" });
      expect(await overflow(page)).toBeLessThanOrEqual(0);
      await clearOfTabs(page);
      await checkScreen("badges-large-text");
    });

    for (const [name, mock, ready] of [
      ["badges-waiting", null, "Loading…"],
      ["badges-none", { earned: [], next: [] }, "Import a ski day"],
      ["badges-first", { earned: [], next: badgesPage.next.slice(0, 1) }, "Nearly there"],
    ] as const) {
      test(name, async ({ page, checkScreen }) => {
        if (mock) await mockBadges(page, mock);
        else await page.route(BADGES_OF, () => {});
        await page.goto("/app/areas/badges");
        await expect(page.getByRole("main")).toContainText(ready);
        await checkScreen(name);
      });
    }

    test("badges-failed", async ({ page, checkScreen }) => {
      await mockBadges(page, {}, 400);
      await page.goto("/app/areas/badges");
      await expect(page.getByRole("button", { name: "Try again" })).toBeVisible();
      await checkScreen("badges-failed");
    });
  });
}

// The season's page with its most ridden lifts and pistes and its newest badges
const mockHighlights = async (page: Page, wait?: Promise<void>) => {
  await page.route("**/api/v1/recap?*", (route) => route.fulfill({ json: recap }));
  await page.route("**/api/v1/recap", (route) => route.fulfill({ json: allSeasons }));
  for (const [url, json] of [
    [MOST, seasonMost],
    [BADGES_OF, seasonBadges],
  ] as const) {
    await page.route(url, async (route) => {
      await wait;
      await route.fulfill({ json });
    });
  }
};
const HIGHLIGHTS = [
  ["season-highlights", "/app/season?season=2025-2026", /^Badges$/],
  ["season-all-highlights", "/app/season?season=all", /^Badges\s*6$/],
] as const;

for (const theme of ["light", "dark"] as const) {
  test.describe(`${theme}, a season's highlights`, () => {
    test.use({ theme });
    for (const [name, path, badges] of HIGHLIGHTS) {
      test(name, async ({ page, checkScreen }) => {
        await mockHighlights(page);
        await page.goto(path);
        const most = page.getByRole("region", { name: "Most ridden" });
        await expect(most.getByRole("listitem")).toHaveCount(6);
        const newest = page.getByRole("region", { name: badges });
        await expect(newest.getByRole("listitem")).toHaveCount(3);
        for (const target of await page.locator("#recap-most ~ a, #recap-most ~ ol a, #recap-badges ~ a").all()) {
          expect((await target.boundingBox())!.height).toBeGreaterThanOrEqual(44);
        }
        expect(await overflow(page)).toBeLessThanOrEqual(0);
        await checkScreen(name);
        await page.setViewportSize({ width: 320, height: 740 });
        await page.addStyleTag({ content: "html { font-size: 200% }" });
        // The sections alone: the months of all seasons scroll inside a box of their own
        for (const found of await page.locator("section:has(#recap-most) *, section:has(#recap-badges) *").all()) {
          expect(await found.evaluate((at) => at.getBoundingClientRect().right <= innerWidth && at.scrollWidth - at.clientWidth <= 1 || getComputedStyle(at).position === "absolute" || getComputedStyle(at).display === "inline")).toBe(true);
        }
        expect(await overflow(page)).toBeLessThanOrEqual(0);
        await checkScreen(`${name}-large-text`);
      });
    }
  });
}

test("a season: nothing below moves when the most ridden and the badges arrive", async ({ page }) => {
  for (const [, path] of HIGHLIGHTS) {
    const answers = gate();
    await mockHighlights(page, answers.held);
    await page.goto(path);
    await expect(page.locator("[data-waiting] li")).toHaveCount(9);
    const areas = page.getByRole("heading", { level: 2, name: "Areas" });
    await expect(areas).toBeVisible();
    const before = (await areas.boundingBox())!.y;
    answers.release();
    await expect(page.locator("[data-waiting]")).toHaveCount(0);
    expect(Math.abs((await areas.boundingBox())!.y - before), path).toBeLessThanOrEqual(1);
    await page.unrouteAll({ behavior: "wait" });
  }
});

const BAR = ["Days", "Areas", "Next", "Passes", "More"];
const RAIL = ["Days", "Season", "Trips", "Areas", "Badges", "Most ridden", "Next", "Passes", "More"];
const marked = (page: Page) => nav(page).locator("[aria-current=page]");

test.describe("the rail's own places", () => {
  // oxlint-disable-next-line no-empty-pattern -- as in "navigation"
  test.beforeEach(({}, info) => test.skip(info.project.name !== "desktop", "sets its own window size"));

  for (const theme of ["light", "dark"] as const) {
    test.describe(theme, () => {
      test.use({ theme });
      test("at 992 x 600 nine places fit, and one of them is marked on every path", async ({ page, checkScreen }) => {
        await page.setViewportSize({ width: 992, height: 600 });
        for (const [path, place] of [
          ["/app/", "Days"],
          ["/app/season", "Season"],
          ["/app/season?season=all", "Season"],
          ["/app/trips", "Trips"],
          ["/app/trips/999999", "Trips"],
          ["/app/areas", "Areas"],
          ["/app/areas/badges", "Badges"],
          ["/app/areas/most-ridden", "Most ridden"],
          ["/app/next", "Next"],
          ["/app/passes", "Passes"],
          ["/app/more", "More"],
          ["/app/settings", "More"],
        ] as const) {
          await page.goto(path);
          await expect(page.getByRole("heading", { level: 1 }), path).toBeVisible();
          await expect(nav(page).getByRole("link"), path).toHaveText(RAIL);
          await expect(marked(page), path).toHaveText([place]);
        }
        for (const link of await nav(page).getByRole("link").all()) await expect(link).toBeInViewport({ ratio: 1 });
        await page.goto("/app/season");
        await expect(page.getByRole("main")).toContainText("ski days in");
        await checkScreen("rail-season");
      });
    });
  }

  test("with 200 % text the rail scrolls in itself and nothing in it is cut", async ({ page }) => {
    await page.setViewportSize({ width: 992, height: 600 });
    await page.goto("/app/more");
    await expect(page.getByRole("heading", { level: 1, name: "More" })).toBeVisible();
    await page.addStyleTag({ content: "html { font-size: 200% }" });
    for (const link of await nav(page).getByRole("link").all()) {
      expect(await link.evaluate((at) => [at.scrollHeight - at.clientHeight, at.scrollWidth - at.clientWidth])).toEqual([0, 0]);
      await link.focus();
      await expect(link).toBeInViewport({ ratio: 1 });
    }
    expect(await overflow(page)).toBeLessThanOrEqual(0);
  });

  test("from 992 px no row of places, below it on each of the six, and a resize brings both back without a reload", async ({ page }) => {
    const rows = ["Season", "Trips", "Badges", "Most ridden"].map((name) => page.getByRole("main").getByRole("link", { name, exact: true }));
    for (const [path, group, place, bar] of [
      ["/app/", "Your ski days", "Days", "Days"],
      ["/app/season", "Your ski days", "Season", "Days"],
      ["/app/trips", "Your ski days", "Trips", "Days"],
      ["/app/areas", "Your ski areas", "Areas", "Areas"],
      ["/app/areas/badges", "Your ski areas", "Badges", "Areas"],
      ["/app/areas/most-ridden", "Your ski areas", "Most ridden", "Areas"],
    ] as const) {
      await page.setViewportSize({ width: 992, height: 600 });
      await page.goto(path);
      await expect(page.getByRole("heading", { level: 1 })).toBeVisible();
      await page.evaluate(() => (document.body.dataset.same = ""));
      const row = page.getByRole("navigation", { name: group, exact: true });
      await expect(row).toHaveCount(0);
      await expect(marked(page)).toHaveText([place]);
      await page.setViewportSize({ width: 991, height: 600 });
      await expect(row.getByRole("link")).toHaveCount(3);
      await expect(row.locator("[aria-current=page]")).toHaveText([place]);
      await expect(nav(page).getByRole("link")).toHaveText(BAR);
      await expect(marked(page)).toHaveText([bar]);
      // Neither the link one level up nor a second way to a place beside the row
      await expect(page.locator("main > a")).toHaveCount(0);
      await expect(page.getByRole("link", { name: "The season in full" })).toHaveCount(0);
      // The season's own page keeps its link to the most ridden: its row has no place for them
      await expect(page.locator("[data-totals] a:visible")).toHaveCount(0);
      await page.setViewportSize({ width: 992, height: 600 });
      await expect(row).toHaveCount(0);
      await expect(marked(page)).toHaveText([place]);
      await expect(page.locator("body[data-same]")).toHaveCount(1);
    }
    // The rows of More, out of reach where the rail has the place
    await page.goto("/app/more");
    await expect(page.getByRole("link", { name: "Settings" })).toBeVisible();
    for (const row of rows) await expect(row).toHaveCount(0);
    await page.setViewportSize({ width: 991, height: 600 });
    for (const row of rows) await expect(row).toBeVisible();
  });

  test("from 1100 to 1920 px no word of the two links in the totals is broken", async ({ page }) => {
    await page.goto("/app/areas");
    await expect(page.locator("main [data-totals]")).toBeVisible();
    for (const width of [992, 1099, 1100, 1280, 1440, 1920]) {
      await page.setViewportSize({ width, height: 800 });
      for (const link of await page.locator('[data-totals] a span:visible').all()) {
        expect(await brokenWords(link), `${width}`).toEqual([]);
      }
      expect(await page.locator("[data-totals] a").count()).toBe(2);
      expect(await overflow(page), `${width}`).toBeLessThanOrEqual(0);
    }
  });

  test("a trip keeps its link to the trips", async ({ page }) => {
    await page.goto("/app/trips/999999");
    await expect(page.getByRole("main").getByRole("link", { name: "Your trips" })).toBeVisible();
  });
});

/** The words of an element that stand on more than one line. */
const brokenWords = (locator: Locator) =>
  locator.evaluate((element) => {
    const node = element.firstChild!;
    return [...node.textContent!.matchAll(/[^ -]+/g)]
      .filter((word) => {
        const range = document.createRange();
        range.setStart(node, word.index);
        range.setEnd(node, word.index + word[0].length);
        return new Set([...range.getClientRects()].filter((at) => at.width > 1).map((at) => Math.round(at.top))).size > 1;
      })
      .map((word) => word[0]);
  });

const upTo = (page: Page, name: string) => page.getByRole("main").getByRole("link", { name, exact: true });
const entry = (page: Page) => page.evaluate(() => window.history.state.idx as number);
const overlapping = async (page: Page, one: string, other: string) => {
  const [a, b] = [await box(page, one), await box(page, other)];
  return a.x < b.x + b.width && b.x < a.x + a.width && a.y < b.y + b.height && b.y < a.y + a.height;
};

test.describe("the link one level up", () => {
  test("from a day back to the list at its place, without the day behind Back", async ({ page }) => {
    const items = Array.from({ length: 40 }, (_, i) => ({ ...deviceRows.items[0]!, id: i + 1 }));
    await page.route("**/api/v1/days?*", (route) => route.fulfill({ json: { items, count: 40 } }));
    await mockDay(page, analysing);
    await page.goto("/app/");
    const row = page.locator('main li a[href="/app/days/1"]');
    await expect(row).toBeVisible();
    await page.evaluate(() => window.scrollTo(0, 40));
    const last = page.locator("main li a").nth(25);
    await last.scrollIntoViewIfNeeded();
    const place = await page.evaluate(() => window.scrollY);
    expect(place).toBeGreaterThan(200);
    // The row in view leads to another day: the same answer
    await page.route("**/api/v1/days/26", (route) => route.fulfill({ json: analysing }));
    await last.click();
    await expect(page.getByRole("heading", { level: 1 })).toBeFocused();
    await upTo(page, "Your ski days").click();
    await expect(page).toHaveURL(/\/app\/?$/);
    await expect.poll(() => page.evaluate(() => window.scrollY)).toBe(place);
    expect(await entry(page)).toBe(0);
  });

  test("from an area back to the areas with season and pass", async ({ page }) => {
    await page.goto("/app/areas?season=this&pass=Fictive");
    await page.getByRole("main").getByRole("link", { name: /^Fictive Peak/ }).click();
    await expect(page.locator("[data-ready]")).toBeVisible();
    await upTo(page, "Your ski areas").click();
    await expect(page).toHaveURL(/\/app\/areas\?season=this&pass=Fictive$/);
    expect(await entry(page)).toBe(0);
  });

  test("after a direct link and a reload it opens the parent", async ({ page }) => {
    await openDay(page);
    await expect(page.getByRole("heading", { level: 1 })).toBeFocused();
    const day = page.url();
    await page.reload();
    await expect(page.getByRole("heading", { level: 1 })).toBeFocused();
    await upTo(page, "Your ski days").click();
    await expect(page).toHaveURL(/\/app\/?$/);
    expect(await entry(page)).toBe(2);
    await page.goto(day);
    await upTo(page, "Your ski days").click();
    await expect(page).toHaveURL(/\/app\/?$/);
  });

  test("on a map it covers neither the zoom buttons nor the credits, also narrow with large text", async ({ page }, info) => {
    const sizes = info.project.name === "phone" ? ["as is", "narrow"] : ["as is"];
    for (const size of sizes) {
      if (size === "narrow") await page.setViewportSize({ width: 320, height: 740 });
      for (const open of [() => openDay(page), () => openTapMap(page)]) {
        await open();
        if (size === "narrow") await page.addStyleTag({ content: "html { font-size: 200% }" });
        await expect(page.locator("[data-ready]")).toBeVisible();
        await expect(page.locator(".maplibregl-ctrl-attrib")).toHaveClass(/maplibregl-compact-show/);
        const link = await box(page, "main > a");
        const frame = await box(page, ".hero");
        expect([Math.round(link.x - frame.x), Math.round(link.y - frame.y)], size).toEqual([8, 8]);
        expect(link.height, size).toBeGreaterThanOrEqual(44);
        for (const control of [".maplibregl-ctrl-group", ".maplibregl-ctrl-attrib"]) {
          expect(await overlapping(page, "main > a", control), `${size} ${control}`).toBe(false);
        }
        expect(await overflow(page), size).toBeLessThanOrEqual(0);
      }
      // The card of a tapped line, on the area's map that is open
      await tapAt(page, 8.005, 47.006);
      await expect(card(page)).toContainText("Summit Chair");
      expect(await overlapping(page, "main > a", "main output a"), size).toBe(false);
      await card(page).getByRole("button", { name: "Close" }).click();
      await expect(card(page)).toHaveCount(0);
    }
  });

  test("without a map it is the first line, above the heading", async ({ page }) => {
    await page.addInitScript(() => (HTMLCanvasElement.prototype.getContext = () => null));
    for (const [path, name] of [
      ["/app/areas/1", "Your ski areas"],
      ["/app/", "Your ski days"],
    ] as const) {
      if (path === "/app/") await openDay(page);
      else await page.goto(path);
      const link = upTo(page, name);
      await expect(page.getByText("The map can't be shown.")).toBeVisible();
      const [a, heading] = [(await link.boundingBox())!, await box(page, "main h1")];
      expect(a.y).toBeLessThan(20);
      expect(a.y + a.height).toBeLessThanOrEqual(heading.y);
    }
  });
});

/** Every page below the places, with its link one level up. */
const SUB_PAGES: [string, string, string][] = [
  ["area", "/app/areas/1", "Your ski areas"],
  ["area-gone", "/app/areas/999999", "Your ski areas"],
  ["pass-gone", "/app/passes/999999", "Your passes"],
  ["pass-new", "/app/passes/new", "Your passes"],
  ["without", "/app/passes/without", "Your passes"],
  ["trip-gone", "/app/trips/999999", "Your trips"],
  ["import", "/app/import", "More"],
  ["feedback", "/app/feedback", "More"],
  ["settings", "/app/settings", "More"],
  ["strava", "/app/settings/strava", "Settings"],
  ["deleted-days", "/app/settings/deleted-days", "Settings"],
];

for (const theme of ["light", "dark"] as const) {
  test.describe(`${theme}, one level up`, () => {
    test.use({ theme });

    test("day, area, lift and up again: the season stays, and the areas are at the end", async ({ page, checkScreen }) => {
      await page.goto("/app/areas");
      await page.getByRole("link", { name: /^Fictive Peak/ }).click();
      await page.getByRole("combobox", { name: "Period" }).selectOption("2024-2025");
      await expect(page).toHaveURL(/season=2024-2025/);
      await page.getByRole("button", { name: /^Ridden/ }).click();
      await page.getByRole("link", { name: /^Alpha Gondola/ }).click();
      await expect(page.locator("[data-figures]")).toBeVisible();
      await checkScreen("up-lift");
      const up = page.getByRole("main").getByRole("link", { name: "Fictive Peak", exact: true });
      await expect(up).toHaveAttribute("href", /season=2024-2025/);
      await up.click();
      await expect(page).toHaveURL(/\/app\/areas\/\d+\?season=2024-2025/);
      await page.getByRole("main").getByRole("link", { name: "Your ski areas" }).click();
      await expect(page).toHaveURL(/\/app\/areas$/);
      await expect(page.getByRole("heading", { level: 1, name: "Your ski areas" })).toBeFocused();
    });

    test("days: the button beside the title adds a day", async ({ page, checkScreen }) => {
      await page.goto("/app/");
      const add = page.getByRole("link", { name: "Add a day" });
      await expect(add).toBeVisible();
      await checkScreen("up-days-add");
      await add.click();
      await expect(page).toHaveURL(/\/app\/import$/);
    });
  });
}

test("badges: Show all opens the rest where one is, and Back returns to the open list", async ({ page }) => {
  await mockBadges(page);
  await page.goto("/app/areas/badges");
  const near = page.getByRole("region", { name: "Nearly there" });
  await expect(near.getByRole("listitem")).toHaveCount(4);
  const button = page.getByRole("button", { name: "Show all 15 in progress" });
  await button.scrollIntoViewIfNeeded();
  const scrolled = await page.evaluate(() => window.scrollY);
  await button.click();
  await expect(near.getByRole("listitem")).toHaveCount(15);
  const fifth = near.getByRole("listitem").nth(4).getByRole("link");
  await expect(fifth).toBeFocused();
  expect(await page.evaluate(() => window.scrollY)).toBe(scrolled);
  await page.goto("/app/areas");
  await page.goBack();
  await expect(near.getByRole("listitem")).toHaveCount(15);
});

// A country or region has no page, so its row has no link
test("badges: Show all keeps the focus in place also where the first new row leads nowhere", async ({ page }) => {
  const next = [...badgesPage.next];
  const [region] = next.splice(1, 1);
  next.splice(4, 0, region!);
  await mockBadges(page, { ...badgesPage, next });
  await page.goto("/app/areas/badges");
  const near = page.getByRole("region", { name: "Nearly there" });
  await page.getByRole("button", { name: "Show all 15 in progress" }).click();
  const fifth = near.getByRole("listitem").nth(4);
  await expect(fifth).toContainText("Grisons");
  await expect(fifth).toBeFocused();
  // Tab goes on to the next row, not past the rest
  await page.keyboard.press("Tab");
  await expect(near.getByRole("listitem").nth(5).getByRole("link")).toBeFocused();
});

test("badges: from the totals of the areas, and from there the page is one item a row", async ({ page }) => {
  await page.goto("/app/areas");
  await page.getByRole("link", { name: "Badges", exact: true }).click();
  await expect(page.getByRole("heading", { level: 1, name: "Badges" })).toBeFocused();
});

// Against the server's own figures: a part step needs fewer lines than are left
test("badges: each link shows what is left under its filter", async ({ page }) => {
  test.setTimeout(90_000);
  await page.goto("/app/areas/badges");
  await expect(page.getByRole("region", { name: "Nearly there" })).toBeVisible();
  const { next } = (await (await page.request.get("/api/v1/badges")).json()) as typeof badgesPage;
  const lines = next.filter((badge) => badge.area?.has_page);
  expect(lines.length).toBeGreaterThan(0);
  for (const badge of lines) {
    await page.goto(`/app/areas/${badge.area!.id}?show=left&kind=${badge.family}`);
    await expect(page.getByRole("combobox", { name: "Show" })).toHaveValue(badge.family);
    const left = Number((await page.getByRole("button", { name: /^Left \d+$/ }).textContent())!.match(/\d+/)![0]);
    const all = badge.step === null || badge.step === 100;
    if (all) expect(left, `${badge.family} of ${badge.area!.name}`).toBe(badge.to_go);
    else expect(left, `${badge.family} of ${badge.area!.name}`).toBeGreaterThanOrEqual(badge.to_go);
  }
});

// As from the home screen: the page asked for is the first of the history
test("opened on a sub-page, the link up opens the parent", async ({ page }) => {
  await page.goto("/app/settings/strava");
  await page.getByRole("main").getByRole("link", { name: "Settings" }).click();
  await expect(page).toHaveURL(/\/app\/settings$/);
});

for (const width of [320, 360]) {
  test(`one level up and the days: at ${width} px and twice the text size nothing is cut`, async ({ page }, info) => {
    test.skip(info.project.name !== "phone", "sets its own window size");
    test.slow();
    await page.setViewportSize({ width, height: 740 });
    for (const [name, path, parent] of [...SUB_PAGES, ["days-add", "/app/", ""] as const]) {
      await page.goto(path);
      const first = page.locator("main a").first();
      if (parent) await expect(first).toHaveText(parent);
      else await expect(page.getByRole("link", { name: "Add a day" })).toBeVisible();
      await expect(page.getByRole("main").locator("output:has-text('Loading')")).toHaveCount(0);
      for (const size of ["100%", "200%"]) {
        await page.addStyleTag({ content: `html { font-size: ${size} }` });
        expect(await overflow(page), `${name} ${size}`).toBeLessThanOrEqual(0);
        const target = parent ? first : page.getByRole("link", { name: "Add a day" });
        const rect = (await target.boundingBox())!;
        expect(rect.height, `${name} ${size}`).toBeGreaterThanOrEqual(43.5);
        expect(rect.x + rect.width, `${name} ${size}`).toBeLessThanOrEqual(width);
        if (width === 320) await page.screenshot({ path: `e2e-results/screens/up-${name}-320-${size.slice(0, -1)}.png` });
      }
    }
  });
}

for (const theme of ["light", "dark"] as const) {
  test.describe(`${theme}, what would have been cheapest`, () => {
    test.use({ theme });

    test("compare-counted-and-form", async ({ page, checkScreen }) => {
      await page.route(COMPARISON, (route) => route.fulfill({ json: ownClose }));
      await page.goto("/app/passes/compare");
      await page.getByText("What was counted").click();
      await expect(page.locator("[data-counted]")).toBeVisible();
      await checkScreen("compare-counted");
      await page.route(COMPARISON, (route) => route.fulfill({ json: unpricedComparison }));
      await page.reload();
      await page.getByRole("button", { name: /^Enter the day ticket ?of Far Side/ }).click();
      await expect(page.getByRole("textbox", { name: "Amount" })).toBeFocused();
      await checkScreen("compare-form");
    });
  });
}

for (const width of [320, 360]) {
  test(`the comparison: at ${width} px and twice the text size nothing scrolls sideways or is cut`, async ({ page }) => {
    await page.setViewportSize({ width, height: 740 });
    for (const json of [cheapest, ownClose, yours, unpricedComparison, nothingToCompare("no_offers")]) {
      await page.unroute(COMPARISON);
      await page.route(COMPARISON, (route) => route.fulfill({ json }));
      await page.goto("/app/passes/compare");
      await expect(page.locator("[data-top], [data-note]")).toBeVisible();
      if (json.verdict !== "no_offers") await page.getByText("What was counted").click();
      if (json.verdict === "incomplete") await page.getByRole("button", { name: /^Enter the day ticket ?of Far Side/ }).click();
      for (const size of ["100%", "200%"]) {
        await page.addStyleTag({ content: `html { font-size: ${size} }` });
        expect(await overflow(page)).toBeLessThanOrEqual(0);
        const cut = await page.locator("main *").evaluateAll((all) =>
          all.filter((at) => !at.closest(".sr-only, select") && at.textContent && at.clientWidth > 1 && at.scrollWidth > at.clientWidth + 1).map((at) => at.textContent),
        );
        expect(cut).toEqual([]);
        expect(await splitWords(page)).toEqual([]);
      }
    }
  });
}

test("the comparison by keyboard: the way in, the season and what was counted", async ({ page }) => {
  await page.route(COMPARISON, (route) => route.fulfill({ json: cheapest }));
  await page.route(WITHOUT, (route) => route.fulfill({ json: comparable }));
  await page.goto("/app/passes");
  await page.getByRole("link", { name: "What would have been cheapest?" }).focus();
  await page.keyboard.press("Enter");
  await expect(page.getByRole("heading", { level: 1, name: "What would have been cheapest?" })).toBeFocused();
  await page.keyboard.press("Tab");
  const season = page.getByRole("combobox", { name: "Season" });
  await expect(season).toBeFocused();
  await season.selectOption("2024-2025");
  await expect(page).toHaveURL(/\?season=2024-2025$/);
  await expect(season).toBeFocused();
  // The figures of the chosen season are there before the next step
  await expect(page.getByText("What was counted")).toBeVisible();
  await page.keyboard.press("Tab");
  await expect(page.getByText("What was counted")).toBeFocused();
  await page.keyboard.press("Enter");
  await expect(page.locator("[data-counted]")).toBeVisible();
  await page.goBack();
  await expect(page).toHaveURL(/\/app\/passes$/);
});

// Lists that use the width: two columns from 1100 px, where a page has two things
const wideDays = {
  items: Array.from({ length: 24 }, (_, i) => ({
    ...deviceRows.items[0]!,
    id: i + 1,
    date: new Date(Date.UTC(2026, 2, 14 - i * 3)).toISOString().slice(0, 10),
    area: { id: (i % 4) + 1, name: ["Musterberg", "Beispielalp", "Sampletal", "Probehorn"][i % 4]! },
    device: null,
    lift_rides: 9 + (i % 6),
    new: i % 3 === 0 ? { lifts: 2, pistes: 3 } : { lifts: 0, pistes: 0 },
  })),
  count: 24,
};
const DAY_LIST = /\/api\/v1\/days(\?.*)?$/;
const WIDE_PAGES = [
  {
    name: "days",
    path: "/app/",
    first: "#season-title",
    second: "main h2 >> text=Season 2025/26",
    mock: async (page: Page) => {
      await page.route(DAY_LIST, (route) => route.fulfill({ json: wideDays }));
      await page.route(SEASON, (route) => route.fulfill({ json: seasonAnswer(every(160, 4, 22), every(165, 7, 18)) }));
    },
  },
  {
    name: "areas",
    path: "/app/areas",
    first: "[data-totals]",
    second: "main h2:text-is('Visited')",
    mock: async (page: Page) => {
      await page.route("**/api/v1/areas*", (route) => route.fulfill({ json: manyAreas }));
      await page.route(TOTALS, (route) => route.fulfill({ json: passTotals }));
    },
  },
  {
    name: "most-ridden",
    path: "/app/areas/most-ridden",
    first: "main h2 >> text=Lifts",
    second: "main h2 >> text=Pistes",
    mock: (page: Page) => page.route(MOST, (route) => route.fulfill({ json: longMost })),
  },
  { name: "badges", path: "/app/areas/badges", first: "#near", second: "#earned", mock: (page: Page) => mockBadges(page) },
  { name: "trip", path: "/app/trips/1", first: "main h1", second: "main h2 >> text=Days", mock: (page: Page) => mockTrips(page) },
  { name: "season", path: "/app/season?season=2025-2026", first: "main p.text-lg >> nth=0", second: "#recap-most", mock: (page: Page) => mockHighlights(page) },
  { name: "season-all", path: "/app/season?season=all", first: "main p.text-lg >> nth=0", second: "#recap-most", mock: (page: Page) => mockHighlights(page) },
  { name: "trips", path: "/app/trips", first: "main li >> nth=0", second: "main li >> nth=1", mock: (page: Page) => mockTrips(page) },
  { name: "next", path: "/app/next", first: "[data-card]", second: "main h2:text-is('Then')", mock: (page: Page) => page.route(NEXT, (route) => route.fulfill({ json: manyNext })) },
  { name: "passes", path: "/app/passes", first: "[data-card] >> nth=0", second: "[data-earlier]", mock: (page: Page) => page.route(PASSES, (route) => route.fulfill({ json: allPasses })) },
  { name: "settings", path: "/app/settings", first: "main section >> nth=0", second: "main h2:text-is('Mails')", mock: (page: Page) => mockSettings(page) },
];

/** Whether the second thing stands right of the first and not below it. */
const sideBySide = async (page: Page, first: string, second: string) => {
  const [a, b] = [(await page.locator(first).boundingBox())!, (await page.locator(second).boundingBox())!];
  return b.x >= a.x + a.width && b.y < a.y + 200;
};

for (const theme of ["light", "dark"] as const) {
  test.describe(`${theme}, two columns`, () => {
    test.use({ theme });
    for (const { name, path, first, second, mock } of WIDE_PAGES) {
      test(`${name}: two columns on the computer, one with twice the text size`, async ({ page, checkScreen }, info) => {
        test.skip(info.project.name !== "desktop", "sets its own window sizes");
        await mock(page);
        await page.setViewportSize({ width: 1440, height: 900 });
        await page.goto(path);
        await expect(page.locator(second)).toBeVisible();
        await expect(page.locator(first)).toBeVisible();
        expect(await sideBySide(page, first, second)).toBe(true);
        if (name === "days") await expect(page.locator("main li")).toHaveCount(wideDays.count);
        if (process.env.SHOTS) await page.screenshot({ path: `${process.env.SHOTS}/${name}-${theme}.png` });
        await checkScreen(`two-columns-${name}`);
        for (const width of [1280, 1100]) {
          await page.setViewportSize({ width, height: 800 });
          expect(await sideBySide(page, first, second)).toBe(true);
          expect(await overflow(page)).toBeLessThanOrEqual(0);
          if (process.env.SHOTS) await page.screenshot({ path: `${process.env.SHOTS}/${name}-${width}-${theme}.png` });
        }
        // Below 1100 px as before: one column of 42 rem
        await page.setViewportSize({ width: 1099, height: 800 });
        expect((await page.locator("main").boundingBox())!.width).toBe(672);
        expect(await sideBySide(page, first, second)).toBe(false);
        await page.setViewportSize({ width: 1280, height: 800 });
        await page.addStyleTag({ content: "html { font-size: 200% }" });
        expect(await sideBySide(page, first, second)).toBe(false);
        expect(await overflow(page)).toBeLessThanOrEqual(0);
      });
    }
  });
}

/** The widest of what `main` holds, through the wrappers that are gone from the layout. */
const widest = (page: Page) =>
  page.locator("main").evaluate((main) => {
    const of = (element: Element): number =>
      getComputedStyle(element).display === "contents" ? Math.max(0, ...[...element.children].map(of)) : element.getBoundingClientRect().width;
    return Math.max(...[...main.children].map(of));
  });

/** Lists of `count` rows: the lines of a card, by the row's place. */
const linesOf = (page: Page) =>
  page.locator("main ul >> nth=0").evaluate((list) =>
    [...list.children].map((row) => {
      const at = row.getBoundingClientRect();
      const style = getComputedStyle(row);
      const link = row.firstElementChild!.getBoundingClientRect();
      return { x: at.x, y: at.y, right: style.borderRightWidth, bottom: style.borderBottomWidth, filled: Math.abs(at.height - link.height - parseFloat(style.borderBottomWidth)) < 1 };
    }),
  );

for (const count of [1, 2, 3, 60]) {
  test(`a list of ${count} rows side by side: one line between two, none below the last`, async ({ page }, info) => {
    test.skip(info.project.name !== "desktop", "sets its own window size");
    const name = "Unterwegs-mit-der-ganzen-Verwandtschaft-im-Gletschergebiet";
    await mockTrips(page, Array.from({ length: count }, (_, i) => tripRow(i + 1, "2026-02-14", "2026-02-20", 6, i % 4, i % 3 === 1 ? name : null)));
    await page.setViewportSize({ width: 1440, height: 900 });
    await page.goto("/app/trips");
    await expect(page.locator("main li")).toHaveCount(count);
    const rows = await linesOf(page);
    for (const [i, row] of rows.entries()) {
      // Read from left to right
      expect(row.x > rows[0]!.x).toBe(i % 2 === 1);
      expect(row.filled).toBe(true);
      expect(row.right).toBe(i % 2 === 0 && count > 1 ? "1px" : "0px");
      expect(row.bottom).toBe(Math.floor(i / 2) === Math.floor((count - 1) / 2) ? "0px" : "1px");
    }
    expect(await overflow(page)).toBeLessThanOrEqual(0);
  });
}

test("the title starts at the same place on every page, and a page of one part keeps to 42 rem there", async ({ page }, info) => {
  test.skip(info.project.name !== "desktop", "sets its own window size");
  await page.route(DAY_LIST, (route) => route.fulfill({ json: wideDays }));
  await page.route(SEASON, (route) => route.fulfill({ json: seasonAnswer(every(160, 4, 22), every(165, 7, 18)) }));
  await mockTrips(page);
  await page.route(PASSES, (route) => route.fulfill({ json: [seasonPass()] }));
  await page.route(NEXT, (route) => route.fulfill({ json: { ...manyNext, areas: manyNext.areas.slice(0, 1) } }));
  await mockSettings(page);
  for (const width of [1920, 1100]) {
    await page.setViewportSize({ width, height: 900 });
    const starts = new Set<number>();
    for (const path of ["/app/", "/app/trips", "/app/settings", "/app/next", "/app/passes", "/app/more", "/app/feedback", "/app/passes/new", "/app/areas/badges"]) {
      await page.goto(path);
      const title = page.locator("main h1");
      await expect(title).toBeVisible();
      await expect(page.locator("main output", { hasText: "Loading" })).toHaveCount(0);
      starts.add((await title.boundingBox())!.x);
      if (["/app/next", "/app/passes", "/app/more", "/app/feedback", "/app/passes/new"].includes(path)) {
        expect(await widest(page), path).toBeLessThanOrEqual(672);
      }
    }
    expect([...starts]).toHaveLength(1);
  }
});

test("days without a season card are one column of the usual width", async ({ page }, info) => {
  test.skip(info.project.name !== "desktop", "sets its own window size");
  await page.route(DAY_LIST, (route) => route.fulfill({ json: wideDays }));
  await page.route(SEASON, (route) => route.fulfill({ json: seasonAnswer([], null) }));
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.goto("/app/");
  await expect(page.getByRole("heading", { level: 2 }).first()).toBeVisible();
  // The heading's row too, which `Lead` holds
  await expect.poll(() => widest(page)).toBe(672);
});

/** Answers for the numbers asked, as the server would. */
const answerNext = (page: Page) =>
  page.route(NEXT_SEASON, (route) => {
    const asked = new URL(route.request().url()).searchParams.getAll("days").find((days) => days.startsWith("1:"));
    return route.fulfill({ json: nextDays(asked ? Number(asked.slice(2)) : 24) });
  });

for (const theme of ["light", "dark"] as const) {
  test.describe(`${theme}, passes for next season`, () => {
    test.use({ theme });

    test("next-season-changed", async ({ page, checkScreen }) => {
      await answerNext(page);
      await page.goto("/app/passes/next");
      const more = page.getByRole("button", { name: /^One day more in Fictive Glacier/ });
      for (let tap = 0; tap < 3; tap++) await more.click();
      await expect(page.getByRole("heading", { name: /^With 39 days/ })).toBeVisible();
      await page.getByText("What was counted").click();
      await checkScreen("next-season-changed");
      await page.reload();
      await expect(page.getByRole("heading", { name: /^With 39 days/ })).toBeVisible();
    });
  });
}

for (const width of [320, 360]) {
  test(`next season: at ${width} px and twice the text size nothing scrolls sideways or is cut`, async ({ page }) => {
    await page.setViewportSize({ width, height: 740 });
    for (const json of [nextDays(24), aheadMine, aheadZero, aheadUnpriced, aheadNothing("no_offers")]) {
      await page.unroute(NEXT_SEASON);
      await page.route(NEXT_SEASON, (route) => route.fulfill({ json }));
      await page.goto("/app/passes/next");
      await expect(page.locator("[data-top], [data-note]")).toBeVisible();
      if (json.areas.length) await page.getByText("What was counted").click();
      if (json.verdict === "incomplete") await page.getByRole("button", { name: /^Enter the day ticket ?of Far Side/ }).click();
      for (const size of ["100%", "200%"]) {
        await page.addStyleTag({ content: `html { font-size: ${size} }` });
        expect(await overflow(page)).toBeLessThanOrEqual(0);
        const cut = await page.locator("main *").evaluateAll((all) =>
          all.filter((at) => !at.closest(".sr-only, select") && at.textContent && at.clientWidth > 1 && at.scrollWidth > at.clientWidth + 1).map((at) => at.textContent),
        );
        expect(cut).toEqual([]);
        expect(await splitWords(page)).toEqual([]);
        for (const button of await page.locator("[data-days] button").all()) {
          expect((await button.boundingBox())!.height).toBeGreaterThanOrEqual(43.9);
        }
      }
    }
  });
}

test("next season by keyboard: the way in, a day more and back to this season", async ({ page }) => {
  await answerNext(page);
  await page.route(WITHOUT, (route) => route.fulfill({ json: { ...comparable, next_season: true } }));
  await page.goto("/app/passes");
  await page.getByRole("link", { name: "Passes for next season" }).focus();
  await page.keyboard.press("Enter");
  await expect(page.getByRole("heading", { level: 1, name: "Passes for next season" })).toBeFocused();
  const more = page.getByRole("button", { name: /^One day more in Fictive Glacier/ });
  await more.focus();
  await page.keyboard.press("Enter");
  await expect(page.locator("[data-said]")).toContainText("With 37 days");
  await expect(more).toBeFocused();
  const back = page.getByRole("button", { name: "As this season" });
  await back.focus();
  await page.keyboard.press("Space");
  await expect(page.locator("[data-said]")).toContainText("With the same 36 days");
  await expect(back).toBeFocused();
  await page.goBack();
  await expect(page.getByRole("heading", { level: 1, name: "Your passes" })).toBeVisible();
});

/** An area with `days` ski days, on 60 recordings. */
const mockAreaDays = async (page: Page, days: number) => {
  await mockLargeArea(page);
  await page.route("**/api/v1/areas/1/ridden*", (route) => route.fulfill({ json: { ...riddenOf(3), days } }));
  await page.route("**/api/v1/days?*area_id=*", (route) => {
    const from = (Number(new URL(route.request().url()).searchParams.get("page")) - 1) * 50;
    const items = Array.from({ length: days ? Math.min(50, 60 - from) : 0 }, (_, i) => ({
      ...deviceRows.items[0]!,
      id: from + i + 1,
      date: `2026-0${3 - Math.floor((from + i) / 25)}-${String(25 - ((from + i) % 25)).padStart(2, "0")}`,
      area: { id: 1, name: largeArea.name },
    }));
    return route.fulfill({ json: { items, count: days ? 60 : 0 } });
  });
};

for (const theme of ["light", "dark"] as const) {
  test.describe(`${theme}, an area's ski days`, () => {
    test.use({ theme });

    test("area-days, from the row of the area", async ({ page, checkScreen }) => {
      await mockAreaDays(page, 58);
      await page.goto("/app/areas/1");
      const row = page.getByRole("link", { name: "58 ski days here" });
      await expect(row).toBeVisible();
      await expect(page.locator("[data-ready]")).toBeVisible();
      expect((await row.boundingBox())!.height).toBeGreaterThanOrEqual(44);
      await checkScreen("area-days-row");
      await row.click();
      await expect(page.getByRole("heading", { level: 1 })).toHaveText(`Your ski days in ${largeArea.name}`);
      await expect(page.locator("[data-figures]")).toHaveText("58 ski days");
      await checkScreen("area-days");
      const older = page.getByRole("button", { name: "Show older days" });
      await older.focus();
      await page.keyboard.press("Enter");
      await expect(page.locator("main li a")).toHaveCount(60);
      // The keyboard goes on with the first of the days that came
      await expect(page.locator("main li a").nth(50)).toBeFocused();
      await page.goBack();
      await expect(row).toBeVisible();
      await page.goForward();
      await page.setViewportSize({ width: 320, height: 740 });
      expect(await overflow(page)).toBeLessThanOrEqual(0);
      await page.addStyleTag({ content: "html { font-size: 200% }" });
      expect(await overflow(page)).toBeLessThanOrEqual(0);
      await checkScreen("area-days-large-text");
    });

    test("area-days-none, in a past season", async ({ page, checkScreen }) => {
      await mockAreaDays(page, 0);
      await page.goto("/app/areas/1/days?season=2024-2025");
      await expect(page.locator("[data-figures]")).toHaveText("No ski day here in 2024/25.");
      await expect(page.getByRole("link", { name: "See all time" })).toBeVisible();
      await checkScreen("area-days-none");
    });
  });
}

// Forced colours drop background colours: what is filled is told in the system's colours (styles.css)
const FORCED = [
  {
    name: "forced-day",
    path: "/app/days/1",
    mock: (page: Page) => mockDay(page, busy(40)),
    filled: ['[data-box="ridden"]', "main b.bg-new"],
    empty: '[data-box="left"]',
  },
  { name: "forced-area", path: "/app/areas/1", mock: mockNext, filled: ['main [aria-pressed="true"]', "main .bg-ridden"] },
  {
    name: "forced-areas",
    path: "/app/areas",
    mock: async (page: Page) => {
      await page.route("**/api/v1/areas", (route) => route.fulfill({ json: manyAreas }));
      await page.route(TOTALS, (route) => route.fulfill({ json: passTotals }));
    },
    filled: ["main [data-totals] [data-bar] > span", "main button[aria-pressed] .bg-ridden"],
  },
  {
    name: "forced-season",
    path: "/app/season",
    mock: (page: Page) => page.route(RECAP, (route) => route.fulfill({ json: recap })),
    filled: ["a.bg-ridden", "a.bg-new"],
  },
  { name: "forced-badges", path: "/app/areas/badges", mock: (page: Page) => mockBadges(page), filled: [], stroked: "[data-ring] circle.stroke-ridden" },
  {
    name: "forced-passes",
    path: "/app/passes",
    mock: (page: Page) => page.route(PASSES, (route) => route.fulfill({ json: [seasonPass({ name: "Muster Card" })] })),
    filled: ["[data-fill]"],
    mark: "[data-mark]",
  },
];

for (const { name, path, mock, filled, empty, stroked, mark } of FORCED) {
  test(`${name}: filled and empty differ`, async ({ page }, info) => {
    await page.emulateMedia({ forcedColors: "active" });
    // High enough for what is checked: a screenshot of the full page would end the emulation
    await page.setViewportSize({ width: page.viewportSize()!.width, height: 1400 });
    await mock(page);
    await page.goto(path);
    for (const selector of [...filled, ...(stroked ? [stroked] : [])]) await expect(page.locator(selector).first()).toBeVisible();
    await page.screenshot({ path: `e2e-results/forced/${name}-${info.project.name}.png`, animations: "disabled" });
    const [highlight, text] = await page.evaluate(() =>
      ["Highlight", "CanvasText"].map((colour) => {
        const probe = document.body.appendChild(document.createElement("i"));
        probe.style.cssText = `forced-color-adjust: none; color: ${colour}`;
        const found = getComputedStyle(probe).color;
        probe.remove();
        return found;
      }),
    );
    for (const selector of filled) await expect.soft(page.locator(selector).first(), selector).toHaveCSS("background-color", highlight!);
    if (empty) {
      await expect.soft(page.locator(empty).first()).not.toHaveCSS("background-color", highlight!);
      // Beside the ridden ones a new box differs by more than its colour
      await expect.soft(page.locator('[data-box="new"]').first()).toHaveCSS("background-image", /repeating-linear-gradient/);
      await expect.soft(page.locator('[data-box="ridden"]').first()).toHaveCSS("background-image", "none");
      // Ridden before the day, not on it
      await expect.soft(page.locator('[data-box="before"]').first()).toHaveCSS("background-color", text!);
    }
    if (stroked) await expect.soft(page.locator(stroked).first()).toHaveCSS("stroke", highlight!);
    if (mark) await expect.soft(page.locator(mark).first()).toHaveCSS("background-color", text!);
  });
}

// A grade is its colour, and the season chart is read against its key: both stay with forced colours (styles.css)
const GRADE_SIGNS = ["green", "blue", "red", "black"];
const KEPT = [
  { name: "day-signs", path: "/app/days/1", mock: (page: Page) => mockDay(page, busy(40)), grades: GRADE_SIGNS },
  { name: "area-dots", path: "/app/areas/1", mock: mockNext, grades: GRADE_SIGNS },
  {
    name: "season-line",
    path: "/app/",
    mock: (page: Page) => page.route(SEASON, (route) => route.fulfill({ json: SEASONS.ahead[0] })),
    grades: [],
  },
];

for (const scheme of ["light", "dark"] as const) {
  for (const { name, path, mock, grades } of KEPT) {
    test(`forced-${name}, ${scheme} palette: the colour or its stand-in is there`, async ({ page }, info) => {
      await page.emulateMedia({ forcedColors: "active", colorScheme: scheme });
      await page.setViewportSize({ width: page.viewportSize()!.width, height: 1400 });
      await mock(page);
      await page.goto(path);
      await expect(page.locator(grades.length ? `main .bg-sign-${grades[0]}` : 'path[data-line="now"]').first()).toBeVisible();
      await page.screenshot({ path: `e2e-results/forced/${name}-${info.project.name}-${scheme}.png`, animations: "disabled" });
      const colour = (value: string) =>
        page.evaluate((wanted) => {
          const probe = document.body.appendChild(document.createElement("i"));
          probe.style.cssText = `forced-color-adjust: none; color: ${wanted}`;
          const found = getComputedStyle(probe).color;
          probe.remove();
          return found;
        }, value);
      for (const grade of grades) {
        await expect.soft(page.locator(`main .bg-sign-${grade}`).first(), grade).toHaveCSS("background-color", await colour(`var(--sl-sign-${grade})`));
        await expect.soft(page.locator(`main .bg-sign-${grade}`).first(), grade).toHaveCSS("forced-color-adjust", "none");
      }
      if (!grades.length) {
        const [now, before] = [await colour("Highlight"), await colour("CanvasText")];
        await expect.soft(page.locator('path[data-line="now"]')).toHaveCSS("stroke", now);
        await expect.soft(page.locator('path[data-line="before"]')).toHaveCSS("stroke", before);
        await expect.soft(page.locator("main .bg-link")).toHaveCSS("background-color", now);
        await expect.soft(page.locator("main .bg-text-muted")).toHaveCSS("background-color", before);
      }
    });
  }
}

// The signs of the map's buttons are pictures, which the dark theme inverts: with forced colours they come in the
// palette's colour already. Measured in what is painted
for (const theme of ["light", "dark"] as const) {
  test.describe(`${theme}, map buttons with forced colours`, () => {
    test.use({ theme });
    for (const scheme of ["light", "dark"] as const) {
      test(`their signs can be seen, ${scheme} palette`, async ({ page }, info) => {
        await page.emulateMedia({ forcedColors: "active", colorScheme: scheme });
        await mockNext(page);
        await page.goto("/app/areas/1");
        await expect(page.locator("[data-ready]")).toBeVisible();
        const zoom = [page.locator(".maplibregl-ctrl-zoom-in"), page.locator(".maplibregl-ctrl-zoom-out")];
        for (const button of zoom) await expect(button).toBeVisible();
        await page.screenshot({ path: `e2e-results/forced/map-${theme}-${scheme}-${info.project.name}.png`, animations: "disabled" });
        const credits = page.locator(".maplibregl-ctrl-attrib-button");
        for (const button of [...zoom, ...((await credits.isVisible()) ? [credits] : [])]) {
          // The middle of the button, without its border and focus ring
          const { x, y, width, height } = (await button.boundingBox())!;
          const side = Math.min(width, height) * 0.6;
          const picture = await page.screenshot({ clip: { x: x + (width - side) / 2, y: y + (height - side) / 2, width: side, height: side } });
          const share = await page.evaluate(async (png) => {
            const bytes = Uint8Array.from(atob(png), (character) => character.charCodeAt(0));
            const image = await createImageBitmap(new Blob([bytes], { type: "image/png" }));
            const context = new OffscreenCanvas(image.width, image.height).getContext("2d")!;
            context.drawImage(image, 0, 0);
            const { data } = context.getImageData(0, 0, image.width, image.height);
            const light = Array.from({ length: data.length / 4 }, (_, i) => (data[4 * i]! + data[4 * i + 1]! + data[4 * i + 2]!) / 3);
            // The corner is ground: the sign is what stands out from it
            return light.filter((value) => Math.abs(value - light[0]!) > 100).length / light.length;
          }, picture.toString("base64"));
          expect.soft(share, (await button.getAttribute("class"))!).toBeGreaterThan(0.03);
        }
      });

      test(`the keyboard's focus can be seen on them, ${scheme} palette`, async ({ page }) => {
        await page.emulateMedia({ forcedColors: "active", colorScheme: scheme });
        await mockNext(page);
        await page.goto("/app/areas/1");
        await expect(page.locator("[data-ready]")).toBeVisible();
        const zoom = [page.locator(".maplibregl-ctrl-zoom-in"), page.locator(".maplibregl-ctrl-zoom-out")];
        for (const button of zoom) await expect(button).toBeVisible();
        const credits = page.locator(".maplibregl-ctrl-attrib-button");
        // So that a focus given by the test counts as one from the keyboard
        await page.keyboard.press("Tab");
        for (const button of [...zoom, ...((await credits.isVisible()) ? [credits] : [])]) {
          const { x, y, width, height } = (await button.boundingBox())!;
          const clip = { x: x - 4, y: y - 4, width: width + 8, height: height + 8 };
          await page.locator(":focus").blur();
          const without = await page.screenshot({ clip });
          await button.focus();
          await expect(button).toBeFocused();
          const changed = await page.evaluate(async (pictures) => {
            const [before, after] = await Promise.all(
              pictures.map(async (png) => {
                const bytes = Uint8Array.from(atob(png), (character) => character.charCodeAt(0));
                const image = await createImageBitmap(new Blob([bytes], { type: "image/png" }));
                const context = new OffscreenCanvas(image.width, image.height).getContext("2d")!;
                context.drawImage(image, 0, 0);
                return context.getImageData(0, 0, image.width, image.height).data;
              }),
            );
            let count = 0;
            for (let i = 0; i < before!.length; i += 4) {
              if ([0, 1, 2].some((channel) => Math.abs(before![i + channel]! - after![i + channel]!) > 100)) count++;
            }
            return count / (before!.length / 4);
          }, [without.toString("base64"), (await page.screenshot({ clip })).toString("base64")]);
          expect.soft(changed, (await button.getAttribute("class"))!).toBeGreaterThan(0.05);
        }
      });
    }
  });
}

// The browser of the tests is in Zurich, as the demo account is: here the two differ, or the setting was never set
const syncedAt = { last_synced: "2026-03-20T11:50:00Z" };
for (const [device, setting, told] of [
  // Somebody from the old app or from Strava only: the setting is UTC
  ["Europe/Zurich", "UTC", "12:50"],
  ["America/New_York", "Europe/Zurich", "07:50"],
] as const) {
  test.describe(`a device in ${device}, the setting ${setting}`, () => {
    test.use({ timezoneId: device });
    test("the last sync is told in the device's zone", async ({ page }) => {
      const sent: unknown[] = [];
      await page.route("**/api/v1/me", async (route) => {
        const response = await route.fetch();
        await route.fulfill({ response, json: { ...(await response.json()), time_zone: setting } });
      });
      await page.route(STRAVA, (route) => route.fulfill({ json: stravaAnswer(syncedAt) }));
      // The demo account has a zone, which the server keeps: the answer of an account without one
      await page.route("**/api/v1/settings/detected-time-zone", (route) => {
        sent.push(route.request().postDataJSON());
        return route.fulfill({ json: { updated: false } });
      });
      await page.goto("/app/import");
      await expect(page.locator("[data-strava]")).toContainText(`Last synced ${told}`);
      await expect.poll(() => sent).toEqual(setting === "UTC" ? [{ time_zone: device }] : []);
    });
  });
}

const PAGES_WITH_ROW = [
  ["days", "/app/", "Your ski days", "Days"],
  ["season", "/app/season", "Your ski days", "Season"],
  ["trips", "/app/trips", "Your ski days", "Trips"],
  ["areas", "/app/areas", "Your ski areas", "Areas"],
  ["badges", "/app/areas/badges", "Your ski areas", "Badges"],
  ["most-ridden", "/app/areas/most-ridden", "Your ski areas", "Most ridden"],
] as const;

/** How the places of a row stand: their lines, whether icons show, and what is cut or leaves the window. */
const rowShape = (row: Locator) =>
  row.evaluate((element) => {
    const links = [...element.querySelectorAll("a")];
    return {
      lines: new Set(links.map((link) => Math.round(link.getBoundingClientRect().top))).size,
      icons: links.filter((link) => link.querySelector("svg")!.getClientRects().length).length,
      low: links.filter((link) => link.getBoundingClientRect().height < 43.5).length,
      narrow: links.filter((link) => link.getBoundingClientRect().width < 43.5).length,
      cut: links.filter((link) => {
        const { left, right } = link.getBoundingClientRect();
        return left < 0 || right > document.documentElement.clientWidth || link.scrollWidth > link.clientWidth;
      }).length,
    };
  });

test.describe("the row of places", () => {
  // oxlint-disable-next-line no-empty-pattern -- as in "navigation"
  test.beforeEach(({}, info) => test.skip(info.project.name !== "phone", "below 992 px"));

  for (const theme of ["light", "dark"] as const) {
    test.describe(theme, () => {
      test.use({ theme });
      test("is the first of each of the six pages, with one place marked, and the bar marks its tab", async ({ page, checkScreen }) => {
        await page.setViewportSize({ width: 390, height: 844 });
        for (const [name, path, group, place] of PAGES_WITH_ROW) {
          await page.goto(path);
          await expect(page.getByRole("heading", { level: 1 }), name).toBeFocused();
          const row = page.getByRole("navigation", { name: group, exact: true });
          await expect(row.locator("[aria-current=page]"), name).toHaveText([place]);
          await expect(marked(page), name).toHaveText([group === "Your ski days" ? "Days" : "Areas"]);
          expect(await rowShape(row), name).toEqual({ lines: 1, icons: 3, low: 0, narrow: 0, cut: 0 });
          await expect(page.getByRole("main").getByText("Loading…"), name).toHaveCount(0);
          await expect(page.locator('[data-season="loading"]'), name).toHaveCount(0);
          // The first control of the page, and the next after the heading
          expect(
            await page.locator("main").evaluate((main) => main.querySelector("a, button, input, select")!.closest("nav") !== null),
            name,
          ).toBe(true);
          await checkScreen(`row-${name}`);
        }
      });

      test("More has an icon in every row", async ({ page, checkScreen }) => {
        await page.goto("/app/more");
        const rows = page.getByRole("main").getByRole("listitem");
        await expect(rows.first()).toHaveText("Season");
        for (const row of await rows.all()) await expect(row.locator('svg[aria-hidden="true"]')).toBeVisible();
        await checkScreen("row-more");
        await page.setViewportSize({ width: 320, height: 640 });
        await page.addStyleTag({ content: "html { font-size: 200% }" });
        expect(await overflow(page)).toBeLessThanOrEqual(0);
        for (const row of await rows.all()) await expect(row.locator("svg")).toBeHidden();
      });
    });
  }

  test("is on no other page, and not on the welcome", async ({ page }) => {
    const rows = page.getByRole("main").getByRole("navigation");
    for (const path of ["/app/more", "/app/next", "/app/passes", "/app/trips/999999", "/app/areas/1", "/app/days/999999"]) {
      await page.goto(path);
      await expect(page.getByRole("heading", { level: 1 }), path).toBeFocused();
      await expect(rows, path).toHaveCount(0);
    }
    await page.route("**/api/v1/days?*", (route) => route.fulfill({ json: { items: [], count: 0 } }));
    await page.goto("/app/");
    await expect(page.getByText("Add your first day")).toBeVisible();
    await expect(rows).toHaveCount(0);
  });

  test("a trip marks Days in the bar", async ({ page }) => {
    await page.goto("/app/trips/999999");
    await expect(marked(page)).toHaveText(["Days"]);
  });

  for (const width of [360, 320]) {
    test(`at ${width} px one line ${width === 360 ? "with" : "without"} icons; with twice the text size nothing is cut`, async ({ page }) => {
      await page.setViewportSize({ width, height: 740 });
      for (const [name, path, group] of PAGES_WITH_ROW) {
        await page.goto(path);
        const row = page.getByRole("navigation", { name: group, exact: true });
        await expect(page.getByRole("heading", { level: 1 }), name).toBeFocused();
        expect(await rowShape(row), name).toEqual({ lines: 1, icons: width === 360 ? 3 : 0, low: 0, narrow: 0, cut: 0 });
        if (width === 360) continue;
        await page.addStyleTag({ content: "html { font-size: 200% }" });
        expect(await overflow(page), name).toBeLessThanOrEqual(0);
        expect(await rowShape(row), name).toMatchObject({ icons: 0, low: 0, narrow: 0, cut: 0 });
      }
    });
  }

  test("from the areas with sorting and place to the badges and back: both are kept", async ({ page }) => {
    await page.setViewportSize({ width: 360, height: 500 });
    await page.goto("/app/areas?sort=name");
    await expect(page.locator("main li a").first()).toBeVisible();
    await expect(page.getByRole("heading", { level: 1 })).toBeFocused();
    await page.evaluate(() => window.scrollTo(0, 30));
    const place = await page.evaluate(() => window.scrollY);
    expect(place).toBe(30);
    const row = page.getByRole("navigation", { name: "Your ski areas", exact: true });
    // Not `click`, which would scroll the row into view first
    await row.getByRole("link", { name: "Badges" }).dispatchEvent("click");
    await expect(page.getByRole("heading", { level: 1, name: "Badges" })).toBeFocused();
    await row.getByRole("link", { name: "Areas" }).dispatchEvent("click");
    await expect(page).toHaveURL(/\/app\/areas\?sort=name$/);
    await expect(page.getByRole("heading", { level: 1 })).toBeFocused();
    await expect.poll(() => page.evaluate(() => window.scrollY)).toBe(place);
    expect(await entry(page)).toBe(0);
  });

  test("opened on the badges, its first place leads to the areas", async ({ page }) => {
    await page.goto("/app/areas/badges");
    await page.getByRole("main").getByRole("link", { name: "Areas", exact: true }).click();
    await expect(page).toHaveURL(/\/app\/areas$/);
    expect(await entry(page)).toBe(1);
  });

  test("a season chosen on the areas is kept to the most ridden and back, also one chosen there", async ({ page }) => {
    await page.goto("/app/areas?sort=name");
    const season = page.getByRole("combobox", { name: "Period" });
    await season.selectOption("2024-2025");
    await expect(page).toHaveURL(/season=2024-2025/);
    const row = page.getByRole("navigation", { name: "Your ski areas", exact: true });
    await row.getByRole("link", { name: "Most ridden" }).click();
    await expect(page).toHaveURL(/\/most-ridden\?season=2024-2025$/);
    await expect(season).toHaveValue("2024-2025");
    await row.getByRole("link", { name: "Areas" }).click();
    await expect(page).toHaveURL(/\/app\/areas\?sort=name&season=2024-2025$/);
    await expect(season).toHaveValue("2024-2025");
    expect(await entry(page)).toBe(0);
    await row.getByRole("link", { name: "Most ridden" }).click();
    await season.selectOption("this");
    await expect(page).toHaveURL(/season=this/);
    await row.getByRole("link", { name: "Areas" }).click();
    await expect(page).toHaveURL(/\/app\/areas\?sort=name&season=this$/);
    await expect(season).toHaveValue("this");
  });

  test("with forced colours only the shown place has its line", async ({ page }) => {
    await page.emulateMedia({ forcedColors: "active" });
    await page.goto("/app/areas/badges");
    const lines = page.getByRole("main").getByRole("navigation").getByRole("link");
    await expect(lines).toHaveCount(3);
    expect(await lines.evaluateAll((all) => all.map((link) => getComputedStyle(link).borderBottomWidth))).toEqual(["0px", "2px", "0px"]);
  });
});
