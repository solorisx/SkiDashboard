import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
import postcss, { type AtRule, type Root } from "postcss";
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
  expect(controls.filter((name) => new RegExp(`\\bnew (?:\\w+\\.)*${name}\\b`).test(code))).toEqual([]);
  expect(code).not.toContain("maplibreLogo");
  expect(code.match(/new NavigationControl\(/g)).toHaveLength(code.match(/new NavigationControl\(\{ showCompass: false \}\)/g)!.length);
  for (const name of Object.values(UNUSED).flat()) expect(code).not.toContain(`maplibregl-${name}`);
});

const atRule = (node: unknown) => ((node as AtRule | undefined)?.type === "atrule" ? (node as AtRule) : undefined);

/** Every selector of a stylesheet, after the conditions it stands under, and the names of its animations. */
function selectors(root: Root) {
  const found: string[] = [];
  root.walkRules((rule) => {
    const under = atRule(rule.parent);
    // The steps of an animation go and stay with its name
    if (under?.name === "keyframes") return;
    for (const selector of rule.selectors) found.push(under ? `@${under.name} ${under.params} ${selector}` : selector);
  });
  root.walkAtRules("keyframes", (animation) => void found.push(`@keyframes ${animation.params}`));
  return found;
}

// Written down, so that a wrong line in `UNUSED`, or a library update that names a shown part together with one left
// out, fails here until someone has looked. Then put what is received into the file
test("exactly the written rules are left out of the library's stylesheet", async () => {
  const gone = selectors(postcss.parse(library));
  for (const kept of selectors(postcss.parse(await built(file)))) {
    const index = gone.indexOf(kept);
    expect([kept, index >= 0]).toEqual([kept, true]);
    gone.splice(index, 1);
  }
  const written = readFileSync(createRequire(import.meta.url).resolve("./droppedMapStyles.txt"), "utf8");
  expect(gone.toSorted()).toEqual(written.trim().split("\n"));
});

test("no other stylesheet is touched", async () => {
  expect(await built("/app/src/styles.css")).toBe(library);
});
