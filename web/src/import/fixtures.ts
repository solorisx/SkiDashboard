import type { Imports, ImportRow, Sent } from "../api/imports";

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
