import { QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { createRef, StrictMode } from "react";
import { MemoryRouter, Route, Routes } from "react-router";
import { afterEach, beforeEach, expect, test, vi } from "vitest";

import { meQuery } from "../api/me";
import { fakeDevice } from "../app/fakeDevice";
import { createQueryClient } from "../app/queryClient";
import { reportError } from "../app/errorReport";
import { schemeAt } from "../lines/signs";
import { WAIT_MS } from "../map/MapBox";
import { t } from "../messages";
import { AreaMap, type Point } from "./AreaMap";
import { type AreaData, drawArea } from "./drawArea";
import { areaMap, ridden } from "./fixtures";
import { joinLines } from "./pistes";

vi.mock("../app/errorReport", () => ({ reportError: vi.fn<typeof reportError>() }));
vi.mock("./drawArea", () => ({ drawArea: vi.fn<typeof drawArea>() }));

const geometry = areaMap(
  [
    [1, "Cabin", "gondola"],
    [2, null, "chair_lift"],
  ],
  [
    [11, 11, "Blue Run", "easy"],
    [13, 13, null, "intermediate", { ref: "7" }],
    [15, 15, "Black Run", "advanced"],
  ],
);
const lines = joinLines(geometry, ridden({ 1: "2025-01-02" }, { 11: "2025-02-03", 13: { share: 30, started: "2025-02-03" } }));
const data: AreaData = { geometry, lines, matching: new Set(), scheme: schemeAt(8, 47) };
const config = { url: "http://t/{z}", attribution: "A", subdomains: "", max_zoom: 19, apikey: "", referrer_policy: "origin" };

const handle = { update: vi.fn<(data: AreaData) => void>(), light: vi.fn<(key: string | null) => void>(), remove: vi.fn<() => void>() };
const onFail = vi.fn<(failed: boolean) => void>();
let tap: (key: string | null) => void;
const pointer = createRef<Point>();
const point = (key: string | null) => act(() => pointer.current!(key));

type Props = { data: AreaData | undefined; period?: string; failed?: boolean };

function show(first: Props = { data }, { configStatus = 200 } = {}) {
  vi.stubGlobal("fetch", async (request: Request) => {
    const { pathname } = new URL(request.url);
    return pathname.endsWith("/map-config") ? Response.json(config, { status: configStatus }) : Response.json({ theme: "light" });
  });
  const client = createQueryClient();
  const element = ({ data: given, period = "", failed = false }: Props) => (
    <StrictMode>
      <QueryClientProvider client={client}>
        <MemoryRouter initialEntries={["/areas/3"]}>
          <Routes>
            <Route
              path="/areas/:id"
              element={
                <AreaMap
                  ref={pointer}
                  data={given}
                  queries={[{ data: {}, errorUpdateCount: 0 }, { data: failed ? undefined : {}, errorUpdateCount: failed ? 1 : 0 }]}
                  period={period}
                  onFail={onFail}
                />
              }
            />
          </Routes>
        </MemoryRouter>
      </QueryClientProvider>
    </StrictMode>
  );
  const view = render(element(first));
  return { ...view, client, show: (next: Props) => view.rerender(element(next)) };
}

const box = () => document.querySelector(".hero");
const told = () => onFail.mock.lastCall?.[0];
const wait = (ms: number) => act(() => vi.advanceTimersByTimeAsync(ms));
const webgl = (context: unknown) =>
  vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue(context as ReturnType<HTMLCanvasElement["getContext"]>);
/** Maps made and not removed */
const open = () => vi.mocked(drawArea).mock.calls.length - handle.remove.mock.calls.length;
const drawn = async () => vi.waitFor(() => expect(open()).toBe(1));
const card = () => screen.getByRole("status");
const bottom = () => document.querySelector("output")!.style.bottom;
const touch = (key: string | null) => act(() => tap(key));

beforeEach(() => {
  webgl({ getExtension: () => null });
  vi.mocked(drawArea).mockReset().mockImplementation((container, { onTap }) => {
    tap = onTap;
    container.append(document.createElement("canvas"));
    container.querySelector("canvas")!.tabIndex = 0;
    return handle;
  });
  handle.update.mockReset();
  handle.light.mockReset();
  handle.remove.mockReset();
  onFail.mockReset();
});
afterEach(() => {
  cleanup();
  vi.useRealTimers();
});

test("names the map by its area and draws it once", async () => {
  show();
  await drawn();
  expect(vi.mocked(drawArea).mock.lastCall![1]).toMatchObject({ title: t("map.areaTitle", { area: "Fictive Peak" }), data, dark: false });
});

test("on a device marked to be followed the map has the device's theme, not the account's", async () => {
  localStorage.setItem("slopelog-theme-device", "1");
  fakeDevice(true);
  show();
  await drawn();
  expect(vi.mocked(drawArea).mock.lastCall![1].dark).toBe(true);
  localStorage.clear();
});

test("other lines change the map that is there, also while the rides are asked for again", async () => {
  const view = show();
  await drawn();
  const made = vi.mocked(drawArea).mock.calls.length;
  const next = { ...data, matching: new Set(["lift-1"]) };
  view.show({ data: next });
  expect(handle.update).toHaveBeenLastCalledWith(next);
  view.show({ data: undefined });
  expect(box()).not.toBeNull();
  view.show({ data });
  expect(handle.update).toHaveBeenLastCalledWith(data);
  expect(vi.mocked(drawArea).mock.calls.length).toBe(made);
});

test("no box before the rides are known, and none for an area with nothing to draw", async () => {
  const view = show({ data: undefined });
  expect(box()).not.toBeNull();
  view.show({ data: { ...data, lines: [] } });
  expect(box()).toBeNull();
  expect(drawArea).not.toHaveBeenCalled();
  expect(onFail).not.toHaveBeenCalledWith(true);
});

test.each([
  ["lift-1", "Cabin", "First ridden 2 Jan 2025", "lifts/1"],
  ["lift-2", t("day.unnamedLift"), t("line.none"), "lifts/2"],
  ["piste-11", "Blue Run", "First ridden 3 Feb 2025", "pistes/11"],
  ["piste-13", "Piste 7", "30 % ridden", "pistes/13"],
  ["piste-15", "Black Run", t("line.none"), "pistes/15"],
])("a tap on %s: a card with name, state and a link, announced", async (key, name, text, href) => {
  show();
  await drawn();
  await touch(key);
  expect(card().textContent).toBe(`${key.startsWith("piste") ? (key === "piste-13" ? "7" : "") : ""}${name}${text}`);
  expect(screen.getByRole("link").getAttribute("href")).toBe(`/areas/3/${href}`);
  expect(handle.light).toHaveBeenLastCalledWith(key);
});

test("this season says so", async () => {
  show({ data, period: "this" });
  await drawn();
  await touch("lift-1");
  expect(card().textContent).toContain("First this season 2 Jan 2025");
  await touch("lift-2");
  expect(card().textContent).toContain(t("line.noneSeason", { when: "this season" }));
});

test.each(["this", "2024-2025"])("the card of %s leads to the line's page of the same season", async (period) => {
  show({ data, period });
  await drawn();
  await touch("lift-1");
  expect(screen.getByRole("link").getAttribute("href")).toBe(`/areas/3/lifts/1?season=${period}`);
});

test.each([
  ["a tap beside it", () => touch(null)],
  ["Escape", async () => void fireEvent.keyDown(document.body, { key: "Escape" })],
  ["its button", async () => void fireEvent.click(screen.getByRole("button", { name: t("map.close") }))],
])("%s closes the card", async (_, close) => {
  show();
  await drawn();
  await touch("lift-1");
  await close();
  expect(card().textContent).toBe("");
  expect(handle.light).toHaveBeenLastCalledWith(null);
});

test("the focus of a card that closes goes to the map", async () => {
  show();
  await drawn();
  await touch("lift-1");
  const button = screen.getByRole("button", { name: t("map.close") });
  button.focus();
  fireEvent.keyDown(button, { key: "Escape" });
  expect(document.activeElement).toBe(document.querySelector("canvas"));
});

test.each([
  ["without WebGL2", () => webgl(null), {}],
  ["when the configuration fails", () => {}, { configStatus: 400 }],
  [
    "when the worker fails",
    () => vi.mocked(drawArea).mockImplementation((...[, , fail]) => (queueMicrotask(fail), handle)),
    {},
  ],
  [
    "when the map can't be made",
    () =>
      vi.mocked(drawArea).mockImplementation(() => {
        throw new Error("no map");
      }),
    {},
  ],
])("%s there is no box, and the page is told", async (_, arrange, options) => {
  arrange();
  show({ data }, options);
  await vi.waitFor(() => expect(told()).toBe(true));
  expect(box()).toBeNull();
  expect(screen.queryByRole("status")).toBeNull();
});

test("a failed request for the rides takes the map away, and the page is told", async () => {
  const view = show({ data: undefined, failed: true });
  await vi.waitFor(() => expect(told()).toBe(true));
  expect(box()).toBeNull();
  view.show({ data });
  await vi.waitFor(() => expect(told()).toBe(false));
});

test("after 15 s without lines the box goes", async () => {
  vi.useFakeTimers();
  show();
  await wait(WAIT_MS - 100);
  expect([box() === null, told()]).toEqual([false, false]);
  await wait(200);
  expect([box(), told()]).toEqual([null, true]);
  expect(open()).toBe(0);
});

test("a map made anew, as for another theme, lights the line of the open card", async () => {
  const { client } = show();
  await drawn();
  await touch("lift-1");
  const made = vi.mocked(drawArea).mock.calls.length;
  handle.light.mockReset();
  act(() => void client.setQueryData(meQuery.queryKey, { theme: "dark" } as never));
  await vi.waitFor(() => expect(vi.mocked(drawArea).mock.calls.length).toBe(made + 1));
  expect(handle.light).toHaveBeenCalledWith("lift-1");
  expect(vi.mocked(drawArea).mock.lastCall![1].dark).toBe(true);
});

test("the line pointed at is lit, and after it the line of the open card, which stays", async () => {
  show();
  await drawn();
  await point("piste-11");
  expect(handle.light).toHaveBeenLastCalledWith("piste-11");
  await point(null);
  expect(handle.light).toHaveBeenLastCalledWith(null);
  await touch("lift-1");
  await point("piste-11");
  expect(handle.light).toHaveBeenLastCalledWith("piste-11");
  expect(card().textContent).toContain("Cabin");
  await point(null);
  expect(handle.light).toHaveBeenLastCalledWith("lift-1");
  await point("piste-11");
  fireEvent.keyDown(document.body, { key: "Escape" });
  expect(card().textContent).toBe("");
});

test("other lines on the map put the light of a pointed row out", async () => {
  const view = show();
  await drawn();
  await touch("lift-1");
  await point("piste-15");
  view.show({ data: { ...data, matching: new Set(["lift-1"]) } });
  await vi.waitFor(() => expect(handle.update).toHaveBeenCalled());
  expect(handle.light).toHaveBeenLastCalledWith("lift-1");
});

test("a map made anew lights the row pointed at, and no map is no error", async () => {
  const { client } = show();
  await drawn();
  await point("piste-13");
  const made = vi.mocked(drawArea).mock.calls.length;
  handle.light.mockReset();
  act(() => void client.setQueryData(meQuery.queryKey, { theme: "dark" } as never));
  await vi.waitFor(() => expect(vi.mocked(drawArea).mock.calls.length).toBe(made + 1));
  expect(handle.light).toHaveBeenCalledWith("piste-13");
  cleanup();
  show({ data: undefined });
  handle.light.mockReset();
  await point("lift-1");
  expect(handle.light).not.toHaveBeenCalled();
});

test("the card stands above the credits, however high they are", async () => {
  const observed: (() => void)[] = [];
  vi.stubGlobal(
    "ResizeObserver",
    class {
      constructor(callback: () => void) {
        observed.push(callback);
      }
      observe() {}
      disconnect() {}
    },
  );
  vi.mocked(drawArea).mockImplementation((container) => {
    container.insertAdjacentHTML("beforeend", '<div class="maplibregl-ctrl-bottom-right"></div>');
    return handle;
  });
  let top = 250;
  vi.spyOn(Element.prototype, "getBoundingClientRect").mockImplementation(function (this: Element) {
    return (this.classList.contains("maplibregl-ctrl-bottom-right") ? { top } : { bottom: 300 }) as unknown as DOMRect;
  });
  show();
  await drawn();
  observed.at(-1)!();
  expect(bottom()).toBe("54px");
  top = 220;
  observed.at(-1)!();
  expect(bottom()).toBe("84px");
});
