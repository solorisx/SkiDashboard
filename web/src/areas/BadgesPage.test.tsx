import { QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { createMemoryRouter, RouterProvider } from "react-router";
import { afterEach, expect, test, vi } from "vitest";

import type { Badges } from "../api/badges";
import { TICKET } from "../app/Nav";
import { createQueryClient } from "../app/queryClient";
import { FLAG } from "../lines/Medal";
import { LIFTS } from "../lines/signs";
import { t } from "../messages/badges";
import { BadgesPage } from "./BadgesPage";
import { badgeArea, badgePlace, earnedBadge, nextBadge } from "./fixtures";

const error = (status: number, code = "") => Response.json({ error: { code, message: "", fields: [] } }, { status });
const example = { id: 7, name: "Example Pass" };
const onPass = { area: null, network: example };

/** The passes of `/areas/totals`: by default the one of `onPass`. */
const current = [{ name: example.name, area_ids: [3] }];
function show(answer: () => Response | Promise<Response>, path = "/areas/badges", passes = current) {
  vi.stubGlobal("fetch", async (request: Request) => (request.url.includes("/areas/totals") ? Response.json({ passes }) : answer()));
  const router = createMemoryRouter([{ path: "/areas/badges", element: <BadgesPage /> }], { initialEntries: [path] });
  render(
    <QueryClientProvider client={createQueryClient()}>
      <RouterProvider router={router} />
    </QueryClientProvider>,
  );
  return router;
}

const found = (earned: Badges["earned"] = [], next: Badges["next"] = []) => () => Response.json({ earned, next });
/** So many within reach, each of its own area. */
const near = (count: number) =>
  Array.from({ length: count }, (_, i) => nextBadge("lifts", 7, 9, { area: badgeArea(i + 1, `Area ${i + 1}`) }));
/** Every link but the one a level up. */
const linksOfList = () =>
  screen.queryAllByRole("link").filter((link) => link.getAttribute("href") !== "/areas").map((link) => link.textContent);
const section = async (name: RegExp) => screen.findByRole("region", { name });
const rows = (region: HTMLElement) => within(region).queryAllByRole("listitem");

afterEach(cleanup);

/** What a screen reader reads of it. */
const heard = (row: HTMLElement) => {
  const copy = row.cloneNode(true) as HTMLElement;
  for (const hidden of copy.querySelectorAll("[aria-hidden]")) hidden.remove();
  return copy.textContent;
};

test("within reach: name, place, what is left and how far, each row one link to what is missing", async () => {
  show(
    found(
      [],
      [
        nextBadge("red", 23, 24),
        nextBadge("pistes", 98, 102, { step: 50, rarity: "silver" }),
        nextBadge("network_visited", 15, 20, { ...onPass, rarity: "platinum" }),
      ],
    ),
  );
  const listed = rows(await section(/Nearly there/));
  expect(listed.map(heard)).toEqual([
    "Every red pisteFictive Peak, Gold, 1 of 24 red pistes to go",
    "Half of the pistesFictive Peak, Silver, 4 of 102 pistes to go",
    "Every area visitedExample Pass, Platinum, 5 of 20 areas to go",
  ]);
  expect(listed.map((row) => row.querySelector("span[aria-hidden]:not(.flex-col, :has(svg))")?.textContent)).toEqual([
    "1 red piste to go23 of 24",
    "4 pistes to go98 of 102",
    "5 areas to go15 of 20",
  ]);
  const links = listed.map((row) => within(row).getByRole("link"));
  expect(links.map((link) => link.getAttribute("href"))).toEqual([
    "/areas/3?show=left&kind=red",
    "/areas/3?show=left&kind=pistes",
    "/areas?pass=Example+Pass",
  ]);
  for (const row of listed) expect(row.querySelector("[data-ring]")?.getAttribute("aria-hidden")).toBe("true");
  expect(screen.queryByRole("region", { name: /Earned/ })).toBeNull();
});

test.each([
  ["lifts", "1 lift to go", "2 lifts to go"],
  ["pistes", "1 piste to go", "2 pistes to go"],
  ["blue", "1 blue piste to go", "2 blue pistes to go"],
  ["red", "1 red piste to go", "2 red pistes to go"],
  ["black", "1 black piste to go", "2 black pistes to go"],
  ["network_visited", "1 area to go", "2 areas to go"],
  ["network_half", "1 area to go", "2 areas to go"],
] as const)("%s: one and several to go", async (family, one, several) => {
  const change = family.startsWith("network") ? onPass : {};
  show(found([], [nextBadge(family, 8, 9, change), nextBadge(family, 7, 9, { ...change, area: badgeArea(4, "Other") })]));
  const [first, second] = rows(await section(/Nearly there/));
  expect(first!.textContent).toContain(one);
  expect(second!.textContent).toContain(several);
  expect(first!.querySelector(".sr-only")!.textContent).toContain("1 of 9 ");
});

test("the ring is never closed", async () => {
  show(found([], [nextBadge("pistes", 101, 102), nextBadge("red", 1, 2)]));
  const drawn = rows(await section(/Nearly there/)).map((row) => row.querySelectorAll("circle")[1]?.getAttribute("stroke-dasharray"));
  expect(drawn).toEqual(["93 100", "50 100"]);
});

test.each([1, 4])("%i in progress: all of them, and no button", async (count) => {
  show(found([], near(count)));
  expect(rows(await section(/Nearly there/))).toHaveLength(count);
  expect(screen.queryByRole("button")).toBeNull();
});

test("14 in progress: the first 4, then all in place, the focus on the first of the new ones", async () => {
  const router = show(found([], near(14)));
  const region = await section(/Nearly there/);
  expect(rows(region)).toHaveLength(4);
  const button = screen.getByRole("button", { name: t("badges.showAll", { count: 14 }) });
  button.focus();
  fireEvent.click(button);
  await vi.waitFor(() => expect(rows(region)).toHaveLength(14));
  expect(document.activeElement).toBe(within(rows(region)[4]!).getByRole("link"));
  expect(router.state.location.search).toBe("?all=1");
  expect(router.state.historyAction).toBe("REPLACE");
  expect(screen.queryByRole("button")).toBeNull();
});

test("an address with all open leaves the focus on the heading", async () => {
  show(found([], near(6)), "/areas/badges?all=1");
  expect(rows(await section(/Nearly there/))).toHaveLength(6);
  expect(document.activeElement).toBe(screen.getByRole("heading", { level: 1 }));
});

test("nothing in progress: that part is left out", async () => {
  show(found([earnedBadge("lifts")]));
  await section(/Earned 1/);
  expect(screen.queryByRole("region", { name: /Nearly there/ })).toBeNull();
});

test("earned: a card per area with the newest first, then the networks; names from family and step", async () => {
  show(
    found([
      earnedBadge("network_half", { ...onPass, rarity: "legendary" }),
      earnedBadge("lifts", { rarity: "platinum", new_since: 2 }),
      earnedBadge("pistes", { step: 25, rarity: "bronze", area: badgeArea(4, "Musterberg", "AT"), date: "2025-02-16" }),
      earnedBadge("black", { new_since: 1 }),
      earnedBadge("visit", { rarity: "bronze", new_since: 0, area: badgeArea(5, "No Country", null) }),
    ]),
  );
  const region = await section(/Earned 5/);
  await within(region).findByRole("link", { name: /Example Pass/ });
  const cards = within(region).getAllByRole("heading", { level: 3 });
  expect(cards.map((card) => card.textContent)).toEqual(["Fictive PeakSwitzerland", "MusterbergAustria", "No Country", "Example Pass"]);
  expect(cards.map((card) => within(card).getByRole("link").getAttribute("href"))).toEqual([
    "/areas/3",
    "/areas/4",
    "/areas/5",
    "/areas?pass=Example+Pass",
  ]);
  expect(rows(region).map((row) => row.textContent)).toEqual([
    "Every liftPlatinum · 9 Mar 20252 new lifts since",
    "Every black pisteGold · 9 Mar 20251 new black piste since",
    "A quarter of the pistesBronze · 16 Feb 2025",
    "First visitBronze · 9 Mar 2025",
    "Every area half riddenLegendary · 9 Mar 2025",
  ]);
  // Only those with something new lead anywhere
  expect(rows(region).map((row) => within(row).queryByRole("link")?.getAttribute("href") ?? null)).toEqual([
    "/areas/3?show=left&kind=lifts",
    "/areas/3?show=left&kind=black",
    null,
    null,
    null,
  ]);
});

test("an area without a page is named and not linked", async () => {
  const bare = badgeArea(9, "Bare Hill", "CH", false);
  show(found([earnedBadge("lifts", { area: bare, new_since: 1 })], [nextBadge("pistes", 1, 2, { area: bare })]));
  const earned = await section(/Earned 1/);
  expect(within(earned).getByRole("heading", { level: 3 }).textContent).toBe("Bare HillSwitzerland");
  expect(rows(await section(/Nearly there/))[0]!.textContent).toContain("Bare Hill");
  expect(linksOfList()).toEqual([]);
});

test("an area or a network that is gone: the stored name, in a card of its own without a link", async () => {
  show(found([earnedBadge("lifts", { area: null, name: "Old Hill: all lifts" }), earnedBadge("network_half", { area: null })]));
  const region = await section(/Earned 2/);
  expect(within(region).getByRole("heading", { level: 3 }).textContent).toBe(t("badges.unlisted"));
  expect(rows(region).map((row) => row.textContent)).toEqual([
    "Old Hill: all liftsGold · 9 Mar 2025",
    "Stored name of network_halfGold · 9 Mar 2025",
  ]);
  expect(linksOfList()).toEqual([]);
});

test("60 badges and a name of 60 characters", async () => {
  const name = "Panoramaabfahrt Unterer Gletscherweg zur Mittelstation Fern";
  show(found(Array.from({ length: 60 }, (_, i) => earnedBadge("visit", { day_id: i, area: badgeArea(i + 1, name) }))));
  expect(rows(await section(/Earned 60/))).toHaveLength(60);
});

test("a family the app doesn't know yet is left out: no row, no card, not counted", async () => {
  const unknown = { family: "continent" as never, area: null };
  show(found([earnedBadge("lifts"), earnedBadge("visit", unknown)], [nextBadge("lifts", 1, 2, unknown), ...near(4)]));
  expect(rows(await section(/Earned 1/))).toHaveLength(1);
  expect(within(await section(/Earned 1/)).getAllByRole("heading", { level: 3 })).toHaveLength(1);
  expect(rows(await section(/Nearly there/))).toHaveLength(4);
  expect(screen.queryByRole("button")).toBeNull();
  expect(document.body.textContent).not.toContain("badges.");
});

test("only unknown families: neither part, and not the words for no ski day", async () => {
  show(found([earnedBadge("visit", { family: "continent" as never })]));
  await vi.waitFor(() => expect(document.querySelector("[data-waiting]")).toBeNull());
  expect(screen.queryByRole("region")).toBeNull();
  expect(linksOfList()).toEqual([]);
});

test("loading: room for the list, said to a screen reader", async () => {
  show(() => new Promise<Response>(() => {}));
  expect((await screen.findByRole("status")).textContent).toBe("Loading…");
  expect(document.querySelectorAll("[data-waiting] li")).toHaveLength(4);
});

test("no ski day: the sentence of Areas and the way to import", async () => {
  show(found());
  expect((await screen.findByRole("link", { name: "Import a ski day" })).getAttribute("href")).toBe("/import");
  expect(screen.queryByRole("region")).toBeNull();
});

test("a limited plan: said, without a retry", async () => {
  show(() => error(403, "plan_limit"));
  expect(await screen.findByText(t("badges.planLimit"))).toBeTruthy();
  expect(screen.queryByRole("button")).toBeNull();
});

test("a failure: the message and a retry that works", async () => {
  let fail = true;
  show(() => (fail ? error(400) : found([earnedBadge("lifts")])()));
  const retry = await screen.findByRole("button", { name: "Try again" });
  fail = false;
  fireEvent.click(retry);
  expect(await section(/Earned 1/)).toBeTruthy();
});

const signsIn = (region: HTMLElement) => [...region.querySelectorAll("[data-sign]")].map((sign) => sign.getAttribute("d"));

test("each row has the sign of its family, in the ring and on the medal", async () => {
  show(
    found(
      [earnedBadge("lifts"), earnedBadge("visit"), earnedBadge("network_half", onPass)],
      [nextBadge("network_visited", 1, 9, onPass), nextBadge("lifts", 1, 9)],
    ),
  );
  expect(signsIn(await section(/Nearly there/))).toEqual([TICKET, LIFTS.cabin]);
  expect(signsIn(await section(/Earned/))).toEqual([LIFTS.cabin, FLAG, TICKET]);
});

test.each([
  ["it is on no pass any more", [{ name: "Another Pass", area_ids: [3] }]],
  ["the pass has no covered area", [{ name: "Example Pass", area_ids: [] }]],
])("the card of a pass leads nowhere when %s", async (_, passes) => {
  show(found([earnedBadge("network_half", onPass), earnedBadge("lifts")]), "/areas/badges", passes);
  const region = await section(/Earned 2/);
  // The answer about the passes comes after the list
  await new Promise((done) => setTimeout(done, 50));
  expect(within(region).getAllByRole("link").map((link) => link.getAttribute("href"))).toEqual(["/areas/3"]);
});

test.each([
  [8, 9, "1 of 9 lifts to go"],
  [0, 1, "1 of 1 lift to go"],
  [3, 5, "2 of 5 lifts to go"],
])("read aloud at %i of %i, the word follows the total: %s", async (done, needed, said) => {
  show(found([], [nextBadge("lifts", done, needed)]));
  const [row] = rows(await section(/Nearly there/));
  expect(heard(row!)).toContain(said);
});

test("one not begun is not in progress", async () => {
  show(found([earnedBadge("visit")], [nextBadge("lifts", 0, 3), nextBadge("pistes", 1, 3)]));
  expect(rows(await section(/Nearly there/)).map((row) => heard(row))).toEqual([expect.stringContaining("Every piste")]);
});

test("nothing earned and nothing begun: those not begun are still shown", async () => {
  show(found([], [nextBadge("network_visited", 0, 3, onPass)]));
  expect(rows(await section(/Nearly there/))).toHaveLength(1);
});

test("an area without a name is not called by its number", async () => {
  const area = badgeArea(8, "Unnamed area 123456", "CH", false);
  show(found([earnedBadge("lifts", { area })], [nextBadge("pistes", 1, 2, { area })]));
  expect(within(await section(/Earned 1/)).getByRole("heading", { level: 3 }).textContent).toBe("Unnamed areaSwitzerland");
  expect(rows(await section(/Nearly there/))[0]!.textContent).toContain("Unnamed area");
  expect(document.body.textContent).not.toContain("123456");
});

const grisons = { area: null, place: badgePlace("CH-GR", "Grisons") };
const britain = { area: null, place: badgePlace("GB", "United Kingdom") };
const heading = (card: HTMLElement) => within(card).getByRole("heading", { level: 3 }).textContent;
const credit = () => screen.queryByText(t("badges.credit"), { exact: false });

test("countries and regions: name, what is left, no link; only the region says its country", async () => {
  show(
    found([], [
      nextBadge("region", 1, 4, { ...grisons, step: 50 }),
      nextBadge("country", 2, 3, { ...britain, step: 25 }),
      nextBadge("region", 1, 2, { area: null, place: badgePlace("IT-23", "Aosta Valley"), step: 100 }),
      nextBadge("country", 1, 2, { area: null, place: badgePlace("CZ", "Czechia"), step: 100 }),
    ]),
  );
  const listed = rows(await section(/Nearly there/));
  expect(listed.map(heard)).toEqual([
    "Half of the ski areas of GrisonsSwitzerland, Gold, 3 of 4 areas to go",
    "A quarter of the ski areas of the United Kingdom, Gold, 1 of 3 areas to go",
    "Every ski area of the Aosta ValleyItaly, Gold, 1 of 2 areas to go",
    "Every ski area of the Czech Republic, Gold, 1 of 2 areas to go",
  ]);
  expect(listed[0]!.textContent).toContain("3 areas to go");
  expect(listed[1]!.textContent).toContain("1 area to go");
  expect(linksOfList()).toEqual([t("badges.licence")]);
});

test("earned: a card per country and region after the areas and passes, with the new areas since, and the counts agree", async () => {
  show(
    found([
      earnedBadge("country", { ...britain, step: 50, new_since: 1 }),
      earnedBadge("lifts"),
      earnedBadge("region", { ...grisons, step: 100, new_since: 2 }),
      earnedBadge("network_half", onPass),
    ]),
  );
  const region = await section(/Earned 4/);
  expect(rows(region)).toHaveLength(4);
  expect([...region.querySelectorAll("h3")].map((card) => card.textContent)).toEqual([
    "Fictive PeakSwitzerland",
    "Example Pass",
    "United Kingdom",
    "GrisonsSwitzerland",
  ]);
  const cards = [...region.querySelectorAll("h3")].slice(2).map((h) => h.parentElement!);
  expect(cards.map(heading)).toEqual(["United Kingdom", "GrisonsSwitzerland"]);
  expect(cards.map((card) => rows(card)[0]!.textContent)).toEqual([
    "Half of the ski areas of the United KingdomGold · 9 Mar 20251 new area since",
    "Every ski area of GrisonsGold · 9 Mar 20252 new areas since",
  ]);
  for (const card of cards) expect(within(card).queryByRole("link")).toBeNull();
});

test("the credit comes with a row of a country or region, with the link to the licence", async () => {
  show(found([earnedBadge("region", { ...grisons, step: 25 })]));
  await section(/Earned 1/);
  expect(credit()).not.toBeNull();
  expect(screen.getByRole("link", { name: t("badges.licence") }).getAttribute("href")).toBe("https://opendatacommons.org/licenses/odbl/");
});

test("no credit without such a row; with one further down only once all are shown", async () => {
  show(found([earnedBadge("lifts")], [...near(4), nextBadge("country", 1, 9, { ...britain, step: 25 })]));
  await section(/Nearly there/);
  expect(credit()).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: t("badges.showAll", { count: 5 }) }));
  await vi.waitFor(() => expect(credit()).not.toBeNull());
});

test("a place that is no longer listed: the stored name, among those without a card", async () => {
  show(found([earnedBadge("region", { area: null, step: 50, name: "Old Valley: half of the areas" })]));
  const region = await section(/Earned 1/);
  expect(within(region).getByRole("heading", { level: 3 }).textContent).toBe(t("badges.unlisted"));
  expect(rows(region)[0]!.textContent).toBe("Old Valley: half of the areasGold · 9 Mar 2025");
  expect(credit()).not.toBeNull();
});

test("nothing begun and nothing earned: no more than show at once, and nothing called in progress", async () => {
  show(found([], Array.from({ length: 6 }, (_, i) => nextBadge("lifts", 0, 9, { area: badgeArea(i + 1, `Area ${i + 1}`) }))));
  expect(rows(await section(/Nearly there/))).toHaveLength(4);
  expect(screen.queryByRole("button")).toBeNull();
});

test.each([
  ["a country", nextBadge("country", 1, 9, { area: null, step: 25, place: badgePlace("GB", "United Kingdom") })],
  ["an area without a page", nextBadge("lifts", 1, 9, { area: badgeArea(9, "Bare Hill", "CH", false) })],
])("Show all where the fifth row is %s and leads nowhere: the focus is on the row", async (_, fifth) => {
  show(found([], [...near(4), fifth]));
  const region = await section(/Nearly there/);
  fireEvent.click(screen.getByRole("button", { name: t("badges.showAll", { count: 5 }) }));
  await vi.waitFor(() => expect(document.activeElement).toBe(rows(region)[4]));
});

test("two countries within reach are two rows, each its own", async () => {
  const errors = vi.spyOn(console, "error");
  const two = ["AE", "GB"].map((code) => nextBadge("country", 1, 9, { area: null, step: 25, place: badgePlace(code, "Somewhere") }));
  show(found([], two));
  const listed = rows(await section(/Nearly there/));
  expect(listed[0]!.textContent).toContain("A quarter of the ski areas of the Somewhere");
  expect(errors).not.toHaveBeenCalled();
});

test("the Czech Republic is called the same on an area's card and on its own, and a region in the plural has its article", async () => {
  show(
    found([
      earnedBadge("lifts", { area: badgeArea(4, "Klinovec", "CZ") }),
      earnedBadge("country", { area: null, step: 50, place: badgePlace("CZ", "Czechia") }),
      earnedBadge("region", { area: null, step: 50, place: badgePlace("FR-88", "Vosges") }),
    ]),
  );
  const region = await section(/Earned 3/);
  expect([...region.querySelectorAll("h3")].map((card) => card.textContent)).toEqual([
    "KlinovecCzech Republic",
    "Czech Republic",
    "VosgesFrance",
  ]);
  expect(rows(region)[2]!.textContent).toContain("Half of the ski areas of the Vosges");
});

test("a place without names that is within reach: the stored name", async () => {
  show(found([], [nextBadge("region", 1, 2, { area: null, step: 50, name: "XX-1: half of the areas" })]));
  expect(rows(await section(/Nearly there/))[0]!.textContent).toContain("XX-1: half of the areas");
});

test.each([
  ["both lists", found([earnedBadge("lifts")], near(1)), true],
  ["only badges within reach", found([], near(1)), false],
  ["only earned badges", found([earnedBadge("lifts")]), false],
  ["no ski day", found(), false],
])("wide only with two things to stand side by side: %s", async (_name, answer, wide) => {
  let answered = false;
  show(() => {
    answered = true;
    return answer();
  });
  await vi.waitFor(() => expect(answered && !document.body.textContent!.includes(t("app.loading"))).toBe(true));
  await vi.waitFor(() => expect(document.querySelector("main")!.classList.contains("side:@container")).toBe(wide));
});
