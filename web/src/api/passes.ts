import { queryOptions } from "@tanstack/react-query";

import type { components } from "../generated/api";
import { api } from "./client";

export type SeasonPass = components["schemas"]["SeasonPassOut"];
export type Money = components["schemas"]["MoneyOut"];

export const passesQuery = queryOptions({
  queryKey: ["passes"],
  queryFn: async ({ signal }) => {
    const { data } = await api.GET("/api/v1/passes", { signal });
    if (!data) throw new Error("Empty response");
    return data;
  },
  // A pass changed in the current app shows on the way back
  refetchOnWindowFocus: "always",
});
