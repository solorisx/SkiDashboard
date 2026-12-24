import createClient, { type Middleware } from "openapi-fetch";

import type { components, paths } from "../generated/api";
import { BUT_NOTES, claim, wipe } from "../offline/wipe";

type ErrorBody = components["schemas"]["ErrorBody"];

export class ApiError extends Error {
  readonly status: number;
  readonly code: string;
  readonly fields: ErrorBody["fields"];

  constructor(status: number, body?: ErrorBody) {
    super(body?.message ?? `HTTP ${status}`);
    this.name = "ApiError";
    this.status = status;
    this.code = body?.code ?? "unknown";
    this.fields = body?.fields ?? [];
  }
}

const SAFE = new Set(["GET", "HEAD", "OPTIONS"]);

export function csrfToken(): string {
  return /(?:^|;\s*)csrftoken=([^;]+)/.exec(document.cookie)?.[1] ?? "";
}

export function signInUrl(): string {
  const { pathname, search } = window.location;
  return `/accounts/login/?next=${encodeURIComponent(pathname + search)}`;
}

export const navigation = {
  assign: (url: string) => window.location.assign(url),
};

/** Told of every 401, before the client leaves for sign-in. */
export const session = { ended: () => {} };

const auth: Middleware = {
  onRequest({ request }) {
    if (!SAFE.has(request.method)) request.headers.set("X-CSRFToken", csrfToken());
    return request;
  },
  async onResponse({ response, schemaPath }) {
    const me = schemaPath === "/api/v1/me";
    if (response.ok) {
      // Before anything of the answer is shown
      if (me) await claim(((await response.clone().json()) as components["schemas"]["MeOut"]).id);
      return;
    }
    if (response.status === 401) {
      session.ended();
      await wipe(BUT_NOTES);
      navigation.assign(signInUrl());
    }
    // The account is no longer on the list
    if (me && response.status === 404) await wipe();
    // Proxy and middleware errors may not be JSON
    const body = (await response.json().catch(() => undefined)) as { error?: ErrorBody } | undefined;
    throw new ApiError(response.status, body?.error);
  },
};

export const api = createClient<paths>({
  baseUrl: window.location.origin,
  credentials: "same-origin",
  // Looked up per call, so tests can replace it
  fetch: (request) => globalThis.fetch(request),
});
api.use(auth);

/**
 * For a part of the app that didn't load: a browser may keep the failure, and after a deploy the file has another name.
 * Only once the server answers, as offline a reload would leave the app for the browser's error page.
 */
export const reloadOnceAnswered = () =>
  api.GET("/api/v1/me").then(
    () => navigation.assign(window.location.href),
    () => undefined,
  );
