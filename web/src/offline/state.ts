/** What the app knows of the signal; offline/store.ts changes it, the line and the messages read it. */
import { useSyncExternalStore } from "react";

/**
 * `down`: the last request found no network, or no Slopelog. `waiting`: none yet, as it may be starting.
 * `oldest`: when the oldest stored answer came, by page.
 */
export type State = { down: "offline" | "waiting" | "server" | null; oldest: Record<string, number> };

let state: State = { down: null, oldest: {} };
const listeners = new Set<() => void>();

export const offline = {
  now: () => state,
  set(next: State) {
    state = next;
    listeners.forEach((listener) => listener());
  },
  /** The server answers again. Set by queryClient.ts: everything is asked for anew. */
  back: () => {},
};

const subscribe = (listener: () => void) => {
  listeners.add(listener);
  return () => void listeners.delete(listener);
};

export const useOffline = () => useSyncExternalStore(subscribe, offline.now);
