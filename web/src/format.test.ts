import { expect, test } from "vitest";

import {
  formatAmount,
  formatCountry,
  formatDate,
  formatDateRange,
  formatDateTime,
  formatDayMonth,
  formatLongDate,
  formatLongMonth,
  formatMonthName,
  formatNumber,
  formatShortMonth,
  formatTime,
  formatTimeWithSeconds,
} from "./format";
import { placeName } from "./days/Medals";
import type { Language } from "./messages/language";

const NNBSP = "\u202f";
const morning = "2026-12-21T09:30:00Z";

test("dates and times match the server's filters", () => {
  expect(formatDate(morning, "UTC")).toBe("21 Dec 2026");
  expect(formatDateTime(morning, "UTC")).toBe("21 Dec 2026, 09:30");
  expect(formatDateTime("2026-01-09T23:30:00Z", "Asia/Tokyo")).toBe("10 Jan 2026, 08:30");
  expect(formatTime("2026-01-09T00:05:00Z", "UTC")).toBe("00:05");
  expect(formatDate("2026-09-01", "UTC")).toBe("1 Sep 2026");
  expect(formatDayMonth("2026-09-01", "UTC")).toBe("1 Sep");
});

test("numbers match the server's num filter", () => {
  expect(formatNumber(45230)).toBe(`45${NNBSP}230`);
  expect(formatNumber(-1234.56, 1)).toBe(`-1${NNBSP}234.6`);
  expect(formatNumber("1234567.5", 2)).toBe(`1${NNBSP}234${NNBSP}567.50`);
  expect([999, 2.5, -0.2, 0].map((n) => formatNumber(n))).toEqual(["999", "3", "0", "0"]);
  expect(formatNumber("1.005", 2)).toBe("1.01");
  expect([null, undefined, "", "x", Number.NaN].map((n) => formatNumber(n))).toEqual(["", "", "", "", ""]);
});

test.each([
  ["2025-03-09", "2025-03-09", "9 Mar 2025"],
  ["2026-12-18", "2026-12-20", "18–20 Dec 2026"],
  ["2026-02-28", "2026-03-02", "28 Feb – 2 Mar 2026"],
  ["2024-12-28", "2025-01-01", "28 Dec 2024 – 1 Jan 2025"],
])("the dates from %s to %s", (start, end, expected) => {
  expect(formatDateRange(start, end)).toBe(expected);
});

// Three per row: English, German, French
const LANGUAGES = ["en", "de", "fr"] as const;

test.each([
  ["a date", (l: Language) => formatDate("2026-12-24", "UTC", l), ["24 Dec 2026", "24. Dez. 2026", "24 déc. 2026"]],
  ["a day and month", (l: Language) => formatDayMonth("2026-12-24", "UTC", l), ["24 Dec", "24. Dez.", "24 déc."]],
  ["a range", (l: Language) => formatDateRange("2026-12-18", "2026-12-20", l), ["18–20 Dec 2026", "18.–20. Dez. 2026", "18–20 déc. 2026"]],
  [
    "a range over months",
    (l: Language) => formatDateRange("2026-02-28", "2026-03-02", l),
    ["28 Feb – 2 Mar 2026", "28. Feb. – 2. März 2026", "28 févr. – 2 mars 2026"],
  ],
  [
    "a range over two years",
    (l: Language) => formatDateRange("2024-12-28", "2025-01-01", l),
    ["28 Dec 2024 – 1 Jan 2025", "28. Dez. 2024 – 1. Jan. 2025", "28 déc. 2024 – 1 janv. 2025"],
  ],
  ["thousands", (l: Language) => formatNumber(45230, 0, l), [`45${NNBSP}230`, `45${NNBSP}230`, `45${NNBSP}230`]],
  ["decimals", (l: Language) => formatNumber(7.5, 1, l), ["7.5", "7.5", "7,5"]],
  ["money", (l: Language) => formatAmount("1234.5", 2, l), [`1${NNBSP}234.50`, `1${NNBSP}234.50`, `1${NNBSP}234.50`]],
  ["a time", (l: Language) => formatDateTime(morning, "UTC", l), ["21 Dec 2026, 09:30", "21. Dez. 2026, 09:30", "21 déc. 2026, 09:30"]],
  ["a long date", (l: Language) => formatLongDate("2026-02-14", l), ["14 February 2026", "14. Februar 2026", "14 février 2026"]],
  ["a long month", (l: Language) => formatLongMonth("2026-02", l), ["February 2026", "Februar 2026", "février 2026"]],
  ["a month's name", (l: Language) => formatMonthName(2, l), ["March", "März", "mars"]],
  ["a country", (l: Language) => formatCountry("CH", l), ["Switzerland", "Schweiz", "Suisse"]],
])("%s in each language", (_, format, expected) => {
  expect(LANGUAGES.map(format)).toEqual(expected);
});

// The browser's own table of names: compared month by month, as it can change with the browser
const months = (l: Language) => Array.from({ length: 12 }, (_, i) => formatShortMonth(`2026-${String(i + 1).padStart(2, "0")}-03`, l));

test("the months of German and French", () => {
  expect(months("de")).toEqual(["Jan.", "Feb.", "März", "Apr.", "Mai", "Juni", "Juli", "Aug.", "Sept.", "Okt.", "Nov.", "Dez."]);
  expect(months("fr")).toEqual(["janv.", "févr.", "mars", "avr.", "mai", "juin", "juil.", "août", "sept.", "oct.", "nov.", "déc."]);
});

test("seconds for the API, the same everywhere", () => {
  expect(formatTimeWithSeconds("2026-01-09T23:30:05Z", "Asia/Tokyo")).toBe("08:30:05");
});

// Matched over the whole file, as a call can run over lines. Without arguments only the device's time zone is asked
// for: a formatter made so would follow the device's language.
const FIXED = /Intl\.(?:DateTimeFormat|NumberFormat|DisplayNames)\s*\((?!\s*\)\s*\.resolvedOptions\b)|\.toLocale(?:Date|Time)?String\(/g;

/** The line each match starts on. */
function formedIn(text: string) {
  return [...text.matchAll(FIXED)].map(({ index }) => text.slice(text.lastIndexOf("\n", index) + 1).split("\n", 1)[0]!.trim());
}

test("no date, number or country is put into words anywhere else", () => {
  const sources = import.meta.glob<string>(["./**/*.{ts,tsx}", "!./**/*.test.{ts,tsx}", "!./generated/**", "!./format.ts"], {
    query: "?raw",
    import: "default",
    eager: true,
  });
  expect(Object.keys(sources).length).toBeGreaterThan(100);
  const found = Object.entries(sources).flatMap(([file, text]) => formedIn(text).map((line) => `${file}: ${line}`));
  // A date for computing with, not for reading
  expect(found).toEqual([expect.stringMatching(/^\.\/passes\/PassesPage\.tsx: .*Intl\.DateTimeFormat\("en-CA"/)]);
});

test.each([
  'new Intl.NumberFormat("de")',
  'new Intl.NumberFormat(\n  "de",\n)',
  "new Intl.NumberFormat().format(3)",
  "new Intl.DateTimeFormat().format(day)",
  "Intl.DateTimeFormat(undefined, { timeZone })",
  'new Intl.DisplayNames(["de"], { type: "region" })',
  "day.toLocaleDateString()",
])("the source test finds %s", (source) => {
  expect(formedIn(source)).toHaveLength(1);
});

test("the source test leaves the device's time zone lookup alone", () => {
  expect(formedIn("Intl.DateTimeFormat().resolvedOptions().timeZone")).toEqual([]);
  expect(formedIn("new Intl.DateTimeFormat()\n  .resolvedOptions().timeZone")).toEqual([]);
});

test("a place is named in the language asked for, Czechia in English as before", () => {
  const place = { code: "CZ", name: "Česko", name_en: "Czechia", name_de: "Tschechien", name_fr: "Tchéquie" };
  expect(LANGUAGES.map((l) => placeName(place, l))).toEqual(["Czech Republic", "Tschechien", "Tchéquie"]);
});
