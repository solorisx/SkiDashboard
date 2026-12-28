import { cleanup, render } from "@testing-library/react";
import { afterEach, expect, test } from "vitest";

import type { Day } from "../api/days";
import { beside, gradeOf, type Lift, LiftSign, type Piste, pisteName, PisteSign, schemeAt, schemeOf, signElement } from "../lines/signs";
import { LiftRow, NewList, PisteRow } from "./signs";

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
  expect([EUROPE, NORTH_AMERICA, JAPAN].map((zone) => gradeOf(grade, schemeOf(zone)).text)).toEqual(colours);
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
  ["Asia/Seoul", "green"],
  ["Asia/Shanghai", "green"],
  ["Asia/Urumqi", "green"],
  ["Asia/Kolkata", "blue"],
  ["UTC", "blue"],
])("easy in %s is %s", (zone, colour) => {
  expect(gradeOf("easy", schemeOf(zone)).text).toBe(colour);
});

test.each([
  ["Europe/Zurich", 8.5, 47.4],
  ["Europe/Oslo", 10.7, 59.9],
  ["America/Denver", -105, 39.7],
  ["America/Santiago", -70.3, -33.3],
  ["Asia/Tokyo", 141.35, 43.06], // Sapporo
  ["Pacific/Auckland", 168.7, -45], // Queenstown
  ["Asia/Almaty", 77, 43.2],
])("a place in %s has the grades of the zone", (zone, lon, lat) => {
  expect(schemeAt(lon, lat)).toBe(schemeOf(zone));
});

test.each([
  [138, 36.7, "eastAsia"], // Japan
  [128.7, 37.6, "eastAsia"], // Korea
  [87.1, 43.9, "eastAsia"], // Urumqi
  [86.9, 28, "europe"], // Himalaya
  [149, -36.4, "northAmerica"], // Australia
  [-71.3, 46.9, "northAmerica"], // Quebec
])("grades at %f %f are %s", (lon, lat, scheme) => {
  expect(schemeAt(lon, lat)).toBe(scheme);
});

const piste = (change: Partial<Piste> = {}): Piste => ({
  piste_ids: [1],
  name: "Run",
  ref: null,
  difficulty: null,
  is_new_ever: false,
  is_new_season: false,
  listed: true,
  ...change,
});

const sign = (change: Partial<Piste>, zone = EUROPE) =>
  render(<PisteSign piste={piste(change)} scheme={schemeOf(zone)} />).container.firstElementChild!;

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

test.each(["Asia/Seoul", "Asia/Shanghai"])("in %s only easy differs from Europe", (zone) => {
  expect(gradeOf("intermediate", schemeOf(zone)).text).toBe("red");
});

test.each([
  ["7", "7", "text-xs", "text-sm"],
  ["12", "12", "text-xs", "text-sm"],
  ["10A", "10A", "text-[0.625rem]", "text-xs"],
  ["1234", "", "text-xs", "text-sm"],
  ["A-12", "", "text-xs", "text-sm"],
  [null, "", "text-xs", "text-sm"],
])("a piste with the number %s shows '%s' on its sign", (ref, shown, small, large) => {
  for (const [size, text] of [
    ["sm", small],
    ["md", large],
  ] as const) {
    const { container } = render(<PisteSign piste={piste({ ref })} scheme={schemeOf(EUROPE)} size={size} />);
    const found = container.firstElementChild!;
    expect(found.textContent).toBe(shown);
    // Without a number on it there is a drawn ski track
    expect(found.querySelector("svg") !== null).toBe(shown === "");
    expect(found.classList.contains("whitespace-nowrap")).toBe(true);
    expect(found.classList.contains(text)).toBe(true);
    cleanup();
  }
});

test.each([
  ["Run", "A-12", "Run blue · Piste A-12 "],
  ["Run", "10A", "10ARun blue "],
  [null, "1234", "Piste 1234 blue "],
])("a row of the piste %s with number %s keeps the number readable", (name, ref, shown) => {
  const { container } = render(<PisteRow piste={piste({ name, ref, difficulty: "easy" })} timeZone={EUROPE} />);
  expect(container.textContent).toBe(shown);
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

test("the signs of the new list are in the colours of the day's zone", () => {
  const ride = piste({ difficulty: "easy", is_new_ever: true });
  const day = { time_zone: NORTH_AMERICA, new: { lifts: 0, pistes: 1 }, runs: [{ started_at: "", lifts: [], pistes: [ride] }] };
  const { container } = render(<NewList day={day as unknown as Day} />);
  expect(container.querySelector("li [aria-hidden]")?.classList.contains("bg-sign-green")).toBe(true);
});

test.each([
  ["a numbered piste", piste({ ref: "7", difficulty: "easy" }), "bg-sign-green", "7", 0],
  ["a piste without number or grade", piste(), "bg-neutral-bg", "", 1],
  ["a lift", lift("chair_lift"), "bg-bg-card", "", 1],
])("the sign of %s on the map", (_, ride, colour, text, drawings) => {
  const element = signElement(ride, NORTH_AMERICA);
  expect(element.getAttribute("aria-hidden")).toBe("true");
  expect(element.classList.contains("pointer-events-none")).toBe(true);
  expect(element.classList.contains(colour)).toBe(true);
  expect(element.textContent).toBe(text);
  expect(element.querySelectorAll("svg path[d]")).toHaveLength(drawings);
});

test.each([
  ["from", "Piste from Sonnbahn"],
  ["to", "Piste to Sonnbahn"],
  ["near", "Piste near Sonnbahn"],
] as const)("a piste without name and number is called after its lift: %s", (kind, text) => {
  expect(pisteName({ name: null, ref: null, place: { kind, lift: "Sonnbahn" } })).toBe(text);
});

test("without a lift, and in an answer stored before there were any, it is unnamed; a name or number goes first", () => {
  const place = { kind: "from", lift: "Sonnbahn" } as const;
  expect([{ name: null, ref: null }, { name: null, ref: null, place: null }].map(pisteName)).toEqual(["Unnamed piste", "Unnamed piste"]);
  expect(pisteName({ name: "Egg", ref: null, place })).toBe("Egg");
  expect(pisteName({ name: null, ref: "4", place })).toBe("Piste 4");
});

test("the length stands beside the colour only without name and number, and not where it would read as zero", () => {
  expect(beside("red", { name: null, ref: null, length: 2100 })).toBe("red · 2.1 km long");
  expect(beside("", { name: null, ref: null, length: 130 })).toBe("0.1 km long");
  for (const other of [{ name: "Egg", ref: null, length: 2100 }, { name: null, ref: "4", length: 2100 }, { name: null, ref: null, length: 30 }, { name: null, ref: null }]) {
    expect(beside("red", other)).toBe("red");
  }
});
