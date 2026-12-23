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
function setup(list, { respond = () => answer('queued'), known, ...options } = {}) {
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
      return await respond(request);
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
    onChange: (snapshot) => states.push(snapshot),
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
  assert.deepEqual(end.failures, [{ name: 'activities/1.gpx', reason: 'rejected message' }]);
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
  assert.deepEqual(end.failures, [{ name: 'activities/3.gpx', reason: 'busy' }]);
});

test('400 and other client errors give up on that file only', async () => {
  const replies = [json(400, { message: 'The request is not valid.' }), html(400), html(413)];
  const env = setup(files(4), { respond: () => replies.shift() ?? answer('queued') });
  const end = await env.run();
  assertCounts(end, { queued: 1, notSent: 3 });
  assert.deepEqual(end.failures.map((failure) => failure.reason), ['The request is not valid.', 'http-400', 'http-413']);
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
  assert.deepEqual(end.failures.map((failure) => failure.reason), ['http-502', 'no-answer', 'http-200']);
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
  assert.deepEqual(end.failures, [{ name: 'activities/2.gpx', reason: 'file-too-large' }]);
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
