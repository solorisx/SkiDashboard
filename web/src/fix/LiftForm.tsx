import { type FormEvent, type MouseEvent, useCallback, useEffect, useId, useRef, useState } from "react";

import type { FixRun, NearbyLift } from "../api/rides";
import { action, link } from "../app/ui";
import { t } from "../messages/fix";
import { LiftPicker, LiftText } from "./LiftPicker";
import { field, secondary } from "./styles";

export type Chosen = { id: number; name: string | null; type: string | null; metres?: number; counts?: boolean };

/** What the form holds. It belongs to the page: a refetch never touches it. */
export type Entries = { lift: Chosen | null; time: string; down: boolean };

export type FormError = { field?: "lift" | "time"; text: string };

/** Lift, time and direction of one ride, in the card of its run. */
export function LiftForm({
  dayId,
  run,
  entries,
  change,
  error,
  busy,
  save,
  cancel,
  gone,
  stray,
}: {
  dayId: number;
  run: FixRun;
  entries: Entries;
  change: (entries: Partial<Entries>) => void;
  error: FormError | null;
  busy: boolean;
  save: () => void;
  cancel: () => void;
  gone: () => void;
  stray: (event: MouseEvent) => boolean;
}) {
  const id = useId();
  const form = useRef<HTMLFormElement>(null);
  const title = useRef<HTMLParagraphElement>(null);
  const time = useRef<HTMLInputElement>(null);
  const liftButton = useRef<HTMLButtonElement>(null);
  const [picking, setPicking] = useState(!entries.lift);
  // The picker was opened from the chosen lift, or closed by a choice: the focus follows
  const [asked, setAsked] = useState(false);

  useEffect(() => {
    // Not in jsdom
    form.current?.scrollIntoView?.({ block: "nearest" });
    title.current?.focus({ preventScroll: true });
  }, []);

  useEffect(() => {
    if (asked && !picking) liftButton.current?.focus();
  }, [asked, picking]);

  useEffect(() => {
    if (error?.field === "time") time.current?.focus();
  }, [error]);

  useEffect(() => {
    const node = form.current;
    const escape = (event: KeyboardEvent) => {
      if (event.key === "Escape") cancel();
    };
    node?.addEventListener("keydown", escape);
    return () => node?.removeEventListener("keydown", escape);
  });

  const choose = useCallback(
    (lift: NearbyLift) => {
      change({ lift });
      setAsked(true);
      setPicking(false);
    },
    [change],
  );
  const submit = (event: FormEvent) => {
    event.preventDefault();
    save();
  };
  const dimmed = busy ? "opacity-60" : "";
  return (
    <form ref={form} noValidate aria-labelledby={`${id}-title`} onSubmit={submit} className="scroll-mb-28 border-t border-border bg-bg-subtle px-3 py-3">
      <p ref={title} id={`${id}-title`} tabIndex={-1} className="pb-2 font-bold outline-hidden">
        {t("fix.which")}
      </p>
      {picking || !entries.lift ? (
        <LiftPicker dayId={dayId} runId={run.id} start={run.start} choose={choose} focus={asked} gone={gone} />
      ) : (
        <div className="flex flex-wrap items-center justify-between gap-x-4 rounded-lg border border-border bg-bg-card px-3 py-2">
          <LiftText lift={entries.lift} />
          <button
            ref={liftButton}
            type="button"
            aria-label={t("fix.changeLift")}
            className={`${link} ml-auto`}
            onClick={() => {
              setAsked(true);
              setPicking(true);
            }}
          >
            {t("fix.change")}
          </button>
        </div>
      )}
      <div className="flex flex-wrap items-end gap-x-6 gap-y-1 pt-3">
        <label className="block min-w-0 max-w-full basis-40">
          <span className="block pb-1 text-sm font-semibold">{t("fix.time")}</span>
          <input
            ref={time}
            type="time"
            value={entries.time}
            onChange={(event) => change({ time: event.target.value })}
            aria-invalid={error?.field === "time" || undefined}
            aria-describedby={error?.field === "time" ? `${id}-wrong` : undefined}
            className={`${field} tabular-nums`}
          />
        </label>
        <label className="flex min-h-11 items-center gap-x-2">
          <input
            type="checkbox"
            checked={entries.down}
            onChange={(event) => change({ down: event.target.checked })}
            className="size-5 shrink-0"
            style={{ accentColor: "var(--sl-link)" }}
          />
          {t("fix.downBox")}
        </label>
      </div>
      <p role="alert" id={`${id}-wrong`} className={`text-sm font-semibold ${error ? "pt-2" : ""}`} style={{ color: "var(--sl-danger-text)" }}>
        {error?.text}
      </p>
      <div className="flex flex-wrap items-center gap-2 pt-3">
        <button
          type="submit"
          aria-disabled={busy || undefined}
          className={`${action} scroll-mb-28 ${dimmed}`}
          // Never held back: its entries are made by hand. Noted, for what comes under the finger after the answer
          onClick={(event) => void stray(event)}
        >
          {t(busy ? "fix.saving" : "fix.save")}
        </button>
        <button type="button" aria-disabled={busy || undefined} className={`${secondary} scroll-mb-28 ${dimmed}`} onClick={cancel}>
          {t("fix.cancel")}
        </button>
      </div>
    </form>
  );
}
