import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { createMemoryRouter, RouterProvider } from "react-router";
import { afterEach, expect, test } from "vitest";

import { t } from "../messages";
import { Nav } from "./Nav";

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

afterEach(cleanup);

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
  ["/areas", ["Areas"]],
  ["/areas/", ["Areas"]],
  ["/areas/3", ["Areas"]],
  ["/areasx", []],
  ["/next", ["Next"]],
  ["/settings", ["More"]],
  ["/trips", ["More"]],
  ["/trips/5", ["More"]],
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
