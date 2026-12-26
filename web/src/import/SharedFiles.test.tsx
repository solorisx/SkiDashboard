import { Blob as NodeBlob, File as NodeFile } from "node:buffer";

import { QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { createMemoryRouter, RouterProvider } from "react-router";
import { afterEach, beforeEach, expect, test, vi } from "vitest";

import { api } from "../api/client";
import { createQueryClient } from "../app/queryClient";
import { t, tn } from "../messages/import";
import { claim } from "../offline/wipe";
import { imports, sent, strava } from "./fixtures";
import { ImportPage } from "./ImportPage";
import { reset as dropBulk } from "./bulk";
import { MAX_BYTES, reset } from "./send";
import { waiting } from "./shared";
import { strava as stravaZip } from "./zipFixture";

const NOW = new Date("2026-03-20T12:00:00Z");
const me = { id: 1, display_name: "Lea", theme: "light", time_zone: "Europe/Zurich", current_season: "2025-2026", flags: {} };

/** The cache the worker fills, by address. */
let held = new Map<string, Response>();
let number = 0;
function share(name: string, content: BodyInit = "<gpx/>", owner = "1", time = Date.now()) {
  const headers = { "X-Name": encodeURIComponent(name), "X-Owner": owner, "X-Time": String(time) };
  // Each test its own addresses, as the worker's are
  held.set(`/app/shared/${++number}`, new Response(content, { headers }));
}
const address = (request: string | { url: string }) => (typeof request === "string" ? request : request.url);
/** As a cache answers, with Node's blobs: jsdom's `File` is stood in for by Node's below, which takes only those. */
async function match(request: { url: string }) {
  const kept = held.get(request.url);
  if (!kept) return undefined;
  const blob = new NodeBlob([await kept.clone().arrayBuffer()]);
  return { headers: kept.headers, blob: async () => blob, clone: () => ({ blob: async () => blob }) };
}
const cache = {
  keys: async () => [...held.keys()].map((url) => ({ url })),
  match,
  put: async (request: { url: string }, response: Response) => void held.set(request.url, response),
  delete: async (request: string | { url: string }) => held.delete(address(request)),
};
const names = () => [...held.values()].map((response) => decodeURIComponent(response.headers.get("X-Name")!));

let posted: string[] = [];
/** The bulk import. */
let bulk = false;
let answer: () => Response | Promise<Response>;

async function respond(input: Request | string, options?: RequestInit) {
  const request = input instanceof Request ? input : new Request(new URL(input, window.location.origin), options);
  const { pathname } = new URL(request.url);
  if (pathname === "/api/v1/me") return Response.json(me);
  if (pathname === "/api/v1/strava") return Response.json(strava({ connected: false, can_connect: false }));
  if (pathname === "/api/v1/days") return Response.json({ items: [{}], count: 1 });
  if (pathname === "/api/v1/imports/files") {
    posted.push(((await request.formData()).get("file") as File).name);
    return answer();
  }
  if (pathname === "/api/v1/imports/known") return Response.json({ imported: [], deleted: [] });
  return Response.json({ ...imports([]), bulk });
}

let shown = createQueryClient();

function show(path = "/import?shared=1") {
  const client = createQueryClient();
  const router = createMemoryRouter([{ path: "/import", element: <ImportPage /> }], { initialEntries: [path] });
  client.setQueryData(["me"], me);
  shown = client;
  render(
    <QueryClientProvider client={client}>
      <RouterProvider router={router} />
    </QueryClientProvider>,
  );
}

const pass = (ms = 50) => act(() => vi.advanceTimersByTimeAsync(ms));
const until = (check: () => void) =>
  vi.waitFor(async () => { await pass(300); check(); }, { timeout: 4000, interval: 1 });
const card = () => document.querySelector("[data-shared]");
const listed = () => [...document.querySelectorAll("[data-shared] li")].map((line) => line.textContent);
const button = (name: string) => screen.getByRole("button", { name });
const tap = async (name: string) => {
  fireEvent.click(button(name));
  await pass();
};
const opened = async (path?: string) => {
  show(path);
  await until(() => expect(document.querySelector("#help")).not.toBeNull());
  await pass();
};

// jsdom's files can't be read by Node's `Request`, which the client uses here: Node's own stand in for them
const NodeFormData = (await new Response("a=1", { headers: { "Content-Type": "application/x-www-form-urlencoded" } }).formData()).constructor;

beforeEach(() => {
  vi.stubGlobal("File", NodeFile);
  vi.stubGlobal("FormData", NodeFormData);
  vi.stubGlobal("caches", { has: async () => true, open: async () => cache, keys: async () => [], delete: async () => true });
  vi.stubGlobal("CompressionStream", undefined);
  vi.useFakeTimers();
  vi.setSystemTime(NOW);
  held = new Map();
  posted = [];
  bulk = false;
  answer = () => Response.json(sent({ id: posted.length }));
  api.use({ onRequest: () => undefined });
  vi.spyOn(globalThis, "fetch").mockImplementation((request, options) => respond(request as Request | string, options));
});
afterEach(() => {
  cleanup();
  reset();
  dropBulk();
  vi.doUnmock("./archive.js");
  localStorage.clear();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

test("shared files are named and wait: nothing is sent before the tap, then each, and nothing stays", async () => {
  share("Morning.gpx");
  share("Afternoon.fit");
  await opened();
  expect(card()!.querySelector("h2")!.textContent).toBe(tn("shared.title", 2, { count: "2" }));
  expect(card()!.textContent).toContain(t("shared.for", { name: "Lea" }));
  expect(listed()).toEqual(["Morning.gpx", "Afternoon.fit"]);
  await pass(60_000);
  expect(posted).toEqual([]);

  await tap(t("shared.import"));
  await until(() => expect(posted).toEqual(["Morning.gpx", "Afternoon.fit"]));
  await until(() => expect(held.size).toBe(0));
  expect(card()).toBeNull();
});

test("a file stays on the device until the server has answered about it", async () => {
  share("Morning.gpx");
  let give!: (response: Response) => void;
  answer = () => new Promise((resolve) => (give = resolve));
  await opened();
  await tap(t("shared.import"));
  await until(() => expect(posted).toHaveLength(1));
  expect(names()).toEqual(["Morning.gpx"]);
  give(Response.json(sent({ id: 1 })));
  await until(() => expect(held.size).toBe(0));
});

test.each([
  ["the connection is lost", () => Promise.reject(new TypeError("Failed to fetch"))],
  ["the server fails", () => new Response("", { status: 500 })],
  ["the server can't take it for now", () => Response.json(sent({ id: null, result: "rejected", reason: "busy" }))],
])("kept when %s", async (_, failing) => {
  share("Morning.gpx");
  answer = failing as () => Response;
  await opened();
  await tap(t("shared.import"));
  await until(() => expect(document.querySelector('[data-row="problem"]')).not.toBeNull());
  expect(names()).toEqual(["Morning.gpx"]);
});

test("files that can't be sent are named with why, and deleted", async () => {
  share("tracks.zip", "x");
  share("report.pdf", "x");
  share("empty.gpx", "");
  share("large.gpx", new Uint8Array(MAX_BYTES + 1));
  await opened();
  await tap(t("shared.import"));
  const rows = [...document.querySelectorAll("[data-row]")].map((row) => row.textContent).join();
  for (const text of ["import.zip", "import.wrongFile", "import.noTrack", "import.tooLarge"] as const) {
    expect(rows).toContain(t(text));
  }
  await until(() => expect(held.size).toBe(0));
  expect(posted).toEqual([]);
});

test("not imported: deleted, and nothing is sent", async () => {
  share("Morning.gpx");
  share("Afternoon.gpx");
  await opened();
  await tap(t("import.cancel"));
  await until(() => expect(held.size).toBe(0));
  expect(card()).toBeNull();
  expect(posted).toEqual([]);
});

test("another user's file and one of a day ago are deleted unseen", async () => {
  share("theirs.gpx", "<gpx/>", "2");
  share("old.gpx", "<gpx/>", "1", NOW.getTime() - 24 * 3_600_000);
  share("mine.gpx", "<gpx/>", "1", NOW.getTime() - 23 * 3_600_000);
  await opened();
  expect(listed()).toEqual(["mine.gpx"]);
  expect(names()).toEqual(["mine.gpx"]);
});

test("another user's sign-in deletes the files, without a visit of this screen", async () => {
  share("theirs.gpx", "<gpx/>", "1");
  await claim(2, false);
  expect(held.size).toBe(0);
});

test("a file shared while nobody was known is the first user's who is here, and nobody's after them", async () => {
  share("mine.gpx", "<gpx/>", "");
  expect(await waiting(1)).toHaveLength(1);
  expect(held.size).toBe(1);
  expect(await waiting(2)).toEqual([]);
  expect(held.size).toBe(0);
});

test("a name without an ending gets the one its content has", async () => {
  share("activity", new Uint8Array([14, 16, 0, 0, 0, 0, 0, 0, 46, 70, 73, 84]));
  share("123456", '<?xml version="1.0"?><gpx></gpx>');
  share("notes", "hello");
  share("Run 2.5 km.gpx");
  expect((await waiting(1)).map(({ file }) => file.name)).toEqual(["activity.fit", "123456.gpx", "notes", "Run 2.5 km.gpx"]);
});

test("a file that didn't arrive, and files that were too many, are said", async () => {
  await opened("/import?shared=0");
  expect(screen.getByRole("alert").textContent).toBe(t("shared.failed"));
  cleanup();
  await opened("/import?shared=1&left=3");
  expect(screen.getByRole("alert").textContent).toBe(tn("shared.left", 3, { count: "3" }));
});

test.each([
  ["Mozilla/5.0 (Linux; Android 15)", true, true],
  ["Mozilla/5.0 (Linux; Android 15)", false, false],
  ["Mozilla/5.0 (iPhone)", true, false],
])("the help names Share only in the installed app on Android: %s, installed %s", async (userAgent, standalone, said) => {
  vi.spyOn(navigator, "userAgent", "get").mockReturnValue(userAgent);
  vi.stubGlobal("matchMedia", () => ({ matches: standalone }));
  await opened("/import");
  expect(screen.queryByText(t("shared.help")) !== null).toBe(said);
});

test("a file shared while nobody was known says so, for good; one's own files don't", async () => {
  share("mine.gpx");
  await opened();
  expect(card()!.textContent).not.toContain(t("shared.unknown"));
  cleanup();
  share("whose.gpx", "<gpx/>", "");
  await opened();
  expect(card()!.textContent).toContain(t("shared.unknown"));
  expect(listed()).toEqual(["mine.gpx", `whose.gpx · ${t("shared.before")}`]);
  cleanup();
  // Bound by now, and still said
  await opened();
  expect(card()!.textContent).toContain(t("shared.unknown"));
});

test("straight after another user, a file without an owner goes with theirs", async () => {
  localStorage.setItem("slopelog-owner", "1");
  share("whose.gpx", "<gpx/>", "");
  await claim(2, false);
  expect(held.size).toBe(0);
});

test.each([null, "2"])("after %s, a file without an owner waits", async (before) => {
  if (before) localStorage.setItem("slopelog-owner", before);
  share("whose.gpx", "<gpx/>", "");
  await claim(2, false);
  expect(held.size).toBe(1);
});

test("what was found for one user is never shown to the next", async () => {
  share("Morning.gpx");
  await opened();
  expect(card()).not.toBeNull();
  // The next user's files are still being looked for
  vi.spyOn(cache, "keys").mockReturnValue(new Promise(() => {}));
  act(() => void shown.setQueryData(["me"], { ...me, id: 2 }));
  await pass();
  expect(card()).toBeNull();
});

test("a shared export goes the way of a chosen one: it is read, and nothing is sent before the start", async () => {
  bulk = true;
  share("export.zip", stravaZip());
  await opened();
  await tap(t("shared.import"));
  await until(() => expect(document.body.textContent).toContain(tn("bulk.found", 40, { count: "40" })));
  expect(posted).toEqual([]);
  expect(held.size).toBe(0);
  expect(card()).toBeNull();
});

test("a shared export stays on the device until the import has loaded", async () => {
  bulk = true;
  share("export.zip", stravaZip());
  vi.doMock("./archive.js", () => {
    throw new TypeError("Failed to fetch dynamically imported module");
  });
  await opened();
  await tap(t("shared.import"));
  await until(() => expect(document.body.textContent).toContain(t("bulk.trouble.not-loaded")));
  expect(held.size).toBe(1);
  vi.doUnmock("./archive.js");
  await tap(t("app.retry"));
  await until(() => expect(document.body.textContent).toContain(tn("bulk.found", 40, { count: "40" })));
  await until(() => expect(held.size).toBe(0));
});

test("a ZIP shared together with a file is refused, and the file is sent", async () => {
  bulk = true;
  share("export.zip", stravaZip());
  share("Morning.gpx");
  await opened();
  await tap(t("shared.import"));
  await until(() => expect(posted).toEqual(["Morning.gpx"]));
  await until(() => expect(held.size).toBe(0));
  expect(document.body.textContent).toContain(t("import.zip"));
});

test("while an export is sent, shared files wait below their own card", async () => {
  vi.stubGlobal("Blob", NodeBlob);
  bulk = true;
  answer = () => new Promise<Response>(() => {});
  share("Morning.gpx");
  await opened();
  const picker = document.querySelector<HTMLInputElement>("input[type=file]:not([webkitdirectory])")!;
  fireEvent.change(picker, { target: { files: [new NodeFile([stravaZip()], "export.zip")] } });
  await until(() => expect(document.body.textContent).toContain(tn("bulk.found", 40, { count: "40" })));
  // The question about what was shared comes before the export
  expect(card()!.compareDocumentPosition(document.querySelector("[data-bulk]")!)).toBe(Node.DOCUMENT_POSITION_FOLLOWING);
  await tap(t("bulk.start"));
  await until(() => expect(posted).toHaveLength(1));
  expect(button(t("shared.import"))).toHaveProperty("disabled", true);
  expect(held.size).toBe(1);
});
