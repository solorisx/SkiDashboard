import { focusManager, onlineManager, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { createMemoryRouter, RouterProvider } from "react-router";
import { afterEach, beforeEach, expect, test, vi } from "vitest";

import { allAreasQuery } from "../api/areas";
import type { Day } from "../api/days";
import type { NearbyLift, Rides } from "../api/rides";
import { createQueryClient } from "../app/queryClient";
import { t } from "../messages/fix";
import { fixDay, nearby, ride, rides, run } from "./fixtures";
import { FixPage } from "./FixPage";

type Sent = { method: string; path: string; query: string; body: unknown };

/** A server in memory: `state` is what it has, `write` answers a write in place of the usual way. */
let state: Rides;
let day: Day;
let lifts: NearbyLift[];
let sent: Sent[];
let reads: string[];
let write: ((request: Sent) => Response | Promise<Response>) | null;
let readRides: () => Response;
let clock: number;

const refusal = (status: number, code: string) => Response.json({ error: { code, message: "", fields: [] } }, { status });
const revised = () => `1-${Number(state.revision.split("-")[1]) + 1}`;

/** What the server does with a write when nothing is in the way. */
function apply({ method, path, query, body }: Sent): Response {
  const revision = (body as { revision?: string } | null)?.revision ?? new URLSearchParams(query).get("revision");
  const rideId = Number(/rides\/lifts\/(\d+)/.exec(path)?.[1]);
  if (rideId && !state.runs.some((r) => r.lifts.some((l) => l.ride_id === rideId))) return refusal(404, "not_found");
  if (revision !== state.revision) return refusal(409, "day_changed");
  const runs = structuredClone(state.runs);
  let added: number | undefined;
  if (method === "POST") {
    const { run_id, lift_id, time, uphill } = body as { run_id: number; lift_id: number; time: string; uphill: boolean };
    const target = runs.find((r) => r.id === run_id);
    if (!target) return refusal(404, "not_found");
    added = 90 + sent.length;
    const at = `2026-01-10T${String(Number(time.slice(0, 2)) - 1).padStart(2, "0")}:${time.slice(3, 5)}:${time.slice(6, 8) || "00"}Z`;
    target.lifts.push(ride({ ride_id: added, lift_id, name: lifts.find((l) => l.id === lift_id)?.name ?? "Sunny Chair", at, uphill, corrected: true }));
  } else if (method === "DELETE" && rideId) {
    for (const r of runs) r.lifts = r.lifts.filter((l) => l.ride_id !== rideId);
  } else if (method === "DELETE") {
    for (const r of runs) r.pistes = [];
  } else {
    const change = body as { lift_id?: number; uphill?: boolean };
    for (const l of runs.flatMap((r) => r.lifts)) {
      if (l.ride_id !== rideId) continue;
      if (change.lift_id) Object.assign(l, { lift_id: change.lift_id, name: lifts.find((n) => n.id === change.lift_id)?.name ?? "Sunny Chair" });
      if (change.uphill !== undefined) l.uphill = change.uphill;
    }
  }
  state = { revision: revised(), runs };
  return Response.json({ ...state, ...(added && { ride_id: added }) }, { status: added ? 201 : 200 });
}

let client: ReturnType<typeof createQueryClient>;

function show() {
  client = createQueryClient();
  vi.stubGlobal("fetch", async (request: Request) => {
    const url = new URL(request.url);
    if (request.method === "GET") {
      reads.push(url.pathname);
      if (url.pathname.endsWith("/rides")) return readRides();
      if (url.pathname.endsWith("/lifts")) return Response.json(lifts);
      if (url.pathname.endsWith("/areas")) return Response.json([]);
      return Response.json(day);
    }
    const text = await request.text();
    const found = { method: request.method, path: url.pathname, query: url.search, body: text ? JSON.parse(text) : null };
    sent.push(found);
    return write ? write(found) : apply(found);
  });
  render(
    <QueryClientProvider client={client}>
      <RouterProvider router={createMemoryRouter([{ path: "/days/:id/fix", element: <FixPage id={7} /> }], { initialEntries: ["/days/7/fix"] })} />
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  state = rides();
  day = fixDay();
  lifts = [nearby(), nearby({ id: 1, name: "Sunny Chair", type: "chair_lift", metres: 90 })];
  sent = [];
  reads = [];
  write = null;
  readRides = () => Response.json(state);
  clock = 1000;
  vi.spyOn(performance, "now").mockImplementation(() => clock);
});
afterEach(() => {
  cleanup();
  onlineManager.setOnline(true);
  focusManager.setFocused(undefined);
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

/** Past the moment in which a tap still counts as part of the one before. */
const later = () => (clock += 1000);
const button = (name: string) => screen.getByRole("button", { name });
const press = (name: string) => {
  later();
  fireEvent.click(button(name), { detail: 1 });
};
const said = () => document.querySelector("[data-outcome]")!.textContent;
const saying = (text: string) => vi.waitFor(() => expect(said()).toBe(text));
const alert = () => document.querySelector("form [role=alert]")?.textContent;
const focused = () => document.activeElement?.getAttribute("aria-label") ?? document.activeElement?.textContent;
const ridesShown = () => [...document.querySelectorAll("[data-ride] .font-semibold")].map((found) => found.textContent);
const time = () => screen.getByLabelText(t("fix.time")) as HTMLInputElement;
const down = () => screen.getByRole("checkbox") as HTMLInputElement;
const loaded = () => screen.findByRole("button", { name: t("fix.removeWhat", { name: "Sunny Chair", time: "09:05" }) });
const REMOVE = t("fix.removeWhat", { name: "Sunny Chair", time: "09:05" });
const CHANGE = t("fix.changeWhat", { name: "Sunny Chair", time: "09:05" });
const ADD = t("fix.addWhat", { time: "09:05" });
const ADD_2 = t("fix.addWhat", { time: "09:20–10:00" });
const pick = async (name = "Far Gondola") => {
  const list = await vi.waitFor(() => {
    const found = document.querySelector<HTMLElement>("[data-lifts]");
    expect(found).not.toBeNull();
    return found!;
  });
  fireEvent.click(within(list).getByRole("button", { name: new RegExp(`^${name}`) }));
};

test("a card per run, also one with nothing found", async () => {
  state = rides({ runs: [run({ lifts: [ride({ corrected: true, uphill: false })] }), rides().runs[1]!] });
  show();
  await screen.findByText("Sunny Chair");
  expect(document.querySelectorAll("[data-run]")).toHaveLength(2);
  expect(screen.getByText("chairlift · ridden down · Corrected")).toBeDefined();
  expect(screen.getByText("Piste 5")).toBeDefined();
  expect(screen.getByText(t("fix.nothing"))).toBeDefined();
  expect(screen.getByRole("link", { name: t("fix.back") }).getAttribute("href")).toBe("/days/7");
  expect(screen.getByText("10 Jan 2026 · Fictive Peak")).toBeDefined();
});

test("adding: the time of add_at, one write, the outcome, undo by the revision of its answer", async () => {
  show();
  await loaded();
  press(ADD_2);
  expect(time().value).toBe("09:20");
  expect(focused()).toBe(t("fix.which"));
  await pick();
  expect(focused()).toBe(t("fix.changeLift"));
  press(t("fix.save"));
  await saying("Lift added: Far Gondola, 09:20.");
  expect(sent).toEqual([
    { method: "POST", path: "/api/v1/days/7/rides/lifts", query: "", body: { run_id: 101, lift_id: 2, time: "09:20", uphill: true, revision: "1-0" } },
  ]);
  expect(ridesShown()).toEqual(["Sunny Chair", "Far Gondola"]);
  expect(document.querySelector("form")).toBeNull();
  await vi.waitFor(() => expect(focused()).toBe(t("fix.addWhat", { time: "09:20" })));

  press(t("fix.undo"));
  await saying(t("fix.undone"));
  expect(sent[1]).toMatchObject({ method: "DELETE", path: "/api/v1/days/7/rides/lifts/91", query: "?revision=1-1" });
  expect(ridesShown()).toEqual(["Sunny Chair"]);
  expect(screen.queryByRole("button", { name: /Undo/ })).toBeNull();
});

test("removing is at once, focus goes to Undo, and the lift comes back at its second", async () => {
  show();
  await loaded();
  press(REMOVE);
  await saying("Lift removed: Sunny Chair, 09:05.");
  expect(sent[0]).toMatchObject({ method: "DELETE", path: "/api/v1/days/7/rides/lifts/11", query: "?revision=1-0" });
  await vi.waitFor(() => expect(focused()).toBe(t("fix.undo")));
  press(t("fix.undo"));
  await saying(t("fix.undone"));
  expect(sent[1]).toMatchObject({ method: "POST", body: { run_id: 100, lift_id: 1, time: "09:05:42", uphill: true, revision: "1-1" } });
  await vi.waitFor(() => expect(focused()).toMatch(/^Change Sunny Chair/));
});

test("changing sends only what was changed, and undo only that, with true for an unknown direction", async () => {
  state = rides({ runs: [run({ lifts: [ride({ uphill: null })] })] });
  show();
  await loaded();
  press(CHANGE);
  expect(time().value).toBe("09:05");
  fireEvent.click(down());
  press(t("fix.save"));
  await saying("Lift changed: Sunny Chair, 09:05.");
  expect(sent[0]).toMatchObject({ method: "PATCH", path: "/api/v1/days/7/rides/lifts/11" });
  expect(sent[0]!.body).toEqual({ uphill: false, revision: "1-0" });
  await vi.waitFor(() => expect(focused()).toBe(CHANGE));
  press(t("fix.undo"));
  await saying(t("fix.undone"));
  expect(sent[1]!.body).toEqual({ uphill: true, revision: "1-1" });
});

test("a change with a new lift and time is taken back to the old ones, with seconds", async () => {
  show();
  await loaded();
  press(CHANGE);
  press(t("fix.changeLift"));
  await pick();
  fireEvent.change(time(), { target: { value: "09:08" } });
  press(t("fix.save"));
  await saying("Lift changed: Far Gondola, 09:08.");
  expect(sent[0]!.body).toEqual({ lift_id: 2, time: "09:08", revision: "1-0" });
  press(t("fix.undo"));
  await saying(t("fix.undone"));
  expect(sent[1]!.body).toEqual({ lift_id: 1, time: "09:05:42", revision: "1-1" });
});

test("saving without a change writes nothing", async () => {
  show();
  await loaded();
  press(CHANGE);
  press(t("fix.save"));
  expect(document.querySelector("form")).toBeNull();
  expect(sent).toEqual([]);
  await vi.waitFor(() => expect(focused()).toBe(CHANGE));
});

test("a piste asks first, and after it nothing is left to undo", async () => {
  show();
  await loaded();
  press(REMOVE);
  await saying("Lift removed: Sunny Chair, 09:05.");
  const ask = t("fix.removeWhat", { name: "Piste 5", time: "09:00–09:20" });
  press(ask);
  expect(screen.getByText(t("fix.askPiste", { name: "Piste 5" }))).toBeDefined();
  expect(focused()).toBe(t("fix.keep"));
  fireEvent.keyDown(document.activeElement!, { key: "Escape" });
  expect(screen.queryByText(t("fix.askPiste", { name: "Piste 5" }))).toBeNull();
  await vi.waitFor(() => expect(focused()).toBe(ask));
  expect(sent).toHaveLength(1);
  press(ask);
  press(t("fix.remove"));
  await saying("Removed: Piste 5.");
  expect(sent[1]).toMatchObject({ method: "DELETE", path: "/api/v1/days/7/runs/100/pistes/5", query: "?revision=1-1" });
  expect(screen.queryByRole("button", { name: /Undo/ })).toBeNull();
});

test("after a write the days and areas are fetched again", async () => {
  show();
  const invalidate = vi.spyOn(client, "invalidateQueries");
  await client.fetchQuery(allAreasQuery);
  client.setQueryData(["days"], {});
  client.setQueryData(["days", 7, "map"], {});
  await loaded();
  press(REMOVE);
  await saying("Lift removed: Sunny Chair, 09:05.");
  const stale = (key: unknown[]) => client.getQueryState(key)!.isInvalidated;
  expect([stale(["days"]), stale(["days", 7, "map"]), stale(["areas", "all"])]).toEqual([true, true, true]);
  // The day is on the screen: fetched at once
  await vi.waitFor(() => expect(reads.filter((path) => path === "/api/v1/days/7")).toHaveLength(2));
  // The answer of the write is the page's data: the rides are not asked for again
  expect(reads.filter((path) => path.endsWith("/rides"))).toHaveLength(1);
  expect(invalidate).toHaveBeenCalledWith({ queryKey: ["areas"] });
});

const two = () => rides({ runs: [run({ lifts: [ride(), ride({ ride_id: 12, name: "Second", at: "2026-01-10T08:09:00Z" })] })] });
const SECOND = t("fix.removeWhat", { name: "Second", time: "09:09" });
/** A tap on the screen, not a key: at a place. */
const tap = (name: string, y: number) => fireEvent.click(button(name), { detail: 1, clientX: 100, clientY: y });
const settled = () => act(async () => await new Promise((resolve) => setTimeout(resolve, 20)));

test("a double tap writes once", async () => {
  state = two();
  const held: (() => void)[] = [];
  write = (request) => new Promise((resolve) => held.push(() => resolve(apply(request))));
  show();
  await screen.findByText("Second");
  const [first, second] = [button(REMOVE), button(SECOND)];
  // Both before the page is drawn again: nothing is dimmed yet
  act(() => {
    fireEvent.click(first);
    fireEvent.click(second);
  });
  fireEvent.click(first);
  await settled();
  expect(sent).toHaveLength(1);
  await saying(t("fix.saving"));
  expect(second.getAttribute("aria-disabled")).toBe("true");
  await act(async () => held[0]!());
  await saying("Lift removed: Sunny Chair, 09:05.");
});

test("the second tap of a double tap doesn't hit what has moved there; every other tap counts at once", async () => {
  state = two();
  show();
  await screen.findByText("Second");
  tap(REMOVE, 200);
  await saying("Lift removed: Sunny Chair, 09:05.");
  // The next row, or Undo, is where the finger still is
  clock += 250;
  tap(SECOND, 210);
  tap(t("fix.undo"), 190);
  await settled();
  expect(sent).toHaveLength(1);
  // Elsewhere, at once
  clock += 1;
  tap(t("fix.undo"), 600);
  await saying(t("fix.undone"));
  expect(sent).toHaveLength(2);
  // A keyboard has no place
  press(t("fix.removeWhat", { name: "Sunny Chair", time: "09:05" }));
  await saying("Lift removed: Sunny Chair, 09:05.");
  fireEvent.click(button(t("fix.undo")), { detail: 0 });
  await saying(t("fix.undone"));
});

test("a write isn't repeated by itself, and offline it fails at once", async () => {
  write = () => refusal(500, "server_error");
  show();
  await loaded();
  press(REMOVE);
  await saying(t("fix.server"));
  expect(sent).toHaveLength(1);
  onlineManager.setOnline(false);
  write = () => Promise.reject(new TypeError("Failed to fetch"));
  press(REMOVE);
  await saying(t("fix.offline"));
  expect(sent).toHaveLength(2);
});

/** The server does the write, and its answer never arrives; `read` false: nothing can be read either. */
function loseAnswers(read = true) {
  write = (request) => {
    apply(request);
    return Promise.reject(new TypeError("Failed to fetch"));
  };
  if (!read) readRides = () => refusal(400, "bad_request");
}
function connected() {
  write = null;
  readRides = () => Response.json(state);
}
const stored = (rideId = 11) => state.runs.flatMap((r) => r.lifts).find((l) => l.ride_id === rideId);

test("a lost answer and a second try don't give two rides", async () => {
  show();
  await loaded();
  press(ADD_2);
  await pick();
  loseAnswers(false);
  press(t("fix.save"));
  await vi.waitFor(() => expect(alert()).toBe(t("fix.offline")));
  expect(time().value).toBe("09:20");
  connected();
  press(t("fix.save"));
  await saying("Lift added: Far Gondola, 09:20.");
  expect(sent).toHaveLength(2);
  expect(ridesShown()).toEqual(["Sunny Chair", "Far Gondola"]);
  expect(document.querySelector("form")).toBeNull();
  press(t("fix.undo"));
  await saying(t("fix.undone"));
  expect(ridesShown()).toEqual(["Sunny Chair"]);
});

test.each([
  [
    "add",
    async () => {
      press(ADD_2);
      await pick();
      press(t("fix.save"));
    },
    "Lift added: Far Gondola, 09:20.",
  ],
  [
    "change",
    async () => {
      press(CHANGE);
      fireEvent.click(down());
      press(t("fix.save"));
    },
    "Lift changed: Sunny Chair, 09:05.",
  ],
  ["remove", async () => press(REMOVE), "Lift removed: Sunny Chair, 09:05."],
])("a lost answer to an %s, then the day is read: done, and Undo takes it back", async (_, send, outcome) => {
  show();
  await loaded();
  loseAnswers();
  await send();
  await saying(outcome);
  expect(document.querySelector("form")).toBeNull();
  connected();
  press(t("fix.undo"));
  await saying(t("fix.undone"));
  expect(state.runs.flatMap((r) => r.lifts).map((l) => [l.lift_id, l.uphill])).toEqual([[1, true]]);
});

test.each([1, 2])("%i lost answers to a change: Undo puts back what was there before the first try", async (tries) => {
  show();
  await loaded();
  press(CHANGE);
  fireEvent.click(down());
  loseAnswers(false);
  press(t("fix.save"));
  await vi.waitFor(() => expect(alert()).toBe(t("fix.offline")));
  expect(stored()!.uphill).toBe(false);
  // The day can be read again before the next try, which sends the same
  connected();
  await act(async () => void focusManager.setFocused(false));
  await act(async () => void focusManager.setFocused(true));
  await vi.waitFor(() => expect(screen.getByText(/chairlift · ridden down/)).toBeDefined());
  for (let lost = 1; lost < tries; lost += 1) {
    loseAnswers(false);
    press(t("fix.save"));
    await vi.waitFor(() => button(t("fix.save")));
    connected();
  }
  press(t("fix.save"));
  await saying("Lift changed: Sunny Chair, 09:05.");
  press(t("fix.undo"));
  await saying(t("fix.undone"));
  expect(sent.at(-1)!.body).toMatchObject({ uphill: true });
  expect(stored()!.uphill).toBe(true);
});

test("a change taken back in the form after a lost answer is sent, not dropped", async () => {
  show();
  await loaded();
  press(CHANGE);
  fireEvent.click(down());
  loseAnswers(false);
  press(t("fix.save"));
  await vi.waitFor(() => expect(alert()).toBe(t("fix.offline")));
  connected();
  await act(async () => void focusManager.setFocused(false));
  await act(async () => void focusManager.setFocused(true));
  await vi.waitFor(() => expect(screen.getByText(/chairlift · ridden down/)).toBeDefined());
  fireEvent.click(down());
  press(t("fix.save"));
  await saying("Lift changed: Sunny Chair, 09:05.");
  expect(stored()!.uphill).toBe(true);
});

test("a remove whose answer and read got lost is told once the day is read", async () => {
  show();
  await loaded();
  loseAnswers(false);
  press(REMOVE);
  await saying(t("fix.offline"));
  connected();
  await act(async () => void focusManager.setFocused(false));
  await act(async () => void focusManager.setFocused(true));
  await saying("Lift removed: Sunny Chair, 09:05.");
  press(t("fix.undo"));
  await saying(t("fix.undone"));
  expect(ridesShown()).toEqual(["Sunny Chair"]);
});

test("a lost answer to an undo: the second try says what is there", async () => {
  show();
  await loaded();
  press(REMOVE);
  await saying("Lift removed: Sunny Chair, 09:05.");
  loseAnswers(false);
  press(t("fix.undo"));
  await saying(t("fix.offline"));
  connected();
  press(t("fix.undoLast"));
  await saying(t("fix.undone"));
  expect(ridesShown()).toEqual(["Sunny Chair"]);
});

test("Undone is not said over a day that shows something else", async () => {
  show();
  await loaded();
  press(CHANGE);
  fireEvent.click(down());
  press(t("fix.save"));
  await saying("Lift changed: Sunny Chair, 09:05.");
  // Answered, but nothing done
  write = () => Response.json(state);
  press(t("fix.undo"));
  await saying(t("fix.notUndone"));
  expect(stored()!.uphill).toBe(false);
});

test("a fetch under way when a write answers doesn't bring the old day back", async () => {
  const held: (() => void)[] = [];
  show();
  await loaded();
  const old = structuredClone(state);
  const fetchNow = globalThis.fetch;
  vi.stubGlobal("fetch", (request: Request) =>
    request.method === "GET" && request.url.endsWith("/rides") ? new Promise((resolve) => held.push(() => resolve(Response.json(old)))) : fetchNow(request),
  );
  await act(async () => void focusManager.setFocused(false));
  await act(async () => void focusManager.setFocused(true));
  await vi.waitFor(() => expect(held).toHaveLength(1));
  press(REMOVE);
  await saying("Lift removed: Sunny Chair, 09:05.");
  await act(async () => held[0]!());
  await new Promise((resolve) => setTimeout(resolve, 20));
  expect(ridesShown()).toEqual([]);
});

test("a read that began before the refused write isn't taken for the day as it is now", async () => {
  const held: (() => void)[] = [];
  show();
  await loaded();
  const old = structuredClone(state);
  const fetchNow = globalThis.fetch;
  vi.stubGlobal("fetch", (request: Request) =>
    request.method === "GET" && request.url.endsWith("/rides") && !held.length
      ? new Promise((resolve) => held.push(() => resolve(Response.json(old))))
      : fetchNow(request),
  );
  await act(async () => void focusManager.setFocused(false));
  await act(async () => void focusManager.setFocused(true));
  await vi.waitFor(() => expect(held).toHaveLength(1));
  state = { revision: "1-9", runs: [run({ lifts: [ride({ ride_id: 40, name: "Elsewhere" })] })] };
  press(REMOVE);
  await saying(t("fix.gone"));
  expect(ridesShown()).toEqual(["Elsewhere"]);
});

test("409 day_changed: fresh runs, the form keeps its entries, Undo goes, the next save has the new revision", async () => {
  show();
  await loaded();
  press(REMOVE);
  await saying("Lift removed: Sunny Chair, 09:05.");
  press(ADD_2);
  await pick();
  fireEvent.change(time(), { target: { value: "09:31" } });
  fireEvent.click(down());
  state = { revision: "1-9", runs: state.runs.map((r, i) => (i ? r : { ...r, lifts: [ride({ ride_id: 40, name: "Elsewhere" })] })) };
  press(t("fix.save"));
  await vi.waitFor(() => expect(alert()).toBe(t("fix.dayChanged")));
  expect(screen.getByText("Elsewhere")).toBeDefined();
  expect([time().value, down().checked]).toEqual(["09:31", true]);
  expect(screen.queryByRole("button", { name: /Undo/ })).toBeNull();
  press(t("fix.save"));
  await saying("Lift added: Far Gondola, 09:31.");
  expect(sent.at(-1)!.body).toMatchObject({ revision: "1-9", uphill: false });
});

test("Undo after an edit elsewhere is refused, and nothing is overwritten", async () => {
  show();
  await loaded();
  press(REMOVE);
  await saying("Lift removed: Sunny Chair, 09:05.");
  state = { revision: "1-7", runs: state.runs.map((r) => ({ ...r, pistes: [] })) };
  // Also when the page has seen the new revision by then
  await act(async () => void focusManager.setFocused(false));
  await act(async () => void focusManager.setFocused(true));
  await vi.waitFor(() => expect(screen.queryByText("Piste 5")).toBeNull());
  press(t("fix.undo"));
  await saying(t("fix.dayChanged"));
  expect(sent[1]!.body).toMatchObject({ revision: "1-1" });
  expect(ridesShown()).toEqual([]);
  expect(screen.queryByRole("button", { name: /Undo/ })).toBeNull();
});

test("Undo of a ride outside its run says so and goes", async () => {
  show();
  await loaded();
  press(REMOVE);
  await saying("Lift removed: Sunny Chair, 09:05.");
  write = () => refusal(422, "outside_run");
  press(t("fix.undo"));
  await saying(t("fix.cantPutBack"));
  expect(screen.queryByRole("button", { name: /Undo/ })).toBeNull();
});

test("an undo that didn't get through stays", async () => {
  show();
  await loaded();
  press(REMOVE);
  await saying("Lift removed: Sunny Chair, 09:05.");
  write = () => refusal(409, "day_busy");
  press(t("fix.undo"));
  await saying(t("fix.busy"));
  expect(button(t("fix.undoLast"))).toBeDefined();
});

test.each([
  // The last run of the day: up to the end of the recording
  ["a time outside the run", 422, "outside_run", t("fix.outside", { from: "09:20", until: "15:30" })],
  ["a busy day", 409, "day_busy", t("fix.busy")],
  ["a server error", 500, "server_error", t("fix.server")],
  ["a refusal", 400, "bad_request", t("fix.refused")],
  ["too many writes", 429, "rate_limited", t("fix.tooMany")],
])("the form says %s and keeps its entries", async (_, status, code, text) => {
  write = () => refusal(status, code);
  show();
  await loaded();
  press(ADD_2);
  await pick();
  press(t("fix.save"));
  await vi.waitFor(() => expect(alert()).toBe(text));
  expect(time().value).toBe("09:20");
  expect(document.activeElement === time()).toBe(code === "outside_run");
  fireEvent.change(time(), { target: { value: "09:21" } });
  expect(alert()).toBe("");
});

test("outside a run that isn't the last: its own times", async () => {
  write = () => refusal(422, "outside_run");
  show();
  await loaded();
  press(ADD);
  await pick();
  press(t("fix.save"));
  await vi.waitFor(() => expect(alert()).toBe(t("fix.outside", { from: "09:00", until: "09:20" })));
});

test("Save without a lift or a time says which is missing", async () => {
  show();
  await loaded();
  press(ADD_2);
  press(t("fix.save"));
  expect(alert()).toBe(t("fix.noLift"));
  await pick();
  fireEvent.change(time(), { target: { value: "" } });
  press(t("fix.save"));
  expect(alert()).toBe(t("fix.noTime"));
  expect(sent).toEqual([]);
});

test("a background refresh doesn't reset the form, nor does a day analysed anew", async () => {
  show();
  await loaded();
  press(ADD_2);
  await pick();
  fireEvent.change(time(), { target: { value: "09:44" } });
  fireEvent.click(down());
  state = { revision: "2-0", runs: state.runs.map((r) => ({ ...r, id: r.id + 500, lifts: [] })) };
  await act(async () => void focusManager.setFocused(false));
  await act(async () => void focusManager.setFocused(true));
  await vi.waitFor(() => expect(ridesShown()).toEqual([]));
  expect([time().value, down().checked]).toEqual(["09:44", true]);
  expect(screen.getByText("Far Gondola")).toBeDefined();
  press(t("fix.save"));
  await saying("Lift added: Far Gondola, 09:44.");
  expect(sent[0]!.body).toMatchObject({ run_id: 601, revision: "2-0" });
});

test("404 on a ride: fresh runs, and only a 404 there means the day is gone", async () => {
  show();
  await loaded();
  press(CHANGE);
  fireEvent.click(down());
  state = { revision: "2-0", runs: [run({ lifts: [ride({ ride_id: 77, name: "Parsed anew" })] })] };
  press(t("fix.save"));
  await saying(t("fix.gone"));
  expect(screen.getByText("Parsed anew")).toBeDefined();
  expect(document.querySelector("form")).toBeNull();
  write = () => refusal(404, "not_found");
  readRides = () => refusal(404, "not_found");
  press(t("fix.removeWhat", { name: "Parsed anew", time: "09:05" }));
  await screen.findByRole("heading", { name: "This ski day doesn't exist." });
});

test("Escape and Cancel give the focus back, and only one form is open", async () => {
  show();
  await loaded();
  press(CHANGE);
  press(ADD_2);
  expect(document.querySelectorAll("form")).toHaveLength(1);
  fireEvent.keyDown(document.querySelector("form")!, { key: "Escape" });
  await vi.waitFor(() => expect(focused()).toBe(ADD_2));
  press(CHANGE);
  press(t("fix.cancel"));
  await vi.waitFor(() => expect(focused()).toBe(CHANGE));
});

const rows = () => [...document.querySelectorAll("[data-lifts] button")].map((found) => found.textContent);
const found = () => document.querySelector("[data-found]")!.textContent;

test("the picker: the 8 nearest of 300, search without accents and case, equal and unnamed lifts, excluded types", async () => {
  lifts = Array.from({ length: 300 }, (_, i) => nearby({ id: i + 1, name: `Lift ${i + 1}`, metres: 40 + i * 10 }));
  lifts[0] = nearby({ id: 1, name: null, type: "chair_lift", metres: 40 });
  lifts[1] = nearby({ id: 2, name: "Étoile", type: "t-bar", metres: 1234, counts: false });
  lifts[2] = nearby({ id: 3, name: "Étoile", type: "gondola", metres: 2000 });
  show();
  await loaded();
  press(ADD);
  await vi.waitFor(() => expect(rows()).toHaveLength(8));
  expect(rows().slice(0, 2)).toEqual(["Unnamed chairliftchairlift · 40 m", "ÉtoileT-bar · 1.2 kmNot counted, by your settings"]);
  expect(screen.getByText("Search all 300 lifts nearby.")).toBeDefined();
  const search = screen.getByRole("searchbox", { name: t("fix.search") });
  // Opening the form opens no keyboard
  expect(document.activeElement).not.toBe(search);
  fireEvent.change(search, { target: { value: "ETOIL" } });
  expect(rows()).toEqual(["ÉtoileT-bar · 1.2 kmNot counted, by your settings", "Étoilegondola · 2.0 km"]);
  expect(found()).toBe("2 lifts found");
  fireEvent.change(search, { target: { value: "lift" } });
  expect(rows()).toHaveLength(25);
  expect(screen.getByText("273 more. Type more of the name.")).toBeDefined();
  fireEvent.change(search, { target: { value: "nowhere" } });
  expect(rows()).toEqual([]);
  expect(found()).toBe(t("fix.noMatch"));
  expect(screen.getByRole("link", { name: /Leave a note there/ }).getAttribute("href")).toBe(
    "https://www.openstreetmap.org/note/new#map=16/47.01200/8.03400",
  );
  fireEvent.keyDown(search, { key: "Enter" });
  expect(sent).toEqual([]);
});

test.each([
  ["chair lift", "Unnamed chairlift"],
  ["tbar", "Plain"],
  ["ovre", "Øvre"],
  ["lomnica", "Łomnica"],
  ["weisshorn", "Weißhorn"],
  ["l'aigle", "l\u2019Aigle"],
  ["laigle", "l\u2019Aigle"],
  ["foret noire", "Forêt-Noire"],
  ["mont_blanc", "Mont Blanc"],
])("the search finds %s", async (typed, name) => {
  lifts = [
    nearby({ id: 1, name: null, type: "chair_lift" }),
    nearby({ id: 2, name: "Plain", type: "t-bar" }),
    ...["Øvre", "Łomnica", "Weißhorn", "l\u2019Aigle", "Forêt-Noire", "Mont Blanc"].map((other, i) => nearby({ id: 3 + i, name: other })),
  ];
  show();
  await loaded();
  press(ADD);
  await vi.waitFor(() => expect(rows()).not.toEqual([]));
  fireEvent.change(screen.getByRole("searchbox", { name: t("fix.search") }), { target: { value: typed } });
  expect(rows()).toHaveLength(1);
  expect(rows()[0]).toContain(name);
  expect(screen.queryByRole("link", { name: /Leave a note there/ })).toBeNull();
});

test("a day in two areas, and a ride after the run comes after its pistes", async () => {
  day = fixDay({ other_areas: [{ id: 4, name: "Fictive Far" }] });
  state = rides({ runs: [run({ lifts: [ride(), ride({ ride_id: 12, name: "Last Lift", at: "2026-01-10T08:20:00Z" })] })] });
  show();
  await screen.findByText("Last Lift");
  expect(screen.getByText("10 Jan 2026 · Fictive Peak · Fictive Far")).toBeDefined();
  expect([...document.querySelectorAll("[data-ride], [data-piste]")].map((row) => row.querySelector(".font-semibold")!.textContent)).toEqual([
    "Sunny Chair",
    "Piste 5",
    "Last Lift",
  ]);
  press(t("fix.removeWhat", { name: "Last Lift", time: "09:20" }));
  await saying("Lift removed: Last Lift, 09:20.");
});

test.each([
  ["no runs", () => (state = rides({ runs: [] })), t("fix.noRuns")],
  ["a day being analysed", () => (day = fixDay({ processed: false })), t("fix.processing")],
  ["a day outside the covered areas", () => (day = fixDay({ uncovered_start: { lat: 47, lon: 8 } })), t("fix.uncovered")],
])("%s", async (_, arrange, text) => {
  arrange();
  show();
  expect(await screen.findByText(text)).toBeDefined();
  expect(screen.queryByRole("button")).toBeNull();
});

test("the rides that don't load: a message and another try", async () => {
  readRides = () => refusal(400, "bad_request");
  show();
  const retry = await screen.findByRole("button", { name: "Try again" });
  readRides = () => Response.json(state);
  fireEvent.click(retry);
  expect(await screen.findByText("Sunny Chair")).toBeDefined();
});
