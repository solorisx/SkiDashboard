import { afterEach, beforeEach, expect, test, vi } from "vitest";

import { BUT_NOTES, claim, isOther, wipe } from "./wipe";

const PROGRAM = ["slopelog-app-0", "slopelog-shell-v3"];
let names: Set<string>;

/** What is left: keys of the device, keys of the tab, caches. */
const left = () => [Object.keys(localStorage).toSorted(), Object.keys(sessionStorage).toSorted(), [...names]];

function keep(owner: number) {
  for (const key of ["areas", "theme", "theme-device"]) localStorage.setItem(`slopelog-${key}`, "x");
  localStorage.setItem("slopelog-owner", String(owner));
  localStorage.setItem("sidebarCollapsed", "1");
  names.add(`slopelog-data-${owner}-a.js`).add(`slopelog-data-${owner}-b.js`);
}

beforeEach(() => {
  localStorage.clear();
  sessionStorage.clear();
  names = new Set(PROGRAM);
  vi.stubGlobal("caches", { keys: async () => [...names], delete: async (name: string) => names.delete(name) });
  sessionStorage.setItem("import-unsent:1", "2");
  sessionStorage.setItem("import-unsent:11", "2");
});
afterEach(() => {
  localStorage.clear();
  sessionStorage.clear();
});

test("everything of the user goes, the program and the current app's choices stay", async () => {
  keep(1);
  await wipe();
  expect(left()).toEqual([["sidebarCollapsed"], [], PROGRAM]);
});

test.each([
  ["over", ["sidebarCollapsed", "slopelog-install"]],
  ['{"first":"Sat Jan 10 2026","shown":[]}', ["sidebarCollapsed"]],
])("that the hint about installing is over stays, and nothing else: %s", async (value, keys) => {
  keep(1);
  localStorage.setItem("slopelog-install", value);
  await wipe(BUT_NOTES);
  expect(Object.keys(localStorage).toSorted()).toEqual(keys);
  expect(left()[2]).toEqual(PROGRAM);
});

test("an ended session leaves only the number of files that weren't sent", async () => {
  keep(1);
  sessionStorage.setItem("other", "x");
  await wipe(BUT_NOTES);
  expect(left()).toEqual([["sidebarCollapsed"], ["import-unsent:1", "import-unsent:11"], PROGRAM]);
});

test("the owner's own start deletes nothing but notes for others", async () => {
  keep(1);
  const [before] = left();
  await claim(1);
  expect(left()).toEqual([before, ["import-unsent:1"], [...PROGRAM, "slopelog-data-1-a.js", "slopelog-data-1-b.js"]]);
});

test.each([["somebody else's", 2], ["nobody's", undefined]])("%s data goes before a user is set", async (_, owner) => {
  keep(owner ?? 2);
  if (!owner) localStorage.removeItem("slopelog-owner");
  const seen: (string | null)[] = [];
  vi.stubGlobal("caches", {
    keys: async () => [...names],
    delete: async (name: string) => {
      seen.push(localStorage.getItem("slopelog-owner"));
      return names.delete(name);
    },
  });
  await claim(1);
  expect(seen).toEqual([null, null]);
  expect(left()).toEqual([["sidebarCollapsed", "slopelog-owner"], ["import-unsent:1"], PROGRAM]);
  expect(localStorage.getItem("slopelog-owner")).toBe("1");
});

test("knows when another tab has changed the owner", async () => {
  await claim(1);
  expect(isOther()).toBe(false);
  localStorage.setItem("slopelog-owner", "2");
  expect(isOther()).toBe(true);
  localStorage.clear();
  expect(isOther()).toBe(true);
});

const both = async () => [await wipe(), await claim(1)];

test("never throws: no caches, caches that fail, no storage", async () => {
  vi.stubGlobal("caches", undefined);
  await expect(both()).resolves.toBeDefined();
  vi.stubGlobal("caches", { keys: () => Promise.reject(new Error("refused")) });
  await expect(both()).resolves.toBeDefined();
  for (const name of ["localStorage", "sessionStorage"]) {
    vi.stubGlobal(name, undefined);
    await expect(both()).resolves.toBeDefined();
    vi.unstubAllGlobals();
  }
});

/**
 * Every line of the client that touches something the browser keeps. A new one fails here: first see that `wipe()` and
 * device_owner.html delete what it stores (they know `slopelog-*`, `slopelog-data-*` and `import-unsent:*`), then list it.
 */
test("nothing is kept that isn't known here", () => {
  const sources = import.meta.glob<string>(["../**/*.{ts,tsx}", "!../**/*.test.{ts,tsx}", "!../generated/**"], {
    query: "?raw",
    import: "default",
    eager: true,
  });
  expect(Object.keys(sources).length).toBeGreaterThan(50);
  const KEEPS = /localStorage|sessionStorage|indexedDB|\bcaches\b|document\.cookie|cookieStore|navigator\.storage|getDirectory/;
  const found: Record<string, string[]> = {};
  for (const [file, source] of Object.entries(sources)) {
    const lines = source.split("\n").map((line) => line.trim());
    const uses = lines.filter((line) => KEEPS.test(line) && !/^(\/\*\*|\*|\/\/)/.test(line));
    if (uses.length) found[file] = uses;
  }
  expect(found).toEqual({
    // Read only: Django sets it
    "../api/client.ts": ['return /(?:^|;\\s*)csrftoken=([^;]+)/.exec(document.cookie)?.[1] ?? "";'],
    "../app/App.tsx": ["if (left) sessionStorage.clear();"],
    "../app/worker.ts": ["localStorage.setItem(THEME, theme);", 'if (localStorage.getItem(THEME) === "dark") root.classList.add("dark");'],
    "../import/send.ts": [
      "if (count) sessionStorage.setItem(`${LOST}:${state.owner}`, String(count));",
      "const count = Number(sessionStorage.getItem(`${LOST}:${user}`));",
      "sessionStorage.removeItem(`${LOST}:${user}`);",
    ],
    // `slopelog-install`, so it goes with the rest
    "../install/prompt.ts": [
      "if (!localStorage.getItem(KEY)) localStorage.setItem(KEY, JSON.stringify({ first: new Date().toDateString(), shown: [] }));",
    ],
    "../install/InstallHint.tsx": [
      'return JSON.parse(localStorage.getItem(KEY) ?? "null") as Kept | null;',
      "localStorage.setItem(KEY, value);",
    ],
    "./wipe.ts": expect.any(Array),
  });
  expect(sources["../app/worker.ts"]).toContain('const THEME = "slopelog-theme";');
  expect(sources["../import/send.ts"]).toContain('const LOST = "import-unsent";');
  expect(sources["../install/prompt.ts"]).toContain('const KEY = "slopelog-install";');
});
