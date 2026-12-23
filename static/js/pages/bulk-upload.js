/**
 * The "Import many days" card of the upload page (ADR-0013): pick an export or files, see what will be
 * imported, send it, and follow the server's progress. Every text from a file or the server is set as text.
 */
import { openFiles, openZip, plan } from '../utils/activity-archive.js';
import { createUploadQueue } from '../utils/upload-queue.js';

const POLL_MS = 5000;

const card = document.getElementById('bulk-import');
const byId = (id) => document.getElementById(`bulk-${id}`);
const urls = card.dataset;
const csrfToken = card.querySelector('[name=csrfmiddlewaretoken]').value;
const pickers = [byId('files'), byId('folder'), byId('folder-button'), byId('problem-folder')];

const ERRORS = {
  'csv-misplaced': 'Choose the export folder itself.',
  'not-zip': 'This is not a ZIP file.',
  'too-many-ski-files': 'There are too many ski days to import at once.',
  'read-failed': 'The browser could not read the file. Choose it again.',
};
const EXTRACT_MESSAGE = 'This ZIP cannot be read here. Unpack it and choose the extracted export folder.';
const EMPTY_ZIP_MESSAGE =
  'No ski files found in this ZIP. Unpack it and choose the GPX and FIT files, ' +
  'or the whole export folder for a Strava export.';
const NO_CSV_WARNING =
  'Runs and rides would be imported as ski days too. For a Strava export, choose the whole export folder.';

let selection = null; // { entries, result, labels, choices, hasCsv, emptyZip, notListed }
let picked = 0;
let queue = null;
let running = false;
let announced = '';

const text = (id, value) => {
  byId(id).textContent = value;
};
const show = (id, visible) => {
  byId(id).hidden = !visible;
};
const plural = (count, word) => `${count} ${word}${count === 1 ? '' : 's'}`;

function announce(message) {
  if (message !== announced) {
    announced = message;
    text('live', message);
  }
}

function element(tag, className, content) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (content !== undefined) node.textContent = content;
  return node;
}

function problem(message, offerFolder = false) {
  text('problem-text', message);
  show('problem-folder', offerFolder);
  show('problem', Boolean(message));
}

function lockPickers(locked) {
  for (const picker of pickers) picker.disabled = locked;
}

// ── Picking ─────────────────────────────────────────────

const isZip = (files, fromFolder) => !fromFolder && files.some((file) => /\.zip$/i.test(file.name));

async function open(files, fromFolder) {
  if (isZip(files, fromFolder)) {
    if (files.length > 1) return null;
    return openZip(files[0]);
  }
  return openFiles(files);
}

// The picker is emptied after every choice, so the choice is named here
function showChosen(files, fromFolder) {
  let chosen = files.length === 1 ? files[0].name : `${files.length} files`;
  if (fromFolder) chosen = `the folder ${(files[0].webkitRelativePath || '').split('/')[0]}`;
  text('chosen', `Chosen: ${chosen}`);
}

/** How many GPX and FIT files of the export have no row in its activities.csv. */
async function countNotListed(entries) {
  const csv = entries.find((entry) => entry.name === 'activities.csv');
  if (!csv) return 0;
  const listed = new Set(new TextDecoder().decode(await csv.read()).match(/activities\/[^,"\r\n]+/g));
  return entries.filter(({ name, loose }) => {
    if (!/\.(gpx|fit)(\.gz)?$/i.test(name)) return false;
    // Other folders of an export hold GPX files too, such as planned routes
    if (name.startsWith('activities/')) return !listed.has(name);
    return loose && !listed.has(`activities/${name}`);
  }).length;
}

async function pick(files, fromFolder) {
  if (!files.length) return;
  const run = ++picked;
  const resuming = running;
  problem('');
  if (!resuming) {
    selection = null;
    show('preview', false);
    show('result', false);
  }
  showChosen(files, fromFolder);
  announce('Reading the files…');
  try {
    const entries = await open(files, fromFolder);
    if (run !== picked) return;
    if (!entries) {
      problem('Choose one ZIP on its own, or GPX and FIT files.');
      announce('');
      return;
    }
    const labels = resuming ? selection.labels : {};
    const result = await plan(entries, { labels });
    if (run !== picked) return;
    if (resuming) {
      if (queue.replaceFiles(result.ski)) selection.result = result;
      else problem('That is another file. Choose the same one.');
      announce('');
      return;
    }
    const notListed = await countNotListed(entries);
    if (run !== picked) return;
    selection = {
      entries,
      emptyZip: isZip(files, fromFolder) && !entries.length,
      notListed,
      result,
      labels,
      hasCsv: entries.some((entry) => entry.name === 'activities.csv'),
      // Kept from the first plan, so that a chosen type stays on the list
      choices: [
        ...result.unknownTypes.map(({ label, count }) => [label, count]),
        ...Object.entries(result.otherTypes),
      ].sort((a, b) => b[1] - a[1]),
    };
    showTypes();
    showPreview();
  } catch (error) {
    if (run === picked) showError(error);
  }
}

function showError(error) {
  const message = error?.needsExtractedFiles ? EXTRACT_MESSAGE : ERRORS[error?.code] || 'These files cannot be read.';
  problem(message, Boolean(error?.needsExtractedFiles) || error?.code === 'csv-misplaced');
  announce('');
}

function showTypes() {
  const list = byId('type-list');
  list.replaceChildren();
  selection.choices.forEach(([label, count], index) => {
    const row = element('div', 'd-flex flex-wrap align-items-center gap-2 mb-2');
    const name = element('label', 'me-auto text-break', `${label || '(no type)'} (${count})`);
    const select = element('select', 'form-select form-select-sm w-auto');
    select.id = name.htmlFor = `bulk-type-${index}`;
    for (const [value, title] of [['', 'Not imported'], ['AlpineSki', 'Ski'], ['Snowboard', 'Snowboard']]) {
      select.add(new Option(title, value));
    }
    select.addEventListener('change', () => chooseType(label, select.value));
    row.append(name, select);
    list.append(row);
  });
  show('types', selection.choices.length > 0);
  byId('types').open = selection.result.ski.length === 0;
}

async function chooseType(label, sportType) {
  const run = ++picked;
  const current = selection;
  const labels = new Map(Object.entries(current.labels));
  if (sportType) labels.set(label, sportType);
  else labels.delete(label);
  current.labels = Object.fromEntries(labels);
  // Until the new plan is there, the old one must not be started
  byId('start').disabled = true;
  try {
    const result = await plan(current.entries, { labels: current.labels });
    if (run !== picked) return;
    current.result = result;
    problem('');
    showPreview();
  } catch (error) {
    if (run !== picked) return;
    show('preview', false);
    showError(error);
  }
}

function skippedText({ result, hasCsv, notListed }) {
  const parts = [];
  const others = Object.entries(result.otherTypes).sort((a, b) => b[1] - a[1]);
  if (others.length) parts.push(`Not imported: ${others.map(([label, n]) => `${label || '(no type)'} ${n}`).join(', ')}.`);
  let unsupported = 0;
  for (const [type, n] of Object.entries(result.unsupported)) {
    if (type === 'tcx') parts.push(`TCX, not supported yet: ${n}.`);
    else unsupported += n;
  }
  if (unsupported) parts.push(`Other file types, not supported: ${unsupported}.`);
  if (result.noFile) parts.push(`Without a file: ${result.noFile}.`);
  if (notListed) parts.push(`Not in activities.csv, not imported: ${notListed}.`);
  if (hasCsv && result.ski.length) parts.push('Private activities are included.');
  return parts.join(' ');
}

function showPreview() {
  const { result, hasCsv, emptyZip, choices } = selection;
  const count = result.ski.length;
  // Nothing is missing or unreadable, so the types of the export decide
  const typesDecide = !count && choices.length > 0 && !result.noFile && !Object.keys(result.unsupported).length;
  let found = 'No ski days found.';
  if (typesDecide) found = 'No ski days found. Choose below which types are ski days.';
  if (count) found = hasCsv ? `${plural(count, 'ski day')} found.` : `${plural(count, 'file')} to import.`;
  text('found', found);
  text('skipped', skippedText(selection));
  byId('start').disabled = false;
  show('start', count > 0);
  text('warning', hasCsv || !count ? '' : NO_CSV_WARNING);
  show('warning', !hasCsv && count > 0);
  show('preview', true);
  if (typesDecide) byId('types').open = true;
  if (emptyZip) problem(EMPTY_ZIP_MESSAGE);
  else if (!count && !typesDecide) {
    problem('If this is a Strava export, unpack it and choose the extracted export folder.', true);
  }
  announce(found);
}

// ── Sending ─────────────────────────────────────────────

const clockTime = (ms) => new Date(ms).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });

function runText({ state, waitUntil, done, total }) {
  const progress = `${done} of ${total} done.`;
  if (state === 'checking') return 'Checking which days are already there…';
  if (state === 'paused') return `Paused, ${progress} Goes on when this page is visible and online.`;
  if (state === 'needs-file') return 'The browser lost access to the files. Choose the same file again.';
  if (state === 'waiting' && waitUntil - Date.now() > 90_000) {
    return `Upload limit reached, ${progress} Goes on by itself at ${clockTime(waitUntil)}.`;
  }
  return `Sending: ${progress}`;
}

function onChange(snapshot) {
  if (snapshot.state === 'done' || snapshot.state === 'stopped') return;
  const message = runText(snapshot);
  text('run-text', message);
  byId('bar').style.width = `${snapshot.total ? (100 * snapshot.done) / snapshot.total : 0}%`;
  lockPickers(snapshot.state !== 'needs-file');
  // Not every file is announced: a change of state, and every tenth of the way
  const step = Math.floor((10 * snapshot.done) / Math.max(1, snapshot.total));
  const key = `${snapshot.state === 'waiting' ? 'sending' : snapshot.state}:${step}`;
  if (key !== onChange.key) {
    onChange.key = key;
    announce(message);
  }
}

function leaveWarning(event) {
  event.preventDefault();
  event.returnValue = '';
}

async function start() {
  if (running || !selection?.result.ski.length) return;
  running = true;
  queue = createUploadQueue({
    files: selection.result.ski,
    knownUrl: urls.knownUrl,
    fileUrl: urls.fileUrl,
    csrfToken,
    onChange,
  });
  window.addEventListener('beforeunload', leaveWarning);
  lockPickers(true);
  problem('');
  show('preview', false);
  show('result', false);
  text('run-note', 'Keep this page open.');
  byId('stop').disabled = false;
  byId('bar').style.width = '0';
  show('run', true);
  byId('stop').focus();
  renderServer();
  const finished = queue.start();
  poll();
  const snapshot = await finished;
  running = false;
  window.removeEventListener('beforeunload', leaveWarning);
  lockPickers(false);
  show('run', false);
  showResult(snapshot);
  poll();
}

function failureText({ code, message }) {
  if (code === 'busy') return 'The file was being processed. Try it again later.';
  if (code === 'no-answer') return 'No answer from the server.';
  if (code === 'file-too-large') return 'The file is too large.';
  if (code === 'read-failed' || code === 'read-error') return 'The file could not be read.';
  if (code?.startsWith('zip-')) return 'The file could not be unpacked.';
  return message || 'The server did not accept the file.';
}

function showResult(snapshot) {
  const { state, reason, total, done, queued, duplicate, deleted, rejected, notSent, failures } = snapshot;
  const unsent = total - done + notSent;
  let title = state === 'done' ? 'Sending finished.' : snapshot.message;
  if (reason === 'daily-limit') title = `Daily upload limit reached. ${title}`;
  text('result-title', title);
  text(
    'result-counts',
    `Sent: ${queued}. Already there: ${duplicate}. Deleted before: ${deleted}. ` +
      `Failed to send: ${rejected}. Not sent: ${unsent}.`,
  );
  byId('failures').replaceChildren(
    ...failures.map((failure) => {
      const item = element('li', 'mb-1');
      const name = failure.name.slice(failure.name.lastIndexOf('/') + 1); // without the folder in the export
      item.append(element('span', 'fw-medium', name), `: ${failureText(failure)}`);
      return item;
    }),
  );
  const processed = queued ? 'Sent files are processed one by one. ' : '';
  const next = reason === 'sign-in' || reason === 'reload' ? 'Then choose the files again.' : 'You can leave this page.';
  let note = reason === 'sign-in' || reason === 'reload' ? `${next} ${processed}`.trim() : `${processed}${next}`;
  if (reason === 'storage-full') {
    note = `${processed}To make room, delete days you no longer need, then choose the files again.`;
  }
  text('result-note', note);
  show('again', unsent > 0 && (state === 'done' || reason === 'user'));
  show('result', true);
  byId('result-title').focus();
  announce(`${title} ${byId('result-counts').textContent}`);
}

// ── Progress on the server ──────────────────────────────

const rows = new Map();
let status = null;
let timer = null;
let loading = false;
let outdated = false;

const post = (url) =>
  fetch(url, { method: 'POST', headers: { 'X-CSRFToken': csrfToken }, redirect: 'manual', credentials: 'same-origin' });

async function poll() {
  clearTimeout(timer);
  if (loading) {
    outdated = true;
    return;
  }
  loading = true;
  let gone = false;
  try {
    const response = await fetch(urls.statusUrl, { redirect: 'manual', credentials: 'same-origin', cache: 'no-store' });
    // Signed out or switched off: asking again cannot help
    gone = response.type === 'opaqueredirect' || response.status === 404;
    if (response.ok) {
      status = await response.json();
      renderServer();
    }
  } catch {
    // Offline or a server error: the next round asks again.
  }
  loading = false;
  if (outdated) {
    outdated = false;
    poll();
  } else if (!gone && !document.hidden && (running || status === null || status.waiting > 0)) {
    timer = setTimeout(poll, POLL_MS);
  }
}

function serverRow(file) {
  const item = element('li', 'list-group-item px-0');
  const note = element('div', 'small text-muted', file.message);
  const failure = element('div', 'small text-danger');
  failure.setAttribute('role', 'alert');
  const actions = element('div', 'd-flex flex-wrap align-items-center gap-3 mt-1');
  const remove = element('button', 'btn btn-sm btn-outline-secondary', 'Remove');
  remove.type = 'button';
  remove.setAttribute('aria-label', `Remove ${file.name}`);
  remove.addEventListener('click', () => removeFile(file.id, remove, failure));
  actions.append(remove);
  if (file.activity_id) {
    const link = element('a', 'small', 'Open the day');
    link.href = urls.activityUrl.replace('/0/', `/${Number(file.activity_id)}/`);
    actions.append(link);
  }
  item.append(element('div', 'text-break', file.name), note, actions, failure);
  return item;
}

function renderServer() {
  if (!status) return;
  const { waiting, done, attached, failed, files } = status;
  text(
    'server-counts',
    `Waiting: ${waiting}. Imported: ${done}. Added to a day you have: ${attached}. Failed in processing: ${failed}.`,
  );
  show('attached-note', attached > 0);
  show('cancel', waiting > 0 && !running);
  show('server', waiting + done + attached + failed > 0);

  // Rows are kept between polls, so that focus and a row's own message stay
  const list = byId('server-files');
  const ids = new Set(files.map((file) => file.id));
  for (const [id, row] of rows) {
    if (!ids.has(id)) {
      row.remove();
      rows.delete(id);
    }
  }
  files.forEach((file, index) => {
    if (!rows.has(file.id)) rows.set(file.id, serverRow(file));
    const row = rows.get(file.id);
    if (list.children[index] !== row) list.insertBefore(row, list.children[index] || null);
  });
}

async function removeFile(id, button, failure) {
  button.disabled = true;
  failure.textContent = '';
  let message = 'The file could not be removed. Please try again.';
  try {
    const response = await post(urls.removeUrl.replace('/0/', `/${Number(id)}/`));
    if (response.type === 'opaqueredirect') message = 'Please sign in again.';
    else if (response.status === 409) message = (await response.json()).message;
    else if (response.ok || response.status === 404) {
      byId('server-title').focus();
      announce('Removed.');
      await poll();
      return;
    }
  } catch {
    // The fixed message stays.
  }
  button.disabled = false;
  failure.textContent = message;
  // Disabling the button dropped its focus
  if ([button, document.body, null].includes(document.activeElement)) button.focus();
}

async function cancelWaiting() {
  if (!window.confirm('Cancel all waiting files? Days already imported stay.')) return;
  byId('cancel').disabled = true;
  try {
    const response = await post(urls.cancelUrl);
    if (!response.ok) throw new Error('cancel failed');
    const { cancelled } = await response.json();
    problem('');
    announce(`Cancelled ${plural(Number(cancelled), 'waiting file')}.`);
    byId('server-title').focus();
  } catch {
    problem('The files could not be cancelled. Please try again.');
  }
  byId('cancel').disabled = false;
  await poll();
}

// ── Wiring ──────────────────────────────────────────────

for (const [id, fromFolder] of [['files', false], ['folder', true]]) {
  byId(id).addEventListener('change', (event) => {
    const files = Array.from(event.target.files);
    event.target.value = ''; // so that the same file can be chosen again
    pick(files, fromFolder);
  });
}
for (const id of ['folder-button', 'problem-folder']) {
  byId(id).addEventListener('click', () => byId('folder').click());
}
byId('start').addEventListener('click', start);
byId('again').addEventListener('click', start);
byId('stop').addEventListener('click', () => {
  byId('stop').disabled = true;
  text('run-note', 'Stopping…');
  queue.stop();
});
byId('cancel').addEventListener('click', cancelWaiting);
document.addEventListener('visibilitychange', () => {
  if (document.hidden) clearTimeout(timer);
  else poll();
});

card.hidden = false;
poll();
