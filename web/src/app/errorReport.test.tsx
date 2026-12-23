import { act, cleanup, render } from "@testing-library/react";
import { createMemoryRouter, type RouteObject, RouterProvider } from "react-router";
import { afterEach, beforeEach, expect, test, vi } from "vitest";

import schema from "../../../api/schema/v1.json";
import { routes } from "./routes";

// Stands for text of an error that must not travel
const PROBE = "probe.skier@example.org";
const ORIGIN = "http://localhost";
const frame = (line: number, column = 5, url = `${ORIGIN}/static/app/assets/index-Ab_1.js`) =>
  `    at render (${url}:${line}:${column})`;

function failure(stack: string[], { name = "TypeError", message = PROBE } = {}): Error {
  const error = new Error(message);
  error.name = name;
  error.stack = [`${name}: ${message}`, ...stack].join("\n");
  return error;
}

let requests: { url: string; init: RequestInit }[];
const bodies = () => requests.map(({ init }) => JSON.parse(init.body as string) as Record<string, unknown>);

/** The module with nothing sent yet, as on a new page load. */
async function load() {
  vi.resetModules();
  return import("./errorReport");
}

beforeEach(() => {
  requests = [];
  vi.stubGlobal("fetch", async (url: string, init: RequestInit) => {
    requests.push({ url, init });
    return new Response(null, { status: 204 });
  });
  vi.stubEnv("PROD", true);
  document.cookie = "csrftoken=abc123";
  window.history.pushState({}, "", "/app/days/4711?tab=map");
});
afterEach(() => {
  vi.unstubAllEnvs();
  cleanup();
});

test("a report is the name, the route pattern and the position, with the CSRF token", async () => {
  const { reportError } = await load();
  reportError(failure([frame(3, 14)]));
  expect(requests).toEqual([
    {
      url: "/api/v1/client-errors",
      init: {
        method: "POST",
        keepalive: true,
        credentials: "same-origin",
        headers: { "Content-Type": "application/json", "X-CSRFToken": "abc123" },
        body: JSON.stringify({ name: "TypeError", route: "/days/:id", asset: "index-Ab_1.js", line: 3, column: 14 }),
      },
    },
  ]);
});

test.each([
  ["Chrome without a function name", `    at ${ORIGIN}/static/app/assets/a.mjs:2:7`],
  ["Chrome, async", `    at async ${ORIGIN}/static/app/assets/a.mjs:2:7`],
  ["Firefox and Safari", `render/<@${ORIGIN}/static/app/assets/a.mjs:2:7`],
])("reads a frame of %s", async (_, line) => {
  const { reportError } = await load();
  reportError(failure([line]));
  expect(bodies()).toMatchObject([{ asset: "a.mjs", line: 2, column: 7 }]);
});

test("takes the first frame in the assets, never one quoted in the message", async () => {
  const { reportError } = await load();
  const quoted = `crashed at ${ORIGIN}/static/app/assets/quoted.js:1:1`;
  reportError(failure([frame(9, 9, "chrome-extension://x/content.js"), frame(1), frame(2)], { message: quoted }));
  expect(bodies()).toMatchObject([{ asset: "index-Ab_1.js", line: 1 }]);
});

test("another name is Other", async () => {
  const { reportError } = await load();
  reportError(failure([frame(1)], { name: PROBE }));
  expect(bodies()).toMatchObject([{ name: "Other" }]);
  expect(requests[0]!.init.body).not.toContain("probe");
});

test.each([
  ["an aborted request", failure([frame(1)], { name: "AbortError" })],
  ["a failed request in Chrome", failure([frame(1)], { message: "Failed to fetch" })],
  ["a failed request in Firefox", failure([frame(1)], { message: "NetworkError when attempting to fetch resource." })],
  ["a failed request in Safari", failure([frame(1)], { message: "Load failed" })],
  ["a cancelled request in Safari", failure([frame(1)], { message: "cancelled" })],
  ["a lost connection in Safari", failure([frame(1)], { message: "The network connection was lost." })],
  ["being offline in Safari", failure([frame(1)], { message: "The Internet connection appears to be offline." })],
  ["a failed import", failure([frame(1)], { message: "Failed to fetch dynamically imported module: x.js" })],
  ["a failed import in Firefox", failure([frame(1)], { message: "error loading dynamically imported module: x" })],
  ["a failed import in Safari", failure([frame(1)], { message: "Importing a module script failed." })],
  ["a failed preload", failure([frame(1)], { message: "Unable to preload CSS for /static/app/assets/a.css" })],
  ["an extension", failure([frame(1, 1, "chrome-extension://abc/content.js")])],
  ["another host", failure([frame(1, 1, "https://elsewhere.example/static/app/assets/a.js")])],
  ["a script outside the assets", failure([frame(1, 1, `${ORIGIN}/static/js/a.js`)])],
  ["a thrown string", PROBE],
  ["nothing", undefined],
])("sends nothing for %s", async (_, error) => {
  const { reportError } = await load();
  reportError(error);
  expect(requests).toEqual([]);
});

test("sends nothing for an ApiError", async () => {
  const { reportError } = await load();
  // The class of the module that was just loaded
  const { ApiError } = await import("../api/client");
  reportError(Object.assign(new ApiError(500), { stack: frame(1) }));
  expect(requests).toEqual([]);
});

test("each position once, and two a page load", async () => {
  const { reportError } = await load();
  for (const line of [1, 1, 2, 3]) reportError(failure([frame(line)]));
  expect(bodies().map((body) => body.line)).toEqual([1, 2]);
});

test("a failing report is silent", async () => {
  const { reportError } = await load();
  let calls = 0;
  // Not vi.fn: it would handle the rejection itself
  vi.stubGlobal("fetch", () => {
    calls += 1;
    return Promise.reject(new TypeError("Failed to fetch"));
  });
  reportError(failure([frame(1)]));
  vi.stubGlobal("fetch", () => {
    throw new Error("broken");
  });
  expect(() => reportError(failure([frame(2)]))).not.toThrow();
  // A rejection nobody handles fails the run
  await new Promise((resolve) => setTimeout(resolve));
  expect(calls).toBe(1);
});

test("hooks: uncaught errors, rejected promises and caught render errors", async () => {
  const { errorReporting } = await load();
  const added = vi.spyOn(window, "addEventListener");
  const options = errorReporting();
  expect(Object.keys(options)).toEqual(["onCaughtError"]);
  expect(added.mock.calls.map(([type]) => type)).toEqual(["error", "unhandledrejection"]);
  const [onError, onRejection] = added.mock.calls.map(([, listener]) => listener as (event: unknown) => void);
  onError!({ error: failure([frame(1)]) });
  onRejection!({ reason: failure([frame(2)]) });
  expect(bodies().map((body) => body.line)).toEqual([1, 2]);
  for (const [type, listener] of added.mock.calls) window.removeEventListener(type, listener);
});

test("an error while a route renders reaches the hook, which logs and reports it", async () => {
  const { errorReporting } = await load();
  const logged = vi.spyOn(console, "error").mockImplementation(() => {});
  vi.spyOn(console, "warn").mockImplementation(() => {});
  const error = failure([frame(8)]);
  const Broken = () => {
    throw error;
  };
  const router = createMemoryRouter([{ path: "/", element: <Broken /> }]);
  // jsdom has no production build: the options are handed to React as `createRoot` would get them
  render(<RouterProvider router={router} />, { onCaughtError: errorReporting().onCaughtError! });
  await act(async () => {});
  expect(logged).toHaveBeenCalledWith(error);
  expect(bodies()).toMatchObject([{ line: 8 }]);
});

test("outside a production build nothing is hooked", async () => {
  vi.stubEnv("PROD", false);
  const { errorReporting } = await load();
  const added = vi.spyOn(window, "addEventListener");
  expect(errorReporting()).toEqual({});
  expect(added).not.toHaveBeenCalled();
});

/** A path that each route of the client matches. */
const examples = (list: RouteObject[]): string[] =>
  list.flatMap((route) => {
    if (route.children) return examples(route.children);
    if (route.index) return ["/"];
    return [route.path === "*" ? "/no/such/page" : `/${route.path!.replace(/:\w+/g, "4711")}`];
  });

test("the route patterns are those of the router and of the API", async () => {
  const found = [];
  for (const path of examples(routes)) {
    window.history.pushState({}, "", `/app${path}`);
    const fresh = await load();
    fresh.reportError(failure([frame(1)]));
    found.push(bodies().at(-1)!.route);
  }
  expect(found).toEqual(schema.components.schemas.ClientErrorIn.properties.route.enum);
});

test("the names are those of the API", async () => {
  for (const name of schema.components.schemas.ClientErrorIn.properties.name.enum) {
    const { reportError } = await load();
    reportError(failure([frame(1)], { name }));
    expect(bodies().at(-1)!.name).toBe(name);
  }
});

test("the client's root is created with the hooks", async () => {
  const createRoot = vi.fn<(element: Element, options?: object) => { render: () => void }>(() => ({ render: () => {} }));
  vi.doMock("react-dom/client", () => ({ createRoot }));
  const added = vi.spyOn(window, "addEventListener");
  const root = document.body.appendChild(Object.assign(document.createElement("div"), { id: "root" }));
  vi.resetModules();
  await import("../main");
  expect(createRoot.mock.calls).toEqual([[root, { onCaughtError: expect.any(Function) }]]);
  for (const [type, listener] of added.mock.calls) window.removeEventListener(type, listener);
  root.remove();
  vi.doUnmock("react-dom/client");
});
