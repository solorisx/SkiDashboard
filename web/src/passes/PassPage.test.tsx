import { QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { createMemoryRouter, RouterProvider } from "react-router";
import { afterEach, beforeEach, expect, test, vi } from "vitest";

import type { PassDetail } from "../api/passes";
import { createQueryClient } from "../app/queryClient";
import { t } from "../messages/passes";
import { area, chf, passDay, passDetail } from "./fixtures";
import { PassPage } from "./PassPage";

const eur = (amount: string) => ({ amount, currency: "EUR" });

let router: ReturnType<typeof createMemoryRouter>;

function show(answer: () => Response, path: string | { pathname: string; state: object } = "/passes/7") {
  vi.stubGlobal("fetch", async (request: Request) =>
    new URL(request.url).pathname === "/api/v1/me"
      ? Response.json({ id: 1, display_name: "Lea", theme: "light", time_zone: "Europe/Zurich", current_season: "2025-2026", flags: {} })
      : answer(),
  );
  router = createMemoryRouter(
    [
      { path: "/passes", element: <p>{t("passes.title")}</p> },
      { path: "/passes/:id", element: <PassPage /> },
      { path: "/passes/:id/edit", element: <p>{t("pass.edit")}</p> },
    ],
    { initialEntries: [path] },
  );
  render(
    <QueryClientProvider client={createQueryClient()}>
      <RouterProvider router={router} />
    </QueryClientProvider>,
  );
}

const clean = (text: string) => text.replace(/[\u00a0\u202f]/g, " ");
const main = () => clean(document.querySelector("main")!.textContent!);
/** What shows: without what only a screen reader hears. */
const texts = (selector: string) =>
  [...document.querySelectorAll(selector)].map((found) => {
    const visible = found.cloneNode(true) as Element;
    for (const hidden of visible.querySelectorAll(".sr-only")) hidden.remove();
    return clean(visible.textContent!);
  });
const href = (name: string | RegExp) => screen.queryByRole("link", { name })?.getAttribute("href");

async function shown(pass: PassDetail) {
  show(() => Response.json(pass));
  await screen.findByRole("heading", { level: 1, name: pass.name || t("next.aPass") });
}

beforeEach(() => {
  vi.useFakeTimers({ toFake: ["Date"] });
  vi.setSystemTime(new Date("2026-03-20T12:00:00Z"));
});
afterEach(() => {
  cleanup();
  vi.useRealTimers();
});

test("the card of the tab, and the days with their tickets", async () => {
  await shown(
    passDetail({
      days: [
        passDay({ date: "2026-02-15", day_ids: [3], source: "own" }),
        passDay({ date: "2026-02-14", day_ids: [2], pays_off: true, ticket: null, source: null }),
        passDay({ date: "2026-02-13", day_ids: [1], ticket: null, other_ticket: eur("60.00") }),
      ],
      verdict: { days: 3 },
    }),
  );
  expect(document.querySelector("h1")!.textContent).toBe("Fictive Alps");
  expect(main()).toContain("1 Nov 2025 – 30 Apr 2026 · Pass CHF 980");
  expect(texts("[data-verdict]")).toEqual(["Paid off on 14 Feb, day 15"]);
  expect(texts("[data-card]")[0]).toContain("Day tickets CHF 1 206");
  expect(main()).toContain("3 ski days");
  expect(texts("[data-day]")).toEqual([
    "15 FebFictive AlpsCHF 67your price",
    "14 FebFictive AlpsPrice missing",
    "13 FebFictive AlpsEUR 60not compared",
  ]);
  // The line stands above the day that paid it off
  expect(texts("ul > li")).toEqual([texts("[data-day]")[0], t("pass.paidHere"), ...texts("[data-day]").slice(1)]);
  expect(href(/^15 Feb/)).toBe("/days/3");
  expect(href(t("areas.onThisPass"))).toBe("/areas?pass=Fictive+Alps");
});

test("paid off at the latest says so also at the line", async () => {
  await shown(passDetail({ days: [passDay({ pays_off: true })], verdict: { at_latest: true } }));
  expect(texts("[data-paid]")).toEqual([t("pass.paidHereBy")]);
});

test("two recordings on a day: two links", async () => {
  await shown(passDetail({ days: [passDay({ day_ids: [4, 5], areas: [area(1, "A"), area(2, "B")] })] }));
  expect(texts("[data-day]")[0]).toBe("14 FebA, BCHF 67Recording 1Recording 2");
  expect(href("Recording 1 of 14 Feb")).toBe("/days/4");
  expect(href("Recording 2 of 14 Feb")).toBe("/days/5");
});

test("an ended pass speaks of the past and has no link to its areas", async () => {
  const unpriced = { state: "unpriced", unpriced_days: 6, break_even_ticket: chf("115.00"), tickets: null } as const;
  await shown(passDetail({ valid_until: "2026-03-19", verdict: unpriced }));
  expect(texts("[data-verdict]")).toEqual(["Paid off if the 6 missing tickets cost CHF 115 or more on average"]);
  expect(main()).not.toContain("Pays off");
  expect(href(t("areas.onThisPass"))).toBeUndefined();
});

test.each([
  [{ valid_until: "2026-03-20" }, "No ski days yet", t("pass.nothingListedYet"), true],
  [{ valid_until: "2026-03-19" }, "No ski days", t("pass.nothingListed"), false],
])("a pass without days, until %j", async (change, large, note, areas) => {
  const state = change.valid_until < "2026-03-20" ? "not_paid_off" : "no_days";
  await shown(passDetail({ ...change, days: [], verdict: { state, days: 0, saving: chf("-980.00"), tickets: null } }));
  expect(texts("[data-verdict]")).toEqual([large]);
  expect(texts("[data-note]")).toEqual([note]);
  expect(main()).not.toContain("0 ski days");
  expect(href(t("areas.onThisPass")) !== undefined).toBe(areas);
});

test("days counted for another pass, with a way to it", async () => {
  const other_days = [{ date: "2026-01-03", pass_id: 9, pass_name: "Home Hill" }];
  await shown(passDetail({ days: [], other_days, verdict: { days: 0, days_on_other_pass: 1, state: "no_days" } }));
  expect(main()).toContain(t("pass.otherDays"));
  expect(href(/^3 Jan/)).toBe("/passes/9");
  expect(document.querySelector("[data-note]")).toBeNull();
});

test("a pass without a name under the days counted for another", async () => {
  await shown(passDetail({ days: [], other_days: [{ date: "2026-01-03", pass_id: 9, pass_name: "" }] }));
  expect(href(/^3 Jan/)).toBe("/passes/9");
  expect(texts("[data-other] li")).toEqual([`3 Jan${t("pass.anotherPass")}`]);
});

test("loading, a failure with another try", async () => {
  let fail = true;
  show(() => (fail ? Response.json({}, { status: 400 }) : Response.json(passDetail())));
  expect(screen.getByText(t("app.loading"))).toBeDefined();
  expect((await screen.findByRole("alert")).textContent).toContain(t("app.error"));
  fail = false;
  fireEvent.click(screen.getByRole("button", { name: t("app.retry") }));
  expect(await screen.findByRole("heading", { name: "Fictive Alps" })).toBeDefined();
});

const notThere = () => Response.json({ error: { code: "not_found", message: "Not found.", fields: [] } }, { status: 404 });

test.each([{ fromTab: true }, { fromPass: true }])("a pass gone after a reload, opened with %j, leads to the tab", async (state) => {
  show(notThere, { pathname: "/passes/7", state });
  await vi.waitFor(() => expect(router.state.location.pathname).toBe("/passes"));
  expect(router.state.historyAction).toBe("REPLACE");
});

test("a state from elsewhere leaves a pass that isn't there said so", async () => {
  show(notThere, { pathname: "/passes/7", state: { other: true } });
  expect(await screen.findByRole("heading", { name: t("pass.notFound") })).toBeDefined();
  expect(router.state.location.pathname).toBe("/passes/7");
});

test("another error than 404 offers another try, also with a state", async () => {
  show(() => Response.json({}, { status: 400 }), { pathname: "/passes/7", state: { fromTab: true } });
  expect(await screen.findByRole("button", { name: t("app.retry") })).toBeDefined();
  expect(router.state.location.pathname).toBe("/passes/7");
});

test.each([
  ["/passes/7", { fromPass: true }],
  [{ pathname: "/passes/7", state: { fromTab: true } }, { fromTab: true, fromPass: true }],
])("Change passes the state on and adds its own, from %j", async (path, state) => {
  show(() => Response.json(passDetail({ id: 7 })), path);
  fireEvent.click(await screen.findByRole("link", { name: t("pass.changeThis") }));
  await vi.waitFor(() => expect(router.state.location.pathname).toBe("/passes/7/edit"));
  expect(router.state.location.state).toEqual(state);
});

test("a pass that isn't there", async () => {
  show(notThere);
  expect(await screen.findByRole("heading", { name: t("pass.notFound") })).toBeDefined();
  expect(screen.queryByRole("button")).toBeNull();
  expect(href(t("passes.title"))).toBe("/passes");
});

test("an address that is no id", async () => {
  show(() => Response.json(passDetail()), "/passes/abc");
  expect(await screen.findByRole("heading", { name: t("app.notFound") })).toBeDefined();
});

test("leads to changing the pass", async () => {
  show(() => Response.json(passDetail({ id: 7 })), "/passes/7");
  const change = await screen.findByRole("link", { name: t("pass.changeThis") });
  expect(change.getAttribute("href")).toBe("/passes/7/edit");
});
