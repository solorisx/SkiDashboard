import { expect, test } from "../scripts/e2e-fixture";

// `ready`: text that only this screen shows
const SCREENS = [
  { name: "home", path: "/app/", ready: "Signed in as Demo Skier" },
  { name: "not-found", path: "/app/nope", ready: "This page doesn't exist." },
];
for (const theme of ["light", "dark"] as const) {
  test.describe(theme, () => {
    test.use({ theme });
    for (const { name, path, ready } of SCREENS) {
      if (!ready) throw new Error(`${name}: ready must not be empty`);
      test(name, async ({ page, checkScreen }, info) => {
        if (name === "not-found" && theme === "light" && info.project.name === "phone" && info.retry === 0) throw new Error("demo");
        await page.goto(path);
        await expect(page.getByRole("main")).toContainText(ready);
        await checkScreen(name);
      });
    }
  });
}
