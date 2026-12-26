import type { QueryClient } from "@tanstack/react-query";

import { api } from "../api/client";
import { settingsQuery } from "../api/settings";

/** The server refuses these as a zone to store. */
const UTC = /^(Etc\/)?(UTC|UCT|Universal|Zulu)$/;

/**
 * An account that never got a time zone is on UTC, and what counts "today" or dates a day without a zone of its own
 * goes by it. The device's zone is sent once; the server keeps it unless settings have been saved.
 */
export async function detect(client: QueryClient) {
  const zone = new Intl.DateTimeFormat().resolvedOptions().timeZone;
  if (!navigator.onLine || !zone || UTC.test(zone)) return;
  const { data } = await api.POST("/api/v1/settings/detected-time-zone", { body: { time_zone: zone } });
  if (!data?.updated) return;
  // A settings page opened later must not show the old zone, not even at first. An open one keeps what is being changed
  client.removeQueries({ queryKey: settingsQuery.queryKey, type: "inactive" });
  void client.invalidateQueries();
}
