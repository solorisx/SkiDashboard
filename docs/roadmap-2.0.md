# Slopelog 2.0 Roadmap

Slopelog 2.0 is a set of phases. Each phase is a GitHub **milestone** and each piece of work is an **issue**, both in the private planning repo `solorisx/slopelog-planning` (see "Public and private" in `docs/agents.md`). Issues are written as specs that an agent can carry out without extra context (see `docs/agents.md`).

## Goals

| Goal | What "done" means |
|------|-------------------|
| Source-agnostic model | Activities come in through adapters (Strava, file upload, Polar, live) into one canonical schema. Nothing downstream imports Strava code. |
| Live tracking | A phone can stream points during a ski day. The parser handles partial tracks and a live map shows lifts and runs as they happen. |
| Efficiency | Measured gains in parse time, page load and worker memory against a recorded baseline. The app runs comfortably on self-hosted hardware. |
| UI overhaul | One consistent design system (`static/css/design-tokens.css`), mobile-first, applied to all main pages. |

## Phases (in order)

Each phase depends on the one before. Phase 5 can start once the API contracts from phase 2 are stable.

1. **2.0 · P1 Hardening**: close the open security and privacy issues, add secret scanning and enforce CI on `main`. Nothing new gets built on an unsafe base.
2. **2.0 · P2 Source-agnostic model**: ADR-0001, canonical schema, adapter interface, port Strava, add file upload and Polar, migrate existing data.
3. **2.0 · P3 Efficiency**: baseline first, then simplified geometries, query audit and Celery task granularity. It comes right after P2 because the data is being reshaped anyway.
4. **2.0 · P4 Live tracking**: ADR-0002 (protocol, websockets vs polling, hosting limits), ingest API, incremental parser, live map.
5. **2.0 · P5 UI overhaul**: ADR-0003 (design direction), component inventory, then page-by-page redesign.

## Rules

- **ADR before code** for anything that changes the schema, a public API or the infrastructure. ADRs live in `docs/adr/`.
- **One issue → one branch → one PR.** Small enough for one agent session.
- `main` must stay promotable: any commit on it may be fast-forwarded to `production`. Large changes go in behind a setting flag that is off until they're finished, and migrations are expand/contract (ADR-0005). `production` changes only when the owner fast-forwards it.
- Every PR states which issue it closes (`Closes solorisx/slopelog-planning#N`) and passes CI.
