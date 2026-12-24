import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, expect, test } from "vitest";

import { t } from "../messages";
import MapProblem from "./MapProblem";

afterEach(cleanup);

const way = (osm_way: number | null, length = 0.01) => ({
  geometry: {
    coordinates: [
      [8, 47],
      [8, 47 + length],
    ],
  },
  properties: { osm_way },
});
const hrefs = () => screen.getAllByRole("link").map((a) => a.getAttribute("href"));

test("one way: the way and a note at the line, in a new tab that says so", () => {
  render(<MapProblem ways={[way(42)]} />);
  expect(screen.getByText(t("osm.wrong"))).toBeDefined();
  expect(hrefs()).toEqual(["https://www.openstreetmap.org/way/42", "https://www.openstreetmap.org/note/new#map=17/47.00500/8.00000"]);
  for (const name of [t("osm.see"), t("osm.note")]) {
    const found = screen.getByRole("link", { name: `${name} ${t("osm.newTab")}` });
    expect([found.getAttribute("target"), found.getAttribute("rel")]).toEqual(["_blank", "noopener noreferrer"]);
  }
  expect(screen.queryByText(/longest/)).toBeNull();
});

test("several ways: the longest, and it says so", () => {
  render(<MapProblem ways={[way(1), way(2, 0.1), way(3), way(4)]} />);
  expect(hrefs()[0]).toBe("https://www.openstreetmap.org/way/2");
  expect(screen.getByText("Shows the longest of its 4 parts.")).toBeDefined();
});

test("no way: the note only", () => {
  render(<MapProblem ways={[way(null), way(null)]} />);
  expect(hrefs()).toEqual(["https://www.openstreetmap.org/note/new#map=17/47.00500/8.00000"]);
  expect(screen.queryByText(/longest/)).toBeNull();
});

test("something missing: a note at the point", () => {
  render(<MapProblem at={[-70.2, -33.3]} />);
  expect(screen.getByText(t("osm.missing"))).toBeDefined();
  expect(hrefs()).toEqual(["https://www.openstreetmap.org/note/new#map=14/-33.30000/-70.20000"]);
});
