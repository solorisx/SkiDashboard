/**
 * The theme in use: the account's, or the device's own on a device marked to follow it. In the first load, so only what
 * reading it takes; choosing and sending are in sendTheme.ts.
 */
import { useQuery } from "@tanstack/react-query";
import { useSyncExternalStore } from "react";

import { meQuery } from "../api/me";

export type Theme = "light" | "dark";
/** Sign-out clears it with the rest of what is kept (offline/wipe.ts). */
export const MARK = "slopelog-theme-device";

const device = () => window.matchMedia?.("(prefers-color-scheme: dark)");

/**
 * Calls back when the device switches, or the mark does: the theme in use can change with nothing else. `storage` is what
 * another tab's change sends, and this page sends it for its own (sendTheme.ts).
 */
export function subscribe(listener: () => void) {
  const query = device();
  query?.addEventListener("change", listener);
  window.addEventListener("storage", listener);
  return () => {
    query?.removeEventListener("change", listener);
    window.removeEventListener("storage", listener);
  };
}

/** The device's theme where it is followed. */
export function followedTheme(): Theme | undefined {
  try {
    if (localStorage.getItem(MARK)) return device()?.matches ? "dark" : "light";
  } catch {
    // No storage, no mark
  }
}

/** Nothing before it is known who is signed in: the page has the server's theme until then. */
export function useTheme(): Theme | undefined {
  const stored = useQuery(meQuery).data?.theme;
  const followed = useSyncExternalStore(subscribe, followedTheme);
  return stored && (followed ?? stored);
}
