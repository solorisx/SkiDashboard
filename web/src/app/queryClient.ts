import { QueryClient } from "@tanstack/react-query";

import { ApiError } from "../api/client";
import { offline } from "../offline/state";

export function createQueryClient(): QueryClient {
  const client = new QueryClient({
    defaultOptions: {
      queries: {
        staleTime: 60_000,
        // Offline, fail and offer a retry instead of waiting on "Loading…"
        networkMode: "always",
        // 4xx answers don't change on a retry
        retry: (count, error) => count < 2 && !(error instanceof ApiError && error.status < 500),
      },
    },
  });
  // All but the loaded code
  offline.back = () => void client.invalidateQueries({ predicate: ({ queryKey }) => queryKey[0] !== "screen" });
  return client;
}
