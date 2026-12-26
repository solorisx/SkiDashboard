import { onlineManager, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { createMemoryRouter, RouterProvider } from "react-router";
import { afterEach, beforeEach, expect, test, vi } from "vitest";

import type { PassDetail, TicketDays } from "../api/passes";
import { createQueryClient } from "../app/queryClient";
import { t } from "../messages/passes";
import { area, chf, passDay, passDetail, ticketDay, ticketDays } from "./fixtures";
import { PassPage } from "./PassPage";
import { TicketDaysPage } from "./TicketDaysPage";

const eur = (amount: string) => ({ amount, currency: "EUR" });
const clean = (text: string) => text.replace(/[\u00a0\u202f]/g, " ");

type Sent = { method: string; path: string; body: unknown };
const sent: Sent[] = [];
let reads = 0;

/** `write` answers a price; `read` the page, also when it is fetched again. */
function show(
  read: () => PassDetail | TicketDays,
  write: () => Response | Promise<Response> = () => new Response(null, { status: 204 }),
  path = "/passes/7",
  fail = () => false,
) {
  sent.length = 0;
  reads = 0;
  vi.stubGlobal("fetch", async (request: Request) => {
    const url = new URL(request.url);
    if (url.pathname === "/api/v1/me") {
      return Response.json({ id: 1, display_name: "Lea", theme: "light", time_zone: "Europe/Zurich", current_season: "2025-2026", flags: {} });
    }
    if (request.method === "GET") {
      reads += 1;
      // 400 is not retried
      return fail() ? Response.json({}, { status: 400 }) : Response.json(read());
    }
    const text = await request.text();
    sent.push({ method: request.method, path: url.pathname, body: text ? JSON.parse(text) : null });
    return write();
  });
  const routes = [
    { path: "/passes/without", element: <TicketDaysPage /> },
    { path: "/passes/:id", element: <PassPage /> },
  ];
  render(
    <QueryClientProvider client={createQueryClient()}>
      <RouterProvider router={createMemoryRouter(routes, { initialEntries: [path] })} />
    </QueryClientProvider>,
  );
}

const rowButton = (date: string) => screen.getByRole("button", { name: new RegExp(`${t("price.edit", { price: "", date })}$`) });
const openRow = async (date: string) => {
  await screen.findByRole("heading", { level: 1 });
  await vi.waitFor(() => rowButton(date));
  fireEvent.click(rowButton(date));
};
const amount = () => screen.getByLabelText(t("price.amount")) as HTMLInputElement;
const currency = () => screen.getByLabelText(t("price.currency")) as HTMLSelectElement;
const type = (value: string) => fireEvent.change(amount(), { target: { value } });
const save = () => fireEvent.click(screen.getByRole("button", { name: t("price.save") }));
const button = (name: string) => screen.queryByRole("button", { name });
const form = () => document.querySelector("form");
const said = () => clean([...document.querySelectorAll("[data-saved]")].map((found) => found.textContent).join(""));

const missingDay = (change = {}) => passDay({ date: "2026-02-14", areas: [area(3, "Lone Peak", null)], ticket: null, source: null, ...change });
const unpriced = { state: "unpriced", unpriced_days: 1, break_even_ticket: chf("115.00"), tickets: null } as const;
const gaps = () => passDetail({ days: [missingDay()], verdict: unpriced });

beforeEach(() => {
  vi.useFakeTimers({ toFake: ["Date"] });
  vi.setSystemTime(new Date("2026-03-20T12:00:00Z"));
});
afterEach(() => {
  cleanup();
  vi.useRealTimers();
});

test("enter a price: sent with a point, the figures fetched again, then said, and focus is back", async () => {
  let priced = false;
  const after = passDetail({ days: [passDay({ areas: [area(3, "Lone Peak", chf("67.50"), true)] }), passDay({ date: "2026-02-13", areas: [area(3, "Lone Peak")] })] });
  show(() => (priced ? after : gaps()), () => {
    priced = true;
    return new Response(null, { status: 204 });
  });
  await openRow("14 Feb");
  expect(rowButton("14 Feb").getAttribute("aria-expanded")).toBe("true");
  expect(form()!.textContent).toContain(t("price.title", { area: "Lone Peak", season: "2025/26" }));
  expect(document.activeElement).toBe(amount());
  expect(amount().getAttribute("inputmode")).toBe("decimal");
  expect([amount().value, currency().value]).toEqual(["", "CHF"]);
  expect([...currency().options].map((option) => option.value)).toEqual(["CHF", "EUR", "USD", "GBP", "JPY", "CNY"]);
  expect(button(t("price.remove"))).toBeNull();
  type(" 67,50 ");
  save();
  await vi.waitFor(() => expect(said()).toBe("Saved for 2 days. Paid off on 14 Feb, day 15"));
  expect(sent).toEqual([{ method: "PUT", path: "/api/v1/ticket-prices/3/2025-2026", body: { amount: "67.50", currency: "CHF" } }]);
  expect(reads).toBe(2);
  expect(form()).toBeNull();
  expect(document.activeElement).toBe(rowButton("14 Feb"));
});

test("a known price in the pass's currency is offered, in another it is only named", async () => {
  show(() =>
    passDetail({
      days: [
        passDay({ date: "2026-02-15", areas: [area(1, "A", chf("67.00"))] }),
        passDay({ date: "2026-02-14", areas: [area(2, "B", eur("60.00"))], ticket: null, other_ticket: eur("60.00") }),
      ],
    }),
  );
  await openRow("15 Feb");
  expect([amount().value, currency().value]).toEqual(["67", "CHF"]);
  expect(form()!.textContent).not.toContain("Known:");
  fireEvent.click(rowButton("14 Feb"));
  // A EUR price never stands in the field of a CHF one
  expect([amount().value, currency().value]).toEqual(["", "CHF"]);
  expect(clean(form()!.textContent!)).toContain("Known: EUR 60");
  fireEvent.change(currency(), { target: { value: "EUR" } });
  expect(form()!.textContent).not.toContain("Known:");
});

test("without a pass the currency is that of the known price", async () => {
  const day = ticketDay({ areas: [area(1, "A", eur("60.50"))], ticket: eur("60.50") });
  show(() => ticketDays({ days: [day], totals: [eur("60.50")] }), undefined, "/passes/without");
  await openRow("14 Feb 2026");
  expect([amount().value, currency().value]).toEqual(["60.50", "EUR"]);
});

test("two areas: choose one, the one without a price first", async () => {
  const areas = [area(1, "Home Hill", chf("40.00")), area(2, "Lone Peak", null)];
  show(() => passDetail({ days: [passDay({ areas })] }));
  await openRow("14 Feb");
  const radios = screen.getAllByRole("radio") as HTMLInputElement[];
  expect(radios.map((radio) => clean(radio.closest("label")!.textContent!))).toEqual(["Lone Peakno price", "Home HillCHF 40"]);
  expect(radios[0]!.checked).toBe(true);
  expect(document.activeElement).toBe(radios[0]);
  expect(amount().value).toBe("");
  fireEvent.click(radios[1]!);
  expect(amount().value).toBe("40");
  type("41");
  save();
  await vi.waitFor(() => expect(sent.map((s) => s.path)).toEqual(["/api/v1/ticket-prices/1/2025-2026"]));
});

const own = (date: string, price: string, season = "2025-2026") =>
  passDay({ date, season, areas: [area(1, "A", chf(price), true)] });

test("different own prices in the season: says that they are replaced", async () => {
  show(() => passDetail({ days: [own("2026-02-15", "60.00"), own("2026-02-14", "70.00")] }));
  await openRow("15 Feb");
  expect(form()!.textContent).toContain(t("price.replaces"));
  cleanup();
  show(() => passDetail({ days: [own("2026-02-15", "60.00"), own("2026-02-14", "70.00", "2024-2025"), own("2026-02-13", "60.00")] }));
  await openRow("15 Feb");
  expect(form()!.textContent).not.toContain(t("price.replaces"));
});

test("the count has the days of the saved season only", async () => {
  const days = [
    passDay({ date: "2026-02-15" }),
    passDay({ date: "2026-02-14" }),
    passDay({ date: "2025-02-14", season: "2024-2025" }),
  ];
  show(() => passDetail({ valid_from: "2024-11-01", days }));
  await openRow("15 Feb 2026");
  save();
  await vi.waitFor(() => expect(said()).toContain("Saved for 2 days."));
});

test("remove your price", async () => {
  show(() => passDetail({ days: [passDay({ areas: [area(1, "A", chf("67.00"), true)] })] }));
  await openRow("14 Feb");
  fireEvent.click(button(t("price.remove"))!);
  await vi.waitFor(() => expect(said()).toContain("Removed for 1 day."));
  expect(sent).toEqual([{ method: "DELETE", path: "/api/v1/ticket-prices/1/2025-2026", body: null }]);
});

test.each([
  ["offline", () => Promise.reject(new TypeError("Failed to fetch")), t("price.offline"), null],
  ["429", () => Response.json({}, { status: 429 }), t("price.tooMany"), null],
  ["500", () => new Response("<html>", { status: 500 }), t("price.serverError"), null],
  ["403", () => Response.json({}, { status: 403 }), t("price.refused"), null],
  ["404", () => Response.json({}, { status: 404 }), t("price.gone"), null],
  ["422 amount", () => refusal(["body", "body", "amount"], "string_pattern_mismatch"), t("price.badAmount"), "amount"],
  ["422 currency", () => refusal(["body", "body", "currency"], "unknown_currency"), t("price.badCurrency"), "currency"],
  ["422 cents", () => refusal(["body", "body"], "whole_amount"), t("price.noCents", { currency: "CHF" }), "amount"],
] as const)("%s keeps what was typed and says why", async (_, answer, text, field) => {
  show(gaps, answer);
  await openRow("14 Feb");
  type("12,345");
  save();
  await vi.waitFor(() => expect(screen.getByRole("alert").textContent).toBe(text));
  expect(amount().value).toBe("12,345");
  expect(reads).toBe(1);
  expect(said()).toBe("");
  const marked = [...form()!.querySelectorAll("[aria-invalid]")].map((input) => [
    input === amount() ? "amount" : "currency",
    input === document.activeElement,
    input.getAttribute("aria-describedby") === screen.getByRole("alert").id,
  ]);
  expect(marked).toEqual(field ? [[field, true, true]] : []);
  type("12");
  await vi.waitFor(() => expect(screen.getByRole("alert").textContent).toBe(""));
});

function refusal(path: readonly string[], code: string) {
  return Response.json({ error: { code: "validation_error", message: "", fields: [{ path, code }] } }, { status: 422 });
}

test("known to be offline, the save is still tried and fails at once, not held until later", async () => {
  show(gaps, () => Promise.reject(new TypeError("Failed to fetch")));
  await openRow("14 Feb");
  type("60");
  onlineManager.setOnline(false);
  try {
    save();
    await vi.waitFor(() => expect(screen.getByRole("alert").textContent).toBe(t("price.offline")));
    expect(sent).toHaveLength(1);
  } finally {
    onlineManager.setOnline(true);
  }
});

test("while saving: one request, and the form stays", async () => {
  const held: ((answer: Response) => void)[] = [];
  show(gaps, () => new Promise<Response>((resolve) => held.push(resolve)));
  await openRow("14 Feb");
  type("60");
  save();
  const saving = await screen.findByRole("button", { name: t("price.saving") });
  expect(saving.getAttribute("aria-disabled")).toBe("true");
  fireEvent.click(saving);
  fireEvent.click(button(t("price.cancel"))!);
  fireEvent.click(rowButton("14 Feb"));
  fireEvent.keyDown(amount(), { key: "Escape" });
  expect(form()).not.toBeNull();
  expect(sent).toHaveLength(1);
  held[0]!(new Response(null, { status: 204 }));
  await vi.waitFor(() => expect(form()).toBeNull());
});

test("only the fetch fails: saved, and another try brings the figures", async () => {
  let broken = false;
  show(gaps, () => {
    broken = true;
    return new Response(null, { status: 204 });
  }, "/passes/7", () => broken);
  await openRow("14 Feb");
  type("60");
  save();
  await vi.waitFor(() => expect(said()).toBe(t("price.savedStale")));
  expect(form()).toBeNull();
  broken = false;
  fireEvent.click(button(t("app.retry"))!);
  await vi.waitFor(() => expect(said()).toContain("Saved for 1 day."));
  expect(button(t("app.retry"))).toBeNull();
  expect(document.activeElement).toBe(rowButton("14 Feb"));
});

test("Cancel, Escape and the row's button close, with focus on that button", async () => {
  show(gaps);
  for (const close of [
    () => fireEvent.click(button(t("price.cancel"))!),
    () => fireEvent.keyDown(amount(), { key: "Escape" }),
    () => fireEvent.click(rowButton("14 Feb")),
  ]) {
    await openRow("14 Feb");
    close();
    expect(form()).toBeNull();
    expect(document.activeElement).toBe(rowButton("14 Feb"));
  }
  expect(sent).toEqual([]);
});

test("the card of an unpriced pass opens the first row without a price, one form at a time", async () => {
  const days = [passDay({ date: "2026-02-15" }), missingDay(), missingDay({ date: "2026-02-13" })];
  show(() => passDetail({ days, verdict: unpriced }));
  await openRow("15 Feb");
  fireEvent.click(button(t("price.enterMissing"))!);
  expect(document.querySelectorAll("form")).toHaveLength(1);
  expect(rowButton("14 Feb").getAttribute("aria-expanded")).toBe("true");
  expect(document.activeElement).toBe(amount());
  // With that form open already it leads back to the amount, and keeps what was typed
  type("12");
  button(t("price.enterMissing"))!.focus();
  fireEvent.click(button(t("price.enterMissing"))!);
  expect(document.activeElement).toBe(amount());
  expect(amount().value).toBe("12");
});

test("no such button on a pass that isn't unpriced", async () => {
  show(() => passDetail({ days: [missingDay()] }));
  await screen.findByRole("heading", { level: 1 });
  await vi.waitFor(() => rowButton("14 Feb"));
  expect(button(t("price.enterMissing"))).toBeNull();
});

test("on the days without a pass it says the new total", async () => {
  let priced = false;
  const read = () =>
    priced
      ? ticketDays({ days: [ticketDay({ areas: [area(3, "Lone Peak", chf("60.00"), true)] })], totals: [chf("1134.00")], unpriced_days: 1 })
      : ticketDays({ days: [ticketDay({ areas: [area(3, "Lone Peak", null)], ticket: null, source: null })], unpriced_days: 1 });
  show(read, () => {
    priced = true;
    return new Response(null, { status: 204 });
  }, "/passes/without");
  await openRow("14 Feb 2026");
  type("60");
  save();
  await vi.waitFor(() => expect(said()).toBe("Saved for 1 day. At least CHF 1 134, 1 price missing"));
});

test("over a range the form opens empty and names it; an own price is exact", async () => {
  const listed = passDay({ date: "2026-02-14", areas: [area(1, "Fictive Alps", chf("65.00"), false, chf("89.00"))], ticket: chf("65.00"), ticket_high: chf("89.00") });
  show(() => passDetail({ days: [listed] }));
  await openRow("14 Feb");
  expect(amount().value).toBe("");
  expect(clean(document.querySelector("form")!.textContent!)).toContain("Known: CHF 65 to 89");
  expect(screen.queryByRole("button", { name: t("price.remove") })).toBeNull();
});

const formText = () => clean(document.querySelector("form")!.textContent!);

test("with several areas each names its range, and an exact price is filled in", async () => {
  const areas = [area(1, "Fictive Alps", chf("65.00"), false, chf("89.00")), area(2, "Home Hill", chf("70.00"), true)];
  show(() => passDetail({ days: [passDay({ date: "2026-02-14", areas })] }));
  await openRow("14 Feb");
  expect(formText()).toContain("CHF 65 to 89");
  fireEvent.click(screen.getByRole("radio", { name: /Home Hill/ }));
  expect(amount().value).toBe("70");
  expect(formText()).not.toContain("Known:");
});
