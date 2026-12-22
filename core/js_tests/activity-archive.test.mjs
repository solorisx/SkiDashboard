// Run with `node --test core/js_tests/`; core/tests_js_modules.py does so in the Django suite.
// All archives are built here; no real export is part of the repository.
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { test } from 'node:test';
import { deflateRawSync, gzipSync } from 'node:zlib';

// Loaded as a data URL so that any Node version treats the plain `.js` file as an ES module.
const source = await readFile(new URL('../../static/js/utils/activity-archive.js', import.meta.url));
const { ArchiveError, LIMITS, openFiles, openZip, plan } = await import(
  `data:text/javascript;base64,${source.toString('base64')}`
);

const u16 = (v) => {
  const b = Buffer.alloc(2);
  b.writeUInt16LE(v);
  return b;
};
const u32 = (v) => {
  const b = Buffer.alloc(4);
  b.writeUInt32LE(v >>> 0);
  return b;
};
const u64 = (v) => {
  const b = Buffer.alloc(8);
  b.writeBigUInt64LE(BigInt(v));
  return b;
};
const MAX32 = 0xffffffff;

/**
 * Builds a ZIP. A member is { name, data, store, flags, method, size, compressedSize, offset };
 * the last five override what the directory says. `base` shifts every position (for ZIP64).
 */
function buildParts(members, { zip64 = false, comment = '', base = 0 } = {}) {
  const locals = [];
  const records = [];
  let position = base;
  for (const member of members) {
    const name = Buffer.from(member.name);
    const data = Buffer.from(member.data ?? '');
    const method = member.method ?? (member.store ? 0 : 8);
    const packed = member.packed ?? (method === 8 ? deflateRawSync(data) : data);
    const flags = member.flags ?? 0;
    const local = Buffer.concat([
      u32(0x04034b50), u16(20), u16(flags), u16(method), u32(0), u32(0),
      u32(packed.length), u32(data.length), u16(name.length), u16(0), name, packed,
    ]); // prettier-ignore
    const size = member.size ?? data.length;
    const compressedSize = member.compressedSize ?? packed.length;
    const offset = member.offset ?? position;
    const extra = zip64 ? Buffer.concat([u16(1), u16(24), u64(size), u64(compressedSize), u64(offset)]) : Buffer.alloc(0);
    records.push(
      Buffer.concat([
        u32(0x02014b50), u16(45), u16(45), u16(flags), u16(method), u32(0), u32(0),
        u32(zip64 ? MAX32 : compressedSize), u32(zip64 ? MAX32 : size), u16(name.length), u16(extra.length),
        u16(0), u16(0), u16(0), u32(0), u32(zip64 ? MAX32 : offset), name, extra,
      ]), // prettier-ignore
    );
    locals.push(local);
    position += local.length;
  }
  const directory = Buffer.concat(records);
  const tail = [];
  if (zip64) {
    tail.push(
      Buffer.concat([
        u32(0x06064b50), u64(44), u16(45), u16(45), u32(0), u32(0), u64(members.length), u64(members.length),
        u64(directory.length), u64(position),
      ]), // prettier-ignore
      Buffer.concat([u32(0x07064b50), u32(0), u64(position + directory.length), u32(1)]),
    );
  }
  tail.push(
    Buffer.concat([
      u32(0x06054b50), u16(0), u16(0), u16(zip64 ? 0xffff : members.length), u16(zip64 ? 0xffff : members.length),
      u32(zip64 ? MAX32 : directory.length), u32(zip64 ? MAX32 : position), u16(comment.length), Buffer.from(comment),
    ]), // prettier-ignore
  );
  return { locals: Buffer.concat(locals), directory, tail: Buffer.concat(tail) };
}

const buildZip = (members, options) => {
  const { locals, directory, tail } = buildParts(members, options);
  return Buffer.concat([locals, directory, tail]);
};
const zipBlob = (members, options) => new Blob([buildZip(members, options)]);
const text = (bytes) => Buffer.from(bytes).toString();
const fails = (code) => (error) => error instanceof ArchiveError && error.code === code;

const HEADER = 'Activity ID,Activity Date,Activity Name,Activity Type,Description,Filename';
const csvRow = (id, name, type, file) => [id, '"Jan 5, 2025, 9:00:00 AM"', name, type, '', file].join(',');
const csvMember = (rows) => ({ name: 'activities.csv', data: [HEADER, ...rows].join('\n') + '\n' });
const gpx = (name) => ({ name: `activities/${name}`, data: `<gpx>${name}</gpx>` });

/** A File-like object that records every range that was asked for. */
function spy(blob) {
  const ranges = [];
  return {
    ranges,
    size: blob.size,
    slice(start, end) {
      ranges.push([start, end]);
      return blob.slice(start, end);
    },
  };
}

test('reads stored, deflated and gzipped members, with a ZIP comment', async () => {
  const packed = gzipSync('<fit/>');
  const blob = zipBlob(
    [{ ...gpx('1.gpx'), store: true }, gpx('2.gpx'), { name: 'activities/3.fit.gz', data: packed, store: true }],
    { comment: 'exported PK\u0005\u0006 comment' },
  );
  const entries = await openZip(blob);
  assert.deepEqual(entries.map((e) => e.name), ['activities/1.gpx', 'activities/2.gpx', 'activities/3.fit.gz']);
  assert.equal(text(await entries[0].read()), '<gpx>1.gpx</gpx>');
  assert.equal(text(await entries[1].read()), '<gpx>2.gpx</gpx>');
  assert.deepEqual(Buffer.from(await entries[2].read()), packed);
});

test('never reads photos and other files', async () => {
  const photo = { name: 'media/photo.jpg', data: Buffer.alloc(300000, 7), store: true };
  const other = { name: 'activities/9.gpx', data: Buffer.alloc(100000, 8), store: true };
  const members = [photo, other, gpx('1.gpx'), csvMember([csvRow(1, 'Day', 'Alpine Ski', 'activities/1.gpx')])];
  // A padding member keeps the photo out of the tail that is searched for the end record.
  members.splice(2, 0, { name: 'profile.csv', data: Buffer.alloc(70000), store: true });
  const file = spy(zipBlob(members));
  const result = await plan(await openZip(file));
  await result.ski[0].read();
  // Photo and unlisted file come first; nothing below their end may be asked for.
  const skipped = [photo, other].reduce((sum, m) => sum + 30 + m.name.length + m.data.length, 0);
  assert.ok(file.ranges.length > 0);
  for (const [start, end] of file.ranges) assert.ok(start >= skipped, `read ${start}-${end}`);
});

test('CSV with quotes, commas, line breaks, a BOM and CRLF', async () => {
  const csv =
    '\uFEFF' +
    [HEADER, csvRow(5, '"Powder, ""best""\r\nday"', 'Alpine Ski', 'activities/5.gpx'), ''].join('\r\n');
  const result = await plan(await openZip(zipBlob([{ name: 'activities.csv', data: csv }, gpx('5.gpx')])));
  assert.equal(result.ski.length, 1);
  assert.equal(result.ski[0].title, 'Powder, "best"\r\nday');
  assert.equal(result.ski[0].stravaId, '5');
});

test('plans ski and snowboard rows newest first and counts the rest', async () => {
  const members = [
    csvMember([
      csvRow(9, 'Ski', 'Alpine Ski', 'activities/9.gpx'),
      csvRow(100, 'Board', 'Snowboard', 'activities/100.fit.gz'),
      csvRow(11, 'Manual', 'Alpine Ski', ''),
      csvRow(12, 'Gone', 'Alpine Ski', 'activities/missing.gpx'),
      csvRow(13, 'Old format', 'Alpine Ski', 'activities/13.tcx.gz'),
      csvRow(14, 'Run', 'Run', 'activities/14.gpx'),
      csvRow(15, 'Run 2', 'Run', ''),
      csvRow(16, 'Odd', '__proto__', ''),
      csvRow(17, 'Odd', 'constructor', ''),
    ]),
    gpx('9.gpx'),
    gpx('14.gpx'),
    { name: 'activities/100.fit.gz', data: gzipSync('x'), store: true },
    { name: 'activities/13.tcx.gz', data: gzipSync('x'), store: true },
  ];
  const result = await plan(await openZip(zipBlob(members)));
  assert.deepEqual(
    result.ski.map(({ name, stravaId, title, sportType }) => ({ name, stravaId, title, sportType })),
    [
      { name: 'activities/100.fit.gz', stravaId: '100', title: 'Board', sportType: 'Snowboard' },
      { name: 'activities/9.gpx', stravaId: '9', title: 'Ski', sportType: 'AlpineSki' },
    ],
  );
  assert.deepEqual(Object.entries(result.otherTypes).sort(), [
    ['Run', 2],
    ['__proto__', 1],
    ['constructor', 1],
  ]);
  assert.deepEqual({ ...result.unsupported }, { tcx: 1 });
  assert.equal(result.noFile, 2);
  assert.deepEqual(result.unknownTypes, []);
});

test('unknown language returns the labels; a choice then works', async () => {
  const entries = await openZip(
    zipBlob([
      csvMember([
        csvRow(1, 'a', 'Esquí', 'activities/1.gpx'),
        csvRow(2, 'b', 'constructor', ''),
        csvRow(3, 'c', 'Esquí', ''),
      ]),
      gpx('1.gpx'),
    ]),
  );
  const first = await plan(entries);
  assert.deepEqual(first.ski, []);
  assert.deepEqual(first.unknownTypes, [
    { label: 'Esquí', count: 2 },
    { label: 'constructor', count: 1 },
  ]);
  const second = await plan(entries, { labels: { Esquí: 'AlpineSki', constructor: 'Bogus' } });
  assert.equal(second.ski[0].sportType, 'AlpineSki');
  assert.equal(second.noFile, 1);
  assert.equal(second.otherTypes.constructor, 1);
  assert.deepEqual(second.unknownTypes, []);
});

test('German, French and Italian labels are known', async () => {
  for (const label of ['Ski Alpin', 'Ski alpin', 'Sci alpino', 'Snowboard']) {
    const members = [csvMember([csvRow(1, 'a', label, 'activities/1.gpx')]), gpx('1.gpx')];
    assert.equal((await plan(await openZip(zipBlob(members)))).ski.length, 1, label);
  }
});

test('without activities.csv all GPX and FIT files are ski files', async () => {
  const members = ['1.gpx', '10.fit', '2.gpx.gz', '3.fit.gz', '4.tcx', '5.constructor'].map(gpx);
  const result = await plan(await openZip(zipBlob(members)));
  assert.deepEqual(
    result.ski.map((f) => f.name),
    ['activities/10.fit', 'activities/3.fit.gz', 'activities/2.gpx.gz', 'activities/1.gpx'],
  );
  assert.deepEqual(
    { ...result.ski[0], read: null },
    { name: 'activities/10.fit', stravaId: null, title: '', sportType: '', read: null },
  );
  assert.equal(result.unsupported.tcx, 1);
  assert.equal(result.unsupported.constructor, 1);
});

const looseFile = (name, data, path = '') => {
  const file = new Blob([data]);
  file.name = name;
  file.webkitRelativePath = path;
  return file;
};

test('loose files and folders', async () => {
  const csv = csvMember([csvRow(1, 'Day', 'Alpine Ski', 'activities/1.gpx')]).data;
  const folder = [
    looseFile('activities.csv', csv, 'export/activities.csv'),
    looseFile('1.gpx', 'one', 'export/activities/1.gpx'),
  ];
  const fromFolder = await plan(await openFiles(folder));
  assert.equal(fromFolder.ski[0].name, 'activities/1.gpx');
  assert.equal(text(await fromFolder.ski[0].read()), 'one');

  const loose = await plan(await openFiles([looseFile('activities.csv', csv), looseFile('1.gpx', 'one')]));
  assert.equal(loose.ski[0].stravaId, '1');

  const only = await plan(await openFiles([looseFile('a.gpx', 'a')]));
  assert.equal(only.ski[0].name, 'a.gpx');

  const huge = await openFiles([{ name: 'big.gpx', size: LIMITS.fileBytes + 1 }]);
  await assert.rejects(huge[0].read(), fails('file-too-large'));
  await assert.rejects(openFiles(new Array(LIMITS.entries + 1).fill({ name: 'a' })), fails('too-many-entries'));
});

test('a 200 MB bomb stops at the cap', { timeout: 30000 }, async () => {
  const bomb = deflateRawSync(Buffer.alloc(200 * 1024 * 1024));
  for (const [name, code] of [
    ['activities/1.gpx', 'file-too-large'],
    ['activities.csv', 'csv-too-large'],
  ]) {
    // The header claims a tiny size.
    const [entry] = await openZip(zipBlob([{ name, packed: bomb, method: 8, size: 10 }]));
    await assert.rejects(entry.read(), fails(code));
  }
});

test('header sizes that lie give a code', async () => {
  for (const override of [{ size: 1 }, { size: 9999 }, { compressedSize: 3 }, { store: true, size: 1 }]) {
    const [entry] = await openZip(zipBlob([{ ...gpx('1.gpx'), ...override }, gpx('2.gpx')]));
    await assert.rejects(entry.read(), fails('zip-bad'), JSON.stringify(override));
  }
  const past = { ...gpx('1.gpx'), store: true, compressedSize: LIMITS.fileBytes + 1 };
  await assert.rejects(openZip(zipBlob([past])), fails('zip-bad'));
});

test('broken directories and offsets give a code', async () => {
  const good = buildZip([gpx('1.gpx')]);
  const end = good.length - 22;
  const patched = (offset, value) => {
    const copy = Buffer.from(good);
    copy.writeUInt32LE(value, end + offset);
    return new Blob([copy]);
  };
  const directoryOffset = good.readUInt32LE(end + 16);
  await assert.rejects(openZip(patched(12, good.readUInt32LE(end + 12) - 4)), fails('zip-bad')); // truncated
  await assert.rejects(openZip(patched(12, good.readUInt32LE(end + 12) + 4)), fails('zip-bad')); // overlapping
  await assert.rejects(openZip(patched(16, directoryOffset - 1)), fails('zip-bad'));
  await assert.rejects(openZip(patched(16, 1e9)), fails('zip-bad'));
  await assert.rejects(openZip(patched(12, LIMITS.directoryBytes + 1)), fails('directory-too-large'));
  await assert.rejects(openZip(zipBlob([{ ...gpx('1.gpx'), offset: 1e9 }])), fails('zip-bad'));
  await assert.rejects(openZip(new Blob([good.subarray(0, good.length - 5)])), fails('not-zip'));
  await assert.rejects(openZip(new Blob(['short'])), fails('not-zip'));
});

test('too many entries', async () => {
  const members = Array.from({ length: LIMITS.entries + 1 }, (_, i) => ({ name: `a${i}`, store: true }));
  await assert.rejects(openZip(zipBlob(members)), fails('too-many-entries'));
});

test('too many ski files', async () => {
  const members = Array.from({ length: LIMITS.skiFiles + 1 }, (_, i) => ({ name: `activities/${i}.gpx`, store: true }));
  await assert.rejects(plan(await openZip(zipBlob(members))), fails('too-many-ski-files'));
});

test('hostile and duplicate names are skipped', async () => {
  const names = [
    '../activities/1.gpx',
    'activities/../2.gpx',
    'activities/..',
    '/activities/3.gpx',
    'activities\\4.gpx',
    'activities/..\\5.gpx',
    'activities/nested/6.gpx',
    'export.zip/activities/7.gpx',
    'activities/',
  ];
  const entries = await openZip(
    zipBlob([...names.map((name) => ({ name, data: 'x' })), gpx('8.gpx'), { name: 'activities/8.gpx', data: 'y' }]),
  );
  assert.deepEqual(entries.map((e) => e.name), ['activities/8.gpx']);
  assert.equal(text(await entries[0].read()), '<gpx>8.gpx</gpx>');
});

test('encrypted ZIPs and browsers without DecompressionStream ask for extracted files', async () => {
  const asks = (code) => (error) => fails(code)(error) && error.needsExtractedFiles;
  await assert.rejects(openZip(zipBlob([{ ...gpx('1.gpx'), flags: 1 }])), asks('zip-encrypted'));

  const [entry] = await openZip(zipBlob([{ ...gpx('1.gpx'), method: 9 }]));
  await assert.rejects(entry.read(), asks('zip-method'));

  const original = globalThis.DecompressionStream;
  try {
    globalThis.DecompressionStream = undefined;
    await assert.rejects(openZip(zipBlob([gpx('1.gpx')])), asks('no-inflate'));
  } finally {
    globalThis.DecompressionStream = original;
  }
});

/** A File whose content sits behind `base` bytes that do not exist. */
function farFile(base, content) {
  return {
    size: base + content.length,
    slice(start, end) {
      const zeros = Math.max(0, Math.min(end, base) - start);
      assert.ok(zeros <= 70000 + 22, 'only the tail may touch the gap');
      return new Blob([Buffer.alloc(zeros), content.subarray(Math.max(0, start - base), Math.max(0, end - base))]);
    },
  };
}

test('ZIP64: reads a ski file behind the 4 GB mark', async () => {
  const base = 5 * 1024 ** 3;
  const content = buildZip(
    [csvMember([csvRow(1, 'Far', 'Alpine Ski', 'activities/1.gpx')]), gpx('1.gpx')],
    { zip64: true, base },
  );
  const result = await plan(await openZip(farFile(base, content)));
  assert.equal(result.ski[0].title, 'Far');
  assert.equal(text(await result.ski[0].read()), '<gpx>1.gpx</gpx>');
});

test('broken ZIP64 records give a code', async () => {
  const good = buildZip([gpx('1.gpx')], { zip64: true });
  const locator = good.length - 22 - 20;
  const record = locator - 56;
  const patched = (at, bytes) => {
    const copy = Buffer.from(good);
    bytes.copy(copy, at);
    return new Blob([copy]);
  };
  await assert.rejects(openZip(patched(locator, u32(0))), fails('zip-bad')); // no locator
  await assert.rejects(openZip(patched(locator + 8, u64(1e9))), fails('zip-bad'));
  await assert.rejects(openZip(patched(locator + 8, u64(0))), fails('zip-bad'));
  await assert.rejects(openZip(patched(locator + 8, u64(2n ** 60n))), fails('zip-too-big'));
  await assert.rejects(openZip(patched(record, u32(0))), fails('zip-bad'));
  await assert.rejects(openZip(patched(record + 48, u64(2n ** 60n))), fails('zip-too-big'));
  // The extra field of the only directory record is missing or too short.
  const extra = good.indexOf(Buffer.concat([u16(1), u16(24)]));
  await assert.rejects(openZip(patched(extra, u16(2))), fails('zip-bad'));
  await assert.rejects(openZip(patched(extra + 2, u16(8))), fails('zip-bad'));
});

const titles = async (entries) => (await plan(entries)).ski.map((file) => file.title);
const exportMembers = (prefix) =>
  [csvMember([csvRow(1, 'Day', 'Alpine Ski', 'activities/1.gpx')]), gpx('1.gpx')].map((member) => ({
    ...member,
    name: prefix + member.name,
  }));

test('a ZIP with one top-level folder around the export', async () => {
  const members = [
    { name: 'export_1/', store: true },
    ...exportMembers('export_1/'),
    { name: '__MACOSX/export_1/activities/._1.gpx', data: 'x' },
  ];
  const entries = await openZip(zipBlob(members));
  assert.deepEqual(entries.map((e) => e.name), ['activities.csv', 'activities/1.gpx']);
  assert.deepEqual(await titles(entries), ['Day']);
});

test('deeper, mixed or hostile top-level folders stay skipped', async () => {
  for (const members of [
    exportMembers('a/b/'),
    [...exportMembers('export_1/'), { name: 'other.txt', data: 'x' }],
    exportMembers('../'),
    exportMembers('/'),
  ]) {
    assert.deepEqual(await openZip(zipBlob(members)), [], members[0].name);
  }
});

const folderFiles = (paths) =>
  paths.map((path) => {
    const name = path.slice(path.lastIndexOf('/') + 1);
    const data = name === 'activities.csv' ? exportMembers('')[0].data : 'x';
    return looseFile(name, data, `chosen/${path}`);
  });

test("choosing the export's parent folder finds the export", async () => {
  const paths = ['export_1/activities.csv', 'export_1/activities/1.gpx', '__MACOSX/export_1/activities/._1.gpx'];
  const entries = await openFiles(folderFiles(paths));
  assert.deepEqual(entries.map((e) => e.name), ['activities.csv', 'activities/1.gpx']);
  assert.deepEqual(await titles(entries), ['Day']);
});

test('an activities.csv further down gives a code instead of planning everything', async () => {
  for (const paths of [
    ['export_1/activities.csv', 'export_1/activities/1.gpx', 'run.gpx'],
    ['a/export_1/activities.csv', 'a/export_1/activities/1.gpx'],
  ]) {
    await assert.rejects(openFiles(folderFiles(paths)), fails('csv-misplaced'));
  }
});

test('CSV rows and columns are capped', async () => {
  const planCsv = async (data) => plan(await openZip(zipBlob([{ name: 'activities.csv', data }])));
  const rows = (n) => `${HEADER}\n${'1,d,n,Alpine Ski\n'.repeat(n)}`;
  assert.equal((await planCsv(rows(LIMITS.csvRows))).noFile, LIMITS.csvRows);
  await assert.rejects(planCsv(rows(LIMITS.csvRows + 1)), fails('csv-too-many-rows'));
  await assert.rejects(planCsv('\n'.repeat(LIMITS.csvBytes)), fails('csv-too-many-rows'));
  await assert.rejects(planCsv(','.repeat(LIMITS.csvBytes)), fails('csv-too-many-columns'));
  await assert.rejects(planCsv(`${HEADER}\n${','.repeat(LIMITS.csvColumns)}`), fails('csv-too-many-columns'));
});

test('a broken ZIP asks for the extracted files', async () => {
  const good = buildZip([gpx('1.gpx')]);
  good.writeUInt32LE(1e9, good.length - 6);
  await assert.rejects(openZip(new Blob([good])), (e) => fails('zip-bad')(e) && e.needsExtractedFiles);
});
