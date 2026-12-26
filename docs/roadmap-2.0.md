# Slopelog 2.0 Roadmap

Slopelog 2.0 is a set of phases. Each phase is a GitHub **milestone** and each piece of work is an **issue**, both in the private planning repo `solorisx/slopelog-planning` (see "Public and private" in `docs/agents.md`). Issues are written as specs that an agent can carry out without extra context (see `docs/agents.md`).

## Goals

| Goal | What "done" means |
|------|-------------------|
| Source-agnostic model | Activities come in through adapters (Strava, file upload, Polar, live) into one canonical schema. Nothing downstream imports Strava code. |
| Live tracking | A phone can stream points during a ski day. The parser handles partial tracks and a live map shows lifts and runs as they happen. |
| Efficiency | Measured gains in parse time, page load and worker memory against a recorded baseline. The app runs comfortably on self-hosted hardware. |
| UI overhaul | One consistent design system (`static/css/design-tokens.css`), mobile-first, applied to all main pages. |

## Phases and order

Context: there are no users yet and it is ski season. Value for the owner and for the beta comes before hardening for scale, and anything to be tested on the slopes must work by mid-February. Issue numbers (`#N`) refer to the planning repo.

Phases (milestones):

1. **2.0 · P1 Hardening**: security and privacy fixes, secret scanning, CI enforced on `main`.
2. **2.0 · P2 Source-agnostic model**: ADR-0001, canonical schema, adapters, file upload, data migration.
3. **2.0 · P3 Efficiency**: baseline, simplified geometries, query audit, Celery task granularity.
4. **2.0 · P4 Live tracking**: ADR-0002, ingest API, incremental parser, live map.
5. **2.0 · P5 UI overhaul**: ADR-0003 (design direction), component inventory, page-by-page redesign.

Work order (phase numbers are names, not the order):

1. **P1 keep list**: #16, #75, #67, #105, #76, #61, then #32 and #29 (#71 is done).
2. **P2 minimum + PWA**: #35 → #36 → #38, plus #91 (PWA). #37 (Strava port), #39 (Polar) and #60 (parser split) wait until after the beta (`hold`).
3. **P4 "live lite"** (target mid-February): #44 (ADR-0002) evaluates only a thin native wrapper (Capacitor + background location) that sends points to #45, plus a server re-parse of the partial track every 2–5 min with the existing lift detection, shown on a basic #47 page ("lifts today"). #46 (incremental parser) is deferred. An Apple developer account costs money, so it is a separate tier 2 decision.
4. **P5 redesign**: #48 → #49 → #50, then #85, #87, #88. #91 and P5 come before full P4.
5. **Deferred hardening before the beta (#95)**: #15, #78, #103, #64, #104, #10, #53 and all of P3 except #63. These are labelled `hold` until then.

## Rules

- **ADR before code** for anything that changes the schema, a public API or the infrastructure. ADRs live in `docs/adr/`.
- **One issue → one branch → one PR.** Small enough for one agent session.
- `main` must stay promotable: any commit on it may be fast-forwarded to `production`. Large changes go in behind a setting flag that is off until they're finished, and migrations are expand/contract (ADR-0005). `production` changes only by a release that the owner approves (ADR-0018).
- Every PR states which issue it closes (`Closes solorisx/slopelog-planning#N`) and passes CI.
