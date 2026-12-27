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

test("a script of another language is named with its folder", async () => {
  const { reportError } = await load();
  reportError(failure([frame(1, 5, `${ORIGIN}/static/app/assets/de/index-Ab_1.js`)]));
  expect(bodies()).toMatchObject([{ asset: "de/index-Ab_1.js" }]);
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
  ["another folder in the assets", failure([frame(1, 1, `${ORIGIN}/static/app/assets/xx/a.js`)])],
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
  expect(added.mock.calls.map(([type]) => type)).toEqual(["error", "unhandledrejection", "securitypolicyviolation"]);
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
  const added = vi.spyOn(window, "addEventListener");
  const Broken = () => {
    throw error;
  };
  const router = createMemoryRouter([{ path: "/", element: <Broken /> }]);
  // jsdom has no production build: the options are handed to React as `createRoot` would get them
  render(<RouterProvider router={router} />, { onCaughtError: errorReporting().onCaughtError! });
  await act(async () => {});
  // Its window hooks would answer in the tests below
  for (const [type, listener] of added.mock.calls) window.removeEventListener(type, listener);
  expect(logged).toHaveBeenCalledWith(error);
  expect(bodies()).toMatchObject([{ line: 8 }]);
});

/** What the browser dispatches when the page's policy refuses something, with what a report must not carry. */
function violate(sourceFile: string, lineNumber = 5, columnNumber = 9) {
  const event = new Event("securitypolicyviolation", { bubbles: true });
  const rest = { blockedURI: `https://elsewhere.invalid/${PROBE}`, sample: PROBE, documentURI: window.location.href };
  Object.assign(event, { sourceFile, lineNumber, columnNumber, ...rest });
  document.dispatchEvent(event);
}

/** Loads the hooks and takes them off again after `run`, so that they don't pile up over the tests. */
async function hooked(run: (report: (error: unknown) => void) => void) {
  const { errorReporting, reportError } = await load();
  const added = vi.spyOn(window, "addEventListener");
  errorReporting();
  run(reportError);
  for (const [type, listener] of added.mock.calls) window.removeEventListener(type, listener);
}

const ASSET = `${ORIGIN}/static/app/assets/maplibre-Ab_1.js`;

test("a policy violation of our asset is one report of the place alone, one a page load", async () => {
  await hooked(() => {
    violate(ASSET);
    violate(ASSET, 6);
    violate(`${ORIGIN}/static/app/assets/other.mjs`);
  });
  const report = { name: "Other", route: "/days/:id", asset: "maplibre-Ab_1.js", line: 5, column: 9 };
  expect(requests.map(({ init }) => init.body)).toEqual([JSON.stringify(report)]);
});

test("a violation without a line or column is sent with 1", async () => {
  await hooked(() => violate(ASSET, 0, 0));
  expect(bodies()).toMatchObject([{ line: 1, column: 1 }]);
});

test("a violation in a script of another language is sent too", async () => {
  await hooked(() => violate(`${ORIGIN}/static/app/assets/fr/maplibre-Ab_1.js`));
  expect(bodies()).toMatchObject([{ asset: "fr/maplibre-Ab_1.js" }]);
});

test.each(["online/CheckPage-Ab_1.js", "de/online/drawCheck-Ab_1.js"])("%s is reported with its name", async (name) => {
  const { reportError } = await load();
  reportError(failure([frame(1, 1, `${ORIGIN}/static/app/assets/${name}`)]));
  expect(bodies()).toMatchObject([{ asset: name }]);
});

test("the scripts that are reported are those the API takes", async () => {
  const { pattern } = schema.components.schemas.ClientErrorIn.properties.asset;
  const names = ["a.js", "online/a.js", "de/online/a.js", "online/de/a.js", "online/online/a.js", "online/../a.js", "de/a.mjs", "fr/a-B_1.2.js", "xx/a.js", "../a.js", "de/../a.js", "de/de/a.js", "de//a.js", "/a.js", "a.css"];
  for (const name of names) {
    requests = [];
    const { reportError } = await load();
    reportError(failure([frame(1, 1, `${ORIGIN}/static/app/assets/${name}`)]));
    expect({ name, sent: requests.length > 0 }).toEqual({ name, sent: new RegExp(pattern).test(name) });
  }
});

test("policy reports are counted apart from errors", async () => {
  await hooked((reportError) => {
    violate(ASSET);
    for (const line of [1, 2, 3]) reportError(failure([frame(line)]));
  });
  expect(bodies().map((body) => body.line)).toEqual([5, 1, 2]);
});

test.each([
  ["an extension", "chrome-extension://abc/content.js"],
  ["another host", "https://elsewhere.invalid/static/app/assets/a.js"],
  ["the page itself", `${ORIGIN}/app/days/4711`],
  ["a style of ours", `${ORIGIN}/static/app/assets/index-1.css`],
  ["a style of ours in another language", `${ORIGIN}/static/app/assets/de/index-1.css`],
  ["an address with a query", `${ASSET}?${PROBE}`],
  ["no file", ""],
])("sends nothing for a violation from %s, and the next of ours still counts", async (_, source) => {
  await hooked(() => {
    violate(source);
    expect(requests).toEqual([]);
    violate(ASSET);
  });
  expect(requests).toHaveLength(1);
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
