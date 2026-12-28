import type { ReactNode } from "react";
import { useLocation } from "react-router";

import { deviceZone, formatDate, formatDayMonth, formatTime } from "../format";
import { t } from "../messages/offline";
import { useOffline } from "./state";

function ageText(at: number) {
  const zone = deviceZone();
  const time = formatTime(new Date(at), zone);
  const day = formatDate(new Date(at), zone);
  if (day === formatDate(new Date(), zone)) return t("offline.from", { time });
  return t("offline.fromDay", { day: formatDayMonth(new Date(at), zone), time });
}

const separator = " · ";

/** First on the page while there is no signal or the server is waited for: says so, and how old the page is. Only the age where one address is slow. */
export default function OfflineLine(): ReactNode {
  const { down, oldest } = useOffline();
  const { pathname } = useLocation();
  const at = oldest[pathname];
  return (
    <div className="bg-bg-subtle text-sm text-text-secondary">
      <div className="mx-auto flex min-h-9 max-w-2xl items-center gap-2 px-4 py-1">
        {down && down !== "waiting" && (
          <svg aria-hidden="true" viewBox="0 0 24 24" className="size-5 shrink-0 fill-none stroke-current stroke-2" strokeLinecap="round" strokeLinejoin="round">
            <path d="M9 5.6A6 6 0 0 1 17.6 10 4.5 4.5 0 0 1 20.5 17.6M6.2 8.2A5.5 5.5 0 0 0 6.5 19H16M3 3l18 18" />
          </svg>
        )}
        <p>
          {/* Only this is announced, once: the time is another on every page */}
          <output>{down && t(`offline.${down}`)}</output>
          {at && (down ? separator + ageText(at) : t("offline.only", { age: ageText(at) }))}
        </p>
      </div>
    </div>
  );
}
