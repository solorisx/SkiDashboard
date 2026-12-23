import { expect, test } from "vitest";

import { t } from ".";

test("fills in parameters", () => {
  expect(t("days.season", { season: "2025/26" })).toBe("Season 2025/26");
});
