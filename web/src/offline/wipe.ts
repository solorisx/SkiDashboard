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

/** Who this page was last told is signed in. */
let user: string | null = null;

/** Another tab has signed out or signed somebody else in. */
export const isOther = () => localStorage.getItem(OWNER) !== user;

/** Deletes everything of the user: of this tab's keys those that `gone` matches, and unless `!all` the device's. */
export async function wipe(gone = /./, all = true): Promise<void> {
  try {
    for (const key of Object.keys(sessionStorage)) if (gone.test(key)) sessionStorage.removeItem(key);
    if (!all) return;
    // "over" is that the hint about installing is over (install/prompt.ts): the device's, not a user's
    for (const key of Object.keys(localStorage)) if (key.startsWith("slopelog-") && localStorage.getItem(key) !== "over") localStorage.removeItem(key);
    for (const name of await caches.keys()) if (name.startsWith("slopelog-data-")) await caches.delete(name);
  } catch {
    // Without storage nothing is kept
  }
}

/** The server has said who is signed in: what anybody else left goes, and only then something may be shown. */
export async function claim(id: number): Promise<void> {
  user = `${id}`;
  try {
    await wipe(new RegExp(`^import-unsent:(?!${id}$)`), isOther());
    localStorage.setItem(OWNER, user);
  } catch {
    // As above
  }
}
