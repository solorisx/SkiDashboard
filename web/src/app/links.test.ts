/** Where the client leads out of /app/. An old page that moved leads straight back (core/moved.py): no link to one. */
import { expect, test } from "vitest";

const sources = import.meta.glob<string>(["../**/*.{ts,tsx}", "!../**/*.test.{ts,tsx}", "!../test/**", "!../generated/**"], {
  query: "?raw",
  import: "default",
  eager: true,
});

/** A string that starts like a path, without its query. */
const LITERAL = /(["'`])(\/[^"'`\s?#]*)([?#][^"'`]*)?\1/g;
/** Where the server's pages are: an address there counts with and without the final slash. */
const SERVER = /^\/(accounts|activities|admin|cost|coverage|email|home|manage|old-app|osm|premium|privacy|terms|webhooks)(\/|$)/;
/** The start page, which leads a signed-in user into the client: where the browser is sent there. */
const START = /(?:href=\{?|href:\s*|navigation\.assign\(|location\.replace\()\s*(["'`])\/\1/;

test("leads only to pages that stay", () => {
  const found = new Set<string>();
  for (const [file, source] of Object.entries(sources)) {
    if (START.test(source)) found.add(`/ in ${file}`);
    for (const [, , path] of source.matchAll(LITERAL)) {
      // The client's own screens have no final slash
      if (path !== "/" && !path!.startsWith("/app/") && (path!.endsWith("/") || SERVER.test(path!))) found.add(path!);
    }
  }

  expect([...found].toSorted()).toEqual([
    "/ in ../offline/signOut.ts", // once the session has ended
    "/accounts/delete/",
    "/accounts/email/",
    "/accounts/export/",
    "/accounts/login/", // where an ended session leads
    "/accounts/logout/",
    "/accounts/password/change/",
    "/accounts/password/set/",
    "/accounts/strava/login/",
    "/activities/${id}/share-image/", // a download
    "/activities/insights/${label}/share-image/", // the picture of a season
    "/admin/", // the admin, for staff
    "/api/profile-timezone/", // not a page: the time zone is sent there
    "/coverage/",
    "/coverage/passes/",
    "/home/", // for a user without the client, who stays there
    "/more/", // a pattern, not an address
    "/privacy/",
    "/terms/",
  ]);
});
