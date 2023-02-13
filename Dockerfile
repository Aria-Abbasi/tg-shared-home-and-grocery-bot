# syntax=docker/dockerfile:1
FROM python:3.12-slim AS builder

ENV PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_NO_CACHE_DIR=1 \
    PYTHONDONTWRITEBYTECODE=1

WORKDIR /build
COPY pyproject.toml README.md ./
COPY config.py logging_setup.py main.py time_utils.py ./
COPY bot ./bot
COPY db ./db
COPY nlp ./nlp
COPY scheduler ./scheduler
COPY services ./services
COPY vision ./vision

RUN python -m venv /opt/venv \
    && /opt/venv/bin/python -m pip install --upgrade pip \
    && /opt/venv/bin/python -m pip install .

FROM python:3.12-slim AS runtime

ENV PATH="/opt/venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    DATABASE_PATH=/data/pantry.db

RUN groupadd --system app \
    && useradd --system --gid app --home-dir /app --shell /usr/sbin/nologin app \
    && mkdir -p /app /data \
    && chown -R app:app /app /data

COPY --from=builder /opt/venv /opt/venv

WORKDIR /app
COPY --chown=app:app config.py logging_setup.py main.py time_utils.py ./
COPY --chown=app:app bot ./bot
COPY --chown=app:app db ./db
COPY --chown=app:app nlp ./nlp
COPY --chown=app:app scheduler ./scheduler
COPY --chown=app:app services ./services
COPY --chown=app:app vision ./vision

USER app
VOLUME ["/data"]

HEALTHCHECK --interval=30s --timeout=10s --start-period=20s --retries=3 \
  CMD ["python", "main.py", "--check"]

ENTRYPOINT ["python", "main.py"]
