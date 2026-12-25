import { expect, test } from "vitest";

import { formatDate, formatDateRange, formatDateTime, formatDayMonth, formatNumber, formatTime } from "./format";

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
