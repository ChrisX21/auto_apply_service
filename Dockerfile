FROM python:3.12-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PLAYWRIGHT_BROWSERS_PATH=/ms-playwright

WORKDIR /srv

# libatomic1: Playwright's bundled Node.js needs it on arm64 before it can install Chromium.
RUN apt-get update \
 && apt-get install -y --no-install-recommends libatomic1 \
 && rm -rf /var/lib/apt/lists/*

COPY pyproject.toml ./
COPY app ./app
RUN pip install . \
 && playwright install --with-deps chromium \
 && rm -rf /var/lib/apt/lists/*

# Run as uid 1000 (the default "pi" user) so ./data on the host stays writable.
RUN useradd -u 1000 -m app && mkdir -p /srv/data && chown -R app /srv /ms-playwright
USER app

# Set by CI to the git commit; shown on the dashboard and in /healthz.
ARG APP_VERSION=dev
ENV APP_VERSION=$APP_VERSION
LABEL org.opencontainers.image.source="https://github.com/ChrisX21/auto_apply_service"

EXPOSE 8000
HEALTHCHECK --interval=15s --timeout=5s --start-period=90s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=4)"
CMD ["python", "-m", "app.main"]
