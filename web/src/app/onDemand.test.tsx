import { QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";

import { navigation } from "../api/client";
import { t } from "../messages";
import { loadEarly, OnDemand, PARTS } from "./onDemand";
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
  ["/", []],
  ["/days/7", []],
  ["/nope", []],
])("started on %s, at once and before who is signed in: %o", (path, parts) => {
  at(path);
  loadEarly(client, routes);
  expect(asked()).toEqual(parts);
});

test.each(["requestIdleCallback", "a timer"])("Areas and Next once the first screen is at rest, by %s", async (by) => {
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
  expect(asked()).toEqual(["areas", "next"]);
  expect(idle.mock.calls.length > 0).toBe(by === "requestIdleCallback");
});

test("nothing of Areas or Next while nobody is signed in", async () => {
  vi.useFakeTimers();
  loadEarly(client, routes);
  void client.prefetchQuery({ queryKey: ["me"], queryFn: () => Promise.reject(new Error("401")), retry: false });
  await pass(5000);
  expect(asked()).toEqual([]);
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
  expect(asked()).toEqual(["areas", "next"]);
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
