import { afterEach, beforeEach, expect, test, vi } from "vitest";

import type { MapConfig } from "../api/days";
import { drawMap } from "./drawMap";

type Handler = (event: unknown) => void;
type Options = {
  attributionControl: unknown;
  style: { sources: { tiles: { tiles: string[]; attribution: string } } };
};

const made = vi.hoisted(() => ({
  maps: [] as { options: unknown; handlers: Record<string, (event: unknown) => void>; fitBounds: () => void }[],
}));

// The library needs WebGL2; this keeps what it is given
vi.mock("maplibre-gl", () => ({
  setWorkerUrl: () => {},
  NavigationControl: vi.fn<() => void>(),
  LngLatBounds: class {
    extend() {}
  },
  Map: class {
    handlers: Record<string, Handler> = {};
    touchZoomRotate = { disableRotation() {} };
    keyboard = { disableRotation() {} };
    fitBounds = vi.fn<() => void>();
    options: unknown;
    constructor(options: unknown) {
      this.options = options;
      made.maps.push(this);
    }
    on(type: string, handler: Handler) {
      this.handlers[type] = handler;
    }
    once(type: string, handler: Handler) {
      this.handlers[type] = handler;
    }
    addControl() {}
    resize() {}
    remove() {}
  },
}));

let resized: (width: number) => void;
beforeEach(() => {
  made.maps.length = 0;
  vi.stubGlobal(
    "ResizeObserver",
    class {
      constructor(callback: (entries: { contentRect: { width: number } }[]) => void) {
        resized = (width) => callback([{ contentRect: { width } }]);
      }
      observe() {}
      disconnect() {}
    },
  );
});
afterEach(() => vi.unstubAllGlobals());

const config: MapConfig = {
  url: "https://{s}.tiles.test/{z}/{x}/{y}{r}.png?k={apikey}",
  attribution: '<a href="https://tiles.test">Credit</a>',
  subdomains: "xy",
  max_zoom: 18,
  apikey: "a b",
  referrer_policy: "origin",
};

function draw(change: Partial<MapConfig> = {}, fail = vi.fn<() => void>()) {
  const container = document.createElement("div");
  drawMap(container, [], { track: [], lifts: [], pistes: [] }, { ...config, ...change }, false, fail);
  const map = made.maps.at(-1);
  if (!map) throw new Error("no map");
  return { map, fail, container, options: map.options as Options };
}

const tiles = (change: Partial<MapConfig> = {}) => draw(change).options.style.sources.tiles.tiles;

test("fills in the tile address", () => {
  vi.stubGlobal("devicePixelRatio", 1);
  expect(tiles()).toEqual(["x", "y"].map((s) => `https://${s}.tiles.test/{z}/{x}/{y}.png?k=a%20b`));
  vi.stubGlobal("devicePixelRatio", 2);
  expect(tiles({ subdomains: "" })).toEqual(["a", "b", "c"].map((s) => `https://${s}.tiles.test/{z}/{x}/{y}@2x.png?k=a%20b`));
  expect(tiles({ url: "https://tiles.test/{z}/{x}/{y}.png" })).toEqual(["https://tiles.test/{z}/{x}/{y}.png"]);
});

test("shows the credits of the tiles", () => {
  const { options } = draw();
  expect(options.style.sources.tiles.attribution).toBe(config.attribution);
  expect(options.attributionControl).toEqual({ compact: true });
});

test("keeps the day in view after a size change, unless the user moved the map", () => {
  const { map } = draw();
  resized(0);
  expect(map.fitBounds).not.toHaveBeenCalled();
  resized(360);
  map.handlers.movestart?.({});
  resized(700);
  expect(map.fitBounds).toHaveBeenCalledTimes(2);
  map.handlers.movestart?.({ originalEvent: new Event("touchstart") });
  resized(360);
  expect(map.fitBounds).toHaveBeenCalledTimes(2);
});

test("only a worker that fails counts as a failed map", () => {
  const { map, fail } = draw();
  map.handlers.error?.({ error: new Error("AJAXError: Not Found (404)") });
  expect(fail).not.toHaveBeenCalled();
  map.handlers.error?.({ error: new Error("Worker failed to load. Check that the worker URL is correct.") });
  expect(fail).toHaveBeenCalledOnce();
});

test("a worker error after the map was drawn leaves the map", () => {
  const { map, fail, container } = draw();
  map.handlers.idle?.({});
  expect(container.dataset.ready).toBe("");
  map.handlers.error?.({ error: new Error("Worker failed to load. Check that the worker URL is correct.") });
  expect(fail).not.toHaveBeenCalled();
});
