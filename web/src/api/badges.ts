import { queryOptions } from "@tanstack/react-query";

import type { components } from "../generated/api";
import { api, ApiError } from "./client";

export type Badges = components["schemas"]["BadgesOut"];

/**
 * What is earned and what is within reach, all time: `null` when the plan has no all time. Under `["areas"]`, so it is
 * refetched with the areas' figures.
 */
export const badgesQuery = queryOptions({
  queryKey: ["areas", "badges"],
  queryFn: async ({ signal }) => {
    try {
      const { data } = await api.GET("/api/v1/badges", { signal });
      if (!data) throw new Error("Empty response");
      return data;
    } catch (error) {
      if (error instanceof ApiError && error.code === "plan_limit") return null;
      throw error;
    }
  },
  refetchOnWindowFocus: "always",
});
