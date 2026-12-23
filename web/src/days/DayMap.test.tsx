import { type QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, render } from "@testing-library/react";
import { StrictMode } from "react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";

import type { Day, DayMapData } from "../api/days";
import { dayMapQuery, mapConfigQuery } from "../api/days";
import { meQuery } from "../api/me";
import { createQueryClient } from "../app/queryClient";
import { DayMap, WAIT_MS } from "./DayMap";
import { drawMap } from "./drawMap";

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
  remove.mockReset();
  onFail.mockReset();
});
afterEach(() => {
  cleanup();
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

test.each([
  ["a worker that fails", () => vi.mocked(drawMap).mockImplementation((...[, , , , , , fail]) => (queueMicrotask(fail), remove))],
  [
    "a map that can't be made",
    () =>
      vi.mocked(drawMap).mockImplementation(() => {
        throw new Error("no map");
      }),
  ],
])("%s leaves no box and tells the page", async (_, breaks) => {
  breaks();
  show();
  await vi.waitFor(() => expect(told()).toBe(true));
  expect(box()).toBeNull();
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
  expect(told()).toBe(true);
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
