FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONIOENCODING=utf-8 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    HOST=0.0.0.0 \
    PORT=8000 \
    SCOUT_DATA_DIR=/data \
    FORWARDED_ALLOW_IPS=*

WORKDIR /srv
# Pinned, audited dependency set first (cached layer), then the package without re-resolving.
COPY requirements.lock ./
RUN pip install -r requirements.lock
COPY pyproject.toml README.md ./
COPY src ./src
COPY app ./app
RUN pip install --no-deps . \
    && useradd --create-home --uid 10001 scout \
    && mkdir -p /data && chown scout /data

USER scout
EXPOSE 8000
VOLUME ["/data"]
HEALTHCHECK --interval=30s --timeout=3s CMD python -c "import urllib.request,os; urllib.request.urlopen(f'http://127.0.0.1:{os.environ[\"PORT\"]}/api/health')"
# Exactly one worker: run buffers and limits live in-process (see app/api.py).
# FORWARDED_ALLOW_IPS=* trusts the platform's proxy for the client IP; keep the
# container reachable only through that proxy.
CMD ["sh", "-c", "exec uvicorn app.api:app --host \"$HOST\" --port \"$PORT\" --workers 1 --proxy-headers --forwarded-allow-ips \"$FORWARDED_ALLOW_IPS\" --timeout-graceful-shutdown 20 --no-server-header"]
