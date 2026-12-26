import { cleanup, render } from "@testing-library/react";
import { afterEach, expect, test } from "vitest";

import { TICKET } from "../app/Nav";
import { FLAG, Medal, PIN } from "./Medal";
import { LIFTS, TRACK } from "./signs";

const RARITIES = ["bronze", "silver", "gold", "platinum", "legendary"] as const;
const draw = (props: Parameters<typeof Medal>[0]) => render(<Medal {...props} />).container.querySelector("svg")!;

afterEach(cleanup);

test.each([
  ["lifts", LIFTS.cabin],
  ["pistes", TRACK],
  ["network_visited", TICKET],
  ["network_half", TICKET],
  ["visit", FLAG],
  ["region", PIN],
  ["country", PIN],
])("%s has its sign, earned and not, with no disc", (family, path) => {
  for (const share of [undefined, 0.5]) {
    const medal = draw({ family, rarity: "gold", share });
    expect(medal.querySelector("[data-sign]")!.getAttribute("d")).toBe(path);
    expect(medal.querySelector("[data-disc]")).toBeNull();
    expect(medal.getAttribute("aria-hidden")).toBe("true");
    cleanup();
  }
});

test("the signs are told apart", () => {
  expect(new Set([LIFTS.cabin, TRACK, TICKET, FLAG, PIN]).size).toBe(5);
});

test("a family without a sign has a mountain, in the ring as on the medal", () => {
  expect(draw({ family: "new", rarity: "gold", share: 0.5 }).querySelector("[data-sign]")!.getAttribute("d")).toContain("L21 19Z");
  cleanup();
  expect(draw({ rarity: "gold" }).querySelector("path.fill-on-new")).not.toBeNull();
});

test.each(["blue", "red", "black"])("%s: a white track on a disc of the colour with a light rim, on each metal and in a ring", (family) => {
  for (const rarity of RARITIES) {
    for (const share of [undefined, 0.5]) {
      const medal = draw({ family, rarity, share });
      expect(medal.querySelector("[data-disc]")!.getAttribute("class")).toBe(`fill-sign-${family} stroke-on-primary`);
      expect(medal.querySelector("[data-sign]")!.getAttribute("class")).toContain("stroke-on-primary");
      cleanup();
    }
  }
});

test.each(RARITIES)("the sign on %s is dark, white only on legendary", (rarity) => {
  const stroke = draw({ family: "lifts", rarity }).querySelector("[data-sign]")!.getAttribute("class");
  expect(stroke).toContain(rarity === "legendary" ? "stroke-on-primary" : "stroke-on-new");
});

test.each([
  [0, null],
  [0.01, "3 100"],
  [0.5, "50 100"],
  [0.99, "93 100"],
  [1, "100 100"],
])("a ring at %s", (share, filled) => {
  const medal = draw({ family: "lifts", rarity: "gold", share });
  const arc = medal.querySelector("[stroke-dasharray]");
  expect(arc?.getAttribute("stroke-dasharray") ?? null).toBe(filled);
  // No ribbon and no metal before it is earned
  expect(medal.querySelector('[class*="rarity"], .fill-sign-red')).toBeNull();
});

test("what a ring has filled has the colour of ridden", () => {
  const circles = draw({ family: "lifts", rarity: "gold", share: 0.5 }).querySelectorAll("g > circle");
  expect([...circles].map((circle) => circle.getAttribute("class"))).toEqual(["stroke-border", "stroke-ridden"]);
});
