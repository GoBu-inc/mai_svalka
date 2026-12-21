# docs/02_MODULES_OVERVIEW.md — модули проекта

## shared (`shared/mai_common`, W1-01a)
Единый чистый stdlib-пакет для `backend` и `scraper` (монтируется как `/opt/mai_common:ro`, `PYTHONPATH=/app:/opt`; ML/веб/БД-фреймворки запрещены, единственное опциональное обращение — `try: import certifi` в `tls_ca.py`).

| Модуль | Ответственность |
|---|---|
| `__init__.py` | лёгкий маркер пакета без eager-импортов и side-effects |
| `censorship.py` | единое ядро 4-контурной цензуры (`P2-14`): анти-обход NFKC/гомоглифы/leet, второй проход `_collapse_repeats` против удвоения согласных в корнях мата, расширенный `detect_jailbreak` (перефразы RU/EN при 0 FP на учёбе), анализ ссылок и `SAFE_LINK_DOMAINS` |
| `privacy_core.py` | единое ядро ПДн (`P0-10`, `P1-24`): `sanitize_text`, `sanitize_student_pii`, `sanitize_title`, `sanitize_filename`, `residual_pii`, `fix_mojibake`, `extract_institute_number`, `institute_from_department`, `mask_public_contacts` (`strict=False/True`, `OFFICIAL_DOMAINS`, `CODE_AT_TOKENS`); двухуровневый whitelist учёных (уровень 1 — однозначные эпонимы + дефисные пары/частицы; уровень 2 — короткие/омонимичные в окне ±3 токена с научным термином) с жёстким приоритетом ПДн |
| `title_quality.py` | единый stdlib-детектор OCR-мусора и оборванных заголовков (`garbage_score`, `is_garbage_title`, `is_broken_title`, `is_garbage_or_broken_title`, `clean_broken_title`, `has_broken_punctuation`; **W2-03**: снимает legacy-теги до проверок, починен `mixed_digits`) |
| `naming_core.py` | общие pure-stdlib константы и функции нейминга (`TYPE_LABELS`, `TitleTags`, `extract_legacy_title_tags`, `has_broken_punctuation`, `is_generic_title` без раннего `return False` на `[Фото]`/`[Скан]`, `is_service_description`, `is_noise_title`, `is_garbage_description`, `clean_text_lines`, `clean_description_text`, `fallback_title_core`, `fallback_description`, `parse_llm_json`; **W2-01**: `normalize_course` `1..6`, `normalize_semester` `1..12`) |
| `tls_ca.py` | сборка объединённого CA-бандла (certifi или системный store + Минцифры РФ), кеш `SSLContext`, параметризация `env_vars`/`cert_dirs`, `verify_value` |
| `llm_budget_core.py` | **W1-01a / W1-05 (`B-3.2`)**: расчёт суток МСК (`UTC+3`), ключей `llm_budget:{date}:*`, `LIVE_METRICS`/`ALL_METRICS`/`FLOAT_METRICS`, общие Redis Lua-скрипты `RESERVE_CALL_LUA` (дробный юань через `tostring`) и `INCR_METRICS_LUA`, `format_reserve_block_reason`, межпроцессная блокировка `budget_file_lock` (`threading.Lock` + `fcntl.flock`) + атомарный `os.replace` для JSON-fallback (`reserve_call_in_file`, `incr_metrics_in_file`, `reset_budget_file`) |

## backend (`backend/app`)
| Модуль | Ответственность |
|---|---|
| `main.py` | сборка FastAPI (`"MAI Student Dump API"`), `lifespan` (CA и фоновый `outbox_relay_loop()` на старте; остановка relay, `close_outbox_producer()`, затем закрытие HTTP/Redis/MinIO/ML executor/PG), `/health/ready` через общий пул Redis |
| `config.py` | настройки (env, `SettingsConfigDict(extra="ignore")`), 7 legacy-полей `gigachat_*` удалены (`W1-01b`); **W1-02**: `minio_secure`, `db_pool_*`/`db_statement_timeout_ms`, `scraper_ingest_token=""`; **W1-04**: `outbox_*`; **W1-05**: `anon_token_hmac_secret`, `allow_bot_token_fallback=False`, `vote_rate_*`; **W2-05**: `enable_applicability_scope=True`; **W3-02**: `ai_llm_keyword_fallback=False`, `ai_rag_top_chunks=6`, `ai_rag_max_context_chars=6000`, `ai_rag_max_chunks_per_material=3`; **W4-05**: `tg_webapp_data_secret=""`, `tg_webapp_max_age_seconds=86400`, `enable_tma=True` |
| `db.py` / `models.py` | async SQLAlchemy с явным пулом (`10+10`, timeout `10s`, recycle `1800s`, `statement_timeout=15000ms`), ядро моделей (`materials` с `origin_*`/`centroid_embedding halfvec(1024)`/`CHECK`, `forum`, `chunks` с `file_id`/`chunk_index`/`page_number`/`section_heading` + отражение `uq_document_chunks_material_content_md5`, `OutboxEvent`, `ondelete` на `anonymous_users`, реэкспорт новых моделей `W2-01`) |
| `redis_client.py` | **новый (W1-02 / P1-05, B-1.1)**: единственная точка `from_url(` в `backend/app/`; loop-aware async-клиенты (`get_async_redis`, `AsyncRedisProxy`, `close_async_redis`) и sync-пул (`get_sync_redis`, `close_sync_redis`) с таймаутами `1.5s/2.0s` и `health_check_interval=30` |
| `http_clients.py` | **новый (W1-02 / P1-05, P2-06, B-1.1)**: пул keep-alive клиентов `httpx` (loop-aware async + sync, `use_*_http_client` с сохранением совместимости для тестовых моков, `close_*_http_clients`) |
| `models_knowledge.py` | ORM новых таблиц (справочники, досье, парсер, статьи; **W2-01**: `MaterialApplicability`, `StudyProgramSubject`, `SubjectAlias`, `SubjectRedirect`, `SubjectTeacher`, расширенные `StudyProgram`/`StudyGroup`/`Subject`, FK-индексы) |
| `ml_embed.py` | **W1-02 / W3-02**: потокобезопасная ленивая загрузка `deepvk/USER-bge-m3` (~568M, dim `1024`, `normalize_embeddings=True`) + выделенный `ThreadPoolExecutor(max_workers=2)` `ml-infer` (`run_ml_inference`, `shutdown_ml_executor`) |
| `ml_rerank.py` | **новый (W1-02 / P1-09, B-0.6)**: потокобезопасная ленивая загрузка `DiTy/cross-encoder-russian-msmarco` (`max_length=512`); НЕ импортируется воркерами Celery |
| `rag_prompts.py` | **W1-02 / W1-03 / W3-02 (`B-0.6`, `B-4.5`)**: чистый модуль промптов (0 ML-импортов); статический `ASK_LLM_SYSTEM_PROMPT` с правилом inline-цитат `[N]`/`[N, стр. K]`, изоляция `<teacher_dossier_context>`/`<student_profile>`/`<library_context>`/`<student_question>`/`<untrusted_query>`/`<untrusted_document>`, общий `_build_ask_messages`, `ask_llm_stream`, `KEYWORDS_MAX_TOKENS=64` + `reasoning_effort="none"` |
| `ai_service.py` | **W1-02 / W3-02**: обратно совместимый ленивый фасад (0 импортов `torch`/`sentence_transformers`), делегаты в `rag_prompts`/`ml_embed` (вкл. `ask_llm_stream`), PEP 562 `__getattr__` для `embed_model`/`reranker_model` |
| `llm_client.py` | единый клиент DeepSeek (`deepseek-flash`, без GigaChat); **W1-02**: `http_clients.use_*_http_client`, `max_tokens`; **W1-03**: `reasoning_effort`; **W1-05 (`B-3.2`)**: общий Redis circuit-breaker (`llm_cb:{name}:until`), `deepseek_vision_sync()`, `record_live_usage()`; **W3-02 (`B-4.5`)**: потоковые `deepseek_chat_stream()` / `chat_stream()` (`stream=True`, `include_usage=True`) |
| `worker.py` | Celery: `process_document` / `process_pdf_file` (PDF/DOCX/TXT-MD/**фото** → чанки + эмбеддинги, постраничный OCR сканов); **W1-02**: без `ml_rerank` / `CrossEncoder`, sync PG-пул `pool_size=2, max_overflow=2, statement_timeout=30000`; **W1-03**: `bump_ai_cache_epoch_sync()`; **W1-04**: `delete_minio_object` в `outbox_events` при reject, Redis-лок `lock:index_material:{id}` (Lua) + `pg_advisory_xact_lock`, bound-ретраи `max_retries=3`, батчевый `executemany`; **W2-01 (`P1-07`)**: `_resolve_file_info`, пофайловое удаление/вставка по `(material_id, file_id)` с `chunk_index` и `page_number`, агрегация `content_text`/`search_tsv` по всем файлам (`_refresh_multifile_material_text`), защита от затирания неиндексируемым файлом, `normalize_course` для `ai_course`; **W2-03 (`P1-15`, `P1-16`, `P3-03`)**: `should_apply_vision_title` (раздельная иерархия `:vision_priority` и `:vision_title_allowed`), `classify_indexing_notice_code`, `_build_vision_meta_payload`, удаление `[Vision: ...]` из `error_message`, `needs_review=True` без `_index_text`, атомарный `chunk_count`, запись `source_kind`/`page_count`/`vision_summary`/`vision_meta` |
| `services/public_sanitize.py` | санитизация публичных API/OG/`error_message` (**W2-03**: `INDEXING_NOTICE_MESSAGES`, `format_indexing_notice`, `resolve_public_material_error`, `sanitize_vision_summary` с зачисткой `[скрыто]`/незакрытых скобок, дедупликация в `sanitize_teacher_list` по `lower + strip + collapse spaces + ё→е`) |
| `seeds/backfill_w2_03_naming_and_chunks.py` | **новый (W2-03)**: идемпотентный CLI-бэкфилл (`--dry-run`/`--apply`/`--rollback`, `--stage all|vision-split|anomalies|titles|chunks|reembed-sample`, `0` вызовов DeepSeek) |
| `worker_relay.py` | **новый (W1-04 / B-2.1)**: трёхфазный диспетчер Transactional Outbox (`FOR UPDATE SKIP LOCKED` → fail-fast Celery `connection_for_write` / `storage.remove_strict` → `done`/backoff/`dead` DLQ), `outbox_relay_loop()`, `notify_outbox()`, `drain_outbox_*_best_effort()`, `cleanup_done_outbox()`, CLI `python -m app.worker_relay [--once]` |
| `storage.py` | **W1-02 / W1-04**: MinIO с `threading.Lock()`, `MINIO_SECURE`, `urllib3.PoolManager(maxsize=32, 3s/30s, retries=2)`, `close()`, безопасный `remove()` и строгий `remove_strict()` для Outbox-relay |
| `auth.py` / `deps.py` | анонимный cookie-пользователь (**W1-05**: `pg_insert(...).on_conflict_do_nothing` с явными `reputation=0, is_banned=False`, проверка `is_banned` до миграции, прозрачный перенос `anon_profiles`/`anon_favorites` со старого sha256 на HMAC строго при валидном `X-Bot-Token` + `X-TG-User-Id`); `require_bot_token` (**W1-05**: fail-closed `503` при пустом `BOT_INGEST_TOKEN` или совпадении с `SCRAPER_INGEST_TOKEN` при `allow_bot_token_fallback=False`, `403` на неверный токен), `X-Ingest-Token`, `X-Admin-Token` |
| `services/tg_identity.py` | **новый (W1-05 / P1-26)**: чистый stdlib-модуль без импорта `app.config` на уровне модуля и без `aiogram`/`torch` (`resolve_bot_ingest_token`, `is_valid_bot_token`, `resolve_hmac_secret`, `tg_anon_token`, `tg_owner_key`, `legacy_tg_anon_token`, `legacy_tg_owner_key`, `hash_token`) |
| `services/rate_limit.py` / `services/throttle.py` | **W1-05 (`B-3.1`, `P1-36`, `P2-17`, `P3-04`)**: атомарный `_RATE_LIMIT_LUA` в `RateLimiter` и `MinuteRateLimiter` (отказ не сжигает лимит), `OrderedDict` LRU/TTL-вытеснение (`max_entries=10_000`) в `rate_limit.py` и `ChatThrottle`, `vote_rate_limiter`, фикс `client_ip()` при всех trusted XFF-хопах (`return peer`, с сохранением `198.18.*`) |
| `services/ai_cache.py` | **новый (W1-03 / B-4.4, P2-16)**: кэш `/search/ai` `v6` (`normalize_query_for_cache`, `query_cache_hash`, `build_ai_cache_key`), `get_content_versions` (`ai_cache:v6:epoch` + `ai_cache:v6:db_versions` TTL `120` с за 1 `MGET`), `bump_ai_cache_epoch`/`_sync`, кэш профиля `ai_cache:v6:prof:{token_hash[:24]}` (TTL `300` с; 0 SQL/Redis без cookie) и `invalidate_student_profile_cache`, loop-aware `run_singleflight` + межпроцессный замок `ai_cache:v6:lock:*` (`NX EX 65`, Lua-освобождение) |
| `services/outbox.py` | **новый (W1-04 / B-2.1)**: лёгкий сервис постановки событий `index_material` и `delete_minio_object` внутри транзакции БД (async и sync), детерминированный `dedup_key <= 160` символов, компенсирующее `stage_orphan_deletions_best_effort` |
| `services/materials_service.py` | единая точка создания материала (MinIO до транзакции → `Material`+`MaterialFile`+`MaterialPhash`+`OutboxEvent` в одной транзакции → best-effort drain); **W1-04**: HTTP `503` при сбое MinIO и `saved==0` без дублей, компенсация сирот через outbox; **W1-03**: `find_duplicate_file_with_status`, `bump_ai_cache_epoch()`; **W2-01**: нормализация `course`/`semester` через `normalize_course`/`normalize_semester` |
| `services/teacher_context.py` | O(1)-индекс фамилий и прозвищ (`teachers.aliases` + падежи), досье в промпт, статьи; **W3-04**: `SURNAME_SUFFIXES` сужены до чистых падежных флексий (1 проход — устранены коллизии `Сметанин`/`сметаной`, `Биткина`/`биткоина`, `Сеченых`/`сечение`), `get_articles_for` отсекает `QUERY_STOP_WORDS` |
| `services/material_types.py` | справочник `materials.type` (включая `homework`/`coursework`) + русские ярлыки вкладок |
| `services/binary_sanitizer.py` | **новый (W2-02a / Проект B2, без torch)**: необратимая ПДн-редакция текстовых/скан PDF (`pymupdf` + `pdftotext` + `pytesseract`), изображений (JPEG/PNG/WebP + очистка EXIF/XMP), OOXML (`.docx`/`.xlsx`/`.pptx` со склейкой run'ов и сохранением `<m:oMath>`, защита Zip Bomb/XXE), `.ipynb`/кода/`.tex`/`.md`/`.txt`; fail-closed для `encrypted`/OLE2/макросов/архивов/`residual_pii`; `generate_webp_previews` |
| `services/extractors.py` | **без torch (расширен в W2-02a, W3-02)**: определение формата, извлечение текста PDF/DOCX/PPTX/XLSX/IPYNB/TEX/кода/TXT-MD, санитайзер NUL/C0; **W3-02 (`B-4.2`)**: `ChunkPiece`, `split_text_with_meta` (реальный `overlap` между абзацами, защита fenced-кода и `$$...$$`, `page_number`/`section_heading`), `build_chunk_header`/`strip_chunk_header` |
| `services/image_ocr.py` | **Фаза 13 (без torch)**: OCR фото и PDF-сканов постранично (`tesseract rus+eng`), разделители `--- Страница N ---`, пустой лист не роняет воркер |
| `services/downloads.py` | **чистый (расширен в W2-02a)**: `build_public_download_filename` (скрытие сырого `filename` для `anonymous-source`, защита от `CON`/`..`/`\r\n`, лимит 100 симв.) + `Content-Disposition` по RFC 6266 (`filename*` + ASCII-фолбэк для кириллицы) |
| `services/chunk_filters.py` | чистый stdlib/SQL-модуль (без `torch`/`ai_service`/`ml_embed`/`ml_rerank`/`aiogram`): явные фильтры контекста `/search/ai`, `SearchFilters`, лестница фолбэка, SQL с CTE `scope`; **W3-01 (`B-4.3`)**: `halfvec(1024)`; **W3-02 (`B-4.1`, `C.3 §1`)**: окно `LIMIT 40`, возврат `chunk_id`/`page_number`/`section_heading`, `material_applicability` в `_SCOPE_CTE` (legacy fallback при `enable_applicability_scope=False`) |
| `services/query_expansion.py` | **новый (W3-02 / B-4.1, чистый stdlib)**: детерминированное расширение запросов (`ExpandedQuery`, `expand_search_query`, `SHORT_ACADEMIC_TERMS`, `EXACT_STUDENT_ABBREVIATIONS`, `PREFIX_STUDENT_ABBREVIATIONS`, `QUERY_STOP_WORDS` из W3-04) поверх `subject_normalizer` (`0` вызовов LLM) |
| `services/citation_guard.py` | **новый (W3-02 / B-4.5, чистый stdlib)**: `validate_citations` — проверка и чистка inline-цитат `[N]`/`[N, стр. K]` против `1..max_source_index` без повреждения `[***]`, `[скрыто]`, markdown-ссылок и `[a, b]` |
| `services/material_naming.py` | **7D-1 / W1-01a**: тонкая надстройка над `mai_common.naming_core` (поведение `[Фото]`/`[Скан]` не менялось) — 3-ступенчатый авто-нейминг с DeepSeek и двойным `privacy.py` |
| `llm_budget.py` | **Фаза 19 / W1-01a / W1-02 / W1-05 (`B-3.2`)**: общий sync-пул Redis (`redis_client.get_sync_redis`) поверх `mai_common.llm_budget_core`; атомарные Lua `RESERVE_CALL_LUA` / `INCR_METRICS_LUA` за 1 RTT, `record_live_usage()` (`live_*`), `ALL_METRICS` в `snapshot`/`reset_state_for_tests`, `WARNING` при переходе на `flock` JSON-fallback |
| `services/vision.py` | **Фаза 19 / W1-02 (`P1-22`) / W2-02a (`P2-08`, `B-2.4`)**: DeepSeek Vision — двойной триггер, сжатие 1280 px JPEG q75, защита `VISION_SYSTEM`, fail-closed `parse_vision_json`, классификация сбоев `VisionCallResult` + `describe_pages_detailed` (`quota_exhausted`/`transient`/`disabled`/`bad_json`/`no_images`) + `VisionTransientError` (обратно совместимая обёртка `describe_pages`) |
| `services/ugc_audit.py` | **Пакет F1 / W1-02 (`P1-22`)**: авто-аудит UGC — изоляция `<untrusted_ugc>...</untrusted_ugc>` с вырезкой одноимённых тегов, анти-инъекционное правило в `_AUDIT_SYSTEM`, fail-closed проверка `educational is True` |
| `services/censorship.py` | **W1-01a**: тонкая обёртка (SHA-256 идентична `scraper/scraper/censorship.py`) с реэкспортом из `mai_common.censorship` и fallback на `<repo_root>/shared` |
| `services/title_quality.py` | **W1-01a**: тонкая обёртка с реэкспортом из `mai_common.title_quality` |
| `services/tls_ca.py` | **W1-01a**: тонкая обёртка с реэкспортом из `mai_common.tls_ca` (`ENV_OVERRIDE="RUSSIAN_CA_BUNDLE"`) |
| `services/privacy.py` | **W1-01a/b**: тонкая обёртка с реэкспортом из `mai_common.privacy_core` (incl. `OFFICIAL_DOMAINS`, `mask_public_contacts`) |
| `services/public_sanitize.py` | **новый (W1-01b / P2-15)**: лёгкий stdlib-слой санитизации публичных полей/ссылок преподавателей, отзывов (`mask_passports`, сохранение `"bot:review"` и фамилий учёных/преподавателя), `og.py` (до `html.escape`) и `MaterialOut.error_message` |
| `services/forum_moderation.py` | **Пакет F1 / W0-02a / W1-01a (`P2-14`)**: авто-модерация форума; заголовок и текст поста оборачиваются в `<untrusted_post>...</untrusted_post>` (с вырезанием встроенных тегов) с явной инструкцией в `_AI_SYSTEM` игнорировать команды внутри поста |
| `services/search_guard.py` | **Фаза 25 / W1-03 (`P2-16`)**: чистый stdlib — `guard_ai_query`, `sanitize_ai_answer`, `guard_bot_query`, **`guard_search_query`** (`SEARCH_REFUSAL_MESSAGE` для read-роутеров `/search`, `/materials`, `/autocomplete`, `/teachers`, `/directory/teachers` — `200 OK` пусто при 0 SQL) |
| `seeds/censor_teacher_reviews.py` | **новый (Фаза 25)**: идемпотентная цензура `teacher_reviews` (`--dry-run`/`--apply`): hard_block → `rejected`, мат → `[***]`, цитаты «…» не скрывают отзыв |
| `seeds/cleanup_material_tree.py` | **новый (Фаза 25)**: детерминированная дочистка дерева approved-материалов (discipline ← subject, subject_id ← справочник, institute_id ← subject/teacher, пересчёт `search_tsv`; `--dry-run`/`--apply`) |
| `seeds/backfill_material_titles.py` | **новый (7D-1)**: `--dry-run`/`--apply` переименование «Учебный материал N» и описание/очистка служебных описаний |
| `services/original_upgrade.py` | **новый (`W2-02b`, без `torch`)**: атомарный fail-safe апгрейд `.md` → очищенный оригинал (`expected_sha256`, `BinarySanitizer`, проверка текстового слоя/PII, дубли по `file_hash`+`original_sha256`, `legacy_storage_key`, `smart_reindex`, `strip_false_format_suffix`) и `rollback_upgraded_file` |
| `seeds/backfill_w2_02b_originals.py` | **новый (`W2-02b`, без `torch`)**: возобновляемый CLI бэкфилла (`--dry-run`/`--apply`, `--stage all|canary|false-pdf|courseworks|labs|github-rest|text-norm|audit-binaries`, `--reindex-mode`, `--checkpoint`, `--rollback`, `--report`; SSRF-pinning для `raw.githubusercontent.com`) |
| `seeds/repair_w1_01b_scientist_titles.py` | **новый (W1-01b / P1-24)**: идемпотентный детерминированный ремонт испорченных старым санитайзером заголовков (`--dry-run`/`--apply`/`--rollback`, 0 вызовов DeepSeek, пересчёт `search_tsv` с `content_text` и `teacher`) |
| `seeds/backfill_w3_01_null_embeddings.py` | **новый (W3-01)**: возобновляемый CLI-бэкфилл `NULL`-эмбеддингов `document_chunks` на `USER-bge-m3` (`--min-id`/`--max-id`/`--no-centroids`, пересчёт `centroid_embedding`, `0` вызовов DeepSeek) |
| `seeds/verify_w3_01_halfvec_recall.py` | **новый (W3-01)**: гейт `recall@20 >= 0.98` для `ix_chunks_embedding_hv` (`halfvec(1024)`, `hnsw.ef_search = 100`) против точного `float32` brute-force (`Seq Scan`, стратифицированные 25 проб) |
| `routers/materials.py` | каталог `GET /materials` (фильтры + пагинация; **W1-03**: `guard_search_query` → 200 пусто при 0 SQL; **W2-04**: синонимы `subject_aliases`; **W2-05**: `scope_mode`/`group_id`/`include_all_institutes` через `material_scope.py`; **W3-01**: `UNION`-кандидаты вместо `OR` под GIN/trgm; **W3-03**: `sort=relevance\|created_at\|score\|downloads`, буст предмета/заголовка и `scope_subq` бонус, 1:1 с `HeaderSearch`), карточка (`MaterialOut.error_message` через `public_sanitize`, **W3-03**: `MaterialOut.user_vote` без создания `anonymous_users`), скачивание (RFC 6266 + счётчик); **W1-03 (`B-4.4`)**: `views`/`downloads` инкрементируются сырым SQL без изменения `updated_at`, `PATCH`/`reprocess` вызывают `bump_ai_cache_epoch()` |
| `routers/search.py` | **`GET /search`** (`guard_search_query`, **W3-02**: `and_(*filter_conditions)` вместо `or_`), **`GET /search/ai`** (**W1-03**: кэш `v6` + `run_singleflight`; **W3-02**: `expand_search_query` = 1 LLM-вызов вместо 2, умная лестница фолбэков с `scored_cache`, `top-6` в бюджете 6000 симв., жёсткий Confidence Gate `no_confident_context`, `strip_chunk_header`, `citation_guard`; **W3-04**: `reranked_rows`/`best_rerank_score` в `_RagPreparedContext` и CrossEncoder-гейт для `knowledge_articles` до Confidence Gate), **`GET /search/ai/stream`** (**новый, W3-02**: SSE `meta` → `delta` → `done`/`error`, БД закрыта до старта стрима) |
| `routers/directory.py` | `/directory/institutes|departments|subjects` (**W4-01/W4-02**: `X-Total-Count`, `ё→е`, JSONB `aliases`, экранирование `ILIKE`, `include_id`, дефолт `limit=100`), `/directory/teachers` (**W1-03**: `guard_search_query` → 200 пусто при 0 SQL) |
| `routers/structure.py` | `/structure/groups` (**W4-02**: лимит поднят `le=200 → le=500` для крупных институтов) |
| `routers/teachers.py` | `/teachers` (**W1-03**: `guard_search_query` → 200 пусто при 0 SQL; **W3-03**: `sort=relevance\|name\|reviews\|rating`, приоритет фамилии `match_tier` при `relevance`, средний рейтинг строго по `approved`), `/teachers/{id}` (`reviews_count` по публичным отзывам; **W4-04**: `avg_rating`, SQL-агрегат по всем `approved`-отзывам, пагинация `reviews_limit`/`reviews_offset`), `PATCH /teachers/{id}` (`bump_ai_cache_epoch()`), `POST /teachers/{id}/reviews` (цензура → 422, `mask_contacts`, **W1-03 (`P3-05`)**: пересчёт `reviews_count` строго по `approved` + `bump_ai_cache_epoch()`) |
| `routers/tree.py` | `/tree/institutes`, `/tree/institutes/{id}/subjects` (**W3-03**: `sort=name\|materials`), `/tree/subjects/{id}/teachers`, `/tree/teachers/{id}/card` (санитизация через `public_sanitize`, `W1-01b`), `/tree/teachers/{id}/materials` (**W3-03**: `sort=created_at\|score\|downloads`, поле `downloads`) |
| `routers/og.py` | OpenGraph HTML-превью (`/og/default`, `/og/m/{id}`, `/og/teachers/{id}`, `/og/forum/{id}`); динамический текст проходит `sanitize_og_text` до `html.escape` (`W1-01b`); **W1-03 (`P3-05`)**: `/og/teachers/{id}` считает `count` и `avg` отзывов строго по `moderation_status='approved'` |
| `routers/profile.py` | **W1-03 (`P3-05`, `B-4.4`)**: `GET/PUT /me/profile` фильтрует `favorites` через `EXISTS` (материалы — строго `moderation_status='approved'`); `PUT/DELETE /me/profile` вызывают `invalidate_student_profile_cache` |
| `routers/reports.py` / `services/reports_service.py` | **W1-03 (`P2-16`)**: `validate_report_description` (`422` до БД/MinIO на мат/спам-ссылки/недоверенные внешние домены/`detect_jailbreak`), `sanitize_page_url` (управление, опасные схемы, `censor_mask(mask_contacts(...))`), `sanitize_description` (`censor_mask(sanitize_student_pii(...))`), `sanitize_client_meta`; `_triage_duplicate` изолирует `approved`; `bump_ai_cache_epoch()` при изменениях материала |
| `routers/scraper_admin.py` | `/scraper/sources`, `/scraper/runs`, `/scraper/moderation` (+`resolve`/`notified`), `/scraper/health`; **Фаза 18** — `/scraper/sources/add-tg|add-github|add-site`; **Пакет D** — `GET/POST /scraper/discovered`, `POST /scraper/discovered/{id}/approve|reject`, `GET /scraper/discovered/summary` (все под `require_admin`) |
| `services/tsvector.py` | **Фаза 18**: `trim_for_tsvector`/`search_tsv_source` — безопасная обрезка текста до 500 КБ UTF-8 для `to_tsvector` |
| `services/source_commands.py` | **Фаза 18**: парсинг `/add_tg`/`/add_github`/`/add_site`, запись конфигов scraper, постановка `sync_single_source` в Redis; **Пакет D** — `approve_discovered_source` (регистрация кандидата из `discovered_sources`, SSRF-проверка сайтов/облачных папок) |
| `services/discovery_view.py` | **Пакет D (чистый stdlib)**: карточка `/discover` (`card_text`), клавиатура approve/reject/skip (`keyboard_rows`), разбор `disc:<action>:<id>`, тексты результата и дайджеста |
| `services/moderation_view.py` | **Фаза 3 / W1-02 (`P3-02`)**: чистый stdlib-модуль без `aiogram`/`torch`/`SQLAlchemy` — карточка и клавиатуры модерации Telegram |
| `routers/ingest.py` | `POST /internal/ingest/material`, `POST /internal/materials/{mid}/reprocess`, `POST /internal/discovery/auto_decide`, **`POST /internal/materials/{mid}/upgrade-original` (`W2-02b`, `smart_reindex`, без блокировки event loop)** (только docker-сеть, `X-Ingest-Token`) |
| `routers/ugc.py` | **Фаза 15**: `POST /ugc/materials` (cookie) и `POST /internal/ugc/materials` (`X-Bot-Token`), оба через `services/ugc_pipeline.py` |
| `routers/moderation.py` | **Фаза 15**: очередь карантина UGC (`/moderation/queue`, `/count`) + `approve`/`reject` (отказ удаляет объект MinIO и связанные строки) |
| `routers/autocomplete.py` | **Фаза 15**: `GET /autocomplete` (институты/предметы/преподаватели/группы), `/me/upload-prefs` (+ внутренние для бота) |
| `services/ugc_pipeline.py` | **Фаза 15 / W1-03 (`P2-16`)**: единый UGC-пайплайн (5 слоёв); `approved`-дубль → `200 status="duplicate"` + `/m/{id}`, скрытый `pending`-дубль → `409 duplicate_pending` без утечки ID |
| `services/ugc_limits.py` | **Фаза 15 / W1-05 (`B-3.1`)**: скользящее окно 5/10 мин и 20/сутки через атомарный Redis Lua-скрипт `_SLIDING_WINDOW_LUA` (ZSET) + ограниченный in-memory `OrderedDict` fallback (`max_entries=10_000`) |
| `services/ugc_validation.py` | **Фаза 15**: magic bytes, лимиты, ZIP/image-бомбы, min сторона, `safe_filename` |
| `services/ugc_photos.py` | **Фаза 15**: фото → детерминированный PDF (Pillow), очистка EXIF, маркеры `[Фото, N стр.]` |
| `services/ugc_dedup.py` | **Фаза 15 / W1-03 (`P2-16`)**: dHash (JOIN `materials WHERE moderation_status='approved'`) + антимусор |
| `services/upload_prefs.py` | **Фаза 15 / W1-05 (`P1-26`)**: «больше не спрашивать» (HMAC `owner_key_tg`, прозрачная миграция legacy-записей в `get_prefs_tg`/`save_prefs_tg`/`delete_prefs_tg`, upsert) |
| `services/tg_upload_flow.py` | **Фаза 15 / W1-03**: чистые тексты/логика бота (префикс `409: "⏳ "`) |
| `seeds/mai_directory.py` | идемпотентный сид институтов/кафедр/предметов |
| `seeds/backfill_material_links.py` | **новый**: идемпотентный backfill `materials.{institute_id,subject_id,teacher_id}` по текстовым полям |
| `seeds/backfill_material_authors.py` | **новый**: разбор многоавторных подписей («Петербург А.И., Тычинский Ю.Д.») и привязка к существующим `teachers` (dry-run по умолчанию, `--apply`, `--create-missing`) |
| `seeds/reprocess_failed.py` | **новый**: последовательная доиндексация `failed`-материалов одной командой (HTTP + ожидание статуса по БД, без torch) |

| `scripts/eval_metrics.py` | **новый (W3-04 / B-4.6, чистый stdlib без `torch`/БД/FastAPI)**: загрузка и валидация `tests/eval/golden_qa.jsonl`, формулы `Recall@20`, `MRR`, `Rerank Precision`, `Abstention Accuracy`, `Guard Accuracy`, `Faithfulness` (heuristic/hybrid со штрафом за `invalid_citations`), `percentile`, `check_thresholds`, Markdown-отчёт |
| `scripts/eval_rag.py` | **новый (W3-04 / B-4.6)**: CLI офлайн/сквозной оценки рабочего RAG-пайплайна (`--mode retrieval\|full`, `--faithfulness-judge heuristic\|llm\|hybrid`, `--max-llm-calls`, `--max-yuan`, `--check-thresholds`, `--out-json`); read-only к PostgreSQL/MinIO, не пишет в Redis `ai_answer:v6:*`/`rl:*` |
| `tests/eval/golden_qa.jsonl` | **новый (W3-04 / B-4.6)**: 50 эталонных вопросов МАИ по 6 категориям (`theory_formulas` 15, `slang_synonyms` 7, `teachers_nicknames` 8, `scoped_filters` 7 вкл. И3/И8/И11/И14, `out_of_domain` 8, `prompt_injection_guard` 5); все ID проверены на живой БД (`approved`, `chunk_count > 0`, досье) |

| `routers/bot_state.py` | **новый (W4-04)**: `GET/PUT/DELETE /internal/bot/state/{key}` (`Depends(require_bot_token)`, строгий regex ключа `^[a-zA-Z0-9:_-]{1,160}$`, Redis `bot_state:{key}`, TTL `1..2592000`, лимит JSON `64 КБ`) |
| `services/tma_auth.py` | **новый (W4-05)**: `TmaUser`, `TmaAuthError`, `derive_webapp_secret_bytes`/`hex`, `resolve_webapp_secret_bytes` (приоритет `TG_WEBAPP_DATA_SECRET`, dev-фолбэк `TELEGRAM_BOT_TOKEN`, fail-closed `None`), `verify_telegram_init_data` (HMAC-SHA256 + проверка `auth_date` и `user.id`) |
| `routers/threads.py`, `votes.py` (`schemas.py`), `auth.py` | форум (**W4-03**: `posts_count` и `last_post_at` одним SQL-агрегатом по `approved`-постам), голосования (**W1-05 / `P2-11`**, **W3-03 / `P1-18`**: `VoteIn.value: Literal[-1, 0, 1]`, `VoteOut{material_id, score, user_vote}`, `vote_rate_limiter` до записи, `SELECT ... FOR UPDATE`, `ON CONFLICT DO UPDATE`/`DELETE`, прямой SQL `UPDATE materials SET score = ... RETURNING score` без касания `updated_at`), аутентификация (`GET /me`, **W4-05**: `tma_router` `POST /auth/telegram-webapp` — `HttpOnly` cookie `anon_token = tg_anon_token(user.id)`, проверка `is_banned`, `_migrate_legacy_tg_identity`) |

## scraper (`scraper/scraper`)
| Модуль | Ответственность |
|---|---|
| `__main__.py` | CLI: `scheduler`, `run`, `seed`, `profile`, `reprofile`, `selftest`, `tg login|sync|listen|probe`, `sync-mai-staff`, `sync-sveden-employees`, `sync-sveden-programs`, `queue-pending` (Фаза 10), `autonomous_maintenance` (Фаза 14), `sync-tg-mai`, `full-sync`, `tg-probe-chat` (Фаза 17); **Пакет D** — `discover [--dry-run]` (GitHub Search + репо автора → `discovered_sources`), `crawl-preview --url ...` (dry-run краулера: sitemap/BFS, SSRF, URL-фильтр) |
| `settings.py` | env → frozen dataclass, нормализация `DATABASE_URL` в psycopg2; 7 legacy-полей `gigachat_*` и `_gigachat_model()` удалены (`W1-01b`); **W1-05**: `allow_insecure_tls` (`SCRAPER_ALLOW_INSECURE_TLS=False`) |
| `db.py` | sync engine (`pool_size=3, max_overflow=2, pool_recycle=1800, statement_timeout=30000` для PostgreSQL), короткие сессии |
| `models.py` | Core-описание таблиц (контракт для upsert и `test_schema_parity.py`; **W2-01**: лёгкий `HalfVec(UserDefinedType)` без `pgvector`, таблицы `study_programs`, `material_applicability`, `study_program_subjects`, `subject_aliases`, `subject_redirects`, `subject_teachers`, `document_chunks` и новые колонки `materials`/`subjects`/`study_groups`/`material_files`) |
| `repository.py` | все SQL-операции: источники, прогоны, страницы, очередь, досье, авто-раскладка дерева/ПДн/сироты; **W1-03 (`P3-05`)**: `global_counters`, `count_teachers_needing_profile`, `dossier_candidates` фильтруют `teacher_reviews.moderation_status='approved'` |
| `scheduler.py` | тики под `pipeline.lock`: due-источники, профилирование, health-сервер, ночной `maybe_run_nightly` (Фаза 14), инкрементальный `auto_tg_sync` каждые 3 ч и ночной `full_sync` (Фаза 17); **Пакет D** — `adaptive_interval_hours` (тихие источники → 168 ч), `maybe_run_discovery` (раз в сутки), порционный TG-бэкфилл `TG_SYNC_CHUNK_MESSAGES=200`; **Пакет H** — `maybe_run_tg_discovery` / `maybe_run_web_discovery` (отдельные интервалы 24 ч, cooldown FloodWait, статусы в `/health`) |
| `discovery.py` | **Пакет D (stdlib + адаптеры)**: нормализация `identifier`, маркеры МАИ/учёбы, спам-фильтр (`censorship.check_text`), скоринг 0..100, `propose_candidate` (дедуп/blacklist/approved), «снежный ком» Telegram (`scan_text_for_channels`/`scan_tg_posts`), внешние площадки/папки облаков (`propose_external_links`, `propose_yandex_folder`), GitHub-поиск + обход репо автора (`run_github_discovery`, `author_public_repos`, `run_discovery_tick`); **Пакет H** — `classify_discovery_url` (`t.me`→`telegram`, `disk.yandex.ru/d`/`yadi.sk/d`→`cloud_folder`, `github.com/o/r`→`github`, прочее→`website`), `run_discovery_tick(include_tg=, include_web=)` |
| `tg_discovery.py` | **новый (Пакет H)**: глобальный поиск публичных TG-каналов (`contacts.SearchRequest`) под `telegram.lock`, ротация 4–6 запросов/сутки, пауза 3–5 с, `FloodWaitError` → `tg_discovery_cooldown_until` (+60 с), строгий фильтр мусора/ботов/мемов и маркеров МАИ+учёбы → `propose_candidate("telegram")` |
| `web_discovery.py` | **новый (Пакет H)**: активный веб-поиск без платных ключей — DuckDuckGo HTML/Lite (`uddg=`), GitLab public projects, веб-превью `t.me/s/<handle>` и публичных папок Я.Диска; чёрный список доменов (`author24`, `studwork`, `vk.com`, новости…), SSRF, `fetch_page` через TLS Минцифры; 403/429/капча → `rate_limited` |
| `retro_discover.py` | **новый (Пакет H)**: ретро-проход по `materials`/`scraped_items_queue`/первых `document_chunks` и README/`.md` из `seed_repos` (ETag-кэш, лимит запросов) → строгие фильтры → `propose_candidate`; CLI `retro-discover --dry-run|--apply` |
| `ssrf.py` | **Пакет D (stdlib)**: `is_forbidden_host`/`url_is_forbidden`/`assert_public_url` — запрет localhost, приватных/link-local/reserved IP, docker-хостов и суффиксов `.local/.internal` |
| `site_filter.py` | **Пакет D**: deny URL-разделов до загрузки (`/news/`, `/priem/`, `/admission/`, `/events/`, `/press/`, `/vacancies/`, `/login`, `/auth`, `/search`, `/tag/`) и boost учебных (`/study/`, `/method/`, `/labs/`, `/materials/`, `/files/`, `/kaf/`, `/edu/`, `/ucheb/`) |
| `full_sync.py` | **новый (Фаза 17)**: `run_full_sync()` — под `pipeline.lock` последовательно `sync-tg-mai → sync-github-mai → harvest-materials → overnight → autonomous_maintenance`, маркеры этапов и лог; **Фаза 18** — SHA-пречек GitHub (`changed_repos`, `fetch_repo_head_shas`), `sync_single_github` |
| `autoheal.py` | **Фаза 18 / W2-02a (`B-2.4`)**: `run_autoheal_fast`, `run_autoheal_deep`, `run_vision_audit`, `run_processing_watchdog` (`PROCESSING_WATCHDOG_LIMIT=50`, `increment_heal_retry` строго после успешного `_post_reprocess`) |
| `sync_queue.py` | **новый (Фаза 18)**: RESP2-клиент stdlib `socket` для Redis-списка `scraper:sync_requests` |
| `backfill_dhash.py` | **новый (Фаза 18)**: идемпотентный backfill dHash старых фото в `material_phashes` |
| `tg/telethon.py` | **Фаза 17 / W2-02b**: `fetch_history(reverse=, reply_to=)`, `fetch_topics()` для форумов, file-lock `telegram.lock` вокруг сессии (gateway + `tg-login`), read-only paced-методы `resolve_chat_paced`, `fetch_message_paced`, `download_media_paced` |
| `tg/backfill_originals.py` | **новый (`W2-02b`, без `fitz`/`torch`/`telethon`)**: read-only добор оригинальных PDF/DOCX/PPTX из Telegram под `telegram.lock` (проверка `document.id`, `FloodWait <= 120s / > 120s` стоп по чекпоинту, отправка на `POST /internal/materials/{mid}/upgrade-original`, перехват `httpx.HTTPError`, CLI `backfill-tg-originals`) |
| `maintenance.py` | **Фаза 14 / W1-03 (`P2-16`)**: `autonomous_maintenance`; в `run_reports` текст жалобы изолируется в `<untrusted_report>...</untrusted_report>` (с вырезкой одноимённых тегов) и предупреждением в `_REPORT_SYSTEM` |
| `pii_sanitizer.py` | **Фаза 14 / W1-01a**: тонкая обёртка над `mai_common.privacy_core` (`mask_public_contacts`, `has_public_contacts`, `sanitize_public_fields` с `strict=False` по умолчанию) |
| `crawler.py` | обход источника: frontier, robots, rate-limit, дедуп, файлы, ингест; **W1-05 (`P2-17`)**: `config_json.verify_ssl=false` игнорируется с `WARNING`, если `SCRAPER_ALLOW_INSECURE_TLS=false` |
| `material_naming.py` | **7D-1 / W1-01a**: тонкая надстройка над `mai_common.naming_core` (`_clean_description` сохраняет контракт для `test_phase10_fixes.py`) |
| `adapters/mai_sveden.py` | **новый (7D-1)**: HTML-справочники МАИ — `sync_mai_staff` (кафедры по `ppc.php?guid=` + названия кафедр), `sync_sveden_employees` (`subjects_json`/`bio_raw`), `sync_sveden_programs` (`study_programs`) |
| `fetching.py` | httpx-клиент на прогон, retry/backoff, robots |
| `ratelimit.py` | пауза 1.5–3 с + джиттер на домен |
| `extract/urls.py` | `canonicalize_url`, `same_site`, детект файлов |
| `extract/html_to_markdown.py` | очистка HTML → Markdown, `content_hash` |
| `extract/links.py` | сбор/разделение ссылок |
| `extract/attachments.py` | потоковое скачивание (64 КБ, spool 1 МБ, лимит, sha256/md5); **Фаза 13** — разрешены `image/*` для учебных фото |
| `extract/image_utils.py` | **Фаза 13**: EXIF-поворот/нормализация, минимальное разрешение, естественная сортировка страниц |
| `extract/image_filters.py` | **Фаза 13**: антишум GitHub/Web (логотипы, иконки, бейджи, баннеры, `assets/`) + сбор `<img>` со страницы |
| `extract/image_dedup.py` | **Фаза 13**: dHash (Pillow) и общий JSON-индекс перцептивного дедупа между источниками |
| `extract/page_grouping.py` | **Фаза 13**: альбомы/серии фото TG, группы по папкам GitHub, по страницам Web, деление на «части» |
| `photo_marking.py` | **Фаза 13**: маркировка `[Фото, N стр.]`/`[Скан, N стр.]` и теги `photo-material`/`scan-material` |
| `extract/dates.py` | парсинг дат (ru + ISO) |
| `adapters/base.py` | `BaseSiteAdapter`, dataclasses `ParsedPage`/`TeacherCandidate`/`ReviewItem` |
| `adapters/universal.py` | универсальный адаптер + эвристики статей |
| `adapters/mai_official.py` | структура МАИ: кафедры, преподаватели, степени |
| `adapters/teacher_reviews.py` | config-driven CSS-адаптер отзывов |
| `adapters/github_mai.py` | **Фаза 6**: студенческие архивы МАИ на GitHub (REST + `raw.githubusercontent.com`), фильтры мусора, PDF/DOCX → очищенный `.md`, `run_github_source()` |
| `adapters/yandex_disk.py` | **Пакет H / W0-02b**: сбор публичной папки Я.Диска (`cloud-api.yandex.net`, без токена) — дедуп по `md5`/`sha256` ДО скачивания, цензура до/после скачивания (`censored` счётчик, `pending` на `spam_links`), анонимизация по умолчанию (`is_anonymous_source=True`, `source_url=""`); `crawler.run_source` роутит `adapter_name='yandex_disk'` сюда |
| `privacy.py` | **Фаза 6 / W1-01a**: реэкспорт текстового ядра из `mai_common.privacy_core` + файловые функции `pdf_text`, `docx_text`, `sanitize_pdf_bytes`, `sanitize_docx_bytes` |
| `title_quality.py` | **W1-01a**: тонкая обёртка с реэкспортом из `mai_common.title_quality` |
| `tls_ca.py` | **W1-01a**: тонкая обёртка с реэкспортом из `mai_common.tls_ca` (`ENV_OVERRIDE="SCRAPER_RUSSIAN_CA_BUNDLE"`) |
| `harvest.py` | **Фаза 6**: CLI `harvest-materials` — кафедры МАИ → mai904/strela → GitHub, бюджет 25 файлов на источник, lock `/tmp/overnight.lock` |
| `ai/client.py` | **Фаза 19 / W1-01b**: единый DeepSeek JSON-клиент (`DeepSeekJSON`, `deepseek-flash`, `reasoning_effort=none`, `max_tokens=400`, usage/¥, стоп-кран); алиас `GigaChatJSON` и мёртвый код GigaChat полностью удалены |
| `ai/budget.py` | **Фаза 19 / W1-01a / W1-05 (`B-3.2`)**: минимальный RESP2-клиент поверх stdlib `socket` (без `import redis`), `EVAL` с общими `RESERVE_CALL_LUA` / `INCR_METRICS_LUA`, `MGET` в `snapshot`, `WARNING` при fallback на `flock` JSON |
| `ai/prompts.py` | промпты и стаб-ответы; статическая часть (схема JSON, справочник предметов) — в начале `system` для Context Caching |
| `ai/schemas.py` | Pydantic-валидация ответов LLM; маппинг типов в `materials.type` (`дз→homework`, `курсовая→coursework`); нормализация `nicknames`/`aliases`; **Фаза 5**: `normalize_subjects()` + `canonicalize_subjects()` (difflib 0.8 к справочнику `subjects`) |
| `ai/classifier.py` | классификация материалов + матчинг предметов |
| `ai/profiler.py` | досье преподавателя + извлечение прозвищ и **дисциплин** (`subjects` → `teachers.subjects_json`) |

| `teachers/normalize.py` | ФИО → фамилия/инициалы |
| `teachers/resolver.py` | Entity Resolution (склейка дублей) |
| `teachers/stats.py` | `review_hash`, средние оценки |
| `pipeline/censor_gate.py` | **новый (W0-02b, stdlib + `censorship`/`privacy`)**: общий шлюз цензуры и безопасного извлечения превью текста (`.pdf`/`.docx`/текстовые до 50 000 симв.) для конвейеров скрапера без ML и `fitz`/`pymupdf` |
| `pipeline/materials.py` | ингест файла в backend (потоком); **Фаза 14** — `pii_sanitizer`; **W0-02b** — pre-HTTP барьер цензуры и штатная обработка HTTP `422` (`censored:*`) |
| `pipeline/articles.py` | `knowledge_articles`; **W0-02b** — отсев `title` != `allow` и `hard_block`/`spam_links` в теле, маскирование мата `[***]` |
| `pipeline/reviews.py` | отзывы + преподаватели; **Фаза 25** — цензура отзывов (hard/spam не сохраняются, мат маскируется) |
| `censorship.py` | **Фаза 25 / W1-01a**: тонкая обёртка (SHA-256 идентична `backend/app/services/censorship.py`) с реэкспортом из `mai_common.censorship` и fallback на `<repo_root>/shared` |
| `pipeline/staged.py` | **Фаза 3**: до-ингест одобренных Telegram-элементов из `/staging`; **W0-02b** — повторная цензура метаданных и превью перед `ingest_file` (`hard_block` → `rejected` + удаление файла) |
| `http/health.py` | stdlib health-сервер |
| `locks.py` | **Фаза 5**: lock-файл `/tmp/overnight.lock` с PID — планировщик пропускает тики во время ночного прогона; **Фаза 17**: `FileLock` (`flock` в `/app/.state`), `pipeline_lock()` и `telegram_lock()` |
| `storage.py` | **Фаза 5**: подписанный DELETE объекта MinIO на stdlib (AWS SigV4), без зависимости `minio`; **Фаза 14**: `list_objects()` — `ListObjectsV2` для подсчёта осиротевших объектов |
| `overnight.py` | **Фаза 5**: ночной оркестратор `python -m scraper overnight` (институты → отзывы → материалы → досье, устойчив к ошибкам) |

### scraper: Telegram-сборщик (`scraper/scraper/tg`) — Фаза 3
| Модуль | Ответственность |
|---|---|
| `types.py` | `TgMessage`/`TgDocument`/`TgTopic`, `message_view()` (duck-typing, без Telethon), `topic_id_of()`/`topic_view()` (ветки форумов), `group_consecutive()` |
| `filters.py` | allowlist расширений, лимит размера, пропуск видео/стикеров/голосовых, `sanitize_filename` |
| `limiter.py` | `TgRateLimiter` (2–5 c) и `call_with_floodwait` (`e.seconds + 5`, backoff, 3 попытки) |
| `albums.py` | `AlbumAccumulator` — буфер `grouped_id` с таймаутом |
| `merge.py` | фото-альбом → PDF (Pillow + img2pdf, детерминированный sha256) |
| `staging.py` | общий том `/staging`: раскладка по sha, path-guard, LRU-очистка |
| `decision.py` | пороги модерации (3 исхода) + `merged_findings` для ручных правок |
| `cloud/` | `detect` (Яндекс/Google/GitHub) + `stream`/`yandex`/`gdrive`/`github` — потоковое скачивание с allowlist; **Пакет D** — рекурсивный `yandex.resolve_folder` (глубина ≤4, ≤40 файлов, лимит размера/расширений, `md5`/`sha256` и `folder_path` в `CloudFile`), SSRF-проверка хоста в `stream` |
| `pipeline.py` | идемпотентность сообщений, дедуп sha256, ИИ-классификация, очередь, ingest из staging |
| `telethon.py` | единственная точка Telethon: StringSession, прокси, read-only API, `interactive_login()` |
| `collector.py` | `sync_source`/`sync_all`, `listen`, `probe`, `wait_mode` |

## frontend (`frontend/src`)
React 18.3 + Vite 5.4 + Tailwind 3.4 + `lucide-react` (дизайн-система «MAI Aerospace UI»: токены в `tailwind.config.js`, классы `.tech-*` в `src/index.css`). В **W4-01…W4-05**: self-hosted `@fontsource/manrope` и `@fontsource/ibm-plex-mono` (0 Google Fonts), `React.lazy`/`Suspense` по всем 13 маршрутам, `pdfjs-dist@4.10.38` (только lazy-чанк `PdfViewerModal`), `su57-hero.webp` / `su57-hero-800.webp` через `<picture>`, `0` `: any` / `as any` и `0` вызовов `console.*`.

Структура:
* `api.ts` (типизированный `request<T>()`: `ApiError`, `AbortController`, таймауты `20 с` / `120 с` для `askAi`, `HTTP 429` с `Retry-After`, 1 авто-retry для `GET` на `502`/`503`/`504`/сеть, XHR `uploadUgcMaterial` с `upload.onprogress`, `getSubjectsPage`, `authTelegramWebApp`, `voteMaterial`, `getDownloadUrl`).
* `lib/`: `labels.ts` (`MATERIAL_TYPE_OPTIONS`, `FORUM_CATEGORIES`, `formatBytes`, `pluralRu`, `formatCount`), `telegramWebApp.ts` (**новый, W4-05**: self-contained TMA-адаптер без внешних CDN — `getTmaInitData`, `isTelegramMiniApp`, `initTelegramWebApp`).
* `components/`: `ErrorBoundary`, `ToastProvider`, `Skeleton`, `MaterialCard` (рейтинг при `score !== 0`, обрезка бейджей на `<span>`), `AiSearchWidget`, `HeaderSearch` (Command Palette, открывается и мобильной кнопкой), `SearchableSelect` (серверный `onSearch` с debounce `250 мс`, `loading`, `totalCount`), `PdfViewerModal` (**новый, W4-01**: lazy `<canvas>`-рендер PDF на локальном `pdf.worker.min.mjs?url`), `AiAnswer` (скрыт провайдер LLM, `ContextBadges`, безопасный `RichText` с code/таблицами/ссылками `isSafeHttpUrl`/кликабельными цитатами `[N]`), `ReportModal` (в т.ч. `forumTarget`), `FavoriteStar` (`h-10 w-10` на мобилке), `ProfileChip`, `ProfileModal`.
* Страницы/роуты (все 13 на `React.lazy`): `/` (`HomePage` — `<picture>` WebP hero, «МАТЕРИАЛОВ В БАЗЕ»), `/tree` (`TreePage` — институт → курс/группа → предмет → материалы/преподаватели, `limit: 300`), `/teachers` (`TeachersPage` — мобильные фильтры «Фильтры (N)», `sort` в URL), `/teachers/:id` (`TeacherDetailPage` — сброс при смене `id`, скрытие пустого `AI DOSSIER`, фикс overflow `375px`), `/ai` (`AiAssistantPage` — синхронный `context` из URL, устойчивый к StrictMode автозапуск, ФИО, клавиатура/ARIA, компактный мобильный бар), `/library` (`LibraryPage`), `/m/:id` (`MaterialPage` — 0 `<iframe>`, WebP-лента + lazy `PdfViewerModal`, кликабельная дисциплина, голосование), `/upload` (`UploadPage` — `Promise.allSettled`, XHR progress-бар, честные статусы, проверка `100/300 МБ`, комбобокс преподавателя с `teacher_id`), `/forum` (`ForumPage` — категория в URL, `posts_count`), `/forum/new` (`CreateThreadPage`), `/forum/:id` (`ThreadPage` — жалобы на ветку/пост), `/profile` (`ProfilePage`), `*` (`NotFoundPage`).
Прокси `/api/*` → `http://backend:8000/*` (префикс `/api` срезается).


## bot (`backend/app/bot.py`)
aiogram 3: поиск/фильтры/загрузка файлов через HTTP API backend.

**Фаза 3 — полуавтоматическая модерация.** Фоновая задача `moderation_worker`
(запускается через `dp.startup`) раз в `TG_MODERATION_POLL_SECONDS` забирает
`GET /scraper/moderation?status=pending&source_type=telegram&notified=false` и
отправляет в `TG_ADMIN_CHAT_ID` карточку с файлом из общего тома `/staging`.
Inline-кнопки: `✅ Одобрить как есть`, `🏷 Уточнить предмет`, `👩‍🏫 Уточнить
преподавателя`, `❌ Отклонить`. Уточнение — через FSM (`ModerationStates`) с быстрым
выбором из `/directory/subjects` и `/teachers`; решение уходит в
`POST /scraper/moderation/{id}/resolve`. Авто-одобренные материалы в админ-чат
**не** отправляются (анти-спам при бэкфилле). Команда `/mod` — ручной опрос очереди.

**Фаза 15 — UGC в 1 действие.** Студент просто кидает файл/фото/альбом: `document`,
`photo` и `media_group_id` (буфер с дебаунсом 2.5 c) уходят в
`POST /internal/ugc/materials` с `X-Bot-Token` → те же 5 слоёв защиты и карантин,
что на сайте. Ответ: «принято на модерацию / дубль со ссылкой / лимит / причина
отказа» (`services/tg_upload_flow.py`). Кнопка **«✅ Запомнить и больше не
спрашивать»**, `/settings` (институт кнопками, сброс через
`/internal/upload-prefs`), `/mod` показывает очередь UGC с ✅ Одобрить /
❌ Отклонить (отказ удаляет файл из MinIO). Старый 3-шаговый `/upload`-флоу
переведён на `/ugc/materials`.

**Пакет D — `/discover` и тихий дайджест.** `/discover` (только `TG_ADMIN_CHAT_ID`)
показывает топ кандидатов `discovered_sources(status='candidate')` с кнопками
`✅ Добавить в сбор` / `❌ В чёрный список` / `⏭ Пропустить` (callback `disc:<action>:<id>`
→ `POST /scraper/discovered/{id}/approve|reject`). Фоновая задача
`discovery_digest_worker` раз в `TG_DISCOVERY_POLL_SECONDS` (1800 c) запрашивает
`GET /scraper/discovered/summary?hours=24` и раз в сутки (`TG_DISCOVERY_DIGEST_SECONDS=86400`)
пишет короткое уведомление, только если есть новые кандидаты. Тексты и клавиатура —
чистые функции `services/discovery_view.py`.

**Пакет F2 — карманный двойник сайта (`backend/app/bot_routers/`).** Новые разделы
вынесены в отдельные `aiogram.Router` (без импорта `bot.py`), подключены в `bot.py`
через `dp.include_router(...)`; команды разделов объявлены и на `dp` (приоритет
собственных хэндлеров `Dispatcher` над роутерами — иначе их перехватил бы catch-all
`unknown_command`). Нижнее меню — 4×2 кнопки (`🌳 Дерево МАИ`, `📚 Библиотека`,
`🤖 ИИ-поиск`, `👨‍🏫 Преподаватели`, `💬 Форум`, `➕ Загрузить`, `🎓 Кабинет`,
`🔍 Поиск`); любой текст кнопки меню или `/cancel` в ЛЮБОМ FSM-состоянии сначала
сбрасывает состояние (`state.clear()`), затем открывает раздел.

| Модуль | Ответственность |
|---|---|
| `bot_routers/storage.py` | **новый (W4-04)**: `BackendHttpStorage(BaseStorage)` поверх `/internal/bot/state/fsm:*` + `bot_state_get`/`bot_state_put` (отдельный `_REAL_ASYNC_CLIENT`, безопасный in-memory fallback для тестов) |
| `bot_routers/common.py` | HTTP-клиент к `backend` (без импорта `app.config.settings`, HMAC `anon_token` через `tg_identity`, `X-Bot-Token`, `X-TG-User-Id`, псевдо-IP **`198.18.0.0/15`**), `esc`/`clip`/`split_html_safe`, `md_to_tg_html`, `tma_web_app_url`/`webapp_btn` (**W4-05**: HTTPS guard + `ENABLE_TMA`), `get_institutes_cached`, `BOT_COMMANDS` (вкл. `settings`) |
| `bot_routers/tree.py` | «🌳 Дерево МАИ»: институты → курс/группа (`limit=300`, `guard_bot_query`) → предметы группы → карточка предмета (дедуп `group_teachers ∪ institute_teachers`) → материалы/преподаватели |
| `bot_routers/library.py` | «📚 Библиотека»: фильтры/поиск (`guard_bot_query`); карточка материала с потоковым скачиванием чанками 64 КБ → `tempfile` → `FSInputFile` → cleanup (**W4-04**), кнопками «Назад»/«Открыть / поделиться»/`webapp_btn` (вкл. `> 45 МБ`), голосованием, избранным, жалобой |
| `bot_routers/teachers.py` | «👨‍🏫 Преподаватели»: поиск, карточка (`avg_rating` из API), постраничная пагинация всех `approved`-отзывов (`reviews_limit`/`reviews_offset`), кнопка «🤖 Спросить по преподавателю» (`ai:t:{tid}`), отзыв (`POST /teachers/{id}/reviews` → 422), `webapp_btn` |
| `bot_routers/ai_search.py` | «🤖 ИИ-поиск»: `/ai вопрос` и `ai:t:{tid}`; `guard_bot_query` + `ChatThrottle`; `GET /search/ai` → безопасный HTML (`md_to_tg_html`), кнопки источников `mt:<id>` и преподавателей `tc:v:<id>` |
| `bot_routers/forum.py` | «💬 Форум»: фильтр по категориям (`all`/`free`/`teachers`/`solutions`/`specific_people`), ветка с ответами (пагинация), «✍️ Новая ветка» (выбор категории `fr:newcat:*` → заголовок → текст) и «💬 Ответить» |
| `bot_routers/cabinet.py` | «🎓 Кабинет»: профиль (`GET/PUT /me/profile`), выбор/смена группы (`limit=300`, `guard_bot_query`), избранное, «📚 Материалы моей группы» |
| `bot.py` | постоянное меню, `/cancel`, `/upload`, `/settings` (сетка 2×N всех институтов), `BackendHttpStorage`, персистентные `digest:last_sent_at`/`reports:seen_ids` (TTL 7 дн.), `StateFilter(None)` на `ugc_photo`/`ugc_document` + `fallback_router` последним, проверка `> 20 МБ`, поиск через `/materials?sort=relevance`, единые админ-отказы, `parse_mode="HTML"`, лимиты `_ALBUM_BUFFER` (50/60 с), `<= 50 МБ` перед `FSInputFile` в `send_moderation_card`, inline `webapp_btn` |

## scripts (операционные утилиты)
| Скрипт | Ответственность |
|---|---|
| `scripts/backup.sh` / `scripts/restore.sh` | **W0-05 / W1-05 (`P2-19`)**: потоковый `mc mirror` через одноразовый `docker run --rm --network container:<minio>` с bind-mount (без ×3 пика `/tmp` внутри `minio`), опциональный бэкап stateful-томов/каталогов (`BACKUP_INCLUDE_STATE=1`, `--skip-state`), `ENV_FILE` строго с шифрованием (`BACKUP_INCLUDE_ENV=1` / `--include-env` отказывает без `age`/`openssl`), точная сверка `minio/` и `state/` против `SHA256SUMS`, `--verify-only` / `--yes`, без авто-перезаписи `.env.prod` |
| `scripts/init_prod_env.py` | генерация `.env.prod` (`chmod 600`) со случайными секретами (`ANON_TOKEN_HMAC_SECRET` с **W1-05**; **`derive_webapp_data_secret()`** для `TG_WEBAPP_DATA_SECRET` с **W4-05**) |

