# Многостадийный образ scraper (Фаза 24, Пакет B2).
#   * `dev`  — локальный стенд: bind-mount ./scraper:/app, запуск от root (как раньше).
#   * `prod` — docker-compose.prod.yml: non-root пользователь `app`, права на
#              /app/.state (чекпоинты/сессия) и /staging (общий том tg_staging).

FROM python:3.12-slim AS base

WORKDIR /app

# Фаза 18: часовой пояс Europe/Moscow для расписаний (TZ=Europe/Moscow в compose).
# Пакет E: официальные сертификаты Минцифры РФ (Russian Trusted Root/Sub CA) —
# в системный store, чтобы `mai.ru` и госсайты проверялись без `verify=False`.
COPY certs/russian_trusted_root_ca.pem /usr/local/share/ca-certificates/russian_trusted_root_ca.crt
COPY certs/russian_trusted_sub_ca.pem /usr/local/share/ca-certificates/russian_trusted_sub_ca.crt
RUN apt-get update && apt-get install -y --no-install-recommends tzdata ca-certificates \
    && update-ca-certificates \
    && rm -rf /var/lib/apt/lists/*

# Лёгкий образ: НИКАКИХ torch / sentence-transformers / локальных ML-моделей.
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PYTHONPATH=/app:/opt

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY . .
COPY --from=mai_shared mai_common /opt/mai_common
RUN chmod -R a+rX /opt/mai_common

# --- dev ---
FROM base AS dev
COPY requirements-dev.txt ./
RUN pip install --no-cache-dir -r requirements-dev.txt \
    && mkdir -p /app/.state /staging
CMD ["python", "-m", "scraper", "scheduler"]

# --- prod: non-root ---
FROM base AS prod
ENV HOME=/home/app \
    SCRAPER_HEALTH_PORT=9100

# Пакет F1: non-root `app` (uid 10001) пишет:
#   * /app/.state (checkpoint'ы, telegram-сессия, scheduler_state.json, LLM-бюджет) — chown;
#   * /staging (общий том tg_staging: скачанные файлы TG до ингеста) — chown;
#   * объединённый CA-бандл Минцифры — в /tmp (`tls_ca.py`, каталог 1777);
#   * /app/seed (tg_channels.yaml дописывает админ-бот) — внутри /app, chown.
RUN useradd --create-home --uid 10001 --shell /usr/sbin/nologin app \
    && mkdir -p /app/.state /app/seed /staging \
    && chown -R app:app /home/app /app /staging

USER app
EXPOSE 9100
CMD ["python", "-u", "-m", "scraper", "scheduler"]
