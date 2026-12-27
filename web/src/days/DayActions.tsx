/** What can be done with a day: save it as a picture, or delete it. Part of the Day page, not of the first load. */
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useEffect, useId, useRef, useState } from "react";
import { useNavigate } from "react-router";

import { ApiError } from "../api/client";
import { type Day, deleteDay } from "../api/days";
import { meQuery } from "../api/me";
import { action, danger, dangerLink, secondary } from "../app/ui";
import { formatDate } from "../format";
import { t } from "../messages/delete";

const button = `${secondary} cursor-pointer py-2`;
// Everything a day counts in, and where it is listed once it is deleted
const STALE = ["days", "areas", "passes", "imports", "deleted-days", "deleted-days-count"];

function Question({ day, onClose }: { day: Day; onClose: () => void }) {
  const client = useQueryClient();
  const navigate = useNavigate();
  const keep = useRef<HTMLButtonElement>(null);
  const question = useRef<HTMLElement>(null);
  const id = useId();
  const remove = useMutation({
    mutationFn: () =>
      deleteDay(day.id).catch((error: unknown) => {
        // Already gone, as after a second tap elsewhere
        if (!(error instanceof ApiError && error.status === 404)) throw error;
      }),
    // Without a signal it fails at once and doesn't delete later, when nobody expects it
    networkMode: "always",
    onSuccess: () => {
      // The day's own page is still up: asked again it would say the day doesn't exist
      client.removeQueries({ queryKey: ["days", day.id] });
      // What is on screen, as the list after a tap on Days meanwhile, is asked again
      for (const key of STALE) void client.resetQueries({ queryKey: [key] });
      // It may have been the last day from Polar, and with it the credit goes. Not reset: the app stands on it
      if (day.from_polar) void client.invalidateQueries({ queryKey: meQuery.queryKey });
    },
  });
  const busy = remove.isPending || remove.isSuccess;
  const close = () => {
    if (!busy) onClose();
  };
  // The safe answer has the focus
  useEffect(() => keep.current?.focus(), []);
  useEffect(() => {
    const node = question.current;
    const escape = (event: KeyboardEvent) => {
      if (event.key === "Escape") close();
    };
    node?.addEventListener("keydown", escape);
    return () => node?.removeEventListener("keydown", escape);
  });
  const faded = busy ? "opacity-60" : "";
  return (
    <section
      ref={question}
      aria-labelledby={`${id}-title`}
      aria-describedby={`${id}-text`}
      className="mt-2 rounded-xl border border-border-strong bg-bg-card p-4 text-text-primary"
    >
      <p id={`${id}-title`} className="font-bold">
        {t("delete.title", { date: formatDate(day.date, "UTC") })}
      </p>
      <div id={`${id}-text`}>
        <p className="pt-2">{t("delete.text")}</p>
        <p className="pt-2">{t(day.from_polar ? "delete.polar" : day.strava_url ? "delete.strava" : "delete.file")}</p>
      </div>
      <p role="alert" className={remove.isError ? `pt-2 font-semibold ${danger}` : "sr-only"}>
        {remove.isError ? t(remove.error instanceof ApiError && remove.error.status === 409 ? "delete.busy" : "delete.failed") : ""}
      </p>
      <div className="flex flex-wrap items-center gap-2 pt-3">
        <button
          type="button"
          aria-disabled={busy || undefined}
          className={`${button} ${danger} ${faded}`}
          onClick={() => {
            // In the day's place, so that Back doesn't show it
            if (!busy) remove.mutate(undefined, { onSuccess: () => void navigate("/", { replace: true, state: { deleted: true } }) });
          }}
        >
          {t(busy ? "delete.deleting" : "delete.yes")}
        </button>
        <button ref={keep} type="button" aria-disabled={busy || undefined} className={`${button} ${faded}`} onClick={close}>
          {t("delete.no")}
        </button>
      </div>
    </section>
  );
}

/** The day as a picture, made by the server: the page's main action, outlined where there are no rides to show. */
export function Picture({ day }: { day: Day }) {
  const [offline, setOffline] = useState(false);
  const { id } = day;
  const bare = day.runs.length === 0 || day.uncovered_start !== null;
  return (
    <div className="pt-6">
      {/* No `download`: the server's answer is a file anyway, and what it says instead of one is to be read */}
      <a
        className={`${bare ? secondary : action} gap-2 py-2 [&:not(:lang(en))]:hyphens-auto`}
        href={`/activities/${id}/share-image/`}
        onClick={(event) => {
          // The browser's own page for a failed load would take the app's place
          if (!navigator.onLine) event.preventDefault();
          setOffline(!navigator.onLine);
        }}
      >
        <svg aria-hidden="true" viewBox="0 0 24 24" className="size-5 shrink-0 fill-none stroke-current stroke-2" strokeLinecap="round" strokeLinejoin="round">
          <rect x="3" y="4" width="18" height="16" rx="2" />
          <circle cx="8.5" cy="9.5" r="1.5" />
          <path d="m4 18 5-5 4 4 3-3 4 4" />
        </svg>
        {t("delete.picture")}
      </a>
      <output className="block pt-2 empty:pt-0">{offline ? t("delete.pictureOffline") : ""}</output>
    </div>
  );
}

/** Deleting the day: the last thing on the page. */
export function DayActions({ day }: { day: Day }) {
  const [asking, setAsking] = useState(false);
  const opener = useRef<HTMLButtonElement>(null);
  const opened = useRef(false);
  useEffect(() => {
    if (asking) opened.current = true;
    else if (opened.current) opener.current?.focus();
  }, [asking]);
  return (
    <div className="mt-4 border-t border-border pt-2">
      {asking ? (
        <Question day={day} onClose={() => setAsking(false)} />
      ) : (
        <button ref={opener} type="button" className={`${dangerLink} cursor-pointer text-base`} onClick={() => setAsking(true)}>
          {t("delete.open")}
        </button>
      )}
    </div>
  );
}
