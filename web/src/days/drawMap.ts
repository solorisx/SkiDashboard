import "maplibre-gl/dist/maplibre-gl.css";

import { type LineLayerSpecification, LngLatBounds, type LngLatLike, Map, Marker, NavigationControl, setWorkerUrl } from "maplibre-gl";
import workerUrl from "maplibre-gl/dist/maplibre-gl-worker.mjs?url";

import type { Day, DayMapData, MapConfig } from "../api/days";
import { t } from "../messages";
import { newLines } from "./newLines";
import { gradeOf, type Lift, type Piste, schemeOf, signElement } from "../lines/signs";

// The library's own address doesn't exist after bundling
setWorkerUrl(workerUrl);

/** Colours come from the tokens; the canvas can't read CSS variables. */
const token = (name: string) => getComputedStyle(document.documentElement).getPropertyValue(`--sl-${name}`).trim();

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

function tileUrls({ url, subdomains, apikey }: MapConfig): string[] {
  const filled = url.replaceAll("{apikey}", encodeURIComponent(apikey)).replaceAll("{r}", devicePixelRatio > 1 ? "@2x" : "");
  // `abc` as in the current app: a `{s}` left in the address would fail every tile
  return filled.includes("{s}") ? [...(subdomains || "abc")].map((s) => filled.replaceAll("{s}", s)) : [filled];
}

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
  const pisteColour = (id: number) => token(gradeOf(grades.get(id) ?? null, schemeOf(timeZone)).token);
  const features = [
    ...lines.track.map((part) => line(part, "track")),
    ...lines.lifts.map(({ id, coordinates }) => line(coordinates, "lift", fresh.lifts.has(id))),
    ...lines.pistes.map(({ id, coordinates }) => line(coordinates, "piste", fresh.pistes.has(id), pisteColour(id))),
  ];
  // Without lifts and pistes the track is all there is to see
  const bare = !lines.lifts.length && !lines.pistes.length;
  const fit = { padding: { top: 28, bottom: 56, left: 28, right: 68 }, maxZoom: 15 };
  const map = new Map({
    container,
    bounds,
    fitBoundsOptions: fit,
    attributionControl: { compact: true }, // the library cleans the HTML of the attribution
    cooperativeGestures: true, // one finger scrolls the page
    trackResize: false,
    dragRotate: false,
    pitchWithRotate: false,
    touchPitch: false,
    locale: {
      "Map.Title": t(runs.length ? "map.title" : "map.titleNoRuns"),
      "AttributionControl.ToggleAttribution": t("map.attribution"),
      "NavigationControl.ZoomIn": t("map.zoomIn"),
      "NavigationControl.ZoomOut": t("map.zoomOut"),
      "CooperativeGesturesHandler.WindowsHelpText": t("map.helpCtrl"),
      "CooperativeGesturesHandler.MacHelpText": t("map.helpCmd"),
      "CooperativeGesturesHandler.MobileHelpText": t("map.helpTouch"),
    },
    transformRequest: (url) => ({ url, referrerPolicy: config.referrer_policy as ReferrerPolicy }),
    style: {
      version: 8,
      sources: {
        tiles: { type: "raster", tiles: tileUrls(config), tileSize: 256, maxzoom: config.max_zoom, attribution: config.attribution },
        day: { type: "geojson", data: { type: "FeatureCollection", features } },
      },
      layers: [
        { id: "background", type: "background", paint: { "background-color": token("bg-subtle") } },
        {
          id: "tiles",
          type: "raster",
          source: "tiles",
          // Dark: dimmed until the lines have a contrast of 3:1 even over white
          paint: dark ? { "raster-brightness-max": 0.3, "raster-saturation": -0.5 } : { "raster-saturation": -0.25 },
        },
        // The marker pen lies under the lines
        layer("new", "new", true, { "line-color": token("new"), "line-width": 17 }),
        layer("track", "kind", "track", { "line-color": token("chart-6"), ...(bare ? { "line-width": 4 } : { "line-width": 1.5, "line-opacity": 0.55 }) }),
        layer("lift-edge", "kind", "lift", { "line-color": token("on-primary"), "line-width": 5 }),
        layer("lift", "kind", "lift", { "line-color": token("sign-black"), "line-width": 2 }),
        layer("piste-edge", "kind", "piste", { "line-color": token("on-primary"), "line-width": 7.5 }),
        layer("piste", "kind", "piste", { "line-color": ["get", "colour"], "line-width": 4 }),
      ],
    },
  });
  // Without its worker the map shows tiles and no lines. Other errors, such as a missing tile, leave it usable
  map.on("error", ({ error }) => {
    // MapLibre reports any later exception of the worker the same way: a map that was drawn stays
    if (!("ready" in container.dataset) && error.message.startsWith("Worker failed")) fail();
  });
  map.on("sourcedata", (event) => event.sourceId === "day" && event.isSourceLoaded && drawn());
  map.touchZoomRotate.disableRotation();
  map.keyboard.disableRotation();
  // Pinching needs a one-finger alternative (WCAG 2.5.1)
  map.addControl(new NavigationControl({ showCompass: false }), "top-right");
  map.once("idle", () => (container.dataset.ready = ""));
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
  const place = () => {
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
  // Our own observer: the library ignores the first size change, which comes when the style sheet loads after the map.
  // Until the user has moved the map, the whole day stays in view, also when the phone is turned.
  let moved = false;
  map.on("movestart", (event) => (moved ||= Boolean(event.originalEvent)));
  const observer = new ResizeObserver(([entry]) => {
    if (!entry?.contentRect.width) return;
    map.resize();
    if (moved) return;
    map.fitBounds(bounds, { ...fit, animate: false });
    place();
  });
  observer.observe(container);
  return () => {
    observer.disconnect();
    map.remove();
    delete container.dataset.ready;
  };
}
