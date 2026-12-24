import { queryOptions } from "@tanstack/react-query";

import type { components } from "../generated/api";
import { api } from "./client";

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
