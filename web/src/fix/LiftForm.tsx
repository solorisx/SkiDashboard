import { type MouseEvent, useEffect, useId, useRef } from "react";

import type { FixRun } from "../api/rides";
import { t } from "../messages/fix";
import { LiftPicker, LiftText } from "./LiftPicker";
import { type FormError, RideForm } from "./RideForm";
import { field } from "./styles";

export type Chosen = { id: number; name: string | null; type: string | null; metres?: number; counts?: boolean };

/** What the form holds. It belongs to the page: a refetch never touches it. */
export type Entries = { lift: Chosen | null; time: string; down: boolean };

/** Lift, time and direction of one ride, in the card of its run. */
export function LiftForm({
  dayId,
  run,
  entries,
  change,
  error,
  gone,
  ...rest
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
  const time = useRef<HTMLInputElement>(null);

  useEffect(() => {
    if (error?.field === "time") time.current?.focus();
  }, [error]);

  return (
    <RideForm
      title={t("fix.which")}
      changeLabel={t("fix.changeLift")}
      chosen={entries.lift && <LiftText lift={entries.lift} />}
      renderPicker={(focus, done) => (
        <LiftPicker
          dayId={dayId}
          runId={run.id}
          start={run.start}
          focus={focus}
          gone={gone}
          choose={(lift) => {
            change({ lift });
            done();
          }}
        />
      )}
      error={error}
      errorId={`${id}-wrong`}
      {...rest}
    >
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
    </RideForm>
  );
}
