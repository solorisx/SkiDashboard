import { focusManager, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { createMemoryRouter, RouterProvider } from "react-router";
import { afterEach, expect, test, vi } from "vitest";

import type { DayRow } from "../api/days";
import { createQueryClient } from "../app/queryClient";
import { t } from "../messages";
import { DaysPage } from "./DaysPage";

vi.mock("../install/prompt", () => ({ InstallCard: () => <p data-install-card /> }));

const row = (id: number, change: Partial<DayRow> = {}): DayRow => ({
  id,
  date: "2026-01-10",
  season: "2025-2026",
  area: { id: 1, name: `Area ${id}` },
  processed: true,
  lift_rides: 4,
  descent: 4520,
  new: { lifts: 0, pistes: 0 },
  device: null,
  ...change,
});

type Answer = (page: number) => Response;
/** No card: these tests are about the list, and the card has its own. */
const noSeason = () => Response.json({ now: { days: 0 }, before: null });
const isSeason = (request: Request) => request.url.endsWith("/api/v1/season");
let client = createQueryClient();
const isMe = (request: Request) => request.url.endsWith("/api/v1/me");
/** Who is signed in; nothing to be told unless a test says so. */
let me: { id: number; read_again?: boolean } = { id: 1 };

/** Answers each request with the next answer, which sees the page asked for. */
function show(...answers: Answer[]) {
  const fetch = vi.fn<(request: Request) => Promise<Response>>(async (request) => {
    if (isSeason(request)) return noSeason();
    if (isMe(request)) return Response.json(me);
    const asked = Number(new URL(request.url).searchParams.get("page"));
    return answers.shift()?.(asked) ?? Response.error();
  });
  vi.stubGlobal("fetch", fetch);
  const router = createMemoryRouter([{ path: "/", element: <DaysPage /> }]);
  client = createQueryClient();
  render(
    <QueryClientProvider client={client}>
      <RouterProvider router={router} />
    </QueryClientProvider>,
  );
  return fetch;
}

/** The requests for the list */
const listed = (fetch: ReturnType<typeof show>) => fetch.mock.calls.filter(([request]) => !isSeason(request) && !isMe(request));
const list = (items: DayRow[]) => () => Response.json({ items, count: items.length });
/** A list longer than one page: each page has its own days. */
const paged = (pages: DayRow[][]) => (asked: number) => Response.json({ items: pages[asked - 1] ?? [], count: 51 });
const failure = () => Response.json({}, { status: 400 });
const rowOf = async (name: string) => (await screen.findByText(name)).closest("a") as HTMLAnchorElement;

afterEach(() => {
  cleanup();
  me = { id: 1 };
  localStorage.clear();
});

const refuse = () => {
  throw new DOMException("refused");
};
const note = () => document.querySelector<HTMLElement>("[data-read-again]");
const toldList = () => {
  me = { id: 1, read_again: true };
  return show(list([row(1)]));
};

test("days read again: told above the list until closed, and closed it stays", async () => {
  toldList();
  const close = await screen.findByRole("button", { name: "Close" });
  expect(note()!.textContent).toBe(t("days.readAgain"));
  expect(note()!.compareDocumentPosition(await rowOf("Area 1")) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  fireEvent.click(close);
  expect(note()).toBeNull();
  expect(document.activeElement).toBe(document.querySelector("h1"));
  expect(localStorage.getItem("slopelog-read-again")).toBe("closed");

  cleanup();
  toldList();
  await rowOf("Area 1");
  await act(() => Promise.resolve());
  expect(note()).toBeNull();
});

test("days read again: without storage it shows and closes", async () => {
  vi.spyOn(Storage.prototype, "getItem").mockImplementation(refuse);
  vi.spyOn(Storage.prototype, "setItem").mockImplementation(refuse);
  toldList();
  fireEvent.click(await screen.findByRole("button", { name: "Close" }));
  expect(note()).toBeNull();
});

test.each([[false], [undefined]])("days read again: nothing is told with %s", async (read_again) => {
  me = read_again === undefined ? { id: 1 } : { id: 1, read_again };
  const fetch = show(list([row(1)]));
  await rowOf("Area 1");
  await vi.waitFor(() => expect(fetch.mock.calls.some(([request]) => isMe(request))).toBe(true));
  await act(() => Promise.resolve());
  expect(note()).toBeNull();
});

test("the season is asked for together with the list, and its card stands above it", async () => {
  const season = {
    season: "2025-2026",
    until: "2025-03-20",
    first_before: null,
    now: { days: 5, descent: 100, new: { lifts: 0, pistes: 0 } },
    before: null,
    line: { now: [{ day: 90, descent: 100 }], before: [], end: 100, before_until: 100 },
  };
  const asked: string[] = [];
  let release!: () => void;
  const held = new Promise<void>((resolve) => (release = resolve));
  vi.stubGlobal("fetch", async (request: Request) => {
    if (isMe(request)) return Response.json(me);
    asked.push(new URL(request.url).pathname);
    await held;
    return isSeason(request) ? Response.json(season) : list([row(1)])();
  });
  shownWith(createQueryClient());
  // Both out before either is answered
  await vi.waitFor(() => expect(asked.toSorted()).toEqual(["/api/v1/days", "/api/v1/season"]));
  release();
  await rowOf("Area 1");
  expect(screen.getAllByRole("heading", { level: 2 }).map((heading) => heading.textContent)).toEqual([
    t("season.title"),
    "Season 2025/26",
  ]);
});

test("the season is read again with the days, and when the app is looked at again", async () => {
  const fetch = show(list([row(1)]), list([row(1)]), list([row(1)]));
  await rowOf("Area 1");
  const asked = () => fetch.mock.calls.filter(([request]) => isSeason(request)).length;
  expect(asked()).toBe(1);
  // What an import, a correction and a new season start do
  await act(() => client.invalidateQueries({ queryKey: ["days"] }));
  expect(asked()).toBe(2);
  // Another tab, or the current app: nothing here is invalidated, and the figures are not old yet
  act(() => focusManager.setFocused(false));
  act(() => focusManager.setFocused(true));
  await vi.waitFor(() => expect(asked()).toBe(3));
  focusManager.setFocused(undefined);
});

test("groups by season and links each day", async () => {
  show(list([row(1), row(2, { date: "2025-02-08", season: "2024-2025" })]));
  const first = await rowOf("Area 1");
  expect(first.getAttribute("href")).toBe("/days/1");
  expect(within(first).getByText("10 Jan 2026 · 4 520 m down")).toBeDefined();
  expect(screen.getAllByRole("heading", { level: 2 }).map((heading) => heading.textContent)).toEqual([
    "Season 2025/26",
    "Season 2024/25",
  ]);
});

test("says what was new on each day", async () => {
  show(
    list([
      row(1, { new: { lifts: 1, pistes: 3 } }),
      row(2),
      row(3, { area: null, lift_rides: 0, descent: null }),
      row(4, { processed: false, lift_rides: 0 }),
      row(5, { area: null, processed: false, lift_rides: 0 }),
      row(6, { lift_rides: 0 }),
      row(7, { lift_rides: 1, descent: 0 }),
      row(8, { lift_rides: 1, descent: 0.4 }),
    ]),
  );
  const fresh = await rowOf("Area 1");
  expect(within(fresh).getByText("3 new pistes")).toBeDefined();
  expect(within(fresh).getByText("1 new lift")).toBeDefined();
  // A yellow chip for each, in the one link of the row; what isn't new has none
  expect([...fresh.querySelectorAll(".bg-new")].map((chip) => chip.textContent)).toEqual(["3 new pistes", "1 new lift"]);
  expect(fresh.querySelectorAll("a, button")).toHaveLength(0);
  expect((await rowOf("Area 2")).querySelector(".bg-new")).toBeNull();
  expect(within(await rowOf("Area 2")).getByText("4 lift rides")).toBeDefined();
  expect((await rowOf(t("day.uncoveredShort"))).textContent).toBe(`${t("day.uncoveredShort")}10 Jan 2026`);
  // Figures of a day that is still being analysed are not final
  expect((await rowOf("Area 4")).textContent).toBe(`Area 410 Jan 2026${t("days.processing")}`);
  expect(within(await rowOf(t("days.noArea"))).getByText(t("days.processing"))).toBeDefined();
  expect((await rowOf("Area 6")).textContent).toBe(`Area 610 Jan 2026 · 4\u202f520 m down${t("days.noLiftRides")}`);
  expect((await rowOf("Area 7")).textContent).toBe("Area 710 Jan 20261 lift ride");
  expect((await rowOf("Area 8")).textContent).toBe("Area 810 Jan 20261 lift ride");
  expect(document.body.textContent).not.toMatch(/nothing new|inferred/i);
});

/** The lines of the left column of a row */
const lines = async (name: string) => [...(await rowOf(name)).firstElementChild!.children].map((line) => line.textContent);

test("names the device on a third line, in the rows that have one", async () => {
  show(list([row(1, { device: "Garmin fēnix 6X" }), row(2), row(3, { device: "Suunto", processed: false, descent: null })]));
  expect(await lines("Area 1")).toEqual(["Area 1", "10 Jan 2026 · 4\u202f520 m down", "Garmin fēnix 6X"]);
  expect(await lines("Area 2")).toEqual(["Area 2", "10 Jan 2026 · 4\u202f520 m down"]);
  expect(await lines("Area 3")).toEqual(["Area 3", "10 Jan 2026", "Suunto"]);
  // Part of the link's name, for screen readers
  expect(screen.getByRole("link", { name: /Area 1.*Garmin fēnix 6X/ })).toBeDefined();
});

test("without days: the welcome, loaded on demand", async () => {
  show(list([]));
  expect(await screen.findByRole("heading", { level: 1, name: "Welcome to Slopelog" })).toBeDefined();
  expect(screen.queryByText(t("days.title"))).toBeNull();
});

/** The list as an earlier screen left it: empty, though an import may have made a day since. */
const remembered = () => {
  const kept = createQueryClient();
  kept.setQueryData(["days"], { pages: [{ items: [], count: 0 }], pageParams: [1] });
  return kept;
};
const shownWith = (kept: ReturnType<typeof createQueryClient>) =>
  render(
    <QueryClientProvider client={kept}>
      <RouterProvider router={createMemoryRouter([{ path: "/", element: <DaysPage /> }])} />
    </QueryClientProvider>,
  );

test.each([
  ["a day since", list([row(1)]), "Area 1"],
  ["a failed request", failure, "Try again"],
])("a remembered empty list is not believed: %s", async (_, answer, words) => {
  let release!: () => void;
  const held = new Promise<void>((resolve) => (release = resolve));
  vi.stubGlobal("fetch", async (request: Request) => {
    await held;
    if (isSeason(request)) return noSeason();
    if (isMe(request)) return Response.json(me);
    expect(request.url).toContain("/days");
    return answer();
  });
  shownWith(remembered());
  // Long enough for the welcome's part to load, were the empty list believed
  await act(() => new Promise((resolve) => setTimeout(resolve, 300)));
  expect(screen.getByText(t("app.loading"))).toBeDefined();
  expect(screen.queryByRole("heading", { name: "Welcome to Slopelog" })).toBeNull();
  release();
  expect(await screen.findByText(words)).toBeDefined();
  expect(screen.queryByRole("heading", { name: "Welcome to Slopelog" })).toBeNull();
});

test("the welcome stays when a later request fails", async () => {
  show(list([]), failure);
  await screen.findByRole("heading", { level: 1, name: "Welcome to Slopelog" });
  await act(() => client.refetchQueries({ queryKey: ["days"] }));
  expect(client.getQueryState(["days"])!.status).toBe("error");
  // The screen hears of it a moment later
  await act(() => new Promise((resolve) => setTimeout(resolve, 50)));
  expect(screen.getByRole("heading", { level: 1 }).textContent).toBe("Welcome to Slopelog");
});

test("with days, only the days are asked for", async () => {
  const fetch = show(list([row(1)]));
  await rowOf("Area 1");
  expect(listed(fetch).map(([request]) => new URL(request.url).pathname)).toEqual(["/api/v1/days"]);
});

test("loads older days and keeps each day once", async () => {
  const pages = [[row(1), row(2)], [row(2), row(3)]];
  const fetch = show(paged(pages), paged(pages));
  fireEvent.click(await screen.findByRole("button", { name: t("days.more") }));
  await screen.findByText("Area 3");
  // Three days, under the one heading of their season, which leads to the season's page
  // And the button that adds one
  expect(screen.getAllByRole("link").filter((link) => !link.closest("nav"))).toHaveLength(5);
  const heading = screen.getByRole("heading", { level: 2 });
  expect(heading.querySelector("a")?.getAttribute("href")).toBe(`/season?season=${pages[0]![0]!.season}`);
  expect(listed(fetch).map(([request]) => new URL(request.url).search)).toEqual([
    "?page=1&page_size=50",
    "?page=2&page_size=50",
  ]);
  expect(screen.queryByRole("button", { name: t("days.more") })).toBeNull();
});

test("a failed further page keeps the list and retries that page", async () => {
  const pages = [[row(1)], [row(2)]];
  // 400 is not retried on its own
  const fetch = show(paged(pages), failure, paged(pages));
  fireEvent.click(await screen.findByRole("button", { name: t("days.more") }));
  const retry = await screen.findByRole("button", { name: t("app.retry") });
  expect(screen.getByText("Area 1")).toBeDefined();
  expect(screen.getByRole("heading", { level: 1 }).textContent).toBe(t("days.title"));
  expect(screen.queryByRole("button", { name: t("days.more") })).toBeNull();
  fireEvent.click(retry);
  expect(await screen.findByText("Area 2")).toBeDefined();
  expect(listed(fetch).map(([request]) => new URL(request.url).searchParams.get("page"))).toEqual(["1", "2", "2"]);
});

test("a failed first page has the message as heading and offers a retry", async () => {
  show(failure, list([row(1)]));
  expect((await screen.findByRole("heading", { level: 1 })).textContent).toBe(t("app.error"));
  fireEvent.click(screen.getByRole("button", { name: t("app.retry") }));
  expect(await screen.findByText("Area 1")).toBeDefined();
});

test("a failed reload keeps the list, and the retry loads it again", async () => {
  // 400 is not retried on its own
  show(list([row(1)]), failure, list([row(1), row(2)]));
  await screen.findByText("Area 1");
  await act(() => client.refetchQueries());
  const retry = await screen.findByRole("button", { name: t("app.retry") });
  expect(screen.getByText("Area 1")).toBeDefined();
  fireEvent.click(retry);
  expect(await screen.findByText("Area 2")).toBeDefined();
  expect(screen.queryByRole("button", { name: t("app.retry") })).toBeNull();
});

test.each([
  [1, 1],
  [0, 0],
])("the card about installing needs a ski day: %d days", async (days, cards) => {
  const items = Array.from({ length: days }, (_, index) => row(index + 1));
  show(() => Response.json({ items, count: days }));
  await screen.findByRole("heading", { level: 1 });
  expect(document.querySelectorAll("[data-install-card]")).toHaveLength(cards);
});

test("with days, a button beside the title leads to adding one; the title keeps the focus", async () => {
  show(list([row(1)]));
  const add = await screen.findByRole("link", { name: t("days.add") });
  expect(add.getAttribute("href")).toBe("/import");
  expect(add.parentElement).toBe(screen.getByRole("heading", { level: 1 }).parentElement);
  expect(document.activeElement).toBe(screen.getByRole("heading", { level: 1 }));
});

test("older days: the button keeps the focus while they load and hands it to the first of them", async () => {
  const pages = [[row(1), row(2)], [row(3), row(4)]];
  let answer: ((response: Response) => void) | undefined;
  const held = new Promise<Response>((resolve) => (answer = resolve));
  const fetch = show(paged(pages), () => held as unknown as Response);
  const older = await screen.findByRole("button", { name: t("days.more") });
  older.focus();
  fireEvent.click(older);
  await vi.waitFor(() => expect(older.getAttribute("aria-disabled")).toBe("true"));
  expect(older.hasAttribute("disabled")).toBe(false);
  expect(document.activeElement).toBe(older);
  // A second press asks for nothing
  fireEvent.click(older);
  answer!(paged(pages)(2));
  const first = await rowOf("Area 3");
  await vi.waitFor(() => expect(document.activeElement).toBe(first));
  expect(listed(fetch)).toHaveLength(2);
});
