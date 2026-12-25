# --- Client build: Node exists only in this stage ---
FROM node:24-slim@sha256:57701ab7c5e907b8a28c043c4ae5dad66156fc2016bc05602f07d688cf2c0202 AS client
WORKDIR /src/web
COPY web/package.json web/package-lock.json web/.npmrc ./
RUN npm ci --ignore-scripts --no-audit --no-fund
COPY api/schema/v1.json /src/api/schema/v1.json
COPY static/css/design-tokens.css /src/static/css/design-tokens.css
COPY web/ ./
RUN node scripts/generate.mjs && node_modules/.bin/vite build --config vite.config.ts

# Pinned to Debian trixie for GDAL 3.10 (bookworm ships 3.6, too old for Django's GIS fixes)
FROM python:3.11-slim-trixie@sha256:460ebf263e489b10d56154d7e3f4380623a3dbbb28c1c71d49a0a9766864801d

# --- System deps (GDAL/GEOS/PROJ + build tools) ---
ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update && apt-get install -y --no-install-recommends \
    gdal-bin libgdal-dev libgeos-dev proj-bin libproj-dev postgresql-client\
    build-essential gcc \
    # fonts of the shared pictures (activities/utils/image_basics.py)
    fonts-dejavu-core fonts-wqy-microhei \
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

# Use the startup script instead of direct gunicorn
CMD ["/app/start.sh"]