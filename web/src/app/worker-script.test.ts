// @vitest-environment node
/** The service workers Django serves, run with a fake `self`, `caches` and `fetch`. */
import { readFileSync } from "node:fs";
import { afterEach, beforeEach, expect, test, vi } from "vitest";

const ORIGIN = "https://slopelog.invalid";
const ENTRY = "/static/app/assets/index-a1.js";
const SHELL = `<!doctype html><html lang="en"><script type="module" crossorigin src="${ENTRY}"></script></html>`;
const BUILT_IN = SHELL.replace('<html lang="en">', '<html lang="en" data-stored>');
const ASSETS = [ENTRY, "/static/app/assets/screens-b2.js", "/static/brand/mark.svg"];
const MINE = "slopelog-app-new";

const POLICY = { "Content-Security-Policy": "default-src 'self'; script-src 'self'" };

const VALUES: Record<string, unknown> = { cache: MINE, shell: SHELL, assets: ASSETS, policy: POLICY, language: "en", texts: { failed: "Slopelog couldn't load.", again: "Try again", old_app: "Open the old app" } };

type Listener = (event: unknown) => void;

/** Runs a worker's script; `store` is the names of the caches and the addresses in each. */
function load(
  name: "app-sw" | "app-sw-off" | "sw" | "sw-off",
  store = new Map<string, Set<string>>(),
  missing: string[] = [],
  values: Record<string, unknown> = {},
) {
  const source = readFileSync(`../core/templates/pwa/${name}.js`, "utf8").replace(/\{\{ (\w+) \}\}/g, (_, key: string) =>
    JSON.stringify({ ...VALUES, ...values }[key]),
  );
  const listeners: Record<string, Listener> = {};
  const self = {
    location: { origin: ORIGIN },
    addEventListener: (type: string, listener: Listener) => (listeners[type] = listener),
    skipWaiting: vi.fn<() => Promise<void>>(async () => {}),
    clients: { claim: vi.fn<() => Promise<void>>(async () => {}) },
    registration: { unregister: vi.fn<() => Promise<boolean>>(async () => true) },
  };
  /** What waits in the cache of shared files, by address. */
  const shared = new Map<string, Response>();
  const sharedCache = {
    keys: async () => [...shared.keys()],
    match: async (key: string) => shared.get(key),
    put: async (key: string, response: Response) => void shared.set(key, response),
    delete: async (key: string) => shared.delete(key),
  };
  const caches = {
    keys: async () => [...store.keys()],
    delete: async (key: string) => store.delete(key),
    open: async (key: string) => {
      if (key === "slopelog-share") return sharedCache;
      const entries = store.get(key) ?? new Set<string>();
      store.set(key, entries);
      return {
        // As the real one: all or nothing
        addAll: async (paths: string[]) => {
          if (paths.some((path) => missing.includes(path))) throw new TypeError("Request failed");
          paths.forEach((path) => entries.add(path));
        },
      };
    },
    // A stored answer may vary on a header the page's request differs in
    match: async (path: string, { cacheName, ignoreVary }: { cacheName: string; ignoreVary?: boolean }) =>
      ignoreVary && store.get(cacheName)?.has(path) ? new Response(`cached ${path}`) : undefined,
  };
  const fetch = vi.fn<(request: unknown) => Promise<Response>>(async () => new Response("live"));
  // The worker's own script, from this repository
  new Function("self", "caches", "fetch", source)(self, caches, fetch);

  /** Dispatches and waits for `waitUntil`. */
  const run = async (type: string) => {
    let done: unknown;
    listeners[type]?.({ waitUntil: (promise: unknown) => (done = promise) });
    await done;
  };
  const pending: unknown[] = [];
  /** The answer of the fetch listener; undefined if it leaves the request to the browser. */
  const get = (path: string, init: { mode?: string; method?: string } = {}) => {
    let answer: Promise<Response> | undefined;
    const request = { url: new URL(path, ORIGIN).href, method: "GET", mode: "no-cors", ...init };
    listeners.fetch?.({
      request,
      respondWith: (promise: Promise<Response>) => (answer = promise),
      waitUntil: (promise: unknown) => pending.push(promise),
    });
    return answer;
  };
  /** Another app's files, or a form of any site, posted at `path`. */
  const post = (files: (File | string)[] | null, path = "/app/share") => {
    let answer: Promise<Response> | undefined;
    const form = new FormData();
    for (const file of files ?? []) form.append("files", file);
    const formData = files ? async () => form : () => Promise.reject(new TypeError("Failed to fetch"));
    const request = { url: new URL(path, ORIGIN).href, method: "POST", mode: "navigate", formData };
    listeners.fetch?.({ request, respondWith: (promise: Promise<Response>) => (answer = promise) });
    return answer;
  };
  const tell = (data: object) => {
    const port = { postMessage: vi.fn<(answer: { mine: boolean }) => void>() };
    listeners.message?.({ data, ports: [port] });
    return port.postMessage;
  };
  return { self, fetch, listeners, store, shared, run, get, post, tell, settled: () => Promise.all(pending) };
}

const filled = (...names: string[]) => new Map(names.map((name) => [name, new Set<string>()]));
const open = (worker: ReturnType<typeof load>, path = "/app/areas") => worker.get(path, { mode: "navigate" })!;

beforeEach(() => void vi.useFakeTimers());
afterEach(() => void vi.useRealTimers());

test("install stores the program files and nothing else, and waits its turn", async () => {
  const worker = load("app-sw");
  await worker.run("install");
  expect([...worker.store]).toEqual([[MINE, new Set(ASSETS)]]);
  expect(worker.self.skipWaiting).not.toHaveBeenCalled();
});

test("a missing file fails the install and the old worker's cache stays", async () => {
  const old = new Set([ENTRY]);
  const worker = load("app-sw", new Map([["slopelog-app-old", old]]), [ASSETS[1]!]);
  await expect(worker.run("install")).rejects.toThrow("Request failed");
  expect(worker.store.get("slopelog-app-old")).toBe(old);
  expect(worker.store.get(MINE)?.size).toBe(0);
});

test("activate deletes the client's caches of other builds, no others", async () => {
  const worker = load("app-sw", filled(MINE, "slopelog-app-old", "slopelog-data-1", "slopelog-shell-v3", "other"));
  await worker.run("activate");
  expect([...worker.store.keys()]).toEqual([MINE, "slopelog-data-1", "slopelog-shell-v3", "other"]);
  expect(worker.self.clients.claim).toHaveBeenCalled();
});

test("the old site's worker leaves the client's caches and pages alone", async () => {
  const worker = load("sw", filled("slopelog-shell-v2", "slopelog-shell-v3", "slopelog-app-x", "slopelog-data-1"));
  await worker.run("activate");
  expect([...worker.store.keys()]).toEqual(["slopelog-shell-v3", "slopelog-app-x", "slopelog-data-1"]);
  expect(worker.get("/app/", { mode: "navigate" })).toBeUndefined();
  expect(worker.get("/app/areas", { mode: "navigate" })).toBeUndefined();
  expect(worker.get("/home/", { mode: "navigate" })).toBeDefined();
});

test("switched off it deletes what the client stored and itself", async () => {
  const worker = load("app-sw-off", filled(MINE, "slopelog-data-1", "slopelog-share", "slopelog-shell-v3"));
  await worker.run("install");
  await worker.run("activate");
  expect([...worker.store.keys()]).toEqual(["slopelog-shell-v3"]);
  expect(worker.self.skipWaiting).toHaveBeenCalled();
  expect(worker.self.registration.unregister).toHaveBeenCalled();
  expect(Object.keys(worker.listeners)).toEqual(["install", "activate"]);
});

test("the old site's worker, switched off, deletes its own cache and itself, nothing of the client's", async () => {
  const worker = load("sw-off", filled("slopelog-shell-v2", "slopelog-shell-v3", MINE, "slopelog-data-1", "slopelog-share"));
  await worker.run("install");
  await worker.run("activate");
  expect([...worker.store.keys()]).toEqual([MINE, "slopelog-data-1", "slopelog-share"]);
  expect(worker.self.skipWaiting).toHaveBeenCalled();
  expect(worker.self.registration.unregister).toHaveBeenCalled();
  expect(Object.keys(worker.listeners)).toEqual(["install", "activate"]);
});

test("a page comes from the server while it answers, also a redirect or a 404", async () => {
  const worker = load("app-sw");
  await worker.run("install");
  for (const status of [200, 302, 404, 500, 501, 505]) {
    const live = new Response(null, { status });
    worker.fetch.mockResolvedValueOnce(live);
    await expect(open(worker)).resolves.toBe(live);
  }
});

/** A worker whose install has stored everything. */
async function installed() {
  const worker = load("app-sw");
  await worker.run("install");
  return worker;
}

test.each([502, 503, 504])("a %i gets the built-in page, with the headers of the live one", async (status) => {
  const worker = await installed();
  worker.fetch.mockResolvedValueOnce(new Response("proxy", { status }));
  const response = await open(worker);
  expect(await response.text()).toBe(BUILT_IN);
  expect(Object.fromEntries(response.headers)).toEqual({
    "content-type": "text/html; charset=utf-8",
    "cross-origin-opener-policy": "same-origin",
    "referrer-policy": "same-origin",
    "x-content-type-options": "nosniff",
    "x-frame-options": "DENY",
    "content-security-policy": POLICY["Content-Security-Policy"],
  });
});

test("the note without a stored page carries the policy too", async () => {
  const worker = load("app-sw");
  worker.fetch.mockRejectedValueOnce(new TypeError("Failed to fetch"));
  const response = await open(worker);
  expect(response.headers.get("content-security-policy")).toBe(POLICY["Content-Security-Policy"]);
});

test("in another language: its page is marked as stored, and the note is in it", async () => {
  const page = SHELL.replace('lang="en"', 'lang="de"');
  const worker = load("app-sw", undefined, [], { shell: page, language: "de", texts: { failed: "Geht nicht.", again: "Nochmals", old_app: "Alt" } });
  worker.fetch.mockRejectedValue(new TypeError("Failed to fetch"));
  const note = await (await open(worker)).text();
  expect(note).toContain('<html lang="de">');
  for (const text of ["Geht nicht.", ">Nochmals<", ">Alt<"]) expect(note).toContain(text);
  await worker.run("install");
  expect(await (await open(worker)).text()).toBe(page.replace('<html lang="de">', '<html lang="de" data-stored>'));
});

test("without a network: the built-in page", async () => {
  const worker = await installed();
  worker.fetch.mockRejectedValueOnce(new TypeError("Failed to fetch"));
  expect(await (await open(worker, "/app/")).text()).toBe(BUILT_IN);
});

test("a silent server: the built-in page after 3 seconds, not before", async () => {
  const worker = await installed();
  worker.fetch.mockReturnValueOnce(new Promise(() => {}));
  const answer = vi.fn<(response: Response) => void>();
  void open(worker).then(answer);
  await vi.advanceTimersByTimeAsync(2999);
  expect(answer).not.toHaveBeenCalled();
  await vi.advanceTimersByTimeAsync(1);
  expect(await answer.mock.calls[0]![0].text()).toBe(BUILT_IN);
});

const GONE: [string, (store: Map<string, Set<string>>) => void][] = [
  ["the cache", (store) => void store.clear()],
  ["one file", (store) => void store.get(MINE)!.delete(ASSETS[1]!)],
];

test.each(GONE)("with %s gone, what the server says is passed on", async (_, lose) => {
  const worker = await installed();
  lose(worker.store);
  const proxy = new Response("proxy", { status: 502 });
  worker.fetch.mockResolvedValueOnce(proxy);
  await expect(open(worker)).resolves.toBe(proxy);

  let answerLate!: (response: Response) => void;
  worker.fetch.mockReturnValueOnce(new Promise((resolve) => (answerLate = resolve)));
  const answer = vi.fn<(response: Response) => void>();
  void open(worker).then(answer);
  await vi.advanceTimersByTimeAsync(10_000);
  expect(answer).not.toHaveBeenCalled();
  const live = new Response("at last", { status: 500 });
  answerLate(live);
  await vi.advanceTimersByTimeAsync(0);
  expect(answer).toHaveBeenCalledWith(live);
});

test.each([0, 5000])("with nothing stored and no network after %i ms: a note with a way to try again", async (after) => {
  const worker = load("app-sw");
  worker.fetch.mockReturnValueOnce(new Promise((_, reject) => setTimeout(() => reject(new TypeError("offline")), after)));
  const answer = open(worker);
  await vi.advanceTimersByTimeAsync(after);
  const note = await (await answer).text();
  expect(note).toContain("Slopelog couldn't load");
  expect(note).toContain('<a href=""');
});

test("files gone are stored again once the server has this build, and not from another build's page", async () => {
  const worker = await installed();
  for (const live of [new Response("<script src='index-old.js'>"), new Response(SHELL, { status: 404 })]) {
    worker.store.clear();
    worker.fetch.mockResolvedValueOnce(live);
    await open(worker);
    await worker.settled();
    expect(worker.store.size).toBe(0);
  }
  worker.fetch.mockResolvedValueOnce(new Response(SHELL));
  // The page still reads its answer
  expect(await (await open(worker)).text()).toBe(SHELL);
  await worker.settled();
  expect(worker.store.get(MINE)).toEqual(new Set(ASSETS));
});

test("a stored file comes from the cache, one that is gone from it from the network", async () => {
  const worker = load("app-sw");
  await worker.run("install");
  expect(await (await worker.get(ASSETS[1]!)!).text()).toBe(`cached ${ASSETS[1]}`);
  worker.store.clear();
  expect(await (await worker.get(ASSETS[1]!)!).text()).toBe("live");
});

test("it never answers for the API, tiles, other pages or writes", () => {
  const worker = load("app-sw");
  for (const path of ["/api/v1/me", "/api/v1/days", "/static/css/design-tokens.css", "https://tiles.invalid/1/1/1.png"]) {
    expect(worker.get(path)).toBeUndefined();
  }
  expect(worker.get(`https://tiles.invalid${ENTRY}`)).toBeUndefined();
  expect(worker.get(ENTRY, { method: "POST" })).toBeUndefined();
  for (const path of ["/accounts/login/?next=/app/", "/home/", "/api/v1/me"]) {
    expect(worker.get(path, { mode: "navigate" })).toBeUndefined();
  }
  expect(worker.get("/app/", { mode: "navigate", method: "POST" })).toBeUndefined();
});

test("a page of the same build lets it take over, one of another build is told so", () => {
  const worker = load("app-sw");
  expect(worker.tell({ entry: "/static/app/assets/index-old.js" })).toHaveBeenCalledWith({ mine: false });
  expect(worker.tell({})).toHaveBeenCalledWith({ mine: false });
  expect(worker.self.skipWaiting).not.toHaveBeenCalled();
  expect(worker.tell({ entry: ENTRY })).toHaveBeenCalledWith({ mine: true });
  expect(worker.self.skipWaiting).toHaveBeenCalledTimes(1);
  worker.tell({ type: "activate" });
  expect(worker.self.skipWaiting).toHaveBeenCalledTimes(2);
});

const file = (name: string, size = 3) => new File([new Uint8Array(size)], name);
const signedIn = (id: number) => async () => Response.json({ id });
const waits = (worker: ReturnType<typeof load>) =>
  [...worker.shared.values()].map(({ headers }) => [headers.get("X-Name"), headers.get("X-Owner")]);
async function answered(worker: ReturnType<typeof load>, files: (File | string)[] | null) {
  const response = await worker.post(files)!;
  expect(response.status).toBe(303);
  return response.headers.get("Location")!.replace(ORIGIN, "");
}

test("shared files wait on the device for the signed-in user, and go to the import screen", async () => {
  const worker = load("app-sw");
  worker.fetch.mockImplementation(signedIn(7));
  await expect(answered(worker, [file("Zürich.gpx"), "text", file("b.fit")])).resolves.toBe("/app/import?shared=1");
  expect(waits(worker)).toEqual([["Z%C3%BCrich.gpx", "7"], ["b.fit", "7"]]);
  // Asked who is signed in, and nothing else: no file is sent
  expect(worker.fetch.mock.calls.map(([address]) => address)).toEqual(["/api/v1/me"]);
});

test("signed out: kept for whoever signs in, and straight to sign-in", async () => {
  const worker = load("app-sw");
  worker.fetch.mockResolvedValueOnce(new Response("", { status: 401 }));
  await expect(answered(worker, [file("a.gpx")])).resolves.toBe(
    "/accounts/login/?next=%2Fapp%2Fimport%3Fshared%3D1",
  );
  expect(waits(worker)).toEqual([["a.gpx", ""]]);
});

test.each([
  ["no network", () => Promise.reject(new TypeError("offline"))],
  ["a server error", async () => new Response("", { status: 503 })],
])("%s: kept without an owner, and to the import screen", async (_, answer) => {
  const worker = load("app-sw");
  worker.fetch.mockImplementationOnce(answer);
  await expect(answered(worker, [file("a.gpx")])).resolves.toBe("/app/import?shared=1");
  expect(waits(worker)).toEqual([["a.gpx", ""]]);
});

test("a user without the client: nothing is kept", async () => {
  const worker = load("app-sw");
  worker.fetch.mockResolvedValueOnce(new Response("", { status: 404 }));
  await expect(answered(worker, [file("a.gpx")])).resolves.toBe("/app/");
  expect(worker.shared.size).toBe(0);
});

test.each([
  ["a body that can't be read", null],
  ["no file", ["text"]],
])("%s: a page that says so", async (_, files) => {
  const worker = load("app-sw");
  worker.fetch.mockImplementation(signedIn(1));
  await expect(answered(worker, files)).resolves.toBe("/app/import?shared=0");
});

test("at most 20 files wait, also over several posts; the rest is counted", async () => {
  const worker = load("app-sw");
  worker.fetch.mockImplementation(signedIn(1));
  const files = Array.from({ length: 21 }, (_, index) => file(`${index}.gpx`));
  await expect(answered(worker, files)).resolves.toBe("/app/import?shared=1&left=1");
  await expect(answered(worker, [file("more.gpx"), file("still.gpx")])).resolves.toBe("/app/import?shared=1&left=2");
  expect(worker.shared.size).toBe(20);
});

test("posts at the same time find the room one after the other", async () => {
  const worker = load("app-sw");
  worker.fetch.mockImplementation(signedIn(1));
  const files = Array.from({ length: 20 }, (_, index) => file(`${index}.gpx`));
  const places = await Promise.all(Array.from({ length: 5 }, () => answered(worker, files)));
  expect(worker.shared.size).toBe(20);
  expect(places.filter((place) => place.endsWith("&left=20"))).toHaveLength(4);
});

test("a long name is cut and keeps its ending", async () => {
  const worker = load("app-sw");
  worker.fetch.mockImplementation(signedIn(1));
  await answered(worker, [file(`${"🎿".repeat(20_000)}.fit`)]);
  const [name] = waits(worker)[0]!;
  const letters = Array.from(decodeURIComponent(name!));
  expect(letters.length).toBe(113);
  expect(letters.slice(-4).join("")).toBe(".fit");
});

test("at most 100 MB wait", async () => {
  const worker = load("app-sw");
  worker.fetch.mockImplementation(signedIn(1));
  const size = 40 * 1024 * 1024;
  const location = await answered(worker, [file("a.gpx", size), file("b.gpx", size), file("c.gpx", size), file("d.gpx")]);
  expect(location).toBe("/app/import?shared=1&left=1");
  expect(waits(worker).map(([name]) => name)).toEqual(["a.gpx", "b.gpx", "d.gpx"]);
});

test("another user's files and those of a day ago go", async () => {
  const worker = load("app-sw");
  const day = 24 * 3600 * 1000;
  for (const [name, owner, age] of [["theirs", "2", 0], ["old", "1", day], ["nobodys", "", 0], ["mine", "1", day - 1000]] as const) {
    const headers = { "X-Name": name, "X-Owner": owner, "X-Time": String(Date.now() - age), "X-Size": "3" };
    worker.shared.set(name, new Response("abc", { headers }));
  }
  worker.fetch.mockImplementation(signedIn(1));
  await answered(worker, [file("new.gpx")]);
  expect(waits(worker).map(([name]) => name)).toEqual(["nobodys", "mine", "new.gpx"]);
});

test("no other post is answered", () => {
  const worker = load("app-sw");
  for (const path of ["/app/", "/app/share/", "/app/import", "/api/v1/imports/files", "https://tiles.invalid/app/share"]) {
    expect(worker.post([file("a.gpx")], path)).toBeUndefined();
  }
});
