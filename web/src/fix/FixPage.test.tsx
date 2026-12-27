import { focusManager, onlineManager, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { createMemoryRouter, RouterProvider } from "react-router";
import { afterEach, beforeEach, expect, test, vi } from "vitest";

import { allAreasQuery } from "../api/areas";
import type { Day } from "../api/days";
import { type NearbyLift, nearbyQuery, type NearbyPiste, type Rides, type RunPiste } from "../api/rides";
import { createQueryClient } from "../app/queryClient";
import { t } from "../messages/fix";
import { fixDay, nearby, nearbyPiste, ride, rides, run, runPiste } from "./fixtures";
import { FixPage } from "./FixPage";

type Sent = { method: string; path: string; query: string; body: unknown };

/** A server in memory: `state` is what it has, `write` answers a write in place of the usual way. */
let state: Rides;
let day: Day;
let lifts: NearbyLift[];
let pistes: NearbyPiste[];
let sent: Sent[];
let reads: string[];
let write: ((request: Sent) => Response | Promise<Response>) | null;
let readRides: () => Response;
let clock: number;

const refusal = (status: number, code: string) => Response.json({ error: { code, message: "", fields: [] } }, { status });
const revised = () => `1-${Number(state.revision.split("-")[1]) + 1}`;

/** What the server does with a write when nothing is in the way. */
const sameIds = (a: number[], b: number[]) => a.length === b.length && a.every((id) => b.includes(id));

function apply({ method, path, query, body }: Sent): Response {
  const revision = (body as { revision?: string } | null)?.revision ?? new URLSearchParams(query).get("revision");
  const rideId = Number(/rides\/lifts\/(\d+)/.exec(path)?.[1]);
  if (rideId && !state.runs.some((r) => r.lifts.some((l) => l.ride_id === rideId))) return refusal(404, "not_found");
  if (revision !== state.revision) return refusal(409, "day_changed");
  const runs = structuredClone(state.runs);
  let added: number | undefined;
  const piste = /runs\/(\d+)\/pistes\/(\d+)/.exec(path);
  if (path.endsWith("/rides/pistes") || (method === "PUT" && piste)) {
    const { run_id, piste_ids } = body as { run_id?: number; piste_ids: number[] };
    const target = runs.find((r) => r.id === (run_id ?? Number(piste![1])));
    if (!target) return refusal(404, "not_found");
    const swapped = piste && target.pistes.find((p) => p.piste_ids.includes(Number(piste[2])));
    if (piste && !swapped) return refusal(404, "not_found");
    const elsewhere = target.pistes.filter((p) => p !== swapped).flatMap((p) => p.piste_ids);
    if (piste_ids.every((id) => elsewhere.includes(id)) || (swapped && sameIds(swapped.piste_ids, piste_ids))) return refusal(422, "already_in_run");
    const known = pistes.find((p) => piste_ids.some((id) => p.piste_ids.includes(id)));
    // As the server, which puts ways of one name into one item
    const merged = target.pistes.find((p) => p !== swapped && (p.piste_ids.some((id) => piste_ids.includes(id)) || (known?.name && p.name === known.name)));
    const item: RunPiste = runPiste({
      piste_ids: [...new Set([...(merged?.piste_ids ?? []), ...piste_ids])].toSorted((a, b) => a - b),
      name: known ? known.name : null,
      ref: known ? known.ref : "5",
    });
    target.pistes = target.pistes.filter((p) => p !== merged);
    target.pistes.splice(swapped ? target.pistes.indexOf(swapped) : target.pistes.length, swapped ? 1 : 0, item);
    state = { laps: [], revision: revised(), runs };
    return Response.json(state, { status: piste ? 200 : 201 });
  }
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
    for (const r of runs) if (r.id === Number(piste![1])) r.pistes = r.pistes.filter((p) => !p.piste_ids.includes(Number(piste![2])));
  } else {
    const change = body as { lift_id?: number; uphill?: boolean; time?: string };
    for (const l of runs.flatMap((r) => r.lifts)) {
      if (l.ride_id !== rideId) continue;
      if (change.lift_id) Object.assign(l, { lift_id: change.lift_id, name: lifts.find((n) => n.id === change.lift_id)?.name ?? "Sunny Chair" });
      if (change.uphill !== undefined) l.uphill = change.uphill;
      // The fixtures are a winter day in Zurich: one hour ahead
      if (change.time) l.at = `2026-01-10T${String(Number(change.time.slice(0, 2)) - 1).padStart(2, "0")}:${change.time.slice(3, 5)}:${change.time.slice(6, 8) || "00"}Z`;
    }
  }
  state = { laps: [], revision: revised(), runs };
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
      if (url.pathname.endsWith("/pistes")) return Response.json(pistes);
      if (url.pathname.endsWith("/areas")) return Response.json([]);
      return Response.json(day ?? {}, { status: day ? 200 : 404 });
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
  pistes = [nearbyPiste(), nearbyPiste({ piste_ids: [5], name: null, ref: "5", difficulty: "intermediate", metres: 60 })];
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
const ridesShown = () => [...document.querySelectorAll("[data-ride] .block.font-semibold")].map((found) => found.textContent);
const time = () => screen.getByLabelText(t("fix.time")) as HTMLInputElement;
const down = () => screen.getByRole("checkbox") as HTMLInputElement;
const loaded = () => screen.findByRole("button", { name: t("fix.removeWhat", { name: "Sunny Chair", time: "09:05" }) });
const REMOVE = t("fix.removeWhat", { name: "Sunny Chair", time: "09:05" });
const CHANGE = t("fix.changeWhat", { name: "Sunny Chair", time: "09:05" });
const ADD = t("fix.addWhat", { time: "09:05" });
const ADD_2 = t("fix.addWhat", { time: "09:20–10:00" });
const pick = async (name = "Far Gondola") => {
  const list = await vi.waitFor(() => {
    const found = document.querySelector<HTMLElement>("[data-choices]");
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
  expect(focused()).toBe(t("fix.which"));
  await pick();
  expect(time().value).toBe("09:20");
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

const pistesShown = () => [...document.querySelectorAll("[data-piste] .block.font-semibold")].map((found) => found.textContent);
const CHANGE_PISTE = t("fix.changeWhat", { name: "Piste 5", time: "09:05" });
const ADD_PISTE = t("fix.addPisteWhat", { time: "09:05" });
const LONG = /^Long Run/;
const choosePiste = async (name: RegExp = LONG) => {
  const list = await vi.waitFor(() => {
    const found = document.querySelector<HTMLElement>("[data-choices]");
    expect(found).not.toBeNull();
    return found!;
  });
  later();
  fireEvent.click(within(list).getByRole("button", { name }), { detail: 1 });
};
const write389 = (method: string, path: string, body: unknown = null, query = "") => ({ method, path: `/api/v1/days/7/${path}`, query, body });

test("removing a piste is at once, and Undo adds the same ways again", async () => {
  state = rides({ runs: [run({ pistes: [runPiste({ piste_ids: [5, 6], name: "Home", ref: null })] })] });
  show();
  await loaded();
  press(t("fix.removeWhat", { name: "Home", time: "09:05" }));
  await saying("Removed: Home.");
  expect(sent[0]).toEqual(write389("DELETE", "runs/100/pistes/5", null, "?revision=1-0"));
  expect(pistesShown()).toEqual([]);
  await vi.waitFor(() => expect(focused()).toBe(t("fix.undo")));
  press(t("fix.undo"));
  await saying(t("fix.undone"));
  expect(sent[1]).toEqual(write389("POST", "rides/pistes", { run_id: 100, piste_ids: [5, 6], revision: "1-1" }));
});

test("adding a piste: the best matches, no time, and Undo removes it", async () => {
  show();
  await loaded();
  press(ADD_PISTE);
  expect(focused()).toBe(t("fix.whichPiste"));
  expect(screen.queryByLabelText(t("fix.time"))).toBeNull();
  await choosePiste();
  expect(focused()).toBe(t("fix.changePiste"));
  press(t("fix.save"));
  await saying("Piste added: Long Run.");
  expect(sent).toEqual([write389("POST", "rides/pistes", { run_id: 100, piste_ids: [8, 9], revision: "1-0" })]);
  expect(pistesShown()).toEqual(["Piste 5", "Long Run"]);
  await vi.waitFor(() => expect(focused()).toBe(ADD_PISTE));
  press(t("fix.undo"));
  await saying(t("fix.undone"));
  expect(sent[1]).toEqual(write389("DELETE", "runs/100/pistes/8", null, "?revision=1-1"));
  expect(pistesShown()).toEqual(["Piste 5"]);
});

test("adding to a piste that the run has in part is taken back to that part", async () => {
  state = rides({ runs: [run({ pistes: [runPiste({ piste_ids: [8], name: "Long Run", ref: "8" })] })] });
  show();
  await loaded();
  press(ADD_PISTE);
  await choosePiste();
  press(t("fix.save"));
  await saying("Piste added: Long Run.");
  press(t("fix.undo"));
  await saying(t("fix.undone"));
  expect(sent[1]).toEqual(write389("PUT", "runs/100/pistes/8", { piste_ids: [8], revision: "1-1" }));
});

test("changing a piste, and Undo puts the old one back", async () => {
  show();
  await loaded();
  press(CHANGE_PISTE);
  press(t("fix.changePiste"));
  await choosePiste();
  press(t("fix.save"));
  await saying("Piste changed: Long Run.");
  expect(sent[0]).toEqual(write389("PUT", "runs/100/pistes/5", { piste_ids: [8, 9], revision: "1-0" }));
  expect(pistesShown()).toEqual(["Long Run"]);
  press(t("fix.undo"));
  await saying(t("fix.undone"));
  expect(sent[1]).toEqual(write389("PUT", "runs/100/pistes/8", { piste_ids: [5], revision: "1-1" }));
  expect(pistesShown()).toEqual(["Piste 5"]);
});

test("changing into a piste that the run has in part offers no Undo", async () => {
  state = rides({ runs: [run({ pistes: [runPiste(), runPiste({ piste_ids: [8], name: "Long Run", ref: "8" })] })] });
  show();
  await loaded();
  press(REMOVE);
  await saying("Lift removed: Sunny Chair, 09:05.");
  press(t("fix.changeWhat", { name: "Piste 5", time: "09:00–09:20" }));
  press(t("fix.changePiste"));
  await choosePiste();
  press(t("fix.save"));
  await saying(`Piste changed: Long Run. ${t("fix.noUndo")}`);
  expect(screen.queryByRole("button", { name: /Undo/ })).toBeNull();
});

test("Undo of an addition that a connection of the same name joined keeps the connection", async () => {
  state = rides({ runs: [run({ pistes: [runPiste({ piste_ids: [7], name: "Long Run", ref: "8" })] })] });
  show();
  await loaded();
  press(ADD_PISTE);
  await choosePiste();
  press(t("fix.save"));
  await saying("Piste added: Long Run.");
  press(t("fix.undo"));
  await saying(t("fix.undone"));
  expect(sent[1]).toEqual(write389("PUT", "runs/100/pistes/8", { piste_ids: [7], revision: "1-1" }));
});

test("Undone is not said over a run that has not its ways of before", async () => {
  show();
  await loaded();
  press(ADD_PISTE);
  await choosePiste();
  press(t("fix.save"));
  await saying("Piste added: Long Run.");
  write = (request) => {
    state = { laps: [], revision: revised(), runs: state.runs.map((r) => ({ ...r, pistes: [] })) };
    return Response.json(state, { status: request.method === "PUT" ? 200 : 201 });
  };
  press(t("fix.undo"));
  await saying(t("fix.notUndone"));
  expect(sent).toHaveLength(2);
});

test("saving a piste as it was writes nothing, and one that is there already is told", async () => {
  show();
  await loaded();
  press(CHANGE_PISTE);
  press(t("fix.save"));
  expect(document.querySelector("form")).toBeNull();
  await vi.waitFor(() => expect(focused()).toBe(CHANGE_PISTE));
  expect(sent).toEqual([]);
  press(ADD_PISTE);
  await choosePiste(/^Piste 5/);
  press(t("fix.save"));
  await vi.waitFor(() => expect(alert()).toBe(t("fix.pisteThere")));
  expect(document.querySelector("form")).not.toBeNull();
});

test("a piste that the map has cut anew: said, and the list is read again", async () => {
  write = () => {
    // The map as it is now
    pistes = [nearbyPiste({ piste_ids: [77], name: "Recut Run" })];
    return refusal(422, "not_one_piste");
  };
  show();
  await loaded();
  press(ADD_PISTE);
  await choosePiste();
  const place = document.querySelector("form [role=alert]")!;
  press(t("fix.save"));
  await vi.waitFor(() => expect(alert()).toBe(t("fix.notOne")));
  await vi.waitFor(() => expect(reads.filter((path) => path.endsWith("/100/pistes"))).toHaveLength(2));
  expect(screen.queryByRole("button", { name: t("fix.changePiste") })).toBeNull();
  await vi.waitFor(() => expect(rows()).toEqual([expect.stringContaining("Recut Run")]));
  // Above the list, where it is seen; the same element as before, so it is announced once
  expect(document.querySelectorAll("form [role=alert]")).toHaveLength(1);
  expect(document.querySelector("form [role=alert]")).toBe(place);
  const search = document.querySelector("form input")!;
  expect(place.compareDocumentPosition(search) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
});

test.each([
  ["adding", () => press(ADD_PISTE), "Piste added: Long Run.", ["DELETE", "runs/100/pistes/8"]],
  ["changing", () => (press(CHANGE_PISTE), press(t("fix.changePiste"))), "Piste changed: Long Run.", ["PUT", "runs/100/pistes/8"]],
] as const)("a lost answer while %s a piste: the second try finds it done, with its Undo", async (_, start, outcome, [method, path]) => {
  show();
  await loaded();
  start();
  await choosePiste();
  loseAnswers(false);
  press(t("fix.save"));
  await vi.waitFor(() => expect(alert()).toBe(t("fix.offline")));
  connected();
  press(t("fix.save"));
  await saying(outcome);
  press(t("fix.undo"));
  await saying(t("fix.undone"));
  expect(sent.at(-1)).toMatchObject({ method, path: `/api/v1/days/7/${path}` });
  expect(pistesShown()).toEqual(["Piste 5"]);
});

test("a swap that a later read shows is told, not called gone", async () => {
  show();
  await loaded();
  press(CHANGE_PISTE);
  press(t("fix.changePiste"));
  await choosePiste();
  loseAnswers(false);
  press(t("fix.save"));
  await vi.waitFor(() => expect(alert()).toBe(t("fix.offline")));
  connected();
  act(() => focusManager.setFocused(false));
  act(() => focusManager.setFocused(true));
  await saying("Piste changed: Long Run.");
  expect(document.querySelector("form")).toBeNull();
});

test("an arrived try, then another time: Undo takes back to what was there before the first", async () => {
  show();
  await loaded();
  press(CHANGE);
  fireEvent.change(time(), { target: { value: "09:08" } });
  loseAnswers(false);
  press(t("fix.save"));
  await vi.waitFor(() => expect(alert()).toBe(t("fix.offline")));
  connected();
  fireEvent.change(time(), { target: { value: "09:10" } });
  press(t("fix.save"));
  await vi.waitFor(() => expect(alert()).toBe(t("fix.dayChanged")));
  press(t("fix.save"));
  await saying("Lift changed: Sunny Chair, 09:10.");
  press(t("fix.undo"));
  await saying(t("fix.undone"));
  expect(sent.at(-1)!.body).toMatchObject({ time: "09:05:42" });
});

test("a swap that never arrived isn't told as done after an edit elsewhere", async () => {
  show();
  await loaded();
  press(CHANGE_PISTE);
  press(t("fix.changePiste"));
  await choosePiste();
  write = () => {
    state = { laps: [], revision: "1-5", runs: state.runs };
    return Promise.reject(new TypeError("offline"));
  };
  press(t("fix.save"));
  await vi.waitFor(() => expect(alert()).toBe(t("fix.offline")));
  await settled();
  expect(said()).toBe("");
  expect(screen.queryByRole("button", { name: /Undo/ })).toBeNull();
});

test("a piste added by a try that a later read shows: the next save says so, with Undo", async () => {
  show();
  await loaded();
  press(ADD_PISTE);
  await choosePiste();
  loseAnswers(false);
  press(t("fix.save"));
  await vi.waitFor(() => expect(alert()).toBe(t("fix.offline")));
  connected();
  act(() => focusManager.setFocused(false));
  act(() => focusManager.setFocused(true));
  await vi.waitFor(() => expect(pistesShown()).toContain("Long Run"));
  press(t("fix.save"));
  await saying("Piste added: Long Run.");
  press(t("fix.undo"));
  await saying(t("fix.undone"));
  expect(sent.at(-1)).toMatchObject({ method: "DELETE", path: "/api/v1/days/7/runs/100/pistes/8" });
});

test("the second tap of a double tap does nothing inside the form that it lands on", async () => {
  show();
  await loaded();
  tap(CHANGE, 200);
  clock += 100;
  fireEvent.click(down(), { detail: 1, clientX: 100, clientY: 210 });
  expect(down().checked).toBe(false);
  tap(t("fix.save"), 205);
  tap(t("fix.cancel"), 205);
  expect(document.querySelector("form")).not.toBeNull();
  // Aimed: a moment later
  clock += 500;
  fireEvent.click(down(), { detail: 1, clientX: 100, clientY: 210 });
  expect(down().checked).toBe(true);
});

test("the second tap of a double tap doesn't choose a lift", async () => {
  show();
  await loaded();
  tap(ADD_2, 200);
  clock += 100;
  const nearest = await screen.findByRole("button", { name: /^Far Gondola/ });
  fireEvent.click(nearest, { detail: 1, clientX: 100, clientY: 210 });
  expect(screen.queryByRole("button", { name: t("fix.changeLift") })).toBeNull();
});

test("a request lost, then an edit elsewhere, then two saves: Undo takes back to the edit, not to the form", async () => {
  show();
  await loaded();
  press(CHANGE);
  fireEvent.change(time(), { target: { value: "09:08" } });
  write = () => Promise.reject(new TypeError("offline"));
  press(t("fix.save"));
  await vi.waitFor(() => expect(alert()).toBe(t("fix.offline")));
  write = null;
  state = { laps: [], revision: "1-3", runs: state.runs.map((r) => ({ ...r, lifts: r.lifts.map((l) => ({ ...l, at: "2026-01-10T08:07:11Z" })) })) };
  press(t("fix.save"));
  await vi.waitFor(() => expect(alert()).toBe(t("fix.dayChanged")));
  press(t("fix.save"));
  await saying("Lift changed: Sunny Chair, 09:08.");
  press(t("fix.undo"));
  await saying(t("fix.undone"));
  expect(sent.at(-1)!.body).toMatchObject({ time: "09:07:11" });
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
  state = { laps: [], revision: "1-9", runs: [run({ lifts: [ride({ ride_id: 40, name: "Elsewhere" })] })] };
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
  state = { laps: [], revision: "1-9", runs: state.runs.map((r, i) => (i ? r : { ...r, lifts: [ride({ ride_id: 40, name: "Elsewhere" })] })) };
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
  state = { laps: [], revision: "1-7", runs: state.runs.map((r) => ({ ...r, pistes: [] })) };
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

/** The buttons of the form, without the rows to pick. */
const controls = () => [...document.querySelectorAll("form button:not([data-choices] button)")].map((found) => found.textContent);

test("while picking there is only Cancel, above the list; the rest comes with the choice", async () => {
  show();
  await loaded();
  press(ADD_2);
  // Before the list arrives and after: nothing below it for the list to push under a finger
  expect(controls()).toEqual([t("fix.cancel")]);
  await vi.waitFor(() => expect(rows()).toHaveLength(2));
  expect(controls()).toEqual([t("fix.cancel")]);
  expect(button(t("fix.cancel")).compareDocumentPosition(document.querySelector("[data-choices]")!)).toBe(Node.DOCUMENT_POSITION_FOLLOWING);
  expect(screen.queryByLabelText(t("fix.time"))).toBeNull();
  // Enter in the search field saves nothing and says nothing
  fireEvent.submit(document.querySelector("form")!);
  expect(alert()).toBe("");
  await pick();
  expect(controls()).toEqual([t("fix.change"), t("fix.save"), t("fix.cancel")]);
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
  state = { laps: [], revision: "2-0", runs: state.runs.map((r) => ({ ...r, id: r.id + 500, lifts: [] })) };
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
  state = { laps: [], revision: "2-0", runs: [run({ lifts: [ride({ ride_id: 77, name: "Parsed anew" })] })] };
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

const rows = () => [...document.querySelectorAll("[data-choices] button")].map((found) => found.textContent);
const found = () => document.querySelector("[data-found]")!.textContent;

test("the picker: all 300 in pages of 50, search over all without accents and case, equal and unnamed lifts, excluded types", async () => {
  lifts = Array.from({ length: 300 }, (_, i) => nearby({ id: i + 1, name: `Lift ${i + 1}`, metres: 40 + i * 10 }));
  lifts[0] = nearby({ id: 1, name: null, type: "chair_lift", metres: 40 });
  lifts[1] = nearby({ id: 2, name: "Étoile", type: "t-bar", metres: 1234, counts: false });
  lifts[2] = nearby({ id: 3, name: "Étoile", type: "gondola", metres: 2000 });
  show();
  await loaded();
  press(ADD);
  await vi.waitFor(() => expect(rows()).toHaveLength(50));
  expect(rows().slice(0, 2)).toEqual(["Unnamed chairliftchairlift · 40 m", "ÉtoileT-bar · 1.2 kmNot counted, by your settings"]);
  const search = screen.getByRole("searchbox", { name: "Search 300 lifts" });
  // Nothing is said before anything is typed
  expect(found()).toBe("");
  // Opening the form opens no keyboard
  expect(document.activeElement).not.toBe(search);
  fireEvent.change(search, { target: { value: "ETOIL" } });
  expect(rows()).toEqual(["ÉtoileT-bar · 1.2 kmNot counted, by your settings", "Étoilegondola · 2.0 km"]);
  expect(found()).toBe("2 lifts found");
  fireEvent.change(search, { target: { value: "lift" } });
  expect(rows()).toHaveLength(50);
  // Also one far past the first page
  fireEvent.change(search, { target: { value: "lift 299" } });
  expect(rows()).toEqual([expect.stringContaining("Lift 299")]);
  fireEvent.change(search, { target: { value: "lift" } });
  // 298 match; the button goes on to the end, then the first new row takes the focus
  expect(found()).toBe("298 lifts found");
  press("Show 50 more");
  // The first of the new rows, not the button that now stands behind them
  expect(document.activeElement).toBe(document.querySelectorAll("[data-choices] button")[50]);
  for (const rest of [50, 50, 50, 48]) press(`Show ${rest} more`);
  expect(rows()).toHaveLength(298);
  expect(screen.queryByRole("button", { name: /^Show / })).toBeNull();
  expect(document.activeElement?.textContent).toContain("Lift 253");
  // A new search starts at the first page again
  fireEvent.change(search, { target: { value: "lif" } });
  expect(rows()).toHaveLength(50);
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
  fireEvent.change(screen.getByRole("searchbox", { name: /^Search \d+ lifts?$/ }), { target: { value: typed } });
  expect(rows()).toHaveLength(1);
  expect(rows()[0]).toContain(name);
  expect(screen.queryByRole("link", { name: /Leave a note there/ })).toBeNull();
});

const asked = (what: string) => reads.filter((path) => path.endsWith(`/100/${what}`)).length;

test("the list is asked for when its button is about to be used, and kept for the next one", async () => {
  show();
  await loaded();
  expect([asked("lifts"), asked("pistes")]).toEqual([0, 0]);
  fireEvent.pointerEnter(button(ADD));
  await vi.waitFor(() => expect(asked("lifts")).toBe(1));
  fireEvent.focus(button(ADD_PISTE));
  await vi.waitFor(() => expect(asked("pistes")).toBe(1));
  press(ADD);
  await vi.waitFor(() => expect(rows()).toHaveLength(2));
  press(t("fix.cancel"));
  press(ADD);
  await vi.waitFor(() => expect(rows()).toHaveLength(2));
  expect(asked("lifts")).toBe(1);
});

test("the frame of the list while it is read, and a later answer doesn't move rows that are shown", async () => {
  show();
  await loaded();
  press(ADD);
  expect(document.querySelector("form [data-frame]")).not.toBeNull();
  await vi.waitFor(() => expect(rows()).toHaveLength(2));
  expect(document.querySelector("[data-frame]")).toBeNull();
  const before = rows();
  lifts = [nearby({ id: 9, name: "Newcomer", metres: 1 }), ...lifts.toReversed()];
  await act(async () => {
    await client.refetchQueries({ queryKey: nearbyQuery(7, 100).queryKey });
    // The answer is drawn a moment after it arrives
    await new Promise((resolve) => setTimeout(resolve, 50));
  });
  expect(client.getQueryData(nearbyQuery(7, 100).queryKey)).toHaveLength(3);
  expect(rows()).toEqual(before);
  // Opened again, it has the newer answer
  press(t("fix.cancel"));
  press(ADD);
  await vi.waitFor(() => expect(rows()).toHaveLength(3));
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

const typePiste = (value: string) => fireEvent.change(screen.getByRole("searchbox", { name: /^Search \d+ pistes?$/ }), { target: { value } });
test("the piste picker: a piste without name and number is found by its lift", async () => {
  const unnamed = { name: null, ref: null, place: { kind: "from" as const, lift: "Sonnbahn" }, length: 2100 };
  pistes = [nearbyPiste({ piste_ids: [15], ...unnamed }), ...Array.from({ length: 60 }, (_, index) => nearbyPiste({ piste_ids: [100 + index], name: `Run ${index}`, ref: null }))];
  show();
  await loaded();
  press(ADD_PISTE);
  await vi.waitFor(() => expect(rows()).not.toEqual([]));
  typePiste("sonnbahn");
  expect(rows()).toEqual(["Piste from Sonnbahnblue · 2.1 km long · 30 m"]);
});

test("the piste picker: by name or number, the number itself first", async () => {
  pistes = [
    nearbyPiste({ piste_ids: [15], name: null, ref: "15" }),
    nearbyPiste({ piste_ids: [1], name: "Area 51", ref: null }),
    nearbyPiste({ piste_ids: [5], name: null, ref: "5" }),
    nearbyPiste({ piste_ids: [50], name: "Kühboden", ref: "50" }),
    nearbyPiste({ piste_ids: [2], name: null, ref: null, difficulty: null, metres: 120 }),
  ];
  show();
  await loaded();
  press(ADD_PISTE);
  await vi.waitFor(() => expect(rows()).toHaveLength(5));
  expect(rows().at(-1)).toContain(t("day.unnamedPiste"));
  expect(rows().at(-1)).toContain("120 m");
  typePiste("5");
  expect(rows().map((text) => /Piste \d+|Kühboden|Area 51/.exec(text!)![0])).toEqual(["Piste 5", "Kühboden", "Piste 15", "Area 51"]);
  expect(found()).toBe("4 pistes found");
  typePiste("kuhbod");
  expect(rows()).toHaveLength(1);
  typePiste("zzz");
  expect(found()).toBe(t("fix.pisteNoMatch"));
});

test("the rides that don't load: a message and another try", async () => {
  readRides = () => refusal(400, "bad_request");
  show();
  const retry = await screen.findByRole("button", { name: "Try again" });
  readRides = () => Response.json(state);
  fireEvent.click(retry);
  expect(await screen.findByText("Sunny Chair")).toBeDefined();
});

test("the link back to the day is above the heading, the first control of the page", async () => {
  show();
  await loaded();
  const up = screen.getByRole("link", { name: t("fix.back") });
  const heading = screen.getByRole("heading", { level: 1 });
  expect(document.querySelector("main a[href], main button, main input, main select")).toBe(up);
  expect(up.compareDocumentPosition(heading) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  expect(document.activeElement).toBe(heading);
});

test("a day that is gone has the link back too", async () => {
  day = null as unknown as typeof day;
  show();
  await screen.findByRole("heading", { level: 1, name: t("day.notFound") });
  expect(screen.getByRole("link", { name: t("fix.back") }).getAttribute("href")).toBe("/days/7");
});

test("Change and Add are buttons, Remove is a red link after Change, and Undo comes after them", async () => {
  show();
  await loaded();
  const [change, remove, add] = [button(CHANGE), button(REMOVE), button(ADD)];
  for (const outlined of [change, add, button(t("fix.addPisteWhat", { time: "09:05" }))]) {
    expect(outlined.classList.contains("border")).toBe(true);
    expect(outlined.classList.contains("underline")).toBe(false);
  }
  expect(remove.classList.contains("text-danger-text")).toBe(true);
  expect(remove.classList.contains("border")).toBe(false);
  // The order of the keyboard
  expect([...change.parentElement!.children]).toEqual([change, remove]);
  press(REMOVE);
  await saying("Lift removed: Sunny Chair, 09:05.");
  const undo = button(t("fix.undo"));
  expect(add.compareDocumentPosition(undo) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
});
