# ADR-0019: Polar as the next provider

- **Status:** Proposed
- **Date:** 2026-12-26
- **Milestone:** 2.0 · P2 Source-agnostic model
- **Issues:** slopelog-planning #39
- **Extends:** [ADR-0001](0001-source-agnostic-activity-model.md) (sources, `Track`), [ADR-0009](0009-remember-deleted-imports.md) (deleted days)

## Context

Polar users can bring ski days only through Strava or as files. Polar's [API v4](https://www.polar.com/polar-api-v4/) is free and read by the owner's package [`arcticlink`](https://pypi.org/project/arcticlink/) (needs Python 3.12).

- v4 sends no events. A list covers 90 days per request; routes come one day per request.
- An access token lives one hour; each refresh replaces the refresh token too.
- Limits for all users together: 3,000 requests in 15 minutes, 100,000 a day.
- [Polar's agreement](https://www.polar.com/en/legal/polar-api-agreement) sets no time limit for storing, but duties (below).

## Options

- **API: A, v4 with `arcticlink`:** whole history, we ask for new days. **B, v3:** webhook and FIT files, but only the last 30 days and nothing from before connecting.
- **Connecting: C, allauth,** like Strava: also becomes a way to sign in. **D, own views and table:** only connects.
- **Processing again: E, fetch again:** ends with the connection. **F, keep the track:** at most about 0.3 MB a day.
- **Tokens: G, as Strava's today:** readable in the database. **H, encrypted:** one more package and a key to look after.

## Decision

**A, D, F and G.** The owner agreed on 2026-12-26 to the looks, the history, F and that days stay.

**Connection.** `PolarConnection`, one per user: tokens, when connected and last looked, how far back the history is imported, whether to connect again, recent sessions without a track. We ask only for `training_sessions:read`. One process at a time refreshes.

**Tokens** are not encrypted, on purpose: a refresh token is no use without the client secret, which is not in the database, an access token ends within the hour, and the tracks lie beside them unencrypted. They stay out of admin, logs and download.

**Looking.** Every 3 hours, on opening the app if the last look is over 30 minutes old, and by a button with a limit. A look lists the last 30 days, as watches are often synced late. 1,000 users take about a tenth of the daily limit. If Polar says "too many", all looks pause.

**Finding ski days.** Only downhill skiing and snowboarding, by a fixed table of sport ids. A route is fetched only if a session is new, not deleted here and not covered by another recording; three times at most.

**History.** Ten years are listed once (about 41 requests), each ski day fetched once, one user at a time. The free-tier limit applies when premium is on.

**From session to day.** One session is one `Track`: its ski exercises in order of time, in UTC by the offset Polar sends. The limits for files apply. `ActivitySource.provider` gets the value `polar`.

**`StoredTrack`**, one to one with the source: time, position and height per point, average and maximum heart rate, device name and sport. Reprocessing reads it, also after disconnecting.

**The same day from Strava or a file:** the first recording stays, the later one is attached (ADR-0001 §3). An attached Polar copy stores no track.

**Deleted days.** `IgnoredSource` gets optional `start` and `end`. Every delete here fills them, also for days from files, which so far left no row; such a row doesn't stop a new upload. All rows are in the list of deleted days; restoring one lets Polar's copy come. Polar sessions that overlap a deleted day are skipped. Rows from before have no times: such a day can return once. Sessions deleted at Polar are not reported, so the day stays.

**Disconnecting** deletes the connection; days stay. The agreement (3.3) also demands that the token is **revoked**; v4 documents no way. Polar is asked before others can connect.

**Privacy.** The list returns all sports, with heart rate and notes. The Polar card and the privacy page say that it is read and only ski days are kept. The page and the download also name the times kept of a deleted day.

**Naming Polar** (3.1.5, 7.4). Polar is credited wherever its data or anything derived shows: days, totals, pictures, mails, download. No logo, and no name in advertising without written consent.

**If the agreement ends** (8.3, 8.4: at once), a command deletes connections, tracks and all days from Polar. A day with a Strava or file copy attached is rebuilt from that copy, without its corrections. Polar's data goes at once; a rebuild that fails for a while is tried again. Totals and badges are recalculated. Backups with Polar data are replaced by a new one and deleted.

**Switch.** Without client id and secret, Polar appears nowhere and no request is sent.

**Polar's own:** connection, looking, sport ids. No common layer before a second provider needs it.

## Consequences

- **Schema:** one additive, reversible migration: two tables, two nullable columns, one provider value.
- **Previous version:** Polar days stay visible but can't be processed again; one deleted there can return.
- **First:** Python 3.12. **New packages:** `arcticlink`, `httpx`.
- **Others, for information:** [Garmin](https://developer.garmin.com/gc-developer-program/overview/) needs an application; starter access has no history. [Suunto](https://apizone.suunto.com/) reviews organisations, no personal use. [COROS](https://support.coros.com/hc/en-us/articles/17085887816340): page not readable.

## Open questions

For the owner:

1. Accept Polar's agreement in your own name, with the duty to delete? *Yes.*
2. No launch for others before Polar has answered on revoking? *Yes.*
3. A day deleted **on Strava** can return from Polar, where it still exists. *Accept.*
4. Tokens readable like Strava's, not encrypted as first proposed? *Yes.*

With a real account: are a route's heights good enough for lifts, is a missing offset always zero, which ids do the two sports have?
