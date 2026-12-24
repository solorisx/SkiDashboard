import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useRef } from "react";
import { Link } from "react-router";

import { ApiError } from "../api/client";
import { meQuery } from "../api/me";
import { deletedDaysQuery, type Restored, restoreDeletedDay } from "../api/settings";
import { action, Failed, Heading, link, Loading, Page } from "../app/ui";
import { formatDate, formatTime } from "../format";
import { t, tn } from "../messages/settings";

const card = "mt-3 rounded-xl border border-border bg-bg-card px-[min(1rem,4vw)] py-4";

/** What came of a try, as said in the row. */
function said(restored: Restored | undefined, error: unknown, timeZone: string): string {
  if (restored) {
    if ("result" in restored) return t(`deleted.${restored.result}`);
    return restored.again ? t("deleted.again", { time: formatTime(new Date(restored.again), timeZone) }) : t("deleted.againLater");
  }
  if (!error) return "";
  if (!(error instanceof ApiError)) return t("deleted.unknown");
  if (error.status === 409) return t("deleted.running");
  return t(error.status === 404 ? "deleted.gone" : "deleted.failed");
}

function Row({ id, url, date, timeZone }: { id: number; url: string; date: string; timeZone: string }) {
  const client = useQueryClient();
  // Set at once, so that a second click doesn't send again before the page has shown the first
  const sending = useRef(false);
  const restore = useMutation({
    mutationFn: () => restoreDeletedDay(id),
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
  const text = said(restore.data, restore.error, timeZone);
  const press = () => {
    if (done || sending.current) return;
    sending.current = true;
    restore.mutate();
  };
  return (
    <li className={card}>
      <p className="font-semibold">{t("deleted.on", { date })}</p>
      <div className="flex flex-wrap items-center justify-between gap-x-4 gap-y-2 pt-2">
        <a className={link} href={url} target="_blank" rel="noopener noreferrer">
          {t("deleted.strava")}
        </a>
        {/* Stays after it has worked, with the focus on it */}
        <button
          type="button"
          className={`${action} ${done || restore.isPending ? "opacity-60" : ""}`}
          aria-disabled={done || restore.isPending || undefined}
          aria-label={t("deleted.restoreNamed", { date })}
          onClick={press}
        >
          {t(restore.isPending ? "deleted.restoring" : "deleted.restore")}
        </button>
      </div>
      {/* There while empty, so that what comes is announced */}
      <output className={text ? "block pt-2 text-sm font-semibold" : "sr-only"}>{restore.isPending ? "" : text}</output>
      {unblocked && (
        <Link className={link} to="/import">
          {t("deleted.import")}
        </Link>
      )}
    </li>
  );
}

export function DeletedDaysPage() {
  const days = useQuery(deletedDaysQuery);
  const timeZone = useQuery(meQuery).data?.time_zone;
  const older = days.data ? days.data.total - days.data.items.length : 0;
  return (
    <Page>
      <Heading title={t("deleted.title")} className="text-2xl font-bold">
        {t("deleted.title")}
      </Heading>
      <Link className={link} to="/settings">
        {t("deleted.back")}
      </Link>
      {days.data && timeZone ? (
        days.data.total === 0 ? (
          <p className="pt-3">{t("deleted.none")}</p>
        ) : (
          <>
            <p className="pt-1 text-text-secondary">{t("deleted.intro")}</p>
            <ul>
              {days.data.items.map((day) => (
                <Row key={day.id} id={day.id} url={day.strava_url} date={formatDate(day.deleted_on, timeZone)} timeZone={timeZone} />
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
