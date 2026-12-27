import { fileURLToPath } from "node:url";

import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import type { Plugin } from "vite";
import { defineConfig } from "vitest/config";

import { dropUnusedMapStyles } from "./vite.maplibre-css";

const django = process.env.DJANGO_ORIGIN ?? "http://localhost:8000";
// Set by scripts/build.mjs, which makes one build per language
const language = process.env.CLIENT_LANGUAGE ?? "en";
const english = language === "en";
const assets = english ? "assets" : `assets/${language}`;
/** Sources whose screens nobody needs without a signal: their files go into a folder that the worker doesn't store. */
const onlineOnly = fileURLToPath(new URL("src/check/", import.meta.url)).replaceAll("\\", "/");

/** What a build in another language has of its own: the texts, `LANGUAGE`, and a page with `<html lang>` and a name. */
function inLanguage(): Plugin {
  const messages = fileURLToPath(new URL("src/messages/", import.meta.url));
  return {
    name: "slopelog-language",
    enforce: "pre",
    async resolveId(source, importer, options) {
      if (!/(^|\/)en\/\w+$/.test(source)) return null;
      const found = await this.resolve(source, importer, { ...options, skipSelf: true });
      // A file that the language lacks fails the build
      return found?.id.startsWith(`${messages}en/`) ? found.id.replace(`${messages}en/`, `${messages}${language}/`) : null;
    },
    transform(code, id) {
      if (id !== `${messages}language.ts`) return null;
      const changed = code.replace('LANGUAGE: Language = "en"', `LANGUAGE: Language = "${language}"`);
      if (changed === code) this.error("LANGUAGE not found");
      return { code: changed, map: null };
    },
    transformIndexHtml: (html) => html.replace('<html lang="en">', `<html lang="${language}">`),
    generateBundle: {
      order: "post",
      handler(_, bundle) {
        bundle["index.html"]!.fileName = `${language}.html`;
      },
    },
  };
}

export default defineConfig(({ command }) => ({
  // The dev server is the shell at /app/; a build is served by WhiteNoise from static/app/.
  base: command === "build" ? "/static/app/" : "/app/",
  plugins: [react(), tailwindcss(), ...(english ? [] : [inLanguage()])],
  // Inline, so that no PostCSS config or package.json key is looked up
  css: { postcss: { plugins: [dropUnusedMapStyles] } },
  build: {
    outDir: "../static/app",
    // The English build comes first and starts from nothing
    emptyOutDir: english,
    assetsDir: assets,
    rolldownOptions: {
      output: {
        chunkFileNames: ({ facadeModuleId }) =>
          `${assets}/${facadeModuleId?.startsWith(onlineOnly) ? "online/" : ""}[name]-[hash].js`,
        codeSplitting: {
          groups: [
            // The map library's script in a file of its own, which keeps its name while only our code or what is left out
            // of its stylesheet changes
            { name: "maplibre", test: /node_modules[\\/]maplibre-gl[\\/].*\.m?js$/ },
            // What the first load needs stays one script; without this the bundler cuts it into several
            { name: "app", tags: ["$initial"] },
          ],
        },
      },
    },
  },
  server: {
    port: 5173,
    strictPort: true,
    // Same origin for the browser: cookies, CSRF and sign-in work as in production.
    proxy: Object.fromEntries(["/api", "/accounts", "/static", "/home"].map((path) => [path, { target: django }])),
  },
  test: {
    environment: "jsdom",
    environmentOptions: { jsdom: { url: "http://localhost/app/" } },
    include: ["src/**/*.test.{ts,tsx}", "scripts/**/*.test.mjs"],
    restoreMocks: true,
    unstubGlobals: true,
  },
}));
