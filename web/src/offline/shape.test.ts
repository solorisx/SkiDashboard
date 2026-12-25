// @vitest-environment node
import { createHash } from "node:crypto";
import { readFileSync } from "node:fs";
import { expect, test } from "vitest";

/** Keys in order, without the texts about them; a field of such a name is no text. */
const plain = (value: unknown): unknown => {
  if (Array.isArray(value)) return value.map(plain);
  if (!value || typeof value !== "object") return value;
  const entries = Object.entries(value).filter(([key, inner]) => !((key === "description" || key === "title") && typeof inner === "string"));
  return Object.fromEntries(entries.toSorted(([a], [b]) => (a < b ? -1 : 1)).map(([key, inner]) => [key, plain(inner)]));
};

test("the shape of the stored answers is that of the API's schema", () => {
  const { components } = JSON.parse(readFileSync("../api/schema/v1.json", "utf8"));
  const shape = createHash("sha256").update(JSON.stringify(plain(components.schemas))).digest("hex").slice(0, 12);
  const source = readFileSync("src/offline/store.ts", "utf8");
  // The schema changed: put this into SHAPE, so that no build reads answers of another shape
  expect(/SHAPE = "(\w+)"/.exec(source)?.[1]).toBe(shape);
});
