# ADR-0013: Bulk import of activity files

- **Status:** Accepted
- **Date:** 2026-12-22
- **Milestone:** 2.0 (import)
- **Issues:** slopelog-planning #263, #139
- **Extends:** [ADR-0001](0001-source-agnostic-activity-model.md) §2–3 (uploaded files, overlaps), [ADR-0009](0009-remember-deleted-imports.md) (deleted imports). Both are Accepted and not edited.

## Context

A new user should be able to bring a whole ski history without connecting Strava: many GPX and FIT files at once, or the ZIP of Strava's account export. Today the upload page takes one file at a time and stores it in `UploadedFile`; a worker parses it.

- An export holds every activity and all photos and videos, so it can be far larger than the ski files in it. Its `activities.csv` has the Strava id, the name and the type of each activity. The files themselves often lack them.
- The web service and the workers share the database and the broker, but no disk. A web request that takes longer than the server's default timeout (30 s) is cut off.
- Without the Strava id, a day the user deleted comes back when the same archive is imported again, and a later Strava sync can only recognise the day by its times.
- ADR-0001 §3 says what happens when imports from two **different** providers overlap, not two files.

## Options

### Where the archive is opened

**A: in the browser.** The page reads the list of contents, picks the ski files and sends them one by one. Nothing else leaves the user's device, and the server never handles an archive. The page has to stay open until the files are sent, and it needs a browser from about 2023 on; older ones can select the extracted files.

**B: on the server.** One upload, and the page can be closed afterwards. It needs long requests, temporary disk or object storage that both services reach, and limits for untrusted archives. All photos and private non-ski activities pass through the server.

### How the details from the export reach the worker

**C: not at all.** No schema change. Names are lost, snowboard days can't be told apart, and deleted days come back.

**D: four columns on `UploadedFile`.** One additive migration. A pending row is the queue entry, and its status is the progress.

**E: an import table with one row per file, including skipped ones.** Keeps a full history of each import, but stores details of activities that are not imported, and adds a second place that tracks the state of a file.

## Decision

**A and D.**

**Schema.** `UploadedFile` gets:
- `bulk` (boolean, default false): part of a bulk import
- `strava_id` (big integer, null): the id from the export
- `title` (text ≤100, blank): the name from the export
- `sport_type` (text ≤32, blank): `AlpineSki` or `Snowboard`

All have database defaults, so the previous release can still insert rows during a rollout. No backfill.

**Strava ids.** A file imported with a `strava_id` also gets a non-canonical `strava` source for that id. The file stays the canonical data. A later Strava sync then finds the day by its id and doesn't create it again. Deleting the day records the id under ADR-0009, and a bulk import skips recorded ids. A file uploaded without an id stays an explicit request, as ADR-0009 says. Restoring a deleted day without a Strava connection only lifts the block; the user then imports the archive again.

**Two files for the same time.** The overlap rule of ADR-0001 §3 now also applies between files: the second file is attached to the existing activity as a non-canonical `file` source, and the user is told. Tracks are not merged. To replace a short recording by a longer one, the user deletes the day and uploads the longer file on its own.

**Processing.** Bulk files are processed one at a time across all users, taking users in turn, so a long import doesn't hold up other work. They send no summary emails.

**Skipped activities** (other sports, days already present) are counted on the page and not stored.

Limits for files and requests: planning #263.

## Consequences

- Schema: one additive, reversible migration without data changes. Reversing it loses the four values, not the activities.
- The four columns are personal data. They are part of the data export and are deleted with the file, the activity or the account.
- A bulk import of 300 files takes as long as 300 single imports, one after the other.
- The same request, one file with its details, serves the current upload page, the new client (ADR-0012) and files shared from a phone.
- The database and its backups grow. ADR-0001 §2 revisits object storage at about 5 GB. (2026-12-26: the cap of 200 MB per user that stood here was dropped by the owner's decision.)
- The feature is behind a setting that is off by default. Turning it off stops sending and processing; waiting files stay and continue when it is on again.
- If an archive ever has to be read on the server, only a new reader is needed; the columns and the processing stay.
- Follow-ups: details on uploads; one-at-a-time processing; requests for bulk files; removing files and restoring days; archive reader; import page; TCX files.

## Open questions

- Is TCX common enough in real exports to parse it? Until then such files are counted and reported.
- Should the counts of skipped activities outlive the page? Not for now.
