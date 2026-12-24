// @vitest-environment node
import { readFileSync } from "node:fs";

import { expect, test } from "vitest";

const read = (path: string) => readFileSync(new URL(path, import.meta.url), "utf8");

test.each([
  ["archive.js", "activity-archive.js"],
  ["queue.js", "upload-queue.js"],
])("%s is the current page's %s behind one line", (copy, original) => {
  expect(read(`./${copy}`)).toBe(`/* oxlint-disable */\n${read(`../../../static/js/utils/${original}`)}`);
});

test("the reader and the queue are loaded only when such files are chosen", () => {
  for (const path of ["./bulk.ts", "./ExportCard.tsx", "./ImportPage.tsx"]) {
    // A type import is gone from what is built
    expect(read(path)).not.toMatch(/^import (?!type ).*(archive|queue)(\.js)?";/m);
  }
  expect(read("./bulk.ts")).toContain('import("./archive.js")');
  expect(read("./bulk.ts")).toContain('import("./queue.js")');
});
