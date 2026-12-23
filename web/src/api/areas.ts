import { queryOptions } from "@tanstack/react-query";

import type { components } from "../generated/api";
import { api, ApiError } from "./client";

export type Area = components["schemas"]["AreaOut"];

/** The areas of one season, or of all time when `season` is empty. */
async function fetchAreas(season: string, signal: AbortSignal) {
  const { data } = await api.GET("/api/v1/areas", { params: { query: season ? { season } : {} }, signal });
  if (!data) throw new Error("Empty response");
  return data;
}

/** All time; `null` when the plan has no all time. Asked for first also for a season: it tells which plan this is. */
export const allAreasQuery = queryOptions({
  queryKey: ["areas", "all"],
  queryFn: async ({ signal }) => {
    try {
      return await fetchAreas("", signal);
    } catch (error) {
      if (error instanceof ApiError && error.code === "plan_limit") return null;
      throw error;
    }
  },
  // A day imported or corrected in the current app shows on the way back
  refetchOnWindowFocus: "always",
});

export const seasonAreasQuery = (season: string) =>
  queryOptions({
    queryKey: ["areas", "season", season],
    queryFn: ({ signal }) => fetchAreas(season, signal),
    refetchOnWindowFocus: "always",
  });
