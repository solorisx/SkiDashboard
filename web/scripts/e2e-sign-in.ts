import { expect, test } from "@playwright/test";
import { STATE } from "./e2e-fixture";

test("sign in through the form", async ({ page, context, baseURL }) => {
  await context.route((url) => url.origin !== baseURL, (route) => route.abort());
  await page.goto("/accounts/login/?next=/app/");
  await page.locator('input[name="login"]').fill("demo@slopelog.invalid");
  // Playwright's error would print the typed value
  await page
    .locator('input[name="password"]')
    .fill(process.env.DEMO_PASSWORD!)
    .catch(() => {
      throw new Error("could not fill in the password");
    });
  await page.locator('input[name="password"]').press("Enter");
  await expect(page).toHaveURL(/\/app\/$/);
  await context.storageState({ path: STATE });
});
