import { expect, test as base } from "../scripts/e2e-fixture";

export { expect };

export const test = base.extend({
  // Without these the same page can differ by one level of colour at rounded edges between two runs
  launchOptions: [
    async ({ launchOptions }, provide) => {
      const steady = ["--disable-partial-raster", "--disable-skia-runtime-opts", "--num-raster-threads=1"];
      await provide({ ...launchOptions, args: [...(launchOptions.args ?? []), ...steady] });
    },
    { scope: "worker" },
  ],
});
