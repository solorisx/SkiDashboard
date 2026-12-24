import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useRef, useState } from "react";

import { ApiError } from "../api/client";
import {
  addRide,
  type AddRide,
  changeRide,
  type ChangeRide,
  removePiste,
  removeRide,
  type Rides,
  ridesKey,
  ridesQuery,
} from "../api/rides";

export type Action =
  | { type: "add"; body: AddRide }
  | { type: "change"; rideId: number; body: ChangeRide }
  | { type: "remove"; rideId: number; revision: string }
  | { type: "piste"; runId: number; pisteId: number; revision: string };

/** The write that takes the last one back. It carries the revision of that one's answer. */
export type Undo = Exclude<Action, { type: "piste" }>;

export type Failure = "there" | "dayChanged" | "busy" | "outside" | "gone" | "offline" | "server" | "refused" | "dayGone";

/** How long after an answer a tap still counts as part of the one before: the page has moved under the finger. */
const SETTLE_MS = 400;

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
  }
}

/** Whether the day has the ride that this body adds already, as after an answer that got lost. */
export function isThere(rides: Rides, body: AddRide, timeOf: (instant: string) => string) {
  const run = rides.runs.find(({ id }) => id === body.run_id);
  return Boolean(run?.lifts.some((ride) => ride.lift_id === body.lift_id && timeOf(ride.at) === body.time.slice(0, 5)));
}

/** The writes of one day: one at a time, never repeated by itself, and the way back from the last one. */
export function useFix(dayId: number, timeOf: (instant: string) => string) {
  const client = useQueryClient();
  const [undo, setUndo] = useState<Undo | null>(null);
  const [busy, setBusy] = useState(false);
  const [dayGone, setDayGone] = useState(false);
  const lock = useRef(false);
  const answeredAt = useRef(-SETTLE_MS);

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
      client.setQueryData(ridesKey(dayId), { revision: answer.revision, runs: answer.runs });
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

  async function explain(error: unknown, action: Action): Promise<Failure> {
    const status = error instanceof ApiError ? error.status : 0;
    if (error instanceof ApiError && error.code === "day_busy") return "busy";
    if (status === 422 && (error as ApiError).code === "outside_run") return "outside";
    if (status === 409 || status === 404) {
      // The ride, the run or the day was replaced: what there is to undo may be gone too
      setUndo(null);
      const rides = await reread();
      outdate();
      if (!rides) return "offline";
      if (status === 404) return "gone";
      return action.type === "add" && isThere(rides, action.body, timeOf) ? "there" : "dayChanged";
    }
    // The write may have arrived and only its answer got lost
    if (status === 0 || status >= 500) void client.invalidateQueries({ queryKey: ridesKey(dayId), exact: true });
    return status === 0 ? "offline" : status >= 500 ? "server" : "refused";
  }

  return {
    busy,
    dayGone,
    undo,
    setUndo,
    /** Whether a tap comes too soon after the last answer to be meant. */
    settling: () => performance.now() - answeredAt.current < SETTLE_MS,
    /** Null while another write runs. */
    async write(action: Action) {
      if (lock.current) return null;
      lock.current = true;
      setBusy(true);
      try {
        return { answer: await mutation.mutateAsync(action) };
      } catch (error) {
        return { failure: await explain(error, action) };
      } finally {
        lock.current = false;
        answeredAt.current = performance.now();
        setBusy(false);
      }
    },
  };
}
