/** Same rules as core/templatetags/sl_format.py. Every instant needs an explicit time zone. */

const NNBSP = "\u202f";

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
