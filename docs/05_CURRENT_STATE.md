# docs/05_CURRENT_STATE.md — текущее состояние стенда

Дата среза: **2026-12-26** · Ветка: **`feature/scraper`** · Alembic head: **`f5a6b7c8d910`** (ровно 1 head).

## 1. Прогресс по мастер-плану (`29 / 29` пакетов закрыто — 100%)

| Волна | Статус | Ключевые результаты |
|---|---|---|
| **Волна 0** (`W0-01`…`W0-05`) | **Закрыта** | Карантин ПДн, 4-контурная цензура, тюнинг PG/Celery/Caddy, фикс event loop и `AsyncSession`, SSRF IP-pinning, шифрованные `backup.sh`/`restore.sh` |
| **Волна 1** (`W1-01a/b`…`W1-05`) | **Закрыта** | Единый `shared/mai_common/`, удаление GigaChat, единые пулы + ленивые ML, кэш `/search/ai` v6 + singleflight, Transactional Outbox (`outbox_events`), Lua rate-limit/LLM-бюджет/circuit-breaker, HMAC `anon_token`/`owner_key_tg`, least-privilege `docker-compose.prod.yml`, атомарный `votes.py` |
| **Волна 2** (`W2-01`…`W2-05`) | **Закрыта** | `document_chunks.{file_id,chunk_index,page_number,section_heading}` + 57/57 FK; `BinarySanitizer` + `quarantine-raw/ → clean/` + WebP-превью + `663` оригинала из `.md`; `[Vision:]` → `vision_summary`/`vision_meta` + триггер `trg_materials_sync_search_tsv`; `subject_aliases` (`1 762`) + дедуп; `material_applicability` (`22 469`) + `material_scope.py` (тождество `/tree == /structure == /materials` по 13 институтам) |
| **Волна 3** (`W3-01`…`W3-04`) | **Закрыта** | `71 716 / 71 716` эмбеддингов, `halfvec(1024)` (`187 MB`, `recall@20=0.988`), TOAST `search_tsv` (`16 000` симв.); RAG v2 (`query_expansion.py`, `LIMIT 40 → top-6`, Confidence Gate, `citation_guard.py`, SSE, `GET /search` `AND`); сортировки, `/vote`, `golden_qa.jsonl` (50 кейсов) + `eval_rag.py` |
| **Волна 4** (`W4-01`…`W4-05`) | **Закрыта** | WebP-превью + lazy `PdfViewerModal` (`0` `<iframe>`), `React.lazy` (13 маршрутов), `@fontsource/*` (`0` Google Fonts), `0` `: any`, `0` `console.*`; `BackendHttpStorage` FSM (`/internal/bot/state/{key}`), `FSInputFile` до 45 МБ, `avg_rating` + пагинация отзывов; пилот TMA (`POST /auth/telegram-webapp`) |
| **Волна 5** (`W5-01`…`W5-05`) | **Закрыта (`5/5`)** | `W5-01` (DDG cooldown/backoff, `deadline`, дробление `telegram.lock`, `autoheal`/MTProto); `W5-02` (`redis`/`minio` SDK, `100%` `response_model`, `repositories/`, декомпозиция 8 god-files `<= 650 L`); **`W5-03`** (`ml-service`, разделение `redis`/`redis-cache`, `PgBouncer`, стриминг загрузок, 7-band dHash `b0..b6`, `f5a6b7c8d910`, удалён дубль отзыва `teacher_id=1436`); **`W5-04`** (`observability.py`, `X-Request-ID`, JSON-логи без ПДн, `/health/live`, `/metrics`, TG-алерты, сети `edge-net`/`data-net`/`egress-net`, `read_only`/`cap_drop: ALL`/CI security scans); **`W5-05`** (нагрузка 35 RPS, DR-учения 7/7 1:1, 10-мин soak, RAG eval `0¥`, регрессия 33/33 + 670 + 22/22 browser QA, мобильный фикс `/library`) |

## 2. Состояние живого стенда (финальный срез после Gate 5)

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
| **БД (head `f5a6b7c8d910`)** | `2 799` `materials` (`2 187` `approved`, `29` `pending`, `583` `rejected`; `2 181` `approved` с `centroid_embedding`, `0` пропущенных), `71 961` `document_chunks`, `2 216` `material_files` (PDF после **Трека B.1**: `1 408` `approved` + `23` `pending` `clean` с `preview_status='ready'`, `49` `skipped_official` с `preview_status='ready'`, `64` fail-closed `legacy` с `preview_status='none'` — `56` `residual_pii` + `8` `scan_too_many_pages`; **`7 219`** редакций ПДн, `approved_no_files=0`, `raw_left=0`), `2 161` `teachers`, `1 654` `subjects`, `6 349` `subject_teachers` (`0` пропущенных), `22 739` `material_applicability` (`0` не-`approved`, `0` нарушений барьера, тождество `/tree == /structure == /materials` по 13 инст., И14 ПИШ `307`), `1 173` `material_phashes` (`b0..b6` NOT NULL + 7 B-tree индексов `BitmapOr` `0.384 ms`), `votes=0`, `outbox_events` открытых `0` |
| **Архитектура & паритет** | `102` `APIRoute` (`92` JSON с `response_model`, `10` non-JSON, `86` paths OpenAPI), `19/19` роутеров AST-чистые, `20` репозиториев, `61` модуль в бюджете `<= 650 L` + новые модули A.2/A.3/B.1/B.2 `<= 644 L`, `mai_common` `py_compile` OK, SHA-256 `censorship.py` (`8cd1e74c4f27`) и `subject_normalizer.py` (`d0fcbfd8c6f0`) — `True`; dev/prod `docker compose config` & `caddy validate` → `RC=0`; хуки Antigravity Turbo (`.agents/hooks.json`, `test_hooks.py` `17/17 PASS` Windows + Linux) |
| **RAG eval (`--mode retrieval`, `0¥`, Трек A.1b)** | **`onnx_int8` + `onnx_int8`, `AI_RERANK_CANDIDATES=24`:** `Recall@20 = 1.0000`, `Abstention = 1.0000`, `Guard = 1.0000`, `MRR = 0.9730` (`+0.0180` к baseline `0.9550`), `Rerank Prec = 0.9150` (`+0.0156` к `0.8994`), **p50 `2.07 s` (`3.32×` от `6.87 s`) / p95 `3.09 s` (`3.03×` от `9.33 s`)**, RAM `914.4 MiB`, `0` LLM / `0¥` |
| **Нагрузка (35 RPS, 45 с)** | `1 575` req (`1 542 × 200`, `33 × 429` штатный AI rate-limit), **`0` `5xx`**, `ready_monitor p95 = 25.61 ms` (`<< 50 ms`), `search_ai_cache p95 = 11.24 ms`, `cache_hit_delta = +12`, `max_idle_in_tx_gt_1s = 0`, `12/12` `restarts=0 oom=false` |
| **DR-учения (`backup.sh` / `restore.sh`)** | `bash -n` OK; шифр. архив `2.4G` (`db.dump` `438.2 MiB`, `3 296` MinIO, `4` `state/*.tar.gz`, `3 302` `SHA256SUMS`); `restore.sh --verify-only` OK; `pg_restore` в изолированный `mai_dr_restore_test` (`RC=0`), **7/7 таблиц совпали 1:1**; временные артефакты удалены |
| **Soak (10 мин, 5 тиков)** | `0` ошибок (`ERROR`/`Traceback`), `0` зависаний `last_tick`, `0` удержанных локов `pipeline.lock`/`telegram.lock`, `0` очередей `celery`/`high`/`bulk`, `0` аномалий целостности и `MinIO missing` |
| **Регрессия & Frontend QA** | Backend + Bot E2E: **`33/33 PASS`** + **Трек A.1b ONNX** (`test_ml_onnx_parity` live + `SKIP_LIVE_ML=1`, deep parity `INT8 min_cos=0.9863` / `torch_loaded=False`) + **Трек A.2** (`test_a2_incremental_applicability` `9/9`, паритет W2-05 `20/20`, `--stage missing` `0/0`) + **Трек A.3 (NAT rate-limit + SHA-256 PoW):** **`test_a3_nat_ratelimit_and_pow` `5/5 PASS`** (live + `SKIP_LIVE_DB=1`) + **Трек A.4 (CI `fresh-db-smoke`):** `test_fresh_db_smoke.py` (`5/5 OK`), `test_schema_parity.py` (`6 passed`), `.github/workflows/ci.yml` (`6` джоб, `yaml.safe_load` OK) + **Трек B.1 (бэкфилл `legacy` PDF, `0¥` DeepSeek):** `1 167` → `49` `skipped_official` + `1 054` `clean` (`1 103` WebP-превью `ready`, `0` missing в MinIO, Headless Chrome QA `/m/5`, `/m/26`, `/m/802`, `/m/1930` `200 image/webp` / `0` console errors) + `64` fail-closed `legacy` (`56` `residual_pii` + `8` `scan_too_many_pages`), **`test_b1_legacy_pdf_backfill` `7/7 PASS`** (live + `SKIP_LIVE_DB=1` + CI-mock no-`fitz`, подключён в CI) + **Трек B.2 (14-дневный GC `legacy_storage_key` через `outbox_events`):** **`test_b2_legacy_backup_gc` `6/6 PASS`** (live + `SKIP_LIVE_DB=1`, подключён в CI), живой CLI `--dry-run`/`--apply --min-age-days 14` (`eligible=0`, `1 717` сохранены, `outbox_open=0`), `test_w1_04` `5/5`, `test_w5_02` `4/4`, `test_api_smoke` OK, `scraper/tests/test_b2_legacy_backup_gc.py` `5 passed`, защита `maintenance_repo.storage_keys()`; Scraper: **`676 passed, 1 skipped`** (`16.65 s`, `RC=0`); Frontend: **`npm run test:pow` `10/10 PASS`**, **`npm run test:sse` `8/8 PASS`**, `tsc && vite build` `RC=0`, `0` `: any`, `0` `console.*`, `0` Google Fonts, `0¥` DeepSeek |

## 3. Известные особенности и ограничения

1. **Legacy-бэкапы (`W2-02b` + `B.1` + авто-GC `B.2`):** `1 717` записей хранят `material_files.legacy_storage_key` (`663` `.md` из W2-02b + `1 054` исходных студенческих PDF из B.1, `sanitized_at IS NULL = 0`, все `< 14` дней). Автоочистка через `outbox_events` подключена в `autoheal-deep` и CLI `cleanup_b2_legacy_backups`; `maintenance_repo.storage_keys()` теперь защищает `raw_storage_key`, `legacy_storage_key`, `preview/{id}/p1..N.webp` и `user_reports.attachment_key` от ложного удаления в `run_storage()`. (Наблюдение аудита MinIO до B.2: `663` предсуществующих `.md`-бэкапа и `1 038` превью W2-02b отсутствовали в бакете из-за старой версии `storage_keys()`; у всех `1 103` файлов B.1 `missing=0`.) `64` сложных студенческих скана оставлены в `legacy` (`56` `residual_pii` + `8` `scan_too_many_pages`) для ручного разбора.
2. **Windows-хост:** системный `bash` в `PATH` — пустой WSL-stub; `backup.sh`/`restore.sh` проверяются в Linux-контейнере (`pg_restore --list` в `backup.sh` переведён на bind-mount `/dump:ro` из-за сброса 439 МБ stdin в Docker Desktop socket).
3. **Навигация в мобильной шапке (`390×844`):** документ не скроллится (`375/390`), но ряд ссылок верхнего меню визуально обрезается справа — косметика для пост-релиза.

## 4. Следующие шаги (пост-релиз)

1. Коммит ветки `feature/scraper` пользователем (Git в сессии строго read-only).
2. Опционально: ночной прогон `python scripts/soak_monitor.py --duration-minutes 240 --interval-minutes 5` (обновлён под 12 контейнеров).
3. Выкладка на prod VPS по [docs/06_PROD_DEPLOY.md](file:///c:/Dev/mai_svalka/docs/06_PROD_DEPLOY.md) (12 сервисов, `edge-net`/`data-net`/`egress-net`, `ENABLE_API_DOCS=false`, `BACKUP_REQUIRE_ENCRYPTION=1`, cron бэкапов с TG-алертами).
4. Ручной разбор `64` сложных сканов B.1 (`56` `residual_pii` + `8` `scan_too_many_pages`) и косметика мобильной шапки (`390×844`); очистка `legacy_storage_key` через 14 дней выполняется автоматически в `autoheal-deep` (или вручную через `cleanup_b2_legacy_backups`).
