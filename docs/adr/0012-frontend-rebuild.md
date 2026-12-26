# ADR-0012: Rebuild the logged-in app as a typed client on a JSON API

- **Status:** Accepted
- **Date:** 2026-12-22
- **Milestone:** 2.0 (front end)
- **Issues:** solorisx/slopelog-planning#254 (decision), #258–#261, #268, #277
- **Supersedes:** [ADR-0003](0003-ui-design-direction.md) once Accepted

## Context

ADR-0003 kept Bootstrap and server-rendered templates, with no build step, to avoid a second toolchain. The app now needs new navigation, interactive maps on most screens and data that opens offline. Page scripts are untyped, JSON views ad hoc.

## Options

- **A: Stay with ADR-0003.** Cheapest, lowest risk. Scripts stay untyped, pages checked by eye.
- **B: Server-rendered rebuild:** new templates, htmx, a map script. Maps, editors and offline use stay hand-written.
- **C: Typed client on an API (chosen).** Contract checks from API to screen, a persistent map, offline data. Costs an API and a build.
- **D: Node-rendered framework before Django.** Rejected: second production service.

| Choice | Chosen | Alternative |
|---|---|---|
| Framework | React, with Vite (proposed): largest ecosystem | Angular: more built in |
| API | django-ninja: typed, schema built in | Django REST Framework: more code, schema add-on |
| Styling | Utility classes generated from `--sl-*`, with Tailwind (proposed) | CSS modules: more CSS to review |
| Maps | MapLibre GL (proposed): fast with many lines; large, loaded only with a map | Leaflet: small, slower |

## Decision

**C** (owner, 2026-12-22, #254).

1. **Scope.** The client replaces the logged-in screens.
   - **Stays in Django:** public, legal, error and sign-in pages, OAuth, webhooks, emails, staff pages and the admin.
   - **Dropped at cut-over (#277), not ported:** the insights and statistics pages, including speed and heart rate.
2. **Delivery.** The client is served at `/app/` only when the setting `NEW_CLIENT_ENABLED` is on (default off) and the user is on an allow-list setting; others are led to the old page of the same thing. Anonymous users go to sign-in. For the listed users the old pages lead to the client, so the same setting switches over and back (solorisx/slopelog-planning#425). The old app stays the default until cut-over, so `main` stays promotable (ADR-0005). Its screens get fixes only; the live page (#47) is built on the client after cut-over.
3. **API.** `/api/v1/`, same origin, session cookie plus CSRF. No access tokens in the browser; live ingest keeps its device tokens (ADR-0002).
   - One shared base scopes every query, and every id in a request body, to the signed-in user. No endpoint registers without it, and each has a cross-user test. Shared map data is the one declared exception.
   - The generated schema is committed; the client's types are generated from it.
   - Until cut-over the API uses the same flag and allow-list as `/app/`, through one shared check from #258: otherwise 404, or 401 for anonymous requests with the flag on. Plan limits, when switched on, apply as in the old app.
   - New endpoints within these rules need no further ADR. v1 may change until cut-over; then breaking changes are expand/contract.
   - Data stored on the device is per user and cleared on sign-out.
4. **Build.** Node runs only in CI and a Docker build stage; the runtime image is Python only. WhiteNoise serves the hashed files; #259 sets their long cache headers (today's static storage has no manifest). There is one build per language, English as before and each other one in a folder of its own; a person loads and stores only theirs, and the bundle-size budget holds for each (solorisx/slopelog-planning#608).
5. **Checks.** All report on every PR and every push to `main`. The owner makes them required on `main` and `production` (ADR-0005, ADR-0006).

| Check | Added by | Required from |
|---|---|---|
| Schema drift | #258 | Merge (part of `Tests`) |
| Lockfile audit | #259 | Merge (part of `Dependency audit`) |
| Type check, lint, unit tests, build, bundle-size budget | #259 | Merge, before the first screen |
| End-to-end with screenshots, accessibility | #260 | 10 runs in a row on `main` with no flaky failure (manual runs count), by the gate |

Changed screenshots are listed for review and don't fail the check.

6. **Walking-skeleton gate.** The first screen is the Day page (#268). Within two weeks of acceptance it must work on the owner's phone behind the flag with all checks above required and stable. If either is missed, the default is the fallback. No other screen starts before the owner decides to continue.
   - **Fallback: option B**, recorded in a new ADR. One PR removes `web/`, the `/app/` route, the Node build stage, the client-only checks and unused endpoints. The API base, map data and seeded account stay.
7. **From ADR-0003.**
   - **Carries over:** `design-tokens.css` as the single source of colour and spacing, with its contrast test; dark mode through tokens; WCAG 2.2 AA; mobile-first from 360 px, bottom tab bar, 44 px targets, reduced motion, safe areas; small PRs.
   - **Ends:** Bootstrap, jQuery, Select2, Chart.js, htmx, "no build step", "no SPA" and page-by-page restyling. Old templates follow ADR-0003 until deleted.
8. **Tiers for packages.**
   - Tier 2: a new package that ships to users or runs in the build, a major upgrade, a new build step, or a looser check or budget.
   - Tier 1: a new package used only by tests or checks.
   - Tier 0: minor and patch updates.
   - `web/package.json` and the lockfile are not owned paths, like `requirements.txt`. Build and check configuration is owned; #259 adds it to `CODEOWNERS`. CI calls the tools directly, not through package scripts. Installs use the lockfile, with lifecycle scripts disabled.
9. **Old front-end work** (#111, #112 and similar). This stops for old app pages. The client bundles its assets; public and sign-in pages are restyled from the same tokens and self-host theirs by cut-over.

## Consequences

- No schema or data migration. Every API endpoint is at least tier 1.
- Harder: two toolchains, two front ends until cut-over.
- Follow-ups: re-scope #47, #111, #112, #140, #141; npm in Dependabot.

## Open questions

- Trips: a simple list in the client, or dropped? Decided on #277; default: list.
- Vite, Tailwind, MapLibre? Recommended: yes.
- Are the tiers and ownership rules in 8 right? Recommended: yes.
