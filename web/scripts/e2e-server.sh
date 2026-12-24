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
demo=$(python3 manage.py seed_demo_account | tail -1)
# A second account for the test that changes the theme, so that no test beside it sees that. Light again on every run
theme=$(python3 manage.py shell -c "
from allauth.account.models import EmailAddress
from django.contrib.auth.models import User
from core.models import UserProfile
email = 'theme@slopelog.invalid'
user = User.objects.filter(email=email).first() or User.objects.create_user('theme', email)
user.password = User.objects.get(pk=$demo).password
user.save()
EmailAddress.objects.update_or_create(user=user, email=email, defaults={'verified': True, 'primary': True})
UserProfile.objects.update_or_create(user=user, defaults={'profile_confirmed': True, 'dark_mode': False})
print(user.pk)" | tail -1)
NEW_CLIENT_USER_IDS="$demo,$theme"
export NEW_CLIENT_USER_IDS NEW_CLIENT_ENABLED=true MAP_TILE_URL='http://tiles.invalid/{z}/{x}/{y}.png'
python3 manage.py collectstatic --noinput -v0
export NO_FAKE_STAT=1 TZ=UTC
exec faketime -f "@$E2E_NOW" python3 -m gunicorn core.wsgi:application --bind 127.0.0.1:8001 --workers 2
