import { expect, test } from "vitest";

import { lineDaysQuery } from "./days";

// A lift and a piste can have the same id: without `kind` in the key one would show the other's days
test("the days of a lift and of a piste with the same id are kept apart", () => {
  expect(lineDaysQuery("lift", 5).queryKey).not.toEqual(lineDaysQuery("piste", 5).queryKey);
});
