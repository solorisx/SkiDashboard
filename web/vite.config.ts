import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vitest/config";

import { dropUnusedMapStyles } from "./vite.maplibre-css";

const django = process.env.DJANGO_ORIGIN ?? "http://localhost:8000";

export default defineConfig(({ command }) => ({
  // The dev server is the shell at /app/; a build is served by WhiteNoise from static/app/.
  base: command === "build" ? "/static/app/" : "/app/",
  plugins: [react(), tailwindcss()],
  // Inline, so that no PostCSS config or package.json key is looked up
  css: { postcss: { plugins: [dropUnusedMapStyles] } },
  build: {
    outDir: "../static/app",
    emptyOutDir: true,
    rolldownOptions: {
      output: {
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
