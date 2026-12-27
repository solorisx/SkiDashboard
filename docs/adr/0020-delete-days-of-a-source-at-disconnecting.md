# ADR-0020: Delete the days of a source at disconnecting

- **Status:** Proposed
- **Date:** 2026-12-27
- **Milestone:** 2.0 · P2
- **Issues:** solorisx/slopelog-planning#39, solorisx/slopelog-planning#655, solorisx/slopelog-planning#449

Replaces two parts of [ADR-0019](0019-polar-as-a-provider.md): "Disconnecting … days stay", and how a day comes back in "If the agreement ends". The rest of it stays.

## Context

After disconnecting Strava, all its days stay; ADR-0019 planned the same for Polar, and a separate command to take Polar's data out if the agreement ends. The owner wants one function that removes what came from one source, offered as a question when disconnecting.

A day can have several sources: one it is made from, and others attached (ADR-0001 §3).

## Options

### A: Days stay, a command for the end of the agreement (ADR-0019)
Simple for the user. Whoever wants the days gone deletes them one by one.

### B: Always delete them
One rule, but a person who only changes the service loses names and corrections without being asked.

### C: Ask, with yes as the default; one function behind it
One more choice in the question. The command for all users becomes a loop over the same function.

## Decision

**C.**

**The question** when disconnecting has one more box: "Also delete the 42 ski days from Polar". It is ticked, for Polar and for Strava. It isn't there without such days. Files have no connection, so nothing changes for them. The text says what goes: names given, corrected rides, and that this can't be undone. Season passes and prices stay; badges, trips and totals are recalculated.

**What goes** is every day made from this source, with its track and corrections, and every copy of this source attached to another day. That other day stays as it is.

**A day that also has another copy** comes back from it, without names and corrections: from the uploaded file at once, from Strava or Polar in the next hours, if still connected. A copy that can't be fetched any more is lost.

**Connecting again** brings the days back, as far back as a first connection does. Without a membership, older days may not come back; the question says so. The removal therefore leaves no note that keeps them away (ADR-0009). Days the user had deleted one by one stay deleted.

**In the background:** the connection ends at once, the days go in one task per user, all or nothing. It waits for a running import. Until it is done the page says so and offers no new connection. If the user is connected again before it starts, nothing is deleted.

**Days that were kept** can be deleted later: while a source isn't connected but days from it are here, its page shows their number and the same question. This is also the way to repeat a removal that was lost, so nothing has to be stored about it. It covers access ended at Strava or Polar too, where nobody can be asked.

**If the agreement with Polar ends,** a command calls the same function for every user with Polar data, whatever they chose. It also removes the connections and the notes of deleted days. Without its flag it only counts. It can be repeated. Backups: as in ADR-0019.

**The default** is the same for every service, decided by the owner on 2026-12-27. Whoever wants to keep the days unticks the box.

## Consequences

- Schema: none. API: `days` and `removing` in the answers for Strava and Polar, and a parameter when disconnecting.
- One path for the user's choice and the end of the agreement, so the rare case is tested by the common one.
- Days from Polar that also exist at Strava cost Strava requests when they come back.
- A Strava day that was being imported while the days went can stay behind; the page then still shows it.
- The old Strava page gets the same box, without the rest.
- Privacy page: two sentences change, in all three languages.
- Follow-ups: the function, task, API and command; the question on Strava's page; the same on Polar's page.

## Open questions

None. Answered by the owner on 2026-12-27:

1. Days that the user deleted one by one stay away after connecting again. *Yes.*
2. One more line on the page, for days that were kept. *Yes; it also replaces any bookkeeping for a removal that was lost.*
