# ADR-0012: Rebuild the logged-in app as a typed client on a JSON API

- **Status:** Proposed
- **Date:** 2026-12-22
- **Milestone:** 2.0 (front end)
- **Issues:** solorisx/slopelog-planning#254 (decision), #258–#261, #268, #277
- **Supersedes:** [ADR-0003](0003-ui-design-direction.md) once Accepted

## Context

ADR-0003 kept Bootstrap and server-rendered templates, with no build step, to avoid a second toolchain. The app now needs new navigation, interactive maps on most screens and data that opens offline. Page scripts are untyped and the JSON views are ad hoc. Agents now write most of the code, so review time is the limit, and automated checks save more of it.

## Options

- **A: Stay with ADR-0003.** Cheapest, lowest risk. Scripts stay untyped; pages are checked by eye.
- **B: Server-rendered rebuild:** new templates, htmx, one script for the map. Maps, editors and offline use stay hand-written, with no contract to the server.
- **C: Typed client on an API (chosen).** Contract checks from API to screen, a map that persists between screens, offline data. Costs an API and a build toolchain.
- **D: Node-rendered framework before Django.** Rejected: a second production service.

| Choice | Chosen | Alternative |
|---|---|---|
| Framework | React with Vite: largest ecosystem | Angular: more built in, heavier |
| API | django-ninja: typed, schema built in | Django REST Framework: more code, schema from an add-on |
| Styling | Tailwind utilities generated from `--sl-*`; no default palette | CSS modules: no generator, more CSS to review |
| Maps | MapLibre GL: restyles many lines fast; large, so loaded only with a map | Leaflet: small, slower with many lines |

## Decision

**C** (owner decision, 2026-12-22, on #254).

1. **Scope.** The client replaces the logged-in screens.
   - **Stays in Django:** public, legal, error and sign-in pages, OAuth, webhooks, emails, staff pages and the admin. Public and sign-in pages are restyled from the same tokens.
   - **Dropped at cut-over (#277), not ported:** the insights and statistics pages, including speed and heart rate.
2. **Delivery.** The client is served at `/app/`, only when the setting `NEW_CLIENT_ENABLED` is on (default off) and the user is on an allow-list setting; other users get a 404, and with the flag on anonymous users go to sign-in. The old app stays the default until cut-over, so `main` stays promotable (ADR-0005). Its screens get fixes only.
3. **API.** `/api/v1/`, same origin, session cookie plus CSRF. No access tokens in the browser; live ingest keeps its device tokens (ADR-0002).
   - One shared base scopes every query to the signed-in user; an endpoint can't be registered without it, and each has a cross-user test. Shared map data is the one declared exception.
   - The generated schema is committed; the client's types are generated from it.
   - The API is not behind the flag, so each endpoint is finished when it merges. New endpoints within these rules need no further ADR. v1 may change with the client until cut-over; then breaking changes are expand/contract.
4. **Build.** Node runs only in CI and a Docker build stage. The runtime image is Python only; WhiteNoise serves the hashed files.
5. **Checks.** Each becomes required when the PR that adds it is merged, unless noted. Required checks report on every PR.

| Check | Added by | Required |
|---|---|---|
| Schema drift | #258 | On merge (part of `Tests`) |
| Type check, lint, unit tests, build, bundle-size budget | #259 | On merge, before the first screen |
| End-to-end with screenshots, accessibility | #260 | After 10 runs in a row without a flaky failure, by the gate |

A changed screenshot is listed for review; it doesn't fail the check.

6. **Walking-skeleton gate.** The first screen is the Day page (#268). Within two weeks of this ADR being Accepted it must work on the owner's phone behind the flag, with all checks above required and stable. No other screen starts before the owner decides to continue.
   - **Fallback: option B**, recorded in a new ADR. One PR removes `web/`, the `/app/` route, the Node build stage, the client-only checks and unused endpoints. The API base, map data and seeded account stay. The old app is still the default, so users see no change.
7. **From ADR-0003.**
   - **Carries over:** `design-tokens.css` as the single source of colour and spacing, with its contrast test; dark mode through tokens; WCAG 2.2 AA; mobile-first from 360 px, bottom tab bar, 44 px targets, reduced motion, safe areas; small PRs.
   - **Ends:** Bootstrap, jQuery, Select2, Chart.js, htmx, "no build step", "no SPA" and page-by-page restyling. Old templates follow ADR-0003 until deleted.
8. **Tiers for packages.**
   - Tier 2: a new package that ships to users or runs in the build, a major upgrade, a new build step, or a looser check or budget.
   - Tier 1: a new package used only by tests or checks.
   - Tier 0: minor and patch updates.
   - `web/package.json` and the lockfile are not owned paths, like `requirements.txt`. The build, type-check, lint and budget configuration is owned, like `pyproject.toml`; CI calls the tools directly, not through package scripts, and audits the lockfile.
9. **Old front-end work** (#111, #112 and similar). This stops for old app pages. The client bundles its fonts, icons and libraries; those that public and sign-in pages still use are self-hosted by cut-over.

## Consequences

- No schema or data migration. Every API endpoint is at least tier 1.
- Easier: contract breaks fail in CI; screens are reviewed from screenshots.
- Harder: two toolchains, two front ends until cut-over; the client needs JavaScript.
- Map tile URL and attribution still come from server settings.
- Follow-ups: re-scope #47, #111, #112, #140, #141; npm in Dependabot.

## Open questions

- Trips: a simple list in the client, or dropped? Decided on #277; default: the list.
- Are the ownership rules in 8 right? Recommended: yes, so minor updates don't need the owner.
