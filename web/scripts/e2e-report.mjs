// Job summary: screenshots that differ from the baseline (byte for byte) and tests that passed only on retry.
import { appendFileSync, copyFileSync, existsSync, mkdirSync, readFileSync, readdirSync } from "node:fs";
import { fileURLToPath } from "node:url";

const images = (dir) => (existsSync(dir) ? readdirSync(dir).filter((f) => f.endsWith(".png")) : []);
const section = (title, items) => `### ${title}: ${items.length}\n${items.map((i) => `- ${i}\n`).join("")}\n`;

/** Copies the old image of each changed or missing screenshot to `before/`. `base`: { dir, note }. */
export function summarise(results, base) {
  const now = images(`${results}/screens`);
  const reportFile = `${results}/report.json`;
  if (!now.length || !existsSync(reportFile)) return { text: "### The tests didn't run\nNo screenshots to compare.\n", flaky: [] };

  const flaky = [];
  let failed = false;
  const walk = (suite) => {
    for (const spec of suite.specs ?? []) {
      for (const test of spec.tests) {
        if (test.status === "flaky") flaky.push(`${spec.title} (${test.projectName})`);
        if (test.status === "unexpected") failed = true;
      }
    }
    for (const child of suite.suites ?? []) walk(child);
  };
  JSON.parse(readFileSync(reportFile, "utf8")).suites.forEach(walk);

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

if (process.argv[1] === fileURLToPath(import.meta.url)) {
  const [results, dir] = process.argv.slice(2);
  const { text, flaky } = summarise(results, { dir, note: process.env.BASELINE_NOTE || "unknown commit" });
  console.log(text);
  if (process.env.GITHUB_STEP_SUMMARY) appendFileSync(process.env.GITHUB_STEP_SUMMARY, text);
  for (const name of flaky) console.log(`::warning title=Flaky test::${name}`);
}
