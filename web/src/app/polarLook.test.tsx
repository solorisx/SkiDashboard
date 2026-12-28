import { QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, render } from "@testing-library/react";
import { createMemoryRouter, RouterProvider } from "react-router";
import { afterEach, beforeEach, expect, test, vi } from "vitest";

import { createQueryClient } from "./queryClient";
import { routes } from "./routes";

const MINUTE = 60_000;
let looks: string[] = [];
let state = "connected";
let reply: () => Response | Promise<Response>;
// Each test starts hours after the one before: the module remembers when it last asked
let start = new Date("2026-03-20T06:00:00Z").getTime();

async function server(request: Request) {
  const { pathname } = new URL(request.url);
  if (pathname === "/api/v1/polar/look") {
    looks.push(await request.text());
    return reply();
  }
  if (pathname === "/api/v1/me") {
    return Response.json({
      id: 1,
      display_name: "Lea",
      theme: "light",
      time_zone: "Europe/Zurich",
      flags: { beta_tester: false, staff: false },
      polar: state,
    });
  }
  return Response.json({ error: { code: "x", message: "x", fields: [] } }, { status: 400 });
}

const pass = (ms = 100) => act(() => vi.advanceTimersByTimeAsync(ms));
const shownAgain = async (visibility: "visible" | "hidden" = "visible") => {
  vi.spyOn(document, "visibilityState", "get").mockReturnValue(visibility);
  act(() => void document.dispatchEvent(new Event("visibilitychange")));
  await pass();
};

async function open() {
  const client = createQueryClient();
  render(
    <QueryClientProvider client={client}>
      <RouterProvider router={createMemoryRouter(routes, { initialEntries: ["/nope"] })} />
    </QueryClientProvider>,
  );
  await pass();
  await act(() => import("./polarLook"));
  await pass();
  return client;
}

beforeEach(() => {
  vi.useFakeTimers();
  vi.setSystemTime((start += 5 * 60 * MINUTE));
  looks = [];
  state = "connected";
  reply = () => new Response(null, { status: 204 });
  window.scrollTo = () => {};
  document.cookie = "csrftoken=first";
  vi.stubGlobal("fetch", server);
});
afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

test("asks at the start and when shown again, at most every 30 minutes", async () => {
  await open();
  expect(looks).toEqual(['{"reason":"opened"}']);
  await pass(29 * MINUTE);
  await shownAgain();
  expect(looks).toHaveLength(1);
  await pass(2 * MINUTE);
  await shownAgain("hidden");
  expect(looks).toHaveLength(1);
  await shownAgain();
  expect(looks).toHaveLength(2);
  await shownAgain();
  expect(looks).toHaveLength(2);
});

test.each(["off", "available"])("nothing without a connection (%s)", async (value) => {
  state = value;
  await open();
  await shownAgain();
  expect(looks).toEqual([]);
});

test("stops with the connection", async () => {
  const client = await open();
  state = "available";
  await act(() => client.invalidateQueries({ queryKey: ["me"] }));
  await pass(31 * MINUTE);
  await shownAgain();
  expect(looks).toHaveLength(1);
});

test("offline it waits for the next showing", async () => {
  const online = vi.spyOn(navigator, "onLine", "get").mockReturnValue(false);
  await open();
  expect(looks).toEqual([]);
  online.mockReturnValue(true);
  await shownAgain();
  expect(looks).toHaveLength(1);
});

test.each([
  ["no network", () => Promise.reject(new TypeError("Failed to fetch"))],
  ["a 500", async () => Response.json({}, { status: 500 })],
  ["a 409", async () => Response.json({}, { status: 409 })],
])("an error says nothing (%s)", async (_, fails) => {
  reply = fails;
  await open();
  expect(looks).toHaveLength(1);
  expect(document.querySelector("[role=alert]")?.textContent ?? "").not.toContain("Polar");
});
