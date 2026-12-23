// Run with `node --test core/js_tests/`; core/tests_js_modules.py does so in the Django suite.
// `fetch`, the clock, visibility and the connection are fakes: nothing waits and nothing is sent.
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { test } from 'node:test';

// Loaded as a data URL so that any Node version treats the plain `.js` file as an ES module.
const source = await readFile(new URL('../../static/js/utils/upload-queue.js', import.meta.url));
const { createUploadQueue } = await import(`data:text/javascript;base64,${source.toString('base64')}`);

const KNOWN = '/known/';
const FILE = '/file/';

const tick = () => new Promise((resolve) => setImmediate(resolve));

function fakeClock() {
  let now = 0;
  let next = 0;
  const timers = new Map();
  return {
    now: () => now,
    setTimeout: (callback, ms) => {
      timers.set((next += 1), { at: now + ms, callback });
      return next;
    },
    clearTimeout: (id) => timers.delete(id),
    /** Jumps to the next timer. False if there is none. */
    step() {
      const [id, timer] = [...timers].sort((a, b) => a[1].at - b[1].at)[0] ?? [];
      if (!timer) return false;
      timers.delete(id);
      now = timer.at;
      timer.callback();
      return true;
    },
  };
}

function fakeSignal(initial) {
  let value = initial;
  const listeners = new Set();
  return {
    get: () => value,
    set(next) {
      value = next;
      listeners.forEach((listener) => listener());
    },
    /** Changes without telling: a request can fail before the event arrives. */
    setQuietly(next) {
      value = next;
    },
    subscribe(listener) {
      listeners.add(listener);
      return () => listeners.delete(listener);
    },
    listeners,
  };
}

const json = (status, body, headers = {}) => new Response(JSON.stringify(body), { status, headers });
const html = (status) => new Response('<!doctype html><p>Page</p>', { status });
const answer = (status, extra) => json(200, { status, message: `${status} message`, ...extra });
const limited = (seconds) => json(429, { message: 'Too many requests.' }, seconds === null ? {} : { 'Retry-After': seconds });

const files = (count, extra = () => ({})) =>
  Array.from({ length: count }, (_, index) => ({
    name: `activities/${count - index}.gpx`,
    stravaId: String(count - index),
    title: 'Day',
    sportType: 'AlpineSki',
    read: async () => new Uint8Array([1, 2, 3]),
    ...extra(index),
  }));

/**
 * A queue against a fake server. `respond(request)` answers a `file/` request (a Response, or a thrown error);
 * `known` answers `known/`.
 */
function setup(list, { respond = () => answer('queued'), known, react, ...options } = {}) {
  const clock = fakeClock();
  const hidden = fakeSignal(false);
  const online = fakeSignal(true);
  const sent = [];
  const states = [];
  const locks = [];
  let open = 0;
  const fetch = async (url, init) => {
    assert.equal(open, 0, 'only one request at a time');
    open += 1;
    try {
      assert.equal(init.redirect, 'manual');
      assert.equal(init.headers['X-CSRFToken'], 'token');
      const request = { url, at: clock.now(), init };
      if (url === KNOWN) {
        request.ids = JSON.parse(init.body).strava_ids;
        sent.push(request);
        return await (known ? known(request) : json(200, { imported: [], deleted: [] }));
      }
      request.name = init.body.get('file').name;
      request.form = init.body;
      sent.push(request);
      // As `fetch` does, an abort rejects a request that has no answer.
      const aborted = new Promise((_, reject) => {
        init.signal.addEventListener('abort', () => {
          request.abortedAt = clock.now();
          reject(new DOMException('aborted', 'AbortError'));
        });
      });
      return await Promise.race([respond(request), aborted]);
    } finally {
      open -= 1;
    }
  };
  const queue = createUploadQueue({
    files: list,
    knownUrl: KNOWN,
    fileUrl: FILE,
    csrfToken: 'token',
    fetch,
    clock,
    visibility: { isHidden: hidden.get, subscribe: hidden.subscribe },
    connection: { isOnline: online.get, subscribe: online.subscribe },
    wakeLock: {
      request: async () => {
        const lock = { released: false, release: async () => (lock.released = true) };
        locks.push(lock);
        return lock;
      },
    },
    onChange: (snapshot) => {
      states.push(snapshot);
      react?.(snapshot, queue);
    },
    ...options,
  });
  const last = () => states.at(-1);

  /** Runs the queue until it ends, needs something from outside, or `until` holds. */
  async function drive(until = () => false) {
    for (let idle = 0, steps = 0; steps < 100_000; steps += 1) {
      await tick();
      if (until() || ['done', 'stopped'].includes(last()?.state)) return last();
      if (clock.step()) idle = 0;
      else if ((idle += 1) > 20) return last();
    }
    throw new Error('the queue does not settle');
  }
  const run = () => {
    queue.start();
    return drive();
  };
  const fileRequests = () => sent.filter((request) => request.url === FILE);
  return { queue, clock, hidden, online, sent, states, locks, last, drive, run, fileRequests };
}

const assertCounts = (snapshot, expected) => {
  const all = { queued: 0, duplicate: 0, deleted: 0, rejected: 0, notSent: 0, ...expected };
  for (const [key, value] of Object.entries(all)) assert.equal(snapshot[key], value, key);
};

test('known days are not sent and the rest goes in plan order with its details', async () => {
  const list = files(4);
  list[3] = { ...list[3], name: 'activities/sub/1.fit.gz', stravaId: null, title: '' };
  const env = setup(list, { known: () => json(200, { imported: ['4'], deleted: ['3'] }) });

  const end = await env.run();

  assert.deepEqual(env.sent[0].ids, ['4', '3', '2']);
  assert.equal(env.sent[0].init.headers['Content-Type'], 'application/json');
  const [second, first] = env.fileRequests();
  assert.deepEqual([second.name, first.name], ['2.gpx', '1.fit.gz']);
  assert.equal(second.form.get('strava_id'), '2');
  assert.equal(second.form.get('title'), 'Day');
  assert.equal(second.form.get('sport_type'), 'AlpineSki');
  assert.equal(first.form.has('strava_id'), false);
  assert.ok(first.at - second.at >= 250);
  assert.ok(!env.states.some((snapshot) => snapshot.state === 'waiting'));
  assert.equal(end.state, 'done');
  assert.equal(end.total, 4);
  assert.equal(end.done, 4);
  assertCounts(end, { queued: 2, duplicate: 1, deleted: 1 });
});

test('without ids there is no known request, and more than 2,000 are asked in parts', async () => {
  const none = setup(files(2, () => ({ stravaId: null })));
  await none.run();
  assert.equal(none.sent.filter((request) => request.url === KNOWN).length, 0);

  const many = setup(files(2001), { known: ({ ids }) => json(200, { imported: ids, deleted: [] }) });
  const end = await many.run();
  assert.deepEqual(many.sent.map((request) => request.ids.length), [2000, 1]);
  assertCounts(end, { duplicate: 2001 });
});

test('a failing known request leaves every file to send', async () => {
  const env = setup(files(2), { known: () => html(500) });
  const end = await env.run();
  assert.equal(env.sent.filter((request) => request.url === KNOWN).length, 3);
  assertCounts(end, { queued: 2 });
});

test('450 files finish on their own after the hourly limit', async () => {
  let stored = 0;
  let reset = null;
  const env = setup(files(450), {
    respond: ({ at }) => {
      if (stored === 400 && (reset === null || at < reset)) {
        reset ??= at + 1800_000;
        return limited(1800);
      }
      stored += 1;
      return answer('queued');
    },
  });

  const end = await env.run();

  assert.equal(end.state, 'done');
  assertCounts(end, { queued: 450 });
  const requests = env.fileRequests();
  assert.equal(requests.length, 451);
  assert.equal(requests[401].name, requests[400].name);
  assert.ok(requests[401].at - requests[400].at >= 1800_000);
  const waiting = env.states.find((snapshot) => snapshot.state === 'waiting' && snapshot.waitUntil > 1800_000);
  assert.ok(waiting);
});

test('a wait of over an hour stops', async () => {
  const env = setup(files(3), { respond: () => limited(3601) });
  const end = await env.run();
  assert.equal(end.state, 'stopped');
  assert.equal(end.reason, 'daily-limit');
  assert.equal(end.message, 'Choose the same file again tomorrow; days already sent are skipped.');
  assert.equal(env.fileRequests().length, 1);
  assert.equal(end.done, 0);
});

test('a wait of exactly an hour is waited out, and a missing Retry-After means a minute', async () => {
  const replies = [limited(3600), limited(null), limited('soon')];
  const env = setup(files(1), { respond: () => replies.shift() ?? answer('queued') });
  const end = await env.run();
  assertCounts(end, { queued: 1 });
  const at = env.fileRequests().map((request) => request.at);
  assert.deepEqual([at[1] - at[0], at[2] - at[1], at[3] - at[2]], [3600_000, 60_000, 60_000]);
});

test('each status is counted, with the reason of a rejection', async () => {
  const replies = ['queued', 'duplicate', 'deleted', 'rejected'];
  const env = setup(files(4), { respond: () => answer(replies.shift()) });
  const end = await env.run();
  assertCounts(end, { queued: 1, duplicate: 1, deleted: 1, rejected: 1 });
  assert.deepEqual(end.failures, [
    { name: 'activities/1.gpx', result: 'rejected', code: null, message: 'rejected message' },
  ]);
});

test('a full storage stops', async () => {
  const env = setup(files(3), { respond: () => answer('rejected', { stop: true, message: 'Full.' }) });
  const end = await env.run();
  assert.deepEqual([end.state, end.reason, end.message], ['stopped', 'storage-full', 'Full.']);
  assert.equal(env.fileRequests().length, 1);
  assertCounts(end, { rejected: 1 });
});

test('busy files come again at the end, three times, 30 seconds apart', async () => {
  const env = setup(files(3), { respond: ({ name }) => answer(name === '3.gpx' ? 'busy' : 'queued') });
  const end = await env.run();
  const requests = env.fileRequests();
  assert.deepEqual(requests.map((request) => request.name), ['3.gpx', '2.gpx', '1.gpx', '3.gpx', '3.gpx', '3.gpx']);
  for (const index of [3, 4, 5]) assert.ok(requests[index].at - requests[index === 3 ? 0 : index - 1].at >= 30_000);
  assertCounts(end, { queued: 2, notSent: 1 });
  assert.deepEqual(end.failures, [{ name: 'activities/3.gpx', result: 'notSent', code: 'busy', message: '' }]);
});

test('400 and other client errors give up on that file only', async () => {
  const replies = [json(400, { message: 'The request is not valid.' }), html(400), html(413)];
  const env = setup(files(4), { respond: () => replies.shift() ?? answer('queued') });
  const end = await env.run();
  assertCounts(end, { queued: 1, notSent: 3 });
  assert.deepEqual(
    end.failures.map(({ result, code, message }) => [result, code, message]),
    [
      ['notSent', 'http-400', 'The request is not valid.'],
      ['notSent', 'http-400', ''],
      ['notSent', 'http-413', ''],
    ],
  );
  assert.equal(env.fileRequests().length, 4);
});

test('5xx, no answer and a page instead of JSON get three tries', async () => {
  const replies = {
    '4.gpx': () => html(502),
    '3.gpx': () => Promise.reject(new TypeError('network')),
    '2.gpx': () => html(200),
    '1.gpx': () => answer('queued'),
  };
  const env = setup(files(4), { respond: ({ name }) => replies[name]() });
  const end = await env.run();
  assert.equal(env.fileRequests().length, 10);
  assertCounts(end, { queued: 1, notSent: 3 });
  assert.deepEqual(end.failures.map((failure) => failure.code), ['http-502', 'no-answer', 'http-200']);
  const [first, second, third] = env.fileRequests().map((request) => request.at);
  assert.deepEqual([second - first, third - second], [5_000, 5_000]);
});

test('a redirect, 403 and 404 stop', async () => {
  const opaque = { type: 'opaqueredirect', status: 0, headers: new Headers() };
  const cases = [
    [opaque, 'sign-in'],
    [new Response(null, { status: 302, headers: { Location: '/accounts/login/' } }), 'sign-in'],
    [html(403), 'reload'],
    [html(404), 'switched-off'],
  ];
  for (const [response, reason] of cases) {
    for (const where of ['known', 'respond']) {
      const env = setup(files(3), { [where]: () => response });
      const end = await env.run();
      assert.deepEqual([end.state, end.reason, end.done], ['stopped', reason, 0]);
      assert.equal(env.sent.length, where === 'known' ? 1 : 2);
      assert.equal(env.hidden.listeners.size + env.online.listeners.size, 0);
    }
  }
});

for (const [label, leave, back] of [
  ['hidden', (env) => env.hidden.set(true), (env) => env.hidden.set(false)],
  ['offline', (env) => env.online.set(false), (env) => env.online.set(true)],
]) {
  test(`${label}: a dropped file is sent again and counted once`, async () => {
    let dropped = false;
    const env = setup(files(3), {
      respond: ({ name }) => {
        if (name === '2.gpx' && !dropped) {
          dropped = true;
          leave(env);
          throw new TypeError('network');
        }
        return answer(name === '2.gpx' ? 'duplicate' : 'queued');
      },
    });

    env.queue.start();
    await env.drive(() => env.last()?.state === 'paused');
    await env.drive();
    assert.equal(env.last().state, 'paused');
    assert.equal(env.fileRequests().length, 2);
    assert.equal(env.locks.at(-1).released, true);
    const locks = env.locks.length;

    back(env);
    const end = await env.drive();
    assert.equal(end.state, 'done');
    assert.deepEqual(env.fileRequests().map((request) => request.name), ['3.gpx', '2.gpx', '2.gpx', '1.gpx']);
    assertCounts(end, { queued: 2, duplicate: 1 });
    assert.ok(env.locks.length > locks);
    assert.ok(env.locks.every((lock) => lock.released));
  });
}

test('an answer that arrives while hidden counts, and nothing more is sent until visible', async () => {
  const env = setup(files(2), {
    respond: () => {
      env.hidden.set(true);
      return answer('queued');
    },
  });
  env.queue.start();
  await env.drive();
  assert.equal(env.last().state, 'paused');
  assert.equal(env.last().queued, 1);
  assert.equal(env.fileRequests().length, 1);
});

test('read-failed pauses until the same file is chosen again', async () => {
  const gone = () => Promise.reject(Object.assign(new Error('read-failed'), { code: 'read-failed' }));
  const list = files(3, (index) => (index === 1 ? { read: gone } : {}));
  const env = setup(list);

  env.queue.start();
  await env.drive();
  assert.equal(env.last().state, 'needs-file');
  assert.equal(env.last().queued, 1);
  assert.equal(env.locks.at(-1).released, true);
  assert.equal(env.queue.replaceFiles(files(1)), false);
  await env.drive();
  assert.equal(env.last().state, 'needs-file');

  assert.equal(env.queue.replaceFiles(files(3)), true);
  const end = await env.drive();
  assert.equal(end.state, 'done');
  assert.deepEqual(env.fileRequests().map((request) => request.name), ['3.gpx', '2.gpx', '1.gpx']);
  assertCounts(end, { queued: 3 });
});

test('a file that cannot be read is not sent, with the reason', async () => {
  const fail = () => Promise.reject(Object.assign(new Error('file-too-large'), { code: 'file-too-large' }));
  const env = setup(files(2, (index) => (index === 0 ? { read: fail } : {})));
  const end = await env.run();
  assertCounts(end, { queued: 1, notSent: 1 });
  assert.deepEqual(end.failures, [
    { name: 'activities/2.gpx', result: 'notSent', code: 'file-too-large', message: '' },
  ]);
});

test('stop ends after the current file', async () => {
  const env = setup(files(3), {
    respond: () => {
      env.queue.stop();
      return answer('queued');
    },
  });
  const end = await env.run();
  assert.deepEqual([end.state, end.reason, end.queued, end.done], ['stopped', 'user', 1, 1]);
  assert.equal(env.fileRequests().length, 1);
});

test('stop with the last file ends as done', async () => {
  const env = setup(files(1), {
    respond: () => {
      env.queue.stop();
      return answer('queued');
    },
  });
  const end = await env.run();
  assert.deepEqual([end.state, end.reason], ['done', null]);
});

test('stop ends a wait, a pause and a request for the file at once', async () => {
  const waiting = setup(files(2), { respond: () => limited(3000) });
  const paused = setup(files(2));
  paused.hidden.set(true);
  const gone = () => Promise.reject(Object.assign(new Error('read-failed'), { code: 'read-failed' }));
  const reading = setup(files(2, () => ({ read: gone })));

  for (const [env, state] of [[waiting, 'waiting'], [paused, 'paused'], [reading, 'needs-file']]) {
    env.queue.start();
    await env.drive(() => env.last()?.state === state);
    assert.equal(env.last().state, state);
    env.queue.stop();
    const end = await env.drive();
    assert.deepEqual([end.state, end.reason, end.done], ['stopped', 'user', 0]);
  }
});

test('works without a wake lock and when it is refused', async () => {
  for (const wakeLock of [null, { request: () => Promise.reject(new Error('refused')) }]) {
    const env = setup(files(2), { wakeLock });
    assertCounts(await env.run(), { queued: 2 });
  }
});

const never = () => new Promise(() => {});
const readFailed = () => Promise.reject(Object.assign(new Error('read-failed'), { code: 'read-failed' }));

test('a request without an answer is given up, later for a large file', async () => {
  const large = async () => new Uint8Array(25 * 1024 * 1024);
  for (const [read, limit] of [[undefined, 121_000], [large, 645_000]]) {
    const env = setup(files(1, () => (read ? { read } : {})), { respond: never });
    const end = await env.run();
    const requests = env.fileRequests();
    assert.equal(requests.length, 3);
    for (const request of requests) assert.equal(request.abortedAt - request.at, limit);
    assert.deepEqual([end.state, end.failures[0].code], ['done', 'no-answer']);
  }
});

test('a body that stalls is given up too', async () => {
  let signal;
  const env = setup(files(1), {
    respond: ({ init }) => {
      signal = init.signal;
      const stalled = () =>
        new Promise((_, reject) => signal.addEventListener('abort', () => reject(new Error('aborted'))));
      return { status: 200, headers: new Headers(), json: stalled };
    },
  });
  const end = await env.run();
  assert.deepEqual([end.state, end.notSent], ['done', 1]);
});

test('going offline aborts the request shortly after, without using up a try', async () => {
  let attempts = 0;
  const env = setup(files(1), {
    respond: () => {
      if ((attempts += 1) > 3) return answer('queued');
      env.online.set(false);
      return never();
    },
  });
  env.queue.start();
  for (let round = 1; round <= 3; round += 1) {
    await env.drive(() => env.fileRequests().length === round && env.last()?.state === 'paused');
    const request = env.fileRequests().at(-1);
    assert.equal(request.abortedAt - request.at, 5_000);
    env.online.set(true);
  }
  assertCounts(await env.drive(), { queued: 1 });
});

test('a short drop of the connection does not abort', async () => {
  const env = setup(files(1), {
    respond: () => {
      env.online.set(false);
      env.online.set(true);
      return new Promise((resolve) => env.clock.setTimeout(() => resolve(answer('queued')), 30_000));
    },
  });
  assertCounts(await env.run(), { queued: 1 });
  assert.equal(env.fileRequests()[0].abortedAt, undefined);
});

test('stop gives the request in flight a few seconds and leaves the file unsent, also on its last try', async () => {
  for (const failuresFirst of [0, 2]) {
    let attempts = 0;
    const env = setup(files(2), {
      respond: () => {
        if ((attempts += 1) <= failuresFirst) return html(500);
        env.queue.stop();
        return never();
      },
    });
    const end = await env.run();
    const request = env.fileRequests().at(-1);
    assert.equal(request.abortedAt - request.at, 5_000);
    assert.equal(env.fileRequests().length, failuresFirst + 1);
    assert.deepEqual([end.state, end.reason, end.done], ['stopped', 'user', 0]);
  }
});

test('stop() and replaceFiles() from inside onChange take effect at once', async () => {
  for (const [state, options, list] of [
    ['waiting', { respond: () => limited(3000) }, files(2)],
    ['paused', {}, files(2)],
    ['needs-file', {}, files(2, () => ({ read: readFailed }))],
  ]) {
    const env = setup(list, { ...options, react: (snapshot, queue) => snapshot.state === state && queue.stop() });
    if (state === 'paused') env.hidden.set(true);
    const end = await env.run();
    assert.deepEqual([end.state, end.reason], ['stopped', 'user'], state);
    assert.ok(env.clock.now() < 1_000, state);
  }

  const env = setup(files(2, () => ({ read: readFailed })), {
    react: (snapshot, queue) => snapshot.state === 'needs-file' && queue.replaceFiles(files(2)),
  });
  assertCounts(await env.run(), { queued: 2 });
});

test('a file that still cannot be read after choosing again is not sent', async () => {
  const list = () => files(3, (index) => (index === 0 ? { read: readFailed } : {}));
  const env = setup(list());
  env.queue.start();
  await env.drive();
  assert.equal(env.last().state, 'needs-file');
  env.queue.replaceFiles(list());
  const end = await env.drive();
  assert.equal(end.state, 'done');
  assertCounts(end, { queued: 2, notSent: 1 });
  assert.deepEqual(end.failures, [{ name: 'activities/3.gpx', result: 'notSent', code: 'read-failed', message: '' }]);
});

test('a file that was read since can lose access again and pauses', async () => {
  let reads = 0;
  const flaky = async () => {
    if ((reads += 1) !== 2) return readFailed();
    return new Uint8Array([1]);
  };
  const replies = [limited(60)];
  const env = setup(files(1), { respond: () => replies.shift() ?? answer('queued') });
  env.queue.start();
  env.queue.replaceFiles(files(1, () => ({ read: flaky })));
  await env.drive();
  assert.equal(env.last().state, 'needs-file');
  env.queue.replaceFiles(files(1, () => ({ read: flaky })));
  await env.drive();
  assert.equal(env.last().state, 'needs-file');
  assert.equal(env.last().notSent, 0);
});

for (const [label, signal, away] of [
  ['hidden and visible again', 'hidden', true],
  ['offline and online again', 'online', false],
]) {
  test(`failures of requests cut off by being ${label} are not tries`, async () => {
    let attempts = 0;
    const env = setup(files(1), {
      respond: () => {
        if ((attempts += 1) > 3) return answer('queued');
        env[signal].set(away);
        env[signal].set(!away);
        throw new TypeError('network');
      },
    });
    assertCounts(await env.run(), { queued: 1 });
  });
}

test('a failure while offline is not a try, even before the event arrives', async () => {
  let attempts = 0;
  const env = setup(files(1), {
    respond: () => {
      if ((attempts += 1) > 3) return answer('queued');
      env.online.setQuietly(false);
      throw new TypeError('network');
    },
  });
  env.queue.start();
  for (let round = 1; round <= 3; round += 1) {
    await env.drive(() => env.fileRequests().length === round && env.last()?.state === 'paused');
    env.online.set(true);
  }
  assertCounts(await env.drive(), { queued: 1 });
});

test('nothing is sent if the page is hidden or stopped while the file is read', async () => {
  for (const leave of [(env) => env.hidden.set(true), (env) => env.queue.stop()]) {
    const env = setup(
      files(1, () => ({
        read: async () => {
          leave(env);
          return new Uint8Array([1]);
        },
      })),
    );
    await env.run();
    assert.equal(env.fileRequests().length, 0);
  }
});

test('starting twice sends once', async () => {
  const env = setup(files(2));
  const first = env.queue.start();
  assert.equal(env.queue.start(), first);
  await env.drive();
  assert.equal(env.fileRequests().length, 2);
});

test('a wake lock that arrives after the end is released', async () => {
  let grant;
  let released = false;
  const env = setup(files(1), { wakeLock: { request: () => new Promise((resolve) => (grant = resolve)) } });
  await env.run();
  grant({ release: async () => (released = true) });
  await tick();
  assert.equal(released, true);
});

test('a listener that throws does not end the sending', async () => {
  const env = setup(files(2), {
    react: () => {
      throw new Error('broken');
    },
  });
  const end = await env.run();
  assert.deepEqual([end.state, end.queued], ['done', 2]);
});
