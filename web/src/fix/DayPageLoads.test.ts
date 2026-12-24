import { expect, test } from "vitest";

// Every source of the client as text
const sources = import.meta.glob<string>("../**/*.{ts,tsx}", { query: "?raw", import: "default", eager: true });

const IMPORT = /^(?:import|export)\s(?!type\s)[^;]*?from\s+"(\.[^"]+)"/gm;

/** The files that `path` brings along: its static imports, and theirs. */
function reached(path: string, seen = new Set<string>()): Set<string> {
  // The route table leads to every screen, each by the file that names it
  if (seen.has(path) || path === "../app/routes.tsx") return seen;
  seen.add(path);
  for (const [, to] of sources[path]!.matchAll(IMPORT)) {
    const target = new URL(to!, `file:///src/fix/${path}`).pathname;
    const found = Object.keys(sources).find((key) => {
      const full = new URL(key, "file:///src/fix/x").pathname;
      return [`${target}.ts`, `${target}.tsx`, `${target}/index.ts`].includes(full);
    });
    if (found) reached(found, seen);
  }
  return seen;
}

test("the Day page loads nothing of this screen", () => {
  const files = [...reached("../days/DayPage.tsx")];
  // The walk finds what the page does import
  expect(files).toContain("../days/DayMap.tsx");
  expect(files.filter((file) => /fix|rides/i.test(file))).toEqual([]);
});
