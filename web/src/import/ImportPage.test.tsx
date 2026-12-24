import { File as NodeFile } from "node:buffer";

import { QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, createEvent, fireEvent, render, screen } from "@testing-library/react";
import { createMemoryRouter, MemoryRouter, RouterProvider } from "react-router";
import { afterEach, beforeEach, expect, test, vi } from "vitest";

import { api, navigation } from "../api/client";
import type { ImportRow, Sent } from "../api/imports";
import { MorePage } from "../app/MorePage";
import { createQueryClient } from "../app/queryClient";
import { t, tn } from "../messages/import";
import { day, importRow, imports, sent, strava } from "./fixtures";
import { forgetVisit } from "./firstRun";
import { ImportPage } from "./ImportPage";
import { MAX_BYTES, reset } from "./send";

const NOW = new Date("2026-03-20T12:00:00Z");
const me = { id: 1, display_name: "Lea", theme: "light", time_zone: "Europe/Zurich", current_season: "2025-2026", flags: {} };

/** The fake server. */
let user = 1;
let files: ImportRow[] = [];
let listAsked = 0;
let removed: number[] = [];
/** The CSRF token each file came with. */
let tokens: string[] = [];
/** A `/me` that doesn't answer as usual. */
let me1: () => Promise<Response> | undefined;
let posted: { name: string; bytes: Uint8Array }[] = [];
let answer: (name: string, number: number) => Response | Promise<Response>;
let remove: () => Response;
let client = createQueryClient();

const json = (body: Sent) => Response.json(body);
const error = (status: number, code: string, headers: Record<string, string> = {}) =>
  Response.json({ error: { code, message: code, fields: [] } }, { status, headers });

/** Takes each file, and lists it as pending. */
function queue(name: string, number: number) {
  files = [importRow({ id: number, name }), ...files.filter((file) => file.name !== name)];
  return json(sent({ id: number }));
}

/** As `fetch`: a request that is given up fails. */
const server = (request: Request) =>
  Promise.race([
    respond(request),
    new Promise<never>((_resolve, reject) => request.signal.addEventListener("abort", () => reject(request.signal.reason))),
  ]);

async function respond(request: Request) {
  const { pathname } = new URL(request.url);
  if (pathname === "/api/v1/me") {
    return me1() ?? (user ? Response.json({ ...me, id: user }) : error(401, "not_authenticated"));
  }
  // No Strava app and no link: no card (see StravaCard.test.tsx)
  if (pathname === "/api/v1/strava") return Response.json(strava({ connected: false, can_connect: false }));
  // An account with days: nothing opens by itself (see firstRun.test.tsx)
  if (pathname === "/api/v1/days") return Response.json({ items: [{}], count: 1 });
  if (pathname === "/api/v1/imports/files") {
    const file = (await request.formData()).get("file") as File;
    posted.push({ name: file.name, bytes: new Uint8Array(await file.arrayBuffer()) });
    tokens.push(request.headers.get("X-CSRFToken")!);
    return answer(file.name, posted.length);
  }
  if (request.method === "DELETE") {
    const response = remove();
    if (response.ok) {
      removed.push(Number(pathname.split("/").pop()));
      files = files.filter((file) => file.id !== removed.at(-1));
    }
    return response;
  }
  listAsked += 1;
  return Response.json(imports(files));
}

function show() {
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
  return router;
}

const file = (name: string, content = "<gpx/>", modified = 1) => new File([content], name, { lastModified: modified });
const input = () => document.querySelector<HTMLInputElement>("input[type=file]")!;
const pick = (...chosen: File[]) => fireEvent.change(input(), { target: { files: chosen } });
/** Lets requests and timers run. */
const pass = (ms = 50) => act(() => vi.advanceTimersByTimeAsync(ms));
const until = (check: () => void) => vi.waitFor(async () => { await pass(); check(); });
/** The next request of the watcher, and what follows its answer. */
const poll = async () => {
  await pass(5000);
  await pass();
};
const rows = () => [...document.querySelectorAll("[data-row]")].map((row) => row.textContent!);
const states = () => [...document.querySelectorAll("[data-row]")].map((row) => row.getAttribute("data-row"));
const news = () => document.querySelector("[data-news]")!.textContent;
const button = (name: string) => screen.getByRole("button", { name });
const drag = (type: "dragOver" | "drop", target: Element | Window, ...dropped: File[]) => {
  const event = createEvent[type](target);
  Object.defineProperty(event, "dataTransfer", { value: { types: ["Files"], files: dropped, dropEffect: "" } });
  fireEvent(target, event);
  return event;
};
const leaving = () => {
  const event = new Event("beforeunload", { cancelable: true });
  window.dispatchEvent(event);
  return event.defaultPrevented;
};
const hide = (hidden: boolean) => {
  vi.spyOn(document, "visibilityState", "get").mockReturnValue(hidden ? "hidden" : "visible");
  act(() => void window.dispatchEvent(new Event("visibilitychange")));
};

// jsdom's files can't be read by Node's `Request`, which the client uses here: Node's own stand in for them
const NodeFormData = (await new Response("a=1", { headers: { "Content-Type": "application/x-www-form-urlencoded" } }).formData()).constructor;

beforeEach(() => {
  vi.stubGlobal("File", NodeFile);
  vi.stubGlobal("FormData", NodeFormData);
  vi.useFakeTimers();
  vi.setSystemTime(NOW);
  user = 1;
  files = [];
  posted = [];
  removed = [];
  listAsked = 0;
  tokens = [];
  me1 = () => undefined;
  sessionStorage.clear();
  document.cookie = "csrftoken=first";
  answer = queue;
  remove = () => new Response(null, { status: 204 });
  client = createQueryClient();
  vi.stubGlobal("fetch", server);
});
afterEach(async () => {
  cleanup();
  reset();
  forgetVisit();
  client.clear();
  hide(false);
  vi.useRealTimers();
});

test("empty: the choice of files and the help, closed, and nothing else", async () => {
  show();
  await until(() => expect(screen.queryByText(t("app.loading"))).toBeNull());
  expect(document.querySelector("h1")!.textContent).toBe("Import ski days");
  expect(button("Choose files")).toBeDefined();
  expect(document.querySelector("main")!.textContent).toContain("GPX or FIT, up to 20 at once");
  expect(screen.queryByText(t("import.files"))).toBeNull();
  const help = [...document.querySelectorAll("#help details")];
  expect(help.map((details) => details.querySelector("summary")!.textContent)).toEqual(["Garmin", "Apple Watch", "Polar", "Suunto", "COROS", "Strava"]);
  for (const details of help) {
    expect(details.hasAttribute("open")).toBe(false);
    const steps = [...details.querySelectorAll("li")];
    expect(steps.length).toBeGreaterThanOrEqual(2);
    expect(steps.length).toBeLessThanOrEqual(4);
    expect(steps.map((step) => step.textContent).join(" ")).toMatch(/GPX|FIT/);
  }
  expect(input().multiple).toBe(true);
  expect(input().hasAttribute("accept")).toBe(false);
});

test("a large GPX goes out as gzip under its own name, and a .gz as it is", async () => {
  show();
  const gpx = `<gpx>${"<trkpt lat='46.1' lon='7.2'/>".repeat(180_000)}</gpx>`;
  const already = new Uint8Array([0x1f, 0x8b, 8, 0, 1, 2, 3]);
  pick(file("Big day.gpx", gpx), new File([already], "other.fit.gz"));
  await until(() => expect(posted).toHaveLength(2));
  expect(gpx.length).toBeGreaterThan(5_000_000);
  expect(posted[0]!.name).toBe("Big day.gpx");
  expect(Array.from(posted[0]!.bytes.slice(0, 2))).toEqual([0x1f, 0x8b]);
  expect(posted[0]!.bytes.length).toBeLessThan(2_500_000);
  const unpacked = new Response(new Response(posted[0]!.bytes as BlobPart as BodyInit).body!.pipeThrough(new DecompressionStream("gzip")));
  expect(await unpacked.text()).toBe(gpx);
  expect([...posted[1]!.bytes]).toEqual([...already]);
});

test("a browser that can't compress sends the file as it is", async () => {
  vi.stubGlobal("CompressionStream", undefined);
  show();
  pick(file("day.gpx"));
  await until(() => expect(posted).toHaveLength(1));
  expect(new TextDecoder().decode(posted[0]!.bytes)).toBe("<gpx/>");
});

test("name, emptiness and size are checked before anything is sent", async () => {
  show();
  const large = file("large.gpx");
  Object.defineProperty(large, "size", { value: MAX_BYTES + 1 });
  pick(file("notes.txt"), file("export.ZIP"), file("empty.fit", ""), large);
  await pass();
  expect(posted).toHaveLength(0);
  expect(rows()[0]).toContain("notes.txtNot a GPX or FIT file. Export the day as one of them.");
  expect(rows()[1]).toContain("Not a GPX or FIT file. Unpack it first.");
  expect(rows()[2]).toContain("No GPS track with times in it. Export the original file.");
  expect(rows()[3]).toContain("Too large for one day.");
  expect(leaving()).toBe(false);
  fireEvent.click(button("Remove notes.txt"));
  expect(rows()).toHaveLength(3);
  expect(document.activeElement).toBe(screen.getByRole("heading", { name: t("import.files") }));
});

test("one file at a time, and the page warns until all are sent", async () => {
  let release!: () => void;
  const held = new Promise<void>((resolve) => (release = resolve));
  answer = async (name, number) => {
    if (number === 1) await held;
    return queue(name, number);
  };
  show();
  expect(leaving()).toBe(false);
  pick(file("a.gpx"), file("b.gpx"));
  await until(() => expect(posted).toHaveLength(1));
  expect(states()).toEqual(["sending", "waiting"]);
  expect(rows()[0]).toContain("Sending…");
  expect(rows()[1]).toContain("Waiting");
  expect(screen.queryByRole("button", { name: /Remove/ })).toBeNull();
  expect(leaving()).toBe(true);
  release();
  await until(() => expect(states()).toEqual(["pending", "pending"]));
  expect(posted.map((post) => post.name)).toEqual(["a.gpx", "b.gpx"]);
  expect(leaving()).toBe(false);
});

test("the same file chosen again while it waits is one file, and 20 is the most at once", async () => {
  answer = () => new Promise(() => {});
  show();
  pick(file("a.gpx"), file("a.gpx"));
  pick(file("a.gpx"));
  await pass();
  expect(rows()).toHaveLength(1);
  pick(...Array.from({ length: 22 }, (_, i) => file(`day-${i}.gpx`)));
  expect(rows()).toHaveLength(21);
  expect(document.querySelector("main")!.textContent).toContain(tn("import.leftOut", 2));
});

test("chosen again after it was analysed: one line, which leads to the day", async () => {
  show();
  pick(file("a.gpx"));
  await until(() => expect(states()).toEqual(["pending"]));
  files = [importRow({ id: 1, name: "a.gpx", state: "done", day: day(7) })];
  await poll();
  expect(states()).toEqual(["done"]);
  answer = () => json(sent({ result: "duplicate", reason: "known", id: 1, day_id: 7 }));
  pick(file("a.gpx"));
  await until(() => expect(states()).toEqual(["known"]));
  expect(rows()[0]).toContain("You already have this day");
  expect(screen.getByRole("link", { name: "a.gpx" }).getAttribute("href")).toBe("/days/7");
  expect(document.querySelector("[data-result]")).toBeNull();
});

test("pending, then done: the day, the result card and the screens that show days are told", async () => {
  show();
  const invalidate = vi.spyOn(client, "invalidateQueries");
  const invalidated = () => invalidate.mock.calls.map(([filters]) => filters!.queryKey![0]).filter((key) => key !== "imports");
  pick(file("a.gpx"), file("b.gpx"), file("c.gpx"));
  await until(() => expect(states()).toEqual(["pending", "pending", "pending"]));
  expect(rows()[0]).toContain("Being analysed…");
  expect(invalidated()).toEqual([]);
  files = [
    importRow({ id: 1, name: "a.gpx", state: "done", day: day(7, "2026-01-10", null) }),
    importRow({ id: 2, name: "b.gpx", state: "done", day: day(8, "2026-02-14") }),
    importRow({ id: 3, name: "c.gpx", state: "attached", day: day(8, "2026-02-14") }),
  ];
  await poll();
  expect(rows()[0]).toContain("Outside covered areas · 10 Jan 2026");
  expect(rows()[1]).toContain("Fictive Peak · 14 Feb 2026");
  expect(rows()[2]).toContain("You already have this day");
  expect(screen.getByRole("link", { name: "c.gpx" }).getAttribute("href")).toBe("/days/8");
  const card = document.querySelector("[data-result]")!;
  expect(card.textContent).toContain("2 days addedFictive Peak · 14 Feb 2026");
  expect(screen.getByRole("link", { name: "Open your newest day" }).getAttribute("href")).toBe("/days/8");
  expect(invalidated()).toEqual(["days", "areas", "passes"]);
  // Nothing left to ask for
  const asked = listAsked;
  await pass(20_000);
  expect(listAsked).toBe(asked);
});

test("no result card while a file is still in work", async () => {
  show();
  pick(file("a.gpx"), file("b.gpx"));
  await until(() => expect(states()).toEqual(["pending", "pending"]));
  files = [importRow({ id: 1, name: "a.gpx", state: "done", day: day(7) }), importRow({ id: 2, name: "b.gpx" })];
  await poll();
  expect(states()).toEqual(["done", "pending"]);
  expect(document.querySelector("[data-result]")).toBeNull();
});

const sent_at = (minutes: number) => new Date(NOW.getTime() - minutes * 60_000).toISOString();

test("what the server knows is shown after a reload, without a result card", async () => {
  files = [
    importRow({ id: 1, name: "format.gpx", state: "failed", reason: "wrong_format", sent_at: sent_at(1) }),
    importRow({ id: 2, name: "track.gpx", state: "failed", reason: "no_track", sent_at: sent_at(2) }),
    importRow({ id: 3, name: "height.gpx", state: "failed", reason: "no_elevation", sent_at: sent_at(3) }),
    importRow({ id: 4, name: "large.gpx", state: "failed", reason: "too_large", sent_at: sent_at(4) }),
    importRow({ id: 5, name: "full.gpx", state: "failed", reason: "storage_full", sent_at: sent_at(5) }),
    importRow({ id: 6, name: "lost.gpx", state: "failed", reason: "failed", sent_at: sent_at(6) }),
    importRow({ id: 7, name: "done.gpx", state: "done", day: day(7), sent_at: sent_at(7) }),
    importRow({ id: 8, name: "twice.gpx", state: "attached", day: day(8), sent_at: sent_at(8) }),
    importRow({ id: 9, name: "slow.gpx", sent_at: sent_at(11) }),
    importRow({ id: 10, name: "new.gpx", sent_at: sent_at(9) }),
  ];
  show();
  await until(() => expect(rows()).toHaveLength(10));
  const texts = Object.fromEntries(rows().map((row) => [row.split(".gpx")[0], row]));
  expect(texts.format).toContain("Not a GPX or FIT file.");
  expect(texts.track).toContain("No GPS track with times in it. Export the original file.");
  expect(texts.height).toContain("No altitude in it. Export the original file.");
  expect(texts.large).toContain("Too large for one day.");
  expect(texts.full).toContain("Your storage is full. Delete old days.");
  expect(texts.lost).toContain("Something went wrong on our side. Choose the file again.");
  expect(texts.done).toContain("Fictive Peak · 20 Mar 2026");
  expect(texts.twice).toContain("You already have this day");
  expect(texts.slow).toContain("Takes longer than usual. You can leave; the day still arrives.");
  expect(texts.new).toContain("Being analysed…");
  for (const name of ["format", "track", "height", "large", "full", "lost"]) expect(button(`Remove ${name}.gpx`)).toBeDefined();
  for (const name of ["slow", "new"]) expect(button(`Don't import ${name}.gpx`)).toBeDefined();
  expect(screen.queryByRole("button", { name: "Remove done.gpx" })).toBeNull();
  expect(document.querySelector("[data-result]")).toBeNull();
  expect(button("Add more files")).toBeDefined();
  // The first list is not news
  expect(news()).toBe("");
  fireEvent.click(button("Don't import slow.gpx"));
  await until(() => expect(rows()).toHaveLength(9));
  expect(removed).toEqual([9]);
  expect(document.activeElement).toBe(screen.getByRole("heading", { name: t("import.files") }));
});

test("a file being analysed this moment can't be removed, and is told so", async () => {
  files = [importRow()];
  remove = () => error(409, "busy");
  show();
  await until(() => expect(rows()).toHaveLength(1));
  fireEvent.click(button("Don't import day.gpx"));
  await until(() => expect(screen.getByRole("alert").textContent).toBe(t("import.removeBusy")));
  expect(rows()).toHaveLength(1);
});

test("a file removed elsewhere leaves the list", async () => {
  show();
  pick(file("a.gpx"));
  await until(() => expect(states()).toEqual(["pending"]));
  files = [];
  await poll();
  expect(rows()).toEqual([]);
});

test.each([
  ["rejected", () => json(sent({ result: "rejected", reason: "storage_full", id: null })), "Your storage is full. Delete old days.", "Remove"],
  ["413", () => new Response("Too large", { status: 413 }), "Too large for one day.", "Remove"],
  ["wrong_type", () => error(422, "wrong_type"), "Not a GPX or FIT file.", "Remove"],
  ["500", () => error(500, "server_error"), "Something went wrong on our side.", "Try again"],
  ["offline", () => Promise.reject(new TypeError("Failed to fetch")), "Not sent.", "Try again"],
] as const)("an answer of %s", async (_name, response, text, action) => {
  answer = response;
  show();
  pick(file("a.gpx"));
  await until(() => expect(states()).toEqual(["problem"]));
  expect(rows()[0]).toContain(text);
  expect(button(`${action} a.gpx`)).toBeDefined();
  expect(leaving()).toBe(action === "Try again");
});

test("a failed analysis can be sent again while the file is at hand", async () => {
  show();
  pick(file("a.gpx"));
  await until(() => expect(states()).toEqual(["pending"]));
  files = [importRow({ id: 1, name: "a.gpx", state: "failed", reason: "failed" })];
  await poll();
  expect(rows()[0]).toContain("Something went wrong on our side.");
  const retry = button("Try again a.gpx");
  retry.focus();
  fireEvent.click(retry);
  await until(() => expect(states()).toEqual(["pending"]));
  expect(posted).toHaveLength(2);
  // The button is gone; the row has the focus
  expect(document.activeElement).toBe(document.querySelector("[data-row]"));
});

test("offline in the middle: the rest is not tried, and goes out later", async () => {
  answer = (name, number) => (number === 2 ? Promise.reject(new TypeError("Failed to fetch")) : queue(name, number));
  show();
  pick(file("a.gpx"), file("b.gpx"), file("c.gpx"));
  await until(() => expect(states()).toEqual(["pending", "problem", "problem"]));
  await pass(1000);
  expect(posted).toHaveLength(2);
  expect(document.querySelector("[data-rest]")!.textContent).toContain("2 files weren't sent.");
  fireEvent.click(button("Send the rest"));
  await until(() => expect(states()).toEqual(["pending", "pending", "pending"]));
  expect(posted.map((post) => post.name)).toEqual(["a.gpx", "b.gpx", "b.gpx", "c.gpx"]);
});

test("after a 429 all unsent say when, and only they are sent", async () => {
  answer = (name, number) => (number === 2 ? error(429, "rate_limited", { "Retry-After": "7500" }) : queue(name, number));
  show();
  pick(file("a.gpx"), file("b.gpx"), file("c.gpx"));
  await until(() => expect(states()).toEqual(["pending", "held", "held"]));
  await pass(1000);
  expect(posted).toHaveLength(2);
  // 12:00 UTC and 2 h 5 min, in Zurich
  expect(rows()[1]).toContain("You can send more at 15:05.");
  expect(rows()[2]).toContain("You can send more at 15:05.");
  expect(news()!.match(/You can send more/g)).toHaveLength(2);
  expect(leaving()).toBe(true);
  fireEvent.click(button("Send the rest"));
  await until(() => expect(states()).toEqual(["pending", "pending", "pending"]));
  expect(posted.map((post) => post.name)).toEqual(["a.gpx", "b.gpx", "b.gpx", "c.gpx"]);
  expect(document.querySelector("[data-rest]")).toBeNull();
});

test("sending goes on after leaving the screen, and coming back shows it", async () => {
  let release!: () => void;
  const held = new Promise<void>((resolve) => (release = resolve));
  answer = async (name, number) => {
    await held;
    return queue(name, number);
  };
  const router = show();
  const invalidate = vi.spyOn(client, "invalidateQueries");
  pick(file("a.gpx"), file("b.gpx"));
  await until(() => expect(posted).toHaveLength(1));
  await act(() => router.navigate("/days"));
  expect(input()).toBeNull();
  await act(() => router.navigate("/import"));
  expect(states()).toEqual(["sending", "waiting"]);
  await act(() => router.navigate("/days"));
  release();
  await until(() => expect(posted).toHaveLength(2));
  files = files.map((row) => ({ ...row, state: "done" as const, day: day(row.id) }));
  await poll();
  // Followed while another screen shows
  expect(invalidate).toHaveBeenCalledWith({ queryKey: ["days"] });
});

test("asks every 5 seconds while something is pending, and not while the page is hidden", async () => {
  files = [importRow()];
  show();
  await until(() => expect(rows()).toHaveLength(1));
  let asked = listAsked;
  await pass(10_000);
  expect(listAsked - asked).toBe(2);
  hide(true);
  asked = listAsked;
  await pass(20_000);
  expect(listAsked).toBe(asked);
});

test("a change is read out once, not at every poll, and the focus stays", async () => {
  show();
  pick(file("a.gpx"), file("b.gpx"));
  await until(() => expect(states()).toEqual(["pending", "pending"]));
  const output = document.querySelector("[data-news]")!;
  const changes: string[] = [];
  new MutationObserver(() => changes.push(output.textContent!)).observe(output, { childList: true, characterData: true, subtree: true });
  const choose = button("Add more files");
  choose.focus();
  files = [importRow({ id: 1, name: "a.gpx", state: "done", day: day(7) }), importRow({ id: 2, name: "b.gpx" })];
  for (let i = 0; i < 4; i += 1) await poll();
  expect(changes).toEqual(["a.gpx: Fictive Peak · 20 Mar 2026"]);
  expect(document.activeElement).toBe(choose);
});

test("a row whose button gives way to a link keeps the focus", async () => {
  files = [importRow()];
  show();
  await until(() => expect(rows()).toHaveLength(1));
  button("Don't import day.gpx").focus();
  files = [importRow({ state: "done", day: day(7) })];
  await poll();
  expect(document.activeElement).toBe(document.querySelector("[data-row]"));
});

/** Holds up the reading of the chosen files. */
function gatedRead() {
  let release!: () => void;
  const held = new Promise<void>((resolve) => (release = resolve));
  const read = NodeFile.prototype.arrayBuffer;
  vi.spyOn(NodeFile.prototype, "arrayBuffer").mockImplementation(async function (this: InstanceType<typeof NodeFile>) {
    await held;
    return read.call(this);
  });
  return release;
}

const SWITCHED = "You signed in as someone else. Files that weren't sent are gone from this list.";

test.each(["while the file is packed", "after the account was asked"])(
  "somebody else signs in %s: nothing of the first user reaches them, and the page says why",
  async (when) => {
    const release = when === "while the file is packed" ? gatedRead() : undefined;
    if (!release) {
      // The server refuses the first user's token once the second has signed in
      answer = () => {
        user = 2;
        return error(403, "permission_denied");
      };
    }
    show();
    const reload = vi.spyOn(client, "resetQueries");
    pick(file("a.gpx"), file("b.gpx"));
    await pass();
    if (when === "while the file is packed") user = 2;
    release?.();
    await until(() => expect(screen.getByRole("alert").textContent).toBe(SWITCHED));
    await pass(10_000);
    expect(posted).toHaveLength(when === "while the file is packed" ? 0 : 1);
    expect(document.querySelector("main")!.textContent).not.toMatch(/a\.gpx|b\.gpx/);
    // The first user's screens are asked for again
    expect(reload).toHaveBeenCalled();
    expect(leaving()).toBe(false);
  },
);

test("a file goes out with the token from before the account was asked", async () => {
  me1 = () => {
    me1 = () => undefined;
    document.cookie = "csrftoken=second";
    return undefined;
  };
  show();
  pick(file("a.gpx"));
  await until(() => expect(posted).toHaveLength(1));
  expect(tokens).toEqual(["first"]);
});

test("the same user signed in again in between: the file is sent once more", async () => {
  answer = (name, number) => {
    if (number > 1) return queue(name, number);
    document.cookie = "csrftoken=second";
    return error(403, "permission_denied");
  };
  show();
  pick(file("a.gpx"));
  await until(() => expect(states()).toEqual(["pending"]));
  expect(tokens).toEqual(["first", "second"]);
});

test("refused twice: not sent, and no third try", async () => {
  answer = () => error(403, "permission_denied");
  show();
  pick(file("a.gpx"));
  await until(() => expect(states()).toEqual(["problem"]));
  expect(posted).toHaveLength(2);
});

test.each([
  ["the account", 30_000],
  ["the file", 180_000],
])("no answer about %s: given up after %i ms, and sending can go on", async (what, limit) => {
  let asked = false;
  const never = () => {
    asked = true;
    return new Promise<Response>(() => {});
  };
  if (what === "the account") me1 = never;
  else answer = never;
  show();
  pick(file("a.gpx"), file("b.gpx"));
  // Packing takes real time; the limit starts after it
  await until(() => expect(asked).toBe(true));
  await pass(limit - 1000);
  expect(states()).toEqual(["sending", "waiting"]);
  await pass(2000);
  expect(states()).toEqual(["problem", "problem"]);
  me1 = () => undefined;
  answer = queue;
  fireEvent.click(button("Send the rest"));
  await until(() => expect(states()).toEqual(["pending", "pending"]));
});

/** Everything the tab has kept, as one text. */
const stored = () => JSON.stringify(Object.entries(sessionStorage));

test("the session ends after one of three files: after sign-in the other two are counted, once", async () => {
  vi.spyOn(navigation, "assign").mockImplementation(() => {});
  answer = (name, number) => (number === 2 ? error(401, "not_authenticated") : queue(name, number));
  show();
  pick(file("a.gpx"), file("b.gpx"), file("c.gpx"));
  await until(() => expect(posted).toHaveLength(2));
  await pass();
  // A count, and nothing of the files
  expect(stored()).not.toContain("gpx");
  const again = async () => {
    cleanup();
    reset();
    client = createQueryClient();
    show();
    await until(() => expect(rows()).toHaveLength(1));
  };
  await again();
  expect(screen.getByRole("alert").textContent).toBe("2 files weren't sent. Choose them again.");
  await again();
  expect(screen.queryByRole("alert")).toBeNull();
});

test("signing out leaves no count behind", async () => {
  vi.spyOn(navigation, "assign").mockImplementation(() => {});
  answer = () => error(401, "not_authenticated");
  show();
  pick(file("a.gpx"));
  await until(() => expect(posted).toHaveLength(1));
  await pass();
  expect(sessionStorage.length).toBe(1);
  cleanup();
  render(<MorePage />, { wrapper: MemoryRouter });
  const signOut = screen.getByRole("link", { name: "Sign out" });
  // jsdom can't follow it
  signOut.addEventListener("click", (event) => event.preventDefault());
  fireEvent.click(signOut);
  expect(sessionStorage.length).toBe(0);
});

test("another screen learns first that the session ended: no warning, and the files are counted", async () => {
  const warned: boolean[] = [];
  vi.spyOn(navigation, "assign").mockImplementation(() => void warned.push(leaving()));
  answer = () => new Promise(() => {});
  show();
  pick(file("a.gpx"), file("b.gpx"));
  await until(() => expect(posted).toHaveLength(1));
  // As a tap on Days would
  user = 0;
  await act(() => api.GET("/api/v1/me").catch(() => {}));
  expect(warned).toEqual([false]);
  expect(Object.values(sessionStorage)).toEqual(["2"]);
});

test("what one user didn't send is not told to another", async () => {
  sessionStorage.setItem("import-unsent:2", "3");
  show();
  await pass();
  expect(screen.queryByRole("alert")).toBeNull();
});

test("two names of one file are one line, as the server has one", async () => {
  answer = (name, number) => {
    if (number === 1) return queue(name, number);
    return json(sent({ result: "duplicate", reason: "known", id: 1 }));
  };
  show();
  pick(file("a.gpx"), file("copy.gpx"));
  await until(() => expect(posted).toHaveLength(2));
  await pass();
  expect(states()).toEqual(["pending"]);
});

test("a stored file whose answer is lost shows from the list", async () => {
  answer = (name, number) => {
    queue(name, number);
    return Promise.reject(new TypeError("Failed to fetch"));
  };
  show();
  await pass();
  pick(file("a.gpx"));
  await until(() => expect(states()).toEqual(["problem", "pending"]));
});

test("a file that has become a day meanwhile can't be removed, and is told so", async () => {
  files = [importRow()];
  remove = () => error(409, "is_day");
  show();
  await until(() => expect(rows()).toHaveLength(1));
  fireEvent.click(button("Don't import day.gpx"));
  await until(() => expect(screen.getByRole("alert").textContent).toBe("This file has become a day already."));
});

test("the same answer to a second try is read out again", async () => {
  answer = () => error(500, "server_error");
  show();
  await pass();
  pick(file("a.gpx"));
  await until(() => expect(news()).toContain("a.gpx: Something went wrong"));
  let release!: () => void;
  const held = new Promise<void>((resolve) => (release = resolve));
  answer = async () => {
    await held;
    return error(500, "server_error");
  };
  fireEvent.click(button("Try again a.gpx"));
  await pass();
  expect(news()).toBe("");
  release();
  await until(() => expect(news()).toContain("a.gpx: Something went wrong"));
});

test.each(["before", "while"])("signed out %s sending: to sign-in without a warning, and nothing more goes out", async (when) => {
  const assign = vi.spyOn(navigation, "assign").mockImplementation(() => {
    warned.push(leaving());
  });
  const warned: boolean[] = [];
  if (when === "before") user = 0;
  else answer = () => error(401, "not_authenticated");
  show();
  pick(file("a.gpx"), file("b.gpx"));
  await until(() => expect(assign).toHaveBeenCalled());
  await pass(1000);
  expect(warned[0]).toBe(false);
  expect(posted).toHaveLength(when === "before" ? 0 : 1);
  expect(screen.queryByText("b.gpx")).toBeNull();
});

test("a drop on the card sends the files; a drop beside it opens nothing", async () => {
  show();
  const heading = document.querySelector("h1")!;
  expect(drag("dragOver", heading).defaultPrevented).toBe(true);
  expect(drag("drop", heading, file("beside.gpx")).defaultPrevented).toBe(true);
  await pass();
  expect(posted).toHaveLength(0);
  const card = document.querySelector("[data-drop]")!;
  drag("dragOver", card);
  expect(card.className).toContain("border-link");
  expect(drag("drop", card, file("a.gpx"), file("b.fit")).defaultPrevented).toBe(true);
  expect(card.className).not.toContain("border-link");
  await until(() => expect(posted.map((post) => post.name)).toEqual(["a.gpx", "b.fit"]));
});
