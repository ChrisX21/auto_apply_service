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

EXPOSE 8000
CMD ["python", "-m", "app.main"]
