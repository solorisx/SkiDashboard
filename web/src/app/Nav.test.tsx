import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { createMemoryRouter, RouterProvider } from "react-router";
import { afterEach, beforeEach, expect, test, vi } from "vitest";

import { t } from "../messages";
import { Group, Nav } from "./Nav";

function show(path: string) {
  const element = (
    <>
      <Nav />
      <main>
        <h1 tabIndex={-1}>{t("nav.more")}</h1>
      </main>
    </>
  );
  render(<RouterProvider router={createMemoryRouter([{ path: "*", element }], { initialEntries: [path] })} />);
}

// The bar, unless a test asks for the rail: the window of jsdom is 1024 px wide
beforeEach(() => void window992(false));
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

/** A window of the rail's width, or not; `resize` changes it. */
function window992(wide: boolean) {
  const listeners = new Set<() => void>();
  const query = {
    matches: wide,
    addEventListener: (_: string, listener: () => void) => listeners.add(listener),
    removeEventListener: (_: string, listener: () => void) => listeners.delete(listener),
  };
  const asked: string[] = [];
  vi.stubGlobal("matchMedia", (text: string) => (asked.push(text), query));
  const resize = (now: boolean) =>
    act(() => {
      query.matches = now;
      listeners.forEach((listener) => listener());
    });
  return { asked, resize };
}

const current = () => screen.queryAllByRole("link", { current: "page" }).map((link) => link.textContent);

test("has a link to each place, inside a named navigation", () => {
  show("/");
  const links = [...screen.getByRole("navigation", { name: t("nav.title") }).querySelectorAll("a")];
  expect(links.map((link) => [link.textContent, link.getAttribute("href")])).toEqual([
    [t("nav.days"), "/"],
    [t("nav.areas"), "/areas"],
    [t("nav.next"), "/next"],
    [t("nav.passes"), "/passes"],
    [t("nav.more"), "/more"],
  ]);
});

test("starts with the mark, named, outside the links", () => {
  show("/");
  const marks = screen.getAllByRole("img", { name: t("app.name") });
  // One picture per theme; the style sheet hides the other
  expect(marks.map((mark) => mark.getAttribute("src"))).toEqual(["/static/brand/mark.svg", "/static/brand/mark-dark.svg"]);
  expect(marks.some((mark) => mark.closest("a, button, [tabindex]"))).toBe(false);
  const firstTab = screen.getByRole("link", { name: t("nav.days") });
  expect(marks.at(-1)!.compareDocumentPosition(firstTab) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
});

test.each([
  ["/", ["Days"]],
  ["/days/7", ["Days"]],
  ["/season", ["Days"]],
  ["/days/7/", ["Days"]],
  ["/days/7/fix", ["Days"]],
  ["/days/7/fix/", ["Days"]],
  ["/days/7/fixx", []],
  ["/days/7/pistes", ["Days"]],
  ["/areas", ["Areas"]],
  ["/areas/", ["Areas"]],
  ["/areas/3", ["Areas"]],
  ["/areas/badges", ["Areas"]],
  ["/areas/most-ridden", ["Areas"]],
  ["/areasx", []],
  ["/next", ["Next"]],
  ["/settings", ["More"]],
  ["/trips", ["Days"]],
  ["/trips/", ["Days"]],
  ["/trips/5", ["Days"]],
  ["/tripsx", []],
  ["/settings/deleted-days", ["More"]],
  ["/next/", ["Next"]],
  ["/nextx", []],
  ["/passes", ["Passes"]],
  ["/passes/", ["Passes"]],
  ["/passesx", []],
  ["/passes/7", ["Passes"]],
  ["/passes/without", ["Passes"]],
  ["/passes/new", ["Passes"]],
  ["/passes/7/edit", ["Passes"]],
  ["/passes/compare", ["Passes"]],
  ["/passes/next", ["Passes"]],
  ["/settings/strava", ["More"]],
  ["/settings/polar", ["More"]],
  ["/passes/x", []],
  ["/more", ["More"]],
  ["/more/", ["More"]],
  ["/import", ["More"]],
  ["/import/", ["More"]],
  ["/importx", []],
  ["/feedback", ["More"]],
  ["/feedback/", ["More"]],
  ["/feedbackx", []],
  ["/nope", []],
  ["/days", []],
  ["/days/abc", []],
  ["/days/1234567890123456", []],
  ["/more/nope", []],
])("on %s the active place is %o", (path, expected) => {
  show(path);
  expect(current()).toEqual(expected);
});

test("tapping the tab of the shown screen moves the focus to its heading", () => {
  show("/");
  const days = screen.getByRole("link", { name: t("nav.days") });
  days.focus();
  fireEvent.click(days);
  expect(document.activeElement).toBe(screen.getByRole("heading"));
});

test.each(["/more", "/more/"])("tapping More on %s moves the focus to the heading", (path) => {
  show(path);
  const more = screen.getByRole("link", { name: t("nav.more") });
  more.focus();
  fireEvent.click(more);
  expect(document.activeElement).toBe(screen.getByRole("heading"));
});

const names = () => screen.getAllByRole("link").map((link) => link.textContent);

test("the rail has places for the season and the trips after the days, for badges and most ridden after the areas", () => {
  const { asked } = window992(true);
  show("/");
  const rail = [t("nav.days"), t("nav.season"), t("more.trips"), t("nav.areas"), t("badges.title"), t("nav.most"), t("nav.next"), t("nav.passes"), t("nav.more")];
  expect(names()).toEqual(rail);
  expect(screen.getByRole("link", { name: t("nav.season") }).getAttribute("href")).toBe("/season");
  expect(screen.getByRole("link", { name: t("more.trips") }).getAttribute("href")).toBe("/trips");
  expect(screen.getByRole("link", { name: t("badges.title") }).getAttribute("href")).toBe("/areas/badges");
  expect(screen.getByRole("link", { name: t("nav.most") }).getAttribute("href")).toBe("/areas/most-ridden");
  // The same width as the style sheet's
  expect(new Set(asked)).toEqual(new Set(["(min-width: 992px)"]));
});

test.each([
  ["/trips", "Trips"],
  ["/trips/", "Trips"],
  ["/trips/5", "Trips"],
  ["/tripsx", undefined],
  ["/season", "Season"],
  ["/season/", "Season"],
  ["/seasonx", undefined],
  ["/", "Days"],
  ["/days/7", "Days"],
  ["/more", "More"],
  ["/settings", "More"],
  ["/import", "More"],
  ["/areas", "Areas"],
  ["/areas/3", "Areas"],
  ["/areas/badges", "Badges"],
  ["/areas/badges/", "Badges"],
  ["/areas/most-ridden", "Most ridden"],
  ["/areas/most-ridden/", "Most ridden"],
  ["/areas/badgesx", "Areas"],
])("in the rail on %s the active place is %o", (path, expected) => {
  window992(true);
  show(path);
  expect(current()).toEqual(expected ? [expected] : []);
});

test("a resize moves the trips between their place and Days, without a reload", () => {
  const { resize } = window992(false);
  show("/trips/5");
  expect([names().length, current()]).toEqual([5, [t("nav.days")]]);
  resize(true);
  expect([names().length, current()]).toEqual([9, [t("more.trips")]]);
  resize(false);
  expect([names().length, current()]).toEqual([5, [t("nav.days")]]);
});

test("a resize moves the season between its place and Days", () => {
  const { resize } = window992(false);
  show("/season?season=all");
  expect([names().length, current()]).toEqual([5, [t("nav.days")]]);
  resize(true);
  expect([names().length, current()]).toEqual([9, [t("nav.season")]]);
});

test("a resize moves badges and most ridden between their places and Areas", () => {
  const { resize } = window992(false);
  show("/areas/badges");
  expect([names().length, current()]).toEqual([5, [t("nav.areas")]]);
  resize(true);
  expect([names().length, current()]).toEqual([9, [t("badges.title")]]);
  resize(false);
  expect([names().length, current()]).toEqual([5, [t("nav.areas")]]);
});

function group(path: string, linked = false) {
  const element = (
    <>
      <main>
        <Group linked={linked} />
        <h1 tabIndex={-1}>{t("nav.more")}</h1>
      </main>
    </>
  );
  const router = createMemoryRouter([{ path: "*", element }], { initialEntries: [path] });
  render(<RouterProvider router={router} />);
  return router;
}
const places = () =>
  screen.queryAllByRole("link").map((link) => [link.textContent, link.getAttribute("href"), link.getAttribute("aria-current")]);

test.each([
  ["/", "days.title", [["Days", "/", "page"], ["Season", "/season", null], ["Trips", "/trips", null]]],
  ["/season?season=2024-2025", "days.title", [["Days", "/", null], ["Season", "/season?season=2024-2025", "page"], ["Trips", "/trips", null]]],
  ["/trips/", "days.title", [["Days", "/", null], ["Season", "/season", null], ["Trips", "/trips/", "page"]]],
  [
    "/areas?season=this&sort=name",
    "areas.title",
    [["Areas", "/areas?season=this&sort=name", "page"], ["Badges", "/areas/badges?season=this", null], ["Most ridden", "/areas/most-ridden?season=this", null]],
  ],
  [
    "/areas/most-ridden?season=2024-2025",
    "areas.title",
    [["Areas", "/areas?season=2024-2025", null], ["Badges", "/areas/badges?season=2024-2025", null], ["Most ridden", "/areas/most-ridden?season=2024-2025", "page"]],
  ],
] as const)("the row of places on %s", (path, name, expected) => {
  group(path);
  expect(screen.getByRole("navigation", { name: t(name) }).className).toContain("min-[992px]:hidden");
  expect(places()).toEqual(expected);
  // Each with an icon that isn't read
  expect(screen.getAllByRole("link").every((link) => link.querySelector('svg[aria-hidden="true"]'))).toBe(true);
});

test.each(["/more", "/next", "/passes", "/trips/5", "/areas/3", "/days/7", "/import", "/settings", "/nope"])(
  "no row of places on %s",
  (path) => {
    group(path);
    expect(screen.queryByRole("navigation")).toBeNull();
  },
);

test.each([
  ["/season", true],
  ["/trips", true],
  ["/areas/badges", true],
  ["/areas/most-ridden", true],
  ["/", false],
  ["/areas", false],
])("in the place of a link one level up, on %s: %o", (path, drawn) => {
  group(path, true);
  expect(screen.queryByRole("navigation") !== null).toBe(drawn);
});

test("tapping the shown place keeps the query and moves the focus to the heading", () => {
  const router = group("/areas?sort=name");
  const areas = screen.getByRole("link", { name: t("nav.areas") });
  areas.focus();
  fireEvent.click(areas);
  expect(document.activeElement).toBe(screen.getByRole("heading"));
  expect(router.state.location.search).toBe("?sort=name");
});
