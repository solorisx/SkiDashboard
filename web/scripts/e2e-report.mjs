// Job summary: screenshots that differ from the baseline (byte for byte) and tests that passed only on retry.
// With `--all-there`: fails unless the report of every shard is in the folder.
import { appendFileSync, copyFileSync, existsSync, mkdirSync, readFileSync, readdirSync } from "node:fs";
import { fileURLToPath } from "node:url";

const images = (dir) => (existsSync(dir) ? readdirSync(dir).filter((f) => f.endsWith(".png")) : []);
const section = (title, items) => `### ${title}: ${items.length}\n${items.map((i) => `- ${i}\n`).join("")}\n`;

/** What is wrong with the shards' reports, `report-<shard>-of-<shards>.json`; "" when every one is there. */
export function missingReports(results) {
  const names = existsSync(results) ? readdirSync(results) : [];
  const found = names.flatMap((f) => /^report-(\d+)-of-(\d+)\.json$/.exec(f)?.slice(1).map(Number) ?? []);
  if (!found.length) return "no report of any shard";
  const total = found[1];
  const missing = Array.from({ length: total }, (_, i) => i + 1).filter((shard) => !names.includes(`report-${shard}-of-${total}.json`));
  return missing.length ? `no report of shard ${missing.join(", ")} of ${total}` : "";
}

/**
 * Copies the old image of each changed or missing screenshot to `before/`. `results` holds the screenshots of all
 * shards and a `report*.json` of each. `base`: { dir, note }; `incomplete`: a shard didn't finish well.
 */
export function summarise(results, base, incomplete = false) {
  const now = images(`${results}/screens`);
  const reports = existsSync(results) ? readdirSync(results).filter((f) => /^report.*\.json$/.test(f)) : [];
  if (!now.length || !reports.length) return { text: "### The tests didn't run\nNo screenshots to compare.\n", flaky: [] };

  const flaky = [];
  let failed = incomplete;
  const walk = (suite) => {
    for (const spec of suite.specs ?? []) {
      for (const test of spec.tests) {
        if (test.status === "flaky") flaky.push(`${spec.title} (${test.projectName})`);
        if (test.status === "unexpected") failed = true;
      }
    }
    for (const child of suite.suites ?? []) walk(child);
  };
  for (const file of reports.toSorted()) JSON.parse(readFileSync(`${results}/${file}`, "utf8")).suites.forEach(walk);

  const before = images(base.dir);
  const same = (f) => readFileSync(`${results}/screens/${f}`).equals(readFileSync(`${base.dir}/${f}`));
  const common = now.filter((f) => before.includes(f));
  const changed = common.filter((f) => !same(f));
  const missing = before.filter((f) => !now.includes(f));
  mkdirSync(`${results}/before`, { recursive: true });
  for (const f of [...changed, ...missing]) copyFileSync(`${base.dir}/${f}`, `${results}/before/${f}`);

  const text = [
    before.length ? `Baseline: ${base.note}\n\n` : "No baseline from `main`: every screenshot counts as new.\n\n",
    common.length > 1 && changed.length === common.length ? "All screenshots changed: probably the environment (runner image or browser).\n\n" : "",
    section("Changed screenshots", changed),
    section("New", now.filter((f) => !before.includes(f))),
    section(failed ? "Not taken (a test failed) or removed" : "Removed", missing),
    section("Passed only on retry", flaky),
  ].join("");
  return { text, flaky };
}

const isMain = process.argv[1] === fileURLToPath(import.meta.url);

if (isMain && process.argv[2] === "--all-there") {
  const wrong = missingReports(process.argv[3]);
  if (wrong) {
    console.log(`::error title=Screens::Screenshots not uploaded: ${wrong}. After 7 days, re-run all jobs.`);
    process.exitCode = 1;
  }
} else if (isMain) {
  const [results, dir] = process.argv.slice(2);
  const base = { dir, note: process.env.BASELINE_NOTE || "unknown commit" };
  const { text, flaky } = summarise(results, base, process.env.TESTS_OK === "false");
  console.log(text);
  if (process.env.GITHUB_STEP_SUMMARY) appendFileSync(process.env.GITHUB_STEP_SUMMARY, text);
  for (const name of flaky) console.log(`::warning title=Flaky test::${name}`);
}
