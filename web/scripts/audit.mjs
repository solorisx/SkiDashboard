// npm audit with exceptions: fails on any advisory in a package that ships and on high or worse in the tools.
// Reads the lockfile only; needs no install.
import { spawnSync } from "node:child_process";
import { fileURLToPath } from "node:url";

/** Accepted advisories, e.g. "GHSA-xxxx-xxxx-xxxx": "reason (solorisx/slopelog-planning#N)". Remove once fixed. */
const ALLOWED = {};

/** Map of advisory id -> { severity, name } from `npm audit --json`. Entries of `via` that are strings only point on. */
export function advisories(report) {
  // A registry or lockfile error has no list: that must fail, not pass as "nothing found"
  if (!report?.vulnerabilities) throw new Error(`npm audit gave no result: ${report?.message ?? "unknown error"}`);
  const found = new Map();
  for (const { via } of Object.values(report.vulnerabilities)) {
    for (const item of via) {
      if (typeof item === "object") found.set(item.url.split("/").pop(), { severity: item.severity, name: item.name });
    }
  }
  return found;
}

export function problems(shipped, all, allowed) {
  const lines = [];
  for (const [id, { severity, name }] of all) {
    if (id in allowed) continue;
    if (shipped.has(id)) lines.push(`${id} (${severity}) in ${name}, which ships`);
    else if (severity === "high" || severity === "critical") lines.push(`${id} (${severity}) in ${name}, a tool`);
  }
  for (const id of Object.keys(allowed)) {
    if (!all.has(id)) lines.push(`${id} is allowed but no longer reported: remove it from ALLOWED`);
  }
  return lines;
}

if (process.argv[1] === fileURLToPath(import.meta.url)) {
  const audit = (...args) => {
    const cwd = fileURLToPath(new URL("..", import.meta.url));
    const { stdout } = spawnSync("npm", ["audit", "--package-lock-only", "--json", ...args], { cwd, encoding: "utf8" });
    return advisories(JSON.parse(stdout));
  };
  const found = problems(audit("--omit=dev"), audit(), ALLOWED);
  for (const line of found) console.error(line);
  console.log(`npm audit: ${found.length} problem(s), ${Object.keys(ALLOWED).length} exception(s)`);
  process.exit(found.length ? 1 : 0);
}
