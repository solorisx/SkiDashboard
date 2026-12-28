# --- Client build: Node exists only in this stage ---
FROM node:24-slim@sha256:57701ab7c5e907b8a28c043c4ae5dad66156fc2016bc05602f07d688cf2c0202 AS client
WORKDIR /src/web
COPY web/package.json web/package-lock.json web/.npmrc ./
RUN npm ci --ignore-scripts --no-audit --no-fund
COPY api/schema/v1.json /src/api/schema/v1.json
COPY static/css/design-tokens.css /src/static/css/design-tokens.css
COPY web/ ./
RUN node scripts/generate.mjs && node scripts/build.mjs

# --- Release number: git exists only in this stage. Nothing here may fail the build ---
FROM python:3.12-slim-trixie@sha256:df5f432ededef71dda688441d1e57f631b2427541ac6cce5cf65da41745d3f76 AS release
COPY scripts/release-number.sh /release-number.sh
ARG RAILWAY_GIT_COMMIT_SHA
# One step after the ARG: a failed install is not kept in the cache for the next commit
RUN { apt-get update && apt-get install -y --no-install-recommends git ca-certificates; } || true; \
    sh /release-number.sh "$RAILWAY_GIT_COMMIT_SHA" > /release.txt || true

# Pinned to Debian trixie for GDAL 3.10 (bookworm ships 3.6, too old for Django's GIS fixes)
FROM python:3.12-slim-trixie@sha256:df5f432ededef71dda688441d1e57f631b2427541ac6cce5cf65da41745d3f76

# --- System deps (GDAL/GEOS/PROJ + build tools) ---
ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update && apt-get install -y --no-install-recommends \
    gdal-bin libgdal-dev libgeos-dev proj-bin libproj-dev postgresql-client\
    build-essential gcc \
    # fonts of the shared pictures (activities/utils/image_basics.py)
    fonts-inter fonts-dejavu-core fonts-wqy-microhei \
    # optional but useful:
    curl ca-certificates \
 && rm -rf /var/lib/apt/lists/* \
 && python3 -c "import subprocess, sys; v = subprocess.check_output(['gdal-config', '--version'], text=True).strip(); print('GDAL', v); sys.exit(0 if tuple(map(int, v.split('.')[:2])) >= (3, 9) else 'GDAL >= 3.9 required, found ' + v)"

# Python setup
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

# Leverage Docker layer caching for deps
COPY requirements.txt .
RUN pip install --upgrade pip \
 && pip install --no-cache-dir -r requirements.txt

# Copy project
COPY . .
COPY --from=client /src/static/app/ /app/static/app/
RUN python3 -m whitenoise.compress -q static/app/assets

# make sure the logs directory exists
RUN mkdir -p /app/core/logs

# Copy and make the startup script executable
COPY start.sh /app/start.sh
RUN chmod +x /app/start.sh

# Default envs (override in Render/compose as needed)
ENV DJANGO_SETTINGS_MODULE=core.settings \
    WEB_CONCURRENCY=2

# Expose app port (for local compose)
EXPOSE 8000

# The release's number, for core/version.py; empty without a tag or an answer. Last, so the layers above stay cached
COPY --from=release /release.txt /app/release.txt

# Use the startup script instead of direct gunicorn
CMD ["/app/start.sh"]