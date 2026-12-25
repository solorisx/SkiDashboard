import { onlineManager, type QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { createMemoryRouter, RouterProvider } from "react-router";
import { afterEach, beforeEach, expect, test, vi } from "vitest";

import { dayQuery, POLL_MS } from "../api/days";
import { type Trip, tripsQuery } from "../api/trips";
import { createQueryClient } from "../app/queryClient";
import { t } from "../messages";
import { t as trips } from "../messages/trips";
import { ride, trip, tripRow } from "./fixtures";
import { TripPage } from "./TripPage";

const wait = (ms: number) => act(() => vi.advanceTimersByTimeAsync(ms));
const clean = (text: string) => text.replace(/[\u00a0\u202f]/g, " ");
const areas = [
  { id: 3, name: "Fictive Peak" },
  { id: 4, name: "Musterberg" },
];
const named = (change: Partial<Trip> = {}) => trip({ name: "Ten years of us", areas, ...change });

const sent: unknown[] = [];
const reads: string[] = [];
let client: QueryClient;
/** Answers a read of the list. */
let list: () => Response | Promise<Response>;

/** `write` answers a rename and changes what `read` says from then on. */
function show(read: () => Trip | Response, write?: (name: string | null) => Response | Promise<Response>, path = "/trips/5") {
  sent.length = 0;
  reads.length = 0;
  vi.stubGlobal("fetch", async (request: Request) => {
    if (request.method === "GET") {
      const asked = new URL(request.url).pathname;
      reads.push(asked);
      if (asked === "/api/v1/trips") return list();
      const answer = read();
      return answer instanceof Response ? answer : Response.json(answer);
    }
    const body = JSON.parse(await request.text()) as { name: string | null };
    sent.push(body);
    return write!(body.name);
  });
  client = createQueryClient();
  const router = createMemoryRouter([{ path: "/trips/:id", element: <TripPage /> }], { initialEntries: [path] });
  render(
    <QueryClientProvider client={client}>
      <RouterProvider router={router} />
    </QueryClientProvider>,
  );
}

/** A server that takes the name. */
function renaming(start = named()) {
  let now = start;
  list = () => Response.json([tripRow({ name: now.name })]);
  show(
    () => now,
    (name) => {
      now = { ...now, name };
      return Response.json(now);
    },
  );
}

beforeEach(() => {
  list = () => Response.json([]);
});
afterEach(() => {
  cleanup();
  vi.useRealTimers();
  onlineManager.setOnline(true);
  vi.unstubAllGlobals();
});

const heading = () => screen.findByRole("heading", { level: 1 });
/** Without the link one level up. */
const page = () => clean(document.querySelector("main")!.textContent).slice(trips("trips.title").length);
const figures = () => clean(screen.getByRole("region", { name: t("stat.title") }).textContent);
const open = async () => fireEvent.click(await screen.findByRole("button", { name: trips("trip.rename") }));
const field = () => screen.getByLabelText(trips("trip.name")) as HTMLInputElement;
const type = (value: string) => fireEvent.change(field(), { target: { value } });
const save = () => fireEvent.click(screen.getByRole("button", { name: trips("trip.save") }));
const automatic = () => screen.queryByRole("button", { name: trips("trip.automatic") });
const alert = () => screen.getByRole("alert").textContent;

test("areas and dates, name, what was new, the figures and the days; two recordings on a date are one best day", async () => {
  show(() => named({ descent: 11_270 }));
  expect((await heading()).textContent).toBe("Ten years of us");
  expect(page()).toContain("Fictive Peak · Musterberg14–15 Feb 2026Season 2025/2026");
  expect(document.querySelector("mark")?.textContent).toBe("2 new pistes, 1 new lift");
  // 3 390 and 2 880 on the 14th are more than the 5 000 of the 15th
  expect(figures()).toBe("11 270metres downSki days2Lift rides12Most, on 14 Feb6 270 m");
  expect(screen.getAllByRole("link").map((link) => link.getAttribute("href"))).toEqual(["/trips", "/days/9", "/days/8", "/days/7"]);
});

test("nothing new: no mark; a day still being analysed says so and is no best day", async () => {
  const rides = [ride({ id: 9, date: "2026-02-15", processed: false, descent: 9000 }), ride({ id: 7, descent: 100 })];
  show(() => trip({ new: { lifts: 0, pistes: 0 }, rides }));
  await heading();
  expect(document.querySelector("mark")).toBeNull();
  expect(screen.getByText(t("days.processing"))).toBeDefined();
  expect(figures()).toContain("Most, on 14 Feb100 m");
});

test("an automatic name is not said twice, and with three areas all are named above", async () => {
  show(() => trip({ areas }));
  expect((await heading()).textContent).toBe("Fictive Peak and Musterberg");
  expect(page().startsWith("14–15 Feb 2026")).toBe(true);
  cleanup();
  show(() => trip({ areas: [...areas, { id: 6, name: "Sampletal" }] }));
  expect((await heading()).textContent).toBe("Fictive Peak, Musterberg and 1 more");
  expect(page().startsWith("Fictive Peak · Musterberg · Sampletal")).toBe(true);
});

test("one day has no best day", async () => {
  show(() => trip({ name: "First turns", days: 1, start: "2026-02-14", end: "2026-02-14", rides: [ride()] }));
  await heading();
  expect(figures()).not.toContain("Most");
});

test("rename: trimmed, sent, shown at once, and the stored list and day pages have the new name", async () => {
  renaming();
  await heading();
  client.setQueryData(tripsQuery.queryKey, [tripRow({ name: "Ten years of us" })]);
  client.setQueryData(dayQuery(8).queryKey, { trip: { id: 5, name: "Ten years of us", areas, days: 2 } } as never);
  await open();
  expect(document.activeElement).toBe(field());
  expect(field().value).toBe("Ten years of us");
  expect(page()).toContain("“Fictive Peak and Musterberg”");
  type("  Cousins  ");
  save();
  await vi.waitFor(() => expect(screen.queryByLabelText(trips("trip.name"))).toBeNull());
  expect(sent).toEqual([{ name: "Cousins" }]);
  expect((await heading()).textContent).toBe("Cousins");
  expect(client.getQueryData(tripsQuery.queryKey)?.[0]?.name).toBe("Cousins");
  expect(client.getQueryData(dayQuery(8).queryKey)?.trip?.name).toBe("Cousins");
  // Read again at once, though no screen shows the list
  await vi.waitFor(() => expect(reads.filter((path) => path === "/api/v1/trips")).toHaveLength(1));
  expect(client.getQueryState(dayQuery(8).queryKey)?.isInvalidated).toBe(true);
  expect(document.activeElement).toBe(screen.getByRole("button", { name: trips("trip.rename") }));
  expect(screen.getByText(trips("trip.saved"))).toBeDefined();
});

test("the automatic name again, offered only over an own one", async () => {
  renaming();
  await open();
  fireEvent.click(automatic()!);
  await vi.waitFor(async () => expect((await heading()).textContent).toBe("Fictive Peak and Musterberg"));
  expect(sent).toEqual([{ name: null }]);
  await open();
  expect(automatic()).toBeNull();
  // Saved as it was: it stays automatic
  save();
  expect(screen.queryByLabelText(trips("trip.name"))).toBeNull();
  expect(sent).toHaveLength(1);
});

test.each([
  ["only spaces", "   ", trips("trip.empty")],
  ["nothing", "", trips("trip.empty")],
  ["only invisible characters", "\u200b\u3164", trips("trip.empty")],
  ["201 characters", "x".repeat(201), "Use at most 200 characters."],
])("%s: said at the field, nothing sent", async (_, value, problem) => {
  renaming();
  await open();
  type(value);
  save();
  expect(alert()).toBe(problem);
  expect(field().value).toBe(value);
  expect(field().getAttribute("aria-invalid")).toBe("true");
  expect(sent).toEqual([]);
});

test("200 characters of two units each are 200, and are sent", async () => {
  renaming();
  await open();
  type("𝔸".repeat(200));
  save();
  await vi.waitFor(() => expect(sent).toHaveLength(1));
});

test.each([
  ["no signal", () => Promise.reject(new TypeError("Failed to fetch")), trips("trip.offline")],
  ["a server error", () => Response.json({}, { status: 500 }), trips("trip.failed")],
  ["a refusal of the server", () => Response.json({}, { status: 422 }), trips("trip.refused")],
])("%s: the field keeps its text and says why", async (_, answer, problem) => {
  onlineManager.setOnline(false);
  show(() => named(), answer);
  await open();
  type("Cousins");
  save();
  await vi.waitFor(() => expect(alert()).toBe(problem));
  expect(field().value).toBe("Cousins");
  expect((await heading()).textContent).toBe("Ten years of us");
});

test("while it saves the button waits, and sends once", async () => {
  let answer!: (response: Response) => void;
  show(() => named(), () => new Promise<Response>((resolve) => (answer = resolve)));
  await open();
  type("Cousins");
  save();
  const waiting = await screen.findByRole("button", { name: trips("trip.saving") });
  expect(waiting.getAttribute("aria-disabled")).toBe("true");
  fireEvent.click(waiting);
  expect((screen.getByRole("button", { name: trips("trip.cancel") }) as HTMLButtonElement).disabled).toBe(true);
  await vi.waitFor(() => expect(sent).toHaveLength(1));
  answer(Response.json(named({ name: "Cousins" })));
  await vi.waitFor(() => expect(screen.queryByLabelText(trips("trip.name"))).toBeNull());
  expect(sent).toHaveLength(1);
});

test("cancel and Escape leave the name, and focus goes back to the pencil", async () => {
  renaming();
  for (const leave of [() => fireEvent.click(screen.getByRole("button", { name: trips("trip.cancel") })), () => fireEvent.keyDown(field(), { key: "Escape" })]) {
    await open();
    type("Other");
    leave();
    expect((await heading()).textContent).toBe("Ten years of us");
    expect(document.activeElement).toBe(screen.getByRole("button", { name: trips("trip.rename") }));
  }
  expect(sent).toEqual([]);
});

const gone = () => Response.json({ error: { code: "not_found", message: "no", fields: [] } }, { status: 404 });

test("a trip that is gone: says so and leads to the list", async () => {
  show(gone);
  expect((await heading()).textContent).toBe(trips("trip.notFound"));
  expect(screen.getByRole("link", { name: trips("trips.title") }).getAttribute("href")).toBe("/trips");
});

test("gone while renaming: the page says so, also over what it showed", async () => {
  let there = true;
  show(
    () => (there ? named() : gone()),
    () => {
      there = false;
      return gone();
    },
  );
  await open();
  type("Cousins");
  save();
  await vi.waitFor(async () => expect((await heading()).textContent).toBe(trips("trip.notFound")));
});

test("an address that is no id", async () => {
  show(() => named(), undefined, "/trips/abc");
  expect((await heading()).textContent).toBe(t("app.notFound"));
});

test("a read of the list that is under way does not put the old name back", async () => {
  renaming();
  await open();
  client.setQueryData(tripsQuery.queryKey, [tripRow({ name: "Ten years of us" })]);
  let old!: (response: Response) => void;
  list = () => new Promise<Response>((resolve) => (old = resolve));
  void client.fetchQuery({ ...tripsQuery, staleTime: 0 }).catch(() => {});
  await vi.waitFor(() => expect(old).toBeDefined());
  const late = old;
  list = () => Response.json([tripRow({ name: "Cousins" })]);
  type("Cousins");
  save();
  await vi.waitFor(() => expect(screen.queryByLabelText(trips("trip.name"))).toBeNull());
  late(Response.json([tripRow({ name: "Ten years of us" })]));
  await vi.waitFor(() => expect(client.isFetching()).toBe(0));
  await new Promise((resolve) => setTimeout(resolve, 20));
  expect(client.getQueryData(tripsQuery.queryKey)?.[0]?.name).toBe("Cousins");
});

test("asks again while one of its days is being analysed, and stops when all are done", async () => {
  vi.useFakeTimers();
  let done = false;
  show(() => trip({ rides: [ride({ processed: done })] }));
  await wait(100);
  expect(reads).toHaveLength(1);
  await wait(POLL_MS);
  expect(reads).toHaveLength(2);
  done = true;
  await wait(POLL_MS);
  await wait(3 * POLL_MS);
  expect(reads).toHaveLength(3);
});
