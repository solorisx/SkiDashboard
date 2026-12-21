# ADR-0002: Live tracking lite

- **Status:** Proposed
- **Date:** 2026-12-21
- **Milestone:** 2.0 · P4 Live tracking (cut to "live lite")
- **Issues:** slopelog-planning #44, #45, #47 (#46 deferred; owner decision on #81)

## Context

The owner wants to see "lifts today" on their own phone while skiing, by mid-February 2027. Scope set on #81: a thin native wrapper with background location sends points to #45; the server re-parses the partial track every 2–5 min with the existing lift detection; a basic #47 page shows it. One user, no public launch. ADR-0001 (Proposed) gives the hook: live is a source whose growing `Track` goes to `process_track(final=False)`, which skips email, badges, trips and write-back until the final run. Hosting is Railway (gunicorn sync workers, one Celery worker, beat, Redis), billed by usage. A ski day is ~6–8 h; signal on lifts and in valleys is patchy; cold drains batteries.

## Options

**Client**
- **A: Capacitor wrapper + background-geolocation plugin.** One small app (start/stop, status, device pairing); Android foreground service, iOS background location mode. Needs an Android or Xcode build. Recommended.
- **B: PWA (#91).** No build, no fees, but neither iOS nor Android Chrome delivers positions when the screen is off or the app is backgrounded. Out for recording; fine for the #47 page.
- **C: Third-party logger that uploads** (e.g. Overland on iOS, GPSLogger on Android: free, post batches to a URL with a token). No app to build and no Apple account; we'd accept their payload format and depend on their UX and maintenance. A GPX export after the day isn't live. Fallback if A slips.
- **D: Native Kotlin/Swift.** Best control, two codebases; too slow for one person by February.

**Transport**
- **Batched HTTPS POST (recommended):** the client buffers fixes and posts every ~60 s; offline it keeps a local queue and resends with backoff. Batches carry a client id, so a resent batch is ignored. Fits current hosting.
- **Websockets (Channels):** needs ASGI, a channel layer and long-lived connections on Railway, and breaks on every tunnel and lift station. No gain when parsing runs every few minutes.

**Re-parse:** full re-parse of the day per cadence (recommended for one user) vs incremental parsing (#46, deferred).

## Decision

**A + batched POST + periodic full re-parse**, Android first (owner decisions below).

1. **Client.** Capacitor app with a local start/stop screen; it opens #47 in the browser. GPS ~1 s or ~5 m distance filter, high accuracy, no motion-based pausing on lifts; uploads every 60 s (30–120 s setting). Gate: a full test day keeps ≥30 % battery on the owner's phone.
2. **Auth.** Per-device revocable tokens for the ingest endpoint; details in #45.
3. **Ingest (#45).** One live session per device and day. Points go into a raw batch table keyed by session and client batch id (idempotent); out-of-order points are sorted on read. Schema: one session table and one batch table, plus `live` as an `ActivitySource.provider`. Finality (ADR-0001 §3) lives in the provider: `live` ranks below every finished provider, and the session's own state (`recording`/`final`) drives the parser.
4. **Re-parse.** Each accepted batch schedules one Celery task per session, debounced through a cache lock: it runs at most every 3 min (2–5 min setting), rebuilds the `Track` from all batches and calls `process_track(final=False)`. Stop, 2 h without points, or local midnight triggers the `final=True` run. Same worker; a separate queue only if Strava sync is delayed.
5. **Live page (#47).** Login-required page for the owner, polling a JSON view every 30–60 s: last position, session state, lifts today. Base layer via `SlopelogMap.addBaseLayer`.
6. **Retention.** Partial activities are flagged as live until final. On the final run the assembled track is stored like an uploaded raw file (ADR-0001 §2) so reprocessing works; raw batches are deleted 7 days later. Account or activity deletion cascades. Abandoned sessions are finalised by the idle rule.

**Out of scope:** incremental parser (#46), websockets/Channels, public or shared live links, push notifications, app-store release, other users, watches, offline maps.

## Consequences

- Schema: two new tables and a provider value; Opus review on #45. Location data is personal data: same deletion rules as activities.
- Cost: Capacitor and the community plugin are free; Railway adds a few seconds of worker CPU per re-parse (~150 runs per ski day for one user). No new services. Fine for one user, not for many: scaling needs #46.
- Activity lists and stat caches churn every few minutes during a live day; acceptable for one user.
- The later Strava copy attaches and becomes canonical (ADR-0001 §3).
- Follow-ups: #45 spec (ingest, sessions, tokens), #47 spec, new issue "Capacitor live-lite client (Android)", later "iOS build".

## Open questions (owner, tier 2)

1. **Platform / Apple account.** (a) Android sideloaded APK: no fees, no Play account; (b) iOS with the Apple Developer Program (USD 99/year, needs a Mac with Xcode); (c) iOS with free provisioning (the app expires every 7 days). Rec: (a) if the owner's phone is Android; otherwise (b), or C as the free path.
2. **Plugin and licence.** `@capacitor-community/background-geolocation` (MIT, free; we write the queue) vs Transistorsoft (built-in queue, HTTP and battery tuning; Android release builds need a paid licence). Rec: community plugin.
3. **Third-party fallback (C).** Rec: not now; revisit if the wrapper isn't recording by end of January.
4. **Anything else costing money:** none planned beyond 1(b).
