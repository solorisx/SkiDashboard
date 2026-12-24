/* oxlint-disable */
/**
 * Sends the ski files of a plan (see activity-archive.js) to the import requests, one at a time (ADR-0013).
 * ES module without dependencies or DOM access; `fetch`, the clock, visibility, the connection and the wake lock
 * can be passed in.
 *
 *   const queue = createUploadQueue({ files: result.ski, knownUrl, fileUrl, csrfToken, onChange });
 *   await queue.start();             // resolves with the last snapshot, when done or stopped
 *   queue.stop();                    // ends after the file being sent, which gets a few more seconds
 *   queue.replaceFiles(retry.ski);   // in state 'needs-file', after the same file was chosen again
 *
 * `onChange` gets a snapshot after every step:
 *   state: 'idle' | 'checking' | 'sending' | 'waiting' | 'paused' | 'needs-file' | 'stopped' | 'done'
 *   reason (stopped): 'user' | 'sign-in' | 'reload' | 'switched-off' | 'daily-limit' | 'storage-full'
 *   message: text for the reason; waitUntil: clock time in ms while waiting
 *   total, done, queued, duplicate, deleted, rejected, notSent
 *   failures: [{ name, result: 'rejected' | 'notSent', code, message }]
 *     code (null if rejected): 'busy', 'no-answer', 'http-<status>' or an ArchiveError code; message: the server's text
 */

export const TIMING = Object.freeze({
  gap: 250,
  busyDelay: 30_000,
  busyRetries: 3,
  errorDelay: 5_000,
  tries: 3,
  retryAfter: 60,
  maxRetryAfter: 3600,
  // A request is given up after `timeout`, plus the time its file takes at `slowestBytesPerSecond`
  // (400 kbit/s): 2 minutes for a small file, about 11 for one of 25 MB.
  timeout: 120_000,
  slowestBytesPerSecond: 50_000,
  offlineAbort: 5_000,
  stopAbort: 5_000,
});

const KNOWN_BATCH = 2000;

const MESSAGES = {
  user: 'Stopped.',
  'sign-in': 'Please sign in again.',
  reload: 'Please reload the page.',
  'switched-off': 'The import is switched off.',
  'daily-limit': 'Choose the same file again tomorrow; days already sent are skipped.',
  'storage-full': 'Your upload storage is full.',
};

const STOP_STATUS = { 403: 'reload', 404: 'switched-off' };
const RESULTS = new Set(['queued', 'duplicate', 'deleted', 'rejected', 'busy']);

const defaultClock = {
  now: () => Date.now(),
  setTimeout: (callback, ms) => globalThis.setTimeout(callback, ms),
  clearTimeout: (timer) => globalThis.clearTimeout(timer),
};

const defaultVisibility = {
  isHidden: () => globalThis.document?.visibilityState === 'hidden',
  subscribe(listener) {
    globalThis.document?.addEventListener('visibilitychange', listener);
    return () => globalThis.document?.removeEventListener('visibilitychange', listener);
  },
};

const defaultConnection = {
  isOnline: () => globalThis.navigator?.onLine !== false,
  subscribe(listener) {
    globalThis.addEventListener?.('online', listener);
    globalThis.addEventListener?.('offline', listener);
    return () => {
      globalThis.removeEventListener?.('online', listener);
      globalThis.removeEventListener?.('offline', listener);
    };
  },
};

const baseName = (name) => name.slice(name.lastIndexOf('/') + 1);

/** A Strava id the known-days request accepts; one bad id would fail the whole request. */
const isStravaId = (id) => typeof id === 'string' && /^\d{1,18}$/.test(id) && !/^0+$/.test(id);

export function createUploadQueue({
  files,
  knownUrl,
  fileUrl,
  csrfToken,
  onChange = () => {},
  fetch = (url, options) => globalThis.fetch(url, options),
  clock = defaultClock,
  visibility = defaultVisibility,
  connection = defaultConnection,
  wakeLock = globalThis.navigator?.wakeLock,
}) {
  // One item per file still to send; `file` is replaced when the plan is read again.
  let pending = files.map((file) => ({ file, busy: 0, notBefore: 0 }));
  const counts = { queued: 0, duplicate: 0, deleted: 0, rejected: 0, notSent: 0 };
  const failures = [];
  let state = 'idle';
  let reason = null;
  let message = '';
  let waitUntil = null;
  let stopRequested = false;
  let needsFile = false;
  let interruptions = 0;
  let lastRequest = null;
  let wakeUp = () => {};
  let changes = 0;
  let inFlight = null;
  let lock = null;
  let lockRequest = null;
  let lockWanted = false;
  let running = null;

  const snapshot = () => ({
    state,
    reason,
    message,
    waitUntil,
    total: files.length,
    done: Object.values(counts).reduce((sum, value) => sum + value, 0),
    ...counts,
    failures: [...failures],
  });

  function emit(next, until = null) {
    state = next;
    waitUntil = until;
    try {
      onChange(snapshot());
    } catch {
      // A broken listener must not end the sending.
    }
  }

  function halt(why, text = MESSAGES[why]) {
    if (reason) return;
    reason = why;
    message = text;
  }

  const stopped = () => stopRequested || reason !== null;
  const away = () => visibility.isHidden() || !connection.isOnline();

  function holdLock() {
    lockWanted = true;
    if (!wakeLock || lockRequest || (lock && !lock.released)) return;
    lockRequest = Promise.resolve()
      .then(() => wakeLock.request('screen'))
      .then((sentinel) => {
        lock = sentinel;
        if (!lockWanted) dropLock();
      })
      .catch(() => {}) // Not allowed, for example on low battery: send without it.
      .finally(() => {
        lockRequest = null;
      });
  }

  function dropLock() {
    lockWanted = false;
    const held = lock;
    lock = null;
    held?.release()?.catch(() => {});
  }

  function wake() {
    changes += 1;
    wakeUp();
  }

  /** `emit` and then sleep, unless the listener already changed something from inside the call. */
  async function emitAndSleep(next, until, ms) {
    const seen = changes;
    if (next) emit(next, until);
    if (seen === changes) await sleep(ms);
  }

  /** Sleeps until `ms` passed or something changed; without `ms` only a change ends it. */
  function sleep(ms) {
    return new Promise((resolve) => {
      let timer;
      wakeUp = () => {
        wakeUp = () => {};
        if (timer !== undefined) clock.clearTimeout(timer);
        resolve();
      };
      if (ms !== undefined) timer = clock.setTimeout(() => wakeUp(), ms);
    });
  }

  /** Waits out a pause. False if the queue is to stop. */
  async function ready() {
    for (;;) {
      if (stopRequested) halt('user');
      if (reason) return false;
      if (!needsFile && !away()) {
        holdLock();
        return true;
      }
      dropLock();
      const next = needsFile ? 'needs-file' : 'paused';
      await emitAndSleep(state === next ? null : next, null);
    }
  }

  /** Waits until the clock reaches `deadline`; `quiet` keeps the state (the short gap between requests). */
  async function waitFor(deadline, quiet = false) {
    for (;;) {
      if (!(await ready())) return false;
      const remaining = deadline - clock.now();
      if (remaining <= 0) return true;
      await emitAndSleep(quiet || state === 'waiting' ? null : 'waiting', deadline, remaining);
    }
  }

  async function readJson(response) {
    try {
      return await response.json();
    } catch {
      return null;
    }
  }

  const cancel = (timer) => timer !== undefined && clock.clearTimeout(timer);

  /** After a stop or once offline, the request in flight gets a few more seconds. */
  function limitRequest() {
    const request = inFlight;
    if (!request) return;
    if (stopRequested) {
      request.stopTimer ??= clock.setTimeout(() => {
        request.stopped = true;
        request.controller.abort();
      }, TIMING.stopAbort);
    }
    if (connection.isOnline()) {
      cancel(request.offlineTimer);
      request.offlineTimer = undefined;
    } else {
      request.offlineTimer ??= clock.setTimeout(() => request.controller.abort(), TIMING.offlineAbort);
    }
  }

  /** One attempt, aborted when it takes too long. Without an answer `response` is null. */
  async function request(url, headers, body, timeout) {
    const current = { controller: new AbortController(), stopped: false };
    inFlight = current;
    const timer = clock.setTimeout(() => current.controller.abort(), timeout);
    let response = null;
    let data = null;
    try {
      response = await fetch(url, {
        method: 'POST',
        headers: { 'X-CSRFToken': csrfToken, ...headers },
        body,
        redirect: 'manual',
        credentials: 'same-origin',
        signal: current.controller.signal,
      });
      // Inside the time limit: a body can stall too.
      if (response.status === 200 || (response.status >= 400 && response.status < 500)) {
        data = await readJson(response);
      }
    } catch {
      // No answer.
    } finally {
      inFlight = null;
      [timer, current.stopTimer, current.offlineTimer].forEach(cancel);
    }
    return { response, data, stopped: current.stopped };
  }

  /**
   * One request until it has an answer that counts: waits for limits and pauses, repeats after errors.
   * `build` makes the body anew for every attempt, so no file stays in memory between them.
   * Returns { data }, { failed: { code, message } } or { halted: true }.
   */
  async function send(url, headers, build, accept, sending, item) {
    let tries = 0;
    const failed = (code, text) => ({ failed: { code, message: typeof text === 'string' ? text : '' } });
    for (;;) {
      if (lastRequest !== null && !(await waitFor(lastRequest + TIMING.gap, true))) return { halted: true };
      if (!(await ready())) return { halted: true };
      emit(sending);

      let built;
      try {
        built = await build();
      } catch (error) {
        if (error?.code !== 'read-failed') return failed(error?.code || 'read-error');
        // Failing again after the file was chosen anew: this one file cannot be read.
        if (item.unreadable) return failed('read-failed');
        item.unreadable = true;
        needsFile = true;
        continue;
      }
      if (item) item.unreadable = false;
      // Reading takes a while: the page may have been hidden or stopped meanwhile.
      if (stopRequested || away()) continue;

      const before = interruptions;
      const timeout = TIMING.timeout + Math.ceil(built.size / TIMING.slowestBytesPerSecond) * 1000;
      const answer = await request(url, headers, built.body, timeout);
      built = null;
      const { response, data } = answer;
      const status = response?.status ?? 0;
      if (response && (response.type === 'opaqueredirect' || (status >= 300 && status < 400))) {
        halt('sign-in');
        return { halted: true };
      }
      if (STOP_STATUS[status]) {
        halt(STOP_STATUS[status]);
        return { halted: true };
      }
      lastRequest = clock.now();
      if (status === 429) {
        const header = response.headers.get('Retry-After') ?? '';
        const seconds = /^\d+$/.test(header) ? Math.max(1, Number(header)) : TIMING.retryAfter;
        if (seconds > TIMING.maxRetryAfter) {
          halt('daily-limit');
          return { halted: true };
        }
        if (!(await waitFor(lastRequest + seconds * 1000))) return { halted: true };
        continue;
      }
      if (status === 200 && data && accept(data)) return { data };
      if (status >= 400 && status < 500) return failed(`http-${status}`, data?.message);
      // Given up because of a stop: the file stays unsent.
      if (answer.stopped) {
        halt('user');
        return { halted: true };
      }
      // A request cut off by a pause does not count as a try; the server knows a file it already has.
      if (away() || interruptions !== before) continue;
      tries += 1;
      if (tries >= TIMING.tries) return failed(response ? `http-${status}` : 'no-answer');
      if (!(await waitFor(lastRequest + TIMING.errorDelay))) return { halted: true };
    }
  }

  function record(item, result, { code = null, message: text = '' } = {}) {
    pending.splice(pending.indexOf(item), 1);
    counts[result] += 1;
    if (result === 'rejected' || result === 'notSent') {
      failures.push({ name: item.file.name, result, code, message: text });
    }
  }

  /** Drops the files the server has or the user deleted. Without an answer all are sent; `file/` checks too. */
  async function skipKnown() {
    const ids = [...new Set(pending.map((item) => item.file.stravaId).filter(isStravaId))];
    for (let at = 0; at < ids.length; at += KNOWN_BATCH) {
      const body = JSON.stringify({ strava_ids: ids.slice(at, at + KNOWN_BATCH) });
      const answer = await send(
        knownUrl,
        { 'Content-Type': 'application/json' },
        () => ({ body, size: 0 }),
        (data) => Array.isArray(data.imported) && Array.isArray(data.deleted),
        'checking',
      );
      if (answer.halted) return;
      if (!answer.data) continue;
      const imported = new Set(answer.data.imported);
      const deleted = new Set(answer.data.deleted);
      for (const item of [...pending]) {
        if (deleted.has(item.file.stravaId)) record(item, 'deleted');
        else if (imported.has(item.file.stravaId)) record(item, 'duplicate');
      }
      emit('checking');
    }
  }

  async function form(item) {
    const { file } = item;
    const data = new FormData();
    const bytes = await file.read();
    data.append('file', new Blob([bytes]), baseName(file.name));
    if (file.stravaId !== null && file.stravaId !== undefined) data.append('strava_id', file.stravaId);
    data.append('title', file.title ?? '');
    data.append('sport_type', file.sportType ?? '');
    return { body: data, size: bytes.length };
  }

  async function sendFiles() {
    while (pending.length) {
      const item = pending[0];
      if (!(await waitFor(item.notBefore))) return;
      const answer = await send(fileUrl, {}, () => form(item), (data) => RESULTS.has(data.status), 'sending', item);
      if (answer.halted) return;
      if (!answer.data) {
        record(item, 'notSent', answer.failed);
      } else if (answer.data.status !== 'busy') {
        record(item, answer.data.status, { message: answer.data.message });
        if (answer.data.stop) halt('storage-full', answer.data.message || MESSAGES['storage-full']);
      } else if (item.busy < TIMING.busyRetries) {
        item.busy += 1;
        item.notBefore = clock.now() + TIMING.busyDelay;
        pending.push(pending.shift());
      } else {
        record(item, 'notSent', { code: 'busy' });
      }
      emit('sending');
      if (stopped() && pending.length) {
        if (stopRequested) halt('user');
        return;
      }
    }
  }

  function changed() {
    if (away()) interruptions += 1;
    limitRequest();
    wake();
  }

  async function run() {
    const unsubscribe = [visibility.subscribe(changed), connection.subscribe(changed)];
    try {
      await skipKnown();
      await sendFiles();
    } finally {
      unsubscribe.forEach((off) => off());
      dropLock();
    }
    // A stop that came with the last file changes nothing.
    if (!pending.length && (reason === 'user' || reason === null)) {
      reason = null;
      message = '';
      emit('done');
    } else {
      emit('stopped');
    }
    return snapshot();
  }

  return {
    start() {
      running ??= run();
      return running;
    },
    stop() {
      stopRequested = true;
      limitRequest();
      wake();
    },
    /** False, and nothing changes, if a file still to send is not in the new list. */
    replaceFiles(next) {
      const byName = new Map(next.map((file) => [file.name, file]));
      if (!pending.every((item) => byName.has(item.file.name))) return false;
      for (const item of pending) item.file = byName.get(item.file.name);
      needsFile = false;
      wake();
      return true;
    },
  };
}
