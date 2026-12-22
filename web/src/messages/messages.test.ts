import { expect, test } from "vitest";

import { t } from ".";

test("fills in parameters", () => {
  expect(t("home.signedInAs", { name: "Lea" })).toBe("Signed in as Lea");
});
