#!/bin/bash
set -e

echo "Running migrations..."
python manage.py migrate --noinput

echo "Collecting static files..."
python manage.py collectstatic --noinput

echo "Starting server..."
# gunicorn writes its own log to stderr by default, which Railway labels as errors; send it to stdout
exec gunicorn core.wsgi:application --bind 0.0.0.0:$PORT --error-logfile /dev/stdout