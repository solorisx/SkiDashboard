# ADR-0011: Correction log for parser analysis

- **Status:** Proposed
- **Date:** 2026-12-22
- **Milestone:** 2.0 · Business
- **Issues:** slopelog-planning #238 (spec, privacy details), #250 (clear the flag after a forced reprocess)

## Context

Users fix the parser's output by hand: they delete a lift or piste ride, add a lift ride, or edit one (other lift, time, lap, up or down). Today the only trace is `Activity.manually_modified`, a single boolean. What was changed, and on which parser output, is lost. So the corrections can't be used to find parser bugs, which is what they mostly point at.

A re-parse deletes all laps and their rides, so lap and ride ids don't survive it. Hand-edited days are skipped by automatic reprocessing (owner decision on #238, option C). After #250, the user's own forced reprocess clears the flag, and the corrections are gone with the old laps.

Owner decision (2026-12-22, #238): record corrections **for analysis only** and **never re-apply them**. Corrections often exist because of a parser bug. Once the bug is fixed, re-applying the correction would duplicate what the parser now finds.

## Options

### A: `RideCorrection` table, append-only
One row per correction, written by the ride-edit code in the same transaction as the edit. Can be queried across users and days, and the history survives a re-parse and a cleared flag. Costs one new table and an additive migration, plus a few lines at each write path.

### B: JSON list on `Activity`
No new table. But every edit rewrites a field on the activity row, so two concurrent edits can lose an entry. It is hard to query across activities, and the activity row grows with every edit.

### C: structured log lines only
No schema. But log retention at the host is short and outside our control. Log lines can't be deleted with an activity or user, can't go into the data export, and are awkward to analyse.

### D: correction table that is re-applied after a re-parse (former #238 option A)
Rejected by the owner: it duplicates rides once the parser is fixed, and matching old corrections to new laps by time is fragile.

## Decision

**A**, analysis only.

**What is stored.** `RideCorrection(activity FK cascade, kind, ride_id, before JSON null, after JSON null, activity_version, parsed_on null, created_at)`.
- `kind`: `lift_add`, `lift_delete`, `lift_edit` or `piste_delete`. These are the write paths that exist today. A new write path (for example adding a piste ride) adds its own kind.
- `ride_id`: the id of the ride at the time, as a plain integer and not a foreign key, because the ride is deleted by the next re-parse.
- `before` / `after`: a small fixed snapshot of the ride: `aerialway` or `piste` id, timestamp, `uphill` (lift only), `lap_index`. `before` is null for an add and `after` is null for a delete.
- `activity_version` and `parsed_on` copy `Activity.version` and `Activity.processed_on` when the correction is made. Together they say which parse was corrected. A correction whose `activity_version` is lower than the activity's current version was made on an older parse.
- No GPS points, track, Strava payload, name or email. The rows refer to infrastructure ids and to the user's own activity.

**Never re-applied.** No code reads the table during parsing. `manually_modified` stays the flag that drives skipping (#238 option C). Clearing it after a forced reprocess (#250) leaves the rows in place, so the history is kept.

**Where it is written.** At each place that sets `manually_modified` from a user edit, in one transaction with the ride change and the flag. A failed edit records nothing.

**Analysis.** By default, a staff-only CSV download with ids only (no user name or email). A dashboard can follow later if it is needed.

**Privacy.** The rows are personal data about the user's own activity:
- Retention: kept as long as the activity exists.
- Deletion: deleted with the activity (cascade), and so also when the user deletes their account or uses the staff "reset all".
- Export: included in the user's data export, per activity.
- Access: staff only, and only through the CSV.

Details: planning #238.

## Consequences

- Schema: one new table and an additive, reversible migration in `activities`, with no data migration and no backfill (Opus review). `Activity`, `Lap` and the ride tables are unchanged.
- The ride-edit endpoints each gain one write and a transaction around the edit.
- Corrections made before this ships are not recorded. Only the flag tells that those days were edited.
- Volume is small: one row of a few hundred bytes per user edit.
- Follow-up: #238 becomes agent-ready once this ADR is Accepted.

## Open questions

- Should a forced reprocess also add a row (for example `reprocess`), so the analysis can see that the corrections were replaced? Not needed now: `activity_version` already shows it.
- Should rows outlive a deleted activity in anonymised form, without the activity link, to keep the parser statistics? Not for now. Deletion is the simpler privacy promise.
- `parsed_on` gives only the time of the parse, not the code version. Add a parser version to `Activity` if the time turns out not to be precise enough.
