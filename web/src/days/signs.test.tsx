import { cleanup, render } from "@testing-library/react";
import { afterEach, expect, test } from "vitest";

import { gradeOf, type Lift, LiftRow, LiftSign, type Piste, PisteRow, PisteSign } from "./signs";

afterEach(cleanup);

const EUROPE = "Europe/Zurich";
const NORTH_AMERICA = "America/Denver";
const JAPAN = "Asia/Tokyo";

test.each([
  ["novice", "green", "green", "green"],
  ["easy", "blue", "green", "green"],
  ["intermediate", "red", "blue", "red"],
  ["advanced", "black", "black", "black"],
  ["expert", "black", "black", "black"],
  ["extreme", "black", "black", "black"],
  ["freeride", "freeride", "freeride", "freeride"],
  [null, "", "", ""],
  ["connection", "", "", ""],
  ["toString", "", "", ""],
])("%s is %s in Europe, %s in North America, %s in Japan", (grade, ...colours) => {
  expect([EUROPE, NORTH_AMERICA, JAPAN].map((zone) => gradeOf(grade, zone).text)).toEqual(colours);
});

test.each([
  ["Europe/Zurich", "blue"],
  ["America/Vancouver", "green"],
  ["America/Argentina/Salta", "blue"],
  ["America/Buenos_Aires", "blue"],
  ["America/Santiago", "blue"],
  ["America/Punta_Arenas", "blue"],
  ["America/Coyhaique", "blue"],
  ["US/Mountain", "green"],
  ["Canada/Pacific", "green"],
  ["Australia/Sydney", "green"],
  ["Pacific/Auckland", "green"],
  ["Asia/Shanghai", "blue"],
  ["UTC", "blue"],
])("easy in %s is %s", (zone, colour) => {
  expect(gradeOf("easy", zone).text).toBe(colour);
});

const piste = (change: Partial<Piste> = {}): Piste => ({
  piste_ids: [1],
  name: "Run",
  ref: null,
  difficulty: null,
  is_new_ever: false,
  is_new_season: false,
  ...change,
});

const sign = (change: Partial<Piste>, zone = EUROPE) =>
  render(<PisteSign piste={piste(change)} timeZone={zone} />).container.firstElementChild!;

test.each([
  ["novice", EUROPE, "bg-sign-green"],
  ["easy", EUROPE, "bg-sign-blue"],
  ["intermediate", EUROPE, "bg-sign-red"],
  ["advanced", EUROPE, "bg-sign-black"],
  ["intermediate", NORTH_AMERICA, "bg-sign-blue"],
  ["freeride", EUROPE, "bg-neutral-bg"],
  [null, EUROPE, "bg-neutral-bg"],
])("the sign of a %s piste in %s is %s", (difficulty, zone, colour) => {
  const found = sign({ difficulty }, zone);
  expect(found.classList.contains(colour)).toBe(true);
  expect(found.getAttribute("aria-hidden")).toBe("true");
});

test.each([
  ["12", "12"],
  ["12ab", "12ab"],
  ["12abc", ""],
  [null, ""],
])("a piste with the number %s shows '%s'", (ref, shown) => {
  const found = sign({ ref });
  expect(found.textContent).toBe(shown);
  // Without a number to show there is a drawn ski track
  expect(found.querySelector("svg") !== null).toBe(shown === "");
});

test("a row says the colour in words and names a piste by its number", () => {
  const { container } = render(<PisteRow piste={piste({ name: null, ref: "12abc", difficulty: "easy" })} timeZone={EUROPE} />);
  expect(container.textContent).toBe("Piste 12abc blue ");
});

const lift = (type: string | null): Lift => ({ lift_id: 1, name: "Lift", type, recorded: true, is_new_ever: false, is_new_season: false });
const drawing = (type: string | null) =>
  render(<LiftSign lift={lift(type)} />).container.querySelector("path")!.getAttribute("d");

test("every lift type has a drawing, and types of a kind share it", () => {
  const groups = [
    ["gondola", "cable_car", "mixed_lift"],
    ["chair_lift"],
    ["t-bar", "j-bar", "drag_lift"],
    ["platter"],
    ["rope_tow"],
    ["magic_carpet"],
    ["funicular", null, "toString"],
  ];
  const drawings = groups.map((types) => {
    const found = new Set(types.map(drawing));
    expect({ types, drawings: found.size }).toEqual({ types, drawings: 1 });
    return [...found][0];
  });
  expect(new Set(drawings).size).toBe(groups.length);
});

test("a lift row has the sign and the name", () => {
  const { container } = render(<LiftRow lift={lift("chair_lift")} />);
  expect(container.querySelector("[aria-hidden] svg")).not.toBeNull();
  expect(container.textContent).toBe("Lift ");
});
