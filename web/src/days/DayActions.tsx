/** What can be done with a day: save it as a picture, or delete it. Loaded with the day, not with the app. */
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useEffect, useId, useRef, useState } from "react";
import { useNavigate } from "react-router";

import { ApiError } from "../api/client";
import { type Day, deleteDay } from "../api/days";
import { link } from "../app/ui";
import { formatDate } from "../format";
import { t } from "../messages/delete";

const quiet = `${link} inline-flex min-h-11 cursor-pointer items-center`;
const DANGER = "var(--sl-danger-text)";
const button =
  "min-h-11 cursor-pointer rounded-lg border border-border-strong px-4 py-2 font-semibold focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-link";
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
        <p className="pt-2">{t(day.strava_url ? "delete.strava" : "delete.file")}</p>
      </div>
      <p role="alert" className={remove.isError ? "pt-2 font-semibold" : "sr-only"} style={{ color: DANGER }}>
        {remove.isError ? t(remove.error instanceof ApiError && remove.error.status === 409 ? "delete.busy" : "delete.failed") : ""}
      </p>
      <div className="flex flex-wrap items-center gap-2 pt-3">
        <button
          type="button"
          aria-disabled={busy || undefined}
          className={`${button} ${faded}`}
          style={{ color: DANGER }}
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

/** The day as a picture, made by the server. */
function Picture({ id }: { id: number }) {
  const [offline, setOffline] = useState(false);
  return (
    <div>
      {/* No `download`: the server's answer is a file anyway, and what it says instead of one is to be read */}
      <a
        className={quiet}
        href={`/activities/${id}/share-image/`}
        onClick={(event) => {
          // The browser's own page for a failed load would take the app's place
          if (!navigator.onLine) event.preventDefault();
          setOffline(!navigator.onLine);
        }}
      >
        {t("delete.picture")}
      </a>
      <output className="block">{offline ? t("delete.pictureOffline") : ""}</output>
    </div>
  );
}

export function DayActions({ day }: { day: Day }) {
  const [asking, setAsking] = useState(false);
  const opener = useRef<HTMLButtonElement>(null);
  const opened = useRef(false);
  useEffect(() => {
    if (asking) opened.current = true;
    else if (opened.current) opener.current?.focus();
  }, [asking]);
  return (
    <>
      {day.processed && <Picture id={day.id} />}
      {asking ? (
        <Question day={day} onClose={() => setAsking(false)} />
      ) : (
        <div className="pt-2">
          <button ref={opener} type="button" className={quiet} onClick={() => setAsking(true)}>
            {t("delete.open")}
          </button>
        </div>
      )}
    </>
  );
}
