import { focusManager, type QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, render } from "@testing-library/react";
import { StrictMode } from "react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";

import type { Day, DayMapData } from "../api/days";
import { dayMapQuery, mapConfigQuery } from "../api/days";
import { meQuery } from "../api/me";
import { reportError } from "../app/errorReport";
import { createQueryClient } from "../app/queryClient";
import { DayMap, WAIT_MS } from "./DayMap";
import { drawMap } from "./drawMap";

vi.mock("../app/errorReport", () => ({ reportError: vi.fn<typeof reportError>() }));
vi.mock("./drawMap", () => ({ drawMap: vi.fn<typeof drawMap>() }));

const day = { id: 7, processed: true, time_zone: "Europe/Zurich", runs: [] } as unknown as Day;

const coordinates = [
  [8, 47],
  [8.01, 47.01],
];
const full: DayMapData = { track: [coordinates], lifts: [{ id: 1, coordinates }], pistes: [{ id: 5, coordinates }] };
const nothing: DayMapData = { track: [], lifts: [], pistes: [] };
const config = { url: "http://t/{z}/{x}/{y}.png", attribution: "A", subdomains: "", max_zoom: 19, apikey: "", referrer_policy: "origin" };

const remove = vi.fn<() => void>();
const onFail = vi.fn<(failed: boolean) => void>();

type Show = { lines?: DayMapData; mapStatus?: number; configStatus?: number; hang?: string; client?: QueryClient };

function show({ lines = full, mapStatus = 200, configStatus = 200, hang, client = createQueryClient() }: Show = {}) {
  vi.stubGlobal("fetch", async (request: Request) => {
    const { pathname } = new URL(request.url);
    if (hang && pathname.endsWith(hang)) return new Promise<Response>(() => {});
    if (pathname.endsWith("/map")) return Response.json(lines, { status: mapStatus });
    if (pathname.endsWith("/map-config")) return Response.json(config, { status: configStatus });
    return Response.json({ theme: "dark" });
  });
  return render(
    <StrictMode>
      <QueryClientProvider client={client}>
        <DayMap day={day} onFail={onFail} />
      </QueryClientProvider>
    </StrictMode>,
  );
}

const box = () => document.querySelector(".hero");
/** What the page was told last */
const told = () => onFail.mock.lastCall?.[0];
const wait = (ms: number) => act(() => vi.advanceTimersByTimeAsync(ms));
const webgl = (context: unknown) =>
  vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue(context as ReturnType<HTMLCanvasElement["getContext"]>);

beforeEach(() => {
  webgl({ getExtension: () => null });
  vi.mocked(drawMap).mockReset().mockReturnValue(remove);
  vi.mocked(reportError).mockClear();
  remove.mockReset();
  onFail.mockReset();
});
afterEach(() => {
  cleanup();
  focusManager.setFocused(undefined);
  vi.useRealTimers();
});

test("draws once, in the theme of the user and the colours of the day's zone, and removes the map on leaving", async () => {
  const { unmount } = show();
  const fn = expect.any(Function);
  await vi.waitFor(() => expect(drawMap).toHaveBeenLastCalledWith(expect.any(HTMLElement), day.runs, "Europe/Zurich", full, config, true, fn, fn));
  expect(vi.mocked(drawMap).mock.calls.length - remove.mock.calls.length).toBe(1);
  expect(box()).not.toBeNull();
  expect(told()).toBe(false);
  unmount();
  expect(remove).toHaveBeenCalledTimes(vi.mocked(drawMap).mock.calls.length);
});

// With the data there on mount, strict mode leaves the first effect before the script has arrived
test("draws nothing for an effect that was left before the script arrived", async () => {
  const client = createQueryClient();
  client.setQueryData(dayMapQuery(day.id).queryKey, full);
  client.setQueryData(mapConfigQuery.queryKey, config);
  client.setQueryData(meQuery.queryKey, { theme: "dark" } as never);
  show({ client });
  await vi.waitFor(() => expect(drawMap).toHaveBeenCalled());
  expect(drawMap).toHaveBeenCalledTimes(1);
});

test("a worker that fails leaves no box and tells the page", async () => {
  vi.mocked(drawMap).mockImplementation((...[, , , , , , fail]) => (queueMicrotask(fail), remove));
  show();
  await vi.waitFor(() => expect(told()).toBe(true));
  expect(box()).toBeNull();
});

test("an error thrown while drawing is reported and leaves no map", async () => {
  const error = new Error("no map");
  vi.mocked(drawMap).mockImplementation(() => {
    throw error;
  });
  show();
  await vi.waitFor(() => expect(told()).toBe(true));
  expect(box()).toBeNull();
  expect(reportError).toHaveBeenCalledExactlyOnceWith(error);
});

test.each([
  ["data", { mapStatus: 400 }],
  ["configuration", { configStatus: 400 }],
])("failed %s leaves no box and tells the page", async (_, change) => {
  show(change);
  await vi.waitFor(() => expect(told()).toBe(true));
  expect(box()).toBeNull();
  expect(drawMap).not.toHaveBeenCalled();
});

test("without WebGL2 there is no box from the start", async () => {
  webgl(null);
  show();
  expect(box()).toBeNull();
  await vi.waitFor(() => expect(told()).toBe(true));
  expect(drawMap).not.toHaveBeenCalled();
});

test.each([
  ["with", { getExtension: () => null }],
  ["without", null],
])("a day with nothing to draw, %s WebGL2: no box and no failure", async (_, context) => {
  webgl(context);
  show({ lines: nothing });
  await vi.waitFor(() => expect([box(), told()]).toEqual([null, false]));
  expect(drawMap).not.toHaveBeenCalled();
  // Not even for a moment, before the data was there
  expect(onFail).not.toHaveBeenCalledWith(true);
});

test("without WebGL2 the page is told also when the data never arrives", async () => {
  vi.useFakeTimers();
  webgl(null);
  show({ hang: "/map" });
  await wait(WAIT_MS - 100);
  expect(told()).toBe(false);
  await wait(200);
  expect(told()).toBe(true);
});

/** The window is left and comes back: react-query asks again for what it has no data of */
const refocus = async () => {
  await act(async () => focusManager.setFocused(false));
  await act(async () => focusManager.setFocused(true));
};

test.each(["/map", "/map-config"])("a failed %s request stays failed while it is asked again, until it answers", async (path) => {
  const answers: ((response: Response) => void)[] = [];
  let calls = 0;
  const answer = path === "/map" ? full : config;
  vi.stubGlobal("fetch", async (request: Request) => {
    const { pathname } = new URL(request.url);
    if (pathname.endsWith(path)) {
      if (!calls++) return Response.json({}, { status: 400 });
      return new Promise<Response>((resolve) => answers.push(resolve));
    }
    return Response.json(pathname.endsWith("/map") ? full : pathname.endsWith("/map-config") ? config : { theme: "dark" });
  });
  render(
    <QueryClientProvider client={createQueryClient()}>
      <DayMap day={day} onFail={onFail} />
    </QueryClientProvider>,
  );
  await vi.waitFor(() => expect(told()).toBe(true));
  onFail.mockReset();
  await refocus();
  await vi.waitFor(() => expect(answers).toHaveLength(1));
  // The pending state reaches the screen a tick later
  await act(() => new Promise((resolve) => setTimeout(resolve, 20)));
  expect(box()).toBeNull();
  expect(onFail).not.toHaveBeenCalledWith(false);
  await act(async () => answers[0]!(Response.json(answer)));
  await vi.waitFor(() => expect([box() === null, told()]).toEqual([false, false]));
});

test("a tab shown again gets the full 15 s", async () => {
  vi.useFakeTimers();
  const hidden = vi.spyOn(document, "hidden", "get").mockReturnValue(false);
  const turn = (to: boolean) => {
    hidden.mockReturnValue(to);
    document.dispatchEvent(new Event("visibilitychange"));
  };
  show();
  await wait(1000);
  turn(true);
  await wait(WAIT_MS - 2000);
  turn(false);
  await wait(WAIT_MS - 100);
  expect(told()).toBe(false);
  await wait(200);
  expect(told()).toBe(true);
});

test.each([
  ["the lines don't appear", {}],
  ["the data doesn't arrive", { hang: "/map" }],
  ["the configuration doesn't arrive", { hang: "/map-config" }],
])("after 15 s the box goes when %s", async (_, change) => {
  vi.useFakeTimers();
  show(change);
  await wait(WAIT_MS - 100);
  expect([box() === null, told()]).toEqual([false, false]);
  await wait(200);
  expect([box(), told()]).toEqual([null, true]);
  expect(remove).toHaveBeenCalledTimes(vi.mocked(drawMap).mock.calls.length);
});

test("a map whose lines are there stays", async () => {
  vi.useFakeTimers();
  vi.mocked(drawMap).mockImplementation((...[, , , , , , , drawn]) => (queueMicrotask(drawn), remove));
  show();
  await wait(100);
  expect(drawMap).toHaveBeenCalled();
  await wait(2 * WAIT_MS);
  expect([box() === null, told()]).toEqual([false, false]);
});

test("the 15 s don't end in a hidden tab", async () => {
  vi.useFakeTimers();
  const hidden = vi.spyOn(document, "hidden", "get").mockReturnValue(true);
  show();
  await wait(3 * WAIT_MS);
  expect(told()).toBe(false);
  hidden.mockReturnValue(false);
  await wait(WAIT_MS);
  expect(told()).toBe(true);
});

test.each([
  ["while loading", { hang: "/map" }],
  ["while waiting for the lines", {}],
])("leaving %s leaves no timer and no map", async (_, change) => {
  vi.useFakeTimers();
  const client = createQueryClient();
  const { unmount } = show({ ...change, client });
  await wait(100);
  unmount();
  client.clear();
  expect(vi.getTimerCount()).toBe(0);
  expect(remove).toHaveBeenCalledTimes(vi.mocked(drawMap).mock.calls.length);
});
