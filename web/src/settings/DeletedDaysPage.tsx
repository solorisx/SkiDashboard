import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useId, useRef } from "react";
import { Link } from "react-router";

import { ApiError } from "../api/client";
import { meQuery } from "../api/me";
import { deletedDaysQuery, type Restored, restoreDeletedDay } from "../api/settings";
import { action, Failed, Heading, link, Loading, Page } from "../app/ui";
import { deviceZone, formatDate, formatTime } from "../format";
import type { components } from "../generated/api";
import { t, tn } from "../messages/settings";

const card = "mt-3 rounded-xl border border-border bg-bg-card px-[min(1rem,4vw)] py-4";

type Polar = components["schemas"]["MeOut"]["polar"];
// What a freed day from Polar waits for: by whether Polar can be connected
const freed = { connected: "deleted.polarSoon", available: "deleted.polarConnect", off: "deleted.free" } as const;

/** What came of a try, as said in the row. `polar`: of a day from Polar, how Polar stands. */
function said(restored: Restored | undefined, error: unknown, polar: Polar | undefined): string {
  if (restored) {
    if ("result" in restored) return t(polar && restored.result === "unblocked" ? freed[polar] : `deleted.${restored.result}`);
    return restored.again ? t("deleted.again", { time: formatTime(new Date(restored.again), deviceZone()) }) : t("deleted.againLater");
  }
  if (!error) return "";
  if (!(error instanceof ApiError)) return t("deleted.unknown");
  if (error.status === 409) return t("deleted.running");
  return t(error.status === 404 ? "deleted.gone" : "deleted.failed");
}

function Row({ day }: { day: components["schemas"]["DeletedDay"] }) {
  const date = formatDate(day.deleted_on, deviceZone());
  const client = useQueryClient();
  const me = useQuery(meQuery);
  const polar = day.provider === "polar" ? (me.data?.polar ?? "off") : undefined;
  // Days deleted on one date have buttons of one name: the day tells them apart
  const of = useId();
  // Set at once, so that a second click doesn't send again before the page has shown the first
  const sending = useRef(false);
  const restore = useMutation({
    mutationFn: () => restoreDeletedDay(day.id),
    // Offline it fails at once instead of waiting for a connection
    networkMode: "always",
    onSettled: (answer, error) => {
      sending.current = false;
      // Unless it was surely refused, the day may come: what counts it is fetched anew when next shown
      const refused = (answer && "again" in answer) || (error instanceof ApiError && error.status < 500);
      if (!refused) for (const key of ["days", "areas", "passes"]) client.removeQueries({ queryKey: [key] });
    },
  });
  const done = restore.data !== undefined && "result" in restore.data;
  const unblocked = restore.data !== undefined && "result" in restore.data && restore.data.result === "unblocked";
  const text = said(restore.data, restore.error, polar);
  const press = () => {
    if (done || sending.current) return;
    sending.current = true;
    restore.mutate();
  };
  return (
    <li className={card}>
      {day.start && <p id={of} className="font-semibold">{t("deleted.day", { date: formatDate(day.start, deviceZone()) })}</p>}
      <p className={day.start ? "" : "font-semibold"}>{t("deleted.on", { date })}</p>
      <div className="flex flex-wrap items-center justify-between gap-x-4 gap-y-2 pt-2">
        {day.strava_url && (
          <a className={link} href={day.strava_url} target="_blank" rel="noopener noreferrer">
            {t("deleted.strava")}
          </a>
        )}
        {day.provider === "file" && <p>{t("deleted.file")}</p>}
        {polar && <p>{t("deleted.polar")}</p>}
        {/* Stays after it has worked, with the focus on it */}
        <button
          type="button"
          className={`${action} ${done || restore.isPending ? "opacity-60" : ""}`}
          aria-disabled={done || restore.isPending || undefined}
          aria-label={t("deleted.restoreNamed", { date })}
          aria-describedby={day.start ? of : undefined}
          onClick={press}
        >
          {t(restore.isPending ? "deleted.restoring" : "deleted.restore")}
        </button>
      </div>
      {/* There while empty, so that what comes is announced */}
      <output className={text ? "block pt-2 text-sm font-semibold" : "sr-only"}>{restore.isPending ? "" : text}</output>
      {unblocked && !polar && (
        <Link className={link} to="/import">
          {t("deleted.import")}
        </Link>
      )}
      {unblocked && polar === "available" && (
        <Link className={link} to="/settings/polar">
          {t("deleted.connectPolar")}
        </Link>
      )}
    </li>
  );
}

export function DeletedDaysPage() {
  const days = useQuery(deletedDaysQuery);
  const older = days.data ? days.data.total - days.data.items.length : 0;
  return (
    <Page>
      <Heading title={t("deleted.title")} className="text-2xl font-bold">
        {t("deleted.title")}
      </Heading>
      {days.data ? (
        days.data.total === 0 ? (
          <p className="pt-3">{t("deleted.none")}</p>
        ) : (
          <>
            <p className="pt-1 text-text-secondary">{t("deleted.intro")}</p>
            <ul>
              {days.data.items.map((day) => (
                <Row key={day.id} day={day} />
              ))}
            </ul>
            {older > 0 && <p className="pt-3 text-sm text-text-muted">{tn("deleted.older", older)}</p>}
          </>
        )
      ) : days.isError ? (
        <Failed error={days.error} retry={() => void days.refetch()} />
      ) : (
        <Loading />
      )}
    </Page>
  );
}
