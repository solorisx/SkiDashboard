// Builds the client into static/app/: English as index.html and assets/, then every other language that has a folder in
// src/messages/ as <language>.html and assets/<language>/ (vite.config.ts).
import { readdirSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { build } from "vite";

const root = fileURLToPath(new URL("..", import.meta.url));
const others = readdirSync(`${root}src/messages`, { withFileTypes: true })
  .filter((entry) => entry.isDirectory() && entry.name !== "en")
  .map(({ name }) => name)
  .toSorted();
// One after the other: the English build empties the folder first
for (const language of ["en", ...others]) {
  console.log(`Language: ${language}`);
  process.env.CLIENT_LANGUAGE = language;
  await build({ root, configFile: `${root}vite.config.ts` });
}
