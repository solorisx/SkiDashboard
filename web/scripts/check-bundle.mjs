// Gzip size of what every page loads (index.html's scripts, preloads and styles) and of each lazy chunk and worker.
import { globSync, readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { gzipSync } from "node:zlib";

const INITIAL_KB = 150;
const LAZY_CHUNK_KB = 300;

const dist = fileURLToPath(new URL("../../static/app/", import.meta.url));
const html = readFileSync(`${dist}index.html`, "utf8");
const initial = new Set([...html.matchAll(/(?:src|href)="\/static\/app\/([^"]+\.(?:js|css))"/g)].map(([, file]) => file));
if (!initial.size) throw new Error("No assets found in index.html");
const size = (file) => gzipSync(readFileSync(dist + file)).length / 1000;
let failed = false;
const report = (label, kb, limit) => {
  failed ||= kb > limit;
  console.log(`${kb > limit ? "FAIL" : "ok  "} ${label}: ${kb.toFixed(1)} kB of ${limit} kB gzip`);
};
report("initial", [...initial].reduce((sum, file) => sum + size(file), 0), INITIAL_KB);
for (const file of globSync("**/*.{js,mjs,css}", { cwd: dist })) {
  if (!initial.has(file)) report(file, size(file), LAZY_CHUNK_KB);
}
process.exit(failed ? 1 : 0);
