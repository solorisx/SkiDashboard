import { cleanup, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { afterEach, expect, test } from "vitest";

import { TICKET } from "../app/Nav";
import type { Day } from "../api/days";
import { FLAG, PIN } from "../lines/Medal";
import { LIFTS, TRACK } from "../lines/signs";
import { Medals } from "./Medals";

type Badge = Day["badges"][number];
const area = { id: 3, name: "Fictive Peak" };
const badge = (family: NonNullable<Badge["family"]>, name: string, change: Partial<Badge> = {}): Badge => ({
  name,
  rarity: "gold",
  description: "You did a thing!",
  family,
  step: null,
  area,
  ...change,
});

function row(shown: Badge) {
  render(
    <MemoryRouter>
      <Medals badges={[shown]} />
    </MemoryRouter>,
  );
  return screen.getByRole("listitem");
}
/** The text of each line, and the drawing of the sign. */
const lines = (item: HTMLElement) => [...item.querySelector(":scope > span")!.children].map((line) => line.textContent);
const sign = (item: HTMLElement) => item.querySelector("[data-sign]")?.getAttribute("d");

afterEach(cleanup);

test.each([
  ["lifts", 100, "Every lift", LIFTS.cabin],
  ["lifts", 25, "A quarter of the lifts", LIFTS.cabin],
  ["pistes", 50, "Half of the pistes", TRACK],
  ["pistes", 75, "Three quarters of the pistes", TRACK],
  ["blue", null, "Every blue piste", TRACK],
  ["red", null, "Every red piste", TRACK],
  ["black", null, "Every black piste", TRACK],
  ["visit", null, "First visit", FLAG],
] as const)("%s %s: the sign, the name, the area under it and the metal", (family, step, name, path) => {
  const item = row(badge(family, "A stored name that says nothing", { step }));
  expect(lines(item)).toEqual([name, "Fictive Peak", "Gold"]);
  expect(sign(item)).toBe(path);
  expect(item.querySelector("svg")!.getAttribute("aria-hidden")).toBe("true");
});

test.each([
  ["region", "CH-GR", "Grisons", 50, "Half of the ski areas of Grisons"],
  ["country", "NL", "Netherlands", 100, "Every ski area of the Netherlands"],
  ["country", "US", "United States", 25, "A quarter of the ski areas of the United States"],
] as const)("%s %s: the pin and the name with its place, no second line", (family, code, english, step, name) => {
  const place = { code, name: "local", name_en: english, name_de: "de", name_fr: "fr" };
  const item = row(badge(family, "Stored", { area: null, step, place }));
  expect(lines(item)).toEqual([name, "Gold"]);
  expect(sign(item)).toBe(PIN);
});

test("a badge of a pass has no area: the ticket, and name and sentence as stored", () => {
  const item = row(badge("network_visited", "Example Pass: every area visited", { area: null }));
  expect(lines(item)).toEqual(["Example Pass: every area visited", "You did a thing!", "Gold"]);
  expect(sign(item)).toBe(TICKET);
});

test.each(["lifts", "region"] as const)("a stored answer from before the step and the place, %s: name and sentence as stored", (family) => {
  const place = family === "region" ? { code: "CH-GR", name: "-", name_en: "Grisons", name_de: "-", name_fr: "-" } : null;
  const { step: _, ...old } = badge(family, "Fictive Peak: all lifts", { place });
  expect(lines(row(old))).toEqual(["Fictive Peak: all lifts", "You did a thing!", "Gold"]);
});

test.each([undefined, null, "something_new", "constructor"])("family %s: the mountain and the text as stored", (family) => {
  const item = row(badge(family as NonNullable<Badge["family"]>, "Fictive Badge"));
  expect(lines(item)).toEqual(["Fictive Badge", "You did a thing!", "Gold"]);
  expect(sign(item)).toBeUndefined();
  expect(item.querySelector("svg path.fill-on-new")).not.toBeNull();
});

test("an area without a name is not called by its number", () => {
  const item = row(badge("lifts", "Stored", { step: 100, area: { id: 8, name: "Unnamed area 123456" } }));
  expect(lines(item)).toEqual(["Every lift", "Unnamed area", "Gold"]);
});
