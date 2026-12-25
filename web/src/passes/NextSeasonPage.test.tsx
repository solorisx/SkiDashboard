import { QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { createMemoryRouter, RouterProvider } from "react-router";
import { afterEach, expect, test, vi } from "vitest";

import type { NextComparison } from "../api/passes";
import { createQueryClient } from "../app/queryClient";
import { chf, compared, comparisonRow, nextComparison, ticketDays } from "./fixtures";
import { NextSeasonPage } from "./NextSeasonPage";
import { PassesPage } from "./PassesPage";

const asked: string[] = [];
const sent: string[] = [];
type Answer = NextComparison | Response | Promise<Response>;

function show(answer: (basis: string, days: string[]) => Answer, path = "/passes/next", next = false) {
  asked.length = 0;
  sent.length = 0;
  vi.stubGlobal("fetch", async (request: Request) => {
    const url = new URL(request.url);
    if (request.method === "PUT") {
      sent.push(`${url.pathname} ${await request.text()}`);
      return new Response(null, { status: 204 });
    }
    if (url.pathname === "/api/v1/me") {
      return Response.json({ id: 1, display_name: "Lea", theme: "light", time_zone: "Europe/Zurich", current_season: "2025-2026", flags: {} });
    }
    if (url.pathname === "/api/v1/passes") return Response.json([]);
    if (url.pathname === "/api/v1/ticket-days") return Response.json(ticketDays({ next_season: next }));
    asked.push(decodeURIComponent(url.search));
    const found = await answer(url.searchParams.get("basis") ?? "", url.searchParams.getAll("days"));
    return found instanceof Response ? found : Response.json(found);
  });
  const router = createMemoryRouter(
    [
      { path: "/passes", element: <PassesPage /> },
      { path: "/passes/next", element: <NextSeasonPage /> },
    ],
    { initialEntries: [path] },
  );
  render(
    <QueryClientProvider client={createQueryClient()}>
      <RouterProvider router={router} />
    </QueryClientProvider>,
  );
  return router;
}

const clean = (text: string) => text.replace(/[\u00a0\u202f]/g, " ");
const text = (selector: string) => clean(document.querySelector(selector)?.textContent ?? "");
const texts = (selector: string) => [...document.querySelectorAll(selector)].map((found) => clean(found.textContent!));
const headline = () => text("[data-top] h2");
const shown = (expected: string) => vi.waitFor(() => expect(headline()).toBe(expected), { timeout: 2000 });
const button = (name: string) => screen.getByRole("button", { name });
const off = (name: string) => button(name).getAttribute("aria-disabled");
afterEach(cleanup);

/** The server's answer to other numbers: the days asked for, on the one area. */
function planned(basis: string, days: string[]) {
  const wanted = days.length ? Number(days[0]!.split(":")[1]) : 27;
  return nextComparison({
    basis: basis || "2025-2026",
    days: wanted,
    areas: [{ id: 1, name: "Fictive Alps", days: 27, wanted }],
  });
}

test("the same days: the sentence, the address without numbers, and the way back to them", async () => {
  show(planned);
  await shown("With the same 27 days, Fictive Card would be cheapest: CHF 1 109 to 1 166");
  expect(asked).toEqual(["?basis="]);
  expect(screen.getByRole("link", { name: "Your passes" }).getAttribute("href")).toBe("/passes");
  expect(text("[data-top]")).toContain("Starting from 27 ski days of this season so far");
  expect(text("main")).toContain("What 2026/27 would cost with each pass");
  expect(text("[data-rows]")).toContain("CHF 899 until 30 Nov 2025, then CHF 999");
  expect(button("As this season").getAttribute("aria-disabled")).toBe("true");
  // Nothing is said before a number is changed
  expect(text("[data-said]")).toBe("");
});

test("a change is asked after a rest, the old rows stay, and the result is said once", async () => {
  let answer!: (response: Response) => void;
  const router = show((basis, days) => (days.length ? new Promise<Response>((resolve) => (answer = resolve)) : planned(basis, days)));
  await shown("With the same 27 days, Fictive Card would be cheapest: CHF 1 109 to 1 166");
  fireEvent.click(button("One day more in Fictive Alps"));
  fireEvent.click(button("One day more in Fictive Alps"));
  // The numbers are in the address at once
  expect(router.state.location.search).toBe("?basis=2025-2026&days=1%3A29");
  expect(text("[data-days]")).toContain("29 days in Fictive Alps");
  await act(async () => new Promise((resolve) => setTimeout(resolve, 200)));
  expect(asked).toHaveLength(1);
  await vi.waitFor(() => expect(asked).toHaveLength(2), { timeout: 2000 });
  expect(asked[1]).toBe("?basis=2025-2026&days=1:29");
  expect(headline()).toContain("With the same 27 days");
  expect(text("[data-top]")).toContain("Updating…");
  expect(text("[data-said]")).toBe("");
  await act(async () => answer(Response.json(planned("2025-2026", ["1:29"]))));
  const after = "With 29 days, Fictive Card would be cheapest: CHF 1 109 to 1 166";
  await shown(after);
  expect(clean(text("[data-said]"))).toBe(after);
  expect(text("[data-top]")).not.toContain("Updating");
});

test("quick taps: the last one wins, also when an earlier answer comes later", async () => {
  const waiting = new Map<string, (response: Response) => void>();
  show((basis, days) => (days.length ? new Promise<Response>((resolve) => waiting.set(days[0]!, resolve)) : planned(basis, days)));
  await shown("With the same 27 days, Fictive Card would be cheapest: CHF 1 109 to 1 166");
  fireEvent.click(button("One day fewer in Fictive Alps"));
  await vi.waitFor(() => expect(waiting.has("1:26")).toBe(true), { timeout: 2000 });
  fireEvent.click(button("One day fewer in Fictive Alps"));
  await vi.waitFor(() => expect(waiting.has("1:25")).toBe(true), { timeout: 2000 });
  await act(async () => waiting.get("1:25")!(Response.json(planned("2025-2026", ["1:25"]))));
  await shown("With 25 days, Fictive Card would be cheapest: CHF 1 109 to 1 166");
  await act(async () => waiting.get("1:26")!(Response.json(planned("2025-2026", ["1:26"]))));
  expect(headline()).toContain("With 25 days");
});

test("the numbers of the address count, and As this season sets them back", async () => {
  const router = show(planned, "/passes/next?basis=2025-2026&days=1:30");
  await shown("With 30 days, Fictive Card would be cheapest: CHF 1 109 to 1 166");
  expect(text("[data-days]")).toContain("30 days in Fictive Alps");
  fireEvent.click(button("As this season"));
  expect(router.state.location.search).toBe("?basis=2025-2026");
  await shown("With the same 27 days, Fictive Card would be cheapest: CHF 1 109 to 1 166");
});

test("another basis drops the numbers, and its areas can't be changed until they are there", async () => {
  const router = show(planned, "/passes/next?basis=2025-2026&days=1:30");
  await shown("With 30 days, Fictive Card would be cheapest: CHF 1 109 to 1 166");
  fireEvent.change(screen.getByRole("combobox", { name: "Days of" }), { target: { value: "2024-2025" } });
  expect(router.state.location.search).toBe("?basis=2024-2025");
  expect(button("One day more in Fictive Alps").getAttribute("aria-disabled")).toBe("true");
  await vi.waitFor(() => expect(text("[data-top]")).toContain("Starting from 27 ski days of last season"), { timeout: 2000 });
  expect(button("As last season")).toBeTruthy();
  expect(button("One day more in Fictive Alps").getAttribute("aria-disabled")).toBe("false");
});

test("the limits: none below 0, 200 in an area, 250 in all that are asked", async () => {
  const areas = [
    { id: 1, name: "Alps", days: 0, wanted: 200 },
    { id: 2, name: "Hill", days: 3, wanted: 50 },
    { id: 3, name: "Peak", days: 0, wanted: 0 },
  ];
  show(() => nextComparison({ areas }), "/passes/next?basis=2025-2026&days=1:200&days=2:50");
  await vi.waitFor(() => expect(headline()).not.toBe(""));
  expect(off("One day more in Alps")).toBe("true");
  expect(off("One day more in Hill")).toBe("true");
  expect(off("One day more in Peak")).toBe("true");
  expect(off("One day fewer in Peak")).toBe("true");
  expect(off("One day fewer in Hill")).toBe("false");
});

test("all at 0: the prices, no badge and no winner", async () => {
  const rows = [comparisonRow([], "0.00", "0.00", 0), comparisonRow([compared("Home Hill")], "420.00", "420.00", 0)];
  show(() => nextComparison({ verdict: "no_days", named: [], rows, days: 0, areas: [{ id: 1, name: "Fictive Alps", days: 27, wanted: 0 }] }));
  await shown("With no ski days there is no cheapest to name");
  expect(text("main")).toContain("Pass prices");
  expect(text("main")).not.toContain("Cheapest first");
  expect(texts("[data-rows] [data-row]").join()).not.toContain("Cheapest");
});

test("yours, close, and the passes held for next season", async () => {
  const mine = comparisonRow([compared("Home Hill", chf("420.00"), { limited: true })], "1060.00", "1117.00");
  show(() => nextComparison({ named: [null], mine }));
  await shown("With the same 27 days, your pass would be cheapest");
  expect(text("main")).toContain("The pass you have for 2026/27");
  expect(text("[data-mine]")).toContain("This pass limits days per area. We used them where they save most.");
  expect(text("[data-mine]")).not.toContain("Passes tab");
  cleanup();
  show(() => nextComparison({ verdict: "close", named: [0, 1] }));
  await shown("With the same 27 days, it is too close to call: Fictive Card or day tickets only");
});

test("day tickets of this season are said to be so", async () => {
  const found = nextComparison();
  show(() => ({ ...found, tickets: found.tickets.map((ticket) => ({ ...ticket, from_last_season: true })) }));
  await vi.waitFor(() => expect(headline()).not.toBe(""));
  expect(text("[data-top]")).toContain("Day tickets at this season's prices where next season's aren't known: Fictive Alps");
  expect(text("[data-counted]")).toContain("this season's price");
});

test("nothing to show: no prices listed, or no days of the season", async () => {
  show(() => nextComparison({ verdict: "no_offers", rows: [], named: [], areas: [], tickets: [] }));
  await vi.waitFor(() => expect(text("[data-note]")).toContain("No pass prices are listed for 2026/27"));
  cleanup();
  show(() => nextComparison({ verdict: "no_days", rows: [], named: [], areas: [], tickets: [], basis: "2024-2025" }));
  await vi.waitFor(() => expect(text("[data-note]")).toContain("No ski day in a ski area in 2024/25"));
});

test("a failed answer keeps the numbers, so that they can be set back", async () => {
  show((basis, days) => (days.length ? new Response("{}", { status: 400 }) : planned(basis, days)));
  await shown("With the same 27 days, Fictive Card would be cheapest: CHF 1 109 to 1 166");
  fireEvent.click(button("One day fewer in Fictive Alps"));
  await vi.waitFor(() => expect(screen.getByRole("alert")).toBeTruthy(), { timeout: 2000 });
  expect(document.querySelector("[data-rows]")).toBeNull();
  expect(document.querySelector("[data-top]")).toBeNull();
  fireEvent.click(button("As this season"));
  await shown("With the same 27 days, Fictive Card would be cheapest: CHF 1 109 to 1 166");
});

test("an address the server refuses can be reset", async () => {
  const router = show(
    (basis, days) => (days.length ? new Response("{}", { status: 422 }) : planned(basis, days)),
    "/passes/next?basis=2025-2026&days=9:1",
  );
  await vi.waitFor(() => expect(screen.getByRole("alert")).toBeTruthy());
  fireEvent.click(button("As this season"));
  expect(router.state.location.search).toBe("?basis=2025-2026");
  await shown("With the same 27 days, Fictive Card would be cheapest: CHF 1 109 to 1 166");
});

test("a missing price is saved for this season, the one the user knows", async () => {
  const missing = [{ id: 1, name: "Fictive Alps", days: ["2027-01-09"], currency: null }];
  show(() => nextComparison({ verdict: "incomplete", named: [], missing, tickets: [] }));
  await shown("1 area has no day-ticket price");
  fireEvent.click(screen.getByRole("button", { name: /^Enter the day ticket ?of Fictive Alps$/ }));
  expect(text("main")).toContain("Day ticket in Fictive Alps, season 2025/26");
  fireEvent.change(screen.getByRole("textbox", { name: "Amount" }), { target: { value: "70" } });
  fireEvent.click(button("Save"));
  await vi.waitFor(() => expect(sent).toEqual(['/api/v1/ticket-prices/1/2025-2026 {"amount":"70","currency":"CHF"}']));
});

test("with how many days stands on a small line above the names, and is said with them", async () => {
  show(planned);
  await shown("With the same 27 days, Fictive Card would be cheapest: CHF 1 109 to 1 166");
  const line = document.querySelector("[data-top] h2 span")!;
  expect([clean(line.textContent!).trim(), line.className.includes("block text-sm")]).toEqual(["With the same 27 days,", true]);
});

test("the Passes tab leads there only when there is something to see", async () => {
  show(planned, "/passes", true);
  await vi.waitFor(() => expect(screen.getByRole("link", { name: "Passes for next season" }).getAttribute("href")).toBe("/passes/next"));
  cleanup();
  show(planned, "/passes");
  await vi.waitFor(() => expect(text("main")).toContain("Add your season pass"));
  await act(async () => new Promise((resolve) => setTimeout(resolve, 20)));
  expect(screen.queryByRole("link", { name: "Passes for next season" })).toBeNull();
});
