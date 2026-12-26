# ADR-0017: Prepare the data download in the background

- **Status:** Accepted 
- **Date:** 2026-12-26
- **Milestone:** 2.0 · P1 Hardening
- **Issues:** slopelog-planning #443
- **Extends:** [ADR-0001](0001-source-agnostic-activity-model.md) §2 (uploaded files are stored in the database)

## Context

"Download my data" builds one ZIP inside a web request, limited to 20 s and 10 MB. The size grows with the ski days: measured with 280 days, about 36 kB and 70 ms each. The original uploaded files, up to 200 MB per user, are not in it, nor are some account details.

The owner decided on 2026-12-26 (#443) that the download also holds the name, all mail addresses, the stored Strava profile and the uploaded files; that the user confirms with the password or an emailed code first; and that it is prepared by a task, kept in the database for 24 hours and downloaded in parts, without a mail when it is ready.

The web service and the workers share the database and the broker, but no disk (ADR-0013). A web request may take 30 s.

## Options

### A: no new table
- **Build each part inside the request.** Every part repeats the queries, and the web workers do the work.
- **Keep the parts in the cache table.** It is limited in entries and may drop them early. Expired entries stay until something removes them, and they don't belong to a user.

### B: two tables, everything copied
A task writes the days and the uploaded files into parts. One kind of download, but up to 200 MB is stored a second time for a day, also in backups made meanwhile.

### C: two tables, uploaded files not copied
A task prepares everything except the uploaded files. Those are already stored compressed, so a request reads one part of them from where they are and sends it unchanged. Little is stored twice, and a file the user deletes is gone at once. Two kinds of parts.

### D: an object store
One file of any size, and the web service doesn't send it. A new service and secret, and personal data in one more place.

## Decision

**C** (proposed). It keeps what the owner agreed to; the uploaded files are the one part that needs no copy.

**`DataDownload`** (new, app `core`): at most one per user.
- `user`: one to one, deleted with the user
- `status`: `waiting`, `ready`, `failed` or `too_large`
- `requested_on`
- `expires_on`: empty until ready, then 24 hours later

**`DataDownloadPart`** (new, app `core`):
- `download`: foreign key, deleted with the download
- `number`: from 1, unique within the download
- `data`: the ZIP, binary
- `size_bytes`

**Preparing.** One download at a time over all users; others wait. The parts and the status `ready` are saved in one transaction, so a half-finished download is never offered. Preparing again replaces the earlier download.

**Limits.**
- A part is at most 10 MB. An uploaded file is never split: one that is larger (at most 25 MB) is a part of its own.
- Preparing takes at most 5 minutes and gives at most 100 MB without the uploaded files, enough for about 2,800 days like those measured. Beyond that the status is `too_large`, and the page names the contact address.

**Access.** Only the signed-in owner, after confirming; one hour later the password or code is asked for again. No link works without signing in. One part at a time per user. Details: planning #443.

**Deletion.**
- After 24 hours nothing is served any more; an hourly task deletes the rows.
- The user can delete the download earlier.
- Deleting the account deletes both tables' rows with it, in the same transaction. The database does this itself (`ON DELETE CASCADE`), so it also works for a version that doesn't know the tables.
- If the task dies, nothing of its work is saved. After 12 minutes the user can start the same download again; one that still waits after an hour counts as failed. The hourly task deletes what is left.

**Contents.** Tokens and the password hash are never included. Times and heights per point are not stored for Strava days, so they can't be included; the README in the download says so.

## Consequences

- **Schema:** one additive, reversible migration with two tables. No existing row changes.
- **Personal data:** a second copy of the days exists for up to 24 hours and a little longer until it is deleted. A day the user deletes meanwhile stays in a prepared download until then. Backups made meanwhile hold it too. The privacy page says this.
- **Going back to the previous version:** it works on the new schema without a manual step, deleting accounts included. It offers no prepared download, but doesn't delete what is stored either: rows stay longer than 24 hours unless the two tables are emptied. Nothing is lost by that, as they hold only copies. Reversing the migration drops them.
- **Easier:** more ski days than fit into one request; web requests stay short.
- **Harder:** a user with many files downloads several parts. The format changes from one JSON file to one per day.
- **Load:** one worker place is taken while a download is prepared.
- **Follow-ups:** contents of the download; tables, task and clean-up; page and parts.

## Open questions

- None that block the build. An object store (D) comes back if ADR-0001 §2 is revisited because of the size of the database.
