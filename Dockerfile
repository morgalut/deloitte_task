FROM ghcr.io/astral-sh/uv:python3.12-bookworm-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    PATH="/app/.venv/bin:$PATH"

RUN apt-get update \
    && apt-get install -y --no-install-recommends libgomp1 \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --create-home --uid 10001 app

WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --no-install-project

# Keep an editable install: Settings resolves data/facts and data/raw relative to src/.
COPY src ./src
COPY scripts ./scripts
COPY migrations ./migrations
COPY alembic.ini ./
COPY data/facts ./data/facts
RUN uv sync --locked --no-dev \
    && mkdir -p /app/data/raw \
    && chown app:app /app/data/raw

USER app
# The API. Hosts such as Render choose the port with PORT. Loading the data is a separate command, see
# docker-compose.yml.
CMD ["sh", "-c", "exec uvicorn airport_intel.main:app --host 0.0.0.0 --port ${PORT:-8000}"]
