import { useQuery } from "@tanstack/react-query";
import type { ReactNode } from "react";
import { useLocation } from "react-router";

import { meQuery } from "../api/me";
import { formatDate, formatTime } from "../format";
import { translator } from "../messages";
import { en } from "../messages/en";
import { useOffline } from "./state";

// Loaded with the line and not with the app
const { t } = translator({
  ...en,
  "offline.offline": "Offline",
  "offline.server": "Can't reach Slopelog",
  "offline.from": "data from {time}",
  "offline.fromDay": "data from {day}, {time}",
  "offline.only": "Showing {age}",
} as const);

const deviceZone = new Intl.DateTimeFormat().resolvedOptions().timeZone;

function ageText(at: number, zone: string) {
  const time = formatTime(new Date(at), zone);
  const day = formatDate(new Date(at), zone);
  if (day === formatDate(new Date(), zone)) return t("offline.from", { time });
  return t("offline.fromDay", { day: day.replace(/ \d+$/, ""), time });
}

const separator = " · ";

/** First on the page while there is no signal: says so, and how old the page is. Only the age where one address is slow. */
export default function OfflineLine(): ReactNode {
  const { down, oldest } = useOffline();
  const zone = useQuery({ ...meQuery, enabled: false }).data?.time_zone ?? deviceZone;
  const { pathname } = useLocation();
  const at = oldest[pathname];
  return (
    <div className="bg-bg-subtle text-sm text-text-secondary">
      <div className="mx-auto flex min-h-9 max-w-2xl items-center gap-2 px-4 py-1">
        {down && (
          <svg aria-hidden="true" viewBox="0 0 24 24" className="size-5 shrink-0 fill-none stroke-current stroke-2" strokeLinecap="round" strokeLinejoin="round">
            <path d="M9 5.6A6 6 0 0 1 17.6 10 4.5 4.5 0 0 1 20.5 17.6M6.2 8.2A5.5 5.5 0 0 0 6.5 19H16M3 3l18 18" />
          </svg>
        )}
        <p>
          {/* Only this is announced, once: the time is another on every page */}
          <output>{down && t(`offline.${down}`)}</output>
          {at && (down ? separator + ageText(at, zone) : t("offline.only", { age: ageText(at, zone) }))}
        </p>
      </div>
    </div>
  );
}
