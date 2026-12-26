/**
 * A Strava export or many files: reads them in the browser, sends the ski days with the copy of the current page's
 * queue and keeps the state here, so that sending goes on while the user is elsewhere in the app (ADR-0013). The
 * reader and the queue are loaded when such files are chosen.
 */
import type { QueryClient } from "@tanstack/react-query";
import { useSyncExternalStore } from "react";

import { csrfToken, reloadOnceAnswered, session } from "../api/client";
import { importsQuery } from "../api/imports";
import type { Entry, Plan } from "./archive.js";
import type { Snapshot } from "./queue.js";
import { watch } from "./send";

const KNOWN = "/api/v1/imports/known";
const FILES = "/api/v1/imports/files";

export type Trouble =
  | "one-zip"
  | "other-file"
  | "extract"
  | "empty-zip"
  | "unpack-export"
  | "csv-misplaced"
  | "not-zip"
  | "too-many-ski-files"
  | "read-failed"
  | "not-loaded"
  | "unreadable";
/** These are solved by choosing the unpacked folder. */
export const NEEDS_FOLDER: ReadonlySet<Trouble> = new Set(["extract", "unpack-export", "csv-misplaced"]);

export type Preview = {
  plan: Plan;
  hasCsv: boolean;
  /** GPX and FIT files of the export that its activities.csv doesn't list. */
  notListed: number;
  /** Type names that can be counted as skiing, most frequent first. */
  types: [string, number][];
  /** Those the user counts, by name. */
  labels: Record<string, string>;
  replanning: boolean;
};

type State = {
  owner: number | null;
  phase: "idle" | "reading" | "preview" | "running" | "result";
  /** What was chosen: one name, a folder's name or a number of files. */
  chosen: { name: string; folder: boolean } | { files: number } | null;
  trouble: Trouble | null;
  preview: Preview | null;
  snapshot: Snapshot | null;
  stopping: boolean;
};

const empty: State = {
  owner: null,
  phase: "idle",
  chosen: null,
  trouble: null,
  preview: null,
  snapshot: null,
  stopping: false,
};
let state = empty;
let entries: Entry[] = [];
/** A choice that is not read because a part of the app did not load, until it has: for "Try again". */
let kept: { files: File[]; folder: boolean; owner: number; loaded: (() => void) | undefined } | null = null;
let queue: { stop: () => void; replaceFiles: (files: Plan["ski"]) => boolean } | null = null;
/** Goes up with every choice, and when everything is forgotten: what was on its way then changes nothing. */
let generation = 0;
let picks = 0;
const listeners = new Set<() => void>();

const warn = (event: BeforeUnloadEvent) => event.preventDefault();

function set(change: Partial<State>) {
  state = { ...state, ...change };
  if (state.phase === "running") window.addEventListener("beforeunload", warn);
  else window.removeEventListener("beforeunload", warn);
  listeners.forEach((listener) => listener());
}

const subscribe = (listener: () => void) => {
  listeners.add(listener);
  return () => listeners.delete(listener);
};

export const useBulk = () => useSyncExternalStore(subscribe, () => state);

export function reset() {
  generation += 1;
  picks += 1;
  queue?.stop();
  queue = null;
  entries = [];
  kept = null;
  set(empty);
}

/** For another choice that doesn't come through `pick`. */
export function dropKept() {
  if (!kept) return;
  picks += 1;
  kept = null;
  set(empty);
}

/** Ski days of the chosen export that the server hasn't got: while sending, or after a stop. */
function unsentDays() {
  const { phase, snapshot, preview } = state;
  if (snapshot && (phase === "running" || phase === "result")) return snapshot.total - snapshot.done + snapshot.notSent;
  return phase === "running" ? preview!.plan.ski.length : 0;
}

// Signed out, by the app or by a 401: nothing stays, and nothing holds the page back. How many days weren't sent is
// noted where the files sent one by one are (send.ts), and said after the next sign-in
const ended = session.ended;
session.ended = () => {
  const count = unsentDays();
  ended();
  try {
    const note = `import-unsent:${state.owner}`;
    if (count) sessionStorage.setItem(note, String(count + Number(sessionStorage.getItem(note))));
  } catch {
    // Without storage nothing can be said
  }
  reset();
};

/** A file as it goes out: gzipped, as a request is limited to 2.5 MiB. */
async function packed(file: File): Promise<Blob> {
  if (/\.gz$/i.test(file.name) || typeof CompressionStream === "undefined") return file;
  const stream = new CompressionStream("gzip");
  const writer = stream.writable.getWriter();
  // Not awaited before reading: the stream takes no more until it is read
  const written = file.arrayBuffer().then(async (buffer) => {
    await writer.write(buffer);
    await writer.close();
  });
  const [, bytes] = await Promise.all([written, new Response(stream.readable).arrayBuffer()]);
  return new Blob([bytes]);
}

async function body(url: string, sent: RequestInit["body"]) {
  if (url === KNOWN) return JSON.stringify({ strava_activities: JSON.parse(sent as string).strava_ids });
  const old = sent as FormData;
  const file = old.get("file") as File;
  const form = new FormData();
  form.append("file", await packed(file), file.name);
  form.append("bulk", "true");
  const id = old.get("strava_id");
  if (id !== null) form.append("strava_activity", id);
  form.append("title", old.get("title") ?? "");
  form.append("sport_type", old.get("sport_type") ?? "");
  return form;
}

const redirect = () => new Response(null, { status: 302 });

/**
 * The queue speaks the requests of the current page: this asks the API instead and answers as that page's server would.
 * A rejected file's `message` is the API's reason code. Signed out, or signed in as somebody else than `owner`, is a
 * redirect: the queue's sign to stop. A sign-in after that check renews the CSRF token, which the queue keeps from
 * before it, so the server refuses the next request.
 */
export function translator(owner: number) {
  let checked = false;
  return async (url: string, options: RequestInit) => {
    if (!checked) {
      // Without the app's client: that one would leave for sign-in by itself
      const response = await globalThis.fetch("/api/v1/me", { credentials: "same-origin", signal: options.signal! });
      if (response.status === 401) return redirect();
      if (!response.ok) return new Response(null, { status: response.status });
      if (((await response.json()) as { id: number }).id !== owner) return redirect();
      checked = true;
    }
    const response = await globalThis.fetch(url, { ...options, body: await body(url, options.body) });
    if (response.type === "opaqueredirect") return response;
    if (response.status === 401) return redirect();
    const data = await response.json().catch(() => null);
    const retry = response.headers.get("Retry-After");
    const answer = (value: unknown) =>
      new Response(JSON.stringify(value), { status: response.status, headers: retry ? { "Retry-After": retry } : {} });
    if (!response.ok) return answer({ message: data?.error?.message });
    if (url === KNOWN || !data) return answer(data);
    return answer({ status: data.result, message: data.reason ?? "" });
  };
}

const isZip = (files: File[], folder: boolean) => !folder && files.some((file) => /\.zip$/i.test(file.name));

/** How many GPX and FIT files of the export have no row in its activities.csv. */
async function countNotListed(found: Entry[]) {
  const csv = found.find((entry) => entry.name === "activities.csv");
  if (!csv) return 0;
  const listed = new Set(new TextDecoder().decode(await csv.read()).match(/activities\/[^,"\r\n]+/g));
  return found.filter(({ name, loose }) => {
    if (!/\.(gpx|fit)(\.gz)?$/i.test(name)) return false;
    // Other folders of an export hold GPX files too, such as planned routes
    if (name.startsWith("activities/")) return !listed.has(name);
    return loose && !listed.has(`activities/${name}`);
  }).length;
}

function troubleOf(error: unknown): Trouble {
  const { code, needsExtractedFiles } = (error ?? {}) as { code?: string; needsExtractedFiles?: boolean };
  if (needsExtractedFiles) return "extract";
  const known: Trouble[] = ["csv-misplaced", "not-zip", "too-many-ski-files", "read-failed"];
  return known.find((trouble) => trouble === code) ?? "unreadable";
}

/** Why a preview without a ski day has none, if the types of the export don't decide. */
function nothingFound(preview: Preview, emptyZip: boolean): Trouble | null {
  if (emptyZip) return "empty-zip";
  if (preview.plan.ski.length || typesDecide(preview)) return null;
  return "unpack-export";
}

/** Nothing is missing or unreadable, so the types of the export decide. */
export const typesDecide = ({ plan, types }: Preview) =>
  !plan.ski.length && types.length > 0 && !plan.noFile && !Object.keys(plan.unsupported).length;

/** The reader and the queue, both before anything is read: sending can't fail for this later. */
const reader = () => Promise.all([import("./archive.js"), import("./queue.js")]);

/**
 * Reads what was chosen. While the files are being sent, it only gives the queue the same files anew. `again`: "Try
 * again" after a part didn't load. `loaded` is told once the parts are there.
 */
export async function pick(files: File[], folder: boolean, owner: number, loaded?: () => void, again = false) {
  if (state.owner !== null && state.owner !== owner) reset();
  const run = ++picks;
  if (!again) kept = null;
  const resuming = state.phase === "running";
  const chosen: State["chosen"] = folder
    ? { name: files[0]!.webkitRelativePath.split("/")[0]!, folder: true }
    : files.length === 1
      ? { name: files[0]!.name, folder: false }
      : { files: files.length };
  if (resuming) set({ trouble: null, chosen });
  else {
    entries = [];
    set({ ...empty, owner, chosen, phase: "reading" });
  }
  const fail = (trouble: Trouble) => set(resuming ? { trouble } : { trouble, phase: "idle" });
  let parts: Awaited<ReturnType<typeof reader>>;
  try {
    parts = await reader();
  } catch {
    if (run !== picks) return;
    kept = { files, folder, owner, loaded };
    fail("not-loaded");
    // The browser may keep a failed import: after a second failure only a reload helps
    // Not over a choice made while the server was asked
    if (again) void reloadOnceAnswered(() => run === picks);
    return;
  }
  if (run !== picks) return;
  kept = null;
  loaded?.();
  try {
    const [{ openFiles, openZip, plan }] = parts;
    const zip = isZip(files, folder);
    if (zip && files.length > 1) return run === picks ? fail("one-zip") : undefined;
    const found = zip ? await openZip(files[0]!) : await openFiles(files);
    const labels = resuming ? state.preview!.labels : {};
    const result = await plan(found, { labels });
    if (run !== picks) return;
    if (resuming) {
      if (!queue?.replaceFiles(result.ski)) set({ trouble: "other-file" });
      return;
    }
    const notListed = await countNotListed(found);
    if (run !== picks) return;
    entries = found;
    const preview: Preview = {
      plan: result,
      hasCsv: found.some((entry) => entry.name === "activities.csv"),
      notListed,
      // Kept from the first plan, so that a chosen type stays on the list
      types: [
        ...result.unknownTypes.map(({ label, count }): [string, number] => [label, count]),
        ...Object.entries(result.otherTypes),
      ].toSorted((a, b) => b[1] - a[1]),
      labels,
      replanning: false,
    };
    set({ phase: "preview", preview, trouble: nothingFound(preview, zip && !found.length) });
  } catch (error) {
    if (run === picks) fail(troubleOf(error));
  }
}

export function tryAgain() {
  if (kept) void pick(kept.files, kept.folder, kept.owner, kept.loaded, true);
}

/** Counts a type name of the export as `sportType`, or with "" not at all. */
export async function chooseType(label: string, sportType: string) {
  const before = state.preview!;
  const run = ++picks;
  const labels = new Map(Object.entries(before.labels));
  if (sportType) labels.set(label, sportType);
  else labels.delete(label);
  const preview = { ...before, labels: Object.fromEntries(labels), replanning: true };
  // Until the new plan is there, the old one must not be started
  set({ preview });
  try {
    const [{ plan }] = await reader();
    const result = await plan(entries, { labels: preview.labels });
    if (run === picks) set({ preview: { ...preview, plan: result, replanning: false }, trouble: null });
  } catch (error) {
    if (run === picks) set({ phase: "idle", preview: null, trouble: troubleOf(error) });
  }
}

/** Sends the ski days of the preview, or what is left of them: what the server has is skipped. */
export async function start(queryClient: QueryClient) {
  const { preview, owner, phase } = state;
  if (phase === "running" || !preview?.plan.ski.length || preview.replanning || owner === null) return;
  const mine = ++generation;
  set({ phase: "running", snapshot: null, stopping: false, trouble: null });
  let sent = 0;
  try {
    const { createUploadQueue } = await import("./queue.js");
    if (mine !== generation) return;
    const made = createUploadQueue({
      files: preview.plan.ski,
      knownUrl: KNOWN,
      fileUrl: FILES,
      csrfToken: csrfToken(),
      fetch: translator(owner),
      onChange: (snapshot) => {
        if (mine !== generation) return;
        set({ snapshot });
        // So that the list follows what arrives
        if (snapshot.queued > sent) watch(queryClient);
        sent = snapshot.queued;
      },
    });
    queue = made;
    const finished = made.start();
    if (state.stopping) made.stop();
    const snapshot = await finished;
    if (mine !== generation) return;
    queue = null;
    set({ phase: "result", snapshot, stopping: false });
    void queryClient.invalidateQueries({ queryKey: importsQuery.queryKey });
    if (snapshot.queued) watch(queryClient);
  } catch {
    if (mine !== generation) return;
    queue = null;
    set({ phase: "preview", trouble: "unreadable" });
    void reloadOnceAnswered();
  }
}

export function stop() {
  set({ stopping: true });
  queue?.stop();
}

