import { QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { createMemoryRouter, RouterProvider } from "react-router";
import { afterEach, beforeEach, expect, test, vi } from "vitest";

import { navigation } from "../api/client";
import { t } from "../messages";
import { DayRoute, loadEarly, OnDemand, PARTS } from "./onDemand";
import { FixRoute } from "../fix/FixRoute";
import { createQueryClient } from "./queryClient";
import { routes } from "./routes";

type Page = Awaited<ReturnType<typeof PARTS.feedback>>;
const part = { FeedbackPage: () => <p data-screen /> } as unknown as Page;

let client = createQueryClient();
const fake = () => vi.spyOn(PARTS, "feedback");
const show = () =>
  render(
    <QueryClientProvider client={client}>
      <OnDemand part="feedback" title={t("feedback.title")} show={(loaded) => <loaded.FeedbackPage />} />
    </QueryClientProvider>,
  );
const heading = () => screen.queryByRole("heading", { level: 1, name: t("feedback.title") });
const loading = () => screen.queryByText(t("app.loading"));
const shown = () => document.querySelector("[data-screen]");
const retry = () => screen.findByRole("button", { name: t("app.retry") });

/** The parts that have been asked for. */
const asked = () => client.getQueryCache().findAll({ queryKey: ["screen"] }).map((query) => query.queryKey[1]);
const at = (path: string) => window.history.replaceState(null, "", `/app${path}`);
const pass = (ms: number) => act(() => vi.advanceTimersByTimeAsync(ms));

beforeEach(() => {
  client = createQueryClient();
  for (const name of Object.keys(PARTS) as (keyof typeof PARTS)[]) {
    vi.spyOn(PARTS, name).mockImplementation(() => new Promise<never>(() => {}));
  }
  vi.stubGlobal("fetch", async () => Response.json({ id: 1 }));
  at("/");
});
afterEach(() => {
  cleanup();
  client.clear();
  vi.useRealTimers();
});

test("a part that is there is drawn at once", async () => {
  fake().mockResolvedValue(part);
  show();
  await vi.waitFor(() => expect(shown()).not.toBeNull());
  cleanup();
  show();
  expect(shown()).not.toBeNull();
  expect(loading()).toBeNull();
});

test("a late part: its title with the focus, and Loading", async () => {
  let release!: (page: Page) => void;
  fake().mockReturnValue(new Promise((resolve) => (release = resolve)));
  show();
  expect(loading()).not.toBeNull();
  await vi.waitFor(() => expect(document.activeElement).toBe(heading()));
  await act(async () => release(part));
  await vi.waitFor(() => expect(shown()).not.toBeNull());
});

test("a part that fails: named, and another try loads it", async () => {
  fake().mockRejectedValueOnce(new Error("no part")).mockResolvedValue(part);
  const assign = vi.spyOn(navigation, "assign").mockImplementation(() => {});
  show();
  const again = await retry();
  expect(heading()).not.toBeNull();
  fireEvent.click(again);
  await vi.waitFor(() => expect(shown()).not.toBeNull());
  expect(assign).not.toHaveBeenCalled();
});

test("a part that fails again: a reload", async () => {
  fake().mockRejectedValue(new Error("no part"));
  const assign = vi.spyOn(navigation, "assign").mockImplementation(() => {});
  show();
  fireEvent.click(await retry());
  await vi.waitFor(() => expect(assign).toHaveBeenCalled());
});

test("an early load that failed says nothing, and the screen asks again", async () => {
  fake().mockRejectedValueOnce(new Error("no part")).mockResolvedValue(part);
  at("/feedback");
  loadEarly(client, routes);
  await vi.waitFor(() => expect(client.isFetching()).toBe(0));
  show();
  expect(screen.queryByRole("button")).toBeNull();
  await vi.waitFor(() => expect(shown()).not.toBeNull());
});

test.each([
  ["/areas", ["areas"]],
  ["/areas/3", ["areas"]],
  ["/areas/3/lifts/7", ["areas"]],
  ["/areas/3/pistes/7", ["areas"]],
  ["/next", ["next"]],
  ["/passes/7/edit", ["passes"]],
  ["/feedback", ["feedback"]],
  ["/import", ["import"]],
  ["/settings", ["settings"]],
  ["/days/7/fix", ["fix"]],
  ["/days/7/pistes", ["check"]],
  ["/", []],
  ["/days/7", ["day"]],
  ["/nope", []],
])("started on %s, at once and before who is signed in: %o", (path, parts) => {
  at(path);
  loadEarly(client, routes);
  expect(asked()).toEqual(parts);
});

test.each(["requestIdleCallback", "a timer"])("a day, Areas and Next once the first screen is at rest, by %s", async (by) => {
  vi.useFakeTimers();
  const idle = vi.fn<(run: () => void) => void>((run) => void setTimeout(run, 50));
  if (by === "requestIdleCallback") vi.stubGlobal("requestIdleCallback", idle);
  loadEarly(client, routes);
  let release!: () => void;
  const screenRequest = () => new Promise<number>((resolve) => (release = () => resolve(1)));
  void client.prefetchQuery({ queryKey: ["days"], queryFn: screenRequest });
  // Nothing is known of the user yet
  await pass(1000);
  expect(asked()).toEqual([]);
  client.setQueryData(["me"], { id: 1 });
  await pass(1000);
  expect(asked()).toEqual([]);
  await act(async () => release());
  await pass(1000);
  expect(asked()).toEqual(["day", "areas", "next"]);
  expect(idle.mock.calls.length > 0).toBe(by === "requestIdleCallback");
});

test("nothing of a day, Areas or Next while nobody is signed in", async () => {
  vi.useFakeTimers();
  loadEarly(client, routes);
  void client.prefetchQuery({ queryKey: ["me"], queryFn: () => Promise.reject(new Error("401")), retry: false });
  await pass(5000);
  expect(asked()).toEqual([]);
});

const showDay = (path: string) =>
  render(
    <QueryClientProvider client={client}>
      <RouterProvider router={createMemoryRouter([{ path: "/days/:id", element: <DayRoute part="day" /> }], { initialEntries: [path] })} />
    </QueryClientProvider>,
  );
/** The paths asked of the API, none of which is answered. */
const requests = () => {
  const paths: string[] = [];
  vi.stubGlobal("fetch", (request: Request) => {
    paths.push(new URL(request.url).pathname);
    return new Promise<never>(() => {});
  });
  return paths;
};

test("a day whose screen is late: Loading as ever, without a title, and the day is asked for already", async () => {
  const paths = requests();
  showDay("/days/7");
  expect(loading()).not.toBeNull();
  expect(screen.queryByRole("heading")).toBeNull();
  expect(document.querySelector("main a")?.getAttribute("href")).toBe("/");
  await vi.waitFor(() => expect(paths).toContain("/api/v1/days/7"));
});

test("a day whose screen fails: the error is the heading, and another try loads it", async () => {
  requests();
  type Screen = Awaited<ReturnType<typeof PARTS.day>>;
  const day = { DayPage: () => <p data-screen /> } as unknown as Screen;
  vi.spyOn(PARTS, "day").mockRejectedValueOnce(new Error("no part")).mockResolvedValue(day);
  showDay("/days/7");
  const again = await retry();
  expect(screen.getByRole("heading", { level: 1, name: t("app.error") })).toBeDefined();
  expect(screen.getByRole("link", { name: t("days.title") }).getAttribute("href")).toBe("/");
  fireEvent.click(again);
  await vi.waitFor(() => expect(shown()).not.toBeNull());
});

test("the Fix screen whose code is late has its link back to the day", () => {
  render(
    <QueryClientProvider client={client}>
      <RouterProvider router={createMemoryRouter([{ path: "/days/:id/fix", element: <FixRoute part="fix" /> }], { initialEntries: ["/days/7/fix"] })} />
    </QueryClientProvider>,
  );
  expect(loading()).not.toBeNull();
  expect(document.querySelector("main a")?.getAttribute("href")).toBe("/days/7");
});

test("an address that is no day asks for no day", async () => {
  const paths = requests();
  showDay("/days/nope");
  await act(async () => {});
  expect(paths).toEqual([]);
});

test("with data saving on, nothing is asked for ahead", async () => {
  vi.useFakeTimers();
  vi.stubGlobal("navigator", { connection: { saveData: true } });
  loadEarly(client, routes);
  client.setQueryData(["me"], { id: 1 });
  await pass(5000);
  expect(asked()).toEqual([]);
});

test("a request that starts shortly after `/me` is answered is waited for, however idle the browser", async () => {
  vi.useFakeTimers();
  vi.stubGlobal("requestIdleCallback", (run: () => void) => void setTimeout(run));
  loadEarly(client, routes);
  client.setQueryData(["me"], { id: 1 });
  await pass(50);
  let release!: () => void;
  void client.prefetchQuery({ queryKey: ["days"], queryFn: () => new Promise<number>((done) => (release = () => done(1))) });
  await pass(1000);
  expect(asked()).toEqual([]);
  await act(async () => release());
  await pass(1000);
  expect(asked()).toEqual(["day", "areas", "next"]);
});

test("pressing down on a tab asks for its part", () => {
  loadEarly(client, routes);
  const nav = document.body.appendChild(document.createElement("nav"));
  nav.innerHTML = '<a href="/app/passes"><span></span></a><a href="/app/more"></a>';
  for (const target of nav.querySelectorAll("span, a[href='/app/more']")) fireEvent.pointerDown(target);
  expect(asked()).toEqual(["passes"]);
  nav.remove();
});

const titled = (name: "areas" | "next", title: string) => (
  <QueryClientProvider client={client}>
    <OnDemand part={name} title={title} show={() => null} />
  </QueryClientProvider>
);

test("from one part that is loading to another, the focus goes to the new title", async () => {
  const { rerender } = render(titled("areas", "one"));
  await vi.waitFor(() => expect(document.activeElement?.textContent).toBe("one"));
  (document.activeElement as HTMLElement).blur();
  rerender(titled("next", "two"));
  await vi.waitFor(() => expect(document.activeElement?.textContent).toBe("two"));
});
