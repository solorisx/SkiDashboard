/**
 * Sends the chosen files, one after the other, and follows their import. The state lives here and not in a component,
 * so both go on while the user is elsewhere in the app. It belongs to the user who chose the files: before each file
 * the server is asked who is signed in, and for anybody else everything is forgotten.
 */
import { type QueryClient, QueryObserver } from "@tanstack/react-query";
import { useSyncExternalStore } from "react";

import { ApiError, csrfToken, session } from "../api/client";
import { importsQuery, lastAsked, type Reason, removeFile, sendFile, type Sent, signedInAs } from "../api/imports";
import { beforeSending } from "./firstRun";

/** The server unpacks no more than this, and calls a larger file a wrong format: it is checked here. */
export const MAX_BYTES = 25 * 1024 * 1024;
export const MAX_FILES = 20;
/** A request that hasn't answered by then is given up, so that it doesn't hold up the rest. */
const TIMEOUT_MS = 180_000;
const ACCOUNT_TIMEOUT_MS = 30_000;
/** Where the number of files that a session's end left unsent waits, one place for each user. */
const LOST = "import-unsent";
const NAMES = /\.(gpx|fit)(\.gz)?$/i;

export type Problem = Reason | "wrong_type" | "zip" | "offline";

export type Item = {
  key: number;
  name: string;
  /** Kept while the file may have to be sent again. */
  file: File | null;
  /** The same file chosen twice has the same mark. */
  mark: string;
  step: "waiting" | "sending" | "sent" | "problem" | "held";
  problem?: Problem | undefined;
  sent?: Sent;
  /** Told once the file is done with: the server has answered about it, or it is refused or removed. */
  done?: (() => void) | undefined;
  /** When the answer came, and the number of the last list request made by then. */
  sentAt?: number;
  askedBefore?: number;
};

type State = {
  owner: number | null;
  items: Item[];
  /** Set by a 429: until when nothing more is accepted; 0 if the server didn't say. */
  until: number | null;
  /** Files left out of the last choice because there were too many. */
  leftOut: number;
  /** Somebody else has signed in, and what was chosen is forgotten. */
  switched: boolean;
  /** How many files weren't sent when the session ended. */
  lost: number;
};

const empty: State = { owner: null, items: [], until: null, leftOut: 0, switched: false, lost: 0 };
let state = empty;
let client: QueryClient | null = null;
let sending = false;
let watching: (() => void) | null = null;
/** Goes up when everything is forgotten: what was on its way then changes nothing any more. */
let generation = 0;
let lastKey = 0;
let request: AbortController | null = null;
let finished = new Set<number>();
const listeners = new Set<() => void>();

/** Would be lost if the page were closed. */
const unsent = ({ step, file }: Item) => step !== "sent" && file !== null;

function warn(event: BeforeUnloadEvent) {
  event.preventDefault();
}

function set(change: Partial<State>) {
  state = { ...state, ...change };
  if (state.items.some(unsent)) window.addEventListener("beforeunload", warn);
  else window.removeEventListener("beforeunload", warn);
  listeners.forEach((listener) => listener());
}

const update = (key: number, change: Partial<Item>) =>
  set({ items: state.items.map((item) => (item.key === key ? { ...item, ...change } : item)) });

const subscribe = (listener: () => void) => {
  listeners.add(listener);
  return () => listeners.delete(listener);
};

export const useSending = () => useSyncExternalStore(subscribe, () => state);

/** Forgets every file and stops what is on its way. */
export function reset() {
  generation += 1;
  request?.abort();
  watching?.();
  watching = null;
  sending = false;
  finished = new Set();
  set(empty);
}

/** The page is about to leave for sign-in: how many files aren't sent is noted, and nothing about them. */
session.ended = () => {
  const count = state.items.filter(unsent).length;
  try {
    if (count) sessionStorage.setItem(`${LOST}:${state.owner}`, String(count));
  } catch {
    // Without storage nothing can be said
  }
  reset();
};

/** Says once how many files the last session's end left unsent. */
export function recall(user: number) {
  try {
    const count = Number(sessionStorage.getItem(`${LOST}:${user}`));
    sessionStorage.removeItem(`${LOST}:${user}`);
    if (count) set({ lost: count });
  } catch {
    // Without storage there is nothing to say
  }
}

/** Another account: nothing of the one before stays, neither the chosen files nor what its screens have loaded. */
function switchAccount() {
  reset();
  set({ switched: true });
  // All but the loaded code; what is shown is asked for again
  void client?.resetQueries({ predicate: ({ queryKey }) => queryKey[0] !== "screen" });
}

/** The problem of a file that can't be sent at all. */
function refusal(file: File): Problem | undefined {
  if (/\.zip$/i.test(file.name)) return "zip";
  if (!NAMES.test(file.name)) return "wrong_type";
  if (!file.size) return "no_track";
  if (file.size > MAX_BYTES) return "too_large";
  return undefined;
}

/** Returns the keys of the files that will be sent: those not refused here. */
export function add(files: File[], owner: number, queryClient: QueryClient, settled?: (file: File) => void) {
  if (state.owner !== null && state.owner !== owner) reset();
  client = queryClient;
  const busy = new Set(state.items.filter((item) => ["waiting", "sending"].includes(item.step)).map((item) => item.mark));
  const chosen = new Map(files.map((file) => [`${file.name}/${file.size}/${file.lastModified}`, file]));
  const fresh = [...chosen].filter(([mark]) => !busy.has(mark));
  const added = fresh.slice(0, MAX_FILES).map(([mark, file]): Item => {
    const problem = refusal(file);
    const item = { key: ++lastKey, name: file.name, mark, done: settled && (() => settled(file)) };
    if (!problem) return { ...item, file, step: "waiting" };
    item.done?.();
    return { ...item, file: null, step: "problem", problem };
  });
  const marks = new Set(added.map((item) => item.mark));
  set({
    owner,
    items: [...added, ...state.items.filter((item) => !marks.has(item.mark))],
    switched: false,
    lost: 0,
    leftOut: fresh.length - added.length,
  });
  void run();
  return added.flatMap((item) => (item.file ? [item.key] : []));
}

/** Every file that waits for the user to send it again. */
export function sendRest() {
  set({
    items: state.items.map((item) =>
      item.file && (item.step === "held" || item.problem === "offline") ? { ...item, step: "waiting", problem: undefined } : item,
    ),
    until: null,
  });
  void run();
}

export function sendAgain(key: number) {
  update(key, { step: "waiting", problem: undefined });
  void run();
}

const settle = (key: number) => state.items.find((item) => item.key === key)?.done?.();

export function forget(key: number) {
  settle(key);
  set({ items: state.items.filter((item) => item.key !== key) });
}

/** Removes a file from the server's list, and from this one. */
export async function remove(id: number, queryClient: QueryClient) {
  const before = generation;
  await removeFile(id);
  if (before !== generation) return;
  set({ items: state.items.filter((item) => item.sent?.id !== id) });
  queryClient.setQueryData(importsQuery.queryKey, (data) => data && { ...data, files: data.files.filter((file) => file.id !== id) });
}

/** The file as it goes out: gzipped under its own name, as a request is limited to 2.5 MiB. */
async function packed(file: File): Promise<File> {
  if (/\.gz$/i.test(file.name) || typeof CompressionStream === "undefined") return file;
  const stream = new CompressionStream("gzip");
  const writer = stream.writable.getWriter();
  // Not awaited before reading: the stream takes no more until it is read
  const written = file.arrayBuffer().then(async (buffer) => {
    await writer.write(buffer);
    await writer.close();
  });
  const [, bytes] = await Promise.all([written, new Response(stream.readable).arrayBuffer()]);
  return new File([bytes], file.name);
}

async function run() {
  if (sending) return;
  sending = true;
  const mine = generation;
  for (;;) {
    // The first chosen of the newest choice stands first
    const item = state.items.find(({ step }) => step === "waiting");
    if (!item) break;
    await send(item, mine);
    if (mine !== generation) return;
  }
  sending = false;
}

/** A request that is given up after `ms`, or when everything is forgotten. */
async function limited<T>(ms: number, start: (signal: AbortSignal) => Promise<T>) {
  const controller = (request = new AbortController());
  const timer = window.setTimeout(() => controller.abort(), ms);
  try {
    return await start(controller.signal);
  } finally {
    window.clearTimeout(timer);
  }
}

async function send(item: Item, mine: number, secondTry = false): Promise<void> {
  update(item.key, { step: "sending" });
  let status = 0;
  let retryAfter = 0;
  try {
    // Listed as being sent meanwhile, so a reload warns
    if (client) await beforeSending(state.owner!, client);
    if (mine !== generation) return;
    // A file that can't be read, as one moved since it was chosen, is no matter of the connection
    const file = await packed(item.file!).catch(() => undefined);
    if (mine !== generation) return;
    if (!file) return update(item.key, { step: "problem", problem: "offline" });
    const form = new FormData();
    form.append("file", file, item.name);
    // In this order, with nothing slow after it: see `sendFile`
    const token = csrfToken();
    const signedIn = await limited(ACCOUNT_TIMEOUT_MS, signedInAs);
    if (mine !== generation) return;
    if (signedIn !== state.owner) return switchAccount();
    const sent = await limited(TIMEOUT_MS, (signal) =>
      sendFile(form, token, signal, (code, seconds) => {
        status = code;
        retryAfter = seconds;
      }),
    );
    if (mine !== generation) return;
    accept(item.key, sent);
  } catch (error) {
    if (mine !== generation) return;
    const code = error instanceof ApiError ? error.status : status;
    // A sign-in since the check: see who it was, and once more
    if (code === 403 && !secondTry) return send(item, mine, true);
    if (code === 429) return hold(retryAfter);
    const wrongType = code === 422 && (error as ApiError).code === "wrong_type";
    if (code === 413 || wrongType) {
      settle(item.key);
      return update(item.key, { step: "problem", problem: wrongType ? "wrong_type" : "too_large", file: null });
    }
    // Without an answer the connection is gone: the others wouldn't get through either
    if (!code) {
      const items = state.items.map((other): Item =>
        other.key === item.key || other.step === "waiting" ? { ...other, step: "problem", problem: "offline" } : other,
      );
      set({ items });
      // The file may have arrived, with only the answer lost
      return void client?.invalidateQueries({ queryKey: importsQuery.queryKey });
    }
    update(item.key, { step: "problem", problem: "failed" });
  }
}

function hold(seconds: number) {
  set({
    items: state.items.map((item): Item =>
      item.step === "sending" || item.step === "waiting" ? { ...item, step: "held" } : item,
    ),
    until: seconds ? Date.now() + seconds * 1000 : 0,
  });
}

function accept(key: number, sent: Sent) {
  // A file the server couldn't take for now is kept, to be sent again
  if (sent.result === "rejected") {
    const problem = sent.reason ?? "failed";
    const again = problem === "failed" || problem === "busy";
    if (!again) settle(key);
    return update(key, { step: "problem", problem, ...(again ? {} : { file: null }) });
  }
  settle(key);
  const items = state.items
    // Chosen again: the server's one file has one line
    .filter((item) => item.key === key || sent.id === null || item.sent?.id !== sent.id)
    .map((item): Item =>
      item.key === key ? { ...item, step: "sent", sent, sentAt: Date.now(), askedBefore: lastAsked() } : item,
    );
  set({ items });
  if (client) {
    watch(client);
    void client.invalidateQueries({ queryKey: importsQuery.queryKey });
  }
}

/**
 * Asks for the list every 5 seconds while something is pending, on whatever screen the user is, though not while the
 * page is hidden. A file that has become a day fetches days, areas and passes again.
 */
export function watch(queryClient: QueryClient) {
  client = queryClient;
  if (watching) return;
  const observer = new QueryObserver(queryClient, { ...importsQuery, refetchInterval: 5000 });
  const stop = observer.subscribe(({ data, isFetching }) => {
    if (!data) return;
    const done = data.files.filter((file) => file.state === "done" || file.state === "attached");
    if (done.some((file) => !finished.has(file.id))) {
      done.forEach((file) => finished.add(file.id));
      for (const queryKey of [["days"], ["areas"], ["passes"]]) void queryClient.invalidateQueries({ queryKey });
    }
    // Only an answer that knows of every file sent can say that nothing is left
    const knows = state.items.every((item) => item.askedBefore === undefined || data.asked > item.askedBefore);
    if (!isFetching && knows && !data.pending) {
      stop();
      watching = null;
    }
  });
  watching = stop;
}
