import type { Imports, ImportRow, Sent } from "../api/imports";
import type { Strava, Sync } from "../api/strava";

export const day = (id: number, date = "2026-03-20", area: string | null = "Fictive Peak") => ({ id, date, area });

export const importRow = (row: Partial<ImportRow> = {}): ImportRow => ({
  id: 1,
  name: "day.gpx",
  state: "pending",
  reason: null,
  sent_at: "2026-03-20T11:59:00Z",
  day: null,
  ...row,
});

export const imports = (files: ImportRow[] = []): Imports => ({
  bulk: false,
  pending: files.filter((file) => file.state === "pending").length,
  done: files.filter((file) => file.state === "done").length,
  attached: files.filter((file) => file.state === "attached").length,
  failed: files.filter((file) => file.state === "failed").length,
  newest_day_id: files.find((file) => file.day)?.day?.id ?? null,
  files,
});

export const sent = (answer: Partial<Sent> = {}): Sent => ({ result: "queued", reason: null, id: 1, day_id: null, ...answer });

export const stravaSync = (sync: Partial<Sync> = {}): Sync => ({
  state: "idle",
  total: 0,
  ok: 0,
  failed: 0,
  skipped: { not_ski: 0, deleted: 0, already_imported: 0 },
  reason: null,
  resume_at: null,
  ...sync,
});

/** Linked, set up and idle; synced on 20 March at 12:50 in Zurich. */
export const strava = (answer: Partial<Strava> = {}): Strava => ({
  connected: true,
  can_connect: true,
  first_import_days: 365,
  last_synced: "2026-03-20T11:50:00Z",
  sync: stravaSync(),
  history: null,
  may_write: false,
  may_read_private: false,
  missing: [],
  has_password: true,
  can_sign_in: true,
  days: 0,
  removing: false,
  ...answer,
});
