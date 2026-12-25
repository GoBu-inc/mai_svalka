# docs/01_ARCHITECTURE.md — архитектура mai_svalka

Актуально после закрытия **Волн 0–5 (`29 / 29` пакетов, 100% Master Audit & Perfection Plan)**, Alembic head **`f5a6b7c8d910`**.

## 1. Сервисы и инфраструктура

Dev-конфиг (`docker-compose.yml`, все порты строго на `127.0.0.1`, `TZ=Europe/Moscow`, ротация логов `json-file 10m×3`):

| Сервис | Образ | Порт (dev) | Лимит RAM | Назначение |
|---|---|---|---|---|
| `db` | `Dockerfile.db` (PG 16 + `pgvector` + `ru_RU`) | 5432 | `768m`, `shm_size: 256m` (prod `2g`) | PostgreSQL 16, `halfvec(1024)` HNSW, русский FTS, триггер `search_tsv` |
| `pgbouncer` | `deploy/pgbouncer/Dockerfile` (Alpine non-root `10001`) | 6432 (внутр.) | `64m` | Transaction pooling (`max_client_conn=200`, `default_pool_size=25`) |
| `redis` | `redis:7-alpine` | 6379 | `160m` | Broker/state: Celery очереди, локи, `rl:*`, `llm_budget:*`, `llm_cb:*`, бот FSM (`128mb`, `noeviction`, `appendonly yes`) |
| `redis-cache` | `redis:7-alpine` | 6380 (внутр.) | `160m` | Чистый кэш: `ai_answer:v6:*`, версии каталога, `ai_cache:v6:prof:*` (`128mb`, `allkeys-lru`, без AOF/RDB) |
| `minio` | `pgsty/silo` | 9000 / 9001 | `384m` | S3-хранилище (`materials`: `quarantine-raw/`, `clean/`, `preview/`) |
| `ml-service` | `ml_service/Dockerfile` (ONNX Runtime + PyTorch fallback) | 8090 (внутр.) | `2560m` | Изолированный ML-инференс: `USER-bge-m3` (`/embed`) + `cross-encoder-russian-msmarco` (`/rerank`) на ONNX Runtime INT8 (`onnx_int8`/`onnx_fp32`/`torch`), кэш `onnx_cache`, backpressure |
| `backend` | `backend/Dockerfile` (`INSTALL_ML=false` в prod) | 8000 | `512m` | FastAPI `"MAI Student Dump API"`, `lifespan`, Outbox relay, Prometheus `/metrics`, без PyTorch в RAM |
| `worker` | `backend/Dockerfile` | — | `512m` | Celery `-Q high,celery --concurrency=1`: живые загрузки, `BinarySanitizer`, OCR, HTTP к `ml-service` |
| `worker-bulk` | `backend/Dockerfile` | — | `1024m`, `2 CPU` | Celery `-Q bulk --concurrency=1`: scraper, тяжёлый OCR, Vision, автохил, HTTP к `ml-service` |
| `frontend` | `node:20-alpine` (prod: `caddy:2-alpine`) | 5173 | `384m` | React 18 + Vite 7.3.8 + Tailwind 3 + lazy `pdfjs-dist` + self-hosted `@fontsource/*` |
| `bot` | `backend/Dockerfile` | — | `384m` | aiogram 3, HTTP-only к `backend:8000`, `BackendHttpStorage`, периодические TG-алерты, том `/staging` |
| `scraper` | `scraper/Dockerfile` (`python:3.12-slim`) | 9100 | `768m` | Автономный сборщик без ML и `fitz`/`pymupdf` (`redis`/`minio` SDK, JSON-логи, HTTP `503` на unhealthy) |
| `tg_collector` | `scraper/Dockerfile` | — | `384m` | Опциональный профиль `tg`: Telethon read-only + `/staging` |

Сумма `mem_limit` **12 активных dev-сервисов** — **`7680 MiB` (`7.50 GiB <= 7.6 GiB` WSL)**.

### Прод-стек и изоляция (`docker-compose.prod.yml`, `deploy/Caddyfile`)
- Наружу открыты только **80/443** у `proxy` (Caddy + статика React из `frontend/Dockerfile.prod`); `/metrics`, `/api/metrics`, `/docs*`, `/redoc*`, `/openapi.json`, `/api/docs*`, `/api/redoc*`, `/api/openapi.json`, `/internal*`, `/api/internal*` закрыты **`403`** на Caddy; боты превью (`TelegramBot` и др.) на `/m/{id}`, `/teachers/{id}`, `/forum/{id}`, `/` маршрутизируются на `/og/*`.
- **Сегментация сетей:** `edge-net` (`proxy`, `backend`), `data-net` (`internal: true` — `db`, `pgbouncer`, `redis`, `redis-cache`, `minio`, `ml-service`, `backend`, `worker`, `worker-bulk`, `scraper`; `proxy` физически не видит БД/Redis/MinIO), `egress-net` (исходящий доступ к DeepSeek/Telegram/вебу).
- **Least privilege (`W1-05`):** у всех 5 app-сервисов нет общего `env_file`. `bot` не получает секретов DB/Redis/MinIO/DeepSeek/Scraper; `backend` не получает `TELEGRAM_BOT_TOKEN` (TMA проверяет производный `TG_WEBAPP_DATA_SECRET`); `worker`/`worker-bulk` не получают `ADMIN_API_TOKEN`/`BOT_INGEST_TOKEN`/`SCRAPER_INGEST_TOKEN`/`ANON_TOKEN_HMAC_SECRET`; `BOT_INGEST_TOKEN != SCRAPER_INGEST_TOKEN` (`ALLOW_BOT_TOKEN_FALLBACK=false`).
- **Hardening (`W5-04`):** `ENABLE_API_DOCS=false` в prod, узкий CORS (запрет `"*"` при `allow_credentials=True` через `resolve_cors_config`), `TrustedHostMiddleware` (`ALLOWED_HOSTS`), non-root (`app`, uid `10001`), `read_only: true` + `tmpfs`, `cap_drop: ["ALL"]`, `no-new-privileges:true`, `pids_limit`, `memswap_limit`, `ACME_EMAIL`, JSON access-логи Caddy, `dial_timeout 5s` / `response_header_timeout 120s`, CSP без Google Fonts и с `frame-ancestors` под TMA + отдельный `handle /api/materials/download/*` (`SAMEORIGIN`).

### Общий stdlib-слой `shared/mai_common/`
Единый чистый stdlib-пакет (`censorship`, `privacy_core`, `title_quality`, `naming_core`, `tls_ca`, `llm_budget_core`, `subject_normalizer`, `text_dedup`) монтируется в dev как `/opt/mai_common:ro` (`PYTHONPATH=/app:/opt`) и копируется в prod через `additional_contexts: { mai_shared: ./shared }`.

### Слои backend и модульная архитектура (`W5-02`, веха `B-5.2`)
- **Чистые границы слоёв (`routers → services → repositories`):** все 19 роутеров `backend/app/routers/*.py` — тонкие HTTP-контроллеры (`0` AST-нарушений). Доступ к БД вынесен в 19 модулей `backend/app/repositories/*_repo.py`; доставка файлов MinIO, RAG-поиск и инкрементальная применимость — в `services/material_delivery.py`, `services/ai_search_service.py` и `services/applicability_service.py` + `services/applicability_core.py`.
- **`100%` `response_model` OpenAPI:** **`100`** `APIRoute` (`90` JSON с Pydantic v2 `response_model`, `10` non-JSON с явным `response_class` и `response_model=None`, `84` paths в OpenAPI).
- **Декомпозиция 8 god-files (`<= 650 L` с фасадной совместимостью):** `worker*.py` (9), `bot_routers/` (+6), `scraper/repository/` (9), `scraper/scheduler*.py` (4), `adapters/github_*.py` (7), `tg/harvester*.py` (8), `frontend/src/api/` (9), `components/teachers/` (4).
- **Официальные SDK в `scraper`:** `redis.Redis` (`redis-8.2.1`, `protocol=2`) и `minio.Minio` (`minio-7.2.20`, `urllib3.PoolManager(maxsize=16)`).
- Контракт охраняется `test_w5_02_architecture_and_contracts.py`, `test_w5_03_scale_and_isolation.py`, `test_w5_04_observability_and_hardening.py`.

## 2. Пулы, изоляция ML, наблюдаемость и надёжность

- **PostgreSQL + PgBouncer (`W5-03`):** `backend/app/db.py` (`pool_size=10, max_overflow=10, pool_timeout=10, recycle=1800, statement_timeout=15000ms`), при `DB_USE_PGBOUNCER=true` передаётся `connect_args={"statement_cache_size": 0, "prepared_statement_cache_size": 0}` без `server_settings` (таймаут обеспечивает `-c statement_timeout=15000` на PG; в `pgbouncer.ini`: `pool_mode=transaction`, `ignore_startup_parameters=extra_float_digits,search_path,statement_timeout`). Миграции Alembic используют `DATABASE_DIRECT_URL` напрямую в `db:5432`.
- **Разделение Redis (`backend/app/redis_client.py`):** единственная точка `from_url(` в `backend/app/`. `get_async_redis()` / `get_sync_redis()` → `redis` (`noeviction`, AOF: Celery, локи, `rl:*`, `llm_budget:*`, `llm_cb:*`, бот FSM). `get_cache_redis()` / `get_sync_cache_redis()` → `redis-cache` (`allkeys-lru`, fallback на `REDIS_URL`: `ai_answer:v6:*`, версии каталога, `ai_cache:v6:prof:*`).
- **Изоляция ML и ONNX Runtime (`W5-03` / `B-6.1`, Трек `A.1b`):** feature-флаг `ML_SERVICE_URL` (`http://ml-service:8090`). При заданном URL `ml_embed.py` и `ml_rerank.py` ходят через keep-alive HTTP-клиент `services/ml_client.py` (ретраи на `502/503/504`/сетевые таймауты) и **не импортируют `torch`/`sentence_transformers`/`onnxruntime`** в `backend`, `worker`, `worker-bulk`, `scraper`. Внутри `ml-service`: `GET /health` (возвращает активные `embed_backend` и `rerank_backend`), `POST /embed`, `POST /rerank`, Protocol-бэкенды `EmbedderBackend`/`RerankerBackend` с независимым выбором `ML_EMBED_BACKEND`/`ML_RERANK_BACKEND` (`onnx_int8`|`onnx_fp32`|`torch`, дефолт `onnx_int8`), `ML_ONNX_INTRA_THREADS` (автодетект `<= 4`, `inter_op=1`, `ORT_ENABLE_ALL`), `ML_ONNX_REDUCE_RANGE=auto|true|false` (автодетект `avx_vnni`/`avx512_vnni` для переносимости на x86 без VNNI), length-bucketing (`mini-batch=8` для реранкера), Rust `tokenizers.Tokenizer` (0 импортов `torch`/`transformers` при cache-hit) и персистентный `ML_ONNX_CACHE_DIR` внутри тома `mai_svalka_hf_cache` / `prod_hf_cache` (одноразовый раздельный subprocess-экспорт FP32 + потоковая per-channel INT8-квантизация `onnx_quantizer.py` с пиком `135 MiB`, подтверждён холодный прогон `target: prod` с `read_only: true`, `USER app` и `mem_limit: 2560m`; холодный рестарт из кэша `~1.2 с`). При пустом `ML_SERVICE_URL` сохраняется локальный fallback.
- **HTTP & MinIO:** `http_clients.py` (keep-alive `httpx` с SSRF IP-pinning), `storage.py` (`threading.Lock()`, `urllib3.PoolManager(maxsize=32, retries=2)`, потоковый `put_object` из `SpooledUpload`, `remove` / `remove_strict`).
- **Наблюдаемость (`W5-04`, `backend/app/observability.py`):**
  - `RequestIdMiddleware` (`X-Request-ID`, `contextvars`) возвращает ID в заголовке и пишет в каждый JSON-лог;
  - `JsonLogFormatter` (`LOG_FORMAT=json|text`, в prod `json`) с маскированием ПДн (`safe_query_meta` → `q_len` + `q_hash[:12]`, `safe_filename_meta` → `ext`, без сырых `q`/`filename`);
  - `GET /health/live` (`200 {"ok": true}`), `GET /health/ready` (`db`, `redis`, `redis_cache`, `minio`, `ml_service`; в prod скрывает детали исключений и `llm_status()`);
  - `GET /metrics` (лёгкий Prometheus v0.0.4 реестр, закрыт на Caddy `403`, опциональный `METRICS_TOKEN`): `mai_ai_search_inflight`, `mai_rag_stage_duration_seconds`, `mai_ai_cache_total`, `mai_ai_zero_sources_total`, `mai_outbox_events`, `mai_celery_queue_depth`, `mai_llm_cost_yuan_total` / `mai_llm_calls_total`;
  - опциональный Sentry hook (`SENTRY_DSN`, no-op если пуст) и периодические TG-алерты администратору (`services/alerts_service.py` + `bot_routers/alerts_worker.py` с Redis cooldown дедупом) + TG-алерты при сбое бэкапа или диске `> 85%` (`scripts/backup.sh`).
- **Transactional Outbox (`outbox_events`, `services/outbox.py`, `worker_relay.py`)** и **Celery (`worker.py`)** с `acks_late=True`, `reject_on_worker_lost=True`, `prefetch_multiplier=1`, `worker_max_tasks_per_child=100`, `soft_time_limit=840`, `time_limit=880`, Redis-локом (Lua) и `pg_advisory_xact_lock`.

## 3. Ключевые потоки данных

### 3.1 Потоковая загрузка, `BinarySanitizer` и 7-band dHash (`quarantine-raw/ → clean/`)
1. **Вход (`W5-03`):** web `POST /ugc/materials`, бот `POST /internal/ugc/materials`, скрапер `POST /internal/ingest/material` принимают файлы потоково через `services/upload_stream.py::SpooledUpload` (`tempfile.SpooledTemporaryFile(max_size=2 MiB)`) с чанковым расчётом SHA-256/MD5/head без удержания 100–300 МБ `bytes` в RAM (прирост RSS на 60 МБ синтетике `+2.0 MiB`).
2. **Защита и дедуп:** 4-контурная цензура, санитайзер ПДн, magic bytes / Zip Bomb / image bounds, дедуп `file_hash` + `original_sha256` + **7-band dHash** (`b0..b6`, принцип Дирихле: 6×9 + 1×10 = 64 бита, точное совпадение хотя бы одной полосы для любого расстояния Хэмминга `<= 6`, поиск по B-tree индексам строго среди `approved`; скрытый `pending`-дубль → `409 duplicate_pending`).
3. **Изоляция и очистка:** бинарники `anonymous-source`/UGC пишутся в `quarantine-raw/` (`404` наружу) → `worker` запускает `BinarySanitizer` → заливает `clean/` + WebP-превью `preview/{fid}/p1..3.webp` → Outbox-удаление исходника. При сбое — fail-closed карантин.
4. **Индексация и выдача:** пофайлово `(material_id, file_id)` с `chunk_index`, `page_number`, `section_heading`, эмбеддинги через `ml-service` `/embed`, атомарный `materials.chunk_count`. В UI — лента WebP-превью + lazy `PdfViewerModal` (`pdfjs-dist`, `0` `<iframe>`).

### 3.2 Применимость, инкрементальный расчёт (Трек A.2), дерево знаний и RAG v2
- `material_applicability` (`22 739`, `0` не-`approved`, `0` нарушений барьера `narrow_dept`/`unknown`/`id=24`/`NULL`), `study_programs` (`281/333`), `subject_teachers` (`6 349`, `0` пропущенных) и `services/material_scope.py` обеспечивают тождество `/tree == /structure == /materials` по всем 13 институтам (И1–И12 + И14 ПИШ).
- **Инкрементальный расчёт (`services/applicability_service.py` + `services/applicability_core.py` + `repositories/applicability_repo.py`, Трек A.2):** единый источник правды по порогам (`TAU_PROGRAM=0.62`, `TAU_INSTITUTE=0.58`), барьерам W2-05 (включая зачистку барьер-нарушающих `manual_admin`) и чистому stdlib-расчёту `materials.centroid_embedding` (усреднение + L2-нормализация готовых `document_chunks.embedding` без ML/numpy/DeepSeek). Встроен со строгим глобальным порядком блокировок `pg_advisory_xact_lock(material_id) → row lock materials → material_applicability` (0 AB-BA deadlock) во все точки жизненного цикла: финал индексации, ранний `ready` и карантин/отклонение воркера (`worker_indexing.py`, `worker_moderation.py`, `worker_pipeline.py`, `worker_sanitization.py`), модерацию (`moderation_repo.py` `approve`/`reject`), правку метаданных (`PATCH /materials/{id}`, `materials_repo.py` с валидацией FK `origin_*` → `422`), создание немедленно одобренных материалов (`materials_service.py`), карантин/восстановление по жалобам (`reports_service.py`) и прямые правки `scraper` (`maintenance_repo.py`, `cleanup_repo.py`). Страховочный добор отставших и очистка не-`approved`: CLI `backfill_w2_05_applicability --stage missing` и `POST /internal/applicability/refresh-missing` (дёргается из `scraper` `autoheal-fast` и `autoheal-deep`).
- RAG v2 (`/search/ai`, `/search/ai/stream`): `guard_ai_query` → Lua `ai_rate_limiter` → кэш `redis-cache` `ai_answer:v6:*` (singleflight, `0` SQL / `0` ML на cache-hit) → `query_expansion.py` → гибридный поиск (`halfvec(1024)` `ix_chunks_embedding_hv`, RRF-пул `>= 40` → настраиваемое окно `AI_RERANK_CANDIDATES`, дефолт `24`, `10..60`) → `ml-service` `/rerank` (ONNX INT8) → Confidence Gate (`no_confident_context`, `0` LLM) → DeepSeek (`deepseek-flash`) → `sanitize_ai_answer` → `citation_guard.py`.
- Единый провайдер LLM — DeepSeek (`deepseek-flash`), общий Redis circuit-breaker и атомарный Lua-бюджет с раздельным учётом фона и `live_*`.

### 3.3 Бот и гибридный Telegram Mini App (TMA)
- HMAC-SHA256 `anon_token` и `owner_key_tg` (`tg_identity.py`), FSM и курсоры через `BackendHttpStorage` (`/internal/bot/state/{key}`), `wait_for_backend_ready()` на старте (`P3-11`, приглушённые `httpx`/`httpcore`), периодические TG-алерты (`alerts_worker.py`). TMA (`POST /auth/telegram-webapp`) проверяет `initData` через `TG_WEBAPP_DATA_SECRET`.

## 4. Схема БД (head `f5a6b7c8d910`)

57/57 FK в `public` индексированы. Ключевые таблицы:
- **Ядро материалов:** `materials` (`origin_*`, `centroid_embedding halfvec(1024)`, `vision_summary`, `vision_meta`, `chunk_count`, триггер `trg_materials_sync_search_tsv` ≤ `16 000` симв.), `material_files` (`original_sha256`, `raw_storage_key`, `legacy_storage_key`, `sanitization_status`, `preview_status`), `document_chunks` (`file_id`, `chunk_index`, `page_number`, `section_heading`, partial HNSW `ix_chunks_embedding_hv` `187 MB`), **`material_phashes`** (`phash` + `b0..b6 SMALLINT NOT NULL` + 7 B-tree индексов **`ix_material_phashes_b0..b6`**), `votes`.
- **Структура и применимость:** `institutes` (13), `departments`, `subjects`, `subject_aliases`, `subject_redirects`, `subject_teachers`, `study_programs`, `study_program_subjects`, `study_groups`, `group_subject_teachers`, `material_applicability`.
- **Преподаватели, форум, очереди:** `teachers`, `teacher_reviews`, `knowledge_articles`, `threads`, `posts`, `anonymous_users`, `anon_profiles`, `anon_favorites`, `upload_prefs`, `user_reports`, `outbox_events`, `web_sources`, `crawl_runs`, `crawled_pages`, `scraped_items_queue`, `telegram_messages`, `discovered_sources`.

## 5. Кэш HuggingFace (`mai_svalka_hf_cache`) — критично

Модели (`deepvk/USER-bge-m3`, `DiTy/cross-encoder-russian-msmarco`, ~2.1 ГБ) хранятся в общем внешнем томе **`mai_svalka_hf_cache`** (`external: true`, смонтирован в `/root/.cache/huggingface` у **`ml-service`**; в prod — отдельный `prod_hf_cache`).
- **Безопасно:** `docker compose restart ...`, `docker compose up -d --no-build ...`.
- **Запрещено:** `docker compose down -v`, удаление `mai_svalka_hf_cache`, `pgdata`, `miniodata`, `tg_staging`, `prod_*`.
