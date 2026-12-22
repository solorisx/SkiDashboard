// @vitest-environment node
import { expect, test } from "vitest";

import { advisories, problems } from "./audit.mjs";

const advisory = (id, severity, name) => ({ severity, name, url: `https://github.com/advisories/${id}` });
const all = advisories({
  vulnerabilities: {
    ships: { via: [advisory("GHSA-a", "low", "ships")] },
    tool: { via: [advisory("GHSA-b", "moderate", "tool"), advisory("GHSA-c", "high", "tool")] },
    parent: { via: ["tool"] },
  },
});
const shipped = new Map([...all].filter(([id]) => id === "GHSA-a"));

test("fails on anything that ships and on high in the tools", () => {
  expect(problems(shipped, all, {}).map((line) => line.slice(0, 6))).toEqual(["GHSA-a", "GHSA-c"]);
});

test("an exception covers one advisory and must still be needed", () => {
  expect(problems(shipped, all, { "GHSA-a": "why", "GHSA-c": "why" })).toEqual([]);
  expect(problems(new Map(), new Map(), { "GHSA-a": "why" })).toHaveLength(1);
});

test("a failed audit is not a clean one", () => {
  expect(() => advisories({ message: "registry down" })).toThrow("registry down");
});
