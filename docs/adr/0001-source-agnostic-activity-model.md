# ADR-0001: Source-agnostic activity model

- **Status:** Proposed
- **Date:** 2026-12-21
- **Milestone:** 2.0 · P2 Source-agnostic model
- **Issues:** slopelog-planning #34, #35, #36, #38, #109

## Context

Strava is built into the core: `Activity.strava_id` (`null=True, unique=True`, `activities/models.py:43`), `strava_description_updated`, the polylines; the parser entry `sync_strava_activity` / `_process_strava_activity` reads stravalib objects and keys `update_or_create` on `strava_id` (`activities/activity_parser.py:1031-1151`); reprocessing needs a `strava_id` (`activities/views/sync.py:174`, `activities/tasks.py:305`).

2.0 adds file upload (GPX, later FIT), Polar and live tracking (a track that **still grows**). The owner set the P2 minimum on #81: #35 (`Track` + adapter protocol) → #36 (`ActivitySource`) → #38/#109 (GPX upload), so people without Strava can onboard. The Strava port (#37), Polar (#39) and the parser split (#60) wait until after the beta. Strava's API terms limit how its data may be kept.

## Options

- **A: nullable per-source IDs on `Activity`** (`polar_id`, `file_hash`, …). Cheapest; every source touches the core model and the parser stays Strava-shaped.
- **B: `ActivitySource` table + adapters producing a canonical `Track`.** One more table and migration; sources become additive.
- **C: event-sourced raw points.** Most flexible for live, far too much change for a solo project.

## Decision

**B**, cut to the P2 minimum. Each point below is a recommendation the owner confirms or changes.

**1. `ActivitySource` shape and migration (expand/contract, ADR-0005).**
`ActivitySource(activity FK cascade, user FK cascade, provider ["strava", "file"], external_id str ≤64, imported_on, last_synced_on null)`, `unique(user, provider, external_id)`. `user` is stored (denormalised) because dedup is per user and a constraint can't span the FK. FK, not one-to-one, so a second source per activity needs no schema change later; P2 only ever creates one.
- Expand (#36): create the table, backfill one `strava` row per activity with a `strava_id` (reversible: delete the rows), and dual-write it in the Strava import. All readers keep using `strava_id`.
- Contract (after #37, its own ADR-checked PR): move readers to `ActivitySource`, then drop `strava_id`, `strava_description_updated` and the unused `file_id`.
- Rejected: a one-to-one source (blocks multi-source); keying files by a global hash (two users may upload the same file).

**2. Uploaded raw files: keep, in Postgres.**
Store the uploaded bytes gzip-compressed in a separate table, one-to-one with the `file` source (so source queries never load blobs), created by #109. Kept as long as the activity exists; deleting the activity or the account cascades. Reason: uploads must be reprocessable after OSM or parser changes, and there is no other copy we can re-fetch.
- Rejected: discard after parsing (uploads frozen forever); object storage (new infrastructure and a second deletion path; revisit if total size passes ~5 GB).
- Strava payloads are **not** stored: they are re-fetched on reprocess, as today.

**3. Dedup.**
- Same file again: `(user, "file", sha256)` exists → the upload is skipped and the user is linked to the existing activity.
- Overlap across providers: **first import wins.** An import whose time span overlaps an existing activity of the same user by ≥50 % of the shorter one is skipped and reported: on upload as a message linking the existing activity, in Strava sync as a log line. Users who prefer the other copy delete the existing activity and import again.
- Rejected for now: auto-merge (needs the multi-source parser from #37/#60); asking the user (a review UI the beta doesn't need).

**4. Parser entry without `strava_id`.**
Add a second entry, `process_track(user, track, source, activity=None)`, next to the unchanged Strava one: summary fields from the `Track`, `track_to_streams()` (#35), laps from `split_activity` (`activity_parser.py:834`) instead of Strava laps, then the shared lift, piste and finalize steps (`:1731`). It creates the `Activity` and its `ActivitySource` in one transaction; with `activity` it reprocesses that one in place. Strava write-back in `_finalize_activity_processing` runs only for `strava` sources. Reprocess dispatches on the source provider: `file` re-parses the stored file. #37 later moves Strava onto the same entry.
- Rejected: porting Strava first (#37, deferred by the owner); faking stravalib objects from a `Track` (hides the coupling).

**Upload security** (validation, limits, rate limit, ownership): see planning #38 and #109.

## Consequences

- Schema: #36 adds one table and a data migration (Opus review); #109 adds the raw-file table. No change to `Activity` in P2.
- Strava activities keep working unchanged; the reprocess view must stop rejecting activities without `strava_id` once #109 ships.
- Raw files add roughly 0.1–1 MB per upload to the database; watch it in backups.
- Polar (#39) is one more provider value and adapter. Live tracking (ADR-0002) feeds a growing `Track` to `process_track` for re-parses of partial tracks; its source row exists from the first batch.
- Deferred to P3: whether `Record` stays per-point rows.
- Follow-ups: #36 and #109 specs; the contract migration after #37.

## Open questions

None for the P2 minimum, once the owner confirms 1–4.
