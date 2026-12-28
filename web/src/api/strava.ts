import { queryOptions } from "@tanstack/react-query";

import type { components } from "../generated/api";
import { api, ApiError } from "./client";

export type Strava = components["schemas"]["StravaOut"];
export type Sync = components["schemas"]["SyncState"];

/** How long an answer of this list is followed while a sync runs. */
export const POLL_MS = 5000;
export const GIVE_UP_MS = 15 * 60_000;

export const stravaQuery = queryOptions({
  queryKey: ["strava"],
  queryFn: async ({ signal }) => {
    const { data } = await api.GET("/api/v1/strava", { signal });
    if (!data) throw new Error("Empty response");
    return data;
  },
  staleTime: 0,
  refetchOnWindowFocus: "always",
});

/** What the user can switch on, and what Strava calls it in `missing`. */
export type Permission = "may_write" | "may_read_private";

/** `true` only asks for it: the next connect at Strava does it. `false` switches it off. */
export async function setStravaPermission(permission: Permission, wanted: boolean): Promise<void> {
  await api.PATCH("/api/v1/strava", { body: { [permission]: wanted } });
}

/**
 * True if Strava revoked the access, false if it may not have heard of it, null if there was no link. With `days` the
 * ski days from Strava are deleted too; without a link that is all it does.
 */
export async function disconnectStrava(days: boolean): Promise<boolean | null> {
  const { data } = await api.DELETE("/api/v1/strava", days ? { params: { query: { days } } } : {});
  if (!data) throw new Error("Empty response");
  return data.revoked;
}

/** Starts a sync. If one was started too recently: the time from which the next is allowed, 0 if the server didn't say. */
export async function startSync(): Promise<number | undefined> {
  let retryAfter = 0;
  try {
    await api.POST("/api/v1/strava/sync", {
      fetch: async (request) => {
        const response = await globalThis.fetch(request);
        retryAfter = Number(response.headers.get("Retry-After")) || 0;
        return response;
      },
    });
  } catch (error) {
    if (!(error instanceof ApiError && error.status === 429)) throw error;
    return retryAfter && Date.now() + retryAfter * 1000;
  }
  return undefined;
}
