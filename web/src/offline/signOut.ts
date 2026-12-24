/**
 * Signing out without a signal. The device is cleared at once; a mark stays, and the session is ended as soon as the
 * server answers: here, or on any of its pages (core/templates/includes/device_owner.html).
 */
import type { QueryClient } from "@tanstack/react-query";

import { csrfToken, navigation, session } from "../api/client";
import { navigation as page } from "../app/worker";
import { translator } from "../messages";
import { en } from "../messages/en";
import { MARK, marked, wipe } from "./wipe";

// Loaded with these screens and not with the app
export const { t, tn } = translator({
  ...en,
  "signOut.question":
    "Slopelog can't be reached. Sign out on this device? What is stored here is deleted, also files that weren't sent yet, in every tab.",
  "signOut.unsent.one": "{count} file wasn't sent. It will be lost.",
  "signOut.unsent.other": "{count} files weren't sent. They will be lost.",
  "signOut.stay": "Stay signed in",
  "signOut.impossible": "You need a signal to sign out.",
  "signedOut.title": "You're signed out on this device",
  "signedOut.text":
    "What Slopelog kept here is deleted. The ski days in your account are safe. Your session ends when Slopelog is next opened here with a signal.",
  "signedOut.noAnswer": "Slopelog can't be reached.",
} as const);

/** Whether the server answers within 3 seconds. What it says doesn't matter, unless it is the proxy that speaks. */
export const isReachable = () =>
  fetch("/api/v1/me", { signal: AbortSignal.timeout(3000) }).then(
    ({ status }) => status < 502 || status > 504,
    () => false,
  );

/** False if the mark can't be kept: then nothing is deleted, as the session could never be ended. */
export function signOutHere(client: QueryClient): boolean {
  try {
    if (csrfToken()) localStorage.setItem(MARK, csrfToken());
  } catch {
    // Refused
  }
  if (!marked()) return false;
  // Before the rest, as it leaves a note of the files that weren't sent
  session.ended();
  void wipe();
  client.clear();
  return true;
}

/** Ends the session, and leaves this page. False if the server didn't. */
export async function endSession(): Promise<boolean> {
  // Ended by another tab, or somebody has signed in since: the app starts again and asks who
  if (!marked()) {
    page.reload();
    return true;
  }
  try {
    const answer = await fetch("/accounts/logout/", {
      method: "POST",
      redirect: "manual",
      // The mark, not the cookie: a session begun since then refuses it
      headers: { "X-CSRFToken": localStorage.getItem(MARK)! },
      signal: AbortSignal.timeout(10_000),
    });
    if (answer.type === "opaqueredirect") {
      localStorage.removeItem(MARK);
      navigation.assign("/");
      return true;
    }
    // Refused because of a sign-in since. With the same cookie it was for another reason, which is no answer
    if (answer.status === 403 && !marked()) {
      page.reload();
      return true;
    }
  } catch {
    // No answer
  }
  return false;
}
