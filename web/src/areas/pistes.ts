import type { AreaMap, Ridden } from "../api/areas";
import { gradeOf, liftKind, type Piste, schemeAt } from "../lines/signs";

/**
 * A lift or a whole piste of an area, ridden in the period if it has a date. A piste of which something was ridden
 * has `started`, the day of the first part, and `share`, the percentage of its length ridden.
 */
export type Line = {
  id: number;
  name: string | null;
  firstRidden: string | null;
  started?: string;
  share?: number;
} & ({ lift: { type: string } } | { piste: Pick<Piste, "name" | "ref" | "difficulty" | "place" | "length"> });

/** One name for a lift or a whole piste: their ids can be the same. */
export const keyOf = (line: Line) => `${"lift" in line ? "lift" : "piste"}-${line.id}`;

/** Lift types as `liftKind` names them, the ones that carry furthest first. */
export const LIFT_GROUPS = [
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
  "other",
] as const;

/** What the list groups by and the filter offers: a lift type or a grade's colour. */
export const groupOf = (line: Line, scheme: ReturnType<typeof schemeAt>) =>
  "lift" in line ? liftKind(line.lift) : gradeOf(line.piste.difficulty, scheme).key;

/** The middle of the box around the boundary. */
export function middle({ coordinates }: AreaMap["boundary"]): [number, number] {
  let [west, south, east, north] = [180, 90, -180, -90];
  for (const [lon = 0, lat = 0] of coordinates.flat(2)) {
    [west, south, east, north] = [Math.min(west, lon), Math.min(south, lat), Math.max(east, lon), Math.max(north, lat)];
  }
  return [(west + east) / 2, (south + north) / 2];
}

/**
 * The area's lines as the list and the figures count them, by the rules of `GET /areas`: lifts without the types the
 * user leaves out; ways with the same `piste` are one piste, which counts if a way is `counted`. Whether a piste is
 * ridden, and since when, is the server's answer.
 */
export function joinLines(map: AreaMap, ridden: Ridden): Line[] {
  const excluded = new Set(ridden.excluded_lift_types);
  const lifts = new Map(ridden.lifts.map(({ id, first_ridden }) => [id, first_ridden]));
  const progress = new Map(ridden.pistes.map((piste) => [piste.id, piste]));
  const pistes = new Map<number, Extract<Line, { piste: object }>>();
  const listed = new Set<number>();
  for (const { properties } of map.pistes.features) {
    const { piste, name, ref, counted, place, length } = properties;
    // A document stored for offline use may lack the whole piste's grade
    const difficulty = properties.piste_difficulty !== undefined ? properties.piste_difficulty : properties.difficulty;
    const found = pistes.get(piste) ?? { id: piste, name: null, firstRidden: null, piste: { name: null, ref: null, difficulty, ...(place && { place }), ...(length != null && { length }) } };
    pistes.set(piste, found);
    // A part may carry only the number: the name is the piste's. An empty name or number is none
    found.name = found.piste.name ||= name || null;
    found.piste.ref ||= ref || null;
    if (counted) listed.add(piste);
  }
  for (const [id, { share, started, first_ridden }] of progress) {
    const found = pistes.get(id);
    if (found) Object.assign(found, { share, started, firstRidden: first_ridden });
  }
  return [
    ...map.lifts.features
      .filter(({ properties }) => !excluded.has(properties.type))
      .map(({ id, properties }) => ({
        id,
        name: properties.name,
        firstRidden: lifts.get(id) ?? null,
        lift: { type: properties.type },
      })),
    ...[...pistes.values()].filter((piste) => listed.has(piste.id)),
  ];
}
