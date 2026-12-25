import { useQuery, useQueryClient } from "@tanstack/react-query";
import { type MouseEvent, type ReactNode, useCallback, useEffect, useRef, useState } from "react";

import { ApiError } from "../api/client";
import { type Day, dayQuery } from "../api/days";
import { type ChangeRide, type FixRun, nearbyPistesQuery, nearbyQuery, type Ride, type Rides, ridesKey, ridesQuery, type RunPiste } from "../api/rides";
import { dangerLink, Failed, Heading, link, Loading, Page, secondary } from "../app/ui";
import { Up } from "../app/up";
import { formatDate, formatTime } from "../format";
import { beside, gradeOf, LiftSign, liftType, PisteSign, pisteName, schemeOf } from "../lines/signs";
import { t } from "../messages/fix";
import { type Entries, LiftForm } from "./LiftForm";
import { liftLabel } from "./LiftPicker";
import { type ChosenPiste, PisteForm } from "./PisteForm";
import type { FormError } from "./RideForm";
import { type Action, type Answer, type Failure, isThere, outcome, type PisteAction, pisteUndo, rideIds, sameWays, useFix, waysOf, written } from "./useFix";

/** "09:47:12", as the API takes a time: what was removed comes back at its second. */
export function timeWithSeconds(instant: string, timeZone: string): string {
  const format = new Intl.DateTimeFormat("en-GB", { timeZone, hour: "2-digit", minute: "2-digit", second: "2-digit", hourCycle: "h23" });
  return format.format(new Date(instant));
}

type Original = { liftId: number; time: string; down: boolean; at: string; uphill: boolean | null };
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
type PisteOpen = {
  kind: "piste";
  runId: number;
  from: string;
  /** The piste being changed; null when one is added. */
  item: RunPiste | null;
  chosen: ChosenPiste | null;
  error: FormError | null;
};
type Open = Form | PisteOpen | null;
/** A write as it was sent, and what to do once it is done. */
type Attempt = { key: string; action: Action; known: number[]; finish: (answer: Answer) => void };
/** Where the last change can be taken back to, and what has the focus after that. */
/** `ways`: what a run had before a piste write, to tell whether its Undo gave that. */
type Back = { write: Action; focus: string; ways?: { runId: number; ids: number[] } };

const FAILURES = {
  there: "fix.there",
  notOne: "fix.notOne",
  dayChanged: "fix.dayChanged",
  busy: "fix.busy",
  outside: "fix.cantPutBack",
  gone: "fix.gone",
  offline: "fix.offline",
  server: "fix.server",
  tooMany: "fix.tooMany",
  refused: "fix.refused",
  dayGone: "fix.gone",
} as const satisfies Record<Failure, string>;

const addId = (runId: number) => `fix-add-${runId}`;
const addPisteId = (runId: number) => `fix-add-piste-${runId}`;
const changeId = (rideId: number) => `fix-change-${rideId}`;
const pisteId = (runId: number, piste: number) => `fix-piste-${runId}-${piste}`;
const UNDO_ID = "fix-undo";

/** The run that the form belongs to now; -1 when what it changes is gone. */
function runOf(form: Form | PisteOpen, runs: FixRun[]) {
  if (form.kind === "form" && form.ride) {
    const { id } = form.ride;
    return runs.findIndex((run) => run.lifts.some(({ ride_id }) => ride_id === id));
  }
  if (form.kind === "piste" && form.item) {
    const way = form.item.piste_ids[0]!;
    return runs.findIndex((run) => run.id === form.runId && run.pistes.some((piste) => piste.piste_ids.includes(way)));
  }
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
  const [unanswered, setUnanswered] = useState<Attempt | null>(null);
  // From the send until its outcome is on the page
  const [running, setRunning] = useState(false);
  // What gets the focus once it is drawn: every change of it comes with a change of the page
  const focus = useRef<string | null>(null);
  const setFocus = (target: string) => {
    focus.current = target;
  };
  const busy = fix.busy || running;
  // Taken back only while the hook keeps it: a day changed elsewhere drops it
  const undo = fix.undo ? back : null;

  // The answer of a write is drawn a moment after it arrives: the element may not be there at once
  useEffect(() => {
    const element = focus.current ? document.getElementById(focus.current) : null;
    if (!element) return;
    element.focus();
    focus.current = null;
  });

  const runIndex = open && rides ? runOf(open, rides.runs) : -1;

  const nearbyGone = useCallback(() => void client.invalidateQueries({ queryKey: ridesKey(id), exact: true }), [client, id]);
  const choosePiste = useCallback(
    (chosen: ChosenPiste) => setOpen((now) => (now?.kind === "piste" ? { ...now, chosen, error: null } : now)),
    [],
  );
  const changeEntries = useCallback(
    (entries: Partial<Entries>) =>
      setOpen((now) => (now?.kind === "form" ? { ...now, entries: { ...now.entries, ...entries }, error: null } : now)),
    [],
  );

  const gonePage = (error: unknown) => (
    <Page>
      <Up to={`/days/${id}`} label={t("fix.back")} />
      <Failed page error={error} retry={() => void dayResult.refetch()} />
    </Page>
  );
  if (dayResult.isPending) {
    return (
      <Page up={{ to: `/days/${id}`, label: t("fix.back") }}>
        <Loading />
      </Page>
    );
  }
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

  // Read when a button is about to be used, and kept for the next time
  const soon = (run: FixRun, what: "lifts" | "pistes") =>
    void (what === "lifts" ? client.prefetchQuery(nearbyQuery(id, run.id)) : client.prefetchQuery(nearbyPistesQuery(id, run.id)));

  const showAdd = (run: FixRun) => {
    if (busy) return;
    setOpen({ kind: "form", runId: run.id, from: run.from, ride: null, entries: { lift: null, time: timeOf(run.add_at), down: false }, error: null });
  };
  const showChange = (run: FixRun, ride: Ride) => {
    if (busy || (open?.kind === "form" && open.ride?.id === ride.ride_id)) return;
    const original = { liftId: ride.lift_id, time: timeOf(ride.at), down: ride.uphill === false, at: ride.at, uphill: ride.uphill };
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
  const showPiste = (run: FixRun, item: RunPiste | null) => {
    if (busy) return;
    const way = item?.piste_ids[0];
    if (open?.kind === "piste" && open.runId === run.id && open.item?.piste_ids[0] === way) return;
    setOpen({ kind: "piste", runId: run.id, from: run.from, item, chosen: item, error: null });
  };
  const cancel = () => {
    if (busy || !rides || !open) return;
    const run = rides.runs[runOf(open, rides.runs)]!;
    if (open.kind === "piste") return close(open.item ? pisteId(run.id, open.item.piste_ids[0]!) : addPisteId(run.id));
    close(open.ride ? changeId(open.ride.id) : addId(run.id));
  };

  const formFailed = (failure: Failure, run: FixRun, last: boolean) => {
    if (failure === "there" || (failure === "gone" && open?.kind === "form" && open.ride)) {
      say(t(FAILURES[failure]));
      return close(addId(run.id));
    }
    const error: FormError =
      failure === "outside"
        ? // The last run takes a lift after it too, up to the end of the recording
          {
            field: "time",
            text: t("fix.outside", {
              from: timeOf(run.from),
              until: timeOf(last && Date.parse(day.ended_at) > Date.parse(run.until) ? day.ended_at : run.until),
            }),
          }
        : // A run that is gone, for a ride still to add: the day was analysed anew, and the entries stay
          { text: t(FAILURES[failure === "gone" ? "dayChanged" : failure]) };
    setNote(null);
    setOpen((now) => (now?.kind === "form" ? { ...now, error } : now));
  };

  /**
   * Sends one write and reports it. When its answer gets lost and the day read afterwards shows what was wanted, it
   * is reported as done. Answers why nothing was done, or null.
   */
  const attempt = async (next: Attempt) => {
    setRunning(true);
    setNote(null);
    // Sent before and never answered: what was there before it is what counts
    const earlier = unanswered?.key === next.key ? unanswered : null;
    const done = await fix.write(next.action);
    setRunning(false);
    if (!done) return null;
    if ("answer" in done) {
      setUnanswered(null);
      next.finish(done.answer);
      return null;
    }
    const unknown = done.failure === "offline" || done.failure === "server";
    const lost = earlier ?? (unknown ? next : null);
    // Only a read made after this send: an older one says nothing about it, and its revision is no use to Undo
    const arrived = lost && done.read ? landed(lost, done.read) : null;
    if (lost && arrived) {
      setUnanswered(null);
      lost.finish(arrived);
      return null;
    }
    if (unknown) setUnanswered(lost);
    return done.failure;
  };
  const landed = (sent: Attempt, now: Rides) => (written(sent.action, now) ? outcome(sent.action, now, timeOf, sent.known) : null);
  // What the open form changes is gone from the fresh runs: it has nothing left to change
  const vanished = open !== null && rides !== undefined && runIndex < 0 && !busy;
  // An answer that got lost, and a later read that shows the write. An open form settles it with its next save
  const shownSince = unanswered && (!open || vanished) && !running && rides ? landed(unanswered, rides) : null;
  if (unanswered && shownSince) {
    setUnanswered(null);
    unanswered.finish(shownSince);
  } else if (vanished) {
    setOpen(null);
    setNote({ text: t("fix.gone"), isChange: false });
  }

  const save = async () => {
    if (open?.kind !== "form" || !rides || busy) return;
    const index = runOf(open, rides.runs);
    const run = rides.runs[index]!;
    const { entries, ride: changed } = open;
    const { lift, time, down } = entries;
    const refuse = (field: "lift" | "time", text: string) => setOpen({ ...open, error: { field, text } });
    if (!lift) return refuse("lift", t("fix.noLift"));
    if (!time) return refuse("time", t("fix.noTime"));
    const what = { name: liftLabel(lift), time };
    if (!changed) {
      const body = { run_id: run.id, lift_id: lift.id, time, uphill: !down, revision: rides.revision };
      const key = `add ${lift.id} ${time} ${down}`;
      const added = ({ ride_id, revision }: Answer) => {
        keepUndo({ write: { type: "remove", rideId: ride_id!, revision }, focus: addId(run.id) });
        say(t("fix.added", what), true);
        close(addId(run.id));
      };
      if (isThere(rides, body, timeOf)) {
        const arrived = unanswered?.key === key ? landed(unanswered, rides) : null;
        if (arrived) {
          setUnanswered(null);
          return added(arrived);
        }
        say(t("fix.there"));
        return close(addId(run.id));
      }
      const failure = await attempt({ key, action: { type: "add", body }, known: rideIds(rides), finish: added });
      if (failure) formFailed(failure, run, index === rides.runs.length - 1);
      return;
    }
    const ride = run.lifts.find(({ ride_id }) => ride_id === changed.id)!;
    const { original } = changed;
    const key = `change ${ride.ride_id} ${lift.id} ${time} ${down}`;
    // A try that got no answer may have changed the ride: then what the form opened with is what there was
    const tried = unanswered?.action.type === "change" && unanswered.action.rideId === ride.ride_id ? unanswered.action.body : null;
    const lost = tried !== null;
    // Only where the ride shows what that try sent: else someone else has changed it since
    const triedTime = tried?.time != null && timeOf(ride.at) === tried.time.slice(0, 5);
    // Only what was changed here is sent: the rest may have been changed meanwhile
    const sent: Omit<ChangeRide, "revision"> = {};
    const before: Omit<ChangeRide, "revision"> = {};
    if (lift.id !== original.liftId || (lost && lift.id !== ride.lift_id)) {
      sent.lift_id = lift.id;
      before.lift_id = ride.lift_id === tried?.lift_id || ride.lift_id === lift.id ? original.liftId : ride.lift_id;
    }
    if (time !== original.time || (lost && time !== timeOf(ride.at))) {
      sent.time = time;
      before.time = timeWithSeconds(triedTime || timeOf(ride.at) === time ? original.at : ride.at, zone);
    }
    if (down !== original.down || (lost && down !== (ride.uphill === false))) {
      sent.uphill = !down;
      before.uphill = (ride.uphill === tried?.uphill || ride.uphill === !down ? original.uphill : ride.uphill) ?? true;
    }
    if (!Object.keys(sent).length) return cancel();
    const failure = await attempt({
      key,
      action: { type: "change", rideId: ride.ride_id, body: { ...sent, revision: rides.revision } },
      known: [],
      finish: ({ revision }) => {
        const write = { type: "change" as const, rideId: ride.ride_id, body: { ...before, revision } };
        keepUndo({ write, focus: changeId(ride.ride_id) });
        say(t("fix.changed", what), true);
        close(changeId(ride.ride_id));
      },
    });
    if (failure) formFailed(failure, run, index === rides.runs.length - 1);
  };

  const remove = async (run: FixRun, ride: Ride) => {
    if (!rides || busy) return;
    if (open?.kind === "form" && open.ride?.id === ride.ride_id) setOpen(null);
    const time = timeWithSeconds(ride.at, zone);
    const failure = await attempt({
      key: `remove ${ride.ride_id}`,
      action: { type: "remove", rideId: ride.ride_id, revision: rides.revision },
      known: [],
      finish: ({ revision }) => {
        const body = { run_id: run.id, lift_id: ride.lift_id, time, uphill: ride.uphill ?? true, revision };
        keepUndo({ write: { type: "add", body }, focus: addId(run.id) });
        say(t("fix.removed", { name: liftLabel(ride), time: timeOf(ride.at) }), true);
        setFocus(UNDO_ID);
      },
    });
    if (failure) say(t(FAILURES[failure]));
  };

  const savePiste = async () => {
    if (open?.kind !== "piste" || !rides || busy) return;
    const run = rides.runs[runOf(open, rides.runs)]!;
    const { item, chosen } = open;
    const refuse = (text: string) => setOpen({ ...open, error: { text } });
    if (!chosen) return refuse(t("fix.noPiste"));
    if (item && chosen === item) return cancel();
    const way = item?.piste_ids[0];
    const ids = chosen.piste_ids;
    const name = pisteName(chosen);
    const target = way === undefined ? addPisteId(run.id) : pisteId(run.id, way);
    const action: PisteAction =
      way === undefined
        ? { type: "addPiste", body: { run_id: run.id, piste_ids: ids, revision: rides.revision } }
        : { type: "swapPiste", runId: run.id, pisteId: way, body: { piste_ids: ids, revision: rides.revision } };
    const failure = await attempt({
      key: `piste ${run.id} ${way} ${ids.join()}`,
      action,
      known: [],
      finish: (answer) => {
        const write = pisteUndo(action, rides, answer);
        keepUndo(write && { write, focus: target, ways: { runId: run.id, ids: waysOf(rides, run.id) } });
        const done = t(item ? "fix.pisteChanged" : "fix.pisteAdded", { name });
        say(write ? done : `${done} ${t("fix.noUndo")}`, true);
        close(item ? pisteId(run.id, ids[0]!) : target);
      },
    });
    if (!failure) return;
    // The map was imported since the list was read
    // Reset, not invalidated: the open list holds what it first showed until its data is gone
    if (failure === "notOne") void client.resetQueries({ queryKey: nearbyPistesQuery(id, run.id).queryKey });
    const text = t(failure === "there" ? "fix.pisteThere" : failure === "gone" ? "fix.dayChanged" : FAILURES[failure]);
    setNote(null);
    setOpen((now) => (now?.kind === "piste" ? { ...now, chosen: failure === "notOne" ? null : now.chosen, error: { text } } : now));
  };

  const removePisteOf = async (run: FixRun, piste: RunPiste) => {
    if (!rides || busy) return;
    const first = piste.piste_ids[0]!;
    if (open?.kind === "piste" && open.item?.piste_ids[0] === first) setOpen(null);
    const action: PisteAction = { type: "piste", runId: run.id, pisteId: first, revision: rides.revision };
    const failure = await attempt({
      key: `removePiste ${run.id} ${first}`,
      action,
      known: [],
      finish: (answer) => {
        const write = pisteUndo(action, rides, answer)!;
        keepUndo({ write, focus: pisteId(run.id, first), ways: { runId: run.id, ids: waysOf(rides, run.id) } });
        say(t("fix.pisteRemoved", { name: pisteName(piste) }), true);
        setFocus(UNDO_ID);
      },
    });
    if (failure) say(t(FAILURES[failure]));
  };

  const takeBack = async () => {
    if (!undo || !rides || busy) return;
    const { write, focus: target, ways } = undo;
    const key = `undo ${JSON.stringify(write)}`;
    const failure = await attempt({
      key,
      action: write,
      known: unanswered?.key === key ? unanswered.known : rideIds(rides),
      finish: (answer) => {
        keepUndo(null);
        // Never "Undone" over a day that shows something else
        const wanted = outcome(write, answer, timeOf, []) && (!ways || sameWays(waysOf(answer, ways.runId), ways.ids));
        say(t(wanted ? "fix.undone" : "fix.notUndone"));
        setFocus(answer.ride_id === undefined ? target : changeId(answer.ride_id));
      },
    });
    if (!failure) return;
    // Outside its run, there already, or no piste any more: it will not be different the next time
    if (failure === "outside" || failure === "there" || failure === "notOne") keepUndo(null);
    say(t(write.type === "addPiste" && failure === "there" ? "fix.pisteThere" : FAILURES[failure]));
  };

  const areas = [...(day.area ? [day.area] : []), ...day.other_areas].map((area) => area.name);
  const title = t("day.correct");
  const date = formatDate(day.date, "UTC");
  const bar = busy && !open ? t("fix.saving") : (note?.text ?? "");
  const shown = bar !== "" || undo !== null;
  return (
    <main className="mx-auto max-w-2xl px-4 pt-4 pb-6 wrap-anywhere">
      <Up to={`/days/${id}`} label={t("fix.back")} />
      <Heading title={`${title} · ${date}`} className="text-2xl font-bold">
        {title}
      </Heading>
      <p className="text-text-muted">{[date, ...areas].join(" · ")}</p>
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
              busy={busy}
              stray={fix.stray}
              soon={(what) => soon(run, what)}
              showAdd={() => showAdd(run)}
              showChange={(ride) => showChange(run, ride)}
              remove={(ride) => void remove(run, ride)}
              showPiste={(piste) => showPiste(run, piste)}
              removePiste={(piste) => void removePisteOf(run, piste)}
              form={
                open?.kind === "form" && index === runIndex ? (
                  <LiftForm
                    key={open.ride?.id ?? "add"}
                    dayId={id}
                    run={run}
                    entries={open.entries}
                    change={changeEntries}
                    error={open.error}
                    busy={busy}
                    stray={fix.stray}
                    save={() => void save()}
                    cancel={cancel}
                    gone={nearbyGone}
                  />
                ) : open?.kind === "piste" && index === runIndex ? (
                  <PisteForm
                    key={open.item?.piste_ids[0] ?? "add"}
                    dayId={id}
                    run={run}
                    scheme={schemeOf(day.time_zone)}
                    piste={open.chosen}
                    choose={choosePiste}
                    error={open.error}
                    busy={busy}
                    stray={fix.stray}
                    save={() => void savePiste()}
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
        className={`sticky bottom-[calc(4.5rem+env(safe-area-inset-bottom))] min-[992px]:bottom-2 [main:has(form:focus-within)_&]:static ${shown ? "mt-3 flex flex-wrap items-center gap-x-3 rounded-xl border border-border-strong bg-bg-card px-3 text-sm shadow-lg" : ""}`}
      >
        <output data-outcome className={`line-clamp-4 min-w-0 flex-1 basis-40 font-semibold ${shown ? "my-2" : ""}`}>
          {bar}
        </output>
        {undo && (
          <button id={UNDO_ID} type="button" aria-disabled={busy || undefined} className={`${link} ml-auto min-w-11 justify-center text-base font-bold aria-disabled:opacity-60`} onClick={(event) => !fix.stray(event) && void takeBack()}>
            {t(note?.isChange || !bar ? "fix.undo" : "fix.undoLast")}
          </button>
        )}
      </div>
    </main>
  );
}

// On a phone Change and Remove stand at the two ends of their own line, else together. The indent under the name
// goes where large text leaves no room for it
const rowActions = "flex basis-full flex-wrap justify-between gap-x-5 gap-y-2 pl-[clamp(0px,100vw-18rem,2.125rem)] sm:ml-auto sm:basis-auto sm:justify-start sm:pl-0";
// Never broken inside a word, however large the text; a label of several words may take two lines
const rowControl = "scroll-mb-28 wrap-normal aria-disabled:opacity-60";
const rowButton = `${secondary} ${rowControl} cursor-pointer py-1 text-center`;
const removeButton = `${dangerLink} ${rowControl} cursor-pointer`;

function RunCard({
  day,
  run,
  open,
  busy,
  form,
  soon,
  showAdd,
  showChange,
  remove,
  showPiste,
  removePiste,
  stray,
}: {
  day: Day;
  run: FixRun;
  open: Open;
  busy: boolean;
  form: ReactNode;
  soon: (what: "lifts" | "pistes") => void;
  showAdd: () => void;
  showChange: (ride: Ride) => void;
  remove: (ride: Ride) => void;
  showPiste: (piste: RunPiste | null) => void;
  removePiste: (piste: RunPiste) => void;
  stray: (event: MouseEvent) => boolean;
}) {
  // Ignores the second tap of a double tap: the page has moved under the finger
  const once = (act: () => void) => (event: MouseEvent) => {
    if (!stray(event)) act();
  };
  const timeOf = (instant: string) => formatTime(instant, day.time_zone);
  const scheme = schemeOf(day.time_zone);
  const first = run.lifts[0];
  const when = first ? timeOf(first.at) : t("fix.span", { from: timeOf(run.from), until: timeOf(run.until) });
  // A ride after the run, at the end of a recording, comes after its pistes
  const later = (ride: Ride) => run.pistes.length > 0 && Date.parse(ride.at) >= Date.parse(run.until);
  const changed = open?.kind === "form" ? open.ride?.id : undefined;
  const changedPiste = open?.kind === "piste" ? open.item?.piste_ids[0] : undefined;
  const adding = form !== null && changed === undefined && changedPiste === undefined;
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
        <div className="flex flex-wrap items-center gap-x-4 gap-y-2 px-3 pt-2">
          <span className="flex min-w-0 items-start gap-2.5">
            <LiftSign lift={ride} />
            <span className="min-w-0">
              <span className="block font-semibold">{name}</span>
              <span className="block text-sm text-text-muted first-letter:uppercase">{facts.join(" · ")}</span>
            </span>
          </span>
          <span className={rowActions}>
            <button id={changeId(ride.ride_id)} type="button" className={rowButton} aria-label={t("fix.changeWhat", what)} aria-disabled={busy || undefined} onPointerEnter={() => soon("lifts")} onFocus={() => soon("lifts")} onClick={once(() => showChange(ride))}>
              {t("fix.change")}
            </button>
            <button type="button" className={removeButton} aria-label={t("fix.removeWhat", what)} aria-disabled={busy || undefined} onClick={once(() => remove(ride))}>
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
    const what = { name, time: when };
    return (
      <li key={id} data-piste>
        <div className="flex flex-wrap items-center gap-x-4 gap-y-2 px-3 pt-2">
          <span className="flex min-w-0 items-start gap-2.5">
            <PisteSign piste={piste} scheme={scheme} />
            <span className="min-w-0">
              <span className="block font-semibold">{name}</span>
              {grade && <span className="block text-sm text-text-muted">{grade}</span>}
            </span>
          </span>
          <span className={rowActions}>
            <button id={pisteId(run.id, id)} type="button" className={rowButton} aria-label={t("fix.changeWhat", what)} aria-disabled={busy || undefined} onPointerEnter={() => soon("pistes")} onFocus={() => soon("pistes")} onClick={once(() => showPiste(piste))}>
              {t("fix.change")}
            </button>
            <button type="button" className={removeButton} aria-label={t("fix.removeWhat", what)} aria-disabled={busy || undefined} onClick={once(() => removePiste(piste))}>
              {t("fix.remove")}
            </button>
          </span>
        </div>
        {form !== null && changedPiste !== undefined && piste.piste_ids.includes(changedPiste) && <div className="pt-2">{form}</div>}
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
        <div className="mt-2 flex flex-wrap gap-3 border-t border-border px-3 py-2">
          <button id={addId(run.id)} type="button" className={`${rowButton} gap-x-1`} aria-label={t("fix.addWhat", { time: when })} aria-disabled={busy || undefined} onPointerEnter={() => soon("lifts")} onFocus={() => soon("lifts")} onClick={once(showAdd)}>
            <span aria-hidden="true" className="before:content-['+']" />
            {t("fix.add")}
          </button>
          <button id={addPisteId(run.id)} type="button" className={`${rowButton} gap-x-1`} aria-label={t("fix.addPisteWhat", { time: when })} aria-disabled={busy || undefined} onPointerEnter={() => soon("pistes")} onFocus={() => soon("pistes")} onClick={once(() => showPiste(null))}>
            <span aria-hidden="true" className="before:content-['+']" />
            {t("fix.addPiste")}
          </button>
        </div>
      )}
    </li>
  );
}
