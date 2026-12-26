// The page script of the bulk import card, run against a small stand-in for the DOM built from the real template.
// The archive reader and the sending queue are the real ones; only the server is faked.
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { test } from 'node:test';

const read = (path) => readFile(new URL(`../../${path}`, import.meta.url), 'utf8');
const asModule = (source) => `data:text/javascript;base64,${Buffer.from(source).toString('base64')}`;

const template = await read('core/templates/activities/_bulk_upload.html');
let script = await read('static/js/pages/bulk-upload.js');
for (const name of ['activity-archive', 'upload-queue']) {
  script = script.replace(`'../utils/${name}.js'`, `'${asModule(await read(`static/js/utils/${name}.js`))}'`);
}

class Element {
  constructor(document, tag) {
    Object.assign(this, { document, tag, children: [], parent: null, listeners: {}, attributes: {}, style: {} });
    Object.assign(this, { hidden: false, disabled: false, open: false, value: '', dataset: {}, own: '' });
  }

  get textContent() {
    return this.own + this.children.map((child) => (typeof child === 'string' ? child : child.textContent)).join('');
  }

  set textContent(value) {
    this.replaceChildren();
    this.own = String(value);
  }

  append(...nodes) {
    for (const node of nodes) this.insertBefore(node, null);
  }

  insertBefore(node, before) {
    if (typeof node !== 'string') {
      node.remove();
      node.parent = this;
    }
    const at = before ? this.children.indexOf(before) : this.children.length;
    this.children.splice(at, 0, node);
  }

  replaceChildren(...nodes) {
    this.children = [];
    this.own = '';
    this.append(...nodes);
  }

  remove() {
    this.parent?.children.splice(this.parent.children.indexOf(this), 1);
    this.parent = null;
  }

  add(option) {
    this.append(option);
  }

  addEventListener(type, listener) {
    (this.listeners[type] ??= []).push(listener);
  }

  async emit(type) {
    for (const listener of this.listeners[type] ?? []) await listener({ target: this });
  }

  setAttribute(name, value) {
    this.attributes[name] = value;
  }

  focus() {
    this.document.activeElement = this;
  }

  click() {
    return this.emit('click');
  }

  querySelector() {
    return { value: 'token' };
  }

  all(tag) {
    const own = this.tag === tag ? [this] : [];
    return own.concat(...this.children.filter((child) => typeof child !== 'string').map((child) => child.all(tag)));
  }
}

function fakeDocument() {
  const document = { hidden: false, activeElement: null, listeners: {} };
  const ids = new Map();
  for (const [, tag, attributes] of template.matchAll(/<([a-z0-9]+)((?:[^>"]|"[^"]*")*)>/g)) {
    const id = attributes.match(/\sid="([^"]+)"/)?.[1];
    if (!id) continue;
    const node = new Element(document, tag);
    node.hidden = /\shidden(\s|$)/.test(attributes.replace(/"[^"]*"/g, '""'));
    ids.set(id, node);
  }
  Object.assign(ids.get('bulk-import').dataset, {
    knownUrl: '/known/',
    fileUrl: '/file/',
    statusUrl: '/status/',
    cancelUrl: '/cancel/',
    removeUrl: '/upload/0/remove/',
    activityUrl: '/activities/0/',
  });
  return Object.assign(document, {
    body: new Element(document, 'body'),
    getElementById: (id) => ids.get(id) ?? null,
    createElement: (tag) => new Element(document, tag),
    addEventListener() {},
    removeEventListener() {},
  });
}

const EMPTY_STATUS = { waiting: 0, done: 0, attached: 0, failed: 0, files: [] };

async function until(condition) {
  for (let i = 0; i < 2000; i += 1) {
    if (condition()) return;
    await new Promise((resolve) => setTimeout(resolve, 2));
  }
  assert.fail('the page did not get there');
}

let instance = 0;

/** A fresh copy of the page. `answers` maps a URL to a function that returns [status, body]. */
async function open(t, { status = EMPTY_STATUS, answers = {}, confirm = true } = {}) {
  const document = fakeDocument();
  const requests = [];
  const questions = [];
  const window = {
    addEventListener() {},
    removeEventListener() {},
    confirm: (question) => (questions.push(question), confirm),
  };
  const fetch = async (url, options = {}) => {
    requests.push({ url, method: options.method ?? 'GET', headers: options.headers ?? {}, body: options.body });
    const defaults = {
      '/status/': () => [200, status],
      '/known/': () => [200, { imported: [], deleted: [] }],
      '/file/': () => [200, { status: 'queued', message: '' }],
      '/cancel/': () => [200, { cancelled: 1 }],
    };
    const [code, body, headers = {}] = (answers[url] ?? defaults[url])();
    return { status: code, ok: code === 200, type: 'basic', headers: new Headers(headers), json: async () => body };
  };
  const Option = function Option(title, value) {
    const option = new Element(document, 'option');
    Object.assign(option, { own: title, value });
    return option;
  };
  // The page script gets its own globals and timers; the queue asks the global `fetch`
  globalThis.fetch = fetch;
  const timers = new Set();
  const later = (callback, ms) => {
    const timer = setTimeout(callback, ms);
    timers.add(timer);
    return timer;
  };
  t.after(() => timers.forEach(clearTimeout));
  instance += 1;
  globalThis.pages ??= {};
  globalThis.pages[instance] = { document, window, fetch, Option, setTimeout: later };
  const names = Object.keys(globalThis.pages[instance]).join(', ');
  await import(asModule(`const { ${names} } = globalThis.pages[${instance}];\n${script}`));

  const get = (id) => document.getElementById(`bulk-${id}`);
  const pick = async (files) => {
    get('files').files = files;
    await get('files').emit('change');
    await until(() => get('live').textContent !== 'Reading the files…' || !get('preview').hidden);
  };
  return { document, get, pick, requests, questions };
}

const file = (name, content = '<gpx/>') => Object.assign(new Blob([content]), { name });
const exportFiles = (rows) => [
  file('activities.csv', ['Activity ID,Activity Date,Activity Name,Activity Type,Filename', ...rows].join('\n')),
  ...rows.map((row) => row.split(',')[4]).filter(Boolean).map((path) => file(path.replace('activities/', ''))),
];
const ROWS = ['1,d,a,Alpine Ski,activities/1.gpx', '2,d,b,Run,activities/2.gpx'];

test('the card is shown and the progress is asked for on load', async (t) => {
  const page = await open(t, { status: { ...EMPTY_STATUS, failed: 1 } });
  assert.equal(page.get('import').hidden, false);
  await until(() => !page.get('server').hidden);
  assert.match(page.get('server-counts').textContent, /Failed in processing: 1\./);
  assert.equal(page.requests[0].url, '/status/');
});

test('other types are offered and a chosen one adds its days', async (t) => {
  const page = await open(t);
  await page.pick(exportFiles(ROWS));
  await until(() => !page.get('preview').hidden);
  assert.equal(page.get('found').textContent, '1 ski day found.');
  assert.equal(page.get('chosen').textContent, 'Chosen: 3 files');
  assert.equal(page.get('warning').hidden, true);
  const [select] = page.get('type-list').all('select');
  assert.match(page.get('type-list').textContent, /Run \(1\)/);
  select.value = 'AlpineSki';
  await select.emit('change');
  await until(() => page.get('found').textContent === '2 ski days found.');
});

test('files without a row in the export list are counted', async (t) => {
  const page = await open(t);
  await page.pick([...exportFiles(ROWS), file('extra.gpx'), file('notes.txt')]);
  await until(() => !page.get('preview').hidden);
  assert.match(page.get('skipped').textContent, /Not in activities\.csv, not imported: 1\./);
});

test('without the export list there is a warning before the start', async (t) => {
  const page = await open(t);
  await page.pick([file('1.gpx')]);
  await until(() => !page.get('preview').hidden);
  assert.equal(page.get('warning').hidden, false);
  assert.match(page.get('warning').textContent, /^Runs and rides would be imported as ski days too\./);
  assert.equal(page.get('chosen').textContent, 'Chosen: 1.gpx');
});

test('unknown labels lead to the choice of types', async (t) => {
  const page = await open(t);
  await page.pick(exportFiles(['1,d,a,Hiihto,activities/1.gpx']));
  await until(() => !page.get('preview').hidden);
  assert.equal(page.get('found').textContent, 'No ski days found. Choose below which types are ski days.');
  assert.equal(page.get('types').hidden, false);
  assert.equal(page.get('types').open, true);
  assert.equal(page.get('problem').hidden, true);
});

test('an empty plan never ends silently', async (t) => {
  const page = await open(t);
  await page.pick([file('notes.txt')]);
  await until(() => !page.get('preview').hidden);
  assert.equal(page.get('found').textContent, 'No ski days found.');
  assert.equal(page.get('problem').hidden, false);
  assert.match(page.get('problem-text').textContent, /choose the extracted export folder/);
  assert.equal(page.get('start').hidden, true);
});

test('sending posts with the CSRF token and ends with the counts', async (t) => {
  const page = await open(t);
  await page.pick(exportFiles(ROWS));
  await until(() => !page.get('preview').hidden);
  await page.get('start').emit('click');
  assert.match(page.get('result-counts').textContent, /Sent: 1\. .*Failed to send: 0\. Not sent: 0\./);
  assert.match(page.get('result-note').textContent, /You can leave this page\.$/);
  const posts = page.requests.filter((request) => request.method === 'POST');
  assert.deepEqual(posts.map((request) => request.url), ['/known/', '/file/']);
  for (const request of posts) assert.equal(request.headers['X-CSRFToken'], 'token');
});

test('the daily limit ends the import and offers no second try', async (t) => {
  const limited = [429, { message: 'Too many files today.' }, { 'Retry-After': '40000' }];
  const page = await open(t, { answers: { '/file/': () => limited } });
  await page.pick([file('1.gpx'), file('2.gpx')]);
  await until(() => !page.get('preview').hidden);
  await page.get('start').emit('click');
  assert.match(page.get('result-counts').textContent, /Not sent: 2\./);
  assert.match(page.get('result-note').textContent, /You can leave this page\.$/);
  assert.equal(page.get('again').hidden, true);
});

const FAILED = { ...EMPTY_STATUS, failed: 1, files: [{ id: 7, name: '<b>.gpx', message: 'Bad file.' }] };

test('a refused removal shows the message and keeps the focus', async (t) => {
  const refused = () => [409, { message: 'Delete the activity instead.' }];
  const page = await open(t, { status: FAILED, answers: { '/upload/7/remove/': refused } });
  await until(() => page.get('server-files').all('button').length === 1);
  const [button] = page.get('server-files').all('button');
  page.document.activeElement = page.document.body;
  await button.emit('click');
  assert.match(page.get('server-files').textContent, /<b>\.gpx.*Delete the activity instead\./);
  assert.equal(page.document.activeElement, button);
  const post = page.requests.find((request) => request.method === 'POST');
  assert.equal(post.headers['X-CSRFToken'], 'token');
});

for (const confirmed of [false, true]) {
  test(`cancelling asks first and ${confirmed ? 'then sends' : 'can be declined'}`, async (t) => {
    const page = await open(t, { status: { ...EMPTY_STATUS, waiting: 1 }, confirm: confirmed });
    await until(() => !page.get('cancel').hidden);
    await page.get('cancel').emit('click');
    assert.equal(page.questions.length, 1);
    assert.equal(page.requests.some((request) => request.url === '/cancel/'), confirmed);
  });
}
