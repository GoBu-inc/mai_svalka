# docs/06_PROD_DEPLOY.md — runbook продакшен-деплоя mai_svalka

Прод-стек: `docker-compose.prod.yml` (**12 сервисов**: `db`, `pgbouncer`, `redis`, `redis-cache`, `minio`, `ml-service`, `backend`, `worker`, `worker-bulk`, `bot`, `scraper`, `proxy`). Наружу открыты **только 80/443** у `proxy` (Caddy + статика React-бандла). Образы non-root (`app`, uid `10001`), секреты обязательны, тома изолированы от dev-стенда (`name: mai_svalka_prod`, префикс `prod_`).

## 0. Требования

* Linux VPS (рекомендуется 8+ GB RAM / 2+ vCPU), Docker Engine + Compose v2;
* домен, A-запись которого указывает на IP сервера (для Let's Encrypt HTTPS);
* firewall: входящие только `22`, `80`, `443` (остальное — исходящие);
* git-репозиторий проекта на сервере (например `/opt/mai_svalka`).

## 1. `.env.prod` (секреты и домен)

```bash
cd /opt/mai_svalka
python3 scripts/init_prod_env.py            # создаёт .env.prod (chmod 600), секреты случайные
nano .env.prod
```

Обязательные/основные переменные (см. `.env.prod.example`):

| Переменная | Значение |
|---|---|
| `SITE_ADDRESS` | `example.com` — Caddy сам получит Let's Encrypt HTTPS (80 → 443). `:80` — только локальный тест без TLS |
| `PUBLIC_WEB_URL` | `https://example.com` (ссылки в ответах бота и `og:url`) |
| `CORS_ORIGINS` | `https://example.com` (через запятую; `"*"` при credentials блокируется `resolve_cors_config`) |
| `ACME_EMAIL` | необязательно, e-mail для Let's Encrypt (подставляется через `ACME_EMAIL_DIRECTIVE`) |
| `ALLOWED_HOSTS` | хосты для `TrustedHostMiddleware` (дефолт `${SITE_ADDRESS:-localhost},localhost,127.0.0.1,backend`) |
| `TELEGRAM_BOT_TOKEN` | токен бота (передаётся только в `bot`, в `backend` **не** выдаётся) |
| `TG_ADMIN_CHAT_ID` | числовой id админ-чата (используется также для TG-алертов `alerts_worker.py` и `backup.sh`) |
| `DEEPSEEK_API_KEY` | ключ DeepSeek |
| `TG_API_ID` / `TG_API_HASH` / `TG_SESSION_STRING` | Telethon-сессия сборщика (или `TG_COLLECTOR_ENABLED=false`) |
| `VITE_TG_BOT_URL` / `VITE_CONTACT_URL` | необязательные build args фронтенда (`proxy`) |

`POSTGRES_PASSWORD`, `REDIS_PASSWORD`, `MINIO_ROOT_PASSWORD`, `ADMIN_API_TOKEN`, `SCRAPER_INGEST_TOKEN`, `BOT_INGEST_TOKEN`, `ANON_TOKEN_HMAC_SECRET`, `TG_WEBAPP_DATA_SECRET`, `METRICS_TOKEN` генерируются скриптом `scripts/init_prod_env.py`. **Не** печатайте их значения в логи/тикеты.

Дополнительные переменные Волн 1–5:

| Переменная | Назначение |
|---|---|
| `ML_SERVICE_URL` | `http://ml-service:8090` (в prod `backend`/`worker`/`worker-bulk` собираются с `INSTALL_ML=false` без PyTorch) |
| `REDIS_CACHE_URL` | `redis://:<пароль>@redis-cache:6379/0` (`allkeys-lru` кэш отдельно от `noeviction` `REDIS_URL`) |
| `DB_USE_PGBOUNCER` | `true` (в prod `backend` ходит через `pgbouncer:6432`; миграции — через `DATABASE_DIRECT_URL` в `db:5432`) |
| `ENABLE_API_DOCS` | `false` в prod (отключает `/docs`, `/redoc`, `/openapi.json` на уровне FastAPI и Caddy) |
| `LOG_FORMAT` | `json` в prod (`ts`, `level`, `logger`, `msg`, `request_id`, без сырых `q`/`filename`) |
| `METRICS_TOKEN` | Опциональный токен доступа к внутреннему `/metrics` (`X-Metrics-Token` / `Bearer`) |
| `SENTRY_DSN` | Опциональный DSN Sentry (пустой → no-op) |
| `ALLOW_BOT_TOKEN_FALLBACK` | В prod строго `false`: `BOT_INGEST_TOKEN != SCRAPER_INGEST_TOKEN` |
| `FORWARDED_ALLOW_IPS` | Доверенные прокси uvicorn (дефолт `127.0.0.1,10.0.0.0/8,172.16.0.0/12,192.168.0.0/16`, без `'*'`) |
| `TG_WEBAPP_DATA_SECRET` / `TG_WEBAPP_MAX_AGE_SECONDS` / `ENABLE_TMA` | Параметры TMA (`POST /auth/telegram-webapp`) |
| `SCRAPER_ALLOW_INSECURE_TLS` | Дефолт `false` |

## 2. Запуск стека

```bash
alias dcprod='docker compose --env-file .env.prod -f docker-compose.prod.yml'

# 1) инфраструктура: PostgreSQL + PgBouncer + Redis (broker/state + cache) + MinIO
dcprod up -d db pgbouncer redis redis-cache minio

# 2) миграции Alembic (напрямую в db:5432 через DATABASE_DIRECT_URL)
dcprod run --rm backend alembic upgrade head

# 3) сборка образов (backend/worker/bot без PyTorch, ml-service с закреплённым CPU torch) и запуск
dcprod up -d --build

# 4) статус: 12 контейнеров Up, healthchecks зелёные
dcprod ps
```

Первый старт `ml-service` скачает модели HuggingFace (~2.1 ГБ) в отдельный **prod-том `prod_hf_cache`** (`/home/app/.cache/huggingface`), не пересекающийся с dev `mai_svalka_hf_cache`. Образы `backend`, `worker`, `worker-bulk` и `bot` не содержат `torch`/`sentence_transformers`.

## 3. Проверка после запуска

```bash
# liveness и readiness через Caddy (в prod /health/ready скрывает тексты исключений и llm_status)
curl -fsS https://example.com/api/health/live
curl -fsS https://example.com/api/health/ready

# SPA-статика
curl -fsS -o /dev/null -w '%{http_code}\n' https://example.com/
curl -fsS -o /dev/null -w '%{http_code}\n' https://example.com/library

# /internal/*, /metrics, /docs, /redoc, /openapi.json закрыты снаружи на Caddy (403)
for p in /internal/ingest/material /api/internal/ugc/materials /metrics /api/metrics /docs /api/docs /openapi.json /api/openapi.json; do
  printf '%s -> %s\n' "$p" "$(curl -s -o /dev/null -w '%{http_code}' "https://example.com${p}")"
done

# порты наружу: только 80/443 у proxy
dcprod ps
```

Для Telegram/WhatsApp/VK превью ссылок `deploy/Caddyfile` маршрутизирует ботов краулеров на `/og/*` (`backend:8000/og/...`).

## 4. Бэкапы (cron), TG-алерты и проверка восстановления

`scripts/backup.sh` работает под `umask 077`, делает `pg_dump -Fc --no-owner --no-acl`, проверяет **`pg_restore --list`** через одноразовый `docker run --rm -v "${WORK_DEST_ABS}:/dump:ro"` (без передачи большого дампа по `exec` stdin), выполняет потоковый `mc mirror` бакета MinIO (`assert MINIO_FILES > 0`), архивирует state-тома (`BACKUP_INCLUDE_STATE=1`), формирует `SHA256SUMS`, шифрует (`age` или `openssl aes-256-cbc pbkdf2 iter=600000`), ротирует архивы старше `RETENTION_DAYS` (14 дней) и отправляет **TG-алерты** при ошибке бэкапа или заполнении диска `> BACKUP_DISK_ALERT_PCT` (`85%`).

| Переменная | Назначение |
|---|---|
| `BACKUP_REQUIRE_ENCRYPTION` | На проде рекомендуется `1` |
| `BACKUP_AGE_RECIPIENT` / `BACKUP_AGE_RECIPIENTS_FILE` / `BACKUP_AGE_IDENTITY` | Шифрование/расшифровка `*.tar.gz.age` |
| `BACKUP_PASSPHRASE_FILE` | Файл с паролем (`chmod 600`) для `*.tar.gz.enc` |
| `BACKUP_INCLUDE_STATE` | `1` по умолчанию: `scraper_state`, `scraper_seed`, `app_state`, `tg_staging`, `caddy_data` |
| `BACKUP_INCLUDE_ENV` | `0` по умолчанию; `1` допустим **строго** при активном шифровании |
| `BACKUP_DISK_ALERT_PCT` | Порог диска для TG-алерта (дефолт `85`) |
| `BACKUP_OFFSITE_RCLONE_DEST` / `BACKUP_OFFSITE_DIR` | Offsite-копирование |
| `ALLOW_EMPTY_MINIO` | `0` по умолчанию |

```bash
# проверка конфигурации
COMPOSE_FILE=docker-compose.prod.yml ENV_FILE=.env.prod \
  BACKUP_ROOT=/var/backups/mai_svalka ./scripts/backup.sh --dry-run

# ежедневный cron (03:17 UTC)
( crontab -l 2>/dev/null; echo '17 3 * * * cd /opt/mai_svalka && COMPOSE_FILE=docker-compose.prod.yml ENV_FILE=.env.prod BACKUP_ROOT=/var/backups/mai_svalka BACKUP_REQUIRE_ENCRYPTION=1 BACKUP_PASSPHRASE_FILE=/etc/mai_svalka/backup.pass ./scripts/backup.sh >> /var/log/mai_svalka_backup.log 2>&1' ) | crontab -

# проверка архива без остановки сервисов
BACKUP_PASSPHRASE_FILE=/etc/mai_svalka/backup.pass \
  ./scripts/restore.sh --verify-only /var/backups/mai_svalka/<TS>.tar.gz.enc

# боевое восстановление
./scripts/restore.sh --yes /var/backups/mai_svalka/<TS>.tar.gz.enc
```

`restore.sh` до остановки сервисов проверяет внешний `.sha256`, `SHA256SUMS` и точные манифесты `minio/`/`state/`, и поднимает сервисы обратно только после успешного завершения всех шагов.

## 5. Обновление версии

```bash
git pull
dcprod up -d --build
dcprod exec backend alembic upgrade head        # если были миграции
dcprod ps
```

## 6. Сеть, hardening и эксплуатация (`W1-05`, `W5-03`, `W5-04`)

* **Сегментация сетей:** `edge-net` (`proxy`, `backend`), `data-net` (`internal: true` — `db`, `pgbouncer`, `redis`, `redis-cache`, `minio`, `ml-service`, `backend`, `worker`, `worker-bulk`, `scraper`; `proxy` не имеет маршрута к БД/Redis/MinIO), `egress-net` (исходящий доступ наружу).
* **Container hardening:** `cap_drop: ["ALL"]`, `security_opt: ["no-new-privileges:true"]`, `read_only: true` + `tmpfs`, `pids_limit`, `memswap_limit`, non-root uid `10001` (для `minio` существующих томов при миграции выполнить `chown -R 10001:10001`). Healthchecks включены для всех сервисов.
* **Least privilege (`W1-05`):** у 5 app-сервисов нет общего `env_file`; `BOT_INGEST_TOKEN != SCRAPER_INGEST_TOKEN`; `bot` не видит DB/Redis/MinIO/DeepSeek/Scraper; `backend` не видит `TELEGRAM_BOT_TOKEN`.
* **Redis split (`W5-03`):** `redis` (`--requirepass --appendonly yes --maxmemory 128mb --maxmemory-policy noeviction`) хранит очереди/локи/`rl:*`/`llm_budget:*`/`llm_cb:*`/FSM; `redis-cache` (`--requirepass --save "" --appendonly no --maxmemory 128mb --maxmemory-policy allkeys-lru`) хранит кэш `/search/ai` v6, версии и профили.
* **PostgreSQL + PgBouncer:** `db` (`mem_limit: 2g`, `shm_size: 256m`, `shared_buffers=512MB`, `statement_timeout=15000`, `idle_in_transaction_session_timeout=30000`), перед `backend` стоит `pgbouncer` (`pool_mode=transaction`, `max_client_conn=200`, `default_pool_size=25`).
* **Caddy (`deploy/Caddyfile`):** `{$ACME_EMAIL_DIRECTIVE:}`, JSON access-логи, `transport http { dial_timeout 5s; response_header_timeout 120s }`, `403` на `/metrics`/`/docs*`/`/redoc*`/`/openapi.json`/`/internal*`, разделённые CSP / `X-Frame-Options` для `/api/materials/download/*` (`SAMEORIGIN`) и TMA (`frame-ancestors 'self' https://web.telegram.org ...`), лимит тела API `320MB`.
* **Мониторинг и TG-алерты:** `/metrics` (Prometheus, 7 групп метрик) закрыт снаружи на Caddy; `bot_routers/alerts_worker.py` периодически опрашивает `/health/ready` и `GET /scraper/alerts-status` и шлёт алерты с дедупом в `TG_ADMIN_CHAT_ID` при недоступности `backend`/`scraper`, `outbox dead > 0`, зависшем локе `> 15 мин` и стоп-кране DeepSeek.
* **CI security-сканы (`.github/workflows/ci.yml`):** `pip-audit`, `npm audit --omit=dev --audit-level=high`, `gitleaks`, `trivy` fs/config, `caddy validate`, `bash -n` для `backup.sh`/`restore.sh`.
* **Тома:** никогда не запускайте `down -v` на проде (удалит `prod_pgdata`, `prod_miniodata`, `prod_hf_cache`, `prod_redisdata`, `prod_caddy_data`).
