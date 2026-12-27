import { type ExpressionSpecification, type LineLayerSpecification, LngLatBounds, Marker } from "maplibre-gl";

import type { DayMapData, MapConfig } from "../api/days";
import { gradeColours, nearest, widths } from "../areas/drawArea";
import { schemeOf, signElement } from "../lines/signs";
import { createMap, token } from "../map/createMap";
import { placeOf } from "../map/osm";
import type { Piste } from "./parts";

export type CheckData = { title: string; track: DayMapData["track"]; pistes: Piste[]; timeZone: string };

const feature = (coordinates: number[][], kind: "way" | "covered" | "track", key = "", colour = "") => ({
  type: "Feature" as const,
  properties: { kind, key, colour },
  geometry: { type: "LineString" as const, coordinates },
});

/** A feature per way, one per piece of it that was near a run, and the track. `key` is the way's id. */
export function checkFeatures({ track, pistes, timeZone }: CheckData, dark = false) {
  return [
    // What isn't counted lies on top of what is, and has the first go at a tap
    ...pistes
      .toSorted((a, b) => Number(b.counted) - Number(a.counted))
      .flatMap(({ difficulty, ways }) => {
        const { edge } = gradeColours(difficulty, schemeOf(timeZone), dark);
        return ways.flatMap(({ id, coordinates, covered }) => [
          feature(coordinates, "way", String(id), edge),
          ...covered.map((piece) => feature(piece, "covered", String(id), edge)),
        ]);
      }),
    ...track.map((part) => feature(part, "track")),
  ];
}

const LIT = (key: string): ExpressionSpecification => ["all", ["==", ["get", "kind"], "way"], ["==", ["get", "key"], key]];

function layer(id: string, kind: string, paint: NonNullable<LineLayerSpecification["paint"]>, cap: "round" | "butt" = "round"): LineLayerSpecification {
  return { id, type: "line", source: "check", filter: ["==", ["get", "kind"], kind], layout: { "line-cap": cap, "line-join": "round" }, paint };
}

/** Bottom up. A way is hollow, and filled in its colour where a run was near it; the track is a thin line over all. */
const layers = (): LineLayerSpecification[] => [
  { ...layer("lit", "way", { "line-color": token("slope"), "line-width": widths(16, 26), "line-opacity": 0.45 }), filter: LIT("") },
  layer("way-edge", "way", { "line-color": ["get", "colour"], "line-width": widths(5, 9) }),
  layer("way-inside", "way", { "line-color": token("bg-card"), "line-width": widths(2.6, 5.4) }),
  // Ends where the figures say, not half a width later
  layer("covered", "covered", { "line-color": ["get", "colour"], "line-width": widths(5, 9) }, "butt"),
  layer("track-edge", "track", { "line-color": token("bg-card"), "line-width": 3.4 }),
  layer("track", "track", { "line-color": token("text-primary"), "line-width": 1.6 }),
];

/**
 * Draws into `container`. Throws without WebGL2; calls `fail` if the worker doesn't run, and `drawn` once the lines are
 * there. `light` marks a way with a halo and the sign of its piste, and moves nothing else.
 */
export function drawCheck(
  container: HTMLElement,
  { data, config, dark, onTap }: { data: CheckData; config: MapConfig; dark: boolean; onTap: (way: number) => void },
  fail: () => void,
  drawn: () => void,
) {
  const features = checkFeatures(data, dark);
  const ways = features.filter(({ properties }) => properties.kind === "way");
  const bounds = new LngLatBounds();
  for (const { geometry } of features) {
    for (const [lon = 0, lat = 0] of geometry.coordinates) bounds.extend([lon, lat]);
  }
  const { map, remove } = createMap(container, {
    config,
    dark,
    title: data.title,
    bounds,
    source: "check",
    data: { type: "FeatureCollection", features },
    layers: layers(),
    fail,
    drawn,
  });
  // The layers exist once the style is loaded
  let loaded = false;
  let lit = "";
  let sign: Marker | undefined;
  const apply = () => loaded && map.setFilter("lit", LIT(lit));
  map.on("load", () => {
    loaded = true;
    apply();
  });
  // Beside all lines nothing changes
  map.on("click", ({ point }) => {
    const key = nearest(point, ways, map);
    if (key) onTap(Number(key));
  });
  return {
    light(id: number) {
      lit = String(id);
      apply();
      sign?.remove();
      const piste = data.pistes.find((one) => one.ways.some((way) => way.id === id));
      const way = piste?.ways.find((one) => one.id === id);
      if (!piste || !way) return;
      const [lon = 0, lat = 0] = placeOf([{ geometry: way, properties: {} }]).at;
      // Beside the line: over it, it would hide whether a short way is filled
      const element = signElement({ ref: piste.ref, difficulty: piste.difficulty }, data.timeZone, "ring-on-primary");
      sign = new Marker({ element, offset: [24, 0] }).setLngLat([lon, lat]).addTo(map);
    },
    remove,
  };
}
