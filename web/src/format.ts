/**
 * Every date, time, number and country name of the client. English follows core/templatetags/sl_format.py; German
 * and French are written as in Switzerland. Every instant needs an explicit time zone.
 */
import { LANGUAGE, type Language } from "./messages/language";

const NNBSP = "\u202f";
// en-US for English: en-GB abbreviates September as "Sept", Django as "Sep"
const LOCALES: Record<Language, string> = { en: "en-US", de: "de-CH", fr: "fr-CH" };
/** German counts its days: "24. Dez." */
const DOTS: Record<Language, string> = { en: "", de: ".", fr: "" };

/** For what happens now, such as the last sync; the times of a ski day are in the zone of the day. */
export const deviceZone = () => new Intl.DateTimeFormat().resolvedOptions().timeZone;

function parts(value: string | number | Date, timeZone: string, language: Language = "en", month: "short" | "long" = "short") {
  const format = new Intl.DateTimeFormat(LOCALES[language], {
    timeZone,
    year: "numeric",
    month,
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
export function formatDate(value: string | Date, timeZone: string, language = LANGUAGE): string {
  const { day, month, year } = parts(value, timeZone, language);
  return `${day}${DOTS[language]} ${month} ${year}`;
}

/** "24 Dec" */
export function formatDayMonth(value: string | Date, timeZone: string, language = LANGUAGE): string {
  const { day, month } = parts(value, timeZone, language);
  return `${day}${DOTS[language]} ${month}`;
}

/** "Dec", of a plain date */
export function formatShortMonth(date: string, language = LANGUAGE): string {
  return parts(date, "UTC", language).month!;
}

/** "14 February 2026", of a plain date */
export function formatLongDate(date: string, language = LANGUAGE): string {
  const { day, month, year } = parts(date, "UTC", language, "long");
  return `${day}${DOTS[language]} ${month} ${year}`;
}

/** "February 2026", of a plain date or month ("2026-02") */
export function formatLongMonth(date: string, language = LANGUAGE): string {
  const { month, year } = parts(date, "UTC", language, "long");
  return `${month} ${year}`;
}

/** "February"; January is 0. */
export function formatMonthName(index: number, language = LANGUAGE): string {
  return parts(Date.UTC(2001, index, 1), "UTC", language, "long").month!;
}

/** "9 Mar 2025", "18–20 Dec 2026", "28 Feb – 2 Mar 2026", "28 Dec 2024 – 1 Jan 2025". Plain dates. */
export function formatDateRange(start: string, end: string, language = LANGUAGE): string {
  const last = formatDate(end, "UTC", language);
  if (start === end) return last;
  if (start.slice(0, 7) === end.slice(0, 7)) return `${parts(start, "UTC").day}${DOTS[language]}–${last}`;
  const short = start.slice(0, 4) === end.slice(0, 4);
  return `${(short ? formatDayMonth : formatDate)(start, "UTC", language)} – ${last}`;
}

/** "09:30", the same in every language. */
export function formatTime(value: string | Date, timeZone: string): string {
  const { hour, minute } = parts(value, timeZone);
  return `${hour}:${minute}`;
}

/** "09:47:12", as the API takes a time. */
export function formatTimeWithSeconds(instant: string, timeZone: string): string {
  const format = new Intl.DateTimeFormat("en-GB", { timeZone, hour: "2-digit", minute: "2-digit", second: "2-digit", hourCycle: "h23" });
  return format.format(new Date(instant));
}

/** "21 Dec 2026, 09:30" */
export function formatDateTime(value: string | Date, timeZone: string, language = LANGUAGE): string {
  return `${formatDate(value, timeZone, language)}, ${formatTime(value, timeZone)}`;
}

/**
 * "45 230" with a narrow no-break space, in French "7,5"; halves round away from zero; "" for anything that is not a
 * number.
 */
export function formatNumber(value: number | string | null | undefined, decimals = 0, language = LANGUAGE): string {
  const text = String(value ?? "").trim();
  if (text === "" || !Number.isFinite(Number(text))) return "";
  const english = new Intl.NumberFormat("en-US", {
    minimumFractionDigits: decimals,
    maximumFractionDigits: decimals,
    signDisplay: "negative",
  })
    .format(text as Intl.StringNumericLiteral) // a string keeps the decimal exact: 1.005 rounds to 1.01
    .replaceAll(",", NNBSP);
  return language === "fr" ? english.replace(".", ",") : english;
}

/** The figure of an amount of money: with a point in every language. */
export function formatAmount(value: string, decimals = 0, language = LANGUAGE): string {
  return formatNumber(value, decimals, language === "fr" ? "en" : language);
}

/** The name of a country by its two letters. */
export function formatCountry(code: string, language = LANGUAGE): string {
  return new Intl.DisplayNames([LOCALES[language]], { type: "region" }).of(code)!;
}
