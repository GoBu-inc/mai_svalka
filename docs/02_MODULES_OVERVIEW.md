# docs/02_MODULES_OVERVIEW.md — карта модулей проекта

Актуально после закрытия **`W5-01` + `W5-02`** (веха **`B-5.2`**).

## 1. Общий stdlib-пакет (`shared/mai_common/`, `/opt/mai_common:ro`)
Чистый Python stdlib (0 ML/веб/БД-зависимостей; опционально `certifi` в `tls_ca.py`).

| Модуль | Ответственность |
|---|---|
| `censorship.py` | Ядро 4-контурной цензуры: NFKC/гомоглифы/leet/`_collapse_repeats`, `detect_jailbreak`, классификация ссылок и `SAFE_LINK_DOMAINS` |
| `privacy_core.py` | Ядро ПДн: `sanitize_text`, `sanitize_student_pii`, `sanitize_title`, `sanitize_filename`, `residual_pii`, `mask_public_contacts`, двухуровневый whitelist учёных с приоритетом ПДн |
| `title_quality.py` | Детектор OCR-мусора и битых заголовков (`garbage_score`, `is_garbage_or_broken_title`, `clean_broken_title`, `has_broken_punctuation`) |
| `naming_core.py` | Константы типов, `TitleTags`, `extract_legacy_title_tags`, `is_generic_title`, `normalize_course` (`1..6`), `normalize_semester` (`1..12`), базовый фолбэк нейминга |
| `subject_normalizer.py` | Нормализация ключей предметов (`normalize_alias_key`), `SHORT_ACADEMIC_TERMS`, `MAI_SLANG_SEED` (24 группы), `normalize_subject_query` |
| `text_dedup.py` | Детерминированный `normalized_text_sha256`, 64-битный `text_simhash64`, `simhash_hamming` |
| `tls_ca.py` | Объединённый CA-бандл (`certifi` + Минцифры РФ), кэш `SSLContext`, `verify_value` |
| `llm_budget_core.py` | Сутки МСК, `RESERVE_CALL_LUA` / `INCR_METRICS_LUA`, `LIVE_METRICS`/`ALL_METRICS`, `fcntl.flock` + `os.replace` JSON-fallback |

## 2. Backend (`backend/app/`)

### Ядро, пулы, ML и очереди
| Модуль | Ответственность |
|---|---|
| `main.py` | FastAPI `"MAI Student Dump API"`, `lifespan` (CA + `outbox_relay_loop` + shutdown всех пулов), NUL-middleware, `/health`, `/health/ready` |
| `config.py` | Настройки Pydantic (`extra="ignore"`): пулы БД, лимиты, Outbox, HMAC/TMA, RAG v2, `enable_applicability_scope` |
| `db.py` / `models.py` / `models_knowledge.py` | Async PG-пул (`10+10`, `statement_timeout=15000ms`), ORM всех таблиц (вкл. `OutboxEvent`, `MaterialApplicability`, `StudyProgramSubject`, `SubjectAlias`, `SubjectRedirect`, `SubjectTeacher`, `HALFVEC(1024)`) |
| `schemas.py` / `schemas_knowledge.py` / `schemas_structure.py` / `schemas_api.py` | Pydantic v2 схемы API (`100%` `response_model` для 87 JSON-роутов OpenAPI; `VoteOut`, `MaterialOut.user_vote`, `TeacherDetailOut.avg_rating`, `ThreadOut.posts_count`, поля `W2-02`/`W2-03`/`W2-05`) |
| `redis_client.py` / `http_clients.py` / `storage.py` | Единые пулы Redis (`from_url` только здесь), keep-alive `httpx` и потокобезопасный MinIO (`remove` / `remove_strict`) |
| `auth.py` / `deps.py` | Анонимный cookie-пользователь (миграция legacy → HMAC по `X-Bot-Token`), `require_admin`, `require_ingest_token`, `require_bot_token` (fail-closed) |
| `ml_embed.py` / `ml_rerank.py` / `rag_prompts.py` / `ai_service.py` | Ленивый `USER-bge-m3` (`normalize_embeddings=True`, `ml-infer` executor=2), ленивый `CrossEncoder` (не импортируется воркерами), чистые промпты (XML-изоляция, цитаты `[N]`, `ask_llm_stream`), ленивый фасад `ai_service.py` |
| `llm_client.py` / `llm_budget.py` | DeepSeek (`deepseek-flash`) sync/async/stream/Vision, общий Redis circuit-breaker, атомарный Lua-бюджет + `record_live_usage` |
| `worker.py` + `worker_*.py` / `worker_relay.py` | Декомпозированный Celery-воркер (`worker.py` фасад 214 L, `worker_consts.py`, `worker_helpers.py`, `worker_moderation.py`, `worker_sanitization.py`, `worker_vision.py`, `worker_indexing_meta.py`, `worker_indexing.py`, `worker_pipeline.py` — все `<= 580 L`) и трёхфазный диспетчер Outbox |

### Сервисы (`backend/app/services/`)
- **Приватность, цензура и санитайзеры:** `binary_sanitizer.py`, `original_upgrade.py`, `public_sanitize.py`, `search_guard.py`, `forum_moderation.py`, `text_safety.py`, `teacher_verify.py`, `tg_identity.py`, `tma_auth.py`, тонкие обёртки `censorship.py`, `privacy.py`, `title_quality.py`, `tls_ca.py`, `material_naming.py`, `subject_normalizer.py`.
- **Поиск, RAG и применимость:** `ai_cache.py` (кэш v6 + singleflight), `chunk_filters.py` (`halfvec`, `LIMIT 40`, `material_applicability`), `query_expansion.py`, `citation_guard.py`, `subject_alias_cache.py`, `material_scope.py`, `teacher_context.py`, `teacher_search.py`, `student_profile.py`, `like_utils.py`, `tsvector.py`.
- **Материалы, UGC, жалобы и автопилот:** `material_delivery.py` (потоковая отдача MinIO + `drain_outbox_after_tx` + `view_dedup`), `ai_search_service.py` (RAG v2, кэш v6, singleflight, SSE), `materials_service.py`, `outbox.py`, `extractors.py` (`split_text_with_meta`, `.pptx`/`.xlsx`/`.ipynb`/`.tex`/код), `image_ocr.py`, `downloads.py`, `material_types.py`, `metadata_policy.py`, `vision.py`, `ugc_pipeline.py`, `ugc_limits.py`, `ugc_validation.py`, `ugc_photos.py`, `ugc_dedup.py`, `ugc_audit.py`, `upload_prefs.py`, `reports_service.py`, `discovery_autopilot.py`, `source_commands.py`, `rate_limit.py`, `throttle.py`, `discovery_view.py`, `moderation_view.py`, `tg_upload_flow.py`.

### Репозитории (`backend/app/repositories/`, 18 модулей, `W5-02`)
`auth_repo.py`, `autocomplete_repo.py`, `bot_state_repo.py`, `directory_repo.py`, `forum_repo.py`, `ingest_repo.py`, `materials_repo.py`, `moderation_repo.py`, `og_repo.py`, `profile_repo.py`, `reports_repo.py`, `scraper_admin_repo.py`, `search_repo.py`, `stats_repo.py`, `structure_repo.py`, `teachers_repo.py`, `tree_repo.py`, `votes_repo.py`.

### Роутеры (`backend/app/routers/`, тонкие HTTP-контроллеры)
`materials.py`, `search.py` (`/search`, `/search/ai`, `/search/ai/stream`), `tree.py`, `structure.py`, `directory.py`, `teachers.py`, `threads.py`, `votes.py`, `profile.py`, `auth.py` (`/me`, `/auth/telegram-webapp`), `ugc.py`, `moderation.py`, `reports.py`, `autocomplete.py`, `og.py`, `stats.py`, `scraper_admin.py`, `ingest.py` (`/internal/ingest/material`, `/reprocess`, `/upgrade-original`, `/discovery/auto_decide`), `bot_state.py` (`/internal/bot/state/{key}`).

### Оценка RAG и CLI-утилиты (`backend/scripts/`, `backend/app/seeds/`)
- `scripts/eval_metrics.py` + `scripts/eval_rag.py` + `tests/eval/golden_qa.jsonl` — офлайн/сквозная оценка RAG (`W3-04`).
- `seeds/`: `mai_directory.py`, `backfill_material_links.py`, `backfill_material_authors.py`, `backfill_material_titles.py`, `reprocess_failed.py`, `quarantine_w0_01_pii.py`, `repair_w1_01b_scientist_titles.py`, `backfill_w2_02b_originals.py`, `backfill_w2_03_naming_and_chunks.py`, `dedup_w2_04_subjects_and_media.py`, `backfill_w2_05_applicability.py`, `backfill_w3_01_null_embeddings.py`, `verify_w3_01_halfvec_recall.py`.

## 3. Telegram-бот (`backend/app/bot.py` + `bot_routers/`)
- `bot.py` (206 L) — фасад запуска `Dispatcher(storage=BackendHttpStorage())` и строгий порядок регистрации роутеров.
- `bot_routers/` — базовые модули (`bot_core.py`, `menu_and_filters.py`, `ugc_upload.py`, `admin_panel.py`, `admin_moderation.py`, `background_workers.py`, все `<= 573 L`), `storage.py` (`BackendHttpStorage`), `common.py` (HMAC-клиент, псевдо-IP `198.18.0.0/15`, `md_to_tg_html`, `tma_web_app_url`/`webapp_btn`), `tree.py`, `library.py` (стриминг до 45 МБ в `FSInputFile`, `/vote`), `teachers.py` (`avg_rating`, пагинация всех отзывов, `ai:t:{tid}`), `ai_search.py`, `forum.py` (категории + пагинация), `cabinet.py`.

## 4. Scraper (`scraper/scraper/`, без ML и без `fitz`)
- **Ядро:** `__main__.py` (CLI), `settings.py`, `db.py`, `models.py` (Core-контракт + `HalfVec`), пакет **`repository/`** (`__init__.py`, `base.py`, `sources_repo.py`, `materials_repo.py`, `teachers_repo.py`, `discovery_repo.py`, `schedule_repo.py`, `cleanup_repo.py`, `maintenance_repo.py`, все `<= 550 L`), **`scheduler.py` + `scheduler_{state,discovery,jobs}.py`** (все `<= 578 L`), `crawler.py`, `fetching.py`, `ratelimit.py`, `locks.py` (`pipeline.lock`, `telegram.lock`), `ssrf.py` (IP-pinning), `site_filter.py`, `storage.py` (SDK `minio.Minio`), `sync_queue.py` (SDK `redis.Redis`), `classify_index.py`, `http/health.py`.
- **Тонкие обёртки над `mai_common`:** `censorship.py`, `subject_normalizer.py`, `privacy.py` (+ legacy файловые хелперы), `pii_sanitizer.py`, `title_quality.py`, `tls_ca.py`, `material_naming.py`.
- **Адаптеры (`adapters/`):** `base.py`, `universal.py`, `mai_official.py`, `teacher_reviews.py`, **`github_mai.py` + `github_{consts,api,scoring,ingest,images,plan}.py`** (все `<= 619 L`, оригинальные бинарники + `quarantine_raw`), `yandex_disk.py`, `mai_schedule_structure.py`, `mai_schedule_session.py`, `mai_sveden.py`, `mai_ppc.py`.
- **Telegram (`tg/`):** `telethon.py` (read-only + `_rpc_lock` + reconnect), **`harvester.py` + `harvester_{types,posts,context,publish,publish_file,media,sync}.py`** (все `<= 623 L`, двухфазный `telegram.lock`), `backfill_originals.py` (`backfill-tg-originals`), `discover.py`, `collector.py`, `pipeline.py`, `types.py`, `signals.py`, `filters.py`, `limiter.py`, `albums.py`, `merge.py`, `staging.py`, `decision.py`, `cloud/{detect,stream,yandex,gdrive,github}.py`.
- **Discovery, автохил и AI:** `discovery.py`, `tg_discovery.py`, `web_discovery.py`, `retro_discover.py`, `full_sync.py`, `autoheal.py` (`PROCESSING_WATCHDOG_LIMIT=50`), `maintenance.py`, `overnight.py`, `harvest.py`, `backfill_dhash.py`, `ai/{client,budget,prompts,schemas,classifier,profiler,material_type_hint}.py`, `teachers/{normalize,resolver,stats}.py`, `pipeline/{censor_gate,materials,articles,reviews,staged}.py`, `extract/{urls,html_to_markdown,links,attachments,dates,image_utils,image_filters,image_dedup,page_grouping}.py`.

## 5. Frontend (`frontend/src/`)
React 18 + Vite 7.3.8 + react-router-dom 7.18.7 + Tailwind 3 + `lucide-react` + self-hosted `@fontsource/manrope` & `@fontsource/ibm-plex-mono` + lazy `pdfjs-dist@4.10.38`. `0` `: any`, `0` `console.*`, `0` Google Fonts.
- `api.ts` (4 L фасад `export * from "./api/index"`) + `api/` (`types.ts`, `types_knowledge.ts`, `client.ts`, `materials.ts`, `teachers.ts`, `tree.ts`, `forum.ts`, `profile.ts`, `index.ts`; все `<= 344 L`).
- `lib/` — `labels.ts` (`pluralRu`, `formatCount`, словари типов), `env.ts`, `usePageTitle.ts`, `telegramWebApp.ts` (автономный TMA-адаптер без CDN).
- `context/ProfileContext.tsx` — профиль, избранное и одноразовая синхронизация TMA cookie.
- `components/` — `PdfViewerModal` (lazy `<canvas>`), `AiAnswer` (безопасный `RichText`, кликабельные `[N]`, без провайдера LLM), `AiSearchWidget`, `HeaderSearch` (1:1 с `/library?q=`), `SearchableSelect` (серверный поиск), `MaterialCard`, `TeacherCard`, `teachers/{TeacherHero,TeacherDossierSection,TeacherMaterialsSection,TeacherReviewsSection}.tsx`, `FavoriteStar`, `ProfileChip`, `ProfileModal`, `ReportModal`, `BugReportModal`, `ShareButton`, `LegalModal`, `ErrorBoundary`, `ToastProvider`, `Skeleton`, `tree/*`.
- `pages/` (все 13 на `React.lazy`) — `HomePage`, `TreePage`, `LibraryPage`, `MaterialPage`, `TeachersPage`, `TeacherDetailPage`, `AiAssistantPage`, `UploadPage`, `ForumPage`, `CreateThreadPage`, `ThreadPage`, `ProfilePage`, `NotFoundPage`.

## 6. Операционные скрипты (`scripts/`)
- `backup.sh` / `restore.sh` — `umask 077`, потоковый `mc mirror` без пика `/tmp` в `minio`, опциональный бэкап state-томов (`BACKUP_INCLUDE_STATE=1`), `ENV_FILE` строго с шифрованием (`age`/`openssl`), сверка `SHA256SUMS` и манифеста до остановки сервисов, `--dry-run` / `--verify-only` / `--yes` / `--skip-state`.
- `init_prod_env.py` — генератор `.env.prod` (`chmod 600`) со случайными секретами и `derive_webapp_data_secret()`.
- `soak_soft_reset.py` / `soak_monitor.py` — инструменты воспроизводимого soak-тестирования.