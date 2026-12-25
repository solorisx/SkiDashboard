import { afterEach, beforeEach, expect, test, vi } from "vitest";

import type { AreaMap, Ridden } from "../api/areas";
import type { MapConfig } from "../api/days";
import { schemeAt } from "../lines/signs";
import { type AreaData, areaFeatures, drawArea, nearest } from "./drawArea";
import { areaMap, ridden } from "./fixtures";
import { joinLines, keyOf } from "./pistes";

type Handler = (event: unknown) => void;
type Made = {
  options: { style: { sources: { area: { data: { features: unknown[] } } }; layers: { id: string; paint: Record<string, unknown> }[] } };
  handlers: Record<string, Handler>;
  setData: ReturnType<typeof vi.fn>;
  setFilter: ReturnType<typeof vi.fn>;
  bounds: number[][];
};
const made = vi.hoisted(() => ({ maps: [] as unknown[] }));

/** Pixels per degree; y grows to the south */
const SCALE = 10_000;
const project = ([lon = 0, lat = 0]: number[]) => ({ x: (lon - 8) * SCALE, y: (47 - lat) * SCALE });

vi.mock("maplibre-gl", () => ({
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

/** A straight way from the west to the east at `y` pixels, from `from` to `to` pixels. */
const way = (y: number, from = 0, to = 100) => [
  [8 + from / SCALE, 47 - y / SCALE],
  [8 + to / SCALE, 47 - y / SCALE],
];
/** Gives each feature its own line, in the order of the map document */
function placed(map: AreaMap, lines: number[][][]) {
  [...map.lifts.features, ...map.pistes.features].forEach((feature, i) => (feature.geometry = { type: "LineString", coordinates: lines[i]! }));
  return map;
}

// A ridden lift, a lift of a type left out, a lift left; a piste of two ways (the second not counted), a red piste
// beside it, a started one, and a link that counts for nothing
const geometry = () =>
  placed(
    areaMap(
      [
        [1, "Ridden Chair", "chair_lift"],
        [2, "Carpet", "magic_carpet"],
        [3, "Left Gondola", "gondola"],
      ],
      [
        [11, 11, "Blue", "easy"],
        [12, 11, "Blue", "easy", { counted: false }],
        [13, 13, "Red", "intermediate"],
        [14, 14, "Black", "advanced"],
        [15, 15, "Link", "easy", { counted: false }],
      ],
    ),
    // y in pixels: the two pistes side by side 20 apart
    [way(0), way(300), way(200), way(100, 0, 60), way(100, 60, 120), way(120), way(400), way(500)],
  );
const rides: Ridden = ridden({ 1: "2025-01-02", 2: "2025-01-02" }, { 11: "2025-02-03", 14: { share: 30, started: "2025-02-03" } }, ["magic_carpet"]);

function data(filter: (key: string) => boolean = () => true): AreaData {
  const map = geometry();
  const lines = joinLines(map, rides);
  return { geometry: map, lines, matching: new Set(lines.map(keyOf).filter(filter)), scheme: schemeAt(8, 47) };
}
const properties = (input = data()) => areaFeatures(input).map((feature) => feature.properties);

test("as many filled lifts and pistes as the figures count, and none of a type left out", () => {
  const input = data();
  const filled = (kind: string) => new Set(properties(input).filter((p) => p.kind === kind && p.ridden).map((p) => p.key)).size;
  const counted = (lift: boolean) => input.lines.filter((line) => "lift" in line === lift && line.firstRidden).length;
  expect([filled("lift"), filled("piste")]).toEqual([counted(true), counted(false)]);
  expect([filled("lift"), filled("piste")]).toEqual([1, 1]);
  expect(properties(input).filter((p) => p.kind === "lift").map((p) => p.key)).toEqual(["lift-1", "lift-3"]);
});

test("all ways of a piste look the same, also one that doesn't count; a way of none is a link", () => {
  const all = properties();
  const ofBlue = all.filter((p) => p.key === "piste-11");
  expect(ofBlue).toHaveLength(2);
  expect(ofBlue[0]).toEqual(ofBlue[1]);
  expect(ofBlue[0]).toMatchObject({ kind: "piste", ridden: true, colour: "sign-blue", dim: false });
  expect(all.find((p) => p.key === "piste-15")).toMatchObject({ kind: "link", dim: false });
  // Started but not ridden: empty, as in the figures
  expect(all.find((p) => p.key === "piste-14")).toMatchObject({ kind: "piste", ridden: false, colour: "sign-black" });
});

test("lines the filter leaves out are dimmed", () => {
  const dimmed = properties(data((key) => key.startsWith("lift"))).filter((p) => p.dim);
  expect(new Set(dimmed.map((p) => p.key))).toEqual(new Set(["piste-11", "piste-13", "piste-14"]));
});

const hit = (x: number, y: number) =>
  nearest({ x, y }, areaFeatures(data()), { project: project as never, unproject: (([px, py]: number[]) => ({ lng: 8 + px! / SCALE, lat: 47 - py! / SCALE })) as never });

test("a tap finds a lift, both ways of a piste, the nearer of two side by side, and nothing beside them", () => {
  expect(hit(50, 3)).toBe("lift-1");
  expect(hit(30, 100)).toBe("piste-11");
  expect(hit(90, 98)).toBe("piste-11");
  expect(hit(30, 109)).toBe("piste-11");
  expect(hit(30, 111)).toBe("piste-13");
  expect(hit(50, 214)).toBe("lift-3");
  expect(hit(50, 215)).toBe(null);
  // Past the end of the line, not only above or below it
  expect(hit(113, 0)).toBe("lift-1");
  expect(hit(115, 0)).toBe(null);
  // A link and a lift left out can't be tapped
  expect(hit(50, 500)).toBe(null);
  expect(hit(50, 300)).toBe(null);
});

const config: MapConfig = { url: "http://t/{z}", attribution: "A", subdomains: "", max_zoom: 19, apikey: "", referrer_policy: "origin" };

function draw(dark = false) {
  const onTap = vi.fn<(key: string | null) => void>();
  const handle = drawArea(document.createElement("div"), { title: "T", data: data(), config, dark, onTap }, () => {}, () => {});
  return { handle, onTap, map: made.maps.at(-1) as Made };
}

test("ridden lies on top of left, filled and empty by their layers, and the view fits the lines drawn", () => {
  const { map } = draw();
  const layers = map.options.style.layers;
  expect(layers.map((layer) => layer.id)).toEqual([
    "background",
    "tiles",
    "link",
    "lit",
    "piste-left-edge",
    "piste-left",
    "lift-left-edge",
    "lift-left",
    "piste-edge",
    "piste",
    "lift-edge",
    "lift",
  ]);
  const paint = (id: string) => layers.find((layer) => layer.id === id)!.paint;
  expect(paint("piste")["line-width"]).toEqual(["interpolate", ["linear"], ["zoom"], 11, 2.6, 14, 4.5]);
  expect(paint("piste-left-edge")["line-color"]).toEqual(["get", "edge"]);
  // A ridden lift is black on white; the halo under the tapped line is the slope's blue
  expect([paint("lift")["line-color"], paint("lift-edge")["line-color"]]).toEqual(["sign-black", "on-primary"]);
  expect(paint("lit")["line-color"]).toBe("slope");
  expect(paint("lift-left")["line-opacity"]).toEqual(["case", ["get", "dim"], 0.2, 1]);
  // Not the carpet at 300 pixels, which is not drawn
  expect(map.bounds.some(([, lat]) => lat === 47 - 300 / SCALE)).toBe(false);
  expect(map.bounds.some(([, lat]) => lat === 47 - 500 / SCALE)).toBe(true);
});

test("new data and a marked line change the same map, also when they come before it is loaded", () => {
  const { handle, map } = draw();
  handle.update(data((key) => key === "lift-1"));
  handle.light("lift-1");
  expect(map.setData).not.toHaveBeenCalled();
  map.handlers.load?.({});
  expect(map.setData).toHaveBeenCalledOnce();
  expect(map.setFilter).toHaveBeenLastCalledWith("lit", ["==", ["get", "key"], "lift-1"]);
  handle.light(null);
  expect(map.setFilter).toHaveBeenLastCalledWith("lit", ["==", ["get", "key"], ""]);
  // Marking alone doesn't send the lines again
  expect(map.setData).toHaveBeenCalledOnce();
  handle.update(data());
  expect(map.setData).toHaveBeenCalledTimes(2);
  expect(made.maps).toHaveLength(1);
});

test("a click tells which line it meant", () => {
  const { map, onTap } = draw();
  map.handlers.click?.({ point: { x: 50, y: 3 } });
  map.handlers.click?.({ point: { x: 50, y: 50 } });
  expect(onTap.mock.calls).toEqual([["lift-1"], [null]]);
});

const TOKENS = {
  "sign-black": "#0b1220",
  "sign-blue": "#1d4ed8",
  "neutral-bg": "#475569",
  "on-primary": "#ffffff",
  "text-primary": "#f1f5f9",
  "bg-page": "#0f172a",
  "bg-subtle": "#334155",
};

test.each([
  ["light", false, { liftRidden: ["#0b1220", "#ffffff"], liftLeft: ["#0b1220", "#ffffff"], pisteLeft: "#ffffff" }],
  ["dark", true, { liftRidden: ["#f1f5f9", "#0f172a"], liftLeft: ["#f1f5f9", "#334155"], pisteLeft: "#334155" }],
])("%s: ridden looks filled and left looks hollow", (_, dark, expected) => {
  for (const [name, value] of Object.entries(TOKENS)) document.documentElement.style.setProperty(`--sl-${name}`, value);
  const { map } = draw(dark);
  const colour = (id: string) => map.options.style.layers.find((layer) => layer.id === id)!.paint["line-color"];
  // The line, then its edge; for what is left the edge, then the inside
  expect([colour("lift"), colour("lift-edge")]).toEqual(expected.liftRidden);
  expect([colour("lift-left-edge"), colour("lift-left")]).toEqual(expected.liftLeft);
  expect([colour("piste-left"), colour("piste-edge")]).toEqual([expected.pisteLeft, "#ffffff"]);
});

/** The fill and the edge of a line of the area, its third piste without a grade. */
function colours(dark: boolean, key: string, difficulty: string | null = null) {
  const input = data();
  for (const one of input.geometry.pistes.features) if (one.properties.piste === 13) one.properties.difficulty = difficulty;
  const { colour, edge } = areaFeatures(input, dark).find((feature) => feature.properties.key === key)!.properties;
  return [colour, edge];
}

test("on the dark ground the edges are lightened, and the grey of a piste without a grade", () => {
  for (const [name, value] of Object.entries(TOKENS)) document.documentElement.style.setProperty(`--sl-${name}`, value);
  expect(colours(false, "piste-14")).toEqual(["#0b1220", "#0b1220"]);
  // A ridden black piste stays black
  expect(colours(true, "piste-14")).toEqual(["#0b1220", "#c2c4c7"]);
  expect(colours(true, "piste-11")).toEqual(["#1d4ed8", "#839eea"]);
  expect(colours(true, "piste-13")).toEqual(["#9aa2ad", "#9aa2ad"]);
  // Freeride is the same grey: its fill is lightened too
  expect(colours(true, "piste-13", "freeride")).toEqual(["#9aa2ad", "#9aa2ad"]);
});

test("each way of a piste is drawn in its own grade", () => {
  for (const [name, value] of Object.entries(TOKENS)) document.documentElement.style.setProperty(`--sl-${name}`, value);
  const input = data();
  const [first] = input.geometry.pistes.features.filter((one) => one.properties.piste === 11);
  first!.properties.difficulty = "expert";
  const drawn = areaFeatures(input).filter((feature) => feature.properties.key === "piste-11");
  expect(drawn.map((feature) => feature.properties.colour)).toEqual(["#0b1220", ...drawn.slice(1).map(() => "#1d4ed8")]);
  expect(drawn.length).toBeGreaterThan(1);
});

test.each([
  ["light", false, "#0b1220"],
  ["dark", true, "#c2c4c7"],
])("the lines a %s map starts with, and those put in later, are in its colours", (_, dark, edge) => {
  for (const [name, value] of Object.entries(TOKENS)) document.documentElement.style.setProperty(`--sl-${name}`, value);
  const { handle, map } = draw(dark);
  type Sent = { features: { properties: { key: string; edge: string } }[] };
  const edgeIn = (sent: unknown) => (sent as Sent).features.find((feature) => feature.properties.key === "piste-14")!.properties.edge;
  expect(edgeIn(map.options.style.sources.area.data)).toBe(edge);
  map.handlers.load?.({});
  handle.update(data((key) => key === "lift-1"));
  expect(edgeIn(map.setData.mock.lastCall![0])).toBe(edge);
});
