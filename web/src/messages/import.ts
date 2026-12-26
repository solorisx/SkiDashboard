import type { Reason } from "../api/imports";
import { translator } from ".";
import { app } from "./en/app";
import { imports } from "./en/import";
import { strava } from "./en/strava";

// The texts of the import screen, loaded with it and not with the app
export const { t, tn } = translator({ ...app, ...strava, ...imports });

/** What to say about a file by the server's reason, or by why it can't be sent. */
export const PROBLEMS: Record<Reason | "wrong_type" | "zip" | "offline", Parameters<typeof t>[0]> = {
  wrong_format: "import.wrongFile",
  wrong_type: "import.wrongFile",
  zip: "import.zip",
  no_track: "import.noTrack",
  no_elevation: "import.noElevation",
  too_large: "import.tooLarge",
  storage_full: "import.storageFull",
  known: "import.known",
  deleted: "import.deleted",
  busy: "import.offline",
  offline: "import.offline",
  failed: "import.failed",
};
