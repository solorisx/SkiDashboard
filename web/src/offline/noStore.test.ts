import { afterEach, beforeEach, expect, test, vi } from "vitest";

import { api } from "../api/client";
import { cacheOf, claim } from "./wipe";

// The file that keeps answers doesn't load
vi.mock("./store", () => {
  throw new Error("no file");
});

let names: Set<string>;
let status: number;
const OTHER = "slopelog-data-1-index-old.js";

beforeEach(async () => {
  names = new Set();
  vi.stubGlobal("caches", {
    has: async () => false,
    keys: async () => [...names],
    delete: async (name: string) => names.delete(name),
  });
  vi.stubGlobal("fetch", async () =>
    new Response(status === 204 ? null : '{"rides":[]}', { status, headers: { "X-Slopelog-User": "1", "Content-Type": "application/json" } }),
  );
  await claim(1, false);
  names.add(cacheOf("1")).add(OTHER);
});
afterEach(() => localStorage.clear());

test("after a read this build's answers go, and those of another stay", async () => {
  status = 200;
  await api.GET("/api/v1/days");
  await new Promise((resolve) => setTimeout(resolve, 20));
  expect([...names]).toEqual([OTHER]);
});

test.each([
  ["a day deleted", 204, () => api.DELETE("/api/v1/days/{day_id}", { params: { path: { day_id: 7 } } })],
  ["a trip renamed", 200, () => api.PATCH("/api/v1/trips/{trip_id}", { params: { path: { trip_id: 5 } }, body: { name: "x" } })],
  ["a day found to be gone", 404, () => api.GET("/api/v1/days/{day_id}", { params: { path: { day_id: 7 } } })],
  ["a day refused", 403, () => api.GET("/api/v1/days/{day_id}", { params: { path: { day_id: 7 } } })],
])("%s: no build keeps anything", async (_, code, change) => {
  status = code;
  await change().catch(() => {});
  await vi.waitFor(() => expect([...names]).toEqual([]));
});
