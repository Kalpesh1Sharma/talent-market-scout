# syntax=docker/dockerfile:1
ARG NODE_IMAGE=node:24-bookworm-slim
ARG PYTHON_IMAGE=python:3.12-slim-bookworm
ARG UV_IMAGE=ghcr.io/astral-sh/uv:0.13.14

FROM ${NODE_IMAGE} AS frontend
WORKDIR /build/frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/index.html frontend/vite.config.ts frontend/tsconfig.json ./
COPY frontend/public/scout.svg ./public/scout.svg
COPY frontend/src/ ./src/
RUN VITE_API_BASE_URL= npm run build

FROM ${UV_IMAGE} AS uv

FROM ${PYTHON_IMAGE} AS python-deps
COPY --from=uv /uv /usr/local/bin/uv
WORKDIR /build
ENV UV_PROJECT_ENVIRONMENT=/opt/scout-venv \
    UV_PYTHON_DOWNLOADS=never \
    UV_LINK_MODE=copy \
    UV_COMPILE_BYTECODE=1
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --no-install-project --python /usr/local/bin/python

FROM ${PYTHON_IMAGE} AS runtime
RUN groupadd --gid 1000 scout \
    && useradd --uid 10001 --gid scout --no-create-home --shell /usr/sbin/nologin scout \
    && install -d -m 0750 -o scout -g scout /var/lib/scout
WORKDIR /app
COPY --from=python-deps /opt/scout-venv /opt/scout-venv
COPY src/talent_market_scout/*.py ./src/talent_market_scout/
COPY src/talent_market_scout/jobs/*.py ./src/talent_market_scout/jobs/
COPY demo/catalogue/ ./demo/catalogue/
COPY --from=frontend /build/frontend/dist/ ./frontend/dist/
ENV PATH=/opt/scout-venv/bin:$PATH \
    PYTHONPATH=/app/src \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    SCOUT_PUBLIC_DEMO=true \
    SCOUT_PUBLIC_SANDBOX=true \
    SCOUT_DEMO_REPORT_DIR=/app/demo/catalogue \
    SCOUT_READ_ONLY=true \
    SCOUT_ENABLE_LIVE=false \
    SCOUT_ENABLE_ANALYSIS_MODELS=false \
    SCOUT_DB_PATH=/var/lib/scout/checkpoints.sqlite3 \
    SCOUT_REPORTS_DB_PATH=/var/lib/scout/reports.sqlite3 \
    SCOUT_BUDGET_PATH=/var/lib/scout/adzuna-budget.sqlite3
USER 10001:1000
EXPOSE 10000
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD ["python", "-c", "import os, urllib.request; urllib.request.urlopen('http://127.0.0.1:' + os.getenv('PORT', '10000') + '/health', timeout=3).close()"]
CMD ["sh", "-c", "exec uvicorn talent_market_scout.api:app --host 0.0.0.0 --port ${PORT:-10000} --workers 1 --http h11 --limit-concurrency 32 --timeout-keep-alive 5 --h11-max-incomplete-event-size 16384 --no-access-log"]
