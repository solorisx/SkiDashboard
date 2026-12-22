import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vitest/config";

const django = process.env.DJANGO_ORIGIN ?? "http://localhost:8000";

export default defineConfig(({ command }) => ({
  // The dev server is the shell at /app/; a build is served by WhiteNoise from static/app/.
  base: command === "build" ? "/static/app/" : "/app/",
  plugins: [react(), tailwindcss()],
  // Inline, so that no PostCSS config or package.json key is looked up
  css: { postcss: { plugins: [] } },
  build: { outDir: "../static/app", emptyOutDir: true },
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
