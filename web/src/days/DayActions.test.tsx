import { onlineManager, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { createMemoryRouter, RouterProvider } from "react-router";
import { afterEach, expect, test, vi } from "vitest";

import type { Day } from "../api/days";
import { createQueryClient } from "../app/queryClient";
import { t as texts, tn } from "../messages";
import { t } from "../messages/delete";
import { DayPage } from "./DayPage";
import { DaysPage } from "./DaysPage";

vi.mock("./DayMap", () => ({ DayMap: () => null }));

afterEach(() => {
  cleanup();
  onlineManager.setOnline(true);
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

const day: Day = {
  id: 7,
  date: "2026-01-10",
  season: "2025-2026",
  area: { id: 1, name: "Fictive Peak" },
  processed: true,
  lift_rides: 0,
  descent: null,
  new: { lifts: 0, pistes: 0 },
  device: null,
  time_zone: "Europe/Zurich",
  started_at: "2026-01-10T08:00:00Z",
  ended_at: "2026-01-10T15:00:00Z",
  other_areas: [],
  new_in_season: { lifts: 0, pistes: 0 },
  distance: null,
  longest_run: null,
  season_day: 1,
  area_lifts: null,
  runs: [],
  badges: [],
  season_pass: null,
  season_pass_id: null,
  corrected: false,
  from_polar: false,
  strava_url: "https://www.strava.com/activities/42",
  uncovered_start: null,
};

const STALE = [["days"], ["days", "lift", 3], ["days", "season"], ["areas"], ["passes"], ["imports"], ["deleted-days"], ["deleted-days-count"]];

/** The day's page over a list; `answer` is what a DELETE gets. */
function show(change: Partial<Day> = {}, answer: () => Promise<Response> = async () => new Response(null, { status: 204 })) {
  const sent: string[] = [];
  let gone = false;
  vi.stubGlobal("fetch", async (request: Request) => {
    const path = new URL(request.url).pathname;
    sent.push(`${request.method} ${path}`);
    if (request.method === "DELETE") {
      const response = await answer();
      gone = response.ok || response.status === 404;
      return response;
    }
    if (path === "/api/v1/season") {
      const now = { days: gone ? 1 : 2, descent: 0, new: { lifts: 0, pistes: 0 } };
      const line = { now: [], before: [], end: 180, before_until: 100 };
      return Response.json({ season: "2025-2026", until: "2026-03-20", now, before: null, first_before: null, line });
    }
    if (path === "/api/v1/days") {
      return Response.json({ count: 1, items: [{ ...day, id: gone ? 8 : 7, date: gone ? "2026-01-03" : day.date }] });
    }
    return gone ? Response.json({}, { status: 404 }) : Response.json({ ...day, ...change });
  });
  const client = createQueryClient();
  for (const key of STALE) client.setQueryData(key, "before");
  const routes = [
    { path: "/", element: <DaysPage /> },
    { path: "/days/:id", element: <DayPage /> },
  ];
  const router = createMemoryRouter(routes, { initialEntries: ["/", "/days/7"], initialIndex: 1 });
  render(
    <QueryClientProvider client={client}>
      <RouterProvider router={router} />
    </QueryClientProvider>,
  );
  const deletions = () => sent.filter((line) => line.startsWith("DELETE"));
  return { client, router, sent, deletions };
}

const button = (name: string) => screen.findByRole("button", { name });
const ask = async () => fireEvent.click(await button(t("delete.open")));
const confirm = async () => fireEvent.click(await button(t("delete.yes")));
const text = () => document.body.textContent ?? "";

test("asks first, with the safe answer focused, and nothing is sent until it is confirmed", async () => {
  const { deletions } = show();
  await ask();
  const keep = await button(t("delete.no"));
  expect(document.activeElement).toBe(keep);
  expect(text()).toContain("Delete 10 Jan 2026?");
  expect(text()).toContain(t("delete.strava"));
  expect(text()).not.toContain(t("delete.file"));
  fireEvent.click(keep);
  expect(document.activeElement).toBe(await button(t("delete.open")));
  expect(screen.queryByRole("button", { name: t("delete.yes") })).toBeNull();
  expect(deletions()).toEqual([]);
});

test("Escape closes the question", async () => {
  const { deletions } = show();
  await ask();
  fireEvent.keyDown(await button(t("delete.no")), { key: "Escape" });
  expect(await button(t("delete.open"))).toBeDefined();
  expect(deletions()).toEqual([]);
});

test("a day without a Strava link: its file goes with it", async () => {
  show({ strava_url: null });
  await ask();
  await button(t("delete.no"));
  expect(text()).toContain(t("delete.file"));
  expect(text()).not.toContain(t("delete.strava"));
});

test.each([
  ["without a Strava link", null],
  ["with a Strava copy attached", day.strava_url],
])("a day from Polar stays at Polar, %s", async (_name, strava_url) => {
  show({ from_polar: true, strava_url });
  await ask();
  await button(t("delete.no"));
  expect(text()).toContain(t("delete.polar"));
  expect([text().includes(t("delete.strava")), text().includes(t("delete.file"))]).toEqual([false, false]);
});

test.each([true, false])("after deleting a day, from Polar (%s), the user is asked anew", async (from_polar) => {
  const { client } = show({ from_polar });
  const marked = vi.spyOn(client, "invalidateQueries");
  await ask();
  await confirm();
  await screen.findByText(texts("day.deleted"));
  expect(marked.mock.calls.map(([filter]) => filter?.queryKey)).toEqual(from_polar ? [["me"]] : []);
});

test.each([204, 404])("answered %i it leads to the days, says so once, and keeps nothing of the day", async (status) => {
  const { client, router, sent, deletions } = show({}, async () =>
    status === 204 ? new Response(null, { status }) : Response.json({}, { status }),
  );
  await ask();
  await confirm();
  expect(await screen.findByText(texts("day.deleted"))).toBeDefined();
  expect(deletions()).toEqual(["DELETE /api/v1/days/7"]);
  expect(router.state.location.pathname).toBe("/");
  expect(client.getQueryData(["days", 7])).toBeUndefined();
  // The season card is on the list again, so it has new figures
  for (const key of STALE.slice(1).filter((stale) => stale[1] !== "season")) expect(client.getQueryData(key)).toBeUndefined();
  expect(await screen.findByText(tn("season.soFar", 1))).toBeDefined();
  // The day isn't asked for again on the way out (/me is the list's, for its one-time note)
  expect(sent.slice(sent.indexOf("DELETE /api/v1/days/7") + 1).toSorted()).toEqual(["GET /api/v1/days", "GET /api/v1/me", "GET /api/v1/season"]);
  expect(text()).toContain("3 Jan 2026");
  await vi.waitFor(() => expect(router.state.location.state).toBeNull());
  // Back doesn't show the day
  await act(() => router.navigate(-1));
  expect(router.state.location.pathname).toBe("/");
});

test.each([
  ["a failure", async () => Response.json({}, { status: 500 })],
  ["no signal", async () => Promise.reject(new TypeError("Failed to fetch"))],
])("after %s the question stays and can be answered again", async (_, answer) => {
  const { router, deletions } = show({}, answer);
  await ask();
  await confirm();
  expect(await screen.findByText(t("delete.failed"))).toBeDefined();
  expect(router.state.location.pathname).toBe("/days/7");
  await confirm();
  await vi.waitFor(() => expect(deletions()).toHaveLength(2));
});

test("a second tap while it is deleting sends nothing more", async () => {
  const { deletions } = show({}, () => new Promise<Response>(() => {}));
  await ask();
  await confirm();
  fireEvent.click(await button(t("delete.deleting")));
  fireEvent.click(await button(t("delete.no")));
  expect(await button(t("delete.deleting"))).toBeDefined();
  expect(deletions()).toHaveLength(1);
});

test("the picture is a link to the server, held back without a signal", async () => {
  show();
  const link = await screen.findByRole("link", { name: t("delete.picture") });
  expect(link.getAttribute("href")).toBe("/activities/7/share-image/");
  expect(link.hasAttribute("download")).toBe(false);
  // Where the sentence without a signal is said: right below
  expect(link.nextElementSibling?.tagName).toBe("OUTPUT");
  vi.spyOn(navigator, "onLine", "get").mockReturnValue(false);
  expect(fireEvent.click(link)).toBe(false);
  expect(await screen.findByText(t("delete.pictureOffline"))).toBeDefined();
});

test("a day still being analysed can be deleted but has no picture", async () => {
  show({ processed: false });
  expect(await button(t("delete.open"))).toBeDefined();
  expect(screen.queryByRole("link", { name: t("delete.picture") })).toBeNull();
});

test("a busy server is said so, and it can be tried again", async () => {
  show({}, async () => Response.json({ error: { code: "day_busy", message: "", fields: [] } }, { status: 409 }));
  await ask();
  await confirm();
  expect(await screen.findByText(t("delete.busy"))).toBeDefined();
});

test("without a signal it fails at once and doesn't delete later", async () => {
  const { deletions } = show({}, async () => Promise.reject(new TypeError("Failed to fetch")));
  await ask();
  await button(t("delete.no"));
  onlineManager.setOnline(false);
  await confirm();
  expect(await screen.findByText(t("delete.failed"))).toBeDefined();
  await act(async () => onlineManager.setOnline(true));
  expect(deletions()).toHaveLength(1);
});

test("leaving while it is deleting doesn't leave the day in the list", async () => {
  const held: { done?: (response: Response) => void } = {};
  const { client, router } = show({}, () => new Promise<Response>((resolve) => Object.assign(held, { done: resolve })));
  await ask();
  await confirm();
  // The stand-in isn't a list
  client.removeQueries({ queryKey: ["days"], exact: true });
  client.removeQueries({ queryKey: ["days", "season"] });
  await act(() => router.navigate("/"));
  await vi.waitFor(() => expect(text()).toContain("10 Jan 2026"));
  expect(await screen.findByText(tn("season.soFar", 2))).toBeDefined();
  await act(async () => held.done!(new Response(null, { status: 204 })));
  await vi.waitFor(() => expect(text()).toContain("3 Jan 2026"));
  // The season card's figures too
  expect(await screen.findByText(tn("season.soFar", 1))).toBeDefined();
  expect(text()).not.toContain("10 Jan 2026");
});
