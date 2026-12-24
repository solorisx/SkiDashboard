// Gzip size of what every page loads (index.html's scripts, preloads and styles), of each lazy chunk and worker, and
// of what the service worker stores when it is installed. And the map library must be a file that keeps its name.
import { globSync, readFileSync, statSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { gzipSync } from "node:zlib";

const INITIAL_KB = 150;
const LAZY_CHUNK_KB = 300;
const INSTALL_KB = 700;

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
// The list of _worker_values in core/client_shell.py: every built file but its compressed copies, and the two marks
const built = globSync("assets/**/*", { cwd: dist }).filter(
  (file) => !/\.(gz|br)$/.test(file) && statSync(dist + file).isFile(),
);
const marks = globSync("../brand/mark*.svg", { cwd: dist });
if (!built.length || !marks.length) throw new Error("No files found for the install");
report("install", [...built, ...marks].reduce((sum, file) => sum + size(file), 0), INSTALL_KB);
// A file that imports another one of the build gets a new name whenever that one does, and phones download the map
// library again. Only imports count: the library holds the name of its worker as text. That it stays out of the
// first load needs no check here: the initial limit fails then.
const library = globSync("assets/maplibre-*.js", { cwd: dist });
const IMPORT = /\b(?:from\s*|import\s*\(?\s*)(["'`])\.{0,2}\/[^"'`\n]*\.js\1/;
const imported = library.length === 1 && IMPORT.exec(readFileSync(dist + library[0], "utf8"))?.[0];
const stable = library.length === 1 && !imported;
failed ||= !stable;
console.log(
  stable
    ? `ok   map library: ${library[0]} imports no other file`
    : `FAIL map library: ${library.length === 1 ? `${library[0]} has ${imported}` : `${library.length} files assets/maplibre-*.js, not 1`}`,
);
process.exit(failed ? 1 : 0);
