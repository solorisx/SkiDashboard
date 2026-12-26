import { QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { createMemoryRouter, RouterProvider } from "react-router";
import { afterEach, expect, test, vi } from "vitest";

import type { Comparison } from "../api/passes";
import { createQueryClient } from "../app/queryClient";
import { t } from "../messages/passes";
import catalogue from "../messages/en/passes.ts?raw";
import { ComparePage } from "./ComparePage";
import { chf, compared, comparison, comparisonRow, ticketDays } from "./fixtures";
import { PassesPage } from "./PassesPage";

const asked: string[] = [];
const sent: string[] = [];

function show(answer: (season: string) => Comparison | Response, path = "/passes/compare", linked: string | null = null) {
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
    if (url.pathname === "/api/v1/ticket-days") return Response.json(ticketDays({ compare_season: linked }));
    const season = url.searchParams.get("season") ?? "";
    asked.push(season);
    const found = answer(season);
    return found instanceof Response ? found : Response.json(found);
  });
  const router = createMemoryRouter(
    [
      { path: "/passes", element: <PassesPage /> },
      { path: "/passes/compare", element: <ComparePage /> },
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
const shown = (expected: string) => vi.waitFor(() => expect(headline()).toBe(expected));
afterEach(cleanup);

const two = [compared("Fictive Card"), compared("Home Hill", chf("420.00"))];

test("cheapest: its total as a range, the pre-sale price with its day and the later one", async () => {
  show(() => comparison());
  await shown("Cheapest would have been Fictive Card: CHF 1 109 to 1 166");
  expect(texts("[data-rows] [data-row]")[0]).toContain("24 days on the pass, 3 day tickets");
  expect(texts("[data-rows] [data-row]")[0]).toContain("Pre-sale CHF 899 until 30 Nov 2025, later CHF 999");
  expect(texts("[data-rows] [data-row]")[0]).toContain(t("compare.badge"));
  expect(texts("[data-rows] [data-row]")[1]).toContain("27 day tickets");
  // Without an own pass, the tickets are what was done
  expect(text("[data-mine]")).toContain(t("compare.ticketsOnlyTitle"));
  expect(text("[data-top]")).toContain("27 days");
  expect(text("[data-counted]")).toContain("Fictive Card: CHF 899, pre-sale until 30 Nov 2025, later CHF 999, valid 1 Nov 2025 – 30 Apr 2026");
  expect(text("[data-counted]")).toContain(t("compare.left"));
});

test("close names both, and says it in words", async () => {
  show(() => comparison({ verdict: "close", named: [0, 1], running: true }));
  await shown("Too close to call: Fictive Card or day tickets only");
  expect(text("[data-top]")).toContain("So far, with 27 days");
  expect(texts("[data-rows] [data-row]").map((row) => row.startsWith(t("compare.badgeClose")))).toEqual([true, true]);
});

test("close to the own passes, two of them", async () => {
  show(() => comparison({ verdict: "close", named: [0, null], mine: comparisonRow(two, "1150.00", "1300.00") }));
  await shown("Too close to call: Fictive Card or your passes");
  expect(text("[data-mine]")).toContain("24 days on the passes, 3 day tickets");
  expect(text("[data-mine]")).toContain(t("compare.badgeClose"));
  expect(text("[data-mine]")).toContain("Fictive Card + Home Hill");
});

test("the own choice was the cheapest, and a pass with day limits says how it is counted", async () => {
  const mine = comparisonRow([compared("Fictive Card", chf("800.00"), { limited: true })], "1010.00");
  show(() => comparison({ named: [null], mine }));
  await shown(t("compare.yours"));
  expect(text("[data-mine]")).toContain(t("compare.badge"));
  expect(text("[data-mine]")).toContain(t("compare.limited"));
  expect(text("[data-counted]")).toContain("Fictive Card: CHF 800, your price");
  expect(text("[data-rows]")).not.toContain(t("compare.limited"));
});

test("offers left out for a missing rate are named beside the winner; an own pass in such a currency too", async () => {
  show(() => comparison({ left_out: ["Sterling Fell"], mine_left_out: true }));
  await vi.waitFor(() => expect(text("[data-top]")).toContain("Not compared, without an exchange rate: Sterling Fell"));
  expect(text("[data-mine]")).toBe(t("compare.mineLeftOut"));
});

const incomplete = comparison({
  verdict: "incomplete",
  named: [],
  rows: [comparisonRow(two.slice(0, 1), "1190.00", "1190.00", 3, 2), comparisonRow([], "900.00", "900.00", 27, 2)],
  tickets: [],
  missing: [
    { id: 7, name: "Lone Peak", days: ["2026-01-10", "2026-01-11"], currency: null },
    { id: 8, name: "Far Side", days: ["2026-01-10"], currency: "GBP" },
  ],
});

test("incomplete: no winner, lower bounds, and a price entered in place is right without a reload", async () => {
  let done = false;
  show(() =>
    done
      ? comparison({ tickets: [{ id: 7, name: "Lone Peak", days: 2, low: chf("50.00"), high: chf("50.00"), currency: "CHF", own: true }] })
      : incomplete,
  );
  await shown("2 areas have no day-ticket price");
  expect(document.querySelectorAll("[data-row] .rounded-full")).toHaveLength(0);
  expect(main()).toContain(t("compare.unordered"));
  expect(main()).not.toContain(t("compare.options"));
  expect(texts("[data-rows] [data-row]")[1]).toContain("at least CHF 900");
  expect(texts("[data-rows] [data-row]")[1]).toContain("25 day tickets, 2 without a price");
  expect(texts("[data-missing]")[1]).toContain("Its price is in GBP, for which there is no exchange rate.");

  fireEvent.click(screen.getByRole("button", { name: /^Enter the day ticket ?of Lone Peak$/ }));
  expect(main()).toContain("Day ticket in Lone Peak, season 2025/26");
  fireEvent.change(screen.getByRole("textbox"), { target: { value: "50" } });
  done = true;
  fireEvent.click(screen.getByRole("button", { name: t("price.save") }));
  await shown("Cheapest would have been Fictive Card: CHF 1 109 to 1 166");
  expect(sent).toEqual(['/api/v1/ticket-prices/7/2025-2026 {"amount":"50","currency":"CHF"}']);
  expect(text("[data-saved]")).toBe("Saved for 2 days.");
  expect(document.activeElement).toBe(document.querySelector("[data-saved]"));
  expect(asked).toEqual(["2025-2026", "2025-2026"]);
});

const main = () => text("main");

test("no offers, and no days", async () => {
  show((season) => comparison({ season, verdict: season === "2025-2026" ? "no_offers" : "no_days", rows: [], named: [] }));
  await vi.waitFor(() => expect(main()).toContain("No pass prices are listed for 2025/26"));
  fireEvent.change(screen.getByRole("combobox"), { target: { value: "2024-2025" } });
  await vi.waitFor(() => expect(main()).toContain("No ski day in a ski area in 2024/25 yet."));
});

test("the season by the select, in the address", async () => {
  const router = show(() => comparison());
  await vi.waitFor(() => expect(screen.getAllByRole("option").map((o) => o.textContent)).toEqual(["2025/26", "2024/25"]));
  fireEvent.change(screen.getByRole("combobox"), { target: { value: "2024-2025" } });
  await vi.waitFor(() => expect(asked).toEqual(["2025-2026", "2024-2025"]));
  expect(router.state.location.search).toBe("?season=2024-2025");
  expect(router.state.historyAction).toBe("REPLACE");
});

test("a failed request offers another try; a season that doesn't exist says so", async () => {
  show(() => Response.json({}, { status: 404 }), "/passes/compare?season=abc");
  expect(await screen.findByText(t("compare.gone"))).toBeDefined();
});

test("no text advises to buy", () => {
  const own = [...catalogue.matchAll(/^ {2}"compare\.[\w.]+": ?\n? *"(.*)",$/gm)].map(([, value]) => value!);
  expect(own.length).toBeGreaterThan(30);
  expect(own.filter((value) => /\b(buy|should|recommend|get|worth|switch|best)\b/i.test(value))).toEqual([]);
});

test("the Passes tab leads to the season that can be compared, and doesn't run the comparison", async () => {
  show(() => comparison(), "/passes", "2024-2025");
  const link = await screen.findByRole("link", { name: t("compare.title") });
  expect(link.getAttribute("href")).toBe("/passes/compare?season=2024-2025");
  expect(asked).toEqual([]);
});

test("the Passes tab has no way there without such a season", async () => {
  show(() => comparison(), "/passes");
  await screen.findByText(t("passes.empty"));
  await new Promise((done) => setTimeout(done, 50));
  expect(screen.queryByRole("link", { name: t("compare.title") })).toBeNull();
});

test("an own total that lacks a price says that it is not part of the result", async () => {
  show(() => comparison({ mine: comparisonRow(two, "1500.00", "1500.00", 3, 1) }));
  await vi.waitFor(() => expect(text("[data-mine]")).toContain(t("compare.mineUnpriced")));
});

test("a made-up answer the server can't give is refused", () => {
  const dearer = comparisonRow(two, "1957.00", "2157.00");
  const tickets = comparisonRow([], "1890.00", "1890.00", 27);
  expect(() => comparison({ rows: [dearer, tickets] })).toThrow("Rows out of order");
  expect(() => comparison({ rows: [tickets, dearer], named: [1] })).toThrow("isn't the cheapest");
  expect(() => comparison({ rows: [tickets], named: [null], mine: dearer })).toThrow("isn't the cheapest");
});
