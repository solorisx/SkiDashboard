# ADR-0019: Polar as the next provider

- **Status:** Proposed
- **Date:** 2026-12-26
- **Milestone:** 2.0 · P2 Source-agnostic model
- **Issues:** slopelog-planning #39
- **Extends:** [ADR-0001](0001-source-agnostic-activity-model.md) (sources, `Track`), [ADR-0009](0009-remember-deleted-imports.md) (deleted days)

## Context

Polar users can bring ski days only through Strava or as files. Polar's [API v4](https://www.polar.com/polar-api-v4/) is free, open to any Polar user who registers a client, and read by the owner's package [`arcticlink`](https://pypi.org/project/arcticlink/) (needs Python 3.12; Slopelog runs 3.11).

- v4 sends no events. A list covers 90 days per request; routes come one day per request.
- An access token lives one hour, and each refresh replaces the refresh token too.
- Limits for all users together: 3,000 requests in 15 minutes, 100,000 a day.
- [Polar's agreement](https://www.polar.com/en/legal/polar-api-agreement) sets no time limit for storing. It asks for consent, for Polar to be named as the source, for tokens to be deleted when a user leaves, and for all Polar data to be deleted if the agreement ends.

## Options

**API**
- **A: v4 with `arcticlink`.** Whole history; we have to ask for new days.
- **B: v3.** Reports new sessions by webhook and gives FIT files, but only what was uploaded after connecting and in the last 30 days. We would write the client ourselves.

**Connecting**
- **C: a provider in allauth,** like Strava. Polar would also become a way to sign in.
- **D: own views and table.** Can only connect.

**Processing a day again**
- **E: fetch it again,** as for Strava. Ends with the connection.
- **F: keep the track,** as for files. At most about 0.3 MB a day.

**Looking for new days**
- **G: on a schedule only.** A day can be hours late.
- **H: also on opening the app, and by a button.**

## Decision

**A, D, F and H** (proposed).

**Connection.** `PolarConnection`, one per user: the token, when connected and last looked, how far back the history is imported, whether to connect again, and recent sessions that gave no track. We ask only for `training_sessions:read`, so not for name or address. Tokens are encrypted, and one process at a time refreshes them (details: planning #39).

**Looking.** Every 3 hours; on opening the app if the last look is over 30 minutes old; by a button with a limit. A look lists the last 30 days in one request, as watches are often synced late. 1,000 users take about a tenth of the daily limit. If Polar says "too many", all looks pause.

**Finding ski days.** The list names sport, start and duration. Only downhill skiing and snowboarding count, as for Strava, by a short fixed table of Polar's sport ids. The route is fetched only if a session is new, not deleted here and not covered by another recording; without a usable route, three times at most.

**History.** After connecting, ten years are listed (about 41 requests) and each ski day is fetched once, one user at a time. The free-tier limit applies when premium is on.

**From session to day.** One session is one `Track` with the session's id: its ski exercises in order of time, without other sports. Polar's local times become UTC with the offset it sends. The limits for files apply. Average and maximum heart rate come from the list; more is not fetched. `ActivitySource.provider` gets the value `polar`.

**`StoredTrack`**, one to one with the source: time, position and height per point, compressed, in our own format. Polar's answer is not kept, as it can hold weight or birthday. Reprocessing reads this table, also after disconnecting.

**The same day from Strava or a file.** As in ADR-0001 §3: the first recording stays, the later one is attached. An attached Polar copy stores no track.

**Deleted days.** Deleting a day here records its Polar id (ADR-0009). Restoring needs the date, so `IgnoredSource` gets an optional `day`. Polar doesn't report sessions deleted there: the day stays until it is deleted here.

**Disconnecting** deletes the connection; days stay, as for Strava. v4 documents no way to withdraw access, so the screen links to Polar's account page. Deleting the account deletes everything.

**What users see.** A Polar card in Settings and on the import page. Days name the Polar device, or "Polar". The privacy page says what is read and kept. The data download includes the connection's dates and the stored tracks.

**Switch.** Without client id, secret and token key, Polar appears nowhere and no request is sent.

**Shared:** `Track`, `process_track`, sources and now `StoredTrack`. **Polar's own:** connection, looking, sport ids. No common layer before a second provider needs it.

## Consequences

- **Schema:** one additive, reversible migration: two tables, one nullable column, one provider value.
- **Previous version:** Polar days stay visible but can't be processed again; one deleted there can return.
- **First:** Python 3.12, on its own. **New packages:** `arcticlink`, `httpx`, one for encryption.
- **If the agreement ends,** all days from Polar have to go.
- **Harder:** every place that asks "Strava or file?" needs a third answer.
- **Other providers, for information:** [Garmin](https://developer.garmin.com/gc-developer-program/overview/) needs an application; starter access has no history. [Suunto](https://apizone.suunto.com/) reviews companies and organisations, no personal use, and gives FIT files. [COROS](https://support.coros.com/hc/en-us/articles/17085887816340): the page could not be read.

## Open questions

To check with a real account before others get it:

- Are a route's heights good enough to detect lifts? If not, the height samples come with the same request.
- Is a missing time offset always zero?
- Which ids do the two sports have, and does the list always name the sport?
