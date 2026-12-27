import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { useLayoutEffect } from "react";
import { createBrowserRouter, Link, Outlet, RouterProvider, useLocation } from "react-router";
import { afterEach, expect, test, vi } from "vitest";

import { t } from "../messages";
import { routes as appRoutes } from "./routes";
import { dangerLink, link } from "./ui";
import { parentOf, remember, Up } from "./up";

const [LIST, AREA, OPEN, CHOOSE, FILTER] = ["list", "area", "to area", "choose", "filter"];

/** As App does it. */
function Shell() {
  const location = useLocation();
  useLayoutEffect(() => remember(location.pathname), [location]);
  return <Outlet />;
}

const routes = [
  {
    element: <Shell />,
    children: [
      {
        path: "/areas",
        element: (
          <>
            <h1>{LIST}</h1>
            <Link to="/areas/3">{OPEN}</Link>
            <Link to="/areas?season=all" replace>
              {CHOOSE}
            </Link>
          </>
        ),
      },
      {
        path: "/other",
        element: <Link to="/areas/3">{OPEN}</Link>,
      },
      {
        path: "/areas/:id",
        element: (
          <>
            <h1>{AREA}</h1>
            <Up to="/areas" label={t("areas.title")} map />
            <Link to="/areas/3?kind=lifts" replace>
              {FILTER}
            </Link>
          </>
        ),
      },
    ],
  },
];

// The module keeps what it has seen: every test has a range of the history of its own
let first = 0;
let router: ReturnType<typeof createBrowserRouter>;
/** As the browser after a load: `idx` is what React Router finds in the entry. */
function start(path: string, idx = (first += 100)) {
  window.history.replaceState({ idx }, "", path);
  router = createBrowserRouter(routes);
  render(<RouterProvider router={router} />);
  return idx;
}
afterEach(cleanup);

const idx = () => window.history.state.idx as number;
const address = () => window.location.pathname + window.location.search;
const up = () => screen.getByRole("link", { name: t("areas.title") });
const tap = async (name: string) => fireEvent.click(await screen.findByRole("link", { name }));
const at = (path: string, entry: number) => vi.waitFor(() => expect([address(), idx()]).toEqual([path, entry]));

test("the entry before is the parent, also with a query: a tap goes back to it", async () => {
  const begin = start("/areas");
  await tap(CHOOSE);
  await at("/areas?season=all", begin);
  await tap(OPEN);
  await at("/areas/3", begin + 1);
  // A choice on the page replaces its entry: the parent is still the one before
  await tap(FILTER);
  await at("/areas/3?kind=lifts", begin + 1);
  expect(up().getAttribute("href")).toBe("/areas");
  fireEvent.click(up());
  await at("/areas?season=all", begin);
});

test("two taps before the history has moved go back one step", async () => {
  const begin = start("/other");
  await tap(OPEN);
  await at("/areas/3", begin + 1);
  await tap(t("areas.title"));
  await at("/areas", begin + 2);
  await tap(OPEN);
  await at("/areas/3", begin + 3);
  const back = up();
  // Counted at the history: jsdom, unlike a browser, lands on the same entry however often it is asked at once
  const go = vi.spyOn(window.history, "go");
  fireEvent.click(back);
  fireEvent.click(back);
  await at("/areas", begin + 2);
  expect(go.mock.calls).toEqual([[-1]]);
  go.mockRestore();
});

test("after another page, a tap opens the parent", async () => {
  const begin = start("/other");
  await tap(OPEN);
  await at("/areas/3", begin + 1);
  fireEvent.click(up());
  await at("/areas", begin + 2);
  expect(screen.getByRole("heading").textContent).toBe(LIST);
});

test.each([
  ["a direct link or a new tab", 0],
  ["a reload, where nothing before is known", 5],
])("%s: a normal link", async (_, entry) => {
  const begin = start("/areas/3", (first += 100) + entry);
  fireEvent.click(up());
  await at("/areas", begin + 1);
  expect(screen.getByRole("heading").textContent).toBe(LIST);
});

test.each([{ ctrlKey: true }, { metaKey: true }, { shiftKey: true }, { altKey: true }, { button: 1 }])(
  "a modified click %o is left to the browser",
  async (how) => {
    const begin = start("/areas");
    await tap(OPEN);
    await at("/areas/3", begin + 1);
    let left: boolean | undefined;
    const look = (event: Event) => {
      left = !event.defaultPrevented;
      // jsdom can't open a new tab
      event.preventDefault();
    };
    window.addEventListener("click", look);
    fireEvent.click(up(), how);
    window.removeEventListener("click", look);
    expect(left).toBe(true);
    await new Promise((done) => setTimeout(done, 50));
    expect(idx()).toBe(begin + 1);
  },
);

test("a danger link has one colour class", () => {
  expect(dangerLink.split(" ")).toContain("text-danger-text");
  expect(dangerLink.split(" ")).not.toContain("text-link");
  expect(link.split(" ")).not.toContain("text-danger-text");
});

test("a page left by Back and another in its place: up doesn't go by what was there", async () => {
  const begin = start("/other");
  await act(() => router.navigate("/areas"));
  await at("/areas", begin + 1);
  await act(() => router.navigate(-1));
  await at("/other", begin);
  await act(() => router.navigate("/other?again"));
  await at("/other?again", begin + 1);
  await act(() => router.navigate("/areas/3"));
  await at("/areas/3", begin + 2);
  fireEvent.click(up());
  await at("/areas", begin + 3);
  expect(screen.getByRole("heading").textContent).toBe(LIST);
});

test.each([
  ["/season", "/", "days.title"],
  ["/areas/most-ridden", "/areas", "areas.title"],
  ["/areas/badges", "/areas", "areas.title"],
  ["/areas/3", "/areas", "areas.title"],
  ["/areas/3/lifts/4", "/areas/3", "area.title"],
  ["/areas/3/pistes/4/", "/areas/3", "area.title"],
  ["/passes/7", "/passes", "passes.title"],
  ["/passes/new", "/passes", "passes.title"],
  ["/passes/without", "/passes", "passes.title"],
  ["/passes/compare", "/passes", "passes.title"],
  ["/passes/next", "/passes", "passes.title"],
  ["/passes/7/edit", "/passes/7", "pass.yours"],
  ["/trips/5", "/trips", "trips.title"],
  ["/trips", "/more", "nav.more"],
  ["/import", "/more", "nav.more"],
  ["/settings", "/more", "nav.more"],
  ["/feedback/", "/more", "nav.more"],
  ["/settings/strava", "/settings", "more.settings"],
  ["/settings/deleted-days", "/settings", "more.settings"],
] as const)("the parent of %s is %s", (path, to, label) => {
  expect(parentOf(path)).toMatchObject({ to, label: t(label) });
});

test("season, trips, badges and most ridden have a link for the bar alone: the rail has a place for each", () => {
  for (const path of ["/season", "/trips", "/areas/badges", "/areas/most-ridden"]) expect(parentOf(path)?.bar).toBe(true);
  for (const path of ["/trips/5", "/import", "/settings", "/feedback", "/areas/3"]) expect(parentOf(path)?.bar).toBeFalsy();
});

// The five places have none; the pages of a day draw their own link; "*" is the unknown address
const PLACES = ["/", "/areas", "/next", "/passes", "/more"];
const OWN = ["days/:id", "days/:id/fix", "days/:id/pistes", "*"];

test("every route is one of the five places, in the table, or a named exception", () => {
  const paths = appRoutes[0]!.children!.map((route) => route.path ?? "");
  const undecided = paths.filter((path) => {
    const sample = `/${path.replace(/:\w+/g, "1")}`;
    const decisions = [PLACES.includes(sample), !!parentOf(sample), OWN.includes(path)];
    return decisions.filter(Boolean).length !== 1;
  });
  expect(undecided).toEqual([]);
});
