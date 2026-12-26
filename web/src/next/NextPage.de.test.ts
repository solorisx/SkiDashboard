import { expect, test, vi } from "vitest";

import type { Next } from "../api/areas";
import { mistakes } from "../messages/check";
import { reasonOf } from "./NextPage";
import type { Ranked } from "./rank";

const german = vi.hoisted(() => ({
  "next.most.pass.one": "Das einzige Gebiet auf deinem Pass {pass}, in dem noch etwas offen ist.",
  "next.most.pass.other": "Von {count} Gebieten auf deinem Pass {pass} ist hier am meisten offen.",
  "next.most.ownPass.one": "Das einzige Gebiet auf deinem Pass, in dem noch etwas offen ist.",
  "next.most.ownPass.other": "Von {count} Gebieten auf deinem Pass ist hier am meisten offen.",
  "next.most.passes.one": "Das einzige Gebiet auf deinen Pässen, in dem noch etwas offen ist.",
  "next.most.passes.other": "Von {count} Gebieten auf deinen Pässen ist hier am meisten offen.",
  "next.most.known.one": "Das einzige Gebiet, das du kennst und in dem noch etwas offen ist.",
  "next.most.known.other": "Von {count} Gebieten, die du kennst, ist hier am meisten offen.",
}));
vi.mock("../messages/en/app", async (original) => {
  const { app } = await original<typeof import("../messages/en/app")>();
  return { app: { ...app, ...german } };
});

const area = (name: string): Ranked => ({
  id: 1,
  name,
  lifts: { ridden: 0, total: 3 },
  pistes: { ridden: 0, total: 0 },
  last_visit: null,
  passes: [{ name: "Alpina", max_days: null }],
  left: 3,
  liftsLeft: 3,
  pistesLeft: 0,
});

/** The reason with `count` areas in the ranking; the first is called `name`. */
function reason(count: number, on_pass: boolean, several = false, name = "Sampletal") {
  const data: Next = { on_pass, areas: [], upcoming: null, unmapped: 0 };
  // With none there is no card and no sentence asked for; the form is still that of the count
  const ranked = { 0: area(name), length: count } as unknown as Ranked[];
  return reasonOf(ranked, "most", data, several, "");
}

test("the made-up catalogue could be a real one", async () => {
  const { app } = await vi.importActual<typeof import("../messages/en/app")>("../messages/en/app");
  expect(mistakes(app, german, "de")).toEqual([]);
});

test.each([0, 1, 3])("%i areas with something left", (count) => {
  const form = count === 1 ? "one" : "other";
  const said = (key: string) => german[`${key}.${form}` as keyof typeof german].replace("{count}", String(count));
  expect(reason(count, false)).toBe(said("next.most.known"));
  expect(reason(count, true, true)).toBe(said("next.most.passes"));
  expect(reason(count, true)).toBe(said("next.most.pass").replace("{pass}", "Alpina"));
  expect(reason(count, true, false, "Alpina")).toBe(said("next.most.ownPass"));
});

test("as it reads", () => {
  expect(reason(3, true)).toBe("Von 3 Gebieten auf deinem Pass Alpina ist hier am meisten offen.");
  expect(reason(1, false)).toBe("Das einzige Gebiet, das du kennst und in dem noch etwas offen ist.");
});
