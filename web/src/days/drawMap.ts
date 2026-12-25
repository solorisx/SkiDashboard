import { type LineLayerSpecification, LngLatBounds, type LngLatLike, Marker } from "maplibre-gl";

import type { Day, DayMapData, MapConfig } from "../api/days";
import { gradeOf, type Lift, type Piste, schemeOf, signElement } from "../lines/signs";
import { createMap, token } from "../map/createMap";
import { t } from "../messages";
import { newLines } from "./newLines";

/** Where on a line a sign may sit: the middle first. */
const SHARES = [0.5, 0.4, 0.6, 0.3, 0.7, 0.2, 0.8, 0.1, 0.9];

/** The point at a share of the line's length, in degrees: exact enough for a sign. */
function along(line: number[][], share: number): [number, number] {
  const steps = line.slice(1).map(([x = 0, y = 0], i) => Math.hypot(x - (line[i]?.[0] ?? 0), y - (line[i]?.[1] ?? 0)));
  let left = share * steps.reduce((sum, step) => sum + step, 0);
  let i = 0;
  while (i < steps.length - 1 && left > steps[i]!) left -= steps[i++]!;
  const [ax = 0, ay = 0] = line[i] ?? [];
  const [bx = ax, by = ay] = line[i + 1] ?? [];
  const part = steps[i] ? left / steps[i]! : 0;
  return [ax + (bx - ax) * part, ay + (by - ay) * part];
}

/** A line layer of the day's features with `key` equal to `value`. */
const layer = (id: string, key: string, value: string | boolean, paint: NonNullable<LineLayerSpecification["paint"]>) => ({
  id,
  type: "line" as const,
  source: "day",
  filter: ["==", ["get", key], value] as ["==", ["get", string], string | boolean],
  layout: { "line-cap": "round" as const, "line-join": "round" as const },
  paint,
});

/**
 * Draws into `container` and returns the clean-up. Throws without WebGL2; calls `fail` if the worker doesn't run,
 * and `drawn` once the lines are there.
 */
export function drawMap(
  container: HTMLElement,
  runs: Day["runs"],
  timeZone: string,
  lines: DayMapData,
  config: MapConfig,
  dark: boolean,
  fail: () => void,
  drawn: () => void,
): () => void {
  const fresh = newLines(runs);
  const pisteRides = runs.flatMap((run) => run.pistes);
  const grades = new globalThis.Map(pisteRides.flatMap((piste) => piste.piste_ids.map((id) => [id, piste.difficulty] as const)));
  const bounds = new LngLatBounds();
  const line = (coordinates: number[][], kind: string, isNew = false, colour = "") => {
    for (const [lon, lat] of coordinates) bounds.extend([lon ?? 0, lat ?? 0]);
    return { type: "Feature" as const, properties: { kind, new: isNew, colour }, geometry: { type: "LineString" as const, coordinates } };
  };
  // Each way in its own grade. An older server or a stored answer has only the run's
  const pisteColour = ({ id, difficulty }: DayMapData["pistes"][number]) =>
    token(gradeOf(difficulty !== undefined ? difficulty : (grades.get(id) ?? null), schemeOf(timeZone)).token);
  const features = [
    ...lines.track.map((part) => line(part, "track")),
    ...lines.lifts.map(({ id, coordinates }) => line(coordinates, "lift", fresh.lifts.has(id))),
    ...lines.pistes.map((way) => line(way.coordinates, "piste", fresh.pistes.has(way.id), pisteColour(way))),
  ];
  // Without lifts and pistes the track is all there is to see
  const bare = !lines.lifts.length && !lines.pistes.length;
  // The signs are placed once the map exists, and again after a refit
  let place: (() => void) | undefined;
  const { map, remove } = createMap(container, {
    config,
    dark,
    title: t(runs.length ? "map.title" : "map.titleNoRuns"),
    bounds,
    source: "day",
    data: { type: "FeatureCollection", features },
    layers: [
      // The marker pen lies under the lines
      layer("new", "new", true, { "line-color": token("new"), "line-width": 17 }),
      layer("track", "kind", "track", { "line-color": token("chart-6"), ...(bare ? { "line-width": 4 } : { "line-width": 1.5, "line-opacity": 0.55 }) }),
      layer("lift-edge", "kind", "lift", { "line-color": token("on-primary"), "line-width": 5 }),
      layer("lift", "kind", "lift", { "line-color": token("sign-black"), "line-width": 2 }),
      layer("piste-edge", "kind", "piste", { "line-color": token("on-primary"), "line-width": 7.5 }),
      layer("piste", "kind", "piste", { "line-color": ["get", "colour"], "line-width": 4 }),
    ],
    fail,
    drawn,
    refit: () => place?.(),
  });
  // Signs only on what was new: the map answers "where was that?"
  const signs: { marker: Marker; spots: [number, number][] }[] = [];
  const signed = new Set<Lift | Piste>();
  const sign = (ride: Lift | Piste | undefined, coordinates: number[][]) => {
    // A piste of several OSM parts gets one sign
    if (!ride || signed.has(ride)) return;
    signed.add(ride);
    const spots = SHARES.map((share) => along(coordinates, share));
    signs.push({ marker: new Marker({ element: signElement(ride, timeZone) }).setLngLat(spots[0]!).addTo(map), spots });
  };
  const newPistes = new globalThis.Map(
    pisteRides.filter((piste) => piste.is_new_ever).flatMap((piste) => piste.piste_ids.map((id) => [id, piste] as const)),
  );
  const newLifts = new globalThis.Map(
    runs.flatMap((run) => run.lifts.filter((lift) => lift.is_new_ever).map((lift) => [lift.lift_id, lift] as const)),
  );
  for (const { id, coordinates } of lines.pistes) sign(newPistes.get(id), coordinates);
  for (const { id, coordinates } of lines.lifts) sign(newLifts.get(id), coordinates);
  /** Each sign goes to the spot on its line with the most room to the signs before it. */
  place = () => {
    const taken: { x: number; y: number }[] = [];
    for (const { marker, spots } of signs) {
      const room = (spot: LngLatLike) => {
        const at = map.project(spot);
        return Math.min(40, ...taken.map(({ x, y }) => Math.hypot(x - at.x, y - at.y)));
      };
      const best = spots.reduce((a, b) => (room(b) > room(a) ? b : a));
      taken.push(map.project(best));
      marker.setLngLat(best);
    }
  };
  place();
  return remove;
}
