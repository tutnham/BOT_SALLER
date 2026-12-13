FROM node:22-alpine AS web
WORKDIR /web
COPY client-bot/package.json client-bot/package-lock.json ./
RUN npm ci
COPY client-bot/ ./
RUN npm run build

FROM python:3.11-slim

WORKDIR /app

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    WEB_DIR=/app/web \
    MEDIA_DIR=/app/data/media

RUN apt-get update \
    && apt-get install -y --no-install-recommends curl \
    && rm -rf /var/lib/apt/lists/* \
    && adduser --disabled-password --gecos "" --uid 1000 appuser

COPY shop-bot/requirements.txt .
RUN pip install --upgrade pip \
    && pip install -r requirements.txt

COPY shop-bot/ .
COPY --from=web /web/dist /app/web

RUN mkdir -p /app/data/media \
    && chown -R appuser:appuser /app

USER appuser

EXPOSE 8000

HEALTHCHECK CMD curl -f http://127.0.0.1:8000/ready || exit 1

CMD ["sh", "-c", "alembic upgrade head && exec uvicorn app.main:app --host 0.0.0.0 --port 8000 --proxy-headers --forwarded-allow-ips=${FORWARDED_ALLOW_IPS:-127.0.0.1}"]
