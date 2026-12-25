import { afterEach, beforeEach, expect, test, vi } from "vitest";

import type { Day, DayMapData, MapConfig } from "../api/days";
import { drawMap } from "./drawMap";

type Handler = (event: unknown) => void;
type Options = {
  attributionControl: unknown;
  style: { sources: { tiles: { tiles: string[]; attribution: string } } };
};

const made = vi.hoisted(() => ({
  maps: [] as { options: unknown; handlers: Record<string, (event: unknown) => void>; fitBounds: () => void }[],
  markers: [] as { element: HTMLElement; at: number[] }[],
  /** Pixels per degree: a refit changes it */
  scale: 10_000,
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
    project([lon, lat]: number[]) {
      return { x: lon! * made.scale, y: lat! * made.scale };
    }
    resize() {}
    remove() {}
  },
  Marker: class {
    element: HTMLElement;
    at: number[] = [];
    constructor({ element }: { element: HTMLElement }) {
      this.element = element;
    }
    setLngLat(at: number[]) {
      this.at = at;
      return this;
    }
    addTo() {
      made.markers.push(this);
      return this;
    }
  },
}));

let resized: (width: number) => void;
beforeEach(() => {
  made.maps.length = 0;
  made.markers.length = 0;
  made.scale = 10_000;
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

const nothing: DayMapData = { track: [], lifts: [], pistes: [] };

function draw(change: Partial<MapConfig> = {}, runs: Day["runs"] = [], lines = nothing, dark = false) {
  const container = document.createElement("div");
  const fail = vi.fn<() => void>();
  const drawn = vi.fn<() => void>();
  drawMap(container, runs, "Europe/Zurich", lines, { ...config, ...change }, dark, fail, drawn);
  const map = made.maps.at(-1);
  if (!map) throw new Error("no map");
  return { map, fail, drawn, container, options: map.options as Options };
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

test("tells when the lines are there, whatever the tiles do", () => {
  const { map, drawn } = draw();
  map.handlers.sourcedata?.({ sourceId: "tiles", isSourceLoaded: true });
  map.handlers.sourcedata?.({ sourceId: "day", isSourceLoaded: false });
  expect(drawn).not.toHaveBeenCalled();
  map.handlers.sourcedata?.({ sourceId: "day", isSourceLoaded: true });
  expect(drawn).toHaveBeenCalledOnce();
});

const straight = (lat: number) => [
  [8, lat],
  [8.01, lat],
];
const piste = (piste_ids: number[], difficulty: string | null, is_new_ever: boolean) => ({
  piste_ids,
  name: "P",
  ref: null,
  difficulty,
  is_new_ever,
  is_new_season: is_new_ever,
  listed: true,
});
const lift = (lift_id: number, is_new_ever: boolean) => ({ lift_id, name: "L", type: "chair_lift", recorded: true, is_new_ever, is_new_season: is_new_ever });
// A new piste of two parts, one without grade, an old one, and the first again on a later run
const runs: Day["runs"] = [
  { started_at: "", lifts: [lift(1, true), lift(2, false)], pistes: [piste([10, 11], "easy", true), piste([12], null, true)] },
  { started_at: "", lifts: [lift(1, false)], pistes: [piste([13], "advanced", false), piste([11], "easy", false)] },
];
const day: DayMapData = {
  track: [straight(47)],
  lifts: [1, 2].map((id) => ({ id, coordinates: straight(47 + id / 1000) })),
  pistes: [10, 11, 12, 13].map((id) => ({ id, coordinates: straight(47.1 + id / 1000) })),
};

type Style = {
  layers: { id: string; paint: Record<string, unknown> }[];
  sources: { day: { data: { features: { properties: { kind: string; new: boolean; colour: string } }[] } } };
};
const style = (options: unknown) => (options as { style: Style }).style;
const paint = (options: unknown, id: string) => style(options).layers.find((layer) => layer.id === id)!.paint;

test("lines in piste colours, over the yellow marker, the track faint below", () => {
  const tokens = ["sign-blue", "sign-black", "neutral-bg", "new", "chart-6"];
  for (const name of tokens) document.documentElement.style.setProperty(`--sl-${name}`, name);
  const { options } = draw({}, runs, day);
  const features = style(options).sources.day.data.features.map(({ properties }) => properties);
  expect(features.filter((f) => f.kind === "piste").map((f) => [f.colour, f.new])).toEqual([
    ["sign-blue", true],
    ["sign-blue", true],
    ["neutral-bg", true],
    ["sign-black", false],
  ]);
  expect(features.filter((f) => f.kind === "lift").map((f) => f.new)).toEqual([true, false]);
  expect(style(options).layers.map((layer) => layer.id)).toEqual(
    ["background", "tiles", "new", "track", "lift-edge", "lift", "piste-edge", "piste"],
  );
  expect(paint(options, "new")).toEqual({ "line-color": "new", "line-width": 17 });
  expect(paint(options, "track")).toEqual({ "line-color": "chart-6", "line-width": 1.5, "line-opacity": 0.55 });
  expect(paint(options, "lift")).toEqual({ "line-color": "sign-black", "line-width": 2 });
  document.documentElement.removeAttribute("style");
});

const runOf = (...pistes: ReturnType<typeof piste>[]) => ({ started_at: "", lifts: [], pistes });

test("a piste in two grades is drawn in both, in one run or several", () => {
  const tokens = ["sign-blue", "sign-red"];
  for (const name of tokens) document.documentElement.style.setProperty(`--sl-${name}`, name);
  const lines = {
    ...nothing,
    pistes: [
      { id: 1, difficulty: "easy", coordinates: straight(47) },
      { id: 2, difficulty: "intermediate", coordinates: straight(47.1) },
    ],
  };
  for (const rides of [
    [runOf(piste([1, 2], "intermediate", false))],
    [runOf(piste([1], "easy", false)), runOf(piste([1, 2], "intermediate", false))],
    [runOf(piste([1, 2], "intermediate", false)), runOf(piste([2], "easy", false))],
  ]) {
    const features = style(draw({}, rides, lines).options).sources.day.data.features;
    expect(features.map(({ properties }) => properties.colour)).toEqual(["sign-blue", "sign-red"]);
  }
  document.documentElement.removeAttribute("style");
});

test("a day with a track only shows it in full", () => {
  const { options } = draw({}, [], { ...nothing, track: [straight(47)] });
  expect(paint(options, "track")).toMatchObject({ "line-width": 4 });
  expect(paint(options, "track")).not.toHaveProperty("line-opacity");
});

test("dark tiles are dimmed", () => {
  expect(paint(draw({}, [], nothing, true).options, "tiles")).toMatchObject({ "raster-brightness-max": 0.3 });
});

test("one sign per new piste, however many parts, and per new lift", () => {
  draw({}, runs, day);
  expect(made.markers.map(({ element }) => element.className.match(/bg-[\w-]+/)?.[0])).toEqual(["bg-sign-blue", "bg-neutral-bg", "bg-bg-card"]);
});

test("signs keep apart, and are placed again after a refit unless the user moved the map", () => {
  // Three new pistes on one line
  const same = [1, 2, 3].map((id) => piste([id], "easy", true));
  const lines = { ...nothing, pistes: [1, 2, 3].map((id) => ({ id, coordinates: straight(47) })) };
  const { map } = draw({}, [{ started_at: "", lifts: [], pistes: same }], lines);
  const spots = () => made.markers.map(({ at }) => at[0]!);
  const apart = (scale: number) => Math.min(...spots().flatMap((a, i) => spots().slice(i + 1).map((b) => Math.abs(a - b) * scale)));
  expect(spots()[0]).toBeCloseTo(8.005);
  expect(apart(10_000)).toBeGreaterThanOrEqual(30);
  const before = spots();
  made.scale = 100_000;
  resized(700);
  expect(spots()).not.toEqual(before);
  expect(apart(100_000)).toBeGreaterThanOrEqual(40);
  const after = spots();
  made.scale = 10_000;
  map.handlers.movestart?.({ originalEvent: new Event("touchstart") });
  resized(360);
  expect(spots()).toEqual(after);
});

test("fits the day above the sheet, also after a refit", () => {
  const { map, options } = draw();
  const above = { padding: expect.objectContaining({ bottom: 56 }) };
  expect((options as unknown as { fitBoundsOptions: unknown }).fitBoundsOptions).toEqual(expect.objectContaining(above));
  resized(360);
  expect(map.fitBounds).toHaveBeenCalledWith(expect.anything(), expect.objectContaining(above));
});
