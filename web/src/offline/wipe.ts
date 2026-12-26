/**
 * What this device keeps of the user, and how it goes when the session has ended or somebody else is signed in. Signing
 * out is the server's: its answer has the browser delete everything, and its pages do as this file does
 * (core/templates/includes/device_owner.html). On the device every key starts with `slopelog-` and every cache of
 * answers with `slopelog-data-`.
 */

/** Whose data is on the device: a user's id. */
const OWNER = "slopelog-owner";
/** The number of files that a session's end left unsent (import/send.ts) is for the same user's next sign-in. */
export const BUT_NOTES = /^(?!import-unsent:)/;
const EVERYTHING = /./;
/** Files another app shared, waiting for a tap (import/shared.ts). */
export const SHARED = "slopelog-share";

/**
 * Set when the user signed out without a signal: the session has still to be ended (offline/signOut.ts, and the pages of
 * the server). It is the value of the cookie below, which changes at every sign-in, and counts only until then.
 */
export const MARK = "slopelog-signing-out";

export function csrfToken(): string {
  return /(?:^|;\s*)csrftoken=([^;]+)/.exec(document.cookie)?.[1] ?? "";
}

/** Signed out here, while the session goes on. A mark from before the last sign-in is removed. */
export function marked(): boolean {
  try {
    if (localStorage.getItem(MARK) === csrfToken()) return true;
    localStorage.removeItem(MARK);
  } catch {
    // Without storage there is no mark
  }
  return false;
}

/** The screens of signing out without a signal. Without them: a page of the server does what they do. */
export const signedOut = () => import("./SignedOut");

/** Who this page was last told is signed in. */
let user: string | null = null;

/** Another tab has signed out or signed somebody else in. */
export const isOther = () => localStorage.getItem(OWNER) !== user;

/** An answer about somebody else than this page's user. */
export const isAnother = (id: string | null) => !!id && !!user && id !== user;

const DATA = "slopelog-data-";
/** Where the built files are; those of another language than English in a folder of their own in it. */
export const ASSETS = `${window.location.origin}/static/app/assets/`;
/** This page's entry file, as "index-x.js" or "de/index-x.js". */
const build = document.querySelector<HTMLScriptElement>('script[type="module"]')?.src.replace(ASSETS, "");
/** What the names of a user's stored answers begin with (store.ts): after it comes the build. */
export const cachesOf = (id: string) => `${DATA}${id}-`;
/** Those of this build, the only ones it reads: another one may expect them in another shape. */
export const cacheOf = (id: string) => `${cachesOf(id)}${build}`;

/** Whose answers may be stored and read now: the device's user, if this page is theirs too. Before `/me`, the last one. */
export function holder(): string | null {
  const owner = localStorage.getItem(OWNER);
  return owner && (!user || owner === user) && !marked() ? owner : null;
}

/** Deletes the stored answers of everybody and every build; with `but`, that user's stay. */
export async function dropAnswers(but?: string) {
  for (const name of await caches.keys()) {
    if (name.startsWith(DATA) && !(but && name.startsWith(cachesOf(but)))) await caches.delete(name);
  }
}

/** What this build has stored for the device's user. */
export async function dropOwnAnswers() {
  const owner = holder();
  if (owner) await caches.delete(cacheOf(owner));
}

/** Deletes everything of the user, but not the mark: of this tab's keys those that `gone` matches, and unless `!all` the device's. */
export async function wipe(gone = EVERYTHING, all = true): Promise<void> {
  try {
    for (const key of Object.keys(sessionStorage)) if (gone.test(key)) sessionStorage.removeItem(key);
    if (!all) return;
    // "over" is that the hint about installing is over (install/prompt.ts): it says nothing about a person and outlasts
    // a session's end. A call for everything is somebody leaving, or the account gone: then it goes too
    for (const key of Object.keys(localStorage)) {
      const stays = key === MARK || (gone !== EVERYTHING && localStorage.getItem(key) === "over");
      if (key.startsWith("slopelog-") && !stays) localStorage.removeItem(key);
    }
    await dropAnswers();
    // Shared files wait through a session's end for their user, as the notes do
    if (gone === EVERYTHING) await caches.delete(SHARED);
  } catch {
    // Without storage nothing is kept
  }
}

/** The server has said who is signed in: what anybody else left goes, and only then something may be shown. */
export async function claim(id: number, stored: boolean): Promise<void> {
  user = `${id}`;
  try {
    const before = localStorage.getItem(OWNER);
    // Not a sign-in: who left meanwhile isn't brought back, and this page starts again by itself (App.tsx)
    if (stored && isOther()) return await new Promise<never>(() => {});
    await wipe(new RegExp(`^import-unsent:(?!${id}$)`), isOther());
    // Left by others. This user's of other builds stay, as one of them may be what starts without a signal (store.ts)
    await dropAnswers(user).catch(() => {});
    // An answer to somebody who has signed out here meanwhile: nothing of it may show
    if (marked()) return await new Promise<never>(() => {});
    localStorage.setItem(OWNER, user);
    // What another user shared, or what has waited a day, goes unseen. If this fails, the import screen does it
    if (await caches.has(SHARED)) {
      // Straight after another user, a file without an owner is taken to be theirs
      await import("../import/shared").then(({ waiting }) => waiting(id, before !== null && before !== user));
    }
  } catch {
    // As above
  }
}
