import { QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { createMemoryRouter, RouterProvider } from "react-router";
import { afterEach, beforeEach, expect, test, vi } from "vitest";

import type { SeasonPass } from "../api/passes";
import { createQueryClient } from "../app/queryClient";
import { t } from "../messages/passes";
import { chf, seasonPass, ticketDay, ticketDays } from "./fixtures";
import { money, PassesPage } from "./PassesPage";

let without: () => Response;
const asked: string[] = [];

let router: ReturnType<typeof createMemoryRouter>;

function show(answer: () => Response | Promise<Response>, timeZone = "Europe/Zurich") {
  vi.stubGlobal("fetch", async (request: Request) => {
    const { pathname, search } = new URL(request.url);
    if (pathname === "/api/v1/me") {
      return Response.json({ id: 1, display_name: "Lea", theme: "light", time_zone: timeZone, current_season: "2025-2026", flags: {} });
    }
    if (pathname !== "/api/v1/ticket-days") return answer();
    asked.push(search);
    return without();
  });
  router = createMemoryRouter([{ path: "*", element: <PassesPage /> }], { initialEntries: ["/passes"] });
  render(
    <QueryClientProvider client={createQueryClient()}>
      <RouterProvider router={router} />
    </QueryClientProvider>,
  );
}

test("money keeps the point in every language", () => {
  const price = { currency: "CHF", amount: "1234.50" };
  expect((["en", "de", "fr"] as const).map((language) => money(price, language))).toEqual(Array(3).fill("CHF\u00a01\u202f234.50"));
});

const main = () => document.querySelector("main")!.textContent!.replace(/[\u00a0\u202f]/g, " ");

async function shown(...passes: SeasonPass[]) {
  show(() => Response.json(passes));
  await vi.waitFor(() => expect(main()).toContain(t("pass.add")));
}

const texts = (selector: string) =>
  [...document.querySelectorAll(selector)].map((found) => found.textContent!.replace(/[\u00a0\u202f]/g, " "));
const card = () => texts("[data-card]")[0]!;
const large = () => texts("[data-verdict]")[0];
const rows = () => texts("[data-earlier] li");

beforeEach(() => {
  without = () => Response.json(ticketDays());
  asked.length = 0;
  vi.useFakeTimers({ toFake: ["Date"] });
  vi.setSystemTime(new Date("2026-03-20T12:00:00Z"));
});
afterEach(() => {
  cleanup();
  vi.useRealTimers();
});

test("a paid off pass: when, the bar with its amounts, and the figures", async () => {
  await shown(seasonPass());
  expect(document.querySelector("h1")!.textContent).toBe("Your passes");
  expect(main()).toContain("Compared with one full-day ticket per ski day.");
  expect(card()).toContain("Fictive Alps1 Nov 2025 – 30 Apr 2026");
  expect(large()).toBe("Paid off on 14 Feb, day 15");
  expect(card()).toContain("Day tickets CHF 1 206Pass CHF 980");
  expect(card()).toContain("18 days · CHF 54.44 a day · CHF 226 saved");
  // The price stands under the bar, not twice
  expect(card().match(/CHF 980/g)).toHaveLength(1);
  const link = screen.getByRole("link", { name: t("pass.add") });
  expect(link.getAttribute("href")).toBe("/passes/new");
  expect(document.querySelector("a[href^='/cost']")).toBeNull();
});

test.each([
  ["1206.00", "980.00", 100, (980 / 1206) * 100],
  ["232.00", "420.00", (232 / 420) * 100, 100],
])("tickets %s against a price of %s fill the bar to %f %% with the mark at %f %%", async (tickets, price, fill, mark) => {
  await shown(seasonPass({ price: chf(price), verdict: { tickets: chf(tickets) } }));
  // The DOM keeps fewer digits of a percentage
  expect(parseFloat(document.querySelector<HTMLElement>("[data-fill]")!.style.width)).toBeCloseTo(fill, 3);
  expect(parseFloat(document.querySelector<HTMLElement>("[data-mark]")!.style.left)).toBeCloseTo(mark, 3);
  // The tickets are what is ridden; the price is a dark mark, not the blue of what can be tapped
  expect(document.querySelector("[data-fill]")!.classList.contains("bg-ridden")).toBe(true);
  expect(document.querySelector("[data-mark]")!.classList.contains("bg-text-primary")).toBe(true);
});

test("with tickets missing: at the latest, and the sums are lower bounds", async () => {
  await shown(seasonPass({ verdict: { at_latest: true, unpriced_days: 2 } }));
  expect(large()).toBe("Paid off by 14 Feb at the latest");
  expect(card()).toContain("Day tickets at least CHF 1 206");
  expect(card()).toContain("at least CHF 226 saved");
});

test("nothing saved is not said, and one day is one day", async () => {
  await shown(seasonPass({ verdict: { saving: chf("0.00"), days: 1, paid_off_day: 1, cost_per_day: chf("980.00") } }));
  expect(card()).toContain("1 day · CHF 980 a day");
  expect(card()).not.toContain("saved");
  expect(card()).not.toContain("1 days");
});

test("a pass longer than a year says the year of the day", async () => {
  await shown(seasonPass({ valid_until: "2026-11-01" }));
  expect(large()).toBe("Paid off on 14 Feb 2026, day 15");
});

test("a pass of exactly one year does not", async () => {
  await shown(seasonPass({ valid_until: "2026-10-31" }));
  expect(large()).toBe("Paid off on 14 Feb, day 15");
});

test("a free pass: no bar, and its price with the dates", async () => {
  await shown(seasonPass({ price: chf("0.00"), verdict: { saving: chf("1206.00"), cost_per_day: chf("0.00") } }));
  expect(document.querySelector("[data-bar]")).toBeNull();
  expect(card()).toContain("30 Apr 2026 · Pass CHF 0");
  expect(card()).toContain("CHF 0 a day · CHF 1 206 saved");
});

const open = { state: "open", days: 4, cost_per_day: chf("105.00"), tickets: chf("232.00"), saving: chf("-188.00"), paid_off_on: null, paid_off_day: null } as const;

test.each([
  [4, "About 4 more days to pay off"],
  [1, "About 1 more day to pay off"],
  [null, "Not paid off yet"],
])("an open pass with %s days to go says %o", async (more_days, text) => {
  await shown(seasonPass({ price: chf("420.00"), verdict: { ...open, more_days } }));
  expect(large()).toBe(text);
  expect(card()).toContain("4 days · CHF 105 a day");
  expect(document.querySelector("[data-bar]")).not.toBeNull();
  expect(card()).not.toContain("188");
});

const unpriced = { state: "unpriced", days: 6, cost_per_day: chf("115.00"), tickets: null, saving: null, paid_off_on: null, paid_off_day: null } as const;

test.each([
  [6, "Pays off if the 6 missing tickets cost CHF 115 or more on average"],
  [1, "Pays off if the missing ticket costs CHF 115 or more"],
])("an unpriced pass with %i missing: the price of a day, then what the tickets must cost", async (unpriced_days, text) => {
  await shown(seasonPass({ price: chf("690.00"), verdict: { ...unpriced, unpriced_days, break_even_ticket: chf("115.00") } }));
  expect(large()).toBe("CHF 115 a ski day");
  expect(card()).toContain(text);
  expect(card()).toContain("Pass CHF 690");
  expect(card()).toContain("6 days");
  // Said once, and no bar that would draw a missing price as nothing
  expect(card().match(/a ski day|a day/g)).toHaveLength(1);
  expect(document.querySelector("[data-bar]")).toBeNull();
});

test.each([
  [6, "Paid off if the 6 missing tickets cost CHF 115 or more on average"],
  [1, "Paid off if the missing ticket cost CHF 115 or more"],
])("an ended unpriced pass with %i missing is in the past tense", async (unpriced_days, text) => {
  await shown(seasonPass({ valid_until: "2026-03-19", verdict: { ...unpriced, unpriced_days, break_even_ticket: chf("115.00") } }));
  expect(rows()[0]).toBe(`Fictive Alps2025/26${text}`);
  expect(document.querySelector("[data-card]")).toBeNull();
  expect(main()).toContain(t("passes.noCurrent"));
});

const none = { days: 0, cost_per_day: null, tickets: null, saving: null, paid_off_on: null, paid_off_day: null } as const;

test.each([
  ["no_days", 0, "No ski days yet"],
  ["no_days", 3, "No ski days counted for this pass yet"],
  ["not_started", 0, "Starts 1 Nov 2025"],
] as const)("%s with %i days elsewhere says %o", async (state, days_on_other_pass, text) => {
  await shown(seasonPass({ verdict: { ...none, state, days_on_other_pass } }));
  expect(large()).toBe(text);
  expect(card()).toContain("Pass CHF 980");
  expect(card()).not.toContain("0 days");
  expect(document.querySelector("[data-bar]")).toBeNull();
});

test.each([
  [1, "1 day counts for another pass"],
  [3, "3 days count for another pass"],
])("%i days on another pass", async (days_on_other_pass, text) => {
  await shown(seasonPass({ verdict: { days_on_other_pass } }));
  expect(card()).toContain(text);
});

test.each([
  [18, "-188.00", 0, "CHF 188 more than day tickets"],
  [1, "-188.00", 0, "CHF 188 more than a day ticket"],
  [0, "-188.00", 0, "No ski days"],
  [0, "0.00", 0, "No ski days"],
  [0, "-188.00", 2, "No ski days counted for this pass"],
])("an ended pass with %i days, saving %s and %i elsewhere: %o", async (days, saving, days_on_other_pass, text) => {
  // The state says that it ended, whatever this phone's date says
  await shown(seasonPass({ verdict: { ...none, state: "not_paid_off", days, days_on_other_pass, saving: chf(saving) } }));
  expect(rows()).toEqual([`Fictive Alps2025/26${text}`]);
});

test("an ended paid off pass is a row with the day", async () => {
  await shown(seasonPass({ valid_from: "2025-01-01", valid_until: "2025-12-31", verdict: { paid_off_on: "2025-02-14" } }));
  expect(rows()).toEqual(["Fictive Alps2025Paid off on 14 Feb, day 15"]);
});

test.each([
  // 20 March, 12:00 UTC: already the 21st in Auckland
  ["Europe/Zurich", "2026-03-20", 1],
  ["Europe/Zurich", "2026-03-19", 0],
  ["Pacific/Auckland", "2026-03-20", 0],
])("in %s a paid off pass until %s is current: %i", async (zone, valid_until, cards) => {
  show(() => Response.json([seasonPass({ valid_until })]), zone);
  await vi.waitFor(() => expect(main()).toContain(t("pass.add")));
  expect(document.querySelectorAll("[data-card]")).toHaveLength(cards);
  expect(rows()).toHaveLength(1 - cards);
});

test("cards first, then the earlier ones, each in the order of the API; a pass without a name", async () => {
  await shown(
    seasonPass({ id: 1, name: "Lone Peak" }),
    seasonPass({ id: 2, name: "Home Hill", valid_until: "2026-01-31" }),
    seasonPass({ id: 3, name: "" }),
    seasonPass({ id: 4, name: "Old Hill", valid_from: "2023-11-01", valid_until: "2024-04-30" }),
  );
  expect(texts("[data-card] h2")).toEqual(["Lone Peak", "Your pass"]);
  expect(rows().map((row) => row.slice(0, row.indexOf("Paid")))).toEqual(["Home Hill2025/26", "Old Hill2023/24"]);
  expect(main()).not.toContain(t("passes.noCurrent"));
});

test("without a pass: what the tab shows, and the way to add one as a button", async () => {
  show(() => Response.json([]));
  expect(await screen.findByText(t("passes.empty"))).toBeDefined();
  const links = screen.getAllByRole("link", { name: t("pass.add") });
  expect(links.map((link) => link.getAttribute("href"))).toEqual(["/passes/new"]);
  expect(links[0]!.className).toContain("bg-btn-primary-bg");
});

test("loading, then a failure with another try", async () => {
  let fail = true;
  show(() => (fail ? Response.json({}, { status: 400 }) : Response.json([seasonPass()])));
  expect(screen.getByText(t("app.loading"))).toBeDefined();
  expect((await screen.findByRole("alert")).textContent).toContain(t("app.error"));
  fail = false;
  fireEvent.click(screen.getByRole("button", { name: t("app.retry") }));
  await vi.waitFor(() => expect(large()).toBe("Paid off on 14 Feb, day 15"));
});

const line = () => texts("[data-without]")[0];
const days = (count: number) => Array.from({ length: count }, (_, i) => ticketDay({ date: `2026-01-${String(20 - i)}` }));

test.each([
  ["all priced", ticketDays({ days: days(4), totals: [chf("268.00")] }), "4 days, CHF 268 in day tickets"],
  [
    "prices missing",
    ticketDays({ days: days(4), totals: [chf("134.00")], unpriced_days: 2 }),
    "4 days, at least CHF 134, 2 prices missing",
  ],
  [
    "two currencies, never added up",
    ticketDays({ days: days(2), totals: [chf("67.00"), { amount: "60.00", currency: "EUR" }] }),
    "2 days, CHF 67 and EUR 60 in day tickets",
  ],
  ["no price at all", ticketDays({ days: days(1), unpriced_days: 1 }), "1 day, 1 price missing"],
  ["a free ticket", ticketDays({ days: days(1), totals: [chf("0.00")] }), "1 day, CHF 0 in day tickets"],
])("the days without a pass, %s", async (_, found, what) => {
  without = () => Response.json(found);
  await shown(seasonPass());
  await vi.waitFor(() => expect(line()).toBe(`Without a pass this season: ${what}`));
  expect(asked).toEqual(["?season=2025-2026"]);
  expect(document.querySelector("[data-without]")!.getAttribute("href")).toBe("/passes/without");
});

test("no day without a pass: no line; also without any pass there is one", async () => {
  await shown(seasonPass());
  await vi.waitFor(() => expect(asked).toHaveLength(1));
  expect(line()).toBeUndefined();
  cleanup();
  without = () => Response.json(ticketDays({ days: days(2), unpriced_days: 2 }));
  show(() => Response.json([]));
  await vi.waitFor(() => expect(line()).toContain("2 days"));
});

test("the days without a pass that can't be loaded offer another try", async () => {
  without = () => Response.json({}, { status: 400 });
  await shown(seasonPass());
  await vi.waitFor(() => expect(main()).toContain(t("passes.withoutFailed")));
  without = () => Response.json(ticketDays({ days: days(1), unpriced_days: 1 }));
  fireEvent.click(screen.getByRole("button", { name: t("app.retry") }));
  await vi.waitFor(() => expect(line()).toContain("1 price missing"));
});

test("cards and earlier rows open the page of their pass", async () => {
  await shown(seasonPass({ id: 7 }), seasonPass({ id: 9, name: "Old Hill", valid_until: "2026-01-31" }));
  expect(screen.getByRole("link", { name: "Fictive Alps" }).getAttribute("href")).toBe("/passes/7");
  expect(screen.getByRole("link", { name: "Old Hill" }).getAttribute("href")).toBe("/passes/9");
});

test.each([
  ["adding the first pass", [], () => t("pass.add"), "/passes/new"],
  ["adding another", [seasonPass()], () => t("pass.add"), "/passes/new"],
  ["a running pass", [seasonPass({ id: 7 })], () => "Fictive Alps", "/passes/7"],
  ["an earlier one", [seasonPass({ id: 8, valid_until: "2026-03-19" })], () => "Fictive Alps", "/passes/8"],
])("the link for %s says that the tab is before it", async (_, passes, name, to) => {
  await shown(...passes);
  fireEvent.click(screen.getByRole("link", { name: name() }));
  await vi.waitFor(() => expect(router.state.location.pathname).toBe(to));
  expect(router.state.location.state).toEqual({ fromTab: true });
});

// Day tickets with a range: the lowest price counts

const ranged = ticketDay({ ticket_high: chf("89.00") });

test("open with a range: at most so many days, and the tickets are at least that much", async () => {
  const verdict = { state: "open", from_lowest: true, days: 4, tickets: chf("232.00"), saving: chf("-188.00"), paid_off_on: null, paid_off_day: null, more_days: 4 } as const;
  await shown(seasonPass({ price: chf("420.00"), valid_until: "2027-04-30", verdict }));
  expect(large()).toBe("At most about 4 more days to pay off");
  expect(card()).toContain("Day tickets at least CHF 232");
});

test("paid off with a range: at the latest, and at least that much saved", async () => {
  await shown(seasonPass({ verdict: { at_latest: true, from_lowest: true } }));
  expect(large()).toBe("Paid off by 14 Feb at the latest");
  expect(card()).toContain("at least CHF 226 saved");
});

test("a range only after the day it paid off leaves the day as it is", async () => {
  await shown(seasonPass({ verdict: { from_lowest: true } }));
  expect(large()).toBe("Paid off on 14 Feb, day 15");
  expect(card()).toContain("at least CHF 226 saved");
});

test("not paid off with a range: up to so much more than day tickets", async () => {
  const verdict = { state: "not_paid_off", from_lowest: true, saving: chf("-188.00"), paid_off_on: null, paid_off_day: null } as const;
  await shown(seasonPass({ verdict }));
  expect(rows()[0]).toContain("Up to CHF 188 more than day tickets");
});

test("unpriced with a range: the words are those of a missing price", async () => {
  const verdict = { state: "unpriced", from_lowest: true, days: 2, unpriced_days: 1, break_even_ticket: chf("115.00"), saving: null, paid_off_on: null, paid_off_day: null } as const;
  await shown(seasonPass({ valid_until: "2027-04-30", verdict }));
  expect(card()).toContain("Pays off if the missing ticket costs CHF 115 or more");
});

test("days without a pass with a range: at least, though no price is missing", async () => {
  without = () => Response.json(ticketDays({ days: [ranged], totals: [chf("65.00")] }));
  await shown(seasonPass());
  await vi.waitFor(() => expect(main()).toContain("Without a pass this season: 1 day, at least CHF 65"));
});

test("opens with one sentence, before the cards, those in use first and a pass without a day quieter", async () => {
  await shown(seasonPass({ id: 2, name: "Spare Card", verdict: { state: "no_days", days: 0 } }), seasonPass({ name: "Muster Card" }));
  expect(texts("[data-lead]")).toEqual(["Muster Card has paid off"]);
  expect(texts("[data-card] h2")).toEqual(["Muster Card", "Spare Card"]);
  const [used, spare] = [...document.querySelectorAll("[data-verdict]")];
  expect([used!.className.includes("font-extrabold"), spare!.className.includes("font-extrabold")]).toEqual([true, false]);
});

test("without a pass the sentence says the cost, and the card only the days", async () => {
  without = () => Response.json(ticketDays({ days: [ticketDay()], totals: [chf("67.00")] }));
  show(() => Response.json([]));
  await vi.waitFor(() => expect(texts("[data-lead]")).toEqual(["Day tickets have cost you CHF 67 this season"]));
  await vi.waitFor(() => expect(main()).toContain("Without a pass this season: 1 day"));
  expect(main().match(/CHF 67/g)).toHaveLength(1);
  expect(main()).not.toContain("Compared with one full-day ticket");
});

test("without a pass and without the days there is no sentence", async () => {
  without = () => new Response(null, { status: 400 });
  await shown();
  await vi.waitFor(() => expect(main()).toContain(t("passes.withoutFailed")));
  expect(document.querySelector("[data-lead]")).toBeNull();
  expect(main()).toContain("Compared with one full-day ticket per ski day.");
});

const fills = () => document.querySelector("main")!.classList.contains("side:@container");

test("two columns with an earlier pass: the current ones and the ways on left, then the earlier ones", async () => {
  await shown(seasonPass({ id: 1 }), seasonPass({ id: 9, name: "Old Hill", valid_until: "2026-01-31" }));
  expect(fills()).toBe(true);
  const grid = document.querySelector("[data-earlier]")!.parentElement!.parentElement!;
  expect(grid.classList.contains("@min-[56rem]:grid")).toBe(true);
  const [current, earlier] = [...grid.children];
  expect(current!.querySelector("[data-card]")).not.toBeNull();
  expect(current!.textContent).toContain(t("pass.add"));
  expect(earlier!.querySelector("[data-earlier]")).not.toBeNull();
});

test("one column without an earlier pass", async () => {
  await shown(seasonPass());
  expect(fills()).toBe(false);
  expect(document.querySelector('main [class*="grid-cols-2"]')).toBeNull();
});
