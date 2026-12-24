import { QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";

import { navigation } from "../api/client";
import { createQueryClient } from "../app/queryClient";
import { t } from "../messages";
import { MapFoot, type Problem } from "./MapProblem";

afterEach(() => {
  cleanup();
  vi.doUnmock("../map/osm");
  vi.resetModules();
});

const way = (osm_way: number | null, length = 0.01) => ({
  geometry: {
    coordinates: [
      [8, 47],
      [8, 47 + length],
    ],
  },
  properties: { osm_way },
});
const breakModule = () =>
  vi.doMock("../map/osm", () => {
    throw new Error("offline");
  });
const hrefs = () => screen.queryAllByRole("link").map((a) => a.getAttribute("href"));
const show = (problem: Problem) => {
  const client = createQueryClient();
  const foot = () => (
    <QueryClientProvider client={client}>
      <MapFoot problem={problem} />
    </QueryClientProvider>
  );
  return { ...render(foot()), foot };
};
const loaded = () => vi.waitFor(() => expect(hrefs()).not.toEqual([]));

test("one way: the way and a note at the line, in a new tab that says so", async () => {
  show({ ways: [way(42)] });
  // The words and the credits are there before the addresses are
  expect(screen.getByText(t("osm.wrong"))).toBeDefined();
  expect(screen.getByText(t("day.osm"))).toBeDefined();
  await loaded();
  expect(hrefs()).toEqual(["https://www.openstreetmap.org/way/42", "https://www.openstreetmap.org/note/new#map=17/47.00500/8.00000"]);
  for (const name of [t("osm.see"), t("osm.note")]) {
    const found = screen.getByRole("link", { name: `${name} ${t("osm.newTab")}` });
    expect([found.getAttribute("target"), found.getAttribute("rel")]).toEqual(["_blank", "noopener noreferrer"]);
  }
  expect(screen.queryByText(/longest/)).toBeNull();
  expect(screen.queryByRole("button")).toBeNull();
});

test("several ways: the longest, and it says so", async () => {
  show({ ways: [way(1), way(2, 0.1), way(3), way(4)] });
  expect(screen.getByText("Shows the longest of its 4 parts.")).toBeDefined();
  await loaded();
  expect(hrefs()[0]).toBe("https://www.openstreetmap.org/way/2");
});

test("no way: the note only", async () => {
  show({ ways: [way(null), way(null)] });
  await loaded();
  expect(hrefs()).toEqual(["https://www.openstreetmap.org/note/new#map=17/47.00500/8.00000"]);
  expect(screen.queryByText(/longest/)).toBeNull();
  expect(screen.queryByText(t("osm.see"))).toBeNull();
});

test("something missing: a note at the point", async () => {
  show({ at: [-70.2, -33.3] });
  expect(screen.getByText(t("osm.missing"))).toBeDefined();
  await loaded();
  expect(hrefs()).toEqual(["https://www.openstreetmap.org/note/new#map=14/-33.30000/-70.20000"]);
});

test("a module that doesn't load: the words stay, and both a button and a later visit try again", async () => {
  for (const again of ["button", "visit"]) {
    breakModule();
    const { unmount, rerender, foot } = show({ ways: [way(42)] });
    const button = await screen.findByRole("button", { name: t("osm.retry") });
    expect(screen.getByText(t("day.osm"))).toBeDefined();
    expect(hrefs()).toEqual([]);
    vi.doUnmock("../map/osm");
    vi.resetModules();
    if (again === "button") fireEvent.click(button);
    else {
      rerender(<p />);
      rerender(foot());
    }
    await loaded();
    expect(screen.queryByRole("button")).toBeNull();
    unmount();
    vi.resetModules();
  }
});

test("a button press that fails again reloads the page once the server answers", async () => {
  breakModule();
  const assign = vi.spyOn(navigation, "assign").mockImplementation(() => {});
  vi.stubGlobal("fetch", async () => Response.json({}));
  show({ at: [8, 47] });
  fireEvent.click(await screen.findByRole("button", { name: t("osm.retry") }));
  await vi.waitFor(() => expect(assign).toHaveBeenCalled());
  vi.unstubAllGlobals();
  assign.mockRestore();
});

test("the retry button stays while it tries, so that the focus is not lost", async () => {
  breakModule();
  show({ ways: [way(42)] });
  const button = await screen.findByRole("button", { name: t("osm.retry") });
  button.focus();
  fireEvent.click(button);
  expect(document.activeElement).toBe(button);
  // Past the failed try
  await new Promise((resolve) => setTimeout(resolve, 50));
  expect(screen.getByRole("button", { name: t("osm.retry") })).toBe(button);
  expect(document.activeElement).toBe(button);
});
