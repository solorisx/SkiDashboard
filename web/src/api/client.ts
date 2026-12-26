import createClient, { type Middleware } from "openapi-fetch";

import type { components, paths } from "../generated/api";
import { BUT_NOTES, claim, csrfToken, dropAnswers, dropOwnAnswers, isAnother, wipe } from "../offline/wipe";

export { csrfToken };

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

export function signInUrl(): string {
  const { pathname, search } = window.location;
  return `/accounts/login/?next=${encodeURIComponent(pathname + search)}`;
}

export const navigation = {
  assign: (url: string) => window.location.assign(url),
};

/**
 * `ended` is told of every 401, before the client leaves for sign-in. `left` puts its own screen in place of the app.
 * `other` starts the page again, as somebody else is signed in.
 */
export const session = { ended: () => {}, left: () => {}, other: () => {} };

/** What is stored for reading without a signal (offline/store.ts). Not a search, nor what is changed on its page. */
const KEPT = /\/api\/v1\/(me|map-config|recap|seasons?|days(\/\d+(\/map)?)?|trips(\/\d+)?|badges|areas(\/totals|\/most-ridden|\/\d+\/(map|ridden))?)(\?(?!.*\bq=)|$)/;
const isKept = ({ method, url }: Request) => method === "GET" && KEPT.test(url) && "caches" in window;
const store = () => import("../offline/store");
/** What is gone has to leave the stored answers. Without the file that keeps them nothing can pick it out: all go. */
const forget = (by: (loaded: Awaited<ReturnType<typeof store>>) => Promise<unknown>) =>
  store()
    .then(by)
    .catch(() => dropAnswers().catch(() => {}));
/** A day, or a part of it: deleted, corrected, or found to be gone while doing so. */
const DAY = /\/api\/v1\/days\/(\d+)/;
/** A trip: its name is also on the pages of its days. */
const TRIP = /\/api\/v1\/trips\/\d+$/;

/** Only what the server says now. Looked up per call, so tests can replace it. */
export const live = (request: Request) => globalThis.fetch(request);

async function liveOrStored(request: Request): Promise<Response> {
  const page = window.location.pathname.slice(4);
  const answer = live(request);
  if (!isKept(request)) return answer;
  // Handled below, or by who asked
  answer.catch(() => {});
  const { answer: choose } = await store().catch(async () => {
    // Without that file signing out may not work without a signal either: then this build keeps nothing. Another one
    // that starts without a signal has its own
    await dropOwnAnswers().catch(() => {});
    return { answer: null };
  });
  return choose ? choose(request, answer, page) : answer;
}

/** When each request was sent: a day may be changed before its answer comes. */
export const sentAt = new WeakMap<Request, number>();

const auth: Middleware = {
  onRequest({ request }) {
    sentAt.set(request, Date.now());
    if (!SAFE.has(request.method)) request.headers.set("X-CSRFToken", csrfToken());
    return request;
  },
  async onResponse({ request, response, schemaPath }) {
    const me = schemaPath === "/api/v1/me";
    // The session has changed: nothing of the answer is stored or shown
    if (isAnother(response.headers.get("X-Slopelog-User"))) {
      await wipe();
      session.other();
      return await new Promise<never>(() => {});
    }
    const day = !SAFE.has(request.method) && (response.ok || response.status === 404) && DAY.exec(request.url)?.[1];
    // Before the screen goes on and asks again
    if (day) await forget(({ dropDay }) => dropDay(day));
    if (!SAFE.has(request.method) && (response.ok || response.status === 404) && TRIP.test(request.url)) {
      const answer = response.ok ? ((await response.clone().json()) as components["schemas"]["TripOut"]) : null;
      await forget(({ dropTrips }) => dropTrips(answer?.rides.map((ride) => ride.id) ?? []));
    }
    const stored = response.headers.has("X-Stored-At");
    const copy = !stored && isKept(request) ? response.clone() : null;
    // Which of them stay or go: offline/store.ts
    const remember = () => {
      if (!copy) return;
      const by = ({ keep }: Awaited<ReturnType<typeof store>>) => keep(request.url, copy, sentAt.get(request));
      // Refused or gone (store.ts `isGone`)
      if (response.status === 403 || response.status === 404) void forget(by);
      else void store().then(by).catch(() => {});
    };
    if (response.ok) {
      // Before anything of the answer is shown
      if (me) await claim(((await response.clone().json()) as components["schemas"]["MeOut"]).id, stored);
      remember();
      return;
    }
    remember();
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
  fetch: liveOrStored,
});
api.use(auth);

/**
 * For a part of the app that didn't load: a browser may keep the failure, and after a deploy the file has another name.
 * Only once the server answers, as offline a reload would leave the app for the browser's error page. `wanted` is asked
 * then: whether the reload still is.
 */
export const reloadOnceAnswered = (wanted = () => true) =>
  api.GET("/api/v1/me", { fetch: live }).then(
    () => (wanted() ? navigation.assign(window.location.href) : undefined),
    () => undefined,
  );
