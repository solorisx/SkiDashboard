import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { useLayoutEffect } from "react";
import { createBrowserRouter, Link, Outlet, RouterProvider, useLocation } from "react-router";
import { afterEach, expect, test, vi } from "vitest";

import { t } from "../messages";
import { dangerLink, link } from "./ui";
import { remember, Up } from "./up";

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
/** As the browser after a load: `idx` is what React Router finds in the entry. */
function start(path: string, idx = (first += 100)) {
  window.history.replaceState({ idx }, "", path);
  render(<RouterProvider router={createBrowserRouter(routes)} />);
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
