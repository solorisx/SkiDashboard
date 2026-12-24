import { queryOptions } from "@tanstack/react-query";

import type { components } from "../generated/api";
import { api, ApiError } from "./client";

export type Settings = components["schemas"]["SettingsOut"];
/** Only what is sent is changed. */
export type SettingsChange = components["schemas"]["SettingsIn"];

export const settingsQuery = queryOptions({
  queryKey: ["settings"],
  queryFn: async ({ signal }) => {
    const { data } = await api.GET("/api/v1/settings", { signal });
    if (!data) throw new Error("Empty response");
    return data;
  },
});

export async function changeSettings(body: SettingsChange) {
  const { data } = await api.PATCH("/api/v1/settings", { body });
  if (!data) throw new Error("Empty response");
  return data;
}

/** Fetched anew on each visit and never during one: a restored day keeps its row until the page is left. */
export const deletedDaysQuery = queryOptions({
  queryKey: ["deleted-days"],
  queryFn: async ({ signal }) => {
    const { data } = await api.GET("/api/v1/deleted-days", { signal });
    if (!data) throw new Error("Empty response");
    return data;
  },
  staleTime: Infinity,
  gcTime: 0,
});

/**
 * The same for the row in the settings, kept apart: with one key the next screen would take over what the last one had,
 * and `gcTime: 0` would never drop it.
 */
export const deletedCountQuery = queryOptions({ ...deletedDaysQuery, queryKey: ["deleted-days-count"] });

export type Restored = { result: "importing" | "unblocked" } | { again: number };

/** Lets a deleted day be imported again. `again`: the time from which that is allowed, 0 if the server didn't say. */
export async function restoreDeletedDay(id: number): Promise<Restored> {
  let retryAfter = 0;
  try {
    const { data } = await api.POST("/api/v1/deleted-days/{deleted_id}/restore", {
      params: { path: { deleted_id: id } },
      fetch: async (request) => {
        const response = await globalThis.fetch(request);
        retryAfter = Number(response.headers.get("Retry-After")) || 0;
        return response;
      },
    });
    if (!data) throw new Error("Empty response");
    return data;
  } catch (error) {
    if (!(error instanceof ApiError && error.status === 429)) throw error;
    return { again: retryAfter && Date.now() + retryAfter * 1000 };
  }
}
