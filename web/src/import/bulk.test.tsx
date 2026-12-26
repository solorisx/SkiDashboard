import { Blob as NodeBlob, File as NodeFile } from "node:buffer";

import { QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { createMemoryRouter, RouterProvider } from "react-router";
import { afterEach, beforeEach, expect, test, vi } from "vitest";

import { navigation, session } from "../api/client";
import type { ImportRow } from "../api/imports";
import { createQueryClient } from "../app/queryClient";
import { reset as dropBulk, translator, tryAgain } from "./bulk";
import { forgetVisit } from "./firstRun";
import { importRow, imports, sent, strava as noStrava } from "./fixtures";
import { ImportPage } from "./ImportPage";
import { reset } from "./send";
import { strava, zip } from "./zipFixture";

// Real streams and a gap between files: longer than the default
vi.setConfig({ testTimeout: 40_000 });

const me = { id: 1, display_name: "Lea", theme: "light", time_zone: "Europe/Zurich", current_season: "2025-2026", flags: {} };

/** The fake server. */
let on = true;
let user = 1;
let files: ImportRow[] = [];
let posted: { fields: Record<string, string>; name: string; bytes: Uint8Array }[] = [];
let knownAsked: string[][] = [];
let requests: string[] = [];
let answer: (name: string, number: number) => Response | Promise<Response>;
let cancelled = 0;
let listHeld: Promise<void> | undefined;
let client = createQueryClient();
let online = true;
let hidden = false;
/** No request gets an answer. */
let silent = false;
let listFails = false;
/** Holds the answer of who is signed in. */
let meHeld: Promise<void> | undefined;

const error = (status: number, code: string, headers: Record<string, string> = {}) =>
  Response.json({ error: { code, message: code, fields: [] } }, { status, headers });

const accept = (_name: string, number: number) => Response.json(sent({ id: number }));

async function server(input: Request | string, options?: RequestInit) {
  const request = input instanceof Request ? input : new Request(new URL(input, window.location.origin), options);
  const { pathname } = new URL(request.url);
  requests.push(`${request.method} ${pathname}`);
  if (silent) throw new TypeError("Failed to fetch");
  if (pathname === "/api/v1/me") await meHeld;
  if (pathname === "/api/v1/imports") {
    await listHeld;
    if (listFails) throw new TypeError("Failed to fetch");
  }
  if (pathname === "/api/v1/me") return user ? Response.json({ ...me, id: user }) : error(401, "not_authenticated");
  if (pathname === "/api/v1/strava") return Response.json(noStrava({ connected: false, can_connect: false }));
  if (pathname === "/api/v1/days") return Response.json({ items: [{}], count: 1 });
  if (pathname === "/api/v1/imports/known") {
    if (!user) return error(401, "not_authenticated");
    const ids = ((await request.json()) as { strava_activities: string[] }).strava_activities;
    knownAsked.push(ids);
    const have = new Set(posted.map((post) => post.fields.strava_activity));
    return Response.json({ imported: ids.filter((id) => have.has(id)), deleted: [] });
  }
  if (pathname === "/api/v1/imports/cancel") {
    cancelled += 1;
    files = [];
    return Response.json({ cancelled: 2 });
  }
  if (pathname === "/api/v1/imports/files") {
    if (!user) return error(401, "not_authenticated");
    const form = await request.formData();
    const file = form.get("file") as File;
    const fields = Object.fromEntries([...form].filter(([, value]) => typeof value === "string")) as Record<string, string>;
    const response = await answer(file.name, posted.length + 1);
    if (response.ok) posted.push({ fields, name: file.name, bytes: new Uint8Array(await file.arrayBuffer()) });
    return response;
  }
  if (!user) return error(401, "not_authenticated");
  return Response.json({ ...imports(files), bulk: on });
}

const NodeFormData = (await new Response("a=1", { headers: { "Content-Type": "application/x-www-form-urlencoded" } }).formData()).constructor;

beforeEach(() => {
  // Times of the upload limit are told in the device's zone
  vi.stubEnv("TZ", "Europe/Zurich");
  vi.stubGlobal("File", NodeFile);
  vi.stubGlobal("Blob", NodeBlob);
  vi.stubGlobal("FormData", NodeFormData);
  vi.spyOn(document, "visibilityState", "get").mockImplementation(() => (hidden ? "hidden" : "visible"));
  vi.spyOn(window.navigator, "onLine", "get").mockImplementation(() => online);
  vi.useFakeTimers();
  vi.setSystemTime(new Date("2026-03-20T12:00:00Z"));
  on = true;
  user = 1;
  files = [];
  posted = [];
  knownAsked = [];
  requests = [];
  cancelled = 0;
  listHeld = undefined;
  answer = accept;
  online = true;
  hidden = false;
  silent = false;
  listFails = false;
  meHeld = undefined;
  document.cookie = "csrftoken=first";
  client = createQueryClient();
  vi.stubGlobal("fetch", server);
});
afterEach(() => {
  cleanup();
  reset();
  dropBulk();
  forgetVisit();
  client.clear();
  vi.useRealTimers();
  vi.unstubAllEnvs();
  vi.doUnmock("./archive.js");
  vi.doUnmock("./queue.js");
});

const pass = (ms = 300) => act(() => vi.advanceTimersByTimeAsync(ms));
const until = (check: () => void) =>
  vi.waitFor(async () => { await pass(); check(); }, { timeout: 15_000, interval: 1 });
const text = () => document.querySelector("main")!.textContent!;
const see = (words: string) => until(() => expect(text()).toContain(words));
const button = (name: string) => screen.getByRole("button", { name });
const click = (name: string) => fireEvent.click(button(name));
const leaving = () => {
  const event = new Event("beforeunload", { cancelable: true });
  window.dispatchEvent(event);
  return event.defaultPrevented;
};

async function show() {
  const router = createMemoryRouter(
    [
      { path: "/import", element: <ImportPage /> },
      { path: "*", element: <p /> },
    ],
    { initialEntries: ["/import"] },
  );
  client.setQueryData(["me"], me);
  render(
    <QueryClientProvider client={client}>
      <RouterProvider router={router} />
    </QueryClientProvider>,
  );
  await until(() => expect(screen.queryByText("Loading…")).toBeNull());
}

const picker = () => document.querySelector<HTMLInputElement>("input[type=file]:not([webkitdirectory])")!;
const folderPicker = () => document.querySelector<HTMLInputElement>("input[webkitdirectory]")!;
const pick = (...chosen: unknown[]) => fireEvent.change(picker(), { target: { files: chosen } });
const zipFile = (content: Uint8Array = strava()) => new NodeFile([content], "export.zip");
const loose = (count: number) => Array.from({ length: count }, (_, index) => new NodeFile([`<gpx>${index}</gpx>`], `day ${index}.gpx`));

async function started(content?: Uint8Array) {
  await show();
  pick(zipFile(content));
  await until(() => expect(text()).toMatch(/ski days? found/));
  click("Start import");
}

test("off: nothing of this shows, and a ZIP is refused as before", async () => {
  on = false;
  await show();
  expect(text()).toContain("GPX or FIT, up to 20 at once");
  expect(text()).not.toContain("Strava export");
  expect(folderPicker()).toBeNull();
  pick(zipFile());
  await see("Unpack it first.");
  expect(document.querySelector("[data-bulk]")).toBeNull();
  expect(requests.filter((line) => line.includes("known"))).toEqual([]);
});

test("an export: what was found, what is left out, 40 sent, and a second run sends nothing", async () => {
  await show();
  expect(text()).toContain("GPX, FIT or a Strava export (ZIP)");
  expect(text()).toContain("it deletes your Strava account");
  pick(zipFile());
  await see("40 ski days found");
  expect(text()).toContain("Not imported: Run 3.");
  expect(text()).toContain("TCX, not supported yet: 1.");
  expect(text()).toContain("Private activities are included.");
  expect(text()).not.toContain("Runs and rides would be");
  expect(document.querySelector("details[open]")).toBeNull();
  expect(requests.filter((line) => line.startsWith("POST"))).toEqual([]);

  click("Start import");
  await see("Keep this page open.");
  expect(leaving()).toBe(true);
  await see("Sending finished.");
  expect(leaving()).toBe(false);
  expect(text()).toContain("Sent: 40. Already there: 0. Deleted before: 0. Failed to send: 0. Not sent: 0.");
  expect(posted).toHaveLength(40);
  expect(posted[0]!.fields).toEqual({ bulk: "true", strava_activity: "1039", title: "Day 1039", sport_type: "AlpineSki" });
  expect(Array.from(posted[0]!.bytes.slice(0, 2))).toEqual([0x1f, 0x8b]);
  expect(screen.queryByRole("button", { name: "Send the rest" })).toBeNull();

  pick(zipFile());
  await see("40 ski days found");
  click("Start import");
  await see("Sent: 0. Already there: 40.");
  expect(posted).toHaveLength(40);
});

test("a 5 MB GPX inside the ZIP arrives, gzipped below the limit of a request", async () => {
  const gpx = `<gpx>${"<trkpt lat='46.1' lon='7.2'/>".repeat(180_000)}</gpx>`;
  await started(strava({ days: 1, runs: 0, tcx: 0, gpx }));
  await see("Sent: 1.");
  expect(gpx.length).toBeGreaterThan(5_000_000);
  expect(posted[0]!.bytes.length).toBeLessThan(2_500_000);
});

test("no type is known: the others are open, and counting one finds the days", async () => {
  await show();
  pick(zipFile(strava({ days: 2, runs: 0, tcx: 0, type: "Langlauf <b>" })));
  await see("No ski days found. Choose below which types are ski days.");
  expect(document.querySelector("details[open]")).not.toBeNull();
  expect(screen.queryByRole("button", { name: "Start import" })).toBeNull();
  expect(document.querySelector("main b")).toBeNull();
  fireEvent.change(screen.getByRole("combobox"), { target: { value: "Snowboard" } });
  await see("2 ski days found");
  click("Start import");
  await see("Sent: 2.");
  expect(posted[0]!.fields.sport_type).toBe("Snowboard");
});

test("more than 20 files and a folder go this way, with the warning; 20 files don't", async () => {
  await show();
  pick(...loose(20));
  await until(() => expect(posted).toHaveLength(20));
  expect(document.querySelector("[data-bulk]")).toBeNull();
  expect(posted[0]!.fields).toEqual({});

  pick(...loose(21));
  await see("21 files to import");
  expect(text()).toContain("Runs and rides would be imported as ski days too.");

  const inFolder = new NodeFile(["<gpx/>"], "a.gpx");
  Object.defineProperty(inFolder, "webkitRelativePath", { value: "My days/a.gpx" });
  fireEvent.change(folderPicker(), { target: { files: [inFolder] } });
  await see("Chosen: the folder My days");
  await see("1 file to import");
});

test("a ZIP that isn't one, two at once, and one without ski files", async () => {
  await show();
  pick(new NodeFile(["nonsense".repeat(9)], "x.zip"));
  await see("This is not a ZIP file.");
  pick(zipFile(), zipFile());
  await see("Choose one ZIP on its own");
  pick(zipFile(zip([{ name: "photo.jpg", content: "x" }])));
  await see("No ski files found in this ZIP.");
  expect(screen.queryByRole("button", { name: "Start import" })).toBeNull();
});

test("stop ends after the file being sent, and the rest can be sent", async () => {
  let release!: () => void;
  answer = async (name, number) => {
    if (number === 2) await new Promise<void>((resolve) => (release = resolve));
    return accept(name, number);
  };
  await started();
  await see("1 of 40 sent");
  await until(() => expect(release).toBeDefined());
  click("Stop");
  await see("Stopping…");
  release();
  await see("Stopped.");
  expect(text()).toContain("Sent: 2. Already there: 0. Deleted before: 0. Failed to send: 0. Not sent: 38.");
  expect(leaving()).toBe(false);
  answer = accept;
  click("Send the rest");
  await see("Sending finished.");
  expect(posted).toHaveLength(40);
  expect(text()).toContain("Sent: 38. Already there: 2.");
});

test.each([
  ["hidden", () => (hidden = true), () => (hidden = false), "visibilitychange"],
  ["offline", () => (online = false), () => (online = true), "offline"],
])("%s: paused, and on again by itself", async (_, leave, back, event) => {
  await started(strava({ days: 3, runs: 0, tcx: 0 }));
  act(() => {
    leave();
    (event === "offline" ? window : document).dispatchEvent(new Event(event));
  });
  await see("Paused, ");
  const before = posted.length;
  await pass(60_000);
  expect(posted.length).toBe(before);
  act(() => {
    back();
    if (event === "offline") window.dispatchEvent(new Event("online"));
    else document.dispatchEvent(new Event(event));
  });
  await see("Sent: 3.");
});

test("a limit is waited out", async () => {
  answer = (name, number) => (requests.filter((line) => line.endsWith("/files")).length === 1 ? error(429, "rate_limited", { "Retry-After": "600" }) : accept(name, number));
  await started(strava({ days: 1, runs: 0, tcx: 0 }));
  await see("Upload limit reached, 0 of 1 sent. Goes on by itself at 13:1");
  await pass(600_000);
  await see("Sent: 1.");
  await see("You can leave this page.");
  expect(posted).toHaveLength(1);
});

test.each([
  ["a daily limit", () => error(429, "rate_limited", { "Retry-After": "50000" }), "Daily upload limit reached."],
  ["signed out", () => error(401, "not_authenticated"), "Please sign in again."],
  ["a new token", () => error(403, "csrf_failed"), "Please reload the page."],
  ["switched off", () => error(404, "not_found"), "The import is switched off."],
])("%s stops the sending at once", async (_, response, words) => {
  answer = response;
  await started();
  await see(words);
  expect(requests.filter((line) => line === "POST /api/v1/imports/files")).toHaveLength(1);
});

test("somebody else has signed in: nothing is asked or sent in their name", async () => {
  await show();
  pick(zipFile());
  await see("40 ski days found");
  user = 2;
  click("Start import");
  await see("Please sign in again.");
  expect(requests.filter((line) => line.startsWith("POST"))).toEqual([]);
});

test("the end of the session forgets the files and lets the page go", async () => {
  vi.spyOn(navigation, "assign").mockImplementation(() => {});
  let sending = false;
  answer = () => {
    sending = true;
    return new Promise<never>(() => {});
  };
  await started();
  await until(() => expect(sending).toBe(true));
  act(() => session.ended());
  expect(leaving()).toBe(false);
  await until(() => expect(document.querySelector("[data-bulk]")).toBeNull());
});

test("files that fail are listed by name, as text", async () => {
  answer = (name, number) => (number === 1 ? Response.json(sent({ result: "rejected", reason: "no_track", id: null })) : accept(name, number));
  await show();
  pick(...loose(20), new NodeFile(["<gpx/>"], "zz <i>.gpx"));
  await see("21 files to import");
  click("Start import");
  await see("zz <i>.gpx: No GPS track with times in it. Export the original file.");
  expect(document.querySelector("main i")).toBeNull();
});

test("a file the browser can't read any more is asked for again", async () => {
  await show();
  const content = strava({ days: 1, runs: 0, tcx: 0 });
  pick(zipFile(content));
  await see("1 ski day found");
  const read = vi.spyOn(NodeBlob.prototype, "arrayBuffer").mockRejectedValue(new Error("gone"));
  click("Start import");
  await see("The browser lost access to the files.");
  read.mockRestore();
  pick(zipFile(content));
  await see("Sent: 1.");
  expect(posted).toHaveLength(1);
});

test("one at a time and in an export never send at once", async () => {
  let release!: () => void;
  answer = async (name, number) => {
    await new Promise<void>((resolve) => (release = resolve));
    return accept(name, number);
  };
  await show();
  pick(zipFile());
  await see("40 ski days found");
  pick(new NodeFile(["<gpx/>"], "one.gpx"));
  await until(() => expect(release).toBeDefined());
  expect((button("Start import") as HTMLButtonElement).disabled).toBe(true);
  expect(text()).toContain("Starts once your other files are sent.");
  release();
  await until(() => expect((button("Start import") as HTMLButtonElement).disabled).toBe(false));

  click("Start import");
  await see("Keep this page open.");
  expect((button("Add more files") as HTMLButtonElement).disabled).toBe(true);
  const before = posted.length;
  pick(new NodeFile(["<gpx/>"], "two.gpx"));
  await see("That is another file.");
  expect(posted.length).toBe(before);
});

test("waiting files are cancelled after asking", async () => {
  files = [importRow({ id: 1, name: "a.gpx" }), importRow({ id: 2, name: "b.gpx" })];
  const confirm = vi.spyOn(window, "confirm").mockReturnValue(false);
  await show();
  expect(text()).toContain("Waiting: 2. Imported: 0.");
  click("Cancel waiting files");
  await pass();
  expect(cancelled).toBe(0);
  confirm.mockReturnValue(true);
  click("Cancel waiting files");
  await see("2 waiting files cancelled.");
  expect(cancelled).toBe(1);
});

test("the queue's requests are the API's, and a 401 is a redirect to it", async () => {
  const ask = translator(1);
  const options = { method: "POST", body: JSON.stringify({ strava_ids: ["5"] }), headers: { "Content-Type": "application/json" } };
  expect(await (await ask("/api/v1/imports/known", options)).json()).toEqual({ imported: [], deleted: [] });
  expect(knownAsked).toEqual([["5"]]);
  user = 0;
  expect((await ask("/api/v1/imports/known", options)).status).toBe(302);
});

test("signed out while sending: after the next sign-in it says how many days weren't sent", async () => {
  const away = vi.spyOn(navigation, "assign").mockImplementation(() => {});
  answer = (name, number) => {
    if (number < 3) return accept(name, number);
    user = 0;
    return error(401, "not_authenticated");
  };
  await started();
  await until(() => expect(away).toHaveBeenCalled());
  expect(leaving()).toBe(false);

  cleanup();
  client.clear();
  client = createQueryClient();
  user = 1;
  await show();
  await see("38 files weren't sent. Choose them again.");
});

test("an export chosen before the list is there waits for it", async () => {
  let release!: () => void;
  listHeld = new Promise<void>((resolve) => (release = resolve));
  client.setQueryData(["me"], me);
  render(
    <QueryClientProvider client={client}>
      <RouterProvider router={createMemoryRouter([{ path: "*", element: <ImportPage /> }])} />
    </QueryClientProvider>,
  );
  await pass();
  pick(...loose(30));
  await pass();
  expect(posted).toHaveLength(0);
  release();
  await see("30 files to import");
  expect(posted).toHaveLength(0);
});

test("somebody else in the app: what was chosen is gone, also for the first person", async () => {
  await show();
  pick(zipFile());
  await see("40 ski days found");
  act(() => void client.setQueryData(["me"], { ...me, id: 2 }));
  await pass();
  act(() => void client.setQueryData(["me"], me));
  await pass();
  expect(document.querySelector("[data-bulk]")).toBeNull();
  expect(text()).not.toContain("Chosen: export.zip");
});

test("files of the export that its activities.csv doesn't list are counted", async () => {
  await show();
  const csv = "Activity ID,Activity Date,Activity Name,Activity Type,Filename\n1,d,n,Alpine Ski,activities/1.gpx";
  pick(
    zipFile(
      zip([
        { name: "activities.csv", content: csv },
        { name: "activities/1.gpx", content: "<gpx/>" },
        { name: "activities/2.gpx", content: "<gpx/>" },
      ]),
    ),
  );
  await see("1 ski day found");
  expect(text()).toContain("Not in activities.csv, not imported: 1.");
});

test("no start while the types are counted again", async () => {
  await show();
  pick(zipFile());
  await see("40 ski days found");
  const read = NodeBlob.prototype.arrayBuffer;
  let release!: () => void;
  const held = new Promise<void>((resolve) => (release = resolve));
  vi.spyOn(NodeBlob.prototype, "arrayBuffer").mockImplementation(async function (this: InstanceType<typeof NodeBlob>) {
    await held;
    return read.call(this);
  });
  fireEvent.change(screen.getByRole("combobox"), { target: { value: "Snowboard" } });
  expect((button("Start import") as HTMLButtonElement).disabled).toBe(true);
  release();
  await see("43 ski days found");
  expect((button("Start import") as HTMLButtonElement).disabled).toBe(false);
});

test("only files that can't work are left: they aren't offered again", async () => {
  answer = () => error(413, "too_large");
  await started(strava({ days: 1, runs: 0, tcx: 0 }));
  await see("Sending finished.");
  expect(text()).toContain("Not sent: 1.");
  expect(screen.queryByRole("button", { name: "Send the rest" })).toBeNull();
});

const NOT_LOADED = "The import couldn't be loaded. Your files are fine.";

/** The import of this part of the app fails, until `vi.doUnmock`. */
const unloadable = (part: string) =>
  vi.doMock(part, () => {
    throw new TypeError("Failed to fetch dynamically imported module");
  });

const reloads = () => vi.spyOn(navigation, "assign").mockImplementation(() => {});

test.each(["./archive.js", "./queue.js"])("%s does not load: the files are not blamed, and no reload", async (part) => {
  const reload = reloads();
  unloadable(part);
  await show();
  pick(zipFile());
  await see(NOT_LOADED);
  await pass(5_000);
  expect(text()).not.toContain("cannot be read");
  expect(screen.queryByRole("button", { name: "Start import" })).toBeNull();
  expect(reload).not.toHaveBeenCalled();
});

test("Try again reads the same files, without choosing", async () => {
  const reload = reloads();
  unloadable("./queue.js");
  await show();
  pick(zipFile());
  await see(NOT_LOADED);
  vi.doUnmock("./queue.js");
  click("Try again");
  await see("40 ski days found");
  expect(text()).toContain("Chosen: export.zip");
  expect(text()).not.toContain(NOT_LOADED);
  expect(reload).not.toHaveBeenCalled();
});

test.each([
  ["the server answers: reload", false, 1],
  ["no answer: the text stays", true, 0],
])("it fails again and %s", async (_, noAnswer, count) => {
  const reload = reloads();
  unloadable("./archive.js");
  await show();
  pick(zipFile());
  await see(NOT_LOADED);
  silent = noAnswer;
  requests = [];
  click("Try again");
  await until(() => expect(requests).toContain("GET /api/v1/me"));
  await pass(5_000);
  expect(reload).toHaveBeenCalledTimes(count);
  expect(text()).toContain(NOT_LOADED);
  expect(button("Try again")).toBeDefined();
});

test.each([
  ["another choice", () => pick(new NodeFile(["<gpx/>"], "one.gpx"))],
  ["somebody else", () => act(() => void client.setQueryData(["me"], { ...me, id: 2 }))],
  ["the end of the session", () => act(() => session.ended())],
])("%s drops the files kept for Try again", async (_, leave) => {
  reloads();
  unloadable("./archive.js");
  await show();
  pick(zipFile());
  await see(NOT_LOADED);
  vi.doUnmock("./archive.js");
  leave();
  await pass();
  expect(text()).not.toContain(NOT_LOADED);
  expect(screen.queryByRole("button", { name: "Try again" })).toBeNull();
  // Nothing is left that a later retry could read. Without the screen, whose own check would drop it then
  cleanup();
  act(() => tryAgain());
  await pass();
  client = createQueryClient();
  user = 1;
  await show();
  await pass();
  expect(document.querySelector("[data-bulk]")).toBeNull();
});

test("the list can't be asked for: an export is not told to be unpacked, plain files go one by one", async () => {
  listFails = true;
  await show();
  pick(zipFile());
  await see(NOT_LOADED);
  expect(text()).not.toContain("Unpack it first.");
  expect(posted).toHaveLength(0);
  pick(...loose(21));
  await until(() => expect(posted.length).toBeGreaterThan(0));
  expect(text()).not.toContain(NOT_LOADED);
});

test("another choice while Try again loads: the export is left, and no reload", async () => {
  const reload = reloads();
  unloadable("./archive.js");
  await show();
  pick(zipFile());
  await see(NOT_LOADED);
  let fail!: () => void;
  vi.doMock("./archive.js", () => new Promise((_, reject) => (fail = () => reject(new TypeError("Failed to fetch")))));
  click("Try again");
  await until(() => expect(fail).toBeDefined());
  pick(new NodeFile(["<gpx/>"], "one.gpx"));
  await until(() => expect(posted).toHaveLength(1));
  fail();
  await pass(5_000);
  expect(text()).not.toContain(NOT_LOADED);
  expect(screen.queryByRole("button", { name: "Try again" })).toBeNull();
  expect(reload).not.toHaveBeenCalled();
});

test("an export chosen while the server is asked before a reload: no reload", async () => {
  const reload = reloads();
  unloadable("./archive.js");
  await show();
  pick(zipFile());
  await see(NOT_LOADED);
  let release!: () => void;
  meHeld = new Promise<void>((resolve) => (release = resolve));
  requests = [];
  click("Try again");
  await until(() => expect(requests).toContain("GET /api/v1/me"));
  vi.doUnmock("./archive.js");
  pick(zipFile());
  await see("40 ski days found");
  release();
  await pass(5_000);
  expect(reload).not.toHaveBeenCalled();
});

test("the notice goes when the list is asked for again", async () => {
  listFails = true;
  await show();
  pick(zipFile());
  await see(NOT_LOADED);
  listFails = false;
  await until(() => click("Try again"));
  await see("Strava export");
  expect(text()).not.toContain(NOT_LOADED);
});

test("no notice over a plain file chosen while the list was asked for", async () => {
  let release!: () => void;
  listHeld = new Promise<void>((resolve) => (release = resolve));
  client.setQueryData(["me"], me);
  render(
    <QueryClientProvider client={client}>
      <RouterProvider router={createMemoryRouter([{ path: "*", element: <ImportPage /> }])} />
    </QueryClientProvider>,
  );
  await pass();
  pick(zipFile());
  pick(new NodeFile(["<gpx/>"], "one.gpx"));
  await until(() => expect(posted).toHaveLength(1));
  listFails = true;
  release();
  await pass(30_000);
  expect(screen.queryByRole("button", { name: "Try again" })).not.toBeNull();
  expect(text()).not.toContain(NOT_LOADED);
});
