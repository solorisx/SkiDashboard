import { onlineManager, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { createMemoryRouter, RouterProvider } from "react-router";
import { afterEach, beforeEach, expect, test, vi } from "vitest";

import { navigation } from "../api/client";
import { createQueryClient } from "../app/queryClient";
import { routes } from "../app/routes";
import { t } from "../messages/feedback";

vi.mock("../days/DayMap", () => ({ DayMap: () => null }));

const me = { id: 12, display_name: "Lea", theme: "light", time_zone: "Europe/Zurich", current_season: "2025-2026", flags: {} };
const sent: { body: unknown; token: string | null }[] = [];
let answer: () => Response | Promise<Response>;
let held: ((response: Response) => void)[] = [];
const ok = () => new Response(null, { status: 204 });
const hold = () => new Promise<Response>((resolve) => held.push(resolve));
const refused = (status: number, code: string) => () =>
  Response.json({ error: { code, message: "", fields: [] } }, { status });

function show(path = "/feedback", from?: string) {
  vi.stubGlobal("fetch", async (request: Request) => {
    const { pathname } = new URL(request.url);
    if (pathname === "/api/v1/me") return Response.json(me);
    if (pathname === "/api/v1/feedback") {
      sent.push({ body: await request.json(), token: request.headers.get("X-CSRFToken") });
      return answer();
    }
    // Other screens: 400 is not retried
    return Response.json({}, { status: 400 });
  });
  const entry = from === undefined ? path : { pathname: path, state: { from } };
  const router = createMemoryRouter(routes, { initialEntries: [entry] });
  render(
    <QueryClientProvider client={createQueryClient()}>
      <RouterProvider router={router} />
    </QueryClientProvider>,
  );
  return router;
}

const box = () => screen.findByRole("textbox", { name: t("feedback.label") }) as Promise<HTMLTextAreaElement>;
const write = async (value: string) => fireEvent.change(await box(), { target: { value } });
const send = () => fireEvent.click(screen.getByRole("button", { name: t("feedback.send") }));
const alerts = () => screen.queryAllByRole("alert").map((found) => found.textContent).join("");
const entry = () => screen.queryByRole("link", { name: t("feedback.link") });
const isSent = () => screen.findByText(t("feedback.sent"));

beforeEach(() => {
  sent.length = 0;
  held = [];
  answer = ok;
  document.cookie = "csrftoken=abc";
  // jsdom has no scrolling
  vi.spyOn(window, "scrollTo").mockImplementation(() => {});
});
afterEach(() => {
  // The draft lives as long as the module
  const left = screen.queryByRole("textbox", { name: t("feedback.label") }) as HTMLTextAreaElement | null;
  if (left && !left.readOnly) fireEvent.change(left, { target: { value: "" } });
  cleanup();
  vi.restoreAllMocks();
});

test("sends the text and the page, says so and takes the focus there", async () => {
  show("/feedback", "/areas/3");
  await write("The lift is missing");
  send();
  const done = await isSent();
  await vi.waitFor(() => expect(document.activeElement).toBe(done));
  expect(sent).toEqual([{ body: { text: "The lift is missing", page: "/areas/3" }, token: "abc" }]);
  expect(screen.queryByRole("textbox")).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: t("feedback.again") }));
  const field = await box();
  expect(field.value).toBe("");
  await vi.waitFor(() => expect(document.activeElement).toBe(field));
});

test("names all that is sent in one sentence, the values folded away", async () => {
  show("/feedback", "/days/7");
  await box();
  const details = document.querySelector("details")!;
  expect(details.open).toBe(false);
  for (const word of ["account number", "email address", "page", "app version", "browser"]) {
    expect(details.querySelector("summary")!.textContent).toContain(word);
  }
  const facts = [...details.querySelectorAll("dl > div")].map((fact) => [
    fact.querySelector("dt")!.textContent,
    fact.querySelector("dd")!.textContent,
  ]);
  expect(facts).toEqual([
    [t("feedback.account"), "12"],
    [t("feedback.page"), "/days/7"],
    [t("feedback.browser"), navigator.userAgent],
  ]);
});

test("a draft keeps the page it was begun on, until it is emptied", async () => {
  const router = show("/feedback", "/areas");
  await write("Half a sentence");
  await act(() => router.navigate("/more"));
  await act(() => router.navigate("/feedback", { state: { from: "/" } }));
  await box();
  expect(document.querySelector("dl")!.textContent).toContain("/areas");
  send();
  await isSent();
  expect(sent[0]!.body).toEqual({ text: "Half a sentence", page: "/areas" });
  fireEvent.click(screen.getByRole("button", { name: t("feedback.again") }));
  await write("Another");
  send();
  await isSent();
  expect(sent[1]!.body).toEqual({ text: "Another", page: "/" });
});

test.each([undefined, "/No_Such", `/${"a".repeat(101)}`])("from %s it is about no page", async (from) => {
  show("/feedback", from);
  await write("Hello");
  expect(screen.getByText(t("feedback.noPage"))).toBeDefined();
  send();
  await isSent();
  expect(sent[0]!.body).toEqual({ text: "Hello", page: null });
});

test("back leads to the page it came from", async () => {
  const router = show("/more");
  fireEvent.click(await screen.findByRole("link", { name: t("feedback.title") }));
  await write("Hello");
  send();
  await isSent();
  fireEvent.click(screen.getByRole("button", { name: t("feedback.back") }));
  await vi.waitFor(() => expect(router.state.location.pathname).toBe("/more"));
});

test("opened by its address, back leads to the days", async () => {
  const router = show();
  await write("Hello");
  send();
  await isSent();
  fireEvent.click(screen.getByRole("button", { name: t("feedback.back") }));
  await vi.waitFor(() => expect(router.state.location.pathname).toBe("/"));
});

test.each([
  ["", t("feedback.empty")],
  [" \n\t ", t("feedback.empty")],
  ["x".repeat(4001), t("feedback.long")],
])("%#: not sent, said why, and nothing is cut", async (text, why) => {
  show();
  await write(text);
  send();
  expect(alerts()).toBe(why);
  const field = await box();
  expect(field.value).toBe(text);
  expect(field.getAttribute("aria-invalid")).toBe("true");
  expect(field.getAttribute("maxlength")).toBeNull();
  expect(document.activeElement).toBe(field);
  expect(sent).toEqual([]);
});

test("counts from 3 500, as the server does: an emoji as one, without the space around", async () => {
  show();
  await write("x".repeat(3499));
  expect(screen.queryByText(/of 4 000/)).toBeNull();
  await write(`  ${"🎿".repeat(4000)}  `);
  expect(screen.getByText(/of 4 000/).textContent).toBe("4\u202f000 of 4 000 characters");
  expect(alerts()).toBe("");
  send();
  await isSent();
  expect(sent).toHaveLength(1);
});

test.each([
  ["no answer", () => Promise.reject(new TypeError("Failed to fetch")), t("feedback.unclear")],
  ["429", refused(429, "rate_limited"), t("feedback.tooMany")],
  ["mail failed", refused(503, "mail_failed"), t("feedback.mailFailed")],
  ["mail unclear", refused(503, "mail_unclear"), t("feedback.unclear")],
  ["500", refused(500, "server_error"), t("feedback.unclear")],
  ["a proxy's 502", () => new Response("<html>", { status: 502 }), t("feedback.unclear")],
  ["403", refused(403, "csrf_failed"), t("feedback.failed")],
])("%s: says why, keeps the text and names the address", async (_, failing, why) => {
  answer = failing;
  show();
  await write("Hello");
  send();
  await vi.waitFor(() => expect(alerts()).toContain(why));
  // A reload would lose the text
  expect(alerts()).not.toMatch(/reload/i);
  expect((await box()).value).toBe("Hello");
  const mail = screen.getByRole("link", { name: "contact@slopelog.com" });
  expect(mail.getAttribute("href")).toBe("mailto:contact@slopelog.com");
  expect(screen.queryByText(t("feedback.sent"))).toBeNull();
  expect(sent).toHaveLength(1);
  await write("Hello again");
  await vi.waitFor(() => expect(alerts()).toBe(""));
});

test("a 401 goes to sign in", async () => {
  const assign = vi.spyOn(navigation, "assign").mockImplementation(() => {});
  answer = refused(401, "not_authenticated");
  show();
  await write("Hello");
  send();
  await vi.waitFor(() => expect(assign).toHaveBeenCalled());
});

test("known to be offline, it is still tried at once, not held until later", async () => {
  onlineManager.setOnline(false);
  try {
    answer = () => Promise.reject(new TypeError("Failed to fetch"));
    show();
    await write("Hello");
    send();
    await vi.waitFor(() => expect(alerts()).toContain(t("feedback.unclear")));
    expect(sent).toHaveLength(1);
  } finally {
    onlineManager.setOnline(true);
  }
});

test("a double tap sends once, and nothing is changed while sending", async () => {
  answer = hold;
  show();
  await write("Hello");
  const button = screen.getByRole("button", { name: t("feedback.send") });
  fireEvent.click(button);
  fireEvent.click(button);
  await vi.waitFor(() => expect(button.textContent).toBe(t("feedback.sending")));
  fireEvent.click(button);
  expect(button.getAttribute("aria-disabled")).toBe("true");
  expect((await box()).readOnly).toBe(true);
  expect(sent).toHaveLength(1);
  held[0]!(ok());
  await isSent();
});

test("unsent text stays over a change of screen", async () => {
  const router = show();
  await write("Half a sentence");
  await act(() => router.navigate("/more"));
  await screen.findByRole("heading", { level: 1, name: t("nav.more") });
  await act(() => router.navigate("/feedback"));
  expect((await box()).value).toBe("Half a sentence");
});

test("left while sending: still one send, and the outcome is there on return", async () => {
  answer = hold;
  const router = show();
  await write("Hello");
  send();
  await vi.waitFor(() => expect(held).toHaveLength(1));
  await act(() => router.navigate("/more"));
  await act(() => router.navigate("/feedback"));
  const button = await screen.findByRole("button", { name: t("feedback.sending") });
  expect(button.getAttribute("aria-disabled")).toBe("true");
  await act(() => router.navigate("/more"));
  held[0]!(ok());
  await act(() => router.navigate("/feedback"));
  await isSent();
  // Seen once: the next visit starts empty
  await act(() => router.navigate("/more"));
  await act(() => router.navigate("/feedback"));
  expect((await box()).value).toBe("");
  expect(sent).toHaveLength(1);
});

test("each screen ends with a link that passes its path, except this one", async () => {
  const router = show("/more");
  await screen.findByRole("heading", { level: 1 });
  for (const path of ["/more", "/", "/areas", "/areas/3", "/passes", "/nope"]) {
    await act(() => router.navigate(path));
    fireEvent.click(entry()!);
    await box();
    expect(router.state.location.state).toEqual({ from: path });
    expect(entry()).toBeNull();
  }
  await act(() => router.navigate("/feedback/"));
  await box();
  expect(entry()).toBeNull();
});
