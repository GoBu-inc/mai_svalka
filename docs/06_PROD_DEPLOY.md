# docs/06_PROD_DEPLOY.md — runbook продакшен-деплоя mai_svalka

Прод-стек: `docker-compose.prod.yml` (9 сервисов: `db`, `redis`, `minio`, `backend`,
`worker`, `worker-bulk`, `bot`, `scraper`, `proxy`). Наружу открыты **только 80/443**
у `proxy` (Caddy + статика React-бандла). Образы non-root (`app`), секреты обязательны,
тома изолированы от dev-стенда (`name: mai_svalka_prod`, префикс `prod_`).

## 0. Требования

* Linux VPS (проверено под 8 GB RAM / 2+ vCPU), Docker Engine + Compose v2;
* домен, A-запись которого указывает на IP сервера (для Let's Encrypt HTTPS);
* firewall: входящие только `22`, `80`, `443` (остальное — исходящие);
* git-репозиторий проекта на сервере (например `/opt/mai_svalka`).

## 1. `.env.prod` (секреты и домен)

```bash
cd /opt/mai_svalka
python3 scripts/init_prod_env.py            # создаёт .env.prod (chmod 600), секреты случайные
nano .env.prod
```

Заполните вручную (всё остальное уже готово / имеет безопасные дефолты):

| Переменная | Значение |
|---|---|
| `SITE_ADDRESS` | `example.com` — Caddy сам получит Let's Encrypt HTTPS (80 → 443). `:80` — только локальный тест без TLS |
| `PUBLIC_WEB_URL` | `https://example.com` (ссылки в ответах бота) |
| `CORS_ORIGINS` | `https://example.com` (можно через запятую) |
| `ACME_EMAIL` | необязательно, e-mail для Let's Encrypt |
| `TELEGRAM_BOT_TOKEN` | токен бота |
| `TG_ADMIN_CHAT_ID` | числовой id админ-чата |
| `DEEPSEEK_API_KEY` | ключ DeepSeek |
| `TG_API_ID` / `TG_API_HASH` / `TG_SESSION_STRING` | Telethon-сессия сборщика (или `TG_COLLECTOR_ENABLED=false`) |
| `VITE_TG_BOT_URL` | необязательно: ссылка на Telegram-бота (кнопка на главной/в футере/в «Правилах»), например `https://t.me/mai_dump_bot`. Переменная **сборки** фронтенда (build arg `proxy`) |
| `VITE_CONTACT_URL` | необязательно: контакт администратора в окне «Правила и правообладателям» (переменная сборки фронтенда) |

`POSTGRES_PASSWORD`, `REDIS_PASSWORD`, `MINIO_ROOT_PASSWORD`, `ADMIN_API_TOKEN`,
`SCRAPER_INGEST_TOKEN`, `BOT_INGEST_TOKEN`, `ANON_TOKEN_HMAC_SECRET` уже сгенерированы
скриптом (`scripts/init_prod_env.py`, W1-05) — **не** печатайте их в тикеты/логи.
`.env.prod` в `.gitignore`, в git не попадает.

Дополнительные переменные безопасности и лимитов (W1-05, см. `.env.prod.example`):

| Переменная | Назначение |
|---|---|
| `ANON_TOKEN_HMAC_SECRET` | Обязательный секрет HMAC-SHA256 для `anon_token` и `owner_key_tg` (только `backend` и `bot`) |
| `ALLOW_BOT_TOKEN_FALLBACK` | В prod строго `false` (задано в compose): `BOT_INGEST_TOKEN` обязан быть непустым и отличаться от `SCRAPER_INGEST_TOKEN` |
| `FORWARDED_ALLOW_IPS` | Список доверенных прокси uvicorn (дефолт `127.0.0.1,10.0.0.0/8,172.16.0.0/12,192.168.0.0/16`, без `'*'`) |
| `TG_ADMIN_USER_IDS` | Опционально: CSV разрешённых `from_user.id` в групповом `TG_ADMIN_CHAT_ID` |
| `VOTE_RATE_PER_TOKEN_HOUR` / `VOTE_RATE_PER_IP_HOUR` / `VOTE_RATE_PER_DAY` | Лимиты `POST /materials/{mid}/vote` (дефолты `30` / `60` / `300`) |
| `TG_WEBAPP_DATA_SECRET` | **W4-05 (опционально для TMA)**: односторонний hex-ключ `HMAC_SHA256("WebAppData", TELEGRAM_BOT_TOKEN)` (`derive_webapp_data_secret()` из `scripts/init_prod_env.py`). Передаётся только в `backend` — сам `TELEGRAM_BOT_TOKEN` в prod `backend` **не** выдаётся |
| `TG_WEBAPP_MAX_AGE_SECONDS` | **W4-05**: максимальный возраст `auth_date` в `initData` TMA (дефолт `86400` с) |
| `ENABLE_TMA` | **W4-05**: включение пилота Telegram Mini App в `backend` и `bot` (дефолт `true`; кнопка `WebAppInfo` в боте появляется только при публичном `https://` `PUBLIC_WEB_URL`) |
| `SCRAPER_ALLOW_INSECURE_TLS` | Дефолт `false`: при `false` `config_json.verify_ssl=false` в `crawler.py` игнорируется с `WARNING` |
Повторная генерация: `python3 scripts/init_prod_env.py --force` (перезапишет
секреты — после этого нужно пересоздать контейнеры и пересоздать БД/MinIO-креды).

## 2. Запуск стека

Все команды — с явными `--env-file .env.prod -f docker-compose.prod.yml`
(удобно объявить алиас: `alias dcprod='docker compose --env-file .env.prod -f docker-compose.prod.yml'`).

```bash
# 1) инфраструктура: PostgreSQL + Redis + MinIO
dcprod up -d db redis minio

# 2) миграции Alembic (до старта backend/worker)
dcprod run --rm backend alembic upgrade head

# 3) сборка образов и запуск всех сервисов
dcprod up -d --build

# 4) статус: 9 контейнеров Up, db/redis/minio/backend/scraper — healthy
dcprod ps
```

Первый старт `backend`/`worker` скачает модели HuggingFace (~2.1 ГБ) в
**prod-том `prod_hf_cache`** (`HF_HOME=/home/app/.cache/huggingface`), поэтому
healthcheck `backend` имеет `start_period: 120s`. Этот том не пересекается с dev-томом
`mai_svalka_hf_cache`.

## 3. Проверка после запуска

```bash
# readiness через Caddy (HTTPS, снимается префикс /api → backend /health/ready)
curl -fsS https://example.com/api/health/ready
# ожидаем 200 и {"ok":true,"checks":{"db":"ok","redis":"ok","minio":"ok"},...}

# локально без домена (SITE_ADDRESS=:80)
curl -fsS http://localhost/api/health/ready

# SPA-статика и fallback
curl -fsS -o /dev/null -w '%{http_code}\n' https://example.com/
curl -fsS -o /dev/null -w '%{http_code}\n' https://example.com/library

# /internal/* закрыт снаружи на уровне Caddy (403, даже с валидным токеном)
curl -s -o /dev/null -w '%{http_code}\n' https://example.com/internal/ingest/material
curl -s -o /dev/null -w '%{http_code}\n' https://example.com/api/internal/ugc/materials

# порты наружу: только 80/443 у proxy
docker compose --env-file .env.prod -f docker-compose.prod.yml ps
# у db/redis/minio/backend/worker/worker-bulk/bot/scraper НЕТ published ports
```

Ожидаемые коды: readiness `200`; `/` и `/library` → `200` (SPA); оба `/internal`-запроса → `403`.

### 3.1. OpenGraph-превью ссылок (Пакет G)

`deploy/Caddyfile` маршрутизирует ботов-краулеров превью (`TelegramBot`, `WhatsApp`,
`vkShare`, `Discordbot`, `Twitterbot`, `facebookexternalhit`, `Slackbot`) на
`/m/{id}`, `/teachers/{id}`, `/forum/{id}` и `/` в `backend:8000/og/...` — они
получают минимальный HTML с `og:title`/`og:description`; обычные браузеры — SPA.

```bash
# бот Telegram получает OG-HTML с названием материала (не SPA index.html)
curl -fsS -A 'TelegramBot (like TwitterBot)' https://example.com/m/661 | grep -E 'og:(title|description|url)'
# обычный браузер получает SPA-оболочку
curl -fsS -A 'Mozilla/5.0' https://example.com/m/661 | grep '<title>'
# общее превью и счётчики каталога
curl -fsS -A 'TelegramBot' https://example.com/ | grep 'og:description'
```

`og:url` строится от `PUBLIC_WEB_URL` (обязателен в `.env.prod`) или от `Host`
запроса, поэтому в превью нет `localhost`. `pending`/`rejected` материалы и
`pending`-ветки форума в превью не попадают — отдаётся нейтральный шаблон.

## 4. Бэкапы (cron) и проверка восстановления

`scripts/backup.sh` (W0-05, `P1-29`; доработано в **W1-05**, `P2-19`) работает под `umask 077`, валидирует `MINIO_BUCKET` (`^[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]$` без `..`) и `RETENTION_DAYS`, собирает бэкап атомарно в `${DEST}.tmp.<PID>`, делает `pg_dump -Fc --no-owner --no-acl` (`assert TABLE_COUNT > 0`), потоковый `mc mirror` бакета MinIO через одноразовый `docker run --rm --network container:<minio>` с bind-mount (убран ×3 расход `/tmp` внутри rootfs контейнера `minio`, без подстановки секретов/имени бакета в строку `sh -c`, `assert MINIO_FILES > 0`, если не задан `ALLOW_EMPTY_MINIO=1`), опционально архивирует stateful-тома/каталоги (`scraper_state`, `scraper_seed`, `app_state`, `tg_staging`, `caddy_data`) и **только при включённом шифровании** (`age` или `openssl`) добавляет `ENV_FILE`, формирует `SHA256SUMS`, `chmod 700/600` и ротирует оба формата (каталоги и `.tar.gz.(enc|age)` + `.sha256`) старше `RETENTION_DAYS` (14 дней).

Новые опциональные переменные (см. `.env.prod.example`):

| Переменная | Назначение |
|---|---|
| `BACKUP_REQUIRE_ENCRYPTION` | На проде рекомендуется `1`: без ключа/пароля `backup.sh` завершится с ошибкой |
| `BACKUP_AGE_RECIPIENT` / `BACKUP_AGE_RECIPIENTS_FILE` | Шифрование в `*.tar.gz.age` (приоритетнее `openssl`) |
| `BACKUP_AGE_IDENTITY` | Приватный ключ `age` для `restore.sh` |
| `BACKUP_PASSPHRASE_FILE` | Путь к файлу с паролем (`chmod 600`) для `openssl enc -aes-256-cbc -pbkdf2 -iter 600000 -md sha256` в `*.tar.gz.enc` |
| `BACKUP_INCLUDE_STATE` | `1` по умолчанию: архивировать `scraper_state`, `scraper_seed`, `app_state`, `tg_staging`, `caddy_data` (отсутствующие пропускаются с логом); `0` или `--skip-state` — пропустить |
| `BACKUP_INCLUDE_ENV` | `0` по умолчанию; `1` / `--include-env` включает `ENV_FILE` **строго** при активном шифровании (`age`/`openssl`), иначе отказ |
| `BACKUP_OFFSITE_RCLONE_DEST` | Offsite-выгрузка через `rclone copy` (ошибка → ненулевой код) |
| `BACKUP_OFFSITE_DIR` | Offsite-копирование на внешний смонтированный каталог/NFS с проверкой `sha256` |
| `ALLOW_EMPTY_MINIO` | `0` по умолчанию (пустой бакет = авария); `1` — разрешить явно |

```bash
# проверка конфигурации и доступности db/minio без записи и удаления
COMPOSE_FILE=docker-compose.prod.yml ENV_FILE=.env.prod \
  BACKUP_ROOT=/var/backups/mai_svalka ./scripts/backup.sh --dry-run

# разовый прогон (с шифрованием через файл пароля или age)
cd /opt/mai_svalka
COMPOSE_FILE=docker-compose.prod.yml ENV_FILE=.env.prod \
  BACKUP_ROOT=/var/backups/mai_svalka BACKUP_REQUIRE_ENCRYPTION=1 \
  BACKUP_PASSPHRASE_FILE=/etc/mai_svalka/backup.pass ./scripts/backup.sh

# cron: ежедневно в 03:17 UTC (пример)
( crontab -l 2>/dev/null; echo '17 3 * * * cd /opt/mai_svalka && COMPOSE_FILE=docker-compose.prod.yml ENV_FILE=.env.prod BACKUP_ROOT=/var/backups/mai_svalka BACKUP_REQUIRE_ENCRYPTION=1 BACKUP_PASSPHRASE_FILE=/etc/mai_svalka/backup.pass ./scripts/backup.sh >> /var/log/mai_svalka_backup.log 2>&1' ) | crontab -
```

Проверка целостности и восстановление (`restore.sh` поддерживает каталоги и архивы `*.tar.gz.enc` / `*.tar.gz.age`, перезаписывает БД и бакет MinIO; без `--yes` или `--verify-only` ничего не делает):

```bash
# сухая проверка архива/каталога: расшифровка, SHA256SUMS и точная сверка списка minio/
BACKUP_PASSPHRASE_FILE=/etc/mai_svalka/backup.pass \
  ./scripts/restore.sh --verify-only /var/backups/mai_svalka/<TS>.tar.gz.enc

# реальное восстановление (окно обслуживания)
./scripts/restore.sh --yes /var/backups/mai_svalka/<TS>.tar.gz.enc   # БД + MinIO
./scripts/restore.sh --yes /var/backups/mai_svalka/<TS>              # каталог
./scripts/restore.sh --yes --skip-minio /var/backups/mai_svalka/<TS>
./scripts/restore.sh --yes --skip-state /var/backups/mai_svalka/<TS>
```

До остановки сервисов скрипт проверяет внешний `.sha256` (для зашифрованного архива), `SHA256SUMS` и **точное совпадение** списков файлов в `minio/` и `state/` с манифестом `SHA256SUMS` (любой лишний подброшенный файл отменяет восстановление до остановки стека и до `mc mirror --remove`). Затем останавливает app-сервисы, выполняет `pg_restore --clean --if-exists --single-transaction`, `mc mirror --overwrite --remove` (без интерполяции `MINIO_BUCKET`/секретов в строку `sh -c`) и (если не задан `--skip-state`) восстанавливает архивы состояния; `.env.prod` автоматически **не** перезаписывается. Поднимает сервисы обратно **только после успешного завершения всех шагов**. При аварии на этапе записи сервисы остаются остановленными (`CRITICAL: восстановление прервано...`) для предотвращения рассинхрона БД и MinIO. После успешного восстановления — снова `curl /api/health/ready`.

## 5. Обновление версии

```bash
git pull
dcprod up -d --build
dcprod exec backend alembic upgrade head        # если были миграции
dcprod ps
```

## 6. Замечания по безопасности и эксплуатации

* **Секреты и least privilege (W1-05)**: `.env.prod` — только на сервере (chmod 600, в git не коммитится).
  Общий `env_file: .env.prod` удалён у всех 5 app-сервисов `docker-compose.prod.yml` (`backend`, `worker`,
  `worker-bulk`, `bot`, `scraper`): каждый получает строго минимальный набор переменных. `BOT_INGEST_TOKEN`
  и `SCRAPER_INGEST_TOKEN` разделены (`ALLOW_BOT_TOKEN_FALLBACK=false`); `bot` не получает DB/Redis/MinIO/DeepSeek/Scraper
  секретов и не зависит от `db`; `backend` не получает `TELEGRAM_BOT_TOKEN`/`TG_SESSION_STRING`; `worker`/`worker-bulk`
  не получают `ADMIN_API_TOKEN`/`BOT_INGEST_TOKEN`/`SCRAPER_INGEST_TOKEN`/`ANON_TOKEN_HMAC_SECRET`.
* **Redis** с `--requirepass`, `--appendonly yes`, `--maxmemory 192mb --maxmemory-policy volatile-lru`;
  `REDIS_URL=redis://:<пароль>@redis:6379/0` собирается compose. Минимальные RESP2-клиенты `scraper`
  (`sync_queue.py`, `ai/budget.py`) поддерживают `AUTH` и `EVAL` из URL.
* **PostgreSQL** (`mem_limit: 2g`, пакет W0-03): тюнинг задан в `command:` (`shared_buffers=512MB`,
  `work_mem=16MB`, `maintenance_work_mem=128MB`, `effective_cache_size=1280MB`,
  `random_page_cost=1.1`, `max_connections=100`, `jit=off`, `statement_timeout=15000`,
  `lock_timeout=5000`, `idle_in_transaction_session_timeout=30000`). Для другого объёма RAM —
  см. комментарий в compose.
* **Процессы backend/worker** (пакет W0-03): `BACKEND_WORKERS=1`, `WORKER_HIGH_CONCURRENCY=1`
  (`--concurrency=1` на `worker` и `worker-bulk`), `CELERY_VISIBILITY_TIMEOUT=900`,
  `INDEX_TASK_SOFT_TIME_LIMIT=840`, `INDEX_TASK_TIME_LIMIT=880`, `task_ignore_result=True`.
* **Caddy**: `deploy/Caddyfile` (монтируется ro). Security-заголовки (`X-Content-Type-Options`,
  `Referrer-Policy`, `Permissions-Policy`, `-Server`), разделённые `X-Frame-Options` и CSP для
  `/api/materials/download/*` (`SAMEORIGIN`, `script-src 'none'; object-src 'self'; frame-ancestors 'self'`)
  и остального сайта (**W4-02/W4-05**: без Google Fonts и без `X-Frame-Options "DENY"`;
  `font-src 'self' data:; worker-src 'self' blob:; frame-src 'self'; object-src 'none'; frame-ancestors 'self' https://web.telegram.org https://webk.telegram.org https://webz.telegram.org`),
  `encode zstd gzip`, HSTS только на HTTPS; лимит тела API
  `320MB` (backend: `MAX_UPLOAD_REQUEST_MB=300`, 100 МБ на файл).
* **Логи**: `json-file` 10 МБ × 3 у всех сервисов; смотреть `dcprod logs -f backend`.
* **Тома**: `docker compose ... down` без `-v` безопасен; **никогда** не запускайте
  `down -v` на проде (удалит `prod_pgdata`, `prod_miniodata`, `prod_hf_cache`, `prod_caddy_data`).
* **Локальный тест прод-сборки** (без домена/TLS): в `.env.prod` поставить
  `SITE_ADDRESS=:80`, `CORS_ORIGINS=http://localhost`, `PUBLIC_WEB_URL=http://localhost`
  и открыть `http://localhost/`. Для боевого HTTPS вернуть домен в `SITE_ADDRESS`.
* **Прод-ссылки (Пакет G)**: `PUBLIC_WEB_URL` и `CORS_ORIGINS` в
  `docker-compose.prod.yml` — обязательные (`${VAR:?…}`): без них стек не стартует,
  чтобы ссылки бота, `og:url` и CORS никогда не указывали на `localhost`.
  `VITE_TG_BOT_URL`/`VITE_CONTACT_URL` — необязательные build args фронтенда.
* **OpenGraph-превью**: маршруты `/og/*` отдаёт `backend` (`app/routers/og.py`);
  наружу они не публикуются отдельно — Caddy переписывает на них запросы
  ботов-превью к `/m/{id}`, `/teachers/{id}`, `/forum/{id}` и `/`. При смене
  `PUBLIC_WEB_URL` перезапуск backend не обязателен (значение читается на запрос),
  но кэш Telegram-превью обновляется не сразу (до 5 минут `Cache-Control`).
