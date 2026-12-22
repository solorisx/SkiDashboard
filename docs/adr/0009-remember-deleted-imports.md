# ADR-0009: Remember deleted imports

- **Status:** Accepted
- **Date:** 2026-12-22
- **Milestone:** 2.0 · P2 Source-agnostic model
- **Issues:** slopelog-planning #175
- **Extends:** [ADR-0001](0001-source-agnostic-activity-model.md) §1 (`ActivitySource`). ADR-0001 is Accepted and has no room for an amendment, so this is a separate ADR.

## Context

Deleting an activity hard-deletes it, and its `ActivitySource` rows cascade. Nothing remembers the Strava id. The scheduled sync re-lists recent Strava activities and queues every id it can't find, so an activity deleted within about three days of its start comes back on the next sync. A staff "sync all" brings back every deleted one. The webhook and the queue drain use the same "already imported?" check.

The user deleted the activity on purpose, so it must stay deleted until they undo that. No existing structure can hold this: `ActivitySource.activity` is a required FK, `StravaSyncSettings` is global, and `UserProfile.excluded_lift_types` holds lift types.

## Options

### A: `IgnoredSource` table
One row per deleted import, keyed like `ActivitySource`. One additive, reversible migration, and the unique constraint makes concurrent writes safe. Every importer needs one more lookup.

### B: JSON list of ids on `UserProfile`
No new table. The list grows without bound, and two concurrent deletes race on the same field. It is hard to query and to restore from.

### C: soft delete on `Activity`
Keeps the activity, so restoring is instant. But every `Activity` query, statistic, cache and badge then has to filter deleted rows, and the track and laps keep taking space.

## Decision

**A** (owner decision, 2026-12-22, on #175).

**What is stored.** `IgnoredSource(user FK cascade, provider, external_id ≤64, ignored_on)`, with `provider` and `external_id` using the same values as `ActivitySource` and `ignored_on` set when the row is created. Constraint: `unique(user, provider, external_id)`. Deleting the user deletes their rows.

**What is recorded.** Deleting an activity records each Strava id it held, canonical and attached, in the same transaction and under the user's import lock. `file` sources are not recorded, because uploading the same file again is an explicit request. A delete that comes from Strava (webhook) and the staff "reset all" record nothing.

**Relation to `ActivitySource`.** Both tables use the same key, `(user, provider, external_id)`. An id is either imported (an `ActivitySource` row or `Activity.strava_id`) or ignored, never both. Every importer (scheduled listing, drain, webhook create, queued single import) skips an ignored id. The check runs under the import lock, so a concurrent delete can't be undone by an import that is already queued.

**Restore.** The user sees their deleted Strava activities on the Strava account page and can restore each one. Restoring deletes the row and queues a fresh import after commit. Only the owner of the row can restore it. Nothing is kept for undo: the activity is re-imported and re-parsed from Strava.

**Privacy.** Only the provider and the external id are kept, with no track, name or Strava payload, so nothing that ADR-0001 says must not be stored is kept. The rows are still personal data, so they go with the account. Details: planning #175.

## Consequences

- Schema: one new table and an additive, reversible migration with no data migration (Opus review). `Activity` and `ActivitySource` are unchanged.
- Rows stay until the user restores the activity or deletes their account. They are small (roughly 100 bytes each), and a user only gets one by deleting an activity.
- New providers (Polar, live) decide whether their deletes are recorded when they are added. The table already allows it.
- Follow-up: #175 becomes agent-ready once this ADR is Accepted.

## Open questions

- Should rows for ids that were also deleted on Strava be pruned? Not needed now. Revisit if the table grows noticeably.
- Should a delete offer "delete and allow re-import"? Not for now. Restore covers that case.
