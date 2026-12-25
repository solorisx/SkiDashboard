import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
import postcss from "postcss";
import { expect, test } from "vitest";

import { dropUnusedMapStyles, UNUSED } from "../../vite.maplibre-css";

const file = createRequire(import.meta.url).resolve("maplibre-gl/dist/maplibre-gl.css");
const library = readFileSync(file, "utf8");
const built = async (from: string) => (await postcss([dropUnusedMapStyles]).process(library, { from })).css;
const code = Object.entries(import.meta.glob<string>("../**/*.{ts,tsx}", { query: "?raw", import: "default", eager: true }))
  .filter(([path]) => !path.includes(".test.") && !path.includes("/generated/"))
  .map(([, source]) => source)
  .join("\n");

test("nothing left out of the map's styles is used", () => {
  const controls = Object.keys(UNUSED).filter((name) => name !== "maplibreLogo" && name !== "showCompass");
  expect(controls.filter((name) => new RegExp(`\\bnew ${name}\\b`).test(code))).toEqual([]);
  expect(code).not.toContain("maplibreLogo");
  expect(code.match(/new NavigationControl\(/g)).toHaveLength(code.match(/new NavigationControl\(\{ showCompass: false \}\)/g)!.length);
  for (const name of Object.values(UNUSED).flat()) expect(code).not.toContain(`maplibregl-${name}`);
});

test("the rules of what the map shows stay, those of the rest go", async () => {
  const css = await built(file);
  const shown = [
    "canvas",
    "marker",
    "ctrl-top-right",
    "ctrl-bottom-right",
    "ctrl-group",
    "ctrl-zoom-in",
    "ctrl-zoom-out",
    "ctrl-attrib-button",
    "cooperative-gesture-screen",
    "boxzoom",
  ];
  expect(shown.filter((name) => !css.includes(`maplibregl-${name}`))).toEqual([]);
  expect(Object.values(UNUSED).flat().filter((name) => css.includes(`maplibregl-${name}`))).toEqual([]);
  expect(css.length).toBeLessThan(library.length / 2);
});

test("no other stylesheet is touched", async () => {
  expect(await built("/app/src/styles.css")).toBe(library);
});
