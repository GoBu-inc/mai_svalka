# docs/05_CURRENT_STATE.md — текущее состояние стенда

Дата среза: **2026-12-27** · Ветка: **`feature/scraper`** · Alembic head: **`c8d9e0f1a223`** (ровно 1 head, `M2`).

## 1. Прогресс по мастер-плану (`29 / 29` волн + Фазы `F.1`–`F.4` закрыты)

| Волна | Статус | Ключевые результаты |
|---|---|---|
| **Волна 0** (`W0-01`…`W0-05`) | **Закрыта** | Карантин ПДн, 4-контурная цензура, тюнинг PG/Celery/Caddy, фикс event loop и `AsyncSession`, SSRF IP-pinning, шифрованные `backup.sh`/`restore.sh` |
| **Волна 1** (`W1-01a/b`…`W1-05`) | **Закрыта** | Единый `shared/mai_common/`, удаление GigaChat, единые пулы + ленивые ML, кэш `/search/ai` v6 + singleflight, Transactional Outbox (`outbox_events`), Lua rate-limit/LLM-бюджет/circuit-breaker, HMAC `anon_token`/`owner_key_tg`, least-privilege `docker-compose.prod.yml`, атомарный `votes.py` |
| **Волна 2** (`W2-01`…`W2-05`) | **Закрыта** | `document_chunks.{file_id,chunk_index,page_number,section_heading}` + 57/57 FK; `BinarySanitizer` + `quarantine-raw/ → clean/` + WebP-превью + `663` оригинала из `.md`; `[Vision:]` → `vision_summary`/`vision_meta` + триггер `trg_materials_sync_search_tsv`; `subject_aliases` (`1 762`) + дедуп; `material_applicability` (`22 469`) + `material_scope.py` (тождество `/tree == /structure == /materials` по 13 институтам) |
| **Волна 3** (`W3-01`…`W3-04`) | **Закрыта** | `71 716 / 71 716` эмбеддингов, `halfvec(1024)` (`187 MB`, `recall@20=0.988`), TOAST `search_tsv` (`16 000` симв.); RAG v2 (`query_expansion.py`, `LIMIT 40 → top-6`, Confidence Gate, `citation_guard.py`, SSE, `GET /search` `AND`); сортировки, `/vote`, `golden_qa.jsonl` (50 кейсов) + `eval_rag.py` |
| **Волна 4** (`W4-01`…`W4-05`) | **Закрыта** | WebP-превью + lazy `PdfViewerModal` (`0` `<iframe>`), `React.lazy` (13 маршрутов), `@fontsource/*` (`0` Google Fonts), `0` `: any`, `0` `console.*`; `BackendHttpStorage` FSM (`/internal/bot/state/{key}`), `FSInputFile` до 45 МБ, `avg_rating` + пагинация отзывов; пилот TMA (`POST /auth/telegram-webapp`) |
| **Волна 5** (`W5-01`…`W5-05`) | **Закрыта (`5/5`)** | `W5-01` (DDG cooldown/backoff, `deadline`, дробление `telegram.lock`, `autoheal`/MTProto); `W5-02` (`redis`/`minio` SDK, `100%` `response_model`, `repositories/`, декомпозиция 8 god-files `<= 650 L`); **`W5-03`** (`ml-service`, разделение `redis`/`redis-cache`, `PgBouncer`, стриминг загрузок, 7-band dHash `b0..b6`, `f5a6b7c8d910`, удалён дубль отзыва `teacher_id=1436`); **`W5-04`** (`observability.py`, `X-Request-ID`, JSON-логи без ПДн, `/health/live`, `/metrics`, TG-алерты, сети `edge-net`/`data-net`/`egress-net`, `read_only`/`cap_drop: ALL`/CI security scans); **`W5-05`** (нагрузка 35 RPS, DR-учения 7/7 1:1, 10-мин soak, RAG eval `0¥`, регрессия 33/33 + 670 + 22/22 browser QA, мобильный фикс `/library`) |
| **Фаза F.1** (`M1`, Core/Sec/Infra) | **Закрыта (Gate 1)** | `NulAndSurrogateRejectMiddleware`, `NulSafeModel`, `Int32`-границы, `ssrf_core`, `Range/206/416` + честный `downloads`, `AsyncSession` boundary & ООП-сплиты (`reports_*`/`discovery_*`/`source_*`/`llm_*`/`material_*`), `worker_relay` `VARCHAR` `locked_by` + poison->`dead`, `M1` (`b7c8d9e0f112`), ORM-паритет, `chunk_filters` `8.87 ms`, ONNX `CrossEncoder` `spearman=0.986`, `Caddyfile`/Redis shell-ACL/PgBouncer/CI |
| **Фаза F.2** (`OWN-01..06`, ПДн/Гейты) | **Закрыта (Gate F.2)** | ООП-сплиты `privacy_core/` (`7`), `censorship/` (`6`), `binary_sanitizer/` (`8`), `extractors/` (`5`), `maintenance*.py` (`5`), `subject_slang.py`; `BLOCK_LEGACY_UNSANITIZED_DOWNLOADS=True`; `SanitizeContext`/`body_mode`/гибридные PDF/OOXML+SVG/секреты/пути; `CORE-105`, `PEN-005`, `is_junk_text_content`, `is_cover_page_only`, `SubjectCandidateRanker` (`1949 <= 3500` при `1 654` предметах), `GroupIndex`/`normalize_fio`, `reports maintenance:` |
| **Фаза F.3** (`M2`, Scraper & Центр источников) | **Закрыта (Gate F.3)** | `REC-001` (`LEGACY_BACKUP_GC_ENABLED=false`); изоляция `.state`/TG-сессии от `backend`; `M2` (`c8d9e0f1a223`, `60/60` FK); `SCR-001..011`, `ADP-001..010`, `CAT-006/012` (`gitlab_mai.py`, альбомы, `.zip`/`.7z`, `README`-связка, Я.Диск `resolve_folder`, `source_url`); ООП-сплиты `scraper` (`cli/*`, `autoheal_*`, `crawler_*`, `tg/*`, `<= 650 L`); Центр источников (`/scraper/{repositories,tg-dialogs}*` + 5 UI-компонентов `<= 350 L`, импорт диалогов TG без `User`) |
| **Фаза F.4** (`61/61`, Frontend/UX/TMA/Поиск) | **Закрыта (Gate F.4)** | TMA `#tgWebAppData` вырезка + `urlSafety`/`clipboard`/`errorMessages`; `adminTabCache` (`30 с`) + `ModerationTab` `isSafeInlineFile`/`blob:` cleanup; `powWorker` (`<= 15 с`); `PdfViewerModal` (`?preview=true`, `disableStream: true`, `98 × HTTP 206 = 6.351 MiB`) + `MarkdownDocView` + `sanitization_status` барьер + `labels.ts` очистка; `FavoriteStar`/SSE state machine/`OnboardingBanner`; `HeaderSearch` (`Ctrl+K` по 3 сущностям), фильтр `Курс (1–6)` + `UX-013` (`materials_repo.py` `total=7`), `6.90:1` контраст, `>= 36px` touch; `8/8` сьютов (`49/49` кейсов), `0` уязвимостей, Browser QA `6` разрешений + Chaos PASS |

## 2. Состояние живого стенда (финальный срез после Gate F.4)

| Сервис | Порт (dev) | Лимит RAM | Факт RAM (`docker stats`) | Роль / статус |
|---|---|---:|---:|---|
| `db` | 5432 | `768m` (`shm 256m`) | `497.4 MiB` | PG 16 + `pgvector` + `ru_RU` `(healthy)` |
| `pgbouncer` | 6432 (внутр.) | `64m` | `11.64 MiB` | Transaction pooling `(healthy)` |
| `redis` | 6379 | `160m` | `11.76 MiB` | `noeviction`, AOF `(healthy)` |
| `redis-cache` | 6380 (внутр.) | `160m` | `9.26 MiB` | `allkeys-lru`, кэш v6 `(healthy)` |
| `minio` | 9000 / 9001 | `384m` | `290.8 MiB` | S3 (`3.21 GiB`, `5 391` объектов) `(healthy)` |
| `ml-service` | 8090 (внутр.) | `2560m` | `1.16 GiB` | ONNX Runtime INT8 (`USER-bge-m3` + `CrossEncoder`), старт `1.13 с` `(healthy)` |
| `backend` | 8000 | `512m` | `157.8 MiB` | FastAPI без PyTorch, `/metrics` `(healthy)` |
| `worker` | — | `512m` | `121.3 MiB` | Celery `high,celery` без PyTorch `Up` |
| `worker-bulk` | — | `1024m` (`2 CPU`) | `116.5 MiB` | Celery `bulk` без PyTorch `Up` |
| `frontend` | 5173 | `384m` | `104.7 MiB` | React 18 + Vite 7.3.8 `Up` |
| `bot` | — | `384m` | `164.0 MiB` | aiogram 3 + TG-алерты `Up` |
| `scraper` | 9100 | `768m` | `154.5 MiB` | Сборщик без ML/`fitz`, `503` on fail `Up` |

Сумма `mem_limit` **12/12 активных dev-сервисов**: **`7680 MiB` (`7.50 GiB <= 7.6 GiB` WSL)**. Том `mai_svalka_hf_cache` на месте (`ml-service`).

| Слой | Финальный фактический статус |
|---|---|
| **БД (head `c8d9e0f1a223`, `M2`)** | `37` таблиц, **`60/60` FK** индексированы (`extensions: vector, pg_trgm`); `2 876` `materials` (`source_url IS NOT NULL`: `896` HTTP, `0` `telethon`), `71 965` `document_chunks`, `2 216` `material_files` (`+telegram_file_id`), `2 161` `teachers`, `3 223` `teacher_reviews`, `1 654` `subjects`, `13` `institutes`, `109` `departments`, `22 739` `material_applicability` (`+ix_mat_app_program_id`), `1 173` `material_phashes` (`b0..b6`), `takedown_hashes` (`0`), `tracked_repositories` (**`143`** `github=143`), `web_sources` (`display_title=49`, `tg_username=9`), `tg_dialog_candidates` (`0`); `outbox_events` открытых `0` |
| **Архитектура & паритет** | **`121`** `APIRoute` (`111` JSON с `response_model`, `10` non-JSON, `103` paths OpenAPI), **`22/22`** роутеров AST-чистые, ORM/Core-паритет (`test_schema_parity` `6/6`), `138` проверенных файлов frontend (`<= 574 L`, F.3 `admin/*.tsx <= 283 L <= 350 L`, `CR=0`, `BOM=False`, `0` `: any`/`console.*`/`dangerouslySetInnerHTML`/CDN), `pytest` удалён из prod `scraper/Dockerfile`; `BLOCK_LEGACY_UNSANITIZED_DOWNLOADS=True`, `LEGACY_BACKUP_GC_ENABLED=false`; `backend` изолирован от `.state`/TG-сессий; dev/prod `compose config` → `RC=0` |
| **RAG & ONNX (`ml-service`, F.1)** | **`onnx_int8` + `onnx_int8`, `AI_RERANK_CANDIDATES=24`:** `Recall@20 = 1.0000`, `Abstention = 1.0000`, `Guard = 1.0000`, `MRR = 0.9730`, `Rerank Prec = 0.9150`, RAG p50 `2.07 s` / p95 `3.09 s`; **ONNX parity (`test_ml_onnx_parity`):** `embed INT8 min_cos=0.986297`, **`rerank INT8 spearman=0.98601 >= 0.95`**, `mae=0.02863` |
| **Нагрузка & DB (`Gate 1`, F.1)** | `35 RPS × 20s`: `700/700 HTTP 200`, **`0` `5xx`**, **`p50=52.78 ms`**, **`p95=109.67 ms`**, `idle_in_tx=0`, `12/12` `restarts=0 oom=false`; `GET /teachers/2176` (`N=50, c=10`) **`RPS=138.02`**, **`p50=60.94 ms`** (`BACKEND_WORKERS=2` + кэш); `chunk_filters` `inst=8` **`8.872 ms`** (vs `684.175 ms`), `sort=score`/`downloads` `Index Scan` (`0.046`/`0.043 ms`) |
| **DR-учения (`backup.sh` / `restore.sh`)** | `bash -n` OK; шифр. архив `2.4G` (`db.dump` `438.2 MiB`, `3 296` MinIO, `4` `state/*.tar.gz`, `3 302` `SHA256SUMS`); `restore.sh --verify-only` OK; `pg_restore` в изолированный `mai_dr_restore_test` (`RC=0`), **7/7 таблиц совпали 1:1**; временные артефакты удалены |
| **Soak (10 мин, 5 тиков)** | `0` ошибок (`ERROR`/`Traceback`), `0` зависаний `last_tick`, `0` удержанных локов `pipeline.lock`/`telegram.lock`, `0` очередей `celery`/`high`/`bulk`, `0` аномалий целостности и `MinIO missing` |
| **Регрессия & Frontend QA** | **Gate F.4:** `frontend` `REQUIRE_OPENAPI=1 npm test` **`8/8` сьютов (`49/49` кейсов)** + `test:lf-and-contracts` (`138` файлов, `115` src), `tsc --noEmit` + `vite build` (`4.30s`, `RC=0`), `npm audit --omit=dev` (`0` уязвимостей), `backend` `4/4` сьюта PASS (`test_w5_02`, `test_w3_03`, `test_api_smoke`, `test_f1_security_and_input`), Browser QA (`1440×900`..`360×640`) + Chaos PASS (`0` мутаций БД/MinIO, дельта `llm_budget:*` **`0.000000¥`**), `12/12` контейнеров `Up` (`oom=false`, `restarts=0`); **F.3:** `scraper` `706 passed, 1 skipped`, `backend` `9/9` |

## 3. Известные особенности и ограничения

1. **Legacy-бэкапы (`W2-02b` + `B.1` + авто-GC `B.2`):** `1 717` записей хранят `material_files.legacy_storage_key` (`663` `.md` из W2-02b + `1 054` исходных студенческих PDF из B.1, `sanitized_at IS NULL = 0`, все `< 14` дней). Автоочистка через `outbox_events` подключена в `autoheal-deep` и CLI `cleanup_b2_legacy_backups`; `maintenance_repo.storage_keys()` теперь защищает `raw_storage_key`, `legacy_storage_key`, `preview/{id}/p1..N.webp` и `user_reports.attachment_key` от ложного удаления в `run_storage()`. (Наблюдение аудита MinIO до B.2: `663` предсуществующих `.md`-бэкапа и `1 038` превью W2-02b отсутствовали в бакете из-за старой версии `storage_keys()`; у всех `1 103` файлов B.1 `missing=0`.) `64` сложных студенческих скана оставлены в `legacy` (`56` `residual_pii` + `8` `scan_too_many_pages`) для ручного разбора.
2. **Windows-хост:** системный `bash` в `PATH` — пустой WSL-stub; `backup.sh`/`restore.sh` проверяются в Linux-контейнере (`pg_restore --list` в `backup.sh` переведён на bind-mount `/dump:ro` из-за сброса 439 МБ stdin в Docker Desktop socket).

## 4. Следующие шаги (пост-F.4)

1. Переход к **Фазе F.5** (Telegram-бот: интеграция кэша `telegram_file_id`, навигация/UX и безопасность), затем **Трек C** и **F.6**.
2. Коммит ветки `feature/scraper` пользователем (Git в сессии строго read-only).
3. Выкладка на prod VPS по [docs/06_PROD_DEPLOY.md](file:///c:/Dev/mai_svalka/docs/06_PROD_DEPLOY.md) (12 сервисов, `edge-net`/`data-net`/`egress-net`, `ENABLE_API_DOCS=false`, `BACKUP_REQUIRE_ENCRYPTION=1`, cron бэкапов с TG-алертами).
4. Ручной разбор `64` сложных сканов B.1 (`56` `residual_pii` + `8` `scan_too_many_pages`); автоматический GC `legacy_storage_key` временно заморожен (`LEGACY_BACKUP_GC_ENABLED=false` до завершения восстановительных миграций).
