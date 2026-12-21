# ADR-0002: Live tracking lite

- **Status:** Accepted
- **Date:** 2026-12-21
- **Milestone:** 2.0 · P4 Live tracking (cut to "live lite")
- **Issues:** slopelog-planning #44, #45, #47 (#46 deferred; owner decision on #81)

## Context

The owner wants "lifts today" on their phone while skiing, by mid-February 2027. Scope set on #81: a thin native wrapper with background location sends points to #45; the server re-parses the partial track every 2–5 min with the existing lift detection; a basic #47 page shows it. Owner only, no public launch, but production is open to all users. ADR-0001 (Proposed) gives the hook: live is a source whose growing `Track` goes to `process_track(final=False)`, which skips email, badges, trips and write-back until the final run. Hosting: Railway (gunicorn sync, one Celery worker, beat, Redis), billed by usage. Signal is patchy; cold drains batteries.

## Options

**Client**
- **A: Capacitor wrapper + background-geolocation plugin.** One small app (start/stop, status, device pairing); Android foreground service, iOS background location mode. Needs an Android or Xcode build. Recommended.
- **B: PWA (#91).** No build, no fees, but neither iOS nor Android Chrome delivers positions when the screen is off or the app is backgrounded. Out for recording; fine for the #47 page.
- **C: Third-party logger that uploads** (e.g. Overland on iOS, GPSLogger on Android: free, post batches to a URL with a token). No app to build, no Apple account; we'd accept their format and depend on their maintenance. GPX export after the day isn't live. Fallback if A slips.
- **D: Native Kotlin/Swift.** Two codebases; too slow by February.

**Transport**
- **Batched HTTPS POST (recommended):** the client buffers fixes and posts every ~60 s; offline it keeps a local queue and resends with backoff. Batch ids make resends idempotent.
- **Websockets (Channels):** needs ASGI, a channel layer and long-lived connections on Railway, and breaks on every tunnel and lift station. No gain when parsing runs every few minutes.

**Re-parse:** full re-parse of the day per cadence (recommended for one user) vs incremental parsing (#46, deferred).

## Decision

**A + batched POST + periodic full re-parse**, Android first (owner decisions below).

1. **Client.** Capacitor app with a start/stop screen; it opens #47 in the browser. GPS ~1 s or ~5 m distance filter, high accuracy, no motion-based pausing on lifts; uploads every 60 s (30–120 s setting). Gate: a full test day keeps ≥30 % battery on the owner's phone.
2. **Access.** A setting flag, off by default, gates pairing, ingest and #47, plus an allowlist of users; `main` stays promotable (ADR-0005). Per-device revocable tokens; details in #45.
3. **Ingest (#45).** One live session per device and local day. "Day" and "midnight" use the time zone the device sends with the session, else the profile's, else the ski area's. Points go into a raw batch table keyed by session and client batch id (idempotent); out-of-order points are sorted on read. Schema: one session table and one batch table, plus `live` as an `ActivitySource.provider`. Finality (ADR-0001 §3) lives in the provider: `live` ranks below every finished provider, and the session's own state (`recording`/`final`) drives the parser.
4. **Re-parse.** Each accepted batch schedules one debounced Celery task per session (cache lock): at most every 3 min (2–5 min setting) it rebuilds the `Track` from all batches and calls `process_track(final=False)`. Stop, 2 h without points, or local midnight triggers the `final=True` run. A partial run that finds the session final or a non-live source canonical does nothing; each run carries a session generation and never overwrites a newer one. Same worker; a separate queue only if Strava sync lags.
5. **Late batches.** Points for a final session (offline queue flushed late) are accepted for 24 h if they fall within that session's local day: they trigger one more `final=True` run, logged, unless a non-live source is canonical. Later, or outside that day, they are rejected (the client drops them) and never reopen a track or create a second activity.
6. **Live page (#47).** Login-required page polling a JSON view scoped to `request.user` every 30–60 s: last position, state, lifts today. Base layer via `SlopelogMap.addBaseLayer`.
7. **Retention.** Partial activities show as live until final. The final run stores the assembled track like an uploaded raw file (ADR-0001 §2); reprocessing a `live` source reads that file. Raw batches are deleted 7 days later; deletion cascades.

**Out of scope:** incremental parser (#46), websockets/Channels, public or shared live links, push notifications, app-store release, other users, watches, offline maps.

## Consequences

- Schema: three new tables and a provider value; Opus review on #45. Location data is personal data.
- Cost: Capacitor and the community plugin are free; Railway adds seconds of worker CPU per re-parse (~150 per ski day). No new services. Many users would need #46.
- The later Strava copy attaches and becomes canonical (ADR-0001 §3).
- Follow-ups: #45 and #47 specs, new issue "Capacitor live-lite client".

## Open questions (owner, tier 2)

1. **Platform / Apple account.** (a) Android sideloaded APK: no fees, no Play account; (b) iOS with the Apple Developer Program (USD 99/year, needs a Mac with Xcode); (c) iOS free provisioning (Mac needed, app expires every 7 days). Rec: (a) if the owner's phone is Android; otherwise (b), or C as the free path.
2. **Plugin and licence.** `@capacitor-community/background-geolocation` (MIT, free; we write the queue) vs Transistorsoft (built-in queue, HTTP and battery tuning; paid licence for release builds on iOS and Android, debug free). Rec: community plugin.
3. **Third-party fallback (C).** Rec: not now; revisit if the wrapper isn't recording by end of January.
4. **Anything else costing money:** none planned beyond 1(b).
