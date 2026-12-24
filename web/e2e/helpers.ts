import { mkdir, writeFile } from "node:fs/promises";

import type { Page } from "@playwright/test";

import { expect, test as base } from "../scripts/e2e-fixture";

export { expect };

const HIDDEN_MAP = ".maplibregl-canvas { visibility: hidden !important; }";

/**
 * A picture of a page with a drawn map. Its canvas can be empty for a moment after a change of size, such as the one for
 * a picture of the whole page. So the picture must differ from one with the canvas hidden, and be the same twice.
 */
async function mapPicture(shoot: Page["screenshot"], { path, ...options }: NonNullable<Parameters<Page["screenshot"]>[0]>) {
  const empty = await shoot({ ...options, style: HIDDEN_MAP });
  let picture = await shoot(options);
  await expect
    .poll(async () => {
      const last = picture;
      picture = await shoot(options);
      return picture.equals(last) && !picture.equals(empty);
    })
    .toBe(true);
  if (path) {
    await mkdir("e2e-results/screens", { recursive: true });
    await writeFile(path, picture);
  }
  return picture;
}

export const test = base.extend({
  // Without these the same page can differ by one level of colour at rounded edges between two runs
  launchOptions: [
    async ({ launchOptions }, provide) => {
      const steady = ["--disable-partial-raster", "--disable-skia-runtime-opts", "--num-raster-threads=1"];
      await provide({ ...launchOptions, args: [...(launchOptions.args ?? []), ...steady] });
    },
    { scope: "worker" },
  ],
  checkScreen: async ({ page, checkScreen }, provide) => {
    await provide(async (name) => {
      const shoot = page.screenshot.bind(page);
      page.screenshot = async (options = {}) =>
        (await page.locator("[data-ready] canvas").count()) ? mapPicture(shoot, options) : shoot(options);
      try {
        await checkScreen(name);
      } finally {
        page.screenshot = shoot;
      }
    });
  },
});
