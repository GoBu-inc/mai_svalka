# docs/05_CURRENT_STATE.md — текущее состояние стенда

Дата среза: **2026-12-31** · Ветка: **`feature/scraper`** · Alembic head: **`e0f1a2b3c445`** (ровно 1 head, `M4`).

## 1. Прогресс по мастер-плану (`29 / 29` волн + `F.1`–`F.5` + Трек C + F.6 + `RESCRAPE_REMEDIATION_PLAN` + `OPUS_AUDIT_AND_PILLARS_PLAN`)

| Волна | Статус | Ключевые результаты |
|---|---|---|
| **Волны 0–4** (`W0-01`…`W4-05`) | **Закрыты** | ПДн-карантин, 4-контурная цензура, `shared/mai_common/`, только DeepSeek, Outbox (`outbox_events`), `BinarySanitizer` + `quarantine-raw/ → clean/` + WebP-превью, `halfvec(1024)` RAG v2 + SSE, `React.lazy`, `BackendHttpStorage` FSM, TMA |
| **Волна 5** (`W5-01`…`W5-05`) | **Закрыта (`5/5`)** | `ml-service`, разделение `redis`/`redis-cache`, `PgBouncer`, стриминг `SpooledUpload`, 7-band dHash `b0..b6`, `repositories/`, `observability.py` (`/health/live`, `/metrics`, JSON-логи), `edge-net`/`data-net`/`egress-net`, нагрузка 35 RPS, DR-учения 7/7 1:1 |
| **Фаза F.1** (`M1`, Core/Sec/Infra) | **Закрыта (Gate 1)** | `NulAndSurrogateRejectMiddleware`, `ssrf_core`, `Range/206/416`, ООП-сплиты сервисов, `worker_relay` `VARCHAR` `locked_by` + `dead`, ONNX INT8 `CrossEncoder` (`spearman=0.986`), `chunk_filters` `8.87 ms` |
| **Фаза F.2** (`OWN-01..06`, ПДн/Гейты) | **Закрыта (Gate F.2)** | ООП-сплиты `privacy_core/`, `censorship/`, `binary_sanitizer/`, `extractors/`, `maintenance*.py`; `BLOCK_LEGACY_UNSANITIZED_DOWNLOADS=True`, `is_junk_text_content`, `SubjectCandidateRanker`, `GroupIndex` |
| **Фаза F.3** (`M2`, Scraper & Центр источников) | **Закрыта (Gate F.3)** | `REC-001` (`LEGACY_BACKUP_GC_ENABLED=false`), изоляция `.state`/TG-сессии от `backend`, `M2`, `gitlab_mai.py`, `.zip`/`.7z`, Я.Диск, Центр источников (`/scraper/{repositories,tg-dialogs}*` + 5 UI-компонентов) |
| **Фаза F.4** (`61/61`, Frontend/UX/TMA/Поиск) | **Закрыта (Gate F.4)** | TMA `#tgWebAppData` вырезка, `adminTabCache`, `powWorker`, `PdfViewerModal` (`?preview=true`, HTTP 206), `sanitization_status` барьер, `HeaderSearch` (`Ctrl+K`), фильтр `Курс (1–6)`, Browser QA + Chaos PASS |
| **Фаза F.5** (`45/45 + 9/9`, Telegram-бот) | **Закрыта (Gate F.5)** | ООП-декомпозиция `bot_routers/` (`<= 569 L`), `omnibox` `0¥`, `inline_mode`, `html_formatter` LaTeX→Unicode, `heartbeat_worker`, кэш `telegram_file_id` (`PATCH /internal/bot/files/{id}/telegram-file-id`), `14/14` сьютов + Chaos `15/15` |
| **Трек C + F.6 (инструментарий)** | **Закрыт (Gate Pre-Rescrape)** | Глобальная ООП-декомпозиция `<= 650 L` (`CR=0`, `BOM=False`, `0` коллизий), lazy-lookup фасады, утилиты F.6 без `--apply` (`cold_snapshot_f6`, `cleanup_teachers_and_reviews`, `clean_rescrape_reset`, `soak_monitor`, `diff_old_vs_new`) |
| **Реабилитация пересбора (Фазы 1–5, `M3`)** | **Закрыта** | `pgbouncer` fix, `bulk-fast`, LibreOffice `.doc` + watchdog `480 MiB`/`45s`, книги `>12p` (`5+3`, `1500p`), ГОСТ 2.104 `drawing_stamp.py`, `M3` (`d9e0f1a2b334`), 1-вызовный LLM + `llm_meta:v1:*`, закрытый реестр, склейка вариантов, 3 цикла скрапера, Telethon `_AsyncRWLock`, `code_chunker.py`, `MaterialVariantsList.tsx` |
| **Предпусковой пакет (`A`, `B`, `C`, `M4`) + Gate-патч** | **Закрыт (код/БД; pending `.env` лимиты)** | **A (`B1.1–B4.7` + 2×P1):** фиксы `skipped_official` Vision/LLM, PG CAS lease/2-arg advisory locks, `raw_storage_key` по `file_id`, LibreOffice `TMPDIR`/`init`, ГОСТ-штамп, учёные/код, склейка `zip:`/`cloud:` + post-lock recheck `tgt.status='ready'`/clean files, `discovery_decisions` (borderline GH/GL → `ai_classify`), `schedule_repo`, `_AsyncRWLock`, `NXDOMAIN`, `teacher_reviews` (`_text_after` inline-пробелы + пунктуация `normalize_review_text`). **B (`M4` + 4 Столпа):** `e0f1a2b3c445` (`40` таблиц, `65/65` FK), `07_MAI_PILLARS_SPEC.md` + `scheduler_pillars`, И12 разблокирован + И14 ПИШ, `113` кафедр, `66` `web_sources`, `2 230` преп./`3 029` отз. (`0` дублей, `0` mismatch), `950` групп, `1 643` предм., `223` прогр., `ep_pdf` **`96.02%`**, `gst_inferred` **`100%`**. **C (`xray_*` + zero-start фиксы):** `status='ready'`+20m, карантин исключён из `RAW_STORAGE_ORPHAN`, `LOOP_DEAD_OR_STALLED >= 960s`, текущее `lock_held`, `N >= 20`, `tick_materials` в JSONL, `try/except` тика, `clean_rescrape_reset` сохраняет `last_reviews_sync_at` и чистит `lock:*`/`lease:*` |

## 2. Состояние живого стенда (срез после Пакетов A–C и `M4`)

| Сервис | Порт (dev) | Лимит RAM | Факт RAM (`docker stats`) | Роль / статус |
|---|---|---:|---:|---|
| `db` | 5432 | `768m` (`shm 256m`) | `434.5 MiB` | PG 16 + `pgvector` + `ru_RU` `(healthy)` |
| `pgbouncer` | 6432 (внутр.) | `64m` | `16.84 MiB` | Transaction pooling, `tmpfs /tmp` `(healthy)` |
| `redis` | 6379 | `160m` | `6.86 MiB` | `noeviction`, AOF `(healthy)` |
| `redis-cache` | 6380 (внутр.) | `160m` | `15.20 MiB` | `allkeys-lru`, кэш v6 + `llm_meta:v1:*` `(healthy)` |
| `minio` | 9000 / 9001 | `384m` | `317.8 MiB` | S3 (`3 097` объектов / `2 066.18 MiB`) `(healthy)` |
| `ml-service` | 8090 (внутр.) | `2560m` | `1.061 GiB` | ONNX Runtime INT8 (`USER-bge-m3` + `CrossEncoder`) `(healthy)` |
| `backend` | 8000 | `512m` | `245.2 MiB` | FastAPI без PyTorch, `/metrics` `(healthy)` |
| `worker` | — | `512m` | `171.9 MiB` | Celery `-Q high,celery,bulk-fast --max-tasks-per-child=200` `Up` |
| `worker-bulk` | — | `1024m` (`2 CPU`) | `116.1 MiB` | Celery `-Q bulk --concurrency=1` (+ LibreOffice, `init: true`) `Up` |
| `frontend` | 5173 | `384m` | `122.4 MiB` | React 18 + Vite 7.3.8 `Up` |
| `bot` | — | `384m` | `164.4 MiB` | aiogram 3 + backoff + TG-алерты `Up` |
| `scraper` | 9100 | `768m` | `104.6 MiB` | Сборщик (3 цикла + `scheduler_pillars`, `fonttools`, без ML/`fitz`) `Up` |

Сумма `mem_limit` **12/12 активных dev-сервисов**: **`7680 MiB` (`7.50 GiB <= 7.6 GiB` WSL)**. Том `mai_svalka_hf_cache` на месте (`ml-service`).

| Слой | Финальный фактический статус |
|---|---|
| **БД (`e0f1a2b3c445`, `M4`)** | **`40`** таблиц (`39` ORM + `alembic_version`), **`65/65` FK** индексированы (`vector, pg_trgm`); pre-reset срез: `1 687` `materials`, `18 576` `document_chunks`, `1 141` `material_files`, `156` `tracked_repositories`, `7` `unmapped_subject_candidates`, `0` `tg_media_retries`, MinIO `3 097` объектов |
| **4 Столпа МАИ (`07_MAI_PILLARS_SPEC`)** | **1.** `13` `institutes` (`И1–И12 + И14 ПИШ`, И12 разблокирован в UI/боте), `113` `departments` (`6` у И12), `66` `web_sources` (`55` активных, `31` с `default_institute_id`, `0` `SELFTEST`). **2.** `2 230` `teachers` (`0` гомоглифов), `3 029` `teacher_reviews` (`3 026` approved, `0` дублей/`0` тестовых/`reviews_mismatch=0`, `review_hash` пересчитан). **3.** `950` `study_groups` (`77` без `program_id`, `И12=0`), `13 030` `gst`. **4.** `1 643` `subjects` (`0` `unknown`, `18` `subject_redirects`, `1 876` `subject_aliases`), `223` `study_programs` (`0` дублей/оборванных кавычек), `semesters`: **`ep_pdf 96.02%`** (`4 801 / 5 000`) + **`gst_inferred 100.00%`** (`927 / 927`) |
| **Архитектура & паритет** | `848/848` рабочих модулей репозитория (`416` в контейнере backend) **`<= 650 L`** (`CR=0`, `BOM=False`, `0` коллизий); **`125`** `APIRoute` (`115` JSON с `response_model`, `10` non-JSON, `107` paths OpenAPI), **`23/23`** роутеров AST-чистые, **`24`** репозитория; `BOT_INGEST_TOKEN != SCRAPER_INGEST_TOKEN`, `ALLOW_BOT_TOKEN_FALLBACK=false`; `frontend` `0` `: any`/`console.*`/`dangerouslySetInnerHTML`/CDN (`140` text, `116` src, `openapi=OK`); `BLOCK_LEGACY_UNSANITIZED_DOWNLOADS=True`, `LEGACY_BACKUP_GC_ENABLED=false` |
| **RAG & ONNX (`ml-service`)** | `onnx_int8` + `onnx_int8`, `AI_RERANK_CANDIDATES=24`: `Recall@20 = 1.0000`, `Abstention = 1.0000`, `Guard = 1.0000`, `MRR = 0.9730`, `Rerank Prec = 0.9150`, RAG p50 `2.07 s` / p95 `3.09 s`; `embed INT8 min_cos=0.986297`, `rerank INT8 spearman=0.98601 >= 0.95` |
| **Нагрузка & DR-учения** | `35 RPS × 20s`: `700/700 HTTP 200`, `0` `5xx`, `p50=52.78 ms`, `p95=109.67 ms`, `idle_in_tx=0`; `GET /teachers/2176` `RPS=138.02`, `p50=60.94 ms`; `chunk_filters` `8.872 ms`; `backup.sh`/`restore.sh` `7/7` таблиц 1:1 (`mai_dr_restore_test`) |
| **Рентген-монитор (`xray_*`)** | Телеметрия L1/L2 (`SanitizeResult.meta`, `sanitization_meta`/`redactions_count`/`source_ext` в `M4`), живой отчёт `docs/audits/soak_xray_report.md` + `soak_xray_ticks.jsonl` (с компактным массивом `tick_materials` и `try/except` тика), `10` авто-аномалий с защитой старта с `0` (`ready`+20m, `N>=20`, `LOOP>=960s`, текущее `lock_held`, карантин вне `RAW_STORAGE_ORPHAN`) |
| **Верификация Gate-патча** | `12/12` контейнеров `Up`/`healthy`; `check_file_hygiene.py` `RC=0`; `test_w5_02_architecture_and_contracts` `5/5 OK`; `test_pillars_a3_variants_naming` `8/8 OK`; `test_packf_autopilot` `8/8 OK`; `test_packh_autopilot_all_types` `4/4 OK`; `test_api_smoke` `OK`; `scraper` pytest (`7` сьютов) `36 passed, 1 skipped`; хост `test_xray_monitor`+`test_f6_soak_checks`+`test_f6_clean_rescrape_reset` `18/18 OK` и `test_f6_soak_monitor` `6/6 OK`; `clean_rescrape_reset.py --dry-run` `RC=0` (`40/40` таблиц, `kept_reviews_sync=true`); `soak_monitor.py --once --xray` `RC=0` |

## 3. Известные особенности и ограничения

1. **Legacy-бэкапы (`W2-02b` + `B.1` + `B.2`):** `1 717` предсбросовых записей с `legacy_storage_key` (`64` сложных скана оставлены для ручного разбора); автоматический GC выключен (`LEGACY_BACKUP_GC_ENABLED=false`) до завершения проверок пересбора.
2. **Windows-хост:** системный `bash` в `PATH` — пустой WSL-stub; `backup.sh`/`restore.sh` проверяются в Linux-контейнере (`pg_restore --list` в `backup.sh` через bind-mount `/dump:ro`).

## 4. Следующие шаги (готовность к чистому пересбору F.6 и 24h X-Ray soak)

1. Обновление пользователем 3 лимитов в `.env` на время 24ч пересбора (`LLM_MAX_CALLS_PER_DAY=5000`, `VISION_MAX_CALLS_PER_DAY=1500`, `LLM_MAX_DAILY_YUAN=15.0`; правка `.env` заблокирована `PreToolUse`-хуком) и применение `docker compose up -d --no-build backend worker worker-bulk scraper`.
2. Коммит ветки `feature/scraper` пользователем (Git в сессии строго read-only).
3. Запуск пользователем регламента чистого пересбора (после проверки `.state/tg_chats.txt`):
   `python scripts/cold_snapshot_f6.py --run --output-dir <PATH>` → `python scripts/clean_rescrape_reset.py --apply --backup-dir <PATH>` (40 таблиц: 20 preserve_full + 3 preserve_filtered + 17 clean; столпы И1–И14/преподаватели/отзывы/группы/предметы/программы сохраняются) → **1-часовая пристрелка и 24-часовой прогон с Рентген-монитором** `python scripts/soak_monitor.py --rescrape-soak --xray --duration-minutes 1440 --interval-minutes 10` → `python scripts/diff_old_vs_new.py` → возврат повседневных лимитов `.env` (`800 / 300 / 4.0`).
4. Выкладка на prod VPS по [docs/06_PROD_DEPLOY.md](file:///c:/Dev/mai_svalka/docs/06_PROD_DEPLOY.md) (12 сервисов, `edge-net`/`data-net`/`egress-net`, `ENABLE_API_DOCS=false`, `BACKUP_REQUIRE_ENCRYPTION=1`, cron бэкапов с TG-алертами).
5. После пересбора: интеграция расписания слотов `schedule_lessons` + JSON-адаптера `public.mai.ru` поверх очищенных `study_groups` и `group_subject_teachers` (`docs/07_MAI_PILLARS_SPEC.md` §4.2).
