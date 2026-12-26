# docs/02_MODULES_OVERVIEW.md — карта модулей проекта

Актуально после закрытия **Волн 0–5 (`29 / 29` пакетов)** и Треков **B.1–B.5**, Alembic head **`a6b7c8d9e011`**.

## 1. Общий stdlib-пакет (`shared/mai_common/`, `/opt/mai_common:ro`)
Чистый Python stdlib (0 ML/веб/БД-зависимостей; опционально `certifi` в `tls_ca.py`).

| Модуль | Ответственность |
|---|---|
| `censorship.py` | Ядро 4-контурной цензуры: NFKC/гомоглифы/leet/`_collapse_repeats`, `detect_jailbreak`, классификация ссылок и `SAFE_LINK_DOMAINS` |
| `privacy_core.py` | Ядро ПДн: `sanitize_text`, `sanitize_student_pii`, `sanitize_title`, `sanitize_filename`, `residual_pii`, `mask_public_contacts`, двухуровневый whitelist учёных |
| `title_quality.py` | Детектор OCR-мусора и битых заголовков (`garbage_score`, `is_garbage_or_broken_title`, `clean_broken_title`) |
| `naming_core.py` | Константы типов, `TitleTags`, `extract_legacy_title_tags`, `is_generic_title`, `normalize_course` / `normalize_semester` |
| `subject_normalizer.py` | Нормализация ключей предметов (`normalize_alias_key`), `SHORT_ACADEMIC_TERMS`, `MAI_SLANG_SEED` (24 группы), `normalize_subject_query` |
| `text_dedup.py` | Детерминированный `normalized_text_sha256`, 64-битный `text_simhash64`, `simhash_hamming` |
| `tls_ca.py` | Объединённый CA-бандл (`certifi` + Минцифры РФ), кэш `SSLContext`, `verify_value` |
| `llm_budget_core.py` | Сутки МСК, `RESERVE_CALL_LUA` / `INCR_METRICS_LUA`, `LIVE_METRICS`/`ALL_METRICS`, `fcntl.flock` JSON-fallback |

## 2. Изолированный ML-сервис (`ml_service/`) и `PgBouncer` (`deploy/pgbouncer/`)
- **`ml_service/`** (`W5-03` / `B-6.1`, Трек `A.1b` ONNX Runtime):
  - `main.py` — FastAPI (`GET /health` с `embed_backend`/`rerank_backend`, `POST /embed`, `POST /rerank`, backpressure `ML_MAX_CONCURRENT`, батчинг `ML_MAX_BATCH_SIZE`).
  - `models.py` — ленивая инициализация `EmbedderBackend`/`RerankerBackend` по env (`ML_EMBED_BACKEND`, `ML_RERANK_BACKEND`, `ML_ONNX_INTRA_THREADS`, `ML_ONNX_CACHE_DIR`, `ML_ONNX_REDUCE_RANGE`).
  - `backends.py` — чистые `Protocol`-интерфейсы `EmbedderBackend`/`RerankerBackend`, реализации `Onnx*Backend` (Rust `tokenizers.Tokenizer`, `ORT_ENABLE_ALL`, length-bucketing, `CLS`/mean pooling + L2-нормализация, `sigmoid`, 0 импортов `torch`/`transformers` в рантайме) и `Torch*Backend`.
  - `onnx_exporter.py` — одноразовый кэшируемый экспорт FP32 (`dynamo=True, external_data=True`) с сохранением нативного `max_seq_length` модели и оркестрация subprocess-шагов (`--step fp32`/`--step int8`) с `fcntl.flock` и атомарным staging.
  - `onnx_quantizer.py` — потоковая external-data INT8-квантизация `MatMul` (`DynamicQuantizeLinear + MatMulInteger`, пик `~135 MiB` вместо `~2.5 GiB`, побитовый паритет с `quantize_dynamic`, исключение post-GELU FFN down-projection для глубоких эмбеддеров `>= 18` слоёв, автодетект `avx_vnni`/`avx512_vnni` для `reduce_range`).
  - `schemas.py` — Pydantic v2 схемы запросов/ответов (вкл. `embed_backend`, `rerank_backend` в `HealthResponse`).
  - `Dockerfile` + `.dockerignore` — выделенный dev/prod-образ (`XDG_CACHE_HOME=/tmp` в `prod` для чистого `read_only: true` без ORT telemetry warning) с закреплёнными CPU-версиями `torch==2.15.0`, `sentence-transformers==6.3.0`, `onnxruntime==1.32.0`, `onnx==1.24.0`, `onnxscript==0.7.2`.
- **`deploy/pgbouncer/`** (`W5-03`, `B-6.2`):
  - `pgbouncer.ini` — `pool_mode=transaction`, `max_client_conn=200`, `default_pool_size=25`, `ignore_startup_parameters=extra_float_digits,search_path,statement_timeout`.
  - `entrypoint.sh` — генерация `/tmp/pgbouncer/userlist.txt` и `pgbouncer.ini` из env (0 паролей в Git).
  - `Dockerfile` — `alpine:latest` + `pgbouncer` + `postgresql-client` (non-root uid `10001`).

## 3. Backend (`backend/app/`)

### Ядро, пулы, наблюдаемость, ML и очереди
| Модуль | Ответственность |
|---|---|
| `main.py` | FastAPI `"MAI Student Dump API"`, `lifespan`, `ENABLE_API_DOCS`, `resolve_cors_config` (запрет `"*"` с credentials, `X-Pow-Solution`), `PowRequiredError` (`428`), `TrustedHostMiddleware`, `RequestIdMiddleware`, `/health/live`, `/health/ready` (prod redaction), `/metrics` |
| `observability.py` | `X-Request-ID` (`contextvars`), `JsonLogFormatter` (`LOG_FORMAT=json|text`), маскирование ПДн (`safe_query_meta`, `safe_filename_meta`), `init_sentry` (no-op), лёгкий Prometheus v0.0.4 реестр (7 групп метрик) |
| `config.py` | Настройки Pydantic (`extra="ignore"`): пулы БД, `DB_USE_PGBOUNCER`, `REDIS_CACHE_URL`, `ML_SERVICE_URL`, `ENABLE_API_DOCS`, `ALLOWED_HOSTS`, `LOG_FORMAT`, `METRICS_TOKEN`, `SENTRY_DSN`, лимиты (вкл. `NAT_IP_LIMIT_MULTIPLIER`, `POW_*`, `TG_VERIFIED_COOKIE_TTL_SECONDS`), Outbox, `LEGACY_BACKUP_RETENTION_DAYS`/`LEGACY_BACKUP_GC_BATCH_SIZE`, `TAKEDOWN_DHASH_MAX_DISTANCE`, HMAC/TMA, RAG v2 |
| `db.py` / `models.py` / `models_knowledge.py` | Async PG-пул (`statement_cache_size=0` для PgBouncer), ORM всех таблиц (вкл. `material_phashes.b0..b6`, `TakedownHash`, `OutboxEvent`, `MaterialApplicability`, `HALFVEC(1024)`) |
| `schemas.py` / `schemas_knowledge.py` / `schemas_structure.py` / `schemas_api.py` | Pydantic v2 схемы API (`100%` `response_model`: `100` JSON + `10` non-JSON; `HealthReadyOut`, `AlertsStatusOut`, `ApplicabilityRefreshMissingOut`, `LegacyBackupGcRequest`/`LegacyBackupGcResponse`, `TakedownHash*`/`MaterialTakedown*`, `AdminOverviewOut`/`AdminLlmBudgetOut`/`Outbox*`, `PowChallengeOut`, `VoteOut`, `MaterialOut`, `TeacherDetailOut`) |
| `redis_client.py` / `http_clients.py` / `storage.py` | Единые пулы Redis (`get_async_redis`/`get_sync_redis` → `noeviction` и `get_cache_redis`/`get_sync_cache_redis` → `allkeys-lru`), keep-alive `httpx`, потокобезопасный MinIO (`put_object` из `SpooledUpload`, `remove` / `remove_strict`) |
| `auth.py` / `deps.py` | Анонимный cookie-пользователь (HMAC по `X-Bot-Token`), `require_admin`, `require_ingest_token`, `require_bot_token` (fail-closed) |
| `ml_embed.py` / `ml_rerank.py` / `rag_prompts.py` / `ai_service.py` | Прокси к `ml-service` при непустом `ML_SERVICE_URL` (0 импортов `torch`/`sentence_transformers`), локальный fallback при пустом URL, чистые промпты, ленивый фасад `ai_service.py` |
| `llm_client.py` / `llm_budget.py` | DeepSeek (`deepseek-flash`) sync/async/stream/Vision, общий Redis circuit-breaker, атомарный Lua-бюджет + `record_live_usage` |
| `worker.py` + `worker_*.py` / `worker_relay.py` | Декомпозированный Celery-воркер (`worker.py` фасад 214 L + 8 модулей `<= 624 L`, инкрементальный пересчёт/очистка `centroid_embedding` и `material_applicability`) и трёхфазный диспетчер Outbox |

### Сервисы (`backend/app/services/`)
- **Новые в Волне 5 (`W5-03`/`W5-04`) и Треке B.5:** `ml_client.py` (keep-alive HTTP к `ml-service` с ретраями и `check_ml_health_async`), `upload_stream.py` (`SpooledUpload` на `SpooledTemporaryFile(2 MiB)` + чанковый SHA-256/MD5), `alerts_service.py` (агрегация `outbox_events`, `llm_budget_blocked`, scraper health & lock ages), **`admin_ops_service.py`** (`204 L`, сводка `/admin/overview` + read-only `llm_budget` с учётом text+vision стоп-крана вне транзакции БД, список и retry `outbox_events`).
- **Приватность, цензура и санитайзеры:** `binary_sanitizer.py` (вкл. `source_path`/авто-`tempfile` для PDF `> 10 МБ` со строгим `filetype="pdf"` в `generate_webp_previews`), `original_upgrade.py`, **`legacy_pdf_backfill.py`** (`636 L`, классификация `official`/`student` с проверкой `OFFICIAL_DOMAINS` и URL без схемы, потоковый MinIO -> `tempfile`, `BinarySanitizer`/WebP-превью, защита от гонки `UNIQUE(file_hash)`, `rollback_legacy_pdf` с проверкой PDF magic бэкапа), **`legacy_backup_gc.py`** (`472 L`, sync/async 14-дневный GC `legacy_storage_key` через `outbox_events` с защитой `shared_active_key` и `NULL`/`fresh`/`non-clean`), **`takedown_service.py`** (`650 L`, проверка `SHA-256` + `dHash` ДО MinIO, `TakedownBlockedError` → `HTTP 451`, регистрация хешей и полный takedown материала через Outbox), `public_sanitize.py`, `search_guard.py`, `forum_moderation.py`, `text_safety.py`, `teacher_verify.py`, **`tg_identity.py`** (HMAC `anon_token`/`owner_key`, подписанная cookie `tg_verified`, 0-SQL `resolve_rate_limit_identity`), `tma_auth.py`, **`pow_service.py`** (self-hosted SHA-256 PoW, `PowReplayStore` `SET NX EX` + LRU fallback, `require_pow_for_anon` → HTTP `428`), тонкие обёртки `censorship.py`, `privacy.py`, `title_quality.py`, `tls_ca.py`, `material_naming.py`, `subject_normalizer.py`.
- **Поиск, RAG и применимость:** `ai_cache.py` (`redis-cache`, кэш v6 + singleflight), `chunk_filters.py` (`halfvec`, RRF-пул `>= 40` + настраиваемое окно `AI_RERANK_CANDIDATES` `10..60`, дефолт `24`, `material_applicability`), `query_expansion.py`, `citation_guard.py`, `subject_alias_cache.py`, `material_scope.py`, **`applicability_core.py`** (`466 L`, чистые stdlib DTO/векторная математика/правила W2-05/diff) + **`applicability_service.py`** (`438 L`, sync + async фасад инкрементального расчёта `centroid_embedding`, `material_applicability`, `subject_teachers` и добора `missing`), `teacher_context.py`, `teacher_search.py`, `student_profile.py`, `like_utils.py`, `tsvector.py`.
- **Материалы, UGC, жалобы и автопилот:** `material_delivery.py`, `ai_search_service.py` (Prometheus-метрики, без сырого `q` в логах), `materials_service.py` (потоковая загрузка + `safe_filename_meta`), `outbox.py`, `extractors.py` (`pymupdf`), `image_ocr.py` (`pymupdf`), `downloads.py`, `material_types.py`, `metadata_policy.py`, `vision.py`, `ugc_pipeline.py`, `ugc_limits.py`, `ugc_validation.py`, `ugc_photos.py`, **`ugc_dedup.py`** (`dhash_bands` + 7-band SQL-поиск по `b0..b6`), `ugc_audit.py`, `upload_prefs.py`, `reports_service.py`, `discovery_autopilot.py`, `source_commands.py`, `rate_limit.py`, `throttle.py`, `discovery_view.py`, `moderation_view.py`, `tg_upload_flow.py`.

### Репозитории (`backend/app/repositories/`, 22 модуля)
**`admin_ops_repo.py`** (`228 L`), `applicability_repo.py`, `auth_repo.py`, `autocomplete_repo.py`, `bot_state_repo.py`, `directory_repo.py`, `forum_repo.py`, `ingest_repo.py`, **`legacy_backup_gc_repo.py`** (`290 L`), `materials_repo.py`, `moderation_repo.py`, `og_repo.py`, `profile_repo.py`, `reports_repo.py`, `scraper_admin_repo.py`, `search_repo.py`, `stats_repo.py`, `structure_repo.py`, **`takedown_repo.py`** (`327 L`), `teachers_repo.py`, `tree_repo.py`, `votes_repo.py`.

### Роутеры (`backend/app/routers/`, 21 тонкий HTTP-контроллер)
**`admin_ops.py`** (`96 L`), **`admin_takedowns.py`** (`185 L`), `materials.py`, `search.py`, `tree.py`, `structure.py`, `directory.py`, `teachers.py`, `threads.py`, `votes.py`, `profile.py`, `auth.py`, `ugc.py`, `moderation.py`, `reports.py` (вкл. `add_to_takedown_hashes` в `PATCH /reports/{id}`), `autocomplete.py`, `og.py`, `stats.py`, `scraper_admin.py` (вкл. `GET /scraper/alerts-status`), `ingest.py`, `bot_state.py`.

### Миграции, оценка RAG и тесты
- **Последняя миграция Alembic:** `backend/alembic/versions/a6b7c8d9e011_b4_takedown_hashes.py` (`takedown_hashes`, partial unique индексы по `sha256`/`dhash`, индекс FK `source_report_id`).
- **RAG eval:** `scripts/eval_metrics.py` + `scripts/eval_rag.py` (`ai_search_service.retrieve_rag_context`) + `tests/eval/golden_qa.jsonl`.
- **Ключевые тесты и CLI-бэкфиллы Волны 5 и Треков A.1b / A.2 / A.3 / A.4 / B.1 / B.2 / B.4 / B.5:** `seeds/backfill_b1_legacy_pdfs.py` (`555 L`, возобновляемый CLI `--dry-run`/`--apply`/`--rollback`), **`seeds/cleanup_b2_legacy_backups.py`** (`135 L`, CLI `--dry-run`/`--apply`/`--min-age-days`/`--limit`/`--no-drain`/`--json`), `test_w5_02_architecture_and_contracts.py`, `test_w5_03_scale_and_isolation.py`, `test_w5_04_observability_and_hardening.py`, `test_ml_onnx_parity.py` (`SKIP_LIVE_ML=1` для CI), `test_a2_incremental_applicability.py`, `test_a3_nat_ratelimit_and_pow.py`, **`test_fresh_db_smoke.py`** (`211 L`), **`test_b1_legacy_pdf_backfill.py`** (`644 L`), **`test_b2_legacy_backup_gc.py`** (`552 L`, live + `SKIP_LIVE_DB=1` CI, подключён в `.github/workflows/ci.yml`), **`test_b4_takedown_hashes.py`** (`630 L`, live + `SKIP_LIVE_DB=1` CI, подключён в `.github/workflows/ci.yml`), **`test_b5_admin_api.py`** (`408 L`, live + `SKIP_LIVE_DB=1` CI, подключён в `.github/workflows/ci.yml`).

## 4. Telegram-бот (`backend/app/bot.py` + `bot_routers/`)
- `bot.py` — фасад с `wait_for_backend_ready()` на `/health/live`, `close_async_http_clients`, регистрацией роутеров и `alerts_worker`.
- `bot_routers/` — `bot_core.py` (приглушённые `httpx`/`httpcore`), **`alerts_worker.py`** (периодические TG-алерты администратору с Redis cooldown дедупом), `menu_and_filters.py`, `ugc_upload.py`, `admin_panel.py`, `admin_moderation.py`, `background_workers.py`, `storage.py` (`BackendHttpStorage`), `common.py`, `tree.py`, `library.py`, `teachers.py`, `ai_search.py`, `forum.py`, `cabinet.py`.

## 5. Scraper (`scraper/scraper/`, без ML и без `fitz`)
- **Ядро:** `__main__.py`, `settings.py`, `db.py`, `models.py` (вкл. `material_phashes.b0..b6` и `takedown_hashes` для `test_schema_parity.py`), `logging_setup.py` (`LOG_FORMAT=json`), `http/health.py` (HTTP `503` на `ok: false`/`db: false`), пакет `repository/` (`materials_repo.py::save_material_phash` заполняет `b0..b6`; `maintenance_repo.py::storage_keys()` включает `raw_storage_key`, `legacy_storage_key`, `preview/{id}/p1..N.webp` и `user_reports.attachment_key`), `scheduler.py` + `scheduler_{state,discovery,jobs}.py` (`tg_sources_active: 0`, `pipeline_lock_age_sec`, `telegram_lock_age_sec`), `crawler.py`, `fetching.py`, `ratelimit.py`, `locks.py`, `ssrf.py`, `site_filter.py`, `storage.py` (`minio.Minio`), `sync_queue.py` (`redis.Redis`), `classify_index.py`.
- **Тонкие обёртки над `mai_common`, адаптеры (`adapters/`), Telegram (`tg/`), discovery/autoheal/AI** — вкл. `autoheal.py::run_legacy_backup_gc` (Трек B.2 в `run_autoheal_deep`), обработку `HTTP 451` (`takedown_blocked`) как постоянного пропуска в `pipeline/materials.py`, `pipeline/censor_gate.py`, `pipeline/staged.py`, `adapters/yandex_disk.py`, `tg/harvester_publish*.py`, `tg/backfill_originals.py` и тесты `tests/test_b2_legacy_backup_gc.py` (`172 L`), `tests/test_b4_takedown_client.py` (`169 L`); декомпозированы в `W5-02`, `<= 623 L`.

## 6. Frontend (`frontend/src/`)
React 18 + Vite 7.3.8 + react-router-dom 7.18.7 + Tailwind 3 + **`shadcn/ui` (Radix UI + CVA + `clsx` + `tailwind-merge`)** в тёмной палитре `MAI Aerospace UI` с авиационным голубым акцентом `#0EA5E9`/`#38BDF8` (`7.1:1`/`9.6:1` контраст с `#05080E`) + `lucide-react` + self-hosted `@fontsource/manrope` & `@fontsource/ibm-plex-mono` + lazy `pdfjs-dist@4.10.38` + lazy `fflate` (клиентский просмотр `.docx`/`.pptx`). `0` `: any`, `0` вызовов `console.*`, `0` Google Fonts, `0` `dangerouslySetInnerHTML`, все модули `<= 650 L`.
- `api.ts` (4 L фасад) + `api/` (12 модулей `<= 387 L`, вкл. **`ai_stream.ts`** — потоковый SSE-клиент и парсер для `GET /search/ai/stream`, интеграцию `X-Pow-Solution` в `materials.ts`/`forum.ts`/`teachers.ts`, и **`admin.ts`** `364 L` + **`types_admin.ts`** `277 L` — клиент закрытой админки поверх `sessionStorage` -> `X-Admin-Token` и скачивание карантинных файлов).
- `lib/` (`utils.ts` — `cn(...)`, `labels.ts`, `env.ts`, `usePageTitle.ts`, `telegramWebApp.ts`, **`pow.ts`** — self-hosted SHA-256 PoW, **`previewDetect.ts`** — лёгкое определение режима предпросмотра без тяжёлых импортов, **`filePreview.ts`** + **`officePreview.ts`** — декодировка UTF-8/Windows-1251, безопасный парсер `.ipynb` без сырого HTML и линейный O(N) OOXML-парсер `.docx`/`.pptx` с защитой от ZIP-bomb), `context/ProfileContext.tsx`.
- `components/ui/` (Трек **B.3**, `7` примитивов `shadcn/ui` поверх тёмных CSS-токенов): `button.tsx`, `badge.tsx`, `dialog.tsx`, `sheet.tsx`, `select.tsx` (вкл. `DarkSelect`), `tabs.tsx`, `tooltip.tsx`.
- `components/preview/` (Трек **B.3**, модульный просмотрщик не-PDF): `MaterialFilesSection.tsx` (переключатель файлов, WebP PDF, изображения, lazy-обёртка), **`DocumentPreviewLazy.tsx`** (отдельный lazy-чанк `DocumentPreviewLazy-*.js`, потоковый лимит байт + `AbortController`), `CodeTextView.tsx` (перенос строк, номера строк, копирование, бейдж `UTF-8`/`Windows-1251`), `IpynbView.tsx` (`markdown`/`code`/`outputs` без сырого HTML), `OfficeDocView.tsx` (`.docx` заголовки/параграфы/таблицы, `.pptx` слайды).
- `components/` (**`AppHeader.tsx`** — десктопная шапка с лого `SD` + дельта-крыло и мобильный `Sheet` на `390×844` без клиппинга и без ссылок на `/admin`, `PdfViewerModal`, `AiAnswer`, **`AiChatTurn`**, **`AiMissionFilters`**, `AiSearchWidget`, `HeaderSearch`, `SearchableSelect`, `UploadFilesDropzone`, `UploadTeacherField`, `MaterialCard`, `TeacherCard`, `teachers/*.tsx`, `FavoriteStar`, `ProfileChip`, `ProfileModal`, `ReportModal`, `BugReportModal`, `ShareButton`, `LegalModal`, `ErrorBoundary`, `ToastProvider`, `Skeleton`, `tree/*`, **`admin/*`** — 12 модулей `<= 347 L`).
- `pages/` (14 `React.lazy`, все `<= 650 L`, в т.ч. `LibraryPage`, `MaterialPage`, `UploadPage`, `AiAssistantPage`, скрытый **`AdminPage.tsx`** в отдельном lazy-чанке `AdminPage-*.js`).
- `tests/` (`ai_stream.test.ts` + `run_sse_tests.mjs` — `npm run test:sse`; **`pow.test.ts`** + **`run_pow_tests.mjs`** — `npm run test:pow`; **`filePreview.test.ts`** + **`run_preview_tests.mjs`** — `npm run test:preview`).

## 7. Операционные скрипты (`scripts/`)
- `backup.sh` / `restore.sh` — `umask 077`, `pg_restore --list` через bind-mount `/dump:ro` (без прогона большого дампа по `exec` stdin), потоковый `mc mirror`, `BACKUP_INCLUDE_STATE=1`, `ENV_FILE` строго с шифрованием (`age`/`openssl`), проверка `SHA256SUMS` и манифестов, **TG-алерты** при ошибке бэкапа и диске `> BACKUP_DISK_ALERT_PCT` (дефолт `85%`).
- `init_prod_env.py` — генератор `.env.prod` (`chmod 600`) со случайными секретами (`METRICS_TOKEN`, `TG_WEBAPP_DATA_SECRET` и др.).
- `soak_monitor.py` — stdlib-наблюдатель по **12** активным контейнерам (`backend`, `worker`, `worker-bulk`, `ml-service`, `bot`, `scraper`, `frontend`, `db`, `pgbouncer`, `redis`, `redis-cache`, `minio`).
- `soak_soft_reset.py` — мягкий сброс для воспроизводимого soak-тестирования.

## 8. Локальные предохранители Antigravity IDE (`.agents/`)
- `hooks.json` — регистрация `PreToolUse` (`run_command`) и `PostToolUse` (`write_file|edit_file`) для режима Turbo (stdlib Python без `bash`/`sh`).
- `hooks/guard_command.py` — блокировка удаления Docker-томов (`down -v`/`--volumes`, `volume rm/prune`, `system prune --volumes`), прямых `git commit`/`push`/`reset --hard`/`clean`, разрушительных `rm -rf`/`Remove-Item -Recurse` и чтения секретов (`.env`, `.env.prod`, `*.session*`; разрешены `.env.example` и `.env.prod.example`).
- `hooks/check_file_hygiene.py` — проверка UTF-8 без BOM, `CR=0` (LF), `ast.parse()` для `.py` и `json.loads()` для `.json`.
- `hooks/test_hooks.py` — набор автономных `unittest`-тестов обоих хуков и конфигурации `hooks.json`.
