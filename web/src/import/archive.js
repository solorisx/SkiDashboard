/* oxlint-disable */
/**
 * Opens an activity export in the browser and says which of its files are ski days (ADR-0013).
 * ES module without dependencies or DOM access. Nothing here sends anything anywhere.
 *
 *   const entries = await openZip(file);          // or openFiles(fileList) for loose files or a folder
 *   const result = await plan(entries);           // { ski, otherTypes, unsupported, noFile, unknownTypes }
 *   const retry = await plan(entries, { labels: { Skifahren: 'AlpineSki' } });
 *
 * An entry is { name, size, read() }; read() resolves to a Uint8Array (`.gz` files stay compressed).
 * Failures are ArchiveError with a fixed `code`; `needsExtractedFiles` says the page should ask for
 * the extracted files instead of the ZIP.
 */

const MB = 1024 * 1024;

export const LIMITS = Object.freeze({
  entries: 50000,
  directoryBytes: 20 * MB,
  csvBytes: 20 * MB,
  csvRows: 50000,
  csvColumns: 256,
  fileBytes: 25 * MB,
  skiFiles: 2000,
});

// 'zip-bad' too: some tools write archives over 4 GB without valid ZIP64 records.
const NEEDS_EXTRACTED_FILES = new Set(['zip-bad', 'zip-encrypted', 'zip-method', 'no-inflate', 'zip-too-big']);

export class ArchiveError extends Error {
  constructor(code) {
    super(code);
    this.name = 'ArchiveError';
    this.code = code;
    this.needsExtractedFiles = NEEDS_EXTRACTED_FILES.has(code);
  }
}

const CSV_NAME = 'activities.csv';
const MACOS_FOLDER = '__MACOSX/';
// `activities/` plus one plain file name: no further directory, backslash or control character.
const ACTIVITY_PATH = /^activities\/(?!\.{1,2}$)[^/\\\u0000-\u001f]+$/;

/**
 * The single top-level folder to drop (a re-zipped export, or the export's parent folder was chosen),
 * or '' if `activities.csv` is already at the top or no such folder holds it. `__MACOSX/` is ignored.
 */
function rootFolder(names) {
  const visible = names.filter((name) => !name.startsWith(MACOS_FOLDER));
  if (visible.includes(CSV_NAME)) return '';
  const prefix = visible[0]?.match(/^(?!\.{1,2}\/)[^/\\\u0000-\u001f]+\//)?.[0];
  const holdsExport = prefix && visible.includes(prefix + CSV_NAME) && visible.every((name) => name.startsWith(prefix));
  return holdsExport ? prefix : '';
}

async function readRange(file, start, end) {
  let buffer;
  try {
    buffer = await file.slice(start, end).arrayBuffer();
  } catch {
    throw new ArchiveError('read-failed');
  }
  if (buffer.byteLength !== end - start) throw new ArchiveError('read-failed');
  return new Uint8Array(buffer);
}

const view = (bytes) => new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);

function uint64(data, offset) {
  const value = data.getBigUint64(offset, true);
  if (value > BigInt(Number.MAX_SAFE_INTEGER)) throw new ArchiveError('zip-too-big');
  return Number(value);
}

/** Position and size of the central directory, from the end record and, if present, the ZIP64 records. */
async function findDirectory(file) {
  const tailStart = Math.max(0, file.size - (22 + 0xffff + 20));
  const tail = await readRange(file, tailStart, file.size);
  const data = view(tail);
  let at = tail.length - 22;
  // The comment length must reach exactly to the end of the file.
  while (at >= 0 && !(data.getUint32(at, true) === 0x06054b50 && at + 22 + data.getUint16(at + 20, true) === tail.length)) {
    at -= 1;
  }
  if (at < 0) throw new ArchiveError('not-zip');

  let disk = data.getUint16(at + 4, true);
  let directoryDisk = data.getUint16(at + 6, true);
  let count = data.getUint16(at + 10, true);
  let size = data.getUint32(at + 12, true);
  let offset = data.getUint32(at + 16, true);
  let end = tailStart + at;

  if (at >= 20 && data.getUint32(at - 20, true) === 0x07064b50) {
    const locatorStart = end - 20;
    const recordStart = uint64(data, at - 12);
    if (recordStart + 56 > locatorStart) throw new ArchiveError('zip-bad');
    const record = view(await readRange(file, recordStart, recordStart + 56));
    if (record.getUint32(0, true) !== 0x06064b50) throw new ArchiveError('zip-bad');
    disk = record.getUint32(16, true);
    directoryDisk = record.getUint32(20, true);
    count = uint64(record, 32);
    size = uint64(record, 40);
    offset = uint64(record, 48);
    end = recordStart;
  } else if (count === 0xffff || size === 0xffffffff || offset === 0xffffffff) {
    throw new ArchiveError('zip-bad');
  }

  if (disk !== 0 || directoryDisk !== 0) throw new ArchiveError('zip-bad');
  if (count > LIMITS.entries) throw new ArchiveError('too-many-entries');
  if (size > LIMITS.directoryBytes) throw new ArchiveError('directory-too-large');
  if (offset + size > end) throw new ArchiveError('zip-bad');
  return { count, size, offset };
}

/** Replaces the 32-bit placeholders of a directory record with the values of its ZIP64 extra field. */
function applyZip64(record, extra) {
  const wanted = ['size', 'compressedSize', 'offset'].filter((key) => record[key] === 0xffffffff);
  if (!wanted.length) return;
  const data = view(extra);
  for (let at = 0; at + 4 <= extra.length; ) {
    const id = data.getUint16(at, true);
    const length = data.getUint16(at + 2, true);
    at += 4;
    if (at + length > extra.length) break;
    if (id === 0x0001) {
      if (length < wanted.length * 8) break;
      wanted.forEach((key, index) => {
        record[key] = uint64(data, at + index * 8);
      });
      return;
    }
    at += length;
  }
  throw new ArchiveError('zip-bad');
}

async function inflate(compressed, limit, tooLarge) {
  const reader = new Blob([compressed]).stream().pipeThrough(new DecompressionStream('deflate-raw')).getReader();
  const chunks = [];
  let length = 0;
  for (;;) {
    let step;
    try {
      step = await reader.read();
    } catch {
      throw new ArchiveError('zip-bad');
    }
    if (step.done) break;
    length += step.value.length;
    if (length > limit) {
      reader.cancel().catch(() => {});
      throw new ArchiveError(tooLarge);
    }
    chunks.push(step.value);
  }
  const out = new Uint8Array(length);
  let at = 0;
  for (const chunk of chunks) {
    out.set(chunk, at);
    at += chunk.length;
  }
  return out;
}

const limitFor = (name) =>
  name === CSV_NAME ? [LIMITS.csvBytes, 'csv-too-large'] : [LIMITS.fileBytes, 'file-too-large'];

async function readMember(file, record, directoryOffset) {
  const [limit, tooLarge] = limitFor(record.name);
  if (record.method !== 0 && record.method !== 8) throw new ArchiveError('zip-method');
  // Deflate can grow incompressible data a little; anything beyond that cannot fit the limit.
  if (record.compressedSize > limit + (record.method === 8 ? 64 * 1024 : 0)) throw new ArchiveError(tooLarge);

  const header = view(await readRange(file, record.offset, record.offset + 30));
  if (header.getUint32(0, true) !== 0x04034b50) throw new ArchiveError('zip-bad');
  const start = record.offset + 30 + header.getUint16(26, true) + header.getUint16(28, true);
  if (start + record.compressedSize > directoryOffset) throw new ArchiveError('zip-bad');

  const compressed = await readRange(file, start, start + record.compressedSize);
  const bytes = record.method === 8 ? await inflate(compressed, limit, tooLarge) : compressed;
  if (bytes.length !== record.size) throw new ArchiveError('zip-bad');
  return bytes;
}

function canInflate() {
  try {
    new DecompressionStream('deflate-raw');
    return true;
  } catch {
    return false;
  }
}

/** Entries of a ZIP (also ZIP64): only `activities.csv` and `activities/<file>`, read by slices. */
export async function openZip(file) {
  if (!canInflate()) throw new ArchiveError('no-inflate');
  const directory = await findDirectory(file);
  const bytes = await readRange(file, directory.offset, directory.offset + directory.size);
  const data = view(bytes);
  const decoder = new TextDecoder();
  const records = [];
  let at = 0;
  for (let index = 0; index < directory.count; index += 1) {
    if (at + 46 > bytes.length || data.getUint32(at, true) !== 0x02014b50) throw new ArchiveError('zip-bad');
    const nameEnd = at + 46 + data.getUint16(at + 28, true);
    const extraEnd = nameEnd + data.getUint16(at + 30, true);
    const next = extraEnd + data.getUint16(at + 32, true);
    if (next > bytes.length) throw new ArchiveError('zip-bad');
    if (data.getUint16(at + 8, true) & 1) throw new ArchiveError('zip-encrypted');

    const record = {
      name: decoder.decode(bytes.subarray(at + 46, nameEnd)),
      method: data.getUint16(at + 10, true),
      compressedSize: data.getUint32(at + 20, true),
      size: data.getUint32(at + 24, true),
      offset: data.getUint32(at + 42, true),
    };
    applyZip64(record, bytes.subarray(nameEnd, extraEnd));
    if (record.offset + 30 + record.compressedSize > directory.offset) throw new ArchiveError('zip-bad');
    records.push(record);
    at = next;
  }
  if (at !== bytes.length) throw new ArchiveError('zip-bad');

  const root = rootFolder(records.map((record) => record.name));
  const entries = new Map();
  for (const record of records) {
    if (!record.name.startsWith(root)) continue;
    record.name = record.name.slice(root.length);
    // The first of duplicate names wins.
    if ((record.name === CSV_NAME || ACTIVITY_PATH.test(record.name)) && !entries.has(record.name)) {
      entries.set(record.name, {
        name: record.name,
        size: record.size,
        read: () => readMember(file, record, directory.offset),
      });
    }
  }
  return [...entries.values()];
}

/**
 * Entries for loose files or a chosen folder; the folder's own name is dropped from the paths.
 * An `activities.csv` that is only found further down is 'csv-misplaced': the export's own folder is needed.
 */
export async function openFiles(files) {
  const list = Array.from(files);
  if (list.length > LIMITS.entries) throw new ArchiveError('too-many-entries');
  const chosen = list.map((file) => {
    const path = file.webkitRelativePath || '';
    return { file, loose: !path, path: path ? path.slice(path.indexOf('/') + 1) : file.name };
  });
  const root = rootFolder(chosen.map((item) => item.path));
  const kept = chosen
    .filter((item) => !item.path.startsWith(MACOS_FOLDER))
    .map((item) => ({ ...item, name: item.path.slice(root.length) }));
  if (!kept.some((item) => item.name === CSV_NAME) && kept.some((item) => item.name.endsWith(`/${CSV_NAME}`))) {
    throw new ArchiveError('csv-misplaced');
  }
  return kept.map(({ file, loose, name }) => ({
    name,
    size: file.size,
    loose,
    read: async () => {
      const [limit, tooLarge] = limitFor(name);
      if (file.size > limit) throw new ArchiveError(tooLarge);
      return readRange(file, 0, file.size);
    },
  }));
}

function parseCsv(text) {
  const rows = [];
  let row = [];
  let at = text.charCodeAt(0) === 0xfeff ? 1 : 0;
  const separator = /[,\r\n]/g;
  const addCell = (cell) => {
    if (row.length >= LIMITS.csvColumns) throw new ArchiveError('csv-too-many-columns');
    row.push(cell);
  };
  const addRow = () => {
    // The header does not count.
    if (rows.length > LIMITS.csvRows) throw new ArchiveError('csv-too-many-rows');
    rows.push(row);
    row = [];
  };
  while (at < text.length) {
    let value = '';
    if (text[at] === '"') {
      at += 1;
      for (;;) {
        const quote = text.indexOf('"', at);
        if (quote < 0) throw new ArchiveError('csv-bad');
        value += text.slice(at, quote);
        at = quote + 1;
        if (text[at] !== '"') break;
        value += '"';
        at += 1;
      }
    }
    separator.lastIndex = at;
    const found = separator.exec(text);
    const stop = found ? found.index : text.length;
    addCell(value + text.slice(at, stop));
    at = stop + 1;
    if (found && found[0] === ',') {
      if (at >= text.length) addCell('');
      continue;
    }
    if (found && found[0] === '\r' && text[at] === '\n') at += 1;
    addRow();
  }
  if (row.length) addRow();
  return rows;
}

const normalize = (label) => label.normalize('NFC').trim().toLowerCase();

// Type names as an export may spell them (English, German, French, Italian).
const KNOWN_LABELS = new Map(
  [
    ['AlpineSki', ['Alpine Ski', 'AlpineSki', 'Alpine Skiing', 'Ski Alpin', 'Alpinski', 'Abfahrtski', 'Sci alpino']],
    ['Snowboard', ['Snowboard', 'Snowboarding', 'Snowboarden', 'Surf des neiges']],
  ].flatMap(([sportType, labels]) => labels.map((label) => [normalize(label), sportType])),
);

const SPORT_TYPES = new Set(['AlpineSki', 'Snowboard']);
const SUPPORTED = new Set(['gpx', 'fit']);

/** The type of a file, ignoring a `.gz` suffix. */
function extension(name) {
  const base = name.slice(name.lastIndexOf('/') + 1).toLowerCase();
  const plain = base.endsWith('.gz') && base.slice(0, -3).includes('.') ? base.slice(0, -3) : base;
  return plain.slice(plain.lastIndexOf('.') + 1);
}

const count = (counts, key) => {
  counts[key] = (counts[key] || 0) + 1;
};

const emptyPlan = () => ({
  ski: [],
  otherTypes: Object.create(null),
  unsupported: Object.create(null),
  noFile: 0,
  unknownTypes: [],
});

const skiFile = (entry, stravaId, title, sportType) => ({
  name: entry.name,
  stravaId,
  title,
  sportType,
  read: entry.read,
});

function addSkiFile(result, item) {
  if (result.ski.length >= LIMITS.skiFiles) throw new ArchiveError('too-many-ski-files');
  result.ski.push(item);
}

/** Without `activities.csv` every GPX and FIT file counts as a ski file. */
function planFiles(entries) {
  const result = emptyPlan();
  const seen = new Set();
  for (const entry of entries) {
    if (seen.has(entry.name)) continue;
    seen.add(entry.name);
    const type = extension(entry.name);
    if (SUPPORTED.has(type)) addSkiFile(result, skiFile(entry, null, '', ''));
    else count(result.unsupported, type);
  }
  result.ski.sort((a, b) => b.name.localeCompare(a.name, 'en', { numeric: true }));
  return result;
}

const compareIds = (a, b) => a.length - b.length || (a < b ? -1 : a > b ? 1 : 0);

/** The column whose values start with `activities/`; the first four columns are fixed. */
function fileColumn(rows) {
  const hits = new Map();
  for (const row of rows) {
    for (let column = 4; column < row.length; column += 1) {
      if (row[column].startsWith('activities/')) hits.set(column, (hits.get(column) || 0) + 1);
    }
  }
  return [...hits].sort((a, b) => b[1] - a[1])[0]?.[0] ?? -1;
}

/**
 * Which files are ski days, newest first. `labels` maps type names of the export to
 * 'AlpineSki' or 'Snowboard'; it is needed when `unknownTypes` came back.
 */
export async function plan(entries, { labels = {} } = {}) {
  const csv = entries.find((entry) => entry.name === CSV_NAME);
  if (!csv) return planFiles(entries);

  const [header, ...body] = parseCsv(new TextDecoder().decode(await csv.read()));
  // Columns: id, date, name, type.
  const rows = body.filter((row) => row.length >= 4 && /^\d{1,18}$/.test(row[0]));
  if (!header || header.length < 4 || (body.some((row) => row.length > 1) && !rows.length)) {
    throw new ArchiveError('csv-bad');
  }

  const sportTypes = new Map(KNOWN_LABELS);
  for (const [label, sportType] of Object.entries(labels)) {
    if (SPORT_TYPES.has(sportType)) sportTypes.set(normalize(label), sportType);
  }

  const result = emptyPlan();
  if (!rows.some((row) => sportTypes.has(normalize(row[3])))) {
    const totals = new Map();
    for (const row of rows) totals.set(row[3], (totals.get(row[3]) || 0) + 1);
    result.unknownTypes = [...totals].map(([label, total]) => ({ label, count: total }));
    return result;
  }

  const byName = new Map();
  const looseByName = new Map();
  for (const entry of entries) {
    if (!byName.has(entry.name)) byName.set(entry.name, entry);
    if (entry.loose && !looseByName.has(entry.name)) looseByName.set(entry.name, entry);
  }

  const column = fileColumn(rows);
  const used = new Set();
  rows.sort((a, b) => compareIds(b[0], a[0]));
  for (const row of rows) {
    const [stravaId, , title, label] = row;
    const sportType = sportTypes.get(normalize(label));
    if (!sportType) {
      count(result.otherTypes, label);
      continue;
    }
    const path = row[column] || '';
    // Files selected one by one have no `activities/` prefix.
    const entry = ACTIVITY_PATH.test(path)
      ? byName.get(path) || looseByName.get(path.slice('activities/'.length))
      : undefined;
    if (!entry) {
      result.noFile += 1;
    } else if (!SUPPORTED.has(extension(entry.name))) {
      count(result.unsupported, extension(entry.name));
    } else if (!used.has(entry.name)) {
      used.add(entry.name);
      addSkiFile(result, skiFile(entry, stravaId, title, sportType));
    }
  }
  return result;
}
