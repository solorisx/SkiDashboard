import { QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { createMemoryRouter, RouterProvider } from "react-router";
import { afterEach, expect, test, vi } from "vitest";

import type { TicketDays } from "../api/passes";
import { createQueryClient } from "../app/queryClient";
import { t } from "../messages/passes";
import { chf, ticketDay, ticketDays } from "./fixtures";
import { TicketDaysPage } from "./TicketDaysPage";

const asked: string[] = [];

function show(answer: (season: string) => Response, path = "/passes/without") {
  asked.length = 0;
  vi.stubGlobal("fetch", async (request: Request) => {
    const url = new URL(request.url);
    if (url.pathname === "/api/v1/me") {
      return Response.json({ id: 1, display_name: "Lea", theme: "light", time_zone: "Europe/Zurich", current_season: "2025-2026", flags: {} });
    }
    const season = url.searchParams.get("season") ?? "";
    asked.push(season);
    return answer(season);
  });
  const router = createMemoryRouter([{ path: "/passes/without", element: <TicketDaysPage /> }], { initialEntries: [path] });
  render(
    <QueryClientProvider client={createQueryClient()}>
      <RouterProvider router={router} />
    </QueryClientProvider>,
  );
  return router;
}

const clean = (text: string) => text.replace(/[\u00a0\u202f]/g, " ");
const main = () => clean(document.querySelector("main")!.textContent!);
/** What shows: without what only a screen reader hears. */
const texts = (selector: string) =>
  [...document.querySelectorAll(selector)].map((found) => {
    const shown = found.cloneNode(true) as Element;
    for (const hidden of shown.querySelectorAll(".sr-only")) hidden.remove();
    return clean(shown.textContent!);
  });
const eur = (amount: string) => ({ amount, currency: "EUR" });

const mixed: TicketDays = ticketDays({
  days: [
    ticketDay({ date: "2026-02-03", other_ticket: eur("90.00") }),
    ticketDay({ date: "2026-02-02", ticket: eur("60.00") }),
    ticketDay({ date: "2026-02-01", ticket: null, source: null }),
  ],
  totals: [chf("67.00"), eur("60.00")],
  unpriced_days: 1,
  days_without_area: 2,
});

const me = () => vi.waitFor(() => expect(asked).not.toEqual([]));
afterEach(cleanup);

test("one total per currency, each at least that much while a price is missing", async () => {
  show(() => Response.json(mixed));
  await vi.waitFor(() => expect(texts("[data-total]")).toEqual(["at least CHF 67", "at least EUR 60"]));
  expect(texts("[data-card]")[0]).toContain("3 days · 1 price missing");
  expect(texts("[data-day]")).toEqual([
    "3 Feb 2026Fictive AlpsCHF 67also EUR 90, not counted",
    "2 Feb 2026Fictive AlpsEUR 60",
    "1 Feb 2026Fictive AlpsPrice missing",
  ]);
  expect(main()).toContain("2 days have no ski area and aren't listed.");
  expect(document.querySelector("[data-paid]")).toBeNull();
});

test("this season first; all time by the switch, in the address", async () => {
  const router = show((season) =>
    Response.json(season ? ticketDays() : ticketDays({ days: [ticketDay()], totals: [chf("67.00")] })),
  );
  await me();
  expect(await screen.findByText(t("without.noneSeason"))).toBeDefined();
  expect(asked).toEqual(["2025-2026"]);
  fireEvent.click(screen.getByRole("button", { name: t("areas.allTime") }));
  await vi.waitFor(() => expect(texts("[data-total]")).toEqual(["CHF 67"]));
  expect(asked).toEqual(["2025-2026", ""]);
  expect(router.state.location.search).toBe("?season=all");
  expect(router.state.historyAction).toBe("REPLACE");
});

test("all time from the address, with nothing", async () => {
  show(() => Response.json(ticketDays()), "/passes/without?season=all");
  expect(await screen.findByText(t("without.none"))).toBeDefined();
  expect(main()).not.toContain("have no ski area");
});

test("loading, a failure with another try", async () => {
  let fail = true;
  show(() => (fail ? Response.json({}, { status: 400 }) : Response.json(ticketDays())));
  expect(screen.getByText(t("app.loading"))).toBeDefined();
  expect((await screen.findByRole("alert")).textContent).toContain(t("app.error"));
  fail = false;
  fireEvent.click(screen.getByRole("button", { name: t("app.retry") }));
  expect(await screen.findByText(t("without.noneSeason"))).toBeDefined();
});

test("a range: the row shows it, and the total is at least the lowest prices", async () => {
  const found = ticketDays({
    days: [
      ticketDay({ ticket: chf("65.00"), ticket_high: chf("89.00") }),
      ticketDay({ date: "2026-02-01", ticket: null, other_ticket: eur("62.50"), other_ticket_high: eur("80.00") }),
    ],
    totals: [chf("65.00")],
  });
  show(() => Response.json(found));
  await screen.findByRole("heading", { level: 1 });
  await vi.waitFor(() => expect(main()).toContain("CHF 65 to 89"));
  expect(texts("[data-total]")).toEqual(["at least CHF 65"]);
  expect(main()).toContain("EUR 62.50 to 80");
});

test("an own price beside a range isn't called the user's own", async () => {
  const days = [ticketDay({ ticket: chf("70.00"), ticket_high: chf("89.00"), source: "own" })];
  show(() => Response.json(ticketDays({ days, totals: [chf("70.00")] })));
  await screen.findByRole("heading", { level: 1 });
  await vi.waitFor(() => expect(main()).toContain("CHF 70 to 89"));
  expect(main()).not.toContain(t("pass.yourPrice"));
});
