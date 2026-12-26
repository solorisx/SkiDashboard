/** Same rules as core/templatetags/sl_format.py. Every instant needs an explicit time zone. */

const NNBSP = "\u202f";

/** For what happens now, such as the last sync; the times of a ski day are in the zone of the day. */
export const deviceZone = () => new Intl.DateTimeFormat().resolvedOptions().timeZone;

function parts(value: string | Date, timeZone: string) {
  // en-US: en-GB abbreviates September as "Sept", Django as "Sep"
  const format = new Intl.DateTimeFormat("en-US", {
    timeZone,
    year: "numeric",
    month: "short",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
    hourCycle: "h23",
  });
  const found: Partial<Record<Intl.DateTimeFormatPartTypes, string>> = {};
  for (const { type, value: text } of format.formatToParts(new Date(value))) found[type] = text;
  return found;
}

/** "21 Dec 2026". A plain date ("2026-12-21") has no time zone: pass "UTC". */
export function formatDate(value: string | Date, timeZone: string): string {
  const { day, month, year } = parts(value, timeZone);
  return `${day} ${month} ${year}`;
}

/** "24 Dec" */
export function formatDayMonth(value: string | Date, timeZone: string): string {
  const { day, month } = parts(value, timeZone);
  return `${day} ${month}`;
}

/** "9 Mar 2025", "18–20 Dec 2026", "28 Feb – 2 Mar 2026", "28 Dec 2024 – 1 Jan 2025". Plain dates. */
export function formatDateRange(start: string, end: string): string {
  const last = formatDate(end, "UTC");
  if (start === end) return last;
  if (start.slice(0, 7) === end.slice(0, 7)) return `${parts(start, "UTC").day}–${last}`;
  const first = start.slice(0, 4) === end.slice(0, 4) ? formatDayMonth(start, "UTC") : formatDate(start, "UTC");
  return `${first} – ${last}`;
}

/** "09:30" */
export function formatTime(value: string | Date, timeZone: string): string {
  const { hour, minute } = parts(value, timeZone);
  return `${hour}:${minute}`;
}

/** "21 Dec 2026, 09:30" */
export function formatDateTime(value: string | Date, timeZone: string): string {
  return `${formatDate(value, timeZone)}, ${formatTime(value, timeZone)}`;
}

/** "45 230" with a narrow no-break space; halves round away from zero; "" for anything that is not a number. */
export function formatNumber(value: number | string | null | undefined, decimals = 0): string {
  const text = String(value ?? "").trim();
  if (text === "" || !Number.isFinite(Number(text))) return "";
  return new Intl.NumberFormat("en-US", {
    minimumFractionDigits: decimals,
    maximumFractionDigits: decimals,
    signDisplay: "negative",
  })
    .format(text as Intl.StringNumericLiteral) // a string keeps the decimal exact: 1.005 rounds to 1.01
    .replaceAll(",", NNBSP);
}
