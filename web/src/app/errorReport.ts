/** Sends errors of this client to the server, which mails them. Nothing of an error but its name and place leaves. */
import type { RootOptions } from "react-dom/client";
import { matchRoutes } from "react-router";

import { ApiError, csrfToken } from "../api/client";
import type { components } from "../generated/api";
import { routes } from "./routes";

type Report = components["schemas"]["ClientErrorIn"];

const NAMES = new Set([
  "AggregateError",
  "Error",
  "EvalError",
  "RangeError",
  "ReferenceError",
  "SyntaxError",
  "TypeError",
  "URIError",
]);
// What the browsers say when a request or an import() fails: offline, or an old page after a deploy
const UNREACHABLE =
  /^(failed to fetch|networkerror when|load failed|cancelled$|the network connection was lost|the internet connection appears|error loading dynamically imported module|importing a module script failed|unable to preload css)/i;
// A frame of a stack: "    at name (url:line:column)" in Chrome, "name@url:line:column" in Firefox and Safari
const FRAME = /^(?:\s+at (?:async )?(?:.*\()?|[^@\n]*@)(\S+):(\d+):(\d+)\)?$/;
/** A script below the asset folder or that of a language in it, also in `online/`: the names the API takes (api/client_errors.py). */
const ASSET = /^(?:(?:de|fr)\/)?(?:online\/)?[A-Za-z0-9_.-]+\.m?js$/;
const PER_PAGE = 2;
// The paths of routes.tsx that the API knows; a new route goes into api/client_errors.py too
const PATTERNS: Record<string, Report["route"]> = {
  "days/:id": "/days/:id",
  "days/:id/fix": "/days/:id/fix",
  "days/:id/pistes": "/days/:id/pistes",
  season: "/season",
  areas: "/areas",
  "areas/badges": "/areas/badges",
  "areas/most-ridden": "/areas/most-ridden",
  "areas/:id": "/areas/:id",
  "areas/:id/days": "/areas/:id/days",
  "areas/:id/lifts/:line": "/areas/:id/lifts/:line",
  "areas/:id/pistes/:line": "/areas/:id/pistes/:line",
  next: "/next",
  passes: "/passes",
  "passes/without": "/passes/without",
  "passes/compare": "/passes/compare",
  "passes/next": "/passes/next",
  "passes/new": "/passes/new",
  "passes/:id": "/passes/:id",
  "passes/:id/edit": "/passes/:id/edit",
  trips: "/trips",
  "trips/:id": "/trips/:id",
  import: "/import",
  more: "/more",
  feedback: "/feedback",
  settings: "/settings",
  "settings/deleted-days": "/settings/deleted-days",
  "settings/strava": "/settings/strava",
  "settings/polar": "/settings/polar",
};

const sent = new Set<string>();
let policySent = false;

/** The name of a built script of this site; none for extensions and other hosts. */
function assetOf(url: string | undefined): string | undefined {
  const assets = `${window.location.origin}/static/app/assets/`;
  const name = url?.startsWith(assets) ? url.slice(assets.length) : "";
  return ASSET.test(name) ? name : undefined;
}

/** The first frame in a built script. */
function position(stack: string): Pick<Report, "asset" | "line" | "column"> | undefined {
  for (const text of stack.split("\n")) {
    const [, url, line, column] = FRAME.exec(text) ?? [];
    const asset = assetOf(url);
    if (asset) return { asset, line: Number(line), column: Number(column) };
  }
  return undefined;
}

function route(): Report["route"] {
  const match = matchRoutes(routes, window.location, "/app")?.at(-1)?.route;
  if (match?.index) return "/";
  return PATTERNS[match?.path ?? ""] ?? "*";
}

export function reportError(error: unknown): void {
  try {
    if (!(error instanceof Error) || error instanceof ApiError || error.name === "AbortError") return;
    if (UNREACHABLE.test(error.message)) return;
    const place = position(error.stack ?? "");
    if (!place) return;
    const key = `${place.asset}:${place.line}:${place.column}`;
    if (sent.has(key) || sent.size >= PER_PAGE) return;
    sent.add(key);
    const name = (NAMES.has(error.name) ? error.name : "Other") as Report["name"];
    send({ name, route: route(), ...place });
  } catch {
    // Reporting must never be an error of its own
  }
}

function send(report: Report): void {
  // Not `api`: that one goes to sign-in on a 401 and throws
  fetch("/api/v1/client-errors", {
    method: "POST",
    keepalive: true,
    credentials: "same-origin",
    headers: { "Content-Type": "application/json", "X-CSRFToken": csrfToken() },
    body: JSON.stringify(report),
  }).catch(() => {});
}

/**
 * Something the page's policy (core/csp.py) refused, or would refuse, for a script of this build. One a page load, not
 * counted as an error: many tiles fail at one place. Of the event only the place is read, never what was refused.
 */
function reportViolation({ sourceFile, lineNumber, columnNumber }: SecurityPolicyViolationEvent): void {
  try {
    const asset = assetOf(sourceFile);
    if (policySent || !asset) return;
    policySent = true;
    // The API takes no 0
    send({ name: "Other", route: route(), asset, line: lineNumber || 1, column: columnNumber || 1 });
  } catch {
    // As above
  }
}

/** Starts reporting, in a production build; the options for `createRoot`. */
export function errorReporting(): RootOptions {
  if (!import.meta.env.PROD) return {};
  window.addEventListener("error", (event) => reportError(event.error));
  window.addEventListener("unhandledrejection", (event) => reportError(event.reason));
  window.addEventListener("securitypolicyviolation", reportViolation);
  return {
    // Render errors, which the router catches. Uncaught ones reach `window` by themselves.
    onCaughtError(error) {
      console.error(error);
      reportError(error);
    },
  };
}
