/**
 * What the first files of a visit do besides being sent: a new account gets the browser's time zone, and the day of
 * the one file of an account without days opens by itself.
 */
import type { QueryClient } from "@tanstack/react-query";
import { useEffect } from "react";
import { useNavigate } from "react-router";

import { csrfToken } from "../api/client";
import { daysQuery } from "../api/days";
import { meQuery } from "../api/me";

type Me = { id: number; time_zone: string };

/** How long a file waits for the time zone to be stored. It is sent then either way. */
const ZONE_WAIT_MS = 3000;
/** The server refuses these: an account on one of them is still on none. */
const UTC = /^(Etc\/)?(UTC|UCT|Universal|Zulu)$/;

type Visit = {
  owner: number;
  /** Whether there was no day when the first file was chosen. */
  none: Promise<boolean>;
  /** Unsettled while the time zone is on its way. */
  zone: Promise<void> | undefined;
  /** The user has left the screen, for the day or elsewhere: nothing opens by itself any more. */
  over: boolean;
};
let visit: Visit | undefined;

export const forgetVisit = () => void (visit = undefined);

const noDays = (queryClient: QueryClient) =>
  queryClient.fetchInfiniteQuery({ ...daysQuery, staleTime: 0 }).then(
    ({ pages }) => !pages[0]!.items.length,
    () => false,
  );

/** A file has no time zone: on UTC, its day would show UTC times. The server keeps saved settings as they are. */
async function sendZone(zone: string, queryClient: QueryClient) {
  const response = await fetch("/api/profile-timezone/", {
    method: "POST",
    credentials: "same-origin",
    headers: { "Content-Type": "application/json", "X-CSRFToken": csrfToken() },
    body: JSON.stringify({ timezone: zone }),
  });
  if (!((await response.json()) as { updated?: boolean }).updated) return;
  for (const queryKey of [meQuery.queryKey, daysQuery.queryKey]) void queryClient.invalidateQueries({ queryKey });
}

/** Call before files are sent. If something has to happen first, the promise of it; it never fails. */
export function beforeSending(me: Me, queryClient: QueryClient): Promise<void> | undefined {
  if (visit?.owner !== me.id) {
    const first: Visit = (visit = { owner: me.id, none: noDays(queryClient), zone: undefined, over: false });
    const zone = Intl.DateTimeFormat().resolvedOptions().timeZone;
    if (me.time_zone === "UTC" && zone && !UTC.test(zone)) {
      const late = new Promise<void>((resolve) => window.setTimeout(resolve, ZONE_WAIT_MS));
      first.zone = Promise.race([sendZone(zone, queryClient).catch(() => {}), late]).then(() => void (first.zone = undefined));
    }
  }
  return visit.zone;
}

/** `dayId`: the day of the one file that was sent, once it is there. */
export function useFirstDay(owner: number | undefined, dayId: number | undefined) {
  const navigate = useNavigate();

  // Left before the day was there: coming back, the user finds the button
  useEffect(
    () => () => {
      if (visit) visit.over = true;
    },
    [],
  );

  useEffect(() => {
    if (dayId === undefined) return;
    let current = true;
    const open = () => {
      const first = visit;
      if (document.visibilityState !== "visible" || first?.owner !== owner) return;
      void first?.none.then((none) => {
        if (!current || !none || first.over) return;
        void navigate(`/days/${dayId}`);
      });
    };
    open();
    document.addEventListener("visibilitychange", open);
    return () => {
      current = false;
      document.removeEventListener("visibilitychange", open);
    };
  }, [owner, dayId, navigate]);
}
