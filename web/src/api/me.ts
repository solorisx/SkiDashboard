import { queryOptions } from "@tanstack/react-query";

import { api } from "./client";

export const meQuery = queryOptions({
  queryKey: ["me"],
  queryFn: async ({ signal }) => {
    const { data } = await api.GET("/api/v1/me", { signal });
    if (!data) throw new Error("Empty response");
    return data;
  },
});
