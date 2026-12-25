import { QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { createMemoryRouter, RouterProvider } from "react-router";
import { afterEach, expect, test, vi } from "vitest";

import { createQueryClient } from "../app/queryClient";
import { t } from "../messages/season";
import { noRecap, type Recap, recap, recapArea } from "./fixtures";
import { SeasonPage } from "./SeasonPage";

const me = { id: 1, display_name: "Lea", theme: "light", time_zone: "Europe/Zurich", current_season: "2026-2027", flags: {} };
const SEASONS = ["2026-2027", "2025-2026", "2024-2025"];

type Answer = (season: string) => Response | Promise<Response>;
let client = createQueryClient();

function show(address = "/season", answer: Answer = (season) => Response.json({ ...recap, season })) {
  const asked: string[] = [];
  vi.stubGlobal("fetch", async (request: Request) => {
    const url = new URL(request.url);
    if (url.pathname === "/api/v1/me") return Response.json(me);
    if (url.pathname === "/api/v1/seasons") return Response.json({ seasons: SEASONS });
    asked.push(url.pathname + url.search);
    return answer(url.searchParams.get("season")!);
  });
  client = createQueryClient();
  const router = createMemoryRouter([{ path: "/season", element: <SeasonPage /> }], { initialEntries: [address] });
  render(
    <QueryClientProvider client={client}>
      <RouterProvider router={router} />
    </QueryClientProvider>,
  );
  return { asked, router };
}

const answering = (change: Partial<Recap>): Answer => () => Response.json({ ...recap, ...change });
const heading = () => screen.getByRole("heading", { level: 1 }).textContent;
const select = () => screen.getByRole<HTMLSelectElement>("combobox", { name: t("season.period") });
const main = () => screen.getByRole("main").textContent;
const rows = () => [...document.querySelectorAll("section li")];

afterEach(cleanup);

test("a past season: title, dates, what was new, days and areas, the figures last", async () => {
  const { asked } = show("/season?season=2025-2026");
  await screen.findByText("Fictive Peak");
  expect(asked).toEqual(["/api/v1/recap?season=2025-2026"]);
  expect(heading()).toBe("Season 2025/26");
  expect(main()).toContain("22 Nov 2025 – 12 Apr 2026");
  expect(document.querySelector("mark")?.textContent).toBe("74 new pistes, 31 new lifts");
  expect(screen.getByText("45 ski days in 6 areas, 2 of them for the first time")).toBeDefined();
  const figures = screen.getByRole("list", { name: "The season in figures" });
  expect([...figures.children].map((item) => item.textContent)).toEqual(["592 lift rides", "219\u202f060 m down", "1\u202f711 km skied"]);
  expect(main()!.indexOf("lift rides")).toBeGreaterThan(main()!.indexOf("Probehorn"));
});

test("an area leads to its page in the season, one without a page leads nowhere", async () => {
  show("/season?season=2025-2026");
  await screen.findByText("Fictive Peak");
  expect(rows()).toHaveLength(6);
  expect(rows()[0]!.textContent).toBe("Fictive Peak5 new pistes, 1 new lift16 days");
  expect(rows()[0]!.querySelector("a")?.getAttribute("href")).toBe("/areas/1?season=2025-2026");
  expect(rows()[3]!.textContent).toContain("First time · 42 new pistes, 21 new lifts");
  expect(rows()[4]!.textContent).toBe("Sampletal3 days");
  expect(rows()[5]!.querySelector("a")).toBeNull();
  expect(rows()[5]!.textContent).toContain("1 day");
});

test("days without a ski area are said under the areas", async () => {
  show("/season", answering({ days_without_area: 2 }));
  expect(await screen.findByText("2 ski days without a ski area")).toBeDefined();
});

test.each([
  [1, [recapArea(1, "A", 1)], "1 ski day in 1 area"],
  [1, [recapArea(1, "A", 1, { first_time: true })], "1 ski day in 1 area, for the first time"],
  [2, [recapArea(1, "A", 2, { first_time: true }), recapArea(2, "B", 1, { first_time: true })], "2 ski days in 2 areas, all of them for the first time"],
  [3, [], "3 ski days"],
])("%i days: %#", async (days, areas, sentence) => {
  show("/season", answering({ days, areas }));
  expect(await screen.findByText(sentence)).toBeDefined();
  // No area, no section for them
  expect(screen.queryByRole("heading", { level: 2 }) === null).toBe(!areas.length);
});

test("without anything new there is no line for it, and a figure of 0 is left out", async () => {
  show("/season", answering({ new: { lifts: 0, pistes: 0 }, lift_rides: 0, descent: 0, distance: 0 }));
  await screen.findByText("Fictive Peak");
  expect(document.querySelector("mark")).toBeNull();
  expect(screen.queryByRole("list", { name: "The season in figures" })).toBeNull();
});

test.each(["/season", "/season?season=this", "/season?season=2026-2027", "/season?season=nonsense", "/season?season=2024-2026", "/season?season="])(
  "%s is this season, so far",
  async (address) => {
    const { asked } = show(address, answering({ first: "2026-12-18", last: "2026-12-20" }));
    await screen.findByText("Fictive Peak");
    expect(asked).toEqual(["/api/v1/recap?season=2026-2027"]);
    expect(heading()).toBe("Season 2026/27");
    expect(main()).toContain("So far, until 20 Dec 2026");
    expect(select().value).toBe("this");
    expect(rows()[0]!.querySelector("a")?.getAttribute("href")).toBe("/areas/1?season=this");
  },
);

test("the select has no all time, and keeps the choice in the address", async () => {
  const { router, asked } = show("/season", (season) => Response.json(season === "2024-2025" ? noRecap(season) : recap));
  await vi.waitFor(() => expect(select().options).toHaveLength(3));
  expect([...select().options].map((option) => option.textContent)).toEqual(["This season", "2025/26", "2024/25"]);
  fireEvent.change(select(), { target: { value: "2024-2025" } });
  expect(await screen.findByText("No ski day in this season.")).toBeDefined();
  expect(router.state.location.search).toBe("?season=2024-2025");
  expect(router.state.historyAction).toBe("REPLACE");
  expect(asked.at(-1)).toBe("/api/v1/recap?season=2024-2025");
  expect(heading()).toBe("Season 2024/25");
  expect(document.querySelector("mark")).toBeNull();
  expect(screen.queryByRole("heading", { level: 2 })).toBeNull();
});

test("loading has the title and the select", async () => {
  show("/season?season=2025-2026", () => new Promise<Response>(() => {}));
  expect(await screen.findByRole("heading", { level: 1, name: "Season 2025/26" })).toBeDefined();
  expect(screen.getByText(t("app.loading"))).toBeDefined();
  expect(select().value).toBe("2025-2026");
});

test("a failure offers the request again", async () => {
  let failing = true;
  // 400 is not retried on its own
  show("/season", () => (failing ? Response.json({}, { status: 400 }) : Response.json(recap)));
  const retry = await screen.findByRole("button", { name: t("app.retry") });
  failing = false;
  fireEvent.click(retry);
  expect(await screen.findByText("Fictive Peak")).toBeDefined();
});

test("a season outside the plan says so, without a retry", async () => {
  show("/season?season=2024-2025", () => Response.json({ error: { code: "plan_limit", message: "", fields: [] } }, { status: 403 }));
  expect(await screen.findByText(t("area.planLimit"))).toBeDefined();
  expect(screen.queryByRole("button", { name: t("app.retry") })).toBeNull();
});

test("what reads the days again reads the season again", async () => {
  let days = 45;
  show("/season", () => Response.json({ ...recap, days }));
  await screen.findByText(/^45 ski days/);
  days = 46;
  await act(() => client.invalidateQueries({ queryKey: ["days"] }));
  expect(await screen.findByText(/^46 ski days/)).toBeDefined();
});
