# Sundial Engine — Slim Production Backend Container
# Single-stage Python 3.12 image: FastAPI + pure-Python CSP/SA solver + ReportLab PDF
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    APP_ENV=production \
    DATA_DIR=/data \
    REVISIONS_DIR=/data/revisions \
    BRAND_ASSETS_DIR=/app/brand \
    PORT=8000

WORKDIR /app

# Install lean cross-platform Python runtime dependencies only
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

# Copy backend application modules, generic schema config, and swappable print brand marks
COPY src ./src
COPY configs/institution_schema.json ./configs/institution_schema.json
COPY frontend/public/brand ./brand

# Create persistent storage mount points and drop root privileges
RUN useradd --create-home --shell /bin/sh appuser \
    && mkdir -p /data/revisions /data/uploads /data/processed \
    && chown -R appuser:appuser /app /data

USER appuser

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD python -c "import os, urllib.request; port = os.getenv('PORT', '8000'); resp = urllib.request.urlopen(f'http://127.0.0.1:{port}/health', timeout=4); assert resp.status == 200"

# Single worker (--workers 1) aligns with low RAM limits and single-node fcntl.flock revision locking
CMD ["sh", "-c", "uvicorn src.api.main:app --host 0.0.0.0 --port ${PORT:-8000} --workers 1 --proxy-headers --forwarded-allow-ips='*'"]
