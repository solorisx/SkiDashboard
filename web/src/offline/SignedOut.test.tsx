import { QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { afterEach, beforeEach, expect, test, vi } from "vitest";

import { navigation, session } from "../api/client";
import { MorePage } from "../app/MorePage";
import { createQueryClient } from "../app/queryClient";
import { navigation as page } from "../app/worker";
import * as send from "../import/send";
import { SignedOut } from "./SignedOut";
import { t, tn } from "./signOut";
import { MARK } from "./wipe";

let client = createQueryClient();
/** Where the page went. */
let went: string[];
let answer: (url: string, init: RequestInit) => Promise<unknown>;
let posts: Headers[];
let asked = 0;

beforeEach(() => {
  vi.useFakeTimers();
  localStorage.clear();
  sessionStorage.clear();
  document.cookie = "csrftoken=one";
  localStorage.setItem("slopelog-owner", "1");
  client = createQueryClient();
  [went, posts] = [[], []];
  vi.spyOn(navigation, "assign").mockImplementation((url) => void went.push(url));
  vi.spyOn(page, "reload").mockImplementation(() => void went.push("reload"));
  vi.spyOn(session, "left").mockImplementation(() => void went.push("left"));
  // On the test's clock
  vi.spyOn(AbortSignal, "timeout").mockImplementation((ms) => {
    const controller = new AbortController();
    setTimeout(() => controller.abort(new DOMException("late", "TimeoutError")), ms);
    return controller.signal;
  });
  vi.stubGlobal("caches", { keys: async () => [], delete: async () => true });
  vi.stubGlobal("fetch", (url: string, init: RequestInit) => {
    asked += 1;
    if (init.method === "POST") posts.push(new Headers(init.headers));
    return Promise.race([
      answer(url, init),
      new Promise((_resolve, reject) => init.signal!.addEventListener("abort", () => reject(init.signal!.reason))),
    ]);
  });
});
afterEach(() => {
  cleanup();
  send.reset();
  vi.useRealTimers();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  localStorage.clear();
});

const later = (ms = 0) => act(() => vi.advanceTimersByTimeAsync(ms));
const offline = () => Promise.reject(new TypeError("Failed to fetch"));
const silence = () => new Promise<never>(() => {});
const status = (code: number) => async () => new Response(null, { status: code });
const redirect = async () => ({ type: "opaqueredirect", status: 0 });

async function tapSignOut() {
  const before = asked;
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <MorePage />
      </MemoryRouter>
    </QueryClientProvider>,
  );
  fireEvent.click(screen.getByRole("link", { name: t("more.signOut") }));
  // The part is imported
  await vi.waitFor(() => expect(asked).toBeGreaterThan(before));
  await later();
}
const question = () => screen.queryByText(t("signOut.question"));
const button = (name: string) => screen.getByRole("button", { name });

test.each([200, 401, 404, 500])("a server that answers %i: the page that asks, as before", async (code) => {
  answer = status(code);
  await tapSignOut();
  expect(went).toEqual(["/accounts/logout/"]);
  expect(question()).toBeNull();
  expect(localStorage.getItem("slopelog-owner")).toBe("1");
});

test.each([
  ["no network", offline],
  ["502", status(502)],
  ["503", status(503)],
  ["504", status(504)],
])("%s: asked in place, the safe answer has the focus and changes nothing", async (_, given) => {
  answer = given;
  await tapSignOut();
  expect(question()).not.toBeNull();
  expect(document.activeElement).toBe(button(t("signOut.stay")));
  expect(screen.queryByText(/lost/)).toBeNull();
  fireEvent.click(button(t("signOut.stay")));
  expect(question()).toBeNull();
  expect(document.activeElement).toBe(screen.getByRole("link", { name: t("more.signOut") }));
  expect(Object.keys(localStorage)).toEqual(["slopelog-owner"]);
  expect(went).toEqual([]);
  // And again
  fireEvent.click(screen.getByRole("link", { name: t("more.signOut") }));
  await later();
  expect(question()).not.toBeNull();
});

test("no answer within 3 seconds is none", async () => {
  answer = silence;
  await tapSignOut();
  await later(2900);
  expect(question()).toBeNull();
  await later(100);
  expect(question()).not.toBeNull();
});

test("yes: the mark first, then everything goes, with what was loaded and the files", async () => {
  answer = offline;
  client.setQueryData(["days"], ["a day"]);
  send.add([new File(["x"], "a.gpx"), new File(["x"], "b.gpx")], 1, client);
  await tapSignOut();
  expect(screen.getByText(tn("signOut.unsent", 2)).textContent).toBe("2 files weren't sent and are lost, also in other tabs.");
  const order: string[] = [];
  const [set, remove] = [Storage.prototype.setItem, Storage.prototype.removeItem];
  vi.spyOn(Storage.prototype, "setItem").mockImplementation(function (this: Storage, key, value) {
    order.push(`+${key}`);
    set.call(this, key, value);
  });
  vi.spyOn(Storage.prototype, "removeItem").mockImplementation(function (this: Storage, key) {
    order.push(`-${key}`);
    remove.call(this, key);
  });
  fireEvent.click(button(t("more.signOut")));
  await later();
  expect(order.filter((step) => !step.includes("import"))).toEqual([`+${MARK}`, "-slopelog-owner"]);
  expect(localStorage.getItem(MARK)).toBe("one");
  expect(sessionStorage).toHaveLength(0);
  expect(client.getQueryCache().getAll()).toEqual([]);
  expect(went).toEqual(["left"]);
  // Nothing holds the page back any more
  expect(window.dispatchEvent(new Event("beforeunload", { cancelable: true }))).toBe(true);
});

test.each(["cookie", "storage"])("without %s it can't be done, and nothing goes", async (missing) => {
  answer = offline;
  await tapSignOut();
  if (missing === "cookie") document.cookie = "csrftoken=; max-age=0";
  else
    vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
      throw new Error("refused");
    });
  fireEvent.click(button(t("more.signOut")));
  expect(screen.getByRole("alert").textContent).toBe(t("signOut.impossible"));
  expect(localStorage.getItem("slopelog-owner")).toBe("1");
  expect(went).toEqual([]);
});

async function showSignedOut() {
  localStorage.setItem(MARK, "one");
  render(<SignedOut />);
  await later();
}
const retry = () => screen.queryByRole("button", { name: t("app.retry") });

test("signed out: wiped again, and the session ends with the mark as the token", async () => {
  answer = redirect;
  // A newer cookie on its way doesn't matter: the mark is what is sent
  await showSignedOut();
  expect(posts.map((headers) => headers.get("X-CSRFToken"))).toEqual(["one"]);
  expect(Object.keys(localStorage)).toEqual([]);
  expect(went).toEqual(["/"]);
});

test("the mark is sent, not the cookie, and a refusal after a new sign-in starts the app", async () => {
  const get = vi.spyOn(Document.prototype, "cookie", "get");
  // The sign-in happens between looking and sending
  get.mockReturnValueOnce("csrftoken=one").mockReturnValue("csrftoken=two");
  answer = status(403);
  await showSignedOut();
  expect(posts.map((headers) => headers.get("X-CSRFToken"))).toEqual(["one"]);
  expect(localStorage.getItem(MARK)).toBeNull();
  expect(went).toEqual(["reload"]);
});

test("somebody has signed in since: no request", async () => {
  document.cookie = "csrftoken=two";
  answer = redirect;
  await showSignedOut();
  expect(posts).toEqual([]);
  expect(localStorage.getItem(MARK)).toBeNull();
  expect(went).toEqual(["reload"]);
});

test.each([
  ["403 with the same cookie", status(403)],
  ["500", status(500)],
  ["200", status(200)],
  ["no network", offline],
])("%s: no answer, the mark stays, no loop", async (_, given) => {
  answer = given;
  await showSignedOut();
  await later(60_000);
  expect(posts).toHaveLength(1);
  expect(localStorage.getItem(MARK)).toBe("one");
  expect(went).toEqual([]);
  expect(screen.getByRole("status").textContent).toBe(t("signedOut.noAnswer"));

  retry()!.focus();
  fireEvent.click(retry()!);
  await later();
  expect(posts).toHaveLength(2);
  expect(document.activeElement).toBe(retry());
});

test("silence: after 10 seconds it can be tried again", async () => {
  answer = silence;
  await showSignedOut();
  await later(9900);
  expect(retry()).toBeNull();
  await later(100);
  expect(retry()).not.toBeNull();
});

test("carried out when the network is back, and when the page is shown again", async () => {
  answer = offline;
  await showSignedOut();
  fireEvent(document, new Event("visibilitychange"));
  await later();
  expect(posts).toHaveLength(2);
  answer = redirect;
  fireEvent(window, new Event("online"));
  await later();
  expect(posts).toHaveLength(3);
  expect(went).toEqual(["/"]);
});

test("another tab has ended the session: the app starts again", async () => {
  answer = offline;
  await showSignedOut();
  fireEvent(window, new StorageEvent("storage", { key: "slopelog-theme" }));
  expect(went).toEqual([]);
  localStorage.clear();
  fireEvent(window, new StorageEvent("storage", { key: null }));
  expect(went).toEqual(["reload"]);
});
