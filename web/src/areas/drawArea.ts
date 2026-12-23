import { type ExpressionSpecification, type GeoJSONSource, type LineLayerSpecification, LngLatBounds, type Map } from "maplibre-gl";

import type { AreaMap } from "../api/areas";
import type { MapConfig } from "../api/days";
import { gradeOf, type schemeAt } from "../lines/signs";
import { createMap, token } from "../map/createMap";
import { keyOf, type Line } from "./pistes";

/** What the map shows: the area's geometry, the lines the list counts, and those the filter shows. */
export type AreaData = { geometry: AreaMap; lines: Line[]; matching: Set<string>; scheme: ReturnType<typeof schemeAt> };

/** A tap this near a line, in pixels, means it. */
const TAP = 14;

/**
 * A feature per way. `key` is that of its line, the same for all ways of a piste. A way of a piste that counts for
 * nothing is a `link`. Lifts of a type the user leaves out are no lines and not drawn.
 */
export function areaFeatures({ geometry, lines, matching, scheme }: AreaData) {
  const byKey = new globalThis.Map(lines.map((line) => [keyOf(line), line]));
  const feature = (coordinates: number[][], kind: "lift" | "piste" | "link", key: string, line?: Line) => ({
    type: "Feature" as const,
    properties: {
      kind,
      key,
      ridden: Boolean(line?.firstRidden),
      dim: line !== undefined && !matching.has(key),
      colour: line && "piste" in line ? token(gradeOf(line.piste.difficulty, scheme).token) : "",
    },
    geometry: { type: "LineString" as const, coordinates },
  });
  return [
    ...geometry.lifts.features.flatMap(({ id, geometry: { coordinates } }) => {
      const line = byKey.get(`lift-${id}`);
      return line ? [feature(coordinates, "lift", keyOf(line), line)] : [];
    }),
    ...geometry.pistes.features.map(({ geometry: { coordinates }, properties: { piste } }) => {
      const line = byKey.get(`piste-${piste}`);
      return feature(coordinates, line ? "piste" : "link", `piste-${piste}`, line);
    }),
  ];
}
type Feature = ReturnType<typeof areaFeatures>[number];

function distance(x: number, y: number, a: { x: number; y: number }, b: { x: number; y: number }) {
  const [dx, dy] = [b.x - a.x, b.y - a.y];
  const share = Math.max(0, Math.min(1, ((x - a.x) * dx + (y - a.y) * dy) / (dx * dx + dy * dy || 1)));
  return Math.hypot(x - a.x - share * dx, y - a.y - share * dy);
}

/** The key of the line nearest to the point, if one is within reach. */
export function nearest({ x, y }: { x: number; y: number }, features: Feature[], map: Pick<Map, "project" | "unproject">) {
  // Only ways whose box reaches the tap are projected: there are many
  const a = map.unproject([x - TAP, y - TAP]);
  const b = map.unproject([x + TAP, y + TAP]);
  const [west, east] = [Math.min(a.lng, b.lng), Math.max(a.lng, b.lng)];
  const [south, north] = [Math.min(a.lat, b.lat), Math.max(a.lat, b.lat)];
  let found: string | null = null;
  let best = TAP;
  for (const { properties, geometry } of features) {
    if (properties.kind === "link") continue;
    let [left, bottom, right, top] = [180, 90, -180, -90];
    for (const [lon = 0, lat = 0] of geometry.coordinates) {
      [left, bottom, right, top] = [Math.min(left, lon), Math.min(bottom, lat), Math.max(right, lon), Math.max(top, lat)];
    }
    if (left > east || right < west || bottom > north || top < south) continue;
    const at = geometry.coordinates.map(([lon = 0, lat = 0]) => map.project([lon, lat]));
    for (let i = 1; i < at.length; i++) {
      const to = distance(x, y, at[i - 1]!, at[i]!);
      if (to <= best) [best, found] = [to, properties.key];
    }
  }
  return found;
}

/** A width that grows with the zoom. */
const widths = (from: number, to: number): ExpressionSpecification => ["interpolate", ["linear"], ["zoom"], 11, from, 14, to];

const faded: ExpressionSpecification = ["case", ["get", "dim"], 0.2, 1];

function layer(
  id: string,
  filter: ExpressionSpecification,
  paint: NonNullable<LineLayerSpecification["paint"]>,
): LineLayerSpecification {
  return { id, type: "line", source: "area", filter, layout: { "line-cap": "round", "line-join": "round" }, paint };
}

/** One of the two layers of a kind of line, ridden or left. */
const part = (id: string, kind: string, ridden: boolean, colour: string | ExpressionSpecification, width: ExpressionSpecification) =>
  layer(id, ["all", ["==", ["get", "kind"], kind], ["==", ["get", "ridden"], ridden]], {
    "line-color": colour,
    "line-width": width,
    "line-opacity": faded,
  });

const LIT = (key: string | null): ExpressionSpecification => ["==", ["get", "key"], key ?? ""];

/** Bottom up. What is ridden is filled and lies on top; what is left is empty inside a thin edge. */
function layers(): LineLayerSpecification[] {
  const [white, black] = [token("on-primary"), token("sign-black")];
  const colour: ExpressionSpecification = ["get", "colour"];
  return [
    layer("link", ["==", ["get", "kind"], "link"], { "line-color": token("chart-6"), "line-width": 1, "line-opacity": 0.6 }),
    // A halo under the tapped line. Yellow is for what is new, so not that
    layer("lit", LIT(null), { "line-color": token("slope"), "line-width": widths(10, 16) }),
    part("piste-left-edge", "piste", false, colour, widths(2.4, 5)),
    part("piste-left", "piste", false, white, widths(1.2, 2.6)),
    part("lift-left-edge", "lift", false, black, widths(1.8, 4)),
    part("lift-left", "lift", false, white, widths(0.8, 2)),
    part("piste-edge", "piste", true, white, widths(4, 7.5)),
    part("piste", "piste", true, colour, widths(2.6, 4.5)),
    part("lift-edge", "lift", true, white, widths(2.4, 5)),
    part("lift", "lift", true, black, widths(1.2, 2.2)),
  ];
}

const collection = (features: Feature[]) => ({ type: "FeatureCollection" as const, features });

type Options = {
  title: string;
  data: AreaData;
  config: MapConfig;
  dark: boolean;
  /** A tap on a line, or beside all of them */
  onTap: (key: string | null) => void;
};

/**
 * Draws into `container`. Throws without WebGL2; calls `fail` if the worker doesn't run, and `drawn` once the lines
 * are there. `update` changes the lines on the same map and keeps the view; `light` marks a line.
 */
export function drawArea(
  container: HTMLElement,
  { title, data, config, dark, onTap }: Options,
  fail: () => void,
  drawn: () => void,
) {
  let features = areaFeatures(data);
  const bounds = new LngLatBounds();
  for (const { geometry } of features) {
    for (const [lon = 0, lat = 0] of geometry.coordinates) bounds.extend([lon, lat]);
  }
  const { map, remove } = createMap(container, {
    config,
    dark,
    title,
    bounds,
    source: "area",
    data: collection(features),
    layers: layers(),
    fail,
    drawn,
  });
  // The source and layers exist once the style is loaded: what changed before is put in then
  let loaded = false;
  let changed = false;
  let lit: string | null = null;
  const apply = () => {
    if (!loaded) return;
    if (changed) (map.getSource("area") as GeoJSONSource).setData(collection(features));
    changed = false;
    map.setFilter("lit", LIT(lit));
  };
  map.on("load", () => {
    loaded = true;
    apply();
  });
  map.on("click", ({ point }) => onTap(nearest(point, features, map)));
  return {
    update(next: AreaData) {
      features = areaFeatures(next);
      changed = true;
      apply();
    },
    light(key: string | null) {
      lit = key;
      apply();
    },
    remove,
  };
}
