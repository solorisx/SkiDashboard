/**
 * The first files of a visit. A new account gets the browser's time zone before they go out, and the day of the one
 * file of an account without days opens by itself.
 */
import type { QueryClient } from "@tanstack/react-query";
import { useEffect } from "react";
import { useNavigate } from "react-router";

import { csrfToken } from "../api/client";
import { daysQuery } from "../api/days";
import { meQuery } from "../api/me";
import { settingsQuery } from "../api/settings";

/** How long a file waits for what comes before it. It is sent then either way. */
const WAIT_MS = 3000;
/** The server refuses these: an account on one of them is still on none. */
const UTC = /^(Etc\/)?(UTC|UCT|Universal|Zulu)$/;

type Visit = {
  owner: number;
  /** The one file whose day may open: none chosen yet, its key in the list, or `null` once nothing opens any more. */
  one: number | null | undefined;
  /** Whether there was no day before the first file went out; unknown while that couldn't be asked. */
  none?: boolean;
  /** The server has answered the time zone. */
  zoned?: boolean;
  /** Requests not settled yet: a file has waited for them, and the next one doesn't. */
  busy: Set<"days" | "zone">;
};
let visit: Visit | undefined;

export const forgetVisit = () => void (visit = undefined);

const of = (owner: number) => (visit?.owner === owner ? visit : (visit = { owner, one: undefined, busy: new Set() }));

/** `keys`: the files of one choice that will be sent. A day opens only if the visit's one choice had one file. */
export function chosen(owner: number, keys: number[]) {
  const mine = of(owner);
  if (keys.length) mine.one = mine.one === undefined && keys.length === 1 ? keys[0]! : null;
}

/** Another file is being chosen, or the user has left the screen: nothing opens by itself any more. */
export function end() {
  if (visit && visit.one !== undefined) visit.one = null;
}

async function askDays(mine: Visit, queryClient: QueryClient) {
  const { pages } = await queryClient.fetchInfiniteQuery({ ...daysQuery, staleTime: 0 });
  mine.none ??= !pages[0]!.items.length;
}

/** A file has no time zone: on UTC, its day would show UTC times. The server keeps saved settings as they are. */
async function sendZone(mine: Visit, queryClient: QueryClient) {
  const zone = Intl.DateTimeFormat().resolvedOptions().timeZone;
  if (queryClient.getQueryData(meQuery.queryKey)?.time_zone !== "UTC" || !zone || UTC.test(zone)) return;
  const response = await fetch("/api/profile-timezone/", {
    method: "POST",
    credentials: "same-origin",
    headers: { "Content-Type": "application/json", "X-CSRFToken": csrfToken() },
    body: JSON.stringify({ timezone: zone }),
  });
  if (response.status >= 500) return;
  const { updated } = (await response.json()) as { updated?: boolean };
  mine.zoned = true;
  if (!updated) return;
  // The settings page must not show the old zone, not even at first
  void queryClient.resetQueries({ queryKey: settingsQuery.queryKey });
  for (const queryKey of [meQuery.queryKey, daysQuery.queryKey]) void queryClient.invalidateQueries({ queryKey });
}

/** Before each attempt to send a file: what wasn't answered yet is asked again. Never fails. */
export async function beforeSending(owner: number, queryClient: QueryClient) {
  const mine = of(owner);
  const open: Promise<void>[] = [];
  const ask = (name: "days" | "zone", request: typeof askDays) => {
    if (mine.busy.has(name)) return;
    mine.busy.add(name);
    open.push(request(mine, queryClient).finally(() => mine.busy.delete(name)));
  };
  if (mine.none === undefined) ask("days", askDays);
  if (!mine.zoned) ask("zone", sendZone);
  let timer: number | undefined;
  const late = new Promise((resolve) => (timer = window.setTimeout(resolve, WAIT_MS)));
  await Promise.race([Promise.allSettled(open), late]);
  window.clearTimeout(timer);
}

/** `done`: the day of each file of this visit that has just become one, by the file's key. */
export function useFirstDay(owner: number | undefined, done: ReadonlyMap<number, number>) {
  const navigate = useNavigate();

  // Left before the day was there: coming back, the user finds the button
  useEffect(() => end, []);

  useEffect(() => {
    const open = () => {
      if (document.visibilityState !== "visible" || visit?.owner !== owner || !visit?.none) return;
      const day = done.get(visit.one!);
      if (day === undefined) return;
      end();
      void navigate(`/days/${day}`);
    };
    open();
    document.addEventListener("visibilitychange", open);
    return () => document.removeEventListener("visibilitychange", open);
  }, [owner, done, navigate]);
}
