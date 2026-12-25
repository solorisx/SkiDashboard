/** Where the client leads out of /app/. An old page that moved leads straight back (core/moved.py): no link to one. */
import { expect, test } from "vitest";

const sources = import.meta.glob<string>(["../**/*.{ts,tsx}", "!../**/*.test.{ts,tsx}", "!../test/**", "!../generated/**"], {
  query: "?raw",
  import: "default",
  eager: true,
});

/** Strings that are an address of the server: its pages end with a slash, the client's own screens don't. */
const ADDRESS = /(["'`])(\/(?:[^"'`\s?]*\/)?)(\?[^"'`]*)?\1/g;

test("leads only to pages that stay", () => {
  const found = new Set<string>();
  for (const source of Object.values(sources))
    for (const [, , path] of source.matchAll(ADDRESS)) if (path !== "/" && !path!.startsWith("/app/")) found.add(path!);

  expect([...found].toSorted()).toEqual([
    "/accounts/delete/",
    "/accounts/email/",
    "/accounts/export/",
    "/accounts/login/", // where an ended session leads
    "/accounts/logout/",
    "/accounts/password/change/",
    "/accounts/password/set/",
    "/accounts/strava/login/",
    "/activities/${id}/share-image/", // a download
    "/api/profile-timezone/", // not a page: the time zone is sent there
    "/coverage/",
    "/home/", // for a user without the client, who stays there
    "/more/", // a pattern, not an address
    "/privacy/",
    "/terms/",
    "/trips/",
  ]);
});
