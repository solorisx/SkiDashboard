import "maplibre-gl/dist/maplibre-gl.css";

import { LngLatBounds, Map, NavigationControl, setWorkerUrl } from "maplibre-gl";
import workerUrl from "maplibre-gl/dist/maplibre-gl-worker.mjs?url";

import type { Day, DayMapData, MapConfig } from "../api/days";
import { t } from "../messages";
import { newLines } from "./newLines";

// The library's own address doesn't exist after bundling
setWorkerUrl(workerUrl);

/** Colours come from the tokens; the canvas can't read CSS variables. */
const token = (name: string) => getComputedStyle(document.documentElement).getPropertyValue(`--sl-${name}`).trim();

function tileUrls({ url, subdomains, apikey }: MapConfig): string[] {
  const filled = url.replaceAll("{apikey}", encodeURIComponent(apikey)).replaceAll("{r}", devicePixelRatio > 1 ? "@2x" : "");
  // `abc` as in the current app: a `{s}` left in the address would fail every tile
  return filled.includes("{s}") ? [...(subdomains || "abc")].map((s) => filled.replaceAll("{s}", s)) : [filled];
}

/** Draws into `container` and returns the clean-up. Throws without WebGL2; calls `fail` if the worker doesn't run. */
export function drawMap(
  container: HTMLElement,
  runs: Day["runs"],
  lines: DayMapData,
  config: MapConfig,
  dark: boolean,
  fail: () => void,
): () => void {
  const fresh = newLines(runs);
  const bounds = new LngLatBounds();
  const line = (coordinates: number[][], kind: string) => {
    for (const [lon, lat] of coordinates) bounds.extend([lon ?? 0, lat ?? 0]);
    return { type: "Feature" as const, properties: { kind }, geometry: { type: "LineString" as const, coordinates } };
  };
  const features = [
    ...lines.track.map((part) => line(part, "track")),
    ...lines.lifts.map(({ id, coordinates }) => line(coordinates, fresh.lifts.has(id) ? "new" : "ridden")),
    ...lines.pistes.map(({ id, coordinates }) => line(coordinates, fresh.pistes.has(id) ? "new" : "ridden")),
  ];
  const layer = (id: string, kind: string, colour: string, width: number, dashes?: number[]) => ({
    id,
    type: "line" as const,
    source: "day",
    filter: ["==", ["get", "kind"], kind] as ["==", ["get", string], string],
    layout: { "line-cap": dashes ? ("butt" as const) : ("round" as const), "line-join": "round" as const },
    paint: { "line-color": token(colour), "line-width": width, ...(dashes && { "line-dasharray": dashes }) },
  });
  const fit = { padding: { top: 28, bottom: 36, left: 28, right: 68 }, maxZoom: 15 };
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
          paint: dark ? { "raster-brightness-max": 0.3, "raster-saturation": -0.5 } : { "raster-saturation": -0.4 },
        },
        layer("track", "track", "chart-6", 2, [3, 2]),
        layer("ridden", "ridden", "chart-1", 4),
        // Dark in light, light in dark: new is told apart without colour
        layer("new-edge", "new", "text-primary", 11),
        layer("new", "new", "accent-bg", 6),
      ],
    },
  });
  // Without its worker the map shows tiles and no lines. Other errors, such as a missing tile, leave it usable
  map.on("error", ({ error }) => {
    // MapLibre reports any later exception of the worker the same way: a map that was drawn stays
    if (!("ready" in container.dataset) && error.message.startsWith("Worker failed")) fail();
  });
  map.touchZoomRotate.disableRotation();
  map.keyboard.disableRotation();
  // Pinching needs a one-finger alternative (WCAG 2.5.1)
  map.addControl(new NavigationControl({ showCompass: false }), "top-right");
  map.once("idle", () => (container.dataset.ready = ""));
  // Our own observer: the library ignores the first size change, which comes when the style sheet loads after the map.
  // Until the user has moved the map, the whole day stays in view, also when the phone is turned.
  let moved = false;
  map.on("movestart", (event) => (moved ||= Boolean(event.originalEvent)));
  const observer = new ResizeObserver(([entry]) => {
    if (!entry?.contentRect.width) return;
    map.resize();
    if (!moved) map.fitBounds(bounds, { ...fit, animate: false });
  });
  observer.observe(container);
  return () => {
    observer.disconnect();
    map.remove();
    delete container.dataset.ready;
  };
}
