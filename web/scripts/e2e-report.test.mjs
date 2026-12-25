// @vitest-environment node
import { existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { afterEach, beforeEach, expect, test } from "vitest";

import { summarise } from "./e2e-report.mjs";

let root;
let results;
let dir;

beforeEach(() => {
  root = mkdtempSync(join(tmpdir(), "e2e-report-"));
  results = join(root, "results");
  dir = join(root, "baseline");
});
afterEach(() => rmSync(root, { recursive: true, force: true }));

function images(folder, files) {
  mkdirSync(folder, { recursive: true });
  for (const [name, content] of Object.entries(files)) writeFileSync(join(folder, name), content);
}

const report = (status = "expected") =>
  writeFileSync(
    join(results, "report.json"),
    JSON.stringify({ suites: [{ suites: [{ specs: [{ title: "home", tests: [{ status, projectName: "phone" }] }] }] }] }),
  );

function run(now, before, status) {
  images(`${results}/screens`, now);
  if (before) images(dir, before);
  report(status);
  return summarise(results, { dir, note: "abc123" });
}

test("lists changed, new and missing screenshots and keeps the old images", () => {
  const { text } = run({ "a.png": "new", "b.png": "same", "c.png": "x" }, { "a.png": "old", "b.png": "same", "d.png": "y" });

  expect(text).toContain("Baseline: abc123");
  expect(text).toContain("### Changed screenshots: 1\n- a.png\n");
  expect(text).toContain("### New: 1\n- c.png\n");
  expect(text).toContain("### Removed: 1\n- d.png\n");
  expect(readFileSync(`${results}/before/a.png`, "utf8")).toBe("old");
  expect(readFileSync(`${results}/before/d.png`, "utf8")).toBe("y");
  expect(existsSync(`${results}/before/b.png`)).toBe(false);
  expect(text).not.toContain("probably the environment");
});

test("says that there is no baseline", () => {
  const { text } = run({ "a.png": "new" });

  expect(text).toContain("No baseline from `main`");
  expect(text).toContain("### New: 1\n- a.png\n");
});

test("says that the tests didn't run without a report or without screenshots", () => {
  images(`${results}/screens`, { "a.png": "new" });
  expect(summarise(results, { dir }).text).toContain("The tests didn't run");

  rmSync(`${results}/screens`, { recursive: true });
  report();
  expect(summarise(results, { dir }).text).toContain("The tests didn't run");
});

test("points at the environment when all screenshots changed", () => {
  const { text } = run({ "a.png": "new", "b.png": "new" }, { "a.png": "old", "b.png": "old" });

  expect(text).toContain("probably the environment");
});

test("tells a screenshot that a failed test did not take from a removed one", () => {
  const { text } = run({ "a.png": "same" }, { "a.png": "same", "d.png": "y" }, "unexpected");

  expect(text).toContain("### Not taken (a test failed) or removed: 1\n- d.png\n");
});

test("names a test that passed only on retry", () => {
  const { text, flaky } = run({ "a.png": "same" }, { "a.png": "same" }, "flaky");

  expect(flaky).toEqual(["home (phone)"]);
  expect(text).toContain("### Passed only on retry: 1\n- home (phone)\n");
});

test("reads the report of every shard", () => {
  images(`${results}/screens`, { "a.png": "same" });
  images(dir, { "a.png": "same" });
  const shard = (number, status) =>
    writeFileSync(
      join(results, `report-${number}.json`),
      JSON.stringify({ suites: [{ specs: [{ title: `shard ${number}`, tests: [{ status, projectName: "phone" }] }] }] }),
    );
  shard(1, "flaky");
  shard(2, "flaky");

  expect(summarise(results, { dir }).flaky).toEqual(["shard 1 (phone)", "shard 2 (phone)"]);
});

test("doesn't call a screenshot removed when a shard didn't finish", () => {
  images(`${results}/screens`, { "a.png": "same" });
  images(dir, { "a.png": "same", "d.png": "y" });
  report();

  expect(summarise(results, { dir }, true).text).toContain("### Not taken (a test failed) or removed: 1\n- d.png\n");
});
