import { cleanup, render } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { afterEach, expect, test, vi } from "vitest";

import { mistakes } from "../messages/check";
import { Totals } from "./Totals";

const german = vi.hoisted(() => ({
  "when.thisSeason": "diese Saison",
  "when.season": "in {season}",
  "list.and": "{first} und {second}",
  "count.lifts.one": "{count} Lift",
  "count.lifts.other": "{count} Lifte",
  "count.pistes.one": "{count} Piste",
  "count.pistes.other": "{count} Pisten",
  "totals.ridden.lifts.one": "{count} Lift gefahren",
  "totals.ridden.lifts.other": "{count} Lifte gefahren",
  "totals.ridden.pistes.one": "{count} Piste befahren",
  "totals.ridden.pistes.other": "{count} Pisten befahren",
  "totals.ridden.both": "{what} gefahren",
  "totals.of": "von {what}",
  "totals.of.this": "von {what} diese Saison",
  "totals.of.season": "in {season} von {what}",
  // As they read after "von"
  "inTotal.lifts.one": "{count} Lift",
  "inTotal.lifts.other": "{count} Liften",
  "inTotal.pistes.one": "{count} Piste",
  "inTotal.pistes.other": "{count} Pisten",
}));
vi.mock("../messages/en/app", async (original) => {
  const { app } = await original<typeof import("../messages/en/app")>();
  return { app: { ...app, ...german } };
});

afterEach(cleanup);

const figures = (ridden: number, total: number) => ({ ridden, total });

function show(lifts: [number, number], pistes: [number, number], period: string) {
  render(
    <MemoryRouter>
      <Totals
        totals={{ lifts: figures(...lifts), pistes: { ...figures(...pistes), share: null }, passes: [] }}
        pending={false}
        passes={[]}
        chosen={null}
        period={period}
        failed={false}
        fetching={false}
        retry={() => {}}
        choose={() => {}}
      />
    </MemoryRouter>,
  );
  return {
    ridden: document.querySelector("[data-totals] h2")!.textContent,
    of: document.querySelector("[data-totals] h2 + div > p")!.textContent,
    // What keeps the room of the sentence of this season
    room: document.querySelector("[data-room]")!.getAttribute("data-room")!.replaceAll("\u00a0", " "),
  };
}

test("the made-up catalogue could be a real one", async () => {
  const { app } = await vi.importActual<typeof import("../messages/en/app")>("../messages/en/app");
  expect(mistakes(app, german, "de")).toEqual([]);
});

test.each([
  [[0, 3], [0, 0], "0 Lifte gefahren", "von 3 Liften"],
  [[1, 1], [0, 0], "1 Lift gefahren", "von 1 Lift"],
  [[3, 3], [0, 0], "3 Lifte gefahren", "von 3 Liften"],
  [[0, 0], [0, 3], "0 Pisten befahren", "von 3 Pisten"],
  [[0, 0], [1, 1], "1 Piste befahren", "von 1 Piste"],
  [[0, 0], [3, 3], "3 Pisten befahren", "von 3 Pisten"],
  [[0, 1], [0, 1], "0 Lifte und 0 Pisten gefahren", "von 1 Lift und 1 Piste"],
  [[1, 3], [1, 3], "1 Lift und 1 Piste gefahren", "von 3 Liften und 3 Pisten"],
] as const)("lifts %j, pistes %j", (lifts, pistes, ridden, of) => {
  expect(show([...lifts], [...pistes], "")).toEqual({ ridden, of, room: `${of} diese Saison` });
});

test.each([
  ["this", "von 3 Liften diese Saison", "diese Saison"],
  ["2024-2025", "in 2024/25 von 3 Liften", "in 2024/25"],
])("the sentence of period %j, whose season doesn't break", (period, of, words) => {
  expect(show([1, 3], [0, 0], period)).toMatchObject({ of, room: "von 3 Liften diese Saison" });
  expect(document.querySelector("[data-totals] .whitespace-nowrap")!.textContent).toBe(words);
});
