# docs/01_ARCHITECTURE.md — архитектура mai_svalka

## 1. Сервисы (docker compose)

| Сервис | Образ | Порт(ы) | RAM (факт) | Назначение |
|---|---|---|---|---|
| `db` | `Dockerfile.db` (pgvector/pgvector:pg16 + ru_RU локаль) | 5432 | ~60 MiB | PostgreSQL 16 + pgvector, русский FTS |
| `redis` | redis:7-alpine | 6379 | ~15 MiB | Celery broker/backend + кэш AI-ответов (`--maxmemory 192mb --maxmemory-policy volatile-lru`) |
| `minio` | pgsty/silo | 9000/9001 | ~125 MiB | S3-хранилище файлов (`materials`) |
| `backend` | `backend/Dockerfile` | 8000 | **112.8 MiB** на старте (173.3 MiB после тестов; лимит 1.5 GiB) | FastAPI + `lifespan` + ленивые ML-модели (`ml_embed` / `ml_rerank`, `ml-infer` executor=2) |
| `worker` | `backend/Dockerfile` | — | **99.12 MiB** на старте (126.4 MiB после тестов; было 487.4 MiB) | Celery очередь `high` (+ `celery` для совместимости): загрузки/запросы, OCR, чанкинг, ленивый `USER-bge-m3` (**без `CrossEncoder`**) |
| `worker-bulk` | `backend/Dockerfile` | — | **224.2 MiB** на старте (539.5 MiB с `USER-bge-m3`+OCR; limit 3 GiB, `cpus: 2.0`) | Celery очередь `bulk`: фоновый scraper, тяжёлый OCR, backfill, автохил (**без `CrossEncoder`**) |
| `frontend` | node:20-alpine | 5173 | ~130 MiB | React 18 + Vite 5 |
| `bot` | `backend/Dockerfile` | — | ~160 MiB | aiogram 3, ходит в `http://backend:8000` |
| `scraper` | `scraper/Dockerfile` (python:3.12-slim, без ML) | 9100 | **~90–150 MiB** | веб-парсинг, ИИ-классификация, досье преподавателей |
| `tg_collector` | `scraper/Dockerfile` (тот же образ) | — | **~50 MiB** (limit 384 MiB, `profiles: ["tg"]`) | Telegram-сборщик (Telethon, read-only) + до-ингест одобренного из `/staging` |

`backend` и `worker` используют **общий named volume `hf_cache`** (`mai_svalka_hf_cache`),
смонтированный в `/root/.cache/huggingface` (~2.1 ГБ моделей). Кэш переживает пересоздание
контейнеров, `docker compose up -d` и правку `.env` — повторного скачивания нет.

**Общий stdlib-слой `shared/mai_common/` (W1-01a).** Чистая Python-логика без ML и
веб/БД-фреймворков (`censorship`, `privacy_core`, `title_quality`, `naming_core`,
`tls_ca`, `llm_budget_core`) вынесена в единый пакет `shared/mai_common/`.
* В dev (`docker-compose.yml`): у всех 6 Python-сервисов (`backend`, `worker`, `worker-bulk`,
  `bot`, `scraper`, `tg_collector`) примонтирован read-only том `./shared/mai_common:/opt/mai_common:ro`
  и задано `PYTHONPATH=/app:/opt`.
* В сборке (`docker-compose.yml`, `docker-compose.prod.yml`, `backend/Dockerfile`,
  `scraper/Dockerfile`): без смены `build.context` подключён `additional_contexts: { mai_shared: ./shared }`,
  выполнены `COPY --from=mai_shared mai_common /opt/mai_common`, `chmod -R a+rX /opt/mai_common`
  (доступ на чтение для non-root `app` uid `10001`) и `ENV PYTHONPATH=/app:/opt`.
* В CI (`.github/workflows/ci.yml`) добавлен `PYTHONPATH` с `${{ github.workspace }}/shared`;
  в тонких обёртках сервисов предусмотрен fallback поиска `<repo_root>/shared` для локальных прогонов с хоста.

**Схема `materials`, триггер `search_tsv` и разводка Vision (W2-03 / миграция `c2d3e4f5a607`).**
* В `materials` добавлены 7 колонок (`source_kind`, `page_count`, `title_source`, `vision_summary`, `vision_meta JSONB`, `chunk_count`, `indexing_notice_code`) и 5 `CHECK`-ограничений; ORM (`backend/app/models.py`) и Core (`scraper/scraper/models.py`) синхронизированы.
* Созданы `IMMUTABLE`-функция `materials_build_search_tsv(title, description, vision_summary, discipline, teacher, content_text)` (веса `A`: `title`/`discipline`, `B`: `teacher`/`description`/`vision_summary`, `C`: `content_text` до **`16 000`** симв. с `W3-01a`, было `180 000`) и триггер `trg_materials_sync_search_tsv` (`BEFORE INSERT OR UPDATE OF title, description, vision_summary, discipline, teacher, content_text`). Ручной пересчёт `search_tsv` убран из `scraper/scraper/repository.py`, `PATCH /materials/{mid}` и `materials_service.py::create_material_record` (`W3-01`).
* **Векторный индекс `halfvec(1024)` и чистка индексов (W3-01 / миграции `d3e4f5a6b708` → `e4f5a6b7c809`, веха `B-4.3`):** все `18 248` `NULL`-эмбеддингов `approved`-чанков заполнены на `USER-bge-m3` (`71 716 / 71 716`, `0` `NULL`). Старый `ix_chunks_embedding` (`float32`, `560 MB`, `recall@20 = 0.904`, `min = 0.0`) заменён на partial HNSW `ix_chunks_embedding_hv` (`(embedding::halfvec(1024)) halfvec_cosine_ops`, `m=16, ef_construction=128`, `WHERE embedding IS NOT NULL`, **`187 MB`**, **`mean_recall@20 = 0.988`** против точного `float32` brute-force). Построение и `VACUUM` выполняются с `max_parallel_maintenance_workers = 0` / `PARALLEL 0` (защита `/dev/shm=64M` в Docker). В `/search/ai` выставляются `SET LOCAL hnsw.ef_search = 100` и `SET LOCAL hnsw.iterative_scan = relaxed_order`. Добавлены 7 горячих индексов (`ix_materials_approved_created`, `ix_materials_approved_inst_subj_created`, `ix_materials_discipline_trgm`, `ix_chunks_material_with_embed`, `ix_teachers_subjects_gin`, `ix_teachers_full_name_trgm`, `ix_reviews_approved_teacher_date`) и удалены 8 избыточных/шумных (`ix_gst_group_subject`, `ix_teachers_normalized`, `ix_study_programs_code`, `ix_teacher_reviews_teacher_id`, `ix_anon_favorites_user`, `ix_sources_active`, `ix_materials_track_key`, `ix_teacher_reviews_moderation_status`).
* **RAG v2, Confidence Gate, Contextual Retrieval v2, inline-цитаты `[N]` и SSE `/search/ai/stream` (W3-02 / `P1-10`, вехи `B-0.4`, `B-4.1`, `B-4.2`, `B-4.5`):**
  * **Детерминированное расширение запроса (`services/query_expansion.py`):** объединяет `subject_aliases` + точные/префиксные студенческие сокращения + `SHORT_ACADEMIC_TERMS` (`бд`, `ос`, `c++`, `c#`, `.net`, `лр`, `дз`, `кр`, `ргр`, `ркр`, `маи`…). Основной путь `/search/ai` больше не вызывает `extract_search_keywords(q)` — обычный cache-miss делает **1** вызов DeepSeek вместо 2 (`ai_llm_keyword_fallback=False` по умолчанию).
  * **Окно `LIMIT 40`, `material_applicability` и умная лестница фолбэков (`services/chunk_filters.py`, `routers/search.py`):** окно кандидатов увеличено `20 → 40`; возвращаются `chunk_id`, `page_number`, `section_heading`; при `enable_applicability_scope=True` CTE `scope` включает `origin_institute_id` и применимые курсы из `material_applicability` (`C.3 §1`). Лестница `filter_levels` оценивает каждую ступень реранкером (вне открытой `AsyncSession`, с кэшем `scored_cache` в рамках запроса) и расширяется при отсутствии чанков `>= ai_rerank_min_score` (`0.30`). Выдача в LLM увеличена до `top-6` (`ai_rag_top_chunks=6`, `ai_rag_max_context_chars=6000`, `ai_rag_max_chunks_per_material=3`). При пустых `accepted_rows`, `teachers_ctx` и `articles` срабатывает жёсткий **Confidence Gate** (`no_confident_context`, **0** вызовов DeepSeek).
  * **Contextual Retrieval v2 (`services/extractors.py`, `ml_embed.py`, `worker.py`):** `split_text_with_meta` обеспечивает реальный `overlap` между обычными абзацами, защищает короткие fenced code blocks и `$$...$$`, извлекает `page_number` и `section_heading`. `ml_embed.py` кодирует с `normalize_embeddings=True`. `worker.py` пишет `section_heading` и компактную однократную шапку `[Предмет: ... | Тип: ... | Документ: ... | Раздел: ... | Стр. N]\n`. В `routers/search.py` `strip_chunk_header` снимает повтор заголовка перед `CrossEncoder` и `<library_context>`.
  * **Inline-цитаты `[N]`, `citation_guard.py`, SSE `/search/ai/stream` и `GET /search` `AND`:** `ASK_LLM_SYSTEM_PROMPT` требует точные ссылки `[N]`/`[N, стр. K]`; `services/citation_guard.py` вырезает несуществующие индексы до возврата и записи в Redis-кэш (сохраняя `[***]`, `[скрыто]`, markdown-ссылки и `[a, b]`). Добавлены `deepseek_chat_stream` / `chat_stream` (`stream=True`, `include_usage=True`, Redis circuit-breaker, `record_live_usage`), `ask_llm_stream` и SSE-эндпоинт `GET /search/ai/stream` (`meta` → `delta` → `done`/`error`, все сессии БД закрываются до `StreamingResponse`). В `GET /search` фильтры объединяются через `and_(*filter_conditions)` вместо `or_(*filter_conditions)`.
* `[Vision: ...]` полностью убран из `materials.error_message` и перенесён в `vision_summary` / `vision_meta`; `chunk_count` обновляется атомарно из `document_chunks`; `VISION_AUDIT_CANDIDATES_SQL` проверяет `m.vision_meta IS NULL` вместо `error_message NOT LIKE '%[Vision:%'`.

**Единые пулы соединений и `FastAPI lifespan` (W1-02 / B-1.1, B-1.2, B-0.6).**
* **Redis (`backend/app/redis_client.py`):** единственная точка `from_url(` во всём `backend/app/`; loop-aware async-клиент (`AsyncRedisProxy`, `get_async_redis`) и sync-пул (`get_sync_redis`) с `socket_connect_timeout=1.5`, `socket_timeout=2.0`, `health_check_interval=30`. В dev и prod (`docker-compose.yml`, `docker-compose.prod.yml`) заданы `--maxmemory 192mb --maxmemory-policy volatile-lru` (вытесняются только кэши с TTL, очереди Celery без TTL защищены до `W5-03`).
* **Атомарный Rate Limiting (W1-05 / P1-36, P3-04, веха B-3.1):** `RateLimiter` и `MinuteRateLimiter` (`backend/app/services/rate_limit.py`) выполняют проверку и условный `INCR`/`EXPIRE` одним атомарным Lua-скриптом `_RATE_LIMIT_LUA` (при отказе счётчики не растут, возвращается `retry_after` по `TTL`); `SlidingWindowLimiter` (`backend/app/services/ugc_limits.py`) использует атомарный `_SLIDING_WINDOW_LUA` поверх ZSET; все in-memory fallback (`rate_limit.py`, `ugc_limits.py`, `throttle.py`) ограничены `OrderedDict` + LRU/TTL-вытеснением (`max_entries=10_000`). Добавлен `vote_rate_limiter` (`VOTE_RATE_PER_TOKEN_HOUR=30`, `VOTE_RATE_PER_IP_HOUR=60`, `VOTE_RATE_PER_DAY=300`) на `POST /materials/{mid}/vote` (до записи в БД, атомарный `FOR UPDATE` + `ON CONFLICT DO UPDATE` / `DELETE` + SQL `UPDATE materials SET score = ... RETURNING score` без обновления `updated_at`). `client_ip()` возвращает `peer`, если все адреса в `X-Forwarded-For` входят в `TRUSTED_PROXIES` (псевдо-IP бота `198.18.*` сохраняется).
* **Атомарный бюджет LLM и общий circuit-breaker (W1-05 / P1-02, P2-10, веха B-3.2):** в `shared/mai_common/llm_budget_core.py` вынесены Lua-скрипты `RESERVE_CALL_LUA` (проверка лимитов + `INCR` + `EXPIRE` за 1 RTT, `tostring(cur_yuan)` для сохранения дробной части) и `INCR_METRICS_LUA`, константы `LIVE_METRICS`/`ALL_METRICS`/`FLOAT_METRICS` и кросс-процессная блокировка `fcntl.flock` + атомарная замена `os.replace` для JSON-fallback (`llm_budget.json`). Оба клиента — `backend/app/llm_budget.py` (`redis-py`) и `scraper/scraper/ai/budget.py` (RESP2 `EVAL`, без `import redis`) — используют общие Lua-скрипты и пишут `WARNING` при переходе на JSON-fallback. Состояние circuit-breaker DeepSeek хранится в Redis (`llm_cb:deepseek:until` с TTL = cooldown + локальный fallback), подключено в `deepseek_vision_sync()`. Живые вызовы `/search/ai` (`background=False`) учитываются в отдельных ключах `llm_budget:{date}:live_*` через `record_live_usage()` и не блокируются фоновым стоп-краном.
* **Токены, HMAC-идентичность и least-privilege прод (W1-05 / P1-26, P3-04):** единый чистый модуль `backend/app/services/tg_identity.py` (без импорта `app.config` на уровне модуля и без `aiogram`/`torch`) формирует HMAC-SHA256 `anon_token` (`"tg" + hmac[:40]`) и `owner_key_tg` (`"tg:" + hmac[:32]`) от `ANON_TOKEN_HMAC_SECRET` с одноразовой прозрачной миграцией старых несолёных записей (`anon_profiles`, `anon_favorites`, `upload_prefs`) при валидном `X-Bot-Token` + `X-TG-User-Id` (без валидного `X-Bot-Token` заголовок `X-TG-User-Id` игнорируется). `require_bot_token` (`deps.py`) при `ALLOW_BOT_TOKEN_FALLBACK=false` (дефолт и prod) требует отдельный непустой `BOT_INGEST_TOKEN != SCRAPER_INGEST_TOKEN` (fail-closed `503`/`403`). В `docker-compose.prod.yml` удалён общий `env_file: .env.prod` у всех 5 app-сервисов (`backend`, `worker`, `worker-bulk`, `bot`, `scraper`) — каждый получает строго минимальный набор переменных. В `bot.py` добавлен опциональный `TG_ADMIN_USER_IDS` для общего `_is_admin` (включая `ugc_moderation_callback`), проброшены `X-Forwarded-For` (`user_pseudo_ip`) и `X-Bot-Token` во все HTTP-пути бота. В `backend/Dockerfile` (`prod`) и `docker-compose.prod.yml` `--forwarded-allow-ips` заменён на `FORWARDED_ALLOW_IPS` (без `'*'`). В `scraper/scraper/crawler.py` `verify_ssl=false` гейтится флагом `SCRAPER_ALLOW_INSECURE_TLS=false`.
* **HTTP (`backend/app/http_clients.py`):** переиспользуемые `httpx.AsyncClient` / `httpx.Client` с keep-alive (`max_connections=32`, `max_keepalive_connections=16`, `keepalive_expiry=30s`) для DeepSeek (`llm_client.py`), `scraper/health`, `discovery_autopilot` (с сохранением `follow_redirects=False`, `tls_ca.verify_value(None)`, `install_ssrf_pinning`) и бота к `backend:8000`.
* **MinIO (`backend/app/storage.py`):** `threading.Lock()` (double-checked locking), `MINIO_SECURE`, `urllib3.PoolManager(maxsize=32, timeout=3s/30s, retries=2 на 502/503/504)`, `close()`, логирование сбоев `remove()` (`debug` для `NoSuchKey`/`NoSuchBucket`/`ResourceNotFound`, `warning` для реальных ошибок) и строгий `remove_strict()` для Outbox-relay (пробрасывает реальные ошибки S3/сети, идемпотентен на отсутствующий объект).
* **PostgreSQL:** `backend/app/db.py` (`DB_POOL_SIZE=10`, `DB_MAX_OVERFLOW=10`, `DB_POOL_TIMEOUT=10`, `DB_POOL_RECYCLE=1800`, `DB_STATEMENT_TIMEOUT_MS=15000` — проверено на `pg_sleep(20)`, отмена за `15.00s`); `backend/app/worker.py` (`pool_size=2, max_overflow=2, pool_recycle=1800, statement_timeout=30000`); `scraper/scraper/db.py` (`pool_size=3, max_overflow=2, pool_recycle=1800, statement_timeout=30000`).
* **Transactional Outbox и надёжный Celery (W1-04 / P1-04, P1-06, P2-07; вехи B-2.1, B-2.2, часть B-2.3):**
  * Миграция Alembic `f3a8c1d7e2b9_outbox_events.py` (от `e9a4b6c2f1d3`): таблица `outbox_events` (`event_type` `index_material`/`delete_minio_object`, `payload jsonb`, `dedup_key varchar(160)`, `status` `pending|claimed|done|dead`, `attempts`, `available_at`, `claimed_at`, `locked_by`, `last_error`, `created_at`, `updated_at`), 3 `CHECK`-ограничения и 2 частичных индекса (`ix_outbox_events_active_due`, `uq_outbox_events_active_dedup` строго по `status IN ('pending','claimed')`). В `backend/app/models.py` добавлены `OutboxEvent` и отражение `uq_document_chunks_material_content_md5`; в `scraper/scraper/models.py` — Core-таблица `outbox_events`.
  * `backend/app/services/outbox.py` + `backend/app/worker_relay.py`: постановка событий в той же транзакции БД (`Material` + `MaterialFile` + `MaterialPhash` + `OutboxEvent`); трёхфазный relay (`FOR UPDATE SKIP LOCKED` → `COMMIT` → I/O к Celery/MinIO вне транзакции → `done` / `pending` с экспоненциальным backoff `min(300, 2**attempts)` / `dead` DLQ после `OUTBOX_MAX_ATTEMPTS=8`). Запускается как фоновая задача в `FastAPI lifespan` (0 лишних контейнеров, пробуждение через `asyncio.Event`, периодическая уборка старых `done`), плюс best-effort drain после `commit()` и CLI `python -m app.worker_relay [--once]`.
  * Переведены все точки записи/удаления (`materials_service.py`, `ugc_pipeline.py`, `routers/materials.py`, `routers/ingest.py`, `routers/moderation.py`, `services/reports_service.py`, `routers/reports.py`, `worker.py` reject-методы, `seeds/sanitize_anonymous_materials.py`); сбой MinIO при `saved==0` без дублей возвращает `503` вместо `material_id=0`; откат `commit()` пишет компенсирующие `delete_minio_object` (fallback на прямой `storage.remove` при недоступности БД).
  * `backend/app/worker.py`: распределённый Redis-лок `lock:index_material:{id}` (TTL `VISIBILITY_TIMEOUT`, атомарный Lua-release) + транзакционный `pg_advisory_xact_lock(:material_id)`, bound-ретраи Celery (`max_retries=3`, countdown `15/30/60s`) по классификатору `_is_transient_worker_error` (включая `VisionTransientError`), батчевая вставка `document_chunks` (`executemany` в обоих циклах: с эмбеддингами по 16 и без эмбеддингов по 200).
* **Конвейер оригинальных файлов, `BinarySanitizer` и WebP-превью (W2-02a / `P1-25`, `P2-08`, ядро `P1-14`, веха `B-2.4`):**
  * Миграция Alembic `b1d2e3f4a506_material_files_sanitization_and_previews.py` (от `a5c5e8f1b605`): расширение `material_files` (`original_sha256` + частичный индекс `ix_material_files_original_sha256`, `original_ext`, `raw_storage_key`, `legacy_storage_key`, `sanitization_status`, `sanitized_at`, `sanitization_note`, `preview_status`, `preview_pages`, 3 `CHECK`-ограничения). Все **2 285** существовавших строк размечены как `legacy` (0 сломанных карточек до `W2-02b`).
  * Хранилище разделено на `quarantine-raw/{uuid}.{ext}` (входные оригиналы и студенческие загрузки), `clean/{uuid}/material_{mid}_{fid}.{ext}` (после `BinarySanitizer`), `preview/{fid}/p{1..3}.webp` (строго из очищенных байтов, `120 DPI`, ширина `<= 1200 px`, `quality=78`).
  * `backend/app/services/binary_sanitizer.py` (без `torch`/`sentence_transformers`, ленивые `pymupdf` и `pytesseract`): физическое удаление глифов в текстовом PDF (`apply_redactions`, удаление `/JS`/`/OpenAction`/`/AA`/аннотаций/вложений/XMP, схлопывание `%%EOF == 1`, пост-верификация `fitz` + `pdftotext` с OCR-fallback), закраска пикселей + полная очистка EXIF/IPTC/XMP на скан-PDF и JPEG/PNG/WebP, OOXML (`.docx`/`.xlsx`/`.pptx`, склейка run'ов с сохранением `<m:oMath>`, удаление комментариев/правок/`custom.xml`, защита от Zip Bomb и XXE), `.ipynb`/код/`.tex`/`.md`/`.txt`, fail-closed (`encrypted`, `legacy_ole2`, `macro_or_embedded`, `unsupported_binary`, `archive_requires_unpack`, `residual_pii`).
  * Публичная выдача: маршруты `GET /materials/files/{file_id}/download` (без утечки `storage_key`), совместимый `GET /materials/download/{key:path}` и `GET /materials/{mid}/files/{fid}/preview/{page}` возвращают `X-Content-Type-Options: nosniff` и RFC 6266 `Content-Disposition` через `build_public_download_filename`; для `quarantine-raw/` и `sanitization_status IN ('pending','failed','manual_review')` — строгий **`404`**.
  * Новые сборы `scraper` (`github_mai.py`, `tg/harvester.py`, `pipeline/materials.py`) для бинарных форматов (`.pdf`, `.docx`, `.pptx`, `.xlsx`, `.ipynb`, `.tex`) больше не подменяют файл на `.md` и передают оригинал с `original_sha256` и `quarantine_raw=1` (без `PyMuPDF` в `scraper`).
  * Классификация ошибок Vision (`VisionCallResult`: `quota_exhausted`/`transient`/`disabled`/`bad_json`/`no_images`), Celery retry на `transient`, пропуск записи шумного OCR при сбое Vision; `processing_watchdog` (`PROCESSING_WATCHDOG_LIMIT=50`) инкрементирует `heal_retry_count` строго после успешного `_post_reprocess`.
  * **Апгрейд существующих `.md` → оригиналы и 14-дневный rollback (`W2-02b`, `P1-14`, полное закрытие `W2-02`):** внутренний endpoint `POST /internal/materials/{mid}/upgrade-original` (`X-Ingest-Token`, `asyncio.to_thread`) принимает сырые байты от `scraper` (0 `fitz`/`torch` в `scraper`) и вызывает `backend/app/services/original_upgrade.py`: проверка `expected_sha256`, `BinarySanitizer`, проверка извлекаемого текстового слоя (`>= 100` симв. PDF / `>= 50` прочие) и `residual_pii`, защита от дублей по `file_hash` и `original_sha256`, загрузка `clean/` + `preview/{fid}/p1..3.webp`, короткая транзакция с `SELECT ... FOR UPDATE`, сохранением старого `.md` в `legacy_storage_key`, зачисткой ложных `(PDF)/(MD)/(TXT)` из `title` с пересчётом `search_tsv`, и `smart_reindex` (не ставит `bulk`, если валидные чанки с эмбеддингами и `search_tsv` уже есть и новый текст не богаче в 2+ раза). `rollback_upgraded_file(mid)` откатывает карточку на `legacy_storage_key` с Outbox-удалением `clean/` и `preview/*`. В `worker.py` добавлен флаг `is_upgraded_clean_reindex` + `skip_naming_llm`: переиндексация уже `approved` очищенных файлов (без `photo-material`/`scan-material`) выполняется при **0** вызовах DeepSeek Vision/LLM.
* **ML-слои:** `ai_service.py` стал ленивым фасадом без `torch`/`sentence_transformers`; `ml_embed.py` (`deepvk/USER-bge-m3`, ~568M, dim `1024`, выделенный `ThreadPoolExecutor(max_workers=2)` `ml-infer`), `ml_rerank.py` (`DiTy/cross-encoder-russian-msmarco`, `max_length=512`, не импортируется в воркерах) и чистый `rag_prompts.py` (0 ML-импортов).
* **Волна 4 (`W4-01`…`W4-05`) — Frontend, Telegram-бот и гибридный TMA:**
  * **Двухуровневый предпросмотр документов (`MaterialPage.tsx` + `PdfViewerModal.tsx`):** `<iframe>` полностью убран. Уровень 1 — ленивая лента WebP-превью `<img>` при `preview_status === "ready"` (`/api/materials/{mid}/files/{fid}/preview/{p}`); Уровень 2 — lazy-чанк `PdfViewerModal` на `pdfjs-dist@4.10.38` (`<canvas>`, локальный `pdf.worker.min.mjs?url`, `enableXfa: false`, `isEvalSupported: false`, 0 внешних CDN).
  * **Производительность SPA (`App.tsx`, `main.tsx`, `index.html`, `HomePage.tsx`):** `React.lazy`/`Suspense` по всем 13 маршрутам (стартовый чанк `index-*.js` ~`249.68 kB` / `81.01 kB gzip`), self-hosted `@fontsource/manrope` + `@fontsource/ibm-plex-mono` (0 Google Fonts), hero `su57-hero.webp` (`223 032` Б) и `su57-hero-800.webp` (`104 216` Б) через `<picture>`.
  * **Персистентное состояние бота без нарушения least-privilege `W1-05` (`routers/bot_state.py`, `bot_routers/storage.py`):** `GET/PUT/DELETE /internal/bot/state/{key}` (`Depends(require_bot_token)`, строгий regex ключа, Redis `bot_state:{key}`, TTL, лимит 64 КБ). `BackendHttpStorage(BaseStorage)` хранит FSM и курсоры `digest:last_sent_at`/`reports:seen_ids` (TTL 7 дней) через `backend`, поэтому `bot` не получает `REDIS_URL`/`DATABASE_URL`. Рестарт `bot` не дублирует сводки автопилота.
  * **Потоковая отправка файлов и рейтинг преподавателей (`bot_routers/library.py`, `routers/teachers.py`):** файлы до 45 МБ стримятся чанками 64 КБ во временный файл (`tempfile` → `FSInputFile` → `os.unlink` в `finally`). `GET /teachers/{id}` возвращает `avg_rating` и `reviews_count` SQL-агрегатом по всем `approved`-отзывам и поддерживает `reviews_limit`/`reviews_offset`.
  * **Пилот гибридного Telegram Mini App (`services/tma_auth.py`, `routers/auth.py`, `lib/telegramWebApp.ts`):** `POST /auth/telegram-webapp` проверяет `initData` (HMAC-SHA256 + свежесть `auth_date`) производным ключом `TG_WEBAPP_DATA_SECRET = HMAC_SHA256("WebAppData", TELEGRAM_BOT_TOKEN)` (prod `backend` **не получает** `TELEGRAM_BOT_TOKEN`), выставляет `HttpOnly` cookie `anon_token = tg_anon_token(user.id)` (с проверкой `is_banned` и миграцией `_migrate_legacy_tg_identity`). На фронтенде self-contained адаптер без внешних CDN; в `deploy/Caddyfile` настроен `frame-ancestors 'self' https://web.telegram.org https://webk.telegram.org https://webz.telegram.org`. Кнопка `WebAppInfo` в боте рендерится только при публичном `https://` `PUBLIC_WEB_URL` и `ENABLE_TMA=true`.
* **`FastAPI lifespan` (`backend/app/main.py`, заголовок `"MAI Student Dump API"`):** на старте вызывает `tls_ca.configure_ca_env()` и запускает фоновый цикл `outbox_relay_loop()` (`OUTBOX_RELAY_ENABLED=true`); на остановке сначала останавливает relay и закрывает продюсер Celery (`close_outbox_producer()`), затем закрывает HTTP-клиенты, Redis-пулы, MinIO `storage.close()`, `shutdown_ml_executor()` и `engine.dispose()`.

Бюджет памяти WSL в этой среде: **7.6 GiB** на все контейнеры.
`scraper` имеет `mem_limit: 1536m` (Фаза 18: файлы до 100 МБ стримятся на диск, запас под
манипуляции с PDF), `tg_collector` — `mem_limit: 384m`
(Фаза 3: Telethon + Pillow + img2pdf, без torch; фактически ~50 МБ в wait-mode).
Все сервисы работают в `TZ=Europe/Moscow` (Фаза 18).

Общий named volume **`tg_staging`** монтируется в `/staging` у `tg_collector`, `scraper` и
`bot`: юзербот скачивает файл **один раз**, бот отправляет его карточкой админу, а
`scraper` ингестит с диска — повторных запросов в Telegram нет (антибан).

**Dev-порты и прод-стек (Фаза 24, Пакет B2).** В `docker-compose.yml` все dev-порты
привязаны к `127.0.0.1` (`db 5432`, `redis 6379`, `minio 9000/9001`, `backend 8000`,
`frontend 5173`, `scraper 9100`), у сервисов есть `restart: unless-stopped`, healthcheck,
`depends_on` с `condition: service_healthy`, `mem_limit` и ротация логов `json-file`
(10 МБ × 3). Продакшен-стек — отдельный `docker-compose.prod.yml` (`name: mai_svalka_prod`):
наружу только `80/443` у `proxy` (Caddy + статика React из `frontend/Dockerfile.prod`),
образы non-root (стадия `prod` в `backend/Dockerfile`/`scraper/Dockerfile`), секреты
обязательны (`.env.prod`, генератор `scripts/init_prod_env.py`), Redis с паролем,
PostgreSQL-тюнинг и prod-тома `prod_*` (не пересекаются с dev-томами). Runbook —
`docs/06_PROD_DEPLOY.md`.

**Состояние `scraper` (Фаза 17).** Каталог `scraper/.state` (в контейнере `/app/.state`)
примонтирован на хост явным bind-mount у `scraper` и `tg_collector` (плюс `./scraper:/app`):
`tg_sync_checkpoint.json`, `tg_user.session`, `tg_chats.txt`, `image_hashes.json`,
`maintenance_state.json`, `scheduler_state.json`, `full_sync.log` переживают рестарт и
пересоздание контейнера. `tg_chats.txt` (числовые id приватных учебных чатов/форумов) —
локальный, `.gitignore` содержит `scraper/.state/`.

**Entrypoint `scraper`:** `python -u -m scraper scheduler` (`restart: unless-stopped`).
Планировщик раз в 60 с под `pipeline.lock` (`/app/.state/pipeline.lock`, `flock`) запускает
гибкие расписания Фазы 18: инкрементальный `sync-tg-mai` каждые `TG_SYNC_MINUTES` (30 мин;
`approved` + `.state/tg_chats.txt`), GitHub раз в `GITHUB_SYNC_HOURS` (24 ч) с SHA-пречеком
последних коммитов, сайты раз в `WEB_HARVEST_HOURS` (24 ч), отзывы раз в `REVIEWS_SYNC_DAYS`
(7 дн.), быстрый автохил раз в `AUTOHEAL_FAST_MINUTES` (45 мин) и глубокая ревизия по cron
`AUTOHEAL_DEEP_CRON=0 4 * * 0` (вс 04:00 МСК). Плюс очередь точечных задач
`scraper:sync_requests` (Redis, `/add_tg|/add_github|/add_site` из админ-бота).
При старте, если `last_full_sync_at` старше `STARTUP_SYNC_IF_STALE_HOURS` (6 ч), фоновый поток
под `pipeline.lock` запускает полный сбор (`run_full_sync(trigger="startup")`), не блокируя
цикл. Legacy-цикл `full-sync` остаётся CLI-командой (`SCRAPER_FULL_SYNC_ENABLED=false`).
Любой доступ к Telethon-сессии дополнительно берёт `telegram.lock` — две задачи не дёргают
одну сессию одновременно. `scratch`/`seed` примонтированы в `/app/seed` и `/app/.state` и
перечитываются с диска на каждом цикле (без кеша в памяти).

## 2. Потоки данных

### 2.1 Загрузка материала пользователем (Фаза 15: UGC)
`POST /ugc/materials` (сайт, cookie) или `POST /internal/ugc/materials`
(Telegram-бот, `X-Bot-Token`) → `app/services/ugc_pipeline.py`:
1. **слой 4** — `title`/`description` через `privacy.mask_contacts`;
2. **слой 2** — magic bytes (`%PDF`, ZIP+DOCX/PPTX, JPEG/PNG/WebP, текст), 25 МБ,
   ≤40 фото, ZIP/image-бомбы, min сторона 350 px, `safe_filename`;
3. **слой 3** — sha256 + dHash (Хэмминг 6) **до** MinIO, спам-слова → отказ;
   (**W1-03 / P2-16**: `ugc_dedup.find_phash_duplicate` и `_triage_duplicate` видят
   строго `moderation_status='approved'`; при совпадении `file_hash` с `approved`
   возвращается `200 status="duplicate"` со ссылкой `/m/{id}`, а если `file_hash`
   удерживается скрытым `pending`-материалом — `409 duplicate_pending` без утечки
   `material_id`, пустой записи `Material` и сироты в MinIO);
4. фото → один детерминированный PDF (Pillow: EXIF-поворот, очистка метаданных,
   1600 px, q80, фиксированные даты + стабилизация `/ID`), маркеры `[Фото, N стр.]`;
5. **слой 1** — скользящее окно 5/10 мин и 20/сутки (Redis ZSET) в роутере;
6. **слой 5** — материал получает `moderation_status='pending'` (админ — сразу
   `approved`), файлы идут в MinIO + `process_document.delay` → чанки, но в
   каталог/поиск/RAG попадают только после `approve`.

Старый `POST /materials` (без карантина) оставлен как совместимый вход.
Ingest парсера (`/internal/ingest/material`) по-прежнему сразу `approved`.

### 2.2 Сбор материалов парсером
`scraper` (планировщик) → обход источника → жёсткие фильтры файла (расширение, размер, sha256/md5)
→ бесплатные правила (`SubjectIndex`/эвристики) → при неопределённости DeepSeek (`deepseek-flash`, отдельного резерва нет) → `scraped_items_queue`
→ если `approved` → `POST http://backend:8000/internal/ingest/material` (X-Ingest-Token)
→ тот же сервис `materials_service` → MinIO + Celery (без дублирования OCR-логики).

### 2.3 Досье преподавателей и `/search/ai`
Отзывы/официальные страницы → `teachers` + `teacher_reviews` (дедуп по `review_hash`)
→ при появлении новых отзывов: `teachers.reviews_hash` меняется
→ ИИ-профилировщик заполняет `requirements_summary`, `exam_tips`, `ai_assistant_instructions`.

При запросе пользователя:
`GET /search/ai?q=...` → `services/search_guard.py` + `services/ai_cache.py` + `services/teacher_context.py`:
1. `guard_ai_query(q)` → `ai_rate_limiter` → `build_search_filters` (до БД и до кэша);
2. **кэш Redis `v6` (`W1-03 / B-4.4, P2-16`)**: `services/ai_cache.py` нормализует вопрос
   (`NFKC`, `lower`, `ё→е`, схлопывание пробелов, снятие краевой пунктуации с сохранением
   `C++`/`C#`/`.NET`/`М8О-201`/`w0_04_query_*`), за 1 `MGET` читает эпоху
   `ai_cache:v6:epoch` и кэш версий `ai_cache:v6:db_versions` (TTL `120` с; версия
   библиотеки считается строго по `materials WHERE status='ready' AND moderation_status='approved'`),
   а при наличии cookie `anon_token` берёт лёгкий срез профиля из `ai_cache:v6:prof:{token_hash[:24]}`
   (TTL `300` с; без cookie — суффикс `:p0`, 0 обращений к БД и Redis). Ключ:
   `ai_answer:v6:<md5(norm_q)>:i<inst>:s<subj>:t<teach>:mt<type>:e<epoch>:lib<ver>:d<ver>:<p0|prof>`.
   На **cache-hit** ответ возвращается сразу (**0 SQL** к `materials`/`teachers`/`knowledge_articles`/`document_chunks`
   и без вызова ML-моделей, до открытия `_open_search_db` и до `detect_teachers`/`load_dossiers`/`get_articles_for`).
   На **cache-miss** расчёт идёт внутри loop-aware `run_singleflight` (`asyncio.create_task` +
   `asyncio.shield`, межпроцессный замок `ai_cache:v6:lock:*` `NX EX 65` с Lua-освобождением).
   Инкременты `views` и `downloads` в `routers/materials.py` выполняются сырым SQL без
   обновления `materials.updated_at` (отвязка кэша от просмотров/скачиваний); реальные правки
   публичного контента вызывают `bump_ai_cache_epoch()` / `bump_ai_cache_epoch_sync()`,
   а `PUT/DELETE /me/profile` сбрасывают `ai_cache:v6:prof:*`;
3. `dossier_version` = `count(*):max(updated_at)` по `teachers` (для версии кэша);
4. in-memory индекс фамилий (падежные основы) → O(1) поиск упоминаний;
5. `load_dossiers` — один запрос по найденным id;
6. FTS по `knowledge_articles`;
7. RAG по `document_chunks` (вектор + FTS + реранкер) → LLM (DeepSeek, `deepseek-flash`;
   `extract_search_keywords` работает с `reasoning_effort="none"` и `max_tokens=64`,
   чтобы не сбрасывать общий circuit-breaker на пустом `content`).

**Явные фильтры контекста (Фаза 2).** `GET /search/ai` принимает
`institute_id`, `subject_id`, `teacher_id`, `material_type` (алиасы вроде `дз`
нормализуются в `homework`). Если передан `teacher_id`, досье грузится напрямую
по PK (приоритет над текстовым автодетектом). Поиск чанков идёт по
`services/chunk_filters.py`:

1. CTE `scope` = `SELECT id FROM materials WHERE <фильтры>` (составные индексы);
2. в обе ветки RRF (`vector_matches`, `text_matches`) добавлено
   `c.material_id IN (SELECT id FROM scope)`;
3. если ветка пуста — детерминированная лестница расширения
   `full → without_type → without_institute → teacher_only → subject_only → global`
   (одинаковые уровни дедуплицируются), чтобы студент не получил пустой ответ;
4. в ответе аддитивно возвращаются `applied_context` (что реально применилось),
   `requested_context` (что просили) и `context_fallback` (имя ступени).

### 2.5 Дерево знаний «Институт → Предмет → Преподаватель → Категории»

Роутер `backend/app/routers/tree.py` (все счётчики — SQL-агрегаты, N+1 нет):

| Эндпоинт | Что отдаёт |
|---|---|
| `GET /tree/institutes` | 12 институтов + `departments_count/subjects_count/teachers_count/materials_count` (CTE c `GROUP BY`) |
| `GET /tree/institutes/{id}/subjects?q=&sort=` | предметы института (кафедры ∪ `materials.institute_id`) + счётчики; `sort=name\|materials` (**W3-03**) |
| `GET /tree/subjects/{id}/teachers?institute_id=` | преподаватели предмета: материалы ∪ `teachers.subjects_json` ∪ кафедра предмета |
| `GET /tree/teachers/{id}/card?subject_id=` | досье + последние 20 отзывов отдельным запросом + `tabs` **только непустых** категорий (один `GROUP BY type`) |
| `GET /tree/teachers/{id}/materials?subject_id=&type=&sort=&page=&page_size=` | пагинация вкладки (`count(*) OVER()`), `type` нормализуется, неизвестный → 400; `sort=created_at\|score\|downloads`, аддитивное поле `downloads` (**W3-03**) |

Несуществующие `institute_id/subject_id/teacher_id` → 404.

Привязка материала к дереву (`materials_service.resolve_material_links`): по явным
ID или по текстовым полям (`institute` в т.ч. «Институт №8», `discipline` по
канону/алиасу, `teacher` по фамилии/ФИО/прозвищу). Справочники кэшируются в
процессе (TTL 60 c, `asyncio.Lock`, атомарная подмена ссылки); неоднозначный матч
(однофамильцы) → FK остаётся `NULL`.


Если `document_chunks` пуст, но найдены досье преподавателей или статьи, ответ всё равно
генерируется по ним (`search.py`: заглушка только когда пусты **все три** источника).

### 2.4 LLM: только DeepSeek (`deepseek-flash`), GigaChat полностью удалён (`W1-01b` / `B-1.4`)

* Провайдер один: `LLM_PROVIDER=deepseek`, `DEEPSEEK_BASE_URL=https://api.deepseek.com`,
  `DEEPSEEK_MODEL=deepseek-flash`. `LLM_FALLBACK_PROVIDER=none`; мёртвый код, алиасы
  (`GigaChatJSON`, `ask_gigachat`) и 7 legacy-полей настроек `gigachat_*` полностью удалены
  из `backend/app/{config,llm_client,ai_service}.py` (`ask_gigachat` → `ask_llm`) и
  `scraper/scraper/{settings,ai/client}.py` (`W1-01b`, веха `B-1.4`).
  `Settings` в `backend/app/config.py` работает с `SettingsConfigDict(env_file=".env", extra="ignore")`;
  legacy-значения `gigachat` в `LLM_PROVIDER`/`WORKER_LLM_PROVIDER`/`SCRAPER_LLM_PROVIDER`
  безопасно нормализуются в `deepseek`.
* Клиенты: backend — `backend/app/llm_client.py` (живые ответы + фон + Vision, без torch),
  scraper — `scraper/scraper/ai/client.py` (`DeepSeekJSON`, sync, JSON-режим). Ключ нигде не логируется.
* Публичная санитизация (`W1-01b` / `P2-15`): `backend/app/services/public_sanitize.py`
  очищает текстовые поля/списки/`official_url`/`raw_text`/`source_url` в роутерах `teachers.py`
  и `tree.py` (сохраняя официальные `mai.ru`-ссылки, фамилии преподавателя/учёных и маркер
  `"bot:review"`), динамические строки в `og.py` до `html.escape`, а в `MaterialOut._to_out`
  (`materials.py`) скрывает сырые исключения/пути/SQL-сбои за нейтральным русским сообщением
  и санитизирует штатные пометки индексации при `status='ready'`.
* Экономия токенов:
  * бесплатные правила (`SubjectIndex` по имени файла/пути GitHub/ветке Telegram, эвристики)
    отрабатывают ДО DeepSeek; при `subject_id` с уверенностью ≥0.7 и без жалобы LLM не вызывается;
  * `LLM_MAX_INPUT_CHARS=3000` (только метаданные + начало/оглавление текста), `LLM_MAX_OUTPUT_TOKENS=400`;
  * Thinking Mode выключен: фон `reasoning_effort=none` (`DEEPSEEK_AUTOHEAL_REASONING_EFFORT`),
    живые ответы студентам `DEEPSEEK_CHAT_REASONING_EFFORT=low`; строгий `response_format=json_object`;
  * Context Caching: статическая часть (правила/схема/справочник предметов) — в начале `system`
    без динамических вставок, меняющиеся данные — в `user`;
  * досье преподавателей: `DOSSIER_MIN_NEW_REVIEWS=3` (пересборка только при ≥3 новых отзывах
    или отсутствии досье при ≥3 отзывах).
* Дневной стоп-кран фона (`scraper/scraper/ai/budget.py`, `backend/app/llm_budget.py`, W1-05):
  Redis-ключи `llm_budget:{YYYY-MM-DD}:*` (атомарные `RESERVE_CALL_LUA` и `INCR_METRICS_LUA` с TTL до конца суток МСК; fallback JSON `LLM_BUDGET_STATE=/app/.state/llm_budget.json` под `fcntl.flock` + `os.replace` с `WARNING`); лимиты `LLM_MAX_CALLS_PER_DAY=400`, `VISION_MAX_CALLS_PER_DAY=100`, `LLM_MAX_DAILY_YUAN=3.0`; учитываются `prompt_tokens`, `prompt_cache_hit_tokens`, `completion_tokens` и расчётная стоимость в ¥. При достижении лимита фоновые вызовы пропускаются с WARNING; живые ответы `/search/ai` (`background=False`) пишутся в отдельные ключи `llm_budget:{date}:live_*` и не блокируются фоновым стоп-краном (свои `AI_RATE_*`).
  После цикла автохила в лог пишется одна сводная строка расхода (за прогон и за сегодня).
* Vision (`backend/app/services/vision.py`, `worker.py`): двойной триггер (изображение/скан-PDF +
  OCR < `VISION_MIN_OCR_CHARS=80` или шумный OCR + предмет не определён правилами) и **обязательный
  гейт** `force_media=True` для всех изображений, материалов с тегами `photo-material`/`scan-material`
  и PDF-сканов (игнорирует `subject_id`/порог OCR). Отправляются первые `VISION_MAX_PAGES` страниц,
  сжатые до `VISION_MAX_IMAGE_PX=1280` JPEG q=75, `image_url` base64 + `detail=auto`,
  `reasoning_effort=none`, `max_tokens=400`. Результат — строгий JSON (`title`, `subject_hint`,
  `teacher_hint`, `material_type`, `summary`, `is_educational`, `reject_reason`, `confidence`);
  `summary` попадает в `tsvector` и `document_chunks`. Фото/сканы создаются в карантине `pending`
  (`POST /internal/ingest/material`), `is_educational=false` → `rejected` с чисткой файлов/чанков
  (`AI Vision: …`), `true` → `approved` (`moderated_at=now()`), недоступный Vision → `pending`.
  Старые фото/сканы и отложенные `pending` добирает `run_vision_audit` в автохиле через
  `POST /internal/materials/{mid}/reprocess` (очередь `bulk`, в пределах `VISION_MAX_CALLS_PER_DAY`).
* Circuit-breaker: после `401/402/403` DeepSeek пропускается `LLM_COOLDOWN_SECONDS` (300 c),
  после транзиентной ошибки — не дольше 30 c; с **W1-05** состояние хранится в общем Redis-ключе
  `llm_cb:deepseek:until` (TTL = cooldown, локальный in-memory fallback) и проверяется/взводится в
  том числе из `deepseek_vision_sync()`; статус виден в `/health/ready` (`llm.primary.cooldown`)
  и в `/health` scraper.
* Ключи хранятся **только** в локальном `.env`; в `.env.example` — пустые шаблоны.


### 2.6 Сбор материалов из Telegram (Фаза 3)

`tg_collector` (Telethon, StringSession, read-only, паузы 2–5 с) →
`get_messages` по `web_sources.source_type='telegram'` → фильтры (видео/стикеры/размер/расширение)
→ скачивание **один раз** в общий том `/staging` (документ; фото-альбом → многостраничный PDF
через Pillow+img2pdf; публичные ссылки Яндекс.Диска / Google Диска / GitHub) →
дедуп `telegram_messages (chat_id, message_id)` + sha256 (`material_files`, `scraped_items_queue`)
→ ИИ-классификатор (+подсказки канала `default_subject_id/institute_id`)
→ пороги: `rejected` (мусор, без уведомления) / `approved` (ingest сразу) / `pending`.

Далее `pending`:

1. `bot` (aiogram, фоновая задача) → `GET /scraper/moderation?status=pending&source_type=telegram&notified=false`
   → карточка с файлом из `/staging` в `TG_ADMIN_CHAT_ID` + inline-кнопки
   (`✅ Одобрить`, `🏷 Уточнить предмет`, `👩‍🏫 Уточнить преподавателя`, `❌ Отклонить`);
2. решение → `POST /scraper/moderation/{id}/resolve` → `ai_classification.manual_override`
   + `moderation_status`;
3. `scraper` на каждом тике (`pipeline/staged.py`) ингестит одобренное из `/staging`
   → `POST /internal/ingest/material` → MinIO + Celery → `document_chunks`;
4. авто-одобренные материалы **не** попадают в админ-чат (анти-спам при бэкфилле),
   staging-файл удаляется после успешного ингеста, LRU-очистка — по `TG_STAGING_MAX_MB`.

Веб-планировщик Telegram-источники не обслуживает: `repository.due_sources()` содержит
`source_type <> 'telegram'`, а `crawler.run_source()` отказывается их обходить
(регрессия закрыта тестом `tests/test_tg_scheduler_isolation.py`).

### 2.6 Индексация файлов в воркере (Фаза 4.0)

`process_document(material_id, storage_key)` — единая задача Celery (`process_pdf_file`
оставлен обёрткой для задач, уже лежавших в Redis):

1. `services/extractors.detect_kind` — расширение → магические байты → MIME;
2. извлечение текста: PDF — `PyMuPDF` (+ OCR первых 5 страниц, если текстового слоя нет),
   DOCX — `zipfile` + `ElementTree` (стандартная библиотека; `python-docx` в образе нет,
   поэтому тяжёлый образ не пересобирали), TXT/MD — utf-8 → cp1251;
3. `clean_extracted_text` — NUL/C0, NBSP, мягкий перенос, «ФизикаМеханика» → «Физика Механика»
   (PostgreSQL не принимает NUL — именно на этом падали материалы в `failed`);
4. метаданные через LLM, `split_text` (600/100) → эмбеддинги пачками по 16 → `document_chunks`
   (метаданные коммитятся сразу, чанки — пачками: прогресс виден, локов нет);
5. `status` + `error_message` в `materials`: `processing` → `ready` | `failed`.
   `.doc` (Word 97-2003) не индексируется: `ready` + честная пометка, файл скачивается.

Устойчивость: `task_acks_late=True`, `task_reject_on_worker_lost=True`,
`worker_prefetch_multiplier=1`, `task_ignore_result=True`
(`task_store_errors_even_if_ignored=False` — ключи `celery-task-meta-*` в Redis не копятся),
`worker_max_tasks_per_child=100`, `broker_transport_options={"visibility_timeout": VISIBILITY_TIMEOUT}`
(`CELERY_VISIBILITY_TIMEOUT`, дефолт `900` с). Оба воркера (`worker` на `-Q high,celery` и
`worker-bulk` на `-Q bulk`) запускаются с `--concurrency=1` (`WORKER_HIGH_CONCURRENCY=1`);
в prod-образе `backend` число воркеров `uvicorn` задаётся через `BACKEND_WORKERS=1`.
Массовую доиндексацию делаем по одному материалу:
`python -m app.seeds.reprocess_failed [--limit N]` (ставит задачу через HTTP, ждёт статус по БД,
не грузит torch в отдельный процесс).

Фаза 20 + W0-03 (`P0-01`): у задач индексации `soft_time_limit=840`, `time_limit=880`
(`INDEX_TASK_SOFT_TIME_LIMIT`/`INDEX_TASK_TIME_LIMIT`, жёстко ограничены относительно
`VISIBILITY_TIMEOUT=900`, чтобы Redis не переотдавал задачу второму воркеру). Аномальные файлы: эмбеддинги
считаются для первых `MAX_EMBED_CHUNKS=1500` чанков, остальные сохраняются с
`embedding IS NULL` (поиск по `search_tsv` работает), в `document_chunks` пишется не более
`MAX_INDEX_CHUNKS=5000` строк; файл в MinIO, `materials.content_text` и
`materials.search_tsv` сохраняются полностью. `SoftTimeLimitExceeded` не переводит материал
в `failed`: остаток чанков сохраняется без эмбеддингов, статус `ready` + пометка.

Тюнинг PostgreSQL (`docker-compose.yml`, `mem_limit: 768m`): `shared_buffers=256MB`,
`work_mem=8MB`, `maintenance_work_mem=128MB`, `effective_cache_size=512MB`,
`random_page_cost=1.1`, `jit=off`, `statement_timeout=15000`, `lock_timeout=5000`,
`idle_in_transaction_session_timeout=30000`.

## 3. Схема БД (расширение scraper)


Новые таблицы: `institutes`, `departments`, `subjects`, `teachers`, `teacher_reviews`,
`web_sources`, `crawl_runs`, `crawled_pages`, `scraped_items_queue`, `knowledge_articles`.
Изменение существующей: `material_files.file_hash VARCHAR(32) → VARCHAR(64)` (SHA-256).
Миграция: `backend/alembic/versions/3e56f369acad_scraper_knowledge_base.py`.

Фаза 2 (миграция `b7d1f4c2a9e3_materials_tree_links_and_teacher_aliases.py`):
* `materials.institute_id/subject_id/teacher_id` — nullable FK `ON DELETE SET NULL`
  (старые строки живут только с текстовыми полями);
* `teachers.aliases JSONB NOT NULL DEFAULT '[]'` — студенческие прозвища («чеча»);
* допустимые `materials.type`: `lecture|lab|test|exam|report|homework|coursework|other`
  (CHECK не вводим ради обратной совместимости — набор зафиксирован комментарием колонки).

Фаза 15 (миграция `f2b7c9d1a4e6_ugc_moderation_and_phashes.py`):
* `materials.moderation_status` (`pending|approved|rejected`, `server_default='approved'`),
  `moderation_note`, `moderated_at`, `uploader_kind`, CHECK и индекс
  `(moderation_status, created_at)`;
* `material_phashes` — 64-битный dHash (hex) для перцептивного дедупа фото;
* `upload_prefs` — институт/группа/предмет по умолчанию + `skip_prompts`
  («больше не спрашивать») для сайта и Telegram-бота.

Фазы 7A/7D-1: `study_groups`, `group_subject_teachers`, `anon_profiles`, `anon_favorites`,
`materials.track_key` (миграция `f3a7c1d9e5b2`); `study_programs` (миграция `a7c4e1f8b2d6`) —
справочник программ `sveden/education/obrazovanie_5` с уникальным ключом
`(code, name, level, form)` и ссылками на PDF (`EP_*`, `Annotations_*`, `Description_*`, `EGr_*`).

Фаза 3 (миграция `c4e7a91b2d38_telegram_sources_and_moderation.py`):
* `web_sources` — поля Telegram-источника: `chat_ref`, `tg_chat_id` (частичный unique
  `uq_sources_tg_chat`), `default_institute_id`/`default_subject_id` (FK `ON DELETE SET NULL`),
  `last_message_id` (курсор, BIGINT), `history_limit=100`, `last_sync_at`;
* `scraped_items_queue.notified_at` + частичный индекс `ix_queue_pending_notified`
  (бот отправляет карточку один раз и только для `pending`);
* новая `telegram_messages` — идемпотентность `(chat_id, message_id)` (`uq_tg_message`),
  аудит пропусков (`kind`, `status`, `reason`), `queue_item_id`, `ix_tg_messages_source`.

* **W2-01 (`P1-07`, веха `B-2.3`) — пофайловая индексация в `worker.py`:** `_resolve_file_info(material_id, storage_key)` определяет `(file_id, file_count)` из `material_files`; при переиндексации многофайлового материала под `pg_advisory_xact_lock(:material_id)` удаляются и перезаписываются чанки **строго данного `file_id`** (с записью `chunk_index` `0..` и `page_number` из маркеров `--- Страница N ---`), после чего `_refresh_multifile_material_text` агрегирует `materials.content_text` и `materials.search_tsv` по всем файлам материала (`ORDER BY file_id NULLS LAST, chunk_index, id`). Неиндексируемый файл (`.doc`/`.zip`/пустой OCR) у многофайлового материала не затирает существующие чанки и текст.

Ключевые индексы:
* `ix_teachers_surname` (btree) — точный поиск фамилии;
* `ix_teachers_normalized_pattern` (varchar_pattern_ops) — prefix LIKE без Seq Scan;
* `uq_teachers_norm_dept` / `uq_teachers_norm_nodept` — уникальность ФИО+кафедра;
* `uq_queue_sha` (partial unique по `file_sha256`) — идемпотентность очереди;
* `ix_articles_tsv` (GIN) — FTS статей;
* **дерево знаний** (Фаза 2, составные B-Tree — проверены `EXPLAIN` c `enable_seqscan = off`,
  планировщик даёт `Index Only Scan`):
  * `ix_materials_teacher_subject_type (teacher_id, subject_id, type)` — вкладки карточки
    (`GROUP BY type WHERE teacher_id = ?`) и список материалов вкладки;
  * `ix_materials_subject_teacher (subject_id, teacher_id)` — преподаватели предмета;
  * `ix_materials_institute_subject (institute_id, subject_id)` — предметы института.

**Пакет W2-01 (линейная аддитивная цепочка `a1c1e4f7b201` → `a5c5e8f1b605`, head `a5c5e8f1b605`):**
* **`a1c1e4f7b201` (`M1`, Проект `C.1`):**
  * `materials`: добавлены nullable `origin_institute_id`, `origin_department_id`, `origin_teacher_id`, `origin_group_code`, `centroid_embedding halfvec(1024)` и частичные индексы `ix_materials_origin_department_id`, `ix_materials_origin_teacher_id`; очищены невалидные `course` (`(222, 2024)`, `(1447, 301116)` → `NULL`), добавлены `CHECK`-ограничения `ck_materials_course` (`1..6`), `ck_materials_semester` (`1..12`), `ck_materials_views_nonneg`, `ck_materials_downloads_nonneg` и `ck_material_files_size_nonneg`;
  * `study_programs`: добавлены `institute_id`, `department_id`, `program_embedding halfvec(1024)`, `sync_status` (`CHECK`), `synced_at`, индексы `ix_study_programs_institute`/`ix_study_programs_department`, удалён дубль `ix_study_programs_code`;
  * `study_groups.program_id` (+ частичный индекс `ix_study_groups_program_id`), `subjects.scope_kind` (`CHECK`);
  * новые таблицы `material_applicability` (`UNIQUE NULLS NOT DISTINCT uq_mat_app_target_kind`, 5 `CHECK` включая `ck_mat_app_scope_target`, 6 частичных/рабочих индексов) и `study_program_subjects` (HNSW `ix_sps_embed_hnsw` `halfvec_cosine_ops`).
* **`a2c2e5f8b302` (`M2`, Проект `C.2`):** новые таблицы `subject_aliases` (`uq_subject_aliases_norm`, GIN trgm `ix_subject_aliases_norm_trgm`, `ix_subject_aliases_subject_id`) и `subject_redirects` (`ix_subject_redirects_canonical`).
* **`a3c3e6f9b403` (`M3`):** таблица-проекция `subject_teachers` (`ix_subject_teachers_teacher_id`) и частичный индекс `ix_materials_origin_inst_subj`.
* **`a4c4e7f0b504` (`P1-07`, `B-2.3`, `B-4.2`):** в `document_chunks` добавлены nullable `file_id FK material_files(id) ON DELETE CASCADE`, `chunk_index` (`>= 0`), `page_number` (`>= 1` или `NULL`), `section_heading`; бэкфилл 71 884 строк (2 256 материалов, батчи по 250 `material_id`, 0 `NULL`), индексы `ix_chunks_file_chunk` и `ix_chunks_material_file`.
* **`a5c5e8f1b605` (`P1-12`):** созданы 16 недостающих ведущих FK-индексов (итого **57/57 FK** схемы `public` с ведущими индексами, **0** неиндексированных); на 4 FK к `anonymous_users(token_hash)` `NO ACTION` заменён на `SET NULL` (`materials.uploader_hash`, `posts.author_hash`, `threads.author_hash`) и `CASCADE` (`votes.token_hash`).


## 4. Кэш HuggingFace — критично

Модели (`deepvk/USER-bge-m3`, `DiTy/cross-encoder-russian-msmarco`, ~2.1 ГБ) лежат в
named volume **`hf_cache`** (`mai_svalka_hf_cache` → `/root/.cache/huggingface`),
общем для `backend` и `worker`. Writable-слой контейнеров больше не используется.

**Можно:** `docker compose restart backend worker`, `docker compose up -d` (в т.ч. после
правки `.env`), правка кода в смонтированном `./backend:/app` (uvicorn `--reload`).

**Нельзя без подготовки:** `docker compose down -v` (удаляет тома), удаление
`mai_svalka_hf_cache`, `up --build backend worker` (пересборка образа, не тома, — кэш
сохраняется, но занимает время).

### Процедура переноса кэша в том (без скачивания из сети)

`docker cp` не умеет контейнер→контейнер, а пайп через PowerShell портит бинарный поток.
Поэтому перенос делается **detached `cmd`** с нативным пайпом (симлинки `snapshots/* → ../../blobs/*`
сохраняются, хост не участвует):

```powershell
# 0) проверить одинаковость наборов моделей
docker compose exec -T backend ls /root/.cache/huggingface/hub
docker compose exec -T worker  ls /root/.cache/huggingface/hub
# 1) создать том с явным именем и helper-контейнер для записи в него
docker volume create mai_svalka_hf_cache
docker run -d --name hf_cache_filler -v mai_svalka_hf_cache:/dest mai_svalka-backend:latest sleep 900
# 2) в docker-compose.yml добавить hf_cache для backend и worker (том уже наполняется ниже)
# 3) перенос: нативный пайп docker cp, запускать через cmd и отдельным процессом
#    .hf_cache_backup/migrate.bat:
#      docker cp mai_svalka-backend-1:/root/.cache/huggingface/. - | docker cp - hf_cache_filler:/dest/
# 4) сверить полноту (должно совпасть с контейнером)
docker exec hf_cache_filler sh -c "du -sb /dest; find /dest -type f | wc -l; find /dest -type l | wc -l"
# 5) только теперь пересоздать контейнеры — модели читаются из тома
docker compose up -d backend worker
# 6) в логах не должно быть Downloading/Fetching
docker compose logs backend --tail 50
# 7) убрать helper и временный бэкап
docker rm -f hf_cache_filler
Remove-Item -Recurse -Force ./.hf_cache_backup
```

Важно: **не** запускать `up -d` до наполнения тома — иначе `backend` начнёт качать модели
в пустой том раньше, чем завершится копирование. `.hf_cache_backup/` уже в `.gitignore`.
