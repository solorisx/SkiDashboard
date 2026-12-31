# Slopelog — Developer Guide

Setup, structure, configuration, deployment and troubleshooting reference. Moved out of `CLAUDE.md` (ADR-0007) so that agent sessions load less. `CLAUDE.md` keeps the rules and the architecture summary.

## Quick Start

### Prerequisites
- Docker and Docker Compose installed
- Python 3.12 (for local development outside Docker; after pulling the change from an older Python, make a new `venv`)

### Docker Development Setup (Recommended)

```bash
# 1. Copy and fill in environment variables
cp .env.example .env   # or create .env manually

# 2. Start all services
docker compose up -d

# 3. Apply migrations (auto-applied via start.sh in production)
docker compose exec web python3 manage.py migrate
```

Services started by `docker compose`:
| Service  | Purpose                     | Port  |
|----------|-----------------------------|-------|
| `web`    | Django (gunicorn via start.sh) | 8000  |
| `worker` | Celery worker               | —     |
| `beat`   | Celery beat scheduler       | —     |
| `flower` | Celery monitoring UI        | 5555  |
| `db`     | PostGIS 16-3.4              | 55432 |
| `redis`  | Message broker / cache      | 56379 |

Note: The `db` port on the host is **55432** (not 5432) to avoid conflicts. The `db` and `redis` ports are published on this computer only.

### Local Development (Outside Docker)

**CRITICAL: Always use `python3`, never `python`.**

```bash
# Activate virtual environment first
source venv/bin/activate

# Install dependencies
python3 -m pip install -r requirements.txt

# Apply migrations
python3 manage.py migrate

# Run dev server
python3 manage.py runserver

# Run Celery worker (separate terminal, venv activated)
celery -A activities worker -l info

# Run Celery beat (separate terminal, venv activated)
celery -A activities beat -l info
```

### New client (`web/`)

React and TypeScript client on `/api/v1/`, served at `/app/` ([ADR-0012](adr/0012-frontend-rebuild.md)). It needs Node 22.22 or newer (CI and Docker use 24). Set `NEW_CLIENT_ENABLED=true` and `NEW_CLIENT_USER_IDS=<your user id>`; for them the old addresses lead to the client, and everyone else is led from `/app/` back to the old page (`core/moved.py`). `/old-app/` keeps the old app in one browser for 30 days, `/old-app/off` ends that. To find your id:

```bash
python3 manage.py shell -c "from django.contrib.auth.models import User; print(list(User.objects.values_list('id', 'email')))"
```

For browser tests and screenshots, `seed_demo_account` puts a synthetic user (`demo@slopelog.invalid`, seasons 2024/25 and 2025/26) and a fictional resort into an empty database. It refuses on a cloud deployment and in a database that already has ski areas. A second account without days (`theme@slopelog.invalid`) is for the test that changes settings. Its last output line is both user ids, for `NEW_CLIENT_USER_IDS`; a second run changes nothing. To sign in, set `DEMO_PASSWORD` (without it, a new account has no password).

```bash
createdb skidashboard_demo
export DATABASE_NAME=skidashboard_demo   # for runserver too
python3 manage.py migrate
DEMO_PASSWORD=<choose one> python3 manage.py seed_demo_account
```

Afterwards set `DATABASE_NAME` back to the development database (or `unset` it). With Docker Compose, create the database with `docker compose exec db createdb -U <POSTGRES_USER> skidashboard_demo`, set `DATABASE_NAME=skidashboard_demo` in `.env`, and run the two `manage.py` commands through `docker compose run --rm web` (add `-e DEMO_PASSWORD` for the seed).

With `runserver` on port 8000 (`DJANGO_DEBUG=True`):

```bash
cd web
npm ci
npm run dev     # http://localhost:5173/app/, live reload; DJANGO_ORIGIN changes the Django address
npm run check   # what the CI job `Client` runs, without the Docker build stage
npm run build   # writes static/app/; then http://localhost:8000/app/ serves what production does
```

With Docker Compose, put the two settings in `.env`, run `npm ci && npm run build` in `web/` on the host (the mounted checkout hides the image's own build), then `docker compose up -d --build`. After a later build: `docker compose restart web`.

#### Troubleshooting the Day map

If the page says “The map can't be shown,” check WebGL2 in the browser console with `!!document.createElement('canvas').getContext('webgl2')`. If it returns `false`, check that graphics acceleration is enabled. In Chrome, `chrome://gpu` shows WebGL under Graphics Feature Status. If WebGL2 is unavailable, try a browser with WebGL2 support on that machine, such as Firefox. A private window can help rule out extensions.

After a client build, a local server with `DJANGO_DEBUG=False` needs `python3 manage.py collectstatic --noinput` from the project root and a server restart. With Docker Compose, `docker compose restart web` runs `collectstatic` during startup. Reload the page after the restart. A stale collection can leave the map worker missing even when the rest of the Day page loads.

In the browser's Network tab, check that `createMap-*.js`, `maplibre-*.js`, `maplibre-*.css`, `drawMap-*.js` (on an area page `drawArea-*.js`), and `maplibre-gl-worker-*.mjs` return 200. The `.js` and `.mjs` responses need a JavaScript content type. Check `/api/v1/days/<id>/map` and `/api/v1/map-config` next. If the track draws and only the background is missing, check the raster tile requests for network or CORS errors.

#### Browser tests (screenshots)

Playwright (`web/playwright.config.ts`) signs in as the demo account, takes every screen of `web/e2e/screens.spec.ts` at phone and desktop size, light and dark, into `web/e2e-results/screens/`, and fails on a serious or critical accessibility violation (axe, WCAG 2.2 A/AA) or a request to another host. A new screen is one line in `screens.spec.ts`, with a text that only it shows. That covers the states the seeded account has; empty and error states are mocked with `page.route` in the spec.

It needs PostgreSQL with PostGIS, `faketime`, the Python requirements and its own database, whose name must end in `_e2e` (anything else is refused). Port 8001 must be free.

```bash
createdb slopelog_e2e                                               # once
cd web && npm ci && npx playwright install --only-shell chromium    # once per Playwright version
DATABASE_NAME=slopelog_e2e npm run e2e
```

`npm run e2e` runs one test at a time: the tests share one account, and `web/e2e/languages.spec.ts` (every screen on a phone in German and French) changes its language. With `playwright test` alone, pass `--workers=1`.

The server's clock starts at `E2E_NOW` (`scripts/e2e-fixture.ts`); PostgreSQL keeps the real time, so no screen may depend on SQL `now()`. The CI job `Screens` lists in its summary the screenshots that differ, byte for byte, from those of `main`; changes don't fail it. Look at the images in its artifact (`before/` holds the old ones). Screenshots from another machine differ from CI's.

- Without a build, `/app/` answers 503. Django tests don't need one.
- `web/src/generated/` (API types from `api/schema/v1.json`, Tailwind theme from `static/css/design-tokens.css`) and `static/app/` are not committed.
- One build per language (`scripts/build.mjs`, `vite.config.ts`): English is `static/app/index.html` with the files directly in `assets/`; every other folder in `web/src/messages/` becomes `<language>.html` with `assets/<language>/`, where imports of `messages/en/` lead to that folder and `LANGUAGE` is that language. The English files don't change with another language beside them. A part whose source is in `src/check/` goes into `online/` below its language's folder: the service worker stores only the files directly in that folder, so these screens need a signal. `npm run dev` is English; `CLIENT_LANGUAGE=de npm run dev` another one. `core/client_shell.py` picks the page by `language_of` (English and an error in the log if that build is missing); its worker is `/app/sw.js?lang=<language>`, for English `/app/sw.js`. The few sentences Django adds are in `core/shell_texts.py`. A new language also goes into `KNOWN` (`core/languages.py`) and the asset pattern in `api/client_errors.py` and `web/src/app/errorReport.ts`
- Texts: `web/src/messages/en/*.ts`, and a folder with the same files for each other language. A new text comes in every language that has a folder; the type check names what is missing. `<language>/source.json` holds a fingerprint of each English text as it was translated, so a new or changed English text fails `messages.test.ts` in that language: look at the translation, then write the fingerprints with `npx vitest run --config vite.config.ts src/messages -t "in de > source" -u` (in `web/`; `fr` for French). A text that is the same as in English goes on the list `SAME` in that test, on purpose. Quotes are « », German has no ß
- Colours come from the design tokens and texts from `web/src/messages/`; `scripts/check-source.mjs` and oxlint fail otherwise.
- Bundle budgets (gzip), for each language: 150 kB initial, 300 kB per lazy chunk and worker, and 720 kB for what the service worker stores at install: every file of that build and the two marks. The same script fails unless the map library is one `maplibre-*.js` that imports no other file, so that it keeps its name between releases (`scripts/check-bundle.mjs`).
- The Day page's map (MapLibre, needs WebGL2) takes its base layer from `GET /api/v1/map-config` and is loaded on that page only.

## Project Structure

```
SkiDashboard/
├── core/                        # User management, auth, Django settings
│   ├── models.py               # UserProfile, PremiumConfig
│   ├── views.py                # Core views, lift/piste/season-pass CRUD APIs, membership admin, BMC webhook
│   ├── premium.py              # Premium helpers and view decorators
│   ├── buymeacoffee.py         # Buy Me a Coffee webhook handling
│   ├── settings.py             # Django configuration
│   ├── strava_adapter.py       # Custom Strava OAuth adapter
│   ├── strava_app.py           # The Strava app's settings from the environment
│   ├── account_adapter.py      # Async email adapter
│   ├── signals.py              # User signup signals
│   └── tasks.py                # Core Celery tasks
│
├── activities/                  # Strava integration & GPS analysis
│   ├── models.py               # Activity, Lap, Record, LiftRide, PisteRide,
│   │                           #   Badge, ActivityBadge, Trip, StravaSyncSettings,
│   │                           #   ActivityParserProfile, ActivityPisteSegment
│   ├── activity_parser.py      # GPS track analysis, lift and piste (segment) matching (~1700 lines)
│   ├── strava_interface.py     # Strava API client
│   ├── batch.py                # Batch activity processing
│   ├── badges.py               # Badge assignment logic
│   ├── trips.py                # Trip clustering algorithm
│   ├── celery.py               # Celery app definition (app name: 'activities')
│   ├── signals.py              # Cache invalidation signals
│   ├── tasks.py                # Async Strava sync tasks
│   ├── forms.py
│   ├── utils/
│   │   ├── completeness.py     # Ski area completeness calculations
│   │   ├── data_processing.py  # Data transformation utilities
│   │   ├── day_image.py        # Picture of a day to share (Pillow)
│   │   ├── map_background.py   # The base map behind the lines of day_image.py
│   │   ├── season_image.py     # Picture of a season to share (Pillow)
│   │   ├── image_basics.py     # What the two share: colours, fonts, text
│   │   ├── sign_lines.py       # The signs of web/src/lines/signs.tsx as lines
│   │   ├── queries.py          # Reusable ORM query helpers
│   │   └── seasons.py          # Season boundary management
│   ├── views/
│   │   ├── activity.py         # Activity list, detail, map
│   │   ├── admin_profiling.py  # Parser profiling dashboard
│   │   ├── api.py              # season_stats/home_stats helpers, completeness and Strava-description APIs
│   │   ├── insights.py         # Activity statistics/insights
│   │   ├── lift_insights.py    # Lift-specific analytics
│   │   ├── piste_insights.py   # Piste-specific analytics
│   │   ├── statistics.py       # Statistics views
│   │   ├── sync.py             # Strava sync views
│   │   ├── trips.py            # Trip list, detail, rename, recluster
│   │   └── webhook.py          # Strava webhook handler
│   ├── urls.py
│   ├── trips_urls.py
│   └── tests/
│       ├── test_activity_parser.py
│       └── test_performance_real_data.py
│
├── osm/                         # OpenStreetMap integration
│   ├── models.py               # Node, Way, WayNode, Station, Aerialway, Piste,
│   │                           #   PisteSegment, SkiArea, SkiAreaBoundary,
│   │                           #   SkiAreaNetwork, SkiAreaNetworkMember,
│   │                           #   LiftFilterConfig
│   ├── osm_parser.py           # OSM file parsing via osmium (~640 lines)
│   ├── osm_downloader.py       # Overpass API client
│   ├── osm_interface.py        # OSM data loading helpers
│   ├── osm_segments.py         # Piste segment generation
│   ├── osm_util.py             # OSM utility functions
│   ├── piste_polygon.py        # Piste polygon/area handling
│   ├── tasks.py                # OSM processing async tasks
│   ├── urls.py
│   └── views.py
│
├── cost/                        # Season pass & ticket price tracking
│   ├── models.py               # TicketPrice, SeasonPass
│   ├── prices.py               # Price calculation helpers
│   ├── seasonpass.py           # Season pass validation logic
│   ├── urls.py
│   └── views.py
│
├── static/                      # Custom CSS, JS, images
├── staticfiles/                 # Collected static files (WhiteNoise)
├── locale/                      # i18n translation files
├── sql/                         # Raw SQL scripts
├── docker-compose.yaml
├── Dockerfile
├── requirements.txt
├── manage.py
└── start.sh                     # Entrypoint: runs migrations then gunicorn
```

## Database Models

### Core App
- **UserProfile** — User preferences: language, timezone, units, excluded lift types, season boundaries, premium fields (`is_premium*`, `is_premium_active()`)
- **PremiumConfig** — Singleton premium settings
- **DataDownload**, **DataDownloadPart** — A user's prepared data download, at most one, and its ZIP files (see [Data download](#data-download)). Use `defer("data")` in lists of parts

### Activities App
- **Trip** — Groups of consecutive activities (auto-clustered). Has `name`, `auto_name`, `name_modified` flag, `start_date`, `end_date`
- **Activity** — Main activity record: GPS data, Strava integration, `ski_area` FK, `trip` FK, `timezone`, `manually_modified`, cost/value money fields
- **ActivitySource** — Where a day came from: `provider` (`strava`, `file`, `polar`) and its id there. **IgnoredSource** — an import the user deleted: one row per Strava and Polar id of the day, or one for its file if it has neither; `start` and `end` of the day where known (`is_deleted_day` in `activities/sources.py`)
- **PolarConnection** — A user's connection to Polar, at most one (see [Polar](#polar)). Save changed fields only
- **StoredTrack** — The track of a source without a file, one to one. The database deletes it with its source, Django doesn't. Use `defer("data")` in lists
- **Lap** — Activity segments with `geom` LineString field
- **Record** — Individual GPS points (PostGIS PointField)
- **LiftRide** — `Lap` → `Aerialway` with `uphill` and `timestamp`
- **PisteRide** — `Lap` → `Piste` with `timestamp`
- **ActivityPisteSegment** — `Activity` → `PisteSegment` many-to-many
- **Badge** — Achievement definitions with `natural_key`, `rarity` (bronze/silver/gold/platinum/legendary), `sort_key`
- **ActivityBadge** — User badge assignments per activity
- **StravaSyncSettings** — Singleton-ish row: scheduled sync toggle and interval (its webhook fields are unused; webhook config is in env vars)
- **ActivityParserProfile** — Per-activity performance profiling data

### OSM App
- **Node** — OSM nodes (base spatial entity, `osm_id`, `geom` PointField, `tags`)
- **Way** — OSM ways, nodes via `WayNode` through-model ordered by `sequence`
- **WayNode** — Ordered node membership in a way
- **Station** — Lift stations (OneToOne with Node)
- **Aerialway** — Ski lifts: `aerialway` type, capacity, duration, heating, `bottom_station`, `top_station`, `station_nodes` M2M
- **Piste** — Ski runs: difficulty, grooming, type, `lit`, `oneway`, `length` (auto-computed, geodesic metres (WGS84); `recompute_piste_lengths` refreshes stored values), `segments_generated`
- **PisteSegment** — Piste sub-segments for fine-grained tracking; shared across pistes
- **SkiArea** — Ski resort: `osm_id`, `geom` MultiPolygon, `ways` M2M, `country` (CountryField), `region`, `place_fixed`, `lift_count`, `counted_since` (see [places](#download-osm-data)), price fields
- **SkiAreaBoundary** — Alternative boundary representation (abstract base `AbstractSkiArea`)
- **SkiAreaNetwork** — Ski pass network (e.g. Epic Pass): name, `season_pass_price`
- **SkiAreaNetworkMember** — one period of a SkiArea in a network: `valid_from`, `valid_to` (both included, empty is open), `max_days`, `valid_during`. An area can have several periods that don't overlap (database constraint, forms, admin); the period that holds a day covers it and its limit applies, and days are counted over the whole pass. In the admin, on the page of the network, enter only changes: the last day of an area that leaves, a new row for one that comes back or joins, both for another limit
- **LiftFilterConfig** — Not a DB model; a config class that manages global + per-user aerialway type exclusions

### Cost App
- **TicketPrice** — Day-ticket price per ski area and date range: without a user the general (listed) price, with `price_high` where it changes from day to day (`price` is then the lowest, and what calculations read); with a user what they paid
- **PassOffer** — Listed price of a pass for one season: a `SkiArea` or a `SkiAreaNetwork`, optional pre-sale price and last day, source. No calculation reads it yet
- **ComparisonRate** — CHF value of one unit of a currency from a day on, only to compare listed offers: the latest that started on or before the last day of the season, or today if that is earlier. Stored amounts and verdicts are never converted
- Listed prices are adult list prices, entered in the Django admin. "Prices to check" (linked from the ticket prices) lists areas skied in this or last season without a general price on 1 February of this season (`cost/price_check.py`)
- **SeasonPass** — User season pass: covers a `SkiArea` OR a `SkiAreaNetwork`. Includes `cost_per_day` property

## Key URL Routes

### Activities
| URL Pattern                                  | View                    |
|----------------------------------------------|-------------------------|
| `/activities/`                               | Activity list           |
| `/activities/<id>/`                          | Activity detail         |
| `/activities/<id>/map/`                      | Map view                |
| `/activities/<id>/reprocess/`               | Reprocess               |
| `/activities/insights/`                      | Insights dashboard      |
| `/activities/lift-insights/`                 | Lift analytics          |
| `/activities/piste-insights/`               | Piste analytics         |
| `/activities/admin/profiling/`              | Profiling dashboard     |
| `/activities/strava/webhook/<token>/`       | Strava webhook          |
| `/activities/sync_strava/`                  | Manual sync             |
| `/activities/upload/{known,file,status,cancel}/`, `<id>/remove/` | Bulk import requests |

### Trips
| URL Pattern               | View                                |
|---------------------------|-------------------------------------|
| `/trips/`                 | Trip list                           |
| `/trips/<id>/`            | Trip detail                         |
| `/trips/<id>/rename/`     | Rename trip (JSON POST)             |
| `/trips/recluster/`       | Re-cluster all activities (POST)    |

### API (JSON)
- `GET/POST/PATCH/DELETE /api/lift-ride/` — Lift ride CRUD
- `DELETE /api/piste-ride/<id>/` — Delete piste ride
- `GET/POST/PATCH/DELETE /api/season-pass/` — Season pass management
- `GET /api/season-stats/` — Season statistics
- `POST /api/activity/<id>/` — Update activity
- `POST /api/update-strava-description/<id>/` — Update Strava description

`/api/v1/`, for the new client only:
- `GET /api/v1/me` — the signed-in user, with `current_season` by the profile's season start and `polar`: `off` (not set up), `available` or `connected`
- `POST /api/v1/feedback` `{text, page}` — mails the text (1–4000 characters) and `page` (a client path or null) to the owner within the request, with the user's number, commit and browser and the user's address as Reply-To. 204 once the mail backend took it; else 503 `mail_failed` where it can't have gone out, `mail_unclear` where it may have (only the error's type is logged); 5 an hour and 20 a day, failed sends included, staff exempt. A mail server holds the worker for 5 s per step and 10 s in all
- `GET /api/v1/areas/<id>/map` — boundary, lifts and pistes of a covered area, the same for every user; cached per area until the OSM data or an admin edit changes it (direct SQL: up to 24 h), with an ETag. A piste has `piste`, the same for all ways of one whole piste; the importer's placeholder lift name is `null`
- `GET /api/v1/map-config` — base layer (`MAP_TILE_*`)
- `POST /api/v1/imports/files` (multipart `file`: `.gpx`, `.fit`, also `.gz`) — stores one file and queues its import, whatever `BULK_IMPORT_ENABLED`: `{result: queued|duplicate|rejected|deleted|busy, reason, id, day_id}`; only `queued` counts towards `file_upload`, every request towards `file_import_request`. The request is limited to 2.5 MiB, so a large file is sent gzipped (unpacked up to 25 MiB). With `bulk=true` (404 while the setting is off) it also takes `strava_activity` (digits), `title` and `sport_type`, waits its turn and counts towards `file_import`; any of the three without `bulk` is 422
- `POST /api/v1/imports/known` (`{strava_activities}`, at most 2,000 → `{imported, deleted}`; `file_import_request`) and `POST /api/v1/imports/cancel` (→ `{cancelled}`: the waiting bulk files; days stay). Both 404 while `BULK_IMPORT_ENABLED` is off. The names avoid `_id`, which the cross-user walk reads as ids of our own rows
- `web/src/import/archive.js` and `queue.js` are copies of `static/js/utils/activity-archive.js` and `upload-queue.js` (a test holds them equal; change both) until the current page is gone
- `GET /api/v1/imports` — `bulk` (the setting), counts and `newest_day_id` over the files that wait or finished in the last 48 h, and at most 50 `files`, failed and attached first: `{id, name, state, reason, sent_at, day}`. A single file pending longer than `PENDING_STALE_MINUTES` is `failed`
- `DELETE /api/v1/imports/<id>` — removes a file, never a day: 204, or 409 `busy` / `is_day`
- `reason` is a code, never the stored text (`api/imports.py: MESSAGES`): `wrong_format`, `no_track`, `no_elevation`, `too_large`, `known`, `deleted`, `busy`, `failed`
- `GET /api/v1/strava` — `connected`, `can_connect` (a Strava app is set up), `first_import_days` (`FREE_TIER_MAX_SYNC_DAYS`; null with a daily allowance or active premium), `last_synced`, `sync: {state, total, ok, failed, skipped, reason, resume_at}`, `history`, `may_write`, `may_read_private` and `missing` (`read`, `write`, `private`: what Strava did not grant at this session's last sign-in or connect), `days` (ski days made from Strava) and `removing` (their removal is under way); never a token, Strava id or name, and no call to Strava
- `DELETE /api/v1/strava` — removes every Strava link and token, then revokes at Strava (`activities/strava_link.py: disconnect`, shared with the current page); days stay, unless `?days=true` (see [Deleting the days of a source](#deleting-the-days-of-a-source)). `{revoked}`: false if Strava may not have heard of it, null if nothing was linked. 409 `no_way_in` without a confirmed address, 503 `busy` if the rows stay locked; both change nothing. `GET` also has `has_password` and `can_sign_in` (confirmed address)
- `PATCH /api/v1/strava` `{may_write, may_read_private}` (at least one) — 204. `true` only marks the session, so that the next connect asks Strava for writing or private activities (409 `not_connected` without a link); the setting goes on when Strava then grants it. `false` switches it off at once. What was granted is the `scope` of Strava's way back (`activities/strava_link.py: note_granted`). Without `scope` the setting stays. A signed-out sign-in that grants less than what is switched on keeps the token held so far if Strava still refreshes it (`keeps_old_token`). A cancel at Strava, or a connect started elsewhere, forgets what was asked for (`core/strava_urls.py`), and so does asking for the other permission alone
- `POST /api/v1/strava/sync` — queues a sync of new activities: 204, 409 `not_connected`, 429 with `Retry-After` (`strava_sync`, shared with the current pages), 500 if it can't be queued (the allowance is given back)
- `GET /api/v1/polar` — `{connected, connected_on, last_looked_on, reconnect, history_running, history_from, days, removing, first_import_days}` (`history_running`: older days are still to come; `history_from`: how far back all is imported, null at first; `days` and `removing` as for Strava; `first_import_days`: how far back connecting imports, null for all); `POST /api/v1/polar/connect` → `{url}`, the address at Polar to send the browser to; `POST /api/v1/polar/look` `{reason}` — queues a look for new days, 204: `opened` only if the last one is 30 minutes ago, `button` with a limit (429 with `Retry-After`, also while Polar takes no requests; `polar_look`); 409 `not_connected`, also with `reconnect`; `DELETE /api/v1/polar` — 204, the connection goes, days stay, unless `?days=true`. All 404 while Polar isn't set up (see [Polar](#polar))
- `GET /api/v1/areas?q=&season=` — covered areas the user visited or holds a pass for, newest visit first, with ridden and total lifts and whole pistes (in the total with at least one counted way; ridden once more than half of the length of its counted ways was, counting each way once over all days of the period), and `pistes.share`: the ridden percentage of the length of all counted ways of those pistes, also outside the area, so that a partly ridden piste adds what was ridden (rounded down, at least 1 once anything is ridden, 100 only with every way, null without a counted piste); without `season`, `on_pass` leaves out network members that left before today; with `q` (2–100 characters after trimming), the first 25 covered areas whose name has the text, ignoring case, accents and typographic apostrophes: names that begin with it first, then those with a word that does, by name inside
- `GET /api/v1/areas/totals?season=` — ridden and total lifts and whole pistes over the areas of `/areas` (without `q`), each line once also where it lies in several areas (also a piste with parts in two areas that share no way), `pistes.share` as above over all of them, and `passes`: `[{name, area_ids, lifts, pistes}]` by name, one entry per network or single area on a pass; a pass without a covered area has 0 of 0
- `GET /api/v1/areas/most-ridden?season=` — `lifts` and `pistes`, each `{items, unnamed}`: the ten ridden most over all areas (`api/most_ridden.py`): lifts by rides (`count`), then days, then lowest id; whole pistes by `metres`, then runs (`count`), days and lowest id. A run is a lap, which counts once, whichever and however many counted ways of the piste it has; its metres are the stored lengths of its different counted ways with a ride (a way twice in a lap counts once, a way skied in part in full), not the whole piste; `metres` is whole metres; `days` are activities, as on the line's own page. `area` is the covered area of the line with most of those days (then the lowest id) and `id` of a piste a way inside it, for the link; a `gone` line has no page and names the area of most of its days; no such area: null. Lifts of types the user leaves out, lifts without a name and pistes without a name and number are left out; `unnamed` says that one without would have been listed. A piste has `lon` and `lat` to one decimal, for the colour of its grade
- `GET /api/v1/areas/next?date=YYYY-MM-DD&season=` — by name, the areas that a pass covers on `date` (`SeasonPass.covers_day`), or the visited ones when `on_pass` is false, with the figures of `/areas` and `passes`: `[{name, max_days}]`; `upcoming` is the next pass that starts later, `unmapped` counts the areas left out (not covered, or no lift for this user); `season` only limits what counts as ridden and visited
- `GET /api/v1/areas/<id>/ridden?season=` — `lifts` the user has ridden, with first date and ride count; `pistes`: `[{id, share, started, first_ridden}]` per whole piste with a ride (`id` is the map's `piste`, the lowest way of the piste inside the area; `share` in whole percent, rounded down, at least 1; `first_ridden` is the day the share passed half, null up to half); `piste_share`, the area's `pistes.share` of `/areas`; and the user's excluded lift types
- `season` is `YYYY-YYYY`; missing or empty means all time, which needs premium features (403 `plan_limit`)
- `GET /api/v1/seasons` — `{seasons}`: the labels of the seasons with at least one ski day, newest first, each day in the season whose bounds contain its start, as the `season` filters count it; without premium features only the current one. The select of "Areas", of an area and of "Most ridden" offers the earlier ones; its choice is `?season=` in the address (`this` or a label), which the page of a lift or piste reads too
- `GET /api/v1/recap?season=YYYY-YYYY` — one season (`/app/season`): `{season, first, last, days, new, areas, days_without_area, lift_rides, descent, distance, best, seasons}`. Ski days are local dates; `areas` (`{id, name, page, days, new, first_time}`, most days first) go by the area a day is assigned to; `page` false: not covered, so no page; `first_time`: no earlier day there. A day belongs to a season as in `/seasons`. `best`: `[{kind, value, date, day_id, area}]`, the record ski day for `lift_rides`, `pistes` (whole pistes with a counted ride, each once a day), `new` (lifts and pistes) and `descent`; all recordings of a date count together, those still being analysed not; the earlier date at a tie, 0 left out, none with fewer than two ski days; `day_id` is the recording of that date with the most of it. 403 `plan_limit` outside the plan
- `GET /api/v1/recap` without `season` — all time (`/app/season?season=all`; 403 `plan_limit` in a limited plan): as above with `season`, `new` and each area's `new` and `first_time` null, and `seasons`: `[{season, days, months: [{month, days}]}]`, newest first; `days` is their sum. What is ridden in all comes from `/areas/totals`. It reads ids and counts, never a row per ride (`days.new_by_activity`)
- `GET /api/v1/recap/cost?season=YYYY-YYYY` — what the ski days of a season cost: `{per_day, reason, from_lowest, passes, tickets, pass_ids, unused_pass_ids, days, ticket_days, unpriced_days, days_without_area}`. Every pass with a counted day in the season at its full price, and one day ticket per date no pass covers, divided by the ski days with an area. Only day-ticket prices the user entered count. `per_day` is null with `reason` `missing`, `currencies` or `two_seasons`; `from_lowest`: another area of a ticket day has a higher general price, or none in that currency, so it is "at least". No all time. The app doesn't store it on the device
- `GET /api/v1/days?season=&area_id=&lift_id=&piste_id=&page=` — the user's ski days (one per activity), newest first; `lift_id` keeps the days with a ride on the lift, `piste_id` those with a counted ride on any way of the same whole piste (an unknown id gives an empty list); each row with area, device, lift rides and how many lifts and named pistes were new; without premium features only the current season, also when `season` is missing
- `GET /api/v1/days/<id>` — one day: runs in order with lifts and pistes, new ever and new this season, other areas, device, badges with their text, the day's trip (`{id, name, areas, days}` or null) and season pass; `recorded: false` marks a lift without a track point near it
- `GET /api/v1/trips` — all trips, newest first, not paged: `id`, `name` (null while automatic), `areas` in the order visited, `start`, `end`, `season` (of the first day), `days` (ski days: two recordings on a date are one) and `descent` in metres; without premium features only days of the current season count, and a trip without one is left out
- `GET /api/v1/trips/<id>` — that row plus `lift_rides`, `new` (lifts and pistes first ridden on the trip) and `rides`, its rows of `/days`, newest first; another user's trip or one without a listed day is a 404
- `PATCH /api/v1/trips/<id>` `{"name": …}` — 1 to 200 characters after trimming; `null` gives the automatic name again. Takes the lock of the clustering (`activities/trips.py: rename_trip`), so it waits for one that is running. Ids of trips aren't stable: of two that grow together one is gone
- `GET /api/v1/days/<id>/map` — the simplified track, cut at recording gaps, and the lines ridden
- `GET /api/v1/passes` — the user's season passes, newest first, each with its `area_id` or `network_id` and `verdict` (`cost/verdict.py`): `state` is `paid_off`, `open`, `not_paid_off`, `unpriced`, `no_days` or `not_started`. A ski day counts for one pass (single area before network, then earlier start; a member's `max_days` applies) and is compared with one full-day `TicketPrice`, the user's own before the general one; no currency conversion, and a missing price is reported, never assumed. No premium check
- `POST /api/v1/passes`, `PUT` and `DELETE /api/v1/passes/<id>` — `{area_id or network_id, price: {amount, currency}, valid_from, valid_until}`, dates 1990 to 2100, any existing area or network. A `POST` equal to an own pass in target, dates and price returns its id with 200, else 201; an unchanged `PUT` saves nothing, so nothing is recalculated. Codes at the body: `one_target`, `end_before_start`. Another user's id is a 404; limit `cost_write` (`cost/passes.py`). No premium check
- `GET /api/v1/networks` — all networks by name with `areas`, the members today or later; the same for every user
- `GET /api/v1/passes/<id>` — that row plus `days` (newest first: date, areas, `day_ids`, `ticket` in the pass's currency or `other_ticket` in another, `source` `own` or `listed`, `pays_off`) and `other_days` (dates it covers too that count for another pass); another user's id is a 404
- `GET /api/v1/ticket-days?season=` — the days with an area that no pass could take (none covers it, or each that does has used up `max_days`), with `totals` per currency, `unpriced_days` and `days_without_area`. Without a `season` all time, whatever the plan; an earlier season is 403 `plan_limit` without premium
- A day of `/passes/<id>` and `/ticket-days` has its `season`, and each area of it the known `price` for the date and whether it is the user's `own`
- `PUT /api/v1/ticket-prices/<area_id>/<season>` `{"amount": "67.50", "currency": "CHF"}` and `DELETE` — the user's own full-day price of an area for a whole season, in any season whatever the plan; general prices and other users' rows never change. Own rows that reach beyond the season keep their days outside it; own prices inside it are replaced for good. 204 also when nothing changes; limit `cost_write`
- One assignment (`api/passes.py: SkiDays`) serves these, `/passes` and `season_pass`/`season_pass_id` of `/days/<id>`. A date counts for one pass, whole: activities there in an area another pass could also take stand with it. The one ticket of a date without a pass is the CHF one if there is one, else the first currency by code
- A lift or piste is new on the day of the user's first ride on it, by the day's start time (not the import order), computed on each request. A piste is new once more than half of the length of its counted ways was ridden. One with neither name nor number is new only if those ways are at least 250 m long in all, and if not more than half of that length was ridden before (for "first this season": before in that season), on its own ways or on the same ground: of two ways without a name and number, one gone before the other was drawn, a ride on one counts for the metres of the other within 15 m of it, from 50 m on (`osm.piste_groups.redrawn`), by the start of the day and in both directions. Which OSM ways are one piste is one rule for the whole map (below), read by the day, the area map and page and the totals. A day's season is the one whose bounds (profile time zone) contain its start. Without premium features, another season's day is 403 `plan_limit`; the flags still use the whole history

### Which ways are one piste

OpenStreetMap cuts a piste into several ways, and may draw it as a relation: the import gives the ways without a name and number those of the relation (the shortest, if several), except of a special run made of other pistes (`osm/piste_relations.py`). Of the types downhill and connection, two ways are one piste if (`osm/area_map.py`: the constants and `join_pistes`):

1. they have the same grade and label (name, else ref) and are at most 2 km apart, or the same ref, only one of them a name, and at most 50 m apart;
2. they touch (5 m), have the same number (ref that starts with a digit, after at most two letters) and grade and different names, neither a fun park or timed track, and each whole piste has no other number;
3. they touch, have the same name, not only a number, and different grades;
4. one has no label and touches labelled ways of its grade that are all one piste (unlabelled ways that touch form a group first).

Rules 2 to 4 only join map pistes (not freeride, not groomed "backcountry"). The grade shown is that of the longest way, of two as long the harder.

A piste with labelled ways in less than a quarter of its length, or in none, is then split (`split_unnamed`): the labelled ways stay one piste, and unlabelled ways stay together only where one goes on into the next in the direction drawn (only two ends there, or else the straightest, up to 60°).

`osm/piste_groups.py` groups the whole map once per map version (task `build_piste_groups_task`, about half a minute) and keeps it in the cache (`zz-piste-groups`), with the ways that share ground for "new" (`redrawn`). Without an entry for this version and `RULE` (raise it when a rule changes), a walk from the asked ways gives the same answer, only slower, and the task is queued once. Gone ways are in neither: those a user has ridden join by label only (rule 1), for that user, and their numbers count for nothing.

The kept grouping never expires: a data migration that changes pistes must call `topology.bump_map()`, or days and totals stay old until the next import.

### OSM Admin
- `POST /osm/admin/sync-osm-api/` — Sync from Overpass API
- `POST /osm/admin/sync-osm-file/` — Sync from OSM file
- `GET /osm/skiarea-autocomplete/` — Ski area autocomplete

## Pass networks kept in files

A network with a file `osm/networks/<slug>.toml` is changed in that file only: the admin keeps its price and offers editable and refuses changes to its name and areas, as do the upload, "assign" and `init_networks`. A network without a file is edited as before. The repository is public: facts only.

```toml
name = "Example Pass"
former_names = []        # the network is found by these too, ignoring case, and renamed
first_day = 2026-11-01   # what is stored for earlier days keeps its areas and days
never_members = [123]    # OSM ids of areas that can never have been on the pass: all their rows go
[[list]]
from = 2026-11-01        # the first list starts on first_day; each list ends the one before, the newest has no end
source = "https://example.org/list"
read = 2026-12-26        # when the source was read
note = "3 days shared by five areas"
areas = [
  { osm = 456, area = "Our name", entry = "Name on the list" },
  { osm = 789, area = "Other", entry = "Partner", days = 3, from = 2026-11-01, to = 2027-04-30 },
]
open = [{ entry = "Not matched", why = "no outline" }]
```

Several areas for one entry share the `entry`; one area for several entries stands once, the entries joined with "; ". "Winter only" needs `from` and `to`: days are judged by dates alone.

**Loading** (`osm/network_files.py`) writes only the differences. A network that is unknown here is created; an area that is unknown is left out and logged. An area that is on the map only as a relation, without an outline, loads like the others; if several relations hold the same lifts, list all of them, as a day goes to any one (the lists for people show only the joint one). If an outline is the same place (`osm/same_areas.py`), the relation is left out and logged with the outline's id: the days go to the outline, so list that. The stored rows of the relation then stay as they are: its `days`, `from`, `to` and every later list, also one it is no longer on, are ignored (`networks check` shows these terms). Two networks of a file's names skip that file. Stored costs of those with such a pass are recalculated; no badge run.

**Every map import** ends with such a load (`update_places_task`), so an area or outline that it brings counts without a migration. It then queues the costs of everyone with a pass of a file's network, changed or not, which makes up for a queue that was down.

**After every change of a file** add a data migration, or the tests fail (they compare the digest of all files with the newest one):

```python
from django.db import migrations

from osm.network_files import load

NETWORK_FILES_DIGEST = "..."  # python3 manage.py shell -c "from osm.network_files import digest; print(digest())"


class Migration(migrations.Migration):
    dependencies = [("osm", "<the newest one>"), ("cost", "<its newest one>")]
    operations = [migrations.RunPython(lambda apps, schema_editor: load(apps), migrations.RunPython.noop)]
```

**Before a merge**, on a [cleaned copy of the production database](#running-it-on-a-copy-of-the-production-database): `python3 manage.py networks check` (unknown areas, areas that count as a relation, those left out for an outline and its id, names that differ, rows that would change) and `python3 manage.py networks report [--user ID]` (loads, compares and rolls back; per user days per pass and without one, pass state, stored costs, areas on a pass and network badges, before and from the first day). The report holds locks: never run it on production. It prints counts only; `--names` adds names and e-mail addresses, for your own terminal. `networks load` does what the migration does.

## Common Development Tasks

### Database Migrations

**Always activate venv first when running outside Docker!**

```bash
source venv/bin/activate
python3 manage.py makemigrations
python3 manage.py migrate
```

After a promotion, `migrate` itself recomputes stored lengths and queues the rebuild of drifted pistes (`osm` 0022, 0023); `recompute_piste_lengths` and `refresh_piste_geometry` stay for ad-hoc use. The queued rebuild starts 10 minutes later and reads only the outdated pistes: finding them among 100,000 takes about 1 s, and each 10,000 rebuilt adds about 30–70 s. It takes no "update segments" lock: after a deploy that applies 0023, don't start a manual "update segments" until the worker log is quiet.

### Reprocess Activities

```bash
python3 manage.py reprocess <user_id>              # Re-sync all of a user's activities from Strava
python3 manage.py reprocess <user_id> --segments   # Only recalculate their piste segments
```

**Background reprocess of every activity** (`activities/reprocess_campaign.py`): `MIGRATION` there names `activities` 0037 (0031 no longer starts it). To start another one, ship a new, empty `activities` migration and put its name in `MIGRATION` (the cache keys carry the name, so nothing is left over): it then starts once, about 10 minutes after that migration is applied, on a tick of `scheduled_strava_sync`, with no manual step. What follows describes a running one.

- It redoes every activity last processed before the migration time plus 10 minutes. On manually corrected activities only the pistes of runs where nobody changed one are matched again and rides on redrawn lifts moved; activities without a source are skipped. Activities that workers import during those 10 minutes are synced a second time; that costs quota but is harmless.
- Strava activities are queued a minute apart. It waits while Strava usage is at 50 % of the 15-minute limit or 60 % of the daily limit. It never updates Strava descriptions. Failures are logged and not retried at once: at the end the campaign goes once more over pending days that have a source (a lost or failed task), and then logs what is left.
- **Stop switch:** turn off both `enable_scheduled_sync` and `enable_webhook_sync` in Strava Sync Settings. Up to 10 activities that are already queued still run. Turning one of them on again resumes where it stopped. It never runs with `DEBUG` on.
- The worker log ends with "Reprocess campaign: done" and the totals.

### Compare Parser Results (`compare_parse`)

Re-runs the parser on stored activities, always rolls back, and writes `<output>.csv` and `<output>.json` with the
reference figure, the new figure and the delta per activity.

```bash
python3 manage.py compare_parse <output> [--user ID] [--since YYYY-MM-DD] [--source strava|upload] \
    [--limit N] [--baseline earlier.csv] [--strava-cache DIR]
```

- The reference is what is stored now or, with `--baseline`, the new figures of an earlier run.
- A day can be re-run from a stored file or, for a Strava day, from `DIR/<strava_id>.json` (`--strava-cache`), which
  goes through the Strava import path and wins over an attached file (`track` = `strava_cache`).
  Cached days that are neither ski nor snowboard are `skipped` / `not_ski_or_snowboard`. A Strava day with neither is `skipped` /
  `strava_no_local_track`. Manually modified days are skipped too.
- `fetch_strava_tracks DIR --user ID [--after YYYY-MM-DD] [--wait]` writes that cache and is the only step that goes
  online (read requests only). It skips files it already has. At the rate limit it stops, or sleeps with `--wait`.
- Attached files and Strava streams are different recordings, so read each `track` separately (`by_track`).
- Stored figures come from mixed parser versions. Comparing runs (below) separates the effect of new OSM data from
  that of parser changes.
- The CSV holds activity ids and lift names, which show where someone skied. It stays on your machine: the output
  path must be outside the project.

#### Running it on a copy of the production database

Only when real days are needed: otherwise use the synthetic data of `seed_demo_account` ("New client" above). A dump
holds personal data. Work in a **fresh clone** of the repository (`pgdata/` lives inside it, so deleting the clone
later removes the data), with your usual dev stack stopped.

0. **Before the restore**, in your own local setup (the one with your Strava connection), cache your Strava days.
   The files hold GPS tracks and go into `strava/` in the output directory, outside the clone:
   ```bash
   mkdir -p -m 700 ~/slopelog-compare
   python3 manage.py fetch_strava_tracks ~/slopelog-compare/strava --user <id> --wait
   ```
   If that setup runs in Docker, mount the directory, or the files stay in the container:
   ```bash
   docker compose run --rm --user "$(id -u):$(id -g)" -v "$HOME/slopelog-compare:/compare" web \
       python3 manage.py fetch_strava_tracks /compare/strava --user <id> --wait
   ```
   `<id>` is your user id in that setup; files are matched by Strava activity id. Three requests per activity means
   about 30 activities per 15 minutes; `--wait` sleeps through the limit. Without it the command stops, and a later
   run carries on where it left off.

1. Create `.env` with local values only: `DJANGO_SECRET_KEY`, `POSTGRES_PASSWORD`, `DATABASE_USER=django`,
   `DATABASE_PASSWORD` (same as `POSTGRES_PASSWORD`), `DATABASE_HOST=db`, `DATABASE_PORT=5432`,
   `DATABASE_NAME=compare_copy`, `REDIS_URL=redis://redis:6379/0`. **No `SMTP_*` or `MAILGUN_*`**, no Strava
   credentials. Never start `beat` or `web`, so do not run a plain `docker compose up`.
2. Take a dump **for tests**, which leaves out the rows of the tables with sign-ins, tokens and sessions (a backup is
   complete and is another file), and restore it. `pg_dump --version` must say 16, like the container: the `pg_restore`
   there may not read the file of a newer one. `SOURCE_DATABASE_URL` is the connection string of the source database,
   from the page of whoever hosts it (or of your tunnel to it). Run this line **alone**, paste the string and press
   Enter: nothing is shown, and it doesn't end up in the shell's history.
   ```bash
   read -rs SOURCE_DATABASE_URL
   ```
   Then the rest:
   ```bash
   mkdir -p -m 700 ~/slopelog-compare
   pg_dump --format=custom --no-owner --no-privileges --file="$HOME/slopelog-compare/tests.dump" \
       --exclude-table-data='account_*' --exclude-table-data='socialaccount_*' --exclude-table-data='mfa_*' \
       --exclude-table-data='django_session' --exclude-table-data='django_admin_log' \
       --exclude-table-data='django_cache_table' --exclude-table-data='core_datadownload*' \
       --exclude-table-data='activities_polarconnection' --exclude-table-data='activities_ignoredsource' \
       --exclude-table-data='activities_stravasyncsettings' "$SOURCE_DATABASE_URL"
   unset SOURCE_DATABASE_URL
   docker compose up -d db redis
   until docker compose exec -T db pg_isready -h 127.0.0.1 -U django; do sleep 2; done
   docker compose exec -T db createdb -U django compare_copy
   docker compose exec -T db pg_restore --no-owner --no-privileges -U django -d compare_copy < ~/slopelog-compare/tests.dump
   ```
3. Clean it before running anything else, also before `migrate`. `<id>` is your user id in production:
   ```bash
   docker compose run --rm web python3 manage.py clean_copy compare_copy --keep-user <id>
   docker compose run --rm web python3 manage.py migrate
   ```
   The name has to end in `_copy`. The command deletes every other user with their days, empties the tables above and
   removes names, e-mail addresses, passwords and the dates of sign-ins and memberships.

   `--keep-all-days` instead of `--keep-user` keeps everybody's days, for a rehearsal of all of them. Tracks, heart
   rates, the dates of days and imports, prices and uploaded files stay as they are, **and a file can hold its author's
   name and e-mail address**: the comparisons check the file, so it can't be changed.

   The command refuses on the cloud, with a database host that isn't local, with another database name than the
   settings', and when it finds a table, a text, JSON or binary column or a column without a model that it doesn't know.
   Drop a column that is left over from an experiment; list any other in `core/management/commands/clean_copy.py`. After
   a refusal nothing has changed.

   The days that are kept are real, so **never share the copy**. To move it to another computer of yours, take a new
   `pg_dump` of the cleaned copy: the database files (`pgdata/`) and the first dump still hold the old values.
4. Run A, the current parser on the OSM data in the dump. The output directory is mounted from outside the clone:
   ```bash
   mkdir -p -m 700 ~/slopelog-compare
   compare() { docker compose run --rm --user "$(id -u):$(id -g)" -v "$HOME/slopelog-compare:/compare" web \
       python3 manage.py compare_parse "$@"; }
   compare /compare/A --strava-cache /compare/strava
   ```
5. Import current OSM data. `refresh_piste_geometry` builds no missing segments (`update_segments` does) and may queue work for the worker: wait until its log is quiet.
   ```bash
   docker compose up -d worker
   docker compose run --rm web python3 manage.py download_osm
   docker compose run --rm web python3 manage.py parse planet_pistes-osmium.osm
   docker compose run --rm web python3 manage.py recompute_piste_lengths
   docker compose run --rm web python3 manage.py refresh_piste_geometry
   docker compose logs -f worker
   ```
6. Run B, the effect of the new OSM data:
   `compare /compare/B --baseline /compare/A.csv --strava-cache /compare/strava`
7. After the parser changes are merged, update the clone, rebuild (`docker compose build`), migrate, and run C,
   the effect of those changes:
   `compare /compare/C --baseline /compare/B.csv --strava-cache /compare/strava`
8. Delete everything: `docker compose down -v`, then the clone (including `pgdata/`, which may need `sudo`),
   the dump file and `~/slopelog-compare` (it includes the Strava cache). Share only aggregate figures, never the CSV.

### Baseline of Checked Days (`baseline`)

Days you have checked by eye, frozen in a file. After a parser change, one command says how many of them changed and
how well lifts and pistes still agree. It runs in a shell on the cleaned production copy (steps 1–3 above).

```bash
python3 manage.py baseline freeze <file> --user ID [--days D|D..D ...] [--replace]
python3 manage.py baseline check <file> --user ID [--strava-cache DIR] [--aggregate]
```

- **Take the dump before a promotion that reprocesses**, and freeze from it: reprocessing replaces the stored rides
  you checked.
- `freeze` adds the stored rides of the activities on those local dates. Existing entries stay, except that every
  manually modified day is refreshed, also without `--days`: correct a wrong day in the app, take a new dump and run
  `freeze` again. `--replace` also overwrites the other entries of the given days.
- Entries are keyed by source (`strava:<id>` or `file:<sha256>`), so they survive reprocessing, restores and new
  activity ids.
- `check` re-parses every entry, rolled back, corrected days included. It prints unchanged, changed and not checked
  days, precision and recall for lifts and pistes with the counts behind them (rounded down, so 100% means all), and
  the same for days with two lifts in a row and no piste between. Read "not checked" too: those days say nothing
  about the parser. `--aggregate` leaves out the changed activity ids.
- Strava days need `--strava-cache` (see `fetch_strava_tracks` above), otherwise they are not checked, or are parsed
  from an attached file, a different recording. `check` prints how many days were parsed from another source than
  their key's. **Use the same `--strava-cache` for both runs.**
- OSM data changes the result as well: run `check` on the old and on the new commit **with the same OSM data**, and
  compare the two.
- The file shows where someone skied. It stays on your machine, outside the project (the command insists) and
  **outside `~/slopelog-compare`**, which step 8 deletes. Step 8 also deletes the Strava cache there: keep it for
  later checks, or fetch it again. With Docker, mount the baseline's own directory:
  ```bash
  mkdir -p -m 700 ~/slopelog-baseline
  docker compose run --rm --user "$(id -u):$(id -g)" -v "$HOME/slopelog-baseline:/baseline" \
      -v "$HOME/slopelog-compare:/compare" web \
      python3 manage.py baseline check /baseline/days.json --user <id> --strava-cache /compare/strava
  ```

### Measure Import Cost (`measure_import_cost`)

Prints what imported activities take up: table and database sizes, stored bytes, track points and parse time per
activity, upload sizes, and time per parser operation. It only reads and prints aggregates, with no ids or names.

```bash
python3 manage.py measure_import_cost [--split 2030-01-31T18:00]
```

`--split` (UTC) shows the operation table for parses before and from that time, e.g. before and after a promotion.
Operations nest, so use the "parser seconds per parse" line rather than adding them up.

To measure on production, use the background reprocess after a promotion as the batch:

1. On any day without new activities, note the hosting usage per service, and again 24 hours later.
2. Just before promoting, note the usage per service and the time (UTC).
3. When the worker log says `Reprocess campaign: done`, note the usage, the time and `processed=`.
4. In a shell on a production service: `python3 manage.py measure_import_cost --split <time from step 2>`.
5. Post the three readings and the output on the planning issue.

If no reprocess follows the promotion (none does while `MIGRATION` is `None`), upload 50 files on an idle day and use them as the batch.

### Download OSM Data

```bash
python3 manage.py download_osm                   # worldwide piste extract, into the current directory
python3 manage.py parse planet_pistes-osmium.osm
```

In the app, staff start the import on `/osm/admin/`; it runs as `osm.tasks.parse_osm_file_task`. A cache lock lets only one import run at a time: a second one logs a warning and stops. The task has a soft limit of 2 h, which records the run as failed ("time limit"), and a hard limit 10 minutes later. A killed run can't release the lock, so it blocks new imports until the lock expires, 2 h 20 min after the start. The same page shows the last run and the last successful run: state, phase and progress, duration, counts and the worker's peak memory (the maximum since the worker process started, not of that run alone). The commands above take no lock and record no run.

No row of a lift or piste is deleted. After the last way the import sets `verified_on` of all lifts and pistes in the file to one time; those with an older one are gone from OSM (`osm/history.py`). An aborted run changes no date. If the file holds less than 80 % of the lifts or of the pistes that are not gone, nothing is confirmed: the worker logs a warning `No lifts or pistes confirmed` with the numbers of both, and the staff page shows `done (no lifts or pistes confirmed)`. Rows stored before dates were kept got `verified_on` 1 December 2025, or their `created_on` if later (`osm` migration 0024).
A way retagged to a type that is never a ski lift (`disused`, `goods`, `no` and the others of `GLOBAL_EXCLUDED_LIFT_TYPES`) does not change a stored lift of another type: its type, name and stations stay for old days, and it counts as gone.
After each import the rides on a gone lift that was redrawn (`history.replacements`) move to the new lift, also on manually corrected days (`activities/redrawn_lifts.py`; a day that is busy waits for the next import). Then the days of a ski area without a boundary, or with an outline that is gone, move to the named outline on the map that is the same place (`osm/same_areas.py`), with their cost and value; a day stays if a season pass covers it only at the old area (`activities/area_moves.py`). Network memberships are not added: one INFO line lists those that lack the outline (ids).

Last, and also after an import of relations alone, `osm.tasks.update_places_task` (`osm/places.py`, ADR-0015) sets each area's `country` and `region` from the stored outlines (`osm/boundaries`, loaded again if the table is empty), its `lift_count`, and `counted_since`: since when it counts for badges in its region. No outside service is asked. Areas with `place_fixed` keep country and region; staff tick it to correct them. Only changed rows are written, and everyone with days in an area whose country changed gets their costs recomputed. The first run is queued by migration `osm` 0028 and, until one has succeeded, by every worker at its start.

An outline is gone if the areas pass no longer finds it: all outlines of a file are dated together after that pass, and not at all if the file holds under 80 % of those on the map (one ERROR line). Where several outlines could be meant, the one on the map comes before a gone one, a named one before an unnamed one, then the lowest id. A new day takes the outline on the map around its start, else the successor of a gone one (or the gone one without a successor), else the area of the nearest lift or its successor.

### Update Piste Segments

```bash
python3 manage.py update_segments
```

The command builds the segments of every downhill piste, which takes hours on the whole world. Only the debug maps read them, so `osm.tasks.update_piste_segments_task` for all pistes (queued after an import, and from `/osm/admin/` without an id) only refreshes outdated piste lines and the segments that already exist. With a way id on that page it also builds that piste's missing segments.

### Run Performance Benchmarks

```bash
python3 manage.py performance_benchmark
```

### Test Strava Integration

```bash
python3 manage.py test_strava              # Test connection
python3 manage.py test_strava print        # List activities
python3 manage.py test_strava <id>         # Test specific activity parsing
```

### Run Tests

```bash
python3 manage.py test                     # All tests
python3 manage.py test activities          # App-specific
python3 manage.py test --keepdb           # Preserve OSM data between runs (recommended)
python3 manage.py test --parallel         # Parallel execution
```

`manage.py test` refuses connections to other hosts (`core/network_guard.py`; not UDP `sendto`, `gethostbyname` or child processes), so patch the call.

Log lines of a test are shown only if it fails, below its traceback (`core/test_runner.py`), so a green run does not show a new warning either; only a date without a time zone in a query fails its test. To see every line, add `--testrunner django.test.runner.DiscoverRunner`; with `--debug-sql` or `--pdb` they show too, except with `--parallel`.

### API v1 schema

The schema of `/api/v1/` is committed as `api/schema/v1.json`, and a test fails when it differs from the code.
Regenerate it after changing an endpoint or its types, and when a `django-ninja` or `pydantic` bump fails that test:

```bash
python3 manage.py export_api_schema
```

### Collect Static Files

```bash
python3 manage.py collectstatic --noinput
```

### Access Django Shell

```bash
python3 manage.py shell
```

## Configuration

### Environment Variables

**Note:** Environment variable names in `settings.py`:
- `DJANGO_SECRET_KEY` (not `SECRET_KEY`)
- `DJANGO_DEBUG` (not `DEBUG`)

**Database:**
- `DATABASE_URL` — PostgreSQL+PostGIS connection string

**Redis:**
- `REDIS_URL` — Celery broker and Django cache backend

**Django:**
- `DJANGO_SECRET_KEY` — Django secret key
- `DJANGO_DEBUG` — `True` or `False`. Debug switches apply on this computer only: on the cloud (see "HTTPS" below) `DEBUG` and Silk are always off, and each process names an ignored variable at start. `LOG_LEVEL=DEBUG` works everywhere
- `ALLOWED_HOSTS` — Comma-separated allowed hosts
- `CSRF_TRUSTED_ORIGINS` — Comma-separated trusted origins

**HTTPS** (for the web service; change a variable and restart it):
- `SECURE_COOKIES` — `true` or `false`: whether the session and CSRF cookies go over HTTPS only. Default: `true` on the cloud, else `false`. Empty or misspelt values keep the default
- `SECURE_HSTS_SECONDS` — how long browsers insist on HTTPS after an HTTPS answer; `0` sends nothing. Default: `3600` on the cloud, else `0`. Negative values, text and anything above `31536000` (one year) keep the default. No subdomains, no preload
- "On the cloud" means `RAILWAY_PROJECT_ID` is set or `RENDER=true`. DEBUG plays no part (and is always off there). A local copy that carries one of the two and is used over plain HTTP needs `SECURE_COOKIES=false`
- The app does not redirect to HTTPS (a plain-HTTP health check must keep answering 200). The hosting edge does: before the first deploy with these settings, open `http://` for every domain of the web service and check that the address turns into `https://`. Without the redirect nobody can sign in over HTTP
- Longer HSTS, in steps, once each has run without trouble: `3600`, then `604800`, then `31536000`. While it lasts, a browser does not let anyone click past a broken certificate
- The way back: `SECURE_COOKIES=false`, `SECURE_HSTS_SECONDS=0`. Cookies change at once; browsers forget HSTS after at most the last length sent to them (they learn the `0` sooner if they visit)
- CI runs `check --deploy` with cloud-like settings and fails on any security warning that `SILENCED_SYSTEM_CHECKS` does not list

**Staff sign-in** (see [Staff sign in with a second factor](#staff-sign-in-with-a-second-factor)):
- `STAFF_SECOND_FACTOR` — `true` or `false`. Default: `true` on the cloud, else `false`. Empty or misspelt values keep the default. For the web service; restart it after a change

**Strava:**
- `STRAVA_CLIENT_ID`, `STRAVA_CLIENT_SECRET` — set both for web **and** worker, with the same values, and restart both after a change
- `STRAVA_CLIENT_SECRET` is read from the environment for sign-in, connecting, refreshing, disconnecting and account deletion (`core/strava_app.py`). The social application's row and its links stay; without the variable the row's value is used, and on the cloud each process logs one warning when it does so

**Polar** (see [Polar](#polar)):
- `POLAR_CLIENT_ID`, `POLAR_CLIENT_SECRET` (default empty: off) — set both for web, worker and beat, and restart all three. Empty them only before the first connection or after `remove_source_data polar --apply` ([If Polar's agreement ends](#if-polars-agreement-ends)): without them the privacy page says nothing about Polar, while its data stays stored

**Email (Mailgun):**
- `MAILGUN_API_KEY`
- `MAILGUN_SENDER_DOMAIN`
- `DEFAULT_FROM_EMAIL`

**Email (SMTP fallback):**
- `EMAIL_HOST`, `EMAIL_PORT`, `EMAIL_HOST_USER`, `EMAIL_HOST_PASSWORD`, `EMAIL_USE_TLS`

**Error reports** (see "Error reports by e-mail" under Logging):
- `ERROR_REPORT_EMAIL` (default empty: off) — set it for web, worker and beat, and restart all three

**Status address** (see "Status address" under Logging):
- `STATUS_KEY_SHA256` (default empty: off) — the SHA-256 of the key, 64 hex digits; for web, restart it after a change

**Strava webhook** (see "Strava webhook setup" in this guide):
- `STRAVA_WEBHOOK_PATH_TOKEN` — secret path segment, at least 32 characters
- `STRAVA_VERIFY_TOKEN`, `STRAVA_WEBHOOK_CALLBACK_URL`, `STRAVA_WEBHOOK_SUBSCRIPTION_ID`
- `STRAVA_WEBHOOK_SIGNING_SECRET`, `STRAVA_WEBHOOK_REQUIRE_SIGNATURE` (optional)
- `STRAVA_WEBHOOK_SIGNATURE_TOLERANCE_SECONDS` (default 300), `STRAVA_WEBHOOK_MAX_EVENT_AGE_SECONDS` (default 86400)

**Premium:**
- `PREMIUM_ENABLED` (default `false`) — while off, every signed-in user has every feature, user-facing pages don't mention premium, `/premium/` redirects to home, the BMC webhook answers 404 and expiry reminders are a no-op. The one exception is the Strava history import, still limited to `FREE_TIER_MAX_SYNC_DAYS` for users without an active membership (unless `HISTORY_IMPORT_DAILY_ALLOWANCE` is set). Stored memberships and the staff page are unaffected. Each service reads the setting itself: set it for web, worker and beat, and restart all three
- `SUPPORT_URL` — support link in sidebar (while premium is off), footer and home page; empty hides the links

**Bulk file import** ([ADR-0013](adr/0013-bulk-file-import.md)):
- `BULK_IMPORT_ENABLED` (default `false`) — `true` switches on the import requests (`/activities/upload/known/`, `file/`, `status/`, `cancel/`, `<id>/remove/`) and the processing of bulk files. While off, those URLs answer 404 and waiting files stay until it is on again; single uploads are not affected. Each service reads the setting itself: set it for web, worker and beat, and restart all three

**Strava history import** (`activities/history_import.py`):
- `HISTORY_IMPORT_DAILY_ALLOWANCE` — unset (default): a full Strava import covers the last `FREE_TIER_MAX_SYNC_DAYS` days (premium: everything). A positive number N: no limit for anyone. A full import lists like a normal sync, and the older days arrive newest first, at most N a UTC day over all users, also for users linked earlier. Other imports don't count. Zero, a negative number or text stops the service at start-up. Each service reads the setting itself: set it for web, worker and beat, and restart all three. Unsetting it stops the import

**Buy Me a Coffee webhook:**
- `BUYMEACOFFEE_WEBHOOK_SECRET` — signing secret from the BMC webhook details page; with premium on, the endpoint fails closed (403) without it

**Map tiles** (all maps share one base layer, see `core/map_tiles.py` and `static/js/map-tiles.js`):
- `MAP_TILE_URL` — default `https://tile.openstreetmap.org/{z}/{x}/{y}.png` (OSM standard, keyless); may contain `{apikey}`
- `MAP_TILE_ATTRIBUTION` (default: OSM), `MAP_TILE_SUBDOMAINS` (default empty; `abcd` for CARTO), `MAP_TILE_MAX_ZOOM` (default 19, invalid values fall back to 19), `MAP_TILE_API_KEY` (default empty)
- If the URL contains `{apikey}` but the key is empty (typical in dev), the default OSM config is used and one warning (host only) is logged
- A browser tile key is public by nature: restrict it by domain/referrer at the provider. Tile requests send an origin-only Referer (`referrerPolicy: strict-origin-when-cross-origin`)
- Leaflet inserts `MAP_TILE_ATTRIBUTION` as HTML. It is owner-controlled env; never fill it from user input
- The new client fetches tiles, so the tile host must allow CORS (the current app doesn't need it); `{r}` in the URL becomes `@2x` on sharp screens
- The picture of a ski day to share (`activities/utils/map_background.py`) has the same map behind its lines, in dark blue. The web server loads at most 15 tiles for it, over https only, with `OSM_USER_AGENT` and an origin-only Referer, so a key has to work for the server too: one that is restricted by Referer does, one restricted by IP address needs the server's. The tiles are kept for 7 days in `slopelog-tiles` in the temp directory, so a new container starts without them
  - Without all tiles within 4 s the picture has no map, and one warning ("No map in a picture") names the host and the type of the error. After a 403, a 429, a failed connection, a timeout or a broken tile the process makes no attempt for 5 minutes, so that a server that hangs doesn't hold up the site again and again. The tiles that arrived are kept, so a slow map comes with a later picture
  - The picture shows `MAP_TILE_ATTRIBUTION` as plain text. If that is too long for its line, there is no map
- The new client's Content-Security-Policy takes the tile origins from `MAP_TILE_URL` (see `NEW_CLIENT_CSP` below)

**Languages** (`core/languages.py`):
- `APP_LANGUAGES` — the languages that are live besides English, e.g. `de` or `de,fr`; other names are dropped. Unset: English only. Set it on web and worker and restart both. Staff may have every language before it is live. It decides which build of the new client a person gets. Of Django's pages those in `TRANSLATED` (`core/middleware.py`) are translated: signing in, the account and the data download. The public pages (`public_pages` in `core/urls.py`) have an address per language instead: `/coverage/` is English, `/de/coverage/` German, whatever the browser says; it is 404 until the language is live. Translated too are the account mails, in the language of the profile (without a user in that of the page), the mail after a ski day and the pictures to share, in that of the profile, and the error pages but 500 (`core/templatetags/page_language.py`)
- Their texts: `core/locale/{de,fr}/LC_MESSAGES/django.po`, also our own words for those of allauth and Django. After a change of a `.po` run `python3 manage.py compile_texts` and commit the `.mo` too; a new or changed text in a template or `_()` fails `core/tests_translations.py` until it is in both
- The privacy page and the terms are whole texts per language, not in a catalogue: `core/templates/base/privacy.html` and `terms.html`, with `_de` and `_fr` beside them. The English text counts, and the others say so at the top. Who changes one changes all three, with the date: the translations hold a fingerprint of the English file, so any change of it fails `core/tests_legal_pages.py`, which names the new one. Look at both translations first, then write it in

**New client and `/api/v1/`** (off by default, see "API v1 schema"):
- `NEW_CLIENT_ENABLED` — `true` switches them on
- `NEW_CLIENT_USER_IDS` — comma-separated user ids (not emails) that may use them, or `all` for everyone; invalid entries are dropped, empty means nobody. It also decides where the pages are (`core/moved.py`): set it on web, worker and beat (mails read it) and restart all three. Back to the old app: set the ids again; no data changes. With `all` the site also stands on the client alone: `/sw.js` is the worker that removes itself (`core/templates/pwa/sw-off.js`), and the server pages link `/app/manifest.webmanifest`. A client that hasn't started shows a note with a link to `/old-app/` after 8 s
- `NEW_CLIENT_WORKER` — `off` switches off the client's service worker (`/app/sw.js`, with `?lang=` too, `core/templates/pwa/app-sw.js`), as `NEW_CLIENT_ENABLED` off does. Set it on the web service and restart. The address then answers with a worker that deletes the client's caches and unregisters itself, at each device's next start with a signal. Keep the address: a 404 would leave the old worker on the devices
  - Before a rollback to a version without `/app/sw.js`: set `NEW_CLIENT_WORKER=off` on the current version and leave it on for a while (a device is cleaned at its next `/app/` start), then redeploy the older one. Afterwards deploy a changed client build
- `NEW_CLIENT_CSP` — the Content-Security-Policy of `/app/` and `/app/sw.js` (`core/csp.py`); no other page has one. Unset or anything but the two values below: only reported (`Content-Security-Policy-Report-Only`). `enforce`: refused. `off`: no header. Set it on the web service and restart. A device's stored page keeps the old policy until its worker has updated, normally at the next start with a signal. The same after a change of `MAP_TILE_URL`
  - Tiles: only `http(s)` with a plain host (no IPv6 literal) and perhaps a port gets in, `{s}` spelled out from `MAP_TILE_SUBDOMAINS` letter by letter (`abc` if empty). Anything else is left out with one warning per process: don't enforce while it is logged
  - Reports: in a production build the client sends a refusal in one of its own files to `/api/v1/client-errors`, at most one per page load; it arrives as an error mail with the name `Other` (which ordinary errors of other kinds have too). The server's limit of 2 client reports per user and day is shared with errors
  - No mail is no proof: a refused script in the page itself comes before the client listens, and what is refused inside the map's worker reaches no one. Before `enforce`: check that `ERROR_REPORT_EMAIL` is set and that a release has passed without such a mail. After it: open `/app/` and a day's map on an iPhone (the browser tests don't cover Safari). If anything is missing: `off` (or unset) and restart

**Optional:**
- `TURNSTILE_SITE_KEY`, `TURNSTILE_SECRET_KEY` — enable the Cloudflare Turnstile bot check on signup (off unless both are set)
- `ENABLE_SILK` — `true` to enable Django Silk profiling (not on the cloud)
- `LOG_LEVEL` — `DEBUG`, `INFO`, `WARNING`, `ERROR`
- `LOG_FORMATTER` — `verbose` or `json`

### Celery

- **App module:** `activities` (defined in `activities/celery.py`)
- **Broker:** Redis (`REDIS_URL`)
- **Memory:** a starting worker freezes what it loaded (`gc.freeze`), so its processes share it. Import large libraries that not every process needs inside the function that uses them, not at the top of a module (`activities/tests/test_start_memory.py`)
- **Scheduled Tasks (Beat):** `CELERY_BEAT_SCHEDULE` in `core/settings.py`:
  - `scheduled_strava_sync` ticks every 5 minutes (`STRAVA_SYNC_TICK_SECONDS`, `ignore_result=True`); it only sweeps when `StravaSyncSettings.enable_scheduled_sync` is on and `schedule_every_minutes` has elapsed since `last_run_at` (minimum 5, rounded up to the tick; admin changes apply without restarting beat). A cache lock prevents overlapping sweeps, per-user syncs are staggered 10 s apart, and each user's scan re-checks 3 days before `last_strava_sync` so failed imports are retried. Dispatch status (last run/success, users queued, consecutive failures, last error) shows in the Strava Sync Settings admin; it tracks queueing only, per-user sync errors are in the worker logs
  - `purge_unverified_users` daily at 03:17 UTC deletes sign-ups never confirmed after `UNVERIFIED_USER_RETENTION_DAYS`: no verified address, no activities and either no Strava link, or a Strava link, an address row and no sign-in ever. The latter go at most 20 a run, oldest first, as on account deletion (disconnected at Strava, no retry); staff, superusers and premium users stay
  - `send_premium_expiry_reminders` daily at 08:00 UTC (a no-op while `PREMIUM_ENABLED` is off)
  - `check_database` daily at 06:20 UTC (see [Database check](#database-check))
  - `clear_expired_sessions_and_admin_log` daily at 03:37 UTC deletes expired sessions (Django's `clearsessions`) and admin log entries about users, profiles, email addresses, connected accounts and season passes that no longer exist (`core/admin_log.py`). Entries of other types stay: they are the record of what staff did
  - `clean_up_data_downloads` hourly at minute 50 (see [Data download](#data-download))
  - `weekly_osm_import_task` Wednesdays at 02:40 UTC queues a full OSM import, which is skipped if the file is unchanged. `OSM_WEEKLY_IMPORT_ENABLED` (default `true`; anything else switches it off) is read by each service on its own, so set it for all of them
  - Webhooks remain the primary real-time sync; the scheduled sweep is a reconciliation fallback
- **Private Strava activities** (ADR-0016, `activities/private_days.py`): `UserProfile.strava_read_private`, off by default, asks Strava for `activity:read_all`. While it is off, `sync_strava_activity_task` imports no activity that Strava marks as private and that isn't here yet, whatever the token could do; the listings leave them out too. Any new way of importing from Strava has to go through that task. Switching it on queues the full import again; a private day older than 7 days arrives without a mail and without writing to Strava. One made public later comes with Strava's update event
- **Strava history import** (`activities/history_import.py`, only with `HISTORY_IMPORT_DAILY_ALLOWANCE`): one chain of `history_import_step_task` on the normal queue, users in turn; each step lists one page or imports one activity, `STRAVA_FANOUT_STAGGER_SECONDS` apart (soft limit 600 s, hard 660 s). It sends no summary email and writes nothing to Strava
  - The `scheduled_strava_sync` tick starts it, whether or not scheduled sync is on, and restarts a lost chain within about an hour (the lease). Without beat (local), only a full import starts it
  - It waits while Strava usage is at the campaign's limits (50 % of 15 minutes, 60 % of the day) and after a 429. A user without a working link, or with another Strava error, is left alone until midnight UTC. An activity whose import fails twice for Strava or database trouble, or does not finish, is tried once more when the walk has ended; if it fails again, one error is logged per user. A 404 or another kind of error skips it at once. A full import (staff "sync all") walks the history again
  - Staff can put a user first ("Older days" on `/activities/admin/`): while there is work for one of those, only they take turns, all their pages are listed before their imports start, their days don't count against the allowance and go on once it is used up. The waits above apply to them too. The mark is removed when their walk is done, or by "Back in turn"
  - State, all in the cache: `zz-history:lease`, `zz-history:global` (today's count), `zz-history:user:<id>` and `zz-history:first:<id>` (the mark). Clearing the cache costs repeated listings and can allow up to N more imports that day; nothing is imported twice. A user who was first is back in turn
- **Bulk file imports** (`activities/ingest/bulk.py`, ADR-0013): pending `UploadedFile` rows with `bulk` set are imported one at a time across all users, users in turn. `import_bulk_file_task` imports one file and then queues itself again on the normal queue, so there is at most one bulk message and other tasks (webhooks, single uploads) wait for at most the current file. No extra queue or worker is needed
  - `store_upload(..., bulk=...)` starts the chain; the `scheduled_strava_sync` tick restarts it after a lost message, a killed worker or an unexpected error, within 20 minutes (lease of 15 minutes plus a tick). Without beat (local), an interrupted import waits for the next bulk upload
  - Nothing of this runs while `BULK_IMPORT_ENABLED` is off
  - Requests (`activities/views/upload_bulk.py`, JSON, session login and CSRF token): `POST upload/known/` with `{"strava_ids": [...]}` (up to 2,000), `POST upload/file/` (multipart `file`, `strava_id`, `title`, `sport_type`), `GET upload/status/`, `POST upload/cancel/`, `POST upload/<id>/remove/` (a waiting, failed or attached file; 409 for a file an activity was made from or one being imported). Limits are `file_import` and `file_import_request` in `USER_ACTION_RATE_LIMITS`
  - A file whose import does not finish twice is marked failed. The state is in two cache keys, `zz-bulk:lease` and `zz-bulk:attempt`
  - Page: the "Import many days" card on `/activities/upload/` (`activities/_bulk_upload.html`, `static/js/pages/bulk-upload.js`) reads the export in the browser (`static/js/utils/activity-archive.js`), sends the files with `static/js/utils/upload-queue.js` and polls `upload/status/`. File names, titles and type labels are set as text, never as HTML

**Command reference:**
```bash
celery -A activities worker -l info    # Worker
celery -A activities beat -l info      # Scheduler
celery -A activities flower --port=5555  # Monitoring UI
```

#### Job monitor (Flower)

Flower starts only with a login: the variable `FLOWER_BASIC_AUTH=name:password`. For docker compose, put it in `.env`. Outside Docker, export it in the shell (`set -a; . ./.env; set +a`): Flower reads it before the app loads `.env`. The name is not empty, the password has 16 characters or more, all ASCII, without a comma (commas separate several logins, each with the same rule). `openssl rand -hex 24` makes a suitable password. Without one, Flower exits with a message.

- `flowerconfig.py` in the repository root does the check. It also puts `/metrics` behind the login (`/healthcheck` stays open), and leaves out the worker's settings and its waiting and scheduled tasks. The mail task sends a placeholder instead of its arguments (`HiddenArgumentsTask` in `core/tasks.py`); use it for any task whose arguments must not be shown
- Flower reads the file from its working directory. **`--conf`, the variable `FLOWER_CONF` or another working directory skips all of it**, so use none of them
- Docker compose publishes port 5555 on `127.0.0.1` only
- Write the login variable without quotes or trailing spaces
- After a change to `.env` or to the port, `docker compose up -d flower`; `restart` keeps the old values
- Recommended: `FLOWER_READ_ONLY=true`. Flower then only shows; it can't start or stop tasks

### Database

PostGIS is required. The app auto-detects cloud databases and adjusts settings.

```
postgresql://user:password@host:port/dbname
```

Local default (from docker-compose): `postgresql://django:password@localhost:55432/postgres`

## Deployment

### Docker (Production)

```bash
docker build -t skidashboard .
docker compose up -d
```

Migrations run automatically via `start.sh` before gunicorn starts.

### Cloud Platforms (Render, Railway, etc.)

- On Railway, **App Sleeping must be off** for the Celery `beat` and `worker` services, and every Celery service needs `CELERY_BROKER_URL` (falls back to `REDIS_URL`; settings refuse to start on the cloud without one)

- Set `DATABASE_URL` with PostGIS-enabled database
- Set `REDIS_URL` for Celery
- Static files served via WhiteNoise (no separate static server needed)
- Railway production services deploy the `production` branch (see Git Workflow)

### Releases

`.github/workflows/release.yml` (ADR-0018) is started on `main` with a version, a full commit SHA and a text for people. `.github/scripts/release-check.sh` checks them, before the owner's approval and again after it. Then one push moves `production` and sets the tag `v<version>`, and the GitHub release is published. Tests: `core/tests_release_workflow.py`.

If a step fails, the run stops with an error and nothing is repaired by itself. If only the GitHub release is missing, create it by hand from the tag.

### Rolling back

- **Before** rolling back to a version without `/app/sw.js`: set `NEW_CLIENT_WORKER=off` and leave it on for a while (see `NEW_CLIENT_WORKER` above).
- The database stays migrated; the older code runs on it.
- A version that does not know a table pointing at days or users (`activities` 0027, 0029, 0030, 0032, `mfa`) can fail with an `IntegrityError` when one is deleted. The day or account stays. Delete again after promoting.
- A failed account deletion has already signed the person out and may have disconnected Strava. They asked for it, so it must be repeated.
- Days imported by a version from before `activities` 0027 have no source row. After promoting again, once the older worker has stopped, run `python3 manage.py backfill_activity_sources --dry-run`, then `python3 manage.py backfill_activity_sources`. A second dry run reports 0.
- If the backfill stops with `IntegrityError` on `activitysource_unique_external`, the older version imported as a new day a Strava activity that another day already holds. The error names `(user_id, provider, external_id)`. A person should look at both days, as changes made to the new one are lost with it. Then, in `python3 manage.py shell`, run `Activity.objects.get(user_id=<user_id>, strava_id=<external_id>, sources=None).delete()` and the backfill again (it names one such day at a time). Don't delete it in the app: that also records the Strava id as deleted by the user.
- Days imported meanwhile can hold `root='AlpineSki'` as their type. This is harmless. A new query that filters on `type` needs the type update of migration 0035 again (see `activities/sport_types.py`).

## Support

### Staff sign in with a second factor

[ADR-0021](adr/0021-staff-second-factor.md). Staff (`is_staff`) need a session confirmed with a code from an authenticator app, or with a recovery code, for every page but `/accounts/`, `/app/`, `/api/v1/` and the few addresses the client also uses. `StaffSecondFactorMiddleware` (`core/middleware.py`) leads them there; the rest is `allauth.mfa`. A new page is covered by itself. The admin has no form of its own: `/admin/` leads to `/accounts/login/`, where the email address must be a confirmed one.

- **Setting up:** open `/admin/`, confirm with the password or a code by email, open the app from the page (or scan, or type the key), enter its code. Download the 10 recovery codes and keep them somewhere else than on the phone. Without a password and a confirmed address, `/accounts/email/` opens instead: send the confirmation again, type in the code from the mail, then `/admin/` once more. Reloading the page makes a new key: use the one it shows. Later: `/accounts/2fa/`.
- **Another phone:** `/accounts/2fa/` → Deactivate, then set up again. That also ends the old recovery codes.
- **New recovery codes:** `/accounts/2fa/` → Generate. The old ones end; open sessions stay.
- **Lost phone:** sign in with a recovery code (each works once), then as for another phone.
- **Lost phone and codes:** another superuser deletes the person's rows under "Authenticators" in the admin. Without one, run this on the database (Railway: Postgres → Data), sign in as usual and set up again. Open sessions no longer reach staff pages after either:
  ```sql
  DELETE FROM mfa_authenticator WHERE user_id = (SELECT id FROM auth_user WHERE email = '<address>');
  ```
- **"Too many failed login attempts":** 5 wrong codes within 5 minutes; wait 5 minutes. If right codes are refused, check that the phone sets its clock by itself.
- **Switch:** `STAFF_SECOND_FACTOR=false` opens the staff pages without a code. Who has set one up is still asked at signing in, so it doesn't replace the steps above.
- **No longer staff:** delete the person's rows too, or signing in keeps asking for a code.
- **Local copies:** off. After `createsuperuser`, sign in with the email address; the code that confirms it is in a file in `tmp/emails/` (the worker writes it).

### Sign everybody out

Sessions are in the database (`django_session`) and are valid for 14 days after their last change (`SESSION_COOKIE_AGE`). Both ways also sign staff out.

- **A:** run this on the production database. It works at once on all instances, and nothing else changes:
  ```sql
  DELETE FROM django_session;
  ```
- **B:** if `DJANGO_SECRET_KEY` itself may be known, set a new one on all services (web, worker, beat) and restart them. This also ends open password-reset links and the unsubscribe links in mails already sent.
- **After restoring a backup into production:** always do A, as old sessions come back with it.

### Confirming an address

A code from the mail, typed in on the page of the same browser (`ACCOUNT_EMAIL_VERIFICATION_BY_CODE_ENABLED`). It works for 15 minutes; after that, or in another browser, signing in again sends a new one. A Strava account linked at sign-up is imported when the code is in (`core/account_adapter.py`). Until then the sweep, the history import and the webhook leave out users who never signed in (`activities.sources.unconfirmed_users`). "Use a different address" leads back to signing up and removes the account if it was never used (`core/views.py`).

### A user without access to their mailbox

Setting a first password, changing the email addresses and similar changes ask the user to confirm with their password or a code by email (`core/confirm_first.py`). Someone who signed up through Strava and lost the mailbox can't pass that and writes to support:

1. Write to the old address of the account that a change was asked for.
2. Wait 7 days for an objection.
3. Without one, change the address in the admin (`Email addresses`: the new one verified and primary, the old one removed).

## Logging

**Configuration:** `LOG_FORMATTER=json` or `LOG_FORMATTER=verbose`

Per-app loggers: `activities`, `osm`, `cost`, `core`, `celery`

Check Docker service logs:
```bash
docker compose logs web
docker compose logs worker
docker compose logs beat
```

### Error reports by e-mail

With `ERROR_REPORT_EMAIL` set, each new server or worker error (a log record of level `ERROR`) is mailed to that address (`core/error_reports.py`).

- A report holds the exception class, up to 30 code locations, the logger, the URL pattern, the task name, the Railway service and the commit. Messages, arguments, variables, real paths and users are left out: look them up in the server logs
- Errors are the same if the exception class and the innermost function of this repository match (without one: the logger, the innermost function and the page or task). Each is mailed once a day, and at most 20 mails go out a day (UTC); the 20th says so
- A log call can pass `extra={"report_key": ...}` to make errors at one place count as different ones: the payment webhook does, for one mail per payment that nobody gets. The mail does not name the payment, and past 20 a day none is sent: the log has them all (`BMC payment`)
- The mail is sent by the worker (`core.tasks.send_error_report`). The request or task that hit the error waits for the publish: under 0.1 s if the broker refuses the connection, about 2 s if it never answers, and at most about 2.5 s if it answers slowly (no command is sent and no reply awaited after 1.5 s; one reply may take 1 s). DNS resolution is not covered by these limits
- After a publish that failed or took over 1 s, the process reports nothing for 60 s; those errors are only in the logs. One publish waits for about 18 replies, so a broker that answers in more than about 80 ms each gets no reports
- A new logger in `LOGGING` with `propagate: False` needs the `error_reports` handler, listed before `console`
- Errors in the new client are mailed too: the browser posts the built-in error name, the route pattern and the position in a built file to `POST /api/v1/client-errors` (`web/src/app/errorReport.ts`, `api/client_errors.py`), never a message or a stack. Production builds only; at most 2 per page load, 2 per user and day (staff exempt) and 5 of the 20 mails a day. To find the line, build the mail's commit with source maps (`npx vite build --config vite.config.ts --sourcemap` in `web/`; for a file in `assets/de/` with `CLIENT_LANGUAGE=de` before it). API failures, network failures and failed `import()`s are not reported
- Not covered: gunicorn timeouts, start-up and migration failures, a dead worker or broker, `django.security.*` and unreadable request bodies
- Test it on web: `python manage.py shell -c "import logging; logging.getLogger('core').error('test')"`; a mail arrives. The same command sends no second mail within 24 h: to test again, use another logger, such as `'cost'` or `'osm'`

### Database check

`core.tasks.check_database` (`core/database_check.py`) runs daily and ends with one INFO line in the worker's log, `Database check: ok` or `Database check: N findings`. No line: it did not run. It needs no special database rights.

A finding is an `ERROR`, so it is mailed with its class name, on the first day, two days later and then every 7 days; the runs in between log a `WARNING`. The log line has the two versions.

- `DatabaseSortingVersionChanged`: the system library that sorts text is not the one the text indexes were built with (another database image), so a search by index can miss a row and a unique index can let a duplicate in. Repair, after a backup, not while a map import or a recalculation runs, with beat and worker stopped:
  ```sql
  REINDEX DATABASE <name>;
  ALTER DATABASE <name> REFRESH COLLATION VERSION;
  ```
  Writes wait meanwhile. If `REINDEX` stops with "could not create unique index", there is a duplicate: clean it up first and don't run the second line. The second line alone only silences the warning
- `PostgisVersionChanged`: compare the versions, `SELECT installed_version, default_version FROM pg_available_extensions WHERE name = 'postgis';`
  - `default_version` newer: after a backup, `SELECT postgis_extensions_upgrade();` (not tried here), or live with the reminder
  - `default_version` older: don't upgrade. The database image is too old: change the image
- `DatabaseCheckFailed`: a query of the check failed; the log line says which. Look in the database's log

### Status address

`GET /manage/status.json` says which version runs, whether worker and beat work and how the nightly tasks ended ([ADR-0022](adr/0022-read-only-status-address.md), `core/status.py`). It only reads. It is not part of `/api/v1/`.

Make a key and its hash, on your own computer:

```bash
python3 -c "import hashlib,secrets as s;k=s.token_urlsafe(32);print(k,hashlib.sha256(k.encode()).hexdigest())"
```

The second value goes into `STATUS_KEY_SHA256` of the web service. The first is the key: whoever asks sends it as `Authorization: Bearer <key>`. A new pair replaces the old key. Without the variable, or with a wrong key, the address answers 404.

Every field is always there; unknown is `null`, which is not ok. Each web process keeps its answer for 15 seconds.

| Field | What it says |
|---|---|
| `generated_at` | When the answer was made (UTC, as all times) |
| `database`, `broker` | `ok` or `unreachable` |
| `database_bytes` | Size of the database |
| `queue` | Messages `waiting`, and `taken` by a worker (running or scheduled) |
| `web` | `version` of the process that answers, and `at` when it started |
| `worker`, `beat` | Their last 5 starts, newest first: `version`, `at` |
| `tasks` | Per task `outcome` (`ok`, `failed`, `retry`, `running`; `stopped`: running for over 2 hours, or since before the worker's last start), `started_at`, `finished_at`, `last_ok_at` and `numbers` (totals of the last run if it was successful, else `null`) |
| `network_files` | Last load of the network files: `at`, `loaded`, `failed` |
| `osm_import` | `last` and `last_success`: `state`, `started_at`, `finished_at`, `counts`, `reason`, `note` |
| `strava_sync` | The scheduled sync: `enabled`, `last_run_at`, `last_success_at`, `users_queued`, `consecutive_failures` |

The records of starts, tasks and network files are in the database cache: after the first release with them, or a cleared cache, each is `null` until it happens again. No answer at all: the web service is down or the database hangs.

**Adding a task:** put its full name in `TASKS` (`core/status.py`), with the keys of the counts it returns as a dict (only whole numbers are shown). **Adding a field:** no free text and nothing about single users (ADR-0022); names, messages and ids stay out.

### A dump made by hand

The dump is not encrypted by the app. Leave out the rows that nobody needs after a restore (sessions, cache, prepared downloads); the tables themselves are in the dump:

```bash
pg_dump --format=custom --exclude-table-data=django_session --exclude-table-data=django_cache_table \
    --exclude-table-data='core_datadownload*' --file=slopelog.dump "<connection string>"
```

It still holds personal data and tokens: keep the file in encrypted storage and delete it after use. `mfa_authenticator` stays in a backup, so staff can sign in after a restore.

### Data download

`core/data_download.py` (ADR-0017): `request_download` queues `core.tasks.prepare_data_download`, which builds the ZIP files (`build_parts` in `core/export.py`) and saves them for 24 hours. The page is `/accounts/export/`; uploaded files, up to `MAX_UPLOAD_MB` each, and stored tracks from Polar are sent from where they are stored.

- Read a status through `current_status`: it knows what has expired, and that a download still waiting after an hour has failed
- One download is prepared at a time over all users; other tasks try again every 30 s. Limits: 5 minutes, 10 MB per part, 100 MB together. Beyond them the status is `too_large`
- A failure gives the use of the daily limit back, except after a killed worker or a second start
- Both foreign keys are `ON DELETE CASCADE` in the database, so that a release that doesn't know the tables can delete accounts
- After going back to such a release nothing deletes the rows. To keep the 24 hours: `TRUNCATE core_datadownload, core_datadownloadpart;`

### Polar

`activities/polar_link.py` (connection), `activities/polar_sync.py` (new days), `activities/polar_history.py` (older days) and `activities/ingest/polar.py` (Polar's answers) (ADR-0019). With both settings the privacy page describes it. The season picture and the README of the download name Polar for a day that comes from there, the README also for a connection.

- While `POLAR_CLIENT_ID` or `POLAR_CLIENT_SECRET` is empty, its addresses answer 404 and nothing is sent to Polar
- Register `https://<host>/accounts/polar/callback/` as redirect address at Polar, for each host that users sign in on. It ends at `/app/settings/polar?polar=` with `connected`, `cancelled` or `failed`
- `access_token(user)` refreshes under a lock on the row, in a transaction of its own: call it outside any other. It raises `NoAccess`; `reconnect` on the row says that the user has to connect again
- `refused` in an ERROR of `activities.polar_link`: Polar doesn't take the client id or secret, for anybody
- **Polar's answers:** what is known about them stands at the top of `activities/ingest/polar.py`, the sport ids in `SPORTS`. A session without a time offset is left out, as its time is unknown
- **Looks:** `look_at_polar_task` lists the last 30 days and imports one new day; while more wait, it queues itself. The `scheduled_strava_sync` tick queues users not looked at for 3 hours (at most 50, 10 s apart), `POST /api/v1/polar/look` the user's own. A session that overlaps a day that is here is attached without a further request, one of a deleted day is left out
- **History:** `polar_history_step_task` goes back ten years from `connected_on`, a free user with `PREMIUM_ENABLED` `FREE_TIER_MAX_SYNC_DAYS`, and further after a later membership. One chain over all users in turn, started after connecting and by the tick: each step lists 90 days or imports one day, without mail, and the next comes 5 s later. `history_from` is how far back all is imported; the window before it is in the cache (`zz-polar:history:<user>`) and is listed again if lost. After a 5xx, a timeout, an answer nobody can read, a database error or the time limit of the task the user rests for an hour, and one such try a day counts; a day is given up after three tries. Connecting again starts looks and history anew. A restored day that no look lists any more moves `history_from` up to it
- **Trouble:** a session without a usable track is tried in three looks (`tries`). A 429 stops all looks and the history for 15 minutes (`zz-polar:pause`), a 403 sets `reconnect`, anything else waits for the next look. The log has the type of the error only
- **Processing again** reads `StoredTrack` (format: `pack` in `activities/ingest/polar.py`), also after disconnecting or with empty settings
- Both foreign keys are `ON DELETE CASCADE` in the database, so that a release that doesn't know the tables can delete accounts and days

### Deleting the days of a source

`remove` in `activities/source_removal.py` (ADR-0020) deletes one user's days of `strava` or `polar`, in one transaction: the days whose canonical source is of it, and its copies attached to other days. Days get no ignore row, so connecting again brings them back; days deleted one by one stay deleted. Badges, trips and totals are recalculated.

- `DELETE /api/v1/strava?days=true` and `DELETE /api/v1/polar?days=true` disconnect and queue `remove_source_task`; without a connection only that, so kept days can be deleted later. 500 `not_removed` if it can't be queued: the connection is gone then, `days` says what is left
- While the source is connected again, nothing is deleted. Connecting, or disconnecting without `days`, ends a removal that still waits
- While an import of the user runs, the task waits 2 s for it (it holds the user's row meanwhile), then tries again every minute, 30 times, then logs an ERROR. Repeat the request
- A day with another copy comes back without names and corrections: an uploaded file is imported by the task itself; Strava days are queued (no mail, nothing written to Strava) and Polar's history starts again, if connected
- A file waiting for its import is a pending bulk file: the bulk import may take it; cancelling the waiting imports leaves it. If the task is stopped before the import, the bulk import takes it; if that is off, the sync tick queues it again after an hour, twice (`uploads.requeue_lost`)
- A kept file that fails through our fault keeps its data: it shows as failed, is in the data download, and is not tried again; sending it again replaces it. Only a file that can't be read, or whose day was deleted, is emptied
- A Strava day whose import had begun may be written after the removal; the page then counts it

#### If Polar's agreement ends

`python3 manage.py remove_source_data polar` counts connections, days, attached copies and noted deleted days, and changes nothing. It can be stopped and run again.

1. Look at the numbers, then run it with `--apply`. It deletes all connections first, then user by user the days, copies, tracks, noted deleted days and prepared data downloads, and at the end imports the files of removed days. Exit code 1: some users are left, mostly because an import was running; run it again
2. Empty both Polar settings and restart web, worker and beat. Then `--apply` once more: all numbers have to be zero
3. Strava days come back over the following hours through the worker, for connected users
4. Make a new backup and delete the older ones that hold Polar data

## Performance Optimization

### Django Silk (Optional Profiling)

```bash
ENABLE_SILK=True  # in .env; ignored on the cloud
# Access at: http://localhost:8000/silk/
```

### Database

- Spatial indexes on geometry fields (handled by migrations)
- `select_related` / `prefetch_related` on foreign keys in list views
- Database-backed caching for heavy queries (15-minute timeout)
- Lift graph building is expensive — cached in parser instances

### Activity Parser Performance

- `ActivityParserProfile` stores per-operation timing per activity
- Profiling dashboard at `/activities/admin/profiling/`
- Run `python3 manage.py performance_benchmark` for comprehensive benchmarks

## Common Issues & Solutions

| Problem | Solution |
|---------|----------|
| `No module named X` | Activate venv: `source venv/bin/activate` |
| PostGIS not found | `CREATE EXTENSION postgis;` or use docker-compose `db` |
| Celery tasks not running | Check Redis: `docker compose ps`; check `docker compose logs worker` |
| Strava webhook not receiving | Check webhook is registered; endpoint publicly accessible; verify secret |
| Activity processing errors | Check OSM data loaded for ski area; check GPS track has enough points |
| Migration issues | Activate venv; use `python3` not `python`; check DB connection |

## Continuous Integration

`.github/workflows/ci.yml` runs on every pull request and on pushes to `main`. Superseded PR runs are cancelled; push runs always complete, so every commit on `main` gets its own result:

| Job | What it runs |
|-----|--------------|
| Lint & format | `ruff check .` and `black --check .` (config in `pyproject.toml`) |
| Dependency audit | `pip-audit -r requirements.txt` (direct + transitive deps) and `node web/scripts/audit.mjs`: the npm lockfile fails on any advisory in a shipped package and on high or worse in the tools. Exceptions (advisory, reason, planning issue) are listed in the script |
| Tests | `python3 manage.py check`, the security part of `check --deploy` with cloud-like settings (see "HTTPS"), `makemigrations --check` and `python3 manage.py test --parallel 4` against a PostGIS 16-3.4 service: one process and one copy of the test database per CPU, so tests must not share anything else |
| Secret scan | `gitleaks git --redact` over the commits of the PR or push (config: `.gitleaks.toml`). The public log shows only the finding count and exit code. Merge commits are not diffed, so a secret added only in a merge resolution is missed (squash-merge limits this) |
| Client | In `web/`: `npm ci --ignore-scripts`, type generation, `tsc`, oxlint, colour and text check, unit tests, build, bundle budgets, then `docker build --target client .` |
| Screens (not yet required) | On `ubuntu-24.04`: the browser tests (see "New client"), a summary of changed screenshots and retried tests, and an artifact with the screenshots (`screens-main` from a passing push to `main` is the baseline) |
| Docker image (pushes to `main` only, not required) | Builds the full image and checks that the client is in it and Node is not. Check it before promoting |

Run the same checks locally before pushing:

```bash
python3 -m pip install -r requirements-dev.txt
ruff check . && black --check .
pip-audit -r requirements.txt
node web/scripts/audit.mjs
(cd web && npm ci && npm run check)
# optional, needs the gitleaks binary (v8.19+): scan the working tree and the full history
gitleaks dir . --redact && gitleaks git --redact --log-opts="--all" .
```

**What is pinned, and who moves it on** (Dependabot opens the PRs, the owner merges them):

- **Actions:** by commit, with the version as a comment. Dependabot, monthly. A new action is pinned the same way
- **Base images** in the `Dockerfile`: tag and digest of the multi-platform index (`docker buildx imagetools inspect <tag>`, the first `Digest:`). Dependabot, monthly. Security fixes of the images arrive only with these PRs, so don't leave them lying. After the first monthly run, check that a PR with a new digest came; if none did, renew the digests by hand
- **A new Python or Node version** is a decision of its own: `.github/dependabot.yml` ignores those for the images
- **CI's database image** (`postgis/postgis:16-3.4`) keeps its tag: Dependabot doesn't update service images in a workflow, so a digest would go stale unseen
- **Python packages:** exact versions, no hashes for now. `requirements.txt` lists only the direct packages, while `pip install --require-hashes` needs every indirect one too: a generated lock file, another tool and another way to build. So indirect packages and `pip` itself are fetched in their newest matching version at each build; `pip-audit` reports known holes in the packages

Lint & format, Dependency audit, Tests, Secret scan and Client are required on `main` and on `production`. Railway production services deploy `production` with "Wait for CI" on.

## Resources

### Documentation
- [Django 5.2 Documentation](https://docs.djangoproject.com/en/5.2/)
- [GeoDjango Tutorial](https://docs.djangoproject.com/en/5.2/ref/contrib/gis/tutorial/)
- [PostGIS Documentation](https://postgis.net/documentation/)
- [Celery Documentation](https://docs.celeryproject.org/)
- [Strava API Documentation](https://developers.strava.com/)

### Key Libraries
- **GIS:** GeoPandas 1.0.1, Shapely 2.0.7, PyProj 3.7.1, pyogrio 0.10.0
- **OSM:** osmium 3.7.0, overpass 0.7.2, overpy 0.7, osm2geojson 0.2.5
- **Data:** NumPy 2.2.3, Pandas 2.2.3, SciPy 1.15.2
- **Visualization:** Matplotlib 3.9.4, Pillow 11.0.0
- **Auth/HTTP:** stravalib 2.2, django-allauth 65.23.4, requests-oauthlib 2.0.0
- **Misc:** django-money 3.5.3, django-countries 7.6.1, humanize 4.12.2, babel 2.17.0

---

**Last Updated:** 2026-03-01
**Django Version:** 5.2.6
**Python Version:** 3.12
**PostgreSQL Version:** 16
**PostGIS Version:** 3.4

## Changing the Strava app's secret

1. Pick a quiet hour: between steps 2 and 4, sign-ins with Strava and refreshes fail.
2. Create the new value at Strava (Settings, My API Application).
3. Set it as `STRAVA_CLIENT_SECRET` on web **and** worker, without quotes around it.
4. Restart both.
5. Test a sign-in with Strava, and a sync of a user whose token has expired.
6. Sync the days missed in between: turn on scheduled sync in Strava Sync Settings, if it is off, until it has run once.

Way back: before step 2, empty the variable on both and restart them; the social application's value is used again. After step 2, only the new value works.

## Strava webhook setup

The webhook URL is `https://<host>/activities/strava/webhook/<STRAVA_WEBHOOK_PATH_TOKEN>/`. The token is redacted from console logs and the path is excluded from Django Silk; keep it out of other request logs too.

Rollout (do steps 1-4 in one sitting; events are rejected from the deploy until the re-subscribe is done):
1. Turn on scheduled sync in Strava Sync Settings before deploying, so missed creates are reconciled. Missed deletions are not.
2. Generate a token (`python3 -c "import secrets; print(secrets.token_urlsafe(32))"`). Set `STRAVA_WEBHOOK_PATH_TOKEN`, `STRAVA_VERIFY_TOKEN` and `STRAVA_WEBHOOK_CALLBACK_URL` (the URL above), then deploy.
3. Delete the old subscription: `GET https://www.strava.com/api/v3/push_subscriptions?client_id=...&client_secret=...` to find its id, then `DELETE https://www.strava.com/api/v3/push_subscriptions/<id>` with the same `client_id` and `client_secret`. Then use the admin "subscribe" action; it reports the new subscription id.
4. Set `STRAVA_WEBHOOK_SUBSCRIPTION_ID` to that id and redeploy.
5. Scheduled sync can be turned off again once real events arrive and activities import normally.
6. Optional: set `STRAVA_WEBHOOK_SIGNING_SECRET`. That alone already refuses unsigned events and events that don't verify, so then check that a real event still arrives, and remove the variable if none does. While it is unset, the web log says once per process whether an event had the `X-Strava-Signature` header (`yes` or `no`). `STRAVA_WEBHOOK_REQUIRE_SIGNATURE=true` refuses every event while no secret is set.

To change the path token, do steps 2 to 4 again (step 1 first, as above).
