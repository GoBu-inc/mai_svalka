# Аудит 1A — Поток 3: ML-сервис, инфраструктура, Docker/Caddy/PgBouncer/Redis и CI (INF-*)

### [INF-001] [P1] Healthcheck контейнера `proxy` (Caddy) гарантированно переходит в `unhealthy` при доменном `SITE_ADDRESS` в проде
- **Категория:** Docker / Caddy / Доступность (Production Healthcheck)
- **Локация:** `docker-compose.prod.yml:L818-L824` и `.env.prod.example:L16`
- **Суть бага:** В `docker-compose.prod.yml` для сервиса `proxy` (Caddy) настроен healthcheck `wget --spider -q http://127.0.0.1:80/ || exit 1`. При дефолтном прод-значении `SITE_ADDRESS=example.com` (любом доменном имени в `.env.prod`) Caddy автоматически включает `auto_https` и перенаправляет все HTTP-запросы с `:80` на HTTPS `:443` (`308 Permanent Redirect -> https://127.0.0.1/`). Утилита `wget` следует за редиректом на `https://127.0.0.1:443/`, где TLS handshake без SNI домена падает с `SSL alert number 80` (`tlsv1 alert internal error`), так как у Caddy нет сертификата для IP `127.0.0.1`.
- **Доказательство / Воспроизведение (PoC):** Изолированный запуск `caddy:2-alpine` с `SITE_ADDRESS=example.com` и `deploy/Caddyfile`:
  `wget --spider -S http://127.0.0.1:80/` → `HTTP/1.1 308 Permanent Redirect`, `Location: https://127.0.0.1/` → `error:0A000438:SSL routines:ssl3_read_bytes:tlsv1 alert internal error:ssl/record/rec_layer_s3.c:918:SSL alert number 80` → `EXIT=1`.
- **Реальный риск:** В боевом окружении `mai_svalka_prod-proxy-1` будет постоянно находиться в состоянии `unhealthy`, что ломает CI/CD проверки готовности деплоя, внешние оркестраторы и мониторинг состояния контейнеров.

### [INF-002] [P2] Обход блокировки `@blocked` в `deploy/Caddyfile` через trailing slash (`/api/metrics/`, `/api/openapi.json/`)
- **Категория:** Caddy / Reverse Proxy / Access Control Bypass
- **Локация:** `deploy/Caddyfile:L44-L48` и `backend/app/main.py:L279-L325`
- **Суть бага:** В `deploy/Caddyfile` правило `@blocked path /internal /internal/* /api/internal /api/internal/* /metrics /api/metrics /docs /docs/* /api/docs /api/docs/* /redoc /redoc/* /api/redoc /api/redoc/* /openapi.json /api/openapi.json` не включает варианты с завершающим слэшем для `/metrics`, `/api/metrics`, `/openapi.json`, `/api/openapi.json` (а также `/metrics/*`, `/api/metrics/*`). Запросы с trailing slash проходят мимо `handle @blocked` в `handle /api/*`, где `uri strip_prefix /api` проксирует `/metrics/` и `/openapi.json/` напрямую в `backend:8000`. FastAPI с `redirect_slashes=True` (по умолчанию) отвечает `307 Temporary Redirect` на `/metrics` / `/openapi.json` (а при ошибке настройки `METRICS_TOKEN`/`ENABLE_API_DOCS` раскрывает факт наличия внутренних ручек на уровне edge-прокси).
- **Доказательство / Воспроизведение (PoC):**
  1. Живой `caddy:2-alpine` с `deploy/Caddyfile` (upstream mock):
     - `GET http://127.0.0.1:80/api/metrics/` → `HTTP/1.1 200 OK`, upstream получил `/metrics/`.
     - `GET http://127.0.0.1:80/api/openapi.json/` → `HTTP/1.1 200 OK`, upstream получил `/openapi.json/`.
     - `GET http://127.0.0.1:80/api/internal;foo/bot/state/k` → `HTTP/1.1 200 OK`, upstream получил `/internal;foo/bot/state/k`.
  2. Живой `backend:8000`: `GET /metrics/` → `307` → `/metrics` (`200`, 4932 bytes в dev); `GET /openapi.json/` → `307` → `/openapi.json` (`200`).
- **Реальный риск:** Edge-блокировка Caddy обходится тривиальным добавлением `/`, что при случайном включении `ENABLE_API_DOCS=true` или отсутствии `METRICS_TOKEN` приводит к утечке Prometheus-метрик (очереди, стоимость LLM, outbox) и OpenAPI-спецификации наружу.

### [INF-003] [P2] Некорректное экранирование пароля в `deploy/pgbouncer/entrypoint.sh` при генерации `userlist.txt`
- **Категория:** PgBouncer / Конфигурация / Аутентификация БД
- **Локация:** `deploy/pgbouncer/entrypoint.sh:L23-L27`
- **Суть бага:** В `entrypoint.sh` имя пользователя экранируется по формату PgBouncer `""` (`sed 's/"/""/g'`), а пароль `DB_PASS` экранируется C-style слэшами (`sed 's/\\/\\\\/g; s/"/\\"/g'`). Однако PgBouncer 1.26.1 при парсинге `userlist.txt` использует CSV-удвоение кавычек `""` и трактует `\` буквально (не как escape-символ). В результате пароль, содержащий `"` или `\`, искажается при записи в `/tmp/pgbouncer/userlist.txt`.
- **Доказательство / Воспроизведение (PoC):** Проверка в живом образе `mai_svalka-pgbouncer` (`PgBouncer 1.26.1`):
  - Запись `"u1" "a\"b"` (формат `entrypoint.sh` для пароля `a"b`) → `psql` с `PGPASSWORD='a"b'` возвращает `FATAL: password authentication failed`.
  - Запись `"u3" "a\\b"` (формат `entrypoint.sh` для пароля `a\b`) → `psql` с `PGPASSWORD='a\b'` возвращает `FATAL: password authentication failed`.
  - Запись `"u2" "a""b"` (корректное удвоение кавычки) проходит аутентификацию PgBouncer (`client_login_timeout (server down)`).
- **Реальный риск:** При ручном задании `POSTGRES_PASSWORD` со спецсимволами `"` или `\` (например, из стороннего менеджера секретов) сервис `backend` полностью потеряет возможность подключаться к БД через `pgbouncer`.

### [INF-004] [P3] Игнорирование `DB_STATEMENT_TIMEOUT_MS` через PgBouncer и несовместимость `worker_helpers.py` (`options`) с `ignore_startup_parameters`
- **Категория:** PgBouncer / PostgreSQL / Несогласованность конфигурации
- **Локация:** `deploy/pgbouncer/entrypoint.sh:L43`, `deploy/pgbouncer/pgbouncer.ini:L17`, `backend/app/db.py:L21-L30`, `backend/app/worker_helpers.py:L207`
- **Суть бага:**
  1. В `backend/app/db.py:L21-L29` при `use_pgbouncer=True` функция `build_async_connect_args` не передаёт `server_settings={"statement_timeout": ...}`, из-за чего переменная `DB_STATEMENT_TIMEOUT_MS` (`.env.example:L38`, `.env.prod.example:L74`, `docker-compose.prod.yml:L302`) полностью игнорируется; таймаут держится только за счёт глобального флага `-c statement_timeout=15000` на сервере `db`.
  2. В `backend/app/worker_helpers.py:L207` синхронный `create_engine` воркеров передаёт `connect_args={"options": "-c statement_timeout=30000"}`, тогда как в `ignore_startup_parameters` PgBouncer (`extra_float_digits,search_path,statement_timeout`) параметр `options` отсутствует. При подключении `worker`/`worker-bulk` через `pgbouncer` (`DATABASE_URL` в `.env`) воркеры падают на старте с `unsupported startup parameter: options`. В `docker-compose.prod.yml` `worker`, `worker-bulk` и `scraper` обходят `pgbouncer` и идут напрямую к `db:5432` (а в `docker-compose.yml` они зависят от `DATABASE_URL` из `.env`, что несовместимо с переключением `.env` на `pgbouncer`).
- **Доказательство / Воспроизведение (PoC):** Инспекция кода `backend/app/db.py:L21-L30`, `backend/app/worker_helpers.py:L199-L208`, `/tmp/pgbouncer/pgbouncer.ini` в живом контейнере `pgbouncer`.
- **Реальный риск:** Попытка изменить `DB_STATEMENT_TIMEOUT_MS` через env не даёт эффекта на `backend`, а перевод `worker`/`worker-bulk` на `pgbouncer` через `.env` приводит к отказу воркеров.

### [INF-005] [P1] DoS / OOM в `ml-service`: отсутствие лимитов длины входного текста и runtime-ограничения `max_seq_length=8192` у эмбеддера
- **Категория:** ML-сервис / DoS / Resource Exhaustion (OOM)
- **Локация:** `ml_service/schemas.py:L18-L41`, `ml_service/models.py:L27-L31`, `ml_service/backends.py:L298-L304`
- **Суть бага:**
  1. Схемы `EmbedRequest` и `RerankRequest` (`ml_service/schemas.py:L18-L41`) ограничивают лишь количество элементов списка (`max_length=256`), но не ограничивают длину каждой отдельной строки (`str`) и суммарный размер текста в запросе.
  2. В `ml_service/backends.py:L299` `OnnxEmbedderBackend` настраивает `_FastTokenizer` на нативный `self._meta.max_seq_length`, который для `deepvk/USER-bge-m3` равен `8192` (в отличие от реранкера, ограниченного `ML_RERANK_MAX_LENGTH=512`).
  3. При поступлении 32–256 длинных фрагментов (допустимых валидатором) `OnnxEmbedderBackend.encode` формирует тензоры `(batch_size=32, seq_len=8192)` в 24-слойном трансформере (плюс 2 параллельных потока при `ML_MAX_CONCURRENT=2`), что кратно превышает лимит контейнера (`2560m` dev / `3g` prod) за счёт квадратичных матриц attention.
- **Доказательство / Воспроизведение (PoC):** В живом контейнере `ml-service`:
  1. `onnx_cache/deepvk__USER-bge-m3/meta.json` содержит `"max_seq_length": 8192`.
  2. Вызов `m.get_embed_model()._tokenizer.encode_texts(['слово ' * 10000])['input_ids'].shape` возвращает `(1, 8192)`.
  3. При `batch_size=32` и `seq_len=8192` только матрицы attention-скоров 16 голов (`32 × 16 × 8192 × 8192 × 4 B`) требуют ~128 GiB на слой (без flash-attention в CPU ORT — мгновенный OOM-kill `SIGKILL`).
- **Реальный риск:** Любой аномальный документ/чанк или слишком длинный запрос (например, если в `worker`/`backend` проскочит длинная строка) способен аварийно положить `ml-service` по OOM, заблокировав `/search/ai` и индексацию для всех пользователей.

### [INF-006] [P2] Раздельные lock'и экспорта ONNX (риск OOM на холодном старте) и retry-амплификация из-за равных таймаутов `60s`
- **Категория:** ML-сервис / Надёжность / Таймауты и инициализация
- **Локация:** `ml_service/models.py:L31, L45-L46, L102-L129` и `backend/app/services/ml_client.py:L16-L17, L32-L36, L54-L119`
- **Суть бага:**
  1. В `ml_service/models.py:L45-L46` ленивая инициализация эмбеддера и реранкера защищена двумя независимыми блокировками (`_embed_lock` и `_rerank_lock`). При `ML_PRELOAD=none` и пустом ONNX-кэше одновременные запросы `/embed` и `/rerank` в пуле `MAX_CONCURRENT=2` параллельно запускают два subprocess экспорта PyTorch FP32 (`USER-bge-m3` + `DiTy`), чья суммарная пиковая память превышает `2560m`.
  2. `QUEUE_TIMEOUT_SECONDS` в `ml_service/models.py:L31` равен `60.0` с, и клиентский таймаут в `backend/app/services/ml_client.py:L32` (`ML_SERVICE_TIMEOUT=60`) тоже равен `60.0` с с `ML_SERVICE_RETRIES=2` и ретраем `503`/`ReadTimeout`. Если запрос ждёт в очереди `ml-service` ~50 с и выполняется >10 с (или падает по `503 QueueTimeoutError` на 60-й секунде), клиент `ml_client` ещё дважды повторяет тяжёлый запрос, усиливая затор (и держа синхронный/асинхронный поток до `~181` с).
- **Доказательство / Воспроизведение (PoC):** Инспекция `ml_service/models.py:L31, L45-L46, L102-L129` и `backend/app/services/ml_client.py:L16-L17, L32-L36, L54-L119` (а также `.env.example:L9-L10`).
- **Реальный риск:** При всплеске нагрузки (например, массовый OCR/индексация + живой `/search/ai`) повторные попытки усугубляют очередь в `ml-service`, а холодный реэкспорт при обновлении кэша может падать по OOM.

### [INF-007] [P2] Прод-контейнеры `redis`, `redis-cache` и `proxy` работают от `root` (`uid=0`), а `REDIS_PASSWORD` передаётся в CLI-аргументах без ACL
- **Категория:** Docker / Hardening / Least Privilege
- **Локация:** `docker-compose.prod.yml:L122-L179, L787-L835`, `frontend/Dockerfile.prod:L21-L26`
- **Суть бага:**
  1. В `docker-compose.prod.yml` для `redis` и `redis-cache` (`redis:7-alpine`) задано `cap_drop: ["ALL"]` без явного `user: redis` (или числового UID). Поскольку `cap_drop: ["ALL"]` убирает `SETUID`/`SETGID`, entrypoint `redis:7-alpine` не может сбросить привилегии через `gosu`, и `redis-server` работает от `uid=0(root)` (подтверждено проверкой). Сервис `proxy` (`caddy:2-alpine`) также запускается под `uid=0(root)`.
  2. Пароль `--requirepass "${REDIS_PASSWORD:?...}"` передаётся аргументом командной строки (виден через `docker inspect` и `/proc/<pid>/cmdline` на хосте). Оба инстанса (`redis` и `redis-cache`) используют единый пароль `REDIS_PASSWORD` без Redis ACL (не ограничены административные команды `CONFIG`, `FLUSHALL`, `SLAVEOF`).
- **Доказательство / Воспроизведение (PoC):** `docker run --rm --cap-drop=ALL --read-only --tmpfs /tmp:rw,nosuid,size=16m --tmpfs /data:rw,nosuid,size=16m redis:7-alpine sh -c "id; ls -ld /data"` → `uid=0(root) gid=0(root)`, `/data` принадлежит `root:root`. `docker run --rm --cap-drop=ALL --cap-add=NET_BIND_SERVICE --read-only caddy:2-alpine id` → `uid=0(root) gid=0(root)`.
- **Реальный риск:** Увеличенная поверхность атаки при компрометации процесса внутри контейнеров `redis`/`redis-cache`/`proxy`, а утечка единого пароля даёт полный контроль над обоими Redis-инстансами (включая очереди Celery и LLM-бюджет).

### [INF-008] [P2] Пробелы CI: fail-open security-сканы (`|| true`, `exit-code: "0"`), отсутствие `pip-audit` для `backend`/`ml_service`, `SKIP_LIVE_DB=1` и отсутствие проверки `alembic downgrade`
- **Категория:** CI/CD / Безопасность и качество тестов
- **Локация:** `.github/workflows/ci.yml:L30-L65, L109-L115, L218-L255`
- **Суть бага:**
  1. В job `security` (`ci.yml:L232, L254`) критичные проверки фактически отключены: `pip-audit -r scraper/requirements.txt --strict || true` (ошибки CVE всегда игнорируются) и `aquasecurity/trivy-action@0.28.0` с `exit-code: "0"` (уязвимости `HIGH`/`CRITICAL` и мисконфиги не блокируют PR).
  2. `pip-audit` проверяет только `scraper/requirements.txt`, полностью игнорируя зависимости `backend/pyproject.toml` и `ml_service/Dockerfile`.
  3. В job `backend` 7 интеграционных тестовых модулей (`test_ml_onnx_parity`, `test_a2_incremental_applicability`, `test_a3_nat_ratelimit_and_pow`, `test_b1_legacy_pdf_backfill`, `test_b2_legacy_backup_gc`, `test_b4_takedown_hashes`, `test_b5_admin_api`) всегда запускаются с `SKIP_LIVE_DB=1` / `SKIP_LIVE_ML=1`, хотя в соседней job `fresh-db-smoke` уже подняты PG16 (`pgvector`) и Redis.
  4. В `fresh-db-smoke` (`ci.yml:L109-L115`) выполняется только `alembic upgrade head`, но не проверяется обратимость миграций (`alembic downgrade -1 && alembic upgrade head`).
  5. Зависимости в job `backend`/`fresh-db-smoke` перечисляются вручную в `ci.yml:L32-L41, L99-L108` и расходятся с `backend/pyproject.toml` (нет `celery`, `pymupdf`, `pdfplumber`, а `pgvector>=0.3` отличается от `>=0.2` в `pyproject.toml`), а `ml_service` проверяется только через `compileall` (без сборки/юнит-проверки).
- **Доказательство / Воспроизведение (PoC):** Инспекция `.github/workflows/ci.yml:L32-L65, L109-L115, L230-L255`.
- **Реальный риск:** Уязвимые пакеты, необратимые миграции Alembic и регрессии живого SQL/HTTP-контракта могут беспрепятственно пройти CI и попасть в `main`/prod.

### [INF-009] [P2] `scripts/restore.sh` падает при восстановлении MinIO на пустой том (отсутствующий бакет) и не останавливает `pgbouncer`/`tg_collector`
- **Категория:** DR / Скрипты восстановления
- **Локация:** `scripts/restore.sh:L268-L310`
- **Суть бага:**
  1. На этапе восстановления MinIO (`restore.sh:L302`) вызывается `mc ... mirror --overwrite --remove /backup-in "local/${BKT}"` без предварительного создания бакета (`mc mb --ignore-existing "local/${BKT}"`). При чистом DR-восстановлении (новый сервер или пересозданный пустой том `prod_miniodata`, когда `backend` остановлен) целевой бакет ещё не существует, и `mc mirror` аварийно завершается с `EXIT=1` уже ПОСЛЕ `pg_restore`, оставляя все сервисы остановленными (`RESTORE_IN_PROGRESS=1`).
  2. В списке `APP_SERVICES=(backend worker worker-bulk bot scraper proxy)` (`restore.sh:L268`) отсутствуют `pgbouncer` (который держит пул соединений к БД `forum`, что может блокировать `pg_restore --clean --if-exists`) и опциональный профиль `tg_collector`.
  3. Парсер CLI-аргументов (`restore.sh:L57`) молча перезаписывает `BACKUP_PATH` при передаче лишних позиционных аргументов вместо ошибки.
- **Доказательство / Воспроизведение (PoC):** Изолированный тест `pgsty/silo:RELEASE.2026-09-16T00-00-00Z` с чистым хранилищем `/tmp/silo`:
  `mc mirror --overwrite --remove /tmp/src local/nonexistentbucket` → `mc: <ERROR> Failed to perform mirroring The specified bucket does not exist` (`EXIT=1`).
- **Реальный риск:** Реальное DR-восстановление «с нуля» после потери диска/VPS на этапе MinIO гарантированно завершится аварией.

### [INF-010] [P3] Гонки и мелкие дефекты в `scripts/backup.sh`, `scripts/init_prod_env.py` и `scripts/soak_monitor.py`
- **Категория:** Скрипты / Надёжность и безопасность
- **Локация:** `scripts/backup.sh:L102-L111, L158, L237, L270-L325, L446-L450`, `scripts/init_prod_env.py:L24-L26, L99-L103`, `scripts/soak_monitor.py:L318-L320`
- **Суть бага:**
  1. `scripts/backup.sh`: отсутствует межпроцессный `flock`; при перекрывающемся или одновременном запуске (в ту же секунду `TS`) два процесса получат один и тот же `$FINAL_PATH` (без шифрования `mv "$WORK_DEST" "$FINAL_PATH"` переместит новый бэкап *внутрь* уже существующего каталога).
  2. `scripts/backup.sh:L158`: `BACKUP_DISK_ALERT_PCT` безусловно перезаписывается значением из `$ENV_FILE`, игнорируя переданную переменную окружения (в отличие от остальных параметров с `[[ -z ... ]]`). В `env_value()` (`backup.sh:L102-L111`, `restore.sh:L76-L85`) не обрабатываются одинарные кавычки `'...'` и inline-комментарии `#`.
  3. `scripts/backup.sh:L270-L325`: `pg_dump` и последующий `mc mirror` выполняются без паузы записей, что допускает окно рассинхрона (файл, записанный/удалённый между `pg_dump` и `mc mirror`, попадёт только в одну из частей бэкапа).
  4. `scripts/init_prod_env.py:L99-L103`: секретный `.env.prod` сначала создаётся через `output_path.write_text(...)` (с правами `0644` при стандартном `umask 022`) и лишь затем закрывается через `os.chmod(output_path, 0o600)` (краткое TOCTOU-окно); также функция `derive_webapp_data_secret` (`L24-L26`) определена, но нигде в CLI не используется.
  5. `scripts/soak_monitor.py:L318-L320`: имя пользователя и БД в `psql -U forum -d forum` зашиты жёстко (в отличие от `soak_soft_reset.py`, где есть `--db-user`/`--db-name`).
- **Доказательство / Воспроизведение (PoC):** Построчная инспекция указанных скриптов.
- **Реальный риск:** Повреждение структуры бэкапа при параллельном запуске, игнорирование env-переопределения порога диска и краткое окно открытых прав при генерации `.env.prod` на многопользовательском Linux-хосте.

### [INF-011] [P3] Риски RAM-лимитов в dev (`minio` 78%, `db` 66%), закрытый egress `ml-service` на холодном старте и непинованные образы/зависимости
- **Категория:** Docker / Инфраструктура / Воспроизводимость
- **Локация:** `docker-compose.yml:L54, L126, L174-L176`, `docker-compose.prod.yml:L226-L240`, `deploy/pgbouncer/Dockerfile:L1`, `backend/Dockerfile:L1, L18, L30`, `backend/pyproject.toml:L8-L30`, `ml_service/Dockerfile:L3, L17-L19`, `frontend/Dockerfile.prod:L7, L23`
- **Суть бага:**
  1. В dev (`docker-compose.yml:L54, L126`) `minio` ограничен `mem_limit: 384m`, но в простое уже занимает `300.4 MiB` (`78.24%`); `db` ограничен `768m` при `shared_buffers=256MB`, `maintenance_work_mem=128MB`, `work_mem=8MB`, `max_connections=100` и в простое занимает `507.7 MiB` (`66.11%`). Под пиковой нагрузкой (загрузка файлов до 300 МБ + `VACUUM`/сортировки) возможны OOM-kill.
  2. В `docker-compose.prod.yml:L226-L240` `ml-service` изолирован в `data-net` (`internal: true`, без доступа в интернет). При свежем деплое с пустым томом `prod_hf_cache` `ml-service` не сможет загрузить веса моделей с HuggingFace (`resolve_hf_snapshot_dir` упадёт с сетевой ошибкой).
  3. Во всех Dockerfile и compose используются плавающие теги без SHA-256 digest (`alpine:latest` в `deploy/pgbouncer/Dockerfile:L1`, `python:3.12-slim`, `redis:7-alpine`, `node:20-alpine`, `caddy:2-alpine`, `pgvector/pgvector:pg16`), в `backend/Dockerfile:L18` `apt-get install -y` без `--no-install-recommends`, а в `backend/pyproject.toml` и `ml_service/Dockerfile:L17-L19` зависимости не зафиксированы lock-файлом (в `backend/Dockerfile:L30` также используется fallback `|| pip install ... $(python -c ...)` без кавычек). В `ml_service/Dockerfile:L25` и `backend/Dockerfile:L45` dev-stage не переключается на non-root пользователя (`uid=0` в dev-контейнерах).
- **Доказательство / Воспроизведение (PoC):** `docker stats --no-stream`: `mai_svalka-minio-1` = `300.4MiB / 384MiB (78.24%)`, `mai_svalka-db-1` = `507.7MiB / 768MiB (66.11%)`; инспекция указанных Dockerfile/compose.
- **Реальный риск:** Локальные OOM-перезапуски `minio`/`db` под нагрузкой, сбой холодного прод-старта `ml-service` без предзаполненного `prod_hf_cache`, невоспроизводимость сборок при изменении upstream-тегов и пакетов PyPI.

### [INF-012] [P3] Нарушение инварианта `LF (CR=0)` в 7 файлах и неиспользуемые дубли сертификатов в `deploy/certs/`
- **Категория:** Гигиена репозитория / Инфраструктура
- **Локация:** `Dockerfile.db`, `backend/alembic.ini`, `backend/certs/russian_trusted_root_ca.pem`, `backend/certs/russian_trusted_sub_ca.pem`, `deploy/certs/russian_trusted_ca.pem`, `deploy/certs/russian_trusted_root_ca.pem`, `deploy/certs/russian_trusted_sub_ca.pem`
- **Суть бага:**
  1. Указанные 7 файлов содержат окончания строк `CRLF` (`\r\n`), а 6 из них не имеют завершающего перевода строки `\n`, что нарушает проектный инвариант `AGENTS.md` («Все файлы проекта — строго UTF-8 без BOM и LF (`CR=0`)»).
  2. Каталог `deploy/certs/` (`russian_trusted_ca.pem`, `russian_trusted_root_ca.pem`, `russian_trusted_sub_ca.pem`) содержит дубликаты сертификатов Минцифры РФ из `backend/certs/`, но нигде не монтируется и не копируется в `deploy/Caddyfile`, `docker-compose*.yml` или `Dockerfile`.
- **Доказательство / Воспроизведение (PoC):** Скрипт проверки байтов: `Dockerfile.db: CR=11 no_trailing_nl=True`, `backend/alembic.ini: CR=37 no_trailing_nl=True`, `backend/certs/russian_trusted_root_ca.pem: CR=32 no_trailing_nl=True`, `backend/certs/russian_trusted_sub_ca.pem: CR=40 no_trailing_nl=True`, `deploy/certs/russian_trusted_ca.pem: CR=72`, `deploy/certs/russian_trusted_root_ca.pem: CR=32 no_trailing_nl=True`, `deploy/certs/russian_trusted_sub_ca.pem: CR=40 no_trailing_nl=True`.
- **Реальный риск:** Проблемы в POSIX-инструментах/парсерах при обработке файлов с `CRLF` и без завершающего `\n`, а также лишние неиспользуемые файлы сертификатов.

### [INF-013] [P3] Отсутствие `request_body max_size` на `/api/search/ai/stream` и лишний `header_up X-Forwarded-For` в `deploy/Caddyfile`
- **Категория:** Caddy / Защита от крупных тел и логи
- **Локация:** `deploy/Caddyfile:L55-L66, L70-L81, L93-L144`
- **Суть бага:**
  1. На маршруте `handle /api/*` (`deploy/Caddyfile:L71`) задано ограничение тела запроса `request_body { max_size 320MB }`, однако на более специфичном маршруте `handle /api/search/ai/stream` (`L55-L66`) директива `request_body` отсутствует, позволяя слать неограниченно большие тела запроса на SSE-ручку до проверки FastAPI/Pydantic.
  2. Во всех 6 прокси-блоках задано `header_up X-Forwarded-For {remote_host}`, из-за чего Caddy при каждом запуске выводит 6 предупреждений `Unnecessary header_up X-Forwarded-For` (а при размещении за внешним L7-балансировщиком/CDN затирает исходный XFF адресом балансировщика, хотя для прямого VPS на edge это предотвращает спуфинг).
  3. В `deploy/Caddyfile:L10-L13` access-логи в stdout (`format json`) пишут полный URI со строкой запроса (если в query-параметрах передаётся поисковый текст `?q=...` с ПДн или токены, они попадут в stdout-логи Caddy).
- **Доказательство / Воспроизведение (PoC):** Вывод `caddy adapt --config /etc/caddy/Caddyfile --adapter caddyfile` (6 строк `warn: Unnecessary header_up X-Forwarded-For`) и построчная инспекция `deploy/Caddyfile`.
- **Реальный риск:** Лишний шум в логах старта Caddy, отсутствие edge-лимита размера POST-тела на `/api/search/ai/stream` и возможное попадание query-строк с ПДн в access-логи прокси.
