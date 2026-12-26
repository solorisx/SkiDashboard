/** Choosing a theme and storing it on the account. Loaded when first needed. */
import type { QueryClient } from "@tanstack/react-query";

import { meQuery } from "../api/me";
import { changeSettings } from "../api/settings";
import { followedTheme, MARK, type Theme } from "./theme";

type Unsaved = { theme: Theme; failed: boolean; drop: () => void };

/** What this page has shown and the account hasn't stored yet. */
const unsaved = new WeakMap<QueryClient, Unsaved>();
const listeners = new Set<() => void>();
const changed = () => listeners.forEach((listener) => listener());
let sending = Promise.resolve();

export function onSent(listener: () => void) {
  listeners.add(listener);
  return () => void listeners.delete(listener);
}

/** Done once every theme chosen so far has been sent or has failed. */
export const themeSent = () => sending;

export const notSaved = (client: QueryClient) => unsaved.get(client)?.failed ?? false;

/** Holds `/me` at this theme, also over what is read meanwhile. */
function hold(client: QueryClient, theme: Theme) {
  const put = () => {
    const me = client.getQueryData(meQuery.queryKey);
    if (me && me.theme !== theme) client.setQueryData(meQuery.queryKey, { ...me, theme });
  };
  const drop = client.getQueryCache().subscribe(put);
  put();
  return drop;
}

/** One after the other, and only the latest: a page that can't send keeps its choice until the next start. */
function send(client: QueryClient, theme: Theme) {
  unsaved.get(client)?.drop();
  const mine = { theme, failed: false, drop: hold(client, theme) };
  unsaved.set(client, mine);
  changed();
  sending = sending.then(async () => {
    if (unsaved.get(client) !== mine) return;
    try {
      await changeSettings({ theme });
      // A read that is under way has the old theme
      await client.cancelQueries({ queryKey: meQuery.queryKey, exact: true });
      if (unsaved.get(client) !== mine) return;
      mine.drop();
      unsaved.delete(client);
    } catch {
      mine.failed = true;
    }
    changed();
  });
}

/**
 * Sends what a marked device shows, unless the account has it. Not asked when the account's value changes under it: two
 * marked devices would take turns.
 */
export function tell(client: QueryClient) {
  const theme = followedTheme();
  if (theme && theme !== client.getQueryData(meQuery.queryKey)?.theme) send(client, theme);
}

export function chooseTheme(client: QueryClient, choice: Theme | "device") {
  try {
    if (choice === "device") localStorage.setItem(MARK, "1");
    else localStorage.removeItem(MARK);
  } catch {
    // Without storage there is no mark, and "device" isn't offered
  }
  window.dispatchEvent(new Event("storage"));
  send(client, choice === "device" ? followedTheme()! : choice);
}

/** Without storage the mark can't be kept. */
export function canFollow(): boolean {
  try {
    localStorage.setItem(`${MARK}-probe`, "1");
    localStorage.removeItem(`${MARK}-probe`);
    return "matchMedia" in window;
  } catch {
    return false;
  }
}
