import { focusManager, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { createMemoryRouter, RouterProvider } from "react-router";
import { afterEach, beforeEach, expect, test, vi } from "vitest";

import { type AddedLap, type LapBody, liftPistesQuery, type NearbyLift, type NearbyPiste, type Rides } from "../api/rides";
import { createQueryClient } from "../app/queryClient";
import { t } from "../messages/fix";
import { addedLap, fixDay, nearby, nearbyPiste, ride, rides, run, runPiste } from "./fixtures";
import { FixPage } from "./FixPage";
import { freeTimes } from "./LapForm";

type Sent = { method: string; path: string; revision: string; body: Omit<LapBody, "revision"> | null };

/** A server in memory, as far as laps and the removal of a lift go. `write` answers in place of it. */
let state: Rides;
let lifts: NearbyLift[];
let pistes: Record<number, NearbyPiste[]>;
let sent: Sent[];
let reads: string[];
let write: ((request: Sent) => Response | Promise<Response>) | null;
let readRides: () => Response;
let readPistes: ((liftId: number) => Promise<Response>) | null;
let clock: number;
let nextId: number;

const refusal = (status: number, code: string) => Response.json({ error: { code, message: "", fields: [] } }, { status });
/** A time of day in Zurich, on the day of the fixtures. */
const instant = (time: string, seconds = 0) => new Date(Date.parse(`2026-01-10T${time}:00+01:00`) + seconds * 1000).toISOString();
const seconds = (time: string) => Date.parse(instant(time)) / 1000;

function apply({ method, path, revision, body }: Sent): Response {
  const at = Number(/laps\/(\d+)/.exec(path)?.[1]);
  const rideId = Number(/rides\/lifts\/(\d+)/.exec(path)?.[1]);
  if (at && !state.laps.some((lap) => lap.at === at)) return refusal(404, "not_found");
  if (rideId && !state.runs.some((r) => r.lifts.some((l) => l.ride_id === rideId))) return refusal(404, "not_found");
  if (revision !== state.revision) return refusal(409, "day_changed");
  const { runs, laps } = structuredClone(state);
  let left = laps.filter((lap) => lap.at !== at);
  if (rideId) for (const r of runs) r.lifts = r.lifts.filter((l) => l.ride_id !== rideId);
  if (body) {
    const { time } = body;
    if (left.some((lap) => lap.at === seconds(time))) return refusal(422, "no_room");
    const rows = body.lifts.map((id, index) => {
      const { name, type } = lifts.find((lift) => lift.id === id)!;
      return ride({ ride_id: nextId++, lift_id: id, name, type, at: instant(time, (index * 60) / body.lifts.length), corrected: true });
    });
    const ridden = body.pistes.map(({ piste_ids }) => {
      const { name, ref } = Object.values(pistes).flat().find((piste) => piste.piste_ids.includes(piste_ids[0]!))!;
      return runPiste({ piste_ids, name, ref, ride_ids: piste_ids.map(() => nextId++) });
    });
    if (ridden.length) left = [...left, { at: seconds(time), lifts: rows, pistes: ridden }].toSorted((a, b) => a.at - b.at);
    else (runs.find((r) => Date.parse(r.started_at) > seconds(time) * 1000) ?? runs.at(-1)!).lifts.push(...rows);
  }
  state = { revision: `1-${Number(state.revision.split("-")[1]) + 1}`, runs, laps: left };
  return Response.json(state, { status: method === "POST" ? 201 : 200 });
}

let client: ReturnType<typeof createQueryClient>;

async function show() {
  client = createQueryClient();
  vi.stubGlobal("fetch", async (request: Request) => {
    const url = new URL(request.url);
    if (request.method === "GET") {
      reads.push(url.pathname);
      if (url.pathname.endsWith("/rides")) return readRides();
      const liftId = Number(/lifts\/(\d+)\/pistes/.exec(url.pathname)?.[1]);
      if (liftId) return readPistes ? readPistes(liftId) : Response.json(pistes[liftId] ?? []);
      if (url.pathname.endsWith("/lifts")) return Response.json(lifts);
      return Response.json(fixDay());
    }
    const text = await request.text();
    const { revision, ...body } = text ? JSON.parse(text) : { revision: url.searchParams.get("revision") };
    const found: Sent = { method: request.method, path: url.pathname.replace("/api/v1/days/7/", ""), revision, body: text ? body : null };
    sent.push(found);
    return write ? write(found) : apply(found);
  });
  render(
    <QueryClientProvider client={client}>
      <RouterProvider router={createMemoryRouter([{ path: "/days/:id/fix", element: <FixPage id={7} /> }], { initialEntries: ["/days/7/fix"] })} />
    </QueryClientProvider>,
  );
  await screen.findByRole("button", { name: /^Add (a|another) lap/ });
}

beforeEach(() => {
  // Runs 09:14 to 09:20 and 10:30 to 11:00, a lift before each; the recording lasts from 09:00 to 15:30
  state = rides({
    runs: [
      run(),
      run({
        id: 101,
        from: instant("09:20"),
        started_at: instant("10:30"),
        until: instant("11:00"),
        lifts: [ride({ ride_id: 12, name: "Second Chair", at: instant("10:20") })],
        pistes: [],
      }),
    ],
  });
  lifts = [nearby(), nearby({ id: 1, name: "Sunny Chair", type: "chair_lift", metres: 90 }), nearby({ id: 3, name: "Top Tow", type: "t-bar", metres: 120 })];
  pistes = {
    1: [nearbyPiste({ piste_ids: [5], name: "Home Run", ref: "5" }), nearbyPiste({ piste_ids: [8, 9, 10] })],
    2: [nearbyPiste(), nearbyPiste({ piste_ids: [5], name: "Home Run", ref: "5" }), nearbyPiste({ piste_ids: [6], name: "Back Bowl", ref: "6" })],
  };
  sent = [];
  reads = [];
  write = null;
  readRides = () => Response.json(state);
  readPistes = null;
  clock = 1000;
  nextId = 100;
  vi.spyOn(performance, "now").mockImplementation(() => clock);
});
afterEach(() => {
  cleanup();
  focusManager.setFocused(undefined);
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

const press = (name: string | RegExp) => {
  clock += 1000;
  fireEvent.click(screen.getByRole("button", { name }), { detail: 1 });
};
const said = () => document.querySelector("[data-outcome]")!.textContent;
const saying = (text: string) => vi.waitFor(() => expect(said()).toBe(text));
const focused = () => document.activeElement?.getAttribute("aria-label") ?? document.activeElement?.textContent;
const form = () => document.querySelector("form");
const timeField = () => screen.getByLabelText(t("fix.time")) as HTMLInputElement;
const setTime = (value: string) => {
  fireEvent.change(timeField(), { target: { value } });
  fireEvent.blur(timeField());
};
const step = (name: string) => screen.queryByRole("group", { name });
const [WHEN, LIFT, PISTES] = [t("fix.lapWhen"), t("fix.which"), t("fix.lapPistes")];
const pick = async (name: string) => {
  const row = await within(step(LIFT)!).findByRole("button", { name: new RegExp(`^${name}`) });
  clock += 1000;
  fireEvent.click(row, { detail: 1 });
};
const box = (name: string) => within(step(PISTES)!).findByRole<HTMLInputElement>("checkbox", { name: new RegExp(name) });
const tick = async (name: string) => fireEvent.click(await box(name));
const pisteRows = () => [...step(PISTES)!.querySelectorAll("label .block.font-semibold")].map((found) => found.textContent);
const tickedRows = () => [...step(PISTES)!.querySelectorAll("label:has(:checked) .block.font-semibold")].map((found) => found.textContent);
const cards = () => [...document.querySelectorAll("[data-lap], [data-run]")].map((card) => (card.hasAttribute("data-lap") ? "lap " : "run ") + card.querySelector("h2 [aria-hidden]")!.textContent);
const wrong = () => [...document.querySelectorAll("form [role=alert]")].map((found) => found.textContent).join("");
const UNDO = t("fix.undo");
const undo = async () => {
  press(UNDO);
  await saying(t("fix.undone"));
};
const readAgain = async () => {
  await act(async () => void focusManager.setFocused(false));
  await act(async () => void focusManager.setFocused(true));
};

/** Opens the form and fills it. */
async function fill(time: string, liftNames = ["Far Gondola"], pisteNames = ["Long Run"]) {
  press(/^Add (a|another) lap/);
  setTime(time);
  for (const [index, name] of liftNames.entries()) {
    if (index) press(t("fix.lapNextLift"));
    await pick(name);
  }
  for (const name of pisteNames) await tick(name);
}

test("before the start, in a gap and after the end, three in a row: each card where it belongs, each in one write", async () => {
  await show();
  expect(cards()).toEqual(["run 09:05", "run 10:20"]);
  expect(screen.getByRole("button", { name: t("fix.lapAdd") })).toBeDefined();
  await fill("08:40");
  expect(document.getElementById(timeField().getAttribute("aria-describedby")!.split(" ")[1]!)!.textContent).toBe(
    "Free: before 09:05, 09:21 to 10:19, after 11:00. It only sets the order.",
  );
  press(t("fix.save"));
  await saying("Lap added: 08:40.");
  expect(sent).toEqual([{ method: "POST", path: "laps", revision: "1-0", body: { time: "08:40", lifts: [2], pistes: [{ piste_ids: [8, 9] }] } }]);
  await fill("09:45");
  press(t("fix.save"));
  await saying("Lap added: 09:45.");
  await fill("15:50");
  press(t("fix.save"));
  await saying("Lap added: 15:50.");
  expect(cards()).toEqual(["lap 08:40", "run 09:05", "lap 09:45", "run 10:20", "lap 15:50"]);
  const card = document.querySelector<HTMLElement>("[data-lap]")!;
  expect([...card.querySelectorAll("ul .block.font-semibold")].map((found) => found.textContent)).toEqual(["Far Gondola", "Long Run"]);
  expect(within(card).getByText(t("fix.lapYours"))).toBeDefined();
  expect(within(card).getAllByRole("button").map((found) => found.textContent)).toEqual([t("fix.lapEdit"), t("fix.lapRemove")]);
  expect(screen.getByRole("button", { name: t("fix.lapAddNext") })).toBeDefined();
  await undo();
  expect(sent.at(-1)).toEqual({ method: "DELETE", path: `laps/${seconds("15:50")}`, revision: "1-3", body: null });
  expect(cards()).toEqual(["lap 08:40", "run 09:05", "lap 09:45", "run 10:20"]);
  await vi.waitFor(() => expect(focused()).toBe(`+${t("fix.lapAddNext")}`.slice(1)));
});

test("the form: nothing filled in, and each step opens once the one before is answered", async () => {
  await show();
  press(t("fix.lapAdd"));
  expect(focused()).toBe(t("fix.lapAdd"));
  expect(timeField().value).toBe("");
  expect([step(WHEN), step(LIFT), step(PISTES)].map(Boolean)).toEqual([true, false, false]);
  expect(screen.queryByRole("button", { name: t("fix.save") })).toBeNull();
  // Half typed: not judged yet
  fireEvent.change(timeField(), { target: { value: "09:01" } });
  fireEvent.change(timeField(), { target: { value: "09:15" } });
  expect([wrong(), step(LIFT)]).toEqual(["", null]);
  fireEvent.blur(timeField());
  expect(wrong()).toBe("That time isn't free. The nearest free times are 09:13 and 09:21.");
  expect(step(LIFT)).toBeNull();
  setTime("09:45");
  expect(wrong()).toBe("");
  await pick("Far Gondola");
  // The lifts of the run that follows
  expect(reads.filter((path) => path.endsWith("/lifts"))).toEqual(["/api/v1/days/7/runs/101/lifts"]);
  expect(focused()).toBe("Change lift 1: Far Gondola");
  expect(step(PISTES)).not.toBeNull();
  expect(screen.getByText(t("fix.lapCounts"))).toBeDefined();
  expect(form()!.querySelectorAll("[data-ticked]")[0]!.textContent).toBe("");
  await tick("Long Run");
  expect(form()!.querySelector("[data-ticked]")!.textContent).toBe("1 piste ticked");
  fireEvent.keyDown(form()!, { key: "Escape" });
  expect(form()).toBeNull();
  await vi.waitFor(() => expect(document.activeElement!.id).toBe("fix-add-lap"));
  expect(sent).toEqual([]);
});

test("a time that is typed without leaving the field counts a moment later", async () => {
  await show();
  press(t("fix.lapAdd"));
  fireEvent.change(timeField(), { target: { value: "15:50" } });
  expect(step(LIFT)).toBeNull();
  await vi.waitFor(() => expect(step(LIFT)).not.toBeNull(), 2000);
});

test("several lifts, changed and taken out, and pistes in the order of ticking", async () => {
  await show();
  await fill("08:40", ["Far Gondola", "Sunny Chair"], ["Long Run", "Home Run"]);
  press(t("fix.lapNextLift"));
  // Two ways out of the search: back, or a choice
  press(t("fix.lapKeepLifts"));
  expect(focused()).toBe(t("fix.lapNextLift"));
  press(t("fix.lapNextLift"));
  await pick("Top Tow");
  expect(screen.queryByRole("button", { name: t("fix.lapNextLift") })).toBeNull();
  press("Take out lift 3: Top Tow");
  press("Change lift 1: Far Gondola");
  await pick("Top Tow");
  press("Take out lift 2: Sunny Chair");
  press(t("fix.lapNextLift"));
  await pick("Sunny Chair");
  press(t("fix.save"));
  await saying("Lap added: 08:40.");
  expect(sent[0]!.body).toEqual({ time: "08:40", lifts: [3, 1], pistes: [{ piste_ids: [8, 9, 10] }, { piste_ids: [5] }] });
});

test("the last lift taken out: the search is there again and has the focus, the ticks stay", async () => {
  await show();
  await fill("08:40");
  press("Take out lift 1: Far Gondola");
  expect(document.activeElement!.getAttribute("type")).toBe("search");
  expect(screen.queryByRole("button", { name: t("fix.save") })).toBeNull();
  await pick("Sunny Chair");
  await box("Home Run");
  expect(tickedRows()).toEqual(["Long Run"]);
});

test("with another last lift the ticks stay and stand first; a tick moves no row", async () => {
  await show();
  await fill("08:40", ["Far Gondola"], ["Back Bowl"]);
  expect(pisteRows()).toEqual(["Long Run", "Home Run", "Back Bowl"]);
  await tick("Long Run");
  expect(pisteRows()).toEqual(["Long Run", "Home Run", "Back Bowl"]);
  let answer: () => void;
  readPistes = (liftId) => new Promise((resolve) => (answer = () => resolve(Response.json(pistes[liftId]))));
  press(t("fix.lapNextLift"));
  await pick("Sunny Chair");
  // Also while the list is read; the piste that both lists have is one row
  await vi.waitFor(() => expect(pisteRows()).toEqual(["Back Bowl", "Long Run"]));
  expect(tickedRows()).toEqual(["Back Bowl", "Long Run"]);
  await act(async () => answer());
  await box("Home Run");
  expect(pisteRows()).toEqual(["Back Bowl", "Long Run", "Home Run"]);
  await tick("Back Bowl");
  expect(pisteRows()).toEqual(["Back Bowl", "Long Run", "Home Run"]);
  press(t("fix.save"));
  await saying("Lap added: 08:40.");
  expect(sent[0]!.body!.pistes).toEqual([{ piste_ids: [8, 9] }]);
});

test("a late list moves no rows and drops no ticks", async () => {
  await show();
  await fill("08:40", ["Far Gondola"], ["Home Run"]);
  const before = pisteRows();
  pistes[2] = [nearbyPiste({ piste_ids: [77], name: "Newcomer" }), ...pistes[2]!.toReversed()];
  state = { ...state, revision: "1-4" };
  await readAgain();
  await act(async () => {
    await client.refetchQueries({ queryKey: liftPistesQuery(7, 2).queryKey });
    await new Promise((resolve) => setTimeout(resolve, 30));
  });
  expect(client.getQueryData(liftPistesQuery(7, 2).queryKey)).toHaveLength(4);
  expect(pisteRows()).toEqual(before);
  expect(tickedRows()).toEqual(["Home Run"]);
});

test("many pistes: ten rows, a search over all, a tick from far down stays in sight, ten ticks at most", async () => {
  pistes[2] = Array.from({ length: 40 }, (_, i) => nearbyPiste({ piste_ids: [500 + i], name: `Slope ${i + 1}!`, ref: null }));
  await show();
  await fill("08:40", ["Far Gondola"], []);
  await box("Slope 1!");
  expect(pisteRows()).toHaveLength(10);
  const search = screen.getByRole("searchbox", { name: "Search 40 pistes" });
  fireEvent.change(search, { target: { value: "slope 33" } });
  expect(pisteRows()).toEqual(["Slope 33!"]);
  expect(form()!.querySelector("[data-found]")!.textContent).toBe("1 piste found");
  // Enter in the search saves nothing
  expect(fireEvent.keyDown(search, { key: "Enter" })).toBe(false);
  await tick("Slope 33!");
  fireEvent.change(search, { target: { value: "" } });
  expect(pisteRows().at(-1)).toBe("Slope 33!");
  press("Show 10 more");
  expect(pisteRows()).toHaveLength(21);
  expect(document.activeElement).toBe(await box("Slope 11!"));
  for (let i = 1; i < 10; i += 1) await tick(`Slope ${i}!`);
  expect(form()!.querySelector("[data-ticked]")!.textContent).toBe("10 pistes ticked. A lap takes no more.");
  expect((await box("Slope 12!")).disabled).toBe(true);
  expect((await box("Slope 33!")).disabled).toBe(false);
  // Unticked it stays where it is
  await tick("Slope 33!");
  expect(pisteRows()).toHaveLength(21);
  expect((await box("Slope 12!")).disabled).toBe(false);
  press(t("fix.save"));
  await saying("Lap added: 08:40.");
  expect(sent).toHaveLength(1);
  expect(sent[0]!.body!.pistes).toHaveLength(9);
});

const EDIT = t("fix.lapEditWhat", { time: "08:40" });
const REMOVE = t("fix.lapRemoveWhat", { time: "08:40" });
const OLD = { time: "08:40", lifts: [2], pistes: [{ piste_ids: [8, 9] }] };

test("a lap changed: the form is filled, one write, and Undo puts the old one back", async () => {
  state = { ...state, laps: [addedLap()] };
  await show();
  press(EDIT);
  expect(document.querySelector("[data-lap] form")).not.toBeNull();
  expect(focused()).toBe(t("fix.lapEdit"));
  expect(timeField().value).toBe("08:40");
  // Its own minute is free for it
  expect(form()!.textContent).toContain("Free: before 09:05,");
  await box("Home Run");
  expect(tickedRows()).toEqual(["Long Run"]);
  expect(pisteRows()).toEqual(["Long Run", "Home Run", "Back Bowl"]);
  await tick("Home Run");
  setTime("15:50");
  press(t("fix.save"));
  await saying("Lap changed: 15:50.");
  expect(sent).toEqual([{ method: "PUT", path: `laps/${seconds("08:40")}`, revision: "1-0", body: { time: "15:50", lifts: [2], pistes: [{ piste_ids: [8, 9] }, { piste_ids: [5] }] } }]);
  expect(cards()).toEqual(["run 09:05", "run 10:20", "lap 15:50"]);
  await vi.waitFor(() => expect(focused()).toBe(t("fix.lapEditWhat", { time: "15:50" })));
  await undo();
  expect(sent[1]).toEqual({ method: "PUT", path: `laps/${seconds("15:50")}`, revision: "1-1", body: OLD });
  expect(cards()).toEqual(["lap 08:40", "run 09:05", "run 10:20"]);
  await vi.waitFor(() => expect(focused()).toBe(EDIT));
});

test("a lap saved as it was writes nothing", async () => {
  state = { ...state, laps: [addedLap()] };
  await show();
  press(EDIT);
  await box("Home Run");
  press(t("fix.save"));
  expect(form()).toBeNull();
  expect(sent).toEqual([]);
  await vi.waitFor(() => expect(focused()).toBe(EDIT));
});

test("a lap removed at once as a whole, and put back", async () => {
  state = { ...state, laps: [addedLap()] };
  await show();
  press(REMOVE);
  await saying("Lap removed: 08:40.");
  expect(sent[0]).toEqual({ method: "DELETE", path: `laps/${seconds("08:40")}`, revision: "1-0", body: null });
  expect(cards()).toEqual(["run 09:05", "run 10:20"]);
  await vi.waitFor(() => expect(focused()).toBe(UNDO));
  await undo();
  expect(sent[1]).toEqual({ method: "POST", path: "laps", revision: "1-1", body: OLD });
  expect(cards()).toEqual(["lap 08:40", "run 09:05", "run 10:20"]);
});

test("cards stay after a write of something else", async () => {
  state = { ...state, laps: [addedLap()] };
  await show();
  press(t("fix.removeWhat", { name: "Second Chair", time: "10:20" }));
  await saying("Lift removed: Second Chair, 10:20.");
  expect(cards()[0]).toBe("lap 08:40");
});

const liftsShown = () => [...document.querySelectorAll("[data-ride] .block.font-semibold")].map((found) => found.textContent);
const ONLY_LIFTS = "Lifts saved: 08:40. Without a piste it isn't a lap of its own, so they stand with a run.";

test("without pistes: the lifts stand in a run, the message says so, and one tap removes both, each at the last revision", async () => {
  await show();
  await fill("08:40", ["Far Gondola", "Sunny Chair"], []);
  press(t("fix.save"));
  await saying(ONLY_LIFTS);
  expect(sent[0]!.body).toEqual({ time: "08:40", lifts: [2, 1], pistes: [] });
  expect(document.querySelector("[data-lap]")).toBeNull();
  expect(liftsShown()).toEqual(["Sunny Chair", "Far Gondola", "Sunny Chair", "Second Chair"]);
  await vi.waitFor(() => expect(document.activeElement!.id).toBe("fix-change-100"));
  await undo();
  expect(sent.slice(1).map(({ method, path, revision }) => [method, path, revision])).toEqual([
    ["DELETE", "rides/lifts/100", "1-1"],
    ["DELETE", "rides/lifts/101", "1-2"],
  ]);
  expect(liftsShown()).toEqual(["Sunny Chair", "Second Chair"]);
});

test("a lap changed to one without pistes: Undo removes its lifts and puts the old lap back", async () => {
  state = { ...state, laps: [addedLap()] };
  await show();
  press(EDIT);
  await tick("Long Run");
  press(t("fix.save"));
  await saying("Lifts saved: 08:40. Without a piste it isn't a lap of its own, so they stand with a run.");
  expect(cards()).toEqual(["run 09:05", "run 10:20"]);
  await undo();
  expect(sent.slice(1)).toEqual([
    { method: "DELETE", path: "rides/lifts/100", revision: "1-1", body: null },
    { method: "POST", path: "laps", revision: "1-2", body: OLD },
  ]);
  expect(cards()).toEqual(["lap 08:40", "run 09:05", "run 10:20"]);
});

test("an Undo of several writes that fails in between keeps the rest", async () => {
  state = { ...state, laps: [addedLap()] };
  await show();
  press(EDIT);
  await tick("Long Run");
  press(t("fix.save"));
  await vi.waitFor(() => expect(said()).toMatch(/^Lifts saved/));
  write = (request) => (request.method === "POST" ? refusal(500, "server_error") : apply(request));
  press(UNDO);
  await saying(`${t("fix.partUndone")} ${t("fix.server")}`);
  expect(liftsShown()).toEqual(["Sunny Chair", "Second Chair"]);
  write = null;
  press(t("fix.undoLast"));
  await saying(t("fix.undone"));
  expect(sent.filter(({ method }) => method === "DELETE")).toHaveLength(1);
  expect(state.laps.map((lap) => lap.at)).toEqual([seconds("08:40")]);
});

/** The server does the write, and neither its answer nor the day afterwards arrives. */
function loseAnswers() {
  write = (request) => {
    apply(request);
    return Promise.reject(new TypeError("Failed to fetch"));
  };
  readRides = () => refusal(400, "bad_request");
}
function connected() {
  write = null;
  readRides = () => Response.json(state);
}

test("an Undo of several writes whose first answer gets lost goes on with the rest", async () => {
  await show();
  await fill("08:40", ["Far Gondola", "Sunny Chair"], []);
  press(t("fix.save"));
  await saying(ONLY_LIFTS);
  loseAnswers();
  press(UNDO);
  await saying(t("fix.offline"));
  connected();
  await readAgain();
  await saying(t("fix.partUndone"));
  press(t("fix.undoLast"));
  await saying(t("fix.undone"));
  expect(liftsShown()).toEqual(["Sunny Chair", "Second Chair"]);
});

test("two taps on Save write once", async () => {
  await show();
  await fill("08:40");
  const save = screen.getByRole("button", { name: t("fix.save") });
  clock += 1000;
  act(() => {
    fireEvent.click(save, { detail: 1 });
    fireEvent.click(save, { detail: 2 });
  });
  await saying("Lap added: 08:40.");
  expect(sent).toHaveLength(1);
  expect(state.laps).toHaveLength(1);
});

test.each([
  ["with pistes", ["Long Run"], "Lap added: 08:40.", 1],
  ["without pistes", [], "Lifts saved: 08:40. Without a piste it isn't a lap of its own, so they stand with a run.", 0],
])("a lost answer and a second try give one lap, %s, and Undo takes it back", async (_, ticks, outcome, count) => {
  await show();
  await fill("08:40", ["Far Gondola"], ticks);
  loseAnswers();
  press(t("fix.save"));
  await vi.waitFor(() => expect(wrong()).toBe(t("fix.offline")));
  expect(timeField().value).toBe("08:40");
  connected();
  press(t("fix.save"));
  await saying(outcome);
  expect(form()).toBeNull();
  expect(state.laps).toHaveLength(count);
  await undo();
  expect(state.laps).toEqual([]);
  expect(liftsShown()).toEqual(["Sunny Chair", "Second Chair"]);
});

test("a lost answer, and then the day is read: told as added, not its time as taken", async () => {
  await show();
  await fill("08:40");
  loseAnswers();
  press(t("fix.save"));
  await vi.waitFor(() => expect(wrong()).toBe(t("fix.offline")));
  connected();
  await readAgain();
  await saying("Lap added: 08:40.");
  expect([form(), cards().length, sent.length]).toEqual([null, 3, 1]);
});

test("a change whose answer got lost is told once the day is read, and Undo gives the lap of before", async () => {
  state = { ...state, laps: [addedLap()] };
  await show();
  press(EDIT);
  setTime("08:50");
  loseAnswers();
  press(t("fix.save"));
  await vi.waitFor(() => expect(wrong()).toBe(t("fix.offline")));
  connected();
  press(t("fix.save"));
  await saying("Lap changed: 08:50.");
  await undo();
  expect(sent.at(-1)).toMatchObject({ method: "PUT", path: `laps/${seconds("08:50")}`, body: OLD });
});

const LOOSE = t("fix.lapLoose", { time: "08:40" });
const pause = () => new Promise((resolve) => setTimeout(resolve, 30));

test("an Undo of several writes that meets a day changed elsewhere says that a part is undone", async () => {
  state = { ...state, laps: [addedLap()] };
  await show();
  press(EDIT);
  await tick("Long Run");
  press(t("fix.save"));
  await vi.waitFor(() => expect(said()).toMatch(/^Lifts saved/));
  write = (request) => {
    const answer = apply(request);
    // Another device, right after the first of the two
    state = { ...state, revision: "1-9" };
    return answer;
  };
  press(UNDO);
  await saying(`${t("fix.partUndone")} ${t("fix.dayChanged")}`);
  expect(screen.queryByRole("button", { name: /Undo/ })).toBeNull();
});

test("a lap changed elsewhere and read since the form was opened isn't overwritten unsaid, and Undo gives that one", async () => {
  state = { ...state, laps: [addedLap()] };
  await show();
  press(EDIT);
  await tick("Home Run");
  const theirs = [...addedLap().pistes, runPiste({ piste_ids: [6], name: "Back Bowl", ref: "6" })];
  state = { ...state, revision: "1-7", laps: [addedLap({ pistes: theirs })] };
  await readAgain();
  await pause();
  press(t("fix.save"));
  await vi.waitFor(() => expect(wrong()).toBe(t("fix.dayChanged")));
  expect(sent).toEqual([]);
  expect(tickedRows()).toEqual(["Long Run", "Home Run"]);
  press(t("fix.save"));
  await saying("Lap changed: 08:40.");
  await undo();
  expect(sent.at(-1)!.body!.pistes).toEqual([{ piste_ids: [8, 9] }, { piste_ids: [6] }]);
});

test("the same told by a 409: the next save goes through, and Undo gives the other one's lap", async () => {
  state = { ...state, laps: [addedLap()] };
  await show();
  press(EDIT);
  await tick("Home Run");
  state = { ...state, revision: "1-7", laps: [addedLap({ pistes: [runPiste({ piste_ids: [6], name: "Back Bowl", ref: "6" })] })] };
  press(t("fix.save"));
  await vi.waitFor(() => expect(wrong()).toBe(t("fix.dayChanged")));
  press(t("fix.save"));
  await saying("Lap changed: 08:40.");
  expect(sent).toHaveLength(2);
  await undo();
  expect(sent.at(-1)!.body!.pistes).toEqual([{ piste_ids: [6] }]);
});

test("Undo with the form of the moved lap open closes it and says Undone", async () => {
  state = { ...state, laps: [addedLap()] };
  await show();
  press(EDIT);
  setTime("08:50");
  press(t("fix.save"));
  await saying("Lap changed: 08:50.");
  press(t("fix.lapEditWhat", { time: "08:50" }));
  await undo();
  await pause();
  expect(said()).toBe(t("fix.undone"));
  expect([form(), cards()[0]]).toEqual([null, "lap 08:40"]);
});

test.each(["08:50", "08:40"])("a lost answer, then an edited form with the time %s: said, and it goes on as a change of the one lap", async (time) => {
  await show();
  await fill("08:40");
  loseAnswers();
  press(t("fix.save"));
  await vi.waitFor(() => expect(wrong()).toBe(t("fix.offline")));
  connected();
  setTime(time);
  await tick("Home Run");
  press(t("fix.save"));
  await vi.waitFor(() => expect(wrong()).toBe("An earlier try was saved: 08:40. Save again to change it."));
  expect(document.querySelector("[data-lap] form")).not.toBeNull();
  expect(timeField().value).toBe(time);
  expect(state.laps).toHaveLength(1);
  press(t("fix.save"));
  await saying(`Lap changed: ${time}.`);
  expect(sent.at(-1)).toMatchObject({ method: "PUT", path: `laps/${seconds("08:40")}`, body: { time, pistes: [{ piste_ids: [8, 9] }, { piste_ids: [5] }] } });
  expect(state.laps).toHaveLength(1);
  await undo();
  expect(state.laps.map((lap) => [lap.at, lap.pistes.length])).toEqual([[seconds("08:40"), 1]]);
});

test("two tries without an answer, the second edited: the first is found", async () => {
  await show();
  await fill("08:40");
  loseAnswers();
  press(t("fix.save"));
  await vi.waitFor(() => expect(wrong()).toBe(t("fix.offline")));
  setTime("08:50");
  press(t("fix.save"));
  await vi.waitFor(() => expect(sent).toHaveLength(2));
  await vi.waitFor(() => expect(wrong()).toBe(t("fix.offline")));
  connected();
  await readAgain();
  await vi.waitFor(() => expect(wrong()).toMatch(/^An earlier try was saved: 08:40/));
  press(t("fix.save"));
  await saying("Lap changed: 08:50.");
  expect(state.laps.map((lap) => lap.at)).toEqual([seconds("08:50")]);
});

test("a change that arrived unanswered, then edited: it goes on from there", async () => {
  state = { ...state, laps: [addedLap()] };
  await show();
  press(EDIT);
  setTime("08:50");
  loseAnswers();
  press(t("fix.save"));
  await vi.waitFor(() => expect(wrong()).toBe(t("fix.offline")));
  connected();
  setTime("08:55");
  press(t("fix.save"));
  await vi.waitFor(() => expect(wrong()).toMatch(/^An earlier try was saved: 08:50/));
  press(t("fix.save"));
  await saying("Lap changed: 08:55.");
  expect(state.laps.map((lap) => lap.at)).toEqual([seconds("08:55")]);
});

test("lifts without pistes that arrived unanswered, then edited: said, with their Undo", async () => {
  await show();
  await fill("08:40", ["Far Gondola"], []);
  loseAnswers();
  press(t("fix.save"));
  await vi.waitFor(() => expect(wrong()).toBe(t("fix.offline")));
  connected();
  await tick("Long Run");
  press(t("fix.save"));
  await vi.waitFor(() => expect(wrong()).toBe(LOOSE));
  // "Annuler" is also the French Cancel of the form: the button says what it undoes
  expect(screen.getByRole("button", { name: t("fix.undoLast") })).toBeDefined();
  expect(tickedRows()).toEqual(["Long Run"]);
  // Said again, whatever the time: the lift would count twice
  press(t("fix.save"));
  expect(wrong()).toBe(LOOSE);
  setTime("08:41");
  expect(wrong()).toBe("");
  press(t("fix.save"));
  expect(wrong()).toBe(LOOSE);
  expect(sent).toHaveLength(2);
  setTime("08:40");
  press(t("fix.save"));
  press(/^Undo/);
  await saying(t("fix.undone"));
  expect(wrong()).toBe("");
  press(t("fix.save"));
  await saying("Lap added: 08:40.");
  expect(state.laps).toHaveLength(1);
  expect(liftsShown()).toEqual(["Sunny Chair", "Second Chair"]);
});

test("the same for a lap that has lost its pistes: after Undo the form changes that lap again", async () => {
  state = { ...state, laps: [addedLap()] };
  await show();
  press(EDIT);
  await tick("Long Run");
  loseAnswers();
  press(t("fix.save"));
  await vi.waitFor(() => expect(wrong()).toBe(t("fix.offline")));
  connected();
  await tick("Home Run");
  press(t("fix.save"));
  await vi.waitFor(() => expect(wrong()).toBe(LOOSE));
  press(/^Undo/);
  await saying(t("fix.undone"));
  await vi.waitFor(() => expect(document.querySelector("[data-lap] form")).not.toBeNull());
  expect([wrong(), ...tickedRows()]).toEqual(["", "Home Run"]);
  press(t("fix.save"));
  await saying("Lap changed: 08:40.");
  expect(sent.at(-1)!.method).toBe("PUT");
  expect(state.laps.map((lap) => lap.pistes.map((piste) => piste.name))).toEqual([["Home Run"]]);
});

test.each([
  ["500", () => refusal(500, "server"), t("fix.server")],
  ["no signal", () => Promise.reject(new TypeError("Failed to fetch")), t("fix.offline")],
])("a save that fails with %s doesn't hide that the lap was changed elsewhere", async (_, answer, text) => {
  state = { ...state, laps: [addedLap()] };
  await show();
  press(EDIT);
  await tick("Home Run");
  const back = runPiste({ piste_ids: [6], name: "Back Bowl", ref: "6" });
  write = () => {
    state = { ...state, revision: "1-7", laps: [addedLap({ pistes: [back] })] };
    return answer();
  };
  press(t("fix.save"));
  await vi.waitFor(() => expect(wrong()).toBe(text));
  write = null;
  await readAgain();
  await pause();
  press(t("fix.save"));
  await vi.waitFor(() => expect(wrong()).toBe(t("fix.dayChanged")));
  expect(sent).toHaveLength(1);
  expect(state.laps[0]!.pistes).toEqual([back]);
  press(t("fix.save"));
  await saying("Lap changed: 08:40.");
});

test("an unanswered change that is taken back in the form is sent, as the first can still arrive", async () => {
  state = { ...state, laps: [addedLap()] };
  await show();
  press(EDIT);
  await tick("Home Run");
  write = () => Promise.reject(new TypeError("Failed to fetch"));
  press(t("fix.save"));
  await vi.waitFor(() => expect(wrong()).toBe(t("fix.offline")));
  write = null;
  await tick("Home Run");
  press(t("fix.save"));
  await saying("Lap changed: 08:40.");
  expect(sent.map(({ body }) => body!.pistes.length)).toEqual([2, 1]);
});

test.each(["of its lap", "of something else"])("an Undo %s that fails keeps the open form, and one that works closes it only if its lap has changed", async (which) => {
  const own = which === "of its lap";
  state = { ...state, laps: [addedLap(), addedLap({ at: seconds("09:45") })] };
  await show();
  if (own) {
    press(EDIT);
    setTime("08:50");
    press(t("fix.save"));
    await saying("Lap changed: 08:50.");
  } else {
    press(t("fix.lapRemoveWhat", { time: "09:45" }));
    await saying("Lap removed: 09:45.");
  }
  press(t("fix.lapEditWhat", { time: own ? "08:50" : "08:40" }));
  setTime("08:55");
  await tick("Home Run");
  write = () => refusal(500, "server");
  press(UNDO);
  await saying(t("fix.server"));
  expect([timeField().value, ...tickedRows()]).toEqual(["08:55", "Long Run", "Home Run"]);
  write = null;
  press(/^Undo/);
  await saying(t("fix.undone"));
  await pause();
  expect(said()).toBe(t("fix.undone"));
  expect(screen.queryByLabelText<HTMLInputElement>(t("fix.time"))?.value).toBe(own ? undefined : "08:55");
});

test("a try of a form that was cancelled isn't taken over by the next form", async () => {
  await show();
  await fill("08:40");
  loseAnswers();
  press(t("fix.save"));
  await vi.waitFor(() => expect(wrong()).toBe(t("fix.offline")));
  press(t("fix.cancel"));
  connected();
  await fill("09:45");
  await readAgain();
  await vi.waitFor(() => expect(cards()).toHaveLength(3));
  press(t("fix.save"));
  await saying("Lap added: 09:45.");
  expect(state.laps.map((lap) => lap.at)).toEqual([seconds("08:40"), seconds("09:45")]);
});

const tap = (name: string, y: number) => fireEvent.click(screen.getByRole("button", { name }), { detail: 1, clientX: 100, clientY: y });

test("the second tap of a double tap does nothing in the form that it opened, nor on the button that comes back", async () => {
  await show();
  tap(t("fix.lapAdd"), 200);
  clock += 100;
  tap(t("fix.cancel"), 210);
  expect(form()).not.toBeNull();
  clock += 500;
  tap(t("fix.cancel"), 210);
  expect(form()).toBeNull();
  clock += 100;
  tap(t("fix.lapAdd"), 205);
  expect(form()).toBeNull();
});

test("a cancelled form's try that arrived doesn't hide why the next form isn't saved", async () => {
  await show();
  await fill("08:40");
  loseAnswers();
  press(t("fix.save"));
  await vi.waitFor(() => expect(wrong()).toBe(t("fix.offline")));
  press(t("fix.cancel"));
  await fill("09:45");
  // Reads work again, the write is refused
  connected();
  write = () => refusal(422, "no_room");
  await readAgain();
  press(t("fix.save"));
  await vi.waitFor(() => expect(wrong()).toBe(t("fix.noRoom")));
});

test("the lifts are those of the run that follows the time", async () => {
  await show();
  await fill("08:40", ["Far Gondola"], []);
  expect(reads.filter((path) => path.endsWith("/lifts"))).toEqual(["/api/v1/days/7/runs/100/lifts"]);
});

test("409: the entries stay, Undo goes, nothing is overwritten, and the next save has the new revision", async () => {
  state = { ...state, laps: [addedLap()] };
  await show();
  press(REMOVE);
  await saying("Lap removed: 08:40.");
  await fill("09:45", ["Far Gondola"], ["Home Run"]);
  const other: AddedLap = addedLap({ at: seconds("08:10") });
  state = { ...state, revision: "1-9", laps: [other] };
  press(t("fix.save"));
  await vi.waitFor(() => expect(wrong()).toBe(t("fix.dayChanged")));
  expect(screen.queryByRole("button", { name: /Undo/ })).toBeNull();
  expect(timeField().value).toBe("09:45");
  expect(tickedRows()).toEqual(["Home Run"]);
  expect(state.laps).toEqual([other]);
  press(t("fix.save"));
  await saying("Lap added: 09:45.");
  expect(sent.at(-1)!.revision).toBe("1-9");
  expect(cards()).toEqual(["lap 08:10", "run 09:05", "lap 09:45", "run 10:20"]);
});

test.each([
  ["no_room", 422, t("fix.noRoom")],
  ["day_busy", 409, t("fix.busy")],
  ["server_error", 500, t("fix.server")],
])("refused with %s: said, and the entries stay", async (code, status, text) => {
  write = () => refusal(status, code);
  await show();
  await fill("08:40");
  press(t("fix.save"));
  await vi.waitFor(() => expect(wrong()).toBe(text));
  expect(document.activeElement === timeField()).toBe(code === "no_room");
  expect(tickedRows()).toEqual(["Long Run"]);
  // Any entry takes the message away
  setTime("08:41");
  expect(wrong()).toBe("");
});

test("a time that is taken by the time of the save is told at the field", async () => {
  await show();
  await fill("08:40");
  setTime("10:45");
  press(t("fix.save"));
  expect(wrong()).toBe("That time isn't free. The nearest free times are 10:29 and 11:01.");
  expect(document.activeElement).toBe(timeField());
  setTime("");
  press(t("fix.save"));
  expect(wrong()).toBe(t("fix.noTime"));
  expect(sent).toEqual([]);
});

test("a map that has changed: the ticks go, the pistes are read again, the rest stays", async () => {
  write = () => {
    pistes[2] = [nearbyPiste({ piste_ids: [88], name: "Recut Run" })];
    return refusal(422, "not_one_piste");
  };
  await show();
  await fill("08:40");
  press(t("fix.save"));
  await vi.waitFor(() => expect(wrong()).toBe(t("fix.lapNotOne")));
  await box("Recut Run");
  expect(pisteRows()).toEqual(["Recut Run"]);
  expect(tickedRows()).toEqual([]);
  expect(timeField().value).toBe("08:40");
});

test("404: a lap that is gone closes its form and says so, by change and by remove", async () => {
  state = { ...state, laps: [addedLap()] };
  await show();
  press(EDIT);
  await tick("Home Run");
  state = { ...state, revision: "1-5", laps: [addedLap({ at: seconds("08:10") })] };
  press(t("fix.save"));
  await saying(t("fix.lapGone"));
  expect(form()).toBeNull();
  expect(cards()[0]).toBe("lap 08:10");
  state = { ...state, revision: "1-6", laps: [] };
  press(t("fix.lapRemoveWhat", { time: "08:10" }));
  await saying(t("fix.lapGone"));
  expect(cards()).toEqual(["run 09:05", "run 10:20"]);
});

test("a lap that can't be put back: said, and Undo goes", async () => {
  state = { ...state, laps: [addedLap()] };
  await show();
  press(REMOVE);
  await saying("Lap removed: 08:40.");
  write = () => refusal(422, "no_room");
  press(UNDO);
  await saying(t("fix.lapCantPutBack"));
  expect(screen.queryByRole("button", { name: /Undo/ })).toBeNull();
});

test("a lift put where a lap is: told at the field", async () => {
  await show();
  press(t("fix.addWhat", { time: "10:20" }));
  fireEvent.click(await screen.findByRole("button", { name: /^Far Gondola/ }));
  write = () => refusal(422, "no_room");
  press(t("fix.save"));
  await vi.waitFor(() => expect(wrong()).toBe(t("fix.noRoom")));
  expect(document.activeElement).toBe(timeField());
});

test("a run whose lift is from before the lap in front of it shows its recorded start", async () => {
  state = { ...state, laps: [addedLap({ at: seconds("10:25") })] };
  await show();
  expect(cards()).toEqual(["run 09:05", "lap 10:25", "run 10:30"]);
  expect(screen.getByRole("button", { name: t("fix.addWhat", { time: "10:30" }) })).toBeDefined();
});

test("a stored answer from before there were laps", async () => {
  const { laps: _, ...old } = state;
  readRides = () => Response.json(old);
  await show();
  expect(cards()).toEqual(["run 09:05", "run 10:20"]);
});

const at = (value: string) => new Date(value).toISOString();
test.each([
  ["past midnight, nearest to the recording", "Europe/Zurich", "2026-01-10T22:10:00+01:00", "2026-01-11T01:05:00+01:00", "22:00", "2026-01-10T22:00:00+01:00", "before 22:10, after 01:05"],
  ["after a recording past midnight", "Europe/Zurich", "2026-01-10T22:10:00+01:00", "2026-01-11T01:05:00+01:00", "02:00", "2026-01-11T02:00:00+01:00", "before 22:10, after 01:05"],
  ["Tokyo", "Asia/Tokyo", "2026-01-10T08:30:00+09:00", "2026-01-10T16:00:00+09:00", "07:15", "2026-01-10T07:15:00+09:00", "before 08:30, after 16:00"],
  ["Vancouver", "America/Vancouver", "2026-01-10T09:00:00-08:00", "2026-01-10T17:30:00-08:00", "18:00", "2026-01-10T18:00:00-08:00", "before 09:00, after 17:30"],
  ["the clocks change", "Europe/Zurich", "2026-03-29T09:00:00+02:00", "2026-03-29T12:00:00+02:00", "00:30", "2026-03-29T00:30:00+01:00", "before 09:00, after 12:00"],
  ["from midnight on", "Europe/Zurich", "2026-01-10T00:00:00+01:00", "2026-01-10T01:00:00+01:00", "02:00", "2026-01-10T02:00:00+01:00", "after 01:00"],
])("free times: %s", (_, time_zone, start, end, time, expected, text) => {
  const runs = [
    run({ id: 1, started_at: at(start), until: at(end), lifts: [], pistes: [] }),
    // Starts in the minute after the time in question, or never
    run({ id: 2, started_at: new Date(Date.parse(expected) + 60_000).toISOString(), until: at(expected), lifts: [], pistes: [] }),
  ].toSorted((a, b) => Date.parse(a.started_at) - Date.parse(b.started_at));
  const day = { started_at: at(start), ended_at: at(end), time_zone };
  const only = freeTimes(rides({ runs: runs.filter(({ id }) => id === 1) }), day);
  expect(only.text).toBe(text);
  expect(only.wrong(time)).toBeNull();
  // The run that starts a minute later follows it: so the time is that instant, not one of another date
  expect(freeTimes(rides({ runs }), day).runAt(time).id).toBe(2);
});

test("free is what the API takes: a random day, minute by minute", () => {
  let seed = 618;
  const roll = (count: number) => (seed = (seed * 48_271) % 2_147_483_647) % count;
  const day = { started_at: instant("09:00"), ended_at: instant("12:00"), time_zone: "Europe/Zurich" };
  for (let round = 0; round < 20; round += 1) {
    let moment = Date.parse(day.started_at);
    const runs = Array.from({ length: 4 }, (_, id) => {
      const started = moment + roll(1500) * 1000;
      moment = started + roll(900) * 1000;
      const lift = ride({ at: new Date(started - roll(1200) * 1000).toISOString() });
      return run({ id, started_at: new Date(started).toISOString(), until: new Date(moment).toISOString(), lifts: roll(2) ? [lift] : [] });
    });
    const lap = addedLap({ at: seconds("08:00") + roll(60) * 60, lifts: [] });
    const own = roll(2) ? lap.at : undefined;
    const free = freeTimes(rides({ runs, laps: [lap] }), day, own);
    for (let minute = 7 * 60; minute < 13 * 60; minute += 1) {
      const time = `${String(Math.floor(minute / 60)).padStart(2, "0")}:${String(minute % 60).padStart(2, "0")}`;
      const [from, until] = [Date.parse(instant(time)), Date.parse(instant(time)) + 60_000];
      // activities/ride_edits.py, _check_room
      const inRun = runs.some((r) => Date.parse(r.started_at) < until && Date.parse(r.until) >= from);
      const inRide = runs.some((r) => r.lifts.some((l) => Date.parse(l.at) >= from && Date.parse(l.at) < until));
      expect([time, free.wrong(time) === null]).toEqual([time, !inRun && !inRide && (own !== undefined || lap.at * 1000 !== from)]);
    }
  }
});
