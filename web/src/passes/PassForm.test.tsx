import { onlineManager, type QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { createMemoryRouter, RouterProvider } from "react-router";
import { afterEach, beforeEach, expect, test, vi } from "vitest";

import { deleted, passesQuery, type SeasonPass } from "../api/passes";
import { createQueryClient } from "../app/queryClient";
import { t } from "../messages/passes";
import { chf, seasonPass } from "./fixtures";
import { EditPassPage, NewPassPage } from "./PassForm";

type Sent = { method: string; path: string; body: unknown };
const sent: Sent[] = [];
let listed: SeasonPass[] = [];
let client: QueryClient;
let router: ReturnType<typeof createMemoryRouter>;

const done = () => new Response(null, { status: 204 });
const added = () => Response.json({ id: 9 }, { status: 201 });
const refused = (status: number, fields: { path: string[]; code: string }[] = []) =>
  Response.json({ error: { code: "x", message: "x", fields } }, { status });

type Entry = string | { pathname: string; state: object };

/** `path`: the form's address, or the entries after the tab, the form's last. */
function show(path: Entry | Entry[], passes: SeasonPass[], write: () => Response | Promise<Response> = added, season = "2025-2026") {
  sent.length = 0;
  listed = passes;
  vi.stubGlobal("fetch", async (request: Request) => {
    const url = new URL(request.url);
    if (url.pathname === "/api/v1/me") {
      return Response.json({ id: 1, display_name: "Lea", theme: "light", time_zone: "Europe/Zurich", current_season: season, flags: {} });
    }
    if (url.pathname === "/api/v1/passes" && request.method === "GET") return Response.json(listed);
    if (url.pathname === "/api/v1/networks") return Response.json([{ id: 4, name: "Fictive Card", areas: 3 }]);
    if (url.pathname === "/api/v1/areas") return Response.json([]);
    const text = await request.text();
    sent.push({ method: request.method, path: url.pathname, body: text ? JSON.parse(text) : null });
    return write();
  });
  client = createQueryClient();
  router = createMemoryRouter(
    [
      { path: "/passes", element: <p>{t("passes.title")}</p> },
      { path: "/passes/new", element: <NewPassPage /> },
      { path: "/passes/:id", element: <p>{t("pass.title")}</p> },
      { path: "/passes/:id/edit", element: <EditPassPage /> },
    ],
    { initialEntries: ["/passes", ...[path].flat()] },
  );
  render(
    <QueryClientProvider client={client}>
      <RouterProvider router={router} />
    </QueryClientProvider>,
  );
}

const field = (label: string) => screen.getByLabelText(label) as HTMLInputElement;
const price = () => field(t("form.price"));
const from = () => field(t("form.from"));
const until = () => field(t("form.until"));
const currency = () => field(t("form.currency"));
const type = (input: HTMLInputElement, value: string) => fireEvent.change(input, { target: { value } });
const save = () => fireEvent.click(screen.getByRole("button", { name: t("form.save") }));
const ready = () => screen.findByRole("button", { name: t("form.save") });
const overlap = () => document.querySelector("[data-overlap]")!.textContent;
const again = () => [...document.querySelectorAll("[data-again] button")].map((found) => found.textContent!.replace(/[\u00a0\u202f]/g, " "));
const chosen = () => document.querySelector("[data-chosen] p span")?.textContent;
const where = () => router.state.location.pathname;
const wrongAt = (input: HTMLElement) => {
  const id = input.getAttribute("aria-describedby");
  return input.getAttribute("aria-invalid") === "true" && id ? document.getElementById(id)!.textContent : "";
};

async function chooseNetwork() {
  type(field(t("form.target")), "card");
  fireEvent.click(await screen.findByRole("button", { name: /Fictive Card/ }));
}

beforeEach(() => {
  deleted.clear();
  vi.useFakeTimers({ toFake: ["Date"] });
  vi.setSystemTime(new Date("2026-03-20T12:00:00Z"));
});
afterEach(() => {
  cleanup();
  vi.useRealTimers();
  onlineManager.setOnline(true);
});

test("a new pass starts with CHF and the winter of the current season", async () => {
  show("/passes/new", []);
  await ready();
  expect([price().value, currency().value, from().value, until().value]).toEqual(["", "CHF", "2025-11-01", "2026-04-30"]);
  expect(document.title).toBe("Add a pass – Slopelog");
});

test("a season that starts in January doesn't skip the running winter", async () => {
  show("/passes/new", [], added, "2026-2027");
  await ready();
  expect([from().value, until().value]).toEqual(["2025-11-01", "2026-04-30"]);
});

test("on 30 April it is still this winter", async () => {
  vi.setSystemTime(new Date("2026-04-30T12:00:00Z"));
  show("/passes/new", []);
  await ready();
  expect([from().value, until().value]).toEqual(["2025-11-01", "2026-04-30"]);
});

test("once April is over it starts with the next winter, and with the currency of the last pass", async () => {
  vi.setSystemTime(new Date("2026-05-01T12:00:00Z"));
  show("/passes/new", [seasonPass({ price: { amount: "500.00", currency: "EUR" } }), seasonPass({ id: 2 })]);
  await ready();
  expect([currency().value, from().value, until().value]).toEqual(["EUR", "2026-11-01", "2027-04-30"]);
});

test("the same pass as last season: target and dates a year on, never the price", async () => {
  const last = { valid_from: "2023-02-28", valid_until: "2024-02-29" };
  vi.setSystemTime(new Date("2024-03-20T12:00:00Z"));
  show(
    "/passes/new",
    [
      seasonPass({ id: 1, name: "Home Hill", area_id: 5, ...last }),
      // Has a later pass
      seasonPass({ id: 2, name: "Lone Peak", area_id: 6, valid_from: "2022-11-01", valid_until: "2023-04-30" }),
      seasonPass({ id: 3, name: "Lone Peak", area_id: 6, valid_from: "2023-11-01", valid_until: "2024-12-01" }),
      // Ended more than a year ago
      seasonPass({ id: 4, name: "Old Hill", area_id: 7, valid_from: "2022-01-01", valid_until: "2023-03-19" }),
      seasonPass({ id: 5, name: "Fictive Card", area_id: null, network_id: 4, valid_from: "2022-11-01", valid_until: "2023-04-30" }),
    ],
    added,
    "2023-2024",
  );
  await ready();
  expect(again()).toEqual(["Home Hill28 Feb 2024 – 28 Feb 2025", "Fictive Card1 Nov 2023 – 30 Apr 2024"]);
  fireEvent.click(screen.getByRole("button", { name: /^Home Hill/ }));
  expect([chosen(), from().value, until().value, price().value]).toEqual(["Home Hill", "2024-02-28", "2025-02-28", ""]);
  expect(document.activeElement).toBe(price());
});

test("a note where a pass of the same target has some of these days, before saving", async () => {
  show("/passes/new", [seasonPass({ area_id: null, network_id: 4, valid_from: "2026-04-30", valid_until: "2027-04-30" })]);
  await ready();
  expect(overlap()).toBe("");
  await chooseNetwork();
  expect(overlap()).toBe(t("form.overlap"));
  type(until(), "2026-04-29");
  expect(overlap()).toBe("");
});

test("saving sends the pass, shows its page and has passes, areas and days asked again", async () => {
  show("/passes/new", []);
  await ready();
  const refetched = vi.spyOn(client, "invalidateQueries");
  await chooseNetwork();
  type(price(), " 980,50 ");
  save();
  await vi.waitFor(() => expect(where()).toBe("/passes/9"));
  expect(sent).toEqual([
    {
      method: "POST",
      path: "/api/v1/passes",
      body: { area_id: null, network_id: 4, price: { amount: "980.50", currency: "CHF" }, valid_from: "2025-11-01", valid_until: "2026-04-30" },
    },
  ]);
  expect(refetched.mock.calls.map(([filters]) => filters!.queryKey)).toEqual([["passes"], ["areas"], ["days"]]);
  // In place of the form: Back doesn't open it again
  await router.navigate(-1);
  expect(where()).toBe("/passes");
});

test("a second tap while it saves sends nothing more", async () => {
  let answer!: (response: Response) => void;
  show("/passes/new", [], () => new Promise<Response>((resolve) => (answer = resolve)));
  await ready();
  await chooseNetwork();
  save();
  const busy = await screen.findByRole("button", { name: t("form.saving") });
  expect(busy.getAttribute("aria-disabled")).toBe("true");
  fireEvent.click(busy);
  answer(added());
  await vi.waitFor(() => expect(where()).toBe("/passes/9"));
  expect(sent).toHaveLength(1);
});

test("an answer after the form was left doesn't bring the user back to it", async () => {
  let answer!: (response: Response) => void;
  show("/passes/new", [], () => new Promise<Response>((resolve) => (answer = resolve)));
  await ready();
  const refetched = vi.spyOn(client, "invalidateQueries");
  await chooseNetwork();
  save();
  await vi.waitFor(() => expect(sent).toHaveLength(1));
  // `act`: the form is unmounted and its effects are cleaned up. Its new page showing doesn't mean the latter yet, and
  // until then the form still follows the answer
  await act(() => router.navigate("/passes"));
  screen.getByText(t("passes.title"));
  answer(added());
  // The figures are asked again all the same
  await vi.waitFor(() => expect(refetched).toHaveBeenCalledTimes(3));
  expect(where()).toBe("/passes");
});

test.each([
  [["body", "body"], "one_target", "target", "form.noTarget"],
  [["body", "body"], "end_before_start", "until", "form.endBeforeStart"],
  [["body", "body", "price", "amount"], "string_pattern_mismatch", "amount", "price.badAmount"],
  [["body", "body", "price"], "whole_amount", "amount", "price.noCents"],
  [["body", "body", "price", "currency"], "unknown_currency", "currency", "price.badCurrency"],
  [["body", "body", "valid_from"], "date_from_datetime_parsing", "from", "form.badDate"],
  [["body", "body", "valid_until"], "less_than_equal", "until", "form.badDate"],
] as const)("%j %s is said at its field, which takes the focus", async (path, code, at, message) => {
  show("/passes/new", [], () => refused(422, [{ path: [...path], code }]));
  await ready();
  if (at !== "target") await chooseNetwork();
  type(price(), "12");
  save();
  const input = () => ({ target: () => field(t("form.target")), amount: price, currency, from, until })[at]();
  await vi.waitFor(() => expect(wrongAt(input())).toBe(t(message, { currency: "CHF" })));
  expect(document.activeElement).toBe(input());
  expect(price().value).toBe("12");
});

test("without a target it is said there also when a field is refused first", async () => {
  show("/passes/new", [], () => refused(422, [{ path: ["body", "body", "price", "amount"], code: "x" }]));
  await ready();
  save();
  await vi.waitFor(() => expect(wrongAt(field(t("form.target")))).toBe(t("form.noTarget")));
});

test.each([
  [404, "form.gone"],
  [429, "price.tooMany"],
  [500, "price.serverError"],
  [403, "price.refused"],
] as const)("a %i says so, keeps the entries and is gone with the next change", async (status, message) => {
  show("/passes/new", [], () => refused(status));
  await ready();
  await chooseNetwork();
  type(price(), "12");
  save();
  await vi.waitFor(() => expect(document.querySelector("form [role=alert]")!.textContent).toBe(t(message)));
  expect([price().value, chosen(), where()]).toEqual(["12", "Fictive Card", "/passes/new"]);
  type(price(), "13");
  await vi.waitFor(() => expect(document.querySelector("form [role=alert]")!.textContent).toBe(""));
});

test("offline it fails at once, with no second try by itself", async () => {
  let calls = 0;
  show("/passes/new", [], () => {
    calls += 1;
    return Promise.reject(new TypeError("Failed to fetch"));
  });
  await ready();
  await chooseNetwork();
  onlineManager.setOnline(false);
  save();
  await vi.waitFor(() => expect(document.querySelector("form [role=alert]")!.textContent).toBe(t("price.offline")));
  expect(calls).toBe(1);
});

const mine = seasonPass({ id: 7, name: "Home Hill", area_id: 5, price: chf("420.00") });

test("changing starts from the pass, and a refresh in the background keeps what was typed", async () => {
  show("/passes/7/edit", [mine], done);
  await ready();
  expect([chosen(), price().value, from().value, until().value]).toEqual(["Home Hill", "420", "2025-11-01", "2026-04-30"]);
  // Its own dates are no overlap
  expect(overlap()).toBe("");
  expect(again()).toEqual([]);
  type(price(), "450");
  listed = [];
  await client.refetchQueries({ queryKey: passesQuery.queryKey });
  expect([price().value, chosen()]).toEqual(["450", "Home Hill"]);
  save();
  await vi.waitFor(() => expect(where()).toBe("/passes/7"));
  expect(sent[0]).toMatchObject({ method: "PUT", path: "/api/v1/passes/7", body: { area_id: 5, price: { amount: "450" } } });
});

test("changing waits for the passes as they are now", async () => {
  show("/passes", [mine], done);
  await screen.findByText(t("passes.title"));
  client.setQueryData(passesQuery.queryKey, [seasonPass({ id: 7, price: chf("1.00") })]);
  await client.invalidateQueries({ queryKey: passesQuery.queryKey });
  await router.navigate("/passes/7/edit");
  await ready();
  expect(price().value).toBe("420");
});

test("a pass that isn't there is said so", async () => {
  show("/passes/8/edit", [mine]);
  expect(await screen.findByRole("heading", { level: 1, name: t("pass.notFound") })).toBeDefined();
  expect(screen.getByRole("link", { name: t("passes.title") }).getAttribute("href")).toBe("/passes");
  expect(document.querySelector("form")).toBeNull();
});

test("a pass for another network is no overlap", async () => {
  show("/passes/new", [seasonPass({ area_id: null, network_id: 5 })]);
  await ready();
  await chooseNetwork();
  expect(overlap()).toBe("");
});

/** The form as opened by "Change" on the page of a pass that the tab led to. */
const fromThePass = ["/passes/7", { pathname: "/passes/7/edit", state: { fromTab: true, fromPass: true } }];

test.each([
  ["saving", () => save()],
  ["cancelling", () => fireEvent.click(screen.getByRole("link", { name: t("form.cancel") }))],
])("after %s a change, Back leads from the pass to the tab", async (_, leave) => {
  show(fromThePass, [mine], done);
  await ready();
  leave();
  await vi.waitFor(() => expect(where()).toBe("/passes/7"));
  await router.navigate(-1);
  expect(where()).toBe("/passes");
});

test("after deleting, the tab is where it was in the history, without the pass's page before it", async () => {
  show(fromThePass, [mine], done);
  await ask();
  fireEvent.click(button(t("form.deleteYes")));
  await vi.waitFor(() => expect(where()).toBe("/passes"));
  expect(router.state.historyAction).toBe("POP");
  // Nothing of the pass is behind it
  await router.navigate(-1);
  expect(where()).toBe("/passes");
});

test("Cancel on a new pass goes back to the tab, not to a second one", async () => {
  show({ pathname: "/passes/new", state: { fromTab: true } }, []);
  await ready();
  fireEvent.click(screen.getByRole("link", { name: t("form.cancel") }));
  await vi.waitFor(() => expect(where()).toBe("/passes"));
  expect(router.state.historyAction).toBe("POP");
});

const cancelLink = () => screen.getByRole("link", { name: t("form.cancel") });
const fromTheTab = { pathname: "/passes/new", state: { fromTab: true } };

test.each([
  // With an entry further back than where one step leads
  ["the tab", ["/passes/1", "/passes", fromTheTab], "/passes"],
  ["the pass's page", fromThePass, "/passes/7"],
])("two clicks on Cancel in a row go back once, to %s", async (_, entries, back) => {
  show(entries, [mine]);
  await ready();
  const link = cancelLink();
  // One `act`: the form is still there for the second click, as in a browser until its history has moved
  await act(async () => {
    link.click();
    link.click();
  });
  expect(where()).toBe(back);
});

test.each(["ctrlKey", "metaKey", "shiftKey"])("a click on Cancel with %s is left to the browser", async (key) => {
  show(fromTheTab, []);
  await ready();
  type(price(), "12");
  // True: nobody has called preventDefault
  expect(fireEvent.click(cancelLink(), { [key]: true })).toBe(true);
  expect([where(), price().value]).toEqual(["/passes/new", "12"]);
});

test("a new pass saved from the tab: Back leads from its page to the tab", async () => {
  show(fromTheTab, []);
  await ready();
  await chooseNetwork();
  save();
  await vi.waitFor(() => expect(where()).toBe("/passes/9"));
  expect(router.state.location.state).toEqual({ fromTab: true });
  await router.navigate(-1);
  expect(where()).toBe("/passes");
});

test.each([
  ["cancelling a new pass", "/passes/new", "/passes", () => fireEvent.click(cancelLink())],
  ["cancelling a change", "/passes/7/edit", "/passes/7", () => fireEvent.click(cancelLink())],
  ["saving a change", "/passes/7/edit", "/passes/7", () => save()],
  [
    "deleting",
    "/passes/7/edit",
    "/passes",
    () => {
      fireEvent.click(button(t("form.delete")));
      fireEvent.click(button(t("form.deleteYes")));
    },
  ],
])("without a state, %s takes the form's place", async (_, path, to, leave) => {
  show(path, [mine], done);
  await ready();
  leave();
  await vi.waitFor(() => expect(where()).toBe(to));
  expect(router.state.historyAction).toBe("REPLACE");
});

test.each([{ fromTab: true }, { fromPass: true }, { fromTab: true, fromPass: true }])(
  "a pass gone after a reload, opened with %j, leads to the tab",
  async (state) => {
    show({ pathname: "/passes/8/edit", state }, [mine]);
    await vi.waitFor(() => expect(where()).toBe("/passes"));
    expect(router.state.historyAction).toBe("REPLACE");
  },
);

test("a pass that isn't there is said so also with a state from elsewhere", async () => {
  show({ pathname: "/passes/8/edit", state: { other: true } }, [mine]);
  expect(await screen.findByRole("heading", { level: 1, name: t("pass.notFound") })).toBeDefined();
  expect(where()).toBe("/passes/8/edit");
});

test("a list that fails offers another try, also with a state", async () => {
  show({ pathname: "/passes/7/edit", state: { fromTab: true } }, [mine]);
  const answered = globalThis.fetch;
  vi.stubGlobal("fetch", async (request: Request) =>
    new URL(request.url).pathname === "/api/v1/passes" ? refused(400) : answered(request),
  );
  expect(await screen.findByRole("button", { name: t("app.retry") })).toBeDefined();
  expect(where()).toBe("/passes/7/edit");
});

const unreachable = () => Promise.reject(new TypeError("Failed to fetch"));
test.each([
  ["a 500", () => refused(500), { fromTab: true, fromPass: true }],
  ["a 429", () => refused(429), { fromTab: true }],
  ["no network", unreachable, { fromPass: true }],
  ["a 500", () => refused(500), null],
  ["no network", unreachable, null],
])("an older list without the pass and then %s offers another try, state %#", async (_, answer, state) => {
  show("/passes", [mine]);
  await screen.findByText(t("passes.title"));
  // At once, without the waits between tries
  client.setDefaultOptions({ queries: { ...client.getDefaultOptions().queries, retry: false } });
  client.setQueryData(passesQuery.queryKey, [mine]);
  await client.invalidateQueries({ queryKey: passesQuery.queryKey });
  const answered = globalThis.fetch;
  vi.stubGlobal("fetch", async (request: Request) =>
    new URL(request.url).pathname === "/api/v1/passes" ? answer() : answered(request),
  );
  await act(() => router.navigate("/passes/8/edit", { state }));
  expect(await screen.findByRole("button", { name: t("app.retry") })).toBeDefined();
  expect(where()).toBe("/passes/8/edit");
  expect(screen.queryByRole("heading", { name: t("pass.notFound") })).toBeNull();
});

const button = (name: string) => screen.getByRole("button", { name });
const ask = async () => {
  await ready();
  fireEvent.click(button(t("form.delete")));
};

test("deleting asks first; keeping it, or Escape, leaves the pass", async () => {
  show("/passes/7/edit", [mine], done);
  await ask();
  const question = document.querySelector("[data-delete]")!;
  expect(question.textContent).toContain(t("form.deleteText"));
  expect(document.activeElement).toBe(button(t("form.deleteNo")));
  fireEvent.click(button(t("form.deleteNo")));
  expect(document.activeElement).toBe(button(t("form.delete")));
  fireEvent.click(button(t("form.delete")));
  fireEvent.keyDown(button(t("form.deleteNo")), { key: "Escape" });
  expect(document.querySelector("[data-delete]")).toBeNull();
  expect(sent).toEqual([]);
});

test.each([
  ["204", done],
  ["404", () => refused(404)],
])("a delete answered %s shows the tab without the pass", async (_, answer) => {
  show("/passes/7/edit", [mine], answer);
  await ask();
  // The list can't be asked again: the pass is gone from it all the same
  listed = [mine];
  fireEvent.click(button(t("form.deleteYes")));
  await vi.waitFor(() => expect(where()).toBe("/passes"));
  expect(sent).toEqual([{ method: "DELETE", path: "/api/v1/passes/7", body: null }]);
  await router.navigate(-1);
  expect(where()).toBe("/passes");
});

test("a delete that failed says so and stays", async () => {
  show("/passes/7/edit", [mine], () => refused(500));
  await ask();
  fireEvent.click(button(t("form.deleteYes")));
  await vi.waitFor(() => expect(document.querySelector("[data-delete] [role=alert]")!.textContent).toBe(t("price.serverError")));
  expect(where()).toBe("/passes/7/edit");
});

const up = () => screen.getByRole("link", { name: t("pass.yours") });

test("changing: the link up leads to the pass, and takes the form's place as Cancel does", async () => {
  show("/passes/7/edit", [mine]);
  await ready();
  expect(up().getAttribute("href")).toBe("/passes/7");
  fireEvent.click(up());
  await vi.waitFor(() => expect(where()).toBe("/passes/7"));
  expect(router.state.historyAction).toBe("REPLACE");
});

test("opened from the pass's page: the link up goes back, also where the app has started anew", async () => {
  show(["/passes/7", { pathname: "/passes/7/edit", state: { fromPass: true } }], [mine]);
  await ready();
  // A memory router leaves no index in the window's history: as the browser has it
  window.history.replaceState({ idx: 2 }, "");
  fireEvent.click(up());
  await vi.waitFor(() => expect(where()).toBe("/passes/7"));
  expect(router.state.historyAction).toBe("POP");
});

test("a pass that isn't there: the link up leads to the tab", async () => {
  show("/passes/8/edit", [mine]);
  await screen.findByRole("heading", { level: 1, name: t("pass.notFound") });
  expect(screen.queryByRole("link", { name: t("pass.yours") })).toBeNull();
});
