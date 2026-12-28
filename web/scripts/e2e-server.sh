#!/bin/bash
# Migrates and seeds the database DATABASE_NAME (must end in _e2e), then serves the built client with its clock starting at E2E_NOW.
set -euo pipefail
cd "$(dirname "$0")/../.."
# The resolved setting, not the variable: .env or a cloud variable can also choose the database. Connects to nothing.
name=$(DJANGO_SETTINGS_MODULE=core.settings python3 -c "from django.conf import settings; print(settings.DATABASES['default']['NAME'])" | tail -1)
if [[ $name != *_e2e ]]; then
  echo "Refusing: DATABASE_NAME must end in _e2e" >&2
  exit 1
fi
rm -rf web/e2e-results/screens web/e2e-results/before web/e2e-results/report.json
python3 manage.py migrate --noinput -v0
python3 manage.py createcachetable
python3 manage.py shell -c "from django.core.cache import cache; cache.clear()"  # sign-in limits don't expire when each run's clock starts over
NEW_CLIENT_USER_IDS=$(python3 manage.py seed_demo_account | tail -1)
export NEW_CLIENT_USER_IDS NEW_CLIENT_ENABLED=true NEW_CLIENT_CSP=enforce APP_LANGUAGES=de,fr MAP_TILE_URL='http://tiles.invalid/{z}/{x}/{y}.png'
python3 manage.py collectstatic --noinput -v0
export NO_FAKE_STAT=1 TZ=UTC
# Threads: without them, two connections on which the browser sends nothing would block both workers
exec faketime -f "@$E2E_NOW" python3 -m gunicorn core.wsgi:application --bind 127.0.0.1:8001 --workers 2 --threads 4
