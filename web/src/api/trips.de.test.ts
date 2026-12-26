import { expect, test, vi } from "vitest";

import { tripName } from "./trips";

vi.mock("../messages/en/app", async (original) => {
  const { app } = await original<typeof import("../messages/en/app")>();
  const german = { "list.and": "{first} und {second}", "trips.unnamed": "Skiferien", "trips.andMore": "{first}, {second} und {count} weitere" };
  return { app: { ...app, ...german } };
});

test.each([
  [0, "Skiferien"],
  [1, "Area 1"],
  [2, "Area 1 und Area 2"],
  [3, "Area 1, Area 2 und 1 weitere"],
  [5, "Area 1, Area 2 und 3 weitere"],
])("a trip to %i areas", (count, name) => {
  const areas = Array.from({ length: count }, (_, i) => ({ id: i + 1, name: `Area ${i + 1}` }));
  expect(tripName({ name: null, areas })).toBe(name);
});
