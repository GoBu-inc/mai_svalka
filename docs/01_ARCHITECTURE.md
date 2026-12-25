# docs/01_ARCHITECTURE.md — архитектура mai_svalka

Актуально после закрытия Волн 0–4 и **`W5-01` + `W5-02`** (веха **`B-5.2`**, Alembic head `e4f5a6b7c809`).

## 1. Сервисы и инфраструктура

Dev-конфиг (`docker-compose.yml`, все порты строго на `127.0.0.1`, `TZ=Europe/Moscow`, ротация логов `json-file 10m×3`):

| Сервис | Образ | Порт (dev) | Лимит RAM | Назначение |
|---|---|---|---|---|
| `db` | `Dockerfile.db` (PG 16 + `pgvector` + `ru_RU`) | 5432 | `768m`, `shm_size: 256m` (prod `2g`, `shm_size: 256m`) | PostgreSQL 16, `halfvec(1024)` HNSW, русский FTS, триггер `search_tsv` |
| `redis` | `redis:7-alpine` | 6379 | `256m` | Celery broker, кэш `/search/ai` v6, Lua rate-limit/LLM-бюджет (`192mb`, `volatile-lru`) |
| `minio` | `pgsty/silo` | 9000 / 9001 | `384m` | S3-хранилище (`materials`: `quarantine-raw/`, `clean/`, `preview/`) |
| `backend` | `backend/Dockerfile` | 8000 | `1280m` | FastAPI `"MAI Student Dump API"`, `lifespan`, Outbox relay, ленивые ML (`ml_embed`, `ml_rerank`) |
| `worker` | `backend/Dockerfile` | — | `1536m` | Celery `-Q high,celery --concurrency=1`: живые загрузки, `BinarySanitizer`, OCR, `USER-bge-m3` (без `CrossEncoder`) |
| `worker-bulk` | `backend/Dockerfile` | — | `1792m`, `2 CPU` | Celery `-Q bulk --concurrency=1`: scraper, тяжёлый OCR, Vision, автохил (без `CrossEncoder`) |
| `frontend` | `node:20-alpine` (prod: `caddy:2-alpine`) | 5173 | `384m` | React 18 + Vite 7.3.8 + Tailwind 3 + lazy `pdfjs-dist` + self-hosted шрифты |
| `bot` | `backend/Dockerfile` | — | `384m` | aiogram 3, HTTP-only к `backend:8000`, `BackendHttpStorage` через `/internal/bot/state/{key}`, том `/staging` |
| `scraper` | `scraper/Dockerfile` (`python:3.12-slim`) | 9100 | `768m` | Автономный сборщик без ML и `fitz`/`pymupdf` (`redis`/`minio` SDK, `python -u -m scraper scheduler`), bind `.state`/`seed` |
| `tg_collector` | `scraper/Dockerfile` | — | `384m` | Опциональный профиль `tg`: Telethon read-only + `/staging` |

Сумма `mem_limit` 9 активных dev-сервисов — **`7552 MiB` (`7.375 GiB <= 7.6 GiB` WSL)**.

### Прод-стек и изоляция (`docker-compose.prod.yml`, `deploy/Caddyfile`)
- Наружу открыты только **80/443** у `proxy` (Caddy + статика React из `frontend/Dockerfile.prod`); `/internal/*` и `/api/internal/*` закрыты `403` на Caddy; боты превью (`TelegramBot` и др.) на `/m/{id}`, `/teachers/{id}`, `/forum/{id}`, `/` маршрутизируются на `/og/*`.
- **Least privilege (`W1-05`):** у всех 5 app-сервисов удалён общий `env_file`. `bot` не получает секретов DB/Redis/MinIO/DeepSeek/Scraper; `backend` не получает `TELEGRAM_BOT_TOKEN` (TMA использует производный `TG_WEBAPP_DATA_SECRET`); `worker`/`worker-bulk` не получают `ADMIN_API_TOKEN`/`BOT_INGEST_TOKEN`/`SCRAPER_INGEST_TOKEN`/`ANON_TOKEN_HMAC_SECRET`; `BOT_INGEST_TOKEN != SCRAPER_INGEST_TOKEN` (`ALLOW_BOT_TOKEN_FALLBACK=false`).
- Образы non-root (`app`, uid `10001`), `no-new-privileges`, `cap_drop: ALL`; Redis с `--requirepass` и `--appendonly yes`; CSP без Google Fonts и с `frame-ancestors` под Telegram Web (для TMA) и отдельным блоком для `/api/materials/download/*`.

### Общий stdlib-слой `shared/mai_common/`
Единый чистый stdlib-пакет (`censorship`, `privacy_core`, `title_quality`, `naming_core`, `tls_ca`, `llm_budget_core`, `subject_normalizer`, `text_dedup`) монтируется в dev как `/opt/mai_common:ro` (`PYTHONPATH=/app:/opt`) и копируется в prod через `additional_contexts: { mai_shared: ./shared }`.

### Слои backend и модульная архитектура (`W5-02`, веха `B-5.2`)
- **Чистые границы слоёв (`routers → services → repositories`):** все 19 роутеров `backend/app/routers/*.py` — тонкие HTTP-контроллеры (`0` AST-нарушений: без прямых импортов `minio`/`redis`/`celery`/`worker`/SQL-конструкторов и без `db.execute/get/add/commit/...`). Доступ к БД вынесен в 18 модулей `backend/app/repositories/*_repo.py`; доставка файлов MinIO и RAG-поиск — в `services/material_delivery.py` и `services/ai_search_service.py`.
- **`100%` `response_model` OpenAPI:** все **`96`** `APIRoute` типизированы (`87` JSON-маршрутов со строгими Pydantic v2 схемами из `schemas*.py`/`schemas_api.py`, `9` non-JSON с явным `response_class` и `response_model=None`; `80` paths в `app.openapi()`).
- **Декомпозиция 8 god-files (`<= 650` строк на модуль с фасадной совместимостью):** `worker.py` → 9 модулей `worker*.py`, `bot.py` → фасад + 6 новых роутеров `bot_routers/`, `scraper/repository.py` → пакет `repository/` (9 файлов), `scraper/scheduler.py` → 4 файла, `adapters/github_mai.py` → 7 файлов, `tg/harvester.py` → 8 файлов, `frontend/src/api.ts` → фасад + 9 модулей `api/`, `TeacherDetailPage.tsx` → контейнер + 4 компонента `components/teachers/`.
- **Официальные SDK в `scraper`:** `ai/budget.py` и `sync_queue.py` переведены на `redis.Redis.from_url` (`redis-8.2.1`, `protocol=2`, `health_check_interval=30`, поверх `mai_common.llm_budget_core`); `storage.py` переведён на `minio.Minio` (`minio-7.2.20`, общий `urllib3.PoolManager(maxsize=16)`). Самописные raw-TCP RESP2 и AWS SigV4 удалены.
- Контракт охраняется автономным CI-тестом `backend/tests/test_w5_02_architecture_and_contracts.py`.

## 2. Единые пулы, `lifespan` и надёжность

- **PostgreSQL:** `backend/app/db.py` (`pool_size=10, max_overflow=10, pool_timeout=10, recycle=1800, statement_timeout=15000ms`), `worker.py` (`2+2`, `30000ms`), `scraper/db.py` (`3+2`, `30000ms`). Тюнинг dev `db`: `shared_buffers=256MB`, `work_mem=8MB`, `maintenance_work_mem=128MB`, `effective_cache_size=512MB`, `random_page_cost=1.1`, `jit=off`, `statement_timeout=15000`, `lock_timeout=5000`, `idle_in_transaction_session_timeout=30000`.
- **Redis (`backend/app/redis_client.py`):** единственная точка `from_url(` в `backend/app/`, loop-aware async + sync пулы (`1.5s/2.0s`, `health_check_interval=30`).
- **HTTP (`backend/app/http_clients.py`):** переиспользуемые keep-alive `httpx.AsyncClient`/`Client` для DeepSeek, `scraper/health`, `discovery_autopilot` (с SSRF IP-pinning) и бота.
- **MinIO (`backend/app/storage.py`):** `threading.Lock()`, `MINIO_SECURE`, `urllib3.PoolManager(maxsize=32, retries=2)`, безопасный `remove()` и строгий `remove_strict()` для Outbox.
- **`FastAPI lifespan` (`main.py`):** на старте настраивает CA Минцифры (`tls_ca.configure_ca_env()`) и запускает фоновый `outbox_relay_loop()`; при остановке корректно гасит relay, закрывает продюсер Celery, HTTP, Redis, MinIO, ML executor и PG.
- **Transactional Outbox (`outbox_events`, `services/outbox.py`, `worker_relay.py`):** постановка индексации (`index_material`) и удаления объектов MinIO (`delete_minio_object`) пишется в одной транзакции БД; трёхфазный relay (`FOR UPDATE SKIP LOCKED` → `COMMIT` → I/O вне транзакции → `done`/backoff/`dead` DLQ).
- **Celery (`worker.py`):** `acks_late=True`, `reject_on_worker_lost=True`, `prefetch_multiplier=1`, `task_ignore_result=True`, `worker_max_tasks_per_child=100`, `visibility_timeout=900`, `soft_time_limit=840`, `time_limit=880`, Redis-лок `lock:index_material:{id}` (Lua) + `pg_advisory_xact_lock`, bound-ретраи (`max_retries=3`), батчевый `executemany` INSERT чанков.

## 3. Ключевые потоки данных

### 3.1 Загрузка, `BinarySanitizer` и WebP-превью (`quarantine-raw/ → clean/`)
1. **Вход:** web `POST /ugc/materials`, бот `POST /internal/ugc/materials` (`X-Bot-Token`), скрапер `POST /internal/ingest/material` (`X-Ingest-Token`; для новых бинарников GitHub/TG передаются оригинальные байты + `original_sha256` + `quarantine_raw=1`).
2. **Защита до MinIO:** 4-контурная цензура, санитайзер ПДн, magic bytes / Zip Bomb / image bounds, дедуп `file_hash` + `original_sha256` + `dHash` (строго среди `approved`; скрытый `pending`-дубль → `409 duplicate_pending`).
3. **Изоляция и очистка:** бинарники `anonymous-source`/UGC пишутся в `quarantine-raw/` (`sanitization_status='pending'`, наружу `404`), `Material`+`MaterialFile`+`MaterialPhash`+`OutboxEvent` коммитятся одной транзакцией.
4. **Обработка в `worker`:** `BinarySanitizer` необратимо вырезает ПДн/метаданные (PDF `apply_redactions` + `fitz`/`pdftotext` + OCR-fallback, изображения EXIF/OCR, OOXML со склейкой run'ов и сохранением `<m:oMath>`, `.ipynb`/код/`.tex`/`.md`/`.txt`), заливает `clean/` + `preview/{fid}/p1..3.webp` (`120 DPI`, `<= 1200 px`), ставит Outbox-удаление исходника. При отказе — fail-closed карантин без индексации.
5. **Индексация:** пофайлово по `(material_id, file_id)` с `chunk_index`, `page_number`, `section_heading` (`split_text_with_meta`), `USER-bge-m3` (`normalize_embeddings=True`), агрегация многофайловых материалов и атомарный `materials.chunk_count`.
6. **Выдача:** `GET /materials/files/{fid}/download` и `/materials/download/{key}` (RFC 6266 `build_public_download_filename`, `nosniff`, `404` для карантина), `GET /materials/{mid}/files/{fid}/preview/{page}` (`image/webp`, `Cache-Control: 86400s`), в UI — лента WebP-превью + lazy `PdfViewerModal` (`pdfjs-dist`, `0` `<iframe>`).

### 3.2 Применимость, дерево знаний и сортировки (`material_scope.py`)
- Происхождение (`materials.origin_{institute,department,teacher}_id`, `origin_group_code`) строго отделено от применимости (`material_applicability`: `exact_teacher`, `same_department`, `same_program`, `cross_institute_similar`, `general_mai`, жёсткий барьер для `narrow_dept`/`id=24`/`NULL`).
- `study_programs` + `study_program_subjects` (аннотации из `EP_*` PDF разобраны в RAM без записи в MinIO + `gst_inferred` + `USER-bge-m3` эмбеддинги) и `subject_teachers` питают `services/material_scope.py` (`ENABLE_APPLICABILITY_SCOPE=true`), обеспечивая строгое тождество `/tree == /structure == /materials` по всем 13 институтам (И1–И12 + И14 ПИШ).
- `subject_aliases` + `subject_normalizer.py` + `subject_redirects` дают единый резолв синонимов и сленга МАИ в `/autocomplete`, `/materials`, `/search`, `/search/ai` и `scraper`.
- Единые сортировки (`W3-03`): `/materials` (`relevance|created_at|score|downloads`, `HeaderSearch == /library?q=` 1:1), `/teachers` (`relevance|name|reviews|rating` с приоритетом фамилии), `/tree/*`, активное голосование `POST /materials/{mid}/vote` (UI + бот).

### 3.3 RAG v2, кэш v6 и SSE (`/search/ai`, `/search/ai/stream`)
1. `guard_ai_query(q)` → Lua `ai_rate_limiter` → кэш Redis `ai_answer:v6:*` (`services/ai_cache.py`, 1 `MGET` эпохи и версий, кэш профиля, `0` SQL и `0` ML на cache-hit; `views`/`downloads` не трогают `updated_at`; `run_singleflight` на cache-miss).
2. Детерминированное расширение запроса (`query_expansion.py` → **1 вызов DeepSeek** на cache-miss вместо 2).
3. Гибридный поиск (`chunk_filters.py`, `LIMIT 40`, `halfvec(1024)` `ix_chunks_embedding_hv`, `hnsw.ef_search=100`, `hnsw.iterative_scan=relaxed_order`, `material_applicability` в `scope`) + `teacher_context` (досье) + `knowledge_articles` (проходят `CrossEncoder` до Confidence Gate).
4. Короткая `AsyncSession` закрывается **до** `CrossEncoder` и LLM; умная лестница фолбэков расширяется при скоре `< 0.30`; в LLM уходит до `top-6` чанков (`<= 6000` симв., `<= 3`/материал, `strip_chunk_header`). При пустом уверенном контексте срабатывает **Confidence Gate** (`no_confident_context`, `0` вызовов LLM).
5. Статический `ASK_LLM_SYSTEM_PROMPT` (Context Caching + защита от indirect prompt injection в XML-тегах + правило цитат `[N]`) → `sanitize_ai_answer` → `citation_guard.validate_citations` → ответ / SSE (`meta` → `delta` → `done`) и запись в кэш.

### 3.4 Бот и гибридный Telegram Mini App (TMA)
- Идентификация TG-пользователей: `services/tg_identity.py` (HMAC-SHA256 `anon_token` и `owner_key_tg` от `ANON_TOKEN_HMAC_SECRET`, псевдо-IP `198.18.0.0/15`, прозрачная миграция legacy-записей строго при валидном `X-Bot-Token`).
- FSM и курсоры уведомлений (`digest:last_sent_at`, `reports:seen_ids`) хранятся в Redis через `GET/PUT/DELETE /internal/bot/state/{key}` (`BackendHttpStorage`).
- TMA (`POST /auth/telegram-webapp`): проверяет подпись `initData` через `TG_WEBAPP_DATA_SECRET`, выставляет общий `HttpOnly` cookie `anon_token`, синхронизируя группу и избранное между ботом и Mini App.

### 3.5 LLM, Vision и Rate Limiting
- **Единственный провайдер:** DeepSeek (`deepseek-flash`). Общий Redis circuit-breaker (`llm_cb:deepseek:until`) и атомарный Lua-бюджет (`RESERVE_CALL_LUA`/`INCR_METRICS_LUA`, `flock` JSON-fallback) с раздельным учётом фона (`text_calls`/`vision_calls`/`yuan`) и живого `/search/ai` (`live_*`).
- **Rate limits:** атомарные Lua-скрипты в Redis + ограниченный `OrderedDict` fallback (`max_entries=10_000`) в `rate_limit.py`, `ugc_limits.py`, `throttle.py`.

## 4. Схема БД (актуальный срез, head `e4f5a6b7c809`)

Основные группы таблиц (57/57 FK в `public` индексированы; `anonymous_users` использует `SET NULL` / `CASCADE` без `NO ACTION`):
- **Ядро материалов:** `materials` (`origin_*`, `centroid_embedding halfvec(1024)`, `source_kind`, `page_count`, `title_source`, `vision_summary`, `vision_meta`, `chunk_count`, `indexing_notice_code`, `moderation_status`, `CHECK`-ограничения, триггер `trg_materials_sync_search_tsv` с лимитом `content_text` `16 000`), `material_files` (`original_sha256`, `original_ext`, `raw_storage_key`, `legacy_storage_key`, `sanitization_status`, `preview_status`, `preview_pages`), `document_chunks` (`file_id`, `chunk_index`, `page_number`, `section_heading`, `uq_document_chunks_material_content_md5`, partial HNSW `ix_chunks_embedding_hv` `halfvec(1024)` `187 MB`), `material_phashes`, `votes`.
- **Структура МАИ и применимость:** `institutes` (13: И1–И12 + И14 ПИШ), `departments`, `subjects` (`scope_kind`), `subject_aliases` (GIN trgm), `subject_redirects`, `subject_teachers`, `study_programs`, `study_program_subjects` (HNSW `halfvec`), `study_groups`, `group_subject_teachers`, `material_applicability` (`UNIQUE NULLS NOT DISTINCT`).
- **Преподаватели, форум, пользователи, очереди:** `teachers` (GIN `subjects_json`, trgm `full_name`), `teacher_reviews` (`ix_reviews_approved_teacher_date`), `knowledge_articles`, `threads`, `posts`, `anonymous_users`, `anon_profiles`, `anon_favorites`, `upload_prefs`, `user_reports`, `outbox_events`, `web_sources`, `crawl_runs`, `crawled_pages`, `scraped_items_queue`, `telegram_messages`, `discovered_sources`.

## 5. Кэш HuggingFace (`mai_svalka_hf_cache`) — критично

Модели (`deepvk/USER-bge-m3`, `DiTy/cross-encoder-russian-msmarco`, ~2.1 ГБ) хранятся в общем внешнем томе **`mai_svalka_hf_cache`** (`external: true`, смонтирован в `/root/.cache/huggingface` у `backend`, `worker`, `worker-bulk`; в prod — отдельный `prod_hf_cache`).
- **Безопасно:** `docker compose restart ...`, `docker compose up -d --no-build ...`.
- **Запрещено:** `docker compose down -v`, удаление `mai_svalka_hf_cache`.
- При переносе кэша между контейнерами на Windows используйте нативный Linux→Linux пайп `docker cp src:/root/.cache/huggingface/. - | docker cp - dest:/dest/` через `cmd` (пайп PowerShell портит бинарный tar и симлинки `snapshots/*`).