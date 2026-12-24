import { expect, test } from "vitest";

import { noteUrl, placeOf, wayUrl } from "./osm";

const part = (osm_way: number | null | undefined, ...coordinates: number[][]) => ({
  geometry: { coordinates },
  properties: osm_way === undefined ? {} : { osm_way },
});

test("the two addresses", () => {
  expect(wayUrl(123456789)).toBe("https://www.openstreetmap.org/way/123456789");
  expect(noteUrl([8.123456, 46.5], 17)).toBe("https://www.openstreetmap.org/note/new#map=17/46.50000/8.12346");
});

test("west of Greenwich and south of the equator", () => {
  expect(noteUrl([-70.25, -33.355554], 14)).toBe("https://www.openstreetmap.org/note/new#map=14/-33.35555/-70.25000");
  expect(placeOf([part(1, [-70.3, -33.4], [-70.2, -33.3])]).at.map((v) => v.toFixed(3))).toEqual(["-70.250", "-33.350"]);
});

test("the middle is halfway along the line, not its middle point", () => {
  // Points crowd at the start
  const line = part(1, [8, 47], [8, 47.001], [8, 47.002], [8, 47.1]);
  expect(placeOf([line]).at[1]).toBeCloseTo(47.05, 6);
  // A bend: the middle is on the line
  expect(placeOf([part(1, [8, 0], [8.1, 0], [8.1, 0.3])]).at).toEqual([8.1, expect.closeTo(0.1, 6)]);
  // Two equal points
  expect(placeOf([part(1, [8, 47], [8, 47])]).at).toEqual([8, 47]);
});

test("of several ways the longest, in metres rather than degrees", () => {
  // At 60 degrees north a degree of longitude is half as long as one of latitude
  const east = part(11, [8, 60], [8.15, 60]);
  const north = part(12, [8, 60], [8, 60.1]);
  expect(placeOf([east, north])).toMatchObject({ way: 12, parts: 2 });
  expect(placeOf([north, east])).toMatchObject({ way: 12, parts: 2 });
});

test("without a way there is only the place, also in a document from before the way ids", () => {
  for (const none of [null, undefined]) {
    expect(placeOf([part(none, [8, 47], [8, 47.2])])).toEqual({ way: none, at: [8, expect.closeTo(47.1, 6)], parts: 1 });
  }
  // A part with a way wins over a longer one without
  expect(placeOf([part(null, [8, 47], [8, 48]), part(5, [8, 47], [8, 47.1])])).toMatchObject({ way: 5, parts: 2 });
});
