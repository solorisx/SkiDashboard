# ADR-0001: Source-agnostic activity model

- **Status:** Accepted
- **Date:** 2026-12-21
- **Milestone:** 2.0 · P2 Source-agnostic model
- **Issues:** slopelog-planning #34, #35, #36, #38, #109

## Context

Strava is built into the core: `Activity.strava_id` (`null=True, unique=True`, `activities/models.py:43`), `strava_description_updated`, the polylines; the parser entry `sync_strava_activity` / `_process_strava_activity` reads stravalib objects and keys `update_or_create` on `strava_id` (`activities/activity_parser.py:1031-1151`); reprocessing needs a `strava_id` (`activities/views/sync.py:174`, `activities/tasks.py:305`).

2.0 adds file upload (GPX, later FIT), Polar and live tracking (a track that **still grows**). The owner set the P2 minimum on #81: #35 (`Track`) → #36 (`ActivitySource`) → #38/#109 (GPX upload), for onboarding without Strava. #37 (Strava port), #39 (Polar) and #60 (parser split) wait until after the beta. Strava's API terms limit how its data may be kept.

## Options

- **A: nullable per-source IDs on `Activity`.** Cheapest; every source touches the core model.
- **B: `ActivitySource` table + adapters producing a canonical `Track`.** One table and migration; sources become additive.
- **C: event-sourced raw points.** Too much change for a solo project.

## Decision

**B**, cut to the P2 minimum. Each point is a recommendation the owner confirms or changes.

**1. `ActivitySource` and migration (expand/contract, ADR-0005).**
`ActivitySource(activity FK cascade, user FK cascade, provider ["strava", "file"], external_id str ≤64, canonical bool, imported_on, last_synced_on null)`, `unique(user, provider, external_id)`, at most one `canonical` per activity. `user` is stored because dedup is per user; it is always copied from `activity.user` in the one function that creates sources. FK, not one-to-one, so an activity can carry several sources (§3).
- Expand (#36): create the table, backfill one canonical `strava` row per activity with a `strava_id` (reversible), dual-write in the Strava import. Readers keep using `strava_id`.
- Contract (after #37): first an idempotent re-backfill (old instances may create activities between migration and dual-write), then move readers, then drop `strava_id`, `strava_description_updated` and the unused `file_id`.
- Rejected: one-to-one (blocks multi-source); a global file hash (two users may upload the same file).

**2. Uploaded raw files: keep, in Postgres.**
Bytes gzip-compressed in a separate table, one-to-one with the `file` source (source queries never load blobs), created by #109. Kept while the activity exists; deleting the activity or account cascades (copies remain in DB backups for their retention window). Uploads have a rate limit (#109). (2026-12-26: the per-user storage cap that stood here was dropped by the owner's decision.) Uploads must stay reprocessable after OSM or parser changes, and there is no copy to re-fetch.
- Rejected: discard after parsing (uploads frozen forever); object storage (new infrastructure; revisit past ~5 GB).
- Strava payloads are **not** stored; they are re-fetched on reprocess, as today.

**3. Dedup and multiple sources.**
- Same file again: `(user, "file", sha256)` exists → skipped, the user is linked to the existing activity.
- Overlap: spans are `[start_time, start_time + total_elapsed_time]` in UTC. An import overlaps an existing activity of the same user when the intersection with **one** of them is ≥50 % of the shorter span; zero-length spans never match.
- An overlapping import from another provider **attaches** as a second `ActivitySource` to that activity instead of creating a new one: logged, shown on the activity, never silently retried.
- Canonical track: a finished source beats a live one; otherwise the existing canonical source stays. Only a change of canonical source re-parses the activity.
- Rejected: skip (a first partial live import would block the day's Strava copy for good); merging tracks (needs #37/#60); asking the user (a review UI the beta doesn't need).

**4. Parser entry without `strava_id`.**
A second entry, `process_track(user, track, source, activity=None, final=True)`, beside the unchanged Strava one: summary fields from the `Track`, `track_to_streams()` (#35), laps from `split_activity` (`:834`) instead of Strava laps, lift detection (`_process_lift_rides`, `:1216`), then `_finalize_activity_processing` (`:1731`). It creates the `Activity` and its source in one transaction. With `activity` it reprocesses in place like the Strava path (delete laps, `version += 1`) and skips activities with `manually_modified` unless the user asked for that one. Strava write-back runs only for canonical `strava` sources. Reprocess dispatches on the canonical source: `file` re-parses the stored file.
- `final=False` (live partial re-parse, chosen by the adapter): no summary email, badges, trip re-clustering or write-back. They run once, on the first final run; the email is keyed to that, not to row creation. Uploads are always final.
- Rejected: porting Strava first (#37, deferred); faking stravalib objects (hides the coupling).

**Upload security** (validation, limits, rate limit, ownership): planning #38 and #109.

## Consequences

- Schema: #36 adds one table and a data migration (Opus review); #109 adds the raw-file table. `Activity` unchanged in P2.
- Strava activities keep working; the reprocess view must stop requiring `strava_id` once #109 ships.
- Raw files add roughly 0.1–1 MB per upload to the database and its backups.
- Polar (#39) is one more provider. Live (ADR-0002) feeds a growing `Track` to `process_track(final=False)`; the later Strava copy attaches and becomes canonical.
- Deferred to P3: whether `Record` stays per-point rows.
- Follow-ups: #36 and #109 specs; the contract migration after #37.

## Open questions

None for the P2 minimum, once the owner confirms 1–4.
