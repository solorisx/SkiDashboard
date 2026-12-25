import { QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, render, screen } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";

import { createQueryClient } from "../app/queryClient";
import { t } from "../messages";
import { SeasonSelect } from "./SeasonSelect";

const me = { id: 1, display_name: "Lea", theme: "light", time_zone: "Europe/Zurich", current_season: "2026-2027", flags: {} };
const TEN = Array.from({ length: 10 }, (_, i) => `${2025 - i}-${2026 - i}`);

function show(seasons: () => Response | Promise<Response>, period = "") {
  vi.stubGlobal("fetch", async (request: Request) => (new URL(request.url).pathname === "/api/v1/me" ? Response.json(me) : seasons()));
  render(
    <QueryClientProvider client={createQueryClient()}>
      <SeasonSelect period={period} onChange={() => {}} />
    </QueryClientProvider>,
  );
}

const select = () => screen.getByRole<HTMLSelectElement>("combobox", { name: t("season.period") });
const options = () => [...select().options].map((option) => option.textContent);
const settle = () => act(() => new Promise((resolve) => setTimeout(resolve, 20)));

afterEach(cleanup);

test("offers all time, this season and the earlier ones with a day, newest first", async () => {
  // The running season is "This season", and one that hasn't begun is not offered
  show(() => Response.json({ seasons: ["2027-2028", "2026-2027", ...TEN] }));
  await vi.waitFor(() => expect(options()).toHaveLength(12));
  expect(options().slice(0, 4)).toEqual(["All time", "This season", "2025/26", "2024/25"]);
  expect(options().at(-1)).toBe("2016/17");
  expect(select().querySelector("optgroup")?.label).toBe(t("season.earlier"));
});

test.each([
  ["one season", ["2023-2024"], ["All time", "This season", "2023/24"]],
  ["no day", [], ["All time", "This season"]],
])("%s", async (_name, seasons, expected) => {
  show(() => Response.json({ seasons }));
  await settle();
  expect(options()).toEqual(expected);
  expect(select().querySelector("optgroup") === null).toBe(seasons.length === 0);
});

test.each([
  ["slow", () => new Promise<Response>(() => {})],
  ["failing", () => Response.json({}, { status: 400 })],
])("while the seasons are %s it has the one shown", async (_name, answer) => {
  show(answer, "2024-2025");
  await settle();
  expect(options()).toEqual(["All time", "This season", "2024/25"]);
  expect(select().value).toBe("2024-2025");
});

test("a season without a day stays chosen, in its place", async () => {
  show(() => Response.json({ seasons: ["2025-2026", "2023-2024"] }), "2024-2025");
  await vi.waitFor(() => expect(options()).toHaveLength(5));
  expect(options().slice(2)).toEqual(["2025/26", "2024/25", "2023/24"]);
  expect(select().value).toBe("2024-2025");
});
