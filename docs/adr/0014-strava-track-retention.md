# ADR-0014: Keep Strava tracks for 7 days and load them again when needed

- **Status:** Proposed
- **Date:** 2026-12-24
- **Milestone:** Vision · 2 Loop
- **Issues:** slopelog-planning #449 (analysis, owner's decisions, accepted risks)
- **Amends:** [ADR-0001](0001-source-agnostic-activity-model.md) §2 (what is kept of a Strava day)

## Context

ADR-0001 keeps no raw Strava answers, but the track itself stays for good: as the day's line (`Activity.geom`), as a line per run (`Lap.geom`) and as start and end points. The owner wants to limit direct Strava data, above all the track. Lift and piste rides are Slopelog's own result and stay.

- A ride holds a lift or piste, a direction and a time, and no geometry. It belongs to a run (`Lap`), so runs must stay.
- Statistics, badges, trips and costs don't read the track. The day map also draws the ridden lifts and pistes.
- A reprocess already loads every Strava day again, with two calls. Altitude and time per point aren't stored.
- Strava's limits are per app, not per user: by default 100 read calls in 15 minutes and 1,000 a day, or 200 and 2,000 for an app with up to 10 athletes.

## Options

- **A: drop the track after 7 days, load it again when the day is opened.** The line is missing when Strava can't deliver it. One call per opened day.
- **B: keep only rides and Slopelog's own fields.** No calls, but never a line, and no name or device.
- **C: keep a simplified line.** Hardly noticeable, but still a stored track.
- **D: as today.**

## Decision

**A**, with the map of ridden lifts and pistes as the normal state and the line as an extra.

**1. What goes and what stays (days from Strava).**

| After 7 days | Goes for good | Stays |
|---|---|---|
| The day's line, the runs' lines, start and end points | Heart rate, calories, `summary_polyline` | Lift and piste rides, segments, badges, trips, costs, corrections; name, date, times, distance, descent, speed, device; the runs with their figures and their positions in the track |

The 7 days count from the last load from Strava, whose time is stored. What pages read from the track today is stored as a result first, such as whether a lift was recorded and the area of a run. A day outside every known ski area keeps its start, rounded to about 1 km.

**2. Loading on opening.** The page never waits for Strava: the day and its map come first, the line follows. One call restores the day's line, and the runs' lines from their stored positions. If the track has changed on Strava (another number of points), only the day's line is shown. Nothing is loaded in bulk or ahead.

**3. Limits.** Imports, deletions and other Strava events come first: loading for display stops well before the app's limits and is limited per user. One day is loaded once at a time. If Strava is down, slow or refuses, the page says that the line isn't available right now. If Strava no longer has the day, the copy of the track goes at once.

**4. Corrections.** The fix screen loads the track like the Day page. Without it, it searches near the lifts and pistes of the run, else in the day's ski area. Saving a correction never needs the track.

**5. Parsing again.** As today, from Strava; a day that can't be loaded keeps its rides. A reprocess may be limited to the areas a change affects, and a day that is still waiting is parsed when it is opened, from the same load. Corrected days are still skipped (ADR-0011). Matching only their pistes again needs the track loaded first.

**6. Uploads are untouched.** Files and the tracks of their days stay, with heart rate and calories (ADR-0001, ADR-0013). If a Strava day has a file attached, its line comes from the file, without a call.

**7. Disconnecting and deleting.** Disconnecting, here or at Strava, deletes the tracks of Strava days at once; they can't be loaded until the user connects again. Days and rides stay. Deleting a day or the account deletes everything about it, as today.

**8. Copies.** The app on the phone keeps answers for 7 days at most. The map answer carries the track's end date, and the phone drops the line then, so the two periods don't add up. The data export holds the lines that are there, and says which are missing. Backups made before the clean-up get an end date.

**9. Order.** Nothing is deleted before the planned reprocess and the one-time matching of corrected days (slopelog-planning #424, #479) are finished.
1. Pages work without a track.
2. Loading on opening, behind a switch that treats old tracks as gone. Nothing is deleted.
3. After a trial and a backup, and with the owner's yes: delete what is older, then daily.

**10. Way back.** Until step 3, turning the switch off restores today's behaviour. After it, tracks come back one call per day, and heart rate and calories with a reprocess. For days gone from Strava and for disconnected users only the backup has them.

## Consequences

- Schema: a load time and a point count on the day, results that were read from the track, and points that may be empty. Additive until step 3, which deletes user data (tier 2, Opus review).
- With few users the extra calls hardly matter: 50 people who each open three old days a day need about 150 calls. With 1,000 people it would be 3,000, more than the default limits, so many days would have no line.
- A full reprocess gets no slower, but stays bound by the limits: at 300 days each, hours for one and weeks for 50. Hence the limit to affected areas.
- Matching pistes again without Strava is no longer possible for old days.
- The privacy page changes with steps 2 and 3.
- Accepted risks: slopelog-planning #449.
- Follow-ups: notice deletions that Strava's events missed; pages without a track; loading on opening; fix screen, export and pictures; reprocess by area; stop storing heart rate, calories and `summary_polyline`; delete old tracks.

## Open questions

- How long the trial with the switch lasts. Recommendation: 4 weeks.
- When backups that hold old tracks are deleted. Recommendation: 30 days after step 3.
