FROM node:24.22.3-bookworm-slim@sha256:873f586f3794f52281bd039bf02c048a0be08fde619338f9941bad1eb6b34530 AS dashboard
WORKDIR /build
RUN apt-get update \
    && apt-get upgrade -y \
    && rm -rf /var/lib/apt/lists/*
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/ ./
RUN npm run build

FROM ghcr.io/astral-sh/uv:0.13.9@sha256:d3b601f0c7b118bc1753febf7c41cc80981df678445e0254284eecf84db79a7d AS uv

FROM python:3.13.18-slim-bookworm@sha256:f0fa218d5b06f9b9235024fa061cde2cb141f726de52134471053d2d9b5324a3
ENV PYTHONUNBUFFERED=1 \
    UV_PYTHON_DOWNLOADS=never \
    UV_NO_CACHE=1 \
    XDG_CACHE_HOME=/tmp/cache \
    XDG_CONFIG_HOME=/tmp/config \
    PLAYWRIGHT_BROWSERS_PATH=/opt/playwright \
    DATASCRAPER_STORAGE=/data
WORKDIR /app
COPY --from=uv /uv /usr/local/bin/uv
COPY .python-version pyproject.toml uv.lock README.md ./
RUN apt-get update \
    && apt-get upgrade -y \
    && apt-get install -y --no-install-recommends libatomic1 \
    && uv sync --locked --no-dev \
    && .venv/bin/python -m playwright install --with-deps chromium \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --gid 10001 datascraper \
    && useradd --uid 10001 --gid 10001 --create-home datascraper \
    && install -d -m 0750 -o datascraper -g datascraper /data
COPY datascraper/ datascraper/
COPY --from=dashboard /build/dist frontend/dist/
COPY LICENSE THIRD_PARTY_NOTICES.md ./
USER datascraper
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=3s CMD ["/app/.venv/bin/python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/health', timeout=2).read()"]
CMD ["/app/.venv/bin/python", "-m", "uvicorn", "datascraper.api:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1"]
