import { keepPreviousData, queryOptions } from "@tanstack/react-query";

import type { components } from "../generated/api";
import { api, ApiError } from "./client";

export type Area = components["schemas"]["AreaOut"];

/** The areas of one season, or of all time when `season` is empty. */
async function fetchAreas(season: string, signal: AbortSignal) {
  const { data } = await api.GET("/api/v1/areas", { params: { query: season ? { season } : {} }, signal });
  if (!data) throw new Error("Empty response");
  return data;
}

/**
 * All time, or the season `current` with `thisSeason`. A plan without all time gets the current season and `limited`.
 * One query for both, so that the old rows stay while the other one loads.
 */
export const areasQuery = (thisSeason: boolean, current: string) =>
  queryOptions({
    queryKey: ["areas", thisSeason ? "this" : "all", current],
    queryFn: async ({ signal }) => {
      if (!thisSeason) {
        try {
          return { areas: await fetchAreas("", signal), limited: false };
        } catch (error) {
          if (!(error instanceof ApiError && error.code === "plan_limit")) throw error;
        }
      }
      return { areas: await fetchAreas(current, signal), limited: !thisSeason };
    },
    placeholderData: keepPreviousData,
    // A day imported or corrected in the current app shows on the way back
    refetchOnWindowFocus: "always",
  });
