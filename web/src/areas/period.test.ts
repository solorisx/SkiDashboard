import { expect, test } from "vitest";

import { periodOf } from "./period";

test.each([
  [null, ""],
  ["this", "this"],
  ["2024-2025", "2024-2025"],
  // The running season has one name
  ["2025-2026", "this"],
  // No day there, or not yet: it stays chosen
  ["1998-1999", "1998-1999"],
  ["2031-2032", "2031-2032"],
  ["", ""],
  ["all", ""],
  ["2024", ""],
  ["2024-2026", ""],
  ["2025-2024", ""],
  ["2024/25", ""],
  ["2024-2025 ", ""],
  ["0000-0001", ""],
  ["9999-10000", ""],
])("?season=%s", (asked, period) => {
  expect(periodOf(asked, "2025-2026")).toBe(period);
});
