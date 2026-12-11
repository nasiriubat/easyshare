FROM python:3.12-slim AS base

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_LINK_MODE=copy \
    UV_COMPILE_BYTECODE=1

# Time zone names (Settings, Region) need the zone database; slim images may not carry it.
RUN apt-get update && apt-get install -y --no-install-recommends tzdata && rm -rf /var/lib/apt/lists/*
RUN pip install --no-cache-dir uv==0.11.19

WORKDIR /app
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --frozen --no-dev --no-install-project

COPY easyshare ./easyshare
COPY migrations ./migrations
RUN uv sync --frozen --no-dev

COPY deploy/entrypoint.sh /usr/local/bin/easyshare-entrypoint
RUN chmod 755 /usr/local/bin/easyshare-entrypoint \
    && useradd --system --uid 10001 --home-dir /app easyshare \
    && mkdir -p /data/convert && chown -R easyshare:easyshare /data && chmod 700 /data

USER easyshare
ENV PATH="/app/.venv/bin:${PATH}" \
    EASYSHARE_DATA_DIR=/data \
    EASYSHARE_ENV_FILE=/data/easyshare.env
VOLUME ["/data"]
ENTRYPOINT ["easyshare-entrypoint"]
CMD ["web"]
