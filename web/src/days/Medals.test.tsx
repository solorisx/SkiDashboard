import { cleanup, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { afterEach, expect, test } from "vitest";

import { TICKET } from "../app/Nav";
import type { Day } from "../api/days";
import { FLAG } from "../lines/Medal";
import { LIFTS, TRACK } from "../lines/signs";
import { Medals } from "./Medals";

type Badge = Day["badges"][number];
const area = { id: 3, name: "Fictive Peak" };
const badge = (family: NonNullable<Badge["family"]>, name: string, change: Partial<Badge> = {}): Badge => ({
  name,
  rarity: "gold",
  description: "You did a thing!",
  family,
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
  ["lifts", "Fictive Peak: all lifts", "Every lift", LIFTS.cabin],
  ["lifts", "Fictive Peak: 25% of the lifts", "A quarter of the lifts", LIFTS.cabin],
  ["pistes", "Fictive Peak: 50% of the pistes", "Half of the pistes", TRACK],
  ["pistes", "Fictive Peak: 75% of the pistes", "Three quarters of the pistes", TRACK],
  ["pistes", "Fictive: Peak: all pistes", "Every piste", TRACK],
  ["blue", "Fictive Peak: every blue piste", "Every blue piste", TRACK],
  ["red", "Fictive Peak: every red piste", "Every red piste", TRACK],
  ["black", "Fictive Peak: every black piste", "Every black piste", TRACK],
  ["visit", "Stored name of a visit", "First visit", FLAG],
] as const)("%s (%s): the sign, the name, the area under it and the metal", (family, stored, name, path) => {
  const item = row(badge(family, stored));
  expect(lines(item)).toEqual([name, "Fictive Peak", "Gold"]);
  expect(sign(item)).toBe(path);
  expect(item.querySelector("svg")!.getAttribute("aria-hidden")).toBe("true");
});

test("a badge of a pass has no area: the ticket, and name and sentence as stored", () => {
  const item = row(badge("network_visited", "Example Pass: every area visited", { area: null }));
  expect(lines(item)).toEqual(["Example Pass: every area visited", "You did a thing!", "Gold"]);
  expect(sign(item)).toBe(TICKET);
});

test("lifts whose stored name doesn't tell the step keep it and the sentence", () => {
  const item = row(badge("lifts", "An unforeseen name"));
  expect(lines(item)).toEqual(["An unforeseen name", "You did a thing!", "Gold"]);
});

test.each([undefined, null, "something_new", "constructor"])("family %s: the mountain and the text as stored", (family) => {
  const item = row(badge(family as NonNullable<Badge["family"]>, "Fictive Badge"));
  expect(lines(item)).toEqual(["Fictive Badge", "You did a thing!", "Gold"]);
  expect(sign(item)).toBeUndefined();
  expect(item.querySelector("svg path.fill-on-new")).not.toBeNull();
});

test("an area without a name is not called by its number", () => {
  const item = row(badge("lifts", "Unnamed area 123456: all lifts", { area: { id: 8, name: "Unnamed area 123456" } }));
  expect(lines(item)).toEqual(["Every lift", "Unnamed area", "Gold"]);
});
