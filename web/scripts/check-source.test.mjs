// @vitest-environment node
import { expect, test } from "vitest";

import { check } from "./check-source.mjs";

test.each([
  ["a.tsx", `<p className="bg-[#fff]" />`],
  ["a.tsx", `<p className="text-[red]" />`],
  ["a.tsx", "<p className={`hover:[color:tomato] ${x}`} />"],
  ["a.tsx", `<p style={{ color: "red" }} />`],
  ["a.tsx", `<path fill={on ? "white" : undefined} />`],
  ["a.ts", `const line = { "line-color": ["case", ridden, "green", x] };`],
  ["a.ts", `const c = "rgba(0, 0, 0, 0.5)";`],
  ["a.css", "a { border: 1px solid red; }"],
  ["a.css", "a { @apply text-[red]; }"],
  ["a.css", ":root { --x: #0ea5e9 }"],
  ["a.html", `<meta name="theme-color" content="#0ea5e9" />`],
])("a literal colour fails: %s %s", (file, source) => {
  expect(check(file, source)).toHaveLength(1);
});

test.each([
  `<button aria-label="Close" />`,
  `<button aria-label={open ? "Close" : t("menu.open")} />`,
  "<a title={`Map of ${name}`} />",
  `<input placeholder={label ?? "Search"} />`,
  `<a title={t("x") + " now"} />`,
])("literal text in a label fails: %s", (source) => {
  expect(check("a.tsx", source)).toEqual([expect.stringContaining("message catalogue")]);
});

test.each([
  ["a.tsx", `// see #268, not red\n/* color: red */ <p className="text-rarity-gold bg-bg-page" />`],
  ["a.tsx", `<p className="bg-[var(--sl-rarity-gold)] w-[12px]" />`],
  ["a.tsx", `<path fill="none" stroke="currentColor" />`],
  ["a.tsx", `<button aria-label={kind === "lift" ? t("a", { x: "red" }) : t("b")} title={name} />`],
  ["a.tsx", `<img alt="" />`],
  ["a.ts", `const mood = "red and gold"; const id = "#root";`],
  ["a.css", "/* #268 red */ a:hover { color: var(--sl-rarity-gold); animation: pink 1s; }"],
])("no false alarm: %s %s", (file, source) => {
  expect(check(file, source)).toEqual([]);
});

test("names the line", () => {
  expect(check("a.css", "a {\n  color: red;\n}")).toEqual([
    "a.css:2: red (use a token from static/css/design-tokens.css)",
  ]);
});
