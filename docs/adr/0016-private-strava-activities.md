# ADR-0016: Private Strava activities, only if switched on

- **Status:** Proposed
- **Date:** 2026-12-25
- **Milestone:** 2.0
- **Issues:** slopelog-planning #303 (decisions and spec)

## Context

Slopelog asks Strava for `read` and `activity:read`, and for `activity:write` if the user switches writing on. Activities that only the user can see on Strava need another permission, `activity:read_all`. Without it these ski days are missing, and with them the user's season count, passes and badges.

- Slopelog shows a day to nobody but its user. Pictures to share are made by the user.
- What Strava granted is read from the address it sends the browser back to. It isn't stored: only the user's setting is.
- A connected user gets a new token at each connect or sign-in with Strava. It can do less than the one before.
- Slopelog doesn't store whether a day is private on Strava.

## Options

**Who gets it**
- **A: ask everyone at connecting.** No setting, but asks for more than most need.
- **B: a switch, off by default.** One field, and a second trip to Strava for those who want it.

**What keeps private days out while it is off**
- **C: only the permission at Strava.** No code, but the permission outlives the switch.
- **D: also a check of our own at each import.** Works at once, whatever the token could do.

**Switched off: private days already here**
- **E: they stay.** Nothing is lost; the user can delete single days.
- **F: they are deleted.** Needs a second field, on each day, and can't be undone here.

**Switched on: older private days**
- **G: they come by themselves,** as far back as after the first connect.
- **H: only new ones.** Fewer requests, but the history keeps gaps that nobody explains.

**Switched off: the permission at Strava**
- **I: it stays until the next connect,** and the screen says so.
- **J: send the user to Strava at once.** Tidier, but a detour, and it isn't known whether Strava then takes the permission back.

## Decision

**B and D** (proposed), **E, G and I** (owner, 2026-12-25). Accepting this ADR confirms B, D and the field below.

**`UserProfile.strava_read_private`**: boolean, false by default, also in the database. It is part of the data export.

**On** only if the user asked for it in the settings and Strava granted it to the account's own user. Asking alone changes nothing. If Strava doesn't grant it, the switch stays off and the screen says why.

**Off**
- by the user, at once;
- when the link to Strava ends, from either side;
- when a new token without the permission replaces the old one.

Signing in with Strava asks for the basic permissions only. As for writing, the old token is then kept while it works, so that a sign-in doesn't switch anything off.

**The check:** while the setting is off, an activity that Strava marks as private and that isn't here yet is not imported, whichever way it was found. Days already here can still be processed again.

**Older days** come through the normal full import, with its limits. They send no summary mails and write nothing to Strava: the user switched on reading, not that.

**Files** are not affected: what a user uploads is imported, private or not.

## Consequences

- **Schema:** one additive, reversible migration without data changes. Because of the default in the database, the previous release can still create profiles.
- **Rolling back the code:** the previous release doesn't know the setting. Its next connect asks without the permission; until then private days still arrive for everyone whose token allows them, also after switching off. Reversing the migration forgets who had it on.
- **After switching off and connecting again,** Strava probably answers "not found" for the private days that are here. They then can't be processed again from Strava. If Strava also reports such a day as deleted, Slopelog removes it, as it can't tell the two apart; E doesn't cover that.
- **Privacy page:** it says today that this permission is never requested. The text changes in the same release as the switch.
- **More requests to Strava:** one more full import per user who switches it on, at most five a day per user, counted with those after connecting.
- **Harder:** every new way of importing from Strava has to go through the check. It therefore sits in the import of a single activity, which all of them use.

**Left out:** deleting private days together; marking a day as private; how disconnecting works; how long imported days are kept.

## Open questions

Nobody has tried these with a real account; the tests use a stand-in for Strava. None blocks the build, but the first three need one try with an own account before the switch is offered to others.

- Does Strava show the permission as a box of its own that can be left unticked, and does the address it returns say so?
- Does the token really become narrower when connecting again without the permission, or does Strava keep what was granted before? The check works in both cases, the note on the screen may not be right.
- Does Strava report private days as deleted once the permission is gone?
- Does the permission change anything in Strava's review of the app?
