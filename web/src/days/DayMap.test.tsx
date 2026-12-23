import { type QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen } from "@testing-library/react";
import { StrictMode } from "react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";

import type { Day, DayMapData } from "../api/days";
import { dayMapQuery, mapConfigQuery } from "../api/days";
import { meQuery } from "../api/me";
import { createQueryClient } from "../app/queryClient";
import { t } from "../messages";
import { DayMap } from "./DayMap";
import { drawMap } from "./drawMap";

vi.mock("./drawMap", () => ({ drawMap: vi.fn<typeof drawMap>() }));

const day = {
  id: 7,
  processed: true,
  runs: [
    {
      started_at: "2026-01-10T08:05:00Z",
      lifts: [{ lift_id: 1, name: "A", type: "chair_lift", recorded: true, is_new_ever: true, is_new_season: true }],
      pistes: [{ piste_ids: [5], name: "B", ref: null, difficulty: null, is_new_ever: false, is_new_season: false }],
    },
  ],
} as Day;

const coordinates = [
  [8, 47],
  [8.01, 47.01],
];
const full: DayMapData = { track: [coordinates], lifts: [{ id: 1, coordinates }], pistes: [{ id: 5, coordinates }] };
const config = { url: "http://t/{z}/{x}/{y}.png", attribution: "A", subdomains: "", max_zoom: 19, apikey: "", referrer_policy: "origin" };

const remove = vi.fn<() => void>();

type Show = { lines?: DayMapData; mapStatus?: number; shown?: Day; client?: QueryClient };

function show({ lines = full, mapStatus = 200, shown = day, client = createQueryClient() }: Show = {}) {
  vi.stubGlobal("fetch", async (request: Request) => {
    const { pathname } = new URL(request.url);
    if (pathname.endsWith("/map")) return Response.json(lines, { status: mapStatus });
    if (pathname.endsWith("/map-config")) return Response.json(config);
    return Response.json({ theme: "dark" });
  });
  return render(
    <StrictMode>
      <QueryClientProvider client={client}>
        <DayMap day={shown} />
      </QueryClientProvider>
    </StrictMode>,
  );
}

const legend = () => document.querySelector("figcaption")?.textContent;

beforeEach(() => {
  vi.mocked(drawMap).mockReset().mockReturnValue(remove);
  remove.mockReset();
});
afterEach(cleanup);

test("draws once, in the theme of the user, and removes the map on leaving", async () => {
  const { unmount } = show();
  await vi.waitFor(() => expect(drawMap).toHaveBeenLastCalledWith(expect.any(HTMLElement), day.runs, full, config, true, expect.any(Function)));
  expect(vi.mocked(drawMap).mock.calls.length - remove.mock.calls.length).toBe(1);
  unmount();
  expect(remove).toHaveBeenCalledTimes(vi.mocked(drawMap).mock.calls.length);
});

test("a map whose worker doesn't run is removed, and the page says so", async () => {
  vi.mocked(drawMap).mockImplementation((...[, , , , , fail]) => {
    queueMicrotask(fail);
    return remove;
  });
  show();
  expect(await screen.findByText(t("map.failed"))).toBeDefined();
  // The sentence shows before the effect's clean-up has run
  await vi.waitFor(() => expect(remove).toHaveBeenCalledTimes(vi.mocked(drawMap).mock.calls.length));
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

test("the legend has only the styles that occur", async () => {
  show();
  await vi.waitFor(() => expect(legend()).toBe(`${t("map.new")}${t("map.ridden")}${t("map.track")}`));
  cleanup();
  show({ lines: { track: [coordinates], lifts: [], pistes: [] } });
  await vi.waitFor(() => expect(legend()).toBe(t("map.track")));
  cleanup();
  show({ lines: { track: [], lifts: [{ id: 1, coordinates }], pistes: [] } });
  await vi.waitFor(() => expect(legend()).toBe(t("map.new")));
});

test("no track and no lines: a sentence in place of the map", async () => {
  show({ lines: { track: [], lifts: [], pistes: [] } });
  expect(await screen.findByText(t("map.empty"))).toBeDefined();
  expect(document.querySelector("figure")).toBeNull();
  expect(drawMap).not.toHaveBeenCalled();
});

test("a map that can't be drawn says so and points to the list", async () => {
  vi.mocked(drawMap).mockImplementation(() => {
    throw new Error("no WebGL2");
  });
  show();
  expect(await screen.findByText(t("map.failed"))).toBeDefined();
});

test("failed data says so, without a list when there is none", async () => {
  show({ mapStatus: 400, shown: { ...day, runs: [] } });
  expect(await screen.findByText(t("map.failedNoRuns"))).toBeDefined();
  expect(drawMap).not.toHaveBeenCalled();
});
