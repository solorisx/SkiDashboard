import { afterEach, beforeEach, expect, test, vi } from "vitest";

import { BUT_NOTES, cacheOf, claim, dropOwnAnswers, holder, isAnother, isOther, MARK, marked, wipe } from "./wipe";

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
  vi.stubGlobal("caches", {
    has: async (name: string) => names.has(name),
    open: async () => ({ keys: async () => [] }),
    keys: async () => [...names],
    delete: async (name: string) => names.delete(name),
  });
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

test("somebody leaving, or an account that is gone, takes the choice about installing too", async () => {
  keep(1);
  localStorage.setItem("slopelog-install", "over");
  await wipe();
  expect(Object.keys(localStorage)).toEqual(["sidebarCollapsed"]);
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

test("the owner's own start deletes nothing but notes for others: the answers of every build stay", async () => {
  keep(1);
  names.add(cacheOf("1"));
  const [before, , caches] = left();
  await claim(1, false);
  expect(left()).toEqual([before, ["import-unsent:1"], caches]);
});

test("the owner's start deletes what others left, of every build, also of a user whose number begins alike", async () => {
  keep(1);
  names.add("slopelog-data-11-a.js").add("slopelog-data-2-b.js");
  await claim(1, false);
  expect([...names]).toEqual([...PROGRAM, "slopelog-data-1-a.js", "slopelog-data-1-b.js"]);
});

test("without the file that keeps answers, this build's go, and those of other builds stay", async () => {
  keep(1);
  names.add(cacheOf("1"));
  await claim(1, false);
  await dropOwnAnswers();
  expect([...names]).toEqual([...PROGRAM, "slopelog-data-1-a.js", "slopelog-data-1-b.js"]);
});

test("the stored answers are those of the device's user, if the page is theirs too", async () => {
  localStorage.setItem("slopelog-owner", "1");
  await claim(1, false);
  expect(holder()).toBe("1");
  expect(["1", null, "2"].map(isAnother)).toEqual([false, false, true]);
  localStorage.setItem("slopelog-owner", "2");
  expect(holder()).toBeNull();
  localStorage.setItem("slopelog-owner", "1");
  document.cookie = "csrftoken=one";
  localStorage.setItem(MARK, "one");
  expect(holder()).toBeNull();
});

test("a stored /me brings nobody back: who has left stays away, and who came since keeps their things", async () => {
  const through = vi.fn<() => void>();
  for (const owner of [null, "2"]) {
    localStorage.clear();
    if (owner) keep(2);
    const before = left();
    void claim(1, true).then(through);
    await new Promise((resolve) => setTimeout(resolve, 20));
    expect(left()).toEqual(before);
  }
  expect(through).not.toHaveBeenCalled();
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
  await claim(1, false);
  expect(seen).toEqual([null, null]);
  expect(left()).toEqual([["sidebarCollapsed", "slopelog-owner"], ["import-unsent:1"], PROGRAM]);
  expect(localStorage.getItem("slopelog-owner")).toBe("1");
});

test("knows when another tab has changed the owner", async () => {
  await claim(1, false);
  expect(isOther()).toBe(false);
  localStorage.setItem("slopelog-owner", "2");
  expect(isOther()).toBe(true);
  localStorage.clear();
  expect(isOther()).toBe(true);
});

test("the mark outlasts the wiping, and counts until the next sign-in", async () => {
  expect(marked()).toBe(false);
  document.cookie = "csrftoken=one";
  keep(1);
  localStorage.setItem(MARK, "one");
  await wipe();
  expect(left()).toEqual([["sidebarCollapsed", MARK], [], PROGRAM]);
  expect(marked()).toBe(true);
  document.cookie = "csrftoken=two";
  expect(marked()).toBe(false);
  expect(localStorage.getItem(MARK)).toBeNull();
});

test("without the cookie no mark counts", () => {
  document.cookie = "csrftoken=; max-age=0";
  localStorage.setItem(MARK, "one");
  expect(marked()).toBe(false);
});

test("an answer to somebody who has signed out here names no owner, and never comes through", async () => {
  document.cookie = "csrftoken=one";
  localStorage.setItem(MARK, "one");
  const through = vi.fn<() => void>();
  void claim(1, false).then(through);
  await new Promise((resolve) => setTimeout(resolve, 20));
  expect(through).not.toHaveBeenCalled();
  expect(left()).toEqual([[MARK], ["import-unsent:1"], PROGRAM]);
  document.cookie = "csrftoken=two";
  await claim(1, false);
  expect(localStorage.getItem("slopelog-owner")).toBe("1");
});

test("shared files go with a sign-out or a deleted account, and wait through a session's end", async () => {
  keep(1);
  names.add("slopelog-share");
  await wipe(BUT_NOTES);
  await claim(1, false);
  expect([...names]).toContain("slopelog-share");
  await wipe();
  expect([...names]).toEqual(PROGRAM);
});

const both = async () => [await wipe(), await claim(1, false)];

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
    "../app/App.tsx": ["if (left) sessionStorage.clear();"],
    "../app/worker.ts": ["localStorage.setItem(THEME, theme);", 'if ((followedTheme() ?? localStorage.getItem(THEME)) === "dark") root.classList.add("dark");'],
    "../app/sendTheme.ts": [
      "if (choice === \"device\") localStorage.setItem(MARK, \"1\");",
      "else localStorage.removeItem(MARK);",
      "localStorage.setItem(`${MARK}-probe`, \"1\");",
      "localStorage.removeItem(`${MARK}-probe`);",
    ],
    "../app/theme.ts": ['if (localStorage.getItem(MARK)) return device()?.matches ? "dark" : "light";'],
    // `slopelog-width`, so it goes with the rest; in `sessionStorage` it goes with the tab
    "../app/width.ts": [
      "return JSON.parse(localStorage.getItem(KEY)!);",
      "localStorage.setItem(KEY, JSON.stringify(width));",
      "reloaded = sessionStorage.getItem(KEY) === \"reload\";",
      "if (reloaded) sessionStorage.setItem(KEY, \"done\");",
      "if (sessionStorage.getItem(KEY)) return false;",
      "sessionStorage.setItem(KEY, \"reload\");",
      "sessionStorage.removeItem(KEY);",
    ],
    // `import-unsent:*`, as send.ts
    "../import/bulk.ts": ["if (count) sessionStorage.setItem(note, String(count + Number(sessionStorage.getItem(note))));"],
    // `slopelog-statistics-note`, so it goes with the rest
    "../areas/MovedNote.tsx": ['return localStorage.getItem(CLOSED) === "closed";', 'localStorage.setItem(CLOSED, "closed");'],
    // `slopelog-read-again`, so it goes with the rest
    "../days/DaysPage.tsx": ['return localStorage.getItem(READ_AGAIN) === "closed";', 'localStorage.setItem(READ_AGAIN, "closed");'],
    "../import/send.ts": [
      "if (count) sessionStorage.setItem(`${LOST}:${state.owner}`, String(count));",
      "const count = Number(sessionStorage.getItem(`${LOST}:${user}`));",
      "sessionStorage.removeItem(`${LOST}:${user}`);",
    ],
    "../api/client.ts": [expect.stringContaining('&& "caches" in window;')],
    // `slopelog-persist`: asked for once
    "./ahead.ts": [
      'if (!window.matchMedia?.("(display-mode: standalone)").matches || localStorage.getItem(ASKED)) return;',
      'localStorage.setItem(ASKED, "1");',
      "await navigator.storage?.persist?.();",
      'if (!first || !("caches" in window)) return;',
    ],
    // In the caches of `cacheOf` only, and `slopelog-areas`
    "./store.ts": [
      "const cache = await caches.open(name);",
      "if (holder() !== user) await caches.delete(name);",
      "const buildsOf = async (user: string) => (await caches.keys()).filter((name) => name.startsWith(cachesOf(user)));",
      "await Promise.all(names.map((name) => change(user, by, name).catch(() => caches.delete(name))));",
      "const changed = Number(localStorage.getItem(CHANGED));",
      "localStorage.setItem(CHANGED, String(Date.now()));",
      'const ids = JSON.parse(localStorage.getItem(AREAS) ?? "[]") as unknown;',
      "const saveAreas = (ids: number[]) => localStorage.setItem(AREAS, JSON.stringify(ids.slice(0, MOST_AREAS)));",
      "return !!(await caches.match(entry.href, { ignoreVary: true }));",
      "const hit = await caches.match(url, { cacheName: name });",
      "if (name !== cacheOf(user) && !(await canStart(user, name))) await caches.delete(name);",
      "const readable = (await (await caches.open(name)).matchAll()).filter(isReadable);",
      "for (const other of rest) if (other !== spare) await caches.delete(other.name);",
      "let hit = user ? await caches.match(url, { cacheName: cacheOf(user) }) : undefined;",
    ],
    // The cache `slopelog-share` (SHARED of wipe.ts): deleted by wipe(), and file by file here
    "../import/shared.ts": [
      "if (!(await caches.has(SHARED))) return [];",
      "const cache = await caches.open(SHARED);",
      "if (await caches.has(SHARED)) await (await caches.open(SHARED)).delete(key);",
    ],
    // `slopelog-install`, so it goes with the rest
    "../install/prompt.ts": [
      "if (!marked() && !localStorage.getItem(KEY)) localStorage.setItem(KEY, JSON.stringify({ first: new Date().toDateString(), shown: [] }));",
    ],
    "../install/InstallHint.tsx": [
      'return JSON.parse(localStorage.getItem(KEY) ?? "null") as Kept | null;',
      "localStorage.setItem(KEY, value);",
    ],
    "./signOut.ts": [
      "if (csrfToken()) localStorage.setItem(MARK, csrfToken());",
      'headers: { "X-CSRFToken": localStorage.getItem(MARK)! },',
      "localStorage.removeItem(MARK);",
    ],
    "./wipe.ts": expect.any(Array),
  });
  expect(sources["../app/worker.ts"]).toContain('const THEME = "slopelog-theme";');
  expect(sources["../import/send.ts"]).toContain('const LOST = "import-unsent";');
  expect(sources["./store.ts"]).toContain('const AREAS = "slopelog-areas";');
  expect(sources["./store.ts"]).toContain('const CHANGED = "slopelog-changed";');
  expect(sources["./ahead.ts"]).toContain('const ASKED = "slopelog-persist";');
  expect(sources["../days/DaysPage.tsx"]).toContain('const READ_AGAIN = "slopelog-read-again";');
  expect(sources["../install/prompt.ts"]).toContain('const KEY = "slopelog-install";');
  expect(sources["../app/width.ts"]).toContain('const KEY = "slopelog-width";');
});
