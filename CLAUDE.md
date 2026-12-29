# SlopeLog — Claude Development Guide

## Project Overview

SlopeLog is a Django GIS web application that tracks ski activities, analyzes GPS tracks to detect lift rides and piste runs, and provides comprehensive statistics and insights. The application integrates with Strava for activity syncing and uses OpenStreetMap data for ski infrastructure mapping.

**Key Technologies:**
- Django 5.2.6 with GeoDjango
- PostgreSQL 16 with PostGIS 3.4
- Celery 5.5.1 + Redis 7 for async tasks
- Python 3.12
- Docker & Docker Compose

**Setup, project structure, models, URLs, configuration, Celery, deployment, logging, performance, CI details, troubleshooting and the Strava webhook rollout: [`docs/dev-guide.md`](docs/dev-guide.md).** Always use `python3`, never `python`; activate `venv` before running `manage.py` outside Docker.

---

## Architecture & Key Features

### GIS-First Design
- All spatial operations use PostGIS with WGS84 (SRID 4326) for storage
- Use `Transform(3857)` when doing metric distance calculations (e.g. piste length)
- Spatial indexes on Activity, Aerialway, Piste models
- Distance and intersection queries for matching GPS tracks to infrastructure
- `Piste.length` is auto-calculated in EPSG:3857 on save

### Activity Processing Pipeline
1. **Strava API** → Import via webhook or scheduled sync (`StravaSyncSettings`)
2. **GPS track analysis** → Lap detection, turning points (`activities/activity_parser.py`)
3. **Spatial matching** → Identify lifts/pistes via PostGIS intersection
4. **Segment matching** → Fine-grained piste tracking (`ActivityParser.calc_ridden_segments` in `activities/activity_parser.py`)
5. **Cost calculation** → Season pass value analysis (`cost/seasonpass.py`)
6. **Badge assignment** → Achievement tracking (`activities/badges.py`)
7. **Trip clustering** → Group activities into trips (`activities/trips.py`)

### Trips Feature
Activities are automatically grouped into trips by `cluster_activities_into_trips()`:
- Two activities belong to the same trip if there is at most **one idle day** between them (gap ≤ 2 days)
- Trip names are auto-generated from ski area names and date range
- User-modified names (`name_modified=True`) are preserved through re-clustering
- Trips are re-clustered automatically after Strava sync

### Lift Ride Detection Algorithm
Located in `activities/activity_parser.py`:
- Graph-based turning point detection
- Spatial matching to known lift infrastructure (Aerialway geometries)
- Speed and altitude-based filtering
- Multi-lift route analysis using Dijkstra's algorithm
- Station network matching
- `apply_exceptions()` handles known OSM data quirks

### Lift Type Filtering (`LiftFilterConfig`)
In `osm/models.py`:
- `GLOBAL_EXCLUDED_LIFT_TYPES` — Always excluded (explosive, goods, zip_line, construction, disused, etc.)
- `DEFAULT_EXCLUDED_LIFT_TYPES` — Excluded by default but overridable per user (magic_carpet, rope_tow)
- Users can customize via `UserProfile.excluded_lift_types`
- Use `LiftFilterConfig.filter_lifts_queryset(queryset, user)` to filter aerialways

### Automatic Station Creation
During OSM parsing, if an aerialway way has no associated station nodes, stations are automatically created from the way's endpoint nodes. This handles missing OSM data gracefully.

### Premium
- Off by default (`PREMIUM_ENABLED`): all features for everyone; gate with `is_premium_user`
- `PremiumConfig` singleton and `UserProfile.is_premium*` / `is_premium_active()`: `core/models.py`
- Helpers and view decorators: `core/premium.py` (free users see only the current season)
- Buy Me a Coffee webhook: `core/buymeacoffee.py`, `core/views.py`; fails closed without `BUYMEACOFFEE_WEBHOOK_SECRET`
- Staff page `membership_admin` in `core/views.py` (`/manage/membership/`)
- Expiry reminders: `send_premium_expiry_reminders` in `core/tasks.py`

### Strava Integration
- OAuth via django-allauth (Strava social provider)
- Automatic token refresh
- Webhook-based real-time sync (configured via env vars, see `docs/dev-guide.md`)
- Scheduled sync via Celery beat
- Two-way sync: can update Strava activity descriptions

### Caching Strategy
- Database-backed cache with 15-minute timeout
- Per-activity completeness caching
- Per-ski-area statistics caching
- Signal-based invalidation on activity changes (`activities/signals.py`)

### Badge System
- Rarity levels: bronze, silver, gold, platinum, legendary
- `natural_key` for stable identification across deployments
- `sort_key` for display ordering
- Categories: lift-based, elevation, exploration, ski area completeness

---

## Testing

- Tests live in `*/tests/` directories
- Activity parser has a comprehensive unit test suite
- Performance tests use real OSM data — use `--keepdb` to preserve it between runs
- Use `activities/tests/test_performance_real_data.py` to benchmark against realistic datasets

---

## Security

- All maps get their base layer from `static/js/map-tiles.js` (`SlopelogMap.addBaseLayer(map)`); never hard-code a tile URL
- `MAP_TILE_ATTRIBUTION` is inserted as HTML: it must never come from user input. If a CSP is ever added, `img-src` must allow the `MAP_TILE_URL` host
- Email-based authentication (no username/password login)
- Spam signup protection: optional Cloudflare Turnstile check (`core/signup_forms.py`, fails open only if Cloudflare is unreachable), allauth honeypot field (`website`), signup rate limit `5/h/ip` (client IP taken from the proxy-appended `X-Forwarded-For` entry), and daily `core.tasks.purge_unverified_users` deletes accounts over `UNVERIFIED_USER_RETENTION_DAYS` (default 7) old with no verified email or activities: no Strava link, or Strava and never signed in
- OAuth with Strava (django-allauth)
- CSRF protection enabled
- Proxy SSL headers for HTTPS
- Rate limiting on Strava API tasks: `@shared_task(rate_limit='10/m')`
- Strava webhook: the callback URL contains a secret path token; setup is in `docs/dev-guide.md`
- Sensitive data (tokens) stripped from logs

---

## Code Style & Conventions

- **Python:** PEP 8, Black formatting (line length 120)
- **Django naming conventions** throughout
- Descriptive variable names for spatial operations
- Comments in complex algorithms (especially `activities/activity_parser.py`)
- Money fields use `djmoney.MoneyField` with CHF as default currency
- Activities link to `SkiArea` via spatial intersection (not a direct FK during import)
- Season pass can cover either a `SkiArea` OR a `SkiAreaNetwork`, not both (enforced in `clean()`)

---

## Continuous Integration

`.github/workflows/ci.yml` runs on every pull request and on pushes to `main`. Superseded PR runs are cancelled; push runs always complete, so every commit on `main` gets its own result. Required checks: `Lint & format`, `Dependency audit`, `Tests`, `Secret scan` and `Client`, on `main` and on `production`. Railway production services deploy `production` with "Wait for CI" on. Job details and local commands: `docs/dev-guide.md`.

The new client (`web/`, served at `/app/` behind `NEW_CLIENT_ENABLED`, ADR-0012) has its own job, `Client`.

---

## Slopelog 2.0 Workflow

Work is planned as GitHub milestones (phases) and issues (one agent session each) in the private planning repo:
- Roadmap: `docs/roadmap-2.0.md`. Agent roles and models: `docs/agents.md`. Decisions: `docs/adr/`.
- Subagents in `.claude/agents/`: `architect` (Opus), `implementer` (Sonnet), `reviewer` (Opus for tier 1–2, Sonnet for tier 0 and delta checks), `grunt` (Haiku), coordinated by `orchestrator` (Sonnet): run it as the main session (`claude --agent orchestrator`, or in the app start with "Act as the orchestrator defined in .claude/agents/orchestrator.md").
- Items labelled `needs-human` are waiting on the owner. Don't continue work on them.
- Implementation work (implementer, grunt) only picks up issues labelled `agent-ready`; the architect is the one who turns `needs-spec` issues into `agent-ready` specs. Read the issue and its linked ADRs before touching code.
- Never change the schema, a public API or the infrastructure without an Accepted ADR.
- Releases: a release issue in the planning repo, then the workflow "Release", which the owner approves (ADR-0018).
- No manual steps after a promotion: data fixes run as idempotent data migrations; long or networked work is queued as a task from a migration.
- Length budgets (ADR-0007): spec ≤4 kB, review ≤2 kB, run log ≤1.5 kB, ADR ≤6 kB, this file ≤10 kB.

### Public and private (canonical policy)

1. This repo is **public**; the planning repo `solorisx/slopelog-planning` is **private**. This repo has no issues: never create or touch one.
2. Issues, specs, reviews, findings, the run log, `needs-human` requests and anything security-related (attack scenarios, ruleset, bypass, hosting or secret settings, user data) go to the planning repo, never the public one.
3. PRs, commits and branch names are public: short, neutral, no exploit details. A security fix gets a neutral title and links `solorisx/slopelog-planning#N`.
4. Tests and CI output never print secrets, tokens or real user data (public Actions logs are readable by anyone).
5. Public PR comments are ≤5 lines: facts, links and the verdict `Review: approve @sha (tier N)`.
6. If the planning repo isn't reachable, don't fall back to the public one: leave the item and say so. Full rules: `docs/agents.md` → "Public and private".

## Git Workflow

Branch model: [ADR-0005](docs/adr/0005-main-integration-and-fast-forward-production-branch.md).

- **`main`** is the default and integration branch (and what staging will deploy once it exists, solorisx/slopelog-planning#53). PRs are squash-merged into it.
- **`production`** is what Railway production deploys. It moves only by fast-forward, with the owner's approval. No PRs into it.

1. Create a feature branch from `main`
2. Write tests for new functionality
3. Ensure all tests pass
4. Update this documentation if needed
5. Create a pull request to `main`
