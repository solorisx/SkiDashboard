import { QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { createMemoryRouter, RouterProvider } from "react-router";
import { afterEach, expect, test, vi } from "vitest";

import type { SeasonPass } from "../api/passes";
import { createQueryClient } from "../app/queryClient";
import { t } from "../messages";
import { chf, seasonPass } from "../passes/fixtures";
import { Cost } from "./Cost";
import { badges, mostRidden, noCost, noRecap, recap, type SeasonCost, seasonCost } from "./fixtures";
import { SeasonPage } from "./SeasonPage";

const me = { id: 1, display_name: "Lea", theme: "light", time_zone: "Europe/Zurich", current_season: "2026-2027", flags: {} };
let client = createQueryClient();

type Answers = { cost?: () => Response | Promise<Response>; passes?: SeasonPass[] | (() => Response); recap?: () => Response; address?: string; soFar?: boolean };

/** The card alone, or with `address` on the season's page. */
function show({ cost = () => Response.json(seasonCost()), passes = [seasonPass()], recap: page, address, soFar = false }: Answers = {}) {
  const asked: string[] = [];
  vi.stubGlobal("fetch", async (request: Request) => {
    const url = new URL(request.url);
    asked.push(url.pathname + url.search);
    if (url.pathname === "/api/v1/me") return Response.json(me);
    if (url.pathname === "/api/v1/seasons") return Response.json({ seasons: ["2025-2026"] });
    if (url.pathname === "/api/v1/recap/cost") return cost();
    if (url.pathname === "/api/v1/passes") return typeof passes === "function" ? passes() : Response.json(passes);
    if (url.pathname === "/api/v1/recap") return page ? page() : Response.json(recap);
    if (url.pathname === "/api/v1/badges") return Response.json(badges);
    if (url.pathname === "/api/v1/areas/most-ridden") return Response.json(mostRidden);
    return Response.json({ lifts: { ridden: 0, total: 0 }, pistes: { ridden: 0, total: 0 }, passes: [] });
  });
  client = createQueryClient();
  const element = address ? <SeasonPage /> : <Cost season="2025-2026" soFar={soFar} />;
  const path = address ?? "/season";
  const router = createMemoryRouter([{ path: "/season", element }], { initialEntries: [path] });
  render(
    <QueryClientProvider client={client}>
      <RouterProvider router={router} />
    </QueryClientProvider>,
  );
  return { asked, router };
}

const answering = (change: Partial<SeasonCost>) => () => Response.json(seasonCost(change));
const card = async () => {
  await screen.findByRole("heading", { name: "What it cost" });
  return document.querySelector('section[aria-labelledby="recap-cost"]')!;
};
const figure = () => document.querySelector("[data-cost]")?.textContent;
const links = () => [...document.querySelectorAll('section[aria-labelledby="recap-cost"] a')].map((a) => [a.getAttribute("href"), a.textContent]);
const settled = () => vi.waitFor(() => expect(client.isFetching()).toBe(0));

afterEach(cleanup);

test("the figure, what it is made of, and the pass with its verdict, leading to it", async () => {
  const { asked } = show();
  await card();
  expect(asked).toContain("/api/v1/recap/cost?season=2025-2026");
  expect(figure()).toBe("CHF\u00a041.09 a ski dayPass CHF\u00a0890 · day tickets CHF\u00a0959 for 15 days");
  expect(links()).toEqual([["/passes/1", "Fictive AlpsPaid off on 14 Feb, day 15"]]);
});

test("while the season runs it says so far, and a range says at least", async () => {
  show({ soFar: true, cost: answering({ from_lowest: true }) });
  await card();
  expect(figure()).toBe("At least CHF\u00a041.09 a ski day so farPass CHF\u00a0890 · day tickets at least CHF\u00a0959 for 15 days");
});

test("two passes: each with its line of the Passes tab, an unpriced one with both", async () => {
  const open = seasonPass({
    id: 2,
    name: "Home Hill",
    valid_until: "2099-04-30",
    verdict: { state: "unpriced", unpriced_days: 2, cost_per_day: chf("115.00"), break_even_ticket: chf("80.00") },
  });
  show({ passes: [seasonPass(), open], cost: answering({ pass_ids: [2, 1], passes: [chf("1400.00")], tickets: [], ticket_days: 0 }) });
  await card();
  expect(figure()).toBe("CHF\u00a041.09 a ski dayPasses CHF\u00a01\u202f400");
  expect(links().map(([, text]) => text)).toEqual([
    "Home HillPays off if the 2 missing tickets cost CHF\u00a080 or more on average",
    "Fictive AlpsPaid off on 14 Feb, day 15",
  ]);
});

test("a pass that has ended speaks of the past", async () => {
  const short = seasonPass({ valid_until: "2026-04-30", verdict: { state: "not_paid_off", saving: chf("-188.00") } });
  const unpriced = seasonPass({
    id: 2,
    name: "Home Hill",
    verdict: { state: "unpriced", unpriced_days: 2, cost_per_day: chf("115.00"), break_even_ticket: chf("80.00") },
  });
  show({ passes: [short, unpriced], cost: answering({ pass_ids: [1, 2] }) });
  await card();
  expect(links().map(([, text]) => text)).toEqual([
    "Fictive AlpsCHF\u00a0188 more than day tickets",
    "Home HillPaid off if the 2 missing tickets cost CHF\u00a080 or more on average",
  ]);
});

test("only day tickets", async () => {
  const { asked } = show({ cost: answering({ pass_ids: [], passes: [], tickets: [chf("60.00")], ticket_days: 1 }) });
  await card();
  expect(figure()).toBe("CHF\u00a041.09 a ski dayDay tickets CHF\u00a060 for 1 day");
  expect(links()).toEqual([]);
  expect(asked).not.toContain("/api/v1/passes");
});

test.each([
  [true, "/passes/without"],
  [false, "/passes/without?season=all"],
])("missing prices: no figure, the reason and where they are entered (so far: %s)", async (soFar, address) => {
  show({ soFar, cost: answering({ per_day: null, reason: "missing", unpriced_days: 2 }) });
  await card();
  expect(figure()).toBe(
    "Pass CHF\u00a0890 · day tickets CHF\u00a0959 for 13 days2 days without your priceEnter what you paid to see the cost per day.",
  );
  expect(links()[0]).toEqual([address, "2 days without your price"]);
});

test.each([
  ["currencies", "No figure per day: two currencies aren't added up."],
  ["two_seasons", "No figure per day: a pass also counts days of another season."],
] as const)("%s: no figure, the parts and the reason", async (reason, text) => {
  show({ cost: answering({ per_day: null, reason, passes: [chf("890.00"), { amount: "60.00", currency: "EUR" }], tickets: [] }) });
  await card();
  expect(figure()).toBe(`Pass CHF\u00a0890 and EUR\u00a060${text}`);
});

test("days without a ski area are said not to count", async () => {
  show({ cost: answering({ days_without_area: 1 }) });
  await card();
  expect(figure()).toContain("1 day without a ski area isn't counted.");
});

test("a pass bought but not used is named and said not to be included", async () => {
  const spare = seasonPass({ id: 2, name: "Spare Hill" });
  show({ passes: [seasonPass(), spare], cost: answering({ unused_pass_ids: [2] }) });
  await card();
  expect(links()[1]).toEqual(["/passes/2", "Spare HillNot included: no ski day of this season counts for it."]);
});

test("only an unused pass: no figure, the pass alone", async () => {
  show({ cost: () => Response.json({ ...noCost, unused_pass_ids: [1] }) });
  await card();
  expect(figure()).toBeUndefined();
  expect(links()).toHaveLength(1);
});

test("without a pass and a ticket day there is no card and no heading", async () => {
  show({ cost: () => Response.json(noCost) });
  await settled();
  expect(document.body.textContent).toBe("");
});

test("the page doesn't wait for the cost", async () => {
  show({ address: "/season?season=2025-2026", cost: () => new Promise<Response>(() => {}) });
  expect(await screen.findByRole("heading", { name: "Areas" })).toBeDefined();
  expect(screen.queryByRole("heading", { name: "What it cost" })).toBeNull();
});

test("on the page it comes after the areas and before the figures; a season without a day still names a pass", async () => {
  show({ address: "/season?season=2025-2026" });
  await card();
  const main = screen.getByRole("main").textContent!;
  expect(main.indexOf("What it cost")).toBeGreaterThan(main.indexOf("Probehorn"));
  expect(main.indexOf("What it cost")).toBeLessThan(main.lastIndexOf("lift rides"));
  cleanup();
  show({ address: "/season?season=2025-2026", recap: () => Response.json(noRecap("2025-2026")), cost: () => Response.json({ ...noCost, unused_pass_ids: [1] }) });
  await card();
  expect(screen.getByText("No ski day in this season.")).toBeDefined();
});

test("all time has no cost", async () => {
  const { asked } = show({ address: "/season?season=all", recap: () => Response.json({ ...recap, season: null, seasons: [] }) });
  await screen.findByRole("heading", { level: 1, name: "All seasons" });
  await settled();
  expect(asked.filter((url) => url.startsWith("/api/v1/recap/cost"))).toEqual([]);
});

test.each(["cost", "passes"])("when the %s can't be read the card alone says so, and tries again", async (which) => {
  let failing = true;
  // 400 is not retried on its own
  const answer = (body: unknown) => () => (failing ? Response.json({}, { status: 400 }) : Response.json(body));
  show({
    address: "/season?season=2025-2026",
    ...(which === "cost" ? { cost: answer(seasonCost()) } : { passes: answer([seasonPass()]) }),
  });
  expect((await card()).textContent).toContain("The cost can't be shown.");
  expect(screen.getByRole("heading", { name: "Areas" })).toBeDefined();
  failing = false;
  fireEvent.click(screen.getByRole("button", { name: t("app.retry") }));
  await vi.waitFor(() => expect(figure()).toContain("a ski day"));
});

test("what reads the passes again reads the cost again", async () => {
  let amount = "41.09";
  show({ cost: () => Response.json(seasonCost({ per_day: chf(amount) })) });
  await card();
  amount = "50.00";
  await act(() => client.invalidateQueries({ queryKey: ["passes"] }));
  await vi.waitFor(() => expect(figure()).toContain("CHF\u00a050 a ski day"));
});
