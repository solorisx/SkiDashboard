import { afterEach, beforeEach, expect, test, vi } from "vitest";

import type { MapConfig } from "../api/days";
import { type CheckData, checkFeatures, drawCheck } from "./drawCheck";
import { piste, way } from "./fixtures";

type Handler = (event: unknown) => void;
type Made = {
  options: { style: { sources: { check: { data: { features: unknown[] } } }; layers: { id: string; paint: Record<string, unknown> }[] } };
  handlers: Record<string, Handler>;
  setData: ReturnType<typeof vi.fn>;
  setFilter: ReturnType<typeof vi.fn>;
  bounds: number[][];
};
const made = vi.hoisted(() => ({ maps: [] as unknown[] }));

/** Pixels per degree; y grows to the south */
const SCALE = 10_000;
const project = ([lon = 0, lat = 0]: number[]) => ({ x: (lon - 8) * SCALE, y: (47 - lat) * SCALE });

const marker = vi.hoisted(() => ({ shown: [] as unknown[] }));
type Sign = { text: string | null; at: number[] };
vi.mock("maplibre-gl", () => ({
  Marker: class {
    sign: Sign;
    constructor({ element }: { element: HTMLElement }) {
      this.sign = { text: element.textContent, at: [] };
    }
    setLngLat(at: number[]) {
      this.sign.at = at;
      return this;
    }
    addTo() {
      marker.shown.push(this.sign);
      return this;
    }
    remove() {
      marker.shown.splice(marker.shown.indexOf(this.sign), 1);
    }
  },
  setWorkerUrl: () => {},
  NavigationControl: vi.fn<() => void>(),
  LngLatBounds: class {
    points: number[][] = [];
    extend(point: number[]) {
      this.points.push(point);
    }
  },
  Map: class {
    handlers: Record<string, Handler> = {};
    touchZoomRotate = { disableRotation() {} };
    keyboard = { disableRotation() {} };
    setData = vi.fn<(data: unknown) => void>();
    setFilter = vi.fn<(layer: string, filter: unknown) => void>();
    options: unknown;
    bounds: number[][];
    constructor(options: { bounds: { points: number[][] } }) {
      this.options = options;
      this.bounds = options.bounds.points;
      made.maps.push(this);
    }
    on(type: string, handler: Handler) {
      this.handlers[type] = handler;
    }
    once(type: string, handler: Handler) {
      this.handlers[type] = handler;
    }
    addControl() {}
    getSource() {
      return { setData: this.setData };
    }
    project(point: number[]) {
      return project(point);
    }
    unproject([x, y]: number[]) {
      return { lng: 8 + x! / SCALE, lat: 47 - y! / SCALE };
    }
    fitBounds() {}
    resize() {}
    remove() {}
  },
}));

beforeEach(() => {
  made.maps.length = 0;
  marker.shown.length = 0;
  vi.stubGlobal(
    "ResizeObserver",
    class {
      observe() {}
      disconnect() {}
    },
  );
  for (const name of ["sign-green", "sign-blue", "sign-red", "sign-black", "neutral-bg", "on-primary", "slope"]) {
    document.documentElement.style.setProperty(`--sl-${name}`, name);
  }
});
afterEach(() => document.documentElement.removeAttribute("style"));

/** A straight line from the west to the east at `y` pixels. */
const line = (y: number, from = 0, to = 100) => [
  [8 + from / SCALE, 47 - y / SCALE],
  [8 + to / SCALE, 47 - y / SCALE],
];
const config: MapConfig = { url: "http://t/{z}", attribution: "", subdomains: "", max_zoom: 19, apikey: "", referrer_policy: "origin" };
const data: CheckData = {
  title: "Map",
  timeZone: "Europe/Zurich",
  track: [line(300)],
  pistes: [
    piste("Red", [way(1, { coordinates: line(0), covered: [line(0, 0, 40), line(0, 60, 100)] }), way(2, { coordinates: line(40) })], { ref: "12" }),
    piste("Blue", [way(3, { coordinates: line(100), covered: [line(100)] })], { ref: "5", difficulty: "easy", counted: true, reason: null }),
  ],
};
const onTap = vi.fn<(way: number) => void>();
const draw = (dark = false) => {
  const handle = drawCheck(document.createElement("div"), { data, config, dark, onTap }, () => {}, () => {});
  const map = made.maps.at(-1) as Made;
  return { handle, map, tap: (x: number, y: number) => map.handlers.click!({ point: { x, y } }) };
};

test("each way once, filled where it was covered, in the grade of its piste; the track besides", () => {
  const found = checkFeatures(data).map(({ properties: { kind, key, colour } }) => [kind, key, colour].filter(Boolean).join(" "));
  expect(found).toEqual(["way 3 sign-blue", "covered 3 sign-blue", "way 1 sign-red", "covered 1 sign-red", "covered 1 sign-red", "way 2 sign-red", "track"]);
});

test("filled and hollow lie on the dark ground in a lighter colour", () => {
  document.documentElement.style.setProperty("--sl-sign-red", "#cc1a1a");
  expect(checkFeatures(data, true).find(({ properties }) => properties.key === "1")?.properties.colour).toBe("#e07676");
});

test("the map fits the pistes and the track", () => {
  const { map } = draw();
  expect(map.bounds).toHaveLength(checkFeatures(data).reduce((sum, { geometry }) => sum + geometry.coordinates.length, 0));
});

test("a tap means the nearest way, a part of a piste as well; beside all lines, or on the track alone, nothing", () => {
  const { tap } = draw();
  onTap.mockReset();
  tap(50, 5);
  tap(50, 35);
  tap(50, 95);
  expect(onTap.mock.calls).toEqual([[1], [2], [3]]);
  tap(50, 70);
  tap(50, 300);
  expect(onTap).toHaveBeenCalledTimes(3);
});

const lit = (key: string) => ["lit", ["all", ["==", ["get", "kind"], "way"], ["==", ["get", "key"], key]]];

test("the chosen way has the halo and the sign of its piste; the map stays as it is", () => {
  const { handle, map } = draw();
  handle.light(1);
  // Not before the layers are there
  expect(map.setFilter).not.toHaveBeenCalled();
  map.handlers.load!({});
  expect(map.setFilter.mock.lastCall).toEqual(lit("1"));
  handle.light(3);
  expect(map.setFilter.mock.lastCall).toEqual(lit("3"));
  // One sign, in the middle of the way
  expect(marker.shown).toEqual([{ text: "5", at: [expect.closeTo(8 + 50 / SCALE, 6), expect.closeTo(47 - 100 / SCALE, 6)] }]);
  expect(map.setData).not.toHaveBeenCalled();
  expect(made.maps).toHaveLength(1);
});
