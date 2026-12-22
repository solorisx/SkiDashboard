import { expect, test, vi } from "vitest";

import { api, ApiError, navigation, signInUrl } from "./client";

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
