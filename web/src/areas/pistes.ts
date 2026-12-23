import type { AreaMap, Ridden } from "../api/areas";
import { gradeOf, liftKind, schemeAt } from "../lines/signs";

/** A lift or a whole piste of an area, ridden in the period if it has a date. */
export type Line = {
  id: number;
  name: string | null;
  firstRidden: string | null;
} & ({ lift: { type: string } } | { piste: { name: string | null; ref: string | null; difficulty: string | null } });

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

/** When each line was first ridden. */
const firstOf = (lines: Ridden["lifts"]) => new Map(lines.map(({ id, first_ridden }) => [id, first_ridden]));

/**
 * The area's lines as the list and the figures count them, by the rules of `GET /areas`: lifts without the types the
 * user leaves out; ways with the same `piste` are one piste, which counts if a way is `counted` and is ridden if a
 * counted way is, first on the earliest such day.
 */
export function joinLines(map: AreaMap, ridden: Ridden): Line[] {
  const excluded = new Set(ridden.excluded_lift_types);
  const lifts = firstOf(ridden.lifts);
  const ways = firstOf(ridden.pistes);
  const pistes = new Map<number, Extract<Line, { piste: object }>>();
  const listed = new Set<number>();
  for (const { id, properties } of map.pistes.features) {
    const { piste, name, ref, difficulty, counted } = properties;
    const found = pistes.get(piste) ?? { id: piste, name: null, firstRidden: null, piste: { name: null, ref: null, difficulty } };
    pistes.set(piste, found);
    // A part may carry only the number: the name is the piste's. An empty name or number is none
    found.name = found.piste.name ||= name || null;
    found.piste.ref ||= ref || null;
    if (!counted) continue;
    listed.add(piste);
    const first = ways.get(id);
    if (first && (!found.firstRidden || first < found.firstRidden)) found.firstRidden = first;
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
