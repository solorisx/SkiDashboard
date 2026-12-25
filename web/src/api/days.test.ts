import { QueryClient } from "@tanstack/react-query";
import { expect, test } from "vitest";

import { lineDaysQuery, seasonsQuery } from "./days";

// A lift and a piste can have the same id: without `kind` in the key one would show the other's days
test("the days of a lift and of a piste with the same id are kept apart", () => {
  expect(lineDaysQuery("lift", 5).queryKey).not.toEqual(lineDaysQuery("piste", 5).queryKey);
});

// Without the season in the key one period would show the other's days
test("the days of a line are kept apart for all time and each season", () => {
  const keys = ["", "2024-2025", "2025-2026"].map((season) => JSON.stringify(lineDaysQuery("lift", 5, season).queryKey));
  expect(new Set(keys).size).toBe(3);
});

// A new or deleted day can change which seasons have one
test("whatever reads the days again reads the seasons again", async () => {
  const client = new QueryClient();
  client.setQueryData(seasonsQuery.queryKey, { seasons: [] });
  await client.invalidateQueries({ queryKey: ["days"] });
  expect(client.getQueryState(seasonsQuery.queryKey)?.isInvalidated).toBe(true);
});
