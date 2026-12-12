# FlatSplit SaaS image. python slim is multi-arch, so this builds natively on an Oracle A1 (arm64) VM.
#   docker build -t flatsplit .                  # web + worker (default target)
#   docker build -t flatsplit-backup --target backup .
FROM python:3.13-slim AS base
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1 \
    TZ=Asia/Kolkata FLATSPLIT_MODE=saas FLATSPLIT_DATA=/data FLATSPLIT_SECRETS_DIR=/data/secrets \
    FLATSPLIT_HOST=0.0.0.0 FLATSPLIT_PORT=8000
RUN apt-get update && apt-get install -y --no-install-recommends tzdata ca-certificates \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --uid 10001 --create-home --shell /usr/sbin/nologin app \
    && mkdir -p /data && chown app:app /data && chmod 700 /data
WORKDIR /app
COPY requirements.lock.txt .
# test-only pins are skipped in the image
RUN grep -vE '^(pytest|pluggy|iniconfig|httpx|httpcore)==' requirements.lock.txt > /tmp/req.txt \
    && pip install -r /tmp/req.txt && rm /tmp/req.txt
COPY app ./app
COPY static ./static
COPY PRIVACY.md ./PRIVACY.md
COPY docs/PRIVACY.md ./docs/PRIVACY.md

FROM base AS backup
USER root
RUN apt-get update && apt-get install -y --no-install-recommends rclone && rm -rf /var/lib/apt/lists/*
USER app
CMD ["python", "-m", "app.backup", "--loop"]

FROM base AS web
USER app
VOLUME ["/data"]
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=4)" || exit 1
CMD ["python", "-m", "app.server"]
