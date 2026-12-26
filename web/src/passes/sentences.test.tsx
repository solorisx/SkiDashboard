// The sentences of these screens with a made-up German: each is one key, so its words can stand in another order
import { QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render } from "@testing-library/react";
import { createMemoryRouter, RouterProvider } from "react-router";
import { afterEach, expect, test, vi } from "vitest";

import type { Comparison, NextComparison } from "../api/passes";
import { createQueryClient } from "../app/queryClient";
import { ComparePage } from "./ComparePage";
import { chf, compared, comparison, comparisonRow, nextComparison, seasonPass, ticketDay, ticketDays } from "./fixtures";
import { passLead } from "./lead";
import { NextSeasonPage } from "./NextSeasonPage";
import { figures, totalsText } from "./PassesPage";

vi.mock("../messages/passes", async () => {
  const { translator } = await import("../messages");
  const { app } = await import("../messages/en/app");
  const { passes } = await import("../messages/en/passes");
  const german: Partial<Record<keyof typeof app | keyof typeof passes, string>> = {
    "list.and": "{first} und {second}",
    "passes.days.one": "{count} Tag",
    "passes.days.other": "{count} Tage",
    "passes.perDay": "{amount} pro Tag",
    "passes.saved": "{amount} gespart",
    "passes.saved.atLeast": "mindestens {amount} gespart",
    "lead.tickets": "Tageskarten haben dich diese Saison {amount} gekostet",
    "lead.tickets.atLeast": "Tageskarten haben dich diese Saison mindestens {amount} gekostet",
    "lead.saved": "Deine Abos haben sich gelohnt und dir {amount} gespart",
    "lead.saved.atLeast": "Deine Abos haben sich gelohnt und dir mindestens {amount} gespart",
    "lead.savedCurrent.atLeast": "Deine jetzigen Abos haben dir mindestens {amount} gespart",
    "lead.usedSaved.atLeast": "Deine genutzten Abos haben dir mindestens {amount} gespart",
    "lead.usedSavedCurrent.atLeast": "Deine jetzt genutzten Abos haben dir mindestens {amount} gespart",
    "compare.cheapest.one": "Am günstigsten wäre {what} gewesen: {amount}",
    "compare.cheapest.other": "Am günstigsten wären {what} gewesen: {amount}",
    "compare.cheapest.atLeast.one": "Am günstigsten wäre {what} gewesen: mindestens {amount}",
    "compare.cheapest.atLeast.other": "Am günstigsten wären {what} gewesen: mindestens {amount}",
    "compare.cheapestTickets": "Am günstigsten wären nur Tageskarten gewesen: {amount}",
    "compare.cheapestTickets.atLeast": "Am günstigsten wären nur Tageskarten gewesen: mindestens {amount}",
    "plan.same.one": "Mit demselben {count} Tag",
    "plan.same.other": "Mit denselben {count} Tagen",
    "plan.with.one": "Mit {count} Tag",
    "plan.with.other": "Mit {count} Tagen",
    "plan.cheapest.one": "wäre {what} am günstigsten: {amount}",
    "plan.cheapest.other": "wären {what} am günstigsten: {amount}",
    "plan.cheapest.atLeast.one": "wäre {what} am günstigsten: mindestens {amount}",
    "plan.cheapest.atLeast.other": "wären {what} am günstigsten: mindestens {amount}",
    "plan.cheapestTickets": "wären nur Tageskarten am günstigsten: {amount}",
    "plan.cheapestTickets.atLeast": "wären nur Tageskarten am günstigsten: mindestens {amount}",
    "plan.yours.one": "wäre dein Abo am günstigsten",
    "plan.yours.other": "wären deine Abos am günstigsten",
    "plan.close": "ist es zu knapp: {first} oder {second}",
    "compare.yourPass.one": "dein Abo",
    "compare.yourPass.other": "deine Abos",
    "compare.ticketsOnly": "nur Tageskarten",
  };
  return translator({ ...app, ...passes, ...german }, "de");
});

/** Spaces that don't break read as spaces. */
const clean = (text: string | undefined) => text?.replace(/[\u00a0\u202f]/g, " ");
const NOW = "2026-03-20";
const eur = { amount: "60.00", currency: "EUR" };
afterEach(cleanup);

/** A screen with the answer of the comparison; returns once `ready` is on it. */
async function show(screen: React.ReactNode, answer: Comparison | NextComparison, ready = "[data-top] h2") {
  cleanup();
  vi.stubGlobal("fetch", async (request: Request) => {
    const { pathname } = new URL(request.url);
    if (pathname !== "/api/v1/me") return Response.json(answer);
    return Response.json({ id: 1, display_name: "Lea", theme: "light", time_zone: "Europe/Zurich", current_season: "2025-2026", flags: {} });
  });
  const router = createMemoryRouter([{ path: "*", element: screen }], { initialEntries: ["/passes"] });
  render(
    <QueryClientProvider client={createQueryClient()}>
      <RouterProvider router={router} />
    </QueryClientProvider>,
  );
  await vi.waitFor(() => expect(document.querySelector(ready)).not.toBeNull());
  return clean(document.querySelector(ready)!.textContent!);
}

const one = comparisonRow([compared("A")], "900.00");
const two = comparisonRow([compared("A"), compared("B")], "900.00");
const only = comparisonRow([], "900.00", "900.00", 27);
const unpriced = (row: typeof one) => ({ ...row, unpriced_days: 1 });

test("totals of one, two and three currencies, never added up", () => {
  expect(clean(totalsText([chf("268.00")]))).toBe("CHF 268");
  expect(clean(totalsText([chf("268.00"), eur]))).toBe("CHF 268 und EUR 60");
  expect(clean(totalsText([chf("268.00"), eur, { amount: "40.00", currency: "USD" }]))).toBe("CHF 268, EUR 60 und USD 40");
});

test("a lower bound has a sentence of its own", () => {
  const tickets = ticketDays({ days: [ticketDay()], totals: [chf("208.00")] });
  const lead = (...args: Parameters<typeof passLead>) => clean(passLead(...args)?.text);
  expect(lead([], NOW, tickets)).toBe("Tageskarten haben dich diese Saison CHF 208 gekostet");
  expect(lead([], NOW, { ...tickets, unpriced_days: 1 })).toBe("Tageskarten haben dich diese Saison mindestens CHF 208 gekostet");

  const paid = seasonPass({ name: "A" });
  const lowest = seasonPass({ name: "B", verdict: { from_lowest: true } });
  const unused = seasonPass({ name: "C", verdict: { state: "no_days", days: 0 } });
  const old = seasonPass({ valid_until: "2026-01-01", verdict: { state: "not_paid_off" } });
  expect(lead([paid, paid], NOW, undefined)).toBe("Deine Abos haben sich gelohnt und dir CHF 452 gespart");
  expect(lead([paid, lowest], NOW, undefined)).toBe("Deine Abos haben sich gelohnt und dir mindestens CHF 452 gespart");
  expect(lead([paid, lowest, old], NOW, undefined)).toBe("Deine jetzigen Abos haben dir mindestens CHF 452 gespart");
  expect(lead([paid, lowest, unused], NOW, undefined)).toBe("Deine genutzten Abos haben dir mindestens CHF 452 gespart");
  expect(lead([paid, lowest, unused, old], NOW, undefined)).toBe("Deine jetzt genutzten Abos haben dir mindestens CHF 452 gespart");

  expect(clean(figures(paid))).toBe("18 Tage · CHF 54.44 pro Tag · CHF 226 gespart");
  expect(clean(figures(lowest))).toBe("18 Tage · CHF 54.44 pro Tag · mindestens CHF 226 gespart");
});

test.each([
  ["a pass", one, "Am günstigsten wäre A gewesen"],
  ["two passes", two, "Am günstigsten wären A + B gewesen"],
  ["day tickets only", only, "Am günstigsten wären nur Tageskarten gewesen"],
])("the comparison, %s, with and without a lower bound", async (_, row, sentence) => {
  const at = (found: typeof row) => show(<ComparePage />, comparison({ rows: [found], mine: null }));
  expect(await at(row)).toBe(`${sentence}: CHF 900`);
  expect(await at(unpriced(row))).toBe(`${sentence}: mindestens CHF 900`);
});

test.each([
  ["a pass", [0], one, "wäre A am günstigsten: CHF 900"],
  ["two passes", [0], two, "wären A + B am günstigsten: CHF 900"],
  ["a pass, at least", [0], unpriced(one), "wäre A am günstigsten: mindestens CHF 900"],
  ["two passes, at least", [0], unpriced(two), "wären A + B am günstigsten: mindestens CHF 900"],
  ["day tickets", [0], only, "wären nur Tageskarten am günstigsten: CHF 900"],
  ["day tickets, at least", [0], unpriced(only), "wären nur Tageskarten am günstigsten: mindestens CHF 900"],
] as const)("next season, %s: the days on their line, then the rest with its verb first", async (_, named, row, says) => {
  const found = nextComparison({ named: [...named], rows: [row] });
  expect(await show(<NextSeasonPage />, found)).toBe(`Mit denselben 27 Tagen ${says}`);
  expect(document.querySelectorAll("h2[class*='text-'] > span")).toHaveLength(1);
});

test.each([
  [[compared("A")], "wäre dein Abo am günstigsten"],
  [[compared("A"), compared("B")], "wären deine Abos am günstigsten"],
])("next season, your own passes", async (passes, says) => {
  const mine = comparisonRow(passes, "800.00");
  const areas = [{ id: 1, name: "Fictive Alps", days: 27, wanted: 1 }];
  expect(await show(<NextSeasonPage />, nextComparison({ named: [null], mine, areas, days: 1 }))).toBe(`Mit 1 Tag ${says}`);
});

test("next season, too close to call", async () => {
  const found = nextComparison({ verdict: "close", named: [0, null], rows: [only], mine: one });
  expect(await show(<NextSeasonPage />, found)).toBe("Mit denselben 27 Tagen ist es zu knapp: nur Tageskarten oder dein Abo");
});
