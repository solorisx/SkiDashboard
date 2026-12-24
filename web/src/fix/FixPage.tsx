import { useQuery, useQueryClient } from "@tanstack/react-query";
import { type KeyboardEvent, type MouseEvent, type ReactNode, useCallback, useEffect, useRef, useState } from "react";
import { Link } from "react-router";

import { ApiError } from "../api/client";
import { type Day, dayQuery } from "../api/days";
import { type ChangeRide, type FixRun, type Ride, type Rides, ridesKey, ridesQuery, type RunPiste } from "../api/rides";
import { Failed, Heading, link, Loading, Page } from "../app/ui";
import { formatDate, formatTime } from "../format";
import { beside, gradeOf, LiftSign, liftType, PisteSign, pisteName, schemeOf } from "../lines/signs";
import { t } from "../messages/fix";
import { type Entries, type FormError, LiftForm } from "./LiftForm";
import { liftLabel } from "./LiftPicker";
import { type Failure, isThere, type Undo, useFix } from "./useFix";

/** "09:47:12", as the API takes a time: what was removed comes back at its second. */
export function timeWithSeconds(instant: string, timeZone: string): string {
  const format = new Intl.DateTimeFormat("en-GB", { timeZone, hour: "2-digit", minute: "2-digit", second: "2-digit", hourCycle: "h23" });
  return format.format(new Date(instant));
}

type Original = { liftId: number; time: string; down: boolean };
type Form = {
  kind: "form";
  runId: number;
  /** Finds the run again after the day was analysed anew, which gives it another id. */
  from: string;
  /** The ride being changed; null when one is added. */
  ride: { id: number; original: Original } | null;
  entries: Entries;
  error: FormError | null;
};
type Open = Form | { kind: "ask"; runId: number; pisteId: number } | null;
/** Where the last change can be taken back to, and what has the focus after that. */
type Back = { write: Undo; focus: string };

const FAILURES = {
  there: "fix.there",
  dayChanged: "fix.dayChanged",
  busy: "fix.busy",
  outside: "fix.cantPutBack",
  gone: "fix.gone",
  offline: "fix.offline",
  server: "fix.server",
  refused: "fix.refused",
  dayGone: "fix.gone",
} as const satisfies Record<Failure, string>;

const addId = (runId: number) => `fix-add-${runId}`;
const changeId = (rideId: number) => `fix-change-${rideId}`;
const pisteId = (runId: number, piste: number) => `fix-piste-${runId}-${piste}`;
const UNDO_ID = "fix-undo";

/** The run that the form belongs to now; -1 when the ride it changes is gone. */
function runOf(form: Form, runs: FixRun[]) {
  const { ride } = form;
  if (ride) return runs.findIndex((run) => run.lifts.some(({ ride_id }) => ride_id === ride.id));
  const found = runs.findIndex((run) => run.id === form.runId);
  if (found >= 0) return found;
  return Math.max(0, runs.findLastIndex((run) => Date.parse(run.from) <= Date.parse(form.from)));
}

export function FixPage({ id }: { id: number }) {
  const client = useQueryClient();
  const dayResult = useQuery(dayQuery(id));
  const day = dayResult.data;
  const zone = day?.time_zone ?? "UTC";
  const timeOf = (instant: string) => formatTime(instant, zone);
  const fixable = Boolean(day?.processed && !day.uncovered_start);
  const result = useQuery({ ...ridesQuery(id), enabled: fixable });
  const rides = result.data;
  const fix = useFix(id, timeOf);
  const [open, setOpen] = useState<Open>(null);
  const [note, setNote] = useState<{ text: string; isChange: boolean } | null>(null);
  const [back, setBack] = useState<Back | null>(null);
  // What gets the focus once it is drawn: every change of it comes with a change of the page
  const focus = useRef<string | null>(null);
  const setFocus = (target: string) => {
    focus.current = target;
  };
  // Taken back only while the hook keeps it: a day changed elsewhere drops it
  const undo = fix.undo ? back : null;

  // The answer of a write is drawn a moment after it arrives: the element may not be there at once
  useEffect(() => {
    const element = focus.current ? document.getElementById(focus.current) : null;
    if (!element) return;
    element.focus();
    focus.current = null;
  });

  const runIndex = open?.kind === "form" && rides ? runOf(open, rides.runs) : -1;
  // The ride being changed is gone from the fresh runs: its form has nothing left to change
  if (open?.kind === "form" && rides && runIndex < 0 && !fix.busy) {
    setOpen(null);
    setNote({ text: t("fix.gone"), isChange: false });
  }

  const nearbyGone = useCallback(() => void client.invalidateQueries({ queryKey: ridesKey(id), exact: true }), [client, id]);
  const changeEntries = useCallback(
    (entries: Partial<Entries>) =>
      setOpen((now) => (now?.kind === "form" ? { ...now, entries: { ...now.entries, ...entries }, error: null } : now)),
    [],
  );

  const gonePage = (error: unknown) => (
    <Page>
      <Failed page error={error} retry={() => void dayResult.refetch()} />
    </Page>
  );
  if (dayResult.isPending) return <Loading />;
  if (!day) return gonePage(dayResult.error);
  if (fix.dayGone) return gonePage(dayResult.error ?? new ApiError(404));

  const keepUndo = (next: Back | null) => {
    setBack(next);
    fix.setUndo(next?.write ?? null);
  };
  const say = (text: string, isChange = false) => setNote({ text, isChange });
  const close = (target: string) => {
    setOpen(null);
    setFocus(target);
  };

  const showAdd = (run: FixRun) => {
    if (fix.busy) return;
    setOpen({ kind: "form", runId: run.id, from: run.from, ride: null, entries: { lift: null, time: timeOf(run.add_at), down: false }, error: null });
  };
  const showChange = (run: FixRun, ride: Ride) => {
    if (fix.busy || (open?.kind === "form" && open.ride?.id === ride.ride_id)) return;
    const original = { liftId: ride.lift_id, time: timeOf(ride.at), down: ride.uphill === false };
    const lift = { id: ride.lift_id, name: ride.name, type: ride.type };
    setOpen({
      kind: "form",
      runId: run.id,
      from: run.from,
      ride: { id: ride.ride_id, original },
      entries: { lift, time: original.time, down: original.down },
      error: null,
    });
  };
  const cancel = () => {
    if (fix.busy || !rides || !open) return;
    if (open.kind === "ask") return close(pisteId(open.runId, open.pisteId));
    close(open.ride ? changeId(open.ride.id) : addId(rides.runs[runOf(open, rides.runs)]!.id));
  };

  const formFailed = (failure: Failure, run: FixRun) => {
    if (failure === "there" || (failure === "gone" && open?.kind === "form" && open.ride)) {
      say(t(FAILURES[failure]));
      return close(addId(run.id));
    }
    const error: FormError =
      failure === "outside"
        ? { field: "time", text: t("fix.outside", { from: timeOf(run.from), until: timeOf(run.until) }) }
        : // A run that is gone, for a ride still to add: the day was analysed anew, and the entries stay
          { text: t(FAILURES[failure === "gone" ? "dayChanged" : failure]) };
    setNote(null);
    setOpen((now) => (now?.kind === "form" ? { ...now, error } : now));
  };

  const save = async () => {
    if (open?.kind !== "form" || !rides || fix.busy) return;
    const run = rides.runs[runOf(open, rides.runs)]!;
    const { entries, ride: changed } = open;
    const { lift, time, down } = entries;
    const refuse = (field: "lift" | "time", text: string) => setOpen({ ...open, error: { field, text } });
    if (!lift) return refuse("lift", t("fix.noLift"));
    if (!time) return refuse("time", t("fix.noTime"));
    const what = { name: liftLabel(lift), time };
    if (!changed) {
      const body = { run_id: run.id, lift_id: lift.id, time, uphill: !down, revision: rides.revision };
      if (isThere(rides, body, timeOf)) {
        say(t("fix.there"));
        return close(addId(run.id));
      }
      const done = await fix.write({ type: "add", body });
      if (!done) return;
      if ("failure" in done) return formFailed(done.failure, run);
      const { ride_id, revision } = done.answer as Rides & { ride_id: number };
      keepUndo({ write: { type: "remove", rideId: ride_id, revision }, focus: addId(run.id) });
      say(t("fix.added", what), true);
      return close(addId(run.id));
    }
    const ride = run.lifts.find(({ ride_id }) => ride_id === changed.id)!;
    // Only what was changed here is sent: the rest may have been changed meanwhile
    const sent: Omit<ChangeRide, "revision"> = {};
    const before: Omit<ChangeRide, "revision"> = {};
    if (lift.id !== changed.original.liftId) [sent.lift_id, before.lift_id] = [lift.id, ride.lift_id];
    if (time !== changed.original.time) [sent.time, before.time] = [time, timeWithSeconds(ride.at, zone)];
    if (down !== changed.original.down) [sent.uphill, before.uphill] = [!down, ride.uphill ?? true];
    if (!Object.keys(sent).length) return cancel();
    const done = await fix.write({ type: "change", rideId: ride.ride_id, body: { ...sent, revision: rides.revision } });
    if (!done) return;
    if ("failure" in done) return formFailed(done.failure, run);
    const write = { type: "change" as const, rideId: ride.ride_id, body: { ...before, revision: done.answer.revision } };
    keepUndo({ write, focus: changeId(ride.ride_id) });
    say(t("fix.changed", what), true);
    close(changeId(ride.ride_id));
  };

  const remove = async (run: FixRun, ride: Ride) => {
    if (!rides || fix.busy || fix.settling()) return;
    if (open?.kind === "form" && open.ride?.id === ride.ride_id) setOpen(null);
    setNote(null);
    const done = await fix.write({ type: "remove", rideId: ride.ride_id, revision: rides.revision });
    if (!done) return;
    if ("failure" in done) return say(t(FAILURES[done.failure]));
    const time = timeWithSeconds(ride.at, zone);
    const body = { run_id: run.id, lift_id: ride.lift_id, time, uphill: ride.uphill ?? true, revision: done.answer.revision };
    keepUndo({ write: { type: "add", body }, focus: addId(run.id) });
    say(t("fix.removed", { name: liftLabel(ride), time: timeOf(ride.at) }), true);
    setFocus(UNDO_ID);
  };

  const removePisteOf = async (run: FixRun, piste: RunPiste) => {
    if (!rides || fix.busy || fix.settling()) return;
    setNote(null);
    const done = await fix.write({ type: "piste", runId: run.id, pisteId: piste.piste_ids[0]!, revision: rides.revision });
    if (!done) return;
    if ("failure" in done) {
      say(t(FAILURES[done.failure]));
      return close(pisteId(run.id, piste.piste_ids[0]!));
    }
    // A piste can't be added back, and the change before it can't be taken back past it
    keepUndo(null);
    say(t("fix.pisteRemoved", { name: pisteName(piste) }));
    close(addId(run.id));
  };

  const takeBack = async () => {
    if (!undo || fix.busy || fix.settling()) return;
    setNote(null);
    const done = await fix.write(undo.write);
    if (!done) return;
    if ("failure" in done) {
      const { failure } = done;
      // Outside its run, or there already: it will not be different the next time
      if (failure === "outside" || failure === "there") keepUndo(null);
      return say(t(FAILURES[failure]));
    }
    keepUndo(null);
    say(t("fix.undone"));
    const restored = (done.answer as Rides & { ride_id?: number }).ride_id;
    setFocus(restored === undefined ? undo.focus : changeId(restored));
  };

  const areas = [...(day.area ? [day.area] : []), ...day.other_areas].map((area) => area.name);
  const title = t("day.correct");
  const date = formatDate(day.date, "UTC");
  const bar = fix.busy && open?.kind !== "form" ? t("fix.saving") : (note?.text ?? "");
  const shown = bar !== "" || undo !== null;
  return (
    <main className="mx-auto max-w-2xl px-4 pt-4 pb-6 wrap-anywhere">
      <Heading title={`${title} · ${date}`} className="text-2xl font-bold">
        {title}
      </Heading>
      <p className="text-text-muted">{[date, ...areas].join(" · ")}</p>
      <Link to={`/days/${id}`} className={link}>
        {t("fix.back")}
      </Link>
      {day.uncovered_start ? (
        <p className="pt-2">{t("fix.uncovered")}</p>
      ) : !day.processed ? (
        <p className="pt-2">{t("fix.processing")}</p>
      ) : !rides ? (
        result.isError ? (
          <Failed error={result.error} retry={() => void result.refetch()} />
        ) : (
          <Loading />
        )
      ) : rides.runs.length === 0 ? (
        <p className="pt-2">{t("fix.noRuns")}</p>
      ) : (
        <ol className="space-y-3 pt-2">
          {rides.runs.map((run, index) => (
            // By place, not by id: a day analysed anew must not take the open form away
            <RunCard
              key={index}
              day={day}
              run={run}
              open={open}
              busy={fix.busy}
              showAdd={() => showAdd(run)}
              showChange={(ride) => showChange(run, ride)}
              remove={(ride) => void remove(run, ride)}
              ask={(piste) => {
                if (!fix.busy) setOpen({ kind: "ask", runId: run.id, pisteId: piste.piste_ids[0]! });
              }}
              removePiste={(piste) => void removePisteOf(run, piste)}
              cancel={cancel}
              form={
                open?.kind === "form" && index === runIndex ? (
                  <LiftForm
                    key={open.ride?.id ?? "add"}
                    dayId={id}
                    run={run}
                    entries={open.entries}
                    change={changeEntries}
                    error={open.error}
                    busy={fix.busy}
                    save={() => void save()}
                    cancel={cancel}
                    gone={nearbyGone}
                  />
                ) : null
              }
            />
          ))}
        </ol>
      )}
      {/* In the page, above the tab bar while there is more below; out of the way while a form is used. The output is
          there before it says anything */}
      <div
        data-bar
        className={`sticky bottom-[calc(4.5rem+env(safe-area-inset-bottom))] min-[992px]:bottom-2 [main:has(:is(form,fieldset):focus-within)_&]:static ${shown ? "mt-3 flex flex-wrap items-center gap-x-3 rounded-xl border border-border-strong bg-bg-card px-3 text-sm shadow-lg" : ""}`}
      >
        <output data-outcome className={`line-clamp-4 min-w-0 flex-1 basis-40 font-semibold ${shown ? "my-2" : ""}`}>
          {bar}
        </output>
        {undo && (
          <button id={UNDO_ID} type="button" aria-disabled={fix.busy || undefined} className={`${link} ml-auto min-w-11 justify-center text-base font-bold`} onClick={(event) => event.detail < 2 && void takeBack()}>
            {t(note?.isChange || !bar ? "fix.undo" : "fix.undoLast")}
          </button>
        )}
      </div>
    </main>
  );
}

const rowActions = "flex basis-full gap-x-5 pl-[2.125rem] sm:ml-auto sm:basis-auto sm:pl-0";
const quietLink = `${link} scroll-mb-28`;

/** Ignores the second click of a double click: the page has moved on under it. */
const once = (act: () => void) => (event: MouseEvent) => {
  if (event.detail < 2) act();
};
const onEscape = (act: () => void) => (event: KeyboardEvent) => {
  if (event.key === "Escape") act();
};

function RunCard({
  day,
  run,
  open,
  busy,
  form,
  showAdd,
  showChange,
  remove,
  ask,
  removePiste,
  cancel,
}: {
  day: Day;
  run: FixRun;
  open: Open;
  busy: boolean;
  form: ReactNode;
  showAdd: () => void;
  showChange: (ride: Ride) => void;
  remove: (ride: Ride) => void;
  ask: (piste: RunPiste) => void;
  removePiste: (piste: RunPiste) => void;
  cancel: () => void;
}) {
  const timeOf = (instant: string) => formatTime(instant, day.time_zone);
  const scheme = schemeOf(day.time_zone);
  const first = run.lifts[0];
  const when = first ? timeOf(first.at) : t("fix.span", { from: timeOf(run.from), until: timeOf(run.until) });
  // A ride after the run, at the end of a recording, comes after its pistes
  const later = (ride: Ride) => run.pistes.length > 0 && Date.parse(ride.at) >= Date.parse(run.until);
  const changed = open?.kind === "form" ? open.ride?.id : undefined;
  const adding = form !== null && changed === undefined;
  const liftRow = (ride: Ride) => {
    const name = liftLabel(ride);
    const what = { name, time: timeOf(ride.at) };
    const facts = [
      liftType(ride).text,
      run.lifts.length > 1 && timeOf(ride.at),
      ride.uphill === false && t("fix.down"),
      ride.corrected && t("fix.corrected"),
    ].filter(Boolean);
    return (
      <li key={ride.ride_id} data-ride>
        <div className="flex flex-wrap items-center gap-x-4 px-3 pt-2">
          <span className="flex min-w-0 items-start gap-2.5">
            <LiftSign lift={ride} />
            <span className="min-w-0">
              <span className="block font-semibold">{name}</span>
              <span className="block text-sm text-text-muted first-letter:uppercase">{facts.join(" · ")}</span>
            </span>
          </span>
          <span className={rowActions}>
            <button id={changeId(ride.ride_id)} type="button" className={quietLink} aria-label={t("fix.changeWhat", what)} onClick={() => showChange(ride)}>
              {t("fix.change")}
            </button>
            <button type="button" className={quietLink} aria-label={t("fix.removeWhat", what)} aria-disabled={busy || undefined} onClick={once(() => remove(ride))}>
              {t("fix.remove")}
            </button>
          </span>
        </div>
        {changed === ride.ride_id && <div className="pt-2">{form}</div>}
      </li>
    );
  };

  const pisteRow = (piste: RunPiste) => {
    const name = pisteName(piste);
    const id = piste.piste_ids[0]!;
    const grade = beside(gradeOf(piste.difficulty, scheme).text, piste);
    const asking = open?.kind === "ask" && open.runId === run.id && open.pisteId === id;
    return (
      <li key={id} data-piste>
        <div className="flex flex-wrap items-center gap-x-4 px-3 pt-2">
          <span className="flex min-w-0 flex-1 basis-40 items-start gap-2.5">
            <PisteSign piste={piste} scheme={scheme} />
            <span className="min-w-0">
              <span className="block font-semibold">{name}</span>
              {grade && <span className="block text-sm text-text-muted">{grade}</span>}
            </span>
          </span>
          {!asking && (
            <span className="ml-auto flex">
              <button id={pisteId(run.id, id)} type="button" className={quietLink} aria-label={t("fix.removeWhat", { name, time: when })} onClick={() => ask(piste)}>
                {t("fix.remove")}
              </button>
            </span>
          )}
        </div>
        {asking && (
          <fieldset aria-label={t("fix.removeWhat", { name, time: when })} className="mt-2 border-t border-border bg-bg-subtle px-3 py-2">
            <p id={`${pisteId(run.id, id)}-ask`} className="font-semibold">
              {t("fix.askPiste", { name })}
            </p>
            <div className="flex flex-wrap gap-x-5">
              <button type="button" className={quietLink} onKeyDown={onEscape(cancel)} aria-disabled={busy || undefined} aria-describedby={`${pisteId(run.id, id)}-ask`} onClick={once(() => removePiste(piste))}>
                {t("fix.remove")}
              </button>
              <button
                type="button"
                className={quietLink}
                aria-describedby={`${pisteId(run.id, id)}-ask`}
                ref={(node) => node?.focus()}
                onKeyDown={onEscape(cancel)}
                onClick={cancel}
              >
                {t("fix.keep")}
              </button>
            </div>
          </fieldset>
        )}
      </li>
    );
  };

  return (
    <li data-run className="overflow-clip rounded-xl border border-border bg-bg-card">
      <h2 className="px-3 pt-2 text-sm font-semibold text-text-muted tabular-nums">
        <span className="sr-only">{t("fix.run", { time: when })}</span>
        <span aria-hidden="true">{when}</span>
      </h2>
      {run.lifts.length + run.pistes.length === 0 ? (
        <p className="px-3 pt-1 pb-1">{t("fix.nothing")}</p>
      ) : (
        <ul>
          {run.lifts.filter((ride) => !later(ride)).map(liftRow)}
          {run.pistes.map(pisteRow)}
          {run.lifts.filter(later).map(liftRow)}
        </ul>
      )}
      {adding ? (
        <div className="pt-2">{form}</div>
      ) : (
        <div className="mt-1 border-t border-border px-3">
          <button id={addId(run.id)} type="button" className={`${link} scroll-mb-28 gap-x-1`} aria-label={t("fix.addWhat", { time: when })} onClick={showAdd}>
            <span aria-hidden="true" className="before:content-['+']" />
            {t("fix.add")}
          </button>
        </div>
      )}
    </li>
  );
}
