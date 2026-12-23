import type { AreaMap, Ridden } from "../api/areas";

type Lift = [id: number, name: string | null, type: string];
type Way = [id: number, piste: number, name: string | null, difficulty: string | null, change?: { ref?: string; counted?: boolean }];

const line = { type: "LineString" as const, coordinates: [] };

/** A map document with its boundary in Europe unless `at` says otherwise. */
export const areaMap = (lifts: Lift[], ways: Way[], [lon, lat] = [8, 47]): AreaMap => ({
  id: 3,
  name: "Fictive Peak",
  attribution: "",
  boundary: { type: "MultiPolygon", coordinates: [[[[lon!, lat!], [lon! + 0.2, lat!], [lon! + 0.2, lat! + 0.1], [lon!, lat!]]]] },
  lifts: {
    type: "FeatureCollection",
    features: lifts.map(([id, name, type]) => ({ type: "Feature", id, geometry: line, properties: { name, type } })),
  },
  pistes: {
    type: "FeatureCollection",
    features: ways.map(([id, piste, name, difficulty, change = {}]) => ({
      type: "Feature",
      id,
      geometry: line,
      properties: { name, ref: change.ref ?? null, difficulty, counted: change.counted ?? true, piste },
    })),
  },
});

const rows = (of: Record<number, string>) =>
  Object.entries(of).map(([id, first_ridden]) => ({ id: Number(id), first_ridden, rides: 1 }));

/** Ids with the day each was first ridden. */
export const ridden = (lifts: Record<number, string> = {}, pistes: Record<number, string> = {}, excluded: string[] = []): Ridden => {
  return { lifts: rows(lifts), pistes: rows(pistes), excluded_lift_types: excluded };
};
