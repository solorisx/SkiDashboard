import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Fragment, type MouseEvent, type ReactNode, useCallback, useEffect, useRef, useState } from "react";

import { ApiError } from "../api/client";
import { type Day, dayQuery } from "../api/days";
import { type AddedLap, type ChangeRide, type FixRun, type LapBody, liftPistesKey, nearbyPistesQuery, nearbyQuery, type Ride, type Rides, ridesKey, ridesQuery, type RunPiste } from "../api/rides";
import { dangerLink, Failed, Heading, link, Loading, Page, secondary } from "../app/ui";
import { Up } from "../app/up";
import { formatDate, formatTime, formatTimeWithSeconds } from "../format";
import { beside, gradeOf, LiftSign, liftType, PisteSign, pisteName, schemeOf } from "../lines/signs";
import { t } from "../messages/fix";
import { LapCard, lapId } from "./LapCard";
import { freeTimes, type LapEntries, LapForm } from "./LapForm";
import { type Entries, LiftForm } from "./LiftForm";
import { liftLabel } from "./LiftPicker";
import { type ChosenPiste, PisteForm } from "./PisteForm";
import type { FormError } from "./RideForm";
import { type Action, type Answer, bodyOf, type Failure, instantOf, isThere, type LapAction, lapAs, lapsOf, lapUndo, outcome, type PisteAction, pisteUndo, rideIds, sameIds, useFix, waysOf, written } from "./useFix";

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
type LapOpen = {
  kind: "lap";
  /** The lap being changed, as it was; null when one is added. */
  lap: AddedLap | null;
  entries: LapEntries;
  /** Counts how often the map has changed. */
  round: number;
  /** Tells this form from one opened before or after it, also once it goes on as the change of a lap it has added. */
  form: number;
  /** An earlier try of it, without pistes, whose lifts stand with a run: `rides`. `was`: the lap that it changed. */
  loose?: { time: string; rides: number[]; was: AddedLap | null } | undefined;
  error: FormError | null;
};
type Open = Form | PisteOpen | LapOpen | null;
/** A write as it was sent, and what to do once it is done. */
type Attempt = {
  key: string;
  action: Action;
  known: number[];
  /** `stays`: the form goes on. */
  finish: (answer: Answer, stays?: boolean) => void;
  form?: number;
  older?: Attempt | null;
};
/** A lap's tries that got no answer, the last first: any of them can have arrived. */
const triesOf = (last: Attempt | null | undefined): Attempt[] => (last ? [last, ...triesOf(last.older)] : []);
/**
 * Where the last change can be taken back to, and what has the focus after that. `ways`: what a run had before a piste
 * write, to tell whether its Undo gave that. `rest`: the writes after `write`. `partly`: some before it are done.
 */
type Back = { write: Action; rest?: Action[]; partly?: boolean; focus: string; ways?: { runId: number; ids: number[] } };
/** The write, for a day that is at this revision. */
const from = (write: Action, revision: string): Action => ("body" in write ? ({ ...write, body: { ...write.body, revision } } as Action) : { ...write, revision });

const FAILURES = {
  there: "fix.there",
  notOne: "fix.notOne",
  dayChanged: "fix.dayChanged",
  busy: "fix.busy",
  outside: "fix.cantPutBack",
  noRoom: "fix.noRoom",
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
const ADD_LAP_ID = "fix-add-lap";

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

const lapNow = (now: Rides, lap: AddedLap) => lapsOf(now).find(({ at }) => at === lap.at);

/** What the form would send, and how a try of it is told from another. */
const lapSent = ({ lap, entries: { time, lifts, pistes } }: LapOpen, revision: string) => {
  const body: LapBody = { time, lifts: lifts.map((lift) => lift.id), pistes: pistes.map(({ piste_ids }) => ({ piste_ids })), revision };
  const action: LapAction = lap ? { type: "changeLap", at: lap.at, body } : { type: "addLap", body };
  return { action, body, key: `lap ${lap?.at} ${JSON.stringify([time, body.lifts, body.pistes])}` };
};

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
  const [lapSaved, setLapSaved] = useState(false);
  const forms = useRef(0);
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

  const runIndex = open && open.kind !== "lap" && rides ? runOf(open, rides.runs) : -1;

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

  const changeLapEntries = useCallback(
    (entries: Partial<LapEntries>) =>
      setOpen((now) => (now?.kind === "lap" ? { ...now, entries: { ...now.entries, ...entries }, error: null } : now)),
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
    if (open.kind === "lap") return close(open.lap ? lapId(open.lap.at) : ADD_LAP_ID);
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
        : failure === "noRoom"
          ? { field: "time", text: t("fix.noRoom") }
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
    const lost = earlier ?? (unknown ? { ...next, older: next.form ? unanswered : null } : null);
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
  const openLap = open?.kind === "lap" ? open : null;
  const isGone = openLap ? openLap.lap !== null && rides !== undefined && !lapNow(rides, openLap.lap) : runIndex < 0;
  const vanished = open !== null && rides !== undefined && isGone && !busy;
  // An answer that got lost, and a later read that shows the write. An open form settles it with its next save, that of a
  // lap at once: its own time would be taken
  const lapKey = openLap && lapSent(openLap, "").key;
  const settles = (sent: Attempt) => !open || vanished || (openLap && (sent.key === lapKey || sent.form === openLap.form));
  const arrivedTry = !running && rides && triesOf(unanswered).find((sent) => settles(sent) && landed(sent, rides));
  const loose = openLap?.loose;
  const isLoose = loose && rides && rideIds(rides).some((ride) => loose.rides.includes(ride));
  // Its Undo has put the lap back: the form changes that one again
  const wasBack = loose?.was && rides && lapNow(rides, loose.was);
  if (arrivedTry) {
    const { key, action, known, form, finish } = arrivedTry;
    // Edited since that try: the form goes on, as a change of what is there now
    const stays = form !== undefined && form === openLap?.form && key !== lapKey;
    setUnanswered(null);
    finish(landed(arrivedTry, rides)!, stays);
    if (stays && (action.type === "addLap" || action.type === "changeLap")) {
      const lap = lapAs(rides, action.body, timeOf) ?? null;
      const { time } = action.body;
      const lifts = lap ? [] : lapUndo(action, rides, timeOf, known).flatMap((write) => (write.type === "remove" ? write.rideId : []));
      setOpen({
        ...openLap,
        lap,
        loose: lap ? undefined : { time, rides: lifts, was: openLap.lap },
        error: { text: t(lap ? "fix.lapEarlier" : "fix.lapLoose", { time }) },
      });
      setNote(null);
    }
  } else if (wasBack) {
    setOpen({ ...openLap!, lap: wasBack, loose: undefined, error: null });
  } else if (vanished) {
    setOpen(null);
    setNote({ text: t(openLap ? "fix.lapGone" : "fix.gone"), isChange: false });
  }

  const save = async () => {
    if (open?.kind !== "form" || !rides || busy) return;
    const index = runOf(open, rides.runs);
    const run = rides.runs[index]!;
    const { entries, ride: changed } = open;
    const { lift, time, down } = entries;
    // No Save button before a lift is chosen
    if (!lift) return;
    if (!time) return setOpen({ ...open, error: { field: "time", text: t("fix.noTime") } });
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
      // What was removed comes back at its second
      before.time = formatTimeWithSeconds(triedTime || timeOf(ride.at) === time ? original.at : ride.at, zone);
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
    const time = formatTimeWithSeconds(ride.at, zone);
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
    if (!chosen) return;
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

  const free = openLap && rides ? freeTimes(rides, day, openLap.lap?.at) : null;

  /** The same for two laps that a form would open with the same entries. */
  const lapKeyOf = (lap: AddedLap) => JSON.stringify(bodyOf(lap, "", timeOf));

  const showLap = (lap: AddedLap | null) => {
    if (busy || (openLap && openLap.lap?.at === lap?.at)) return;
    const entries = lap
      ? { time: timeOf(instantOf(lap)), lifts: lap.lifts.map(({ lift_id, name, type }) => ({ id: lift_id, name, type })), pistes: lap.pistes }
      : { time: "", lifts: [], pistes: [] };
    setOpen({ kind: "lap", lap, entries, round: 0, form: ++forms.current, error: null });
  };

  const saveLap = async () => {
    if (!openLap || !free || !rides || busy || !openLap.entries.lifts.length) return;
    const { lap } = openLap;
    const { action, body, key } = lapSent(openLap, rides.revision);
    const before = lap && bodyOf(lap, rides.revision, timeOf);
    if (lap) {
      // Changed elsewhere, and read since the form was opened: no 409 would tell
      const now = lapNow(rides, lap)!;
      if (lapKeyOf(now) !== lapKeyOf(lap)) {
        return setOpen({ ...openLap, lap: now, error: { text: t("fix.dayChanged") } });
      }
      // A try without an answer may still have changed it
      if (!unanswered && JSON.stringify(before) === JSON.stringify(body)) return cancel();
    }
    // At any time: the lifts would count twice
    if (isLoose) return setOpen({ ...openLap, error: { text: t("fix.lapLoose", { time: loose!.time }) } });
    const wrong = free.wrong(body.time);
    if (wrong) return setOpen({ ...openLap, error: { field: "time", text: wrong } });
    const known = rideIds(rides);
    const failure = await attempt({
      key,
      action,
      known,
      form: openLap.form,
      finish: (answer, stays) => {
        const [write, ...rest] = lapUndo(action, answer, timeOf, known, before);
        keepUndo(write ? { write, rest, focus: lap ? lapId(lap.at) : ADD_LAP_ID } : null);
        say(t(body.pistes.length ? (lap ? "fix.lapChanged" : "fix.lapAdded") : "fix.lapOnlyLifts", { time: body.time }), true);
        setLapSaved(true);
        if (!stays) close(write && "at" in write ? lapId(write.at) : write?.type === "remove" ? changeId(write.rideId) : ADD_LAP_ID);
      },
    });
    if (!failure) return;
    // Told that the day has changed: the next save is meant for the lap as it is now. Any other failure doesn't tell it
    const told = failure === "dayChanged" || failure === "gone";
    const now = told && lap && lapNow(client.getQueryData<Rides>(ridesKey(id)) ?? rides, lap);
    // The page closes the form of a lap that is gone, and says so
    if (failure === "gone" && lap && !now) return;
    const mapped = failure === "notOne";
    if (mapped) void client.resetQueries({ queryKey: liftPistesKey(id) });
    const error: FormError =
      failure === "noRoom"
        ? { field: "time", text: t("fix.noRoom") }
        : { text: t(mapped ? "fix.lapNotOne" : failure === "gone" ? "fix.dayChanged" : FAILURES[failure]) };
    setNote(null);
    setOpen((form) =>
      form?.kind === "lap"
        ? { ...form, ...(now && { lap: now }), error, ...(mapped && { round: form.round + 1, entries: { ...form.entries, pistes: [] } }) }
        : form,
    );
  };

  const removeLapAt = async (lap: AddedLap) => {
    if (!rides || busy) return;
    const time = timeOf(instantOf(lap));
    const failure = await attempt({
      key: `removeLap ${lap.at}`,
      action: { type: "removeLap", at: lap.at, revision: rides.revision },
      known: [],
      finish: ({ revision }) => {
        const body = bodyOf(lap, revision, timeOf);
        // The old page can take its lifts away; the API takes no lap without one
        keepUndo(body.lifts.length ? { write: { type: "addLap", body }, focus: lapId(lap.at) } : null);
        say(t("fix.lapRemoved", { time }), true);
        setFocus(body.lifts.length ? UNDO_ID : ADD_LAP_ID);
      },
    });
    if (failure) say(t(failure === "gone" ? "fix.lapGone" : FAILURES[failure]));
  };

  const takeBack = async () => {
    // The lifts of a lap without pistes go one by one. After a failure the rest is kept
    for (let next = undo; next; ) next = await takeBackStep(next);
  };
  /** Answers the write that comes next, or null after the last one or a failure. */
  const takeBackStep = async (step: Back): Promise<Back | null> => {
    if (!rides || busy) return null;
    const { write, focus: target, ways, rest = [], partly } = step;
    let next: Back | null = null;
    let waiting = true;
    const key = `undo ${JSON.stringify(write)}`;
    const failure = await attempt({
      key,
      action: write,
      known: unanswered?.key === key ? unanswered.known : rideIds(rides),
      finish: (answer) => {
        const [following, ...others] = rest;
        if (following) {
          next = { ...step, write: from(following, answer.revision), rest: others, partly: true };
          keepUndo(next);
          // Told by a later read
          if (!waiting) say(t("fix.partUndone"));
          return;
        }
        keepUndo(null);
        setLapSaved(false);
        setOpen((form) => {
          if (form?.kind !== "lap") return form;
          if (!form.lap) return { ...form, error: null };
          // It has changed, moved or removed the lap whose form is open
          const now = lapNow(answer, form.lap);
          return now && lapKeyOf(now) === lapKeyOf(form.lap) ? form : null;
        });
        // Never "Undone" over a day that shows something else
        const wanted = outcome(write, answer, timeOf, []) && (!ways || sameIds(waysOf(answer, ways.runId), ways.ids));
        say(t(wanted ? "fix.undone" : "fix.notUndone"));
        setFocus(answer.ride_id === undefined ? target : changeId(answer.ride_id));
      },
    });
    waiting = false;
    if (!failure) return next;
    const tell = (text: string) => {
      say(partly ? `${t("fix.partUndone")} ${text}` : text);
      return null;
    };
    // Outside its run, there already, no room, or no piste any more: it will not be different the next time
    if (failure === "outside" || failure === "there" || failure === "notOne" || failure === "noRoom") keepUndo(null);
    if (write.type.endsWith("Lap") && (failure === "notOne" || failure === "noRoom" || failure === "gone")) {
      return tell(t(failure === "gone" && write.type !== "addLap" ? "fix.lapGone" : "fix.lapCantPutBack"));
    }
    return tell(t(write.type === "addPiste" && failure === "there" ? "fix.pisteThere" : FAILURES[failure]));
  };

  const areas = [...(day.area ? [day.area] : []), ...day.other_areas].map((area) => area.name);
  const title = t("day.correct");
  const date = formatDate(day.date, "UTC");
  const bar = busy && !open ? t("fix.saving") : (note?.text ?? "");
  const shown = bar !== "" || undo !== null;
  const laps = rides ? lapsOf(rides) : [];
  /** Those that stand before the run of this place: the first that starts later. After the last run, the rest. */
  const lapsBefore = (index: number) =>
    laps.filter((lap) => {
      const later = rides!.runs.findIndex((run) => Date.parse(run.started_at) > lap.at * 1000);
      return (later < 0 ? rides!.runs.length : later) === index;
    });
  const lapForm = (form: LapOpen) => (
    <LapForm
      key={form.lap?.at ?? "add"}
      dayId={id}
      title={t(form.lap ? "fix.lapEdit" : "fix.lapAdd")}
      scheme={schemeOf(zone)}
      free={isLoose ? { ...free!, wrong: () => null } : free!}
      round={form.round}
      entries={form.entries}
      change={changeLapEntries}
      error={form.error}
      busy={busy}
      stray={fix.stray}
      save={() => void saveLap()}
      cancel={cancel}
      gone={nearbyGone}
    />
  );
  const lapCard = (lap: AddedLap) => (
    <LapCard
      key={lap.at}
      lap={lap}
      zone={zone}
      busy={busy}
      stray={fix.stray}
      form={openLap?.lap?.at === lap.at ? lapForm(openLap) : null}
      change={() => showLap(lap)}
      remove={() => void removeLapAt(lap)}
    />
  );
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
        <>
          {openLap && !openLap.lap ? (
            <div className="mt-2 overflow-clip rounded-xl border border-border">{lapForm(openLap)}</div>
          ) : (
            <button id={ADD_LAP_ID} type="button" className={`${rowButton} mt-2 gap-x-1`} aria-disabled={busy || undefined} onClick={(event) => !fix.stray(event) && showLap(null)}>
              <span aria-hidden="true" className="before:content-['+']" />
              {t(lapSaved || laps.length ? "fix.lapAddNext" : "fix.lapAdd")}
            </button>
          )}
          <ol className="space-y-3 pt-3">
            {rides.runs.map((run, index) => {
              const before = lapsBefore(index);
              return (
                // By place, not by id: a day analysed anew must not take the open form away
                <Fragment key={index}>
                  {before.map(lapCard)}
                  <RunCard
                    after={before.at(-1)}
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
                </Fragment>
              );
            })}
            {lapsBefore(rides.runs.length).map(lapCard)}
          </ol>
        </>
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
            {t(note?.isChange || (!bar && !open) ? "fix.undo" : "fix.undoLast")}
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
  after,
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
  /** The added lap that stands before it. */
  after: AddedLap | undefined;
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
  // From before the added lap: then its recorded start, as on the day's page (api/days.py)
  const mixed = after && Date.parse(first ? first.at : run.from) < after.at * 1000;
  const when = mixed ? timeOf(run.started_at) : first ? timeOf(first.at) : t("fix.span", { from: timeOf(run.from), until: timeOf(run.until) });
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
          <button id={addId(run.id)} type="button" className={`${rowButton} gap-x-1 [&:not(:lang(en))]:px-2`} aria-label={t("fix.addWhat", { time: when })} aria-disabled={busy || undefined} onPointerEnter={() => soon("lifts")} onFocus={() => soon("lifts")} onClick={once(showAdd)}>
            <span aria-hidden="true" className="before:content-['+']" />
            {t("fix.add")}
          </button>
          <button id={addPisteId(run.id)} type="button" className={`${rowButton} gap-x-1 [&:not(:lang(en))]:px-2`} aria-label={t("fix.addPisteWhat", { time: when })} aria-disabled={busy || undefined} onPointerEnter={() => soon("pistes")} onFocus={() => soon("pistes")} onClick={once(() => showPiste(null))}>
            <span aria-hidden="true" className="before:content-['+']" />
            {t("fix.addPiste")}
          </button>
        </div>
      )}
    </li>
  );
}
