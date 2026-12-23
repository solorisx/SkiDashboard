import { expect, test } from "vitest";

import { newText } from "./newText";

test("names what was new, or nothing", () => {
  expect(newText({ pistes: 3, lifts: 1 })).toBe("3 new pistes, 1 new lift");
  expect(newText({ pistes: 0, lifts: 2 })).toBe("2 new lifts");
  expect(newText({ pistes: 1, lifts: 0 })).toBe("1 new piste");
  expect(newText({ pistes: 0, lifts: 0 })).toBe("");
});
