import { expect, test, vi } from "vitest";

import { api, ApiError, live, navigation, signInUrl } from "./client";
import { cacheOf } from "../offline/wipe";

function answer(status: number, body: string) {
  const fetch = vi.fn<(request: Request) => Promise<Response>>(async () => new Response(body, { status }));
  vi.stubGlobal("fetch", fetch);
  return fetch;
}

const error = (code: string) => JSON.stringify({ error: { code, message: "No", fields: [] } });

test("an error answer becomes an ApiError with the server's code", async () => {
  answer(403, error("plan_limit"));
  await expect(api.GET("/api/v1/me")).rejects.toMatchObject({ name: "ApiError", status: 403, code: "plan_limit" });
});

test("a non-JSON error is still an ApiError", async () => {
  answer(502, "<html>");
  await expect(api.GET("/api/v1/me")).rejects.toBeInstanceOf(ApiError);
});

test("401 goes to sign-in and returns to the same page", async () => {
  const assign = vi.spyOn(navigation, "assign").mockImplementation(() => {});
  window.history.pushState({}, "", "/app/days/3?tab=map");
  answer(401, error("unauthorized"));
  await expect(api.GET("/api/v1/me")).rejects.toMatchObject({ status: 401 });
  expect(assign).toHaveBeenCalledWith(signInUrl());
  expect(signInUrl()).toBe("/accounts/login/?next=%2Fapp%2Fdays%2F3%3Ftab%3Dmap");
});

test("unsafe requests carry the CSRF token, reads don't", async () => {
  document.cookie = "csrftoken=abc123";
  const fetch = answer(200, "{}");
  await api.GET("/api/v1/me");
  // No unsafe operation is in the schema yet
  await (api.POST as unknown as (path: string) => Promise<unknown>)("/api/v1/me");
  expect(fetch.mock.calls.map(([request]) => request.headers.get("X-CSRFToken"))).toEqual([null, "abc123"]);
});

const slowly = () => new Promise((resolve) => setTimeout(resolve, 5));

/** Answers with `status`, and tells what of user 1 was left when the page went to sign-in. */
async function wiped(path: "/api/v1/me" | "/api/v1/areas", status: number, body = error("no")) {
  const names = new Set([cacheOf("1")]);
  vi.stubGlobal("caches", {
    keys: () => slowly().then(() => [...names]),
    delete: (name: string) => slowly().then(() => names.delete(name)),
  });
  localStorage.setItem("slopelog-owner", "1");
  sessionStorage.setItem("import-unsent:1", "2");
  const left = () => [localStorage.getItem("slopelog-owner"), names.size, sessionStorage.length];
  const atSignIn: unknown[] = [];
  vi.spyOn(navigation, "assign").mockImplementation(() => void atSignIn.push(left()));
  answer(status, body);
  // With nothing stored the app holds a request that the proxy refused (offline/store.ts): the client alone here
  await api.GET(path, status >= 502 && status <= 504 ? { fetch: live } : {}).catch(() => {});
  return { left: left(), atSignIn };
}

test("a 401 deletes the user's data before the page goes to sign-in, but for the note", async () => {
  expect((await wiped("/api/v1/areas", 401)).atSignIn).toEqual([[null, 0, 1]]);
});

test("a 404 deletes everything if it is that of /me", async () => {
  expect(await wiped("/api/v1/me", 404)).toEqual({ left: [null, 0, 0], atSignIn: [] });
  expect(await wiped("/api/v1/areas", 404)).toEqual({ left: ["1", 1, 1], atSignIn: [] });
});

test.each([400, 403, 429, 500, 502, 503])("a %i deletes nothing", async (status) => {
  for (const path of ["/api/v1/me", "/api/v1/areas"] as const) {
    expect(await wiped(path, status)).toEqual({ left: ["1", 1, 1], atSignIn: [] });
  }
});

test("without an answer nothing is deleted", async () => {
  await wiped("/api/v1/me", 500);
  vi.stubGlobal("fetch", () => Promise.reject(new TypeError("Failed to fetch")));
  await expect(api.GET("/api/v1/me")).rejects.toThrow("Failed to fetch");
  expect(localStorage.getItem("slopelog-owner")).toBe("1");
});

test("/me names the owner; anybody else's data is gone by the time it answers", async () => {
  expect((await wiped("/api/v1/me", 200, '{"id": 1}')).left).toEqual(["1", 1, 1]);
  expect((await wiped("/api/v1/me", 200, '{"id": 2}')).left).toEqual(["2", 0, 0]);
  expect((await wiped("/api/v1/areas", 200, "[]")).left).toEqual(["1", 1, 1]);
});
