import { useMutation, useQueryClient } from "@tanstack/react-query";
import { type MouseEvent, useRef, useState } from "react";

import { ApiError } from "../api/client";
import {
  type AddedLap,
  addLap,
  addPiste,
  type AddPiste,
  addRide,
  type AddRide,
  changeLap,
  changeRide,
  type ChangeRide,
  type LapBody,
  removeLap,
  removePiste,
  removeRide,
  type Rides,
  ridesKey,
  ridesQuery,
  swapPiste,
  type SwapPiste,
} from "../api/rides";

export type Action =
  | { type: "add"; body: AddRide }
  | { type: "change"; rideId: number; body: ChangeRide }
  | { type: "remove"; rideId: number; revision: string }
  /** Removes a piste from a run. */
  | { type: "piste"; runId: number; pisteId: number; revision: string }
  | { type: "addPiste"; body: AddPiste }
  | { type: "swapPiste"; runId: number; pisteId: number; body: SwapPiste }
  /** A lap with pistes. Without them its lifts are rides of a run. */
  | { type: "addLap"; body: LapBody }
  | { type: "changeLap"; at: number; body: LapBody }
  | { type: "removeLap"; at: number; revision: string };

export type Failure = "there" | "notOne" | "dayChanged" | "busy" | "outside" | "noRoom" | "gone" | "offline" | "server" | "tooMany" | "refused" | "dayGone";

/** A write's answer, or the day read afterwards when the answer got lost. */
export type Answer = Rides & { ride_id?: number };

/** The second tap of a double tap: this soon and this near the first, it wasn't aimed at what is there by now. */
const DOUBLE_MS = 400;
const DOUBLE_PX = 40;

function send(dayId: number, action: Action): Promise<Rides> {
  switch (action.type) {
    case "add":
      return addRide(dayId, action.body);
    case "change":
      return changeRide(dayId, action.rideId, action.body);
    case "remove":
      return removeRide(dayId, action.rideId, action.revision);
    case "piste":
      return removePiste(dayId, action.runId, action.pisteId, action.revision);
    case "addPiste":
      return addPiste(dayId, action.body);
    case "swapPiste":
      return swapPiste(dayId, action.runId, action.pisteId, action.body);
    case "addLap":
      return addLap(dayId, action.body);
    case "changeLap":
      return changeLap(dayId, action.at, action.body);
    case "removeLap":
      return removeLap(dayId, action.at, action.revision);
  }
}

/** Whether the day has the ride that this body adds already, as after an answer that got lost. */
export function isThere(rides: Rides, body: AddRide, timeOf: (instant: string) => string) {
  const run = rides.runs.find(({ id }) => id === body.run_id);
  return Boolean(run?.lifts.some((ride) => ride.lift_id === body.lift_id && timeOf(ride.at) === body.time.slice(0, 5)));
}

/** The ids of all lift rides of the day. */
export const rideIds = (rides: Rides) => [...rides.runs, ...lapsOf(rides)].flatMap((run) => run.lifts.map((ride) => ride.ride_id));

/** An answer that was stored before there were laps has none. */
export const lapsOf = (rides: Rides): AddedLap[] => rides.laps ?? [];
export const instantOf = (lap: AddedLap) => new Date(lap.at * 1000).toISOString();

const liftsOf = ({ lifts }: Pick<AddedLap, "lifts">) => lifts.map((ride) => ride.lift_id);

/** What puts the lap back as it is. */
export const bodyOf = (lap: AddedLap, revision: string, timeOf: (instant: string) => string): LapBody => ({
  time: timeOf(instantOf(lap)),
  lifts: liftsOf(lap),
  pistes: lap.pistes.map(({ piste_ids }) => ({ piste_ids })),
  revision,
});

const waysIn = (pistes: { piste_ids: number[] }[]) => pistes.flatMap((piste) => piste.piste_ids).toSorted((a, b) => a - b);

export type LapAction = Extract<Action, { type: "addLap" | "changeLap" }>;

/** The day's lap that is as `body` wants it: the minute, the lifts in order, and the ways. */
export const lapAs = (rides: Rides, body: LapBody, timeOf: (instant: string) => string) =>
  lapsOf(rides).find((lap) => timeOf(instantOf(lap)) === body.time && sameIds(liftsOf(lap), body.lifts) && sameIds(waysIn(lap.pistes), waysIn(body.pistes)));

/**
 * The writes that take the lap back out of the day that shows it, then `before`, the lap it has replaced. None where the
 * day doesn't show it. Without pistes it isn't a lap there: its lifts are those that aren't `known`, removed one by one.
 */
export function lapUndo({ body }: LapAction, rides: Rides, timeOf: (instant: string) => string, known: number[], before?: LapBody | null): Action[] {
  const { revision } = rides;
  if (body.pistes.length) {
    const at = lapAs(rides, body, timeOf)?.at;
    return at === undefined ? [] : [before ? { type: "changeLap", at, body: { ...before, revision } } : { type: "removeLap", at, revision }];
  }
  const lifts = rides.runs.flatMap((run) => run.lifts).filter((ride) => !known.includes(ride.ride_id) && timeOf(ride.at) === body.time);
  if (!sameIds(liftsOf({ lifts }), body.lifts)) return [];
  return [...lifts.map((ride): Action => ({ type: "remove", rideId: ride.ride_id, revision })), ...(before ? [{ type: "addLap" as const, body: before }] : [])];
}

/**
 * The day as the answer to `action`, if it shows what the action wanted, else null. For a day that was read after the
 * action was sent. `known`: the rides that were there before an add.
 */
export function outcome(action: Action, rides: Rides, timeOf: (instant: string) => string, known: number[]): Answer | null {
  const lifts = rides.runs.flatMap((run) => run.lifts);
  switch (action.type) {
    case "add": {
      const { lift_id, time, uphill } = action.body;
      const found = lifts.find(
        (ride) => !known.includes(ride.ride_id) && ride.lift_id === lift_id && timeOf(ride.at) === time.slice(0, 5) && ride.uphill === uphill,
      );
      return found ? { ...rides, ride_id: found.ride_id } : null;
    }
    case "change": {
      const { lift_id, time, uphill } = action.body;
      const ride = lifts.find(({ ride_id }) => ride_id === action.rideId);
      const held =
        ride &&
        (lift_id == null || ride.lift_id === lift_id) &&
        (time == null || timeOf(ride.at) === time.slice(0, 5)) &&
        (uphill == null || ride.uphill === uphill);
      return held ? rides : null;
    }
    case "remove":
      return lifts.some(({ ride_id }) => ride_id === action.rideId) ? null : rides;
    case "piste": {
      const run = rides.runs.find(({ id }) => id === action.runId);
      return run && !run.pistes.some((piste) => piste.piste_ids.includes(action.pisteId)) ? rides : null;
    }
    case "addPiste": {
      const ridden = rides.runs.find(({ id }) => id === action.body.run_id)?.pistes.flatMap((piste) => piste.piste_ids);
      return ridden && action.body.piste_ids.every((id) => ridden.includes(id)) ? rides : null;
    }
    case "swapPiste": {
      const items = rides.runs.find(({ id }) => id === action.runId)?.pistes ?? [];
      const wanted = action.body.piste_ids;
      const ridden = items.flatMap((piste) => piste.piste_ids);
      if (!wanted.every((id) => ridden.includes(id))) return null;
      // Some of its own ways: the item has just those. Else the one swapped away is gone
      if (!wanted.includes(action.pisteId)) return ridden.includes(action.pisteId) ? null : rides;
      const item = items.find((piste) => piste.piste_ids.includes(action.pisteId))!;
      return item.piste_ids.every((id) => wanted.includes(id)) ? rides : null;
    }
    case "addLap":
    case "changeLap":
      return lapUndo(action, rides, timeOf, known).length ? rides : null;
    case "removeLap":
      return lapsOf(rides).some((lap) => lap.at === action.at) ? null : rides;
  }
}

/** Whether the day was written since `action` was sent, and not analysed anew, which replaces every ride. */
export function written(action: Action, rides: Rides) {
  const sent = "body" in action ? action.body.revision : action.revision;
  return rides.revision !== sent && rides.revision.split("-")[0] === sent.split("-")[0];
}

/** The ids of all ways ridden on a run, ascending. */
export const waysOf = (rides: Rides, runId: number) =>
  waysIn(rides.runs.find(({ id }) => id === runId)?.pistes ?? []);

export const sameIds = (a: number[], b: number[]) => a.length === b.length && a.every((id, index) => id === b[index]);

export type PisteAction = Extract<Action, { type: "piste" | "addPiste" | "swapPiste" }>;

/**
 * The write that gives the run back the ways it had, from the day before `action` and its answer; null when one write
 * can't. The answer tells what the action did: the server puts ways of the same name, which the picker doesn't offer,
 * into the same item.
 */
export function pisteUndo(action: PisteAction, before: Rides, after: Rides): Action | null {
  const runId = action.type === "addPiste" ? action.body.run_id : action.runId;
  const had = before.runs.find(({ id }) => id === runId)?.pistes ?? [];
  const itemOf = (way: number) => had.find((piste) => piste.piste_ids.includes(way))?.piste_ids ?? [];
  const { revision } = after;
  if (action.type === "piste") {
    return { type: "addPiste", body: { run_id: runId, piste_ids: itemOf(action.pisteId), revision } };
  }
  const way = action.body.piste_ids[0]!;
  const now = after.runs.find(({ id }) => id === runId)?.pistes.find((piste) => piste.piste_ids.includes(way));
  if (!now) return null;
  const ways = waysOf(before, runId);
  const kept = now.piste_ids.filter((id) => ways.includes(id));
  const swapBack = (to: number[]): Action => ({ type: "swapPiste", runId, pisteId: way, body: { piste_ids: to, revision } });
  if (action.type === "addPiste") {
    return kept.length ? swapBack(kept) : { type: "piste", runId, pisteId: way, revision };
  }
  const old = itemOf(action.pisteId);
  // Put together with rides the run had elsewhere, one write can't part them again
  return kept.every((id) => old.includes(id)) ? swapBack(old) : null;
}

/** The writes of one day: one at a time, never repeated by itself, and the way back from the last one. */
export function useFix(dayId: number, timeOf: (instant: string) => string) {
  const client = useQueryClient();
  const [undo, setUndo] = useState<Action | null>(null);
  const [busy, setBusy] = useState(false);
  const [dayGone, setDayGone] = useState(false);
  const lock = useRef(false);
  const tapped = useRef<{ x: number; y: number; at: number; on: EventTarget } | null>(null);

  /** The day and everything counted from it shows elsewhere. */
  const outdate = () => {
    void client.invalidateQueries({ queryKey: ["days"] });
    void client.invalidateQueries({ queryKey: ["areas"] });
  };
  /** An older fetch that is under way must not overwrite what comes next. */
  const stop = () => client.cancelQueries({ queryKey: ridesKey(dayId), exact: true });

  const mutation = useMutation({
    mutationFn: (action: Action) => send(dayId, action),
    // Offline it fails at once, and a second send is a person's: it has to meet the revision
    networkMode: "always",
    retry: false,
    // Here, not at the call: it runs also when the page was left meanwhile
    onSuccess: async (answer) => {
      await stop();
      client.setQueryData(ridesKey(dayId), { revision: answer.revision, runs: answer.runs, laps: lapsOf(answer) });
      outdate();
    },
  });

  /** The day as it is now, or null if it can't be read. */
  async function reread() {
    await stop();
    try {
      return await client.fetchQuery({ ...ridesQuery(dayId), staleTime: 0, retry: false });
    } catch (error) {
      if (error instanceof ApiError && error.status === 404) setDayGone(true);
      return null;
    }
  }

  async function explain(error: unknown, action: Action): Promise<{ failure: Failure; read?: Rides | null }> {
    const status = error instanceof ApiError ? error.status : 0;
    if (error instanceof ApiError && error.code === "day_busy") return { failure: "busy" };
    const code = status === 422 ? (error as ApiError).code : "";
    if (code === "outside_run") return { failure: "outside" };
    if (code === "no_room") return { failure: "noRoom" };
    if (code === "not_one_piste") return { failure: "notOne" };
    // As after an answer that got lost: the day tells
    if (code === "already_in_run") return { failure: "there", read: await reread() };
    if (status === 409 || status === 404) {
      // The ride, the run or the day was replaced: what there is to undo may be gone too
      setUndo(null);
      const rides = await reread();
      outdate();
      if (!rides) return { failure: "offline" };
      if (status === 404) return { failure: "gone", read: rides };
      return { failure: action.type === "add" && isThere(rides, action.body, timeOf) ? "there" : "dayChanged", read: rides };
    }
    if (status === 429) return { failure: "tooMany" };
    if (status !== 0 && status < 500) return { failure: "refused" };
    // The write may have arrived and only its answer got lost
    const read = await reread();
    return { failure: status === 0 ? "offline" : "server", read };
  }

  return {
    busy,
    dayGone,
    undo,
    setUndo,
    /** Whether a click is the second tap of a double tap, on a button that has meanwhile come under the finger. */
    stray(event: MouseEvent) {
      // A keyboard has no place on the screen, and no double tap
      if (!event.detail) return false;
      const { clientX: x, clientY: y, currentTarget: on } = event;
      const last = tapped.current;
      const at = performance.now();
      if (last && on !== last.on && at - last.at < DOUBLE_MS && Math.hypot(x - last.x, y - last.y) < DOUBLE_PX) return true;
      tapped.current = { x, y, at, on };
      return false;
    },
    /** Null while another write runs. */
    async write(action: Action) {
      if (lock.current) return null;
      lock.current = true;
      setBusy(true);
      try {
        return { answer: await mutation.mutateAsync(action) };
      } catch (error) {
        return await explain(error, action);
      } finally {
        lock.current = false;
        setBusy(false);
      }
    },
  };
}
