import type { UseQueryResult } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { afterEach, expect, test, vi } from "vitest";

import type { Season } from "../api/days";
import { t } from "../messages";
import { SeasonCard } from "./SeasonCard";

const season = (days: number, before: number | null, change: Partial<Season> = {}): Season => ({
  season: "2026-2027",
  until: "2025-12-24",
  first_before: before === null ? null : "2025-12-12",
  now: { days, descent: 12_000, new: { lifts: 2, pistes: 3 } },
  before: before === null ? null : { days: before, descent: 15_200 },
  line: {
    now: days ? [{ day: 150, descent: 12_000 }] : [],
    before: before === null ? [] : [{ day: 164, descent: 15_200 }],
    end: 176,
    before_until: 176,
  },
  ...change,
});

function show(data: Season | undefined, rest: Partial<UseQueryResult<Season>> = {}) {
  render(<SeasonCard query={{ data, isPending: false, ...rest } as UseQueryResult<Season>} />, { wrapper: MemoryRouter });
  return document.body;
}

const figures = () => [...document.querySelectorAll("dl > div")].map((figure) => figure.textContent);

afterEach(cleanup);

test.each([
  [3, 1, "2 days more than last season by 24 Dec"],
  [2, 1, "1 day more than last season by 24 Dec"],
  [1, 3, "2 days fewer than last season by 24 Dec"],
  [59, 60, "1 day fewer than last season by 24 Dec"],
  [60, 60, "As many days as last season by 24 Dec"],
  [60, 0, "Last season you had no ski day by 24 Dec yet"],
  [1, null, "1 ski day so far"],
  [60, null, "60 ski days so far"],
  [0, 1, "No ski day yet. Last season you had 1 by 24 Dec."],
  [0, 60, "No ski day yet. Last season you had 60 by 24 Dec."],
  [0, 0, "No ski day yet. Last season your first was on 12 Dec."],
])("%i days, %s by then last season", (days, before, headline) => {
  show(season(days, before));
  expect(screen.getByRole("heading", { level: 2 }).textContent).toBe(t("season.title"));
  expect(screen.getByText(headline)).toBeDefined();
  expect(screen.getByRole("img")).toBeDefined();
  expect(figures().length).toBe(days ? 3 : 0);
});

test("leads to the season's page once it has a ski day", () => {
  show(season(3, 1));
  expect(screen.getByRole("link", { name: t("season.inFull") }).getAttribute("href")).toBe("/season");
  cleanup();
  show(season(0, 60));
  expect(screen.queryByRole("link")).toBeNull();
});

test("that way is from 992 px only: below, the row of places has it", () => {
  show(season(3, 1));
  expect(screen.getByRole("link", { name: t("season.inFull") }).className).toContain("max-[992px]:hidden");
});

test("no card without a day in either season", () => {
  expect(show(season(0, null)).textContent).toBe("");
});

test("figures with their change, words and signs for less", () => {
  show(season(3, 1));
  expect(figures()).toEqual(["Ski days3+2", "Metres down12\u202f000−3\u202f200", "New lifts and pistes5"]);
  expect(screen.getByRole("img").getAttribute("aria-label")).toBe(
    "Metres down, added up: 12\u202f000 this season, 15\u202f200 last season",
  );
});

test("a figure that was 0 by then, or no day by then, has no change", () => {
  show(season(3, 3, { before: { days: 3, descent: 0 } }));
  expect(figures()).toEqual(["Ski days3±0", "Metres down12\u202f000", "New lifts and pistes5"]);
  cleanup();
  show(season(3, 0));
  expect(figures()).toEqual(["Ski days3", "Metres down12\u202f000", "New lifts and pistes5"]);
  cleanup();
  show(season(3, null));
  expect(figures()).toEqual(["Ski days3", "Metres down12\u202f000", "New lifts and pistes5"]);
  expect(document.querySelector('[data-line="before"]')).toBeNull();
});

test("keeps its room while loading, and offers the request again when it failed", () => {
  show(undefined, { isPending: true });
  expect(document.querySelector('[data-season="loading"]')).not.toBeNull();
  cleanup();
  const refetch = vi.fn<() => Promise<never>>();
  show(undefined, { refetch: refetch as never });
  expect(screen.getByRole("alert").textContent).toContain(t("season.error"));
  fireEvent.click(screen.getByRole("button", { name: t("app.retry") }));
  expect(refetch).toHaveBeenCalledOnce();
});

test("while loading it keeps the room of the card, which from 992 px has the link at its end", () => {
  show(undefined, { isPending: true });
  const room = document.querySelector('[data-season="loading"]')!.className.split(" ");
  // Each below 992 px ends there: else `sm:` would win over the height from 992 px
  expect(room.filter((name) => /(^|:)h-/.test(name))).toEqual(["h-72", "sm:max-[992px]:h-62", "min-[992px]:h-70"]);
});
