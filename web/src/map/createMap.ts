import "maplibre-gl/dist/maplibre-gl.css";

import {
  type LineLayerSpecification,
  type LngLatBounds,
  Map,
  NavigationControl,
  setWorkerUrl,
  type SourceSpecification,
} from "maplibre-gl";
import workerUrl from "maplibre-gl/dist/maplibre-gl-worker.mjs?url";

import type { MapConfig } from "../api/days";
import { t } from "../messages";

// The library's own address doesn't exist after bundling
setWorkerUrl(workerUrl);

/** Colours come from the tokens; the canvas can't read CSS variables. */
export const token = (name: string) => getComputedStyle(document.documentElement).getPropertyValue(`--sl-${name}`).trim();

function tileUrls({ url, subdomains, apikey }: MapConfig): string[] {
  const filled = url.replaceAll("{apikey}", encodeURIComponent(apikey)).replaceAll("{r}", devicePixelRatio > 1 ? "@2x" : "");
  // `abc` as in the current app: a `{s}` left in the address would fail every tile
  return filled.includes("{s}") ? [...(subdomains || "abc")].map((s) => filled.replaceAll("{s}", s)) : [filled];
}

/** The room around what the map fits: the credits and the zoom buttons cover no line, nor does a sheet over the foot. */
const FIT = { padding: { top: 28, bottom: 56, left: 28, right: 68 }, maxZoom: 15 };

export type MapOptions = {
  config: MapConfig;
  dark: boolean;
  /** The map's name for screen readers */
  title: string;
  bounds: LngLatBounds;
  /** The source of the lines: its id, what it holds, and the layers that draw it, bottom up */
  source: string;
  data: Extract<SourceSpecification, { type: "geojson" }>["data"];
  layers: LineLayerSpecification[];
  fail: () => void;
  drawn: () => void;
  /** After the view was fitted again */
  refit?: () => void;
};

/**
 * The frame of every map: tiles, credits, texts, gestures, zoom buttons and the refit. Draws into `container`.
 * Throws without WebGL2; calls `fail` if the worker doesn't run, and `drawn` once the lines are there.
 */
export function createMap(
  container: HTMLElement,
  { config, dark, title, bounds, source, data, layers, fail, drawn, refit }: MapOptions,
) {
  const map = new Map({
    container,
    bounds,
    fitBoundsOptions: FIT,
    attributionControl: { compact: true }, // the library cleans the HTML of the attribution
    cooperativeGestures: true, // one finger scrolls the page
    trackResize: false,
    dragRotate: false,
    pitchWithRotate: false,
    touchPitch: false,
    locale: {
      "Map.Title": title,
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
        [source]: { type: "geojson", data },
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
        ...layers,
      ],
    },
  });
  // Without its worker the map shows tiles and no lines. Other errors, such as a missing tile, leave it usable
  map.on("error", ({ error }) => {
    // MapLibre reports any later exception of the worker the same way: a map that was drawn stays
    if (!("ready" in container.dataset) && error.message.startsWith("Worker failed")) fail();
  });
  map.on("sourcedata", (event) => event.sourceId === source && event.isSourceLoaded && drawn());
  map.touchZoomRotate.disableRotation();
  map.keyboard.disableRotation();
  // Pinching needs a one-finger alternative (WCAG 2.5.1)
  map.addControl(new NavigationControl({ showCompass: false }), "top-right");
  // The mark of a finished map, which the tests in the browser wait for. The map can be idle before its lines are drawn
  const mark = () => {
    if (!map.isSourceLoaded(source) || !map.queryRenderedFeatures({ layers: layers.map(({ id }) => id) }).length) return;
    container.dataset.ready = "";
    map.off("idle", mark);
  };
  map.on("idle", mark);
  // Our own observer: the library ignores the first size change, which comes when the style sheet loads after the map.
  // Until the user has moved the map, all of it stays in view, also when the phone is turned.
  let moved = false;
  map.on("movestart", (event) => (moved ||= Boolean(event.originalEvent)));
  const observer = new ResizeObserver(([entry]) => {
    if (!entry?.contentRect.width) return;
    map.resize();
    if (moved) return;
    map.fitBounds(bounds, { ...FIT, animate: false });
    refit?.();
  });
  observer.observe(container);
  const remove = () => {
    observer.disconnect();
    map.remove();
    delete container.dataset.ready;
  };
  return { map, remove };
}
