# ADR-0001: Source-agnostic activity model

- **Status:** Proposed (draft. The architect finalizes it in the P2 spec issue)
- **Date:** 2026-12-19
- **Milestone:** 2.0 · P2 Source-agnostic model

## Context

Strava is built into the core of the code today:

- `Activity.strava_id` (unique), `strava_description_updated`, `summary_polyline` / `polyline` are fields on the main model.
- `activity_parser.py`, `batch.py`, `tasks.py`, `views/api.py` and `core/views.py` import Strava code directly.
- The parser consumes Strava streams, not a neutral track format.

2.0 needs more sources: file upload (GPX/FIT), Polar AccessLink, and live tracking, which delivers a track that is **still growing**. Strava's API terms also restrict how Strava data may be shown and kept, which is one more reason to keep "where it came from" apart from "what we computed".

## Options

### A: Keep `Activity`, add nullable per-source IDs
Add `polar_id`, `file_hash`, … next to `strava_id`.
Cheapest, but every new source touches the core model, and the parser stays coupled to Strava.

### B: `ActivitySource` table + adapter interface (preferred)
- New `ActivitySource(activity FK, provider, external_id, raw_payload_ref, imported_on, last_synced_on)` with `unique(provider, external_id)`. An activity can have several sources, for example the same day on both Strava and Polar.
- A canonical in-memory `Track` (timestamps, lat/lon, altitude, speed, HR, optional device metadata) is the **only** input the parser accepts.
- An adapter protocol per provider: `fetch(external_id) -> Track`, `list_since(user, ts)`, `on_webhook(payload)`, `on_delete(external_id)`, plus optional write-back (Strava descriptions).
- Provider-specific state (tokens, write permission, description sync) moves to provider tables or `ActivitySource`.

### C: Event-sourced raw points
Store raw point batches and derive everything else. The most flexible option for live tracking, but too much change for a solo project.

## Tentative decision

**B.** Live tracking becomes one more adapter, whose `Track` grows over time (ADR-0002 covers how).

## Consequences

- Data migration: one `ActivitySource(provider="strava")` per existing activity, then drop `strava_id` from `Activity` once nothing reads it.
- Parser refactor: the entry point takes a `Track`. Existing parser tests become the regression suite.
- Deduplication rule needed for the same activity from two providers (time overlap + start point within X m?).
- `Record` storage cost grows with more sources. That's an input for P3.

## Open questions (resolve before Accepted)

- Keep raw provider payloads? Where (DB, object storage, nowhere), and for how long, given the Strava terms?
- Deduplication: auto-merge or ask the user?
- Does `Record` stay per-point rows, or become a compressed per-lap array/geometry with M values? Decide here or defer to P3.
- Order of adapters after Strava: file upload first (no OAuth, easiest to test), then Polar?
