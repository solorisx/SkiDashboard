import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, expect, test } from "vitest";

import type { Day } from "../api/days";
import { t } from "../messages";
import { AreaProgress } from "./AreaProgress";

afterEach(cleanup);

function show(area_lifts: Day["area_lifts"], area: Day["area"] = { id: 3, name: "Fictive Peak" }) {
  return render(<AreaProgress day={{ area, area_lifts } as Day} />).container;
}

const boxes = (container: HTMLElement) => {
  const count = (kind: string) => container.querySelectorAll(`[data-box=${kind}]`).length;
  return [count("ridden"), count("new"), count("left")];
};
const columns = (container: HTMLElement) =>
  container.querySelector("[data-box]")!.parentElement!.style.gridTemplateColumns;

test.each([
  [5, 5],
  [15, 15],
  [16, 16],
  [60, 20],
  [61, 21],
  [200, 29],
])("%i lifts, none ridden: a box each, %i in a row", (total, perRow) => {
  const container = show({ ridden: 0, total, new: 0 });
  expect(boxes(container)).toEqual([0, 0, total]);
  expect(columns(container)).toBe(`repeat(${perRow}, minmax(0px, 1fr))`);
});

test("boxes of lifts ridden before, new on this day and left", () => {
  const container = show({ ridden: 9, total: 15, new: 2 });
  expect(boxes(container)).toEqual([7, 2, 6]);
  expect(screen.getByText("9 of 15 lifts ridden, 2 new on this day")).toBeDefined();
  expect(screen.getByRole("link", { name: "See the 6 you have left" }).getAttribute("href")).toBe("/activities/skiarea/3/");
});

test("nothing new: the sentence says only what was ridden", () => {
  show({ ridden: 14, total: 15, new: 0 });
  expect(screen.getByText("14 of 15 lifts ridden")).toBeDefined();
  expect(screen.getByRole("link", { name: "See the one you have left" })).toBeDefined();
});

test("all ridden", () => {
  const container = show({ ridden: 1, total: 1, new: 1 });
  expect(boxes(container)).toEqual([0, 1, 0]);
  expect(screen.getByText("1 of 1 lift ridden, 1 new on this day")).toBeDefined();
  expect(screen.getByRole("link", { name: t("area.see") })).toBeDefined();
});

test.each([
  [0, ["50%"]],
  [50, ["25%", "25%"]],
])("more than 200 lifts, %i new: a bar", (fresh, widths) => {
  const container = show({ ridden: 102, total: 204, new: fresh ? 51 : 0 });
  expect(container.querySelector("[data-box]")).toBeNull();
  expect([...container.querySelectorAll<HTMLElement>("[aria-hidden] > span")].map((part) => part.style.width)).toEqual(widths);
});

test("201 lifts are a bar", () => {
  expect(show({ ridden: 3, total: 201, new: 1 }).querySelector("[data-box]")).toBeNull();
  expect(screen.getByText("3 of 201 lifts ridden, 1 new on this day")).toBeDefined();
});

test("without the area's lifts there is only the link", () => {
  const container = show(null);
  expect(container.textContent).toBe(t("day.whatsLeft", { area: "Fictive Peak" }));
  expect(screen.getByRole("link").getAttribute("href")).toBe("/activities/skiarea/3/");
});

test("without an area there is nothing", () => {
  expect(show(null, null).textContent).toBe("");
});
