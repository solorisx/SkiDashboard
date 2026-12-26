import { type MouseEvent, type ReactNode, useEffect, useId, useRef, useState } from "react";

import type { Day } from "../api/days";
import type { FixRun, Rides } from "../api/rides";
import { action, dangerLink, link, secondary } from "../app/ui";
import { formatTime } from "../format";
import type { schemeOf } from "../lines/signs";
import { t } from "../messages/fix";
import type { Chosen } from "./LiftForm";
import { liftLabel, LiftPicker, LiftText } from "./LiftPicker";
import type { ChosenPiste } from "./PisteForm";
import { PisteTicks } from "./PistePicker";
import type { FormError } from "./RideForm";
import { field } from "./styles";
import { instantOf, lapsOf } from "./useFix";

/** What the form holds. It belongs to the page: a refetch never touches it. */
export type LapEntries = { time: string; lifts: Chosen[]; pistes: ChosenPiste[] };

const MOST_LIFTS = 3;
const DAY = 1440;
const LISTED_GAP = 15;
/** A time counts as typed this long after its last digit: "09:1" is 09:01 for a moment. */
const TYPED_MS = 600;

const minutesOf = (time: string) => Number(time.slice(0, 2)) * 60 + Number(time.slice(3));
const timeAt = (minute: number) => [Math.floor(minute / 60) % 24, minute % 60].map((part) => String(part).padStart(2, "0")).join(":");

/**
 * The minutes in which the API takes a lap (activities/ride_edits.py, _lap_minute and _check_room): from local midnight
 * before the recording to the one after it, wholly outside every run and without a ride. `own`: the lap being changed.
 */
export function freeTimes(rides: Rides, day: Pick<Day, "started_at" | "ended_at" | "time_zone">, own?: number) {
  const clock = (instant: string) => minutesOf(formatTime(instant, day.time_zone));
  const start = clock(day.started_at);
  /** Minutes by the clock since that first midnight. Rounded to a whole day, so a change of the clocks moves nothing. */
  const since = (instant: string) => {
    const minute = clock(instant);
    const passed = (Date.parse(instant) - Date.parse(day.started_at)) / 60_000;
    return minute + Math.round((start + passed - minute) / DAY) * DAY;
  };
  const end = since(day.ended_at);
  const midnight = (Math.floor(end / DAY) + 1) * DAY;
  const away = (minute: number) => Math.max(start - minute, minute - end, 0);
  /** Of the dates of the recording the one on which this time is nearest to it. */
  const nearest = (time: string) => {
    let found = minutesOf(time);
    for (let other = found + DAY; other < midnight; other += DAY) if (away(other) < away(found)) found = other;
    return found;
  };

  const laps = lapsOf(rides).filter((lap) => lap.at !== own);
  const taken = [
    ...rides.runs.map((run) => [run.started_at, run.until]),
    ...[...rides.runs, ...laps].flatMap((run) => run.lifts.map((ride) => [ride.at])),
    ...laps.map((lap) => [instantOf(lap)]),
  ]
    .map((span) => [since(span[0]!), since(span.at(-1)!)] as const)
    .toSorted((a, b) => a[0] - b[0]);
  /** The first and the last free minute of each gap. */
  const gaps: (readonly [number, number])[] = [];
  let from = 0;
  for (const [begins, ends] of [...taken, [midnight, midnight] as const]) {
    if (begins > from) gaps.push([from, begins - 1]);
    from = Math.max(from, ends + 1);
  }

  return {
    /** "before 09:12, 12:05 to 12:48, after 15:30" */
    text: gaps
      .flatMap(([first, last]) => {
        if (!first) return t("fix.lapFreeBefore", { time: timeAt(last + 1) });
        if (last === midnight - 1) return t("fix.lapFreeAfter", { time: timeAt(first - 1) });
        return last - first >= LISTED_GAP - 1 ? t("fix.lapFreeBetween", { from: timeAt(first), until: timeAt(last) }) : [];
      })
      .join(", "),
    /** Why the time can't be taken, or null. */
    wrong(time: string) {
      if (!time) return t("fix.noTime");
      const minute = nearest(time);
      if (gaps.some(([first, last]) => first <= minute && minute <= last)) return null;
      const near = [gaps.findLast(([, last]) => last < minute)?.[1], gaps.find(([first]) => first > minute)?.[0]];
      const [before, after] = near.flatMap((found) => (found === undefined ? [] : timeAt(found)));
      if (!before) return t("fix.noRoom");
      return after ? t("fix.lapTaken", { before, after }) : t("fix.lapTakenOne", { time: before });
    },
    /** The run that follows the time, else the last. */
    runAt: (time: string): FixRun => (time && rides.runs.find((run) => since(run.started_at) > nearest(time))) || rides.runs.at(-1)!,
  };
}

function Step({ title, children }: { title: string; children: ReactNode }) {
  return (
    <fieldset className="mt-3 min-w-0">
      <legend className="pb-1 text-sm font-semibold">{title}</legend>
      {children}
    </fieldset>
  );
}

/** A lap that the recording missed: about when, the lifts, the pistes. Each step opens once the one before is answered. */
export function LapForm({
  dayId,
  title,
  scheme,
  free,
  round,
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
  title: string;
  scheme: ReturnType<typeof schemeOf>;
  free: ReturnType<typeof freeTimes>;
  /** Another number after the map has changed: the pistes are listed anew. */
  round: number;
  entries: LapEntries;
  change: (entries: Partial<LapEntries>) => void;
  error: FormError | null;
  busy: boolean;
  save: () => void;
  cancel: () => void;
  gone: () => void;
  stray: (event: MouseEvent) => boolean;
}) {
  const id = useId();
  const form = useRef<HTMLFormElement>(null);
  const heading = useRef<HTMLParagraphElement>(null);
  const input = useRef<HTMLInputElement>(null);
  const { time, lifts, pistes } = entries;
  const [typed, setTyped] = useState(time);
  const [timed, setTimed] = useState(lifts.length > 0);
  // The place of the lift that is being chosen
  const [asked, setAsked] = useState<number | null>(null);
  const place = lifts.length ? asked : 0;
  // What gets the focus once it is drawn
  const focus = useRef<string | null>(null);

  useEffect(() => {
    // Not in jsdom
    form.current?.scrollIntoView?.({ block: "nearest" });
    heading.current?.focus({ preventScroll: true });
  }, []);
  useEffect(() => {
    if (error?.field === "time") input.current?.focus();
  }, [error]);
  useEffect(() => {
    if (focus.current) document.getElementById(focus.current)?.focus();
    focus.current = null;
  });
  useEffect(() => {
    const timer = setTimeout(() => setTyped(time), TYPED_MS);
    return () => clearTimeout(timer);
  }, [time]);
  useEffect(() => {
    const node = form.current;
    const escape = (event: KeyboardEvent) => {
      if (event.key === "Escape") cancel();
    };
    node?.addEventListener("keydown", escape);
    return () => node?.removeEventListener("keydown", escape);
  });

  const taken = typed && typed === time ? free.wrong(typed) : null;
  // It stays open while the time is changed
  if (!timed && typed && typed === time && !taken) setTimed(true);
  const wrongTime = error?.field === "time" ? error.text : taken;
  const run = free.runAt(typed);
  const ready = lifts.length > 0 && place === null;
  const liftId = (index: number) => `${id}-lift-${index}`;
  const moreId = `${id}-more`;
  const dimmed = busy ? "opacity-60" : "";
  const cancelButton = (
    <button type="button" aria-disabled={busy || undefined} className={`${secondary} scroll-mb-28 ${dimmed}`} onClick={cancel}>
      {t("fix.cancel")}
    </button>
  );
  return (
    <form
      ref={form}
      noValidate
      aria-labelledby={`${id}-title`}
      onSubmit={(event) => {
        event.preventDefault();
        if (ready) save();
        else setTyped(time);
      }}
      // The form opens under the finger: the second tap of a double tap must not tick, choose or save anything
      onClickCapture={(event) => {
        if (!stray(event)) return;
        event.preventDefault();
        event.stopPropagation();
      }}
      className="scroll-mb-28 border-t border-border bg-bg-subtle px-3 py-3"
    >
      {/* A list can be long: until there is something to save, Cancel stands above it */}
      <div className="flex flex-wrap items-center justify-between gap-x-4">
        <p ref={heading} id={`${id}-title`} tabIndex={-1} className="font-bold outline-hidden">
          {title}
        </p>
        {!ready && cancelButton}
      </div>
      <Step title={t("fix.lapWhen")}>
        <input
          ref={input}
          type="time"
          aria-label={t("fix.time")}
          value={time}
          onChange={(event) => change({ time: event.target.value })}
          onBlur={() => setTyped(time)}
          aria-invalid={wrongTime !== null || undefined}
          aria-describedby={`${id}-wrong ${id}-free`}
          className={`${field} max-w-40 tabular-nums`}
        />
        <p role="alert" id={`${id}-wrong`} className={`text-sm font-semibold text-danger-text ${wrongTime ? "pt-1" : ""}`}>
          {wrongTime}
        </p>
        <p id={`${id}-free`} className="pt-1 text-sm text-text-muted">
          {t("fix.lapFree", { times: free.text })}
        </p>
      </Step>
      {timed && (
        <Step title={t("fix.which")}>
          {lifts.some((_, index) => index !== place) && (
            <ol className="divide-y divide-border rounded-lg border border-border bg-bg-card">
              {lifts.map((lift, index) => {
                const what = { number: index + 1, name: liftLabel(lift) };
                // By place: the same lift can be taken twice
                return index === place ? null : (
                  <li key={index} data-chosen className="flex flex-wrap items-center gap-x-5 px-3 py-2">
                    <LiftText lift={lift} />
                    <span className="ml-auto flex flex-wrap gap-x-5">
                      <button
                        id={liftId(index)}
                        type="button"
                        aria-label={t("fix.lapChangeLift", what)}
                        className={`${link} scroll-mb-28`}
                        onClick={() => setAsked(index)}
                      >
                        {t("fix.change")}
                      </button>
                      <button
                        type="button"
                        aria-label={t("fix.lapTakeOutLift", what)}
                        className={`${dangerLink} scroll-mb-28`}
                        onClick={() => {
                          // Without the last one the search is there again
                          setAsked(lifts.length > 1 ? null : 0);
                          change({ lifts: lifts.toSpliced(index, 1) });
                          focus.current = moreId;
                        }}
                      >
                        {t("fix.lapTakeOut")}
                      </button>
                    </span>
                  </li>
                );
              })}
            </ol>
          )}
          {place !== null && (
            <>
              {lifts.length > 0 && (
                <button
                  type="button"
                  className={link}
                  onClick={() => {
                    setAsked(null);
                    focus.current = place < lifts.length ? liftId(place) : moreId;
                  }}
                >
                  {t("fix.lapKeepLifts")}
                </button>
              )}
              <LiftPicker
                key={place}
                dayId={dayId}
                runId={run.id}
                start={run.start}
                focus={asked !== null}
                gone={gone}
                choose={(lift) => {
                  change({ lifts: lifts.toSpliced(place, 1, lift) });
                  setAsked(null);
                  focus.current = liftId(place);
                }}
              />
            </>
          )}
          {ready && lifts.length < MOST_LIFTS && (
            <button id={moreId} type="button" className={`${secondary} mt-2 scroll-mb-28`} onClick={() => setAsked(lifts.length)}>
              {t("fix.lapNextLift")}
            </button>
          )}
        </Step>
      )}
      {ready && (
        <>
          <Step title={t("fix.lapPistes")}>
            <p className="text-sm text-text-muted">{t("fix.lapPistesHint")}</p>
            <PisteTicks
              key={`${lifts.at(-1)!.id} ${round}`}
              dayId={dayId}
              liftId={lifts.at(-1)!.id}
              scheme={scheme}
              start={run.start}
              ticked={pistes}
              change={(ticked) => change({ pistes: ticked })}
              gone={gone}
            />
          </Step>
          <p className="pt-3 text-sm text-text-muted">{t("fix.lapCounts")}</p>
        </>
      )}
      <p role="alert" data-wrong className={`text-sm font-semibold text-danger-text ${error && !error.field ? "pt-2" : ""}`}>
        {error && !error.field ? error.text : null}
      </p>
      {ready && (
        <div className="flex flex-wrap items-center gap-2 pt-3">
          <button type="submit" aria-disabled={busy || undefined} className={`${action} scroll-mb-28 ${dimmed}`}>
            {t(busy ? "fix.saving" : "fix.save")}
          </button>
          {cancelButton}
        </div>
      )}
    </form>
  );
}
