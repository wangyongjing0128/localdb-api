# syntax=docker/dockerfile:1
FROM --platform=linux/amd64 python:3.12.11-slim-bookworm@sha256:c00fc7b44d844b6da22861ec24af43968a5200eac4ec607b4725d585165d6b49

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

COPY requirements.lock /app/requirements.lock
RUN python -m pip install --no-cache-dir --require-hashes --requirement requirements.lock

COPY src/localdb_api /app/localdb_api

RUN groupadd --gid 10001 localdb-api \
    && useradd --uid 10001 --gid localdb-api --no-create-home --shell /usr/sbin/nologin localdb-api \
    && mkdir -p /config /data

USER 10001:10001

EXPOSE 8000

CMD ["python", "-m", "localdb_api", "--config", "/config/config.yaml", "--host", "0.0.0.0", "--port", "8000"]
