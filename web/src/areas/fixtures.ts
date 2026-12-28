import type { Badges } from "../api/badges";
import type { AreaMap, Ridden } from "../api/areas";

type Lift = [id: number, name: string | null, type: string];
type Way = [id: number, piste: number, name: string | null, difficulty: string | null, change?: { ref?: string; counted?: boolean; osm_way?: number | null; piste_difficulty?: string | null; place?: { kind: "from" | "to" | "near"; lift: string }; length?: number }];

const line = (lon: number, lat: number, length = 0.01) => ({
  type: "LineString" as const,
  coordinates: [
    [lon, lat],
    [lon, lat + length],
  ],
});

/** A map document with its boundary in Europe unless `at` says otherwise. */
export const areaMap = (lifts: Lift[], ways: Way[], [lon, lat] = [8, 47]): AreaMap => ({
  id: 3,
  name: "Fictive Peak",
  attribution: "",
  boundary: { type: "MultiPolygon", coordinates: [[[[lon!, lat!], [lon! + 0.2, lat!], [lon! + 0.2, lat! + 0.1], [lon!, lat!]]]] },
  lifts: {
    type: "FeatureCollection",
    features: lifts.map(([id, name, type]) => ({
      type: "Feature",
      id,
      geometry: line(lon!, lat!),
      properties: { name, type, osm_way: 1000 + id },
    })),
  },
  pistes: {
    type: "FeatureCollection",
    features: ways.map(([id, piste, name, difficulty, change = {}]) => ({
      type: "Feature",
      id,
      geometry: line(lon!, lat!),
      properties: {
        name,
        ref: change.ref ?? null,
        ...(change.place && { place: change.place }),
        ...(change.length !== undefined && { length: change.length }),
        difficulty,
        piste_difficulty: change.piste_difficulty === undefined ? difficulty : change.piste_difficulty,
        counted: change.counted ?? true,
        piste,
        osm_way: change.osm_way === undefined ? 1000 + id : change.osm_way,
      },
    })),
  },
});

/** The day a piste was ridden, or how far it got: the share, the first day and, once over half, the day it was. */
type Piste = string | { share: number; started: string; first?: string };

/** Lift ids with the day each was first ridden, and piste ids. */
export const ridden = (
  lifts: Record<number, string> = {},
  pistes: Record<number, Piste> = {},
  excluded: string[] = [],
  piste_share: number | null = null,
  days = 0,
): Ridden => {
  return {
    days,
    piste_share,
    lifts: Object.entries(lifts).map(([id, first_ridden]) => ({ id: Number(id), first_ridden, rides: 1 })),
    pistes: Object.entries(pistes).map(([id, piste]) =>
      typeof piste === "string"
        ? { id: Number(id), share: 100, started: piste, first_ridden: piste }
        : { id: Number(id), share: piste.share, started: piste.started, first_ridden: piste.first ?? null },
    ),
    excluded_lift_types: excluded,
  };
};

type Earned = Badges["earned"][number];
type Next = Badges["next"][number];

export const badgeArea = (id: number, name: string, country: string | null = "CH", has_page = true) => ({ id, name, country, has_page });

export const badgePlace = (code: string, name_en: string) => ({ code, name: name_en, name_en, name_de: name_en, name_fr: name_en });

export const earnedBadge = (family: Earned["family"], change: Partial<Earned> = {}): Earned => ({
  family,
  step: family === "lifts" || family === "pistes" ? 100 : null,
  rarity: "gold",
  name: `Stored name of ${family}`,
  description: "",
  day_id: 1,
  date: "2025-03-09",
  area: badgeArea(3, "Fictive Peak"),
  network: null,
  place: null,
  new_since: 0,
  ...change,
});

export const nextBadge = (family: Next["family"], done: number, needed: number, change: Partial<Next> = {}): Next => ({
  family,
  step: family === "lifts" || family === "pistes" ? 100 : null,
  rarity: "gold",
  name: `Stored name of ${family}`,
  area: badgeArea(3, "Fictive Peak"),
  network: null,
  place: null,
  done,
  needed,
  to_go: needed - done,
  ...change,
});
