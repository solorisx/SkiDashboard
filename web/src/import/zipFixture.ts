/** An invented Strava export for tests: a ZIP (stored, or deflated by the caller) and its activities.csv. */
export type Member = { name: string; content: string };

const bytes = (text: string) => new TextEncoder().encode(text);

function record(size: number, fields: [number, number, 2 | 4][]) {
  const out = new Uint8Array(size);
  const view = new DataView(out.buffer);
  for (const [at, value, width] of fields) {
    if (width === 2) view.setUint16(at, value, true);
    else view.setUint32(at, value, true);
  }
  return out;
}

/** A ZIP with its members stored as they are; no checksums, which the reader doesn't look at. */
export function zip(members: Member[]) {
  const parts: Uint8Array[] = [];
  const directory: Uint8Array[] = [];
  let offset = 0;
  for (const member of members) {
    const name = bytes(member.name);
    const data = bytes(member.content);
    const local = record(30, [[0, 0x04034b50, 4], [18, data.length, 4], [22, data.length, 4], [26, name.length, 2]]);
    const central = record(46, [[0, 0x02014b50, 4], [20, data.length, 4], [24, data.length, 4], [28, name.length, 2], [42, offset, 4]]);
    parts.push(local, name, data);
    directory.push(central, name);
    offset += local.length + name.length + data.length;
  }
  const size = directory.reduce((sum, part) => sum + part.length, 0);
  const end = record(22, [[0, 0x06054b50, 4], [8, members.length, 2], [10, members.length, 2], [12, size, 4], [16, offset, 4]]);
  const all = new Uint8Array(offset + size + end.length);
  let at = 0;
  for (const part of [...parts, ...directory, end]) {
    all.set(part, at);
    at += part.length;
  }
  return all;
}

/** Ski days, runs and a ski day as TCX: `id`, date, name, type and the file, as an export lists them. */
export function strava({ days = 40, runs = 3, tcx = 1, type = "Alpine Ski", gpx = "<gpx/>" } = {}) {
  const rows = [
    ...Array.from({ length: days }, (_, index) => ({ id: 1000 + index, type, file: `activities/${1000 + index}.gpx`, gpx })),
    ...Array.from({ length: runs }, (_, index) => ({ id: 2000 + index, type: "Run", file: `activities/${2000 + index}.gpx`, gpx })),
    ...Array.from({ length: tcx }, (_, index) => ({ id: 3000 + index, type, file: `activities/${3000 + index}.tcx`, gpx })),
  ];
  const csv = [
    "Activity ID,Activity Date,Activity Name,Activity Type,Filename",
    ...rows.map((row) => `${row.id},"Jan 1, 2026",Day ${row.id},${row.type},${row.file}`),
  ].join("\n");
  return zip([{ name: "activities.csv", content: csv }, ...rows.map((row) => ({ name: row.file, content: row.gpx }))]);
}
