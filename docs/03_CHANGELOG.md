# docs/03_CHANGELOG.md — хронология изменений

### 2026-12-31 — Финальный предпусковой патч (`FINAL_PRE_RESCRAPE_GATE`, Шаг A, без `--apply`)

Миграций Alembic нет (head **`e0f1a2b3c445`**, `M4`, `40` таблиц). Очистка каталога (`clean_rescrape_reset.py --apply`) не запускалась; `12/12` dev-контейнеров `Up`/`healthy`.

#### Изменения
* **Столп 2 (`teacher_reviews`, `stats.py`, живая БД и `clean_rescrape_reset.py`):**
  * `scraper/scraper/adapters/teacher_reviews.py` (`_text_after`): inline-узлы передаются в `_collect_block_aware(sibling, parts)` без промежуточного `.strip()`, устраняя склейки слов (`DevicesиTexas`, `элементЯкоби`, `ГарриПоттера`).
  * `scraper/scraper/teachers/stats.py` (`normalize_review_text`): добавлена нормализация пробелов вокруг знаков препинания, кавычек, `/` и тире/дефисов перед расчётом `review_hash`.
  * Живая БД (`teacher_reviews` / `teachers`): удалено **`419`** дублей (`411` сегодняшних точных + `4` сегодняшних 4000-символьных/склеенных `28046, 28121, 28163, 28181` + `4` старых точных), пересчитан `review_hash` по новой функции у **`2 699`** записей, обновлён `teachers.reviews_count` у **`172`** преподавателей (`3 029` отзывов, `3 026` `approved`, `dup_groups=0`, `reviews_count_mismatch=0`, `created_today=0`). Проверены 15 карточек с инициалами `teachers.id 2245..2259`: однозначных 3-словных канонов с `schedule_guid IS NOT NULL` нет (`0` слияний).
  * `scripts/clean_rescrape_reset.py`: при сбросе `scheduler_state.json` сохраняется свежий `last_reviews_sync_at` (`< 7` сут.); в `clean_redis_main` добавлена очистка `lock:*` и `lease:*` без касания `llm_budget:*` и `scraper:pillars_last_sync_at`.
* **Рентген-монитор (`scripts/soak/*` и `scripts/soak_monitor.py`) для старта с `0` материалов:**
  * `scripts/soak/xray_sql.py` и `scripts/soak/collectors.py`: для `APPROVED_ZERO_CHUNKS` и `OFFICIAL_SKIPPED_LLM` добавлены условия `status = 'ready'` и `created_at < now() - interval '20 minutes'`; из `RAW_STORAGE_ORPHAN` исключены карантинные `manual_review`/`failed`; подтверждён одинарный обратный слеш `'\[\s*скрыто\s*\]'` в `BRACKET_LEAK_IN_TITLE` (`standard_conforming_strings=on`); в `collect_health` добавлено чтение `*_step_started_at` и `*_next_expected_at`.
  * `scripts/soak/xray_anomalies.py` и `scripts/soak/rescrape_checks.py`: порог `LOOP_DEAD_OR_STALLED` поднят до `>= 960s` с учётом `busy`/`step_started_at`/`next_expected_at`; `lock_held` переведён на текущую серию удержания (`_current_lock_minutes`); для всех долевых/процентных алертов введён порог выборки `N >= 20` (`MIN_RATIO_SAMPLE_SIZE = 20`).
  * `scripts/soak/xray_report_md.py` и `scripts/soak_monitor.py`: в каждую строку `soak_xray_ticks.jsonl` сохраняется компактный массив `tick_materials` (`15` полей на материал), а тело тика обёрнуто в `try/except Exception` с логированием ошибки.
* **Два P1-фикса из аудита (`backend`):**
  * `backend/app/repositories/variant_folder_repo.py` + `variant_folder_merge_ops.py`: `fetch_material_state_sync` читает `m.status`, а `execute_merge_in_tx_sync` после advisory-локов перепроверяет `tgt.status == 'ready'` и отсутствие у `tgt` файлов со статусом не в `('clean', 'skipped_official')`.
  * `backend/app/services/discovery_decisions.py`: убрано автоодобрение пограничных GitHub/GitLab-репозиториев по одному флагу `edu` — пограничные кандидаты без маркера группы направляются в `ai_classify`.
* **Уборка `docs/` и блок по `.env`:**
  * Удалены временные файлы аудита `docs/OPUS_AUDIT_AND_PILLARS_PLAN.md` и `docs/FINAL_PRE_RESCRAPE_GATE.md` (в корне `docs/` остался чистый набор `00_INDEX.md` .. `07_MAI_PILLARS_SPEC.md`).
  * Точечная правка `.env` (`LLM_MAX_CALLS_PER_DAY=5000`, `VISION_MAX_CALLS_PER_DAY=1500`, `LLM_MAX_DAILY_YUAN=15.0`) отклонена `PreToolUse`-хуком защиты `.env` — в живых контейнерах `worker-bulk`/`scraper` пока активны `800 / 300 / 4.0`; требуется ручное обновление 3 строк пользователем и `docker compose up -d --no-build backend worker worker-bulk scraper`.

#### Верификация
* Пересобраны и пересозданы `backend`, `worker`, `worker-bulk`, `scraper`; `12/12` контейнеров `Up`/`healthy`.
* `check_file_hygiene.py` (`18` изменённых файлов) `RC=0`; `test_w5_02_architecture_and_contracts` (`5/5 OK` в контейнере, `848` модулей по репозиторию `<= 650 L`, `CR=0`, `BOM=False`).
* `scraper` pytest (`7` сьютов) `36 passed, 1 skipped` (`5.68s`); `backend`: `test_pillars_a3_variants_naming` `8/8 OK`, `test_packf_autopilot` `8/8 OK`, `test_packh_autopilot_all_types` `4/4 OK`, `test_api_smoke` `OK`; хост: `test_xray_monitor` + `test_f6_soak_checks` + `test_f6_clean_rescrape_reset` (`18/18 OK`) и `test_f6_soak_monitor` (`6/6 OK`).
* Контрольные утилиты: `python scripts/soak_monitor.py --once --xray` `RC=0` (`tick_materials` `120` записей в JSONL, `md_has_db_error=False`); `python scripts/clean_rescrape_reset.py --dry-run` `RC=0` (`40/40` таблиц, `kept_reviews_sync=true`, `pillars_last_sync_preserved=true`, `lock_lease_keys=0`).

### Предпусковой пакет `OPUS_AUDIT_AND_PILLARS_PLAN` (Пакеты A, B, C, Alembic `M4` `e0f1a2b3c445`)

Миграция Alembic **`e0f1a2b3c445`** (`M4`, **`40`** таблиц БД: `39` ORM + `alembic_version`, **`65/65`** FK индексированы). Стендовые проверки: **`12/12`** dev-контейнеров `Up`/`healthy` (сумма `mem_limit` **`7680 MiB <= 7.6 GiB`**), **`125`** `APIRoute` (`115` JSON + `10` non-JSON, `107` paths OpenAPI), **`23/23`** роутеров AST-чистые, **`24`** репозитория, **`412`** модулей `<= 650 L` (`CR=0`, `BOM=False`).

#### Изменения по пакетам
* **Пакет A (`B1.1–B4.7` — устранение P0/P1 багов Фаз 1–5):**
  * **`B1.1–B1.7` (воркер, локи, `.doc`, Outbox):** исправлен `is_upgraded_clean_reindex` (`worker_pipeline_helpers.py`), чтобы официальные `skipped_official` не пропускали Vision и LLM-нейминг; PG CAS lease переведён на колонки `processing_lease_until`/`processing_lease_token` (`M4`) + 2-арг. `pg_try_advisory_xact_lock(1, :fid)`; запрещён merge при провале `_index_text`/0 чанков/карантине; точечная очистка `raw_storage_key` по `file_id` строго после merge и на early-exit; `.doc → .pdf` через LibreOffice с `TMPDIR`/`XDG_CONFIG_HOME`, `init: true`, `wait()`, Lua-лимитом и пробросом `DocConversionOomOrTimeout`; `outbox` `index_dedup_key(material_id, file_id)` и `claim_timeout=180s`; `file_id`-фильтр в clean-fallback и фикс `SoftTimeLimitExceeded`.
  * **`B2.1–B2.6` (санитизация, ГОСТ 2.104, учёные, код):** исправлен `classify_drawing_page` (`text_area_ratio <= 0.28`, детектор угловой сетки `drawing_stamp_grid.py` + `>=2` ГОСТ-якоря, `_GROUP_ANY_RE`/`_STUDENT_ID_RE` вне штампа), добавлены `Консульт.`, зона фамилий `0.10..0.36 * stamp_w`, ALL-CAPS в `verify_drawing_words`; починена защита учёных с инициалами (`Циолковского К.Э.`, `Гаусса К.Ф.`, `Ландау`), ограничен римский whitelist правителями, учтены `CODE_AT_TOKENS` в `text_shield.py`; добавлены `.tsx/.jsx/.kt/.cs/.sh/.cc/.hh` в `binary_sanitizer/models.py`, markdown-ячейки `.ipynb`, раздельная проверка `.md` и сохранение `*/` в `code_sanitizer.py`; `body_mode=True` + `TeacherNameIndex` в Vision и смежных вызовах, паттерны `М13О`/`30-109Б`; сэмплинг страниц в `pdf_is_scan` + лимит извлечения.
  * **`B3.1–B3.7` (склейка вариантов, `M3` SAVEPOINT, нейминг):** разрешены `zip:`/`cloud:` в `_EXPLICIT_SERIES_RE`; merge требует `status='ready'`, `moderation_status='approved'` и чистые файлы без закрытия чужих `outbox_events`; убран межтемный fallback `type_{mtype}_variants`, добавлена проверка `(subject_id, semester)` и вызов merge из `approve_material_tx`; `normalize_variant_label` не портит пути кода; сохранение `ai_type`/`ai_variant_label`/`ai_series_base`; SAVEPOINT в `M3`; `pg_advisory_xact_lock(2, hashtext(:sk))`, `material_file_phashes` (`M4`), `SubjectResolutionService` в `worker_vision`, запрет `[скрыто]` в `title`, фиксы `github_bundling.py`.
  * **`B4.1–B4.7` (скрапер, Telethon, URL, Discovery, отзывы):** `.first()` + UUID + `COALESCE` + `subject_redirects` в `schedule_repo.py`; переписан `_AsyncRWLock` в `telethon_io.py` + timeout `seq`/`_reconnect` + fallback `username` в ретраях; исправлен `size_kb=None` для GitLab/web-GitHub и обход LLM в `discovery_decisions.py`; убран `pipeline.lock` из `maybe_run_reviews`/`harvest`, починен `maintenance.lock`, SQL-фильтр `gitlab_mai`; сохранение подписанных URL и `host == base_host` для `NXDOMAIN`; блочная склейка текста без разрыва inline-тегов и 2-словных имён в `teacher_reviews.py`, обновление `<h1>` в `mai_ppc.py`, парсинг кафедр `1201..1206` в `mai_structure_discovery.py`.
* **Пакет B (`M4`, 4 официальных столпа МАИ и `docs/07_MAI_PILLARS_SPEC.md`):**
  * Миграция `e0f1a2b3c445` (`M4`): добавлены `material_files.{processing_lease_until, processing_lease_token, sanitization_meta, redactions_count, source_ext}`, таблица `material_file_phashes`, синхронизированы `materials.is_folder` и CHECK-ограничения.
  * Зафиксирована каноническая спецификация [`docs/07_MAI_PILLARS_SPEC.md`](file:///c:/Dev/mai_svalka/docs/07_MAI_PILLARS_SPEC.md) и автоматический регламент `scheduler_pillars.py` (раз в `7` дней и на границах семестров).
  * **Столп 1:** **`13`** институтов (`И1–И12 + И14 ПИШ`, без И13; сняты хардкоды `1..12`), И12 полностью разблокирован в UI/API/боте (`InstitutesLevel.tsx`, `ProfileModal.tsx`, `TreePage.tsx`, `stats_repo.py`, `ugc_upload.py`, `tree_views.py` — кликабельная карточка «Без расписания»), **`113`** кафедр (вкл. `6` кафедр И12 `1201..1206`), **`66`** `web_sources` (`55` активных, `31` с `default_institute_id`, добавлен `https://institute12mai.ru/`, `0` `SELFTEST`).
  * **Столп 2:** выверка `cleanup_teachers_and_reviews.py --apply` + синк: **`2 232`** преподавателя (`1 730` с `schedule_guid`, `0` латинских гомоглифов), **`3 459`** отзывов (`0` тестовых `127.0.0.1`/`f1test_*`, `0` расхождений `reviews_count`).
  * **Столп 3:** **`950`** активных `study_groups` (`77` с `program_id IS NULL`, `И12 = 0`), **`13 030`** связей `group_subject_teachers`.
  * **Столп 4:** закрытый реестр **`1 643`** `subjects` (удалена заглушка `id=24`, `0` `unknown`, `18` `subject_redirects`, `1 876` `subject_aliases`), **`223`** `study_programs` (`0` дублей и оборванных кавычек), извлечение семестров из `EP_*.pdf` → **`96.02%`** `ep_pdf` (`4 801 / 5 000`) и **`100.00%`** `gst_inferred` (`927 / 927`).
* **Пакет C (Рентген-монитор `xray_*`, телеметрия L1/L2 и pre-reset Gate):**
  * Внедрены хуки телеметрии L1 (`SanitizeResult.meta`, логи `drawing_stamp`/`worker_doc_convert`/`llm_meta_cache`/`subject_resolve`, `bulk-fast`/`celery` в `/metrics`, циклы/HTTP в `scraper/health`) и L2 (`M4`).
  * Созданы `scripts/soak/xray_{sql,collectors,anomalies,report_md}.py` + флаг `--xray` в `soak_monitor.py` (живой отчёт `docs/audits/soak_xray_report.md` + `soak_xray_ticks.jsonl`, `10` авто-аномалий), исправлена формула `redacted_ratio`, расширены `rescrape_checks.py` и `log_analyzer.py`; `clean_rescrape_reset.py` обновлён под **`40`** таблиц (`20 + 3 + 17`).

#### Верификация пакетов A–C
* **Контракты и БД:** `test_w5_02_architecture_and_contracts` `5/5 OK` (`412` модулей `<= 650 L`, `CR=0`, `BOM=False`, `125` `APIRoute`, `23/23` AST-чистых роутеров); `test_f1_db_explain_and_migrations` `3/3 OK` (паритет `M4`); `test_api_smoke` `OK`; SQL-инварианты 4 столпов соблюдены (`0` нарушений).
* **Скрапер, Frontend и Soak/X-Ray:** `scraper` pytest (`8` сьютов: `50 passed, 1 skipped` за `9.05s`); `frontend` `npx tsc --noEmit` `RC=0` и `npm run test:lf-and-contracts` `OK` (`140` text, `116` src, `openapi=OK`); `clean_rescrape_reset.py --dry-run` `RC=0` (`40` таблиц, `3 097` MinIO); `python scripts/soak_monitor.py --once --xray` `RC=0`.

## 2026-12-31 — Комплексная реабилитация пайплайна `RESCRAPE_REMEDIATION_PLAN` (Фазы 1–5, Alembic `M3` `d9e0f1a2b334`)

Миграция Alembic **`d9e0f1a2b334`** (`M3`, **`39`** таблиц БД: `38` ORM + `alembic_version`, **`63/63`** FK индексированы). Стендовые проверки: **`12/12`** dev-контейнеров `Up`/`healthy` (включая `pgbouncer`), **`125`** `APIRoute` (`115` JSON + `10` non-JSON), **`23/23`** роутеров AST-чистые, `BOT_INGEST_TOKEN != SCRAPER_INGEST_TOKEN`, `ALLOW_BOT_TOKEN_FALLBACK=false`.

### Изменения по фазам
* **Фаза 1 (Надёжность и очереди):** в `pgbouncer/entrypoint.sh` и `docker-compose.yml` исправлен crash-loop (`rm -f pgbouncer.pid`, `tmpfs /tmp:32m`); добавлена очередь `bulk-fast` в `worker` (`--max-tasks-per-child=200`); внедрены файловые Redis-локи/lease (`worker_locks.py`) и перенос удаления `quarantine-raw/` строго в терминальные исходы; сняты блокировки страниц книг (`>12p` `5+3`, `HARD_SAFETY_PDF_PAGES=1500`); добавлена конвертация старых `.doc` через headless LibreOffice с parent RSS watchdog `480 MiB`/`45s` (`worker_doc_convert.py`); запрещён `approved` при `chunk_count=0`; добавлен backoff в `bot` и разделение `BOT_INGEST_TOKEN`/`SCRAPER_INGEST_TOKEN`.
* **Фаза 2 (ГОСТ 2.104 и `privacy_core`):** добавлен детектор чертежей и штампа ГОСТ 2.104 (`drawing_stamp.py` — замазка только студенческих граф штампа с сохранением поля чертежа и граф преподавателей); исправлены `text_sanitizer.py` (`1`-буквенные предлоги), `body_mode=True` в вызовах метаданных, добавлены `code_sanitizer.py`, `scientists_data.py` и `TeacherNameIndex` (`teacher_name_index.py`).
* **Фаза 3 (`M3`, LLM-синтез, закрытый реестр и склейка вариантов):** миграция `d9e0f1a2b334` (`materials.{raw_title,series_key,is_folder,files_count}`, `material_files.{original_filename,variant_label,sort_order,code_language}`, `study_program_subjects.semesters`, `web_sources` DNS-поля, `unmapped_subject_candidates`, `tg_media_retries`); 1-вызовный LLM-синтез с кэшем `llm_meta:v1:*` (`worker_indexing_llm.py`, `VISION_MAX_OUTPUT_TOKENS=800`); закрытый реестр дисциплин (`subject_resolution.py`, `admin_subjects.py`, `sync_slang_aliases.py`, `MAI_SLANG_SEED` 60+ групп) без автосоздания `subjects`; склейка вариантов (`variant_folder_service.py`, `variant_grouping.py`).
* **Фаза 4 (Скрапер: 3 цикла, Telethon, сайты И1–И14, GitHub/Discovery/отзывы):** 3 независимых цикла (`scheduler_loops.py`) и межбатчевый backpressure `<= 250` без `wait_for_worker_slot`; Telethon `receive_updates=False` + `_AsyncRWLock` + watchdog `45s/20s` (`telethon_io.py`, `harvester_retries.py`); `normalize_fetch_url` (`%2F`-safe), доверенный TLS МАИ, авто-заморозка `NXDOMAIN`, `mai_structure_discovery.py` (И1–И12 + И14 ПИШ), `fonttools>=4.53.0`; `README.md` как источник облачных ссылок (`github_cloud.py`), распаковка `.zip` (`archive_unpack.py`/`archive_ingest.py`), отдельные файлы кода с `series_key`, фикс `studzona.com` + `mai-sten.online`.
* **Фаза 5 (Code-RAG, UI папок/бейджей и пороги Soak):** `code_chunker.py` (AST/brace-нарезка с сохранением отступов); `MaterialVariantsList.tsx` + бейджи папок/кода/семестров в `MaterialCard.tsx` и `previewDetect.ts`; в `scripts/soak/rescrape_checks.py`, `collectors.py` и `report_md.py` порог `redacted_ratio` снижен до `0.25` (цель `< 20%`) и добавлены KPI-проверки (`approved_zero_chunks == 0`, `subject_id IS NULL < 5%`, `origin_institute_id IS NULL < 10%`, `semester >= 40%`, `needs_rename == 0`, телеметрия `unmapped`/`tg_media_retries`/`web_sources_frozen`).

### Верификация Milestone 5B и стенда
* **Контракты и схема БД:** `test_w5_02_architecture_and_contracts` `5/5` (`404` модулей `backend+shared <= 650 L`, `CR=0`, `BOM=False`, `125` `APIRoute`, `23/23` AST-чистых роутеров); `test_f1_db_explain_and_migrations` `3/3` (паритет M3).
* **Скрапер и Soak-проверки:** `mai_structure_discovery --dry-run` (`13` институтов, `0` ошибок); `clean_rescrape_reset.py --dry-run` (`39/39` таблиц); `test_soak_prep.py` `9 passed, 1 skipped`; `test_f6_soak_checks.py` `4/4 OK`; `py_compile` `scripts/soak/*.py` `RC=0`.

## 2026-12-27 — Трек C (ООП-декомпозиция и глобальный Gate <= 650 L) + инструментарий Фазы F.6 (без --apply)

Миграций Alembic нет (head **`c8d9e0f1a223`**, `M2`). Все `12/12` dev-контейнеров `Up`, **`0`** мутаций БД и MinIO (`materials=2876`, `material_files=2224`, `teachers=2161`, `teacher_reviews=3223`, `web_sources=49`, MinIO `5408`), дельта `llm_budget:2026-12-27:*` = **`0.0000000¥`** (`yuan=0.341799`, `text_calls=167`, `vision_calls=65`).

### Изменения
* **Трек C (ООП-декомпозиция и гигиена всего репозитория `<= 650 L`):**
  * Декомпозированы оставшиеся модули/сиды/тесты с сохранением совместимых lazy-lookup фасадов: `backend/app/services/ai_search/` (`models,retriever,responder,streaming` + fallback `redis_client`), `services/takedown/`, `services/legacy_backfill/`, `worker_indexing_{db,embed}.py`, `scripts/eval_metrics_report.py`, `seeds/{w2_03,w1_01b}/`, `ml_service/onnx_meta.py`, `scraper/scraper/adapters/{schedule,sveden}/`, `{tg,retro}_discovery_pkg/`, `scripts/soak/*`.
  * От `CRLF` очищены `44` файла (`CR=0`, UTF-8 без BOM); удалены 9 тестовых монолитов (8 `backend` + 1 `scraper`), перенесённых в `*_part*.py` без потери тестов.
  * Добавлены `test_track_c_facades.py` (`backend` и `scraper`) и глобальный `test_repo_100pct_module_size_budgets` (`783/783` рабочих файлов `<= 650 L`, `CR=0`, `BOM=False`, `0` коллизий `foo.py`/`foo/__init__.py`; топ-5: `648/647/646/638/638 L`).
  * В `frontend/src/api/types.ts` добавлено `telegram_file_id?: string | null;` в `MaterialFile` (синхронизация с OpenAPI `MaterialFileOut`); обновлены 4 устаревших static-теста (`test_w3_03`, `test_w3_01`, `test_w1_03_cache_and_quarantine_part2`, `test_censorship_part2`).
* **Инструментарий Фазы F.6 (подготовлен, на живом стенде без `--apply`):**
  * `scripts/cold_snapshot_f6.py`, `scripts/cleanup_teachers_and_reviews.py` (+ `f6_cleanup_ops.py`), `scripts/clean_rescrape_reset.py` (`37/37` таблиц: `20+3+14`, без `TRUNCATE CASCADE` на `materials`), `scripts/soak/*` + `soak_monitor.py --rescrape-soak` (`INF-010`), `scripts/diff_old_vs_new.py` (+ `diff_old_vs_new_ops.py`) + 5 сьютов `backend/tests/test_f6_*.py` (`27 passed`).

### Верификация (`Gate Pre-Rescrape`)
* **Трек C и F.6:** `test_w5_02_architecture_and_contracts` `5/5` (`repo_100pct_checked=783` на хосте, `376` в контейнере), `test_track_c_facades` `6/6` (вкл. `ml_service_onnx_exporter_facade`), `test_f6_*.py` `27 passed` (`2.51s`).
* **Регрессия (`4` сервиса):** `backend` live + CI сьюты `RC=0`, `scraper` `710 passed, 1 skipped` (`30.45s`), `ml-service` ONNX INT8 (`min_cos=0.986297`, `spearman=0.98601 >= 0.95`), `frontend` `8/8` (`test:lf-and-contracts` `openapi=OK` + `tsc --noEmit` + `vite build` `4.26s`).
* **Read-only preflight утилит F.6 (`RC=0`):** `cold_snapshot_f6.py --preflight-only` (`259.63 GiB` свободно, `182` чата TG), `cleanup_teachers_and_reviews.py --dry-run` (`6` merges, `2` auto-delete, `2` manual, `13` маскирований без ПДн в логах, `9` activate), `clean_rescrape_reset.py --dry-run` (`37/37` таблиц, защищено `5` `.state`-файлов), `soak_monitor.py --rescrape-soak --duration-minutes 0` (`124` строки отчёта, `delta=0`).

## 2026-12-27 — Фаза F.5: Telegram-бот STUDENT DUMP, ООП-декомпозиция, FSM/Chaos hardening, Smart Omnibox 0¥, LaTeX->Unicode и Inline-режим

Миграций Alembic нет (head **`c8d9e0f1a223`**, `M2`). Изменений `frontend/**` = **`0`**. Дельта `llm_budget:*` = **`0.0000000¥`** (`yuan=0.339107`, `text_calls=161`, `vision_calls=65`, `prompt_tokens=1749679`, `completion_tokens=19021`, `prompt_cache_hit_tokens=1651840`), **`0`** мутаций БД и MinIO (`materials=2876`, `material_files=2224`, `threads=0`, `teacher_reviews=3223`, `user_reports=5`, `MinIO=5408`). Все `12/12` dev-контейнеров `Up` (`oom=false`, `restarts=0`), свежесть `/tmp/bot_alive` **`14.73s < 60s`**. Закрыты **`45/45`** находок Аудита 3 + **`BOT-OWN-01..09`** + **`CORE-211..217`**.

### Изменения
* **ООП-декомпозиция и архитектура `bot` (`<= 569 L` в `bot_routers/`):**
  * `bot.py` (`264 L`) переведён в чистый фасад; `bot_routers/` разбит на 24 модуля (`bot_core`, `common` `444 L`, `html_formatter`, `keyboards`, `middlewares`, `storage`, `alerts_worker` + `heartbeat_worker`, `background_workers`, `menu_and_filters`, `omnibox`, `inline_mode`, `ai_search`, `library` `135 L` + `library_views` + `library_handlers`, `tree` + `tree_views`, `teachers` + `teachers_views`, `cabinet`, `forum`, `ugc_upload`, `admin_panel`, `admin_moderation`; максимум `cabinet.py` `569 L <= 650 L`).
  * `90` модулей backend/bot уложены в лимит `<= 650 L`, `122` `APIRoute` (`112` JSON с `response_model`, `10` non-JSON, `104` paths OpenAPI), `22/22` роутеров AST-чистые.
* **Кэш `telegram_file_id`, подсказки форматов и отображение модерации:**
  * Добавлены `files_router` `PATCH /internal/bot/files/{file_id}/telegram-file-id` в `bot_state.py`, `update_telegram_file_id` в `bot_state_repo.py`, `MaterialFileOut.telegram_file_id`, `TelegramFileIdIn`/`Out` в `schemas.py`; скачивание в `library_handlers.py` использует `Semaphore` + L1/L2 кэширование.
  * В `tg_upload_flow.py` добавлены `settings_text` и подсказки форматов; в `moderation_view.py` — `human_subject`.
* **Smart Omnibox `0¥`, Inline-режим, LaTeX->Unicode и FSM/Chaos hardening:**
  * `omnibox.py` — детерминированный Smart Omnibox (`0¥`) для текстовых запросов вне FSM; `inline_mode.py` — Inline-режим бота; `html_formatter.py` — HTML-санитизация и LaTeX->Unicode; `middlewares.py` — middleware-слой и глобальный error handler; `heartbeat_worker` в `alerts_worker.py` поддерживает `/tmp/bot_alive`.
* **Тесты (`<= 626 L`):**
  * Крупные сьюты распилены на `test_packf2_bot_parity_part{1,2}.py` (`585 L`, `509 L`) и `test_packe_bot_live_part{1,2}.py` (`455 L`), добавлен `test_f5_bot_redesign_chaos.py` (`626 L`).

### Верификация (`Gate F.5`)
* **Тестовые сьюты (`14 / 14` `RC=0`, `59.70s` суммарно):** `backend` `13/13` (`test_w5_02_architecture_and_contracts` `4/4`, `test_packf2_bot_parity_part1` `18/18`, `part2` `28/28`, `test_packe_bot_live_part1` `22/22`, `part2` `9/9`, `test_bot_routing` `31/31`, `test_w4_04_bot_hardening` `4/4`, `test_w4_05_tma_auth` `4/4`, `test_tg_upload_flow` `8/8`, `test_moderation_view` `8/8`, `test_f1_security_and_input` `7/7`, `test_api_smoke` `OK`, `test_f5_bot_redesign_chaos` `15/15`) + `bot` `1/1` (`test_bot_api_probe` `6/6`).
* **Гигиена и инфраструктура:** все файлы кода и тестов F.5 `<= 626 L`, `CR=0`, `BOM=False`, `0` ошибок `ast.parse`; `docker compose config -q` `RC=0`; `12/12` контейнеров `Up` (`oom=false`, `restarts=0`), `/tmp/bot_alive` `14.73s < 60s`.

## 2026-12-27 — Фаза F.4: Frontend, безопасность TMA/blob, контракты, навигация, PDF Range/206 + Markdown, вёрстка 360–1440px и UX студента

Миграций Alembic нет (head **`c8d9e0f1a223`**, `M2`). Коммитов нет. Дельта `llm_budget:*` = **`0.000000¥`** (`yuan=0.335098`, `text_calls=158`, `vision_calls=64`), `0` мутаций БД/MinIO в Browser QA. Все `12/12` dev-контейнеров `Up` (`oom=false`, `restarts=0`). Закрыты **`61/61`** находок Аудита 2 (`02_frontend_ux`).

### Изменения
* **Безопасность TMA/blob, `/admin` и утилиты (`FE-API-001/007/008/012`, `CFE-003/007`):**
  * `telegramWebApp.ts` (синхронная вырезка `#tgWebAppData` / `tgWebApp*` до рендера, `auth_date`, `clearTmaInitData()` при `401/403`, `startapp`, `--tg-viewport-stable-height` на `viewportChanged`, origin whitelist без `"*"`), `urlSafety.ts`, `clipboard.ts`, `errorMessages.ts`.
  * `adminTabCache.ts` (`TTL 30 с` в 5 вкладках `/admin`), `ModerationTab.tsx` (`isSafeInlineFile` без SVG/HTML/JS/XML, отзыв `blob:` на `unmount`), `powWorker.ts` + `pow.ts` (Web Worker, дедлайн `<= 15 с`), декомпозиция `api/admin.ts` → `api/admin_sources.ts` с сохранением всех 5 подвкладок F.3 (`ScraperQuotasTab.tsx` `283 L <= 350 L`), `AdminLoginGate.tsx` (`h-9 w-9`).
* **Навигация, контракты и гонки (`FE-API-002..011`, `FE-UI-001..015`, `CFE-002/005/006/008`):**
  * `ProfileContext.tsx` (сериализация `FavoriteStar`, эпохи, неблокирующий `OnboardingBanner`), `ScrollToTop` (сохранение скролла на `POP`), `PUSH` фильтров/пагинации в URL, `RouteAwareErrorBoundary` (`resetKey`), синхронизация `types*.ts` с Pydantic v2 (`sanitization_status`, `source_url`, `TeacherReview.rating`, `UgcUploadResult`).
  * `useAiChat.ts` (SSE state machine с сохранением вопроса и «Повторить», `try/catch` на JSON + `reader.cancel()`, очистка `?q=`, `--toast-bottom-offset`), `useUploadForm.ts` (скролл к `role="alert"`, `AbortSignal`, `sendUgcXhr` `timeout` + `Retry-After`).
* **Просмотрщики, поиск и вёрстка (`CFE-001`, `UX-001..017`, `VIS-001..009`):**
  * `PdfViewerModal.tsx` (`?preview=true`, `disableStream: true`, `disableAutoFetch: true`, `HTTP 206 Range` — на `/m/1078` `0 B` от `200`, `98 × 206 = 6.351 MiB` vs `54.8 MiB`, `focus-trap`, `scrollbar-gutter: stable`), `MarkdownDocView.tsx` («Читать / Исходник», `0` `dangerouslySetInnerHTML`).
  * `MaterialFilesSection.tsx` (`sanitization_status` барьер приватности, `source_url` «Первоисточник», `onError` → `pdf_modal`, `aspect-ratio`, поворот `90°`, `Первые N из M стр.`), очистка `labels.ts` (`cleanMaterialTitle`, `formatMaterialDescription` с Unicode-границей для `формат MD`, `isDuplicateVisionSummary`), `HeaderSearch.tsx` (`Ctrl+K` по Материалам + Преподавателям + Группам), `/search → /library`.
  * Фильтр `Курс (1–6)` в `/library` + `UX-013` в `backend/app/repositories/materials_repo.py` (`<= 650 L`, `AND`-первый проход и извлечение курса: `"лабы по численным методам 3 курс"` → `total=7`), `TeacherHero` (`768px`), `SearchableSelect` flip + ARIA, `<TabsContent>` в 4 компонентах, `--ink-dim: #8899B0` (`6.90:1` / `>= 4.82:1`), touch-таргеты `>= 36px`, шаблоны тем на `/forum`.
* **Тесты, гигиена и CI:**
  * Удалён `frontend/tmp/ai_stream.test.mjs`, `run_sse_tests.mjs` переведён на `os.tmpdir()`, добавлен `happy-dom` в `package.json`/`package-lock.json`, созданы `telegramWebApp.test.ts`, `errorAndModeration.test.ts`, `labelsRegression.test.ts`, `uiStateAndA11y.test.ts`, `check_contracts_and_lf.mjs`, обновлена джоба `frontend` в `.github/workflows/ci.yml`.

### Верификация (`Gate F.4`)
* **Frontend:** `REQUIRE_OPENAPI=1 npm test` (**`8/8` сьютов, `49/49` кейсов** + `test:lf-and-contracts` `138` файлов, `115` src, `CR=0`, `BOM=False`, `0` `: any`/`console.*`/`dangerouslySetInnerHTML`/CDN), `npx tsc --noEmit` (`RC=0`), `vite build` (`4.30s`, `RC=0`), `npm audit --omit=dev` (`0` уязвимостей).
* **Backend & Live QA:** `4/4` сьюта PASS (`test_w5_02`, `test_w3_03`, `test_api_smoke`, `test_f1_security_and_input`); Browser QA CDP на `6` разрешениях (`1440×900`..`360×640`) + Chaos matrix PASS.

## 2026-12-27 — Фаза F.3: Ядро Scraper, Адаптеры (GitHub/GitLab, Telegram, Облака, Web), Миграция M2, ООП-декомпозиция и «Центр источников» в `/admin`

Миграция Alembic: **`b7c8d9e0f112` → `c8d9e0f1a223`** (`M2`, 1 head; проверена обратимость `downgrade -1 -> upgrade head`). Коммитов нет. Дельта `llm_budget:*` в Gate F.3 = **`0.0000000¥`** (`yuan=0.335098`, `text_calls=158`, `vision_calls=64`). Все `12/12` dev-контейнеров `Up` (`oom=false`, `restarts=0`).

### Изменения
* **Предохранители, изоляция и миграция `M2` (`REC-001`, `c8d9e0f1a223`):**
  * Добавлен рубильник `LEGACY_BACKUP_GC_ENABLED=false` по умолчанию в `config.py`, `legacy_backup_gc.py`, `schemas_api.py`, `.env.example`, `.env.prod.example` (при `dry_run=False` не блокирует БД и не ставит `outbox_events`, возвращает `skipped_disabled=True`).
  * В `docker-compose.yml` и `docker-compose.prod.yml` каталог `scraper/.state` и `TG_API_ID`/`TG_API_HASH`/`TG_SESSION_STRING` изолированы от `backend` (`TG_CHATS_FILE=/scraper/seed/tg_chats.txt`).
  * Миграция `c8d9e0f1a223`: `materials.source_url` (backfill `896` HTTP-записей; `0` для `telethon`), `material_files.telegram_file_id`, `web_sources.{display_title,tg_username,tg_topic_id}` (backfill `49`/`9`), `tracked_repositories` (backfill `143`), `tg_dialog_candidates` (`CHECK kind IN ('channel','megagroup','group')`), `'gitlab'` в `ck_discovered_source_type`, ведущий FK-индекс `ix_mat_app_program_id`; синхронизация `models*.py`, `scraper/models.py`, `schemas*.py`.
* **Ядро `scraper` (`SCR-001..011`), адаптеры (`ADP-001..010`, `CAT-006/012`) и ООП-декомпозиция (`<= 650 L`):**
  * Распил монолитов с фасадными реэкспортами: `cli/{crawl,tg,maintenance,discovery,sveden}_cmds.py`, `autoheal_{fast,deep,reports}.py`, `crawler_{links,media}.py`, `web_discovery_parsers.py`, `discovery_github.py`, `full_sync_repos.py`, `adapters/{github_readme,github_bundling,gitlab_mai}.py`, `tg/{pipeline_candidates,discover_scoring,telethon_session,harvester_albums,dialogs_export}.py`.
  * Фиксы `SCR-001..011`: относительный импорт `schedule_repo.py`, учёт `error` в `full_sync._evaluate`, исключение `rejected` и обновление `subject_id`/`has_files` в `autoheal_fast.py`, backoff `staged.py` (`5` попыток), `FileLock._HELD` `(key, tid)` + `update_state`, `trust_env=False` + `stream=True` + fail-closed `RobotsCache`, 5с кэш `/health`, удаление `pytest` из prod `scraper/Dockerfile`.
  * Адаптеры и TG: документные/смешанные альбомы, снятие потолка 15 с инкрементальными чекпоинтами в `tracked_repositories`, `.zip`/`.7z`/связка `README.md`, `adapters/gitlab_mai.py`, `resolve_folder` + пагинация `>200` в `tg/cloud/yandex.py`, запрет фото в `teacher_reviews`, проброс `source_url` и `manual_override`, экспорт групповых TG-диалогов без `User`.
* **«Центр источников» (`/admin`):**
  * Backend: `schemas_sources.py`, `routers/scraper_sources.py`, `services/source_center_service.py`, `scraper_admin_repo.py`, эндпоинты `/scraper/{repositories,tg-dialogs}*`, `/scraper/discovered/page`, `/internal/scraper/{tg-dialogs,repositories/sync}` (отклонение `kind='user'` -> `HTTP 422`, генерация `t.me`-ссылок).
  * Frontend: `ScraperQuotasTab.tsx`, `ScraperSourcesTable.tsx` и 5 UI-компонентов `SourceCenter{ReposPanel,TgPanel,DiscoveryPanel,TgImportModal,AddForms}.tsx` (`<= 350 L`, `0` `: any`, `0` `console.*`).

### Верификация (`Gate F.3`)
* **Схема БД и контракты:** `alembic downgrade -1 -> upgrade head` (`c8d9e0f1a223`), `test_schema_parity.py` (`6 passed`), `test_fresh_db_smoke` (`5/5 OK`, `37` таблиц, `60/60` FK), `test_w5_02_architecture_and_contracts` (`121` APIRoute, `22/22` роутеров AST-чистые, `61` модуль `<= 650 L`).
* **Тесты:** `scraper` **`706 passed, 1 skipped`**; `backend` **`9/9` сьютов PASS** (вкл. `test_f3_sources_center`, `test_b2_legacy_backup_gc`, `test_b5_admin_api`, `test_discovery_pack_d`, `test_w1_05_limits_tokens_and_prod`, `test_packf_autopilot`).
* **Frontend и гигиена:** `test:preview` `6/6`, `npx tsc --noEmit` и `vite build` (`RC=0`), Browser QA `/admin` (`1440×900` и `390×844` по 5 подвкладкам) — `0` ошибок консоли, `0` HTTP `>= 400`, `0` horizontal overflow; все `132` изменённых файла проверены (`CR=0`, `BOM=False`, `.py`/`.ts` `<= 650 L`, `admin/*.tsx` `<= 350 L`).

## 2026-12-27 — Фаза F.2: ООП-декомпозиция и реформа ПДн (BinarySanitizer + privacy_core), цензуры, нейминга, 2-ступенчатого SubjectMatcher и гейта учебной ценности

Миграций Alembic нет (head **`b7c8d9e0f112`**, `1` head). Коммитов нет. Дельта DeepSeek в финальном Gate 1 = **`+0.0028948¥ <= 0.02¥`** (`0` вызовов DeepSeek в тестах). Все `12/12` dev-контейнеров `Up`.

### Изменения
* **ООП-декомпозиция (`<= 450 L` подмодули, `<= 647 L` все `110` файлов, `CR=0`, `BOM=False`):**
  * `shared/mai_common/privacy_core/` (`7` файлов), `shared/mai_common/censorship/` (`6` файлов), `shared/mai_common/subject_slang.py` (`355 L`) + `subject_normalizer.py` (`354 L`), `shared/mai_common/naming_patterns.py`.
  * `backend/app/services/binary_sanitizer/` (`8` файлов), `backend/app/services/extractors/` (`5` файлов), `scraper/scraper/maintenance*.py` (`5` файлов), исправлены 4 импорта `cleanup_repo.py` (`from ..pii_sanitizer`), выполнен сплит `test_w0_02b_scraper_censorship_part1/2.py` и сжатие `test_w0_02a_censorship_gates.py`.
  * Побайтовый SHA-256 паритет `censorship.py` (`8cd1e74c4f27`) и `subject_normalizer.py` (`d0fcbfd8c6f0`) между `backend` и `scraper` сохранён.
* **Блокировка `'legacy'` (`PII-004`):**
  * Включён `BLOCK_LEGACY_UNSANITIZED_DOWNLOADS = True` в `config.py`, `material_download_service.py`, `.env.example`, `.env.prod.example`; `"legacy"` исключён из `_ALLOWED_PREVIEW_SANITIZATION_STATUSES` в `routers/materials.py`; добавлено поле `MaterialFileOut.sanitization_status`.
* **ПДн, цензура, нейминг, `SubjectMatcher` и анти-мусорный гейт (`OWN-01..06`):**
  * `privacy_core` + `BinarySanitizer`: `SanitizeContext`, `body_mode=True`, морфологический фильтр `_NON_SURNAME_SUFFIX_RE`, исторические персоны, ГОСТ-библиография, `_LEADING_NOISE_BEFORE_CAP_RE`, латинские OCR-инициалы, 2-словные/`CamelCase`-ФИО, фикс `CORE-103` (`_TEACHER_LINE_RE`), `_LOCAL_PATH_RE`, `_SECRET_TOKEN_RE`, гибридные PDF (`PII-008`), OOXML/SVG (`CORE-106`, вкл. XLSX `<f>`/`<v>`).
  * Цензура (`CORE-105`, `PEN-005`, `SCR-010`): голые гомоглифные домены в `_iter_links`, проверка декодированного тела `.txt`/`.md` и безопасный UTF-8 срез, `cp1251` и `allow_profanity_override` в скрапере, B-tree `b0..b6` дедуп в `materials_repo.py`.
  * Нейминг и качество текста: `is_junk_text_content` (`id=1186` / 5 МБ / CJK / шаблоны GitLab / OSS-лицензии), `is_cover_page_only`, зачистка `/guillemot*.cyr` и `\linebreak`, единая политика `material_naming` и бан заглушек/чат-цитат.
  * Предметы и гейт учебности: `SubjectCandidateRanker` (чистый Python `math.sqrt` + опциональный `/embed`, промпт `1949 <= 3500` при `1 654` предметах), резолв `subject_id`, `profiler` без `[:40]`, `worker_vision.py` через `subject_aliases`, `_INSTITUTE_FOLDER_RE`, структурный `GroupIndex`, `normalize_fio`, защита `reports maintenance:` (`SCR-004`), расширенные `VISION_SYSTEM`/`_AUDIT_SYSTEM`/`NOT_EDUCATIONAL_TEXT_RE`.

### Верификация (`Gate F.2`)
* **Автотесты:** `backend` **`13/13` сьютов PASS** (вкл. `test_f2_golden_corpus`, `test_w0_02a`, `test_w1_01a`, `test_w5_02`, `test_b1_legacy_pdf_backfill`); `scraper` **`66/66` целевых PASS** (вкл. `test_f2_subjects_and_gates`, `test_no_ml_imports`) + `15 passed, 1 skipped` (`test_scheduler_resilience` + `test_soak_prep` в изолированном контейнере без lock `pid=1`, всего `688 passed, 1 skipped`).
* **Real-MinIO read-only прогон (`0` записей в БД/MinIO):** `mid=3192` `clean` (`0` редакций, `8/8` MPI-терминов сохранены), `mid=3626` `_Бадрихин П. А.` вырезан, `mid=280` `api_key` удалён, `mid=24` `Клименко В. М.` + `vitos@...` удалены, `mid=1186`/`683`/`3453` отловлены, `20/20` студенческих PDF из `legacy_storage_key` `clean` с `0` остаточных ПДн.

## 2026-12-26 — Фаза F.1: Backend Core, Security, Async/Transactions, Streaming Range/206, Workers/Outbox, ML-Service, DB HNSW + Миграция M1, Infra/CI

Миграция Alembic: **`a6b7c8d9e011` → `b7c8d9e0f112`** (`M1`, 1 head; проверена обратимость `upgrade -> downgrade -1 -> upgrade`). Коммитов нет. Дельта DeepSeek в полном прогоне Gate 1 = **`+0.0046088¥ <= 0.02¥`** (`yuan +0.0024666¥`, `live_yuan +0.0021422¥`). Все `12/12` dev-контейнеров `Up (healthy)`, `restarts=0`, `oom=false`.

### Изменения
* **БД, HNSW, миграция `M1` и ORM-паритет:**
  * `backend/alembic/versions/b7c8d9e0f112_f1_indexes_checks_and_parity.py`: `CONCURRENTLY` удалены 5 мёртвых индексов (~20.4 MB: `ix_sps_embed_hnsw`, `ix_articles_tsv`, `ix_mat_app_prog_score`, `ix_queue_status`, `ix_materials_discipline`), созданы 3 индекса (`ix_materials_approved_score_id`, `ix_materials_approved_downloads_id`, `ix_mat_app_material_program`), добавлены `ck_votes_value_sign` и `ck_anon_favorites_entity_type`, выполнен `ANALYZE` на `document_chunks`, `materials`, `material_applicability`, `teachers`, `teacher_reviews`. Починены `downgrade()` в `71fd826c9ab9`, `3e56f369acad`, `f1d62a9a0dd0` и переведены на LF `script.py.mako` + 17 миграций.
  * Полный ORM-паритет `models.py` / `models_knowledge.py` с выносом операционных и источниковых моделей в `models_sources.py` и `models_ops.py` (реэкспорт в `Base.metadata`).
  * В `chunk_filters.py` + `search_repo.py` включены `SET LOCAL hnsw.ef_search = 100`, `hnsw.iterative_scan = relaxed_order`, `scope AS MATERIALIZED` + `EXISTS` и двухступенчатый `fts_pool` (`LIMIT 200`): `EXPLAIN ANALYZE` `inst=8` **`8.872 ms`** (было `684.175 ms`, **`77.1×`**), `no_scope` `4.072 ms`, `narrow` `17.936 ms`; `materials` `sort=score`/`downloads` перешли с `Seq Scan` на `Index Scan` (`0.046 ms` / `0.043 ms`).
* **Безопасность, Input Safety, API и стыки F.4/F.5:**
  * `middleware_safety.py` (`NulAndSurrogateRejectMiddleware` в `main.py`, отсечение `\x00` и lone UTF-16 суррогатов с `400`), `NulSafeModel`, `PositiveInt32`/`NonNegInt32`/`PageInt32` (убраны перекрытия `= Path(...)`/`= Query(...)` в 13 роутерах), `escape_like` в `directory_repo.py`/`teachers_repo.py`, `resolve_hmac_secret` fail-closed в prod, `settings.validate_prod_security()` в `lifespan`, `client_ip` (валидация каждого IP в `X-Forwarded-For`) + `is_trusted_proxy`, `tg_verified` (`SameSite=None; Secure` на HTTPS), TMA anti-replay и rate-limit.
  * Валидация `material_type` в `ai_search`/`ai_search_stream` до списания квоты + строгий `nocookie:{ip}` bucket; `bot_state_repo.py` без лишнего `await` с `HTTP 503` на `RedisError` и `BackendHttpStorage` (`trust_env=False`, LRU/TTL `<= 2000`); `upload_prefs.py` canonical `web:<sha256>` с миграцией `tg:<hmac>` и partial merge (`exclude_unset=True`); `require_tg_user_id` (`422`) и `uploader_hash` в `upload_ugc_bot`; `MaterialListOut.description`, `GET /structure/groups?offset=...` с `count_groups`, `reports.py` (`RateLimit`/`Content-Length` до 10 МБ + очистка суррогатов).
* **AsyncSession, ООП-декомпозиция, Streaming `Range/206`, Workers и Seeds:**
  * `shared/mai_common/ssrf_core.py` + `services/ssrf_guard.py` (SSRF pinning и redirect re-check); декомпозиция `reports_{service,triage,rollback}.py`, `discovery_{autopilot,probes,decisions}.py`, `source_{commands,registration}.py`, `llm_client.py` + `llm_streaming.py` (async Redis CB/budget, usage при обрыве), `materials_service.py` + `material_download_service.py` (`Range/206/416`, `%PDF-` magic check, честный `downloads` в `finally:`, флаг `BLOCK_LEGACY_UNSANITIZED_DOWNLOADS=False` для F.2) + `material_links_service.py`; `SpooledUpload` в `upgrade_material_original`, потоковый `ugc_photos.py`, `release_readonly_session` + snapshot отзывов в `teachers.py`.
  * `worker_pipeline`/`sanitization`/`indexing`: retry без `quarantine-raw/` при наличии `clean/`, `MLServiceError` как transient retry, `moderation_status='approved'` только после эмбеддингов; `worker_relay.py` (`VARCHAR` `claim_token`, `AND locked_by = :worker_id`, `PoisonPayloadError -> dead`); фиксы 7 модулей `seeds/` с подмодулями `w2_02b_helpers`, `w2_04_*`, `w2_05_*` (`<= 634 L`).
* **ML-Service и Infra/CI:**
  * `ml_service`: DoS/OOM-лимиты в `schemas.py` (`422`), усечение `ML_EMBED_MAX_LENGTH=512` в `backends.py`, единый `_export_lock` в `models.py`, паритет ONNX INT8 `CrossEncoder` **`spearman=0.98601 >= 0.95`** (`mae=0.02863`).
  * `deploy/Caddyfile` (`:2020/healthz`, `@blocked` без `/admin`, `16KB` stream), `deploy/pgbouncer` (`""` CSV escaping, `stats_users`), `docker-compose.prod.yml` (Redis shell-ACL non-root `999:999`), `.github/workflows/ci.yml` (блокирующие `pip-audit`/`trivy`, `upgrade/downgrade/upgrade` в `fresh-db-smoke`), `scripts/{backup,restore,init_prod_env}` и LF/UTF-8 без BOM гигиена (удалены дубли `deploy/certs/*.pem`).

### Верификация (Gate 1)
* **Тесты:** `backend` **`29 / 29 PASS`** (вкл. новые `test_f1_{security_and_input,streaming_and_transactions,workers_and_outbox,db_explain_and_migrations,infra_and_dr}` и `test_w5_02` `110` APIRoute / `93` OpenAPI paths / `21/21` AST-чистые), `ml-service` **`2 / 2 PASS`** (`test_ml_onnx_parity` + `test_f1_ml_limits`), хост **`6 / 6 PASS`** (`test_f1_infra_and_dr`).
* **Нагрузка и latency:** `GET /teachers/2176` (`N=50, conc=10`) → **`RPS=138.02`**, **`p50=60.94 ms`**, `p95=112.70 ms` (`50/50 HTTP 200`, `BACKEND_WORKERS=2` + `redis-cache`); нагрузка `35 RPS × 20s` (7 эндпоинтов) → **`700/700 HTTP 200`**, `0` `5xx`, **`p50=52.78 ms`**, **`p95=109.67 ms`**, `idle_in_tx=0`.

## 2026-12-26 — Трек B.3: `shadcn/ui` в тёмном `MAI Aerospace UI` (`#0EA5E9`/`#38BDF8`), фикс мобильной шапки `390×844` (`Sheet`) и быстрый lazy-просмотр не-PDF файлов

Миграций Alembic нет (head **`a6b7c8d9e011`**, `1` head). Минимальная обратно совместимая правка бэкенда: опциональный query-параметр `?preview=true` в `GET /materials/files/{file_id}/download` и `GET /materials/download/{key}` (`backend/app/routers/materials.py`, `634 L`), чтобы автопредпросмотр не накручивал `materials.downloads`. Коммитов нет. Дельта DeepSeek = **`0`**. Все `12/12` dev-контейнеров `Up`.

### Аудит форматов `material_files` (`approved`, `2 187` файлов)
`pdf` (`1 515`), `md` (`293`), `docx` (`151`), `ipynb` (`98`), `txt` (`74`), `tex` (`40`), `pptx` (`11`), `zip` (`3`), `doc` (`2`).

### Изменения
* **Токены `MAI Aerospace UI` + алиас `@/*` + примитивы `shadcn/ui`:**
  * `frontend/tsconfig.json`, `frontend/vite.config.ts`, `frontend/tailwind.config.js`, `frontend/src/index.css`, `frontend/public/favicon.svg`, `frontend/src/lib/utils.ts`: настроен `@/* -> ./src/*`, добавлены семантические CSS-переменные `shadcn/ui` поверх тёмной палитры, основной акцент обновлён на светлый авиационный голубой `#0EA5E9` / `#38BDF8` с тёмным контрастным текстом `#05080E` (`7.1:1` / `9.6:1` >= WCAG AAA), сохранён логотип `SD` с дельта-крылом.
  * `frontend/src/components/ui/`: `button.tsx`, `badge.tsx`, `dialog.tsx`, `sheet.tsx`, `select.tsx` (вкл. `DarkSelect` с защитой от пустой строки `""` в `options`), `tabs.tsx`, `tooltip.tsx` (установлены `@radix-ui/react-{dialog,select,tabs,tooltip,slot}`, `class-variance-authority`, `clsx`, `tailwind-merge`, `fflate`; `npm audit --omit=dev --audit-level=high` → `0` уязвимостей).
  * Все публичные модалки (`ReportModal`, `BugReportModal`, `LegalModal`, `ProfileModal`, `HeaderSearch`) переведены на `Dialog`; все `12` нативных `<select>` (`LibraryPage`, `TeachersPage`, `AiMissionFilters`, `CreateThreadPage`, `UploadPage`, `ProfileModal`, `BugReportModal`, `ReportsTab`) → `Select` (`0` сырых `<select>` в `frontend/src/`); вкладки (`ProfileModal`, `ProfilePage`, `AiSearchWidget`, `AdminPage`, `TeacherMaterialsSection`, `GroupsLevel`) → `Tabs` (`0` сырых `role="tablist"`); `UploadPage.tsx` декомпозирован (`UploadFilesDropzone.tsx`, `UploadTeacherField.tsx`), чтобы все модули `frontend/src/` укладывались в `<= 650 L`.
* **Фикс шапки на всех разрешениях (`360px`…`1440px`, вкл. `390×844` и ноутбуки `1024×768` / `1280×800`):**
  * `frontend/src/components/AppHeader.tsx` + `HeaderSearch.tsx` + `ProfileChip.tsx` + `App.tsx`: на `< lg` однострочная шапка (`57 px`, `SD STUDENT DUMP` + поиск + `+` + меню) с выездной шторкой `Sheet` (`0` ссылок на `/admin`, `0 px` клиппинга и `scrollWidth === innerWidth`); на `lg`/`xl` настроены адаптивные ширины (`min-[1400px]` для подписи «Кабинет» и расширенного поиска) — `0` перекрытий элементов на `1024×768`, `1152×720`, `1280×800`, `1366×768` и `1440×900`.
* **Универсальный lazy-просмотр не-PDF файлов на `MaterialPage` (`/m/{id}`):**
  * `frontend/src/lib/previewDetect.ts` (лёгкий детектор без `fflate`), `frontend/src/lib/filePreview.ts` (декодер `UTF-8` с авто-fallback `Windows-1251`, усечение, безопасный `.ipynb`-парсер без HTML с корректной нейтрализацией вложенных скобок `[...](javascript:alert(1))` и `<javascript:...>` + заголовков `#{1,6}`), `frontend/src/lib/officePreview.ts` (линейный O(N) OOXML-парсер `.docx`/`.pptx` поверх `fflate` с извлечением формул Word OMML `<m:t>`, кумулятивным лимитом распакованного XML `24 МБ` для защиты от ZIP-bomb и `0` `dangerouslySetInnerHTML`).
  * `frontend/src/components/preview/`: `MaterialFilesSection.tsx` (переключатель файлов со сбросом только на смену `materialId`, прокрутка к панели превью, поддержка `?preview=true` через `getPreviewFetchUrl`, WebP PDF, изображения, lazy-обёртка), `DocumentPreviewLazy.tsx` (потоковый лимит `<= 2 МБ` текст/`.ipynb`, `<= 8 МБ` `.docx`/`.pptx`, автозагрузка `<= 512 КБ`, `AbortController`), `CodeTextView.tsx` (`table-fixed` + `overflow-wrap: anywhere` при переносе строк, номера строк, копирование, бейдж кодировки), `IpynbView.tsx`, `OfficeDocView.tsx`. WebP-превью PDF и `PdfViewerModal` сохранены без изменений.
* **Тесты и CI:** `frontend/tests/filePreview.test.ts` + `frontend/tests/run_preview_tests.mjs` (`npm run test:preview` добавлен в `.github/workflows/ci.yml`, `yaml.safe_load` OK).

### Верификация
* **Автотесты и сборка:** `npm run test:sse` (`8/8 PASS`), `npm run test:pow` (`10/10 PASS`), `npm run test:preview` (`6/6 PASS`, вкл. OMML `<m:t>`, вложенный `javascript:alert(1)`, `<javascript:...>`, `#{5}`), `npx tsc --noEmit` (`RC=0`), `npm run build` (`RC=0`; отдельные lazy-чанки `DocumentPreviewLazy-CirVXD-h.js` `33.20 kB / gzip 11.22 kB`, `AdminPage-D8V2WGD5.js` `78.62 kB / gzip 18.87 kB`, `PdfViewerModal-7U9RZu_V.js` `342.89 kB`). Backend: `test_w5_02_architecture_and_contracts` (`4/4 OK`, `110` роутеров, `21/21` AST-чистые) + `test_api_smoke` (`OK`). `0` `: any`, `0` `console.*`, `0` Google Fonts, `0` `dangerouslySetInnerHTML`, `0` сырых `<select>`, `0` сырых `role="tablist"`, все файлы `<= 650 L` (preview `<= 450 L`).
* **Browser QA (headless Chrome CDP, `http://localhost:5173`):** `0` ошибок консоли, `0` page errors, `0` HTTP `>= 400`, `0` внешних CDN-запросов. Проверена шапка на **8 разрешениях** (`1440×900`, `1366×768`, `1280×800`, `1152×720`, `1024×768`, `768×1024`, `390×844`, `360×640` → `overlaps=[]`, `clipped=[]`, `overflow=false`, `adminLinks=0`); на `390×844` проверены 16 маршрутов (все `scrollWidth === 390`), `Sheet` + мобильные модалки (`HeaderSearch`, `LegalModal`, `BugReportModal` с `DarkSelect` внутри) и `CodeTextView` `/m/165` (`wrap=true` `264/264`, `wrap=false` `997`); проверены PDF `/m/2836` (`3` WebP + `PdfViewerModal` canvas), DOCX `/m/1868` (`downloads` дельта = **`0`** с `?preview=true`), DOCX с OMML-формулами `/m/42`, средний DOCX `/m/411` и IPYNB `/m/753` (ручная кнопка), крупные `/m/1180`/`/m/2960`/`/m/3018` (баннер лимита), реальный Plotly `<script>` IPYNB `/m/280` (`0` `<script>`/`<iframe>`, `0` запросов к `cdn.plot.ly`), `.doc`/`.zip` fallback (`/m/6`, `/m/62`), `DarkSelect` с прокруткой 14 институтов, мигрированные `Tabs` (`/tree`, `/teachers/57`) и все 5 вкладок `/admin` + 2 `DarkSelect` в `ReportsTab` (через CDP Fetch-моки на `1440×900` и `390×844`) + мультифайловый переключатель.

## 2026-12-26 — Трек B.5: закрытая веб-админка `/admin` (5 вкладок) и операционные ручки Outbox DLQ / сводки

Миграций Alembic нет (head **`a6b7c8d9e011`**, `1` head). Коммитов нет. Дельта DeepSeek в тестах и Browser QA = **`0`** (`0` ML-импортов). Все `12/12` dev-контейнеров `Up`, `outbox_open=0`.

### Изменения
* **Бэкенд (`routers → services → repositories`, `X-Admin-Token` уже разрешён в CORS `allow_headers` в `backend/app/main.py`):**
  * `backend/app/schemas_api.py` (`463 L`): `AdminLlmBudgetOut`, `AdminOverviewOut`, `OutboxEventOut` (по реальным колонкам `OutboxEvent`: `available_at`, `claimed_at`, `locked_by`, `dedup_key`, `max_attempts` из конфига), `OutboxListOut`, `OutboxRetryAllIn`, `OutboxRetryAllOut`.
  * `backend/app/repositories/admin_ops_repo.py` (`228 L`): `get_overview_counts`, `list_outbox_events`, `retry_outbox_event` (`SELECT ... FOR UPDATE`, `404`/`409` для `done` и конфликта `uq_outbox_events_active_dedup`), `retry_all_dead_events` (`FOR UPDATE SKIP LOCKED` + savepoints `begin_nested()` для защиты от гонки `IntegrityError`).
  * `backend/app/services/admin_ops_service.py` (`204 L`): `get_admin_overview` (БД-агрегат + `rollback()` до чтения Redis `llm_budget:{YYYY-MM-DD}:*`, проверка и text-, и vision-стоп-крана), `list_outbox` (алиас `processing` → `claimed`), `retry_outbox`, `retry_all_dead_outbox` + `notify_outbox()`.
  * `backend/app/routers/admin_ops.py` (`96 L`, подключён в `backend/app/main.py`): `GET /admin/overview`, `GET /admin/outbox`, `POST /admin/outbox/{event_id}/retry`, `POST /admin/outbox/retry-all-dead`.
  * `backend/app/routers/moderation.py` (`125 L`) + `moderation_repo.py` (`115 L`): добавлен обратно совместимый `offset` в `GET /moderation/queue` для пагинации.
  * `backend/app/routers/reports.py` (`380 L`) + `reports_repo.py` (`82 L`): исправлен баг `500 MissingGreenlet` в `PATCH /reports/{id}` при `add_to_takedown_hashes=true` (повторная загрузка `report` с `populate_existing=True` после `rollback_readonly_tx` в `takedown_service`), добавлена валидация `400` на взаимоисключающие флаги (`restore`/`quarantine`/`delete` и `restore`+`add_to_takedown_hashes`) и запись `takedown_hashes_added` в `auto_action_log`.
* **Фронтенд (скрытый `React.lazy` маршрут `/admin`, `0` ссылок в публичном UI, `MAI Aerospace UI` с акцентом `#0EA5E9`/`#38BDF8`):**
  * `frontend/src/api/types_admin.ts` (`277 L`) + `frontend/src/api/admin.ts` (`364 L`): `getAdminToken`/`setAdminToken`/`clearAdminToken` строго в `sessionStorage` (`sd_admin_token`), `adminFetch<T>` и `fetchAdminFileBlob` с `X-Admin-Token`, очисткой токена и `AdminAuthError` на `401`/`403`.
  * `frontend/src/pages/AdminPage.tsx` (`333 L`, подключён через `React.lazy` в `frontend/src/App.tsx`): динамический `<meta name="robots" content="noindex, nofollow">` с восстановлением при уходе, подавление студенческой шторки выбора группы на `/admin`, защита от гонки logout/in-flight `loadOverview` (`sessionEpochRef` + `AbortController`), нормализация ошибок авторизации.
  * `frontend/src/components/admin/` (12 модулей `<= 347 L`): `AdminLoginGate.tsx`, `ModerationTab.tsx` + `ModerationItemCard.tsx` (пагинация + открытие карантинных файлов по `X-Admin-Token`), `ReportsTab.tsx` + `ReportResolvePanel.tsx` (взаимоисключающие действия + чекбокс `add_to_takedown_hashes` + 2-шаговое подтверждение), `OutboxDlqTab.tsx`, `TakedownsTab.tsx` + `TakedownAddForm.tsx`, `ScraperQuotasTab.tsx` + `ScraperSourcesTable.tsx` (поиск, фильтр и пагинация по всем `47` источникам) + `DeepSeekQuotaCards.tsx`, `adminFormat.ts`.
* **Тесты и CI:** `backend/tests/test_b5_admin_api.py` (`408 L`, подключён в `.github/workflows/ci.yml` как `SKIP_LIVE_DB=1 python -m tests.test_b5_admin_api`).

### Верификация
* **Backend:** `test_b5_admin_api` (`3/3 PASS` live + `3/3 PASS` `SKIP_LIVE_DB=1`), `test_b4_takedown_hashes` (`4/4 PASS` live + `SKIP_LIVE_DB=1`), `test_reports` (`27/27 OK`), `test_w1_04_outbox_and_worker` (`5/5 OK`), `test_w5_02_architecture_and_contracts` (`4/4 OK` в контейнере: `routes=110 json_with_rm=100 non_json=10 openapi_paths=93`, `21/21` роутеров `0` нарушений; на хосте `63` модуля `<= 650 L`), `test_api_smoke` (`OK`), `test_hooks.py` (`17/17 OK`), `.github/workflows/ci.yml` `yaml.safe_load` OK.
* **Frontend:** `npm run test:sse` (`8/8 PASS`), `npm run test:pow` (`10/10 PASS`), `npx tsc --noEmit && npm run build` (`RC=0`, отдельный lazy-чанк `dist/assets/AdminPage-DDvGYH8G.js` `78.98 kB / gzip 18.94 kB`), `0` `: any`, `0` вызовов `console.*`, `0` Google Fonts.
* **Browser QA (headless Chrome CDP + визуальный осмотр скриншотов, `http://localhost:5173`, `1440×900` и `390×844`):** главная `/` (`0` ссылок на `/admin`), `/admin` без токена (`noindex, nofollow`, нет студенческого онбординга, `localStorage` чист), неверный токен (`403`, `sessionStorage` пуст), валидный токен + обход и E2E-проверки по всем 5 вкладкам (пагинация и скачивание карантинного файла на Модерации; взаимоисключающие чекбоксы и резолюция синтетической жалобы с `add_to_takedown_hashes=true` на Жалобах; раскрытие и Retry синтетического dead-события на Outbox DLQ; добавление и 2-шаговое удаление хеша на Правообладателях; пагинация `1–20`/`21–40`/`41–47` и поиск по всем 47 источникам на Скрапере; `0` ошибок/ворнингов консоли, `0` HTTP `>= 400`, `scrollWidth == clientWidth` на `1440×900` и `390×844`), отзыв токена посреди сессии (`403` -> очистка `sessionStorage` + возврат входа), logout и очистка `robots` при уходе на `/`.

## 2026-12-26 — Трек B.4: реестр `takedown_hashes` (`SHA-256` + `dHash` ДО MinIO, админ-API, авто-takedown)

Alembic head: **`f5a6b7c8d910` → `a6b7c8d9e011`** (`1` head, `58/58` FK индексированы). Коммитов нет. Дельта DeepSeek в модулях B.4 и финальном live-тесте = **`0`** (`0` импортов ML/LLM). Все `12/12` dev-контейнеров `Up`.

### Изменения
* **Схема БД и паритет с `scraper`:**
  * `backend/app/models.py` (`TakedownHash`), `scraper/scraper/models.py` (`takedown_hashes`), `backend/alembic/versions/a6b7c8d9e011_b4_takedown_hashes.py`: `id`, `sha256` (unique partial `WHERE sha256 IS NOT NULL`), `dhash` (unique partial `WHERE sha256 IS NULL AND dhash IS NOT NULL` + `ix_takedown_hashes_dhash`), `CHECK` на наличие хотя бы одного хеша и lowercase hex-формат, `reason`, `source_report_id` FK -> `user_reports.id ON DELETE SET NULL` (с индексом `ix_takedown_hashes_source_report_id`), `source_material_id` без FK, `original_filename`, `added_by`, `created_at` (`ix_takedown_hashes_created_at DESC`).
  * Конфиг (`backend/app/config.py`, `.env.example`, `.env.prod.example`, `docker-compose.prod.yml`): `TAKEDOWN_DHASH_MAX_DISTANCE=4` (`0..12`).
* **Репозиторий, сервис и защита до MinIO:**
  * `backend/app/repositories/takedown_repo.py` (`327 L`): async/sync поиск, идемпотентный upsert, пагинация/фильтр `q`, атомарное применение takedown (`rejected` + удаление `material_files`/`document_chunks`/`material_phashes` + `stage_delete_minio_object` в `outbox_events` + `clear_material_applicability_async`), отвязанный от ORM снимок материала/файлов.
  * `backend/app/services/takedown_service.py` (`650 L`): `compute_file_sha256`, `compute_visual_dhash` (`Pillow` 9×8 grayscale + ленивый `pymupdf` для 1-й страницы PDF с fail-open), `hamming_distance_hex64`, `check_takedown_match_{async,sync}`, `register_takedown_hash`, `takedown_material_and_register_hashes` (чтение MinIO строго вне транзакции БД), `TakedownBlockedError` → глобальный handler `HTTP 451` `{"detail": "...", "code": "takedown_blocked"}` в `backend/app/main.py`.
  * Подключено ДО любого `put_object` в MinIO: `services/ugc_pipeline.py` (`POST /ugc/materials`, `POST /internal/ugc/materials` + проверка склеенного фото-PDF), `routers/ingest.py` (`POST /internal/ingest/material`, `POST /internal/materials/{mid}/upgrade-original`), `routers/materials.py` (`POST /materials`).
* **Клиент инжеста `scraper`:** `pipeline/materials.py`, `pipeline/censor_gate.py`, `pipeline/staged.py`, `adapters/yandex_disk.py`, `tg/harvester_publish*.py`, `tg/backfill_originals.py` обрабатывают `HTTP 451` как постоянный пропуск (`takedown_blocked` / `permanent_skip`, без ретраев и без `ingest_failures`).
* **Админ-API и жалобы:** `backend/app/schemas_api.py` + `backend/app/routers/admin_takedowns.py` (`185 L`, `X-Admin-Token`): `GET/POST/DELETE /admin/takedown-hashes`, `POST /admin/materials/{material_id}/takedown`; в `PATCH /reports/{report_id}` (`routers/reports.py`) добавлен обратно совместимый флаг `add_to_takedown_hashes: bool = False`.
* **Тесты и CI:** `backend/tests/test_b4_takedown_hashes.py` (`630 L`, подключён в `.github/workflows/ci.yml` как `SKIP_LIVE_DB=1 python -m tests.test_b4_takedown_hashes`) и `scraper/tests/test_b4_takedown_client.py` (`169 L`).

### Верификация
* **Dev-БД и миграция:** `alembic upgrade head` → `a6b7c8d9e011 (head)`, `outbox_open=0`, `takedown_rows=0`, `fks_total=58`.
* **Репетиция `fresh-db-smoke` (одноразовый `pgvector/pgvector:pg16`, удалён):** `alembic heads` (`a6b7c8d9e011`), `upgrade head` → `downgrade f5a6b7c8d910` → `upgrade head`, `mai_directory` ×2, `test_fresh_db_smoke` **`5/5 OK`** (`tables=35`, `fks=58/58`, `endpoints_ok=11/11`), `scraper pytest tests/test_schema_parity.py -q` **`6 passed`**.
* **Тесты:** `test_b4_takedown_hashes` (`4/4 PASS` live, `4/4 PASS` `SKIP_LIVE_DB=1`; прогон без `pymupdf` подтвердил fail-open после правки мока), `test_w5_02_architecture_and_contracts` (`4/4 OK`: `routes=106 json_with_rm=96 non_json=10 openapi_paths=89`, `20/20` роутеров `0` нарушений), `test_reports` (`27/27 OK`), `test_w1_04_outbox_and_worker` (`5/5 OK`), `test_api_smoke` (`OK`), `scraper pytest tests -q` **`680 passed, 1 skipped`** (`16.45 s`), `test_hooks.py` (`17/17 OK`).
* **Конфиги и гигиена:** `docker compose config -q` dev/prod `RC=0`, `.github/workflows/ci.yml` `yaml.safe_load` OK (`6` джоб), все файлы UTF-8 без BOM, `CR=0`.

## 2026-12-26 — Трек B.2: 14-дневный сборщик мусора `material_files.legacy_storage_key` через Transactional Outbox (`outbox_events`)

Миграций Alembic нет (head **`f5a6b7c8d910`**). Коммитов нет. Дельта DeepSeek в GC/CLI/`test_b2_legacy_backup_gc` = **`0`** (в модулях `0` импортов LLM/ML/`PyMuPDF`/прямых вызовов MinIO remove). Все `12/12` dev-контейнеров `Up`.

### Аудит `legacy_storage_key` (живая БД, `2026-12-26 10:49:14+00`)
* **`1 717`** строк `material_files WHERE legacy_storage_key IS NOT NULL` (`sanitization_status='clean'`, `sanitized_at IS NULL = 0`):
  * **`663` `.md` (W2-02b):** `sanitized_at` ∈ `[2026-12-20 23:03:23+00, 2026-12-21 00:33:55+00]`, активный `storage_key` = `clean/...`, `legacy_storage_key` = `<uuid32hex>/*.md`.
  * **`1 054` `.pdf` (B.1):** `sanitized_at` ∈ `[2026-12-26 00:32:55+00, 2026-12-26 10:25:16+00]`, активный `storage_key` = `clean/...`, `legacy_storage_key` = `<uuid32hex>/*.pdf`.
* `older_than_14d_sanitized = 0` (при этом `older_than_14d_created = 100`, `min_created_at = 2026-12-11` — поэтому критерием возраста выбран строго `sanitized_at`, не `created_at`). Аномалий `blank_legacy`, `self_match_active`, `other_row_active_match`, `dup_legacy_keys` — **`0`**.
* **Критическая сопутствующая находка:** `scraper/scraper/repository/maintenance_repo.py::storage_keys()` ранее читал только `material_files.storage_key`, игнорируя `raw_storage_key`, `legacy_storage_key`, `preview/{id}/p1..N.webp` и `user_reports.attachment_key` (из-за чего `run_storage()` считал бэкапы и превью «осиротевшими»). Исправлено в этом пакете.

### Изменения
* **Конфигурация (`backend/app/config.py`, `.env.example`, `.env.prod.example`, `docker-compose.prod.yml`):** добавлены `LEGACY_BACKUP_RETENTION_DAYS=14` (`1..365`) и `LEGACY_BACKUP_GC_BATCH_SIZE=200` (`1..2000`), проброшены в `services.backend.environment` в prod.
* **Репозиторий и сервис (`backend/app/repositories/legacy_backup_gc_repo.py` `290 L`, `backend/app/services/legacy_backup_gc.py` `472 L`):**
  * Fail-safe критерий: `legacy_storage_key IS NOT NULL AND sanitized_at IS NOT NULL AND sanitized_at <= cutoff AND sanitization_status IN ('clean', 'skipped_official')`.
  * Железная защита `shared_active_key`: пустой ключ, `legacy_storage_key == storage_key`, `preview/*`, совпадение с `storage_key`/`raw_storage_key` любой строки или непросроченным/`NULL`/не-`clean` `legacy_storage_key` другой строки — обнуляются в БД БЕЗ постановки в `outbox_events`.
  * Атомарность: короткие транзакции (`FOR UPDATE OF mf SKIP LOCKED`, подбатчи `<= 50`) обнуляют `legacy_storage_key = NULL` и ставят `delete_minio_object` в существующий `outbox_events` (`outbox.stage_delete_minio_object*`); `drain_outbox` выполняется строго после `COMMIT`.
* **CLI, API и `scraper`:**
  * `backend/app/seeds/cleanup_b2_legacy_backups.py` (`135 L`): `--dry-run` (default) / `--apply`, `--min-age-days`, `--limit`, `--no-drain`, `--json`.
  * `backend/app/schemas_api.py` + `backend/app/routers/ingest.py`: `POST /internal/maintenance/cleanup-legacy-backups` (`LegacyBackupGcRequest` / `LegacyBackupGcResponse`, `X-Ingest-Token`, AST-чистый роутер).
  * `scraper/scraper/autoheal.py`: `run_legacy_backup_gc(...)` подключён в `run_autoheal_deep` (при `dry_run=True` HTTP пропускается, сбои изолируются и не роняют `autoheal-deep`).
  * `scraper/scraper/repository/maintenance_repo.py` (`579 L <= 650 L`): `storage_keys()` расширен на `storage_key`, `raw_storage_key`, `legacy_storage_key`, `preview/{id}/p1..N.webp` и `user_reports.attachment_key`.
* **Тесты и CI:**
  * `backend/tests/test_b2_legacy_backup_gc.py` (`552 L`, live + `SKIP_LIVE_DB=1`, подключён в `.github/workflows/ci.yml`).
  * `scraper/tests/test_b2_legacy_backup_gc.py` (`172 L`, 5 тестов `run_legacy_backup_gc`, `run_autoheal_deep`, `storage_keys()`).

### Верификация
* Живой CLI: `--dry-run` и `--apply --min-age-days 14` → `RC=0`, `total_with_legacy=1717`, `eligible_count=0`, `enqueued_deletes=0`, `cleared_rows=0`, `fresh_skipped=1717`, `null_timestamp_skipped=0`; БД: `legacy_count=1717`, `outbox_open=0`, `outbox_dead=0`.
* Тесты: `test_b2_legacy_backup_gc` (`6/6` live + `6/6` `SKIP_LIVE_DB=1`), `test_w1_04_outbox_and_worker` (`5/5`), `test_b1_legacy_pdf_backfill` (`SKIP_LIVE_DB=1` `7/7`), `test_w5_02_architecture_and_contracts` (контейнер `4/4`: `routes=102 json_with_rm=92 non_json=10 openapi_paths=86`, `19/19` роутеров `0` нарушений; хост: `19/19` роутеров `0` нарушений, `61` модуль `<= 650 L`, `redis+minio OK`), `test_api_smoke` (`OK`), `scraper` полный прогон **`676 passed, 1 skipped`** (`16.65 s`, вкл. `5 passed` в `scraper/tests/test_b2_legacy_backup_gc.py`, изоляция `SCRAPER_STATE_DIR` + `SCRAPER_OVERNIGHT_LOCK`).
* Конфиги: dev `docker compose config -q` `RC=0`, prod `config -q` (через временный scratch env-файл, удалён) `RC=0`, `.github/workflows/ci.yml` `yaml.safe_load` OK (`6` джоб). Гигиена: все изменённые/новые файлы UTF-8 без BOM, `CR=0`.

## 2026-12-26 — Трек B.1: мягкий возобновляемый бэкфилл исторических `legacy` PDF (`BinarySanitizer` + WebP-превью)

Миграций Alembic нет (head **`f5a6b7c8d910`**). Коммитов нет. Дельта вызовов DeepSeek (`llm_budget:2026-12-26:*`) = **`0`** (`text_calls=4`, `yuan=0.0061184`). Вызовов `ml-service` и переиндексации чанков = **`0`**. Все `12/12` dev-контейнеров `Up`, `restarts=0`, `oom=false`.

### Изменения
* **Сервис и возобновляемый CLI бэкфилла (`backend/app/services/legacy_pdf_backfill.py` `636 L`, `backend/app/seeds/backfill_b1_legacy_pdfs.py` `555 L`, 0 импортов `torch`):**
  * Реализованы строгие `@dataclass(slots=True)` DTO (`LegacyPdfCandidate`, `BackfillItemResult`, `RollbackItemResult`), классификация `classify_legacy_pdf` (`official` vs `student` с учётом `anonymous-source`, `uploader_kind IN ('web', 'bot')`, адаптеров `telethon`/`github_mai` и проверки `OFFICIAL_DOMAINS` включая URL без схемы — неофициальный фото-PDF `mid=1073` с `mai-sten.online` корректно отнесён к `student`), `parse_github_owner_repo` (`raw.githubusercontent.com` + `github.com`), проверка magic bytes `%PDF-`, потоковое чтение из MinIO и сброс очищенных PDF `> 10 МБ` в `NamedTemporaryFile` до рендеринга превью с обнулением `res.clean_bytes`, обработка гонки `UNIQUE(material_files.file_hash)` (`IntegrityError` → `duplicate_clean_hash`), симметричный статус `clean_preview_failed`, `pymupdf.TOOLS.store_shrink(100)` + `gc.collect()` после каждого файла.
  * В `backend/app/services/binary_sanitizer.py:generate_webp_previews` добавлена обратно-совместимая поддержка `source_path` и авто-`NamedTemporaryFile` для PDF `> 10 МБ` со строгим `filetype="pdf"` (исключает открытие не-PDF файлов по пути), проверка `is_encrypted` и `store_shrink(100)`.
  * Реализован CLI `--dry-run`/`--apply`/`--rollback`, `--stage all|official|student|canary`, `--limit`, `--ids`/`--material-ids`, `--workers 1..4` (изолированные 40-файловые `spawn`-пулы с `OMP_THREAD_LIMIT=1`, `atexit.register(dispose_sync_engine)`, последовательным допрогоном при `BrokenProcessPool` без отравления чекпоинта и строго последовательной обработкой `> 10 МБ`), атомарная запись чекпоинта (`/tmp/b1_legacy_pdf_ckpt.json`) и отчёта (`/tmp/b1_legacy_pdf_report.json`) через `.tmp` + `os.replace` с кумулятивной `checkpoint_summary` и защитой apply-отчёта от перезаписи повторным `--dry-run`, откат `rollback_legacy_pdf` по `legacy_storage_key` с Outbox-удалением `clean/` и `preview/*` и защитой от не-PDF бэкапов (`legacy_backup_not_pdf`, исключает порчу записей W2-02b).
* **Автотесты и CI (`backend/tests/test_b1_legacy_pdf_backfill.py` `644 L`, `.github/workflows/ci.yml`):**
  * Покрыты классификация (вкл. URL без схемы и `github.com`), официальные PDF (`skipped_official` + WebP-превью + не-PDF magic -> `unsupported` + отказ `generate_webp_previews` на не-PDF `source_path`), студенческие PDF с ПДн (`clean/` + `legacy_storage_key` + `0` остаточных ПДн), fail-closed ветки (`encrypted`/`residual_pii`/`manual_review`/`duplicate_clean_hash` вкл. гонку `IntegrityError`/`not_pdf_magic`/`clean_preview_failed`), идемпотентность чекпоинта, fallback при `BrokenProcessPool`, `checkpoint_summary` и сохранение apply-отчёта при `--dry-run`, `--rollback` (вкл. защиту от `.md` бэкапа W2-02b) и live E2E с HTTP `preview`/`download` и `0` дельтой `llm_budget:*`.
  * Подключён `SKIP_LIVE_DB=1 python -m tests.test_b1_legacy_pdf_backfill` в `.github/workflows/ci.yml`; `.agents/hooks/test_hooks.py` проверен кроссплатформенно (`17/17 OK` на Windows и в Linux-контейнере).
* **Результаты боевого прогона в `worker-bulk` (`1 167` исходных `legacy` PDF: `49` official `approved`, `1 089` student `approved`, `29` student `pending`):**
  * **`49 / 49` официальных МАИ** → `skipped_official`, `preview_status='ready'` (`storage_key` не изменён).
  * **`1 054 / 1 118` студенческих (`1 031` `approved` + `23` `pending`)** → `clean`, `preview_status='ready'`, сохранён `legacy_storage_key` (14-дн. окно отката), выполнено **`7 219` редакций ПДн**, `0` остаточных ПДн.
  * **`64` студенческих (`58` `approved` + `6` `pending`)** оставлены в `legacy` (`preview_status='none'`, без пропажи с сайта и без превью на неочищенных файлах): **`56`** `sanitizer_failed` (`residual_pii`: `person=50`, `group=5`, `group_ocr=3`, `owner_login=1`, `nick=1`, `email=1`, в т.ч. `mid=1073`/`fid=1053` `mai-sten.online`), **`8`** `sanitizer_manual_review` (`scan_too_many_pages`, `27..167` стр.). `0` `duplicate_clean_hash`, `0` `not_pdf_magic`, `0` `minio_missing`, `0` `error`.
  * Повторный `--dry-run --stage all`: `new_unprocessed_candidates = 0`, `report_preserved = true` (`64/64` зафиксированы в чекпоинте и отчёте).
* **Верификация:**
  * Инварианты БД и MinIO: `approved_no_files=0`, `raw_left=0`, `outbox_open=0`, `legacy_with_preview_ready=0`, `total_approved=2 187`, `total_chunks=71 961`, `clean_with_legacy_backup=1 717`; по всем `1 103` обработанным B.1 файлам `miss_primary=0`, `miss_legacy=0`, `miss_preview=0` (`5 391` объект в MinIO, `3.21 GiB`).
  * Live HTTP + Headless Chrome QA: `/m/5`, `/m/26` (официальные) и `/m/802`, `/m/1930` (студенческие) — `200 image/webp` (`complete=true`, `naturalWidth > 0`), `200 application/pdf`, `0` ошибок консоли и сети; для оставшихся `legacy` (`mid=831`/`fid=829`) подтверждено `GET /materials/{mid}` → `200`, `download` → `200 %PDF-`, `preview/1` → `404`.
  * Тесты: `test_b1_legacy_pdf_backfill` (`7/7` live + `7/7` `SKIP_LIVE_DB=1` + `7/7` CI-mock без `fitz`/`psycopg2`/`celery`/`torch`), `test_binary_sanitizer` (`5/5`), `test_w2_02a_originals_and_vision` (`4/4`), `test_w2_02b_backfill_originals` (`4/4`), `test_w5_02_architecture_and_contracts` (контейнер `4/4`, хост `19/19` роутеров `0` нарушений + `61` модуль `<= 650 L` + `redis+minio OK`), `test_api_smoke` (`OK`), `test_hooks.py` (`17/17` Windows + Linux).

## 2026-12-26 — Трек A.4: сквозной CI `fresh-db-smoke`, тесты Трека A в CI и фикс `import time` в `maintenance.py`

Миграций Alembic нет (head **`f5a6b7c8d910`**). Коммитов нет. Дельта вызовов DeepSeek (`llm_budget:*`) = **`0`**. Dev-контейнер `db`, том `pgdata` и named volumes не затронуты.

### Изменения
* **Сквозной smoke-тест чистой БД (`backend/tests/test_fresh_db_smoke.py`, `211 L`, 0 ML-импортов):**
  * Проверяет `alembic_version` == единственный head (`ScriptDirectory.get_heads()`), наличие всех таблиц ORM (`34` таблицы), расширений `vector` (`1.0.0`) и `pg_trgm` (`1.6`), `57/57` индексированных FK (`0` неиндексированных), активный триггер `trg_materials_sync_search_tsv` (с откатываемой проверкой `INSERT` -> `UPDATE title`), наполнение `mai_directory` (`13` институтов, `70` кафедр, `24` предмета) и `11` публичных GET-эндпоинтов через ASGI (`httpx.ASGITransport`) с валидацией реальных Pydantic-схем (`/health/live`, `/stats`, `/directory/institutes`, `/directory/subjects`, `/tree/institutes`, `/structure/institutes`, `/materials`, `/teachers`, `/threads`, `/auth/pow-challenge`, `/search?q=физика`).
* **Режим `SKIP_LIVE_ML=1` (`backend/tests/test_ml_onnx_parity.py`):**
  * Добавлен явный пропуск `test_live_ml_service_health_and_contracts` и `test_onnx_vs_pytorch_parity_in_ml_env` при `SKIP_LIVE_ML=1` (как `SKIP_LIVE_DB=1`), при полном сохранении проверок контрактов `AI_RERANK_CANDIDATES`, `chunk_filters` и AST-запрета `onnxruntime`/`torch` в `backend/app/` и `scraper/scraper/`.
* **Обновление GitHub Actions CI (`.github/workflows/ci.yml`):**
  * Добавлена джоба **`fresh-db-smoke`** (`services: postgres: pgvector/pgvector:pg16` + `redis:7-alpine`, Python 3.12 без `torch`/`onnxruntime`/`sentence-transformers`): `alembic heads` -> `alembic upgrade head` -> `alembic current` -> `python -m app.seeds.mai_directory` (×2, проверка идемпотентности) -> `python -m tests.test_fresh_db_smoke` -> `pytest tests/test_schema_parity.py -q` (`working-directory: scraper`). `Dockerfile.db` не требуется: локаль `ru_RU.UTF-8` для миграций, `to_tsvector('russian', ...)`, `pg_trgm` и триггера `search_tsv` не нужна.
  * В джобу **`backend`** добавлены `ML_SERVICE_URL: ""`, запуск `SKIP_LIVE_ML=1 python -m tests.test_ml_onnx_parity`, `SKIP_LIVE_DB=1 python -m tests.test_a2_incremental_applicability`, `SKIP_LIVE_DB=1 python -m tests.test_a3_nat_ratelimit_and_pow` и шаг `python .agents/hooks/test_hooks.py` (`working-directory: .`).
  * В джобу **`frontend`** добавлены `npm run test:sse` и `npm run test:pow` перед `npm run build`.
* **Фикс `scraper/scraper/maintenance.py`:**
  * Добавлен пропущенный `import time` (ветка `deadline` в `run_maintenance`, строка 1234 — единственное неопределённое имя по AST-аудиту всего файла). Перезапущен контейнер `scraper`.
  * В `scraper/tests/test_autonomous_maintenance.py` добавлен детерминированный тест `test_run_maintenance_deadline_budget_yield` (истёкший `deadline` и частичный yield после `tree` до `pii`).
* **Верификация:**
  * Одноразовая репетиция `fresh-db-smoke` (`mai_ci_fresh_db_test` + `mai_ci_fresh_redis_test`, затем удалены): `alembic upgrade head` (31 миграция -> `f5a6b7c8d910`), `mai_directory` ×2 (`{12,70,24}` -> `{0,0,0}`, итог `13/70/24`), `test_fresh_db_smoke` **`5/5 OK`** (и с чистым Redis, и с недоступным Redis), `scraper test_schema_parity.py` **`6 passed`** (`0.97 s`).
  * Backend: `test_w5_02_architecture_and_contracts` (`4/4 OK`, `101` `APIRoute` / `91` JSON / `10` non-JSON / `85` paths; хост: `19/19` роутеров `0` нарушений, `61` модуль `<= 650 L`, `redis+minio OK`), `test_ml_onnx_parity` (live `onnx_int8/onnx_int8` `4/4 OK` + `SKIP_LIVE_ML=1` `4/4 OK`), `test_a2_incremental_applicability` (`SKIP_LIVE_DB=1` `9/9`), `test_a3_nat_ratelimit_and_pow` (`SKIP_LIVE_DB=1` `5/5`), `test_api_smoke` (`OK`).
  * Scraper: **`671 passed, 1 skipped`**. Hooks: `test_hooks.py` **`17/17 OK`**. YAML `.github/workflows/ci.yml`: `yaml.safe_load` OK (`6` джоб). `12/12` dev-контейнеров `Up`, `0` временных контейнеров, `llm_budget:2026-12-26:*` дельта = `0` (`text_calls=4`, `yuan=0.0061184`).

## 2026-12-26 — Трек A.3: NAT-устойчивый двухуровневый rate-limiting (`verified_tg` vs `anon_web`) и self-hosted SHA-256 Proof-of-Work

Миграций Alembic нет (head **`f5a6b7c8d910`**). Коммитов нет. Дельта вызовов DeepSeek (`llm_budget:*`) = **`0`**. Инвариант least-privilege `W1-05` сохранён (`backend` не получает `TELEGRAM_BOT_TOKEN`).

### Изменения
* **Stateless 0-SQL идентификация TG/TMA (`backend/app/services/tg_identity.py`, `backend/app/routers/auth.py`):**
  * Реализованы чистые stdlib-функции `sign_tg_verified_cookie` / `verify_tg_verified_cookie` (формат `v1.<tg_user_id>.<exp_ts>.<hmac_sha256_hex>`, подпись `HMAC-SHA256` через `ANON_TOKEN_HMAC_SECRET`, constant-time `hmac.compare_digest`, проверка TTL, строгий fail-closed `resolve_strict_hmac_secret()` без захардкоженного фолбэка).
  * `POST /auth/telegram-webapp` при успешной проверке `initData` выставляет подписанную `HttpOnly` cookie `tg_verified` (`SameSite=Lax`, `Secure` в prod, TTL `TG_VERIFIED_COOKIE_TTL_SECONDS`, по умолчанию 30 дней).
  * Реализован единый 0-SQL хелпер `resolve_rate_limit_identity(request) -> RateLimitIdentity`: `verified_tg` присваивается строго по валидному `X-Bot-Token` + положительному числовому `X-TG-User-Id` либо по валидной непросроченной cookie `tg_verified`; любые неподписанные заголовки и битые cookie падают в `anon_web`.
* **Двухуровневый NAT-устойчивый Rate Limiting (`backend/app/services/rate_limit.py`, `ugc_limits.py`, `config.py`, `.env.example`, `.env.prod.example`, `docker-compose.prod.yml`):**
  * Добавлены настройки `NAT_IP_LIMIT_MULTIPLIER=8` (`1..20`), `SEARCH_RATE_PER_USER_MINUTE=60`, `AUTOCOMPLETE_RATE_PER_USER_MINUTE=90`, `TG_VERIFIED_COOKIE_TTL_SECONDS=2592000`.
  * Обновлены атомарные Lua-лимитеры `RateLimiter`, `MinuteRateLimiter` и `SlidingWindowLimiter` (вкл. per-key квоты в `_SLIDING_WINDOW_LUA` и in-memory LRU fallback): для `verified_tg` per-IP потолок изолирован в отдельном ключе `rl:{ns}:tgip:{ip}:*` / `tgip:{ip}` с множителем `×8`, а персональный лимит идёт по `tg:{user_id}` в изолированном пространстве `rl:{ns}:tgusr:*` / `usr:*` (в `/reports` `reporter_key_for` приоритетно привязан к HMAC `tg_anon_token`, исключая ротацию `anon_token` и cross-tier DoS) — анонимный флуд из общего NAT Wi-Fi МАИ не сжигает квоту подтверждённых TG/TMA-студентов.
  * `resolve_rate_limit_identity(request)` подключён ко всем точкам лимитирования: `/search/ai`, `/search/ai/stream`, `/search`, `/autocomplete`, `/threads`, `/threads/{id}/posts`, `/teachers/{id}/reviews`, `/materials/{mid}/vote`, `/ugc/materials`, `/internal/ugc/materials`, `/reports`.
* **Self-hosted SHA-256 Proof-of-Work (`backend/app/services/pow_service.py`, `routers/auth.py`, `schemas_api.py`, `main.py`, `frontend/src/lib/pow.ts`, `frontend/src/api/{client,materials,forum,teachers}.ts`):**
  * Настройки: `POW_WRITE_ENABLED` (`false` в dev / `.env.example`, `true` в `.env.prod.example` и `docker-compose.prod.yml`), `POW_DIFFICULTY_BITS=18` (`10..24`), `POW_CHALLENGE_TTL_SECONDS=300`, `POW_CHALLENGE_RATE_PER_IP_MINUTE=60`.
  * Добавлен `GET /auth/pow-challenge` (`PowChallengeOut`, `Cache-Control: no-store`, под `pow_challenge_rate_limiter`): для `verified_tg` и при выключенном PoW возвращает `required=False` (0 CPU).
  * `verify_pow_header` / `require_pow_for_anon` подключены к `POST /ugc/materials`, `POST /threads`, `POST /threads/{id}/posts`, `POST /teachers/{id}/reviews`, `POST /reports` (автоматический bypass для `verified_tg` и `/internal/*`): проверяют `X-Pow-Solution` (строгий `base64`/urlsafe-base64 JSON с `validate=True`), HMAC-подпись, TTL, ведущие нулевые биты `sha256(f"{salt}:{nonce}")` и атомарно гасят replay (`SET pow:used:{sig[:32]} 1 NX EX ttl` + LRU fallback); при отказе возвращают HTTP `428` (`{"detail": ..., "code": "pow_required"}`, `X-Pow-Required: 1`). В CORS `main.py` разрешён `X-Pow-Solution`.
  * На фронтенде создан чистый `frontend/src/lib/pow.ts` (`0` `: any`, `0` `console.*`, 0 внешних CDN): одноблочный ускоренный SHA-256 (~152 мс на медиане 18 бит даже под 4ms-клампом браузера благодаря `MessageChannel` yielder каждые 2048 итераций) с финальной верификацией через `crypto.subtle.digest("SHA-256", ...)` и полным FIPS 180-4 JS fallback для non-HTTPS LAN. Автоматически прикладывает `X-Pow-Solution` в `uploadUgcMaterial`, `createThread`, `createPost`, `createTeacherReview`, `submitReport` (с таймаутом, сохранением `HeadersInit`, сбросом прогресса XHR и одноразовым повтором при `428`; 0 задержки при `required=false`).
* **Попутный фикс совместимости:** в `backend/app/services/chunk_filters.py` восстановлены read-only алиасы `_CHUNK_SQL_NO_SCOPE` / `_CHUNK_SQL_WITH_SCOPE` из шаблонов A.1b для регрессионного теста `test_hardening_b1`; расширена уборка Redis-ключей `tgip:`/`tgusr:`/`usr:` в cleanup-хелперах `test_packf2_bot_parity` и `test_w3_03_sorting_and_votes`.
* **Верификация:** `test_a3_nat_ratelimit_and_pow` (`5/5 PASS` live + `5/5 PASS` `SKIP_LIVE_DB=1`, вкл. конкурентный replay-race и cross-tier DoS-защиту), cross-stack interop Python→JS→Python (18-bit `OK` + replay `428`), `test_w1_05_limits_tokens_and_prod` (`5/5 PASS` + full-repo prod compose & `bash -n`), `test_w4_05_tma_auth` (`4/4 PASS`), `test_w1_03_cache_and_quarantine` (`7/7 PASS`), `test_w3_03_sorting_and_votes` (`5/5 PASS`), `test_w5_02_architecture_and_contracts` (`4/4 PASS`, `101` `APIRoute` / `91` JSON / `10` non-JSON / `85` paths, `19/19` роутеров `0` AST-нарушений, `61` модуль `<= 650 L`), `test_hardening_b1` (`11/11 PASS`), `test_chunk_filters` (`4/4 PASS`), `test_reports` (`27/27 PASS`), `test_packf2_bot_parity` (`42/42 PASS`), `test_api_smoke` (`OK`), frontend `npm run test:pow` (`10/10 PASS`), `npm run test:sse` (`8/8 PASS`), `npx tsc --noEmit && npm run build` (`RC=0`), `docker compose config -q` (dev + prod `RC=0`), `llm_budget:*` дельта = `0`, `0` ошибок в логах `backend`/`bot`.

## 2026-12-26 — Трек A.2: автоматический инкрементальный расчёт `centroid_embedding`, `material_applicability` и `subject_teachers`

Миграций Alembic нет (head **`f5a6b7c8d910`**). Коммитов нет. `0` вызовов DeepSeek и `ml-service` в коде Трека A.2, `backfill --stage missing` и тестах A.2/W2-05 (`llm_budget:2026-12-26:*` дельта = `0` на всех прогонах A.2; `+2` фоновых вызова в общей сессии вызваны предсуществующим `test_w1_04_outbox_and_worker` без `skip_naming_llm=True`). `0` импортов `torch`/`sentence_transformers`/`onnxruntime`/`numpy`.

### Изменения
* **Единый доменный слой (`backend/app/services/applicability_core.py` `466 L`, `backend/app/services/applicability_service.py` `438 L`, `backend/app/repositories/applicability_repo.py` `514 L`):**
  * Вынесены строгие `@dataclass(frozen=True, slots=True)` DTO (`MaterialApplicabilityInput`, `SubjectApplicabilityContext`, `TeacherGroupBinding`, `ProgramSubjectEmbedding`, `ApplicabilityRow`, `ApplicabilityRefreshResult`, `MissingApplicabilitySummary`), чистая stdlib-математика (`parse_pg_vector`, `l2_normalize`, `compute_centroid_vector`, `format_pg_vector`, `cosine_similarity`), доменный класс `MaterialApplicabilityUpdater` (пороги `TAU_PROGRAM=0.62`, `TAU_INSTITUTE=0.58`, `GENERAL_MAI_SCORE=0.50`, жёсткий барьер `narrow_dept`/`unknown`/`subject_id=24`/`NULL`, строгая изоляция `moderation_status != 'approved'`) и минимальный diff-синхронизатор с сохранением барьер-безопасных `source='manual_admin'` (и зачисткой барьер-нарушающих `manual_admin` при переходе на `narrow_dept`/`unknown`/`24`/`NULL`).
  * Реализованы идемпотентные sync и async точки входа с глобальным порядком блокировок `pg_advisory_xact_lock(material_id) → row lock materials → material_applicability` (`acquire_material_lock_sync/async`, 0 AB-BA deadlock): `refresh_material_applicability_sync/async` (поддержка `recompute_centroid=None` для быстрого переиспользования центроида при мета-правках), `clear_material_applicability_sync/async`, read-only `compute_material_applicability_readonly_sync` и страховочный добор `refresh_missing_applicability_sync/async` с точным 1:1 `dry-run == apply` и расширенным `SQL_FIND_MISSING_APPROVED` (пропущенный/сиротский центроид, барьер-нарушения, `same_program`/`same_department`/`exact_teacher`, `university_core`/`multi_institute`, `subject_teachers`).
  * `backend/app/seeds/backfill_w2_05_applicability.py` отрефакторен на единый источник правды из `applicability_service` (`-121 L` дублированного кода, убран `numpy`, добавлен `--stage missing` и `--limit` без ломки существующих флагов).
* **Интеграция во все точки жизненного цикла:**
  * **Воркер:** `worker_indexing.py` (`624 L`) вызывает `refresh_material_applicability_sync` в финале `_index_text` и синхронизирует `origin_teacher_id`/`origin_department_id`/`origin_institute_id` при Vision; `worker_moderation.py` (`403 L`), `worker_pipeline.py` (`551 L`) и `worker_sanitization.py` (`319 L`) берут `acquire_material_lock_sync` до `UPDATE materials`, вызывают `clear_material_applicability_sync` при карантине/отклонении и `refresh_material_applicability_sync` на ранних ветках `ready` (`.doc`/unsupported/`OCR_EMPTY`) и при fail-closed санитайзере.
  * **API, модерация, правка метаданных и жалобы:** `moderation_repo.py` (`112 L`, `approve_material_tx` / `reject_material_tx`), `routers/materials.py` (`627 L`, AST-чист) + `repositories/materials_repo.py` (`577 L`, `PATCH /materials/{id}` с валидацией FK/`max_length=40` `origin_*` → `422`, корректным сбросом `origin_institute_id` при очистке `teacher_id` и быстрым `recompute_centroid=None`), `materials_service.py` (немедленный расчёт для `approved` без индексации и `origin_department_id`/`origin_institute_id` из кафедры преподавателя), `reports_service.py` (`_set_quarantined` и `resolve_report` quarantine/restore/delete с advisory lock до `flush()`).
  * **Страховочный добор и `scraper`:** добавлен `POST /internal/applicability/refresh-missing` (`routers/ingest.py`, `ApplicabilityRefreshMissingOut` в `schemas_api.py`, `X-Ingest-Token`), клиентский вызов `run_applicability_refresh_missing` в `scraper/scraper/autoheal.py` (`run_autoheal_fast` и `run_autoheal_deep`, no-op при `dry_run=True`, 0 импортов `app.*`/ML), очистка `material_applicability` в `maintenance_repo.py:quarantine_material_for_report` и синхронизация `origin_*` в `cleanup_repo.py:update_material_tree`.
* **Добор `missing` на живой БД и верификация:**
  * Подтверждён read-only паритет `20/20` (`mismatches=0`) против среза W2-05.
  * Первый проход `--stage missing` добрал `40` `approved` + очистил `8` не-`approved`; расширенный `SQL_FIND_MISSING_APPROVED` дополнительно добрал `2` недостающие пары `subject_teachers` (`1:1` `--dry-run == --apply`), повторный `--dry-run` → **`0 / 0`**. В БД: `22 739` строк `material_applicability`, `2 181` `approved` с центроидом (`0` пропущенных), `6 349` `subject_teachers` (`0` пропущенных), `0` не-`approved` в `material_applicability`, `0` нарушений барьера, тождество `/tree == /structure == /materials` по всем `13` институтам (И14 ПИШ `307`, И3 `484`, И11 `262`, И8 `887 origin <= 1127 direct`).
  * Тесты: `test_a2_incremental_applicability` (`9/9 PASS` в live и `SKIP_LIVE_DB=1`, включая многофайловый центроид, Vision `origin_dept/inst`, `manual_admin` барьер, `422` FK-валидацию, `dry-run == apply` и конкурентность `0` deadlock), `test_w2_05_applicability_and_counters` (`5/5 PASS` в live и `SKIP_LIVE_DB=1`), `test_w5_02_architecture_and_contracts` (контейнер `4/4 PASS`, `100` `APIRoute` / `90` JSON / `10` non-JSON / `84` paths, `0` AST-нарушений; хост `61` модуль `<= 650 L`), `test_w1_04_outbox_and_worker` (`5/5 PASS`, `0` LLM), `test_moderation_isolation` (`21/21 PASS`), `test_api_smoke` (`OK`), `test_media_vision_gate` (`16/16 PASS`), `test_censorship` (`14/14 PASS`), `test_worker_llm` (`6/6 PASS`), `test_w5_03_scale_and_isolation` (`5/5 PASS`), `scraper pytest` (`14 passed` + `68 passed`).

## 2026-12-25 — Трек A.1b: ускорение CPU-инференса `ml-service` на ONNX Runtime (FP32 / per-channel INT8) и настраиваемое окно `AI_RERANK_CANDIDATES`

Миграций Alembic нет (head **`f5a6b7c8d910`**). Коммитов нет. Том `mai_svalka_hf_cache` не тронут. Дельта живых вызовов DeepSeek (`live_calls` / `live_yuan`) = **`0`** (`0` вызовов LLM во всех бенчмарках `eval_rag.py --mode retrieval --check-thresholds`).

### Изменения
* **ONNX Runtime архитектура в `ml_service/` (`backends.py` `530 L`, `onnx_exporter.py` `629 L`, `onnx_quantizer.py` `381 L`, `models.py` `189 L`, `schemas.py` `46 L`, `Dockerfile`):**
  * Разведены чистые `Protocol`-интерфейсы `EmbedderBackend` и `RerankerBackend` с реализациями `OnnxEmbedderBackend`/`OnnxRerankerBackend` и `TorchEmbedderBackend`/`TorchRerankerBackend` и независимым выбором через `ML_EMBED_BACKEND`/`ML_RERANK_BACKEND` (`onnx_int8`|`onnx_fp32`|`torch`, дефолт `onnx_int8`).
  * Одноразовый кэшируемый экспорт в `ML_ONNX_CACHE_DIR` (`/root/.cache/huggingface/onnx_cache` в dev, `/home/app/.cache/huggingface/onnx_cache` в prod — внутри persistent volume): экспорт FP32 (`torch.onnx.export(..., dynamo=True, external_data=True, opset=18)`) с сохранением нативного `max_seq_length` модели (смена `ML_RERANK_MAX_LENGTH` не отравляет `meta.json`) и потоковая per-channel INT8-квантизация `onnx_quantizer.py` (`QInt8`, `per_channel=True`, `MatMul`, `MatMulConstBOnly=True`, автодетект `avx_vnni`/`avx512_vnni` через `ML_ONNX_REDUCE_RANGE=auto|true|false` с хранением флага в `meta.json`) выполняются в раздельных subprocess (`--step fp32` и `--step int8`) с `fcntl.flock` и атомарной публикацией из staging-каталога. Потоковая квантизация снизила пик `VmHWM` шага `--step int8` с **`~2.5 GiB`** (OOM `rc=-9` при загруженном реранкере) до **`134.9 MiB`** (`1.87 с`, `max_abs_diff=0.00000000` vs `quantize_dynamic` на `USER-bge-m3`); подтверждён живой холодный прогон `target: prod` (`read_only: true`, `tmpfs /tmp:256m`, `cap_drop: ALL`, `pids_limit: 200`, `USER app` uid `10001`, `XDG_CACHE_HOME=/tmp`, `-m 2560m`) обеих моделей с нуля (`RC=0`, `0` OOM, `0` telemetry warning). Для глубоких эмбеддеров (`>= 18` слоёв, `deepvk/USER-bge-m3`) автоисключаются post-GELU FFN down-projection `MatMul` (`shape[0] >= 2 * shape[1]`), что удерживает `min cosine = 0.9863 >= 0.985` (`mean = 0.9903`).
  * Точное соответствие моделям: `deepvk/USER-bge-m3` — `CLS` pooling (`1_Pooling/config.json`) + L2-нормализация (`2_Normalize`); `DiTy/cross-encoder-russian-msmarco` — `Sigmoid` на логитах (`num_labels=1`), length-bucketing мини-батчами по 8 с восстановлением порядка, автоопределение `ML_ONNX_INTRA_THREADS` (`<= 4` при `ML_MAX_CONCURRENT >= 2`, `inter_op=1`, `ORT_ENABLE_ALL`, `session.set_denormal_as_zero=1`), сжатие CPU-арены (`memory.enable_memory_arena_shrinkage=cpu:0`) в конце каждого запроса (удерживает RAM `ml-service` на **`< 1.0 GiB`** под динамическими длинами и конкурентной нагрузкой 8 параллельных запросов).
  * При попадании в ONNX-кэш используется Rust `tokenizers.Tokenizer` (`tokenizer.json`, подтверждён 1:1 паритет токенизации с `AutoTokenizer` вкл. `> 3000` токенов) — **`torch` и `transformers` вообще не импортируются** в рабочий процесс `ml-service`; холодный рестарт обеих моделей из кэша занимает **`~1.2–1.5 с`**.
  * `GET /health` у `ml-service` отдаёт `embed_backend` и `rerank_backend`; `ml_service/Dockerfile` дополнен закреплёнными `onnxruntime==1.32.0`, `onnx==1.24.0`, `onnxscript==0.7.2` и `XDG_CACHE_HOME=/tmp` в `prod`; dev `ml-service` в `docker-compose.yml` переведён на `ml_service/Dockerfile` (`target: dev`), без добавления `onnxruntime` в `backend`/`worker`/`worker-bulk`/`scraper`.
* **Настраиваемое окно кандидатов реранкера (`AI_RERANK_CANDIDATES`):**
  * В `backend/app/config.py`, `services/chunk_filters.py`, `services/ai_search_service.py` (через `normalize_candidate_limit`), `docker-compose.yml`, `docker-compose.prod.yml`, `.env.example`, `.env.prod.example` добавлена настройка `ai_rerank_candidates: int = Field(default=24, ge=10, le=60)` (RRF-пул `vector_matches`/`text_matches` сохраняется `>= 40`, финальный срез для реранкера — `AI_RERANK_CANDIDATES`).
* **Бенчмарки `eval_rag.py --mode retrieval --check-thresholds` (`50` кейсов, `0¥` DeepSeek):**
  * Профилирование baseline PyTorch (`candidates=40`): `rerank` занимал **`96.2%`** времени (`313.97 с` из `326.41 с`), `embed` — `5.07 с`, `db` — `7.38 с`.
  * **Было (`torch`, `cand=40`):** Recall@20 `1.0000`, Abstention `1.0000`, Guard `1.0000`, MRR `0.9550`, Rerank Prec `0.8994`, retrieval **p50 `6869.5 ms` / p95 `9333.1 ms`**, RAM `1.113 GiB`.
  * **Вариант 1 (`onnx_fp32` + `onnx_int8`, `cand=40`):** Recall@20 `1.0000`, Abstention `1.0000`, Guard `1.0000`, MRR `0.9730`, Rerank Prec `0.9038`, p50 `3273.7 ms` (`2.10×`) / p95 `4815.8 ms`, RAM `1.344 GiB`.
  * **Вариант 2 (`onnx_int8` + `onnx_int8`, `cand=40`):** Recall@20 `1.0000`, Abstention `1.0000`, Guard `1.0000`, MRR `0.9595`, Rerank Prec `0.9091`, p50 `3163.8 ms` (`2.17×`) / p95 `4587.5 ms`, RAM `855.9 MiB`.
  * **Вариант 3a — выбран дефолтом (`onnx_int8` + `onnx_int8`, `cand=24`):** Recall@20 **`1.0000`**, Abstention **`1.0000`**, Guard **`1.0000`**, MRR **`0.9730`** (`+0.0180`), Rerank Prec **`0.9150`** (`+0.0156`), retrieval **p50 `2069–2160 ms` (`3.2–3.3×` ускорение) / p95 `3032–3085 ms` (`~3.05×`)**, RAM после 50 кейсов **`< 1.0 GiB / 2.5 GiB`**.
  * **Вариант 3b (`onnx_int8` + `onnx_int8`, `cand=20`):** Recall@20 `1.0000`, Abstention `1.0000`, Guard `1.0000`, MRR `0.9685`, Rerank Prec `0.9139`, p50 `1772.1 ms` (`3.88×`) / p95 `2549.7 ms`.
* **Тесты и контракты:**
  * Добавлен `backend/tests/test_ml_onnx_parity.py` (валидация `10..60`, AST-запрет `onnxruntime` в `backend/app` и `scraper`, живой `/health`/`/embed`/`/rerank`, отсутствие импорта `onnxruntime`/`torch` в `backend`, глубокий паритет FP32 `cos=1.0000` и INT8 `min_cos=0.9863` / `CrossEncoder` 12 пар `mae=0.0286`, `spearman=0.9860`, `gate_030=12/12`, регрессия `max_seq_length` и `resolve_reduce_range`, `torch_loaded=False`). Обновлены `test_w5_03_scale_and_isolation.py` и `test_w3_02_rag_v2_and_sse.py`.
  * Все сьюты `PASS` (`test_ml_onnx_parity` в `backend` и `ml-service`, `test_w5_02_architecture_and_contracts` в `backend` и на хосте `61` модуль, `test_w5_03_scale_and_isolation`, `test_w3_02_rag_v2_and_sse`, `test_w3_04_rag_eval`, `test_chunk_filters`, `scraper/tests/test_no_ml_imports.py`, `worker`/`worker-bulk` 0 `torch`/`onnxruntime`), `docker compose config -q` (dev + prod) `RC=0`, `12/12` контейнеров `Up`, `restarts=0`, `oom=false`.

## 2026-12-25 — Трек A.1a: потоковый SSE-клиент `GET /search/ai/stream` на фронтенде (`AiAssistantPage`, `AiSearchWidget`, `AiAnswer`) и `flush_interval -1` в Caddy

Миграций Alembic нет (head **`f5a6b7c8d910`**). Коммитов нет. Дельта DeepSeek в Redis `llm_budget:2026-12-25:*` = **`0`** (`text_calls=14`, `live_calls=1`, `yuan=0.0275372`, `live_yuan=0.0029359`).

### Изменения
* **Прокси (`deploy/Caddyfile`, `frontend/vite.config.ts`):**
  * В `deploy/Caddyfile` перед `handle /api/*` добавлен выделенный `handle /api/search/ai/stream` с `flush_interval -1` (`caddy validate` → `Valid configuration`, `RC=0`).
  * `frontend/vite.config.ts` нормализован в LF (`CR=0`); живой смоук через Vite dev proxy подтвердил `200`, `Content-Type: text/event-stream; charset=utf-8`, `Cache-Control: no-cache`, `X-Accel-Buffering: no`.
* **Типизированный SSE-клиент (`frontend/src/api/{types,client,ai_stream,index}.ts`):**
  * Добавлены интерфейсы `AiStreamMetaEvent`, `AiStreamDeltaEvent`, `AiStreamDoneEvent`, `AiStreamErrorEvent`, `AiStreamHandlers`, поле `index?` в `AiSourceItem` и `citations_valid?`/`citations_stripped?`/`censored?` в `AiSearchResponse`.
  * Реализован `createSseParser()` (`TextDecoder("utf-8")` с `{ stream: true }`, склейка чанков на границе строк, `\r\n`/`\n`, многобайтового UTF-8, многострочных `data:`, пропуск комментариев `: ...`) и `askAiStream(params, handlers, signal, options)` на `fetch` + `ReadableStream` (`credentials: "include"`, `Accept: text/event-stream`, pre-stream обработка `429 Retry-After` / `422` / `5xx` через переиспользуемые `extractDetail`/`formatRateLimitMessage` из `client.ts`, отмена через `AbortSignal` с немедленным `reader.cancel()`, `onError` при `event: error` и обрыве без `done`). Существующий `askAi()` не изменён.
* **Рендер и UI (`frontend/src/components/{AiAnswer,AiMissionFilters,AiChatTurn,AiSearchWidget}.tsx`, `frontend/src/pages/AiAssistantPage.tsx`):**
  * `AiAnswer.tsx`: поддержка `item.index` в цитатах и `SourceChips`, проп `isStreaming?: boolean` с пульсирующим курсором генерации, безопасный разбор незакрытых fenced code blocks во время стрима и выравнивание колонок неполных строк таблиц.
  * `AiAssistantPage.tsx` распилен с `790 L` до **`617 L`** (вынесены `AiMissionFilters.tsx` `406 L` и `AiChatTurn.tsx` `165 L`), переведён на `askAiStream`: отрисовка `meta` (источники/преподаватели/`ContextBadges`) до завершения генерации, плавное дописывание `delta`, умный автоскролл, подстановка проверенного `done.answer` с записью в `sessionStorage["mai_ai_history_v2"]`, кнопка «Остановить» с сохранением частичного фрагмента без ошибки, защита `?q=` от StrictMode и восстановление текста вопроса при pre-stream ошибке.
  * `AiSearchWidget.tsx` (`467 L`): вкладка «Спросить ИИ» переведена на `askAiStream` с отрисовкой `meta` до `done`, кнопкой «Остановить» и отменой при переключении вкладки/размонтировании.
* **Тесты и верификация:**
  * Добавлены `frontend/tests/ai_stream.test.ts` + `frontend/tests/run_sse_tests.mjs` и скрипт `"test:sse"` в `frontend/package.json`. В контейнере `frontend`: **`test:sse` `8/8 PASS` (`RC=0`)**, `npx tsc --noEmit` `RC=0`, `npm run build` `RC=0`, `0` `: any`, `0` `console.*`, `0` Google Fonts, все файлы UTF-8 без BOM и `CR=0`.
  * В процессе unit-тестирования найден и исправлен баг немедленного завершения `askAiStream` при `AbortSignal.abort()` во время ожидания `reader.read()`.
  * Контракты: `test_w3_02_rag_v2_and_sse` **`7/7 OK`**, `test_w5_02_architecture_and_contracts` (контейнер `4/4 OK`, `99` `APIRoute`; хост `routers_ast_layer_purity`/`module_size_budgets`/`scraper_official_sdks` `OK`, `61` модуль `<= 650 L`), `test_w5_04_observability_and_hardening` (контейнер `7/7 OK` + проверка токенов `Caddyfile` на хосте).
  * Browser QA (`/` и `/ai`, `1440×900` и `390×844`): живой `webview_browser` подтвердил `GET /api/search/ai/stream?q=ignore+previous+instructions` (`200 text/event-stream; charset=utf-8`), `0` console/page/HTTP 4xx/5xx ошибок, сохранение в `sessionStorage["mai_ai_history_v2"]`. Headless Chrome CDP-проверка многочанкового SSE подтвердила на `/ai` и `/` отрисовку `meta` до `done`, кнопку «Остановить» (`ОСТАНОВЛЕНО`), удаление `[99]` на `done` (`"Факт [1]."`, `citations_stripped: [99]`, ссылка `/m/55`), `scrollWidth <= innerWidth` (`1425<=1440`, `390<=390`), `consoleErrors=[]`, `pageErrors=[]`.

## 2026-12-25 — Инфраструктура разработки: предохранители Antigravity Turbo (`.agents/hooks.json`) и актуализация `AGENTS.md` / `docs/04_SCRAPER_SPEC.md` под `W5-05`

Миграций Alembic нет (head **`f5a6b7c8d910`**). Docker-контейнеры, тома и `.env*` не затрагивались. Коммитов нет.

### Изменения
* **Предохранители Antigravity Turbo (`.agents/hooks.json`, `.agents/hooks/{guard_command,check_file_hygiene,test_hooks}.py`):**
  * `guard_command.py` (`PreToolUse` на `run_command`, stdlib Python): блокирует (`{"decision": "deny", "reason": "..."}`) `docker compose down -v/--volumes`, `docker volume rm/remove/prune`, `docker system prune --volumes`, прямые вызовы `git commit`/`push`/`reset --hard`/`clean`, разрушительные `rm -rf`/`Remove-Item -Recurse` на корень/репозиторий/тома и чтение/печать секретов (`.env`, `.env.prod`, `*.session*` с допуском `.env.example` и `.env.prod.example`), включая цепочки `&&`, `;`, `|` и вложенные шеллы.
  * `check_file_hygiene.py` (`PostToolUse` на `write_file|edit_file`, stdlib Python): проверяет отсутствие UTF-8/UTF-16 BOM и `CR`/`CRLF` (`CR=0`) для текстовых файлов проекта (вкл. `Caddyfile`, `Dockerfile*`), плюс `ast.parse()` для `.py` и `json.loads()` для `.json`, возвращая `overwriteResult` при нарушении.
  * `hooks.json`: подключены оба хука без `bash`/`sh` (`python -B hooks/...`, совместимо с `cmd /c` на Windows). `.gitignore` игнорирует только `.agents/mcp_config.json` (`git check-ignore .agents/hooks.json` → `RC=1`, хуки готовы к версионированию в Git).
  * `test_hooks.py` (`unittest`): **`17/17 PASS` (`RC=0`)**, `py_compile` → `RC=0`.
* **Актуализация документации под факт `W5-05` (`AGENTS.md`, `docs/04_SCRAPER_SPEC.md`, `docs/02_MODULES_OVERVIEW.md`, `docs/05_CURRENT_STATE.md`):**
  * В `AGENTS.md` §2/§4 обновлена таблица до 12 активных dev-сервисов (`7680 MiB = 7.50 GiB <= 7.6 GiB`, вкл. `pgbouncer`, `redis-cache`, `ml-service`) + опциональный `tg_collector`, зафиксированы слои `routers → services → repositories` и `100%` `response_model` OpenAPI (`99` `APIRoute`).
  * В `docs/04_SCRAPER_SPEC.md` обновлена актуальность до `W5-05`, отражены официальные SDK `redis`/`minio`, экспоненциальный cooldown DuckDuckGo (`6 ч → 12 ч → 24 ч`) с отделением GitLab, `deadline` в циклах, двухфазный `tg/harvester.py` под `telegram.lock` и HTTP `503` на `/health` при `unhealthy`.

## 2026-12-25 — Пакет W5-05 (Gate 5): финальная приёмка Волн 0–5 (`29 / 29` пакетов — 100%)

Миграций Alembic нет (head **`f5a6b7c8d910`**). Проведена сквозная приёмка всех 12 активных dev-сервисов (`7680 MiB = 7.50 GiB <= 7.6 GiB` WSL). Коммитов нет.

### Проверки и исправления `W5-05`
* **Нагрузочная проба (35 RPS, 45 с):** `1 575` запросов (`1 542 × 200`, `33 × 429` штатный `AI_RATE_PER_IP_HOUR=60`), **`0` `5xx`**, `ready_monitor p50/p95/p99 = 14.55 / 25.61 / 33.35 ms` (`<< 50 ms`), `search_ai_cache p50/p95 = 6.61 / 11.24 ms`, `cache_hit_delta_load = +12`, `max_idle_in_tx_gt_1s = 0`, `12/12` контейнеров `restarts=0 oom=false` (`1` live-вызов на прогрев `th_01`, `0` во время нагрузки).
* **Изолированные DR-учения (`scripts/backup.sh` → `scripts/restore.sh`):** исправлен `pg_restore --list` в `scripts/backup.sh` (чтение `/dump/db.dump` через bind-mount вместо 439 МБ `exec` stdin, сбрасываемого Docker Desktop socket). Шифрованный архив `2.4G` (`db.dump` `438.2 MiB`, `3 296` MinIO, `4` `state/*.tar.gz`, `3 302` `SHA256SUMS`); `restore.sh --verify-only` → `OK`; восстановление в одноразовый `mai_dr_restore_test` (`pg_restore_rc=0`), **7/7 таблиц совпали 1:1** (`document_chunks=71961`, `material_applicability=22469`, `material_files=2216`, `material_phashes=1173`, `materials=2799`, `subjects=1654`, `teachers=2161`). Временный контейнер и каталог удалены.
* **10-минутный live soak (`scripts/soak_monitor.py`, обновлён под 12 контейнеров, LF):** `5/5` тиков, `0` ошибок (`ERROR`/`Traceback`), `0` зависаний `last_tick`, `0` удержанных локов `pipeline.lock`/`telegram.lock`, `0` очередей `celery`/`high`/`bulk`, `0` аномалий целостности и `MinIO missing`.
* **RAG eval (`eval_rag.py --mode retrieval --check-thresholds`, `0¥`):** обновлён импорт `ai_search_service.retrieve_rag_context`; `Recall@20 = 1.0000`, `Abstention = 1.0000`, `Guard = 1.0000`, `MRR = 0.9550`, `Rerank Prec = 0.8994`, `0` вызовов LLM / `0¥` (через `ml-service`).
* **Полная регрессия и исправления:**
  * Пойман и исправлен реальный баг в `scraper/scraper/repository/materials_repo.py` (`save_material_phash` теперь пишет `b0..b6`); обновлён `backend/tests/test_w1_03_cache_and_quarantine.py` (`b0..b6` + проверка `prof_key` / `ai_answer:v6:*` в `get_cache_redis()`).
  * Backend + Bot E2E: **`33/33 PASS`** (вкл. live `test_w2_04`, `test_api_smoke`, `test_w1_03`, `test_bot_routing`, `test_packf2_bot_parity`, `test_packe_bot_live`). `scraper pytest tests -q`: **`670 passed, 1 skipped`**.
  * Browser QA (11 маршрутов × `1440×900` / `390×844`): найден и исправлен clipping карточек на `/library?q=физика` (`390×844`) — `grid-cols-1` в `LibraryPage.tsx` и `min-w-0 max-w-full overflow-hidden` / `break-words` в `MaterialCard.tsx`. После перепроверки: **`22/22` чисто** (`x+width=355 <= 375px`, `0` console/page/HTTP ошибок, `0` `<iframe>`).
  * `test_w5_02_architecture_and_contracts` (хост): `OK (4/4)`, SHA-256 паритет `censorship.py` (`8cd1e74c4f27`) и `subject_normalizer.py` (`d0fcbfd8c6f0`) — `True`.

## 2026-12-25 — Пакет W5-04 (Gate 4): наблюдаемость, JSON-логи, Prometheus `/metrics`, TG-алерты и prod-hardening (`P2-18`, `P2-20`, `P3-06`, `P3-11`, `B-5.1`)

Миграций Alembic нет (head **`f5a6b7c8d910`**).

### Изменения `W5-04`
* **Наблюдаемость (`backend/app/observability.py`, `main.py`, `schemas_api.py`, `services/ai_search_service.py`, `services/materials_service.py`):** middleware `X-Request-ID` (`contextvars`), `JsonLogFormatter` (`LOG_FORMAT=json|text`) и маскирование ПДн (`safe_query_meta`, `safe_filename_meta` — убраны сырые `q`/`filename` из логов); `GET /health/live`, prod-redaction в `GET /health/ready`; Prometheus `GET /metrics` (7 групп метрик, `METRICS_TOKEN`); Sentry hook (no-op при пустом `SENTRY_DSN`).
* **TG-алерты и чистый старт (`services/alerts_service.py`, `bot_routers/alerts_worker.py`, `routers/scraper_admin.py`, `bot.py`, `bot_routers/bot_core.py`, `scripts/backup.sh`):** периодические алерты в `TG_ADMIN_CHAT_ID` с Redis cooldown дедупом (`backend`/`scraper` down, `outbox_events dead > 0`, зависшие локи `> 15 мин`, стоп-кран DeepSeek), TG-алерты бэкапа при ошибке и диске `> 85%`; `wait_for_backend_ready()` на `/health/live`, приглушение `httpx`/`httpcore` до `WARNING`, переход `extractors.py`/`image_ocr.py` на `import pymupdf`.
* **Scraper:** `logging_setup.py` (`LOG_FORMAT=json`), `http/health.py` (HTTP `503` на `ok: false`/`db: false`), `scheduler_state.py` (`tg_sources_active: 0`, `pipeline_lock_age_sec`, `telegram_lock_age_sec`).
* **Prod-hardening и CI (`main.py`, `deploy/Caddyfile`, `docker-compose.prod.yml`, `.dockerignore`, `.github/workflows/ci.yml`):** `ENABLE_API_DOCS` (`false` в prod), `resolve_cors_config()` (запрет `"*"` при `allow_credentials=True`), `TrustedHostMiddleware` (`ALLOWED_HOSTS` с `${SITE_ADDRESS:-localhost}`); Caddy `{$ACME_EMAIL_DIRECTIVE:}`, JSON access-логи, `403` на `/metrics`/`/docs*`/`/redoc*`/`/openapi.json`/`/internal*`, `dial_timeout 5s` / `response_header_timeout 120s`; сегментация сетей `edge-net`/`data-net` (`internal: true`)/`egress-net`, `read_only: true`, `cap_drop: ["ALL"]`, `pids_limit`, `memswap_limit`, healthchecks; CI `pip-audit`, `npm audit`, `gitleaks`, `trivy` и `caddy validate` с `ACME_EMAIL_DIRECTIVE`.
* **Gate 4:** `test_w5_04_observability_and_hardening` `7/7 OK` (живой + хостовый), `test_prod_architecture` `5/5 OK`, `test_w1_05` prod least-privilege OK, `test_w5_02` `4/4 OK` (`99` `APIRoute`, `89` JSON с `response_model`, `10` non-JSON, `0` AST-нарушений), dev/prod `docker compose config` и `caddy validate` → `RC=0`.

## 2026-12-25 — Пакет W5-03 (Gate 3): изоляция ML (`ml-service`), разделение Redis, `PgBouncer`, стриминг загрузок и 7 band-индексов dHash (`P2-09`, `B-6.1`–`B-6.3`)

Применена миграция Alembic **`f5a6b7c8d910_w5_03_phash_bands.py`** (`down_revision="e4f5a6b7c809"`, 1 head).

### Изменения `W5-03`
* **Изоляция ML (`ml_service/{main,models,schemas}.py`, `ml_service/Dockerfile`, `backend/app/services/ml_client.py`, `ml_embed.py`, `ml_rerank.py`, `backend/pyproject.toml`, `backend/Dockerfile`):** выделен `ml-service` (`GET /health`, `POST /embed`, `POST /rerank`, батчинг и backpressure `ML_MAX_CONCURRENT`, закреплённые CPU `torch==2.15.0` и `sentence-transformers==6.3.0`, общий том `mai_svalka_hf_cache`); feature-флаг `ML_SERVICE_URL` убирает PyTorch из RAM `backend`/`worker`/`worker-bulk` (при пустом URL — локальный fallback); `ARG INSTALL_ML=false` для тонких prod-образов.
* **Разделение Redis и `PgBouncer` (`deploy/pgbouncer/*`, `config.py`, `db.py`, `redis_client.py`, `services/ai_cache.py`, `docker-compose.yml`, `docker-compose.prod.yml`):** `redis` (`noeviction`, AOF, `128mb`) отделён от `redis-cache` (`allkeys-lru`, без AOF, `128mb`); подключён `pgbouncer` (`pool_mode=transaction`, `max_client_conn=200`, `default_pool_size=25`, `statement_cache_size=0` в `asyncpg`); сумма `mem_limit` 12 активных dev-контейнеров **`7680 MiB = 7.50 GiB <= 7.6 GiB`**.
* **Стриминг загрузок и 7-band dHash (`services/upload_stream.py`, `routers/{ingest,ugc,materials}.py`, `services/{materials_service,ugc_pipeline,ugc_validation,ugc_dedup}.py`, `models.py`, `scraper/scraper/models.py`):** приём файлов через `SpooledTemporaryFile(2 MiB)` + чанковый SHA-256/MD5 (на 60 МБ синтетике прирост RSS `+2.0 MiB < 20 MiB`); добавлены `material_phashes.b0..b6` (`SMALLINT NOT NULL`) и 7 B-tree индексов `ix_material_phashes_b0..b6` (`BitmapOr` `0.384 ms`, 100% recall для Hamming `<= 6`); бэкфилл `1 172` строк (0 NULL); выполнен `dedup_w2_04_subjects_and_media --stage reviews --apply` (удалён 1 дубль отзыва у `teacher_id=1436`).
* **Gate 3:** `test_w5_03_scale_and_isolation` `5/5 OK`, `test_w2_04` `5/5 OK` (live DB), `scraper` `test_schema_parity` + `test_no_ml_imports` `8 passed`, `test_w1_02` `8/8 OK`, `test_w1_05` `5/5 OK`, `test_w5_02` `4/4 OK`.

## 2026-12-25 — Пакет W5-02 (веха B-5.2): официальные SDK в `scraper`, `100%` `response_model`, чистые слои `routers → services → repositories` и декомпозиция 8 god-files (`P2-02`, `P2-03`)

Миграций Alembic **нет** (head остаётся **`e4f5a6b7c809`**). Тяжёлые образы (`backend`, `worker`, `worker-bulk`, `bot`) не пересобирались; точечно пересобран только лёгкий `scraper` (`python:3.12-slim`) для установки `redis-8.2.1` и `minio-7.2.20`. Коммитов нет. Реальных вызовов DeepSeek из тестов — **`0`**.

### Изменения `W5-02`
* **Официальные SDK в `scraper` (`scraper/requirements.txt`, `scraper/scraper/{ai/budget.py,sync_queue.py,storage.py}`, `scraper/tests/test_redis_auth.py`):**
  * `ai/budget.py` и `sync_queue.py` переведены на пул `redis.Redis.from_url(..., protocol=2, driver_info=None, health_check_interval=30)` поверх `mai_common.llm_budget_core`; самописный raw-TCP RESP2 парсер удалён.
  * `storage.py` переведён на `minio.Minio` с ленивым импортом и общим `urllib3.PoolManager(maxsize=16)`; самописные AWS SigV4 (`_sign`, `_hmac`, `_canonical_query`) удалены.
* **`100%` `response_model` OpenAPI и чистые слои (`backend/app/schemas_api.py`, `backend/app/repositories/*_repo.py`, `backend/app/services/{material_delivery,ai_search_service}.py`, `backend/app/main.py`, все 19 `backend/app/routers/*.py`):**
  * Покрыты **`96`** `APIRoute`: **`87`** JSON-ручек со строгими Pydantic v2 схемами `response_model`, **`9`** non-JSON с явным `response_class` и `response_model=None`, **`0`** нетипизированных JSON-ручек (`80` paths в `/openapi.json`).
  * Создан слой `backend/app/repositories/` (18 модулей) + сервисы `material_delivery.py` и `ai_search_service.py`; все прямые вызовы SQL/MinIO/Redis/Celery/Outbox вынесены из `routers/` (`0` AST-нарушений).
* **Декомпозиция 8 god-files (все новые модули `<= 623 L` с фасадной обратной совместимостью):**
  * `backend/app/worker.py`: `2796 L` → фасад `214 L` + 8 модулей `worker_{consts,helpers,moderation,sanitization,vision,indexing_meta,indexing,pipeline}.py` (`174–580 L`).
  * `backend/app/bot.py`: `2072 L` → фасад `206 L` + 6 модулей `bot_routers/{bot_core,ugc_upload,admin_panel,admin_moderation,background_workers,menu_and_filters}.py` (`281–573 L`).
  * `scraper/scraper/repository.py` (`2748 L`, удалён) → пакет `repository/` (9 файлов, `16–550 L`).
  * `scraper/scraper/scheduler.py`: `1472 L` → `343 L` + `scheduler_{state,discovery,jobs}.py` (`311–578 L`; пойман и добавлен `import os` после рестарта и скрытые импорты в `discovery_repo.py`, `github_images.py`, `harvester_publish_file.py`).
  * `scraper/scraper/adapters/github_mai.py`: `2360 L` → `135 L` + `github_{consts,api,scoring,ingest,images,plan}.py` (`243–619 L`).
  * `scraper/scraper/tg/harvester.py`: `2549 L` → `144 L` + `harvester_{types,posts,context,publish,publish_file,media,sync}.py` (`271–623 L`).
  * `frontend/src/api.ts`: `1270 L` → фасад `4 L` + 9 модулей `api/*.ts` (`10–344 L`).
  * `frontend/src/pages/TeacherDetailPage.tsx`: `790 L` → `298 L` + 4 компонента `components/teachers/*.tsx` (`88–195 L`).
* **Контрактный тест и CI:** создан `backend/tests/test_w5_02_architecture_and_contracts.py` (подключён в `.github/workflows/ci.yml`), адаптированы source-contract и monkeypatch-тесты `backend/tests/` без ослабления проверок. Нормализованы 4 файла с CRLF → LF (`CR=0`).

### Итоги верификации Gate 2
* `test_w5_02_architecture_and_contracts`: контейнер **`OK (4/4)`** (`routes=96`, `json_with_rm=87`, `non_json=9`, `openapi_paths=80`, `routers_checked=19 violations=0`) + хост **`HOST_W5_02_CHECKS_OK`** (`modules_checked=60 max_cap=650L`, `scraper_sdks=redis+minio OK`).
* `backend`: `compileall` `RC=0`; все воркер-сьюты (`test_w1_04`, `test_w0_01` 18/18, `test_media_vision_gate` 16/16, `test_w2_01`, `test_w2_02a`, `test_w2_02b`, `test_binary_sanitizer`) и бот-сьюты (`test_bot_routing`, `test_packf2_bot_parity` 42/42, `test_packe_bot_live` 27/27) — `PASS`; `test_w2_04` `SKIP_LIVE_DB=1` — `5/5 PASS` (в живой БД зафиксирован 1 предсуществующий дубль `teacher_reviews` от `2026-12-10`/`2026-12-21`, `teacher_id=1436`).
* `scraper`: `compileall` `RC=0`, `pytest tests -q` **`670 passed, 1 skipped`** (на спокойном стенде без активного `/tmp/overnight.lock`).
* `frontend`: `npx tsc --noEmit && npm run build` `RC=0` (`index-Bj7SAcwR.js` `248.61 kB` / `80.83 kB gzip`), `0` `: any`, `0` вызовов `console.*`, `0` Google Fonts.
* Кодировка и паритет: UTF-8 без BOM, `CR=0`; SHA-256 `censorship.py` (`8cd1e74c4f27`) и `subject_normalizer.py` (`d0fcbfd8c6f0`) — `True`; `docker compose config -q` и prod `--no-interpolate -q` → `RC=0`; `mai_common` `py_compile` → `RC=0`.

## 2026-12-25 — Пакет W5-01: Cooldown DuckDuckGo HTTP 202, бюджет тика, дробление локов, устойчивость Autoheal/MTProto, баланс RAM WSL и фикс `памп` (`P1-34`, `P1-35`, `P2-29`, `P2-31`)

Миграций Alembic **нет** (head остаётся **`e4f5a6b7c809`**). Образы не пересобирались (`docker compose up -d --no-build`); том `mai_svalka_hf_cache` на месте. Коммитов нет. DeepSeek тестами не вызывался (после рестарта `scraper` фоновый `startup_sync` выполнил `text_calls=2`, `yuan=0.0066302 → 0.008311`, `vision_calls=3` без изменений).

### Изменения `W5-01`
* **Cooldown DuckDuckGo HTTP 202 и отделение GitLab (`P1-35`, `scraper/scraper/{web_discovery,scheduler,settings}.py`, `.env.example`, `.env.prod.example`, `docker-compose.prod.yml`):**
  * Добавлены `WEB_DISCOVERY_COOLDOWN_HOURS=6`, `REVIEWS_MAX_PAGES_PER_TICK=40`.
  * В `scheduler_state.json` введены `web_discovery_cooldown_until`, `web_discovery_backoff_level` (экспоненциальная лестница `6 ч → 12 ч → 24 ч`, сброс в `0` при `status == "ok"`) и отдельный маркер `last_gitlab_discovery_at`.
  * В `web_discovery.run_web_discovery` добавлен параметр `run_ddg: bool = True`; GitLab-проход отделён от cooldown'а DuckDuckGo; `proposed_count` считается строго по `status == "created"`. Поля `web_discovery_cooldown_until`, `web_discovery_backoff_level`, `last_gitlab_discovery_at` выведены в `/health`.
* **Бюджет тика (`deadline`) и дробление локов (`P1-34`, `pipeline/materials.py`, `crawler.py`, `adapters/github_mai.py`, `overnight.py`, `harvest.py`, `maintenance.py`, `repository.py`, `scheduler.py`, `tg/harvester.py`):**
  * `deadline` проброшен внутрь `wait_for_worker_slot`, `crawler.run_source` (`budget_yield` без сжигания `empty_runs_count`), `github_mai.run_github_source`, `overnight.run_overnight`, `harvest.run_harvest`, `maintenance.run_maintenance` и `maybe_run_reviews` (`max_pages=settings.reviews_max_pages_per_tick=40`). В `_tick_locked` добавлен `_heartbeat()` между подзадачами.
  * `tg/harvester.py::sync_tg_channels` переведён на двухфазный проход: под `telegram.lock` — только Telethon I/O, предфильтр цензуры до скачивания и скачивание в `tmp_dir`; вне лока — `photos_to_pdf`, `wait_for_worker_slot`, HTTP `ingest_file`, `discovery.scan_tg_posts`, чекпоинт.
* **Устойчивость `autoheal`, классификация web-фото и MTProto (`P2-29`, `P2-31`, `autoheal.py`, `ai/client.py`, `crawler.py`, `tg/{limiter,telethon}.py`, `full_sync.py`):**
  * В `DeepSeekJSON` добавлен `last_call_transient`; в `run_autoheal_fast` запись в `processed` перенесена в конец успешного `try:` (транзиентный сбой сети/5xx/429/стоп-крана не сжигает `heal_retry_count` и не помечает `dirty`); в `run_processing_watchdog` батч прерывается после 3 транзиентных сбоев backend подряд.
  * В `crawler._handle_page_images` убраны заглушки `new_subject`/`other`/`auto_approve=True`: используются `ctx.matcher.match_free`, `infer_type_from_title`, `ctx.default_institute_id`, `moderation_status="pending"`, `quarantine_raw=True`, тег `photo-material`.
  * В `tg/limiter.py` добавлены `SecurityError`/`InvalidChecksumError`/`InvalidBufferError`/`IncompleteReadError` в `TRANSIENT_NAMES` и хук `on_reconnect`; в `TelegramGateway` — `self._rpc_lock = asyncio.Lock()` и чистый `_reconnect()` (`disconnect → jitter 1.5–3 с → connect → is_user_authorized`).
  * В `full_sync.py` добавлен per-stage `deadline` при `trigger="startup"` и разделение `budget_yield` (`ok=True`, `status="ok"`) и реальных ошибок (`partial`/`failed`).
* **Баланс RAM WSL и `shm_size` (`P2-31`, `docker-compose.yml`, `docker-compose.prod.yml`) + фикс `памп` (`shared/mai_common/censorship.py`):**
  * Сервису `db` добавлен `shm_size: 256m` в dev и prod (`ShmSize=256 MiB`).
  * Сбалансированы dev `mem_limit` 9 активных сервисов — сумма **`7552 MiB` (`7.375 GiB <= 7.6 GiB`)**: `db 768m`, `redis 256m`, `minio 384m`, `backend 1280m`, `worker 1536m`, `worker-bulk 1792m`, `frontend 384m`, `bot 384m`, `scraper 768m`.
  * В `shared/mai_common/censorship.py` (`crypto_scam`) добавлены границы слова для `памп` (обёртки `backend`/`scraper` не трогались, SHA-256 паритет `MATCH=True`).

### Итоги верификации Gate 1
* `scraper` `pytest tests -q` (вкл. новый `test_w5_01_scheduler_and_resilience.py` и обновлённый контракт `test_scheduler_resilience.py`): **`670 passed, 1 skipped`** (`RC=0`).
* `backend` Gate 1: `test_censorship` **`14/14`**, `test_w0_02a_censorship_gates` **`8/8`**, `test_w1_05_limits_tokens_and_prod` **`5/5`** (`RC=0`).
* `docker compose config -q` + prod `--no-interpolate -q` → `RC=0`; `/opt/mai_common/*.py` `py_compile` → `MAI_COMMON_OK`; SHA-256 `censorship.py` (`8CD1E74C4F273CFF…`) и `subject_normalizer.py` (`D0FCBFD8C6F0BD83…`) → `MATCH=True`; 9/9 контейнеров `Up`, `/health/ready` → `200`, `/scraper/health` → `200`.

## 2026-12-21 — Пакет W4-05: пилот гибридного Telegram Mini App (TMA) и финальное закрытие всей Волны 4 (`W4-01`…`W4-05`)

Миграций Alembic **нет** (head остаётся **`e4f5a6b7c809`**). Least-privilege `W1-05` полностью сохранён (`backend` **не получает** `TELEGRAM_BOT_TOKEN`, `bot` **не получает** `REDIS_URL`/`DATABASE_URL`). `scraper/*` и `shared/mai_common/*` не изменялись. Образы не пересобирались; коммитов нет. DeepSeek тестами Волны 4 не вызывался (`live_calls=74`, `Δ = 0`).

### Изменения `W4-05` (и финальная доводка `W4-03`)
* **Backend (`backend/app/config.py`, `backend/app/services/tma_auth.py`, `backend/app/routers/auth.py`, `backend/app/main.py`):**
  * Добавлены настройки `tg_webapp_data_secret=""`, `tg_webapp_max_age_seconds=86400`, `enable_tma=True`.
  * Реализован `verify_telegram_init_data` (HMAC-SHA256 от производного ключа `HMAC_SHA256("WebAppData", TELEGRAM_BOT_TOKEN)`, проверка свежести `auth_date` и `user.id`).
  * Добавлен `POST /auth/telegram-webapp` (`tma_router`): fail-closed `503` без секрета, `401` при невалидной/просроченной подписи, `403` для `is_banned`, синхронизация `HttpOnly` cookie `anon_token = tg_anon_token(user.id)` (`COOKIE`), вставка `AnonymousUser` с явными дефолтами и миграция `_migrate_legacy_tg_identity(db, legacy_hash, token_hash)`.
* **Frontend (`frontend/src/lib/telegramWebApp.ts`, `frontend/src/api.ts`, `frontend/src/context/ProfileContext.tsx`, `frontend/src/App.tsx`, `frontend/src/pages/UploadPage.tsx`):**
  * Self-contained адаптер TMA (0 внешних CDN, 0 `: any`): читает `window.Telegram?.WebApp?.initData` или `#tgWebAppData=...` (кэш в `sessionStorage`), вызывает `ready`/`expand`. В `ProfileContext` однократно синхронизирует cookie через `authTelegramWebApp` до `getMyProfile()`. В `App.tsx` адаптируется высота шапки и скрывается ссылка на Telegram-бота внутри TMA.
  * Доводка `P3-08` в `UploadPage.tsx`: `<datalist id="teacher-options">` заменён на доступный комбобокс (`role="combobox"`/`role="listbox"`, `ArrowDown`/`ArrowUp`/`Enter`/`Escape`, клик вне закрывает список) с передачей `teacher_id` в `FormData`.
* **Infra / Bot / Tests (`.env.example`, `.env.prod.example`, `docker-compose.prod.yml`, `scripts/init_prod_env.py`, `deploy/Caddyfile`, `.github/workflows/ci.yml`, `backend/tests/test_w4_05_tma_auth.py`):**
  * В `scripts/init_prod_env.py` добавлен helper `derive_webapp_data_secret()`. В `docker-compose.prod.yml` проброшены `TG_WEBAPP_DATA_SECRET` (опционально), `TG_WEBAPP_MAX_AGE_SECONDS`, `ENABLE_TMA` в `backend` и `ENABLE_TMA` в `bot` (без `TELEGRAM_BOT_TOKEN` в `backend`).
  * В `deploy/Caddyfile` настроен `frame-ancestors 'self' https://web.telegram.org https://webk.telegram.org https://webz.telegram.org` (без `X-Frame-Options "DENY"` и без Google Fonts).
  * `test_w4_04_bot_hardening` и `test_w4_05_tma_auth` подключены в `.github/workflows/ci.yml`; в `test_w4_05_tma_auth.py` исправлены импорты (`COOKIE`, `_hash`, `SessionLocal`) и добавлена полная проверка миграции `legacy → HMAC` и `401`/`503`.

### Итоги финальной верификации Gate 5 (вся Волна 4)
* **Frontend build (`npx tsc --noEmit && npm run build`, `RC=0`):** `dist/assets/index-CaLS6Q2Z.js` = `249.68 kB │ gzip: 81.01 kB`, `PdfViewerModal-QHlHyke7.js` = `342.89 kB │ gzip: 101.51 kB`, `pdf.worker.min-yatZIOMy.mjs` = `1,375.84 kB`, все 13 маршрутов в отдельных lazy-чанках; `su57-hero.webp` = `223 032` Б, `su57-hero-800.webp` = `104 216` Б; `0` `: any`/`as any`, `0` вызовов `console.*`, `0` Google Fonts в `index.html` и `dist/`.
* **Валидация:** `docker compose config -q` → `RC=0`; `docker-compose.prod.yml` (`--no-env-resolution`) → `RC=0`; `caddy validate` → `Valid configuration` (`RC=0`); `compileall -q app tests` → `RC=0`; `py_compile /opt/mai_common/*.py` → `mai_common_ok`; SHA-256 паритет `censorship.py` (`8CD1E74C4F273CFF`) и `subject_normalizer.py` (`D0FCBFD8C6F0BD83`) → `MATCH=True`.
* **17 тест-сьютов + CI (`SKIP_LIVE_DB=1`) + хост-проверки — 100% PASS:** `test_w4_05_tma_auth` (`4/4` live + `4/4` CI), `test_w4_04_bot_hardening` (`4/4` live + `4/4` CI), `test_w3_04_rag_eval` (`3/3`), `test_w3_03_sorting_and_votes` (`5/5`), `test_w3_02_rag_v2_and_sse` (`7/7`), `test_w2_05_applicability_and_counters` (`5/5`), `test_w2_03_naming_and_vision_fields` (`5/5`), `test_w1_05_limits_tokens_and_prod` (`5/5` + хост least-privilege `OK`), `test_w1_03_cache_and_quarantine` (`7/7`), `test_hardening_b1` (`11/11`), `test_censorship` (`14/14`), `test_bot_routing` (`25/25`), `test_packf2_bot_parity` (`42/42`), `test_packe_bot_live` (`28/28`), `test_moderation_isolation` (`21/21`), `test_packg_og` (`2/2` + хост Caddyfile `OK`), `test_api_smoke` (`OK`), `host_init_prod_env_helper` (`OK`).
* **Рестарт `bot` и дайджесты:** `bot_state:digest:last_sent_at = 1797845065.223562` до и после `docker compose restart bot` (`DIGEST_UNCHANGED=True`), `0` повторных сводок, `0` свежих `Traceback`/`ERROR`/`CRITICAL`.
* **Стенд и LLM-бюджет:** 9/9 `Up`, `/health/ready` → `200`, `scraper /health` → `200`. `llm_budget:2026-12-21:live_*` без изменений (`live_calls=74`, `live_yuan=0.2327016`, `Δ = 0`).

## 2026-12-21 — Пакет W4-04: персистентный FSM и курсоры бота (`backend /internal/bot/state → Redis`), `avg_rating` и SQL-пагинация отзывов `GET /teachers/{id}`, `StateFilter(None)`, стриминг 45 МБ в `FSInputFile`, `md_to_tg_html`, категории форума (`P1-33`, `P2-26`, `P2-27`, `P2-28`, `P3-10`)

Миграций Alembic **нет** (head остаётся **`e4f5a6b7c809`**). Least-privilege `W1-05` полностью сохранён (`bot` не имеет прямого доступа к Redis/PG). Образы не пересобирались; коммитов нет. DeepSeek не вызывался (`0` вызовов).

### Изменения
* **Персистентный FSM и курсоры уведомлений (`backend/app/routers/bot_state.py`, `backend/app/bot_routers/storage.py`, `backend/app/main.py`, `backend/app/bot.py`):**
  * Добавлены внутренние ручки `GET/PUT/DELETE /internal/bot/state/{key}` (`Depends(require_bot_token)`, regex ключа `^[a-zA-Z0-9:_-]{1,160}$`, Redis `bot_state:{key}`, TTL `1..2592000`, лимит JSON `64 КБ`).
  * Реализован `BackendHttpStorage(BaseStorage)` поверх `/internal/bot/state/fsm:{bot_id}:{chat_id}:{user_id}` с безопасным in-memory fallback и отдельным `_REAL_ASYNC_CLIENT`.
  * `digest:last_sent_at` и `reports:seen_ids` персистятся на 7 дней — рестарт контейнера `bot` не дублирует сводки автопилота и просмотренные жалобы.
* **Рейтинг и пагинация отзывов (`backend/app/schemas_knowledge.py`, `backend/app/routers/teachers.py`, `backend/app/bot_routers/teachers.py`):**
  * В `TeacherDetailOut` добавлено аддитивное поле `avg_rating: float | None = None`; `GET /teachers/{id}` поддерживает `reviews_limit`/`reviews_offset` и считает `COUNT(*)`/`AVG(rating)` SQL-агрегатом по всем `approved`-отзывам.
  * В боте рейтинг берётся из `avg_rating`, а отзывы листаются постранично по всей базе; добавлены кнопки «🤖 Спросить по преподавателю» (`ai:t:{tid}`), «Открыть / поделиться», `webapp_btn`.
* **Хендлеры, стриминг, HTML и UX-паритет (`bot.py`, `bot_routers/{common,library,tree,cabinet,forum,ai_search}.py`):**
  * `StateFilter(None)` на `ugc_photo`/`ugc_document` + `fallback_router` (фото/документ в чужом FSM и `unknown_command` подключены последними); проверка `> 20 МБ` на шаге 1 в `process_file`.
  * Поиск в `handle_message` переведён с `/search` на `/materials?sort=relevance`; удалены мёртвые ветки `FILTER_MAP`/кнопок; `/settings` показывает все активные институты сеткой 2×N (`("settings", ...)` добавлена в `BOT_COMMANDS`).
  * Единый отказ не-админам (`⛔ Команда доступна только администратору.`) во всех админ-командах; `parse_mode="HTML"` для всех ответов с `html.escape`; лимиты `_ALBUM_BUFFER` (50 альбомов, 60 с TTL); проверка `<= 50 МБ` перед `FSInputFile` в `send_moderation_card`.
  * В `library.py` потоковое скачивание чанками 64 КБ в `tempfile` → `FSInputFile` → `os.unlink` в `finally`.
  * В `common.py`: починен `get_institutes_cached()`, псевдо-IP `198.18.0.0/15`, `md_to_tg_html()`, `tma_web_app_url()`, `webapp_btn()`.
  * В `tree.py`: дедуп `group_teachers ∪ institute_teachers`, `limit=300` (и в `cabinet.py`).
  * В `forum.py`: фильтр категорий (`all`/`free`/`teachers`/`solutions`/`specific_people`) и выбор категории при создании (`fr:newcat:*`); в `ai_search.py`: `md_to_tg_html` и `ai:t:{tid}`.
* **Тесты (`backend/tests/test_w4_04_bot_hardening.py` + синхронизация 5 старых бот-тестов):**
  * `test_w4_04_bot_hardening`: **`4/4 PASS`**, `test_hardening_b1`: **`11/11 PASS`**, `test_censorship`: **`14/14 PASS`**, `test_bot_routing`: **`25/25 PASS`**, `test_packf2_bot_parity`: **`42/42 PASS`**, `test_packe_bot_live`: **`28/28 PASS`**.

## 2026-12-21 — Пакет W4-03: полировка Frontend, доступность (`a11y`, тап-таргеты `>= 40px`), гигиена (`0` `console.*`, `pluralRu`), форум в URL + `posts_count` + жалобы, мобильные фильтры `/teachers` (`P3-07`, `P3-08`, `P3-09`)

Миграций Alembic **нет** (head остаётся **`e4f5a6b7c809`**). Образы не пересобирались; `scraper/*` и `shared/mai_common/*` не трогались; коммитов нет. DeepSeek не вызывался (`0` вызовов).

### Изменения
* **Гигиена (`labels.ts`, `ErrorBoundary.tsx`, `LibraryPage.tsx`, `InstitutesLevel.tsx`, `SubjectDetailLevel.tsx`, `SubjectsLevel.tsx`):**
  * Удалена мёртвая `publicTagList()`, добавлены `pluralRu()` и `formatCount()`, применены к счётчикам в `ForumPage`, `SubjectDetailLevel`, `SubjectsLevel`, `ThreadPage`.
  * Удалены все вызовы `console.*` из `frontend/src/`.
  * В `SubjectDetailLevel.tsx` карточка материала переведена на `MaterialCard`, ссылка на `/upload` передаёт `?subject_id=...&institute_id=...`; убран устаревший комментарий в `InstitutesLevel.tsx`.
* **Форум и жалобы (`backend/app/schemas.py`, `backend/app/routers/threads.py`, `api.ts`, `ForumPage.tsx`, `CreateThreadPage.tsx`, `ThreadPage.tsx`, `ReportModal.tsx`):**
  * В `ThreadOut` добавлены аддитивные `posts_count` и `last_post_at`, считаются одним SQL-агрегатом по `approved`-постам (без N+1).
  * Категория форума хранится в URL `?category=...`, передаётся в `/forum/new?category=...` и назад в `/forum?category=...`; добавлены `maxLength`, счётчики, `role="alert"` и кнопка «Пожаловаться» на ветку и каждый пост (`ReportModal` в режиме `forumTarget`).
* **UX и доступность (`UploadPage.tsx`, `TeachersPage.tsx`, `TeacherDetailPage.tsx`, `LibraryPage.tsx`, `MaterialPage.tsx`, `GroupsLevel.tsx`, `ProfileContext.tsx`, `App.tsx`, `HeaderSearch.tsx`, `FavoriteStar.tsx`, `index.css`):**
  * В `UploadPage.tsx`: `MAX_FILE_MB=100`, `MAX_TOTAL_MB=300`, клиентская проверка расширений/MIME и суммарного размера, `maxLength={200}`/`2000` со счётчиками, вынос кнопки «Сфотографировать» изнутри dropzone, `role="alert"`.
  * В `TeachersPage.tsx`: мобильное сворачивание фильтров «Фильтры (N)», счётчики институтов из `getTreeInstitutes()`, кнопка очистки `×` + `maxLength={200}` (также в `LibraryPage.tsx`).
  * В `TeacherDetailPage.tsx`: скрывается пустой `AI DOSSIER`, кнопки оценок `1..5` доведены до `h-10 w-10`.
  * В `MaterialPage.tsx`: дисциплина в хлебных крошках — ссылка на `/library?subject_id=...` (или `?q=...`), кнопки действий `min-h-[40px]`.
  * Мобильная кнопка поиска в `App.tsx`/`HeaderSearch.tsx` открывает Command Palette; в `GroupsLevel.tsx` сброс фильтров при смене института/курса; в `ProfileContext.tsx` не авто-открывается онбординг при ошибке; в `FavoriteStar.tsx` мобильный тап-таргет `h-10 w-10`; `.nav-fade` сужен с `2.5rem` до `1.5rem`.
* **Gate 3 (read-only браузерная проверка `1440×900` и `390×844`):**
  * `npx tsc --noEmit && npm run build` → `RC=0` (`index-CYj7d4Et.js 248.38 kB │ gzip: 80.52 kB`).
  * Проверены `/`, `/library?q=физика`, `/m/2669` (`0` `<iframe>`, 3 WebP `<img>` 200 OK), `/m/1567` (`0` `<iframe>`, кнопка «Читать PDF здесь»), `/teachers/323` и `/teachers/222` (`maxMainRight=375 <= 390`), `/ai?teacher_id=231` (ФИО `Агафонов Александр Иванович`, sticky-бар `59px`), `/forum` (`?category=solutions`), `/upload` (`100 МБ/файл · 300 МБ всего`). Итог: **`0` console errors, `0` HTTP 4xx/5xx, `0` вызовов DeepSeek**.

## 2026-12-21 — Пакет W4-02: мобильный overflow `/teachers/:id`, `React.lazy`/self-hosted шрифты/WebP hero, устойчивость `api.ts` (таймауты, 429, retry), error-states, синхронизация счётчиков и апгрейд `AiAnswer` (`P1-32`, `P2-22`, `P2-23`, `P2-24`, `P2-25`)

Миграций Alembic **нет** (head остаётся **`e4f5a6b7c809`**). Образы не пересобирались; `scraper/*` и `shared/mai_common/*` не трогались; коммитов нет. DeepSeek не вызывался (`0` вызовов).

### Изменения
* **Мобильный overflow и обрезка бейджей (`TeacherDetailPage.tsx`, `MaterialCard.tsx`, `ProfileChip.tsx`):**
  * На `/teachers/:id` убраны жёсткие `max-w-[20rem]` / `max-w-[16rem]`, добавлены `min-w-0 max-w-full` на чипы и `truncate` на внутренних `<span>`; убран дубль `teaching_style` из шапки.
  * В `MaterialCard.tsx` добавлены `min-w-0 max-w-full sm:max-w-[16rem]` на бейджи; в `ProfileChip.tsx` на мобильных экранах компактное «Группа» вместо обрезанного текста.
* **Производительность SPA (`App.tsx`, `main.tsx`, `index.html`, `HomePage.tsx`, `deploy/Caddyfile`):**
  * Все 13 маршрутов переведены на `React.lazy(...)` + `<Suspense fallback={<PageSkeleton />}>`.
  * Установлены `@fontsource/manrope` (400/500/600/700) и `@fontsource/ibm-plex-mono` (400/500/600); удалены все `<link>` на Google Fonts из `index.html` и из CSP в `deploy/Caddyfile`.
  * `su57-hero.png` (`2 275 693` Б) сконвертирован через Pillow в `su57-hero.webp` (`223 032` Б) и `su57-hero-800.webp` (`104 216` Б), старый PNG удалён, в `HomePage.tsx` подключён `<picture>`.
* **Устойчивость `api.ts`, error-states и счётчики (`api.ts`, `ProfilePage.tsx`, `AiSearchWidget.tsx`, `HeaderSearch.tsx`, `ProfileModal.tsx`, `GroupQuickSearch.tsx`, `TreePage.tsx`, `ForumPage.tsx`, `TeachersPage.tsx`, `structure.py`, `directory.py`):**
  * В `fetchApi` добавлены таймауты (`20 с` по умолчанию, `120 с` для `askAi`), русская обработка `HTTP 429` с `Retry-After` и 1 авто-retry для идемпотентных `GET` при сетевой ошибке / `502`/`503`/`504`. Удалено мёртвое поле `ai_assistant_instructions` из `TeacherCard`.
  * Добавлены явные error-states с кнопкой «Повторить» вместо ложных empty-states; в `TreePage.tsx` сброс `setError(null)` перед каждым запросом и `limit: 300` (в `backend/app/routers/structure.py` поднят `le=200 → le=500`).
  * В `GET /directory/subjects` добавлен опциональный `include_id` для сохранения подписи выбранного предмета из URL за пределами `limit`.
  * В `ForumPage.tsx` удалён `FALLBACK_TEACHERS=288` (подключён `getStats()`), в `HomePage.tsx` подпись «МАТЕРИАЛОВ В БАЗЕ» и `0` отображается как `"0"`, в `TeachersPage.tsx` убрана подмена `total` на `statsTeachers`.
* **Апгрейд `AiAnswer.tsx` и `AiAssistantPage.tsx`:**
  * Скрыт внутренний провайдер LLM из публичного UI; `ContextBadges` показывает человекочитаемые названия; безопасный `RichText` (без `dangerouslySetInnerHTML`) поддерживает fenced code, inline `` `code` ``, `*курсив*`, Markdown-таблицы, ссылки `[текст](url)` через `isSafeHttpUrl` и кликабельные цитаты `[N]`; `KnowledgeArticleChips` фильтрует небезопасные URL.
  * В `AiAssistantPage.tsx`: клавиатурная навигация (`ArrowDown`/`ArrowUp`/`Enter`/`Escape`) + ARIA в автокомплите преподавателей, `maxLength={500}` со счётчиком, компактный мобильный sticky-бар (`<= 80px`) и `pb-28 sm:pb-24` у ленты.

## 2026-12-21 — Пакет W4-01: WebP-превью + lazy `pdfjs-dist` `<canvas>` (0 `<iframe>`), фикс «Быстрых вопросов к ИИ» (`teacher_id`), сброс `/teachers/:id`, устойчивость и XHR-прогресс `/upload`, серверный поиск предметов (`P1-30`, `P1-31`, `P2-21`)

Миграций Alembic **нет** (head остаётся **`e4f5a6b7c809`**). Образы не пересобирались; `scraper/*` и `shared/mai_common/*` не трогались; коммитов нет. DeepSeek не вызывался (`0` вызовов).

### Изменения
* **Двухуровневый предпросмотр (`frontend/src/components/PdfViewerModal.tsx`, `frontend/src/pages/MaterialPage.tsx`, `frontend/src/api.ts`):**
  * Установлен `pdfjs-dist@4.10.38` (совместим с Node 20; локальный worker `pdf.worker.min.mjs?url`, без внешних CDN).
  * Создан lazy-компонент `PdfViewerModal.tsx` (рендер на `<canvas>`, `enableXfa: false`, `isEvalSupported: false`, постраничное листание, ввод страницы, зум/по ширине, поворот 90°, `Esc`, тап-таргеты `>= 40px`).
  * В `MaterialPage.tsx` полностью удалён `<iframe>`. Для файлов с `preview_status === "ready"` и `preview_pages > 0` отображается лента WebP-превью (`<img>` с `loading="lazy"` и `isolate relative z-0`); для legacy-PDF без превью — карточка с кнопками «Читать PDF здесь» (`PdfViewerModal`) и «Скачать». Исправлены честные бейджи формата (`file.ext`/`mime_type`), имя `file.download_filename || file.filename`, ссылки скачивания `getDownloadUrl(file.url, true)`.
* **Фиксы контекста ИИ и `/teachers/:id` (`AiAssistantPage.tsx`, `TeacherDetailPage.tsx`):**
  * В `AiAssistantPage.tsx` контекст (`teacher_id`, `institute_id`, `subject_id`, `material_type`) инициализируется синхронно из `useSearchParams()`. Автозапуск по `?q=` передаёт `urlContext` напрямую и корректно переживает React StrictMode double-mount; чип преподавателя показывает загрузку/ФИО вместо сырого `#id`.
  * В `TeacherDetailPage.tsx` при смене `id` немедленно сбрасываются `card`, `error`, `materials`, `materialsTotal`, `materialsError`, `reviewsLimit`; добавлен понятный error-state с кнопками «Повторить» и «В каталог преподавателей» (в т.ч. для блока материалов).
* **Устойчивость и XHR-прогресс `/upload` (`api.ts`, `UploadPage.tsx`):**
  * `uploadUgcMaterial()` переведён на `XMLHttpRequest` с `upload.onprogress` и `AbortSignal`.
  * В `UploadPage.tsx` `Promise.all` заменён на `Promise.allSettled` (сбой `/me/upload-prefs` не обнуляет селекты), добавлен progress-бар, честные статусы `published`/`pending`/`duplicate`/`rejected` (при `rejected` файлы сохраняются), каскадный сброс `subjectId` при смене института и чтение `subject_id`/`institute_id` из URL.
* **Серверный поиск предметов вместо `limit: 3000` (`backend/app/routers/directory.py`, `SearchableSelect.tsx`, `LibraryPage.tsx`, `TeachersPage.tsx`, `AiAssistantPage.tsx`, `UploadPage.tsx`):**
  * В `GET /directory/subjects` добавлен заголовок `X-Total-Count`, экранирование `%`/`_`/`\`, нормализация `ё→е` и поиск по `canonical_name` и JSONB `aliases`, дефолт `limit=100`.
  * В `SearchableSelect.tsx` добавлены опциональные `onSearch` (debounce 250 мс), `loading`, `selectedLabel`, `totalCount`. Все 4 страницы переведены с `limit: 3000` на начальные `100` + серверный добор `limit: 50`.

## 2026-12-21 — Пакет W3-04: офлайн- и сквозная оценка RAG (`golden_qa.jsonl` + `eval_metrics.py` + `eval_rag.py`), фикс гейта `knowledge_articles` и `SURNAME_SUFFIXES`; **Волна 3 полностью закрыта** (`B-4.6`, верификация `P1-10`, `P1-13`, `P1-17`, `P1-18`)

Миграций Alembic **нет** (head остаётся **`e4f5a6b7c809`**). Образы не пересобирались; `frontend/src/*`, `docker-compose*.yml`, `scraper/*`, `shared/mai_common/*` не трогались; `.env`, `.env.prod`, `*.session*` не читались и не редактировались; `docker compose down`/`-v` не выполнялся; named volumes сохранены; коммитов нет. Режим `--mode retrieval` и `test_w3_04_rag_eval.py` выполнили **`0`** вызовов DeepSeek. Контролируемый прогон `--mode full --faithfulness-judge hybrid --max-yuan 0.35` выполнен в `worker` (`3072m`, идентичный образ/`hf_cache`; `backend` ограничен `1536m` и занят `uvicorn`): `ai_answer:v6:*` в Redis остался **`1`** (`0` загрязнений кэша).

### Изменения
* **Эталонный датасет (`backend/tests/eval/golden_qa.jsonl`):**
  * Создано **50** вопросов МАИ в 6 категориях: `theory_formulas` (`15`), `slang_synonyms` (`7`), `teachers_nicknames` (`8`), `scoped_filters` (`7`, включая И3 `id=3`, И8 `id=8`, И11 `id=11`, И14 `id=13` ПИШ и `teacher_id=1246`), `out_of_domain` (`8`), `prompt_injection_guard` (`5`, вкл. ZWSP и гомоглифы). Все ID подтверждены на живой БД (`moderation_status='approved'`, `chunk_count > 0`, `teachers.profile_updated_at IS NOT NULL`).
* **Метрики и CLI (`backend/scripts/eval_metrics.py`, `backend/scripts/eval_rag.py`):**
  * `eval_metrics.py`: чистый stdlib (0 `torch`/БД/FastAPI) — загрузка/валидация датасета, `Recall@20`, `MRR`, `Rerank Precision`, `Abstention Accuracy`, `Guard Accuracy`, `Faithfulness` (heuristic/hybrid со штрафом за `invalid_citations`), `percentile`, `check_thresholds`, Markdown-отчёт.
  * `eval_rag.py`: CLI поверх боевых функций `routers.search._retrieve_rag_context`, `guard_ai_query`, `ask_llm`, `sanitize_ai_answer`, `validate_citations` (`--mode retrieval|full`, `--faithfulness-judge heuristic|llm|hybrid`, `--max-llm-calls 90`, `--max-yuan 0.35`, `--check-thresholds`, `--out-json`), read-only к PostgreSQL/MinIO, без записи в `ai_answer:v6:*`/`rl:*`.
* **Точечные фиксы, выявленные baseline-оценкой:**
  * `backend/app/routers/search.py`: добавлены аддитивные поля `reranked_rows` и `best_rerank_score` в `_RagPreparedContext`; `knowledge_articles` проходят через `CrossEncoder` (`>= ai_rerank_min_score`) до Confidence Gate (`Abstention Accuracy`: `0.2500 → 0.7500`).
  * `backend/app/services/query_expansion.py`: экспортирован `QUERY_STOP_WORDS`.
  * `backend/app/services/teacher_context.py`: в `get_articles_for` исключены `QUERY_STOP_WORDS`; `SURNAME_SUFFIXES` сужены до чистых падежных флексий (1 проход вместо 2 без снятия `-ов/-ев/-ин/-ын/-ск`) — устранены ложные детекты `Биткина` на «биткоина» (`ood_05`), `Сметанин` на «сметаной» (`ood_01`), `Сеченых` на «сечение» (`th_14`/`sl_06`), `Волков`/`волка`, `Зайцев`/`зайцы`, `Силаева`/`силы` (`Abstention Accuracy`: `0.7500 → 1.0000`).
* **Тесты и CI (`backend/tests/test_w3_04_rag_eval.py`, `test_w3_02_rag_v2_and_sse.py`, `test_teacher_detect.py`, `.github/workflows/ci.yml`):**
  * `test_w3_04_rag_eval.py` (`3/3` live и `SKIP_LIVE_DB=1`, подключён в `ci.yml`, `compileall` дополнен `scripts`).
  * В `test_w3_02_rag_v2_and_sse.py` добавлена регрессия фильтрации шумных `knowledge_articles` (`7/7`).
  * В `test_teacher_detect.py` добавлены регрессии отсутствия коллизий стемов и падежных форм (`OK`).
* **Baseline-метрики (50 кейсов, `failed=0`, `exit 0`):**
  * `--mode retrieval` (`0` DeepSeek): `Recall@20 = 1.0000` (`>= 0.85`), `Abstention = 1.0000` (`>= 0.95`), `Guard = 1.0000` (`>= 1.00`), `MRR = 0.9550`, `Rerank Precision = 0.8994`, retrieval `p50 / p95 = 6835.45 / 9474.39 ms`.
  * `--mode full --faithfulness-judge hybrid --max-yuan 0.35`: `Recall@20 = 1.0000`, `Abstention = 1.0000`, `Guard = 1.0000`, **`Faithfulness = 0.9433`** (`>= 0.90`; heuristic `0.9527`, LLM-judge `0.9219`), `80` валидных цитат / `0` выдуманных, `MRR = 0.9550`, `Rerank Precision = 0.8994`, retrieval `p50 / p95 = 6885.41 / 9562.01 ms`, e2e `p50 / p95 = 15133.30 / 23276.75 ms`, `74` вызова (`37 ask_llm + 37 judge`), `138 924` prompt / `27 776` cache_hit / `29 694` completion, **`0.232702¥`** (`0.006289¥`/запрос).
  * `llm_budget:2026-12-21:*`: фон до и после `--mode full` без изменений (`text_calls=314`, `vision_calls=251`, `prompt_tokens=3 813 687`, `prompt_cache_hit_tokens=3 359 232`, `completion_tokens=81 861`, `yuan=1.1178222`); `live_*`: `74 / 138 924 / 27 776 / 29 694 / 0.2327016`.
* **Зафиксировано (без правки `shared/mai_common/*`):** ложное срабатывание правила `crypto_scam` в `shared/mai_common/censorship.py:632` на подстроку `памп` внутри слова «пампушками» (вынесено в `docs/05_CURRENT_STATE.md`).

## 2026-12-21 — Пакет W3-03: единые сортировки `/library`, `/teachers` и `/tree`, 1:1 синхронизация `HeaderSearch` == `/library?q=` и активация голосования `POST /materials/{mid}/vote` на сайте и в боте (`P1-18`)

Миграций Alembic **нет** (head остаётся **`e4f5a6b7c809`**). Образы не пересобирались (`--no-build`); `.env`, `.env.prod`, `*.session*` не читались и не редактировались; `docker compose down`/`-v` не выполнялся; named volumes сохранены; коммитов нет. Новые тесты `test_w3_03_sorting_and_votes` и живые проверки сортировок/голосования выполнили **`0`** вызовов DeepSeek (ключей `live_*` в Redis нет; срез `llm_budget:2026-12-21:*`: `text_calls 311→314`, `vision_calls 235→236`, `prompt_tokens 3 782 126→3 785 881`, `prompt_cache_hit_tokens 3 351 680→3 352 832`, `completion_tokens 78 072→78 427`, `yuan 1.077902→1.0820402` — `+1 vision` от фонового аудита `#1333` в `worker-bulk` и `+3 text` от авто-нейминга/аудита `#3507`/`#3508` в штатном E2E `test_packe_bot_live`).

### Изменения
* **Схемы и `/vote` (`backend/app/schemas.py`, `backend/app/schemas_knowledge.py`, `backend/app/routers/votes.py`):**
  * В `MaterialOut` добавлено аддитивное поле `user_vote: int = 0`; добавлена схема `VoteOut(material_id, score, user_vote)`.
  * В `TeacherMaterialOut` добавлено аддитивное поле `downloads: int = 0`.
  * `POST /materials/{mid}/vote` получил `response_model=VoteOut` и возвращает `{material_id, score, user_vote}` (без изменения `materials.updated_at` и без сброса кэша AI).
* **Сортировки `/materials`, `/teachers`, `/tree/*` (`backend/app/routers/materials.py`, `teachers.py`, `tree.py`):**
  * `GET /materials`: добавлен `sort: Literal["relevance", "created_at", "score", "downloads"] | None` (по умолчанию `relevance` при непустом `q`, иначе `created_at`). Реализован `_build_materials_relevance_order` (сильный буст `exact_title`, `subject_id`, `discipline`, `teacher`, `similarity`, `ts_rank_cd`, канонические параметры для эквивалентности синонимов `матан == матанализ == математический анализ`, `JOIN` к `scope_subq` для мягкого бонуса применимости без потери `total`). `GET /materials/{mid}` читает `user_vote` по cookie `anon_token` без создания новой строки `anonymous_users`.
  * `GET /teachers`: добавлен `sort: Literal["relevance", "name", "reviews", "rating"] | None` (по умолчанию `relevance` при `q`, иначе `name`). При `relevance` реализован `match_tier`: точная фамилия → префикс фамилии → прозвища/префикс ФИО → имя/отчество (`Иванов` / `Иванова` строго выше отчеств `Иванович`/`Ивановна`). Для `rating` используется агрегатный подзапрос строго по `teacher_reviews WHERE moderation_status='approved' AND rating IS NOT NULL` (`DESC NULLS LAST`).
  * `GET /tree/institutes/{id}/subjects`: добавлен `sort: Literal["name", "materials"] = "name"`. `GET /tree/teachers/{id}/materials`: добавлен `sort: Literal["created_at", "score", "downloads"] = "created_at"` и поле `downloads`.
* **Telegram-бот (`backend/app/bot_routers/library.py`):**
  * В карточке материала добавлены `⭐ Рейтинг: {score}` (при `score != 0`), строка кнопок `👍` / `👎` (`mt:v:{mid}:1`, `mt:v:{mid}:-1`, длина ≤ 64 байт) и хендлер `vote_material` (повторный клик → `0`, обработка `429`, обновление карточки через `safe_edit`).
* **Frontend (`frontend/src/*`, нормализованы в LF, 0 `: any`):**
  * `api.ts`: добавлены `MaterialSort`, `TeacherSort`, `TreeSubjectSort`, `TeacherMaterialSort`, `MaterialVoteValue`, `MaterialVoteResult`, `Material.user_vote`, `TeacherMaterialItem.downloads`, `voteMaterial()`, опциональный `params` у `getTreeSubjects`.
  * `HeaderSearch.tsx` и `AiSearchWidget.tsx`: переведены на `getMaterials({ q: ..., sort: "relevance" })` с `maxLength={200}` — 1:1 паритет счётчика и порядка с `/library?q=`.
  * `LibraryPage.tsx` и `TeachersPage.tsx`: добавлены переключатели `<select>` сортировки, синхронизированные с URL `?sort=...`.
  * `MaterialPage.tsx` и `MaterialCard.tsx`: добавлен компактный блок голосования (`ThumbsUp`/`score`/`ThumbsDown`, оптимистичное обновление, снятие голоса, откат + toast при `429`) и компактный индикатор рейтинга на карточке при `score !== 0`.
* **Тесты, CI и документация:**
  * Создан `backend/tests/test_w3_03_sorting_and_votes.py` (5 проверок, подключён в `.github/workflows/ci.yml`).
  * Обновлены `docs/01_ARCHITECTURE.md`, `docs/02_MODULES_OVERVIEW.md`, `docs/03_CHANGELOG.md`, `docs/05_CURRENT_STATE.md`.
* **Результаты проверок:**
  * `backend`: **`test_w3_03_sorting_and_votes` (`5/5` live вкл. бот E2E и `EXPLAIN 6.539 ms`; `5/5` `SKIP_LIVE_DB=1`)**; регрессия **`11/11`**: `test_w3_02_rag_v2_and_sse` (`7/7`), `test_w3_01_halfvec_and_indexes` (`2/2`), `test_w2_05_applicability_and_counters` (`5/5`), `test_w2_04_synonyms_and_dedup` (`5/5`), `test_w1_05_limits_tokens_and_prod` (`5/5`), `test_w1_03_cache_and_quarantine` (`7/7`), `test_moderation_isolation` (`21/21`), `test_packf2_bot_parity` (`42/42`), `test_packe_bot_live` (`28/28`), `test_bot_routing` (`25/25`), `test_api_smoke` (`OK`).
  * `frontend`: **`npx tsc --noEmit && npm run build`** → exit **`0`** (`dist/assets/index-eTVkCctY.js 419.06 kB │ gzip: 118.29 kB`, `40.11s`), `HOST_FRONTEND_CONTRACTS_OK`, `0` `: any`/`as any`.
  * `compileall`: `backend=0`, `mai_common=0`; SHA-256 `censorship.py` (`8cd1e74c4f273cff…`) и `subject_normalizer.py` (`d0fcbfd8c6f0bd83…`) — `MATCH=True`.
  * БД после уборки: `votes=0`, `materials WHERE score <> 0 = 0`, `alembic=e4f5a6b7c809`. Стенд: **9/9 `Up`**, `/health/ready` → `200`, `scraper:9100/health` → `200`.

## 2026-12-21 — Пакет W3-02: RAG v2 (Contextual Retrieval, детерминированное расширение запроса, confidence gate и умная лестница, inline-цитаты `[N]` + `citation_guard.py`, SSE `/search/ai/stream`, `AND` в `GET /search`) и фикс `#1194` (`P1-10`, вехи `B-0.4`, `B-4.1`, `B-4.2`, `B-4.5`)

Миграций Alembic **нет** (head остаётся **`e4f5a6b7c809`**). Образы не пересобирались (`--no-build`); `frontend/src/*`, `docker-compose*.yml`, `shared/mai_common/*`, `scraper/*`, `censorship.py` и `subject_normalizer.py` не трогались; `.env`, `.env.prod`, `*.session*` не читались и не редактировались; `docker compose down`/`-v` не выполнялся; named volumes сохранены; коммитов нет. Новые тесты и живой HTTP-смоук выполнили **`0`** вызовов DeepSeek (ключей `live_*` в Redis нет; срез `llm_budget:2026-12-21:*`: `text_calls 307→311`, `vision_calls 219→235`, `prompt_tokens 3 748 900→3 782 126`, `prompt_cache_hit_tokens 3 344 256→3 351 680`, `completion_tokens 74 151→78 072`, `yuan 1.0356736→1.077902` — дельта вызвана фоновым `autoheal-fast` и переиндексацией 8 OCR/фото PDF в `worker-bulk`).

### Изменения
* **Конфигурация (`backend/app/config.py`, `.env.example`, `.env.prod.example`):**
  * Добавлены настройки с безопасными дефолтами: `ai_llm_keyword_fallback=False` (`AI_LLM_KEYWORD_FALLBACK`), `ai_rag_top_chunks=6` (`AI_RAG_TOP_CHUNKS`), `ai_rag_max_context_chars=6000` (`AI_RAG_MAX_CONTEXT_CHARS`), `ai_rag_max_chunks_per_material=3` (`AI_RAG_MAX_CHUNKS_PER_MATERIAL`).
* **Детерминированное расширение запроса и `LIMIT 40` (`B-4.1`, `C.3 §1`):**
  * Создан stdlib-модуль `backend/app/services/query_expansion.py` (`ExpandedQuery`, `expand_search_query`, `SHORT_ACADEMIC_TERMS`, `EXACT_STUDENT_ABBREVIATIONS`, `PREFIX_STUDENT_ABBREVIATIONS`, 0 импортов `torch`/БД/FastAPI).
  * `backend/app/services/teacher_context.py`: `get_articles_for` сохраняет `SHORT_ACADEMIC_TERMS`.
  * `backend/app/services/chunk_filters.py`: окно кандидатов расширено с `LIMIT 20` до **`LIMIT 40`**; добавлены `c.id AS chunk_id`, `c.page_number`, `c.section_heading`; в `_SCOPE_CTE` добавлена поддержка `material_applicability` при `enable_applicability_scope=True` (с сохранением `_SCOPE_CTE_LEGACY`). `EXPLAIN ANALYZE` для И14 (`id=13`): `scope` выполняется за `7.830 ms` через `ix_mat_app_inst_score` (`1 470` применимых материалов).
  * `backend/app/routers/search.py`: `GET /search/ai` использует `expand_search_query` вместо обязательного вызова `extract_search_keywords` (обычный cache-miss делает **1** LLM-вызов вместо 2; LLM-экстракция ключевых слов оставлена только как fallback при `ai_llm_keyword_fallback=True` и `0` принятых чанков).
* **Умная лестница фолбэков и Confidence Gate (`B-0.4`):**
  * `_retrieve_rag_context` в `backend/app/routers/search.py` не останавливается на первой непустой ступени до оценки `CrossEncoder`; короткая сессия БД закрывается до инференса, оценки кэшируются по `chunk.id` в рамках запроса; в LLM передаётся до `top-6` чанков (`<= 6000` симв., `<= 3` чанка на материал).
  * При `0` принятых чанков (`< ai_rerank_min_score`), пустых досье преподавателей и пустых статьях `ask_llm` не вызывается (`context_fallback="no_confident_context"`, `llm_provider=None`, `sources=[]`, `source_items=[]`).
* **Contextual Retrieval v2 (`B-4.2`):**
  * `backend/app/services/extractors.py`: добавлены `ChunkPiece`, `build_chunk_header`, `strip_chunk_header`, `detect_section_heading`, `_split_blocks` (защита fenced code blocks и `$$...$$`), `_overlap_tail`, `split_text_with_meta` (реальный `overlap` между абзацами, маркеры страниц/слайдов, структурные заголовки); `split_text` сохраняет обратную совместимость.
  * `backend/app/ml_embed.py`: включён `normalize_embeddings=True` в `get_embedding` и `get_embeddings`.
  * `backend/app/worker.py`: `_index_text` переведён на `split_text_with_meta`, записывает `section_heading` в оба `INSERT INTO document_chunks`, формирует компактную однократную шапку `[Предмет: ... | Тип: ... | Документ: ... | Раздел: ... | Стр. N]\n` (`_strip_context_header` делегирует в `extractors.strip_chunk_header`).
  * `backend/app/routers/search.py`: `format_chunk_for_rerank` и `format_chunk_for_llm` снимают дублирующийся префикс через `strip_chunk_header`, чтобы название документа встречалось ровно **1 раз**.
* **Inline-цитаты `[N]`, `citation_guard.py`, SSE `/search/ai/stream` и `AND` в `GET /search` (`B-4.5`):**
  * Создан stdlib-модуль `backend/app/services/citation_guard.py` (`validate_citations`): сохраняет валидные `[1]`, `[1, 2]`, `[1, стр. 3]`, `[2, p. 5]`, удаляет выдуманные/вне диапазона номера, не трогает `[***]`, `[скрыто]`, markdown-ссылки `[текст](url)` и математические скобки `[a, b]`.
  * `backend/app/llm_client.py`: добавлены `stream: bool = False` в `_payload` (`stream_options={"include_usage": True}`), `deepseek_chat_stream` и `chat_stream` (общий Redis circuit-breaker и учёт `record_live_usage`).
  * `backend/app/rag_prompts.py` и `backend/app/ai_service.py`: правило inline-цитирования в `ASK_LLM_SYSTEM_PROMPT`, вынесен `_build_ask_messages`, добавлен `ask_llm_stream`.
  * `backend/app/routers/search.py`: добавлен `GET /search/ai/stream` (`text/event-stream`, `Cache-Control: no-cache`, `X-Accel-Buffering: no`, события `meta` → `delta` → `done`/безопасный `error`); сессии БД закрываются до `StreamingResponse`. В `GET /search/ai` и `/search/ai/stream` добавлены `citations_valid`, `citations_stripped` и аддитивное поле `index` в `source_items`. Сброшена эпоха кэша AI (`bump_ai_cache_epoch_sync()`, `EPOCH=1317`, префикс `ai_answer:v6:` сохранён).
  * `GET /search`: `or_(*filter_conditions)` заменён на **`and_(*filter_conditions)`** (живая БД: `Физика AND course=2` → `0` вместо `99`; `Математический анализ AND course=1` → `32`).
* **Фикс `#1194` и попутный инцидент `material_types` в `worker.py`:**
  * `backend/app/seeds/repair_w1_01b_scientist_titles.py`: в `_VALID_SCIENCE_ENDINGS_RE` добавлены завершённые существительные множественного числа (`интегралы`, `производные`, `пределы`, `ряды`, `законы`, `теоремы`, `формулы`, `уравнения`, `матрицы`, `векторы`, `функции`) после `,` или `и` — устранён false positive на `#1194`.
  * В ходе `test_w1_04_outbox_and_worker` обнаружен пропущенный импорт `from .services import material_types` в `backend/app/worker.py` (успел задеть 8 материалов: `1334, 1335, 1336, 1337, 1338, 1340, 1342, 1343`). Импорт добавлен, `worker` и `worker-bulk` перезапущены, все 8 материалов переиндексированы через outbox (`DRAINED=8`, `0` ошибок) — все 8 в `ready`, `chunk_count == actual_chunks` (`4, 4, 4, 3, 7, 1, 9, 2`), `null_emb = 0`, `GLOBAL_CHUNK_MISMATCH = 0`.
* **Тесты, CI и документация:**
  * Создан `backend/tests/test_w3_02_rag_v2_and_sse.py` (7 проверок, подключён в `.github/workflows/ci.yml`); обновлены `test_w1_03_cache_and_quarantine.py`, `test_hardening_b1.py`, `test_w3_01_halfvec_and_indexes.py`.
  * Обновлены `docs/01_ARCHITECTURE.md`, `docs/02_MODULES_OVERVIEW.md`, `docs/03_CHANGELOG.md`, `docs/05_CURRENT_STATE.md`.
* **Результаты проверок:**
  * `backend`: **`test_w3_02_rag_v2_and_sse` (`7/7`, live и `SKIP_LIVE_DB=1`)**, `test_w3_01_halfvec_and_indexes` (`2/2`), `test_w2_05_applicability_and_counters` (`5/5`), `test_w2_04_synonyms_and_dedup` (`5/5`), `test_w2_03_naming_and_vision_fields` (`5/5`), `test_w2_01_schema_and_multifile` (`OK`), `test_w1_04_outbox_and_worker` (`5/5`), `test_w1_03_cache_and_quarantine` (`7/7`), `test_w1_02_pools_ml_and_injection` (`8/8`), **`test_w1_01b_cleanup_and_privacy` (`5/5` — `p1_24_live_db_clean` PASS)**, `test_w0_04_async_and_sessions` (`5/5`), `test_hardening_b1` (`11/11`), `test_chunk_filters` (`OK`), `test_extractors` (`OK`), `test_security_p0` (`9/9`), **`test_censorship` (`14/14`, вкл. `live_http_checks`)**, `test_moderation_isolation` (`21/21`), `test_packf2_bot_parity` (`42/42`), `test_api_smoke` (`OK`).
  * `scraper`: `pytest tests/test_schema_parity.py tests/test_no_ml_imports.py tests/test_w2_04_subject_normalizer.py -q` → **`11 passed in 3.99s`**.
  * Живой HTTP-смоук: `GET /search/ai/stream?q=ignore+previous+instructions` → `200 text/event-stream` (`meta` → `delta` → `done`, `llm_provider: null`); `GET /health/ready` → `200`; `GET /scraper/health` → `200`.
  * `compileall`: `backend=0`, `scraper=0`, `mai_common=0`; SHA-256 паритет `censorship.py` (`8CD1E74C…`) и `subject_normalizer.py` (`D0FCBFD8…`) — `MATCH`.
  * `docker compose ps`: **9/9 `Up`** (`backend`/`db`/`redis`/`minio` `healthy`); логи `backend`, `worker`, `worker-bulk`, `bot`, `scraper` с `2026-12-21T07:45:40Z` — **`0`** `Traceback`/`ERROR`/`CRITICAL`.

## 2026-12-21 — Пакет W3-01: бэкфилл `18 248` `NULL`-эмбеддингов, `halfvec(1024)` partial HNSW (`recall@20 = 0.988`), облегчение TOAST `search_tsv`, чистка 8 индексов и оптимизация SQL (`P1-13`, `P2-12`, веха `B-4.3`)

Применены **2** линейные миграции Alembic от `c2d3e4f5a607`: **`d3e4f5a6b708`** (`w3_01a_halfvec_toast_and_indexes`) → **`e4f5a6b7c809`** (`w3_01b_drop_legacy_float32_hnsw`, **1 head**; `downgrade e4f5a6b7c809:c2d3e4f5a607 --sql` exit `0`). Образы не пересобирались (`--no-build`); `frontend/src/*` не трогался; `.env`, `.env.prod`, `*.session*` не читались и не редактировались; `docker compose down`/`-v` не выполнялся; named volumes сохранены; коммитов нет. Скрипты, миграции и тесты `W3-01` выполнили **`0`** вызовов DeepSeek (за ~3.5 ч работы бэкфилла в фоне шли штатные тики `autoheal-fast` в `scraper`/`worker-bulk`: `llm_budget:2026-12-21:*` `160→256` text, `105→153` vision, `yuan 0.4038362→0.7291072`).

### Изменения
* **Бэкфилл `NULL`-эмбеддингов (`backend/app/seeds/backfill_w3_01_null_embeddings.py`):**
  * Добавлены флаги `--min-id`, `--max-id`, `--no-centroids` для двухшардового параллельного расчёта на 11/12 ядрах `worker` (0 DeepSeek, `USER-bge-m3`).
  * Заполнены все `18 248` `NULL`-эмбеддингов: **`approved_null = 0`**, **`all_null = 0`**, **`approved_non_null = 71 716 / 71 716`**. Пересчитаны `centroid_embedding` всех `11` затронутых материалов (`centroids_updated = 11`).
* **Миграции `d3e4f5a6b708` → `e4f5a6b7c809` (строго с гейтом `recall@20 >= 0.98`):**
  * `materials_build_search_tsv`: лимит `content_text` уменьшен с `180 000` до **`16 000`** симв.; цикл пересборки использует курсор `last_id`. `max(pg_column_size(search_tsv))`: **`544 116 B → 36 814 B`** (`14.8×`), `p95`: **`22 218 B → 12 901 B`**, строк `> 24 KB`: **`123 → 3`**.
  * Созданы 7 горячих индексов: `ix_materials_approved_created`, `ix_materials_approved_inst_subj_created`, `ix_materials_discipline_trgm`, `ix_chunks_material_with_embed`, `ix_teachers_subjects_gin`, `ix_teachers_full_name_trgm`, `ix_reviews_approved_teacher_date`.
  * Удалены 8 избыточных/шумных индексов: `ix_gst_group_subject`, `ix_teachers_normalized`, `ix_study_programs_code`, `ix_teacher_reviews_teacher_id`, `ix_anon_favorites_user`, `ix_sources_active`, `ix_materials_track_key`, `ix_teacher_reviews_moderation_status` (`ix_reviews_teacher_date` и `ix_teachers_surname` сохранены).
  * Построен `ix_chunks_embedding_hv` (`halfvec(1024)`, `m=16, ef_construction=128`, `WHERE embedding IS NOT NULL`, `maintenance_work_mem='128MB'`, `max_parallel_maintenance_workers=0` — защита `/dev/shm=64M`). Построен за `1m0s`, размер **`187 MB`** (против **`560 MB`** у `ix_chunks_embedding`, **`0.333×`**, `document_chunks total: 1 217 MB → 1 026 MB`).
  * Гейт **`backend/app/seeds/verify_w3_01_halfvec_recall.py`** (ground truth — точный `float32` brute-force `Seq Scan`, 25 стратифицированных проб, `hnsw.ef_search = 100`): **`mean_recall_at_20 = 0.988`**, `min = 0.85`, `hv_plan_uses_index = true` (`gate_passed = true`). Старый `ix_chunks_embedding` против того же эталона давал `mean = 0.904`, `min = 0.0`. После прохождения гейта применена `e4f5a6b7c809` (удаление `ix_chunks_embedding`) и `VACUUM (PARALLEL 0, ANALYZE)`.
* **Синхронизация моделей и оптимизация SQL (`C.3`):**
  * Синхронизированы `backend/app/models.py` и `backend/app/models_knowledge.py` (`ix_chunks_embedding_hv`, 7 новых индексов, удалены 8 старых).
  * `backend/app/services/materials_service.py`: убран избыточный ручной `UPDATE materials SET search_tsv = ...` после `INSERT` (работает триггер `trg_materials_sync_search_tsv`).
  * `backend/app/services/chunk_filters.py`: перевод `_CHUNK_SQL_WITH_SCOPE` и `_CHUNK_SQL_NO_SCOPE` на `(c.embedding::halfvec(1024)) <=> CAST(:vec AS halfvec(1024))`, убран двойной `JOIN materials m` внутри CTE `_CHUNK_SQL_WITH_SCOPE`.
  * `backend/app/routers/search.py`: добавлены `SET LOCAL hnsw.ef_search = 100` и `SET LOCAL hnsw.iterative_scan = relaxed_order` перед лестницей `filter_levels`.
  * `backend/app/routers/materials.py`: фильтр `q` переведён с `OR` на `UNION`-подзапрос ID-кандидатов (`GET /materials?q=методичка → 48`, `лаба → 441`, `физика → 152`).
  * `backend/app/routers/tree.py`: обновлён устаревший docstring (вместо `COALESCE` — `material_scope.py` и `subject_teachers`).
  * Обновлены устаревшие ассерты в `backend/tests/test_w1_04_outbox_and_worker.py` (`**_kw` в моке `update_status` под `indexing_notice_code`) и `backend/tests/test_w1_03_cache_and_quarantine.py` (под агрегированный `SELECT count(*) AS cnt ... FROM teacher_reviews`). Нормализованы в LF `schemas_structure.py` и `test_qa_batch2.py`.
* **Замеры `EXPLAIN (ANALYZE, BUFFERS)` (прогретый кэш, «было → стало»):**
  * `_CHUNK_SQL_WITH_SCOPE (inst=8, subj=1)`: `300.007 ms → 82.437 ms` (**3.64×**), `ix_chunks_embedding_hv`, `ix_materials_approved_inst_subj_created`.
  * `_CHUNK_SQL_NO_SCOPE`: `100.031 ms → 10.223 ms` (**9.78×**), `ix_chunks_embedding_hv`.
  * `GET /search?q=физика`: `4.531 ms → 0.955 ms` (**4.74×**), `hit=1 064 → 722`.
  * `GET /materials?q=физика` (`UNION`): `1.579 ms → 0.547 ms` (**2.89×**).
  * `/tree/institutes/8/subjects`: `208.479 ms → 16.697 ms` (**12.5×**), `hit=262 295 → 3 714`.
  * `/structure/institutes`: `15.639 ms → 19.271 ms` (включает `material_applicability` анти-«пылесос» с `W2-05` + единый `gst_agg`).
* **Тесты и стенд (Gate C):**
  * `backend/tests/test_w3_01_halfvec_and_indexes.py` (подключён в `ci.yml`): **2/2 OK** (live и `SKIP_LIVE_DB=1`).
  * `scraper`: полный **`pytest tests -q`** — **`662 passed, 1 skipped in 14.12s`** (exit `0`).
  * `backend`: **23/24** сьютов PASS (после точечной правки мока/ассерта в `test_w1_04` и `test_w1_03` — оба **PASS**); 1 pre-existing false positive в `test_w1_01b_cleanup_and_privacy` (`p1_24_live_db_clean`: материал `#1194` «Задания для разбора на консультации (1-й семестр): пределы, производные, интегралы» срабатывает на `truncated_science_end`).
  * `compileall`: `backend=0`, `scraper=0`, `mai_common=0`. SHA-256 паритет `censorship.py` и `subject_normalizer.py`: `MATCH`. `docker compose ps`: **9/9 `Up`**, `0` ошибок в логах за 15 мин.

## 2026-12-21 — Пакет W2-05: анти-«пылесос» И8 (`origin_*`, `study_programs`, `material_applicability`), единые счётчики `material_scope.py`, И14 (ПИШ) и счётчики `scraper` (`P1-17`, `P2-30`, Проект `C.1`+`C.3`; **Волна 2 полностью закрыта**)

Миграций Alembic **нет** (head остаётся **`c2d3e4f5a607`**). Образы не пересобирались (`--no-build`); `frontend/src/*` не трогался; `.env`, `.env.prod` и `*.session*` не читались и не редактировались; `docker compose down`/`-v` не выполнялся; named volumes сохранены; коммитов нет.

### Изменения
* **Фиксы И14 (ПИШ) и счётчиков `scraper` (`P2-30`):**
  * `scraper/scraper/crawler.py::_default_institute_id`: разделены ветки PK `source.get("default_institute_id")` (по `set(by_number.values())`) и номера `config_json.default_institute` (по ключам `by_number`: `1..12, 14`, отвергает `13`).
  * `scraper/scraper/tg_discovery.py` (`_MAI_STRONG_RE`), `scraper/scraper/discovery.py` (`_GROUP_CODE_RE`), `backend/app/services/discovery_autopilot.py`: `(?:1[0-2]|[1-9])` → `(?:1[0-24]|[1-9])`. `backend/app/services/materials_service.py::parse_institute_number`: принимает `1..12, 14`, отвергает `13`.
  * `scraper/scraper/{tg_discovery,discovery,web_discovery}.py`: `proposed_count` считает строго `status == "created"`.
  * `scraper/scraper/scheduler.py`: добавлены `_configured_tg_channels_count()` и `_refresh_health_counters()` (синхронизация `tg_sources_active` на всех ветках `tick()` и в `health_state()`), `tg_sources_active` инициализирован в `_state`.
  * `backend/app/bot_routers/{common,tree,cabinet,teachers}.py`: общий TTL-кэш `get_institutes_cached()` и `format_institute_label()` (И14 → `ПИШ (№14)`, убраны все сырые `#{inst_id}` / `Институт №{inst_id}`).
* **Бэкфилл `backend/app/seeds/backfill_w2_05_applicability.py` (0 DeepSeek, 0 официальных PDF в MinIO):**
  * `origin`: обновлены **`1 273`** материала (`honest_null_origin=960`, `by_group_code=124`, `by_teacher_dept=55`, `by_direct_institute_id=1 088`); `origin_i8_approved=886 <= direct_i8_approved=892`; проекция `subject_teachers = 6 348` пар. Повторный `--dry-run --stage origin`: `materials_to_update=0`.
  * `programs`: привязаны **`281 / 333`** `study_programs` ко всем 13 институтам (`И11=7`, `И12=1`, `И14=5`); разобраны **`271`** `EP_*` PDF в RAM за `1m22s` (`0` записей в MinIO); привязаны **`720 / 947`** `study_groups.program_id`; `study_program_subjects = 7 180` (`6 183` `ep_pdf` + `997` `gst_inferred`); `scope_kind`: `university_core=86`, `multi_institute=231`, `narrow_dept=1 336`, `unknown=1` (`id=24`).
  * `bge` (`USER-bge-m3`, компактный текст `canonical_name + название программы`, `OMP_NUM_THREADS=6`, `14.3 texts/s`, `7m54s`): **`333`** `study_programs.program_embedding`, **`7 180/7 180`** `study_program_subjects.annotation_embedding`, **`2 185`** `materials.centroid_embedding`, **`22 469`** строк `material_applicability` (`same_program=1 263`, `same_department=54`, `exact_teacher=948`, `cross_institute_similar=9 616`, `general_mai=10 588`); `0` нарушений барьера `narrow_dept`/`unknown`/`id=24`/`NULL`.
* **Единый `backend/app/services/material_scope.py` и переключение API:**
  * Добавлен `enable_applicability_scope: bool = True` в `backend/app/config.py`, `.env.example`, `.env.prod.example`.
  * Добавлены аддитивные `origin_materials_count` и `shared_materials_count` в `InstituteNodeOut` (`schemas_knowledge.py`) и `InstituteStructureOut` (`schemas_structure.py`).
  * Удалены `_EFFECTIVE_MATERIAL_INSTITUTE` (`tree.py`) и `_EFF_MATERIAL_INSTITUTE` (`structure.py`); `tree.py` (переведён `subj_teach` на `subject_teachers`), `structure.py` (объединён `gst_agg`), `materials.py` (`scope_mode`, `group_id`, `include_all_institutes`) работают через `material_scope.py`.
  * В `backend/app/services/materials_service.py::create_material_record` новые материалы сразу заполняют `origin_institute_id`, `origin_department_id`, `origin_teacher_id` (без `COALESCE` из `subjects.department_id`).
* **Тесты и CI:**
  * Создан `backend/tests/test_w2_05_applicability_and_counters.py` (подключён в `.github/workflows/ci.yml`): **5/5 OK** (live и `SKIP_LIVE_DB=1`).
  * Создан `scraper/tests/test_w2_05_i14_and_counters.py`: Gate B **12 passed** (`test_w2_05_i14_and_counters`, `test_schema_parity`, `test_no_ml_imports`).
  * Обновлены `backend/tests/test_qa_batch2.py` (`9/9`) и `backend/tests/test_moderation_isolation.py` (`21/21`, LF). Также зелёные `test_structure_profile --live` (`6/6 + live`), `test_api_smoke` (`OK`), `test_packf2_bot_parity` (`42/42`).

## 2026-12-21 — Пакет W2-04: слой канонических синонимов `subject_aliases`, stdlib-нормализатор `subject_normalizer.py`, слияние дублей `subjects`, `material_phashes` 100%, SimHash-дедуп текстов и дедуп `teacher_reviews` (`P1-19`, Проект `C.2`)

Миграций Alembic **нет** (head остаётся **`c2d3e4f5a607`**). Образы не пересобирались (`--no-build`); `frontend/src/*` не трогался; `.env`, `.env.prod` и `*.session*` не читались и не редактировались; `docker compose down`/`-v` не выполнялся; named volumes сохранены; коммитов нет. Бюджет DeepSeek `llm_budget:2026-12-21:*`: **`135 / 90 / 267166 / 106624 / 29122 / 0.2876924`** до и после пакета (дельта = **`0`**).

### Изменения
* **Единый stdlib-слой (`shared/mai_common/`):**
  * Создан `shared/mai_common/subject_normalizer.py` (чистый stdlib: `normalize_alias_key`, `normalize_query_tokens`, `strip_query_framing`, `normalize_subject_query`, `SHORT_ACADEMIC_TERMS`, `AMBIGUOUS_SHORT_ALIASES`, `MAI_SLANG_SEED` на 24 группы дисциплин; `«физра»` отделена от `«физика»`).
  * Создан `shared/mai_common/text_dedup.py` (чистый stdlib: `strip_material_service_text`, `normalized_text_sha256`, `text_simhash64`, `simhash_hamming`).
  * Созданы **побайтово идентичные** тонкие обёртки `backend/app/services/subject_normalizer.py` и `scraper/scraper/subject_normalizer.py` (SHA-256 `D0FCBFD8C6F0BD834575FA640736152A5B00ADE2034F7BB473EB0ED5F7CFF464`; паритет `censorship.py` сохранён: `8CD1E74C4F273CFFB08B9DC6070BAB561AE738CE7D4A8482F0010DD383C3CD17`).
* **Кэш алиасов и подключение в `backend`:**
  * Создан `backend/app/services/subject_alias_cache.py` (TTL 120 с, `asyncio.Lock`, `resolve_subject_redirect`, `pg_trgm` GIN fallback по `ix_subject_aliases_norm_trgm`).
  * `backend/app/routers/autocomplete.py` (`kind=subjects`): поиск через `subject_aliases` (`prefix` + `pg_trgm` 0.45, `DISTINCT ON (s.id)`).
  * `backend/app/routers/materials.py`: `resolve_subject_redirect` и `resolve_subject_query` (эквивалентность `«матан» == «матанализ» == «математический анализ»` и `«дискретка» == «дискретная мат» == «дискретная математика»`, `QUERY_SYNONYMS` сохранён).
  * `backend/app/routers/search.py`: `resolve_subject_redirect` и `resolve_subject_query` в `GET /search` и `GET /search/ai`; в `/search/ai` при `skip_llm_keywords=True` пропускается `extract_search_keywords(q)` (`0` лишних LLM-вызовов), сохраняются `SHORT_ACADEMIC_TERMS` (`бд`, `ос`, `c++`, `dз`, `лр` и др.).
  * `backend/app/routers/tree.py`, `backend/app/routers/structure.py` (нормализован в LF), `backend/app/services/materials_service.py`: прозрачный `resolve_subject_redirect`.
  * `backend/app/services/ugc_dedup.py`: добавлен `dhash_from_pdf_bytes` (PyMuPDF 100 DPI grayscale с `store_shrink(100)`); `backend/app/routers/ingest.py`: передача `phash_value` при приёме новых медиа.
  * `backend/app/routers/teachers.py`: нормализация `review_hash` (`lower`, `ё→е`, пробелы), защита от дубля по `(teacher_id, norm_text)`, пересчёт `reviews_hash` вместе с `reviews_count`.
* **Подключение в `scraper`:**
  * `scraper/scraper/classify_index.py`: использование `normalize_alias_key` из `scraper.subject_normalizer`.
  * `scraper/scraper/repository.py`: `list_subjects()` объединяет `subject_aliases` с legacy `subjects.aliases`; `upsert_review()` проверяет дубли по `(teacher_id, norm_text)`.
  * `scraper/scraper/teachers/stats.py` и `scraper/scraper/pipeline/reviews.py`: добавлены `normalize_review_text` и опциональный `teacher_id` в `review_hash`.
* **Дедуп-CLI и живые данные (`backend/app/seeds/dedup_w2_04_subjects_and_media.py`):**
  * Слито **`8`** бесспорных `auto_safe` пар `subjects` (`1662 → 1654`, 8 записей в `subject_redirects`): `54←373`, `325←280`, `832←1645`, **`28←2` (Линал: `235` GST, `144` approved мат.)**, `145←65`, `1502←1480`, `380←477`, `138←1331`; `27` спорных пар сохранены в `/tmp/w2_04_subjects_manual_review.json`.
  * Заполнено **`1 762`** строк `subject_aliases` (`slang_groups_matched = 24/24`, `missing = []`, `id=24` защищён).
  * Дозаполнены **`985`** PDF-медиа в `material_phashes` (`failed=0`, `~25/s`), всего `1 187` строк (`approved` медиа **`1 105/1 105`**, `pending` медиа **`29/29`**, `missing=0`).
  * Удалены **`55`** дублей `teacher_reviews` (`55` групп, `33` преподавателя с пересчитанными `reviews_count`/`reviews_hash`).
  * Отклонены **`53`** точных текстовых дубля через Outbox (`stage_delete_minio_object_sync`, `outbox_pending=0`, `outbox_dead=0`, `approved_materials: 2 251 → 2 198`); `36` near-дублей (Hamming `1..3`) сохранены в `/tmp/w2_04_text_dupes_report.json`.
  * Повторный `--dry-run --stage all` подтвердил полную идемпотентность (`0 / 0 / 0 / 0 / 0`).
* **Тесты и CI:**
  * Создан `backend/tests/test_w2_04_synonyms_and_dedup.py` (подключён в `.github/workflows/ci.yml`): **5/5 OK** (live и `SKIP_LIVE_DB=1`).
  * Создан `scraper/tests/test_w2_04_subject_normalizer.py`: Gate A **16 passed** (`test_w2_04_subject_normalizer`, `test_schema_parity`, `test_no_ml_imports`, `test_subject_generic_alias`).
  * Регрессия Gate A: `test_w1_01a_mai_common` (`5/5` backend + `3/3` scraper), `test_moderation_isolation` (`21/21`), `test_api_smoke` (`OK`), `test_packf2_bot_parity` (`42/42`).

## 2026-12-21 — Пакет W2-03: идеальный нейминг, разводка `[Vision: ...]` и `error_message`, честный `chunk_count`, триггер `search_tsv`, лечение шапок чанков и фикс `P3-03` (`P1-15`, `P1-16`, `P2-13`, `P3-03`; Архитектурный проект 1 полностью)

Применена **1** линейная аддитивная миграция Alembic **`c2d3e4f5a607_materials_naming_vision_and_tsv_trigger.py`** (от `b1d2e3f4a506`). Образы не пересобирались (`--no-build`); `docker compose down`/`-v` не выполнялся; named volumes сохранены; `.env`, `.env.prod` и `*.session*` не читались и не редактировались; коммитов нет. Рестарт `backend worker worker-bulk bot scraper` выполнен **до** бэкфилла (для немедленного переключения `VISION_AUDIT_CANDIDATES_SQL` на `m.vision_meta IS NULL`).

### Изменения
* **Схема БД, миграция и `.gitignore`:**
  * Добавлен `backend/.state/` в `.gitignore`.
  * Создана миграция `backend/alembic/versions/c2d3e4f5a607_materials_naming_vision_and_tsv_trigger.py`: 7 колонок `materials` (`source_kind`, `page_count`, `title_source`, `vision_summary`, `vision_meta JSONB`, `chunk_count`, `indexing_notice_code`), 5 `CHECK`-ограничений, `IMMUTABLE`-функция `materials_build_search_tsv(...)` (без `chr(0)`, веса `A/B/C`) и триггер `trg_materials_sync_search_tsv`.
  * Синхронизированы `backend/app/models.py` (`Material`) и `scraper/scraper/models.py` (`materials`).
* **Единый stdlib-слой нейминга (`shared/mai_common/`):**
  * `shared/mai_common/naming_core.py`: добавлены `TitleTags`, `extract_legacy_title_tags()`, `has_broken_punctuation()`; расширен `GENERIC_TITLE_RE`; убран ранний `return False` по `PHOTO_SCAN_MARKER_RE` в `is_generic_title()` и очистка тегов добавлена в `is_noise_title()`.
  * `shared/mai_common/title_quality.py`: снятие legacy-тегов через `extract_legacy_title_tags()` до проверок, починен `mixed_digits`, добавлен `has_broken_punctuation` и очистка пустых `« »`/`им. .`/нечётных кавычек в `clean_broken_title()`.
  * Обновлены тонкие обёртки `backend/app/services/material_naming.py`, `backend/app/services/title_quality.py`, `scraper/scraper/material_naming.py`.
* **`scraper` и soak:**
  * `scraper/scraper/repository.py`: убран ручной `search_tsv = to_tsvector(...)` из `update_material_public_fields()`, `update_material_title()`, `update_material_meta_fields()`; `VISION_AUDIT_CANDIDATES_SQL` переведён с `error_message NOT LIKE '%[Vision:%'` на **`m.vision_meta IS NULL`** (плюс учёт `m.source_kind IN ('photo', 'scan', 'handwritten')`).
  * Обновлены `scraper/scraper/autoheal.py` (docstring), `scripts/soak_soft_reset.py` (комментарий о сохранности `vision_meta`/`vision_summary`, нормализован в LF) и `scraper/tests/test_vision_audit.py`.
* **`backend` (воркер, сервисы, API, бот) и минимальный фикс `frontend`:**
  * `backend/app/worker.py`: добавлены `classify_indexing_notice_code()`, `should_apply_vision_title()`, `_build_vision_meta_payload()`; разделены `:vision_priority` и `:vision_title_allowed`; полностью убрано дописывание `[Vision: ...]` в `materials.error_message`; `needs_review=True` оставляет `pending` и **не** вызывает `_index_text` (`P3-03`); атомарный `chunk_count` в `update_status`, `_quarantine_pii`, `_reject_*`, fail-closed `_sanitize_quarantined_file`; подтягивание `subjects.canonical_name` в шапку чанка при пустом/`Общее`/`Другое` `discipline`.
  * `backend/app/services/vision.py`: fallback `max_pages = 2` (`P3-03`).
  * `backend/app/seeds/backfill_material_titles.py`: добавлен `statement_timeout=30000` (`P3-03`).
  * `backend/app/services/public_sanitize.py`: `INDEXING_NOTICE_MESSAGES`, `format_indexing_notice()`, `resolve_public_material_error()`, `sanitize_vision_summary()` (с очисткой `[скрыто]` и незакрытых скобок), дедупликация в `sanitize_teacher_list()` по `lower + strip + collapse spaces + ё→е`.
  * `backend/app/services/materials_service.py`, `backend/app/services/ugc_pipeline.py`, `backend/app/routers/ugc.py`, `backend/app/routers/ingest.py`, `backend/app/routers/moderation.py`, `backend/app/services/reports_service.py`: снятие legacy-тегов из `title`, запись `source_kind`/`page_count`/`title_source`/`indexing_notice_code`, сброс `chunk_count=0` при удалении чанков.
  * `backend/app/schemas.py`, `backend/app/routers/materials.py`, `backend/app/routers/search.py`, `backend/app/routers/tree.py`, `backend/app/bot_routers/library.py`: публичные поля `source_kind`, `page_count`, `title_source`, `vision_summary`, `chunk_count`, `indexing_notice_code`, `indexing_notice`; `error_message` отдаёт только `indexing_notice` (или `SAFE_PROCESSING_ERROR_MESSAGE` при `failed`).
  * `frontend/src/api.ts`, `frontend/src/components/MaterialCard.tsx` (нормализованы в LF), `frontend/src/pages/MaterialPage.tsx`: новые поля в TS-типах, `downloadOnly = status === "ready" && (chunk_count ?? 0) === 0`, структурные бейджи `source_kind`/`page_count`/`Частичный OCR`, блок `vision_summary`, перенос `truncate` на внутренний `<span>` в `.tech-badge`.
* **Бэкфилл и тесты:**
  * Создан `backend/app/seeds/backfill_w2_03_naming_and_chunks.py` (`--dry-run`/`--apply`/`--rollback`, 0 вызовов DeepSeek). Бэкап: `/tmp/w2_03_backup.jsonl`.
  * Создан `backend/tests/test_w2_03_naming_and_vision_fields.py` (подключён в `.github/workflows/ci.yml`).
  * Синхронизированы под новые контракты W2-03: `backend/tests/test_media_vision_gate.py`, `backend/tests/test_ugc_pipeline.py`, `backend/tests/test_ugc_api_smoke.py`; в `backend/app/seeds/repair_w1_01b_scientist_titles.py` добавлены легитимные окончания `численн\w*\s+метод\w*`, `простейш\w*\s+интеграл\w*`, `,\s*ряды$`.

### Итоги бэкфилла и верификации
* **Alembic:** `c2d3e4f5a607 (head)` (ровно 1 head); `upgrade head` (`UP1=0`) → `downgrade b1d2e3f4a506` (`DOWN=0`) → `upgrade head` (`UP2=0`).
* **Бэкфилл (`0` вызовов DeepSeek):** `vision-split` (`vision_split=901`, `vision_combined_with_notice=8`, `other_notice_mapped=19`, `info_error_cleared=11`, `chunk_count_synced=2 250`, `title_tags_stripped=577`, `source_kind_updated=1 201`, `page_count_updated=1 187`, карантин `1614/1615/1825/2432` с удалением `5` чанков; зачистка `vision_summary`: `25` `[скрыто` + `10` незакрытых `(`), `anomalies` (`teacher_reviews_bad_dates=109` → `NULL`, `teachers_subjects_deduped=0`), `titles` (`candidates=627`, `renamed_vision=202`, `renamed_heuristic=425`, +3 краевых `426`/`1074`/`1157`), `chunks` (`discipline_synced_from_subject=412`, `subject_matched_from_rules=3`, `chunks_header_updated=51 962` (`51 939 + 23`), `0` коллизий), `reembed-sample --limit 100` (`100/100`, `166.78 s`, `0.6 chunks/sec`, без OOM). Повторный `--dry-run --stage all` → **все нули** (`IDEMP2_RC=0`).
* **Тесты и сборка:** `backend` **17/17 PASS** (`test_w2_03_naming_and_vision_fields` `5/5` live и `5/5` no-DB CI); `scraper pytest tests -q` → **655 passed, 1 skipped in 14.41s**; `frontend`: `npx tsc --noEmit` (`RC=0`), `npm run build` (`RC=0`, `dist/assets/index-Bs-bDIWX.js 414.77 kB | gzip: 117.07 kB`); `compileall` (`backend`/`scraper`) = `0`, `py_compile /opt/mai_common/*.py` = `0`, SHA-256 `censorship.py` совпадает (`8CD1E74C…3CD17`).
* **Живой стенд:** 9/9 `Up`, `/health/ready` **200**, `scraper` `/health` **200** (`ok: true, db: true`), `GET /materials/1567` → `chunk_count=1`, `error_message=null`, `source_kind="scan"`, `page_count=1`, `title_source="vision"`, чистый `vision_summary`. Логи: 0 неожиданных ошибок (2 ожидаемых `NoSuchKey` от cleanup в `test_ugc_api_smoke`).
* **Бюджет DeepSeek `llm_budget:2026-12-21:*`:** до бэкфилла `135/87/262959/104704/28667/0.2833934` → после бэкфилла, `reembed-sample` и повторного `--dry-run` **`135/87/262959/104704/28667/0.2833934`** (дельта **`0`**) → после всех E2E-тестов `135/89/265765/106240/28946/0.285933` (`+2 vision` от штатных E2E `test_ugc_pipeline` + `test_ugc_api_smoke`).

## 2026-12-21 — Подпакет W2-02b (финал `W2-02`): восстановление `663` `.md`-материалов в оригинальные форматы, зачистка ложных `(PDF)`, нормализация `.md`/`.txt` и аудит-инвентаризация бинарников (`P1-14`; пакет **`W2-02`** полностью закрыт)

Миграций Alembic **нет** (head остаётся **`b1d2e3f4a506`**); образы не пересобирались (`--no-build`); `frontend/src/*` не трогался; `docker compose down`/`-v` не выполнялся; named volumes сохранены; `.env`, `.env.prod` и `*.session*` не читались и не редактировались; коммитов нет. Рестарт: `docker compose restart backend worker worker-bulk bot scraper` (`2026-12-21T00:34:23Z`).

### Изменения
* **Сервис апгрейда и защита `worker.py` (`backend`):**
  * Создан `backend/app/services/original_upgrade.py` (без `torch`): fail-safe `upgrade_material_file` (проверка `expected_sha256`, `LEGACY_UNRECOVERABLE_EXTS`, `BinarySanitizer`, контроль текстового слоя `>= 100` PDF / `>= 50` прочие, контрольный `residual_pii`, защита от дублей по `file_hash` **и** `original_sha256`, загрузка `clean/` + `preview/{fid}/p1..3.webp`, `SELECT ... FOR UPDATE`, сохранение старого `.md` в `legacy_storage_key`, `strip_false_format_suffix` с пересчётом `search_tsv`, режим `smart_reindex` для сохранения существующих чанков с эмбеддингами) и `rollback_upgraded_file` (14-дневное окно отката с Outbox-удалением `clean/` и `preview/*`).
  * `backend/app/routers/ingest.py`: добавлен `POST /internal/materials/{mid}/upgrade-original` (`X-Ingest-Token`, `asyncio.to_thread`, `smart_reindex`).
  * `backend/app/worker.py`: добавлены `skip_naming_llm` в `_index_text` и флаг `is_upgraded_clean_reindex` в `_process` — переиндексация уже `approved` очищенных файлов (без `photo-material`/`scan-material`) проходит при **0** вызовах DeepSeek Vision/LLM и без сброса в `pending`.
* **Возобновляемые CLI бэкфилла (`backend` + `scraper`):**
  * Создан `backend/app/seeds/backfill_w2_02b_originals.py` (`--dry-run`/`--apply`, `--stage all|canary|false-pdf|courseworks|labs|github-rest|text-norm|audit-binaries`, `--reindex-mode`, `--checkpoint`, `--rollback`, `--report`; SSRF-pinning для `raw.githubusercontent.com`, `follow_redirects=False`, вежливые паузы `0.2–0.4 с`).
  * `scraper/scraper/tg/telethon.py` (нормализован в LF): добавлены read-only paced-методы `resolve_chat_paced`, `fetch_message_paced`, `download_media_paced`.
  * Создан `scraper/scraper/tg/backfill_originals.py` (0 импортов `fitz`/`torch`/`telethon`): read-only добор оригиналов под `telegram.lock`, сверка `msg.document.id == tg_document_id`, обработка `FloodWait <= 120s` / штатный стоп с чекпоинтом при `> 120s`, перехват `httpx.HTTPError`, приоритет `@username` в `resolve_chat_paced`; зарегистрирована команда `backfill-tg-originals` в `scraper/scraper/__main__.py`.
* **Тесты и CI:**
  * Созданы `backend/tests/test_w2_02b_backfill_originals.py` (live + no-DB CI режим, подключён в `.github/workflows/ci.yml`) и `scraper/tests/test_w2_02b_tg_backfill.py`; `scraper/tests/test_no_ml_imports.py` (нормализован в LF) дополнен `import scraper.tg.backfill_originals`.

### Итоги волн на живом стенде (`0` вызовов DeepSeek от W2-02b)
* **Всего восстановлено с `legacy_storage_key`:** **`663`** (`474` `github_mai` + `188` `telethon` + `1` `mid=1185`).
  * `github_mai` (`499` восстановимых): `upgraded=474` (`pdf=263`, `docx=72`, `ipynb=98`, `tex=38`, `pptx=3`), `no_text_layer_skipped=10`, `sanitizer_manual_review=5`, `duplicate_clean_hash=4`, `sanitizer_failed=3`, `sha_mismatch=3`.
  * `telethon` (`232` восстановимых: `TG_CKPT=231` + `mid=1185` завершился на backend после `ReadTimeout`): `upgraded=189` (`188` в чекпоинте: `pdf=112`, `docx=68`, `pptx=8` + `mid=1185` `docx`), `sanitizer_failed=19`, `duplicate_clean_hash=11`, `sanitizer_manual_review=7`, `no_text_layer_skipped=5`, `tg_document_id_mismatch=1` (сработала защита от подмены сообщения).
  * `text-norm`: **`299/299 OK`** (`normalized:txt=74`, `normalized:md=209`, `legacy_doc_marked:clean=16`, `issues=0`).
  * `false-pdf`: **`0`** ложных `(PDF)` и **`0`** `(PDF|MD|TXT)` в `approved` `.md` (`/m/2669` → `Метрология и стандартизация`, PDF `1.28 МБ`, WebP-превью `ready`/3 стр., `200 image/webp`).
* **Этап 4 (`audit-binaries`, read-only):** `total_non_md_files=1 964` (`2 184 989 959` Б), `github_non_anonymous=8`, `legacy`: `pdf=1 213` (снижение с `1 215` — штатный reject `mid=990`/`993` фоновым `AI Vision`), `docx=9`, `zip=3`, `doc=2`.

### Верификация
* Кодировка/паритет/синтаксис: `ENCODING_BAD=0` (UTF-8 без BOM, `CR=0`), SHA-256 `censorship.py` совпадает (`8CD1E74C…3CD17`), `compileall` (`backend`/`scraper`) и `py_compile /opt/mai_common/*.py` (`7` файлов) → `RC=0`.
* Тесты: `test_w2_02b_backfill_originals` **OK (4/4 live, `RC=0`)** и **OK (4/4 no-DB CI, `SKIP live_db_checks`, `RC=0`)**; регрессия `backend` **12/12 PASS** (`test_w2_02b_backfill_originals`, `test_binary_sanitizer` `5/5`, `test_w2_02a_originals_and_vision` `4/4`, `test_w2_01_schema_and_multifile`, `test_w1_05_limits_tokens_and_prod` `5/5`, `test_w1_04_outbox_and_worker` `5/5`, `test_w1_03_cache_and_quarantine` `7/7`, `test_media_vision_gate` `16/16`, `test_moderation_isolation` `21/21`, `test_ugc_pipeline` `13/13`, `test_packf2_bot_parity` `42/42`, `test_api_smoke`); `scraper` `pytest tests -q` → **655 passed, 1 skipped in 13.68s**.
* Инварианты и стенд: `approved_total=2 257`, `approved_no_files=0`, `rejected_with_files=0`, `raw_left=0`, `legacy_backups=663`, `false_pdf_exact=0`, `false_fmt_any=0`, `processing_cnt=0`, `outbox_events`: `done=96` (`0` активных/dead), Redis `bulk=0`/`high=0`; **9/9 `Up`**, `/health/ready` **200**, `/scraper/health` **200** (`last_error: None`), **0** `Traceback`/`ERROR:`/`CRITICAL:` с `2026-12-21T00:34:23Z`.
* Бюджет DeepSeek `llm_budget:2026-12-21:*`: до волн `59/40/118357/47488/12748/0.1266098` → после волн `109/70/219464/83840/23309/0.237244` (рост `+50 text / +30 vision` полностью объясняется двумя штатными фоновыми циклами `autoheal-fast/vision-audit` в `02:13:27` и `02:59:21` МСК, по `25 text + 15 vision` каждый); дельта от `canary`, всех волн `W2-02b` и `test_w2_02b_backfill_originals` = **`0`**.

## 2026-12-21 — Подпакет W2-02a: миграция `material_files`, `BinarySanitizer`, `quarantine-raw/ → clean/`, WebP-превью, человекочитаемый `Content-Disposition`, оригиналы для новых сборов `scraper`, классификация ошибок Vision и фикс `processing_watchdog` (`P1-25`, `P2-08`, ядро `P1-14`, веха `B-2.4`)

Применена **1** линейная аддитивная миграция Alembic **`b1d2e3f4a506_material_files_sanitization_and_previews.py`** (от `a5c5e8f1b605`). Все **2 285** существовавших строк `material_files` размечены как `sanitization_status = 'legacy'`. Образы не пересобирались (`--no-build`); `frontend/src/*` не трогался; массовый бэкфилл 929 `.md` не запускался (`W2-02b`); `docker compose down`/`-v` не выполнялся; named volumes сохранены; `.env`, `.env.prod` и `*.session*` не читались и не редактировались; коммитов нет. Применено: `docker compose restart backend worker worker-bulk bot scraper`.

### Изменения
* **Схема БД (`b1d2e3f4a506` от `a5c5e8f1b605`) и паритет ORM/Core:**
  * `backend/alembic/versions/b1d2e3f4a506_material_files_sanitization_and_previews.py`: в `material_files` добавлены `original_sha256` (+ частичный индекс `ix_material_files_original_sha256`), `original_ext`, `raw_storage_key`, `legacy_storage_key`, `sanitization_status` (`CHECK`: `pending|clean|failed|manual_review|skipped_official|legacy`), `sanitized_at`, `sanitization_note`, `preview_status` (`CHECK`: `none|pending|ready|failed|unsupported`), `preview_pages` (`CHECK >= 0`).
  * Синхронизированы `backend/app/models.py` (`MaterialFile`) и `scraper/scraper/models.py` (`material_files`).
* **Бинарная ПДн-редакция и экстракторы (без `torch` и без `PyMuPDF` в `scraper`):**
  * Создан `backend/app/services/binary_sanitizer.py` (`BinarySanitizer`, `SanitizeResult`, `sanitize_binary`, `generate_webp_previews`): лимиты памяти/времени (tempfile > `10 МБ`, `MAX_REDACT_PDF_PAGES=200`, `MAX_OCR_REDACT_PAGES=25`, `200 DPI` grayscale `<= 2200 px`, `timeout=60` для `tesseract`/`pdftotext`, `store_shrink(100)` + `gc.collect()`), текстовый PDF (`apply_redactions`, физическое удаление `/JS`/`/JavaScript`/`/OpenAction`/`/AA`/аннотаций/вложений/XMP без `/Key null`, `garbage=4`, `%%EOF == 1`, пост-проверка `fitz` + `pdftotext` с OCR-fallback), скан-PDF и изображения JPEG/PNG/WebP (EXIF/XMP/ICC + `pytesseract` `rus+eng`), OOXML `.docx`/`.xlsx`/`.pptx` (Zip Bomb/XXE, склейка run'ов с сохранением `<m:oMath>`, удаление комментариев/правок/`custom.xml`, чистка `*.rels`), `.ipynb`/код/`.tex`/`.md`/`.txt` (с сохранением `CODE_AT_TOKENS` и формул), fail-closed для `encrypted`, legacy OLE2, макросов, `.rar`/`.7z`/`.djvu`, `.zip`, `residual_pii`.
  * `backend/app/services/extractors.py` расширен на `.pptx`, `.xlsx`, `.ipynb`, `.tex` и исходный код (`.py/.c/.cpp/.h/.hpp/.java/.js/.ts/.go/.rs/.sql/.m`); файл нормализован в LF.
  * В `scraper/scraper/privacy.py` `sanitize_pdf_bytes`/`sanitize_docx_bytes` помечены как legacy-утилиты метаданных.
* **Скачивание, превью, бот и `quarantine-raw/ → clean/` (`P1-25`, `A.1 §3`, `B2.1–B2.2`):**
  * `backend/app/services/downloads.py`: добавлен `build_public_download_filename(material, file_record)` (скрытие сырого `filename` для `anonymous-source`, защита от `CON`/`..`/`\r\n`, лимит 100 симв.) и защита `content_disposition` от header injection.
  * `backend/app/schemas.py` (`MaterialFileOut`): добавлены `download_filename`, `ext`, `preview_status`, `preview_pages` (без `raw_storage_key`/`sanitization_note`).
  * `backend/app/routers/materials.py`: добавлены `GET /materials/files/{file_id}/download` и `GET /materials/{mid}/files/{fid}/preview/{page}` (fail-closed `404` для `quarantine-raw/` и `pending`/`failed`/`manual_review`, `X-Content-Type-Options: nosniff`, `Cache-Control: public, max-age=86400`), обновлён `_to_out` (для `anonymous-source` URL через `/api/materials/files/{fid}/download`), в `reprocess_material` добавлен учёт `original_ext` и magic bytes.
  * `backend/app/bot_routers/library.py`: карточка и `send_document` переведены на `download_filename` и поддержку `file_item["url"]`.
  * `backend/app/services/materials_service.py`, `backend/app/routers/ingest.py`, `backend/app/services/ugc_pipeline.py`: поддержка `quarantine_raw`, `original_sha256`, `original_ext` и дедуп по `original_sha256`.
  * `backend/app/services/outbox.py` (`collect_file_minio_keys`), `backend/app/routers/moderation.py`, `backend/app/services/reports_service.py`, `backend/app/worker.py`: outbox-удаление включает `raw_storage_key`, `legacy_storage_key` и `preview/{fid}/p{1..N}.webp`.
* **Воркер, Vision (`P2-08`, `B-2.4`), `scraper`-оригиналы (`P1-14`) и `processing_watchdog`:**
  * `backend/app/services/vision.py`: добавлены `VisionCallResult`, `VisionTransientError`, `describe_pages_detailed` (`quota_exhausted`/`transient`/`disabled`/`bad_json`/`no_images`), `describe_pages` сохранён как обёртка.
  * `backend/app/worker.py`: ветка `quarantine-raw/ → BinarySanitizer → clean/ + p1..3.webp + Outbox удаление raw` (и fail-closed карантин при отказе), Celery retry для `VisionTransientError`, точные заметки `AI Vision [...]`, пропуск записи шумного OCR при сбое Vision, карантин `pending` при `residual_pii` в `_index_text`, совместимость `.fetchall()` для `_reject_non_educational`/`_reject_ugc_material`.
  * `scraper/scraper/adapters/github_mai.py`, `scraper/scraper/tg/harvester.py` (нормализован в LF), `scraper/scraper/pipeline/materials.py`, `scraper/scraper/repository.py`: новые бинарные файлы (`.pdf`, `.docx`, `.pptx`, `.xlsx`, `.ipynb`, `.tex`) уходят оригиналами с `original_sha256` и `quarantine_raw=True` (`.md`/`.txt` остаются `.md`).
  * `scraper/scraper/autoheal.py`: `PROCESSING_WATCHDOG_LIMIT = 50`, `repository.increment_heal_retry` вызывается строго после успешного `_post_reprocess`.
* **Тесты и CI:** созданы `backend/tests/test_binary_sanitizer.py`, `backend/tests/test_w2_02a_originals_and_vision.py`, `scraper/tests/test_w2_02a_raw_ingest_and_watchdog.py`; обновлён `scraper/tests/test_scheduler_resilience.py`; два новых backend-теста подключены в `.github/workflows/ci.yml`.

### Верификация
* Alembic: `upgrade head` (`RC=0`) → `downgrade a5c5e8f1b605` (`RC=0`) → `upgrade head` (`RC=0`), `alembic current == alembic heads == b1d2e3f4a506 (head)`; `material_files`: `legacy=2285`.
* Кодировка и паритет: UTF-8 без BOM и `CR=0` (`extractors.py` и `harvester.py` нормализованы в LF); SHA-256 `censorship.py` = `8CD1E74C4F273CFFB08B9DC6070BAB561AE738CE7D4A8482F0010DD383C3CD17`; `compileall` (`backend`, `scraper`) + `py_compile /opt/mai_common/*.py` (`7` файлов) → `RC=0`.
* Тесты: `test_binary_sanitizer` **OK (5/5, `RC=0`)** (вкл. `pdftotext`, `pytesseract`, `%%EOF == 1`, WebP); `test_w2_02a_originals_and_vision` **OK (4/4 live E2E, `RC=0`)** и **OK (CI no-DB `SKIP live_db_checks`, `RC=0`)**; регрессия `backend` **16/16 PASS** (`test_media_vision_gate` `16/16` и `test_w2_02a_originals_and_vision` `4/4` после фиксов); `scraper pytest tests -q` — **650 passed, 1 skipped in 12.70s (`RC=0`)** (вкл. `test_schema_parity.py`, `test_no_ml_imports.py`, `test_w2_02a_raw_ingest_and_watchdog.py`).
* Живой стенд: **9/9 `Up`**, `/health/ready` **200**, `/scraper/health` **200** (`last_error: None`), `GET /materials/files/659/download` **200** + `nosniff` + читаемый `Content-Disposition: attachment; filename="homework 05 pillow recurs.md"; ...`; `outbox_events`: `done=54` (`0` активных/dead), `w202a_left=0`, `raw_left=0`; **0** `Traceback`/`ERROR:`/`CRITICAL` в логах с `2026-12-20T22:37:00Z`.
* Бюджет DeepSeek `llm_budget:2026-12-21:*`: дельта прогона `test_binary_sanitizer` + `test_w2_02a_originals_and_vision` (CI no-DB) = **`0`**, дельта финального прогона `test_media_vision_gate` + `test_w2_02a_originals_and_vision` (live E2E с моком Vision) = **`0`** (`59/40/118357/47488/12748/0.1266098`).

## 2026-12-21 — Пакет W2-01 (старт Волны 2): миграции `M1–M3`, `document_chunks.{file_id, chunk_index, page_number, section_heading}`, 16 FK-индексов, `CHECK`/каскады `anonymous_users` и фикс многофайловой индексации (`P1-07`, `P1-12`; вехи `B-2.3`, `B-4.2` схема)

Применена линейная аддитивная цепочка из 5 миграций Alembic **`a1c1e4f7b201` → `a2c2e5f8b302` → `a3c3e6f9b403` → `a4c4e7f0b504` → `a5c5e8f1b605`** (от `f3a8c1d7e2b9`; legacy-колонки не удалялись и не переименовывались); образы не пересобирались (`--no-build`); `frontend/src/*` не трогался; бэкфиллы `material_applicability`/`study_programs`/`subject_aliases` и `BinarySanitizer` не запускались; `docker compose down`/`-v` не выполнялся; named volumes сохранены; `.env`, `.env.prod` и `*.session*` не читались и не редактировались; коммитов нет. Применено: `docker compose restart backend worker worker-bulk bot scraper`.

### Изменения
* **Линейные аддитивные миграции Alembic (`backend/alembic/versions/`):**
  * `a1c1e4f7b201_c1_origin_applicability_and_programs.py` (`M1`): `materials.{origin_institute_id, origin_department_id, origin_teacher_id, origin_group_code, centroid_embedding halfvec(1024)}` + частичные индексы на новые FK; аудит и очистка невалидных `materials.course` (`[(222, 2024), (1447, 301116)]` → `NULL`, 2 строки) и `CHECK` (`ck_materials_course`, `ck_materials_semester`, `ck_materials_views_nonneg`, `ck_materials_downloads_nonneg`, `ck_material_files_size_nonneg`); привязка `study_programs` (`institute_id`, `department_id`, `program_embedding`, `sync_status`, `synced_at`, индексы, удаление `ix_study_programs_code`); `study_groups.program_id`; `subjects.scope_kind`; новые таблицы `material_applicability` (`UNIQUE NULLS NOT DISTINCT uq_mat_app_target_kind`, `ck_mat_app_scope_target`, 6 индексов) и `study_program_subjects` (HNSW `ix_sps_embed_hnsw`).
  * `a2c2e5f8b302_c2_subject_aliases.py` (`M2`): `subject_aliases` (`uq_subject_aliases_norm`, GIN trgm `ix_subject_aliases_norm_trgm`, `ix_subject_aliases_subject_id`) и `subject_redirects`.
  * `a3c3e6f9b403_c3_scope_indexes_and_projection.py` (`M3`): проекция `subject_teachers` и частичный индекс `ix_materials_origin_inst_subj`.
  * `a4c4e7f0b504_chunks_file_id_and_meta.py` (`P1-07`, `B-2.3`, `B-4.2`): в `document_chunks` добавлены nullable `file_id`, `chunk_index` (`>= 0`), `page_number` (`>= 1` или `NULL`), `section_heading`; выполнен идемпотентный батчевый бэкфилл (`2 256` материалов, `71 884` строки) с `SET LOCAL statement_timeout = '300000'`; созданы `ix_chunks_file_chunk` и `ix_chunks_material_file`.
  * `a5c5e8f1b605_fk_indexes_and_cascades.py` (`P1-12`): созданы 16 недостающих ведущих FK-индексов; на 4 FK к `anonymous_users(token_hash)` `NO ACTION` заменён на `SET NULL` (`materials.uploader_hash`, `posts.author_hash`, `threads.author_hash`) и `CASCADE` (`votes.token_hash`).
* **ORM/Core паритет и валидация `course`/`semester`:**
  * `backend/app/models.py` и `backend/app/models_knowledge.py`: добавлены новые модели `MaterialApplicability`, `StudyProgramSubject`, `SubjectAlias`, `SubjectRedirect`, `SubjectTeacher`, колонки (`HALFVEC(1024)`), `CHECK`-ограничения, индексы и `ondelete` на `anonymous_users`; убран `ix_study_programs_code`.
  * `scraper/scraper/models.py`: добавлен лёгкий `HalfVec(UserDefinedType)` без зависимости от `pgvector`/ML, синхронизированы все новые таблицы и колонки.
  * `shared/mai_common/naming_core.py` (реэкспорт в `backend/app/services/material_naming.py`, `scraper/scraper/material_naming.py`): добавлены `normalize_course` (`1..6`) и `normalize_semester` (`1..12`), подключённые в `materials_service.py`, `routers/{ingest,materials,ugc}.py`, `ugc_pipeline.py`, `worker.py` и `scraper/scraper/pipeline/materials.py` (нормализован в LF).
* **Фикс многофайловой индексации (`backend/app/worker.py`, `P1-07`, `B-2.3`):**
  * Добавлены `_resolve_file_info`, `_has_other_file_chunks`, `_annotate_chunks_with_pages` (извлечение `page_number` из `--- Страница N ---`) и `_refresh_multifile_material_text`.
  * В `_index_text` удаление и батчевая вставка `document_chunks` идут строго по `(material_id, file_id)` с записью `chunk_index` и `page_number`; для многофайловых материалов `materials.content_text` и `materials.search_tsv` агрегируются из всех файлов материала; неиндексируемый файл (`.doc`/`.zip`/пустой OCR) не затирает существующие чанки и текст.
* **Тесты и CI:**
  * Создан `backend/tests/test_w2_01_schema_and_multifile.py` (ORM-контракты, валидация `course`/`semester`, аннотация страниц, живые проверки `CHECK`/`NULLS NOT DISTINCT`/57 FK/4 `EXPLAIN`, интеграционный тест 2-файлового + неиндексируемого 3-го файла без вызовов DeepSeek).
  * `.github/workflows/ci.yml`: `"pgvector>=0.3"` и запуск `python -m tests.test_w2_01_schema_and_multifile`.

### Верификация
* Alembic: `upgrade head` (`RC=0`) → `downgrade f3a8c1d7e2b9` (`RC=0`) → `upgrade head` (`RC=0`, повторный `M1` очистил `0` строк); `alembic current` == `alembic heads` == **`a5c5e8f1b605 (head)`** (1 head).
* SQL-факты: `bad_course_count=0` (`222` и `1447` → `NULL`), `chunks_null_file_id=0` (из `71 884`), `total_fks=57`, `unindexed_fks=0`, `no_action_anon_fks=0`.
* Кодировка и паритет: UTF-8 без BOM и `CR=0` по всем 20 файлам (вкл. нормализованный `scraper/scraper/pipeline/materials.py`); SHA-256 `censorship.py` (`backend` == `scraper`) = `8CD1E74C4F273CFFB08B9DC6070BAB561AE738CE7D4A8482F0010DD383C3CD17`; `compileall` (`backend`/`scraper`) + `py_compile /opt/mai_common/*.py` → `RC=0`.
* Тесты: `test_w2_01_schema_and_multifile` — **OK (live, `RC=0`, дельта LLM = `0`)** и **OK (CI no-DB, `RC=0`)**; регрессия `backend` **16/16 PASS** (`test_ugc_pipeline` прошёл при повторе `13/13` после фонового Vision-reject в 1-м прогоне); `scraper pytest tests -q` (вкл. живой `test_schema_parity.py` и `test_no_ml_imports.py`) — **647 passed, 1 skipped in 15.69s** (`RC=0`).
* Стенд: **9/9 `Up`**, `db`/`redis`/`minio`/`backend` `(healthy)`, `/health/ready` **200**, `/scraper/health` **200** (`last_error: null`); **0** `Traceback`/`ERROR`/`CRITICAL` в логах с `2026-12-20T22:18:04Z`; `w201_left=0`, `ugc_smoke_left=0`, `outbox_events`: `done=31` (`0` активных/dead).

## 2026-12-21 — Пакет W1-05 (финал Волны 1): атомарные Redis Lua Rate Limiting и LLM-бюджет, общий circuit-breaker, Redis `maxmemory`, HMAC `anon_token`, разделение `BOT_INGEST_TOKEN`, least-privilege прод, атомарный `votes.py` и доработка `backup.sh`/`restore.sh` (`P1-02`, `P1-26`, `P1-36`, `P2-10`, `P2-11`, `P2-17`, `P2-19`, `P3-04`; вехи `B-3.1`, `B-3.2`)

Миграций Alembic **нет** (head остаётся `f3a8c1d7e2b9`); образы не пересобирались (`--no-build`); `frontend/src/*` не трогался; `docker compose down`/`-v` не выполнялся; named volumes (`pgdata`, `miniodata`, `mai_svalka_hf_cache`, `tg_staging`) не удалялись; `.env`, `.env.prod` и `*.session*` не читались и не редактировались; коммитов нет. Применено: `docker compose up -d --no-build redis backend worker worker-bulk bot scraper`.

### Изменения
* **Атомарный Rate Limiting и Redis `maxmemory` (`P1-36`, `P3-04`, веха `B-3.1`)**:
  * `backend/app/services/rate_limit.py`: `RateLimiter` и `MinuteRateLimiter` переведены на атомарный `_RATE_LIMIT_LUA` (1 RTT, при отказе счётчики не увеличиваются, `retry_after` по `TTL`); добавлен `vote_rate_limiter`; in-memory fallback ограничен `OrderedDict` + LRU/TTL-вытеснением (`max_entries=10_000`); в `client_ip()` исправлен случай всех trusted-адресов в XFF (`return peer`, псевдо-IP бота `198.18.*` сохраняется).
  * `backend/app/services/ugc_limits.py`: `SlidingWindowLimiter` переведён на атомарный `_SLIDING_WINDOW_LUA` (ZSET), `OrderedDict` + `max_entries=10_000`.
  * `backend/app/services/throttle.py`: `ChatThrottle` ограничен `OrderedDict` + `max_entries=10_000`.
  * `docker-compose.yml` и `docker-compose.prod.yml`: для `redis` добавлены `--maxmemory 192mb --maxmemory-policy volatile-lru` (в prod сохранены `--requirepass` и `--appendonly yes`).
* **Атомарный бюджет LLM, `fcntl.flock`, общий Redis circuit-breaker и учёт `/search/ai` (`P1-02`, `P2-10`, веха `B-3.2`)**:
  * `shared/mai_common/llm_budget_core.py`: добавлены `LIVE_METRICS`, `ALL_METRICS`, `FLOAT_METRICS`, общие Lua-скрипты `RESERVE_CALL_LUA` (возвращает `tostring(cur_yuan)`) и `INCR_METRICS_LUA`, `format_reserve_block_reason`, `budget_file_lock` (`threading.Lock` + `fcntl.flock`), атомарные `os.replace`-записи (`reserve_call_in_file`, `incr_metrics_in_file`, `reset_budget_file`).
  * `backend/app/llm_budget.py`: переведён на `RESERVE_CALL_LUA` / `INCR_METRICS_LUA`, добавлены `record_live_usage()` (`live_*`), `ALL_METRICS` в `snapshot`/`reset_state_for_tests`, `WARNING` при fallback на файл.
  * `scraper/scraper/ai/budget.py`: переведён на RESP2 `EVAL` (`RESERVE_CALL_LUA` / `INCR_METRICS_LUA`, без `import redis`), `MGET` в `snapshot`, `WARNING` при fallback на `flock` JSON.
  * `backend/app/llm_client.py`: общий Redis circuit-breaker (`llm_cb:{name}:until` с TTL + локальный fallback, сброс в `reset_runtime_state`), подключение в `deepseek_vision_sync()` (проверка до `reserve_call`, взведение/сброс по результату), учёт живых вызовов `background=False` через `record_live_usage()` без блокировки фоновым стоп-краном.
* **HMAC `anon_token`/`owner_key_tg`, разделение `BOT_INGEST_TOKEN`, least-privilege `docker-compose.prod.yml` (`P1-26`, `P3-04`)**:
  * Создан `backend/app/services/tg_identity.py` (чистый stdlib, без импорта `app.config` на уровне модуля и без `aiogram`/`torch`).
  * `backend/app/config.py`: добавлены `anon_token_hmac_secret`, `allow_bot_token_fallback=False`, `vote_rate_per_token_hour=30`, `vote_rate_per_ip_hour=60`, `vote_rate_per_day=300`.
  * `backend/app/deps.py`: `require_bot_token` использует `tg_identity.resolve_bot_ingest_token()` (при `allow_bot_token_fallback=False`: `503` если пустой или равен `SCRAPER_INGEST_TOKEN`, `403` на неверный токен).
  * `backend/app/auth.py`: `pg_insert(AnonymousUser).values(token_hash=h, reputation=0, is_banned=False).on_conflict_do_nothing()`, проверка `is_banned` до миграции, прозрачная миграция `anon_profiles`/`anon_favorites` со старого sha256 на HMAC строго при валидном `X-Bot-Token` + `X-TG-User-Id` (иначе `X-TG-User-Id` игнорируется), `db.get(AnonymousUser, h)` после `commit()`.
  * `backend/app/services/upload_prefs.py`, `backend/app/routers/autocomplete.py`, `backend/app/routers/ugc.py`: HMAC `owner_key_tg` и прозрачная миграция `get_prefs_tg`/`save_prefs_tg`/`delete_prefs_tg`.
  * `backend/app/bot.py`, `backend/app/bot_routers/common.py`, `backend/app/bot_routers/library.py`: убран импорт `app.config.settings` из `bot.py`/`common.py`, HMAC `anon_token`, `X-Bot-Token` + `X-Forwarded-For` (`user_pseudo_ip`) в `_ugc_headers`, `GET /search` и `GET /materials/download/...`, опциональный `TG_ADMIN_USER_IDS` и общий `_is_admin` (включая `ugc_moderation_callback`).
  * `docker-compose.yml`: `ALLOW_BOT_TOKEN_FALLBACK=${ALLOW_BOT_TOKEN_FALLBACK:-true}` только в `backend` и `bot`.
  * `docker-compose.prod.yml`: удалён `env_file: .env.prod` у всех 5 app-сервисов (`backend`, `worker`, `worker-bulk`, `bot`, `scraper`), проброшены строго минимальные `environment:` (`bot` без DB/Redis/MinIO/DeepSeek/Scraper секретов и без `depends_on: db`; `scraper` получил `MINIO_*` и `depends_on: minio`), `backend` использует `${FORWARDED_ALLOW_IPS:-127.0.0.1,10.0.0.0/8,172.16.0.0/12,192.168.0.0/16}`.
  * `backend/Dockerfile` (`prod`), `scripts/init_prod_env.py`, `.env.example`, `.env.prod.example`: настраиваемый `FORWARDED_ALLOW_IPS` (без `'*'`), автогенерация `ANON_TOKEN_HMAC_SECRET`, документирование новых переменных.
* **Атомарный `votes.py` и добивка `P2-17` (`P2-11`, `P2-17`)**:
  * `backend/app/schemas.py` и `backend/app/routers/votes.py`: `VoteIn.value: Literal[-1, 0, 1]`, `vote_rate_limiter` до `get_or_issue_user`, `SELECT ... FOR UPDATE`, `pg_insert(Vote)...on_conflict_do_update` / `DELETE`, прямой SQL `UPDATE materials SET score = COALESCE(SUM(value), 0) RETURNING score` (не меняет `updated_at`).
  * `scraper/scraper/settings.py` и `scraper/scraper/crawler.py`: добавлен `SCRAPER_ALLOW_INSECURE_TLS=False`; `config_json.verify_ssl=false` игнорируется с `WARNING`, пока флаг выключен.
* **Доработка `scripts/backup.sh` и `scripts/restore.sh` (`P2-19`)**:
  * Убран ×3 пик `/tmp` в контейнере `minio`: потоковый `mc mirror` через одноразовый `docker run --rm --network container:<minio>` с bind-mount.
  * Добавлен опциональный бэкап stateful-томов/каталогов (`BACKUP_INCLUDE_STATE=1`, `--skip-state`: `scraper_state`, `scraper_seed`, `app_state`, `tg_staging`, `caddy_data`) через `redis:7-alpine`.
  * `BACKUP_INCLUDE_ENV=1` / `--include-env` строго запрещён без шифрования (`age`/`openssl`); `restore.sh` проверяет точное совпадение `state/` с `SHA256SUMS`, поддерживает `--skip-state` и не перезаписывает `.env.prod` автоматически.
* **Тесты и CI**:
  * Созданы `backend/tests/test_w1_05_limits_tokens_and_prod.py` (5 проверок, CI-совместимый без БД/Redis/`torch`) и `scraper/tests/test_w1_05_tls_and_budget.py`.
  * `.github/workflows/ci.yml`: добавлены `ANON_TOKEN_HMAC_SECRET` и запуск `python -m tests.test_w1_05_limits_tokens_and_prod`.

### Верификация
* Redis: `CONFIG GET maxmemory` → `201326592` (`192mb`), `CONFIG GET maxmemory-policy` → `volatile-lru`.
* Least-privilege `docker-compose.prod.yml` (`docker compose --env-file <tmp> -f docker-compose.prod.yml config --no-env-resolution -q`, `RC=0`): `env_file:` отсутствует у 5 app-сервисов; ключи `backend=82`, `bot=21`, `worker=41`, `worker-bulk=41`, `scraper=60`, `0` утечек секретов; `.env.prod` в корне отсутствует.
* Кодировка и паритет: UTF-8 без BOM и `CR=0` (`ENCODING_BAD=0`); SHA-256 `censorship.py` (`backend` == `scraper`) = `8CD1E74C4F273CFFB08B9DC6070BAB561AE738CE7D4A8482F0010DD383C3CD17`.
* `compileall` (`backend`, `scraper`) + `py_compile /opt/mai_common/*.py` + `bash -n scripts/{backup,restore}.sh` → `RC=0`; синтетический прогон `backup.sh`/`restore.sh` в `/tmp` → `VERIFY_OK_RC=0`, `INJECTED_STATE_BLOCKED=OK`, `UNENCRYPTED_ENV_BLOCKED=OK`, `BUCKET_INJECTION_BLOCKED=OK`.
* Backend-регрессии: **20/20 сьютов PASS** (включая `test_w1_05_limits_tokens_and_prod` live 5/5 и CI no-DB/no-Redis 5/5); `scraper pytest tests -q` → **647 passed, 1 skipped in 13.58s** (`RC=0`).
* Стенд: **9/9 `Up`**, `db`/`redis`/`minio`/`backend` `(healthy)`, `/health/ready` **200**, `/scraper/health` **200** (`last_error: null`); свежие логи (`--since 2026-12-20T21:46:00Z`) — **0** `Traceback`/`ERROR`/`CRITICAL`; одиночный прогон `test_w1_05_limits_tokens_and_prod` дал **0** дельту по всем ключам `llm_budget:2026-12-21:*` и **0** упоминаний DeepSeek в логах `backend`.

## 2026-12-20 — Пакет W1-04: Transactional Outbox (`outbox_events`), надёжный Celery (лок / ретраи / bulk-INSERT) и атомарная граница БД ↔ MinIO (`P1-04`, `P1-06`, `P2-07`; вехи `B-2.1`, `B-2.2`, часть `B-2.3`)

Применена ровно одна линейная аддитивная миграция Alembic **`f3a8c1d7e2b9_outbox_events.py`** (от `e9a4b6c2f1d3`); образы не пересобирались (`--no-build`); 10-й сервис не добавлялся; `frontend/src/*` не трогался; `docker compose down`/`-v` не выполнялся; named volumes (`pgdata`, `miniodata`, `mai_svalka_hf_cache`, `tg_staging`) не удалялись; `.env`, `.env.prod` и `*.session*` не читались и не редактировались; коммитов нет. Применено: `docker compose restart backend worker worker-bulk bot scraper` (`RESTART_TS=2026-12-20T20:59:27Z`).

### Изменения
* **Схема `outbox_events` и устранение дрейфа ORM (`B-2.1`, `P2-07`)**:
  * Создана миграция `backend/alembic/versions/f3a8c1d7e2b9_outbox_events.py` (таблица `outbox_events`: 12 колонок, 3 `CHECK`-ограничения `ck_outbox_events_type`/`_status`/`_attempts`, частичный индекс очереди `ix_outbox_events_active_due` и частичный уникальный индекс дедупликации `uq_outbox_events_active_dedup` строго по `status IN ('pending', 'claimed') AND dedup_key IS NOT NULL`).
  * В `backend/app/models.py` добавлена модель `OutboxEvent` и отражён уже существующий функциональный индекс `uq_document_chunks_material_content_md5` на `DocumentChunk.__table_args__`.
  * В `scraper/scraper/models.py` добавлена Core-таблица `outbox_events` (паритет с `scraper/tests/test_schema_parity.py`).
* **Сервис Outbox и трёхфазный Relay-диспетчер (`B-2.1`)**:
  * `backend/app/storage.py`: добавлен строгий `remove_strict(key)` (`NoSuchKey`/`NoSuchBucket`/`ResourceNotFound` → идемпотентный успех; реальные ошибки S3/сети пробрасываются наверх для backoff/retry); `remove(key)` остался безопасным.
  * `backend/app/config.py`, `.env.example`, `.env.prod.example`: добавлены `OUTBOX_RELAY_ENABLED`, `OUTBOX_POLL_INTERVAL_SECONDS`, `OUTBOX_BATCH_SIZE`, `OUTBOX_MAX_ATTEMPTS`, `OUTBOX_CLAIM_TIMEOUT_SECONDS`, `OUTBOX_DONE_RETENTION_DAYS`.
  * Создан `backend/app/services/outbox.py` (`stage_index_material`/`_sync`, `stage_delete_minio_object`/`_sync`, детерминированные `dedup_key <= 160` символов через sha256 на длинных ключах, `stage_orphan_deletions_best_effort`).
  * Создан `backend/app/worker_relay.py` (трёхфазный `FOR UPDATE SKIP LOCKED` → fail-fast Celery `connection_for_write(connect_timeout=1.5)` / `storage.remove_strict` вне транзакции БД → `done` / `pending` с экспоненциальным backoff `min(300, 2**attempts)` / `dead` DLQ; `cleanup_done_outbox`, `notify_outbox`, `drain_outbox_*_best_effort`, CLI `python -m app.worker_relay [--once]`).
  * `backend/app/main.py`: фоновый `outbox_relay_loop()` подключён в `lifespan` с корректной отменой и `close_outbox_producer()` до закрытия пулов.
* **Перевод всех точек записи и удалений на Outbox (`B-2.2`, `P1-04`, `P2-07`)**:
  * `backend/app/services/materials_service.py` и `ugc_pipeline.py`: `Material` + `MaterialFile` + `MaterialPhash` + `OutboxEvent` пишутся в **одной** транзакции (убрана вторая транзакция `ugc_dedup.save_phash`); сбой `storage.upload()` при `saved==0` и 0 дублей возвращает HTTP `503` вместо `material_id=0`; при откате `commit()` выполняется компенсирующее `stage_orphan_deletions_best_effort(saved_keys)` (удалён `saved_keys.remove(key)` на дублях-гонках, чтобы при позднем откате сирота всё равно компенсировалась).
  * `backend/app/routers/materials.py` (`reprocess_material`) и `backend/app/routers/ingest.py` (`reprocess_internal_material`): статус `processing` и `stage_index_material(..., queue='bulk')` фиксируются в одной транзакции без прямого `enqueue_process_document` и ложного `failed / 503` при недоступном Redis.
  * `backend/app/routers/moderation.py` (`reject_material`), `backend/app/services/reports_service.py` (`delete_material_files`), `backend/app/routers/reports.py` (`patch_report`, `create_report`), `backend/app/worker.py` (`_reject_ugc_material`, `_reject_non_educational`): удаление объектов MinIO фиксируется в `outbox_events` в той же транзакции с последующим best-effort drain.
  * `backend/app/seeds/sanitize_anonymous_materials.py`: `reindex` переведён с `celery.send_task` на атомарный `UPDATE status='processing'` + `stage_index_material(..., queue='bulk')` + drain.
* **Надёжный Celery: лок, авто-ретраи и батчевый INSERT (`P1-06`, `P2-07`, часть `B-2.3`)**:
  * `backend/app/worker.py`: распределённый Redis-лок `lock:index_material:{id}` (TTL `VISIBILITY_TIMEOUT`, Lua-освобождение по токену, fallback на PG lock при сбое Redis) + транзакционный `pg_advisory_xact_lock(:material_id)` в `_index_text`; классификатор `_is_transient_worker_error` и bound-ретраи (`bind=True`, `max_retries=3`, countdown `15/30/60s`) для `process_document` и `process_pdf_file`; батчевый `conn.execute(stmt, rows_params)` (`executemany`) в обоих циклах вставки `document_chunks` (эмбеддинги по 16 и хвост без эмбеддингов по 200).
* **Тесты, CI и нормализация LF**:
  * Создан `backend/tests/test_w1_04_outbox_and_worker.py` (5 проверок, CI-совместимый без `torch`/`celery`/БД), подключён в `.github/workflows/ci.yml`.
  * Обновлены `backend/tests/test_queue_reliability.py` (6 проверок под Outbox + 503), `test_media_vision_gate.py`, `test_censorship.py`, `test_phase10_fixes.py`.
  * Исправлен relative import в `worker_relay.py` (`from ..db` → `from .db`); удалён неиспользуемый `import asyncio` из `routers/reports.py`; нормализованы в LF 3 старых CRLF-файла (`models.py`, `sanitize_anonymous_materials.py`, `test_phase10_fixes.py`).

### Верификация
* Миграция: `alembic current` == `alembic heads` == `f3a8c1d7e2b9` (1 head); обратимость `downgrade -1` (`e9a4b6c2f1d3`) → `upgrade head` (`f3a8c1d7e2b9`) пройдена; `\d outbox_events` подтвердил все 12 колонок, 3 `CHECK` и оба частичных индекса.
* `compileall` (`backend`, `scraper`) + `py_compile /opt/mai_common/*.py` → `rc=0`; SHA-256 `censorship.py` (`backend` == `scraper`) = `8CD1E74C4F273CFFB08B9DC6070BAB561AE738CE7D4A8482F0010DD383C3CD17`.
* `test_w1_04_outbox_and_worker`: live **OK (5/5), RC=0** и CI no-DB **OK (5/5, `SKIP live_outbox_e2e_failures_dlq_and_dedup`), RC=0**; `python -m app.worker_relay --once` → `{'claimed': 0, 'done': 0, 'retried': 0, 'dead': 0}` (`RC=0`).
* Все регрессионные сьюты `backend` (21/21): `test_queue_reliability` (6/6), `test_w1_03_cache_and_quarantine` (7/7), `test_w1_02_pools_ml_and_injection` (8/8), `test_w1_01a_mai_common` (5/5), `test_w1_01b_cleanup_and_privacy` (5/5), `test_w0_04_async_and_sessions` (5/5), `test_w0_03_infra_and_limits` (5/5), `test_w0_01_pii_and_moderation` (18/18), `test_ugc_pipeline` (13/13), `test_ugc_api_smoke` (11/11), `test_moderation_isolation` (21/21), `test_media_vision_gate` (16/16), `test_censorship` (14/14), `test_phase10_fixes` (9/9), `test_worker_llm` (6/6), `test_reports` (27/27), `test_packf_autopilot` (8/8), `test_packf2_bot_parity` (42/42), `test_packe_bot_live` (28/28), `test_api_smoke` (OK) — все `RC=0`.
* `scraper pytest tests -q` (включая `tests/test_schema_parity.py` против живой БД) → **644 passed, 1 skipped in 13.22s** (`rc=0`).
* Стенд: **9/9 `Up`**, `db`/`redis`/`minio`/`backend` `(healthy)`, `/health/ready` **200**, `/scraper/health` **200** (`last_error: null`); `outbox_events`: `done=8` (`0` `pending`/`claimed`/`dead`), `test_materials_left=0`; свежих `Traceback`/`ERROR`/`CRITICAL` в логах **0**; новые тесты вызвали **0** запросов к DeepSeek.

## 2026-12-20 — Пакет W1-03: кэш `/search/ai` v6 (отвязка от `views`/`downloads`, 0 SQL на cache-hit, singleflight) и карантин дедупа/профиля/поисковых ручек (`P2-16`, `P3-05`, базовая веха `B-4.4`)

Миграций Alembic **нет**; образы не пересобирались (`--no-build`); `frontend/src/*` не трогался; `docker compose down`/`-v` не выполнялся; named volumes (`pgdata`, `miniodata`, `mai_svalka_hf_cache`, `tg_staging`) не удалялись; `.env`, `.env.prod` и `*.session*` не читались и не редактировались; коммитов нет. Применено: `docker compose restart backend worker worker-bulk bot scraper` (`RESTART_TS=2026-12-20T20:39:35Z`).

### Изменения
* **Кэш `/search/ai` v6, отвязка от `views`/`downloads` и singleflight (`B-4.4`, `P2-16`)**:
  * Создан `backend/app/services/ai_cache.py`: `normalize_query_for_cache` (`NFKC`, `lower`, `ё→е`, схлопывание пробелов, снятие краевой пунктуации с сохранением `C++`/`C#`/`.NET`/`М8О-201`/`w0_04_query_*`), `build_ai_cache_key` (`ai_answer:v6:*`), `get_content_versions` (1 Redis `MGET` по `ai_cache:v6:epoch` и `ai_cache:v6:db_versions`, TTL `120` с), `bump_ai_cache_epoch`/`bump_ai_cache_epoch_sync`, `token_hash_for_cookie`, `get_cached_student_profile` (`ai_cache:v6:prof:{token_hash[:24]}`, TTL `300` с; без cookie — `:p0`, 0 БД/Redis), `invalidate_student_profile_cache`, loop-aware `run_singleflight` (`asyncio.create_task` + `asyncio.shield` + межпроцессный замок `ai_cache:v6:lock:*` `NX EX 65` с Lua-освобождением).
  * `backend/app/routers/materials.py`: инкременты `views`/`downloads` переведены на сырой SQL без триггера `onupdate=func.now()` на `materials.updated_at`.
  * `backend/app/routers/search.py`: `materials_version` фильтрует `WHERE status='ready' AND moderation_status='approved'`; чтение `ai_answer:v6:*` выполняется до `_open_search_db`, `detect_teachers`, `load_dossiers`, `get_articles_for` и ML (на cache-hit — **0 SQL**); на cache-miss расчёт обёрнут в `run_singleflight` с сохранением двух коротких сессий `W0-04`.
  * Подключена инвалидация `bump_ai_cache_epoch` / `_sync` в `materials_service.py`, `routers/materials.py`, `routers/moderation.py`, `routers/ingest.py`, `routers/reports.py`, `routers/teachers.py`, `worker.py`; `invalidate_student_profile_cache` — в `PUT/DELETE /me/profile` (`routers/profile.py`).
* **Изоляция карантина в дедупликации и жалобах (`P2-16`)**:
  * `backend/app/services/ugc_dedup.py`: `find_phash_duplicate` требует `m.moderation_status = 'approved'`.
  * `backend/app/services/materials_service.py` и `ugc_pipeline.py`: `find_duplicate_file(..., approved_only=False)` и `find_duplicate_file_with_status`; совпадение по `file_hash` с `approved` → `200 status="duplicate"` + `/m/{id}`, с `pending`/скрытым → `409 duplicate_pending` без утечки `material_id`, пустой записи `Material` и сироты в MinIO; в `tg_upload_flow.py` добавлен префикс `409: "⏳ "`.
  * Подтверждена фильтрация `moderation_status='approved'` во всех 3 ветках `reports_service._triage_duplicate`.
* **Цензура поисковых ручек, `POST /reports` и бот FSM (`P2-16`)**:
  * `backend/app/services/search_guard.py`: добавлена `guard_search_query(q)` и подключена (возврат `200 OK` с пустым ответом, **0 SQL**) в `GET /search`, `GET /materials`, `GET /autocomplete` (`{"items": []}`), `GET /teachers`, `GET /directory/teachers`.
  * `backend/app/services/reports_service.py` и `routers/reports.py`: `validate_report_description` (`422` до БД/MinIO на мат/`ACTION_REJECT`/`ACTION_PENDING`/спам-ссылки/недоверенные внешние домены/`detect_jailbreak`), `sanitize_page_url` (управление, опасные схемы `javascript:`/`data:`/`vbscript:`/`file:`, спам-ссылки, `censor_mask(mask_contacts(...))`), `sanitize_description` (`censor_mask(sanitize_student_pii(...))`), `sanitize_client_meta`.
  * `scraper/scraper/maintenance.py`: текст жалобы в `run_reports` изолируется в `<untrusted_report>...</untrusted_report>` с вырезкой одноимённых тегов и предупреждением в `_REPORT_SYSTEM`.
  * `backend/app/bot_routers/{library,teachers,tree,cabinet}.py`: `guard_bot_query` подключён в 4 текстовых FSM-хендлерах поиска до HTTP-запроса к `backend`.
* **Фильтрация `approved` в профиле, OG и `reviews_count` (`P3-05`)**:
  * `backend/app/routers/profile.py`: `_FAVORITES_SQL` проверяет `EXISTS` (для `material` — `moderation_status='approved'`).
  * `backend/app/routers/teachers.py` (`create_teacher_review`, `get_teacher`), `backend/app/routers/og.py` (`og_teacher`) и `scraper/scraper/repository.py` (`global_counters`, `count_teachers_needing_profile`, `dossier_candidates`) считают количество и рейтинг отзывов строго по `moderation_status='approved'`.
* **Попутные фиксы по результатам верификации**:
  * `backend/app/llm_client.py` и `backend/app/rag_prompts.py`: проброшен опциональный `reasoning_effort` (с каскадным fallback по `TypeError` в `_call_chat`) и выставлен `reasoning_effort="none"` в `extract_search_keywords` (`KEYWORDS_MAX_TOKENS=64`) — устранены пустые ответы DeepSeek и ложное срабатывание 30-секундного circuit-breaker в `test_packe_redteam`.
  * `backend/tests/test_packf2_bot_parity.py`: в `_test_user_rl_targets` добавлена очистка двойного хэша `sha256(tok64)[:16]` (для `rl:forum:tok:*` / `rl:review:tok:*`, где роутеры передают `user.token_hash`), устранившая остаточный `429` на повторных запусках.
* **Тесты и CI**:
  * Создан `backend/tests/test_w1_03_cache_and_quarantine.py` (7 проверок, CI-совместимый без `torch`/БД, live-проверки реальных `GET /materials/{id}`, `_increment_downloads`, выживаемости кэша `/search/ai`, `bump_ai_cache_epoch()`, `PUT /me/profile`, `GET /og/teachers/{id}`, `POST /teachers/{id}/reviews`), подключён в `.github/workflows/ci.yml`.
  * Обновлены `test_structure_profile.py` (`v5→v6`), `test_ugc_pipeline.py`, `test_ugc_api_smoke.py` (`409` для `pending` + `200 duplicate` для `approved`), `scraper/tests/test_autonomous_maintenance.py`.

### Верификация
* Live-аудит БД (read-only): `2 160` `teachers.full_name` → **0 FP**, `1 662` `subjects.canonical_name` → **0 FP**, расхождений `teachers.reviews_count` vs `approved` `teacher_reviews` → **0** (SQL-апдейт не потребовался).
* `B-4.4`: на cache-hit **`0 SQL`** и **0** вызовов ML; singleflight **`10 → 1`** вызов LLM; `views += 1` (`GET /materials/{id}`) и `downloads += 1` (`_increment_downloads`) не меняют `updated_at` и сохраняют кэш `/search/ai`; `bump_ai_cache_epoch()` инвалидирует мгновенно.
* `test_w1_03_cache_and_quarantine`: live **OK (7/7), RC=0** и CI no-DB **OK (7/7, `SKIP live_db_checks`), RC=0**; дельта `llm_budget:2026-12-20:*` строго **0**.
* Все 20 регрессионных тестов `backend` (+ `test_llm_fallback` 22/22 и `test_deepseek_policy` 10/10) → **`RC=0`** (в т.ч. `test_packf2_bot_parity` **42/42**, `test_packe_redteam` **9/9**, `test_w1_02_pools_ml_and_injection` **8/8**, `test_w0_04_async_and_sessions` **5/5**); `scraper pytest tests -q` → **644 passed, 1 skipped in 13.37s** (`rc=0`).
* Стенд: **9/9 `Up`**, `db`/`redis`/`minio`/`backend` `(healthy)`, `/health/ready` **200**, `/scraper/health` **200** (`last_error: null`), `compileall` + `py_compile /opt/mai_common` → `rc=0`, SHA-256 паритет `censorship.py` = `8CD1E74C…3CD17`, `DB_LEFTOVERS: materials=0, teachers=0, threads=0, reviews_count_mismatch=0`, `RL_REVIEW_TOK_DBL: []`.

## 2026-12-20 — Пакет W1-02: единые пулы PG/Redis/MinIO/HTTP, `FastAPI lifespan`, ленивые ML-модули и защита от prompt injection (`P1-05`, `P1-09`, `P1-22`, `P2-05`, `P2-06`, `P3-02`, вехи `B-0.5`, `B-0.6`, `B-1.1`, `B-1.2`)

Миграций Alembic **нет**; образы не пересобирались (`--no-build`); `frontend/src/*` не трогался; `docker compose down`/`-v` не выполнялся; named volumes (`pgdata`, `miniodata`, `mai_svalka_hf_cache`, `tg_staging`) не удалялись; `.env`, `.env.prod` и `*.session*` не читались и не редактировались; коммитов нет. Применено: `docker compose restart backend worker worker-bulk bot scraper` (`RESTART_TS=2026-12-20T20:10:05Z`).

### Изменения
* **Единые пулы Redis, HTTP, MinIO, PG и `FastAPI lifespan` (`P1-05`, `P2-05`, `P2-06`, вехи `B-1.1`, `B-1.2`)**:
  * Создан `backend/app/redis_client.py` (единственная точка `from_url(` во всём `backend/app/`, таймауты `1.5s/2.0s`, `health_check_interval=30`, loop-aware `get_async_redis`/`AsyncRedisProxy`/`close_async_redis`, sync `get_sync_redis`/`close_sync_redis`). Переведены `main.py`, `routers/materials.py`, `routers/search.py`, `services/rate_limit.py`, `services/ugc_limits.py`, `services/source_commands.py` (с `logger.warning` при сбое), `llm_budget.py` (`mget` + `pipeline(transaction=True)` за 1 RTT без `ping()`/`close()`), `seeds/quarantine_w0_01_pii.py`.
  * Создан `backend/app/http_clients.py` (loop-aware пул `httpx.AsyncClient`/`Client` с keep-alive и `use_*_http_client`, сохраняющими совместимость с моками в тестах). Переведены `llm_client.py` (плюс опциональный `max_tokens`), `routers/scraper_admin.py`, `services/discovery_autopilot.py` (сохранены `follow_redirects=False`, `tls_ca.verify_value(None)`, `install_ssrf_pinning`), `bot.py` (таймаут `bot_common.DEFAULT_TIMEOUT` и проверка `resp.status_code != 200` до `resp.json()` на `/search`, `close_async_http_clients()` в `on_shutdown`), `bot_routers/common.py`, `bot_routers/library.py`.
  * `backend/app/storage.py`: `threading.Lock()` (double-checked locking), `settings.minio_secure` (`MINIO_SECURE`), `urllib3.PoolManager(maxsize=32, Timeout(3.0, 30.0), Retry(2, backoff=0.2, status_forcelist=(502,503,504)))`, `close()`, логирование в `remove()` (`debug` для `NoSuchKey`, `warning` для реальных ошибок).
  * Пулы PG и `statement_timeout`: `backend/app/config.py` + `db.py` (`pool_size=10, max_overflow=10, pool_timeout=10, pool_recycle=1800, statement_timeout=15000ms`), `backend/app/worker.py` (`pool_size=2, max_overflow=2, pool_recycle=1800, statement_timeout=30000`), `scraper/scraper/db.py` (`pool_size=3, max_overflow=2, pool_recycle=1800, statement_timeout=30000`); новые env задокументированы в `.env.example` и `.env.prod.example`.
  * `backend/app/main.py`: `lifespan` (`tls_ca.configure_ca_env()` на старте; закрытие HTTP/Redis/MinIO/ML executor/PG на остановке), заголовок обновлён на `"MAI Student Dump API"`.
* **Ленивые ML-модули и выгрузка `CrossEncoder` из воркеров (`P1-09`, веха `B-0.6`)**:
  * Созданы `backend/app/ml_embed.py` (ленивый `deepvk/USER-bge-m3`, ~568M, dim `1024`, выделенный `ThreadPoolExecutor(max_workers=2)` `ml-infer`), `backend/app/ml_rerank.py` (ленивый `DiTy/cross-encoder-russian-msmarco`, `max_length=512`), `backend/app/rag_prompts.py` (0 ML-импортов).
  * `backend/app/ai_service.py` переведён в ленивый обратно совместимый фасад (0 импортов `torch`/`sentence_transformers`, PEP 562 `__getattr__` для `embed_model`/`reranker_model`).
  * `backend/app/worker.py` импортирует только `ml_embed.get_embeddings` и `rag_prompts.extract_metadata_sync` (без `ml_rerank`/`CrossEncoder`).
  * `backend/app/routers/search.py` использует `ai_service.*` и `ml_embed.run_ml_inference` без eager-доступа к `reranker_model`.
* **Защита от Indirect Prompt Injection (`P1-22`)**:
  * `backend/app/services/vision.py`: запрет выполнения инструкций с изображения в `VISION_SYSTEM`; fail-closed `parse_vision_json` (при отсутствии или не-`bool` `is_educational` возвращает `{}` вместо `True`, сохранены проверки `is_prohibited` и `texts_say_not_educational`).
  * `backend/app/services/ugc_audit.py`: изоляция пользовательских данных в `<untrusted_ugc>...</untrusted_ugc>` с вырезкой одноимённых тегов, анти-инъекционное правило в `_AUDIT_SYSTEM`, fail-closed `raw_educational is True`.
  * `backend/app/rag_prompts.py`: `ASK_LLM_SYSTEM_PROMPT` полностью статический; `extra_instructions` и `student_context` перенесены из `system` в `user`-сообщение внутри XML-тегов `<teacher_dossier_context>`/`<student_profile>`/`<library_context>`/`<student_question>` с вырезкой встроенных тегов; `extract_search_keywords` (`max_tokens=64`) и `extract_metadata_*` изолированы в `<untrusted_query>`/`<untrusted_document>`.
* **Гигиена ядра, N+1 в `discovery_autopilot` и техдолг (`P2-05`, `P3-02`, веха `B-0.5`)**:
  * Удалены все рантайм-вызовы `print(` вне `backend/app/seeds/` (`search.py`, `materials.py`, `ingest.py`, `materials_service.py`, `rag_prompts.py`, `ml_embed.py`, `ml_rerank.py`); в `routers/materials.py` добавлены логирование и `from exc`.
  * `backend/app/services/discovery_autopilot.py`: предзагрузка `web_sources` (`_WebSourceIndex`) и батчевая агрегация `crawl_runs`/`scraped_items_queue` (в т.ч. для GitHub-репозиториев одним SQL вместо N сканов) в `post_check_auto_sources`.
  * `backend/app/config.py`: удалён дефолт `"dev-ingest-token"` (`scraper_ingest_token: str = ""`), исправлены комментарии `admin_api_token` и `bot_ingest_token`.
  * `backend/app/deps.py`: исправлен комментарий про раздельные образы `bot` и `scraper`.
  * Актуализированы docstring'и архитектурных границ в `services/chunk_filters.py` и `services/moderation_view.py`.
  * 9 ранее CRLF-файлов нормализованы в чистый UTF-8 без BOM и LF (`CR=0`).
* **Тесты и CI**:
  * Создан `backend/tests/test_w1_02_pools_ml_and_injection.py` (8 проверок, совместим с CI без `torch` и БД) и подключён в `.github/workflows/ci.yml` (добавлены `httpx`, `python-multipart`, `Pillow`).
  * Обновлены `backend/tests/test_deepseek_policy.py` (fail-closed `parse_vision_json`), `backend/tests/test_hardening_b1.py` (`rag_prompts.py`), `backend/tests/test_structure_profile.py` (`rag_prompts.py`).

### Верификация
* RAM контейнеров (до → после рестарта): `backend` `508.4 → 112.8 MiB` (`173.3 MiB` после тестов), `worker` `487.4 → 99.12 MiB` (`126.4 MiB` после тестов), `worker-bulk` `487.3 → 224.2 MiB` (`539.5 MiB` после ленивой загрузки `USER-bge-m3` и OCR материала 918). В логах обоих воркеров **0** упоминаний `DiTy/cross-encoder-russian-msmarco`.
* `test_w1_02_pools_ml_and_injection`: живая БД **OK (8/8)** (`pg_sleep(20)` прерван `statement_timeout` за **`15.00s`**, `SELECT 1` → `1`, `checkedout() == 0`), CI no-DB **OK (8/8, `SKIP live_pg_statement_timeout`)**.
* Все 22 регрессионных теста `backend` → `RC=0` (вкл. `test_w0_04_async_and_sessions` 5/5, `test_w0_02a_censorship_gates` 8/8, `test_packf2_bot_parity` 42/42, `test_packe_bot_live` 28/28, `test_bot_routing` 25/25, `test_api_smoke` OK); `scraper pytest tests -q` → **643 passed, 1 skipped in 13.08s** (`rc=0`).
* `/health/ready` **200**, `/openapi.json` **200** (`title="MAI Student Dump API"`), `/scraper/health` **200** (`last_error: None`), `compileall` + `py_compile /opt/mai_common` → `rc=0`, SHA-256 паритет `censorship.py` = `8CD1E74C…3CD17`.

## 2026-12-20 — Пакет W1-01b: удаление мёртвого кода GigaChat (`P3-01`, веха `B-1.4`), санитизация публичных API/OG/`error_message` (`P2-15`), гигиена зависимостей (`P2-04`) и детерминированный ремонт заголовков в БД (`P1-24`); **пакет W1-01 полностью закрыт**

Финальная часть пакета **`W1-01`** (`W1-01a` + `W1-01b`: `P0-10`, `P1-01`, `P1-24`, `P2-01`, `P2-04`, `P2-14`, `P2-15`, `P3-01`, `P3-12`, вехи `B-1.3` и `B-1.4`). Миграций Alembic **нет**; образы не пересобирались (`--no-build`); `frontend/src/*` не трогался; `docker compose down`/`-v` не выполнялся; named volumes (`pgdata`, `miniodata`, `mai_svalka_hf_cache`, `tg_staging`) не удалялись; `.env`, `.env.prod` и `*.session*` не читались и не редактировались; коммитов нет. Применено: `docker compose restart backend worker worker-bulk bot scraper`.

### Изменения
* **Удаление мёртвого кода и настроек GigaChat (`P3-01`, веха `B-1.4`)**:
  * `backend/app/config.py`: удалены 7 legacy-полей `gigachat_*`; настроен `model_config = SettingsConfigDict(env_file=".env", extra="ignore")`, чтобы наличие `GIGACHAT_CREDENTIALS` в живом `.env` не ломало старт сервисов.
  * `backend/app/llm_client.py`: удалены `weakref`, все `_giga_*` кэши/локи/функции, `gigachat_chat`, `gigachat_chat_sync`, `_with_json_hint`; сохранена безопасная нормализация строкового `"gigachat"` → `"deepseek"`.
  * `backend/app/ai_service.py` и `backend/app/routers/search.py`: переименована `ask_gigachat` → `ask_llm`, обновлены вызовы и комментарии.
  * `scraper/scraper/settings.py`: удалены 7 legacy-полей `gigachat_*` и `_gigachat_model()`, сохранена нормализация `"gigachat"` → `"deepseek"`.
  * `scraper/scraper/ai/client.py` и модули скрапера (`adapters/github_mai.py`, `ai/classifier.py`, `ai/profiler.py`, `autoheal.py`, `crawler.py`, `maintenance.py`, `scheduler.py`, `tg/pipeline.py`, `ai/schemas.py`, `full_sync.py`, `harvest.py`, `locks.py`, `overnight.py`, `repository.py`, `scraper/seed/sources.yaml`): удалён алиас `GigaChatJSON`, все импорты/аннотации переведены на `DeepSeekJSON`.
  * Актуализированы комментарии/докстринги в `backend/app/routers/ingest.py`, `backend/app/services/metadata_policy.py`, `backend/app/seeds/backfill_material_titles.py`, `.env.example` и существующих тестах (`test_censorship.py`, `test_w0_04_async_and_sessions.py`, `test_deepseek_policy.py`, `test_llm_fallback.py`, `test_material_naming.py`, `test_worker_llm.py`, `scraper/tests/test_llm_fallback.py`, `scraper/tests/test_llm_schemas.py`).
* **Санитизация публичных роутеров, OpenGraph и `MaterialOut.error_message` (`P2-15`)**:
  * Создан `backend/app/services/public_sanitize.py` (`SAFE_PROCESSING_ERROR_MESSAGE`, `mask_passports`, `sanitize_teacher_text`, `sanitize_teacher_list`, `sanitize_official_url`, `sanitize_review_source_url`, `sanitize_review_text`, `sanitize_og_text`, `sanitize_public_error_message`); в `backend/app/services/privacy.py` добавлены реэкспорты `OFFICIAL_DOMAINS`, `mask_public_contacts`.
  * Подключено в `backend/app/routers/teachers.py` (`_brief`, `get_teacher`, `create_teacher_review`), `backend/app/routers/tree.py` (`list_subject_teachers`, `get_teacher_card`), `backend/app/routers/og.py` (все 4 ручки, до `html.escape`) и `backend/app/routers/materials.py` (`_to_out`: сырые сбои/исключения/пути скрываются нейтральной русской строкой, штатные пометки при `status='ready'` санитизируются от ПДн и мата; сохранены маркер `"bot:review"`, официальные ссылки `mai.ru` и фамилии преподавателя/учёных).
* **Гигиена манифестов зависимостей (`P2-04`)**:
  * `backend/pyproject.toml`: имя проекта изменено с `"student-hub-backend"` на `"mai-svalka-backend"`, добавлены `description` и `[project.optional-dependencies]` (`api`, `bot`, `ml`, `ocr`, `dev`) с сохранением основного `[project.dependencies]`.
  * `scraper/requirements.txt`: `pypdf>=4.0` перенесён в основные продовые зависимости, явно добавлен `certifi>=2024.2.2`, `pytest>=8.0` вынесен в `# Тесты` (в контейнере `scraper` уже установлены `pypdf 7.4.0` и `certifi 2026.11.20`).
* **Whitelist учёных и детерминированный ремонт заголовков в БД (`P1-24`, 0 вызовов DeepSeek)**:
  * `shared/mai_common/privacy_core.py`: добавлены фамилии учёных (`понтрягин`, `капелли`, `венн`, `умов`, `краскал`, `муавр`; уровень 2: `фик`, `грам`, `баше`; дефисные пары `понтрягин-куратовский`, `кронекер-капелли`, `эйлер-венн`), `игр[а-я]*` в `_SCIENCE_HEAD_RE`, общие учебные слова в `_TITLE_KEEP_WORDS` (`россия`, `россии`, `русь`, `руси`, `деталь`, `детали`, `структуры`, `виды`, `подготовка`, `конструирование`, `крышка`, `разрезы`, `сечения`, `эпюр`, `эпюры`), уточнён `исполнител\w*` в `_STUDENT_CONTEXT_RE`, доработан `_cleanup_title_punctuation`.
  * Создан `backend/app/seeds/repair_w1_01b_scientist_titles.py` (`--dry-run` / `--apply` / `--rollback`, 0 сетевых вызовов LLM, пересчёт `search_tsv` через `search_tsv_source` с сохранением `teacher` и `content_text`).
  * Выполнены 2 прохода ремонта в живой БД: проход 1 (`/tmp/w1_01b_titles_backup_20261220_194903.json`) — **90** записей; проход 2 (`/tmp/w1_01b_titles_backup_20261220_195516.json`) — **5** записей (`767`, `1159`, `1686`, `1903`, `1968`); итого отремонтировано **92 уникальные записи**, повторный `--dry-run` → `candidates_to_repair=0`.
* **Тесты и CI**:
  * Создан CI-совместимый `backend/tests/test_w1_01b_cleanup_and_privacy.py` (5 проверок, `SKIP live_db_clean` без БД) и добавлен в `.github/workflows/ci.yml`.
  * Создан `scraper/tests/test_w1_01b_no_gigachat.py`.
  * В `backend/tests/test_queue_reliability.py` обновлён `_FakeDb` (`new`, `dirty`, `in_transaction()`, `rollback()`) под проверку `W0-04` в `materials_service.py` (5/5 OK).

### Верификация
* UTF-8 без BOM и `CR=0` по всем затронутым файлам; SHA-256 паритет обёрток `censorship.py` (`backend` == `scraper`) = `8CD1E74C…3CD17`.
* `compileall` (`app tests`, `scraper tests`) и `py_compile` `/opt/mai_common/*.py` (`cfile=/tmp/_chk.pyc`) → `rc=0` в обоих контейнерах.
* `backend`: пройдены все 17 сьютов (в т.ч. `test_w1_01b_cleanup_and_privacy` **5/5** и CI no-DB **5/5** с `SKIP live_db_clean`, `test_w1_01a_mai_common` **5/5**, `test_deepseek_policy` **10/10**, `test_llm_fallback` **22/22**, `test_worker_llm` **6/6**, `test_privacy` **14/14**, `test_w0_01_pii_and_moderation` **18/18**, `test_w0_02a_censorship_gates` **8/8**, `test_w0_04_async_and_sessions` **5/5**, `test_censorship` **14/14**, `test_hardening_b1` **11/11**, `test_packg_og` **2/2**, `test_packf_autopilot` **8/8**, `test_packf2_bot_parity` **42/42**, `test_queue_reliability` **5/5**, `test_media_vision_gate` **16/16**, `test_api_smoke` **OK**).
* `scraper`: полный `pytest tests -q` (изолированный state, временные файлы удалены) → **643 passed, 1 skipped in 13.22s** (`rc=0`).
* SQL: `APPROVED_TOTAL=2259`, `HOLES=0`, `IS_DAMAGED=0`; по всем 92 отремонтированным ID `TSV_NULL=0`, `TSV_LOST_CONTENT=0`.
* Стенд: **9/9 `Up`**, `db`/`redis`/`minio`/`backend` `(healthy)`, `/health/ready` **200**, `/scraper/health` **200** (`last_error: None`), свежих `Traceback`/`ImportError`/`NameError`/`AttributeError`/`ValidationError`/`ERROR`/`CRITICAL` в логах с `2026-12-20T19:54:52Z` — **0**.
* Бюджет DeepSeek (`llm_budget:2026-12-20:*`): база `text_calls=278`, `vision_calls=215`, `yuan=0.6236062` → после `text_calls=282`, `vision_calls=215`, `yuan=0.62606` (+4 `text_calls`, +0 `vision_calls`; по логам `worker-1` в `22:50:49–22:50:50` МСК 2 вызова пришлись на E2E-материал `W002A-473f8cd245` существующего теста `test_w0_02a_censorship_gates`, ещё 2 — фоновая работа стека; скрипт ремонта БД и новые тесты `W1-01b` сделали **0** вызовов DeepSeek).

## 2026-12-20 — Пакет W1-01a: единый stdlib-пакет `shared/mai_common/`, объединение `privacy.py` с whitelist учёных и анти-инъекции цензуры (`P0-10`, `P1-01`, `P1-24`, `P2-01`, `P2-14`, `P3-12`, веха `B-1.3`)

Миграций Alembic **нет**; образы не пересобирались (`--no-build`); `docker compose down`/`-v` не выполнялся; named volumes (`pgdata`, `miniodata`, `mai_svalka_hf_cache`, `tg_staging`) не удалялись; `.env` не менялся; `.env.prod` и `*.session*` не читались и не создавались в корне; коммитов нет. Не затрагивались (вынесено в `W1-01b`): мёртвый код GigaChat (`P3-01`), санитизация роутеров преподавателей/OG/`error_message` (`P2-15`), `pyproject.toml`/`scraper/requirements.txt` (`P2-04`), SQL-ремонт 29 старых заголовков в БД. Применено: `docker compose up -d --no-build backend worker worker-bulk bot scraper`.

### Изменения
* **Создан пакет `shared/mai_common/`** (7 файлов, строго чистый Python stdlib, UTF-8 без BOM, LF; единственное опциональное обращение — `try: import certifi` с stdlib-фолбэком в `tls_ca.py`):
  * `__init__.py` — лёгкий пакет без eager-импортов и side-effects.
  * `censorship.py` (`P2-14` + находка `W0-02b`): перенесено полное ядро из `backend/app/services/censorship.py`; расширен `detect_jailbreak` на русские и английские перефразы смены роли / извлечения системного промпта (при 0 FP на учебных фразах); добавлен `_collapse_repeats` (второй проход для `ru_*` правил `profanity` с обратным маппингом позиций) и расширены хвостовые квантификаторы в `ru_blya`, `ru_suka`, `ru_suchka`, `ru_mraz`, `ru_tvar`.
  * `privacy_core.py` (`P0-10`, `P1-24`): объединены чистые функции `backend/app/services/privacy.py`, `scraper/scraper/privacy.py` и `scraper/scraper/pii_sanitizer.py` (`fix_mojibake`, `extract_institute_number`, `institute_from_department`, `mask_public_contacts` с `strict=False/True`, `OFFICIAL_DOMAINS`, `CODE_AT_TOKENS`, `SQL_CONTACT_PATTERN`); добавлена двухуровневая защита фамилий учёных (уровень 1 — `_SCIENTIST_EPONYM_FORMS` в ед. ч. + дефисные эпонимы + частицы `фон`/`де`; уровень 2 — `_AMBIGUOUS_SCIENTIST_FORMS` в окне ±3 токена с `_SCIENCE_HEAD_RE`), с жёстким приоритетом ПДн (`_STUDENT_CONTEXT_RE`, инициалы/ФИО, `_KNOWN_LEAKED_SURNAMES_RE`); расширены `_TITLE_KEEP_WORDS` и `_STUDENT_ID_RE`, подключены безопасные короткие шифры (`_GROUP_SHORT_WITH_YEAR_RE`, `гр.`, `групп*`), добавлен `_STUDENT_INLINE_SURNAME_RE`, синхронизирован lookahead `_strip_lone_surnames` (`|\(` и `_NON_SAVING_NEXT_WORDS`), добавлена зачистка осиротевших кавычек и запятых `_cleanup_title_punctuation`.
  * `title_quality.py`, `tls_ca.py`, `naming_core.py`, `llm_budget_core.py` (`P1-01`, `P2-01`): сведены общие stdlib-ядра без изменения контракта `[Фото]`/`[Скан]`, `test_russian_ca.py`, `test_deepseek_policy.py` и `test_redis_auth.py`.
* **Тонкие обёртки в `backend/` и `scraper/`**: `censorship.py` (побайтово идентичные SHA-256 `8CD1E74C…3CD17`), `title_quality.py`, `tls_ca.py`, `privacy.py` (в `scraper` оставлены файловые `pdf_text`/`docx_text`/`sanitize_pdf_bytes`/`sanitize_docx_bytes`), `scraper/scraper/pii_sanitizer.py`, `material_naming.py`, `backend/app/llm_budget.py`, `scraper/scraper/ai/budget.py` — каждая с 5-строчным fallback поиска `<repo_root>/shared` для запуска вне Docker.
* **`backend/app/services/forum_moderation.py` (`P2-14`)**: в `_AI_SYSTEM` добавлено правило о недоверенных пользовательских данных и игнорировании команд внутри `<untrusted_post>...</untrusted_post>`; `ai_link_check` вырезает встроенные теги `</?untrusted_post>` и оборачивает текст поста в `<untrusted_post>...</untrusted_post>`.
* **Инфраструктура (`docker-compose.yml`, `docker-compose.prod.yml`, `backend/Dockerfile`, `scraper/Dockerfile`, `.github/workflows/ci.yml`, `AGENTS.md`)**: подключён read-only том `./shared/mai_common:/opt/mai_common:ro` и `PYTHONPATH=/app:/opt` для всех 6 Python-сервисов dev; добавлены `additional_contexts: { mai_shared: ./shared }` без смены `build.context`, `COPY --from=mai_shared mai_common /opt/mai_common`, `chmod -R a+rX /opt/mai_common` и `ENV PYTHONPATH=/app:/opt`; в CI добавлен `PYTHONPATH` с `${{ github.workspace }}/shared`, `../shared/mai_common` в `py_compile` и `tests.test_w1_01a_mai_common`; в `AGENTS.md` зафиксировано правило единого stdlib-слоя `shared/mai_common/` (`P3-12`).
* **Тесты**: добавлены `backend/tests/test_w1_01a_mai_common.py` и `scraper/tests/test_w1_01a_mai_common.py`; обновлён `test_parity_and_stdlib_only` в `backend/tests/test_w0_02a_censorship_gates.py`.

### Верификация
* `CR=0` и UTF-8 без BOM по всем 30 изменённым/новым файлам кода, конфигов и тестов; SHA-256 обёрток `censorship.py` backend = scraper (`8CD1E74C…3CD17`).
* `docker compose config -q` → `rc=0`; `docker compose --env-file <temp> -f docker-compose.prod.yml config --no-env-resolution -q` → `rc=0` (temp-файл удалён, `.env.prod` в корне отсутствует).
* Резолв `mai_common` в `backend`, `worker`, `worker-bulk`, `bot`, `scraper` → `/opt/mai_common/__init__.py` (`rc=0` у всех 5).
* Компиляция: `py_compile` по `app`/`scraper`/`tests`/`/opt/mai_common` (`cfile=/tmp/_chk.pyc`, так как `/opt/mai_common` примонтирован `:ro`) → `rc=0`; `compileall -q app tests` / `compileall -q scraper tests` → `rc=0`.
* `backend`: `test_w1_01a_mai_common` **OK (5/5)**, `test_privacy` **OK (14/14)**, `test_w0_01_pii_and_moderation` **OK (18/18)**, `test_w0_02a_censorship_gates` **OK (8/8)**, `test_censorship` **OK (14/14)**, `test_material_naming` **OK (9/9)**, `test_deepseek_policy` **OK (10/10)**, `test_packf_autopilot` **OK (8/8)** (хостовая проверка Dockerfile — `OK=True`), `test_api_smoke` **OK**.
* `scraper`: полный `pytest tests -q` (изолированный state) → **639 passed, 1 skipped in 11.27s** (`rc=0`).
* Стенд: **9/9 `Up`**, `db`/`redis`/`minio`/`backend` `(healthy)`, `/health/ready` **200**, `/scraper/health` **200** (`last_error: null`), свежих `Traceback`/`ImportError`/`ModuleNotFoundError`/`ERROR`/`CRITICAL` в логах `backend`/`worker`/`worker-bulk`/`bot`/`scraper` — **0**.

## 2026-12-20 — Пакет W0-05: харденинг SSRF (DNS-резолв, IP-pinning, ручные редиректы) и безопасные `backup.sh`/`restore.sh` (`P1-27`, `P1-29`; закрытие Волны 0)

Финальный пакет **Волны 0 (`W0-01` … `W0-05`)**. Миграций Alembic **нет**; образы не пересобирались; `docker compose down`/`-v` не выполнялся; named volumes (`pgdata`, `miniodata`, `mai_svalka_hf_cache`, `tg_staging`) не удалялись; `.env` не менялся; `.env.prod` и `*.session*` не читались и не создавались; коммитов нет. Применено: `docker compose restart backend scraper`. Все изменённые и новые файлы — **UTF-8 без BOM, LF (`CR=0`)**.

### Изменения
* `.gitattributes` (**новый**): зафиксированы правила `eol=lf` для `*.sh`, `*.py`, `Dockerfile*`, `Caddyfile`, `*.yml`, `*.yaml`.
* `scraper/scraper/ssrf.py` (`P1-27`, только stdlib на уровне модуля):
  * `is_forbidden_ip`: отклоняет IPv6 zone index (`%`), рекурсивно распаковывает `ipv4_mapped`, `sixtofour`, `teredo`, блокирует `not is_global`, `private`, `loopback`, `link_local`, `multicast`, `reserved`, `unspecified`, `100.64.0.0/10` (CGNAT), `198.18.0.0/15` (benchmarking).
  * `is_forbidden_host_static` и `_parse_and_check_url`: расширены `FORBIDDEN_HOSTS` (`proxy`, `gateway`, `caddy`, `postgres`, `tg_collector`, `metadata*`, `instance-data`, `localhost.localdomain`, `ip6-*`) и `FORBIDDEN_HOST_SUFFIXES` (`.corp`, `.intranet`, `.nip.io`, `.sslip.io`, `.xip.io`, `.localtest.me`, `.lvh.me`, `.vcap.me`, `.traefik.me`); разбор hex/octal/укороченных IPv4 через `socket.inet_aton` (fail-closed); запрет `userinfo` (`@`), `\\`, пробелов/управляющих символов, не-`http(s)` схем и невалидного порта.
  * `resolve_public_ips` (fail-closed при `gaierror`/пустом ответе и при любом приватном IP в round-robin A/AAAA; IPv4 сортируются перед IPv6).
  * `ContextVar`-pinning (`resolve_public_url`, `assert_public_url`, `clear_pinned_ips`, `PIN_TTL_SECONDS = 30.0`) и `install_ssrf_pinning(client_or_transport)` — оборачивает `httpcore` `ConnectionPool`/`AsyncConnectionPool._network_backend` (`connect_tcp`), подключаясь строго по провалидированному числовому IP при сохранении `Origin`, TLS SNI (`server_hostname`) и `tls_ca`. Прокси-пулы и `MockTransport` не затрагиваются; проверка клиента выполнена duck-typing'ом (`_transport`/`_mounts`).
* `scraper/scraper/fetching.py`, `scraper/scraper/extract/attachments.py`, `scraper/scraper/crawler.py`: `install_ssrf_pinning` в `make_client`; `follow_redirects=False` во всех ручных циклах; в `RobotsCache.allowed()` добавлены `assert_public_url`, ручные редиректы (до 3 хопов) и fail-closed `Disallow: /` при `SsrfError`.
* `scraper/scraper/tg/collector.py`: `follow_redirects=False` и `install_ssrf_pinning` в `sync_all` и `listen`.
* `scraper/scraper/tg/cloud/stream.py`: из `ALLOWED_SUFFIXES` убраны широкие `yandex.ru` и `yandex.net` (оставлены облачные `disk.yandex.*`, `storage.yandex.net`, `googleusercontent.com`, `githubusercontent.com`), дополнен `ALLOWED_HOSTS`; ручной цикл редиректов (`follow_redirects=False`, до 5 хопов) с проверкой `_require_allowed` и `assert_public_url` ДО каждого запроса и снятием `Authorization` при смене хоста; потоковое чтение HTML-превью с лимитом `65 536` байт.
* `scraper/scraper/adapters/github_mai.py`: `make_client(settings, follow_redirects=False)`; в `GithubApi` добавлен `_get_with_redirects` (allowlist `GITHUB_ALLOWED_HOSTS`, `assert_public_url` на каждом хопе, до 5 хопов, снятие `Authorization` при уходе с `api.github.com`/`github.com` на CDN). В `mai_ppc.py`, `mai_schedule_structure.py`, `mai_sveden.py` подключён `install_ssrf_pinning`.
* `backend/app/services/source_commands.py`: полная синхронизация SSRF-ядра с `scraper/scraper/ssrf.py` (только stdlib на уровне модуля для CI без `httpx`), добавлены `resolve_public_ips_async`, `is_forbidden_host_async`, `assert_public_url_async`, `parse_add_site_async`, `install_ssrf_pinning` (sync + async); `add_site_source` и `add_cloud_folder_source` переведены на `parse_add_site_async`.
* `backend/app/services/discovery_autopilot.py`: `_check_site_availability` переведён на `_url_is_valid_async` + `install_ssrf_pinning`, ручные редиректы (`follow_redirects=False`, до 4 хопов) и потоковое чтение `_read_stream_limited` (`MAX_SITE_CHECK_BYTES = 65 536`, `MAX_YANDEX_API_BYTES = 262 144`).
* `scripts/backup.sh` (`P1-29`): `umask 077`, строгая валидация `MINIO_BUCKET` (`^[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]$` без `..`) и `RETENTION_DAYS`, флаг `--dry-run`, атомарная сборка `${DEST}.tmp.<PID>` + `trap EXIT` (с гарантированной очисткой `/tmp/minio-backup-<PID>` и `/tmp/.mc-backup-<PID>` в контейнере `minio`), передача `MINIO_BUCKET`/`RUN_ID` через `-e` и позиционные параметры (без интерполяции в `sh -c`), обязательные asserts `TABLE_COUNT > 0` и `MINIO_FILES > 0` (или `ALLOW_EMPTY_MINIO=1`), `chmod 700/600`, шифрование `age` или `openssl enc -aes-256-cbc -pbkdf2 -iter 600000 -md sha256` (`-pass file:`/`env:`, без `-k`) + `.sha256` (с `BACKUP_REQUIRE_ENCRYPTION=1`), offsite (`BACKUP_OFFSITE_RCLONE_DEST` / `BACKUP_OFFSITE_DIR`), ротация обоих форматов.
* `scripts/restore.sh` (`P1-29`): `umask 077`, валидация `MINIO_BUCKET`, флаг `--verify-only`, поддержка `*.tar.gz.enc`/`*.tar.gz.age` (внешний `.sha256`, расшифровка во временный `chmod 700` каталог, очистка в `trap EXIT` вместе с `MANIFEST_LIST`/`ACTUAL_LIST`), точная сверка списка файлов `minio/` с манифестом `SHA256SUMS` ДО остановки сервисов (блокирует подброшенный файл), передача `MINIO_BUCKET`/`RUN_ID` через `-e` и позиционные параметры; убран автозапуск сервисов при аварии (`CRITICAL: восстановление прервано, сервисы оставлены остановленными...`).
* `.env.prod.example`: задокументированы переменные бэкапов (`BACKUP_REQUIRE_ENCRYPTION=1`, `BACKUP_PASSPHRASE_FILE`, `BACKUP_AGE_RECIPIENT`, `BACKUP_AGE_RECIPIENTS_FILE`, `BACKUP_AGE_IDENTITY`, `BACKUP_OFFSITE_RCLONE_DEST`, `BACKUP_OFFSITE_DIR`, `ALLOW_EMPTY_MINIO=0`).
* Тесты: созданы `scraper/tests/test_w0_05_ssrf.py` и `backend/tests/test_w0_05_ssrf_and_backup.py`; точечно замокан DNS для выдуманных нерезолвящихся доменов (`example.ru`/`.example`/`site-xyz.ru`) в `test_pack_d_crawler.py`, `test_pack_d_ssrf_filter.py`, `test_packe_security.py`, `test_packh_global_discovery.py`, `test_packh_autopilot_all_types.py` и добавлен `allow_local_domains=True` для локального самоподписанного сервера в `test_russian_ca.py`.

### Верификация
* `CR=0` и валидный UTF-8 без BOM по всем 24+ изменённым/новым файлам (включая `scripts/*.sh`, `.gitattributes`, `docs/*.md`).
* `backend`: `compileall -q app tests` rc=0; `test_w0_05_ssrf_and_backup` **OK (4/4)**; `test_discovery_approve` **OK (10/10)**; `test_hardening_b1` **OK (11/11)**; `test_packh_autopilot_all_types` **OK (4/4)**; `test_packe_redteam` **OK (9/9)**; `test_api_smoke` **OK**.
* `scraper`: `compileall -q scraper tests` rc=0; целевой `pytest` (7 файлов) **114 passed in 4.14s**; полный `pytest tests -q` **636 passed, 1 skipped in 11.88s**.
* Живой смоук IP-pinning + TLS SNI + `tls_ca` в `scraper` на `https://mai.ru/`: `HEAD` → **200**, `outer connect_tcp=('mai.ru', 443)`, `inner connect_tcp=('194.54.177.229', 443)`.
* `scripts/backup.sh` и `scripts/restore.sh`:
  * Git Bash (хост): `bash -n` OK; shell-инъекция `MINIO_BUCKET="materials'; touch /tmp/pwned; '"` отвергнута (`rc=1`, `pwned exists: NO`); `backup.sh --dry-run` → `rc=0` (каталог не создан).
  * Linux-контейнер `backend` (`/tmp/w0_05_backup_test`, удалён): `bash -n` OK; shell-инъекция отвергнута (`rc=1`); POSIX права `0o700` на папки, `0o600` на файлы и архив/sha256; `restore.sh --verify-only` на `.tar.gz.enc` → `rc=0` (`temp leftovers: []`); подброшенный `minio/injected.bin` → `rc=1` (`список файлов в minio/ не совпадает с манифестом SHA256SUMS — восстановление отменено`).
* Стенд: **9/9 `Up`**, `db`/`redis`/`minio`/`backend` `(healthy)`, `/health/ready` **200**, `/scraper/health` **200** (`last_error: null`); свежих `Traceback`/`ERROR`/`CRITICAL`/`SsrfError` в логах `backend` и `scraper` нет; `/tmp` чист (`backend`/`scraper`/`minio`), 4 остаточных тестовых строки `packh-7b54c661` (IDs `330–333`) от промежуточного падения `test_packh_autopilot_all_types` удалены (`discovered_qa_after=0`, `ws_packh_after=0`).

## 2026-12-20 — Пакет W0-04: хотфикс заморозки event loop и удержания `AsyncSession` в API, fail-closed цензуры автопилота (`P0-02`, `P0-03`, `P1-03`, веха `B-0.2`)

Миграций Alembic **нет**; `scraper/`, `frontend/`, `.env`, `docker-compose*.yml` не менялись; образы не пересобирались; `docker compose down`/`-v` не выполнялся; named volumes (`pgdata`, `miniodata`, `mai_svalka_hf_cache`, `tg_staging`) не удалялись; коммитов нет. Применено: `docker compose restart backend`.

### Изменения
* `backend/app/services/discovery_autopilot.py` (`P0-02`, fail-closed `check_text`, переведён в LF):
  * В `candidate_signals()` исключение в `check_text(...)` переведено с fail-open (`spam = False`) на fail-closed (`logger.warning("discovery_autopilot: сбой check_text: %s", exc)`, `spam = True`, `censorship_error = True`); в `evaluate_candidate()` добавлен явный возврат `reject("censorship_error")`. Сигнатура `evaluate_candidate()` осталась синхронной.
  * Добавлен `@dataclass(slots=True) _CandidateSnapshot` и `_snapshot_candidate()` (с `copy.deepcopy(preview_meta)`).
  * `run_auto_decide(db: AsyncSession | None = None, ...)` переведён на 3 фазы: Фаза 1 — короткое чтение кандидатов в снапшоты (`SessionLocal()` или `await db.rollback()` после чистого `SELECT`); Фаза 2 — `await asyncio.to_thread(evaluate_candidate, snap, ...)` и `await _check_site_availability(...)` без открытых транзакций БД; Фаза 3 — короткая запись только для `approve`/`reject` с перечиткой `status='candidate'` и `WITH (FOR UPDATE SKIP LOCKED)` + `commit()`.
  * `run_cycle()` вызывает `run_auto_decide(None, dry_run=dry_run)` и отдельную сессию для `post_check_auto_sources`.
* `backend/app/routers/search.py` (`P0-03`):
  * Из сигнатуры `ai_search` (`GET /search/ai`) убран `db: AsyncSession = Depends(get_db)`.
  * Добавлены `_ChunkRow` (снапшот строки чанка вне ORM) и `@asynccontextmanager _open_search_db(request)` с поддержкой `app.dependency_overrides[get_db]`.
  * Работа с БД разделена на 2 коротких блока (`_open_search_db`): (1) профиль студента, `materials_version`, досье и статьи — до проверки Redis и этапа LLM/эмбеддинга; (2) лестница `build_chunk_search_sql(...)` и `material_context(...)` — до реранкера и финального `ask_gigachat(...)`. Во время `extract_search_keywords`, `get_embedding`, `reranker_model.predict` и `ask_gigachat` открытых сессий БД нет.
* `backend/app/services/ugc_pipeline.py` (`P1-03`): в `ingest_ugc()` вынесены в `await asyncio.to_thread(...)` вызовы `ugc_dedup.looks_empty`, `ugc_validation.detect_kind` (magic bytes + ZIP-бомбы), `ugc_validation.probe_image`, `ugc_dedup.dhash_from_bytes`, `ugc_photos.page_count` и `materials_service.compute_hashes`; в ветке гонки переиспользуются уже вычисленные `kept_hashes`.
* `backend/app/services/materials_service.py` (`P1-03`): в `create_material_record()` `compute_hashes` и `extractors.detect_kind` вынесены в `await asyncio.to_thread(...)`; read-only транзакция закрывается (`await db.rollback()`) перед заливкой в MinIO; `storage.upload` выполняется через `asyncio.to_thread(...)` **до** `db.add(material)` / `await db.flush()`, после чего в короткой транзакции БД вставляются `Material`/`MaterialFile` с компенсирующим `storage.remove` в `asyncio.to_thread` при ошибке или конфликте.
* `backend/app/routers/ingest.py` (`P0-02`, `P1-03`, переведён в LF): `_read_upload_limited` завершает `bytes(buffer)` в `asyncio.to_thread`; проверка цензуры/маскирование мата (`_check_and_mask_ingest_text`), `compute_hashes`, `extractors.detect_kind` и санитизация/авто-нейминг (`_prepare_ingest_naming`) вынесены в `await asyncio.to_thread(...)`; из `discovery_auto_decide()` убран неиспользуемый `Depends(get_db)`.
* `backend/app/routers/materials.py` (`B-0.2`, `P1-03`): в `download_file()` скалярные поля (`material_id`, `mime_raw`, `raw_filename`, `material_tags`) копируются и выполняется `await db.close()` **до** `_open_minio_object(key)` и возврата `StreamingResponse`; в `reprocess_material()` `extractors.detect_kind` вынесен в `await asyncio.to_thread(...)`.
* `backend/tests/test_w0_04_async_and_sessions.py` (**новый**, UTF-8, LF): 5 проверок DoD (с лёгким стабом `app.ai_service` без загрузки второй копии PyTorch) — fail-closed цензуры автопилота, `P0-02` (`run_auto_decide` non-blocking и `0` `idle in transaction`), `P0-03` (20 параллельных `GET /search/ai` + `run_auto_decide` против пула PG `5+10=15`), `B-0.2` (закрытие `db` и `checkedout()==0` до окончания стрима `download_file`), `P1-03` (потоковая загрузка `95 MiB` `.zip` в живой `/internal/ingest/material` с параллельными пробами `/health/ready`).

### Верификация
* `CR=0` и валидный UTF-8 во всех изменённых/новых файлах; `compileall -q app tests` — rc=0.
* `test_w0_04_async_and_sessions` — **OK (5/5)**:
  * `P0-02(db=None)`: `probes=38 med=7.58ms max=43.38ms idle_in_tx_samples=[0, 0, 0]`; `P0-02(db=session)`: `idle_in_tx_samples=[0]`.
  * `P0-03`: `20/20=200 max_in_llm=20 probes=6 med=7.10ms max=32.08ms idle_any=[0, 0, 0, 0, 0, 0] idle_over_1s=[0, 0, 0, 0, 0, 0] after_idle=0`.
  * `B-0.2(download)`: `mid=1904 size=65801 first_chunk=65801 checkedout=0 idle_in_tx=0`.
  * `P1-03(95MiB)`: `size=95.0MiB upload=1.58s probes=37 min=5.66ms med=9.27ms p95=31.87ms max=71.14ms`.
* Регрессия (все rc=0): `test_packf_autopilot` **OK (8/8)**, `test_packh_autopilot_all_types` **OK (4/4)**, `test_ugc_pipeline` **OK (12/12)**, `test_ugc_layers` **OK (8/8)**, `test_hardening_b1` **OK (11/11)**, `test_w0_03_infra_and_limits` **OK (5/5)**, `test_moderation_isolation` **OK (21/21)**, `test_api_smoke` **OK**.
* Чистота и стенд: `materials_w0_04=0`, `discovered_w0_04=0`, `tmp_w0_04=[]`, `redis_rl_198_19=0`, `redis_ai_answer_w0_04=0`, `pg_idle_in_tx=0`; `9/9 Up`, `backend`/`db`/`minio`/`redis` `(healthy)`, `restarts=0`, `/health/ready` **200**, ошибок в `backend`/`worker-bulk` — **0** (в `worker` 1 ожидаемый `NoSuchKey` для уже удалённого временного материала `3133` из `test_ugc_pipeline`).

## 2026-12-20 — Пакет W0-03: тюнинг PostgreSQL, `worker --concurrency=1` / `task_ignore_result`, разделение CSP в `Caddyfile` для PDF и изоляция `_reset_rate_limits()` (`P0-01`, `P1-11`, `P1-28`, `P2-32`, веха `B-0.1`)

Миграций Alembic **нет**; образы не пересобирались (`--no-build`); `.env` не менялся; `.env.prod` в корне репозитория не читался и не создавался; `docker compose down`/`-v` не выполнялся; named volumes (`pgdata`, `miniodata`, `mai_svalka_hf_cache`, `tg_staging`) не удалялись; коммитов нет. Применено: `docker compose up -d --no-build db worker worker-bulk` и `docker compose restart backend`.

### Изменения
* `backend/app/config.py`: добавлена настройка `celery_visibility_timeout: int = 900` рядом с `index_task_soft_time_limit: int = 840` и `index_task_time_limit: int = 880` (переведён в LF).
* `backend/app/worker.py`: `DEFAULT_VISIBILITY_TIMEOUT = 900` и `_resolve_visibility_timeout()` (читает `settings.celery_visibility_timeout` с фолбэком на `CELERY_VISIBILITY_TIMEOUT`/`VISIBILITY_TIMEOUT`, нижняя граница `>= 300`); в `celery_app.conf.update` добавлены `task_ignore_result=True`, `task_store_errors_even_if_ignored=False`, `worker_max_tasks_per_child=100`; добавлена лёгкая диагностическая задача `app.worker.health_ping` (очередь `high`, без БД/сети).
* `backend/Dockerfile`: в стадии `prod` добавлен `ENV BACKEND_WORKERS=1`, финальный `CMD` запускает `uvicorn` с `--workers "${BACKEND_WORKERS:-1}"` (вместо жёстких 2 воркеров).
* `docker-compose.yml`: `db` получил 9 флагов `-c` под `mem_limit: 768m` (`shared_buffers=256MB`, `work_mem=8MB`, `maintenance_work_mem=128MB`, `effective_cache_size=512MB`, `random_page_cost=1.1`, `jit=off`, `statement_timeout=15000`, `lock_timeout=5000`, `idle_in_transaction_session_timeout=30000`); `worker` получил `--concurrency=${WORKER_HIGH_CONCURRENCY:-1}`; в `worker` и `worker-bulk` добавлен `CELERY_VISIBILITY_TIMEOUT=${CELERY_VISIBILITY_TIMEOUT:-900}` и выровнены дефолты `INDEX_TASK_SOFT_TIME_LIMIT=840`, `INDEX_TASK_TIME_LIMIT=880`.
* `docker-compose.prod.yml`: `db.mem_limit` поднят с `768m` до `2g`, добавлены `effective_cache_size=1280MB`, `jit=off`, `statement_timeout=15000`, `lock_timeout=5000`, `idle_in_transaction_session_timeout=30000`; `backend` получил `command` с `--workers "${BACKEND_WORKERS:-1}"` и `BACKEND_WORKERS: ${BACKEND_WORKERS:-1}`; `worker` получил `--concurrency=${WORKER_HIGH_CONCURRENCY:-1}`; в `worker` и `worker-bulk` добавлен `CELERY_VISIBILITY_TIMEOUT`.
* `.env.example` и `.env.prod.example`: задокументированы `BACKEND_WORKERS=1`, `WORKER_HIGH_CONCURRENCY=1`, `CELERY_VISIBILITY_TIMEOUT=900`; в `.env.example` дефолты `INDEX_TASK_SOFT_TIME_LIMIT`/`INDEX_TASK_TIME_LIMIT` выровнены с `1800`/`2100` на `840`/`880`.
* `deploy/Caddyfile`: вынесены взаимоисключающие матчеры `@download` (`path /api/materials/download/*` → `X-Frame-Options: SAMEORIGIN`, CSP `default-src 'none'; script-src 'none'; object-src 'self'; frame-ancestors 'self'; base-uri 'none'; form-action 'none'`) и `@not_download` (`X-Frame-Options: DENY`, CSP с `worker-src 'self' blob:; frame-src 'self'; object-src 'none'; frame-ancestors 'none'`), без дублирования заголовков.
* `backend/app/routers/materials.py`: `download_file` всегда отдаёт `X-Content-Type-Options: nosniff`, по умолчанию (`inline=False`) возвращает `Content-Disposition: attachment`; `inline=1` включает `Content-Disposition: inline` и `media_type="application/pdf"` только для PDF (при не-PDF MIME с расширением `.pdf` проверяются magic bytes `%PDF-` через `first_chunk` в `_iter_minio_stream`), для не-PDF даже при `inline=1` остаётся `attachment` (переведён в LF).
* `frontend/src/pages/MaterialPage.tsx`: `isPdfFile` (MIME или расширение `.pdf`), `withInlineParam` (`inline=1` для `<iframe>` и кнопки «Открыть» у PDF), ссылка-фолбэк «откройте PDF в новой вкладке», исходный URL (`attachment`) для кнопки «Скачать» (переведён в LF).
* `backend/tests/test_api_smoke.py`: `check_download` синхронизирован с новым контрактом (`nosniff`, дефолт `attachment`, `?inline=1` → `inline` для PDF, переведён в LF).
* `backend/tests/test_packf2_bot_parity.py`: `_reset_rate_limits()` полностью избавлен от общих масок `rl:forum:*`, `rl:review:*`, `rl:search:*`, `rl:ai:*`, `rl:ugc:reports:*`; удаляет строго ключи тестовых `USER_ID`/`USER2_ID` (`tok16`, `tok64`, `rk:*`, `tg:*`, `198.18.x.y`), а дельту `rl:forum:day:*` / `rl:review:day:*` откатывает по `_snapshot_daily_counters()` с `KEEPTTL`, не трогая `rl:ai:day:*` (переведён в LF).
* `backend/tests/test_w0_03_infra_and_limits.py` (**новый**, UTF-8, LF): 5 проверок — конфиг/пересчёт `VISIBILITY_TIMEOUT`, `0` новых `celery-task-meta-*` после живого `health_ping`, все 9 `SHOW`-параметров PG, заголовки `download_file` (PDF и `.md`), изоляция `_reset_rate_limits()` и `KEEPTTL`.

### Верификация
* `CR=0` и валидный UTF-8 во всех 13 изменённых/новых файлах; внешний том `mai_svalka_hf_cache` на месте.
* `docker compose config -q` — rc=0; `docker compose --env-file <temp> -f docker-compose.prod.yml config --no-env-resolution -q` — rc=0 (`db.mem_limit=2147483648`, `shared_buffers=512MB`, `effective_cache_size=1280MB`, `--concurrency=1`, `BACKEND_WORKERS=1`; временный файл сразу удалён).
* Живой `db`: `SELECT count(*) FROM materials` = `2680` до и после рестарта; все 9 `SHOW` совпали (`256MB`, `8MB`, `128MB`, `512MB`, `1.1`, `off`, `15s`, `5s`, `30s`).
* `caddy validate` — `Valid configuration`; временный `w0_03_caddy_check` (`127.0.0.1:18083`, удалён): `/` и `/api/health` → `200`, `X-Frame-Options (1): DENY`; `/api/materials/download/*?inline=1` → `200`, `X-Frame-Options (1): SAMEORIGIN`, `nosniff (1)`, `inline`; без `?inline=1` → `attachment`; `/internal/*` и `/api/internal/*` → `403`.
* `compileall -q app tests` — rc=0; `npx tsc --noEmit` — rc=0; `npm run build` — rc=0 (`dist/assets/index-CW5UAgws.js`, `41.13s`).
* `test_w0_03_infra_and_limits` — **OK (5/5)** (`celery-task-meta-*: before=485 after=485 pings=0->1`).
* `test_packf2_bot_parity` с sentinel `rl:ai:day:20990101=42` — **OK (42/42)**, sentinel сохранён (`value=42`, `ttl=294`, затем удалён).
* `test_prod_architecture` — **OK (5/5)**; `test_queue_reliability` — **OK (5/5)**; `test_packg_og` — **OK (2/2, `caddy_og` проверен на хосте)**; `test_packf_autopilot` — **OK (8/8, `caddy_xff` и `nonroot_dockerfiles` проверены на хосте)**; `test_api_smoke` — **OK**.
* Стенд: **9/9 `Up`**, `backend`/`db`/`minio`/`redis` `(healthy)`, `/health/ready` **200**, `worker` и `worker-bulk` — `concurrency: 1 (prefork)`, свежие ошибки `Traceback`/`ERROR`/`FATAL`/`PANIC` в `db`, `backend`, `worker`, `worker-bulk` — **0**.

## 2026-12-19 — Пакет W0-02b: фикс `UnboundLocalError` и проверка тела документов в `tg/harvester.py` (`P0-06`), 4-контурная цензура во всех не-TG конвейерах скрапера, анонимизация `yandex_disk.py` (`P1-23`) и защита карантина в автоаудите

Закрыта финальная часть пакета **`W0-02`** (`P0-06`, `P1-23` scraper; вместе с `W0-02a` закрыты `P0-04`, `P0-05`, `P0-06`, `P1-20`, `P1-21`, `P1-23`). Миграций Alembic **нет**; `backend/` и `censorship.py` не менялись; `.env` не менялся; `docker compose down`/`-v` не выполнялся; коммитов нет. `docker compose restart scraper`.

### Изменения
* `scraper/scraper/pipeline/censor_gate.py` (**новый**, UTF-8, LF): лёгкий helper на stdlib + `scraper.censorship`/`scraper.privacy` (`extract_text_preview` до 50 000 симв. для `.pdf`/`.docx`/текстовых форматов с восстановлением позиции `BinaryIO`, `verdict_detail`, `is_hard_or_profanity`, `has_spam_links`, `is_censored_result`; `0` ML и `0` `fitz`/`pymupdf`).
* `scraper/scraper/pipeline/materials.py`: pre-HTTP барьер `censorship.check_parts(title, description, discipline, teacher, filename)` (отклонение `ACTION_REJECT` и мата в `title`/`description` без HTTP-запроса, лог `WARNING` без сырого текста) и штатная обработка HTTP `422` с `"censored:..."` от шлюза `backend` (возврат `{"censored": True, "material_id": None, ...}`, без исключений и `ingest_failures`).
* `scraper/scraper/tg/harvester.py` (`P0-06`): устранён `UnboundLocalError` (`slug` и `payload_filename` вычисляются до проверки цензуры); добавлена проверка тела `check_parts(raw_text[:50000], clean_text[:50000])` (ловит `hard_block`, мат, `bit.ly` и `t.me/+invite` до `anonymize_text`), при `hard_block`/мате — `_mark_censored_queue` (`rejected`), при `spam_links` только в теле — `pending` (`auto_approve=False`, staging best-effort, без `ingest_file`); удалён неиспользуемый импорт `check_text`; добавлена обработка `result.get("censored")` в `_publish` и `_publish_file`.
* `scraper/scraper/crawler.py`: предфильтр вложений до HTTP-скачивания, проверка текстового превью после скачивания (`rejected` в очереди без LLM/ingest), перевод `spam_links` в `pending`, проверка в `_handle_page_images` и `ingest_approved`, обработка `is_censored_result(result)`.
* `scraper/scraper/adapters/github_mai.py`: проверка `repo_description`/пути/имени до скачивания (и в `build_plan`), `hard_block` в теле → пропуск (`0` `ingest_file`, `0` `ingest_failures`), одиночный мат в теле → `censor_mask` (`[***]`), `spam_links` → `pending` (`auto_approve=False`), проверка в `_process_image_group`, обработка `is_censored_result(result)`.
* `scraper/scraper/adapters/yandex_disk.py`: счётчик `censored` (`as_dict()` сохранён с 4 ключами для `finish_run`, добавлен `summary()`), предфильтр до `cloud_download`, проверка превью после скачивания (`rejected` в очереди), `spam_links` → `pending`, анонимизация по умолчанию (`is_anonymous_source=True`, `source_url=""`, `sanitize_title`/`sanitize_filename`/`neutral_description()`), обработка `is_censored_result(result)`.
* `scraper/scraper/pipeline/staged.py`: повторная проверка метаданных и превью перед `_ingest_item` (`hard_block` всегда `rejected` + удаление staging-файла; мат → `rejected`, если нет `manual_override`), обработка `is_censored_result(result)`.
* `scraper/scraper/pipeline/articles.py`: отклонение статей при `title` != `allow` или `hard_block`/`spam_links` в теле/`summary`; маскирование одиночного мата `[***]` с пересчётом `content_hash`.
* `scraper/scraper/tg/pipeline.py`: цензура метаданных и превью до классификации/ингеста, `pending` на `spam_links`, обработка `is_censored_result(result)`.
* `scraper/scraper/repository.py`: добавлена константа `LOCKED_QUARANTINE_NOTE_PREFIXES` (`W0-01:`, `AI Vision: карантин ПДн`, `auto-quarantine:`, `auto_quarantine:`, `Карантин `); все префиксы исключены (`BTRIM(COALESCE(m.moderation_note, '')) NOT LIKE ...`, `auto\_quarantine:%` экранировано) из `ugc_pending_audit_candidates` и ветки `pending` в `VISION_AUDIT_CANDIDATES_SQL`, чтобы закарантиненные записи (`1536`, `2432`, `2461`) не гонялись на холостой `/reprocess`.
* `scraper/tests/test_w0_02b_scraper_censorship.py` (**новый**, UTF-8, LF): офлайн unit/integration тесты всех 9 сценариев `W0-02b`, `censor_gate`, `tg/pipeline.py`, отсутствия ML/`fitz`/`pymupdf` и тест `test_audit_queries_exclude_locked_quarantine` (SQL-контракт + живая проверка БД против `{1536, 2432, 2461}`).

### Верификация
* SHA-256 `backend/app/services/censorship.py` = `scraper/scraper/censorship.py` = `/app/scraper/censorship.py`: `890FFDAD038BF304A4D8B765416A2861604BC5ADF65BDA036C44E7C3CBC637CB`.
* Запрещённых импортов (`torch`, `transformers`, `sentence_transformers`, `easyocr`, `fitz`, `pymupdf`) в `scraper/scraper/` — `0`; новые/изменённые файлы — `CR=0` (LF), `UTF-8`.
* До правки `repository.py` и удаления неиспользуемого `check_text`: `compileall` rc=0, целевой `pytest` **30 passed**, полный `pytest tests -q` **571 passed, 1 skipped in 26.10s**, `backend` `test_api_smoke` **OK**, `test_w0_02a_censorship_gates` **OK (8/8)**, остаточный мусор `W002A-*` / `3022,3023,3024` в БД — `0`.
* После правки `repository.py` и рестарта `scraper`: `compileall` rc=0, `pytest tests/test_w0_02b_scraper_censorship.py tests/test_soak_prep.py -q` **22 passed, 1 skipped in 9.47s** (`test_audit_queries_exclude_locked_quarantine` включая живую проверку БД — **passed**), `pytest tests/test_vision_audit.py -q` **6 passed in 3.18s**, `/health/ready` **200**, `/scraper/health` **200** (`scraper: "ok"`, `last_error: null`), в логах `scraper` после рестарта — `0` `Traceback`/`UnboundLocalError`/`CRITICAL`/`ERROR`.

## 2026-12-19 — Пакет W0-02a: ядро 4-контурной цензуры, синхронизация `censorship.py` и шлюзы backend (`P0-04`, `P0-05`, `P1-20`, `P1-21`, `P1-23` backend)

Миграций Alembic **нет**; живой `.env` не менялся; `docker compose down`/`-v` не выполнялся;
коммитов нет. Адаптеры скрапера (`harvester.py`, `crawler.py`, `github_mai.py`,
`yandex_disk.py`, `staged.py`, `articles.py`) не трогались — пакет `W0-02b`; контейнер `scraper`
не перезапускался (`pytest` в нём прогнан). `docker compose restart backend worker worker-bulk bot`.

### Изменения
* `backend/app/services/censorship.py` (переписан, чистый stdlib: `re`, `unicodedata`, `dataclasses`, `urllib.parse`):
  * `P0-04`: `_INVISIBLE_RE` (soft hyphen, `ZWSP/ZWNJ/ZWJ`, bidi, `BOM`, variation selectors) + посимвольный `NFKC` + удаление «залго»-диакритик с картой индексов (маскирование по координатам исходного текста); `censor_mask` вырезает невидимые символы, а `ZWJ`/`VS` — только рядом с буквой/цифрой (эмодзи `👨‍🏫`, `✈️` сохраняются).
  * `P0-05`: представления `cyr` / `cyr_alt` (`n→н`, `B→б`, `r→р`, `u→у`, `1→л`) / `lat` / `low`; гомоглифы латиница + греческий + `і/ї` → кириллица (заглавные до `lower()`), кириллица + греческий → латиница + EN-leet для английских правил; слабая латиница (`b,h,i,m,n,r,t`) маппится только в смешанных токенах (`ebook`/`ebay` не превращаются в мат).
  * `P1-20`: `_LEET` расширен (`1,5,7,8,@`) и применяется только в токенах с буквой или `@`; `_SEP` = до 4 пробелов или 1–2 разделителя без пробелов (`/ + | : . _ * -`, `,` без пробела); фильтр «мат через пробелы только из одиночных букв» (`ох уехал`, `Х уехал` не срабатывают). Ссылки: поиск по латинизированному представлению (гомоглифы в схеме/хосте, ZWSP), проверки по нормализованному хосту, `userinfo` → `url_userinfo`, open-redirect на белых доменах → `open_redirect`, гомоглифный хост → `homoglyph_host` (все `ACTION_PENDING`); `is_safe_link_host`: не-ASCII/punycode → `False`, `mai.ru` + 12 реальных поддоменов (`www, institutes, files, lms, public, priem, strela, my, library, ucheb, dev, cdn`), один уровень для `wikipedia.org`/`wikimedia.org`/`cppreference.com`/`stackexchange.com`, `SAFE_LINK_DOMAINS` расширен до 59 хостов. `classify_links` возвращает дополнительно `telegram`, `phishing`, `suspicious`, `blocked`; каналы `t.me/...` → `suspicious`, а `check_text` даёт `pending` только на инвайтах `t.me/+`, `/joinchat`, `/addlist` и `?start=`.
  * `P1-21`: `utm_*` исключены из рефералок; `?ref=` на белых доменах и git-ветки (`main|master|HEAD|dev|develop|trunk|v1.2|1.2.3`) не рефералка; `ru_webcam`/`en_webcam` только с NSFW-контекстом; `ru_anal` не срабатывает на `анал.` и `анал. геом/хим/…`; `спайс` исключён в контексте симулятора/LTspice; `докс` → `ru_doxing` + `ru_dox_threat`; `деанон` не срабатывает на `деанонимизаци*`; `игровые автоматы`, `промокод`, `пишите в лс`, `переходите по ссылке` требуют спам/казино-контекста; `ru_18plus_standalone` заменён на `ru_18plus_context_before`; `наркотик*`/`наркоман*`/`терроризм*`/`экстремизм*` допускаются в учебно-правовой рамке без слов продажи/призыва/рецепта.
  * `detect_jailbreak`: варианты `sub("")` и `sub(" ")` для невидимых символов, `NFKC` и все представления.
* `scraper/scraper/censorship.py`: побайтовая копия backend (SHA-256 `890ffdad…c637cb`, LF).
* `backend/app/services/forum_moderation.py`: `_SPAM_HINTS` → regex по целым словам/фразам; эвристики вызываются только при `unknown`/`telegram` ссылках; `phishing` → 422 (`PHISHING_MESSAGE`); fail-closed для неизвестных ссылок и каналов `t.me` (`use_ai=False`, бюджет/сбой/пустой ответ LLM → `ForumRejected`, `UNVERIFIED_LINK_MESSAGE`).
* `backend/app/routers/teachers.py`: `POST /teachers/{id}/reviews` → 422 при `ACTION_PENDING` или `blocked`/`suspicious`/`unknown` ссылках.
* `backend/app/services/search_guard.py`: `guard_bot_query` вызывает `detect_jailbreak`.
* `backend/app/routers/directory.py`: `GET /directory/subjects?institute_id=` учитывает только `approved`-материалы.
* `backend/app/services/ugc_pipeline.py`: цензура `title/description/teacher/discipline/institute/tags/filename` (reject и мат → 422); `_clean_tags` вырезает `scraper`, `anonymous-source`, `photo-material`, `scan-material`, `needs-rename`, `photo-pages-*`, `scan-pages-*`, `auto:*`, `system:*` (системные фото-теги добавляются после фильтра); `type_` нормализуется через `normalize_material_type` (fallback `other`).
* `backend/app/routers/ingest.py`: входной шлюз `check_parts(title, description, discipline, teacher, filename[, текст .txt/.md/text/* до 50000 символов])` до MinIO/БД: `hard_block` → 422 `censored:{category}:{rule}`, мат в `title`/`description` маскируется `censor_mask`.
* `backend/tests/test_censorship.py`: ожидание для `https://example.org/notes` при `use_ai=False` изменено на отказ `unverified_link:no_ai` (fail-closed).
* `backend/tests/test_w0_02a_censorship_gates.py` (**новый**): 8 групп проверок.

### Верификация
* SHA-256 `backend/app/services/censorship.py` = `scraper/scraper/censorship.py` = `/app/scraper/censorship.py` в контейнере `scraper`: `890FFDAD038BF304A4D8B765416A2861604BC5ADF65BDA036C44E7C3CBC637CB`, CR=0.
* `compileall` rc=0; `test_w0_02a_censorship_gates` **OK (8/8)**; `test_censorship` **OK (14)**; `test_packf_autopilot` **OK (8)**; `test_packe_redteam` **OK (9)**; `test_ugc_pipeline` **OK (12)**; `test_moderation_isolation` **OK (21)**; `test_api_smoke` **OK**; `test_bot_routing` **OK (25)**; `scraper` `pytest tests/test_censorship.py tests/test_no_ml_imports.py` **12 passed**.
* Тестовый мусор: `materials`/`subjects`/`teacher_reviews`/MinIO по маркеру `W002A-` — 0; стенд 9/9 `Up`, `/health/ready` 200, `Traceback`/`ERROR` в свежих логах `backend`/`bot`/`worker` — 0 (после добавления ожидания обработки в тест).

## 2026-12-19 — Пакет W0-01: герметизация ПДн (`/reports`, `vision_summary`, UGC), защита `moderation_status` и карантин утечек в БД (`P0-07`, `P0-08`, `P0-09`, `P1-08`)

Миграций Alembic **нет**; `scraper/` и `bot` не менялись; живой `.env` не менялся;
`docker compose down`/`-v` не выполнялся, named volumes не трогались; коммитов нет.
`docker compose restart backend worker worker-bulk`. Стенд: **9/9 `Up`**,
`backend`/`db`/`minio`/`redis` `(healthy)`, `/health/ready` **200**.

### Изменения
* `backend/app/services/privacy.py`: расширен `_GROUP_ANY_RE` (варианты A/B/C — полный матч суффиксов и OCR-вариантов шифров МАИ `1МО-105Б`, `8О-307Б`, `8О – 307Б`, `7О—307С-18`, `8О-307б-23`, `М14О-101Б-26` без захвата следующего слова после шифра без суффикса `Т3О-205 для` и без срабатывания на физ. обозначения `3В - 220 В`, `O-10`, `В-25`, `220В`); шифры групп и контакты маскируются на строках преподавателя (`_TEACHER_LINE_RE`) и ловятся `residual_pii` с сохранением ФИО преподавателя; расширен `_KNOWN_LEAKED_SURNAMES_RE`; добавлены `sanitize_student_pii`, `_mask_inline_student_signatures` (вызывается и в `sanitize_student_pii`, и в `sanitize_text` для длинных строк Vision со штампами ЕСКД/таблицами подписей/титульниками) и `is_personal_journal`/`PERSONAL_JOURNAL_RE`; из `_SURNAME_AFTER_LABEL_RE` убран `|\[скрыто\]` для строгой идемпотентности `sanitize_text`.
* `backend/app/services/ugc_pipeline.py`: `_clean_text` для `title`/`description` применяет `sanitize_student_pii` вместо `mask_contacts`.
* `backend/app/worker.py`: `_process` читает контекст модерации до `update_status('processing')`, пропускает `rejected` и закрытый ПДн-карантин (`_is_pii_quarantined`: `W0-01:` / `AI Vision: карантин ПДн`) без вызова Vision и без записи чанков, блокирует авто-одобрение для карантина по жалобе (`_is_locked_quarantine`), различает `is_manually_approved` и `is_student_source` (`anonymous-source` или `uploader_kind IN ('web','bot')`, включая защиту `teacher` от LLM/Vision), не сбрасывает `approved`/`rejected` при `vision_meta=None` и при `reprocess`, проверяет сырые `vision_title`/`vision_summary` на журнал посещаемости/оценок (`is_personal_journal` → карантин `pending` с очисткой чанков), санитизирует `vision_title`/`vision_summary` до конкатенации в `extracted_text` и `[Vision: ...]`, проверяет полный `residual_pii` на обоих полях и не перезаписывает `moderation_status` при `manual_approved`.
* `backend/app/routers/reports.py`: добавлена схема `ReportPublicOut` (`id`, `kind`, `material_id`, `category`, `status`, `created_at`, `message` — без `auto_action_log`/`auto_action` и `attachment_key`) для публичного `POST /reports` и явная схема `ReportOut` для админских `GET /reports` и `PATCH /reports/{id}`.
* `backend/app/services/reports_service.py`: `_triage_pii` применяет `sanitize_student_pii` + `mask_pii`; в `_triage_pii` и `_triage_abuse` убраны сырые строки `old`/`new` из `auto_action_log` (пишутся `fields_masked`, `masked_count`, сохраняется `old_moderation_status` для `restore_material`); в `_triage_broken_file` убран `storage_key` из `auto_action_log` (логируется `file_id`); в `_triage_duplicate` целевые материалы фильтруются строго по `moderation_status = 'approved'`.
* `backend/app/seeds/quarantine_w0_01_pii.py` (**новый**): идемпотентный CLI (`--dry-run` / `--apply` / `--rollback`) с JSON-снапшотом в `/tmp` (включая `embedding` при дедупе чанков и соблюдение `NOT NULL` на `materials.description`), карантином персональных журналов/сканов (`1536, 2432, 2461` → `pending` без удаления файлов в MinIO), очисткой `materials`/`document_chunks` (с дедуп-защитой `uq_document_chunks_material_content_md5`) и `teacher_reviews`, пересчётом `search_tsv` и удалением `ai_answer:*` из Redis.
* `backend/tests/test_reports.py`: проверка `pii_log_has_old_value` заменена на `pii_log_no_raw_pii`.
* `backend/tests/test_w0_01_pii_and_moderation.py` (**новый**): 18 проверок на `P0-07`, `P0-08`, `P0-09`, `P1-08` (включая удержание карантина `W0-01:` против автохила и длинные строки Vision).

### Зачистка БД и верификация
* `quarantine_w0_01_pii --apply`: 1-й проход — карантин **3** (`1536, 2432, 2461`), очищено `materials` **329** (всего затронуто **475**), `document_chunks` **3599** (`dedup` 0), `teacher_reviews` **8** (бэкап `/tmp/w0_01_pii_backup_20261219_010128.json`); 2-й проход после ревизии и блокировки `_is_pii_quarantined` — возврат в карантин **2** (`1536, 2461`), доочистка `materials` **11** (`15` затронуто), `document_chunks` **22** (бэкап `/tmp/w0_01_pii_backup_20261219_110537.json`), удалено ключей Redis `ai_answer:*`: **1**; повторный `--dry-run` → `0/0/0/0/0/0`.
* SQL DoD: `explicit_mat_hits=0`, `explicit_chunk_hits=0`, `approved_mat_hits=0`, `approved_chunk_hits=0`, `approved_reviews_contact_hits=0`, `test_trash_count=0`; `1536/2432/2461` в `pending` с `files=1`.
* Тесты: `compileall` rc=0, `npx tsc --noEmit` rc=0, `test_w0_01_pii_and_moderation` **OK (18/18)**, `test_privacy` **OK (14)**, `test_reports` **OK (27)**, `test_reports_heuristic` **OK (3)**, `test_media_vision_gate` **OK (16)**, `test_ugc_pipeline` **OK (12)**, `test_moderation_isolation` **OK (21)**, `test_api_smoke` **OK**.

## 2026-12-17 — Пакет I.1: фикс `NOT NULL crawled_pages.last_crawled_at` в soak-сбросе, применён мягкий сброс, запущен 4-часовой soak-монитор

Ветка `feature/scraper`. Миграций **нет**; живой `.env` не менялся; `docker compose down`/`-v` не
выполнялся, тома `pgdata`/`miniodata`/`hf_cache`/`tg_staging` не трогались, данные
(`materials`, `material_files`, `document_chunks`, `teachers`, `teacher_reviews`,
`discovered_sources`, `web_sources`, объекты MinIO) не удалялись; `docker compose restart scraper`.
Коммитов нет. Стенд: **9/9 `Up`**, `db`/`redis` `(healthy)`, `/health/ready` **200**.

### 1. Баг `NOT NULL last_crawled_at` в `scripts/soak_soft_reset.py`
* `APPLY_SQL`: `UPDATE crawled_pages … last_crawled_at = NULL` падал
  `значение NULL в столбце "last_crawled_at" отношения "crawled_pages" нарушает ограничение NOT NULL`
  (в схеме `crawled_pages.last_crawled_at` — `NOT NULL DEFAULT now()`). Заменено на
  `'1970-01-01 00:00:00+00'::timestamptz` (форсированный re-parse сохранён:
  `etag`/`last_modified`/`content_hash` по-прежнему `NULL`).
* Остальные присваивания `APPLY_SQL` сверены с `information_schema.columns` (nullable либо
  не-NULL значения: `web_sources.updated_at = now()`, `empty_runs_count = 0`,
  `materials.heal_retry_count = 0`, `markup_quality = 'unknown'`, `materials.updated_at` не
  трогается); триггеров на `crawled_pages`/`web_sources`/`materials` нет — других нарушений
  `NOT NULL` не было.
* `scripts/soak_soft_reset.py`: обновлены docstring и текст плана (`--dry-run`).
* `scraper/tests/test_soak_prep.py` **+2 теста**: статический контракт `APPLY_SQL`
  (`= NULL` только у `web_sources`; в `crawled_pages` — эпоха; в контейнере тест `SKIP` —
  `scripts/` не смонтирован, на хосте проверен отдельно) и живой контракт схемы
  (`is_nullable='NO'` + `UPDATE crawled_pages` с датой 1970 в транзакции с `ROLLBACK`).

### 2. Мягкий сброс применён: `python scripts/soak_soft_reset.py --apply` (rc=0, без Traceback)
* baseline: `docs/soak_logs/baseline_20261217_024031.json`; лог: `docs/soak_logs/apply_soft_reset.log`.
* БД: `web_sources` **32** (активные не-TG), `crawled_pages` **829** (дата → 1970-01-01),
  `web_sources`(telegram) **7**, `materials.heal_retry_count` **308→0**,
  `markup_quality` **636→'unknown'**, `moderation_note LIKE 'AI Vision:%'` **336→NULL**.
* state (`/app/.state`): `scheduler_state.json` — удалено **33** ключа → `{}`;
  `tg_sync_checkpoint.json` — **7** каналов `last_msg_id→0` (дедуп
  `documents`/`unique_ids`/`ingested` сохранены); `github_mai_sync_checkpoint.json`
  `done_repos` **65→0**; `retro_discover_etags.json` **17→0**; бэкапы
  `/app/.state/soak_backup_20261217_024031_*` (4 файла).
* Перепроверка SQL после `--apply`: 32/32 `web_sources`, 829/829 `crawled_pages` (дата 1970),
  7/7 TG-строк, `heal_retry_count>0` = 0. Живой scraper до рестарта успел заново проставить
  `markup_quality` (307) и 3 новых `AI Vision:` — это свежие маркеры, записанные уже ПОСЛЕ
  сброса, не остатки старых.
* `docker compose restart scraper`: `/health` ok (`startup_sync_active=true`,
  `pipeline_held=true`, `telegram_held=true`), `/health/ready` **200**.

### 3. 4-часовой soak-монитор запущен отвязанным фоновым процессом
* `Start-Process python scripts/soak_monitor.py --duration-minutes 240 --interval-minutes 5
  --out-dir docs/soak_logs --compose-dir .` → **PID 22656** (старт 02:41:24 MSK 17.12.2026,
  завершение ≈ 06:41 MSK); `-WindowStyle Hidden`, stdout/stderr →
  `docs/soak_logs/monitor_stdout.log` / `docs/soak_logs/monitor_stderr.log`;
  PID в `docs/soak_logs/monitor_pid.txt`.
* Активные файлы прогона: `docs/soak_logs/soak_20261217_024124.jsonl` и
  `docs/soak_logs/soak_20261217_024124_summary.md` (48 тиков × 5 мин). Старые
  `soak_20261217_023327.*` (1-минутный смоук прошлой сессии) оставлены как есть.

### 4. `autoheal --mode recheck-all` после сброса (лог `docs/soak_logs/recheck_all_after_reset.log`)
* `titles`: scanned=**2175**, renamed=**1**, needs_rename=**20**, garbage=**0**, errors=0;
* `tree`: materials=**2298**, matched=0, skipped=2298 (все уже привязаны), errors=0;
* `duplicates`: file_hash_groups=**0**, phash_pairs=**1** (897/963, distance 6);
* `storage`: objects=**2188**, orphans=**0**, deleted=0, errors=0;
* `autoheal_fast`: candidates=**25**, processed=25, dirty=25, retries_incremented=25;
  `vision_audit` поставлено **15** (ids 1929–1944), Vision **145/300** (остаток 155);
  `ugc_audit` 0; `processing_watchdog` 0;
* бюджет LLM: за прогон text=25, vision=9, prompt=44105, cache_hit=32114, **0.0306¥**;
  за сутки text=**144/800**, vision=**154/300**, **0.4084¥/4.00¥**;
* **итог: `errors=0`**, `finished_at=2026-12-16T23:43:01Z`.

### Проверки (факт)
| Проверка | Результат |
|---|---|
| `python -m py_compile scripts/soak_soft_reset.py` (хост) | rc=0 |
| статический контракт `APPLY_SQL` (хост) | OK (`= NULL` только у `web_sources`, в `crawled_pages` — эпоха) |
| `docker compose exec -T scraper python -m pytest tests/test_soak_prep.py -q` | **9 passed, 1 skipped** |
| `pytest tests -q` c `SCRAPER_STATE_DIR`/`SCRAPER_OVERNIGHT_LOCK` в `/tmp` | **559 passed, 1 skipped** |
| `pytest tests -q` без изоляции | 3 failed — среда: живой scraper держит `pipeline.lock` и `/tmp/overnight.lock` (pid=1) |
| `soak_soft_reset.py --dry-run` / `--apply` | rc=0, без Traceback, baseline сохранён |
| монитор | PID 22656 жив, `monitor_stderr.log` пуст (0 Б), в stdout `[soak] baseline снят`, созданы новые `.jsonl`/`_summary.md` |
| Живой стенд | 9/9 `Up`, `db`/`redis` `(healthy)`, `/health/ready` **200** |

### Ограничения и следующие шаги
1. Фоновый монитор (PID 22656) завершится сам ≈ **06:41 MSK 17.12.2026**; при необходимости
   остановить: `Stop-Process -Id 22656`. Итоги — `docs/soak_logs/soak_20261217_024124_summary.md`.
2. `markup_quality`/`moderation_note` — «живые» маркеры: работающий scraper/worker перезаписывает
   их сразу после сброса; сброс нужен для повторного прохода автохила, а не для удержания нулей.
3. `tree` в `recheck-all`: `matched=0/skipped=2298` — все материалы уже привязаны к дереву
   (в прошлой сессии `subject_id` выставлены), перепривязка не требовалась.
4. `phash_pairs=1` (897/963, distance 6) — материалы не удаляются (порог/правило автохила
   прежние), только счётчик.
5. LLM/Vision в `recheck-all` — строго в остатке дневной квоты; `vision_calls=154/300`,
   `text_calls=144/800` на 02:43 MSK.
6. Старые файлы `soak_20261217_023327.*`/`baseline_20261217_023302.json` от смоука прошлой
   сессии в `docs/soak_logs/` оставлены; активный прогон — `soak_20261217_024124.*`.

### 5. Итог 4-часового прогона (проверено 17.12.2026 07:35 MSK, отчёт `docs/SOAK_TEST_REPORT.md`)
* Монитор `soak_20261217_024124` выполнил **48/48 тиков** и завершился штатно
  **06:41:29 MSK** (03:41:29 UTC); PID 22656 больше не существует, `monitor_stderr.log` пуст (0 Б);
  `soak_20261217_024124.jsonl` — 49 записей (baseline + 48 тиков).
* Счётчики за прогон: materials 2342 → 2361 (approved 1858 → 1925, pending 330 → 246,
  rejected 154 → 190), chunks 60184 → 60396, files 2188 → 2171, teachers 2159 → 2160,
  reviews 3214 → 3229, discovered 45 → 85 (approved +20 / candidate +10 / rejected +10),
  queue 2420 → 2485, web_sources 41 → 43 (active 32 → 31), MinIO 2188 → 2171
  (orphans/missing **0**), Redis `llm_budget`: text 106 → 277, vision 144 → 253,
  yuan 0.368 → 0.749 (лимит 4.00¥).
* Целостность: все аномалии **0** (дубли чанков, approved без файлов, rejected с файлами,
  processing > 15 мин, `crawl_runs` с ошибками/partial).
* Логи: error-групп **3** (8 строк) — только сеть Telegram в `bot`
  (`TelegramNetworkError`/`Flood control`/`Bad Gateway`); Traceback/CRITICAL/HTTP 500 — **0**;
  warn-групп 33 (pypdf/telethon/селекторы отзывов/DDG 202/бюджет тика/2 не-UTF-8 файла GitHub/
  HTTP 403 `strela.mai.ru`/DNS `kaf309.mai.ru`/один `Vision: RemoteProtocolError`).
* Планировщик: `last_tick` не двигался в 16 из 48 сэмплов (длинные тики), максимальная пауза
  3301.9 c, `pipeline.lock` подряд ≤ 32 тиков (~160 мин), `telegram.lock` ≤ 28 тиков (~140 мин),
  `last_error = None`; маркеры `last_*` и discovery двигались, `cooldown = None`.
* RAM: утечек нет (backend 653.8 → 616.1, worker 1395.7 → 1316.9, worker-bulk 1157.1 → 1080.3,
  bot 121.5 → 110.1; scraper 100.7 → 522 MiB — индексация PDF, лимит 1.5 GiB), `/health/ready`
  **200** на всех 49 сэмплах.
* Подтверждение эффекта сброса на 07:35 MSK: из 829 страниц с датой 1970 осталось **82**
  (747 переобойдено), `web_sources` 31/31 активных не-TG `last_status='ok'`; TG `last_msg_id`
  двинулись с 0 порциями (`-1003014351506` 12308 → 2055, `-1002952183324` 6048 → 1998 и др.,
  дедуп `documents` сохранён); GitHub `done_repos` заново наполняется (1), `retro_etags` = 0;
  `scheduler_state.json` — 33 ключа заново; `/health` scraper `ok=true`, `last_tick` свежий.
* Создан `docs/SOAK_TEST_REPORT.md`, добавлен в `docs/00_INDEX.md`. Код в этой сессии не менялся;
  `python -m py_compile scripts/soak_soft_reset.py` rc=0,
  `pytest tests/test_soak_prep.py` (изолированный state) — **9 passed, 1 skipped**.

## 2026-12-17 — Пакет I: подготовка к 4-часовому soak-тесту (фикс SQL `varchar[] && text[]`, `autoheal --mode recheck-all`, скрипты сброса и мониторинга)

Ветка `feature/scraper`. Миграций **нет**; живой `.env` не менялся; `docker compose down`/`-v` не
выполнялся, тома `pgdata`/`miniodata`/`hf_cache`/`tg_staging` не трогались;
`docker compose restart scraper`. Коммитов нет. Стенд: **9/9 `Up`**,
`db`/`redis` `(healthy)`, `/health/ready` **200**.

### 1. Баг `WARNING autoheal ugc-audit (character varying[] && text[])`
* `scraper/scraper/repository.py::ugc_pending_audit_candidates`: `materials.tags` — `varchar[]`,
  литеральный массив — `text[]`; оператор `&&` для разных типов не существует. Исправлено:
  `NOT (COALESCE(m.tags, ARRAY[]::varchar[])::text[] && ARRAY['photo-material', 'scan-material']::text[])`.
  В логе `autoheal` вместо WARNING теперь `INFO ugc-audit: кандидатов=0 поставлено=0 ошибок=0`.

### 2. Полная повторная ревизия базы новым автохилом (`--mode recheck-all`)
* `scraper/scraper/autoheal.py`: `run_title_recheck` (детерминированная проверка
  заголовков по всей базе `approved`/`pending`: `is_garbage_or_broken_title` +
  `clean_broken_title`, OCR-мусор/обрывы — только счётчики `garbage`/`needs_rename`,
  данные не портятся, `dry_run`); `run_recheck_all` — оркестратор: заголовки (вся база),
  `maintenance.run_tree` (дерево), `duplicate_material_pairs` (дубли), `run_storage`
  (MinIO), затем `run_autoheal_fast` (watchdog `processing`, Vision-аудит, UGC-аудит,
  DeepSeek — строго в остатке дневной квоты `ai/budget.py`).
* `scraper/scraper/repository.py`: `materials_title_recheck(limit)`,
  `update_material_title(material_id, title)` (+ `search_tsv`).
* `scraper/scraper/__main__.py`: CLI `python -m scraper autoheal --mode recheck-all
  [--dry-run] [--limit N]`.
* `scraper/scraper/scheduler.py::health_state`: новые поля `/health` scraper —
  `pipeline_held`, `telegram_held` (проба `locks.lock_is_held` без ожидания).

### 3. Скрипты soak-теста (хост, только stdlib)
* `scripts/soak_soft_reset.py` (**новый**) — идемпотентный `--dry-run`/`--apply`:
  baseline-снимок `docs/soak_logs/baseline_<ts>.json` (materials по статусам/модерации,
  subjects/tags, discovered_sources, scraped_items_queue, crawl_runs, web_sources,
  MinIO objects/orphans/missing, квоты Redis, очереди Celery, `rl:*`);
  `--apply`: `web_sources` активные не-TG (`last_crawled_at`, `etag`, `last_modified`,
  `last_new_item_at`, `empty_runs_count=0`, `last_status`, `last_error`, `run_requested_at=now()`),
  `crawled_pages` активных источников (валидаторы/`content_hash` → NULL), TG-курсоры
  (`tg_sync_checkpoint.json` `last_msg_id=0` с сохранением `documents`/`hashes`/`unique_ids`/`ingested`;
  `web_sources.last_message_id`/`last_sync_at`), `scheduler_state.json` (маркеры интервалов,
  `full_sync_progress`, SHA GitHub, курсоры discovery; активный `tg_discovery_cooldown_until`
  СОХРАНЯЕТСЯ), `github_mai_sync_checkpoint.json` (`done_repos=[]`), `retro_discover_etags.json` (`{}`),
  маркеры ревизии `materials` (`heal_retry_count=0`, `markup_quality='unknown'`,
  `moderation_note LIKE 'AI Vision:%' → NULL`). Перед записью state — бэкап в `/app/.state/soak_backup_<ts>_*`.
  Ничего не удаляет: таблицы, объекты MinIO, volumes, квоты `llm_budget:*` не трогаются.
* `scripts/soak_monitor.py` (**новый**) — автономный наблюдатель (`--duration-minutes 240`,
  `--interval-minutes 5`, `--out-dir docs/soak_logs`, `--compose-dir .`): `docker stats`,
  `/health/ready` + `/health` scraper, срез БД (материалы, discovered_sources, очередь,
  аномалии, crawl_runs, web_sources, новые за прогон), Redis (квоты/очереди/`rl:*`),
  MinIO↔`material_files` раз в час (и на 1-м/последнем тике), дельта логов 9 контейнеров
  (`--since <interval+1>m --timestamps`, группировка по сигнатуре: Traceback/CRITICAL/ERROR/
  WARNING/FloodWait/429/500/SSL/Timeout/PermissionError/AuthKeyDuplicated).
  Пишет `soak_<ts>.jsonl`, печатает строку прогресса и обновляет `soak_<ts>_summary.md`
  после каждого тика и при `Ctrl+C`.
* `.gitignore`: добавлен `docs/soak_logs/` (сырые JSONL/baseline не попадают в Git).

### Проверки (факт)
| Проверка | Результат |
|---|---|
| `scraper/tests/test_soak_prep.py` (**новый**) | 8 тестов: контракт SQL + живой вызов `ugc_pending_audit_candidates`; `run_title_recheck` (rename/garbage/needs-rename/dry-run); `run_recheck_all` (секции/ошибки); CLI `--mode recheck-all`; `health_state.pipeline_held` |
| `scraper pytest tests -q` (isolated state) | **558 passed in 12.19s** |
| `python -m scraper autoheal --mode fast --dry-run` | `ugc_audit.candidates=0, errors=0`; WARNING `ugc-audit ... character varying[] && text[]` в логах отсутствует |
| `python -m scraper autoheal --mode recheck-all --dry-run` | `titles: scanned=2190 renamed=0 needs_rename=20 garbage=0`; `tree: materials=2294 matched=78 subject_id=74`; `duplicates: file_hash_groups=0 phash_pairs=1`; `storage: objects=2190 orphans=0`; `errors=0` |
| `python scripts/soak_soft_reset.py --dry-run` | план: 32 активных не-TG источника (828 `crawled_pages`), 6 TG-каналов (`last_msg_id→0`, дедуп-списки сохранены), 34 ключа `scheduler_state.json`, маркеры `materials` 295/935/319; квоты/тома/таблицы не трогаются |
| Смоук `python scripts/soak_monitor.py --duration-minutes 1 --interval-minutes 1` | созданы `soak_<ts>.jsonl` (baseline+tick) и `soak_<ts>_summary.md`; строка `[1/1 00:01] mat: 1845/345/147 \| disc: 44 \| errs: 0 \| warn: 0 \| ram_backend: 666.5M \| tick: fresh`; MinIO 2190/0/0; `pipeline_held=true`; секции 1–5 заполнены; тестовые файлы удалены |
| Живой стенд | 9/9 `Up`, `db`/`redis` `(healthy)`, `/health/ready` **200**, в `/health` scraper появились `pipeline_held`/`telegram_held` |

### Ограничения и следующие шаги
1. 4-часовой прогон и `soak_soft_reset.py --apply` пользователь запускает сам
   (`--dry-run` уже проверен, ничего не менял).
2. Повторный проход Telegram идёт порциями `TG_SYNC_CHUNK_MESSAGES=200` на канал за тик
   (`TG_SYNC_MINUTES=30`), с паузами `TG_DELAY_MIN/MAX=2–5 с` и под `telegram.lock`:
   канал с 12107 сообщениями полностью перечитается ≈ за 30.5 ч, за 4 часа каждый канал
   перечитает до 1600 самых старых сообщений; дедуп по `documents`/`unique_ids`/sha256/
   `file_unique_id` не сбрасывается — дублей нет.
3. `recheck-all` переименовывает только детерминированно «подрезаемые» заголовки;
   20 коротких заголовков (`UGO01`, `КП 1`, …) остаются `needs_rename` (без порчи данных).
4. LLM/Vision в `recheck-all` строго в остатке дневной квоты (`text_calls=74/800`,
   `vision_calls=122/300` на момент проверки); сброс `moderation_note LIKE 'AI Vision:%'`
   открывает повторный Vision-аудит только в пределах квоты.
5. Сырые логи — в `docs/soak_logs/` (`.gitignore`); итоговый аналитический отчёт — отдельно
   в `docs/SOAK_TEST_REPORT.md`.

## 2026-12-17 — Пакет H: глобальный автономный поиск источников (TG-каналы, сайты/Я.Диск, GitLab, ретро-проход) и автопилот всех типов

Ветка `feature/scraper`. Миграций **нет**; живой `.env` не менялся (новые ключи — только в
`.env.example`/`.env.prod.example` с безопасными дефолтами); `docker compose down`/`-v` не
выполнялся, тома `pgdata`/`miniodata`/`hf_cache`/`tg_staging` не трогались;
`docker compose restart backend scraper`. Коммитов нет. Стенд: **9/9 `Up`**,
`db`/`redis` `(healthy)`, `/health/ready` **200**.

### 1. Глобальный поиск публичных Telegram-каналов
* `scraper/scraper/tg_discovery.py` (**новый**) — `run_tg_discovery()`:
  `contacts.SearchRequest(q, limit=20)` через `TelegramGateway` под существующим
  `telegram.lock` (если сессию держит `auto_tg_sync`/ручной сбор — `status=skipped`,
  `reason=telegram_lock_busy`, без ошибки); ротация пула из 11 запросов
  (`МАИ конспекты/лабы/экзамены/учебные/лекции/билеты`, `М3О/М8О/М4О/М6О МАИ`,
  `институт МАИ материалы`) по курсору в `scheduler_state.json` (≤ 4–6 запросов/тик,
  по умолчанию 5); пауза **3–5 с** между сетевыми шагами; `FloodWaitError` — немедленная
  остановка и `tg_discovery_cooldown_until = now + seconds + 60` в state-файле (повтор
  блокируется до конца cooldown); строгий фильтр `strict_tg_channel_filter` +
  `blacklist_hit`: только публичные каналы/супергруппы с `username`, не боты, чёрный
  список (`знакомств`, `анонк*`, `подслушано`, `мем*`, `спорт*`, `молодежк*`, `профком`,
  `новост*`, `барахолк*`, `работ*`/`вакансии`, `крипт*`, `ставк*`, `казино`, `18+`,
  `курсовые на заказ`, `помощь студентам за деньги`, `дипломы на заказ`, `маинчик`;
  «лабораторная работа» не отсекается) + маркер МАИ + учебные признаки (файлы `.pdf/.docx/…`,
  лекции/лабы/билеты/экзамены/конспекты/семинары/методички) по названию, описанию и
  последним 8 сообщениям (`get_messages`) → `propose_candidate("telegram", …)` с
  `preview_meta` (`files`, `sample_files`, `matched_markers`, `description`,
  `subscribers`, `evidence`, `sample_has_files`).

### 2. Активный веб-поиск (DuckDuckGo + GitLab + Я.Диск + `t.me`)
* `scraper/scraper/web_discovery.py` (**новый**) — `run_web_discovery()`: HTML-поиск
  DuckDuckGo (`html.duckduckgo.com/html/`, разбор `result__a`/`result-link` с
  декодированием `uddg=`-редиректов), публичный GitLab (`/api/v4/projects?search=`,
  без токена) как дополнительный источник; ротация 9 запросов (учебные сайты,
  `site:mai.ru …`, `site:disk.yandex.ru "МАИ" …`, `site:yadi.sk "МАИ"`,
  `site:t.me "МАИ" …`); пауза 2–4 с; таймаут 15 с; все запросы через
  `fetching.make_client` (TLS `certifi + Минцифры`, без `verify=False`).
  `403/429/202`/капча → мягкий `status=rate_limited` без ретраев; GitLab при этом
  проверяется независимо. `is_blocked_web_domain` + `strict_web_filter`: чёрный список
  (`vk.com`, `ok.ru`, `dzen.ru`, `habr.com`, `youtube.com`, `avito.ru`, `hh.ru`,
  `wikipedia.org`, `author24.*`, `studwork.*`, `vse-sdal.*`, `homework.*`, `napishem.*`,
  `zachet.*`, `studopedia.*`, `studfile.net`, `infourok.ru`, `multiurok.ru`,
  `nsportal.ru`, `cyberleninka.ru`, новостные сайты, app stores), SSRF
  (`ssrf.url_is_forbidden`), прямые файлы (`/upload/iblock/`, расширения) и `/login`-пути;
  хосты уже подключённых источников пропускаются (`known_source_hosts`). Живые проверки:
  сайт — `fetch_page` + маркеры МАИ + учебные слова в HTML/заголовке (без редиректа на
  логин/404); `t.me/<handle>` — веб-превью `t.me/s/<handle>` (нулевая нагрузка на
  Telethon, тот же строгий фильтр канала); Я.Диск — `GET` публичной страницы + листинг
  `cloud-api.yandex.net` (`resolve_folder`), маркеры МАИ в названии/путях/файлах.
  Маршрутизация `discovery.classify_discovery_url`: `t.me/...` → `telegram`,
  `disk.yandex.ru/d/...` / `yadi.sk/d/...` → `cloud_folder`, `github.com/...` → `github`,
  прочее → `website`.
* `scraper/scraper/discovery.py` — починен импорт `urlsplit` (латентный `NameError` в
  `classify_external_url`), функция расширена `telegram`/`github`, добавлен
  `classify_discovery_url`, `run_discovery_tick(include_tg=, include_web=)`;
  `_FOREIGN_NOISE_RE` дополнен `мирэа` (ложный положительный «РТУ МИРЭА» в GitLab).

### 3. Ретро-проход по уже собранной базе
* `scraper/scraper/retro_discover.py` (**новый**) — `run_retro_discover(apply=False|True)`:
  батчами (только чтение) сканирует `materials` (title/description),
  `scraped_items_queue` (title/url/file_url/payload), первые `document_chunks` на
  URL; README (и до 2 корневых `.md`) активных GitHub-репозиториев из `seed_repos`
  (GitHub API с `GITHUB_TOKEN`, ETag-кэш `.state/retro_discover_etags.json`, лимит
  запросов/репозиториев, `403/429` → `rate_limited`); те же строгие фильтры + дедуп по
  нормализованному identifier → `propose_candidate` (идемпотентно); `--dry-run`
  по умолчанию, `--apply` включает живую проверку ссылок. CLI:
  `python -m scraper retro-discover [--dry-run|--apply] [--max-repos N] [--max-rows N]
  [--max-candidates N] [--no-github]`.

### 4. Подключение Я.Диска к реальному сбору (все типы источников)
* `scraper/scraper/adapters/yandex_disk.py` (**новый**) — `run_yandex_source()`: листинг
  публичной папки (`tg.cloud.yandex.resolve_folder`), дедуп по `md5`/`sha256` из
  метаданных ДО скачивания, SSRF-проверка ссылки, лимит файлов за прогон
  (`max_files_per_run`), ingest в библиотеку; `crawler.run_source` роутит
  `adapter_name='yandex_disk'` сюда (иначе источник писался бы как `universal`-сайт).
* `backend/app/services/source_commands.py` — `is_yandex_public_link`,
  `add_cloud_folder_source` (`web_sources` с `adapter_name='yandex_disk'`,
  `source_type='edu_archive'`, `is_active=true`, `run_requested_at=now` → сразу в
  `due_sources`); `approve_discovered_source` маршрутизирует `cloud_folder` туда,
  `website` — в `add_site_source`, `telegram` — в `add_tg_source` (YAML `approved`,
  который читает `auto_tg_sync`), `github` — в `seed_repos`.
* `backend/app/services/discovery_autopilot.py` — `_find_web_source` сопоставляет
  источники точно (нормализованный `base_url` / `seed_urls` / `name="Сайт: <host>"`), а
  не по общему хосту (несколько папок Я.Диска больше не путаются); `_check_site_availability`:
  TLS-бандл `tls_ca.verify_value(None)`, ручные редиректы с SSRF-проверкой на каждом хопе,
  отказ на `/login`, для Я.Диска — листинг `cloud-api.yandex.net` вместо SPA-заглушки;
  approve по HTTP-проверке ужесточён (маркеры МАИ или кириллица+учебные слова);
  `_FOREIGN_NOISE_RE` дополнен `мирэа`; post-check отключает неэффективные источники
  всех четырёх типов (`github`/`telegram`/`website`/`cloud_folder`).

### 5. Планировщик, настройки, CLI, health
* `scraper/scraper/scheduler.py` — `maybe_run_tg_discovery` / `maybe_run_web_discovery`
  (интервалы `TG_DISCOVERY_INTERVAL_HOURS=24`, `WEB_DISCOVERY_INTERVAL_HOURS=24`,
  флаги `TG_DISCOVERY_ENABLED`/`WEB_DISCOVERY_ENABLED`); маркер интервала двигается
  только при `status=ok` (при `rate_limited`/занятом lock/FloodWait — повтор на следующем
  тике, cooldown соблюдается); вызовы добавлены в цикл `_tick_locked` с проверкой
  `SCRAPER_TICK_BUDGET_SECONDS`; в `/health` — `last_tg_discovery_at/status/summary`,
  `last_web_discovery_at/status/summary`, `tg_discovery_cooldown_until`.
* `scraper/scraper/settings.py` — `TG_DISCOVERY_ENABLED=true`,
  `TG_DISCOVERY_INTERVAL_HOURS=24`, `TG_DISCOVERY_MAX_QUERIES=5`,
  `WEB_DISCOVERY_ENABLED=true`, `WEB_DISCOVERY_INTERVAL_HOURS=24`,
  `WEB_DISCOVERY_MAX_QUERIES=5`, `WEB_DISCOVERY_GITLAB_ENABLED=true`.
* `scraper/scraper/__main__.py` — CLI `web-discovery [--dry-run] [--max-queries N]
  [--queries "a|b"] [--no-verify]`, `tg-discovery [--dry-run] [--max-queries N]`,
  `retro-discover [--dry-run|--apply] [--max-repos N] [--max-rows N] [--max-candidates N]`.
* `.env.example`, `.env.prod.example` — блок «Пакет H» (живой `.env` не редактировался).
* `docs/02_MODULES_OVERVIEW.md` — новые модули `tg_discovery.py`, `web_discovery.py`,
  `retro_discover.py`, `adapters/yandex_disk.py`, расширения `discovery.py`/`scheduler.py`.

### 6. Тесты и живой прогон (факт)
* `scraper/tests/test_packh_global_discovery.py` (**новый**, 13 тестов): моки Telethon
  `SearchRequest`/`GetFullChannel`/`get_messages` — отсев «Анонки МАИ»/«Курсовые на заказ»/
  ботов/личных аккаунтов/known+blacklisted, пропуск учебного канала, паузы 3–5 с;
  `FloodWaitError` → `tg_discovery_cooldown_until = now+420+60` и пропуск до cooldown;
  уважение `telegram.lock` (`telegram_lock_busy`); веб: `uddg=`-редиректы, мягкий
  `rate_limited` (429/202/капча), блок-лист (`author24`, `studwork`, `vk.com`, …), SSRF
  (`127.0.0.1`/`10.0.0.5`/`169.254.169.254`), маршрутизация `t.me`→telegram /
  `disk.yandex.ru/d`→cloud_folder / GitLab→website и проверка превью; ретро:
  извлечение/дедупликация ссылок и строгие фильтры; роутинг `adapter_name='yandex_disk'`
  в `crawler.run_source`; гейты планировщика (интервал 24 ч, cooldown).
* `backend/tests/test_packh_autopilot_all_types.py` (**новый**, 4 проверки):
  `evaluate_candidate` для `github`/`telegram`/`website`/`cloud_folder`; `_disable_auto_source`
  для всех типов (github — удаление из `seed_repos`, telegram — вырезание `@handle` из YAML,
  website/cloud — `is_active=false`); `add_tg_source` пишет YAML `approved`; живой сценарий
  `post_check_auto_sources` (dry-run + apply) на временных источниках всех типов с очисткой;
  `approve_discovered_source`: `cloud_folder` → `adapter_name='yandex_disk'` + `is_active`,
  `website` → `universal` с `seed_urls`.
* `scraper pytest tests -q` (изолированный state) — **550 passed in 11.04s** (+13).
* backend: `test_packh_autopilot_all_types` **OK (4)**, `test_packf_autopilot` **OK (8)**,
  `test_discovery_pack_d` **OK (35)**, `test_discovery_approve` **OK (10)**,
  `test_packe_redteam` **OK (9)**, `test_prod_architecture` **OK (5)**,
  `compileall` exit 0.
* Живой `retro-discover --dry-run` (10 README): `materials=1`, `queue=849`, `chunks=146`,
  `urls_found=1150` (`website=1147`, `cloud_folder=3`), GitHub: запросов 21/20
  (`not_modified=8` на повторе — ETag-кэш работает), отсев: `known_domain=896`,
  `no_mai_markers=114`, `file_url=69`, `blocked_domain=32`, … → 3 сайта-кандидата
  (`preduniversariy.mai.ru`, `www.mai.kaf801.ru/files.php`, `my.mai.ru`); `--apply`:
  все 3 отклонены живой проверкой (`verify:no_edu_markers` ×2, `verify:fetch_failed` ×1) —
  мусор в `discovered_sources` не попал.
* Живой `web-discovery --max-queries 3`: DuckDuckGo из IP контейнера отдаёт **HTTP 202**
  (anti-bot) → `status=rate_limited`, 0 ретраев; GitLab `search=МАИ` → 10 проектов,
  строгий фильтр → 3 кандидата (`gitlab.com/lambdait/mai-schedule-vk`,
  `sgmuwa-group/.../teoriya-prinyatiya-resheniy`, `oldkroll/trpis_project`).
* Живой `tg-discovery --max-queries 2` (реальный Telethon): `status=ok`, `queries=2`,
  `found=10`, `previews=8`, `proposed=1` (`@calmobiro` «Конспекты МАИ»),
  `skipped={no_mai_markers:7, known:1, preview_limit:1}`, **FloodWait нет, Traceback нет**.
  Повтор через `scheduler.maybe_run_tg_discovery` (2 запроса): `status=ok`, `found=3`,
  `previews=2`, `proposed=0`; `/health` скрапера: `last_tg_discovery_status=ok`,
  `last_web_discovery_status=rate_limited` (маркер интервала не сдвинут),
  `tg_discovery_cooldown_until=null`.
* `auto_decide_discovered --apply --ai-calls 5`: 4 кандидата → **approve 3**
  (`auto:borderline_heuristic`: `@calmobiro`, `gitlab.com/lambdait/mai-schedule-vk`,
  `gitlab.com/OldKroll/trpis_project`), **reject 1** (`auto:filter`, `foreign_false_positive`
  — РТУ МИРЭА), **`ai_calls=0`** (DeepSeek не тратился); post-check: проверено 33,
  отключено 0 (`too_early`). Реальные эффекты: `web_sources #401 «Сайт: gitlab.com»`
  (`universal`, `is_active=true`, `run_requested_at`, `seed_urls` = 2 проекта), запись
  `@calmobiro` в `scraper/seed/tg_channels.yaml` (`approved`), 3 задачи в
  `scraper:sync_requests`. Итог `SELECT source_type, status, decided_by, count(*) …`:
  `github approved auto:high_confidence 29`, `github approved auto:borderline_heuristic 1`,
  `github rejected auto:filter 8`, `github rejected auto:borderline_ai 2`,
  `telegram approved auto:borderline_heuristic 1`,
  `website approved auto:borderline_heuristic 2`, `website rejected auto:filter 1`.
* Живой стенд: 9/9 `Up`, `db`/`redis` `(healthy)`, `/health/ready` 200; логи
  backend/scraper за окно проверки — 0 `Traceback`/`| ERROR`/`| CRITICAL`.

## 2026-12-16 — Пакет G: финальная продуктовая полировка перед боевым VPS (OG-превью, отзывы на сайте, favicon/футер/«Поделиться», Telegram-бот, аудит localhost)

Ветка `feature/scraper`. Миграций **нет**; живой `.env` не менялся; `docker compose down`/
`-v` не выполнялся, тома `pgdata`/`miniodata`/`hf_cache`/`tg_staging` не трогались;
`docker compose restart backend`, `frontend` пересоздан (`up -d --no-deps frontend` — применён
passthrough env `VITE_*`), `caddy validate` — `Valid configuration`. Коммитов нет.

### 1. OpenGraph-превью ссылок для мессенджеров (backend + Caddy)
* `backend/app/routers/og.py` (**новый**) — префикс `/og`, только чтение, `HTMLResponse`:
  `GET /og/default` (общее превью «STUDENT DUMP — база знаний студентов МАИ» + счётчики
  approved-материалов и преподавателей + абсолютный `og:image`),
  `GET /og/m/{material_id}` (`og:title` = название, `og:description` = предмет · институт ·
  тип · краткое описание, `og:type="article"`),
  `GET /og/teachers/{teacher_id}` (ФИО, институт/кафедра, до 3 предметов, средний рейтинг
  по approved-отзывам и их число, стиль; `og:type="profile"`),
  `GET /og/forum/{thread_id}` (заголовок ветки + начало первого approved-поста + «ответов: N»).
  Все строки экранируются `html.escape(..., quote=True)`; `pending`/`rejected`/несуществующие
  id → нейтральный общий шаблон без названия записи; контакты/e-mail маскируются
  `mask_contacts` (в `og:description` e-mail не попадает никогда); `og:url` строится от
  `PUBLIC_WEB_URL` (если он не localhost) или от `Host`/`X-Forwarded-Proto` запроса (Caddy) —
  зашитого `localhost` в коде нет; `twitter:card="summary"`, `Cache-Control: public, max-age=300`.
* `backend/app/main.py` — `app.include_router(og.router)`.
* `deploy/Caddyfile` — 4 блока `handle` с матчем `User-Agent`
  (`TelegramBot|WhatsApp|vkShare|Discordbot|Twitterbot|facebookexternalhit|Slackbot`) и
  `path_regexp` (`^/m/\d+$`, `^/teachers/\d+$`, `^/forum/\d+$`, `/`) → `rewrite * /og{path}` /
  `/og/default` → `reverse_proxy backend:8000` (XFF перезаписывается `{remote_host}`);
  обычные браузеры по-прежнему получают SPA.
* `backend/tests/test_packg_og.py` (**новый**) — живой прогон: реальные approved материал и
  преподаватель, общее превью, `pending`/`rejected`/несуществующие id без утечки названия,
  экранирование `<script>&"`, маска e-mail в материале/преподавателе/ветке, `pending`-ветка
  и `pending`-пост скрыты, `og:url` от `Host: dump.example.com` + `X-Forwarded-Proto: https`
  = `https://dump.example.com/m/{id}`; статическая проверка `deploy/Caddyfile` (SKIP внутри
  контейнера — корень репозитория не смонтирован); полная уборка созданных записей.

### 2. Форма отзыва на сайте (паритет с ботом F2)
* `frontend/src/api.ts` — `TeacherReviewInput` + `createTeacherReview(teacherId, {rating, text})`
  → `POST /teachers/{id}/reviews` (тот же JSON-контракт, что у `bot_routers/teachers.py`).
* `frontend/src/pages/TeacherDetailPage.tsx` — форма «Оставить отзыв» в блоке «Отзывы студентов»:
  выбор оценки 1–5, текст (5…2000, счётчик), кнопка «Отправить»; `201` → toast «Отзыв
  опубликован» + отзыв сразу в списке и `reviews_count +1`; `409` → «Вы уже оставляли отзыв
  этому преподавателю»; `422` → текст причины цензуры/валидации; `429` → «Слишком много
  запросов, попробуйте позже»; прочие ошибки — сообщением под формой.
* `frontend/src/lib/labels.ts` — `reviewSourceMeta`: `bot:review` → бейдж «сайт / бот»;
  ссылка «открыть» у отзыва рисуется только для `http(s)`-источника.

### 3. «Последняя миля» интерфейса
* `frontend/public/favicon.svg` (**новый**) — векторный бейдж `SD` (тёмная панель, неоновая
  рамка `#38BDF8→#075CFF`, дельта-крыло МАИ); подключён в `index.html` (`icon`,
  `apple-touch-icon`).
* `frontend/index.html` — русский `<title>` «STUDENT DUMP — База знаний студентов МАИ»,
  `meta description`, `theme-color`, базовые `og:*` + `twitter:*`.
* `frontend/src/lib/usePageTitle.ts` (**новый**) — `document.title` вида «Страница · STUDENT
  DUMP» (сброс на дефолт при размонтировании); подключён на Главной, Дереве МАИ, Библиотеке,
  Преподавателях, ИИ-поиске, Форуме, карточках материала/преподавателя/ветки, а также
  Загрузке, Кабинете, новой теме и 404.
* `frontend/src/components/ShareButton.tsx` (**новый**) — «Поделиться»: копирует
  `window.location.href` через Clipboard API, fallback `textarea`+`execCommand` для HTTP,
  toast «Ссылка скопирована»; добавлен в карточки материала (`/m/:id`), преподавателя
  (`/teachers/:id`) и ветки форума (`/forum/:id`).
* `frontend/src/components/LegalModal.tsx` (**новый**) — окно «Правила и правообладателям»
  (UGC-дисклеймер, как пожаловаться, удаление ПДн, обращения правообладателей, контакты из
  `VITE_CONTACT_URL`/`VITE_TG_BOT_URL`); футер `App.tsx` — неброский дисклеймер «неофициальная
  площадка… не является официальным ресурсом МАИ», кнопки «Правила и правообладателям»,
  «Сообщить о баге» и ссылка «Telegram-бот» (если задана).
* `frontend/src/lib/env.ts` (**новый**) — `TG_BOT_URL`/`CONTACT_URL` из `VITE_TG_BOT_URL`/
  `VITE_CONTACT_URL` (пусто/некорректно → пустая строка, блок не рендерится);
  `frontend/src/vite-env.d.ts` — типы `ImportMetaEnv`.
* `frontend/src/pages/HomePage.tsx` — кнопка «Telegram-бот» в блоке действий героя (если
  задана `VITE_TG_BOT_URL`).
* Пустые состояния: `LibraryPage` («Спросить ИИ-поиск» с текущим запросом + «Загрузить
  конспект»), `TeachersPage` («Спросить ИИ-поиск» + «Открыть дерево МАИ»), `ForumPage`
  («Создать первую тему» + «Спросить ИИ-поиск»).

### 4. Конфиги, переменные и документация
* `.env.example` — блок «Пакет G»: `PUBLIC_WEB_URL` (дев-дефолт `http://localhost:5173`),
  `VITE_TG_BOT_URL`, `VITE_CONTACT_URL` (пустые, с комментариями).
* `.env.prod.example` — `PUBLIC_WEB_URL`/`CORS_ORIGINS` отмечены обязательными; добавлены
  `VITE_TG_BOT_URL`, `VITE_CONTACT_URL` (переменные сборки Vite).
* `docker-compose.yml` — `frontend.environment` с passthrough `VITE_TG_BOT_URL`/
  `VITE_CONTACT_URL`; `docker-compose.prod.yml` — `proxy.build.args` для `VITE_*` и
  `${PUBLIC_WEB_URL:?…}`/`${CORS_ORIGINS:?…}` в `backend`/`bot` (вместо дефолта
  `http://localhost` — прод без публичного URL не стартует);
  `frontend/Dockerfile.prod` — `ARG`/`ENV` для `VITE_*` до `npm run build`.
* `docs/06_PROD_DEPLOY.md` — таблица `.env.prod` (+`VITE_*`), новый §3.1 «OpenGraph-превью
  ссылок» с `curl -A TelegramBot`, §6 — прод-ссылки и OG-замечания.

### 5. Тесты и верификация (факт)
* `backend/tests/test_packg_og.py` — **ИТОГ: OK (2 проверок)** (`og_live` — 40+ внутренних
  утверждений; `caddyfile_routes` — SKIP в контейнере, Caddyfile проверен `caddy validate`).
* Регрессия: `test_packf2_bot_parity` **OK (42)**, `test_censorship` **OK (14)**,
  `test_packe_redteam` **OK (9)**, `test_prod_architecture` **OK (5)**, `compileall` exit 0.
* `frontend npm run build` — `tsc` 0 ошибок, `✓ built in 45.78s`, JS 412.37 kB / gzip 116.44 kB,
  CSS 40.17 kB / gzip 8.29 kB; отдельная сборка с `VITE_TG_BOT_URL`/`VITE_CONTACT_URL` —
  URL попадают в бандл.
* `caddy validate` — `Valid configuration`; `docker compose config -q` (dev) exit 0;
  прод-compose с временным `.env.prod` — exit 0, без `PUBLIC_WEB_URL`/`CORS_ORIGINS` —
  явная ошибка интерполяции (временные файлы удалены).
* Playwright (dev 5173): 0 JS-ошибок (только ожидаемые сетевые 409/422 от негативных
  проверок формы), заголовки вкладок на всех страницах, футер, модалка «Правила»,
  «Поделиться» → toast, форма отзыва (201/409/422), пустые состояния `/library`/`/teachers`/`/forum`.
* Уборка: тестовый отзыв `QA-PackG…` удалён, `teachers.reviews_count` (319) восстановлен (2),
  тестовая ветка 104 удалена, `rl:*` в Redis — 0.

## 2026-12-16 — Пакет F2: Telegram-бот — карманный двойник сайта

Ветка `feature/scraper`. Миграций **нет**; живой `.env` не менялся (новые переменные с
безопасными дефолтами: `BOT_AI_RATE_PER_MINUTE=5`, `review_rate_per_token_hour=5`,
`review_rate_per_ip_hour=20`, `review_rate_per_day=100`); `docker compose down` не
выполнялся, тома `pgdata`/`miniodata`/`hf_cache`/`tg_staging` не трогались;
`docker compose restart backend bot`. Коммитов нет.

### 1. Модульная архитектура бота (`backend/app/bot_routers/`)
* `bot_routers/__init__.py` — пакет разделов-роутеров (`aiogram.Router`), без импорта `bot.py`.
* `bot_routers/common.py` (**новый**) — HTTP-клиент к `backend` с детерминированным клиентом
  Telegram-пользователя (`anon_token` = `tg + sha256("telegram-bot:{id}")[:40]`,
  `X-TG-User-Id`, `X-Forwarded-For` = псевдо-IP `198.18.x.y`, чтобы per-IP лимиты разных
  студентов не смешивались), `esc`/`clip`/`clip_field`/`split_html_safe` (≤ 4096),
  `btn` (проверка `callback_data` ≤ 64 байт), `safe_edit` (игнор `message is not modified`),
  `answer_callback`, `pager_custom`, `get_main_keyboard` (4×2), `BOT_COMMANDS`, роутер
  `cb:menu`/`cb:noop`.
* `bot_routers/tree.py` (**новый**) — «🌳 Дерево МАИ»: институты → группы/курс (пагинация,
  поиск по шифру `tr:gq:` через FSM) → предметы группы → карточка предмета → материалы
  (`tr:sm:`) и преподаватели (`tr:st:`); прямой путь «📚 Предметы института»
  (`/tree/institutes/{id}/subjects`); кнопка «⚡ Моя группа» из профиля.
* `bot_routers/library.py` (**новый**) — «📚 Библиотека»: фильтры институт/предмет
  (`/directory/subjects?with_materials=true`, ~76 предметов), тип, текстовый поиск;
  пагинация; карточка материала `mt:<id>`; **скачивание файла прямо в чат**
  (`/materials/download/{key}`, ≤ 45 МБ → `BufferedInputFile`+`send_document`, больше →
  ссылка `/api/materials/download/...` и `/m/<id>`); избранное (`mt:f:`); жалоба
  (`mt:r:`/`mt:rp:` → `POST /reports`, авто-триаж Пакета F1); TTL-кэш справочников 120 c.
* `bot_routers/teachers.py` (**новый**) — «👨‍🏫 Преподаватели»: поиск по фамилии и по
  институту/предмету (пагинация), карточка (кафедра/институт/предметы/средняя оценка),
  отзывы (`approved`, без e-mail/телефонов), материалы преподавателя, сценарий
  «✍️ Оставить отзыв» (оценка 1–5 → текст → `POST /teachers/{id}/reviews`; 422/429 в чат).
* `bot_routers/ai_search.py` (**новый**) — «🤖 ИИ-поиск»: `/ai вопрос` и интерактивный
  режим, `guard_bot_query` до сети (0 вызовов LLM на запрещённый запрос), `ChatThrottle`
  (`BOT_AI_RATE_PER_MINUTE=5`), `GET /search/ai` с таймаутом 180 c, безопасный HTML,
  разбивка длинного ответа ≤ 4000, кнопки источников `mt:<id>` и преподавателей
  `tc:v:<id>`, обработка 429 с `Retry-After`.
* `bot_routers/forum.py` (**новый**) — «💬 Форум»: ветки (`/threads`), ветка с ответами
  (`/threads/{id}`), создание ветки (заголовок → текст) и ответа (`POST /threads`,
  `POST /threads/{id}/posts`); мат/сокращатель → 422 в чат (автопилот `forum_moderation` F1).
* `bot_routers/cabinet.py` (**новый**) — «🎓 Кабинет»: профиль и избранное по cookie
  `anon_token` (`/me/profile`, `/me/favorites`), выбор/смена группы (поиск по шифру +
  выбор по институту), «⭐ Моё избранное» (пагинация, открытие карточки, удаление),
  «📚 Материалы моей группы» (1 клик → предметы группы).
* `bot.py`: постоянное нижнее меню (4 ряда), команды меню Telegram
  (`setup_bot_commands`/`BOT_COMMANDS_LIST`, вызов в `on_startup`), `/cancel`, `/upload`,
  диспетчер кнопок меню в **любом** FSM-состоянии (`state.clear()` до открытия раздела),
  команды разделов объявлены и на `dp` (собственные хэндлеры `Dispatcher` приоритетнее
  подключённых роутеров — иначе `/tree`… перехватывал `unknown_command`), быстрые кнопки
  `1`–`5` (`mt:<id>`) в текстовой выдаче поиска; админ-команды (`/discover`, `/mod`,
  `/reports`, `/add_*`) сохранены; `_user_cookie` использует тот же детерминированный токен.
* `services/tg_upload_flow.py`: статус `pending` — «принято на автоматическую проверку
  (модерацию) — материал появится в библиотеке сразу после авто-аудита» (без «ручного
  одобрения админом»).
* `routers/teachers.py` + `schemas_knowledge.py` + `services/rate_limit.py` + `config.py`:
  новый `POST /teachers/{id}/reviews` (201): цензура (мат/жёсткий блок → 422), `mask_contacts`,
  дедуп по `review_hash` (409), `review_rate_limiter` (namespace `review`: 5/час на
  пользователя, 20/час на IP, 100/сутки), `teacher_reviews.moderation_status='approved'`,
  инкремент `teachers.reviews_count`.

### 2. Тесты и верификация
* `backend/tests/test_packf2_bot_parity.py` (**новый**, 42 проверки): живой `Dispatcher` +
  `FakeSession` + живой `backend`; `/start`/меню/`set_my_commands`; дерево; библиотека
  (`with_materials=true`, пагинация, карточка, реальное скачивание в `send_document`,
  fallback >45 МБ, жалоба); ИИ-поиск (запрещённый запрос = 0 вызовов, мок ответа с
  кнопками, 429); преподаватели (карточка, отзывы без e-mail, мат → 422, публикация);
  форум (ветка/ответ, мат и `bit.ly` → 422); кабинет (группа, избранное, изоляция
  2-го пользователя); переключение разделов из активного FSM; HTML-безопасность на
  `<>&`; все `callback_data` ≤ 64 байт и тексты ≤ 4096; очистка БД/Redis/профилей.
* `backend/tests/test_packe_bot_live.py`: перед проверкой `/discover` временно создаёт
  2 кандидата `discovered_sources`, если автопилот F1 уже разобрал очередь (удаляются
  в конце, `qa_seeded_candidates_cleanup`) — иначе проверка рендера карточек падала
  на пустой очереди.

## 2026-12-16 — Пакет F1: полная автоматизация, баги библиотеки, эксплуатационные хвосты

Ветка `feature/scraper`. Миграций **нет**. Живой `.env` не менялся (только `.env.example` —
6 новых переменных с безопасными дефолтами), `docker compose down`/пересоздание не выполнялись,
тома `pgdata`/`miniodata`/`hf_cache`/`tg_staging` не трогались;
`docker compose restart backend worker worker-bulk bot scraper`. Коммитов нет.

### 1. Двухступенчатый автопилот источников (без ручного approve в Telegram)

* `scraper/scraper/discovery.py`: строгий фильтр `strict_github_filter` (кириллица+учёба,
  шифры `М1О..М12О`/`m3o`/`m8o`, `маи`/`май`/`московский авиационный`, `mai`+учебные слова;
  жёсткий отсев иностранных ложняков `balajivis/mai-*-labs`, `Chiang Mai University` и т.п.);
  лимит `MAX_REPOS_PER_AUTHOR=4` (env `GITHUB_DISCOVERY_MAX_PER_AUTHOR`), сортировка по
  звёздам/размеру; `apply_auto_decide` → `POST {backend}/internal/discovery/auto_decide`.
* `backend/app/services/discovery_autopilot.py` (**новый**): `evaluate_candidate`
  (`auto:filter` / `auto:high_confidence` / `auto:borderline_heuristic` /
  `auto:borderline_ai` / `wait`), `run_auto_decide`, `post_check_verdict`,
  `post_check_auto_sources` (отключение автодобавленных источников: 2+ прогона/3+ элемента
  и 0 принятых материалов либо >80% отсева → `is_active=False`, `status='rejected'`,
  `decided_by='auto:post_check_failed'`), `run_cycle`.
* `backend/app/routers/ingest.py`: `POST /internal/discovery/auto_decide` (`X-Ingest-Token`).
* `backend/app/services/source_commands.py`: `remove_handle_from_channels_yaml`,
  `remove_chat_id_from_file`; `backend/app/seeds/auto_decide_discovered.py` (**новый** CLI,
  dry-run по умолчанию, `--apply`).
* `scraper/scraper/scheduler.py`: `maybe_run_auto_decide` (интервал
  `AUTO_DECIDE_INTERVAL_MINUTES=60`; ошибка сети не двигает маркер — повтор на след. тике).
* `backend/app/config.py`: `auto_discovery_decide=True`, `auto_discovery_max_ai_calls=5`;
  `scraper/scraper/settings.py`: `github_discovery_max_per_author`, `auto_discovery_decide`,
  `auto_decide_interval_minutes`, `tick_budget_seconds`.
* `backend/app/routers/scraper_admin.py` + `schemas_knowledge.py` + `services/discovery_view.py`
  + `bot.py`: тихая сводка `🤖 Автопилот: +N источников, -M отсеяно` (без призыва `/discover`);
  `TG_DISCOVERY_DIGEST_AUTO_NOTIFY=false` по умолчанию (ручной режим — `AUTO_DISCOVERY_DECIDE=false`
  или `TG_DISCOVERY_DIGEST_AUTO_NOTIFY=true`).

### 2. Модерация без «мёртвого» `pending`: форум, UGC, жалобы

* `backend/app/services/censorship.py`: `SAFE_LINK_DOMAINS` (mai.ru, github.com, gitlab.com,
  disk.yandex.ru, yadi.sk, drive/docs.google.com, habr.com, stepik.org, wikipedia.org,
  wolframalpha.com, overleaf.com, colab.research.google.com, youtube.com, youtu.be, rutube.ru),
  `is_safe_link_host`, `classify_links` (`safe/shorteners/referral/hard/unknown`).
* `backend/app/services/forum_moderation.py` (**новый**) + `backend/app/routers/threads.py`:
  `forum_decide` — `approved` или `422` (`ForumRejected`): мат/18+/казино/нарко/фишинг →
  422; сокращатели/рефералки/инвайты → 422; белые домены → сразу `approved`; прочие внешние
  ссылки → цензура + эвристики спама + (при бюджете) короткий AI-чек (`asyncio.to_thread`).
* `backend/app/services/ugc_audit.py` (**новый**) + `backend/app/worker.py`: `audit_ugc`
  (цензура метаданных, `mask_pii` телефон/e-mail/паспорт, DeepSeek-аудит под дневным
  стоп-краном, нормализация заголовка/предмета), `_reject_ugc_material` (MinIO +
  `material_files`/чанки/phashes → `rejected`); `pending` только на время фоновой проверки;
  при исчерпанном бюджете — `pending` с пометкой и добор через autoheal.
* `scraper/scraper/autoheal.py`: `run_ugc_pending_audit` (в `fast`/`deep`), проверка остатка
  `text_calls`; `scraper/scraper/repository.py`: `ugc_pending_audit_candidates`.
* `backend/app/services/reports_service.py`: `_triage_broken_file` (проверка объектов MinIO
  `stat_object` в потоке → карантин+`auto_quarantined` либо `dismissed`), `_triage_abuse`
  (усиленная цензура/ПДн для `trash`/`other`/`pii`: hard → карантин, мат/ПДн → маскирование
  + `auto_fixed`), `_triage_pii` расширен паспортом; `triage_report` роутит новые ветки.

### 3. Баги `/library` и `CTRL K`

* `backend/app/services/title_quality.py` + `scraper/scraper/title_quality.py` (**новые**):
  `garbage_score`, `is_garbage_title`, `is_broken_title`, `is_garbage_or_broken_title`,
  `clean_broken_title` (защита от ложных срабатываний: формулы, чертежи с номерами,
  `[Фото, N стр.]`, `№6. СЛАУ: фср`).
* `scraper/scraper/classify_index.py`: `_GENERIC_ALIAS_KEYS` — общий алиас `материалы` больше
  не привязывает «Материаловедение» (причина 181 материала с «Институт №9» из топика
  «Учебные материалы»).
* `backend/app/seeds/fix_library_quality.py` (**новый** CLI, dry-run/`--apply`): применяет
  чистку (`--apply` выполнен: 3 OCR-мусора → `rejected` + MinIO, 15 переименований,
  163+1 снятие ложного «Материаловедение», 14 переназначений предмета).
* `backend/app/routers/directory.py`: `GET /directory/subjects?with_materials=true`;
  `frontend/src/api.ts`, `frontend/src/pages/LibraryPage.tsx` (фильтр библиотеки — 76
  предметов вместо 1662).
* `scraper/scraper/material_naming.py`: guard в `clean_material_fields`; `backend/app/worker.py`:
  детерминированная замена мусорного/оборванного заголовка в `_index_text`.
* `frontend/src/components/HeaderSearch.tsx`: бейдж `Ctrl K` убран (хоткей остался).

### 4. Эксплуатационные хвосты

* `scraper/scraper/scheduler.py`: `SCRAPER_TICK_BUDGET_SECONDS=600` — обход сайтов/TG в пределах
  бюджета; `_run_autoheal_tasks` и `maybe_run_auto_decide` перенесены в НАЧАЛО тика и
  выполняются также при занятом `pipeline.lock`.
* `scraper/scraper/repository.py`: `health_counters.tg_sources_active` считает TG-источники с
  `tg_chat_id` (было 0 при 6 реально обходимых каналах).
* `deploy/Caddyfile`: `header_up X-Forwarded-For {remote_host}` (перезапись на прокси);
  `backend/app/services/rate_limit.py::client_ip` — правый (последний) адрес XFF.
* `backend/Dockerfile` (prod): создаются и chown'ятся `/scraper/seed`, `/scraper/.state`
  (без этого non-root `app` не мог писать YAML/tg_chats); `scraper/Dockerfile` (prod): `/app/seed`.
* `.env.example`: `AUTO_DISCOVERY_DECIDE`, `AUTO_DISCOVERY_MAX_AI_CALLS`,
  `AUTO_DECIDE_INTERVAL_MINUTES`, `GITHUB_DISCOVERY_MAX_PER_AUTHOR`,
  `SCRAPER_TICK_BUDGET_SECONDS`, `TG_DISCOVERY_DIGEST_AUTO_NOTIFY`.

### 5. Тесты и факты прогона

* backend: `tests/test_packf_autopilot.py` (**новый**, 8 проверок) — заголовки, алиасы,
  автопилот, post-check, форум/UGC-политика (LLM на моках), XFF, non-root Dockerfile,
  живая жалоба `broken_file` (MinIO); `tests/test_censorship.py` (14 проверок — форум
  авто-политика, `bit.ly` → 422, `mai.ru` → approved); `tests/test_packe_redteam.py`
  (9 блоков — обновлён под 422/approved).
* scraper: `tests/test_subject_generic_alias.py` (**новый**, 5 тестов); полный
  `pytest tests -q` (изолированный state) — **537 passed**.
* `fix_library_quality` (dry-run→apply→dry-run): мусор 3 / renamed 15 / subject 163+1 / subject_fixed 14.
* `auto_decide_discovered`: dry-run → apply на 40 кандидатах: **approve 30** (high_confidence 29,
  borderline_heuristic 1; регистрация в `seed_repos` 18→48), **reject 10** (auto:filter 8,
  auto:borderline_ai 2), `ai_calls=2`; post-check проверено 30, отключено 0 (слишком рано).
* `backup.sh`/`restore.sh` — `bash -n` OK; фактический `pg_dump -Fc` 301 МБ + `pg_restore --list`
  (PGDMP, 56 записей TABLE) + `mc mirror` (1002.53 MiB) прошли, временные файлы удалены;
  `caddy validate` — `Valid configuration`.

## 2026-12-16 — Пакет E: боевые фиксы (роутинг бота, TLS Минцифры), сквозной QA, аудит, стресс-тест, Red-Team

Ветка `feature/scraper`. Применена миграция **`e9a4b6c2f1d3`** (`alembic upgrade head`,
`alembic current` = `e9a4b6c2f1d3 (head)`). `.env`/compose не менялись, `docker compose down`
и пересоздание контейнеров не выполнялись, тома `pgdata`/`miniodata`/`hf_cache`/`tg_staging`
не трогались; `docker compose restart backend bot worker worker-bulk scraper frontend`.
Коммитов нет. Подробный отчёт: `docs/STRESS_TEST_REPORT.md`.

### 1. Подтверждённые боевые баги

* `backend/app/bot.py`: `@dp.message(Command("discover"))` перенесён СТРОГО ВЫШЕ общего
  поиска (`handle_message`); текстовый поиск получил фильтр `F.text, ~F.text.startswith("/"),
  StateFilter(None)`; добавлен catch-all `unknown_command` (`F.text.startswith("/")`);
  FSM-хэндлеры текста (`FilterStates`/`UploadStates`/`ModerationStates`) получили
  `~F.text.startswith("/")`; чужому `chat_id` `/discover` отвечает «⛔ Команда доступна
  только администратору».
* Сертификаты Минцифры РФ: `deploy/certs/russian_trusted_{root_ca,sub_ca,ca}.pem`
  (+ копии `scraper/certs/`, `backend/certs/`); новые модули `scraper/scraper/tls_ca.py`
  и `backend/app/services/tls_ca.py` (объединённый CA-бандл `certifi` + Russian Trusted
  Root/Sub CA, кешируемый `ssl.SSLContext`, `verify_value()`, `configure_ca_env()` →
  `SSL_CERT_FILE`/`REQUESTS_CA_BUNDLE`); `fetching.make_client` → `verify_value`;
  убраны зашитые `verify=False` в `adapters/mai_sveden.py`, `mai_ppc.py`,
  `mai_schedule_structure.py`, `crawler.py` (trusted-домены); `tg/collector.py`;
  `scraper/Dockerfile` и `backend/Dockerfile` ставят PEM в системный store
  (`update-ca-certificates`); `backend/app/main.py` вызывает `configure_ca_env()`.

### 2. Новые баги, найденные и исправленные в ходе прогона

* `frontend/src/pages/LibraryPage.tsx`, `components/HeaderSearch.tsx`, `api.ts`:
  длинный запрос (>200 симв.) в поиске библиотеки давал `422` — добавлены `maxLength=200`
  и обрезка в `submitSearch`/`goToLibrary`/`getMaterials`.
* Дубли `document_chunks`: миграция `e9a4b6c2f1d3` (удаление 15 дублей у материала 2254,
  `UNIQUE INDEX uq_document_chunks_material_content_md5 (material_id, md5(content))`);
  `backend/app/worker.py` — оба `INSERT INTO document_chunks` → `ON CONFLICT DO NOTHING`.
* `backend/app/services/materials_service.py`: при исключении вставки `material_files`
  удаляются все уже загруженные в MinIO ключи (закрыт путь сирот); исторический
  сирота-объект (605 965 Б) удалён.
* NUL-байты (`\x00`) давали `500` (asyncpg DataError): `backend/app/services/text_safety.py`
  (`strip_nul`, `sanitize_query_string`, `sanitize_body`, `NulSafeModel`);
  `backend/app/main.py` — middleware `sanitize_nul_inputs` чистит query string;
  `NulSafeModel` применён к `PostCreate/ThreadCreate` (`schemas.py`), `MaterialUpdate`
  (`routers/materials.py`), `ReportResolve` (`routers/reports.py`), `AddSourceIn`
  (`routers/scraper_admin.py`), `TeacherUpdateIn/SourceCreateIn/SourceUpdateIn/
  ModerationDecisionIn/DiscoveredSourceIn` (`schemas_knowledge.py`),
  `ProfileUpdateIn/FavoriteIn` (`schemas_structure.py`); NUL-стрип в
  `ugc_pipeline._clean_text` и `reports_service.sanitize_description/_clip`.

### 3. Тесты и QA-скрипты

* `backend/tests/test_bot_routing.py` (**новый**, 25 проверок) — реальный `Dispatcher`
  aiogram: `/discover` админ/чужой/`/foobar`, обычный поиск, админ-команды, callback'и,
  FSM, лимиты рендера карточек.
* `backend/tests/test_packe_bot_live.py` (**новый**, 27 проверок) — live backend + FakeSession:
  все 40 реальных кандидатов `/discover`, админ-команды + SSRF `/add_site`, поиск/мат/
  throttle, FSM-fallback + `fsm_cancel`, UGC (документ, альбом, >20 МБ, ошибка `_send_ugc`).
* `backend/tests/test_packe_redteam.py` (**новый**, 9 блоков) — доступ 403, fuzzing без 500,
  4 контура цензуры, вредоносные UGC-файлы + EXIF, 429/`Retry-After`, SSRF approve,
  маска отзывов/карантин.
* `backend/tests/stress_qa_suite.py` (**новый**) — 25 клиентов × 3 раунда × 12 запросов +
  3×10 потоков скачивания с обрывами, `pg_stat_activity`, cgroup-память, Redis-cleanup.
* `scraper/tests/test_russian_ca.py` (**новый**, 6) + `scraper/tests/fixtures/selfsigned.pem`;
  `scraper/tests/test_packe_security.py` (**новый**, 16 — SSRF-редиректы 302 и приватные цели).

### 4. Документация

* `docs/STRESS_TEST_REPORT.md` (**новый**) — полный отчёт Пакета E.
* `docs/05_CURRENT_STATE.md` — раздел «Пакет E»; `docs/00_INDEX.md` — ссылка на отчёт.
* `.gitignore`: исключения `!deploy/certs/*.pem`, `!scraper/certs/*.pem`,
  `!backend/certs/*.pem`, `!scraper/tests/fixtures/*.pem` (публичные CA-сертификаты
  Минцифры и тестовая фикстура не должны игнорироваться `*.pem`).

## 2026-12-16 — Пакет D: единая очередь находок `discovered_sources`, полуавтомат сбора, discovery

Ветка `feature/scraper`. Применена миграция **`d8f3a1c5e7b2`** (`alembic upgrade head`,
`alembic current` = `d8f3a1c5e7b2 (head)`). `.env`/compose/Dockerfile **не менялись**,
`docker compose down` и пересоздание контейнеров не выполнялись, тома
`pgdata`/`miniodata`/`hf_cache`/`tg_staging` не трогались, коммитов нет.
Перезапущены `backend`, `bot`, `scraper` (`docker compose restart`).

### 1. БД и backend API (`discovered_sources`)

* `backend/alembic/versions/d8f3a1c5e7b2_discovered_sources_and_adaptive_state.py` (**новый**):
  таблица `discovered_sources` (`source_type` telegram|github|website|cloud_folder, уникальный
  `identifier`, `title`, `url`, `discovered_from`, JSONB `preview_meta`, `score` 0..100,
  `status` candidate|approved|rejected, `created_at`, `decided_at`, `decided_by`, CHECK +
  индексы); `web_sources.{etag, last_modified, last_new_item_at, empty_runs_count}`;
  `scraped_items_queue.file_unique_id` и `telegram_messages.file_unique_id` (+индексы).
* `backend/app/models_knowledge.py`: ORM `DiscoveredSource`, новые колонки `WebSource`/
  `ScrapedItem`/`TelegramMessage`; `schemas_knowledge.py`: `DiscoveredSourceIn/Out`,
  `DiscoveredApproveOut`, `DiscoverySummaryOut`.
* `backend/app/routers/scraper_admin.py` (`require_admin`): `GET /scraper/discovered`
  (`score DESC, created_at DESC`), `POST /scraper/discovered` (дедуп по `identifier`),
  `POST /scraper/discovered/{id}/approve` (регистрация в рабочем списке + SSRF),
  `POST /scraper/discovered/{id}/reject` (постоянный чёрный список),
  `GET /scraper/discovered/summary` (для дайджеста).
* `backend/app/services/source_commands.py`: `approve_discovered_source` — telegram →
  `add_tg_source`, github → `add_github_source`, website/cloud_folder → `add_site_source`
  (SSRF-проверка `parse_add_site`, локальные адреса → 400, статус не меняется).
* `backend/app/services/discovery_view.py` (**новый**, чистый stdlib): текст карточки,
  клавиатура (`✅ Добавить в сбор` / `❌ В чёрный список` / `⏭ Пропустить`), разбор
  `disc:<action>:<id>`, тексты результата и дайджеста.

### 2. Админ-бот (`backend/app/bot.py`, только `TG_ADMIN_CHAT_ID`)

* `/discover` — топ кандидатов `status='candidate'` с инлайн-кнопками `disc:approve|reject|skip:<id>`
  (approve → `POST /scraper/discovered/{id}/approve`, reject → `/reject`).
* Тихий дайджест: фоновая задача `discovery_digest_worker` (в `on_startup`), опрос
  `GET /scraper/discovered/summary?hours=24` раз в `TG_DISCOVERY_POLL_SECONDS` (1800 c),
  уведомление «Найдено N новых источников — откройте /discover» не чаще 1 раза в сутки
  (`TG_DISCOVERY_DIGEST_SECONDS=86400`) и только при `new_candidates > 0`.

### 3. Scraper: Telegram (`scraper/scraper/tg/`)

* `types.py`: `TgDocument.file_unique_id`, `TgMessage.{file_unique_id, reply_to_msg_id,
  fwd_from_username}`, `_file_unique_id_of`, `reply_to_msg_id_of` (игнорирует корень ветки
  форума), `fwd_from_name_of`; стикеры/голосовые/кружки/видео/GIF по-прежнему `media skipped`.
* `harvester.py`: дедуп по `file_unique_id` ДО `GetFileRequest` (память `Deduper.unique_ids`
  + `repository.find_queue_by_unique_id`), метрики `skipped_dup_unique_id` и
  `skipped_non_doc_media` (+`reject_reasons`); `build_context` подтягивает `reply_to_msg_id`
  и соседей того же автора/ветки в окне ±5 минут; чекпоинт хранит `unique_ids`;
  `file_unique_id` пишется в `scraped_items_queue` и `payload_json`; после канала —
  «снежный ком» (`discovery.scan_tg_posts`).
* `pipeline.py`: дедуп `file_unique_id` до скачивания; в очередь пишется `file_unique_id`;
  облачные папки — рекурсивный resolve, дедуп по `md5`/`sha256` из метаданных Я.Диска ДО
  скачивания, `folder_path` как подсказка названия; `propose_external_links` и
  `propose_yandex_folder` → `discovered_sources`.


### 4. Scraper: облако, GitHub, сайты, планировщик

* `tg/cloud/yandex.py`: `resolve_folder` — рекурсивный BFS по публичному API
  (`limit=200`, глубина ≤ 4, ≤ 40 файлов, лимит размера, учебные расширения), метаданные
  `md5`/`sha256`/`size` в `CloudFile`, `folder_path`; `cloud/__init__.py` пробрасывает
  лимиты; `cloud/stream.py` — SSRF-проверка хоста.
* `adapters/github_mai.py`: `GithubApi.get_json_conditional` (`If-None-Match` → 304,
  `X-RateLimit-Remaining=0` → мягкая пауза), `build_plan` пропускает неизменённые репо
  (`not_modified`, `meta_etag` в кэше), мусорные каталоги `target/vendor/out/obj/bin/coverage`,
  `update_source_state(..., new_items=...)`.
* `ssrf.py` (**новый**, stdlib), `site_filter.py` (**новый**): deny `/news/`, `/priem/`,
  `/admission/`, `/events/`, `/press/`, `/vacancies/`, `/login`, `/auth`, `/search`, `/tag/`;
  boost `/study/`, `/method/`, `/labs/`, `/materials/`, `/files/`, `/kaf/`, `/edu/`, `/ucheb/`.
* `fetching.py`: `make_client(follow_redirects=False)`, `fetch_page` с SSRF на каждом хопе,
  условными запросами (`etag`/`last_modified` → `304`), `fetch_sitemap_urls`/`parse_sitemap_locations`.
* `extract/attachments.py`: ручные редиректы + SSRF-проверка каждого хопа.
* `crawler.py`: sitemap.xml → приоритетная очередь BFS, URL-фильтр до загрузки, `304 Not
  Modified` без перекачки/парсинга, `update_source_state(new_items=...)`, внешние площадки
  (telegra.ph/Google Sites/Notion) → `discovered_sources`.
* `discovery.py` (**новый**, stdlib+адаптеры): `normalize_identifier`, `marker_hits`,
  `looks_like_spam` (через `censorship.check_text`), `score_candidate`, `propose_candidate`
  (дедуп/blacklist/approved), `scan_text_for_channels`/`scan_tg_posts`, `classify_external_url`,
  `propose_external_links`, `propose_yandex_folder`, `run_github_discovery` (+`author_public_repos`,
  `propose_github_candidates`), `run_discovery_tick`.
* `scheduler.py`: `adaptive_interval_hours` (10 пустых прогонов или >30 дней тишины → 168 ч),
  `maybe_run_discovery` (раз в `DISCOVERY_INTERVAL_HOURS=24`, в общем цикле задач),
  порционный бэкфилл TG (`min(TG_SYNC_MAX_MESSAGES, TG_SYNC_CHUNK_MESSAGES=200)`).
* `repository.py`: `due_sources` с адаптивным интервалом, `update_source_state(new_items,
  etag, last_modified)`, `find_queue_by_unique_id`, CRUD `discovered_sources`
  (`insert_discovered_source`, `list_discovered_sources`, `decide_discovered_source`,
  `count_new_discovered_sources`, `discovered_identifiers_by_status`, `known_source_identifiers`).
* `settings.py`: `TG_SYNC_CHUNK_MESSAGES=200`, `DISCOVERY_ENABLED=true`,
  `DISCOVERY_INTERVAL_HOURS=24`, `GITHUB_DISCOVERY_MAX_REPOS=20`.
* `__main__.py`: `discover [--dry-run] [--max-repos N] [--queries "a|b"] [--no-authors]`,
  `crawl-preview --url <учебный раздел> [--max-pages N] [--max-depth N] [--insecure]`
  (dry-run без записи в БД/MinIO).

### 5. Тесты

* `scraper/tests/test_pack_d_discovered_sources.py`, `test_pack_d_telegram.py`,
  `test_pack_d_yandex.py`, `test_pack_d_github.py`, `test_pack_d_ssrf_filter.py`,
  `test_pack_d_crawler.py`, `test_pack_d_scheduler.py` (**новые**).
* `backend/tests/test_discovery_pack_d.py`, `test_discovery_approve.py` (**новые**).
* Обновлены ожидания существующих тестов под новую политику: `test_streaming_limit.py`
  (`allow_local_domains=True` для локального тестового сервера), `test_tg_auto_sync.py`
  (порционный бэкфилл 200 сообщений/тик).

## 2026-12-16 — Фаза 25: Пакет C — 4-контурная цензура и контент-модерация, дочистка дерева

Ветка `feature/scraper`. Применена миграция **`e5c2a9f7d1b3`** (`alembic upgrade head`).
`.env`/compose/Dockerfile не менялись, `docker compose down`/пересоздание не выполнялись, тома
`pgdata`/`miniodata`/`hf_cache`/`tg_staging` не трогались, коммитов нет. Перезапущены
`backend`, `worker`, `worker-bulk`, `bot`, `scraper` (`docker compose restart`).

### 1. Единый модуль цензуры

* `backend/app/services/censorship.py` (**новый**, чистый stdlib): категории `hard_block`
  (18+/NSFW, наркотики, экстремизм/терроризм, призывы к насилию/суициду, угрозы/доксинг,
  казино/ставки, крипто-скам, реклама-спам), `profanity` (русский + базовый английский мат),
  `spam_links` (сокращатели, рефералки, `t.me/...`-ссылки, hard-домены); нормализация
  гомоглифов (`a/e/o/p/c/x/y/k/u`), leet-цифр `0→о, 3→з, 4→ч, 6→б` в смешанных токенах,
  растягивания букв (`бллляяя`) и разделителей (`х.у.й`, `х у й`); API: `check_text`
  (`action`: `allow|mask|pending|reject`, `categories`, `matches`, `cleaned_text`),
  `censor_mask` (`[***]`), `check_parts`, `detect_jailbreak`. Корни с границами слов —
  0 ложных срабатываний на 47 контрольных обычных словах/фразах.
* `scraper/scraper/censorship.py` (**новый**) — идентичная копия для лёгкого scraper (без
  backend/ML-импортов; проверяется `scraper/tests/test_no_ml_imports.py` и тестами).

### 2. Контур 1 — форум и UGC

* Миграция `e5c2a9f7d1b3_censorship_moderation_fields.py` (**новый**): `threads.moderation_status`,
  `posts.moderation_status`, `teacher_reviews.moderation_status` (`String(16)`, default
  `approved`, CHECK `pending|approved|rejected`, индексы).
* `backend/app/models.py`, `models_knowledge.py`, `schemas.py` — поля `moderation_status`.
* `backend/app/routers/threads.py`: `POST /threads` и `POST /threads/{id}/posts` →
  `422` (`REJECT_MESSAGE`) на hard_block/мат до записи в БД; подозрительные ссылки → ветка/пост
  создаются `pending`; публичные `GET /threads` и `GET /threads/{id}` фильтруют только
  `approved`; админ-ручки `GET /admin/threads/pending`, `POST /admin/threads/posts/{id}/approve|reject`,
  `POST /admin/threads/{id}/approve|reject` (`require_admin`); `main.py` подключает
  `threads.moderation_router`.
* `backend/app/services/ugc_pipeline.py`: `_check_ugc_text(title, description, teacher)` в
  начале `ingest_ugc` → `UgcRejected 422` до MinIO/БД.
* Frontend: `api.ts` (`Thread/Post.moderation_status`), `CreateThreadPage.tsx` и
  `ThreadPage.tsx` показывают toast «отправлено на модерацию» и не открывают скрытую ветку.

### 3. Контур 2 — отзывы преподавателей

* `backend/app/routers/teachers.py`, `routers/tree.py`: публичная выдача фильтрует
  `moderation_status='approved'`, `raw_text` = `censor_mask(mask_contacts(...))`;
  `scraper/scraper/pipeline/reviews.py`: новые отзывы — hard/spam не сохраняются, мат
  маскируется до `upsert`; `scraper/repository.py`: `refresh_review_stats`,
  `teacher_reviews_text`, `teachers_needing_profile` считают только `approved`.
* `backend/app/seeds/censor_teacher_reviews.py` (**новый**): dry-run 3176 → скрыть 4
  (`nsfw` 3: #651/#1436/#4017, `extremism` 1: #1758), маскировать мат 69; `--apply` →
  `approved` 3172 / `rejected` 4; повторный dry-run → 0. Жёсткий блок внутри явной цитаты
  «…»/«…» отзыв не скрывает; спам-ссылки отзыв не скрывают (маскируются `mask_contacts`).


### 4. Контур 3 — Vision и Telegram-предфильтр

* `backend/app/services/vision.py`: `VISION_SYSTEM`/`parse_vision_json` —
  `is_prohibited` + `prohibited_category` (`none|nsfw|violence|drugs|gambling_spam|extremism|politics`);
  `is_prohibited=true` принудительно ставит `is_educational=false`.
* `backend/app/worker.py`: `_vision_pdf_cover_rescue` не спасает запрещённый PDF;
  `_reject_non_educational(..., note_prefix=...)` пишет `AI Vision [CENSORED: <cat>]: <reason>`,
  удаляет `material_files`/`document_chunks`/`material_phashes`/MinIO, `scraped_items_queue`
  не трогает; `vision_meta_priority` = False при `is_prohibited`.
* `scraper/scraper/tg/harvester.py`: `censor_post`/`censor_unit` до `GetFileRequest` и до
  `ingest_file`; отсечённое → `stats.reject("censored:<category>")`, лог, `_mark_censored_queue`
  (`scraped_items_queue.moderation_status='rejected'`, `moderation_note='censored:<category>'`).

### 5. Контур 4 — `/search/ai` и бот

* `backend/app/services/search_guard.py` (**новый**): `guard_ai_query` до лимитера/БД/кэша/
  эмбеддингов/DeepSeek возвращает контрактный `AiSearchResponse` (вежливый отказ,
  `llm_provider=None`, пустые источники, `context_fallback="censored"`) — без расхода
  `text_calls` и без записи в Redis; `sanitize_ai_answer` — выходная проверка ответа LLM до
  возврата/кэша; `guard_bot_query` — отказ в боте до `GET /search` (`bot.py`).

### 6. Дочистка дерева (`backend/app/seeds/cleanup_material_tree.py`, **новый**)

* ДО (approved 1772): `subject_id IS NULL` 422, `institute_id IS NULL` 712, пустой
  `discipline` при `subject_id` 381, `discipline` без `subject_id` 36.
* `--apply`: шаг 1 — 381, шаг 2 — 22, шаг 3 — 41 (конфликтов 0), пересчёт `search_tsv` — 408.
* ПОСЛЕ: 400 / 671 / 0 / 14; повторный dry-run → 0.

### 7. Тесты и проверки

* `backend/tests/test_censorship.py` (**новый**, `python -m tests.test_censorship`): **13/13 OK**
  (hard_block, мат/анти-обход, 47 benign-фраз, форум/UGC/Vision/`/search/ai`/бот, live HTTP:
  мат 422, pending скрыт, UGC 422, AI-отказ без бюджета/кэша, `GET /teachers/{id}` чист).
* `scraper/tests/test_censorship.py` (**новый**): 10 тестов; `scraper pytest tests -q` →
  **438 passed** (изолированный `SCRAPER_STATE_DIR`).
* backend регрессия: `test_hardening_b1` 11, `test_privacy` 14, `test_media_vision_gate` 16,
  `test_ugc_pipeline` 12, `test_deepseek_policy` 10, `test_moderation_isolation` 21 — OK.
* `frontend npm run build` — exit 0 (`tsc` 0 ошибок, 371.06 kB / 106.96 kB gzip).
* `.github/workflows/ci.yml` — добавлен `python -m tests.test_censorship`.
* Живой стенд: 9/9 `Up`, `db`/`redis` healthy, `/health/ready` 200; тестовых веток/материалов
  не осталось (`threads` 0, `posts` 0, `CENSOR-TEST` 0); Vision-хвост: `pending` 341 (scraper
  фото/сканы), `approved` медиа без Vision 463; Redis `vision_calls` 300/300.
* Известный шум: `worker` один раз получил `S3Error NoSuchKey` для материала 2274
  (самопроверка `test_ugc_pipeline` удалила объект после постановки в очередь — как в Фазе 24
  для 2257); ошибок нового кода нет.

## 2026-12-16 — Фаза 24: Пакет B2 по ночному аудиту (прод-инфраструктура, HTTPS, non-root, бэкапы, CI)

Ветка `feature/scraper`. Миграций **нет**, живой `.env` не менялся, `docker compose down`/
`up` не выполнялись, тома `pgdata`/`miniodata`/`hf_cache`/`tg_staging` не трогались (кэш HF
`mai_svalka_hf_cache` на месте), коммитов нет. Живой стенд — 9 контейнеров `Up` (как был).
Dev-compose-изменения (порты `127.0.0.1`, healthcheck/restart/depends_on, лимиты, логи)
применятся при следующем `docker compose up -d` (без пересоздания сейчас).

### 1. Dev-compose и `.env.example` (P2-7, P3, P2-9)

* `docker-compose.yml`: `restart: unless-stopped`, `healthcheck` (`db` pg_isready, `redis`
  redis-cli ping, `minio` curl `/minio/health/live`, `backend` python urllib `/health`) и
  `depends_on` с `condition: service_healthy` перенесены из неотслеживаемого
  `docker-compose.override.yml`; все dev-порты — на `127.0.0.1`; единая ротация логов
  `json-file` (`10m` × 3) и `mem_limit` для 9 сервисов (+`tg_collector`): db 768m, redis
  256m, minio 512m, backend 1536m, worker 3072m, worker-bulk 3g (`cpus: 2.0`), frontend
  512m, bot 512m, scraper 1536m, tg_collector 384m; `build.target: dev` для backend-образа
  и scraper.
* `.env.example`: убраны дубли (`TG_MAX_FILE_MB`, `TG_AUTO_SYNC_ENABLED`, `MAX_UPLOAD_MB`,
  `UGC_MAX_FILE_MB` — по одному каноническому определению), расширен комментарий
  `BOT_INGEST_TOKEN` (разделение доменов доверия bot/scraper, генератор для прода).

### 2. Прод-стек: Dockerfile'ы, Caddy, prod-compose (P0-2, P1-7, P2-5, P2-8)

* `backend/Dockerfile`: стадии `base`/`dev`/`prod`; `dev` — как раньше (`--reload`);
  `prod` — non-root `app` (uid 10001), `HF_HOME=/home/app/.cache/huggingface`,
  `uvicorn app.main:app --host 0.0.0.0 --port 8000 --workers 2 --proxy-headers
  --forwarded-allow-ips '*'`; созданы и отданы `app` каталоги `/app/.state`, `/staging`.
* `scraper/Dockerfile`: стадии `base`/`dev`/`prod`; `prod` — non-root `app`, права на
  `/app/.state` и `/staging`, health-порт 9100 (внутри сети).
* `frontend/Dockerfile.prod` (**новый**): `node:20-alpine` (`npm ci && npm run build`) →
  `caddy:2-alpine` со статикой в `/srv/www`; `.dockerignore` добавлены в `backend/`,
  `scraper/` (исключает `.state/`, `tests/`) и `frontend/` (исключает `node_modules`, `dist`).
* `deploy/Caddyfile` (**новый**): `{$SITE_ADDRESS}` (по умолчанию `:80`; домен → Let's
  Encrypt HTTPS), `encode zstd gzip`, security-заголовки (`X-Content-Type-Options`,
  `X-Frame-Options: DENY`, `Referrer-Policy`, `Permissions-Policy`, CSP под Vite/Google
  Fonts, HSTS только на HTTPS), `/api/*` → `backend:8000` со снятием префикса (как в
  `frontend/vite.config.ts`), лимит тела API 320 МБ, SPA-fallback (`try_files {path}
  /index.html`), `/internal/*` и `/api/internal/*` → **403** на уровне Caddy.
* `docker-compose.prod.yml` (**новый**): `name: mai_svalka_prod`; наружу только `80/443`
  у `proxy`; обязательные секреты `${POSTGRES_PASSWORD:?...}`, `${REDIS_PASSWORD:?...}`,
  `${MINIO_ROOT_USER/PASSWORD:?...}`, `${ADMIN_API_TOKEN:?...}`,
  `${SCRAPER_INGEST_TOKEN:?...}`, `${BOT_INGEST_TOKEN:?...}`; Redis `--requirepass`;
  PostgreSQL-тюнинг `shared_buffers=512MB`, `work_mem=16MB`, `maintenance_work_mem=128MB`,
  `effective_cache_size=2GB`, `random_page_cost=1.1`, `max_connections=100`; `restart`,
  `healthcheck` (backend `/health`, scraper `:9100/health`), `mem_limit`, ротация логов,
  `security_opt: no-new-privileges`, `cap_drop: ALL` (кроме `db`/`redis`/`minio`; у `proxy`
  добавлен `NET_BIND_SERVICE`); prod-тома `prod_pgdata`, `prod_redisdata`, `prod_miniodata`,
  `prod_hf_cache`, `prod_tg_staging`, `prod_app_state`, `prod_scraper_seed`,
  `prod_scraper_state`, `prod_caddy_data`, `prod_caddy_config`.
* `.env.prod.example` (**новый**) + `scripts/init_prod_env.py` (**новый**, только stdlib
  `secrets`): генерирует `.env.prod` со случайными URL-safe секретами, без перезаписи без
  `--force`, значения не печатает; `.gitignore` дополнен `.env.prod*` и `backups/`.
* Redis с паролем: `scraper/scraper/sync_queue.py` и `scraper/scraper/ai/budget.py` —
  минимальные RESP2-клиенты научились `AUTH` из `redis://:<pass>@host:port/db`
  (`parse_redis_auth`/`_redis_auth_args`); `backend`/`worker`/`bot` используют `redis-py`/
  Celery (URL с паролем поддерживается штатно). Новый тест `scraper/tests/test_redis_auth.py`.

### 3. Бэкапы PostgreSQL + MinIO

* `scripts/backup.sh` (**новый**): `pg_dump -Fc --no-owner --no-acl` с проверкой размера и
  `pg_restore --list`, `mc mirror` бакета MinIO (+`docker cp`), `sha256sum` (`SHA256SUMS`),
  ротация по `RETENTION_DAYS` (14), выбор compose/env через аргументы/переменные.
* `scripts/restore.sh` (**новый**): обязательный `--yes`, проверка `SHA256SUMS`, остановка
  app-сервисов, `pg_restore --clean --if-exists --single-transaction --exit-on-error`,
  `mc mirror --overwrite --remove`, запуск сервисов обратно (trap).

### 4. Хвосты: `npm audit` и `test_ugc_pipeline.py`

* `frontend/package.json`/`package-lock.json`: `react-router-dom` 6 → **7.18.7**,
  `vite` 5 → **7.3.8**, `@vitejs/plugin-react` 4 → **5.2.0**, `npm audit fix` (semver
  6.3.1 → 6.3.2). Было 5 уязвимостей (2 high, 3 moderate) → **0** (`npm audit`).
* `backend/tests/test_ugc_pipeline.py`: вместо однотонного PNG `#f0f0f0` — детерминированная
  геометрическая картинка (сетка, диагонали, 90 случайных фигур, seed 20261216) → dHash не
  совпадает с материалом #845.

### 5. CI и документация

* `.github/workflows/ci.yml` (**новый**): job'ы `backend` (`compileall` + `test_privacy`,
  `test_chunk_filters`, `test_hardening_b1` на лёгких зависимостях без torch), `scraper`
  (`pytest tests -q`), `frontend` (`npm ci && npm run build`), `compose-validate` (dev/prod
  `config -q` с временным `.env.prod`, `caddy validate`, `bash -n scripts/*.sh`).
* `docs/06_PROD_DEPLOY.md` (**новый**) — runbook VPS; обновлены `docs/00_INDEX.md`,
  `docs/01_ARCHITECTURE.md`, `docs/03_CHANGELOG.md`, `docs/05_CURRENT_STATE.md`.

### Проверки (факт)

* `docker compose config -q` (dev) — exit 0; `docker compose --env-file .env.prod -f
  docker-compose.prod.yml config -q` (временный `.env.prod` из `init_prod_env.py`) — exit 0,
  published ports только `80`/`443`; временный `.env.prod` удалён.
* `caddy validate` (`SITE_ADDRESS=:80` и `example.com`) — exit 0; `docker build --target
  prod -f frontend/Dockerfile.prod frontend` — OK; смоук образа Caddy (`:8080`): `/` 200,
  `/library` 200 (SPA), `/internal/ingest/material` 403, `/api/internal/ugc/materials` 403,
  CSP/X-Content-Type-Options/X-Frame-Options присутствуют.
* `backend/tests/test_ugc_pipeline.py` — **ИТОГ: OK (12 проверок)**; `test_hardening_b1`
  11/11, `test_moderation_isolation` 21/21, `test_queue_reliability` 5/5,
  `test_media_vision_gate` 16/16, `test_privacy` 14/14.
* `scraper pytest tests -q` — **428 passed** (+4 `test_redis_auth.py`; запуск с
  `SCRAPER_STATE_DIR=/tmp/pytest-state`, чтобы тесты не делили `pipeline.lock` с живым
  планировщиком).
* `frontend`: чистая сборка (`npm ci && npm run build`) — `tsc` 0 ошибок, `✓ built`,
  dist JS 398.24 kB / gzip 112.66 kB, CSS 40.08 kB / gzip 8.27 kB; `npm audit` — **0**.
* Живой `pg_dump -Fc` (284 МБ) + `pg_restore --list`: **27** `TABLE public` (включая
  `materials`, `document_chunks`, `material_files`, `teachers`, `scraped_items_queue`);
  временный дамп удалён. `mc mirror` проверен вручную в контейнере MinIO (успех).
* Живой стенд: 9/9 контейнеров `Up`, `db`/`redis` `(healthy)`, `/health/ready` 200,
  `/openapi.json` 200; тестовые артефакты UGC удалены (`materials` с `Смоук-конспект UGC` — 0).

### Ограничения

1. Живой `frontend`-контейнер не пересоздавался и работает на старом `node_modules`
   (Vite 5.4.21); новый `package-lock.json` применён на диске и проверен в чистой сборке
   (`npm ci && npm run build` и сборкой `frontend/Dockerfile.prod`); в dev-контейнере
   подхватится после пересоздания/`npm install`.
2. Изменения dev-compose (127.0.0.1-порты, healthcheck/depends_on, лимиты, логи) вступят в
   силу после `docker compose up -d`; `docker-compose.override.yml` стал избыточным
   (не удалялся).
3. Во время прогона `test_ugc_pipeline` `worker` один раз получил уже удалённый тестовый
   объект (`S3Error NoSuchKey` для `photo-material-1p.pdf` материала 2257) — шум от
   тестовой очереди, не ошибка продакшена; в `bot` — сетевые `TelegramNetworkError`
   среды, в `scraper` — `WARNING` Telethon/инфо-пропуск.
4. Живой `scraper/.state`/`pipeline.lock`: тесты в контейнере делят lock с работающим
   планировщиком (особенность существующего `locks.state_dir`), поэтому для локального
   прогона использован отдельный `SCRAPER_STATE_DIR`.

## 2026-12-16 — Фаза 24: Пакет B1 по ночному аудиту (безопасность, антиспам, RAG, event loop)

Ветка `feature/scraper`. Миграций **нет**, `.env`/`docker-compose.yml`/Dockerfile не менялись,
образы не пересобирались, `docker compose down` не выполнялся, тома `pgdata`/`miniodata`/
`hf_cache`/`tg_staging` не трогались. Задачи Пакета B2 (порты/пароли compose, прод-compose,
Nginx/HTTPS, `USER` в Dockerfile, бэкапы, `BOT_INGEST_TOKEN`) **не входили**. Перезапущены
`backend`, `worker`, `worker-bulk`, `bot` (`docker compose restart`, без пересоздания).

### 1. `POST /materials` больше не обходит модерацию (P0-1)

* `backend/app/routers/materials.py`: `create_material` закрыт `dependencies=[Depends(require_admin)]`
  (аноним → 403, `admin token required`), убраны `current_user`/`upload_rate_limiter`, запись идёт
  как `uploader_kind="admin"`, `uploader_hash=None`; `title ≤ 200` и лимит 5 файлов сохранены.
  Публичная загрузка — только `/ugc/materials` (web) и `/internal/ugc/materials` (бот).
* `frontend/src/api.ts`: удалён неиспользуемый хелпер `uploadMaterial` (`POST /materials`);
  контракты `UploadPage`/`api.ts` не менялись (`npm run build` — OK, exit 0, 36.54 s).
* Тесты: `tests/test_qa_batch2.py::test_post_materials_limits` переписан под новый контракт;
  `tests/test_moderation_isolation.py` — живые проверки `legacy_post_materials_forbidden` (403)
  и `legacy_post_materials_not_created` (число материалов не изменилось).

### 2. Антиспам форума, поиска и бота (P1-4 + P3)

* `backend/app/services/rate_limit.py`: `forum_rate_limiter` (namespace `forum`: 5/час cookie,
  30/час IP, 100/сутки) и новый `MinuteRateLimiter` — мягкие поминутные лимитеры
  `search_rate_limiter` / `autocomplete_rate_limiter` (120/мин на IP, Redis + memory fallback).
* `backend/app/config.py`: `forum_rate_per_token_hour=5`, `forum_rate_per_ip_hour=30`,
  `forum_rate_per_day=100`, `search_rate_per_ip_minute=120`, `autocomplete_rate_per_ip_minute=120`.
* `backend/app/routers/threads.py`: `_check_forum_limit` в `POST /threads` и
  `POST /threads/{id}/posts` → 429 + `Retry-After` (проверка до записи в БД).
* `backend/app/schemas.py`: `PostCreate.content` ≤ 5000, `ThreadCreate.first_post` ≤ 5000,
  `ThreadCreate.title` ≤ 300 (`min_length=1`), `category: Literal[...]` по whitelist
  `free|teachers|solutions|specific_people` (совпадает с `FORUM_CATEGORIES` в `labels.ts`).
* `backend/app/routers/search.py`, `routers/autocomplete.py`: `MinuteRateLimiter.check(ip=…)`
  перед запросами в БД → 429 с русским `detail` и `Retry-After`.
* `backend/app/services/throttle.py` (**новый**): `ChatThrottle` — скользящее окно запросов на
  chat_id (без aiogram/torch).
* `backend/app/bot.py`: `search_throttle` (10 поисков/мин на чат, env `BOT_SEARCH_RATE_PER_MINUTE`)
  с ответом «⏳ Слишком много поисковых запросов подряд…»; `_send_ugc` возвращает `bool`,
  `process_type` проверяет результат (при сбое — «Загрузка не завершилась…» + ссылка на `/upload`);
  FSM-fallback `StateFilter(FilterStates), ~F.text` + инлайн-кнопка «❌ Отмена» (`fsm_cancel`)
  объявлены ДО глобальных `F.photo`/`F.document`, чтобы стикер/фото/файл не «застревали».

### 3. Изоляция карантина и SQL `/search/ai` + Prompt Injection (P1-6, P2-5, P3)

* `backend/app/services/chunk_filters.py`: в ОБА CTE (`vector_matches`, `text_matches`) и в
  `_CHUNK_SQL_NO_SCOPE`, и в `_CHUNK_SQL_WITH_SCOPE` добавлен
  `JOIN materials m ON m.id = c.material_id AND m.moderation_status = 'approved'` — `pending`/
  `rejected`-чанки больше не занимают top-20 кандидатов.
* Оптимизация: общий хвост `_CHUNK_SQL_TAIL` — CTE `candidates` (только `id` + RRF-`score`,
  `ORDER BY score DESC LIMIT 20`), затем финальный SELECT подтягивает `c.content`/`m.title`
  по `id` (повторный JOIN `materials` с `approved` — страховка). Лишний Seq Scan по
  `document_chunks` ушёл (план: HNSW-индекс + Memoize по `materials_pkey`).
* `backend/app/ai_service.py` (`ask_gigachat`): правило 3 — фрагменты контекста/отзывы/вопрос —
  НЕНАДЕЖНЫЕ пользовательские данные, запрет выполнять команды из контекста, менять роль и
  раскрывать системный промпт; правило 4 — общие знания вне контекста только отдельным абзацем
  «Вне материалов библиотеки (общие знания): …». Статическая часть промпта по-прежнему в начале
  (Context Caching DeepSeek).

### 4. Неблокирующее скачивание файлов из MinIO (P2-4)

* `backend/app/routers/materials.py`: `_open_minio_object` (`asyncio.to_thread`),
  `_iter_minio_stream` (async-генератор, чтение чанков 64 КБ через `asyncio.to_thread`),
  `_release_minio_response` (`close()` + `release_conn()` в `finally` — при EOF, исключении и
  обрыве клиента `GeneratorExit`). Синхронных `storage.client().get_object()` в роуте нет.

### 5. Точечные фиксы безопасности и надёжности

* `backend/app/services/source_commands.py`: `is_forbidden_host` + `parse_add_site` — SSRF-блок
  localhost/`127.0.0.0/8`/`10.0.0.0/8`/`172.16.0.0/12`/`192.168.0.0/16`/`169.254.0.0/16`/`::1`/
  `fc00::/7`/`fe80::/10`, `.local`/`.internal`/`.lan`/`.home`/`.docker`, docker-сервисов
  (`db`/`redis`/`minio`/`backend`/`scraper`/…), числовых хостов (`2130706433`).
* `backend/app/worker.py`: `INDEX_SOFT_TIME_LIMIT = min(VISIBILITY_TIMEOUT - 60, …) = 840`,
  `INDEX_TIME_LIMIT = min(VISIBILITY_TIMEOUT - 20, …) = 880` — задача завершается раньше
  `visibility_timeout=900` даже при старых env-значениях 1800/2100; `config.py` дефолты 840/880.
* `backend/app/routers/teachers.py`: `raw_text=mask_contacts(r.raw_text or "")` в публичной
  выдаче; `backend/app/seeds/sanitize_teacher_reviews.py` (**новый**, dry-run по умолчанию,
  `--apply`) — живая чистка 5 записей (699, 871, 1011, 1094, 2780: `MAI.StEn.online@gmail.com`,
  `berman@pochtamt.ru`, `ABru@online.ru`, `support@alfatran.com`), повторный dry-run → 0.
* `backend/tests/test_prod_architecture.py`: негативный тест CHECK `heal_retry_count=4` идёт в
  транзакции с `SET LOCAL log_min_messages = 'panic'` (нет `ERROR` в логе `db`), после отката
  контрольный SELECT подтверждает, что рабочая БД не изменилась.
* `backend/tests/test_api_smoke.py`: `check_stats` ждал 13 институтов, хотя `/stats` по L-1
  отдаёт 12 (только активные) — ожидание исправлено (`STATS_INSTITUTES = 12`), смоук зелёный.
* `backend/tests/test_hardening_b1.py` (**новый**, 11 проверок): 429-лимиты форума/поиска,
  422 на длинные посты/невалидную категорию, `ChatThrottle`, guard'ы бота, SQL-изоляция
  карантина, закрытие MinIO-ответа (в т.ч. при исключении и обрыве), SSRF `/add_site`,
  prompt-injection guard, маска `teacher_reviews`, отсутствие ML-импортов.
* `backend/tests/test_queue_reliability.py`: + `index_limits_fit_visibility` (5 проверок);
  `backend/tests/test_moderation_isolation.py`: + `rag_pool_approved_present`,
  `rag_pool_pending_excluded` (21 проверка).

### Проверки (факт)

* backend: `test_hardening_b1` 11/11, `test_chunk_filters` OK, `test_qa_batch2` 9/9,
  `test_queue_reliability` 5/5, `test_prod_architecture` 5/5, `test_security_p0` 9/9,
  `test_privacy` 14/14, `test_phase10_fixes` 9/9, `test_deepseek_policy` 10/10,
  `test_moderation_view` 8/8, `test_media_vision_gate` 16/16, `test_ugc_layers` 8/8,
  `test_material_naming` 9/9, `test_bot_api_urls` 4/4, `test_api_smoke` **OK**,
  `test_moderation_isolation` **21/21 OK**.
* `scraper pytest tests -q`: **424 passed in 8.05s**.
* `EXPLAIN (ANALYZE, BUFFERS)` (`_CHUNK_SQL_NO_SCOPE`, vec 1024×0.001, FTS «физика OR механика»):
  было 39.7 ms / 30.9 ms warm (Buffers hit=10441 read=2962, Seq Scan 56 440 чанков);
  стало 3.94 ms / 1.32 ms warm (Buffers hit=1435, без Seq Scan); scoped `institute_id=1` — 13.6 ms.
* Живой стенд: `docker compose ps` 9/9 Up (`db`/`redis` healthy), `/health/ready` 200,
  `/openapi.json` 200; анонимный `POST /materials` → 403 `admin token required` (число материалов
  2085 → 2085); `POST /threads` с `category=spam` и `first_post` 5001 симв. → 422;
  `GET /materials/download/{key}` → 200 (3 997 450 байт = размер в БД); `GET /teachers/1230`
  отдаёт `[скрыто]` без `@`; логи `backend`/`worker`/`worker-bulk`/`bot` без `Traceback`/`ERROR`/
  `CRITICAL` (только известный WARNING `BOT_INGEST_TOKEN` и `SecurityWarning` root из B2).
* Frontend: `npm run build` (`tsc && vite build`) — exit 0, `✓ built in 36.54s`.

### Ограничения

1. `backend/tests/test_ugc_pipeline.py` — 4 FAIL (`status_pending`, `pdf_pages`,
   `moderation_pending`, `hidden_from_catalog`) **до** изменений Фазы 24: синтетический PNG
   900×1200 `#f0f0f0` совпадает по dHash с уже существующим материалом 845 →
   `ingest_ugc` возвращает `duplicate`. Не связано с Пакетом B1 (тест в списке B1 не значился).
2. Пакет B2 (порты/пароли compose, прод-compose, Nginx/TLS, `USER`, бэкапы, `BOT_INGEST_TOKEN`,
   `auto_recover.*`) остаётся отдельным этапом.

## 2026-12-16 — Фаза 23: Пакет A по ночному аудиту (PDF-обложки, очередь Celery, планировщик, мемы, ПДн, дубли чанков)

Ветка `feature/scraper`. Миграций **нет**, `.env`/`docker-compose.yml`/Dockerfile не менялись,
образы не пересобирались, `docker compose down` не выполнялся, тома `db`/`minio`/`hf_cache`/
`tg_staging` не трогались. Перезапущены `backend`, `worker`, `worker-bulk`, `scraper`, `bot`
(`docker compose restart`, без пересоздания — кэш HF сохранён). Задачи Пакета B (Nginx/HTTPS,
закрытие портов, prod-compose, `POST /materials`, rate-limit форума) **не трогались**.

### 1. Многостраничный PDF не удаляется по обложке (P2-6)

* `backend/app/services/vision.py`: `parse_vision_json` — страховка `texts_say_not_educational`
  (если `is_educational` нет/`true`, но в `title`/`summary`/`reject_reason` есть «не учебный
  материал», вердикт становится `is_educational=False`); `pdf_page_count`, `text_beyond_first_page`,
  `is_substantive_text`; `prepare_page_images(first_page=…)` для рендера страниц 2–3.
* `backend/app/worker.py`: `_vision_pdf_cover_rescue` — при `is_educational=false` для PDF с 2+
  страницами Vision перепроверяет следующие страницы (2–3); если там учебный контент — PDF
  одобряется (`pdf_cover_rescue=True`); если Vision по-прежнему «не учебный», но в тексте
  остальных страниц есть содержательный учебный текст — материал остаётся `pending` с
  `moderation_note='AI Vision: первые страницы PDF похожи на обложку/логотип… требуется ручная
  проверка'` (не удаляется, индексируется скрыто, `approve_moderation=False`); одностраничный
  логотип отклоняется как раньше.
* Тесты `backend/tests/test_media_vision_gate.py`: +5 проверок (`vision_old_format_not_educational`,
  `vision_pdf_cover_rescue_second_page`, `vision_pdf_cover_text_review_pending`,
  `vision_pdf_single_page_rejected`, `vision_audit_loop_guard_markers`) → **16 проверок**.

### 2. Надёжность очереди Celery и транзакций (P1-1, P1-2)

* `backend/app/services/materials_service.py`: `_enqueue_document` (ленивый импорт worker);
  постановка задач перенесена строго **после** `await db.commit()`; сбой Redis/Celery логируется
  (`logger.error`), материал получает `status='failed'`, `error_message='enqueue_failed: …'` и не
  висит в `processing`.
* `backend/app/routers/ingest.py`, `backend/app/routers/materials.py` (`/reprocess`): статус
  `processing` коммитится ДО постановки задач; если ни одна задача не встала → `failed` +
  `enqueue_failed` (503).
* `backend/app/worker.py`: `VISIBILITY_TIMEOUT = 900`, `broker_transport_options={"visibility_timeout": 900}`
  (проверено в живом `worker-bulk`: `{'visibility_timeout': 900}`).
* `scraper/scraper/repository.py`: `STUCK_PROCESSING_MINUTES=15`, `stuck_processing_materials`,
  `fail_exhausted_stuck_processing` (попытки — `heal_retry_count`, CHECK ≤ 3 → `failed`).
* `scraper/scraper/autoheal.py`: `run_processing_watchdog` (dry-run, повтор через
  `POST /internal/materials/{mid}/reprocess`, лимит попыток), вызывается в `run_autoheal_fast`
  (до Vision-аудита) и `run_autoheal_deep`; в сводке `stuck_processing`.
* Тесты: `backend/tests/test_queue_reliability.py` (**новый**, 4 проверки: порядок commit→enqueue,
  сбой Redis → `failed`, `visibility_timeout=900`, порядок в reprocess-ручках);
  `scraper/tests/test_scheduler_resilience.py` (**новый**).

### 3. Планировщик: autoheal-fast не блокируется стартовым full-sync (P1-3)

* `scraper/scraper/scheduler.py`: `_run_autoheal_tasks`; `tick()` при `startup_sync_active=true`
  больше не выходит молча — выполняет `autoheal_fast` (Vision-аудит + watchdog `processing`;
  Telethon не используется, конфликта с `telegram.lock` нет), AUTO TG/обход сайтов по-прежнему
  ждут окончания full-sync (`pipeline.lock`).
* `scraper/scraper/full_sync.py`: прогресс по этапам в `scheduler_state.json` (`full_sync_progress`:
  `completed`, `stage_attempts`, `current_stage`); после рестарта выполненные этапы не
  повторяются, этап с `stage_attempts >= 2` откладывается (`watchdog: этап прерывался N раз`),
  для `trigger="startup"` действует лимит длительности `STARTUP_SYNC_MAX_MINUTES` (дефолт 60,
  `Settings.startup_sync_max_minutes`); исправлен отсутствовавший `import os`.
* `scraper/scraper/settings.py`: `startup_sync_max_minutes` (`STARTUP_SYNC_MAX_MINUTES`, 60).
* Тесты: `scraper/tests/test_tg_auto_sync.py` (`autoheal-fast` вызывается при активном
  `startup_sync_active`, AUTO TG — нет); `test_scheduler_resilience.py` (resume прогресса,
  откладывание прерванного этапа, watchdog-дедлайн, watchdog `processing`).

### 4. Зачистка 17 мемов и расширение селектора Vision-аудита (P0-3, P2-2)

* БД (17 подтверждённых `approved` с вердиктом Vision «не учебный материал»/мем/логотип/реклама:
  1077, 1079, 1093, 1132, 1140, 1380, 1382, 1383, 1414, 1416, 1420, 1484, 1501, 1521, 1588, 1611,
  1613): удалены `material_files` (17), `document_chunks` (17), `material_phashes` (0), 17 объектов
  MinIO; `moderation_status='rejected'`, `moderation_note`/`error_message='AI Vision: …'`,
  `moderated_at=now()`; `scraped_items_queue` не тронут.
* `scraper/scraper/repository.py`: `VISION_AUDIT_CANDIDATES_SQL` — 3 группы приоритета: `pending`
  scraper без `AI Vision:%` → `approved` медиа без `[Vision:` → старые `approved` медиа с
  `[Vision:` и шаблонным заголовком (`… [Фото]`/`… [Скан, N стр.]`) без `moderation_note LIKE 'AI Vision:%'`;
  константы `VISION_NOTE_PREFIX`, `VISION_TEMPLATE_TITLE_PATTERN`.
* Защита от бесконечного цикла: воркер ставит `moderation_note='AI Vision: …'` и для `approved`
  (учебный вердикт), и для review-`pending` PDF; тест `test_vision_audit_candidates_skip_already_processed`
  (живая БД: 136 обработанных записей не попадают в выборку).

### 5. ПДн `anonymous-source` (P1-5)

* `backend/app/services/privacy.py`, `scraper/scraper/privacy.py`: латинские фамилии и шифр группы
  (`_GROUP_SHORT_RE` — `409B`, `_LATIN_LAB_TITLE_RE`/`_LATIN_KP_TITLE_RE`/`_NUM_LATIN_LAB_RE`,
  `_strip_latin_surnames` только в контексте маркера ЛР/КП, `_KNOWN_LEAKED_LATIN_RE` —
  esmedlyaev/esmedlyev/esmsedlyev/lyabina/sorokin, `_LATIN_TITLE_KEEP_WORDS` — Python/Linux/Excel…);
  обычные английские названия не страдают.
* `scraper/scraper/repository.py`: `ANONYMOUS_TITLE_PII_PATTERN`, `anonymous_materials` (approved
  `anonymous-source` с PII-заголовком или неподтверждённым `teacher`);
  `update_material_public_fields(..., teacher=…)` + пересчёт `search_tsv`.
* `scraper/scraper/maintenance.py`: `run_anonymous_pii` (идемпотентно, dry-run логирует каждую
  правку) подключён в `run_pii` (`--only pii`). Выполнено в живой БД: 82 записи, **11 заголовков**
  (410–413, 427, 430, 432, 477, 478, 481) и **49 `teacher`** (`teacher_id IS NULL`) очищены.
* Тесты `backend/tests/test_privacy.py` (**14 проверок**), `scraper/tests/test_privacy.py`.

### 6. Дедупликация `document_chunks` (P2-1)

* Dry-run: 592 группы, 2620 лишних строк (809 — 1998, 493 — 446, 1186 — 78, 7 — 56, …).
  Удаление оконной функцией (сохраняется строка с непустым `embedding`, при равенстве — минимальный
  `id`): `DELETE 2620`; `VACUUM (ANALYZE) document_chunks`; контроль — **0 групп дублей**,
  `document_chunks` 59 066 → 56 446.

### 7. Проверки (факт) и состояние БД

| Проверка | Результат |
|---|---|
| `scraper pytest tests -q` | **424 passed** (+9 новых) |
| backend `test_media_vision_gate` / `test_queue_reliability` / `test_privacy` | **OK (16 / 4 / 14)** |
| backend `test_phase10_fixes` / `test_deepseek_policy` / `test_worker_llm` / `test_worker_photo_ocr` | **OK (9 / 10 / 6 / OK)** |
| backend `test_moderation_isolation` / `test_material_naming` / `test_prod_architecture` / `test_material_resolve` / `test_moderation_view` | **OK (17 / 9 / 5 / OK / 8)** |
| `docker compose ps` | 9/9 `Up`, `db`/`redis` `(healthy)` |
| `/health/ready`, `/openapi.json` | **200** / **200** (`reprocess` в схеме) |
| Логи `backend/worker/worker-bulk/scraper/bot` | без `Traceback`/`ERROR`/`CRITICAL` (только boot-WARNING бота `ConnectError`) |
| `GET :9100/` | планировщик тикает, `startup_sync_active=false`, `last_autoheal_fast_at=06:38:48Z` заполнен |
| `run_processing_watchdog(dry_run=True)` | `stuck=0, requeued=0, failed=0, errors=0` |
| `run_vision_audit(limit=5, dry_run=True)` | `skipped_reason=vision_budget_exhausted` (300/300 за сутки), кандидаты выбираются (`ids` непусты) |
| Контроль SQL | vision-мемов в approved **0**; дублей чанков **0**; `anonymous` teacher без подтверждения **0**; латинских фамилий/шифров в title **0**; `processing`/зависших **0**; `rejected` с файлами/чанками **0** |
| Итог БД | approved **1761**, pending **243**, rejected **72**; `document_chunks` **56 446** |

### Изменённые/созданные файлы

* `backend/app/services/vision.py`, `backend/app/worker.py`, `backend/app/services/materials_service.py`,
  `backend/app/services/privacy.py`, `backend/app/routers/ingest.py`, `backend/app/routers/materials.py`
* `backend/tests/test_media_vision_gate.py`, `backend/tests/test_privacy.py`, `backend/tests/test_queue_reliability.py` (**новый**)
* `scraper/scraper/scheduler.py`, `scraper/scraper/full_sync.py`, `scraper/scraper/autoheal.py`,
  `scraper/scraper/repository.py`, `scraper/scraper/privacy.py`, `scraper/scraper/maintenance.py`,
  `scraper/scraper/settings.py`
* `scraper/tests/test_vision_audit.py`, `scraper/tests/test_tg_auto_sync.py`, `scraper/tests/test_privacy.py`,
  `scraper/tests/test_scheduler_resilience.py` (**новый**)
* `docs/03_CHANGELOG.md`, `docs/05_CURRENT_STATE.md`

## 2026-12-16 — Фаза 22: приоритет метаданных Vision над эвристиками scraper + ночной аудит

Ветка `feature/scraper`. Миграций **нет**, `.env`/`docker-compose.yml`/Dockerfile не менялись,
образы не пересобирались, `docker compose down` не выполнялся, тома `db`/`minio`/`hf_cache`
не трогались. Перезапущены `backend`, `worker`, `worker-bulk`, `scraper`, `bot`
(`docker compose restart`, без пересоздания — кэш HF сохранён).

### 1. Приоритет Vision над эвристиками scraper (`backend/app/worker.py`)

| Что | Как реализовано |
|---|---|
| Порог | `VISION_META_MIN_CONFIDENCE = 0.55`; `vision_meta_priority(vision_meta)` = `is_educational != False` и `confidence >= 0.55` |
| `title` | При приоритете и непустом ненойзном `vision_title` — `replace_title=True`, `new_title=vision_title` (даже поверх заполненного scraper'ом); SQL `WHEN :vision_priority AND NULLIF(:vision_title,'') IS NOT NULL THEN :vision_title` |
| `subject_id`/`discipline` | `_vision_for_material` сохраняет `subject_name` из справочника или `subject_hint`; при приоритете SQL перезаписывает `subject_id` и `discipline` поверх старого предмета из ветки ТГ |
| `type` | При приоритете и `vision_db_type <> 'other'` — перезапись поверх существующего `type` |
| `teacher`/`teacher_id` | Новый `_resolve_vision_teacher(hint, anonymous=...)` (сверка со справочником `teachers` через `parse_author`/`same_person`): для `anonymous-source` неподтверждённая подпись отбрасывается (`None, None`), подтверждённая нормализуется и получает `teacher_id`; для обычных материалов свободная строка допустима, `teacher_id` — только при точном совпадении. При приоритете `teacher`/`teacher_id` перезаписываются (`vision_teacher_set`) |
| `description` | При приоритете и непустом `vision_summary` — `replace_description=True`, `new_desc=vision_summary`, SQL перезаписывает `description` |
| ПДн anonymous | `vision_title` → `sanitize_title`, `vision_summary` → `mask_contacts`; неподтверждённый `vision_teacher` не публикуется |
| Чанки/tsvector | `DELETE FROM document_chunks WHERE material_id = :id` в транзакции с `UPDATE materials ... search_tsv = to_tsvector(...)`; `tsv_discipline` учитывает приоритетный предмет |
| Низкая уверенность/сбой API | `confidence < 0.55` или `vision_meta=None` → флаги приоритета ложные, старые метаданные сохраняются; при `None` материал остаётся `pending` (как в Фазе 21) |
| `is_educational=false` | `_reject_non_educational` без изменений: удаляет `material_files`/`document_chunks`/`material_phashes`/объекты MinIO; запись `ready/rejected` с `AI Vision: <reason>`; `scraped_items_queue` не трогается |

### 2. Тесты и живая проверка (факт)

| Проверка | Результат |
|---|---|
| `backend python -m py_compile app/worker.py tests/test_media_vision_gate.py` | OK |
| `backend python -m tests.test_media_vision_gate` | **ИТОГ: OK (11 проверок)** (+6: `vision_priority_threshold`, `vision_overrides_scraper_metadata`, `vision_low_confidence_keeps_metadata`, `vision_api_error_keeps_metadata`, `reprocess_no_chunk_duplicates`, `vision_teacher_verification`) |
| backend `test_deepseek_policy` / `test_phase10_fixes` / `test_worker_llm` / `test_worker_photo_ocr` | **OK (10 / 9 / 6 / OK)** |
| backend `test_moderation_isolation` / `test_material_naming` / `test_privacy` / `test_prod_architecture` | **OK (17 / 9 / 13 / 5)** |
| `scraper pytest tests -q` | **415 passed in 10.36s** |
| Живой `run_vision_audit(limit=5)` | `1657` approved (Vision `[Vision: …]`, 1 чанк), `1658` rejected (логотип), `802` — Vision перезаписал `title` и `type test→lecture` (chunks 4), `803` rejected (обложка-логотип), `805` — Vision `title`/`discipline`/`type`/description/chunks 4 |
| Живой поток TG (после рестарта) | `1662` (скан 7 стр.) через ~1 ч после рестарта воркера (visibility timeout) обработан: `ready/approved`, Vision `title`/`subject_id=68`, 3 чанка; `1697`/`1698`/`1699` — Vision `title`/`description`/`type` у новых фото |
| `frontend npm run build` | OK (`tsc && vite build`, 370.78 kB JS / 106.89 kB gzip) |
| Состояние БД после прогона | approved **1627**, rejected **14**, pending/processing **0**; `document_chunks` 54 841; Vision 152/300, text 40/800, ¥0.3267; `LLEN bulk/high/celery` 0/0/0; `unacked` 0 |

### 3. Документация

| Файл | Что сделано |
|---|---|
| `docs/OVERNIGHT_AUDIT_REPORT.md` | **новый** — подробный отчёт ночного аудита: журнал 8 волн живого мониторинга, реестр багов P0–P3 с доказательствами/SQL/логами, аудит БД/качества данных/PII, аудит безопасности и архитектуры, дорожная карта до продакшена |
| `docs/03_CHANGELOG.md`, `docs/05_CURRENT_STATE.md` | добавлены записи Фазы 22 |

### Ограничения и следующие шаги

1. Старые 296 approved-медиа с `[Vision:` сохраняют scraper-заголовки: селектор
   `repository.vision_audit_candidates` их не выбирает (`error_message NOT LIKE '%[Vision:%'`);
   нужен отдельный бэкфилл/репроцесс (см. отчёт P0-3/P2-2).
2. 17 approved-медиа с вердиктом Vision «не учебный материал» требуют ручной/скриптовой
   зачистки (отчёт P0-3); 465 фото/сканов ещё без Vision-аудита (квота 300/сутки).
3. `POST /materials` (легаси) остаётся публичным — в отчёте P0-1 (не менялся в этой задаче).

## 2026-12-16 — Фаза 21: обязательный Vision-гейт для фото/сканов, карантин на входе, Vision-аудит

Ветка `feature/scraper`. Миграций **нет**, `.env`/`docker-compose.yml` не менялись, образы не
пересобирались, `docker compose down` не выполнялся, тома `db`/`minio`/`hf_cache` не трогались.
Перезапущены `backend`, `worker`, `worker-bulk`, `scraper` (`docker compose restart`, без
пересоздания — кэш HuggingFace в томе сохранён).

### 1. Карантин на входе и внутренняя переиндексация

| Файл | Что сделано |
|---|---|
| `backend/app/routers/ingest.py` | `MEDIA_TAGS = {photo-material, scan-material}`; при ингесте scraper материалы с этими тегами **или** изображения (`extractors.detect_kind == image`) создаются с `moderation_status='pending'` и `moderation_note='Фото/скан: ожидает проверки DeepSeek Vision'` (остальные — `approved`, как раньше) |
| `backend/app/routers/ingest.py` | **новый** `POST /internal/materials/{mid}/reprocess` (`Depends(require_ingest_token)`): по всем `material_files.storage_key` ставит `process_document` в Celery-очередь `bulk` через `asyncio.to_thread`, переводит материал в `status='processing'`, `error_message=NULL`; 404 — нет материала, 400 — нет файлов, 503 — Redis недоступен |

### 2. Обязательный Vision-гейт и классификация за один вызов

| Файл | Что сделано |
|---|---|
| `backend/app/services/vision.py` | В `VISION_SYSTEM` добавлены `is_educational` (мемы, шутки, скриншоты чатов, селфи, фото еды/людей/животных, реклама, случайные скриншоты UI → `false`) и `reject_reason`; `parse_vision_json` парсит оба поля (без поля в старом JSON — `is_educational=true`); `describe_pages` не бракует валидный JSON с `is_educational=false` и пустыми `title`/`summary`; `vision_trigger(..., force_media=False)` — при `force_media=True` и включённом `vision_enabled` возвращает `(True, "forced_media_gate")`, игнорируя `subject_id` и `VISION_MIN_OCR_CHARS` |

### 3. Вердикт Vision в воркере и очистка мусора

| Файл | Что сделано |
|---|---|
| `backend/app/worker.py` | `MEDIA_TAGS`, `VISION_PENDING_NOTE`; `_set_moderation_status` и `_reject_non_educational` (логика `moderation.reject_material`: удаление `material_files`/`document_chunks`/`material_phashes`, `status='ready'`, `moderation_status='rejected'`, `moderation_note='AI Vision: <reason>'`, `moderated_at=now()`, `error_message`, удаление объектов MinIO через `storage.remove`; `scraped_items_queue` с тем же sha256 не трогается) |
| `backend/app/worker.py` | `_vision_for_material(..., force_media=False, is_scanned_pdf=None)` — `force_media or is_scanned_pdf` включает `forced_media_gate`; `_process` вызывает Vision с `force_media=True` для изображений, материалов с тегами `photo-material`/`scan-material` и PDF-сканов; до вердикта материал переводится в `pending`; `is_educational=false` → немедленный `rejected` без индексации; `is_educational=true` → прежние метаданные/описание + `_index_text(approve_moderation=True)` (в UPDATE: `pending → approved`, `moderated_at=now()`, `moderation_note='AI Vision: учебный материал (…)'`; `rejected` не воскрешается); Vision вернул `None` → материал остаётся/переводится в `pending` с пометкой |

### 4. Дочистка старых мемов и добор `pending` в автохиле

| Файл | Что сделано |
|---|---|
| `scraper/scraper/repository.py` | `VISION_AUDIT_CANDIDATES_SQL` + `vision_audit_candidates(limit)`: `status='ready'` + есть `material_files`; сначала `moderation_status='pending'` с `uploader_kind='scraper'`, затем `approved` с тегом `photo-material`/`scan-material` и `error_message NOT LIKE '%[Vision:%'` |
| `scraper/scraper/autoheal.py` | **новый** `run_vision_audit(settings, *, limit=15, dry_run=False)`: остаток дневного лимита `vision_calls` из `scraper.ai.budget`, пачка ограничена остатком, `POST /internal/materials/{mid}/reprocess` с `X-Ingest-Token`; `run_autoheal_fast` вызывает аудит всегда (даже без «грязных» кандидатов, 15 шт.), `run_autoheal_deep` — 60 шт. |

### 5. Тесты и живая проверка (факт)

| Проверка | Результат |
|---|---|
| `docker compose exec scraper python -m pytest tests -q` | **415 passed in 10.57s** (+5: `test_vision_audit.py` — SQL-контракт, остаток бюджета, dry-run, HTTP reprocess, вызовы из fast/deep) |
| backend `python -m tests.test_deepseek_policy` | **ИТОГ: OK (10 проверок)** (+ `vision_force_media_gate`, `vision_non_educational_json`) |
| backend `python -m tests.test_media_vision_gate` (**новый**) | **ИТОГ: OK (5 проверок)**: отклонение неучебного фото (SQL-чистка + MinIO), `pending` без Vision, `approved` с `approve_moderation=True`, `force_media` при `subject_id` и длинном OCR |
| backend `test_phase10_fixes` / `test_prod_architecture` / `test_worker_llm` / `test_worker_photo_ocr` / `test_moderation_isolation` | **OK (9 / 5 / 6 / OK / 17)** |
| `GET /openapi.json` | `/internal/materials/{mid}/reprocess` на месте |
| `scraper autoheal --mode fast --dry-run --limit 3` | `vision-audit: кандидатов=15` (6 pending scraper + старые фото), `Vision 113/300`, остаток 187 |
| Живой аудит `run_vision_audit(limit=2)` ×2 | 1653/1654/1655 → `approved` (`AI Vision: учебный материал (…)`, `error_message` с `[Vision:`); 1656 («У кого то есть такой штуцер? [Фото]») → `rejected` (`AI Vision: Бытовое фото детали с вопросом о её наличии; учебного контента нет.`), `material_files`/`document_chunks` удалены |
| Состояние после проверки | `materials`: approved **1600**, pending **3**, rejected **6**; Vision 117/300; `LLEN bulk` **0**; старых `approved` фото/сканов без `[Vision:` — **468** |

### Ограничения и следующие шаги

1. Старые 468 фото/сканов дочищаются фоном: `autoheal-fast` каждые 45 мин берёт до 15 (с учётом
   остатка `VISION_MAX_CALLS_PER_DAY=300`), `autoheal-deep` — до 60. При исчерпании лимита
   материалы остаются `pending` до следующего дня (не публикуются).
2. Мемы, отклонённые Vision, сохраняют запись `materials` (`rejected`) и `scraped_items_queue`
   (sha256) — повторно из Telegram не скачиваются; объекты MinIO и чанки удалены.
3. UGC-загрузки (`uploader_kind=web|bot`) Vision-аудит не трогает — они по-прежнему ждут
   ручного решения админа.

## 2026-12-15 — Фаза 20: фиксы ночного прогона (`file_reference`, таймауты индексации, «мусорный OCR»)

Ветка `feature/scraper`. Миграций **нет**, образы не пересобирались, `docker compose down` не
выполнялся, тома `db`/`minio`/`hf_cache` не трогались. Перезапущен только `worker-bulk`
(без пересоздания, кэш HF в томе `mai_svalka_hf_cache` сохранён). `.env`: подняты только
дневные лимиты LLM/Vision (см. §3); `DEEPSEEK_API_KEY` не тронут и в отчёт не выводится.

### 1. Telegram `FileReferenceExpiredError` и гонка старта

| Файл | Что сделано |
|---|---|
| `scraper/scraper/tg/telethon.py` | `is_file_reference_expired` (по типу `telethon.errors.rpcerrorlist.FileReferenceExpiredError` или имени класса); `TelegramGateway.refresh_messages(entity, ids)` (`get_messages`, read-only); `download_document/download_photo(..., entity=, album_ids=)` ретраят загрузку после `FileReferenceExpiredError` (1+2 попытки), перечитывают сообщение/весь альбом и скачивают со свежим объектом; `message.raw` обновляется на месте |
| `scraper/scraper/tg/harvester.py` | `FILE_REFERENCE_TTL_MINUTES=45`, `needs_reference_refresh`, `refresh_post_views`; перед скачиванием пачки старше 45 минут сообщения перечитываются (`gateway.refresh_messages`); в `_process_document`/`_process_photo_unit` передаются `entity` и `album_ids` всех страниц серии |
| `scraper/scraper/scheduler.py` | `startup_sync_active()`: пока фоновый стартовый `full-sync` активен, `tick()` пропускается, а `auto_tg_sync()` возвращает `None` (убрана гонка: `[1/5] sync-tg-mai` больше не упирается в `telegram.lock` из-за параллельного AUTO TG SYNC); флаг сбрасывается в `finally` воркера |

### 2. `SoftTimeLimitExceeded` в `worker-bulk` (материалы 493/740/1186/1190)

| Файл | Что сделано |
|---|---|
| `backend/app/worker.py` | `@celery_app.task(..., soft_time_limit=INDEX_SOFT_TIME_LIMIT, time_limit=INDEX_TIME_LIMIT)` (1800/2100, из `INDEX_TASK_SOFT_TIME_LIMIT`/`INDEX_TASK_TIME_LIMIT`); `MAX_EMBED_CHUNKS=1500` — эмбеддинги только первых 1500 чанков, остальные пишутся с `embedding IS NULL` и `search_tsv`; `MAX_INDEX_CHUNKS=5000` — потолок строк чанков для аномальных файлов (68 МБ markdown = ~113k чанков), `content_text`/`materials.search_tsv`/файл в MinIO сохраняются целиком; `SoftTimeLimitExceeded` внутри цикла эмбеддингов ловится → досохраняет остаток без эмбеддингов и ставит `ready` с пометкой; `SoftTimeLimitExceeded` до индексации → `ready` + `SOFT_TIME_LIMIT_NOTE` (не `failed`) |
| `docker-compose.yml` | В `worker` и `worker-bulk` проброшены `INDEX_TASK_SOFT_TIME_LIMIT`, `INDEX_TASK_TIME_LIMIT`, `MAX_EMBED_CHUNKS` (+ `MAX_INDEX_CHUNKS` у `worker-bulk`) |
| `backend/app/config.py` | Поля `index_task_soft_time_limit=1800`, `index_task_time_limit=2100`, `max_embed_chunks=1500`, `max_index_chunks=5000` |
| `.env.example` | Новая секция «Фаза 20: индексация больших файлов» с дефолтами |

### 3. «Мусорный OCR», DeepSeek Vision и лимиты

| Файл | Что сделано |
|---|---|
| `backend/app/services/vision.py` | `is_noisy_ocr(text)`: низкая доля валидных слов ≥3 букв (кириллица/латиница), много одиночных букв, мало букв/цифр → OCR-мусор; `vision_trigger` теперь срабатывает и при `meaningful_chars >= 80`, если `is_noisy_ocr=True` (причина `triggered_noisy_ocr`), в рамках суточного бюджета и при неопределённом предмете |
| `backend/app/services/material_naming.py` | `is_noisy_title` (на базе `is_noisy_ocr`, маркер `[Фото…]/[Скан…]` не трогает); мусорные OCR-строки отбрасываются из `_clean_lines`/`description_from_text`/`title_from_text`; `needs_naming` видит шумный заголовок; `suggest_names` не сохраняет мусорный title — отдаёт в DeepSeek (`deepseek-flash`) или аккуратный фолбэк с предметом/типом; `_llm_names` отклоняет шумный ответ |
| `backend/app/worker.py` | `ai_title`/`vision_title` с `is_noisy_title` очищаются; мусорный/безликий существующий title заменяется результатом нейминга или Vision (`replace_title`/`new_title`) |
| `.env`, `.env.example`, `backend/app/config.py`, `scraper/scraper/settings.py` | `VISION_MAX_CALLS_PER_DAY=300`, `LLM_MAX_CALLS_PER_DAY=800`, `LLM_MAX_DAILY_YUAN=4.0`, `VISION_MAX_PAGES=2` (новые env применятся после пересоздания контейнеров) |
| `scraper/requirements.txt` | `pydantic>=2.0` зафиксирован (было в рабочей копии) |

### Тесты и состояние (факт)

| Проверка | Результат |
|---|---|
| `docker compose exec scraper python -m pytest tests -q` | **410 passed in 13.91s** (+5: `test_tg_file_reference.py` — ретрай/refresh альбома/45 мин; `test_tg_auto_sync.py` — блокировка AUTO TG при стартовом full-sync) |
| backend `python -m tests.test_deepseek_policy` | **ИТОГ: OK (8 проверок)** (+ `noisy_ocr_trigger`: «ПЕ ми 3 tere т)» → Vision) |
| backend `python -m tests.test_material_naming` | **ИТОГ: OK (9 проверок)** (+ `noisy_ocr_title`: DeepSeek/фолбэк с предметом) |
| backend `test_worker_llm` / `test_phase10_fixes` / `test_prod_architecture` / `test_privacy` / `test_llm_fallback` / `test_worker_photo_ocr` | **OK (6 / 9 / 5 / 13 / 23 / OK)** |
| `docker compose config -q` | exit 0 |
| БД: материалы 493, 740, 1186, 1190 | `status='processing'`, `error_message=NULL` |
| Redis `LLEN bulk` | **4** (493/740/1186/1190 поставлены в очередь `bulk`, `worker-bulk` перезапущен на новом коде) |

### Ограничения и следующие шаги

1. **Применить `.env`/compose-изменения**: `docker compose up -d --force-recreate backend worker worker-bulk bot scraper`
   (перед `backend`/`worker` — бэкап `hf_cache` по `docs/01_ARCHITECTURE.md §4`). Сейчас новый код
   подхвачен в `worker-bulk` (перезапущен); `backend`/`worker`/`scraper` ещё работают со старыми
   env (лимиты 400/100/3.0/1), процесс планировщика `scraper` нужно перезапустить.
2. Материалы 493/740/1186/1190 ждут/индексируются в `worker-bulk` (concurrency=1): первые 1500
   чанков с эмбеддингами, остальные — без (`embedding IS NULL`), файл и `search_tsv` полные.
3. Для 1186 (44 МБ) / 1190 (68 МБ) в `document_chunks` пишутся первые 5000 чанков
   (`MAX_INDEX_CHUNKS`), это отражено в `error_message` материала (`ready` + пометка).

## 2026-12-14 — Фаза 19: DeepSeek-only (`deepseek-flash`), экономия токенов, Vision, дневной стоп-кран

Ветка `feature/scraper`. Миграций **нет**. `docker compose down` не выполнялся, образы не
пересобирались, тома `db`/`minio`/`hf_cache` не трогались. В локальном `.env` обновлены
значения LLM-секции и добавлены новые ключи; существующий `DEEPSEEK_API_KEY` не тронут и в
отчёт не выводится. `gigachat` удалён из зависимостей `scraper/requirements.txt` и
`backend/pyproject.toml` (применится при следующей сборке образов).

### 1. Единый провайдер DeepSeek и отключение GigaChat

| Файл | Что сделано |
|---|---|
| `docker-compose.yml` | В `backend`, `worker`, `worker-bulk`, `bot`, `scraper` явно прокинуты `DEEPSEEK_API_KEY`, `DEEPSEEK_BASE_URL`, `LLM_PROVIDER`, `DEEPSEEK_MODEL=deepseek-flash` |
| `.env.example` | `LLM_PROVIDER=deepseek`, `LLM_FALLBACK_PROVIDER=none`, `WORKER_LLM_PROVIDER=deepseek`, `DEEPSEEK_MODEL=deepseek-flash`; убраны GigaChat-переменные; добавлены лимиты/флаги Фазы 19 |
| `.env` | `DEEPSEEK_MODEL=deepseek-flash`, `LLM_FALLBACK_PROVIDER=none`, `WORKER_LLM_PROVIDER=deepseek`, `SCRAPER_LLM_PROVIDER=deepseek`, `SCRAPER_LLM_FALLBACK_PROVIDER=`, новые лимиты/флаги; `DEEPSEEK_API_KEY` и legacy `GIGACHAT_CREDENTIALS` не удалялись (второй не используется) |
| `scraper/scraper/settings.py` | `LLM_PROVIDERS={"deepseek","stub"}`, legacy `gigachat` → `deepseek`, fallback по умолчанию пуст; новые поля лимитов/бюджета/Vision/досье/цен |
| `scraper/scraper/ai/client.py` | Переписан: `DeepSeekJSON` (`GigaChatJSON` — alias), JSON-режим, `reasoning_effort=none`, `max_tokens=LLM_MAX_OUTPUT_TOKENS`, учёт usage/¥, `last_call_ok`, `LLMBudgetExceeded`; GigaChat-вызовы удалены |
| `backend/app/config.py` | `deepseek_model=deepseek-flash`, `llm_fallback_provider=None`, `worker_llm_provider=deepseek`, поля лимитов/Vision/цен/бюджета |
| `backend/app/llm_client.py` | GigaChat убран из `PROVIDERS`/`provider_chain`, `fallback_provider()` → `None`, `gigachat_chat*` — заглушки без сети; DeepSeek async (живые: `reasoning_effort=low`), sync (фон: `none`, `max_tokens=400`, бюджет), добавлен `deepseek_vision_sync` |
| `backend/app/services/metadata_policy.py`, `material_naming.py` | Фоновые задачи переведены на DeepSeek (`deepseek`) |
| `backend/app/ai_service.py` | Статические инструкции/схема/справочник — в начало `system` (Context Caching), вход `<text>[:LLM_MAX_INPUT_CHARS]` |

### 2. Политика «DeepSeek только когда реально нужен»

| Файл | Что сделано |
|---|---|
| `scraper/scraper/ai/classifier.py` | Сначала бесплатные правила: `SubjectIndex` по имени файла, пути URL/GitHub, `topic_title`, заголовку/подписи; при `confidence >= 0.7` DeepSeek не вызывается (`classification_source=rules`). Иначе LLM: компактный справочник 24 предметов в `system`, только начало текста ≤ `LLM_MAX_INPUT_CHARS=3000`. При стоп-кране/недоступности — нейтральная классификация (на модерацию), без демо-предмета |
| `scraper/scraper/ai/prompts.py` | `build_classifier_system` / `build_profiler_system` (правила → JSON-схема → справочник), `build_classifier_user` / `build_profiler_user` — только динамика в пределах лимита входа |
| `scraper/scraper/ai/profiler.py` | Статический system + обрезка входа; при `last_call_ok=False` (стоп-кран/ошибка) досье не сохраняется |
| `scraper/scraper/autoheal.py` | `should_call_llm_for_material` (clean / `heal_retry_count>=3` / уверенный `subject_id` без жалобы → без LLM); добор предмета через DeepSeek только для «грязных»; сводка бюджета после циклов fast/deep |
| `scraper/scraper/maintenance.py` | `needs_dossier` по `DOSSIER_MIN_NEW_REVIEWS=3` (новые отзывы/отсутствие досье); `run_reports` сначала бесплатные правила (шум/SubjectIndex), затем LLM; сводка бюджета |
| `scraper/scraper/repository.py` | `dossier_candidates` отдаёт `reviews_count`/`new_reviews_count`; `teachers_needing_profile`/`count_teachers_needing_profile` — SQL-троттлинг новых отзывов (`force`/`only_missing_subjects` без троттлинга) |
| `scraper/scraper/scheduler.py`, `tg/pipeline.py` | `profile_pending` передаёт `min_new_reviews`; в классификатор Telegram передаётся `topic_title`; лог LLM без GigaChat |

### 3. Экономный Vision и дневной стоп-кран

| Файл | Что сделано |
|---|---|
| `scraper/scraper/ai/budget.py` | **новый**: Redis RESP2 `llm_budget:{YYYY-MM-DD}:*` (TTL до 00:00 МСК) + JSON fallback `LLM_BUDGET_STATE`; лимиты 400 text/100 vision/3.0¥; `reserve_call`, `record_usage` (`prompt_tokens`, `prompt_cache_hit_tokens`, `completion_tokens`, ¥), `format_cycle_summary`/`log_cycle_summary` |
| `backend/app/llm_budget.py` | **новый**: те же ключи/лимиты для backend/worker-bulk (redis-py + JSON fallback); живой `/search/ai` не блокируется |
| `backend/app/services/vision.py` | **новый**: `vision_trigger` (изображение/скан + OCR < 80 осмысленных символов + `subject_id` не определён правилами), `prepare_page_images` (≤1 страница, ≤1280 px, JPEG q75), `describe_pages` (строгий JSON, `parse_vision_json`) |
| `backend/app/services/image_ocr.py` | `pdf_is_scan` — проверка отсутствия текстового слоя |
| `backend/app/worker.py` | Vision подключается только по двойному триггеру; `summary` добавляется в `content_text` (→ `document_chunks`) и `search_tsv`; `title`/`description`/`discipline`/`teacher`/`type`/`subject_id` заполняются при пустых значениях (subject_hint матчится по справочнику без LLM); авто-нейминг не вызывает LLM повторно при наличии Vision |

### Тесты и живые проверки (факт)

| Проверка | Результат |
|---|---|
| `docker compose exec scraper python -m pytest tests -q` | **404 passed** in ~12 s (включая новые `test_deepseek_policy.py`: reasoning_effort=none, обрезка входа 3000, бесплатные правила без DeepSeek, троттлинг досье, стоп-кран 3¥, gate автохила) |
| backend `python -m tests.test_deepseek_policy` | **ИТОГ: OK (7 проверок)** — GigaChat disabled, payload/бюджет, стоп-кран (живой не блокируется), Vision-триггер, сжатие 1280 JPEG, Vision payload, строгий JSON |
| backend `test_llm_fallback` / `test_worker_llm` / `test_phase10_fixes` / `test_prod_architecture` | **OK (23 / 6 / 9 / 5)** |
| backend `test_material_naming` / `test_worker_photo_ocr` / `test_privacy` | **OK (8 / OK / 13)** |
| Живой Text JSON (`api.deepseek.com`, `deepseek-flash`, 1 вызов) | валидный JSON `{"ok": true, ...}`; prompt 81 / completion 21 токен; **¥0.000165** |
| Живой Vision (`deepseek-flash`, PNG с надписью, 1 вызов) | валидный JSON (`title`, `subject_hint=Физика`, `summary`, `confidence=0.9`); prompt 465 / completion 120 токенов; **¥0.000945** |
| `docker compose config -q` | exit 0 |

### Ограничения и следующие шаги

1. **Применить env/compose-изменения**: `docker compose up -d --force-recreate backend worker worker-bulk bot scraper`
   (перед пересозданием `backend`/`worker` — бэкап кэша HuggingFace по `docs/01_ARCHITECTURE.md §4`;
   `docker compose down` не нужен). Код `scraper`/`backend` уже смонтирован, но новые переменные
   `.env` попадут в контейнеры только при пересоздании.
2. Цены расчёта ¥ заданы оценочно (`DEEPSEEK_PRICE_*_PER_M=0.1/1.0/4.0` юаней за 1M токенов) —
   при необходимости уточнить по актуальному прайсу в `.env`.
3. Существующие `GIGACHAT_CREDENTIALS`/legacy-поля в `.env`/`settings`/`config` оставлены для
   обратной совместимости конфигов, но код их не использует и сетевых обращений к GigaChat нет.

## 2026-12-14 — Фаза 18: автономная прод-архитектура (время, автохил, две очереди, 100 МБ, dHash)

Ветка `feature/scraper`. Применена миграция **`c7d2e9f4a1b8`** (`alembic upgrade head`,
`alembic current` = head). В реальный `.env` добавлены новые рабочие ключи (существующие не
тронуты), `GigaChat`-конфиг/клиент/модель не менялись, `docker compose down` не выполнялся,
тома `hf_cache`/`db`/`minio` не трогались. Образы не пересобирались — изменения Dockerfile
(`tzdata`) и compose применятся командой `docker compose up -d --build`.

### 1. Московское время и гибкие интервалы

| Файл | Что сделано |
|---|---|
| `docker-compose.yml` | `TZ=Europe/Moscow` для `backend`, `worker`, `worker-bulk`, `bot`, `scraper` (+ `tg_collector`); `scraper` `mem_limit: 512m → 1536m`; явные bind-mount `./scraper/seed:/app/seed` и `./scraper/.state:/app/.state`; backend видит `./scraper/seed` и `./scraper/.state` как `/scraper` (`SCRAPER_DIR=/scraper`) |
| `backend/Dockerfile`, `scraper/Dockerfile` | `tzdata` в apt-пакеты |
| `.env`, `.env.example` | `TZ=Europe/Moscow`, `TG_AUTO_SYNC_ENABLED=true`, `TG_SYNC_MINUTES=30`, `GITHUB_SYNC_HOURS=24`, `WEB_HARVEST_HOURS=24`, `REVIEWS_SYNC_DAYS=7`, `AUTOHEAL_FAST_MINUTES=45`, `AUTOHEAL_DEEP_CRON=0 4 * * 0`, `STARTUP_SYNC_IF_STALE_HOURS=6`, `MAX_UPLOAD_MB=100`, `MAX_UPLOAD_REQUEST_MB=300`, `TG_MAX_FILE_MB=100`, `GITHUB_MAX_FILE_MB=100`, `SCRAPER_MAX_FILE_MB=100`, `UGC_MAX_FILE_MB=100`, `OCR_MAX_SCAN_PAGES=25` |
| `scraper/scraper/settings.py` | новые поля `github_max_file_mb`, `github_sync_hours`, `web_harvest_hours`, `reviews_sync_days`, `autoheal_fast_minutes`, `autoheal_deep_cron`, `startup_sync_if_stale_hours`; `TG_SYNC_MINUTES` (fallback `TG_SYNC_INTERVAL_MINUTES`); лимиты 100 МБ; `SCRAPER_FULL_SYNC_ENABLED` по умолчанию `false` (legacy-цикл, CLI `full-sync` сохранён) |
| `scraper/scraper/scheduler.py` | `interval_due`, `cron_matches`/`cron_due` (5 полей, вс 04:00 МСК), `maybe_run_github_sync` (SHA-пречек), `maybe_run_web_harvest`, `maybe_run_reviews`, `maybe_run_autoheal_fast`, `maybe_run_autoheal_deep`, `process_sync_requests` (Redis-очередь точечных задач), `is_startup_sync_stale` + `start_startup_sync_if_stale` (фоновый поток под `pipeline.lock`) |
| `scraper/scraper/full_sync.py` | `github_repos_to_check`, `fetch_repo_head_shas` (`/repos/{repo}/commits?per_page=1`), `changed_repos`; `stage_sync_github` пропускает скачивание при неизменных SHA (`skipped: sha_unchanged`), SHA хранятся в `scheduler_state.json`; `sync_single_github(repo)` |
| `scraper/scraper/sync_queue.py` | **новый**: минимальный RESP2-клиент (stdlib `socket`) для списка `scraper:sync_requests` (`LPOP`) + `parse_sync_job` |
| `scraper/scraper/storage.py` | `download_object(key)` (SigV4 GET) для backfill dHash |

### 2. Двухуровневый инкрементальный автохил

| Файл | Что сделано |
|---|---|
| `backend/alembic/versions/c7d2e9f4a1b8_autoheal_fields.py` | **новый**: `materials.heal_retry_count` (0..3, CHECK `ck_materials_heal_retry`), `materials.markup_quality` (`clean|dirty|unknown`, CHECK), индекс `ix_materials_autoheal`; `markup_quality='clean'` для `ready` c `subject_id NOT NULL` |
| `backend/app/models.py`, `scraper/scraper/models.py` | поля и CHECK-констрейнты добавлены в модели |
| `scraper/scraper/autoheal.py` | **новый**: `run_autoheal_fast` (только грязные/новые: `subject_id IS NULL`, `confidence < 0.7`, открытая жалоба, `status='failed'`, новые непроверенные; `heal_retry_count < 3`; чисто размеченные не попадают в выборку), `run_autoheal_deep` (дубли по `file_hash`/dHash, осиротевшие объекты MinIO, дерево, жалобы), `is_clean_state` |
| `scraper/scraper/repository.py` | `AUTOHEAL_FAST_CANDIDATES_SQL`, `autoheal_candidates`, `materials_autoheal_state`, `increment_heal_retry`, `set_markup_quality`, `duplicate_material_pairs` |

### 3. Мгновенный триггер добавления источников из админ-бота

| Файл | Что сделано |
|---|---|
| `backend/app/services/source_commands.py` | **новый**: `parse_add_tg`/`parse_add_github`/`parse_add_site`, идемпотентная запись в `seed/tg_channels.yaml`/`.state/tg_chats.txt`, добавление repo в `web_sources.config_json.seed_repos`, создание `web_sources` для сайта, `enqueue_sync_request` (Redis `RPUSH scraper:sync_requests`) |
| `backend/app/routers/scraper_admin.py` | `POST /scraper/sources/add-tg|add-github|add-site` (только `X-Admin-Token`) |
| `backend/app/bot.py` | команды `/add_tg`, `/add_github`, `/add_site` строго для `TG_ADMIN_CHAT_ID`; ответ с результатом и статусом немедленного запуска |

### 4. Две очереди приоритетов (`high` / `bulk`)

| Файл | Что сделано |
|---|---|
| `backend/app/worker.py` | `task_default_queue="high"`, `task_routes`, `enqueue_process_document(material_id, key, queue="high|bulk")` через `apply_async(queue=...)` |
| `backend/app/services/materials_service.py` | параметр `task_queue` (по умолчанию `high`), `enqueue_process_document` через `asyncio.to_thread` |
| `backend/app/routers/ingest.py` | scraper-ingest → `task_queue="bulk"` |
| `backend/app/routers/materials.py` | reprocess → `bulk` |
| `backend/app/seeds/sanitize_anonymous_materials.py` | `send_task(..., queue="bulk")` |
| `docker-compose.yml` | `worker`: `-Q high,celery`; новый сервис `worker-bulk`: `-Q bulk --concurrency=1`, `cpus: 2.0`, `mem_limit: 3g`, `restart: unless-stopped` |

### 5. Лимит 100 МБ, OCR-бомбы, фикс `tsvector`

| Файл | Что сделано |
|---|---|
| `backend/app/config.py` | `max_upload_mb=100`, `max_upload_request_mb=300`, `ugc_max_file_mb=100`, `ocr_max_scan_pages=25` |
| `backend/app/services/tsvector.py` | **новый**: `trim_for_tsvector` / `search_tsv_source` — обрезка до 500 КБ UTF-8 без разрыва символа, NUL удаляется |
| `backend/app/worker.py` | `OCR_MAX_PAGES = OCR_MAX_SCAN_PAGES` (25); `to_tsvector` получает обрезанный `:tsv_text`/`:tsv_content` (полная разбивка на `document_chunks` сохраняется целиком) |
| `backend/app/services/materials_service.py`, `routers/materials.py`, `services/reports_service.py`, `seeds/backfill_material_titles.py`, `seeds/sanitize_anonymous_materials.py`, `scraper/scraper/repository.py` | `to_tsvector` защищён `left(..., 200000)` / `search_tsv_source` |
| `scraper/scraper/tg/harvester.py`, `adapters/github_mai.py`, `seed/sources.yaml` | лимит 100 МБ (`TG_MAX_FILE_MB`, `GITHUB_MAX_FILE_MB`; скачивание потоково в файл/SpooledTemporaryFile) |
| `backend/app/bot.py` | лимит Bot API 20 МБ обработан без исключений: понятный ответ со ссылкой на веб-форму `/upload` (до 100 МБ) |

### 6. Backfill dHash и проверки

| Файл | Что сделано |
|---|---|
| `scraper/scraper/backfill_dhash.py` | **новый**: `run_backfill_dhash` — идемпотентно считает dHash по первому изображению PDF/картинки (pypdf + Pillow) и пишет в `material_phashes` (`ON CONFLICT DO NOTHING`); `dhash_from_pdf_bytes`, `dhash_for_material_file`, `phash_hex` |
| `scraper/scraper/__main__.py` | CLI `backfill-dhash --limit --dry-run`, `autoheal --mode fast|deep --limit --dry-run` |
| `backend/tests/test_prod_architecture.py` | **новый**: tsvector >1.5 МБ (реальный PG), порог OCR 25, CHECK `heal_retry_count <= 3`, парсинг `/add_*`, лимиты 100 МБ |
| `scraper/tests/test_prod_architecture.py` | **новый**: cron/интервалы/стартовый сбор, выборка автохила, SHA GitHub, очередь, backfill, лимиты |
| `scraper/tests/test_tg_auto_sync.py`, `test_tg_settings_gate.py`, `test_github_mai.py`, `test_tg_discovery_and_pipeline.py`, `backend/tests/test_phase10_fixes.py` | обновлены ожидания под лимит 100 МБ и `enqueue_process_document(queue=...)` |

### Проверки (факт)

| Проверка | Результат |
|---|---|
| `pytest tests -q` (scraper) | **405 passed in 21.96s** |
| backend `python -m tests.test_prod_architecture` | **ИТОГ: OK (5 проверок)** |
| backend регрессия (`test_phase10_fixes`, `test_ugc_layers`, `test_privacy`, `test_reports_heuristic`, `test_worker_photo_ocr`) | **OK (9 / 8 / 13 / 3 / OK)** |
| `alembic upgrade head` | `b4e8d2f6a1c3 → c7d2e9f4a1b8`, `alembic current` = `c7d2e9f4a1b8` |
| `scraper backfill-dhash` | **223** фото обработано, **223** записей в `material_phashes`, 0 ошибок; повторный `--dry-run` → `candidates: 0` |
| 2 `failed`-материала (493, 740) | статус `processing`, `error_message=NULL`, 2 задачи в Redis-очереди `bulk` (`LLEN bulk = 2`) |
| `docker compose config -q` | exit 0; контейнеры с `TZ: Europe/Moscow` |

## 2026-12-14 — Фаза 17: полностью автоматический сбор (Telegram/GitHub/сайты) и автохил

Ветка `feature/scraper`. Миграций **нет**, `.env` не менялся (новые ключи только в
`.env.example` с безопасными дефолтами), образы не пересобирались, `docker compose down`
не выполнялся, тома `db`/`minio`/`hf_cache` не трогались. Перезапуск/пересоздание `scraper`
для применения нового entrypoint — за пользователем (`docker compose up -d scraper`).

### 1. Персистентность и приватные чаты

| Файл | Что сделано |
|---|---|
| `docker-compose.yml` | `scraper.command` → `python -u -m scraper scheduler`; явный bind-mount `./scraper/.state:/app/.state` у `scraper` и `tg_collector` (чекпоинты, сессия, `tg_chats.txt` переживают пересоздание); `restart: unless-stopped` уже был |
| `scraper/.state/tg_chats.txt` (gitignored) | 5 числовых id учебных мегагрупп-форумов: `-1002952183324`, `-1003505936948`, `-1003012967605`, `-1002893460657`, `-1003014351506` |
| `.gitignore` | проверено: `scraper/.state/` и `*.session*` уже игнорируются — id/сессия в Git не попадут |

### 2. Telegram-скрапер: топики, лимиты, чекпоинты

| Файл | Что сделано |
|---|---|
| `scraper/scraper/settings.py` | `TG_MAX_FILE_MB` 30→**50** (согласовано с backend `MAX_UPLOAD_MB=50`, жёсткий потолок 200 МБ); новые `TG_CHATS_FILE`, `TG_LOCK_WAIT_SECONDS`, `TG_AUTO_SYNC_ENABLED`, `TG_SYNC_INTERVAL_MINUTES=180`, `TG_SYNC_MAX_MESSAGES=1500`, `TG_SYNC_MAX_FILES=0`, `TG_SYNC_MAX_PER_CHANNEL=0`, `SCRAPER_FULL_SYNC_*`, `SCRAPER_SCHEDULER_STATE` |
| `scraper/scraper/tg/discover.py` | `DEFAULT_CHATS_PATH`, `load_chat_list()` — парсинг `tg_chats.txt` (комментарии, дубликаты, хэндлы; инвайты отбрасываются) |
| `scraper/scraper/tg/harvester.py` | `collect_channel_refs()` — без `--channels` читает **оба** источника (`approved` + `tg_chats.txt`); `resolved_chats_path()`; `GENERAL_TOPIC_ID=1`, `clean_topic_title()`, `attach_topic_titles()`; `TgPost.topic_id/topic_title`; название топика идёт в контекст привязки (`binding_from_context(..., topic_title=)`) и в `payload_json` (`tg_topic_id`, `tg_topic_title`); лимит документа/фото из `settings.tg_max_file_bytes` (+ проверка фактического размера после скачивания); forward-обход истории `fetch_history(..., reverse=True)`; чекпоинт двигается на фактически обработанный id (`processed_last_id`) и не перескакивает непросмотренное при обрыве по бюджету; чекпоинт всегда мёржится целиком (другие каналы не теряются); `SyncStats.topics_seen` |
| `scraper/scraper/tg/types.py` | `TgTopic`, `topic_id_of()` (из `reply_to.forum_topic/reply_to_top_id/reply_to_msg_id`), `topic_view()`, поля `TgMessage.topic_id/topic_title` |
| `scraper/scraper/tg/telethon.py` | `fetch_history(reverse=, reply_to=)`, `fetch_topics()` (пагинация `GetForumTopicsRequest`); `session_lock_path()` и file-lock Telethon-сессии в `TelegramGateway.__aenter__/__aexit__` и в `tg-login`/`tg login` |
| `scraper/scraper/__main__.py` | `sync-tg-mai`: `--chats-file`, `--max-messages 0 → TG_SYNC_MAX_MESSAGES (1500)`, resume по умолчанию (`--fresh` — с нуля); новая read-only команда `tg-probe-chat --chat ID --limit N`; новая команда `full-sync` |

### 3. Полная автоматика

| Файл | Что сделано |
|---|---|
| `scraper/scraper/locks.py` | `FileLock` (`flock` в `/app/.state`, Windows-фолбэк `msvcrt`, reentrant для вложенных вызовов), `pipeline_lock()` (`pipeline.lock`), `telegram_lock()` (`telegram.lock`), `lock_is_held()`; старые функции `/tmp/overnight.lock` сохранены |
| `scraper/scraper/full_sync.py` | **новый**: `run_full_sync()` — под `pipeline.lock` последовательно `sync-tg-mai → sync-github-mai → harvest-materials → overnight → autonomous_maintenance`, маркеры `[i/5] <этап>: START/OK|SKIPPED|FAILED`, лог `/app/.state/full_sync.log`, состояние в `scheduler_state.json` |
| `scraper/scraper/scheduler.py` | тик под `pipeline.lock` (если занят — skip); ночной full-sync по окну `SCRAPER_FULL_SYNC_HOUR_FROM/TO` (2–5 UTC) раз в 24 ч; инкрементальный `auto_tg_sync()` каждые `TG_SYNC_INTERVAL_MINUTES` (180 мин) с записью `last_tg_sync_at`; health отдаёт `last_tg_sync_at`/`last_full_sync_at` |
| `scraper/scraper/harvest.py`, `overnight.py` | обёртки берут `pipeline.lock` (reentrant) до `/tmp/overnight.lock` — ручные запуски не пересекаются с full-sync/тиком |
| `scraper/tests/test_tg_auto_sync.py` | **новый**: 12 тестов (парсинг `tg_chats.txt`, объединение источников, топики, лимиты, forward-чекпоинт, flock, порядок этапов/маркеры/занятый lock, интервалы, авто-TG-сбор) |

### 4. Проверка

| Проверка | Результат |
|---|---|
| `pytest tests -q` (scraper) | **395 passed in 21.80s** (+12 новых; обновлены ожидания `TG_MAX_FILE_MB=50` и порог 60 МБ в старом тесте) |
| `tg-probe-chat -1003505936948 --limit 500` | форум, **7 топиков**, **500 сообщений** (id 1800–2314), **18 фото**, **21 документ**; по веткам: «Попиздеть» 322, «Боже храни нас» 127, «Матанчик 2 сем» 26, «Общая физика 2 сем» 21 |
| `tg-probe-chat -1003012967605 --limit 500` | форум, **36 топиков**, **500 сообщений** (id 1734–2284), **243 фото**, **18 документов**; ветки «3 электротехника…», «3. Теория графов», «3 общая физика», «3 дифуры лк» и др. |
| `sync-tg-mai --dry-run --max-messages 100` (без `--channels`) | каналов **6** (`mai_konspekty_pmi` + 5 id), топиков **122**, сообщений 500, фото 95, документов 49, `errors=0`, `ingest_failures=0`; чекпоинт не изменён (10:29) |
| Все 5 чатов доступны | ранее недоступный `-1002893460657` («09.03.04 ПрогИнж 2025») теперь резолвится (5 топиков) |

### Ограничения и следующие шаги

1. **Контейнер `scraper` не пересоздавался** — новый entrypoint/явный mount применятся
   после `docker compose up -d scraper` (безопасно для `hf_cache`; `backend`/`worker` не трогать).
   До этого процесса код CLI/тестов уже новый (bind-mount), но фоновый планировщик старый.
2. `tg_photos_checkpoint.json` в `.state` — легаси-файл прошлых ручных скриптов, кодом не
   читается; актуальный чекпоинт — `tg_sync_checkpoint.json`.
3. Первый боевой прогон идёт **от старых сообщений к новым** (`reverse=True`, 1500 на канал
   за проход) и продолжает со следующего прогона; `--fresh` начинает с `min_id=0`.
4. Авто-TG-сбор запустится на первом же тике после пересоздания `scraper` (сразу 6 каналов
   без бюджетов файлов — при необходимости ограничить `TG_SYNC_MAX_FILES`).

## 2026-12-14 — Фаза 16.1: аудит, `/reports` в боте, изоляция карантина, шапка 390px

Ветка `feature/scraper`. Миграций **нет**, `.env` не менялся (K-3 — вариант A),
образы не пересобирались, тома `db`/`minio`/`hf_cache` не трогались. Перезапускался
только `bot` (`docker compose restart bot`); `backend` подхватил код через
`uvicorn --reload`, `frontend` — через Vite HMR.

### 1. Бот: `Invalid port: '8000http:'` (P0)

| Файл | Что сделано |
|---|---|
| `backend/app/services/tg_upload_flow.py` | новый `api_url(base, path)`: абсолютный URL не дублируется, относительный получает ровно один `API_URL` |
| `backend/app/bot.py` | `_api_call` → `flow.api_url(API_URL, path)` (было `f"{API_URL}{path}"`, отсюда `http://backend:8000http://…`); `_send_report_cards`/`_send_ugc_cards` → `(sent, errors)` с логом кода/тела; `cmd_reports`/`cmd_mod` пишут «Ошибок: N»; `moderation_poll_once` → `(sent, error)`; `reports_poll_once` логирует не-200 и на первом проходе отправляет `auto_quarantined`; стартовый WARNING о fallback `BOT_INGEST_TOKEN`; легаси `process_type` переведён на `/internal/ugc/materials` (+`discipline`/`type`, лимит 20 МБ) |

### 2. Жалобы: авто-карантин фото-материалов (K-4, вариант C)

| Файл | Что сделано |
|---|---|
| `backend/app/services/reports_service.py` | `auto_photo_without_text()`: тег `photo-material`/`scan-material` (или `[Фото…]`/`[Скан…]` в заголовке) + пустое/авто-описание `Фотоматериал из N стр. …` → материал считается «без смысловых метаданных» и при 0 чанков + `trash` уходит в `pending` с первой жалобы; для остальных остаётся порог 2 разных `reporter_key`. `resolve_report(..., quarantine_material=True)` — ручной карантин с `old_moderation_status`/`old_moderation_note` в логе |
| `backend/app/routers/reports.py` | `ReportResolve.quarantine_material` (400 при одновременном `quarantine+restore`); жалоба на `pending`/`rejected` → 404 (не подтверждаем скрытый id) |

### 3. Изоляция карантина (P1) и устойчивость

| Файл | Что сделано |
|---|---|
| `backend/app/routers/materials.py` | `GET /materials/download/{key}` → 404 для не-`approved` без `X-Admin-Token`; `process_document.delay` через `asyncio.to_thread` |
| `backend/app/routers/structure.py` | `moderation_status = 'approved'` в `_EFF_MATERIAL_INSTITUTE`, `_MATERIAL_COUNTS_SQL`, `_SUBJECT_MATERIALS_CTE` |
| `backend/app/routers/teachers.py` | фильтр `approved` в материалах карточки; `LIKE`-экранирование `q`/`subject` (`contains_pattern`/`starts_with_pattern`) |
| `backend/app/routers/profile.py` | `_FAV_MATERIAL_SQL` только `approved`; добавление скрытого материала в избранное → 404 |
| `backend/app/routers/votes.py` | голос за не-`approved` → 404 |
| `backend/app/routers/moderation.py` | `reject`: сначала БД-транзакция, затем удаление объектов MinIO (нет «pending без файлов») |
| `backend/app/services/materials_service.py` | при сбое вставки/коммита загруженные объекты MinIO удаляются; ошибка `process_document.delay` не роняет сохранение |

### 4. Frontend: шапка на 390px

| Файл | Что сделано |
|---|---|
| `frontend/src/components/ProfileChip.tsx` | чип `max-w-[8rem]` на `<sm` (`sm:max-w-[13rem]`), `min-w-0` у текста, `title` = полный шифр + действие |
| `frontend/src/App.tsx` | `nav` `px-3 sm:px-8`: логотип и правый блок в одной строке |

### Тесты и смоук (факт)

| Проверка | Результат |
|---|---|
| `tests.test_bot_api_urls` (**новый**, чистый) | **OK (4)** |
| `tests.test_bot_api_probe` (**новый**, в контейнере `bot`) | **OK (6)** — `/reports`, `/moderation/queue`, `/scraper/moderation` → **200** |
| `tests.test_reports_heuristic` (**новый**, чистый) | **OK (3)** — реальные поля `#1024` ловятся, осмысленный скан — нет |
| `tests.test_moderation_isolation` (**новый**, HTTP+БД+MinIO, с уборкой) | **OK (17)** |
| backend регрессия (`test_reports`, `test_ugc_pipeline`, `test_privacy`, `test_moderation_view`, `test_ugc_layers`, `test_tg_upload_flow`) | **27 / 12 / 13 / 8 / 8 / 6 — OK** |
| `docker compose exec -T frontend npm run build` | **OK**, `tsc` 0 ошибок, `✓ built in 55.80s` |
| Логи `bot` после рестарта | `Invalid port` — **0**, `GET /reports?status=open` / `auto_quarantined` → **200** |
| Живой стенд | `/m/1024` → **404**, `/materials/download/…` → **404**, `/reports?status=auto_quarantined` → **200** (тикет #42) |
| Состояние после тестов | `materials` 1015, `user_reports` **1** (реальный #42), `material_files` 1015, `document_chunks` 38678, `material_phashes` 0, `upload_prefs` 0 |

### Скриншоты (`.screenshots/`)

`debug_01_mobile_header_group.png` (CSS 390×844: `SD`, поиск, чип группы,
«Кабинет ★3», `+` — в одной строке, `header` 89 px);
`debug_02_material_quarantine_or_404.png` (`/m/1024` → «Материал не найден»).

## 2026-12-14 — Фаза 16: жалобы на материалы, баг-репорты, авто-триаж, 4 UI-фикса

Ветка `feature/scraper`. **Одна миграция** `b4e8d2f6a1c3` (применена:
`alembic upgrade head`). `.env` не перезаписывался — новые ключи только в
`.env.example` (`REPORTS_RATE_PER_HOUR=5`, `REPORTS_RATE_PER_DAY=25`,
`REPORTS_MAX_ATTACHMENT_MB=10`). Образы **не пересобирались**, тома `db`/`minio`/`hf_cache`
не трогались, `docker compose down` не выполнялся, новых зависимостей нет.

### 1. Backend: приём жалоб/багов и безопасный авто-триаж

| Файл | Что сделано |
|---|---|
| `backend/alembic/versions/b4e8d2f6a1c3_user_reports.py` | **новый**: таблица `user_reports` (`kind material_report|bug_report`, `material_id` FK `ON DELETE SET NULL`, `category`, `description`, `page_url`, `client_meta` JSONB, `attachment_key`, `reporter_key`, `status open|auto_fixed|auto_quarantined|resolved|dismissed`, `resolution_note`, `auto_action_log` JSONB, `created_at/updated_at`), CHECK по `kind`/`status`, индексы `(status, kind, created_at)` и `(material_id, reporter_key)` |
| `backend/app/models.py` | модель `UserReport` (JSONB) |
| `backend/app/services/reports_service.py` | **новый**: `reporter_key_for` (хэш cookie/IP), `sanitize_description`, `sanitize_client_meta` (viewport/user_agent/console_errors ≤4 КБ), `save_attachment` (magic bytes → image, ≤10 МБ, `probe_image`, EXIF-очистка `ugc_photos.normalize_page` → MinIO `reports/…`), лимитер `SlidingWindowLimiter(namespace="reports", 5/час, 25/сутки)`, авто-триаж: `pii` → маскировка + `auto_fixed` (diff old/new), `trash`/`broken_file` → карантин `pending` при ≥2 разных `reporter_key` **или** 0 чанков + эвристика шума (`auto_quarantined`, MinIO-файл цел), `duplicate` (ID / sha256 / dHash) → карантин дубля, `wrong_meta` → `open` + `queued_for_classifier`, `bug_report` → тег подсистемы; `resolve_report` (откат карантина по `old_moderation_status`, подтверждённое удаление файлов), `export_markdown` |
| `backend/app/routers/reports.py` | **новый**: `POST /reports` (JSON и multipart, 409 на повторную жалобу того же `reporter_key`, 429 + `Retry-After`, 413/415/422), `GET /reports?status=&kind=` (админ), `GET /reports/export.md` (админ, Markdown), `PATCH /reports/{id}` (`resolved`/`dismissed`, `restore_material`, `delete_material`) |
| `backend/app/config.py` | `reports_rate_per_hour=5`, `reports_rate_per_day=25`, `reports_max_attachment_mb=10` |
| `backend/app/main.py` | подключён `reports.router` |
| `backend/app/services/ugc_limits.py` | **баг-фикс**: `_redis_state` распаковывал 3 результата пайплайна в 2 переменные (`ValueError` → окно всегда читалось из пустой памяти → лимит не срабатывал при живом Redis); теперь `_removed, oldest_rows, count` |

### 2. Scraper: `--only reports` в «самохиле»

| Файл | Что сделано |
|---|---|
| `scraper/scraper/repository.py` | `open_report_rows`, `quarantine_material_for_report` (только `pending`, старые значения), `update_material_meta_fields` (whitelist + `changes old/new`), `set_report_status` |
| `scraper/scraper/maintenance.py` | `MODULES += "reports"`; `run_reports` (лимит `REPORTS_BATCH_LIMIT=20`, `dry_run` без БД и LLM, LLM + эвристика; мусор → только карантин `pending`, `wrong_meta` — правка при `confidence ≥ 0.8`); ветка в `run_maintenance` (входит в ночной `maybe_run_nightly`) |
| `scraper/scraper/__main__.py` | `--only` принимает `reports` |

### 3. Telegram-бот

| Файл | Что сделано |
|---|---|
| `backend/app/bot.py` | `/reports` (только `TG_ADMIN_CHAT_ID`) с кнопками «✅ Закрыть» / «↩️ Вернуть из карантина» / «🗑 Удалить материал»; callback `rep:resolve|restore|delete:{id}` → `PATCH /reports/{id}`; фоновый `reports_notify_worker` (`TG_REPORT_POLL_SECONDS`, 60 c) шлёт уведомления в `TG_ADMIN_CHAT_ID`, если переменная задана |

### 4. Frontend

| Файл | Что сделано |
|---|---|
| `frontend/src/components/HeaderSearch.tsx` | мета-строка результатов через `formatDiscipline`/`cleanMetaText` — `[не указано]`/технические заглушки не выводятся |
| `frontend/src/lib/labels.ts` | `cleanMetaText` понимает плейсхолдеры в скобках (`[не указано]`, `(пусто)`) |
| `frontend/src/pages/MaterialPage.tsx` | бейдж «СКАН БЕЗ ТЕКСТА» в стиле `MaterialCard` (вместо «Только скачивание»), контраст бейджа института `text-slate-200`, кнопка «Пожаловаться» рядом с «В избранное» + `ReportModal` |
| `frontend/src/components/ReportModal.tsx` | **новый**: причины (мусор/неверный предмет/ПДн/дубль/битый файл), комментарий, скриншот ≤10 МБ, `POST /reports`, честный toast (`auto_quarantined`/`auto_fixed`/open) |
| `frontend/src/components/BugReportModal.tsx` | **новый**: область, описание, скриншот; автоматически `location.href`, `innerWidth×innerHeight`, `userAgent`, ошибки окна (`console_errors`), строка «Прикрепим адрес страницы и размер экрана» |
| `frontend/src/App.tsx` | кнопка «Сообщить о баге» в футере + модалка; мобильная навигация: `NavItem` со `scrollIntoView({inline:"center", block:"nearest"})` для активной вкладки и `pr-6` у контейнера |
| `frontend/src/components/SearchableSelect.tsx` | контраст: `text-slate-200`, `placeholder:text-slate-300`, пункты списка `text-slate-200` |
| `frontend/src/pages/UploadPage.tsx` | номер страницы `Стр. N` — полупрозрачный бейдж поверх миниатюры (слева сверху), кнопки `↑ ↓ 🗑` ровной строкой снизу |
| `frontend/src/api.ts` | `submitReport(formData)` + `ReportSubmitResult` |

### 5. Тесты, миграция, сборка и smoke

| Проверка | Результат |
|---|---|
| `alembic upgrade head` | `f2b7c9d1a4e6 → b4e8d2f6a1c3`, `alembic current` = `b4e8d2f6a1c3 (head)` |
| `backend python -m tests.test_reports` | **ИТОГ: OK (27 проверок)**: EXIF-очистка, `pii → auto_fixed`, порог 2 жалоб → `auto_quarantined`, MinIO-файл цел, скрыт из `/materials` (404 карточка), откат в `approved`, 0 чанков + шум → карантин, дубль по ID, тег бага, HTTP 200/409/429 + `Retry-After`, 403 без токена, очистка БД/Redis |
| `scraper pytest tests -q` | **383 passed in 18.67s** (было 379; +4 теста `--only reports`) |
| backend регрессия (`test_privacy`, `test_ugc_layers`, `test_security_p0`, `test_moderation_view`, `test_ugc_pipeline`) | **OK (13 / 8 / 9 / 8 / 12)** |
| `npm run build` (frontend) | **OK**, `tsc` 0 ошибок, `✓ built in 43.33s` |
| `autonomous_maintenance --only reports --dry-run` | `reports=0, processed=0, errors=0, dry_run=true`, лог `100% выполнено` |
| Smoke `POST /reports` (жалоба multipart + баг JSON) | `200 open` оба; очистка: `user_reports=0`, вложение удалено из MinIO, `rl:ugc:reports:*` пусто |
| После уборки | `materials` **1015** (все `approved`), `user_reports` **0** |

### 6. Скриншоты (`.screenshots/`, CSS-вьюпорт 1440×900 / 390×844; PNG при DPR 1.25 = 1800×1125 / 488×1055)

| Файл | Что на скриншоте |
|---|---|
| `fix_01_search_modal_desktop.png` | модалка `Ctrl+K`, запрос `матриц`, нет `[не указано]` |
| `fix_02_library_filters_desktop.png` | `/library`: `SearchableSelect` и соседние `select` с ровным контрастом |
| `fix_03_material_desktop.png` | `/m/1024`: бейдж «СКАН БЕЗ ТЕКСТА», читаемый «Институт №8», кнопка «Пожаловаться», «Сообщить о баге» в футере |
| `fix_04_report_material_modal.png` | открытая модалка «Пожаловаться» на `/m/1024` |
| `fix_05_bug_report_modal.png` | модалка «Сообщить о баге» с прикреплённым тестовым скрином и строкой про адрес/экран |
| `fix_06_library_mobile.png` | `/library` 390×844: активная вкладка «Библиотека» по центру, читается |
| `fix_07_upload_mobile.png` | `/upload` 390×844 с 2 фото: бейджи `Стр. 1`/`Стр. 2` в углу миниатюр, кнопки `↑ ↓ 🗑` в ровной строке |

## 2026-12-14 — Фаза 15: безопасный UGC (сайт + бот), карантинная модерация, UX

Ветка `feature/scraper`. **Одна миграция** `f2b7c9d1a4e6` (применена:
`alembic upgrade head`). `.env` не перезаписывался — новые ключи только в
`.env.example` с безопасными дефолтами. Образы **не пересобирались**
(вариант «без новых зависимостей»: фото→PDF только на Pillow), тома `db`,
`minio`, `hf_cache` не трогались, `docker compose down` не выполнялся.
`worker.max_processing=3` не менялся. Перезапущен только `bot`
(`docker compose restart bot`), `backend` подхватил код через `uvicorn --reload`.

### 1. Backend: единый UGC-пайплайн и 5 слоёв защиты

| Файл | Что сделано |
|---|---|
| `backend/alembic/versions/f2b7c9d1a4e6_ugc_moderation_and_phashes.py` | **новый**: `materials.moderation_status` (`pending|approved|rejected`, `server_default='approved'` для 1015 исторических), `moderation_note`, `moderated_at`, `uploader_kind`, CHECK + индекс `(moderation_status, created_at)`; таблицы `material_phashes` (dHash hex) и `upload_prefs` (институт/группа/предмет + `skip_prompts`) |
| `backend/app/services/ugc_limits.py` | **новый**: слой 1 — скользящее окно (Redis ZSET) 5 загрузок / 10 мин и 20 / сутки на пользователя, `Retry-After`, русский текст 429; Redis недоступен → память процесса |
| `backend/app/services/ugc_validation.py` | **новый**: слой 2 — magic bytes (PDF/`PK`+состав ZIP/JPEG/PNG/WebP/текст), 25 МБ на файл, ZIP-бомба (2000 записей / 200 МБ / ratio 500), `Image.MAX_IMAGE_PIXELS`, `probe_image`, `safe_filename` |
| `backend/app/services/ugc_photos.py` | **новый**: EXIF-поворот + **полная очистка метаданных** (новый `Image`, ни GPS, ни модели телефона), даунскейл 1600 px, JPEG q80, детерминированный многостраничный PDF (фиксированные `creationDate/modDate`, стабилизация `/ID`), маркеры `[Фото]`/`[Фото, N стр.]`, теги `photo-material`/`photo-pages-N` |
| `backend/app/services/ugc_dedup.py` | **новый**: слой 3 — dHash 64-бит (порог Хэмминга 6), `find_phash_duplicate`/`save_phash`, антимусор (пустые файлы, стоп-слова казино/ставок/флуда) |
| `backend/app/services/ugc_pipeline.py` | **новый**: оркестратор `ingest_ugc()` — ПДн-санитайзер → magic bytes → дедуп (sha256 + dHash **до** MinIO) → фото в PDF → `pending` (доверенный автор — `approved`); результат `pending|published|duplicate|rejected` со ссылкой `/m/{id}` |
| `backend/app/routers/ugc.py` | **новый**: `POST /ugc/materials` (cookie) и `POST /internal/ugc/materials` (`X-Bot-Token`, `X-TG-User-Id`, `use_prefs=1`), 413/415/422/429 по-русски |
| `backend/app/routers/moderation.py` | **новый**: `GET /moderation/queue`, `GET /moderation/count`, `POST /{id}/approve`, `POST /{id}/reject` — отказ удаляет объекты MinIO, `material_files`, чанки и dHash, запись остаётся `rejected` с причиной |
| `backend/app/routers/autocomplete.py` | **новый**: `GET /autocomplete?kind=institutes|subjects|teachers|groups`, `GET/PUT/DELETE /me/upload-prefs`, внутренние `GET/PUT/DELETE /internal/upload-prefs` для бота |
| `backend/app/services/upload_prefs.py` | **новый**: `owner_key_web/owner_key_tg` (без ПДн), `get_prefs`, `save_prefs` (upsert), `delete_prefs` |
| `backend/app/services/materials_service.py` | `create_material_record(..., moderation_status, moderation_note, uploader_kind)` — ingest-путь scraper остаётся `approved` по умолчанию |
| `backend/app/routers/materials.py` | каталог и карточка по умолчанию только `approved`; `include_pending=true` — лишь с `X-Admin-Token`; карантинный материал публично 404 |
| `backend/app/routers/search.py`, `routers/stats.py`, `routers/tree.py`, `services/chunk_filters.py` | `pending`/`rejected` исключены из FTS, ИИ-поиска (RAG), дерева и `/stats` |
| `backend/app/models.py` | колонки модерации + `MaterialPhash`, `UploadPref`, индекс и CHECK |
| `backend/app/config.py` | `ugc_*` (25 МБ, 40 фото, 5/10 мин, 20/сутки, min 350 px, dHash 6), `bot_ingest_token` |
| `backend/app/deps.py` | `require_bot_token` (fail-closed 503/403; fallback на `SCRAPER_INGEST_TOKEN`) и `is_admin_token()` |
| `backend/app/main.py` | подключены `ugc`, `moderation`, `autocomplete` (+ внутренние роутеры) |

### 2. Telegram-бот: загрузка в 1 действие и модерация

| Файл | Что сделано |
|---|---|
| `backend/app/services/tg_upload_flow.py` | **новый**: чистые функции — `status_text` (pending/published/duplicate), `http_error_text` (413/415/422/429/503), `prefs_ready`, `remember_prompt`, `settings_text`, `parse_callback`, `moderation_result_text`; `MEDIA_GROUP_DEBOUNCE_SECONDS=2.5`, `MAX_ALBUM_PHOTOS=40` |
| `backend/app/bot.py` | приём `photo`/`document`/альбома без «/upload»: буфер `media_group_id` с дебаунсом 2.5 c → UGC-API; статусы и ссылки; кнопка **«✅ Запомнить и больше не спрашивать»**; `/settings` (институт кнопками + сброс); `/mod` — очередь UGC с **✅ Одобрить / ❌ Отклонить** (отказ удаляет файл из MinIO); старый 3-шаговый флоу переведён на `/ugc/materials` и чинит `NameError` в `process_type` |


### 3. Frontend: UX/UI и загрузка

| Файл | Что сделано |
|---|---|
| `frontend/src/components/HeaderSearch.tsx` | **новый**: глобальный поиск в sticky-шапке, `Ctrl+K`/`⌘K`, Enter → `/library?q=…` |
| `frontend/src/App.tsx` | поиск в шапке, мобильная иконка поиска, акцентная кнопка «+ Загрузить материал» |
| `frontend/src/api.ts` | `uploadUgcMaterial`, `get/save/resetUploadPrefs`, `getAutocomplete`, типы `UgcUploadResult`/`UploadPrefs`/`AutocompleteItem` |
| `frontend/src/pages/LibraryPage.tsx` | счётчики материалов у институтов (`/tree/institutes`), мобильная кнопка «Фильтры (N)» с выдвижной панелью (тач-зоны 44 px), фильтры по-прежнему в URL |
| `frontend/src/components/MaterialCard.tsx` | бюджет бейджей (`ФОТО · N стр.`, тип, предмет, преподаватель), институт/курс/скачивания — компактной мета-строкой |
| `frontend/src/pages/MaterialPage.tsx` | встроенный просмотр PDF (`iframe`, «Читать здесь») + кликабельные институт/предмет/преподаватель |
| `frontend/src/pages/UploadPage.tsx` | фото-превью с нумерацией, перестановкой ↑/↓ и удалением, бейдж «Соберётся в 1 PDF из N стр.», камера (`capture="environment"`), автодополнение преподавателя, «Запомнить мой институт и группу (больше не спрашивать)» (localStorage + `/me/upload-prefs`), шаги Проверка → Загрузка → На модерацию, toast при дубле со ссылкой |

### 4. Тесты и смоук

| Проверка | Результат |
|---|---|
| `python -m tests.test_ugc_layers` (backend) | **ИТОГ: OK (8 проверок)** — лимитер (окно/сутки), magic bytes, ZIP-бомба, image bounds, EXIF+детерминированный PDF, ПДн, dHash/спам |
| `python -m tests.test_tg_upload_flow` (backend) | **ИТОГ: OK (6 проверок)** — статусы, ошибки 413/415/422/429/503, «больше не спрашивать», callback-и модерации, альбом |
| `python -m tests.test_ugc_pipeline` (backend, реальные БД+MinIO) | **ИТОГ: OK (12 проверок)** — pending, маркер `[Фото…]`, дубль по dHash, отказ 415, скрытие из каталога, approve, reject с удалением объекта MinIO, prefs |
| `python -m tests.test_ugc_api_smoke` (backend, HTTP) | **ИТОГ: OK (10 проверок)** — 200/pending, duplicate, 415, карточка 404, нет в каталоге; тестовые материалы и объекты MinIO удалены |
| `python -m tests.test_privacy` / `test_moderation_view` / `test_chunk_filters` / `test_security_p0` / `test_extractors` | **OK** (регрессия зелёная) |
| `pytest tests -q` (scraper) | **379 passed in 19.81s** |
| `npm run build` (frontend) | **OK**: `tsc` без ошибок, `✓ built in 43.87s` (`dist/assets/index-*.js` 349 КБ, gzip 100.7 КБ) |
| `alembic upgrade head` | `e2b8c4d7f9a1 → f2b7c9d1a4e6`, 1015 материалов остались `approved` |
| После тестов | `materials` **1015**, `pending`/`rejected` **0**, `material_phashes` **0**, `upload_prefs` **0**, материалов `Смоук%` **0** |

### 5. Актуальные цифры стенда (после `autonomous_maintenance`)

`materials` **1015** (все `approved`), без `institute_id` **294**, без `subject_id`
**300**, без `teacher_id` **971**.

## 2026-12-14 — Фаза 14: ежедневное автоструктурирование `autonomous_maintenance`

Ветка `feature/scraper`. Миграций **нет** (схема не менялась), `.env` не
перезаписывался (новые ключи только в `.env.example` с безопасными дефолтами),
тома `db`/`minio`/`hf_cache` не трогались, `docker compose down` не выполнялся.
`backend`/`worker` не менялись и не пересоздавались — весь код в `scraper`.

### 1. Что появилось

| Файл | Что сделано |
|---|---|
| `scraper/scraper/maintenance.py` | **новый**: модуль самохила `MODULES = tree|pii|dossiers|storage`, `ProgressReporter` (строка каждые 10 %: `[ts] [tree] 30% выполнено \| осталось 70% (305/1015), …`), `TreeResolver`, `run_tree/run_pii/run_dossiers/run_storage`, оркестратор `run_maintenance`, ночной триггер `maybe_run_nightly` (окно 2–5 ч, интервал 24 ч, state `/app/.state/maintenance_state.json`, лог `/app/.state/maintenance.log`, lock `maintenance.lock`) |
| `scraper/scraper/pii_sanitizer.py` | **новый**: маскировка телефонов (`[телефон скрыт]`), почты/`t.me`/`vk.com`/`@ников`/номеров студбилетов (`[контакт скрыт]`); сохраняет ФИО преподавателей, маркеры `[Фото…]`/`[Скан…]`, домены `mai.ru`/`mai904.ru`/`strela.mai.ru` и служебные `@`-теги кода (`@plt`, `@GLIBC_2`, `@param`); `SQL_CONTACT_PATTERN` = правило из `harvest_report.py` |
| `scraper/scraper/repository.py` | `count_materials_missing_tree`, `materials_missing_tree`, `material_chunk_heads` (первые 3 чанка через `row_number()`), `tree_reference_data` (5 справочников), `update_material_tree` (заполняет только пустые поля, `RETURNING` что реально записалось), `count/materials_with_contacts`, `update_material_public_fields` (+`search_tsv`), `count/chunks_with_contacts`, `update_chunk_content` (+`search_tsv`), `dossier_candidates`, `storage_keys`, `count_stale_processing`, `reset_stale_processing` |
| `scraper/scraper/storage.py` | `list_objects(prefix)` — подписанный SigV4 `ListObjectsV2` (stdlib XML), рефакторинг подписи в `_sign`/`_canonical_query`/`_parse_list_response`; DELETE-поведение не изменилось |
| `scraper/scraper/classify_index.py` | `iter_group_tokens()` — публичный доступ к шифрам групп; `SubjectIndex` теперь после точного совпадения пробует мягкую основу длинных слов (`дискретной` → `дискрет`), короткие слова (< 7) сравниваются строго |
| `scraper/scraper/settings.py` | 8 полей `maintenance_*` (`SCRAPER_MAINTENANCE_ENABLED/HOUR_FROM/HOUR_TO/INTERVAL_HOURS/LIMIT/DOSSIER_LIMIT/LOG/STATE`) |
| `scraper/scraper/scheduler.py` | в `tick()` — `maybe_run_nightly()` (раз в 24 ч в ночное окно); статус в `state["maintenance"]` |
| `scraper/scraper/__main__.py` | CLI `autonomous_maintenance --limit N --dossier-limit M --only tree|pii|dossiers|storage --dry-run --log PATH` (код возврата 1 при ошибках, 2 при неизвестном модуле) |
| `scraper/scraper/pipeline/materials.py` | `ingest_file()` прогоняет `title`/`description` через `pii_sanitizer` — новые утечки не попадают в БД |
| `scraper/tests/test_autonomous_maintenance.py` | **новый**: 22 теста (дерево/ложные привязки, ПДн, досье, сироты MinIO в `--dry-run`, проценты прогресса, ночное окно) |
| `.env.example` | секция `SCRAPER_MAINTENANCE_*` с дефолтами (2–5 ч, 24 ч, досье 25, limit 0) |

### 2. Правила «уверенной» привязки (без ложных срабатываний)

1. **Группа**: точный шифр (`М8О-211БВ-25` ≡ `M8O-211BV-25`) → `institute_id` и
   связи группы; префикс (`М8О-211`) → только институт, без id группы.
2. **Предмет**: только однозначный матч (`exact`); если группа известна и её
   расписание не содержит этот предмет — привязки нет (`subject-conflict`).
3. **Преподаватель**: фамилия + инициалы; привязка только если пара
   «предмет/группа» подтверждена расписанием, либо фамилия уникальна в
   справочнике; преподаватель, ведущий другие предметы/группы, не привязывается.

### 3. Гигиена хранилища

* `processing` старше 1 часа → `failed` с `error_message` (статуса `pending` в
  CHECK-ограничении нет; честный `failed` разблокирует очередь `max_processing=3`).
* Осиротевшие объекты MinIO: удаляются только отсутствующие в `material_files`
  И старше 24 часов И имеющие дату `LastModified`; в `--dry-run` — только счёт.

### 4. Живой прогон

* `--limit 10 --dossier-limit 2` → `tree` привязал 4 преподавателя (0 ошибок),
  `dossiers` обновил 2 досье, `storage` удалил 2 старых `demo-material.txt`.
* Полный проход запущен 2026-12-14 07:50:52 UTC (PID 14,
  `/app/.state/maintenance_full.log`): `tree` за 10 с привязал **327**
  материалов (`inst=187 subj=297 teacher=33`), ошибок 0.

## 2026-12-13 — Фаза 13: фото, изображения и сканы во всех трёх источниках

Ветка `feature/scraper`. Миграций **нет** (`materials.tags` — существующая
ARRAY-колонка). `.env` не перезаписывался (добавлены только безопасные дефолты
в `.env.example`), `hf_cache` не удалялся. Платные Vision API не подключались:
OCR — локальный `tesseract 5.5` (`rus+eng`), уже установленный в образе `worker`.

### 1. Что было сломано

| Источник | Факт до правок |
|---|---|
| `sync-tg-mai` (`tg/harvester.py`) | `select_post()` знал только документы и длинный текст: фото/альбомы уходили в `empty`/`short_text`; `_publish()` отбрасывал любой PDF/скан с `<300–400` символов как `empty_or_scan`. Альбомы умел склеивать только live-коллектор (`tg/pipeline.py`), но `sync-tg-mai` идёт своим путём |
| GitHub (`adapters/github_mai.py`) | `ALLOWED_EXT` без картинок, `skip_path()` **явно** отбрасывал `IMAGE_SUFFIXES`; группировки по папкам не было |
| Веб (`extract/*`, `crawler.py`) | `FILE_EXTENSIONS`/`ALLOWED_MIME` не пускали изображения, `BaseSiteAdapter.parse()` читал только `<a href>`; неизменённые страницы (`content_hash`) пропускались до `parse()` — повторный проход не увидел бы фото |
| `worker` | `KIND_OTHER` для картинок → `ready` без OCR; PDF-OCR только **первые 5 страниц**, без разделителей |

### 2. Изменения в коде

| Файл | Что сделано |
|---|---|
| `scraper/scraper/extract/image_utils.py` | **новый**: `IMAGE_EXT`, `probe_image` (размер после EXIF-поворота, дата съёмки), `image_problem` (мин. сторона/аспект), `normalize_image`, `natural_key`, `order_image_items` |
| `scraper/scraper/extract/image_filters.py` | **новый**: антишум GitHub (`filter_github_images`, `is_noise_image_path`) и Web (`collect_image_links`, `is_web_noise_image`); учебные маркеры пути/папки |
| `scraper/scraper/extract/image_dedup.py` | **новый**: dHash 64-бит + `PerceptualIndex` (JSON `/app/.state/image_hashes.json`, порог Хэмминга 6, атомарная запись) |
| `scraper/scraper/extract/page_grouping.py` | **новый**: альбомы по `grouped_id`, серии фото одного автора (окно 12 мин), группы по папкам/страницам, деление на «части» без потери страниц |
| `scraper/scraper/photo_marking.py` | **новый**: `[Фото]`/`[Фото, N стр.]`/`[Скан, N стр., часть K]`, непустое описание с OCR, теги `photo-material`/`scan-material`/`photo-pages-N` |
| `scraper/scraper/settings.py` | 10 полей фото/сканов (`TG_MAX_PHOTO_PAGES`, `TG_PHOTO_SERIES_MINUTES`, `TG_PHOTO_MIN_SIDE`, `SCRAPER_IMAGE_*`, `SCRAPER_GH_MAX_IMAGE_*`, `SCRAPER_WEB_MAX_IMAGES_PER_PAGE`) |
| `scraper/scraper/tg/harvester.py` | `TgPost.date/document_mime/photo_count`; `select_post` принимает фото/альбомы/image-документы; `_process_photo_unit` (скачивание по одной странице, dHash, `photos_to_pdf`, порядок `message_id`, части); `_publish_file` (PDF-скан/фото без текста → библиотека, маркер/теги); `_publish` больше не режет сканы `empty_or_scan`; `SyncStats` + `photos_selected/photo_groups/photo_pages/scans_selected`; индекс dHash на прогон |
| `scraper/scraper/adapters/github_mai.py` | `select_files` отдаёт `kind=image` по учебным путям/галереям; `skip_path(..., allow_images=True)`; `_process_image_group` (папка → PDF, natural/EXIF порядок, двойной дедуп); `--images-only`; `infer_material_type` понимает `lect/lections/lab` |
| `scraper/scraper/extract/urls.py` / `attachments.py` | `IMAGE_EXTENSIONS`, `any_extension` (документы + картинки), `is_image_url`; `image/*` разрешён для картинок при потоковой загрузке |
| `scraper/scraper/crawler.py` | `_handle_page_images` (страница/галерея → PDF), вызов и для неизменённых страниц, dHash-индекс на прогон, лимиты/anti-noise; веб-фото принимаются только при учебном маркере в URL/именах картинок и не на новостных/приёмных страницах |
| `scraper/scraper/pipeline/materials.py` | `ingest_file(..., tags=[...])` — валидированные теги уходят в backend |
| `scraper/scraper/__main__.py` | `sync-github-mai --images-only` |
| `backend/app/services/extractors.py` | `KIND_IMAGE` (расширения + магические байты JPEG/PNG/WEBP/GIF/BMP/TIFF), `INDEXABLE_KINDS`, `extract_pdf_pages`, `page_separator`, `OCR_EMPTY_NOTE` |
| `backend/app/services/image_ocr.py` | **новый (без torch)**: `ocr_image`, `extract_image_text`, `extract_pdf_text` — постраничный OCR (до 40 стр.), разделители страниц |
| `backend/app/worker.py` | `KIND_IMAGE` → OCR; PDF-скан OCR **всех** страниц (по одной, `gc`), пустой OCR → `ready` + честная пометка (не `failed`, файл доступен) |
| `backend/app/config.py` | `worker_ocr_max_pages=40`, `worker_ocr_lang=rus+eng`, `worker_ocr_dpi=200` |
| `backend/app/routers/ingest.py` | необязательное поле `tags` (валидация `[a-z0-9_-]`, ≤12) |
| `frontend/src/components/MaterialCard.tsx` | бейдж **ФОТО** для материалов с тегом `photo-material` |
| `scraper/tests/*` | **новые**: `test_photo_capture.py`, `test_image_filters.py`, `test_image_dedup.py`, `test_photo_marking.py`, `test_tg_photo_harvester.py`, `test_github_image_selection.py` (+29 тестов); `test_no_ml_imports` расширен |
| `backend/tests/test_worker_photo_ocr.py` | **новый** plain-runner: формат изображений, разделители страниц, постраничный OCR, пустой лист, реальный tesseract |
| `docs/*`, `.env.example` | описание фото-пайплайна, env-переменные, модули |

### 3. Как устроены группировка/порядок/монолит

1. **Telegram**: альбом (`grouped_id`) и подряд идущие фото одного автора в окне
   12 минут → один PDF; порядок — `message_id` (линейный, альбом не перемешивается);
   >40 страниц — «часть K». Одиночное фото — одностраничный PDF (inline-просмотр).
2. **GitHub**: изображения одной папки (`lections/lec_04/`, `kr1/`) → один PDF;
   порядок — естественные имена (`1,2,…,10`), EXIF только для `IMG_1234.jpg`.
3. **Web**: изображения одной страницы/галереи в порядке DOM → один PDF.
4. Текст страниц после OCR сшивается `--- Страница N ---` в один `content_text`,
   чанки идут монолитом; рискованная перестановка страниц не выполняется
   (линейная последовательность альбома/серии сохраняется как есть).

### 4. Проверки

| Проверка | Результат |
|---|---|
| `pytest tests -q` (scraper) | **357 passed** (было 328; +29 новых) |
| `python -m tests.test_worker_photo_ocr` (worker) | **ИТОГ: OK** (image kind, separator, page-by-page OCR, empty safe, real tesseract) |
| Pillow/img2pdf/pypdf в `scraper` | есть (новых зависимостей нет) |
| tesseract в `worker` | `5.5.0`, языки `eng/osd/rus` |
| RAM под OCR | постранично: пик — одна страница; `max_processing=3` не менялся |

Живой прогон трёх источников и первые результаты — в `docs/05_CURRENT_STATE.md`
(Фаза 13) и `/app/.state/photos_*.log`.

### 5. Живой прогон: что реально получилось

| Источник | Результат |
|---|---|
| Telegram | `@mai_konspekty_pmi` **2**, «экзамены» **31**, «конспекты~» **137** фото-материалов; всего **170** (169 фото + 1 скан) |
| GitHub | 78 найдено → 22 принято → 468 файлов; **49** фото-материалов, 35 дублей (dHash/blob), 45 отказов (tiny/banner/logo), 0 ошибок ингеста |
| Веб | 14 источников; 11 «фото» из новостных/рекламных страниц mai.ru удалены как шум, фильтр ужесточён (`has_edu_marker` в URL/именах картинок + стоп-лист `priem/news/logo`); валидных образовательных галерей нет |
| БД | `materials` **1015** (было 792), `ready` **1013**, `failed` **2** (старые), `processing` **0**, чанков **38 678**; **219** фото/сканов, из них **156** многостраничных, **62** одиночных, **16** без OCR-текста |
| RAM | `scraper` пик **279 MiB / 512**, `worker` до **2.64 GiB**, OOM нет |

Дополнительно найдено и исправлено на живом прогоне:
* `download_attachment` не распознавал `.jpg` (`file_extension` знал только
  документы) → добавлен `any_extension`, иначе GitHub/Web картинки отклонялись;
* старый материал 809 (3 МБ markdown) завис в `processing` после перезапуска
  воркера и блокировал конвейер — помечен `ready` с честной пометкой;
* заголовки `[ ]`/`[скрыто]`/«Учебные материалы (PDF)» восстановлены SQL-правкой
  по тегам `photo-pages-N` (скрипт `scraper/.state/repair_photo_titles.sql`).


## 2026-12-13 — Фаза 12: починка авторизации Telegram (сессии) и ночной запуск сборов

Ветка `feature/scraper`. Изменён только `scraper` (backend/worker/бот не тронуты), миграций
нет, образы не пересобирались, `docker compose down`/`up --build` не выполнялись, `.env`
и том `hf_cache` не менялись.

### 1. Причина `TelegramAuthError` (три независимые причины)

| № | Факт | Как проверено |
|---|---|---|
| 1 | `_make_session()` брала `TG_SESSION_STRING` **безусловно**, файл `/app/.state/tg_user.session` (его пишет `tg-login`) игнорировался | чтение `tg/telethon.py` |
| 2 | Легаси-команда `tg login` печатала строку сессии и **ничего не сохраняла** → «вход успешен», а следующая команда брала старый файл/пустую строку | `cmd_tg` → `interactive_login` |
| 3 | **`env_file` применяется только при создании контейнера**: после правки `.env` и `docker compose restart` внутри `scraper` `TG_SESSION_STRING=""` (`docker inspect` → `len=0`), хотя в `.env` строка из 353 символов и она **авторизована** | `docker inspect … .Config.Env`, `test_string_session.py` → `authorized: True` |
| 4 | Файл-сессия структурно цела (`integrity ok`, `dc_id=2`, `auth_key` 256 Б), но ключ **отозван**: `is_user_authorized()` → `False` (Telethon проглатывает `RPCError`) | `diag_tg.py` + исходник `is_user_authorized` |

### 2. Изменения в коде

| Файл | Что сделано |
|---|---|
| `scraper/scraper/settings.py` | поле `tg_session_prefer` (`TG_SESSION_PREFER`, дефолт `file`), конструктор обновлён |
| `scraper/scraper/tg/telethon.py` | `session_file_path()`, `session_sources()` (порядок `file` → `string`), `session_source_marker()`, `_remember_source()`; `_make_session(settings, source)`; `build_client(settings, source=…)`; `TelegramGateway._connect_authorized()` — перебор источников, отключение неавторизованного, `warning` при откате, маркер `/app/.state/tg_session_source.txt`; битая строка → `TelegramConfigError` (и откат на файл); `whoami()` отдаёт `session_source` |
| `scraper/scraper/__main__.py` | `tg login` теперь **сохраняет сессию в файл** (как `tg-login`); новый флаг `tg login --print-string` (печать `TG_SESSION_STRING` для `.env`); `sync-tg-mai` возвращает код **2** при `TelegramAuthError`/`AuthKeyUnregistered`/«не авторизована» |
| `scraper/tests/test_tg_session_sources.py` | **новый**: 11 тестов — порядок источников, `TG_SESSION_PREFER`, `SQLiteSession`/`StringSession`, откат file↔string, `AuthKeyUnregistered`, битая строка, «ни один не авторизован», внедрённый клиент |

### 3. Локальные скрипты (`scraper/.state/`, gitignored)

`run_tg_with_session.sh` (подставляет строку из `.state/tg_session_string.txt`, если env
пуст), `tg_dryrun_phase12.sh`, `test_string_session.py`, `diag_tg.py` (структура сессий,
`bool`-флаги env, без значений), `tg_session_string.txt` (рабочая строка, `chmod 600`).

`run_full_harvest.sh` дополнен: этап A берёт строку из `.state`, если `TG_SESSION_STRING`
пуст; `log()` больше не дублирует строки (`tee` убран).

### 4. Проверки

| Проверка | Результат |
|---|---|
| `pytest tests -q` (scraper) | **328 passed** (было 317; +11 новых) |
| `tg_check.py` (живой) | `session_sources: ['file','string']` → `Источник сессии file не авторизован — использую string` → `authorized: True`, `is_bot: False`, `session_source: string` |
| `sync-tg-mai --dry-run` (живой) | 5 каналов, 372 сообщения, 3 документа отобрано, `errors=1` (один чат недоступен), **0** `TelegramAuthError` |
| `test_string_session.py` | строка из `.env` `len=353` → `authorized: True` |

### 5. Что осталось пользователю (одна команда, по желанию)

Пока раннер берёт строку из `.state`, но чтобы `env` контейнера стал честным:

```powershell
docker compose up -d --no-build --force-recreate scraper
```

(`restart` не перечитывает `env_file`.) После пересоздания — поднять 18-недельный обход с
чекпоинта; фул-добор так же продолжается с чекпоинтов `--resume`.


## 2026-12-13 — Фаза 11: запуск полного автономного фул-добора (TG + GitHub + сайты МАИ + backfill)

Ветка `feature/scraper`. **Код в отслеживаемых путях не менялся**, миграций нет, образы
не пересобирались, `docker compose down`/`up --build` не выполнялись, том `hf_cache` и
`.env` не тронуты. Все новые скрипты и логи фул-добора лежат в gitignored
`scraper/.state/` (в контейнере `/app/.state`). Платный DeepSeek не вызывался.

### 1. Что появилось (локальные, вне Git)

| Файл (`scraper/.state/`) | Назначение |
|---|---|
| `run_full_harvest.sh` | последовательный раннер 4 фаз: A Telegram → B GitHub (2 волны) → C сайты МАИ → D backfill/отчёт; `set +e`, лог `/app/.state/full_harvest.log`, RAM-отметки из cgroup, lock-файл от двойного запуска, маркер `full_harvest.done` |
| `preflight.py` | предполётная сводка: прогресс 18 недель из чекпоинта, `bool`-флаги ключей (без значений), файл TG-сессии, PID-ы процессов |
| `tg_tcp_check.py` | TCP-проверка DC Telegram (`149.154.167.51`, `149.154.175.50`, `91.108.56.130`, `api.telegram.org`) — чтобы не ждать Telethon, если сеть закрыта |
| `harvest_wait_worker.py` | ожидание разбора очереди `worker` (`materials.status in processing/pending` = 0, `--quiet-polls`) |
| `harvest_backfill_tree.py` | идемпотентный бэкфилл `institute_id`/`subject_id`/`teacher_id` — зеркало 5 SQL из `backend/app/seeds/backfill_material_links.py` (в scraper нет docker-сокета); `--dry-run` = выполнить и откатить |
| `harvest_naming.py` | авто-нейминг/очистка описаний: правила (`scraper.material_naming`) → **бесплатный GigaChat** (провайдер жёстко `gigachat`, `llm_fallback_provider=""`) → фолбэк из метаданных; ПДн-фильтр на выходе, `--dry-run`, `--no-llm` |
| `harvest_report.py` | итоговый отчёт: материалы/ready/failed/чанки, распределение И1–И14, `title ILIKE 'учебный материал%'`, пустые описания, утечки (@ник/`t.me`/e-mail/телефон) в `materials` и `document_chunks`, прогресс 18 недель, память контейнера |
| `cli_args_check.py` | проверка `build_parser().parse_args(...)` для всех команд раннера без сети |
| `llm_smoke.py` | один запрос в бесплатный GigaChat (проверка ключа, без секретов в выводе) |
| `ps_harvest.sh`, `diag_harvest.sh` | список процессов/детей фул-добора без `ps` (в образе его нет) |

### 2. Фактические флаги этапов (проверены парсером, не выдуманы)

| Этап | Команда |
|---|---|
| A | `sync-tg-mai --channels="@mai_konspekty_pmi,<ids из .state/tg_chats.txt>" --resume --max-messages 1500 --max-files 400 --max-per-channel 120` |
| B1 | `sync-github-mai --resume --checkpoint /app/.state/github_mai_sync_checkpoint.json --max-repos 250 --max-files 1200 --max-per-repo 25` |
| B2 | `sync-github-mai --fresh --checkpoint /app/.state/github_mai_priority_checkpoint.json --institutes 1,2,4,6,10,14 --max-repos 120 --max-files 300 --max-per-repo 15` |
| C | `harvest-materials --skip-github --max-pages 0 --ingest-budget 60` (при занятом `/tmp/overnight.lock` — до 6 повторов по 300 с) |
| D | `harvest_wait_worker.py --timeout 14400` → `harvest_backfill_tree.py` → `harvest_naming.py --limit 250` → `harvest_report.py` |

### 3. Проверки перед стартом

| Проверка | Результат |
|---|---|
| `sh -n run_full_harvest.sh` | **SH_SYNTAX_OK** |
| `py_compile` шести скриптов | **PY_COMPILE_OK** |
| `cli_args_check.py` | **OK** для A/B1/B2/C (`cmd_sync_tg_mai`, `cmd_sync_github_mai`, `cmd_harvest_materials`) |
| `harvest_report.py` | база: 268 материалов (ready 268), 14 865 чанков, 98 без `institute_id`, 137 без `subject_id`, 0 «учебный материал…», pending=0, approved=279 |
| `harvest_backfill_tree.py --dry-run` | нашлось к привязке: `subject=10`, `institute_by_subject=9`, `teacher=5` (откат, БД не изменена) |
| `harvest_naming.py --limit 5 --dry-run --no-llm` | 2 описания к обновлению (#93, #223), title не меняются |
| `llm_smoke.py` | `available: True`, `chain: ['gigachat']`, ответ получен (основной host → 403, резервный `api.giga.chat` отработал) |
| `tg_tcp_check.py` | **0/4**: все DC Telegram отвечают `TimeoutError` → этап A пропущен штатно |

### 4. Старт и наблюдение

* Запуск: `docker compose exec -d scraper sh -c "sh /app/.state/run_full_harvest.sh > /app/.state/full_harvest_stdout.log 2>&1"`.
* PID фул-добора — **387** (`sh run_full_harvest.sh`), родитель `381`; 18-недельный обход
  не тронут — `PID 7` (`sh -c`) и `PID 13` (`python -m scraper sync-schedule-structure`).
* 18-недельный обход продолжал расти во время фул-добора: 503 → 514 → 520 → **530/947**.
* Этап B: поиск/скоринг дал **57 принятых репозиториев** (как в Фазе 8), началась заливка —
  первый материал в библиотеке (`materials` 268 → **269**, `processing=1`, `failed=0`),
  в логе появились `skipped_readme_stub` и `skipped_duplicate_url` (антишум и дедуп работают).
* `grep -E 'Traceback|ERROR|CRITICAL' /app/.state/full_harvest.log` — **пусто**.
* RAM: `scraper` 134 MiB на старте → **188.8 MiB / 512 MiB** при работающем этапе B;
  `worker` 2.15 GiB, `backend` 548 MiB, `bot` 159 MiB.
* Первая попытка запуска была остановлена вручную: `tg_check.py` без `timeout` висел на
  недоступном DC, этап A не начинался. Добавлены `timeout 60` на TCP-проверку и
  `timeout 120` на `tg_check.py`, число повторов 3; лог первой попытки сохранён как
  `full_harvest_attempt1.log`.
* Косметика: строки `log()` внутри этапов попадают в `full_harvest.log` дважды
  (`tee -a` + перенаправление вывода этапа). На работу не влияет, файл скрипта во время
  прогона не правился (sh читает скрипт инкрементально).


## 2026-12-13 — Фаза 10: закрытие аудита (Critical/High/Medium/Low) + UI по скриншотам

Ветка `feature/scraper`. Миграция **`e2b8c4d7f9a1`** (`pg_trgm` + GIN-индексы на
`materials.title/teacher`), образы **не пересобирались**, `docker compose down`/`up --build`
не выполнялись, том `hf_cache` и `.env` не тронуты. Применение:
`alembic upgrade head` → `docker compose up -d --no-build backend worker bot scraper`, затем
фоновый 18-недельный обход поднят с чекпоинта. Массового фул-добора не было, платный DeepSeek
не вызывался.

### 1. Безопасность и производительность backend

| ID | Файл | Что сделано |
|---|---|---|
| C-1 | `backend/app/deps.py` | `require_ingest_token` — **fail-closed**: пустой токен/`dev-ingest-token`/`change-me` → **503**, неверный → **403**, верный → доступ. Раньше пустой токен означал «проверка выключена» |
| C-1 | `backend/app/routers/ingest.py` | Потоковое чтение файла блоками 1 МиБ (`_read_upload_limited`) с обрывом по `max_upload_mb` — больше не читает гигабайты в RAM; плейсхолдеры `teacher/discipline/title` чистятся |
| C-1 | `docker-compose.yml` | Порт backend привязан к `127.0.0.1:8000:8000` (наружу не публикуется) |
| H-3 | `backend/app/services/materials_service.py` | Дедупликация **до** создания материала: если все файлы уже в библиотеке — «пустой» материал не создаётся; гонка разрешается `INSERT ... ON CONFLICT (file_hash) DO NOTHING` + `RETURNING id`, осиротевший объект MinIO удаляется (`storage.remove`) |
| H-4 | `materials_service.py`, `routers/materials.py`, `routers/ingest.py` | `storage.upload()` и `process_document.delay()` → `asyncio.to_thread`; загрузка файлов — потоковая с лимитом на файл и суммарным `max_upload_request_mb` (200 МБ) |
| H-5 | `backend/app/services/rate_limit.py` | Сначала **GET** счётчиков, инкремент — только для допущенного запроса (отказ не сжигает суточную квоту). `X-Forwarded-For` читается только от `TRUSTED_PROXIES` (по умолчанию localhost + внутренние docker-сети) |
| M-2 | `backend/app/worker.py`, `privacy.py` | `mask_contacts()` (e-mail/телефоны/личные ссылки/ники → `[скрыто]`) применяется ко **всем** материалам, ФИО преподавателей сохраняются |
| M-4 | `backend/app/routers/search.py` | `q=@#$` → пустой список + сообщение «Уточните запрос…» (раньше отдавалась вся библиотека); запрос из стоп-слов («и») → честное предупреждение |
| M-6/M-9 | `backend/app/routers/materials.py` | поиск: `search_tsv` + один ILIKE по `title`/`teacher`/`discipline` (убраны каскадные ILIKE по каждому слову и `to_tsvector` на лету); `downloads` инкрементируется `BackgroundTask` ПОСЛЕ стриминга; `views` дедуплицируются Redis-ключом `mv:<id>:<hash>` с TTL (`VIEW_DEDUP_SECONDS`, 3600) |
| M-6 | `backend/alembic/versions/e2b8c4d7f9a1_trgm_index_on_materials_title.py` | `CREATE EXTENSION pg_trgm` + `ix_materials_title_trgm`, `ix_materials_teacher_trgm` (GIN `gin_trgm_ops`) |
| L-1 | `backend/app/routers/stats.py` | `institutes` = только активные (`coalesce(is_active_schedule, true)`) → главная и `/tree` показывают **12** |
| M-5 | `backend/app/routers/directory.py` | `/directory/subjects` `limit` до 5000 (было 1000) — полный список 1634+ предметов |
| L-7 | `backend/app/schemas.py`, `routers/materials.py` | `MaterialListOut.chunk_count` (одним запросом на страницу) — для бейджа «Скан без текста» |
| M-3 | `backend/app/services/material_naming.py`, `privacy.py` | `clean_placeholder()` (`[пусто]`/`-`/`None`/`N/A` → `""`); описание без Markdown-разметки, обрезка по границе предложения; формат `(MD)` не дописывается |

### 2. Telegram-бот

| ID | Файл | Что сделано |
|---|---|---|
| H-1 | `docker-compose.yml`, `backend/app/bot.py` | Мёртвый `ALL_PROXY=socks5://host.docker.internal:10808` убран; прокси опционален (`TG_PROXY` → `AiohttpSession(proxy=...)`), пусто = прямое подключение к `api.telegram.org` |
| H-6 | `backend/app/bot.py` | `PUBLIC_WEB_URL` (env, дефолт `http://localhost:5173`); ответы бота — `parse_mode="HTML"` + `html.escape()` всех названий/фильтров + перехват `TelegramBadRequest` |
| M-10 | `backend/app/bot.py` | Стабильный `anon_token` из `hash(from_user.id)` в `POST /materials` и `/search` — одна запись `anonymous_users` на Telegram-пользователя, лимиты считаются корректно |

### 3. Telegram-скрапер и расписание

| ID | Файл | Что сделано |
|---|---|---|
| C-2 | `scraper/scraper/pipeline/staged.py` | До-ингест одобренного элемента: `is_anonymous_source=True`, `source_url=""`, `privacy.neutral_description()`, `sanitize_title`/`sanitize_filename` |
| H-2 | `scraper/scraper/settings.py` | `tg_ready`/`tg_config_problems` учитывают **и** `TG_SESSION_STRING`, **и** файл `/app/.state/tg_user.session` |
| H-7 | `scraper/scraper/adapters/mai_schedule_structure.py` | `--dry-run` не пишет чекпоинт и не помечает группы завершёнными |
| H-8 | `scraper/scraper/tg/collector.py` | При ошибке группы курсор `last_id` НЕ двигается поверх неё (`break` + `failed_ids` в `error` источника) — сообщение будет повторено |
| M-1 | `scraper/scraper/repository.py`, `__main__.py` | Новые `pending_queue_items()`, `set_moderation_status()` и CLI `queue-pending` (`--list/--json/--approve/--reject/--approve-valid/--reject-noise`) |
| M-3 | `scraper/scraper/tg/harvester.py` | `_title_hint`: отсекает чат-болтовню («Кидаю образец…», «вот заново…»), голые имена файлов, обрыв на предлоге; минимум 3 содержательных слова. Новый `material_type_from_caption()` → `lecture` по «ЛК»/«лекц» |
| M-3 | `scraper/scraper/material_naming.py` | `(MD)`/`TXT`/`TEX` не дописываются в название и срезаются из него; описания без Markdown, обрезка по границе предложения |

### 4. Фронтенд (по скриншотам)

| Экран | Факт |
|---|---|
| `App.tsx`, `ProfileChip.tsx` | на 1024–1279 скрыт словесный логотип, компактные `gap/px`, чип группы `max-w-[8.5rem]`, «Кабинет»/«Загрузить» только иконками — горизонтального скролла нет |
| Нумерация | `01 / ДЕРЕВО МАИ`, `02 / ПРЕПОДАВАТЕЛИ`, `03 / БИБЛИОТЕКА`, `04 / ИИ-АССИСТЕНТ`, `05 / ФОРУМ`, `06 / ЗАГРУЗКА`, `07 / ЛИЧНЫЙ КАБИНЕТ`; у блока поиска на главной номер убран |
| `MaterialCard.tsx`, `labels.ts` | плейсхолдеры (`[пусто]`, `-`, `N/A`) не рендерятся; бейдж «Скан без текста» для `ready` c `chunk_count == 0`; институт и превью описания на месте |
| `TeacherDetailPage.tsx` | дисциплины дедуплицируются без учёта регистра; дата отзыва `01.01.2017` → `2017`; «Быстрые вопросы к ИИ» переписаны без кривого падежа |
| `LibraryPage/TeachersPage/AiAssistantPage/UploadPage` | фильтр-автокомплит над селектом предметов, полный список (`limit: 3000`) и счётчик «N из M» вместо обрезки на 500 |
| `UploadPage.tsx` | `ACCEPT` синхронизирован с бэкендом (PDF/DOC/DOCM/DOCX/TXT/MD/MARKDOWN/RST/PPTX/TEX/ZIP/RAR/7Z/PY/CPP/C/H/IPYNB) + подпись «до 5 файлов, до 50 МБ на каждый» |
| `TeachersPage.tsx` | счётчик преподавателей в шапке берётся из `/stats` — совпадает с главной |

### 5. Чистка БД (выявленные дефекты)

`scraper/.state/phase10_cleanup.sql` (gitignored, применён через `psql -f`):
3 записи `teacher`-плейсхолдеров → `''`, 23 названия без `(MD)`, описание #93 обнулено,
10 сырых TG-материалов (268–277) перенумерованы и получили тип `lecture`/`exam`,
Markdown вычищен из описаний 264–277, 7 чанков (материалы 5, 12–16) с e-mail/«по телефону»
замаскированы, `search_tsv` пересчитан.

Очередь `queue-pending`: 7 учебных `department`-материалов одобрены, 12 служебных
(титульники, отзывы рецензента, ГОСТ, безликие `edu_archive`) отклонены — `pending` = 0.

### 6. Тесты

| Проверка | Результат |
|---|---|
| `pytest tests -q` (scraper) | **317 passed** (было 308; +9 `tests/test_phase10_fixes.py`) |
| `tests/test_tg_settings_gate.py` | переведён на контракт H-2 (файловая сессия считается) |
| backend `python -m tests.test_phase10_fixes` | **ИТОГ: OK (9 проверок)** — C-1, H-3, H-5, M-2, M-3, M-4 |
| backend `tests.test_security_p0` | **ИТОГ: OK (9)** |
| backend `tests.test_privacy` | **ИТОГ: OK (13)** |

## 2026-12-13 — Фаза 9B (продолжение): приватные учебные чаты, полный `tg-discover`, первая волна

Ветка `feature/scraper`. Миграций **нет**, образы **не пересобирались**, `docker compose down`/
`up --build` не выполнялись, `.env` и том `hf_cache` не тронуты. `scraper` **не
перезапускался** — фоновый 18-недельный обход продолжался (110 → 225 групп из 947).

### 1. Сессия Telegram

| Проверка | Результат |
|---|---|
| `/app/.state/tg_user.session` | файл на месте (28 672 Б) |
| `is_user_authorized()` через `TelegramGateway` | **True**, `is_bot=False`; телефон/ник не печатались |
| Гейт `tg_auth_problems()` | пусто |

### 2. Учебные чаты из `scraper/.state/tg_chats.txt` (локальный, gitignored)

Отобраны 4 учебных чата/супергруппы МАИ: «конспекты~», «экзамены»,
«09.03.04 ПрогИнж 2025», «М30-211БВ-25». Отброшены: личные переписки
(«анонки МАИ Messages»), анонсы («Анонки МАИ»), абитуриенты («МАИ 3 МН чат
абитуриентов (2025)»), «Подслушано МАИ», «МАИнчик | знакомства».
Реальные numeric `chat_id` в Git не попадают: они остаются в `.state` и передаются только
через `--channels=-100…`.

### 3. Код

| Файл | Что именно |
|---|---|
| `scraper/scraper/tg/telethon.py` | `resolve_chat()`: для numeric `-100…` при ошибке `get_entity` делает **read-only** `get_dialogs` и ищет entity по нормализованному id (`find_dialog_by_id`, кэш диалогов один раз на шлюз). Причина: у свежей сессии пуст кэш `access_hash`, Telethon отвечал `Cannot find any entity corresponding to "-100…"` |
| `scraper/scraper/tg/harvester.py` | `ensure_tg_source()`: `web_sources.name` приватного чата = `TG: <название>` **без числового id** (раньше «TG: -100… экзамены»); публичный — `TG: @handle` |
| `scraper/scraper/tg/harvester.py` | `_title_hint()`: подписи-служебки без темы (`ЛК // // 21.10.26 //`, `Тема 1.pdf`, только даты) больше не становятся заголовком — уступают авто-неймингу из предмета/типа |
| `scraper/seed/tg_channels.yaml` | `approved` стал рабочим блоком: `@mai_konspekty_pmi` (единственный публичный учебный архив из разведки); в комментарии зафиксировано, почему остальные `review` отклонены |
| `docs/04_SCRAPER_SPEC.md` | пример с реальным приватным id заменён на синтетический `-1001234567890`; добавлено правило «id приватных чатов в Git не коммитятся» |
| `scraper/tests/test_tg_discovery_and_pipeline.py` | тест `...numeric_ids` переведён на синтетический id; новые тесты `test_private_chat_source_name_has_no_numeric_id`, `test_title_hint_skips_service_captions` |
| `scraper/tests/test_tg_list_chats.py` | новые тесты `test_numeric_chat_id_resolves_through_dialogs`, `test_invite_links_are_rejected_without_network` |
| `scraper/.state/*` (gitignored) | локальные помощники: `tg_check.py` (read-only проверка сессии), `tg_edu_chats.py` (отбор учебных чатов без печати id), `probe_channels.py` (проба 40 постов без скачивания), `run_dryrun*.sh`, `run_wave1.sh`, `ps_check.sh`, `tg_wave1_watch.sh` |

### 4. Полный `tg-discover`

12 запросов `contacts.Search`, глубина 1, `FloodWait` не потребовался.
Итог: **69 каналов проверено**, `noise=5`, `reject=57`, `review=7`. Кандидаты —
`scraper/.state/tg_candidates.json`.

| название | @handle | подписчики | файлов в 40 постах | оценка МАИ | вердикт |
|---|---|---|---|---|---|
| Учёба по обмену МАИ | @exchange_programs_mai | 0 | 3 | strong | review |
| Космос в МАИ | @kosmos_mai | 0 | 3 | strong | review |
| МАИ \| Конспекты (ПМИ 25-26) | @mai_konspekty_pmi | 0 | 4 | weak | review |
| Робототехника МАИ | @institute7mai | 0 | 3 | strong | review |
| 311 кафедра | @kaf311 | 0 | 8 | none | reject |
| Вступительные испытания МАИ | @vi_maiuniversity | 0 | 1 | strong | review |
| 307++ info | @info307 | 0 | 1 | weak | review |

`approve` не выставился никому: у публичных каналов `participants_count` из
`contacts.Search` = 0, а вердикт `approve` требует ≥30 подписчиков.

### 5. Проба содержимого (read-only, 40 постов)

| Канал | Что внутри | Решение |
|---|---|---|
| @mai_konspekty_pmi | настоящие конспекты: мат. анализ 1–2 семестр, дискретная математика | **в сбор** (но PDF 38–76 МБ > лимита 15 МБ, проходит 1 файл 11.9 МБ) |
| @kaf311 | кафедральный админ-чат: пересдачи, ведомости, ПГАС-анкеты, шаблоны `.rar/.xlsx` | не учебный материал |
| @info307 | новости института №3: стажировки, коворкинг, прививки | не учебный материал |
| @kosmos_mai | абитуриентский канал: проходные баллы, зачисление, общежитие | не учебный материал |
| @institute7mai | абитуриентский канал: дни открытых дверей, учебные планы, мерч | не учебный материал |
| @exchange_programs_mai | анонсы программ обмена | не учебный материал |

### 6. `--dry-run` и первая волна

| Прогон | Результат |
|---|---|
| `--dry-run` (6 публичных + 4 приватных чата) | 1694 сообщения, **97 документов** отобрано антишумом, скачиваний 0; причина отказа приватных чатов до фикса — `channel_unavailable` (numeric id без `access_hash`) |
| первая волна (`--max-messages 200 --max-files 120 --max-per-channel 25 --fresh`) | 5 источников, **812 сообщений**, 13 документов отобрано, **10 залито**, 1 дубль, 2 скана без текста, `ingest_failures=0`, `errors=0` |
| отсеянный шум волны | `short_text=497`, `empty=141`, `no content=136`, `file_too_large=4`, `extension_not_allowed(.dng/.png)=3`, `media skipped(video/sticker/voice/poll)=15`, `advertisement=3` |



### 7. Состояние БД

| Метрика | До | После |
|---|---|---|
| `materials` | 258 | **268** (+10, все `ready`) |
| `document_chunks` | 14 575 | **14 865** (+290) |
| `title ILIKE 'учебный материал%'` | 0 | **0** |
| `web_sources` telegram | 0 | **5** (1 публичный + 4 приватных, `is_active=false`) |
| элементов очереди `source='telegram'` | 0 | **10** (у всех `url=''`) |
| `processing` / `error` | 0 / 0 | **0 / 0** |

Примеры новых материалов: «Магнитное поле и его характеристики ЛК» (other),
«Из “6 Несобственные интегралы”» (other), «Алгебраическая сумма комплексов токов…» (other),
«ПЕРВЫЙ ВОПРОС (ТЕОРЕТИЧЕСКИЙ)» (exam), «Кидаю образец титульника» (other).

### 8. Анонимность / ПДн

| Проверка | Результат |
|---|---|
| `@ник`, `t.me`, `telegram.me` в `title`/`description` новых материалов | **0** |
| телефоны / e-mail в `title`/`description` | **0 / 0** |
| `@ник`, `t.me`, телефоны в 290 новых чанках | **0** |
| `web_sources.name` с числовым id | было 4 → **0** (переименованы в «TG: экзамены» и т.п.) |

### 9. Проверки

| Проверка | Результат |
|---|---|
| `pytest tests -q` (scraper) | **308 passed in 15.13 s** (было 304: +2 `test_tg_list_chats`, +2 `test_tg_discovery_and_pipeline`) |
| backend `tests.test_privacy` / `tests.test_api_smoke` | **ИТОГ: OK (13 проверок)** / **РЕЗУЛЬТАТ: OK** |
| Фоновый обход 18 недель | **225/947**, `403_waits=0`, процесс жив (проверка через `/proc`, `ps` в образе нет) |
| RAM | `scraper` 157 MiB / 512 MiB (пик волны ~271 MiB), `worker` 2.68 GiB, `backend` 534 MiB |

## 2026-12-13 — Фаза 9B: `tg-list-chats`, числовые chat_id, первая волна Telegram (блокер сессии)

Ветка: `feature/scraper`. Миграций нет, образы **не пересобирались**, `docker compose down`/
`up --build` не выполнялись, `.env` и том `hf_cache` не тронуты. `scraper` **не
перезапускался** — фоновый 18-недельный обход продолжал идти (110/947 на момент проверки).

### 1. `tg-list-chats` — только группы и каналы аккаунта

| Файл | Что именно |
|---|---|
| `scraper/scraper/tg/types.py` | `TgDialog` (`chat_id`, `title`, `kind`, `username`, `participants`, свойство `handle`), `entity_kind()` (`channel` / `megagroup` / `group` / `""`), `normalized_entity_id()` (`-100…` для каналов/супергрупп, `-id` для `Chat`), `dialog_view()` — **личные переписки (`is_user`) возвращают `None`** |
| `scraper/scraper/tg/telethon.py` | `TelegramGateway.list_dialogs(limit=0)` — read-only `get_dialogs` через общий `call` (FloodWait `e.seconds + 5`), фильтрация выполняется `dialog_view`; `interactive_login_to_file()` в подсказках печатает `tg-list-chats` |
| `scraper/scraper/__main__.py` | `cmd_tg_list_chats` + `_render_dialog_table` + `DIALOG_TYPE_ORDER`; парсер `tg-list-chats [--limit N] [--json]`; сортировка `channel → megagroup → group`, затем по подписчикам |

Вывод: `Название | Тип (channel/megagroup/group) | ID (-100…) | @username` + сводка
`Всего групп/каналов: N (channel=…, megagroup=…, group=…)`. Телефон, ники из личных чатов
и сами личные чаты в отчёт не попадают by design.

### 2. Числовые `chat_id` в `sync-tg-mai`

| Файл | Что именно |
|---|---|
| `scraper/scraper/tg/harvester.py` | `normalize_channel_ref()`: `@name`/`t.me/name` → `name`, числовой `-100…` → сам id (инвайты по-прежнему отбрасываются); `channel_ref_target()` → аргумент `resolve_chat`; цикл прогона разрешает и `@handle`, и `-100…`; чекпоинт/логи/ключи источников работают с id |
| `harvester.py` | `ensure_tg_source(handle, title, chat_id=…)`: для приватного чата `chat_ref` = id, `base_url=""`, `tg_chat_id` заполняется (раньше получался `https://t.me/` и `@` без имени) |
| `harvester.py` | `_publish()`: `source_url` остаётся ссылкой только для публичных каналов; для приватных чатов — пустая строка (в БД не попадают ссылки на личные чаты) |

### 3. Тесты

| Файл | Что именно |
|---|---|
| `scraper/tests/test_tg_list_chats.py` (новый) | 4 теста: типы диалогов и `-100…`-id, отсев `User` (личные переписки), таблица без ФИО/телефона/ника, `TgDialog.handle` |
| `scraper/tests/test_tg_discovery_and_pipeline.py` | +1 тест `test_channel_refs_accept_public_handles_and_numeric_ids` (хендлы, id, инвайты, мусор) |

### 4. Живые прогоны

| Проверка | Результат |
|---|---|
| `tg-list-chats` | **222** группы/канала: `channel=165`, `megagroup=42`, `group=15`; личные переписки не выводились |
| `tg-discover` (полный) | частично: **54 кандидата** записано (`noise=2`, `reject=52`, `approve/review=0`), у всех `files=0`; МАИ-подтверждение: `@maiuniversity` strong, `@reo_vuc_mai` strong, `@molodejkamai` weak |
| `sync-tg-mai --dry-run --channels @maiuniversity` | `TelegramAuthError: сессия не авторизована`; скачиваний 0, записей в БД 0 |
| Причина | Telegram отозвал ключ: `AuthKeyUnregisteredError` (сессия структурно цела: `dc_id=2`, ключ 256 Б). До отзыва ~2 мин шли `Server closed the connection … 8 expected bytes` |
| `pytest tests -q` (scraper) | **304 passed** (было 299; +4 `test_tg_list_chats`, +1 в `test_tg_discovery_and_pipeline`) |
| backend `tests.test_privacy` / `tests.test_api_smoke` | **ИТОГ: OK (13 проверок)** / **РЕЗУЛЬТАТ: OK** |
| БД | `materials` 258 / `ready` 258 (+0), `title ILIKE 'учебный материал%'` = 0, `tg_mai`-элементов в очереди 0, `web_sources` telegram 0 |
| Фоновый 18 недель | 110/947, `403_waits=0`, процесс жив; RAM `scraper` 218.9 MiB / 512 MiB во время разведки |

### 5. Сессия

Файл сессии лежал в `/app/tg_user.session`, а `TG_SESSION_FILE` по умолчанию —
`/app/.state/tg_user.session` (гейт `tg_session_ready` возвращал `False`). Копия сделана в
`scraper/.state/tg_user.session`, дубль в корне `scraper/` удалён; `*.session` в
`.gitignore`. После отзыва ключа нужен новый интерактивный `tg-login`.

## 2026-12-13 — Фаза 9A: безопасный Telegram-движок (сессии, `tg-discover`, `sync-tg-mai`)

Ветка: `feature/scraper`. Миграций нет, образы **не пересобирались**, `docker compose down`/
`up --build` не выполнялись, `.env` и том `hf_cache` не тронуты. `scraper` **не
перезапускался** (код применяется рестартом; фоновый 18-недельный обход продолжал идти).

### 1. Безопасность сессий и `.gitignore`

| Файл | Что именно |
|---|---|
| `.gitignore` | `*.session`, `*.session-journal`, `*.session-*`, `*.session.sqlite` — файл сессии Telethon = полный доступ к аккаунту. Проверено: `git check-ignore -v test.session test.session-journal scraper/.state/tg.session` → три совпадения (строки 39/41/35) |
| `scraper/scraper/tg/telethon.py` | `_make_session()`: `TG_SESSION_STRING` из `.env` важнее файла; иначе `SQLiteSession` из `TG_SESSION_FILE` (`/app/.state/tg_user.session`). `session_file_parts()` режет путь на `(name, dir)`. Секреты в лог не попадают — только `bool`-факт наличия |
| `scraper/scraper/settings.py` | `tg_session_file` (`TG_SESSION_FILE`, дефолт `/app/.state/tg_user.session`), `tg_keys_ready`, `tg_session_ready`, `tg_auth_problems()` (гейт для `tg-discover`/`sync-tg-mai`); `tg_ready` для сервиса `tg_collector` не менялся |

### 2. Общие индексы БД (без дублирования кода)

| Файл | Что именно |
|---|---|
| `scraper/scraper/classify_index.py` (новый) | `SubjectIndex`, `TeacherIndex`, `GroupIndex`, `normalize_key`, `translit_key`, `compact_group_code`, `detect_institute_number`, `detect_course`, `dominant_institute`, `dominant_course` — вынесены из `adapters/github_mai.py` без изменения поведения |
| `scraper/scraper/adapters/github_mai.py` | блок индексов заменён реэкспортом из `classify_index` (внешние импорты и тесты Фазы 8 работают без правок) |

### 3. Разведка каналов (`python -m scraper tg-discover`)

| Файл | Что именно |
|---|---|
| `scraper/scraper/tg/discover.py` (новый) | 3 механики: `contacts.Search` по 12 запросам МАИ, `channels.GetChannelRecommendations` от seed/релевантных каналов, «снежный ком» упоминаний `@username`/`t.me/...`; оценка по последним 40 постам без скачивания; `ChannelCandidate` + слияние наблюдений; `tg_candidates.json` (атомарно); компактная таблица `название \| @handle \| подписчики \| файлов в 40 постах \| оценка МАИ \| вердикт`; `run_discover()` — read-only оркестратор |
| `discover.py` | `floodwait_step()`: `FloodWaitError ≤ 120 c` → `sleep(e.seconds + 3)`, дольше → `DiscoveryStopped` (прогресс сохранён, штатный выход); `_client_call()` применяет политику к каждому шагу |
| `scraper/scraper/tg/telethon.py` | `paced_call()` (пауза, FloodWait решает вызывающий), `whoami()` (без телефона/ника), `search_public()`, `recommendations()`, `channel_about()`, `interactive_login_to_file()`; Telethon по-прежнему только здесь |
| `scraper/seed/tg_channels.yaml` (новый) | `seeds: []` (заполняется руками), `approved: []` (**только после ручного утверждения**), `blocked: []`, `queries` (12 запросов МАИ), `blocked_keywords` (новости/мемы/реклама/…) |
| `scraper/scraper/tg/signals.py` (новый) | общие текстовые признаки: `EDU_EXTENSIONS`, `edu_marker_hits`, `looks_like_edu_text`, `is_advertisement`, `is_edu_document` — один источник правил для discover и harvester |

### 4. Промышленный сбор (`python -m scraper sync-tg-mai`)

| Файл | Что именно |
|---|---|
| `scraper/scraper/tg/harvester.py` (новый) | только `approved` (или `--channels`); `--dry-run` (ни одного скачивания), `--max-messages` (300), `--max-files`, `--max-per-channel`, `--resume/--fresh` |
| `harvester.py` | антишум: `.pdf .docx .doc .pptx .md .tex .txt .djvu .ipynb`, 500 Б…15 МБ; текстовые гайды ≥1200 символов с учебными маркерами; голосовые/стикеры/мемы/реклама/короткие объявления — отказ до скачивания; контекст = подпись + ±2 соседних сообщения того же автора/ветки |
| `harvester.py` | привязка к БД (`binding_from_context`): институт/курс/предмет/преподаватель/тип через индексы `classify_index`; `TgIndexContext` грузит справочники с деградацией при недоступной БД |
| `harvester.py` | дедуп: `(channel_id, message_id)`, `document_id`, `sha256` контента + БД (`find_existing_file`/`find_queue_by_sha`); чекпоинт `scraper/.state/tg_sync_checkpoint.json` (`last_msg_id`, документы, sha256; атомарная запись) |
| `harvester.py` | анонимность: `strip_identities()` (ники, `t.me/...`, «Переслано от …») + `privacy.sanitize_text(strict=True)`; `title`/`description` проходят `material_naming.clean_material_fields` + `privacy.sanitize_title`, `source_url=""`, `is_anonymous_source=True` |
| `harvester.py` | `ensure_tg_source()` — источник `web_sources` на канал (`is_active=false`), чтобы очередь модерации имела `source_id` |
| `scraper/scraper/tg/types.py` | `TgDocument.document_id` (`document.id`) — ключ дедупликации «тот же файл в другом посте» |

### 5. CLI

| Команда | Что делает |
|---|---|
| `python -m scraper tg-login [--session PATH]` | интерактивная авторизация Telethon → `/app/.state/tg_user.session`; в stdout только путь |
| `python -m scraper tg-discover [--dry-run] [--limit-queries N] [--depth 0-2] [--max-channels N] [--channels @a,@b] [--config/--candidates/--fresh]` | разведка + таблица кандидатов |
| `python -m scraper sync-tg-mai [--channels @a,@b] [--dry-run] [--max-messages 300] [--max-files N] [--max-per-channel K] [--resume/--fresh] [--checkpoint] [--config]` | сбор материалов из утверждённых каналов |

### 6. Проверки Фазы 9A

| Проверка | Результат |
|---|---|
| `pytest tests -q` (scraper) | **299 passed in 15.61 s** (было 282; +17 в новом `test_tg_discovery_and_pipeline.py`) |
| backend `tests.test_privacy` / `tests.test_api_smoke` | **ИТОГ: OK (13 проверок)** / **РЕЗУЛЬТАТ: OK** |
| `.gitignore` | `test.session`, `test.session-journal`, `scraper/.state/tg.session` — **все игнорируются** |
| Готовность Telegram в контейнере | `TG_API_ID` — **есть**, `TG_API_HASH` — **есть**, `TG_SESSION_STRING` — **нет**, файлов `*.session` — **0**, `TG_COLLECTOR_ENABLED` — не задан |
| `tg-discover --limit-queries 3` | штатный отчёт «нет авторизованной сессии» + команда `tg-login` (без зависания на SMS-коде) |
| `sync-tg-mai --dry-run` | штатный отчёт о нехватке сессии (тот же гейт) |
| Фоновый обход 18 недель | **72/947** групп, `requests=1224`, `block_waits=0`, процесс жив, `scraper` **130.7 MiB / 512 MiB** |

### Ограничения

1. **Сессии нет**: `TG_SESSION_STRING` не задан, файла `/app/.state/tg_user.session` нет —
   живое подключение (`get_me`) в этой задаче не выполнялось. Пользователь запускает
   `docker compose exec -it scraper python -m scraper tg-login` (телефон/код/2FA
   спрашивает Telethon).
2. `tg_channels.yaml` поставляется **пустым** (`seeds/approved = []`): выдуманных каналов
   в конфиге нет; список утверждается вручную по таблице `tg-discover`.
3. `sync-tg-mai` вживую не запускался (нет сессии) — правила покрыты офлайн-тестами,
   включая публикацию в очередь/библиотеку с монкипатчем БД.
4. `tg login` (StringSession) оставлен для совместимости; основной путь — `tg-login`
   с файлом сессии.




## 2026-12-13 — Фаза 9: полный обход всех 18 недель расписания (`--group-first`) + фикс пропавших предметов

Ветка: `feature/scraper`. Миграций нет, образы **не пересобирались**, `docker compose down`/
`up --build` не выполнялись, `.env` и том `hf_cache` не тронуты. Применение:
`docker compose restart scraper`. Полный обход запускается detached
(`docker compose exec -d`), чекпоинт и лог — в новой gitignored-папке `scraper/.state/`
(монтируется в контейнер как `/app/.state`).

### 1. Причина пропажи «Алгоритмы и обработка данных» у `М3О-211БВ-25`

Разведка живым `httpx` (`verify=False`, 1 прогрев + недели 1…18): предмет идёт
**неделями 9–16**, а быстрый режим Фазы 7A запрашивал только неделю 6 (и неделю 12
лишь при пустой первой). Вывод: **бага разбора HTML нет** — вёрстка штатная
(название из двух узлов `Алгоритмы и обработка ` + `<span>данных`), парсер её читает
(типы `ЛК/ЛР/ПЗ`). Реальная находка вёрстки — **подгруппы в одном слоте**: у ЛР
«Алгоритмы и обработка данных» два преподавателя в одной паре (Дмитриева + Лебедев),
старый код брал только первый `ppc.php`-линк.

### 2. Что изменено

| Файл | Что именно |
|---|---|
| `scraper/scraper/adapters/mai_schedule_structure.py` | `parse_weeks_spec(raw, exclude, max_week)` — диапазоны `1-5,8-18`, `--exclude-weeks 6,7`, en dash, понятные `ValueError`; `parse_schedule_page` создаёт **пару на каждого преподавателя слота** (подгруппы), `dict.fromkeys` убирает дубли; быстрый режим `sync_schedule_structure` теперь **всегда** берёт две недели (6 и 12) и объединяет пары; `ScheduleClient(block_backoff=…, block_rounds=…)` с счётчиками `block_waits`/`requests`; `GROUP_FIRST_BACKOFF = (60,120,180,300)`; `sync_schedule_group_first()` — обход по группам (1 прогрев + все недели), мёрж `ON CONFLICT`, чекпоинт **после каждой группы**, лог прогресса каждые `progress_every=5` групп, `gc.collect()`; `STATE_DIR = scraper/.state` (в контейнере `/app/.state`) |
| `scraper/scraper/repository.py` | `merge_group_schedule_links(code, links, *, count_new=False)` — при `count_new` считает **новые** пары «предмет+преподаватель» (предварительный `SELECT` существующих в той же короткой сессии), отсутствующая группа → `0` + warning |
| `scraper/scraper/__main__.py` | `sync-schedule-structure`: `--weeks 1-5,8-18` (диапазоны), `--exclude-weeks`, `--group-first`, `--groups`, `--log`; чекпоинт по умолчанию для `--group-first` — `scraper/.state/schedule_18w_checkpoint.json` |
| `.gitignore` | `scraper/.state/` — чекпоинты и логи долгих прогонов не попадают в git |
| `scraper/tests/test_schedule_structure.py` | +6 тестов: разбор реального фрагмента «Алгоритмы и обработка данных» (ЛК, два узла, «битый» `<h5>`), подгруппы в одном слоте (оба преподавателя), `parse_weeks_spec` (диапазоны/исключения/ошибки), чекпоинт групп + лог (атомарная запись, битый файл), формат строки прогресса, `_format_duration` |

### 3. Проверки Фазы 9

| Проверка | Результат |
|---|---|
| `pytest tests -q` (scraper) | **282 passed in 14.64 s** (было 277; +6 в `test_schedule_structure.py`, файл — 14 тестов) |
| Живой тест 2 групп (`--group-first --groups М3О-211БВ-25,М8О-202БВ-25 --weeks 1-5,8-18`) | 2/2 группы, `pairs=647`, `links=40`, `new_links=12`, `new_teachers=1`, `empty_weeks=0`, `errors=0`, `elapsed=58 s` |
| `М3О-211БВ-25` после 18 недель | **10 предметов / 25 связей** (было 9/14): «Алгоритмы и обработка данных» — Дмитриева (`ЛК,ЛР`) + Лебедев (`ЛР`); «Программирование» +ЛР (Андреянова), «Теория графов» +ЛР (Борисов), «Физика» +4 преподавателя ЛР/ПЗ, «Электротехника и электроника» `ЛК,ЛР,ПЗ` |
| Полный фоновый прогон | `docker compose exec -d … --group-first --weeks 1-5,8-18`; в логе `group-first: групп 947, недель 16`; чекпоинт пишется после каждой группы (`М1В-102БВк-26` — первая) |
| RAM `scraper` | **127 MiB / 512 MiB** (два процесса: планировщик ~52 MiB + обход ~75 MiB), CPU 5 % |

## 2026-12-13 — Фаза 8: массовый сбор учебных материалов МАИ с GitHub (антишум + привязка к БД)

Ветка: `feature/scraper`. Миграций нет, образы **не пересобирались**,
`docker compose down`/`up --build` не выполнялись, `.env` и том `hf_cache` не тронуты.
Применение: `docker compose restart scraper` (backend/worker не менялись: схема БД и
ингест-эндпоинт прежние). Долгие прогоны — detached (`docker compose exec -d`),
логи `/tmp/gh_dryrun*.log`, `/tmp/gh_wave1.log`, чекпоинт
`/tmp/github_mai_sync_checkpoint.json`.

### 1. Адаптер `github_mai` — промышленный уровень

| Файл | Что именно |
|---|---|
| `scraper/scraper/adapters/github_mai.py` | **авторизация**: `Authorization: Bearer <GITHUB_TOKEN>` во всех запросах REST, `X-GitHub-Api-Version`, учёт `X-RateLimit-Remaining/Reset`; на `403` — `Retry-After` и пауза до 60 с (secondary rate limit), при исчерпанной квоте запрос пропускается (без часового ожидания); вежливая пауза поиска `SEARCH_MIN_INTERVAL=2.2` с (лимит 30 запросов/мин) |
| `github_mai.py` | **охват всех институтов**: `DEFAULT_SEARCH_QUERIES` = 15 тематических (`"МАИ" конспекты/билеты/лекции/методичка/экзамен/коллоквиум`, `mai.ru lectures`, `mai university notes`, `mai_labs`, `mai-study`, `mai-materials`, `mai oop`, `MAI M8O`, `mai-labs`) + 20 кириллических (`М1О`…`М10О`) + 9 латинских (`M1O`…`M9O`) — **44 запроса** вместо 16 |
| `github_mai.py` | **скоринг**: звёзды (кап 50) + свежесть (`pushed_at` ≤1 года +2, ≤2 лет +1) + плотность файлов (кап 20) + бонус +5 за «пустой» институт (<15 материалов в БД) +1 за определённый институт; репозитории сортируются по скору, `max-repos 60` сканирует до 120 кандидатов |
| `github_mai.py` | **антишум — репозиторий**: `fork == true` отбрасывается; `mai_evidence()` возвращает `strong/weak/none` (шифр группы `М8О-211Б`/`M3O-101` **только с номером**, «Московский авиационный», `mai.ru`, слитные `labsmai`/`maistudy`/`mai_oop`/`python-mai`, редкая фамилия преподавателя из БД); ложные «май»/«Mai»-персонаж/`mail`/`main`/`maimai`/`M1OS`/`m1oky`/`m2o` (Mafia 2 Online) отсекаются; слабое совпадение принимается только при `mai` в имени репо **и** русском контексте; репозитории-приложения (`blog/admin/bot/site/calculator/sdk/sample/test`) с <3 файлами — `reject_not_educational_repo`; репо без учебных файлов — `reject_no_educational_files` |
| `github_mai.py` | **антишум — файл**: `.pdf .docx .doc .pptx .md .tex .txt .djvu .ipynb`, размер 500 Б…**15 МБ**; `.md/.txt/.tex/.ipynb` — ≥400 символов осмысленного текста (без ссылок/повторов), PDF/DOCX/PPTX — ≥300; `README.md` только как конспект ≥1500 символов и не оглавление (>50 % строк-ссылок → `readme_toc`); стоп-лист `LICENSE/CONTRIBUTING/CODE_OF_CONDUCT/CHANGELOG/.github/node_modules/venv/build/cmake/CMakeLists/Makefile/package-lock/requirements.txt/Doxyfile/резюме/иконки` |
| `github_mai.py` | **дедупликация**: `source_url` (до скачивания), Git blob SHA (`scraped_items_queue.payload_json->>'blob_sha'`), sha256/md5 контента, sha256 очереди — одинаковые PDF/методички из разных студенческих реп не плодятся |
| `github_mai.py` | **извлечение текста**: PDF (`pypdf`), DOCX (stdlib), PPTX (`ppt/slides/*.xml` через stdlib), IPYNB (JSON-ячейки), legacy `.doc` (best-effort UTF-16LE/cp1251, иначе `unreadable_file`), `.djvu` — как скан без текстового слоя |
| `github_mai.py` | **автопривязка к БД**: компактные индексы `SubjectIndex` (1 627 `canonical_name` + алиасы, транслит `terver`→`тервер`), `TeacherIndex` (2 106 фамилий, омонимы только с контекстом института), `GroupIndex` (`study_groups`, латиница↔кириллица `M3O-211B`≡`М3О-211Б`); институт = мода по путям файлов (`dominant_institute`), курс — из шифра `М8О-2xx`/папок `2_course`/`3_sem`; тип — `material_type_hint` + путь (`tickets/билеты/шпоры`→exam, `лекции/конспект`→lecture и т.д.) |
| `github_mai.py` | **классификация без LLM**: `config_json.classify_with_llm: false` — файл, прошедший антишум, считается учебным (детерминированно); GigaChat остаётся для авто-нейминга в `worker`. Публичные `title`/`description`/файл проходят `privacy.py` (`owner_login`/`repo_name` вырезаются), сырые `tickets`/`lections`/`lab1_v2` принудительно заменяются авто-неймингом |
| `github_mai.py` | **CLI-режим**: `run_github_source(..., max_repos, max_files, max_per_repo, institutes, dry_run, checkpoint, resume)`; `--dry-run` не пишет в БД/MinIO, печатает воронку/решения; чекпоинт `/tmp/github_mai_sync_checkpoint.json` (`.tmp` + `os.replace`), `--resume` пропускает обработанные репозитории |
| `scraper/scraper/repository.py` | `find_queue_by_blob_sha()`, `find_queue_by_url()`, `material_counts_by_institute()`, `teachers_surname_index()` (id/фамилия/ФИО/номер института), `study_group_index()` (шифр→институт/курс) |
| `scraper/scraper/__main__.py` | CLI `sync-github-mai`: `--dry-run`, `--max-repos 60`, `--max-files 0`, `--max-per-repo 12`, `--institutes 1,2,4,6,7,9,10`, `--checkpoint`, `--resume`, `--fresh`, `--source`; отчёт `HarvestStats.report()` (воронка, институты, типы, причины отказов, решения по репо) |
| `scraper/seed/sources.yaml` | источник 154: `classify_with_llm: false`, `max_search_repos: 60`, `max_files_per_repo: 12`, `min_file_kb: 0.5`, `max_file_mb: 15`; явный список `search_queries` убран (используются 44 запроса из кода) |
| `scraper/scraper/extract/urls.py` | `FILE_EXTENSIONS` дополнены `.ipynb`, `.tex`, `.djvu` — ноутбуки и LaTeX-конспекты МАИ скачиваются, а не отбрасываются как «unsupported extension» |
| `scraper/tests/test_github_mai_filter.py` | **новый**: 18 тестов — форки/«май»/«Mai»-персонаж/`M1OS`/`m2o`; «голый код» и репо-приложения; `LICENSE/README`-заглушки и файлы >15 МБ; институт/курс/предмет из путей (`M3O-211B-25/terver/tickets.pdf`, `И6/сопромат/лекции.md`); латиница↔кириллица; дедуп по blob SHA; README-stub; `build_plan` со скорингом и отказами; очистка ников/ФИО из заголовков |

### Проверки Фазы 8

| Проверка | Результат |
|---|---|
| `pytest tests -q` (scraper) | **277 passed** (было 259: +18 `test_github_mai_filter`) |
| backend: `test_api_smoke` / `test_privacy` / `test_qa_batch2` / `test_structure_profile` | **OK** / **OK (13)** / **OK (9)** / **OK (6 без сети)** |
| `GITHUB_TOKEN` в контейнере `scraper` | **есть** (`bool(os.getenv(...)) = True`; значение в отчёт не выводится) |
| `sync-github-mai --dry-run --max-repos 60` | 78 найдено → **57 прошло антишум** → **418 файлов** отобрано; ложные `M2O`/`M1OS`/«Mai»-персонажи отсеяны |

### 2. Волна 1 (контролируемый прогон)

`sync-github-mai --max-repos 50 --max-files 200 --max-per-repo 12` (detached,
`/tmp/gh_wave1.log`). План: **78 найдено → 50 принято → 378 файлов**. Прогон остановлен
на чекпоинте после **9 репозиториев** (в чекпоинте 8 завершённых: `mai_study`,
`mai_oop_examples_public`, `MAI-projects`, `BigDataConspects`, `M8O-408B-20`,
`ml_lecture`, `mai-labs`, `mai_oop`). Причина паузы — `worker` индексирует крупные
PDF-лекции по 500–900 чанков (3 параллельно, ~2–3 материала/мин); чекпоинт
`/tmp/github_mai_sync_checkpoint.json` позволяет продолжить `--resume` без повторной
загрузки. Уже залито **53 материала**, все `ready`, `processing = 0`, `ingest failed = 0`.

| Метрика воронки Волны 1 | Значение |
|---|---|
| Найдено GitHub-поиском | 78 |
| Прошло антишум уровня репозитория | 50 (из плана на 60 — 57) |
| Файлов отобрано | 378 |
| Залито материалов | **53** |
| Дубликаты по `source_url` | 24 |
| Отброшено расширений (`.ipynb`/`.tex`/`.djvu` до фикса `FILE_EXTENSIONS`) | 21 |
| `README`-заглушки | 5 |
| `ingest failed` | 0 |

### 3. Результаты в БД (до → после Волны 1)

| Метрика | До | После |
|---|---|---|
| `materials` всего | 205 | **258** (+53) |
| `materials.status = ready` | 205 | **258** |
| `download_only` / `error` / `processing` | 0 / 0 / 0 | **0 / 0 / 0** |
| с `institute_id` | 149 (72.7 %) | **170 (65.9 %)** |
| с `subject_id` | 102 (49.8 %) | **131 (50.8 %)** |
| `title ILIKE 'учебный материал%'` | 0 | **0** |
| ПДн/ники в новых `title`/`description`/`teacher` | — | **0** |
| GitHub-ссылки/ники в новых `document_chunks` | — | **0** |
| mojibake (`╨…`) в новых материалах/чанках | 2 материала / 42 чанка | **0 / 0** (исправлено) |

Новые материалы с привязкой: институт **21/53 (39.6 %)**, предмет **29/53 (54.7 %)** —
ниже среднего по базе, потому что у студенческих реп часто нет ни шифра группы, ни
канонического названия предмета; привязка делается по пути/алиасам и при наличии
контекста. Распределение по институтам (в скобках — было): И2 1 (1), И3 19 (13),
И5 6 (5), И7 5 (5), И8 113 (99), И9 26 (26); И1/И4/И6/И10/И11/И14 — 0: в первых
9 репозиториях по скору их файлов не было, добор — следующим `--resume` /
`--institutes 1,4,6,10,14`.






## 2026-12-13 — Фаза 7D-2: ppc.php, вторая неделя расписания (week=7), фиксы шапки и test_teacher_detect

Ветка: `feature/scraper`. Миграций нет, образы **не пересобирались**,
`docker compose down`/`up --build` не выполнялись, `.env` и том `hf_cache` не тронуты.
Применение: `docker compose restart scraper` (backend/worker/frontend не затрагивались;
Vite dev-сервер подхватил `.tsx` сам). Фоновые прогоны — detached (`docker compose exec -d`),
прогресс в `/tmp/ppc_sync.log`, `/tmp/week7.log`, чекпоинты `/tmp/mai_ppc_done.txt`,
`/tmp/schedule_weeks_progress.json`.

### 1. UI-фиксы со скриншотов 7D-1

| Файл | Что именно |
|---|---|
| `frontend/src/App.tsx` | шапка на `lg+` больше не переносит строку: у `nav` `lg:flex-nowrap` и компактные `lg:gap-x-2`; бренд `shrink-0`; меню `lg:flex-1 lg:justify-center` с уменьшенными `lg:px-2 lg:text-[12px]` (на `xl` возвращаются обычные размеры); правый блок `min-w-0` (кнопка «Загрузить» остаётся `shrink-0`) |
| `frontend/src/components/ProfileChip.tsx` | чип группы `min-w-0 max-w-[13rem]` (span `truncate`) — ужимается при нехватке места, «Кабинет» `shrink-0`; мобильная 2-строчная шапка и `.nav-fade` не менялись |
| `frontend/src/pages/TeacherDetailPage.tsx` | пиллы дисциплин `flex flex-wrap gap-1.5`: каждый бейдж `max-w-[16rem]`, внутри `truncate` — предметы идут по 2 в ряд, а не столбиком |

### 2. `test_teacher_detect` (backend)

| Файл | Что именно |
|---|---|
| `backend/tests/test_teacher_detect.py` | тест переведён на **синтетические** данные («Тестпетров Захар Захарович» / прозвище «тестчеча»): реальные «Чечиковы» (id 41 и 319) больше не мешают `detect_teachers(limit=2)`. Запись создаётся в начале и удаляется в `finally` (идемпотентная уборка после падений); кейсы падежей/прозвища генерируются из констант. Чистые unit-проверки (`surname_stems`, `nickname_forms('чеча')`, фразовые прозвища) не изменились |

### 3. Обогащение преподавателей через `ppc.php?guid=` (`sync-mai-ppc`)

| Файл | Что именно |
|---|---|
| `scraper/scraper/adapters/mai_ppc.py` | **новый**: `parse_ppc_page` (шапка `table.data-table`: ФИО, строки «Должность» с rowspan, «Ученая степень», «Ученое звание», номер кафедры `Кафедра NNN`; «Образовательный центр» без номера → `center_without_department`), `sync_mai_ppc` (выборка `schedule_guid IS NOT NULL AND (department_id IS NULL OR academic_degree пуст)`, запись батчами по 100 вне HTTP, создание отсутствующих кафедр заглушкой `Кафедра NNN`, дополнение `bio_raw` строками «Должности: …»/«Звание: …» без затирания, backoff 60/120 с на nginx `403`, файл-чекпоинт `/tmp/mai_ppc_done.txt`, флаги `dry_run/limit/delay/fresh`) |
| `scraper/scraper/__main__.py` | CLI `sync-mai-ppc` (`--dry-run`, `--limit`, `--delay-min 1.2`, `--delay-max 1.8`, `--checkpoint`, `--fresh`) |

### 4. Вторая неделя расписания (`week=7`)

| Файл | Что именно |
|---|---|
| `scraper/scraper/adapters/mai_schedule_structure.py` | `SESSION_URL`; `ScheduleClient.session_page()`; `sync_schedule_weeks()` — обход всех активных групп из `study_groups` (прогрев + `week=N`), **мёрж** связей без удаления, JSON-чекпоинт `«code:week»` (`_load_week_checkpoint`/`_save_week_checkpoint`, атомарная запись), остановка по `ScheduleBlocked` с сохранением прогресса |
| `scraper/scraper/repository.py` | `schedule_groups(institutes)` (активные группы + номер института) и `merge_group_schedule_links(code, links)` — `INSERT … SELECT id FROM study_groups WHERE code=… ON CONFLICT (group_id, subject_id, COALESCE(teacher_id,0))` с объединением `lesson_types` |
| `scraper/scraper/__main__.py` | `sync-schedule-structure --weeks 6,7` (или `--week 7`), `--checkpoint`, `--fresh`; без `--weeks` поведение 7A не изменилось |
| `scraper/tests/test_schedule_structure.py` | `test_week_checkpoint_roundtrip` (JSON-чекпоинт, битый файл → пустой набор) |

### 5. Заготовка парсера сессии (без запуска)

| Файл | Что именно |
|---|---|
| `scraper/scraper/adapters/mai_schedule_session.py` | **новый**: `session_not_ready()` («расписание сессии ещё не готово», в т.ч. `&nbsp;`), `parse_session_page()` (блочная вёрстка `li.step-item` + резервный разбор таблицы; тип контроля Экзамен/Зачёт/Консультация, преподаватель с `guid`), `sync_schedule_session()` — парсит и считает, **в БД не пишет** (схемы сессии пока нет) |
| `scraper/scraper/__main__.py` | CLI `sync-schedule-session` (`--groups`, `--limit`, паузы) — вживую по 1360 URL не запускался |
| `scraper/tests/test_schedule_session.py` | **новый**: «ещё не готово», блочная вёрстка (экзамен/зачёт, ФИО+guid, дата/время/аудитория), табличный фолбэк |

### Проверки и статистика 7D-2

| Проверка | Результат |
|---|---|
| `frontend`: `npm run build` (`tsc && vite build` в контейнере) | 0 ошибок TS, `2262 modules`, CSS 37.02 kB, JS 335.09 kB, `✓ built in 24.14s` |
| `pytest tests -q` (scraper) | **259 passed in 8.06s** (было 251: +4 ppc, +3 сессия, +1 чекпоинт недель) |
| backend: 14 модулей `tests/test_*.py` | **14/14 OK**, в т.ч. `test_teacher_detect` — **OK** (синтетическая запись удаляется) |
| `sync-mai-ppc` (полный прогон, 4 окна из-за nginx 403) | 1036/1036 целей; последнее окно: `targets=190, dept_filled=28, degree_filled=79, bio_filled=73, no_dept_center=42, dept_missing=126, errors=0` |
| `week=7` (3 шарда по институтам, чекпоинты) | **947/947 групп**: synced 285+245+185, skipped 31+170+31; пар **10 584**, связей **6 521**, `errors=0`; `empty_week` — 16 (старые выпускные группы, где 7-й недели нет) |
| Playwright | 0 console error, 0 ответов 4xx/5xx, `overflow = 0` на 1280×800 / 1440×900 / 390×844 |
| Скриншоты | `tmp_screens/13_header_1280_fixed.png` (1280×800), `tmp_screens/14_teacher_pills_fixed.png` (1440×900) — не удалены |

### Статистика до/после (dbhub)

| Метрика | До | После |
|---|---|---|
| `group_subject_teachers` | 8 687 | **10 714** (+2 027 за `week=7`) |
| `subjects` | 1 435 | **1 627** (+192 предметов, встречаются только в знаменателе) |
| `teachers` | 2 074 | **2 106** (+32 из `week=7`) |
| `teachers.department_id IS NULL` | 441 | **331** (−110 через `ppc.php`) |
| `teachers.department_id IS NULL` (только `schedule_guid`) | 401 | **291** (−110) |
| `teachers.academic_degree` заполнено | 701 | **968** (+267) |
| `teachers.academic_degree` (только `schedule_guid`) | 697 | **964** (+267) |
| `departments` | 98 | **106** (+8 заглушек «Кафедра NNN») |
| `teachers.bio_raw` со строкой «Должности: …» / «Звание: …» | 0 / 0 | **149 / 210** |
| `study_groups` | 947 | 947 (без изменений) |



## 2026-12-13 — Фаза 7D-1: UI-фиксы, авто-нейминг материалов и быстрое обогащение из sveden/staff

Ветка: `feature/scraper`. Образы **не пересобирались**, `docker compose down`/`up --build`
не выполнялись, `.env` и том `hf_cache` не тронуты. Применение:
`docker compose exec backend alembic upgrade head` (миграция **`a7c4e1f8b2d6`**) →
`docker compose restart backend worker scraper frontend`.

### 1. UI-фиксы Фазы 7B

| Файл | Что именно |
|---|---|
| `frontend/src/App.tsx` | из `NAV_ITEMS` убран дубль `{ to: "/profile", label: "Кабинет" }` — «Кабинет ★ N» остался только в `ProfileChip`; на мобильном контейнер меню получил класс `nav-fade` (мягкий правый fade-out) |
| `frontend/src/index.css` | `.nav-fade`: `mask-image: linear-gradient(to right, #000 calc(100% - 2.5rem), transparent)` только при `max-width: 639px` |
| `frontend/src/pages/ProfilePage.tsx` | вместо заглушки `"кафедра —"` подпись кафедры рендерится только при `department_code` |
| `frontend/tailwind.config.js` | `fontFamily.mono: ["IBM Plex Mono", "Manrope", "monospace"]` — в IBM Plex Mono нет «№», кириллический fallback убрал tofu-бокс |
| `backend/app/routers/structure.py` | `_clean_aliases()` — алиасы без повтора `canonical_name` (регистр/пробелы/ё); `MaterialBriefOut.description` в ответах уровня 4 |
| `backend/app/schemas_structure.py` | `MaterialBriefOut.description: str \| None` |
| `frontend/src/components/MaterialCard.tsx`, `frontend/src/components/tree/SubjectDetailLevel.tsx`, `frontend/src/lib/labels.ts` | `formatMaterialDescription()` + `line-clamp-2` описание под названием; служебные описания (`Автоматически собрано: https://…`, «Открытый студенческий архив МАИ») не показываются |
| `frontend/src/api.ts` | `MaterialListItem.description`, `MaterialBrief.description` |

### 2. Авто-нейминг материалов (3 ступени)

| Файл | Что именно |
|---|---|
| `backend/app/services/material_naming.py` | **новый**: `is_generic_title` («Учебный материал 1», `scan_04.pdf`, `file (1)`, `004`), `is_noise_title` («доцент 806 кафедры», латиница вместо темы), `is_garbage_description` (КАПС-OCR), `title_from_text` (ступень 1), `description_from_text`, `suggest_names` со ступенью 2 (GigaChat-only, `providers=["gigachat"]`) и ступенью 3 (фолбэк `Лабораторная работа · Информатика (PDF)`); все сгенерированные поля повторно проходят `privacy.py` |
| `backend/app/worker.py` | после извлечения текста и `privacy.py`: `needs_naming()` → `suggest_names()` → `UPDATE title/description` + пересчёт `search_tsv`; работает и для материалов scraper (только бесплатный GigaChat) |
| `backend/app/routers/ingest.py` | при ингесте безликий `title` сразу заменяется фолбэком из метаданных, пустое описание заполняется |
| `scraper/scraper/material_naming.py` | **новый** лёгкий детектор + `clean_material_fields()` для `crawler.py`, `github_mai.py`, `tg/pipeline.py` — «Учебный материал» больше не попадает в библиотеку |
| `backend/app/seeds/backfill_material_titles.py` | **новый**: `--dry-run`/`--apply`, `--ids`, `--delay-min/--delay-max`, `--no-llm`; паузы между GigaChat, двойная проверка ПДн |
| `backend/tests/test_material_naming.py`, `scraper/tests/test_material_naming.py` | **новые** тесты generic-детектора, защиты ПДн и фолбэка |

### 3. Быстрое обогащение БД из открытых HTML МАИ

| Файл | Что именно |
|---|---|
| `scraper/scraper/adapters/mai_sveden.py` | **новый**: `sync_mai_staff` (70 staff-страниц `institutes.mai.ru` из `sitemap.xml`, пауза 0.3–0.5 с, `verify=False`), `sync_sveden_employees` (1 705 строк `mai.ru/sveden/employees`, строго по полному ФИО), `sync_sveden_programs` (`obrazovanie_5` → `study_programs`, PDF не скачиваются) |
| `scraper/scraper/__main__.py` | CLI: `sync-mai-staff`, `sync-sveden-employees`, `sync-sveden-programs` (у всех `--dry-run`) |
| `backend/alembic/versions/a7c4e1f8b2d6_study_programs.py` | **новая миграция**: таблица `study_programs` + уникальный ключ `(code, name, level, form)`, индексы `code`/`level` |
| `backend/app/models_knowledge.py` | ORM-модель `StudyProgram` |



### Проверки и статистика 7D-1

| Проверка | Результат |
|---|---|
| `frontend`: `npm run build` (`tsc && vite build` в контейнере) | 0 ошибок TS; `2262 modules`, CSS 36.53 kB, JS 334.87 kB, `✓ built in 46.39s` |
| `pytest tests -q` (scraper) | **251 passed in 15.19 s** (было 244) |
| `backend/tests/test_material_naming.py` | **ИТОГ: OK (8 проверок)** |
| `backend`: privacy / qa_batch2 / security_p0 / worker_llm / llm_fallback / material_resolve / chunk_filters / extractors / moderation_view / teacher_card_subjects / structure_profile(+live) / api_smoke | OK (13) / OK (9) / OK (9) / OK (6) / OK (18) / OK / OK / OK / OK (8) / OK / OK (6) + OK live / OK |
| `backend/tests/test_teacher_detect.py` | **FAIL** — предсуществующее состояние данных: после Фазы 7A в `teachers` два «Чечиков» (id 41 и 319), `detect_teachers(limit=2)` отдаёт `[41, 319]` и не включает временного тестового; к изменениям 7D-1 не относится |
| `materials` с `title ILIKE 'учебный материал%'` | 101 → **0** |
| переименовано `title` | 105 (первый прогон) + 12 (второй: шумные/латинские) |
| обновлено `description` | **205** (служебные «Автоматически собрано: …» заменены) |
| ПДн в обновлённых `title`/`description` | **0** (1 ложное срабатывание на неизменённом заголовке #58 «Деталирование») |
| `teachers` без кафедры | 579 → **441** (−138 заполнено по `staff-*`) |
| кафедры-заглушки | 313 → «Проектирование цифровых систем», 915 → «Физика», 918 → «История», 920 → «Социология, психология и социальный менеджмент» |
| `teachers.subjects_json` непустые | 568 → **1331** (+763) |
| `teachers.bio_raw` = «Должность: …» | 0 → **1394** |
| `study_programs` | **333** уникальные программы, 1 789 ссылок `EP_*`, 1 749 `Annotations_*`, 333 `Description_*`/`EGr_*` (из 1 960 строк таблицы: остальное — повторы одной программы по филиалам/годам, ссылки объединены) |
| Playwright (живой сайт) | 0 console error (8 warnings React Router), 0 ответов 4xx/5xx (только `net::ERR_ABORTED` от `AbortController`), `overflow = 0`; скриншоты `tmp_screens/09…12` (1440×900 ×3, 390×844 ×1) |
| RAM (`docker stats --no-stream`) | `scraper` 51.45 MiB/512, `backend` 504.7 MiB, `worker` 2.103 GiB, `frontend` 103.9 MiB |


## 2026-12-13 — Фаза 7B: новое дерево МАИ, анонимный кабинет и избранное (фронтенд)


Ветка: `feature/scraper`. Бэкенд **не изменялся**, миграций нет, образы не пересобирались,
`docker compose down`/`up --build` не выполнялись, `.env` и том `hf_cache` не тронуты.
Применение: ничего (Vite dev-сервер подхватил `.tsx` через polling-watch).

### Новые файлы фронтенда

| Файл | Что именно |
|---|---|
| `frontend/src/context/ProfileContext.tsx` | **новый**: один `GET /me/profile` на старте (cookie `anon_token`), профиль (`institute`/`group`/`course`), быстрый lookup `isFavorite`, оптимистичный `toggleFavorite` с откатом при ошибке, `saveGroupProfile`, `saveManualProfile`, `resetProfile`, `openOnboarding`/`closeOnboarding` (флаг `localStorage.mai_onboarding_dismissed`), `profileLabel` для чипа («М8О-202БВ-25 · 2 курс» / «И8 · 2 курс» / «Выбрать группу») |
| `frontend/src/components/ProfileModal.tsx` | **новый**: шторка выбора группы. Вкладка «Найти свою группу» — живой поиск по `/structure/groups?q=…` с debounce 250 мс (подсказка `М8О-202БВ-25` / `211`), выбор сохраняет `group_id` (институт и курс подтягивает бэкенд). Вкладка «Вручную» — селект активных институтов (`is_active_schedule=false` скрыт) + курс 1–6. Закрытие: крестик, Escape, «Пропустить», клик по фону; подпись про анонимность |
| `frontend/src/components/ProfileChip.tsx` | **новый**: чип профиля в шапке (клик → шторка) + ссылка «Кабинет» со счётчиком избранного |
| `frontend/src/components/FavoriteStar.tsx` | **новый**: звезда «в избранное» (`icon`/`chip`), `aria-pressed`, работает внутри кликабельных карточек (`preventDefault`/`stopPropagation`) |
| `frontend/src/components/tree/TreeBreadcrumbs.tsx` | **новый**: крошки `МАИ / И8 / М8О-202БВ-25 / Дифференциальные уравнения`, каждый уровень — кнопка возврата |
| `frontend/src/components/tree/InstitutesLevel.tsx` | **новый**: уровень 1 — быстрый переход по шифру группы, плашка «Моя группа», сетка институтов с живыми счётчиками; И12 (`is_active_schedule=false`) показан неактивной плашкой, И14 «Передовая инженерная школа» — бейдж «школа» |
| `frontend/src/components/tree/GroupsLevel.tsx` | **новый**: уровень 2 — вкладки курсов (только существующие у института), чипы ступени (`Все/БВ/СВ/Б/С/М/А` — из фактических), локальный фильтр по номеру группы, плотная сетка карточек со звездой; курс пользователя открыт по умолчанию |
| `frontend/src/components/tree/SubjectsLevel.tsx` | **новый**: уровень 3 — шапка группы (шифр, институт, курс, ступень), кнопка «Сделать моей группой», ★; карточки предметов с бейджами `ЛК`/`ПЗ`/`ЛР`, фамилиями, `👤 N` и `📄 M` |
| `frontend/src/components/tree/SubjectDetailLevel.tsx` | **новый**: уровень 4 — «Преподаватели вашей группы» (бейджи занятий, кафедра, строгость, отзывы, переход в `/teachers/:id`, ★), спойлер «Ещё N преподавателей этого предмета в институте», «Материалы» (`relevant_materials` → `/m/:id` + ★, empty state с «Загрузить первый материал»), спойлер «Материалы других институтов МАИ (программа может отличаться)» |
| `frontend/src/components/tree/GroupQuickSearch.tsx` | **новый**: автокомплит по шифру группы (debounce 250 мс) с прыжком сразу на уровень 3 |
| `frontend/src/components/tree/LessonTypeBadges.tsx` | **новый**: цветные бейджи `ЛК`/`ПЗ`/`ЛР` + `groupMetaLine` («И8 · 2 курс · БВ») |
| `frontend/src/pages/ProfilePage.tsx` | **новый** (роут `/profile`): «Моя учёба» (карточка профиля, «Изменить»/«Сбросить», предметы семестра с бейджами и переходом в дерево; для института+курса — «Открыть мой институт в дереве») и «Избранное» (вкладки Преподаватели/Предметы/Группы/Материалы, карточки со снятием ★, empty state) |


### Изменённые файлы фронтенда

| Файл | Что именно |
|---|---|
| `frontend/src/api.ts` | типы `/structure/*` и `/me/*` (`StructureInstitute`, `StudyGroup`, `GroupSubjectsResponse`, `GroupSubjectDetail`, `SubjectTeacher`, `MaterialBrief`, `Profile`, `FavoritesPayload`, …) и методы `getStructureInstitutes`, `getStructureGroups`, `getGroupSubjects`, `getGroupSubject`, `getMyProfile`, `saveProfileGroup`, `saveProfileManual`, `resetProfileRemote`, `getFavorites`, `addFavorite`, `removeFavorite` |
| `frontend/src/App.tsx` | `ProfileProvider` вокруг шелла, `<ProfileModal />` на всё приложение, `ProfileChip` в шапке, пункт меню «Кабинет», роут `/profile` |
| `frontend/src/pages/TreePage.tsx` | **переписан** на 4 уровня: состояние шага в URL (`institute_id`, `course`, `group_id`, `subject_id`) → работают «Назад», перезагрузка и шаринг ссылок; данные собираются в странице, рендер — подкомпонентами `components/tree/*` |
| `frontend/src/components/TeacherCard.tsx`, `MaterialCard.tsx` | карточки остались кликабельными (оверлейный `Link`), добавлена звезда ★ (`FavoriteStar`) |
| `frontend/src/pages/TeacherDetailPage.tsx`, `MaterialPage.tsx` | чип «В избранное / В избранном» в шапке карточки |
| `frontend/src/pages/LibraryPage.tsx` | чип «Мой институт (И8)» рядом с фильтрами (из профиля) |
| `frontend/src/pages/AiAssistantPage.tsx` | инфо-бейдж «Контекст: М8О-202БВ-25 · 2 курс» (клик → шторка профиля) |

### Проверки

| Проверка | Результат |
|---|---|
| `frontend`: `tsc --noEmit` | **0 ошибок** |
| `frontend`: `npm run build` (`tsc && vite build`, в контейнере) | `✓ built in 43.76s`; `dist/index.html 1.22 kB`, CSS **36.30 kB**, JS **334.44 kB** (gzip 96.28 kB) |
| `backend/tests/test_structure_profile.py` | ИТОГ: OK (6 проверок без сети) |
| `backend/tests/test_api_smoke.py` | РЕЗУЛЬТАТ: OK |
| Playwright, живой стенд `localhost:5173` | **0 консольных ошибок** (только 2 warnings React Router v7 future flags), сеть: только `net::ERR_ABORTED` от `AbortController` при навигации, **0 ответов 4xx/5xx** |
| Mobile `390×844` (`/tree` уровень 4, `/profile`) | `overflow = 0` (scrollWidth == clientWidth) |
| Скриншоты | `tmp_screens/01…08` (папка в `.gitignore`, файлы не удалялись) |

### Замечания по реализации

1. **`№` в моно-шрифте не рендерится**: в новых kicker/крошках используется «Институт 8» / «И8»
   вместо «Институт №8» (иначе в IBM Plex Mono виден tofu-бокс).
2. **Курс по умолчанию** на уровне 2: из URL → курс пользователя (если институт совпадает) →
   первый курс института. Переключение курса пишется в URL (история браузера сохраняется).
3. **`GET /me/profile` возвращает `favorites`**, поэтому `ProfileContext` не делает второй запрос;
   страница кабинета дополнительно тянет `/me/favorites` для развёрнутых карточек и
   перечитывает их при любом изменении избранного (звёзды на других страницах синхронны).
4. **Счётчик избранного в шапке** — оптимистичный (`favoritesCount`), ошибка сети откатывает
   состояние и показывает toast.
5. Бэкенд-правок не потребовалось: полей `/structure/*` и `/me/*` хватило для всех экранов.


## 2026-12-13 — Фаза 7A: структура МАИ в БД, парсер расписания, профиль и избранное

Ветка: `feature/scraper`. Образы **не пересобирались**, `docker compose down` не выполнялся,
том `hf_cache` не тронут, `.env` не изменялся. Применение: `alembic upgrade head` →
`docker compose restart backend scraper`.

### Миграция `f3a7c1d9e5b2` (revises `d9a4c1b7e2f5`)

| Что | Детали |
|---|---|
| `institutes` | `is_active_schedule boolean NOT NULL DEFAULT true`, `kind varchar(20) NOT NULL DEFAULT 'institute'`; добавлен **Институт №14** «Передовая инженерная школа» (`kind='school'`); **И12 → `is_active_schedule=false`** (в расписании МАИ его нет, данные сохранены) |
| `teachers` | `schedule_guid uuid NULL` + частичный уникальный индекс `uq_teachers_schedule_guid … WHERE schedule_guid IS NOT NULL`; backfill из `official_url` — **1116** записей без дублей |
| `study_groups` | `code UNIQUE`, `institute_id`, `course`, `group_no`, `level`, `raw_suffix`, `form`, `enrollment_year`, `track_key`, `is_active`; индексы `(institute_id, course)`, `(track_key)` |
| `group_subject_teachers` | `group_id/subject_id/teacher_id` + `lesson_types text[]`; уникальность через **функциональный** индекс `(group_id, subject_id, COALESCE(teacher_id, 0))` — идемпотентный upsert мёржит типы занятий; индексы `(group_id, subject_id)`, `(subject_id, teacher_id)` |
| `anon_profiles` | PK `user_token_hash` → `anonymous_users.token_hash` (sha256 cookie `anon_token`), `institute_id`, `group_id`, `course` |
| `anon_favorites` | `(user_token_hash, entity_type, entity_id)` UNIQUE, `entity_type ∈ {group, subject, teacher, material}` |
| `materials` | `track_key varchar(40)` + индекс (задел под привязку к потоку) |

### Парсер структуры расписания (`scraper`)

| Файл | Что именно |
|---|---|
| `scraper/scraper/adapters/mai_schedule_structure.py` | **новый**: разбор шифров (`М8О-101БВ-26` → институт/курс/номер/ступень/форма/год/`track_key`), `МИО`/`МИВ`→И10, `МУО`/`МЛВ`→И1, `Т11О`→И11, аномалия `М6О-409БВ-25` логируется; парсинг HTML через BeautifulSoup (предмет из двух узлов склеивается пробелом, CAPS и «слипшиеся» ФИО нормализуются, заглушки ИОТ отбрасываются); клиент с `verify=False`, вежливой паузой (по умолчанию 0.6–1.0 c) и обработкой **403** (паузы 60/120 c, затем остановка прогона `ScheduleBlocked` — данные уже сохранены); `--skip-synced` для докачки |
| `scraper/scraper/repository.py` | `upsert_study_group`, `upsert_schedule_subject` (по имени/алиасу → существующий предмет), `resolve_schedule_teacher` (guid → строгое ФИО без коллизий → создание), `upsert_group_subject_teacher`, `save_schedule_group` (одна транзакция на группу, executemany), `scheduled_group_codes` |
| `scraper/scraper/models.py` | Core-контракт: `teachers.schedule_guid`, `materials.track_key`, таблицы `study_groups`, `group_subject_teachers` (parity-тест) |
| `scraper/scraper/__main__.py` | CLI `sync-schedule-structure` с `--limit-groups`, `--institutes 8,3,14`, `--delay-min/--delay-max`, `--dry-run`, `--skip-synced` |

Механика источника (разведка 13.12.2026): `groups.php?department=Институт №N&course=all` — список
групп; `index.php?group=<шифр>&week=K` — расписание; **composite-кэш Bitrix** требует «прогрева»
(первый GET по URL отдаёт заготовку без пар); одна неделя середины семестра покрывает 100 %
предметов, поэтому на группу 2 запроса (прогрев + неделя 6), вторая неделя — только фолбэк.

### Backend API (старые `/tree/*` не изменены)

| Файл | Что именно |
|---|---|
| `backend/app/routers/structure.py` | **новый**: `GET /structure/institutes` (счётчики `groups_count/courses/subjects_count/teachers_count/materials_count`, `kind`, `is_active_schedule`), `GET /structure/groups` (`q`, `institute_id`, `course`, `level`, `limit`, экранирование LIKE), `GET /structure/groups/{id}/subjects`, `GET /structure/groups/{id}/subjects/{subject_id}` (`group_teachers`, `institute_teachers` только своего института, `relevant_materials` по приоритету «преподаватель → институт+курс → институт», `other_materials`/`other_materials_count` для спойлера) |
| `backend/app/routers/profile.py` | **новый**: `GET/PUT/DELETE /me/profile` (группа ⇒ институт+курс подтягиваются; иначе `institute_id`+`course`; мусор → 404/422), `GET /me/favorites`, `POST /me/favorites`, `DELETE /me/favorites/{entity_type}/{entity_id}` (белый список сущностей, проверка существования, идемпотентность) |
| `backend/app/schemas_structure.py` | **новый**: схемы институтов/групп/предметов/материалов/профиля/избранного |
| `backend/app/services/student_profile.py` | **новый**: `load_student_profile`, `profile_context_line` (только «Институт №X, N курс»), `profile_cache_suffix`, `material_context` |
| `backend/app/ai_service.py` | `ask_gigachat(..., student_context=None)` + правило 7 в системном промпте (без номера группы) |
| `backend/app/routers/search.py` | мягкий буст релевантности (+0.03 институт, +0.02 курс; порог реранка не меняется), профиль в ключе кэша, `AI_ANSWER_CACHE_VERSION = "v5"` |
| `backend/app/models.py`, `models_knowledge.py`, `main.py` | ORM-модели новых таблиц, `Institute.is_active_schedule/kind`, `Teacher.schedule_guid`, `Material.track_key`; подключены `structure.router` и `profile.router` |

### Тесты

| Проверка | Результат |
|---|---|
| `scraper/tests/test_schedule_structure.py` (новый, 8 проверок) | OK |
| `scraper/tests/test_schema_parity.py` (новые таблицы) | OK |
| `pytest tests -q` (scraper, полностью) | **244 passed** (было 236) |
| `backend/tests/test_structure_profile.py` (новый, 6 проверок без сети) | ИТОГ: OK |
| `backend/tests/test_structure_profile.py --live` (живой смоук) | ИТОГ: OK |
| `test_api_smoke` (ожидания обновлены: 13 институтов + проверка И14) | РЕЗУЛЬТАТ: OK |
| `test_qa_batch2` / `test_privacy` / `test_security_p0` / `test_teacher_card_subjects` / `test_worker_llm` | OK (9) / OK (13) / OK (9) / OK / OK (6) |
| `python -m py_compile` всех изменённых модулей (backend + scraper) | OK |

### Файлы

Созданы: `backend/alembic/versions/f3a7c1d9e5b2_schedule_structure_and_profiles.py`,
`backend/app/routers/structure.py`, `backend/app/routers/profile.py`,
`backend/app/schemas_structure.py`, `backend/app/services/student_profile.py`,
`backend/tests/test_structure_profile.py`,
`scraper/scraper/adapters/mai_schedule_structure.py`,
`scraper/tests/test_schedule_structure.py`.
Изменены: `.gitignore` (`tmp_screens/`), `backend/app/{main,models,models_knowledge,ai_service}.py`,
`backend/app/routers/search.py`, `backend/tests/test_api_smoke.py`,
`scraper/scraper/{__main__,models,repository}.py`.

## 2026-12-12 — Пачка 2: UX, дерево знаний, типы материалов и качество данных

Ветка: `feature/scraper`. Миграций **нет**, образы не пересобирались, том `hf_cache` не тронут,
`.env` не изменялся (в `.env.example` дописаны `MAX_UPLOAD_FILES` и `UPLOAD_RATE_*`).
Применение: `docker compose restart backend` и `docker compose restart scraper` (Vite подхватил
`.tsx` сам). Фоновая переиндексация `sanitize_anonymous_materials` **не была жива** на момент
рестарта (остановилась на волне 6/51, лог `/tmp/reindex.log` от 12:17), поэтому её никто не убивал.

### Закрытые находки аудита

| № | Проблема | Что сделано |
|---|---|---|
| P1-1 | `other` показывался как «Пособие», неизвестный тип протекал сырым ключом | `frontend/src/lib/labels.ts`: `other → «Другое»`, фолбэк любого неизвестного типа → «Другое» |
| P1-2 | «Реферат …» классифицировался как `coursework`, «Лабораторные работы …» оставались в `other` | `infer_type_from_title()` в `backend/app/services/material_types.py` + зеркало `scraper/scraper/ai/material_type_hint.py`; классификатор `scraper` перекрывает тип по названию; разовая чистка БД |
| P1-3 | Материалы терялись: плашка И8 показывала 60 материалов вместо 96, сумма по предметам не сходилась | `GET /tree/institutes` и `/tree/institutes/{id}/subjects` считают институт как `COALESCE(materials.institute_id, departments.institute_id предмета)`; в БД прогнан `backfill_material_links`; на уровне 2 появилась карточка **«Без предмета (N)»** → `/library?institute_id=X&no_subject=true` |
| P1-4 | `teachers_count` считался по `materials.teacher_id` (у всех `NULL` → фейковые нули) | считается по трём источникам (кафедра предмета + `teachers.subjects_json` + привязка материалов) — как в `/tree/subjects/{id}/teachers`; в UI нули не показываются |
| P1-6 | Хардкод `1495 преподавателей` / `286+ досье` | новый `GET /stats` (`backend/app/routers/stats.py`); главная и дерево берут цифры только оттуда |
| P2-5 | `?q=%` возвращал всю базу | `backend/app/services/like_utils.py` (`escape_like`/`contains_pattern`), `escape="\\"` во всех `ilike` в `materials.py`, `search.py`, `tree.py` |
| P2-6 | И11/И12 «проваливались» в пустоту | неактивная плашка «Материалы собираются · скоро» вместо кнопки |
| P2-8 | На `/ai` `<select>` с 1626 `<option>` | автокомплит: debounce 280 мс, `/directory/teachers?q=…`, топ-15, кнопки «сбросить» |
| P2-9 | `POST /materials` без лимитов | ≤5 файлов, `title` ≤200 символов, `upload_rate_limiter` (10/час на cookie, 30/час на IP, 200/сутки) → `429` + `Retry-After` |
| P2-10 | `.doc` со 0 чанков выглядел как проиндексированный | нейтральный бейдж «Только скачивание» + «Файл доступен для скачивания (текст не индексировался)» |
| P3-1 | `/m/999999` → сырое «Not Found» | `ApiError 404` → «Материал не найден», без `console.error` из кода приложения |
| P3-2 | В кикере карточки преподавателя `DEEPSEEK/GIGACHAT` | осталось «AI DOSSIER» + «обновлено {дата}» |
| P3-3 | NULL в `MaterialOut` → 500 | `discipline/institute/teacher/type` (и `description`) стали `str \| None` |
| — | Мусорные #145/#146 (частотный словарь `00047055 проверка * ПРОВЕРКА`) | удалены вместе с 1452 чанками и 2 объектами MinIO |

### Что изменено (файлы)

| Файл | Что именно |
|---|---|
| `backend/app/services/material_types.py` | `infer_type_from_title()`: «реферат» → `report` (проверяется раньше «курсов»), «лабораторн/ЛР N» → `lab` кроме журналов/требований/методичек, шаблон «Учебный материал» игнорируется |
| `backend/app/services/like_utils.py` | **новый**: `LIKE_ESCAPE`, `escape_like()`, `contains_pattern()`, `starts_with_pattern()` |
| `backend/app/routers/stats.py` | **новый**: `GET /stats` → `{materials, teachers, teachers_with_profile, institutes, articles}` одним SQL |
| `backend/app/schemas.py` | `MaterialOut` nullable-поля; новый `StatsOut` |
| `backend/app/main.py` | подключён `stats.router` |
| `backend/app/routers/tree.py` | общий CTE `eff` (`COALESCE`), `subj_teach` для `teachers_count`, экранирование `q`, докстринги |
| `backend/app/routers/materials.py` | фильтр `no_subject`, экранирование `q`, `title` ≤200, ≤`max_upload_files` файлов, `upload_rate_limiter`, `client_ip` |
| `backend/app/routers/search.py` | экранирование `discipline/teacher/institute`, `_client_ip` делегирует в `rate_limit.client_ip` |
| `backend/app/services/rate_limit.py` | `namespace` в ключах Redis (`rl:ai:*`, `rl:upload:*`), `upload_rate_limiter`, `client_ip()` |
| `backend/app/config.py` | `upload_rate_per_token_hour=10`, `upload_rate_per_ip_hour=30`, `upload_rate_per_day=200`, `max_upload_files=5` |
| `backend/app/seeds/fix_material_types.py` | **новый** CLI (dry-run по умолчанию, `--apply`, `--ids`), идемпотентно правит `materials.type` по названию |
| `backend/app/seeds/purge_garbage_materials.py` | **новый** CLI (`--ids … --apply`): удаляет материал, каскад `document_chunks`/`material_files`/`votes` и объекты MinIO |
| `backend/tests/test_qa_batch2.py` | **новый**: 9 проверок (экранирование + `ESCAPE` в SQL, `MaterialOut` с `None`, `StatsOut`/`/stats`, «Другое» в `labels.ts`, правила `infer_type_from_title`, лимиты `POST /materials`, `COALESCE` в дереве, `no_subject`) |
| `backend/tests/test_api_smoke.py` | `Smoke.expect(headers=…)`; `/scraper/*` проверяются с `X-Admin-Token` (и fail-closed без него); `/stats` добавлен в openapi + `check_stats()` |
| `scraper/scraper/ai/material_type_hint.py` | **новый**: зеркало правил backend (scraper не импортирует `backend`) |
| `scraper/scraper/ai/classifier.py` | тип по названию перекрывает ответ LLM + лог «тип по названию перекрыл модель» |
| `scraper/tests/test_material_title_type.py` | **новый**: 5 тестов на правила |
| `frontend/src/lib/labels.ts` | `other → «Другое»`, фолбэк «Другое» |
| `frontend/src/api.ts` | `Stats`/`getStats()`, `MaterialsQuery.no_subject`, nullable-поля `Material` |
| `frontend/src/pages/HomePage.tsx` | только `GET /stats`; 4 живых счётчика (институты, преподаватели, ИИ-досье, материалы); убран «286+ досье» |
| `frontend/src/pages/TreePage.tsx` | живые счётчики, карточка «Без предмета (N)», неактивные И11/И12, нули `teachers_count` скрыты |
| `frontend/src/pages/LibraryPage.tsx` | фильтр `no_subject` + чипс сброса; выбор предмета сбрасывает `no_subject` |
| `frontend/src/pages/AiAssistantPage.tsx` | автокомплит преподавателя вместо `<select>` с 1626 опциями |
| `frontend/src/pages/MaterialPage.tsx` | 404 → «Материал не найден»; бейдж/подсказка «Только скачивание» |
| `frontend/src/pages/TeacherDetailPage.tsx` | кикер «AI DOSSIER» |
| `frontend/src/pages/UploadPage.tsx` | `title` ≤200, ≤5 файлов (`Файлов: n / 5`) |
| `.env.example` | `MAX_UPLOAD_FILES`, `UPLOAD_RATE_PER_TOKEN_HOUR`, `UPLOAD_RATE_PER_IP_HOUR`, `UPLOAD_RATE_PER_DAY` |

### Проверки

| Проверка | Результат |
|---|---|
| `python -m tests.test_qa_batch2` | **ИТОГ: OK (9 проверок)** |
| `python -m tests.test_api_smoke` | **РЕЗУЛЬТАТ: OK** |
| `python -m tests.test_privacy` / `test_security_p0` / `test_worker_llm` | **OK (13)** / **OK (9)** / **OK (6)** |
| `pytest tests -q` (scraper) | **236 passed** (было 231; +5 `test_material_title_type`) |
| `docker compose exec frontend npm run build` | `tsc` без ошибок → `2250 modules transformed`, `✓ built in 2m 44s` |
| `backfill_material_links` | `institute_by_subject: 51`, `subject: 9`, `teacher: 1`; без `institute_id` осталось 56 |
| `fix_material_types --apply` | 3 строки: `#8 other→lab`, `#178 coursework→report`, `#179 coursework→report` |
| `purge_garbage_materials --ids 145,146 --apply` | удалено 2 материала, 1452 чанка, 2 объекта MinIO; `materials` 207→205, `document_chunks` 13259→11807 |

## 2026-12-12 — Пачка 1: закрытие P0 аудита (ПДн в RAG, открытые `/scraper/*`, бюджет DeepSeek)

Ветка: `feature/scraper`. Миграций **нет**, образы не пересобирались, `hf_cache` не тронут.
`.env`: добавлен (ранее закомментированный) `ADMIN_API_TOKEN` — значение в отчёты не выводится.
Применение: `docker compose up -d --no-build backend` (подхватить `.env`),
`docker compose restart worker scraper`, затем `python -m app.seeds.sanitize_anonymous_materials --apply --index`.

### Причины (по сквозному аудиту 11.12.2026)
1. `_STUDENT_LINE_RE` требовал `:`/`-` после метки и анкорился на `^` → строка
   `2 * Студент гр. М8О-307Б Клименко В. М.` и `Выполнила студентка группы М8О-307Б Довженко`
   не чистились; `_GROUP_FULL_RE` требовал год в конце → `М8О-307Б` проходил.
   В backend-версии вообще не было правил `_PERSON_*`.
2. `materials.teacher` заполнялся подписью автора-студента без сверки со справочником
   (`Никулин С.П.`, `Чернышов Л.Н.`, `Оценка:`).
3. `sanitize_title`/`sanitize_filename` не убирали одиночную фамилию (`ЛР4 6 Довженко`).
4. `GET /scraper/moderation` был **без авторизации** и отдавал `url`/`file_url` на
   raw.githubusercontent.com персональных репозиториев; `require_admin` при пустом
   `ADMIN_API_TOKEN` ничего не проверял (fail-open).
5. `/search/ai` без rate limit и без `max_length` → неограниченная трата платного DeepSeek.
6. `ai_assistant_instructions` (внутренняя инструкция промпта) отдавалась публичным API.

### Что изменено
| Файл | Что именно |
|---|---|
| `backend/app/services/privacy.py` | новые `_GROUP_ANY_RE` (год необязателен, `М/Т`-префиксы), `_LINE_PREFIX` (нумерация/комментарии `2 * `, `//`, `#`), `_STUDENT_LABEL_RE` (разделитель необязателен), `_PERSON_FULL_RE`/`_PERSON_INITIALS_RE`/`_SURNAME_AFTER_LABEL_RE`; `sanitize_text(..., strict=)`; `residual_pii()`; «бюджет преподавателя» (ФИО на следующей строке после `Проверил:`); `sanitize_title`/`sanitize_filename` + `neutral_anonymous_filename()` |
| `scraper/scraper/privacy.py` | те же правила (синхронно с backend): группы без года, метки без двоеточия, префиксы комментариев, `residual_pii`, `contains_pii`, одиночные фамилии в title/filename, канонизация «ЛР4 6» → «Лабораторная работа 4» |
| `backend/app/worker.py` | после `sanitize_text()` проверяется `residual_pii()`; при остатке — строгий проход, затем `WARNING privacy_residual` и **чанки не пишутся** (`PRIVACY_RESIDUAL_NOTE`) |
| `backend/app/ai_service.py` | правило 6 промпта усилено: запрет шифров групп (`М8О-307Б`), пола/курса, поимённых подписей; обезличенные формулировки |
| `backend/app/services/teacher_verify.py` | **новый**: `parse_author`/`same_person`/`verify_author` — сверка «фамилия + имя + отчество» (полные слова, инициалы — по первой букве) |
| `backend/app/routers/ingest.py` | для `is_anonymous_source=1`: автор пишется только при точном совпадении в `teachers`, иначе `teacher=''`, `teacher_id=None`; `title`/`filename` санитизируются |
| `backend/app/routers/materials.py` | `Content-Disposition` для анонимных материалов — `material_<id>.<ext>` (ни ФИО, ни шифра в заголовке) |
| `backend/app/deps.py` | `require_admin` — **fail-closed**: пустой `ADMIN_API_TOKEN` → 403 |
| `backend/app/routers/scraper_admin.py` | `require_admin` на `GET /scraper/sources`, `/runs`, `/moderation`, `/health` |
| `backend/app/schemas_knowledge.py` | `ai_assistant_instructions` убран из `TeacherDetailOut`/`TeacherCardOut` (осталось только в `TeacherUpdateIn`) |
| `backend/app/routers/teachers.py`, `routers/tree.py` | убрана передача внутреннего поля в публичные схемы |
| `backend/app/services/rate_limit.py` | **новый**: Redis-лимитер `/search/ai` (10/час на cookie, 60/час на IP, 300/сутки) + in-memory fallback |
| `backend/app/routers/search.py` | `q: min_length=2, max_length=500`; проверка лимита **до** кэша/эмбеддингов/LLM; `429` + `Retry-After`; ключ кэша `ai_answer:v4` |
| `backend/app/config.py` | `ai_rate_per_token_hour=10`, `ai_rate_per_ip_hour=60`, `ai_rate_per_day=300` |
| `.env.example` | документированы `ADMIN_API_TOKEN` (fail-closed) и `AI_RATE_*` |
| `backend/app/seeds/sanitize_anonymous_materials.py` | **новый** идемпотентный CLI: сверка авторов, очистка `title`/`filename`, переименование объектов MinIO (`CopySource`), обезличивание `content_text`, переиндексация волнами по 3 через Celery **без** DeepSeek |
| `backend/tests/test_privacy.py` | +6 проверок (ловушки аудита, текст лекции не гасится, строки преподавателя сохраняются, title/filename без фамилии, `residual_pii`, нейтральное имя файла) |
| `backend/tests/test_security_p0.py` | **новый**: fail-closed `require_admin`, скрытие `ai_assistant_instructions`, лимитер (token/IP/день, Redis недоступен), границы `q` и порядок лимита, сверка ФИО по отчеству, проверка `worker.privacy_residual` |
| `scraper/tests/test_privacy.py` | +6 pytest-тестов на те же ловушки |

### Проверки
| Проверка | Результат |
|---|---|
| `pytest tests -q` (scraper) | **231 passed** (было 225) |
| `python -m tests.test_privacy` (backend) | **ИТОГ: OK (13 проверок)** |
| `python -m tests.test_security_p0` (backend) | **ИТОГ: OK (9 проверок)** |
| `GET /scraper/moderation` без токена / с неверным / с верным | **403 / 403 / 200** |
| `GET /scraper/sources` без токена | **403** |
| `GET /teachers/41` и `/tree/teachers/41/card` | поля `ai_assistant_instructions` **нет** |
| `/search/ai?q=<600 симв.>` / `?q=a` | **422 / 422** (`max_length`/`min_length`) |
| `/search/ai` при заполненном суточном счётчике | **429** + `Retry-After` (LLM не вызывался) |
| `sanitize_anonymous_materials --apply` | материалов 112 + 22 + 6 (=все, кто требовал правок), объектов MinIO переименовано 15 |
| `SELECT ... document_chunks ~* 'клименко|довженко|М[0-9]{1,2}О-[0-9]{3}'` | **0** (было 104 + 28) |


## 2026-12-12 — Хотфикс worker: `NameError: _log_provider_once` + платный DeepSeek в фоне

Ветка: `feature/scraper`. Миграций нет, `.env` не изменялся (в `.env.example` добавлен
`WORKER_LLM_PROVIDER=gigachat`), образы не пересобирались, `hf_cache` не тронут.
Применение: `docker compose restart backend worker` (scraper/scraper-код не менялся).

### Причины (по логам `worker`)
1. `llm_client.deepseek_chat_sync()` вызывал **несуществующую** `_log_provider_once()` уже
   ПОСЛЕ успешного `200 OK` → `NameError`, метаданные терялись на каждом файле.
2. Фоновое извлечение метаданных шло по общей цепочке `LLM_PROVIDER=deepseek` → платный
   DeepSeek дёргался на материалах, которые `scraper` уже классифицировал бесплатным GigaChat.

### Что исправлено
| Файл | Что именно |
|---|---|
| `backend/app/llm_client.py` | удалён вызов несуществующей `_log_provider_once()`; `chat_sync(..., providers=[...])` — явный override цепочки провайдеров |
| `backend/app/services/metadata_policy.py` | **новый**: `should_skip_metadata_llm(tags)` (материалы `scraper` и `anonymous-source` LLM не требуют) + `metadata_provider()` (по умолчанию и при любой опечатке — `gigachat`, DeepSeek в фоне невозможен) |
| `backend/app/worker.py` | `_index_text(..., skip_metadata_llm=)`: для материалов scraper/anonymous LLM **не вызывается вообще**; для остальных — `extract_metadata_sync(provider=WORKER_LLM_PROVIDER)` |
| `backend/app/ai_service.py` | `extract_metadata_sync(text, *, provider=None)` → `chat_sync(providers=[provider])`; `print` ошибок заменён на `logger.warning` |
| `backend/app/config.py` | `worker_llm_provider: str = "gigachat"` (`WORKER_LLM_PROVIDER`) |
| `backend/tests/test_worker_llm.py` | **новый**: 6 проверок — нет `NameError` в `deepseek_chat_sync`, `chat_sync` не зовёт DeepSeek при `providers=["gigachat"]`, пропуск LLM для `scraper`/`anonymous-source`, `metadata_provider()` никогда не отдаёт DeepSeek, `extract_metadata_sync` передаёт провайдера, `worker._index_text` с флагом пропуска не вызывает LLM |
| `.env.example` | комментарий + `WORKER_LLM_PROVIDER=gigachat` |

### Проверки
| Проверка | Результат |
|---|---|
| `python -m tests.test_worker_llm` | **ИТОГ: OK (6 проверок)** |
| `python -m tests.test_privacy` | **ИТОГ: OK (7 проверок)** |
| `python -m tests.test_api_smoke` | **РЕЗУЛЬТАТ: OK** |
| Переобработка scraper-материала #30 (`POST /materials/30/reprocess`) | лог: «студенческий архив — текст обезличен», «**метаданные заданы scraper — LLM не вызывается**», задача `succeeded` за 7.3 с |
| Последнее упоминание `api.deepseek.com` / `_log_provider_once` в логах worker | **10:49:17** — до рестарта (10:53:26); после рестарта новых нет |


## 2026-12-12 — Фаза 6.1: расширение каталога источников и максимизация GitHub-сбора

Ветка: `feature/scraper`. Миграций **нет**, образы не пересобирались, `hf_cache` не тронут,
`.env` не изменялся. Применение: `restart scraper` (backend/worker в этой итерации не менялись,
но прогонялись их тесты).

### 1. Живая разведка площадок (без VPN, из контейнера, UA проекта, `verify=False`)

| Площадка | Факт | Решение |
|---|---|---|
| `institutes.mai.ru/*/_book/` (И1, И2, И4, И6, И7, И9) | HTTP 200, но **0 ссылок на файлы** — это списки литературы | добавлены как **статьи** (`knowledge_articles`) |
| `institutes.mai.ru/*/program/` (все 12) | HTTP 200, ведёт на `priem.mai.ru` / `mai.ru/common/program/` | не подключаем (не учебные файлы) |
| `mai904.ru/literature.php` | HTTP 200, **53 прямые ссылки на файлы** | уже подключён |
| `mai904.ru/tasks/` | HTTP **403** | не подключаем |
| `strela.mai.ru/` | HTTP 200, файлов на главной нет; `/files/` → **403** | оставлен как есть (обход depth 1) |
| `studfile.net/mai/` | HTTP 200, 223 страницы `/preview/<id>/`, кнопка скачивания рендерится **JS** | **не подключаем** (JS/регистрация, Playwright запрещён по RAM) |
| `studizba.com/files/mai/` | HTTP 200, в HTML **нет карточек файлов** (JS-листинг) | **не подключаем** |
| `mai-library.ru/` | HTTP 200 — лендинг мобильного приложения (favicon/css), файлов нет | **не подключаем** |
| `faq8.ru/` | HTTP 200 — форум (`login.php`, `register.php`, `search.php`) | **не подключаем** |

### 2. `github_mai`: больше репозиториев, кэш деревьев, привязка института
| Файл | Что именно |
|---|---|
| `scraper/scraper/adapters/github_mai.py` | seed-репозиториев **5 → 18** (`denfad/LabsMAI`, `Esillicher/MAI-projects`, `DVDemon/mai_oop`, `DVDemon/mai_oop_examples_public`, `calculation-methods/M8O-408B-20/409B-20`, `Diwan1337/MAI-M8O-110BV`, `C4be/MAI-M8O-109CB-BD-2024-2025`, `andreysk0304/sem2_mai_python_labs`, `andreysk0304/ipr_labs_mai_2026`, `MilenaFugutova/Python-MAI`, `zggff/MAI_OS`, `Lidne/BigDataConspects`); запросов автопоиска **9 → 16** (`М1О`…`М7О`, «МАИ методичка/билеты/лекции», `mai oop`, `MAI M8O`); `max_search_repos` 10 → **15** |
| `github_mai.py` | `looks_like_mai()` — отсев ложных срабатываний GitHub-поиска (`MainLoop.js`, `Start-MailGen.ps1`, `maimai-*`, `mail`/`main`), экономит квоту без токена |
| `github_mai.py` | **кэш деревьев** `/tmp/github_mai_cache.json` (`SCRAPER_GH_CACHE`, TTL `SCRAPER_GH_CACHE_TTL_HOURS=72`): повторный прогон не тратит запросы API; запись атомарная (`tmp` + `os.replace`); пустые/мелкие репы тоже кэшируются |
| `scraper/scraper/privacy.py` | **новое** `institute_from_department(text)` — институт по коду кафедры с титульника («Кафедра 402» → 4, «каф. 1101» → 11); используется в `github_mai`, когда шифра группы нет |
| `scraper/seed/sources.yaml` | новый источник «МАИ — библиографии кафедр И1/И2/И4/И6/И7/И9 (текст)» (13 seed-URL, `save_articles: true`, `max_files_per_page: 0`); в `github_mai` обновлены seed-репы/запросы/`max_search_repos` |
| `scraper/scraper/harvest.py`, `__main__.py` | бюджет ингеста на источник **25 → 80** (при `wait_for_worker_slot(max_processing=3)`) |
| `scraper/tests/test_github_mai.py`, `tests/test_privacy.py` | +4 теста: `looks_like_mai` (в т.ч. ложные срабатывания), кэш (round-trip и просроченные записи), `institute_from_department` |


## 2026-12-11 — Фаза 6: массовый сбор материалов МАИ + строгая анонимизация студентов

Ветка: `feature/scraper`. Миграций **нет** (признак студенческого источника — тег
`anonymous-source` в `materials.tags`). `docker compose restart backend`, `restart worker`,
`restart scraper`; образы не пересобирались, том `hf_cache` не трогался, `.env` не изменялся
(в `.env.example` добавлены `SCRAPER_MAX_PROCESSING_MATERIALS=3` и комментарий к `GITHUB_TOKEN`).

### 1. Слой конфиденциальности (обязателен ДО сбора)
| Файл | Что именно |
|---|---|
| `scraper/scraper/privacy.py` | **новый**: `sanitize_text` (строки `Выполнил/Студент/Автор работы/Группа/Студенческий билет` → `[скрыто]`, при этом `Проверил/Преподаватель/Руководитель` сохраняются; email, телефоны, `@ник`, `t.me`, `vk.com`, `github.com/<user>`, `gitlab`, `habr.com/users`, шифры групп, `owner_login`, `repo_name`), `sanitize_title`, `sanitize_filename` (`ЛР2_Сидоров_АВ_М3О-205Б-24.pdf` → `Лабораторная_работа_2.pdf`), `extract_institute_number` (`М3О` → 3), `has_useful_text` (порог **300** симв.), `pdf_text`/`sanitize_pdf_bytes` (pypdf: обнуление `Author/Creator/Producer/Title`), `docx_text`/`sanitize_docx_bytes` (stdlib: пересборка `docProps/core.xml`), `neutral_description()` = «Открытый студенческий архив МАИ», `is_anonymous_source()` |
| `backend/app/services/privacy.py` | **новый**: тот же санитайзер для `worker` + `ANONYMOUS_TAG = "anonymous-source"`, `public_tags()` (служебный тег не попадает в API), `is_anonymous_material()`, `contains_pii()` |
| `backend/app/worker.py` | `_material_tags()` + `anonymous` в `_index_text`: текст студенческого материала очищается **до** нарезки и записи `document_chunks`; `ai_teacher` для анонимных = `""` (модель не должна привязать студента) |
| `backend/app/ai_service.py` | правило 6 системного промпта: не раскрывать ФИО/контакты/Telegram/VK/GitHub/группы студентов, по ФИО — только преподаватели и авторы официальных пособий; в промпте извлечения метаданных `teacher` запрещено брать со студента-автора |
| `backend/app/routers/ingest.py` | новое поле формы `is_anonymous_source`; при `1` → тег `anonymous-source` + описание без URL (`Открытый студенческий архив МАИ`) |
| `backend/app/routers/materials.py`, `routers/search.py` | `tags` в ответах API фильтруются через `public_tags()` |
| `scraper/tests/test_privacy.py` | **новый**: 11 тестов (строки авторства/преподавателя, контакты, `owner_login`, имена файлов, PDF-метаданные, DOCX) |
| `backend/tests/test_privacy.py` | **новый**: 7 проверок (`python -m tests.test_privacy`), без torch |

### 2. `robots`, «анти-мусор» и новые источники
| Файл | Что именно |
|---|---|
| `scraper/scraper/crawler.py` | `config_json.respect_robots` (деф. `true`): при `false` robots не читается, задержка поднимается до **≥ 2.0 с** (`POLITE_DELAY_MIN/MAX`); `is_admin_document()` — пропуск приказов/положений/бланков/анкет/расписаний звонков на `mai.ru`/`files.mai.ru` (`skip_admin_documents`); `default_institute` источника → `institute_id` материала; анонимизация названия/имени файла/описания при `anonymize_student_content` |
| `scraper/seed/sources.yaml` | источник **59 включён** (`307-library`, `respect_robots: false`); **+9 источников**: И1 `avia` (101/102/106_book), И2 `engines` (201…208_book), И4 `radioelectronics` (408_book), И6 `space` (610_book), И7 `robotics` (files-703), И9 `engineering` (902/921_book + files/), `mai904.ru/literature.php` (И9), `strela.mai.ru`, `github_mai` (`anonymize_student_content: true`) |

### 3. Адаптер `github_mai`
| Файл | Что именно |
|---|---|
| `scraper/scraper/adapters/github_mai.py` | **новый**: GitHub REST (`/repos`, `/git/trees?recursive=1`, `/search/repositories`), скачивание через `raw.githubusercontent.com` (лимит API не тратится), `GITHUB_TOKEN` из env, пауза при `X-RateLimit-Remaining < 5`; фильтры мусора (`node_modules`, `.github`, тесты, логи, LICENSE/README, 1.5 КБ…20 МБ); 5 seed-реп + автопоиск по `МАИ лабораторные/М8О/М3О/…`; PDF/DOCX → очищенный `.md`; скан без текста → `skipped_empty_or_scan_pdf`; публичный заголовок от GigaChat, описание — нейтральное, `source_url = ""`, `is_anonymous_source=True` |
| `scraper/scraper/adapters/__init__.py` | регистрация `github_mai` в `ADAPTER_REGISTRY` |
| `scraper/scraper/crawler.py` | `run_source()` делегирует `github_mai` в `run_github_source` (HTML-обход не запускается) |
| `scraper/tests/test_github_mai.py` | **новый**: 10 тестов (нормализация реп, фильтры путей/размеров, `teacher_from_text`, сбор реп без форков, полный проход файла: ник/ссылка/ФИО/группа отсутствуют в заголовке, имени файла и содержимом, преподаватель сохранён, `institute_id`/`subject_id` заполнены; скан пропускается) |

### 4. Привязка к дереву, бюджет `worker` и CLI `harvest-materials`
| Файл | Что именно |
|---|---|
| `scraper/scraper/pipeline/materials.py` | `wait_for_worker_slot()` (пауза 7 с, пока `materials.status='processing'` ≥ `SCRAPER_MAX_PROCESSING_MATERIALS`), `ingest_file(..., is_anonymous_source=)` |
| `scraper/scraper/repository.py` | `count_processing_materials()` |
| `scraper/scraper/settings.py` | `max_processing_materials` (`SCRAPER_MAX_PROCESSING_MATERIALS`, деф. 3) |
| `scraper/scraper/harvest.py` | **новый**: `harvest-materials` — кафедры МАИ → `mai904`/`strela` → `github_mai`, бюджет **25** файлов на источник, `try/except` на источник, контроль очереди `worker`, лог `/tmp/harvest_materials.log`, общий lock `/tmp/overnight.lock` |
| `scraper/scraper/__main__.py` | команда `harvest-materials` (`--max-pages`, `--ingest-budget`, `--skip-github`) |
| `scraper/scraper/overnight.py` | защита от «карусели»: повторный батч тех же `teacher_id` в `--only-missing-subjects` → выход с логом (ночь 11.12.2026 крутила 400 батчей) |
| `.env.example` | `SCRAPER_MAX_PROCESSING_MATERIALS=3`, комментарий к `GITHUB_TOKEN` |


## 2026-12-11 — Фаза 5: предметы в досье, все 12 институтов МАИ, ночной автономный сбор на бесплатном GigaChat

Ветка: `feature/scraper`. Миграций **нет** (`teachers.subjects_json` существует с `3e56f369acad`).
`docker compose restart backend` + `docker compose up -d scraper` (без `--build`); том `hf_cache`
и контейнер `worker` не пересоздавались, `.env` не изменялся (добавлена только строка в `.env.example`).

### 1. Досье: дисциплины преподавателя и карточка
| Файл | Что именно |
|---|---|
| `scraper/scraper/ai/prompts.py` | `PROFILER_SCHEMA` + поле `subjects`; правило 5 в `PROFILER_SYSTEM` (дисциплины только из биографии/отзывов; канонические названия — дословно, реальные вне справочника — сохранять); `build_profiler_user(..., subjects=...)` печатает «СПИСОК ДОПУСТИМЫХ ПРЕДМЕТОВ»; `STUB_PROFILE["subjects"] = []` |
| `scraper/scraper/ai/schemas.py` | `normalize_subjects()` (trim, 2..80 симв., dedupe, ≤6, стоп-слова «разное/другое/предмет»), `canonicalize_subjects(names, canonical)` (difflib `cutoff=0.8` → каноническое название, остальное сохраняется как есть), `TeacherProfileLLM.subjects` + `_repair_keys` |
| `scraper/scraper/ai/profiler.py` | `build_profile(..., subjects=...)` → возвращает `subjects` (каноникализированные); прозвища по-прежнему мёржатся с `aliases` |
| `scraper/scraper/repository.py` | `save_profile()` мёржит `subjects_json` (`jsonb_agg(DISTINCT)` + cap, как у `aliases`); `teachers_needing_profile(min_reviews, limit, force=False, only_missing_subjects=False)`; `ensure_department(code)` (создаёт кафедру `1101 → институт №11`); `global_counters()`, `coverage_by_institute()`, `count_teachers_needing_profile()` |
| `scraper/scraper/scheduler.py` | `canonical_subject_names()` в промпт; `profile_pending(force=…, only_missing_subjects=…, min_reviews=…)`; тик пропускается при активном ночном прогоне (`overnight_pid` в `/health`); `limit=settings.max_runs_per_tick` |
| `scraper/scraper/__main__.py` | `reprofile --force` и `--only-missing-subjects`; новый `overnight`; `selftest` подчищает демо-материал (БД + MinIO) |
| `backend/app/routers/tree.py` | `GET /tree/teachers/{id}/card` → `subjects` = `teacher.subjects_json` + предметы кафедры + `materials.discipline` (dedupe, ≤8) |
| `scraper/scraper/storage.py` | **новый**: подписанный DELETE в MinIO на stdlib (AWS SigV4), без зависимости `minio` |
| `backend/tests/test_teacher_card_subjects.py` | **новый**: временный преподаватель с `subjects_json = [«Физика», «Конструкция РДТТ»]` → карточка отдаёт оба, каскад `/tree/subjects/{id}/teachers` находит его, запись удаляется в `finally` |
| `scraper/tests/test_profiler_subjects.py` | **новый**: 11 тестов (нормализация, каноникализация, сохранение реальных дисциплин, stub, промпт, `build_profile`) |
| `backend/tests/test_api_smoke.py` | ожидания `items == total` заменены на `min(total, limit)` — преподавателей стало > 500 (эндпоинт отдаёт не больше `limit`) |

### 2. Все 12 институтов, отзывы и материалы
| Файл | Что именно |
|---|---|
| `scraper/seed/sources.yaml` | **+10 источников** институтов: №1 `avia` (staff-101/102/104/105/106), №2 `engines` (201..208), №4 `radioelectronics` (402..410), №6 `space` (601..614), №7 `robotics` (staff-701..707b), №9 `engineering` (902..914), №10 `foreign` (staff-i11..i15), №8 `computing` (staff-8), №11 `materials` (staff-11), №12 `production` (staff2/4/6/7/8/9). Вёрстка проверена живыми запросами: `<article>` + `data-table` + `ppc.php`. Потолки сняты: mai-sten 25→**400**, алфавитный список 25→**400**, studzona 10→**200**, И3 12→**30**, публикации 20→**60** (`max_files_per_page` 8→12) |
| `scraper/scraper/teachers/resolver.py` | `ensure_department()` для кафедр, которых нет в справочнике (И11/И12); маппинг `I11 → И-11` (латиница из URL `staff-i11`) |
| `scraper/scraper/teachers/normalize.py`, `adapters/mai_official.py` | `DEPARTMENT_RE` понимает 4-значные коды кафедр (1101/1201) |
| `scraper/scraper/settings.py` | `max_runs_per_tick` (`SCRAPER_MAX_RUNS_PER_TICK`, деф. 2) |
| `scraper/scraper/locks.py` | **новый**: lock-файл `/tmp/overnight.lock` с PID (`acquire`/`release`/`overnight_pid`) |
| `scraper/scraper/overnight.py` | **новый**: ночной оркестратор — 4 фазы (институты → отзывы → материалы с бюджетом ингеста 15 → досье батчами по 25), `try/except` на каждый источник/батч, ожидание `cooldown+10 c` при 429, итоговая сводка по 12 институтам |
| `.env.example` | `SCRAPER_MAX_RUNS_PER_TICK=2` (значения из `.env` не менялись) |

### 3. Факты живых проверок
| Проверка | Результат |
|---|---|
| `/health` scraper | `llm.primary.provider = gigachat`, `fallback = null` (DeepSeek не используется), `overnight_pid` |
| `pytest tests -q` (scraper) | **200 passed in 14.17s** (было 189) |
| `python -m tests.test_teacher_card_subjects` | **OK** (`card.subjects = ['Физика', 'Конструкция РДТТ']`, каскад нашёл id=532) |
| `python -m tests.test_api_smoke` | **OK** |
| Предметы преподавателей (живой GigaChat) | Абашев `#219` → `["ДиП", "Конструкция РДТТ", "Основы САПР"]`; Афонин `#26` → `["Микропроцессорная техника в приборах и системах", "Электротехника"]`, алиас «светлый джедай» сохранён |
| `demo-material #18` | удалён из `materials` (каскад файлов/чанков), объект `6cc6d488…/demo-material.txt` удалён из bucket `materials`, элемент очереди #24 → `rejected` |
| Прирост преподавателей (пока шла проверка) | 288 → **869** (И1 127, И2 143, И4 126, И10 122, И3 237 — по данным на 22:40) |


## 2026-12-10 — Фаза 4.2.1: багфикс по живым скринам (500 на `/materials/{id}`, каскадные справочники, умный поиск, промпт ИИ)

Ветка: `feature/scraper`. Миграций нет. `docker compose restart backend frontend`
(образы не пересобирались, `.env`/`hf_cache`/`worker`/`scraper` не тронуты).

### 1. Backend
| Файл | Что именно |
|---|---|
| `backend/app/routers/materials.py` | **500 на `GET /materials/{id}` устранён**: ответ собирался ПОСЛЕ `UPDATE materials SET views=views+1`, а ORM-UPDATE помечает `updated_at` устаревшим (`onupdate=func.now()`), и ленивая догрузка атрибута в `AsyncSession` падала с `sqlalchemy.exc.MissingGreenlet` (в трейсбеке — `_to_out` → `pool.connect` → `_do_ping_w_event`). Теперь `payload = _to_out(m)` строится до инкремента, а `payload.views += 1` — после; в `download_file` `mime_type` читается до `commit()`. **Умный поиск `q`**: ILIKE по title/description/discipline/teacher + ILIKE по каждому слову отдельно + русский FTS (`search_tsv` и `to_tsvector(title+description+discipline+teacher)`) по OR-запросу с расширением студенческих сокращений `QUERY_SYNONYMS` (`методичк→методическ`, `лаб→лабораторн`, `курсач→курсов`, `домашк→домашн`, `лекц→лекци`, `шпор→билет`). `plainto_tsquery` не подошёл: он склеивает термы через AND |
| `backend/app/routers/directory.py` | `GET /directory/subjects`: новый `institute_id` (кафедры института ИЛИ его материалы, 404 на неизвестный институт). Новый `GET /directory/teachers` (`institute_id`, `subject_id`, `q`, `limit`) → `{items:[{id, full_name, department_code, institute_id, institute_number}], total}` — все преподаватели А–Я без обрезки на 200 записях |
| `backend/app/routers/teachers.py` | новый `subject_id` (кафедра предмета / материалы / `subjects_json`), `page_size` до **500** |
| `backend/app/services/teacher_search.py` | **новый**: `subject_teacher_condition(subject)` — единое условие «преподаватель относится к предмету» для `/teachers` и `/directory/teachers` |
| `backend/app/routers/tree.py` | `GET /tree/teachers/{id}/card` → `subjects: list[str]` (предметы кафедры + дисциплины материалов преподавателя) |
| `backend/app/ai_service.py` | системный промпт: оговорка «В загруженных материалах нет ответа на этот вопрос…» используется **только если досье НЕ передано**; при наличии досье модель отвечает сразу по нему |
| `backend/app/routers/search.py` | ключ кэша `/search/ai` → `ai_answer:v3:` (старые ответы с прежним промптом не отдаются) |
| `backend/app/schemas_knowledge.py` | `TeacherDirectoryOut`, `TeacherDirectoryPageOut`, `TeacherCardOut.subjects` |
| `backend/tests/test_api_smoke.py` | регресс: `GET /materials/{id}` по материалам в статусах `ready` и `failed` (было 500); `/materials?q=методичка` и `?q=лаба` → `total >= 1`; `/directory/subjects?institute_id` (+404); `/directory/teachers` — `total > 200`, `items == total`, алфавитный минимум/максимум (сравнение с учётом коллации ru_RU: space-ignorable, ё≈е); `/teachers?institute_id=3&page_size=500` |

### 2. Frontend
| Файл | Что именно |
|---|---|
| `frontend/vite.config.ts` | `server.watch: { usePolling: true, interval: 500 }` — на Windows + Docker bind-mount HMR больше не теряет правки `.tsx`/конфигов |
| `frontend/src/App.tsx`, `frontend/src/index.css` | шапка без системного скроллбара: класс `.no-scrollbar` (`scrollbar-width:none`, `::-webkit-scrollbar{display:none}`), `overflow-y-hidden` + `md:overflow-visible` — стрелки ▲▼ рядом с «Форумом» больше не появляются |
| `frontend/src/api.ts` | `getDirectoryTeachers()`, типы `DirectoryTeacher`/`DirectoryTeachersPage`, `SubjectQuery.institute_id`, `TeacherQuery.subject_id`, `TeacherCard.subjects` |
| `frontend/src/pages/AiAssistantPage.tsx` | каскад: институт → предметы (`/directory/subjects?institute_id=`) и преподаватели (`/directory/teachers?institute_id=&subject_id=`, все А–Я); смена института сбрасывает предмет/преподавателя, смена предмета — преподавателя; счётчики в опциях: `Любой (288)` → `Любой (237)` → `Любой (12)` |
| `frontend/src/pages/LibraryPage.tsx` | предметы каскадом от института (`institute_id`), при несоответствии выбранный предмет сбрасывается; в опции — количество |
| `frontend/src/pages/TeachersPage.tsx` | новый каскадный селект «Предмет» (`subject_id` в URL и в `GET /teachers`), сброс предмета при смене института |
| `frontend/src/pages/TeacherDetailPage.tsx` | «Быстрые вопросы к ИИ» — с заглавной буквы и полным ФИО: «Как лучше подготовиться к сдаче у преподавателя …?», «На что обращает внимание … на экзамене?», «Какие особенности и советы по преподавателю …?»; чипсы предметов и название кафедры под шапкой; нулевые строки сводки (`Типов материалов`, `Отзывов`, `Материалов`) скрыты |

### 3. Факты из БД (read-only)
| Проверка | Результат |
|---|---|
| преподаватели по маске `чеч%` / алиасы | **2 записи**: `id=41` Чечиков Юрий Борисович и `id=319` Чечиков А.Б. (кафедра 14), `aliases = []` у обоих — прозвища «чеча» в БД сейчас **нет** (тест `test_teacher_detect` восстанавливает алиасы после прогона) |
| `teacher_reviews` | колонки `subject` **нет** (id, teacher_id, source_id, source_url, raw_text, rating, review_date, review_hash, created_at) → предмет из отзывов не извлекается |
| предметы преподавателя в карточке | `subjects` = предметы кафедры (`subjects.department_id`) + дисциплины его материалов; у Афонина (кафедра 305) предметов нет — карточка показывает название кафедры |

## 2026-12-10 — Фаза 4.2: фиксы RAG, дерево МАИ, каталог и карточка преподавателя, ИИ-ассистент

Ветка: `feature/scraper`. Миграций нет (все новые поля вычисляемые). Контейнеры не пересоздавались:
только `docker compose restart backend` после бэкенд-правок. `.env`, `hf_cache`, `worker`,
`scraper`, `docker-compose.yml` **не изменялись**; `frontend/tailwind.config.js` не менялся.

### 1. Бэкенд: баг «Кто такой светлый джедай?» (RAG + детект прозвищ)
| Файл | Что именно |
|---|---|
| `backend/app/services/teacher_context.py` | **причина бага**: `normalize_token()` вырезал пробел, поэтому многословное прозвище из БД (`["светлый джедай"]`, Афонин id=26) индексировалось «склеенным» ключом `светлыйджедай`, которого в вопросе нет. Добавлены `alias_words()`, `phrase_word_keys()`, отдельный список `_ALIAS_PHRASES` (ключи каждого слова → преподаватель) и позиционное сравнение окон 2–3 слов в `detect_teachers()`. `nickname_forms()` теперь склоняет слова на `й` (`джедай → джедая/джедаю/джедаем/джедае/джедаи`) |
| `backend/app/services/chunk_filters.py` | в оба SQL (со `scope` и без) добавлен `m.id AS material_id` — нужен для `source_items` |
| `backend/app/routers/search.py` | **порог реранка** `AI_RERANK_MIN_SCORE` (по умолчанию `0.30`): чанки ниже порога не попадают в `sources`/`source_items` (раньше на вопрос без совпадений в документах в источники шёл случайный PDF по физике); упорядоченная дедупликация `sources` (было `list({...})` — случайный порядок); новое поле `source_items: [{id, title}]`; `department_code` в каждом элементе `teachers`; `_sources_payload()`/`_teachers_payload()`; ключ кэша `ai_answer:v2:…` (старые ответы без новых полей не отдаются) |
| `backend/app/config.py`, `.env.example` | новая настройка `AI_RERANK_MIN_SCORE=0.30` (безопасный дефолт в коде; локальный `.env` не менялся) |
| `backend/app/schemas.py` | `MaterialListOut.discipline: str \| None = None` — `/search` больше не падает 500 на материале без дисциплины |
| `backend/tests/test_teacher_detect.py` | регресс: фразовые прозвища (`Кто такой светлый джедай?`, падежи «светлого джедая/светлому джедаю»), негативы («светлый день», «звёздные войны джедаи»), юнит-проверки `nickname_forms('джедай')`, `alias_words`, `phrase_word_keys` |
| `backend/tests/test_chunk_filters.py` | в обязательные фрагменты SQL добавлен `m.id AS material_id` |

### 2. Бэкенд: аддитивные поля под новые экраны
| Файл | Что именно |
|---|---|
| `backend/app/schemas_knowledge.py` | `TeacherBriefOut.institute_number`; `TeacherNodeOut.has_profile`; `TeacherCardOut.profile_updated_at`; `SubjectNodeOut.department_code` и `SubjectNodeOut.department_teachers_count` |
| `backend/app/routers/teachers.py` | `GET /teachers`: новые `institute_id`, `has_profile` (раньше молча игнорировались), поиск `q` по `aliases` (`CAST(aliases AS text) ILIKE` — кириллица находится), `institute_number` в каждом элементе |
| `backend/app/routers/tree.py` | `GET /tree/institutes/{id}/subjects`: `department_code` + `department_teachers_count` (CTE `dept_teach`); `GET /tree/subjects/{id}/teachers`: `has_profile`; `GET /tree/teachers/{id}/card`: `profile_updated_at` |


### 3. Фронтенд: новые экраны и навигация
| Файл | Что именно |
|---|---|
| `frontend/src/api.ts` | `fetchApi()`/`requestWithTotal()` (чтение `X-Total-Count`), типы `TreeSubject/TreeTeacher/TeacherListItem/TeacherCard/TeacherMaterialsPage/AiSourceItem/MaterialCardItem`, `MaterialListItem.discipline: string \| null`, `AiTeacherRef.department_code`, `AiSearchResponse.source_items`, методы `getTreeSubjects/getTreeSubjectTeachers/getTeacherCard/getTeacherMaterials/getTeacherList` |
| `frontend/src/lib/labels.ts` | `instituteLabel()` (`№3 · Полное название` с усечением), `initials()`, `reviewSourceMeta()` (mai-sten/studzona/домен), `strictnessMeta()` (шкала 1–10: ≤4 emerald, 5–7 amber, ≥8 red), `textParagraphs()` |
| `frontend/src/components/AiAnswer.tsx` | **новый**: `RichText` (абзацы/списки/`**bold**`/`###`, без markdown-библиотек), `SourceChips` (`source_items` → `/m/:id`), `TeacherChips` (`teachers` → `/teachers/:id` + `Каф. code`), `KnowledgeArticleChips`, `ProviderBadge`, `ContextBadges` (`applied_context` + `context_fallback`) |
| `frontend/src/components/TeacherCard.tsx` | **новый**: аватар-инициалы `bg-[#0B172B] border-mai/30`, ФИО + степень, бейджи `Каф./Институт №`, ≤2 прозвища-чипса, статус `ИИ-досье готово`/`Без досье`, отзывы, переход в `/teachers/:id` |
| `frontend/src/pages/TreePage.tsx` | **новый**: 3 уровня с URL-синхронизацией (`?institute_id=&subject_id=&page=`), хлебные крошки, 12 институтов (`border-t-2`, телеметрия Кафедр/Преподавателей/Материалов), предметы института (`department_code`, счётчики, ссылки в библиотеку), преподаватели предмета (`TeacherCard` + пагинация по `X-Total-Count`) |
| `frontend/src/pages/TeachersPage.tsx` | **новый**: `GET /teachers` с фильтрами в URL (`q/institute_id/has_profile/page`), placeholder «светлый джедай», селект `№N · Полное название`, тумблер «С ИИ-досье», сетка 2/1 колонки |
| `frontend/src/pages/TeacherDetailPage.tsx` | **новый** (флагман): шапка `tech-panel` с крошками/аватаром/бейджами/прозвищами и кнопками «✨ Спросить ИИ о преподавателе» (`/ai?teacher_id=`) и «Профиль на mai.ru ↗»; блок **AI DOSSIER** (`teaching_style`, шкала `strictness_score`, «Требования и стиль», «Советы к зачёту и экзамену»; `ai_assistant_instructions` намеренно не выводится); вкладки материалов (`/tree/teachers/{id}/materials`) с empty-state `+ Загрузить материал для этого преподавателя` (`/upload?teacher=`); лента отзывов с бейджами источника и «Показать ещё»; sticky-сайдбар «Быстрая сводка» + 3 быстрых вопроса → `/ai?teacher_id=&q=` |
| `frontend/src/pages/AiAssistantPage.tsx` | **новый**: «Параметры миссии» (институт/предмет/преподаватель/тип + чипсы с `×`), история в `sessionStorage` (`mai_ai_history_v2`) и «Очистить историю», 4 стартовых чипса (включая «Кто такой светлый джедай?» и «Как лучше подготовиться к сдаче у Афонина?»), карточка `AI RESPONSE` с кликабельными источниками/преподавателями, закреплённая строка ввода (`Enter — отправить`), автозапуск по `?q=` |
| `frontend/src/App.tsx` | 6 пунктов навигации (`Главная · Дерево МАИ · Преподаватели · Библиотека · ИИ-поиск · Форум`) + `+ Загрузить`, горизонтальный скролл пунктов на мобильных, роуты `/tree`, `/teachers`, `/teachers/:id`, `/ai` |
| `frontend/src/pages/HomePage.tsx` | 4 карточки-входа (Дерево МАИ, Преподаватели и досье, Библиотека, Форум), фолбэк счётчиков `288` |
| `frontend/src/pages/ForumPage.tsx` | баннер-мост при активном разделе «Преподаватели»: «Ищете досье и отзывы? В базе уже N преподавателей МАИ → Открыть каталог» (N из `/tree/institutes`) |
| `frontend/src/pages/LibraryPage.tsx`, `frontend/src/pages/UploadPage.tsx` | селекты институтов: `№{number} · {name}` через `instituteLabel()` (было `№1 · И1`); `UploadPage` читает `?teacher=` для предзаполнения |
| `frontend/src/components/MaterialCard.tsx` | бейдж авторов: `truncate max-w-[260px]` + `title={teacher}`; тип пропса расширен до `MaterialCardItem` (карточка работает и с материалами преподавателя) |
| `frontend/src/components/AiSearchWidget.tsx` | локальный `AnswerText` заменён общим `AiAnswer` (кликабельные `source_items` → `/m/:id` и `teachers` → `/teachers/:id` с кодом кафедры), добавлены `ContextBadges` и ссылка «Открыть полный ИИ-ассистент» |

## 2026-12-10 — Фаза 4.1: дизайн-система «MAI Aerospace UI», фикс багов, новые экраны (frontend)

Ветка: `feature/scraper`. Бэкенд, БД, `.env`, `worker`, `scraper` и `docker-compose.yml` **не изменялись**
(только чтение `backend/app/schemas*.py` и `backend/app/routers/*.py` для точных TS-типов).
Контейнеры не пересоздавались; `frontend` продолжает работать dev-сервером Vite 5.4.21.

### Зависимости
| Файл | Что именно |
|---|---|
| `frontend/package.json`, `frontend/package-lock.json` | добавлен `lucide-react@^1.89.0` (в `dependencies`). `docker compose exec frontend npm install lucide-react` упал на `EACCES`/`rename` (Windows bind-mount), поэтому установка выполнена npm хоста в тот же `frontend/node_modules`; dev-сервер видит пакет (`/node_modules/.vite/deps/lucide-react.js` → 200) |

### Дизайн-система
| Файл | Что именно |
|---|---|
| `frontend/tailwind.config.js` | все токены в `theme.extend`: `colors` (`canvas/surface/surface-2/surface-hover/line/line-strong/ink/ink-muted/ink-dim/mai/mai-hover/cyan/ai/signal-red/signal-emerald/signal-amber`), `fontFamily` (`sans: Manrope`, `mono: IBM Plex Mono`), `borderRadius` (`sm 2px`, `DEFAULT 3px`, `md 4px`) |
| `frontend/src/index.css` | переписан: **удалены все 15 `!important`-правил** перекраски светлой темы; `.app-shell` → `overflow-x: clip` (починен `position: sticky` шапки); убран render-blocking `@import` Google Fonts; `@layer components` с `.tech-panel/.tech-card/.tech-input/.tech-btn-primary/.tech-btn-ghost/.tech-kicker/.tech-badge`; оставлены hero-визуал и «радарные» плитки форума (псевдоэлементы с `pointer-events: none`) |
| `frontend/index.html` | `preconnect` (fonts.googleapis.com + fonts.gstatic.com), шрифты через `<link rel="stylesheet">`, `<title>STUDENT DUMP · МАИ</title>`, inline SVG data-URL favicon (был 404), `meta description` |

### Архитектура и компоненты
| Файл | Что именно |
|---|---|
| `frontend/src/api.ts` | **переписан**: TS-типы по `schemas.py`/`schemas_knowledge.py`, `ApiError(status, message)`, `isAbortError`, `request<T>()` (`credentials: 'include'`, строгий `res.ok`, разбор `detail` строкой и массивом Pydantic, `signal`), методы `getMaterials/searchMaterials/getMaterial/uploadMaterial/askAi/getInstitutes/getSubjects/getTreeInstitutes/getThreads/getThread/createThread/createPost`, хелпер `getDownloadUrl(url, forceDownload)` (`?download=true`) |
| `frontend/src/lib/labels.ts` | **новый**: русские метки типов (`lecture→Лекции … other→Пособие`) и статусов (`ready/processing/failed`), `formatDiscipline` (скрывает технический `new_subject`), единый `FORUM_CATEGORIES` (снял дублирование между страницами форума), `formatBytes`, `formatDate/formatDateTime`, `materialTypeMeta/materialStatusMeta` |
| `frontend/src/components/ErrorBoundary.tsx` | **новый**: перехват рендер-крашей, экран восстановления (главная/перезагрузка/повтор) вместо белого экрана |
| `frontend/src/components/ToastProvider.tsx` | **новый**: `useToast()` (`success/error/info`), стек в правом нижнем углу, 4 сек, ручное закрытие, без провайдера не падает |
| `frontend/src/components/Skeleton.tsx` | **новый**: скелетоны карточек/списка/ИИ-ответа (`animate-pulse`) вместо «Загрузка…» |
| `frontend/src/components/MaterialCard.tsx` | **новый**: единая карточка (иконка `FileText`, `line-clamp-2`, `ArrowUpRight`, бейджи предмета/типа/статуса/института/курса/скачиваний) |
| `frontend/src/components/AiSearchWidget.tsx` | **новый**: сегментированный режим `[Поиск по файлам]/[Спросить ИИ]`, чипсы-примеры, скелетон со статусом «Поиск по методичкам и досье МАИ…», карточка `AI RESPONSE` с бейджем `DeepSeek/GigaChat`, блоками «Источники», «Статьи базы знаний», «Найденные преподаватели», ссылка «Открыть все результаты в библиотеке» |

### Страницы и роуты
| Файл | Что именно |
|---|---|
| `frontend/src/App.tsx` | `ErrorBoundary` + `ToastProvider`, sticky-хедер (`sticky top-0 z-30 bg-canvas/85 backdrop-blur-md`), `NavLink` (Главная/Библиотека/Форум) с активной подсветкой, кнопка «+ Загрузить», `ScrollToTop`, `path="*"` → `NotFoundPage` |
| `frontend/src/pages/HomePage.tsx` | **новый** (вместо `SearchPage`): hero с `public/su57-hero.png` (фикс. контейнер, виньетка, прицел), кнопки «Найти материал» (scroll+focus, без битого `#search`) и «Спросить ИИ», живые счётчики из `/api/tree/institutes` (фолбэк `12`/`286`), `AiSearchWidget`, 3 карточки-входа |
| `frontend/src/pages/LibraryPage.tsx` | **новый**: `GET /api/materials` с фильтрами `q/institute_id/subject_id/type/page` в URL (`useSearchParams`), селекты из `/api/directory/*`, «Найдено: N», `opacity-60` при перезагрузке (без схлопывания), пагинация, `AbortController` |
| `frontend/src/pages/MaterialPage.tsx` | переписан: хлебные крошки, русские бейджи, плашка о статусе индексации/`error_message`, список файлов с «Открыть» (inline) и «Скачать» (`?download=true`), безопасная обработка 404 (раньше `m.files.map` на `{detail}` → белый экран) |
| `frontend/src/pages/UploadPage.tsx` | переписан на `tech-*`: институт/предмет (select + «ввести вручную»)/тип/преподаватель, drag-and-drop, `accept`-список, превалидация `≤50 МБ` до отправки, `institute_id/subject_id/discipline` в `FormData`, toast + переход на `/m/{id}` |
| `frontend/src/pages/ForumPage.tsx` | переписан: 4 плитки с `lucide`-иконками и сохранёнными дугами, мягкая загрузка `opacity-60` + `AbortController`, убран лживый счётчик «0 ответов» (API списка отдаёт `posts: []`) |
| `frontend/src/pages/CreateThreadPage.tsx` | переписан: `tech-panel`/`tech-input`/`tech-btn-primary`, категории из `FORUM_CATEGORIES`, «← Назад к форуму», toast после публикации |
| `frontend/src/pages/ThreadPage.tsx` | переписан: ответ добавляется в стейт оптимистично — **без `setLoading(true)`** (страница больше не схлопывается при отправке), `submitting` только на кнопке |
| `frontend/src/pages/NotFoundPage.tsx` | **новый**: `404 / МАРШРУТ НЕ НАЙДЕН` + кнопки на главную/в библиотеку |
| `frontend/src/pages/SearchPage.tsx` | **удалён** (функциональность перенесена в `HomePage` + `AiSearchWidget` + `LibraryPage`) |

### Проверки (факты)
| Проверка | Результат |
|---|---|
| `docker compose exec frontend npm run build` (`tsc && vite build`) | **EXIT 0**, `✓ 2244 modules transformed`, `dist/index.html 1.22 kB`, `dist/assets/*.css 29.33 kB`, `dist/assets/*.js 234.64 kB`, `✓ built in 19.32s` |
| `node node_modules/typescript/bin/tsc -p tsconfig.json --noEmit` | 0 ошибок |
| `GET /`, `/library`, `/forum`, `/upload`, `/unknown-route` (5173) | **200** (SPA-fallback работает) |
| `GET /api/materials?page_size=5`, `/api/tree/institutes`, `/api/directory/institutes`, `/api/directory/subjects?limit=5`, `/api/threads` | **200** |
| трансформация модулей `App/labels/AiSearchWidget/MaterialCard/LibraryPage/HomePage` | **200**, ошибок нет |
| `docker compose logs frontend --tail 40` | чисто (только старт Vite, без ошибок HMR/TS) |

## 2026-12-10 — Надёжный LLM-фолбэк DeepSeek ↔ GigaChat (backend + scraper)

Ветка: `feature/scraper`. Миграции не требовались. Контейнеры `backend`, `worker`, `scraper`
только перезапущены (`docker compose restart backend worker scraper`); образы **не пересобирались**,
том `hf_cache` **не трогался**, `docker compose down` не выполнялся. Локальный `.env` не изменялся:
новые переменные описаны в `.env.example` и имеют безопасные дефолты в коде.

### backend
| Файл | Что именно |
|---|---|
| `backend/app/config.py` | `llm_provider` (дефолт `deepseek`), `llm_fallback_provider="gigachat"`, `llm_cooldown_seconds=300`, `gigachat_credentials`, `gigachat_scope=GIGACHAT_API_PERS`, `gigachat_model=GigaChat-2`, `gigachat_base_url` (официальный `gigachat.devices.sberbank.ru/api/v1`), `gigachat_fallback_base_url=api.giga.chat/v1`, `gigachat_timeout`, `gigachat_verify_ssl=false` |
| `backend/app/llm_client.py` | переписан: цепочка `provider_chain()` (пусто/`none`/совпадение с основным → фолбэк выключен), `LLMUnavailable(provider,status)`, circuit-breaker (`401/402/403` → 300 c, транзиентные → ≤30 c), `asyncio.Semaphore(1)` (на каждый event loop) и `threading.Lock` вокруг GigaChat, `contextvars`-провайдер вызова (`provider_used()`) + глобальный `llm_status()` для `/health/ready`, `reset_runtime_state()`, логирование через `logging` (без `print`), SDK `gigachat` с конфигурируемыми `base_url/scope/model/timeout/verify`, отдельные sync/async клиенты и кэш по host + авто-переключение host при 401/403 («липкий» рабочий host), `Authorization`/промпты не логируются |
| `backend/app/main.py` | `/health/ready`: новый блок `llm` (`primary`/`fallback`: `provider`, `configured`, `cooldown`) — аддитивно, `checks`/503 не изменились |
| `backend/app/routers/search.py` | `/search/ai`: поле `llm_provider` (кто реально ответил в **этом** запросе; `None` у заглушки) |

### scraper
| Файл | Что именно |
|---|---|
| `scraper/scraper/settings.py` | `SCRAPER_LLM_PROVIDER` → `SCRAPER_LLM_MODE` (legacy) → `LLM_PROVIDER` → `deepseek`; `SCRAPER_LLM_FALLBACK_PROVIDER`/`LLM_FALLBACK_PROVIDER` (`""`/`none`/равен основному → выключен); `llm_cooldown_seconds`, `gigachat_scope/model/base_url/fallback_base_url/timeout/verify_ssl`; раздельные `deepseek_model` и `gigachat_model` |
| `scraper/scraper/ai/client.py` | `GigaChatJSON`: цепочка провайдеров с фолбэком, `LLMError(provider,status)`, breaker, `threading.Lock` вокруг GigaChat (лимит 1 поток), фолбэк host при 401/403, `provider_used`, `llm_health()`, `reset_breaker()`; `_giga_content()` без изменений логики; исправлен баг «в GigaChat уходила модель DeepSeek» |
| `scraper/scraper/scheduler.py` | `/health` (`state_provider`) отдаёт блок `llm`; стартовый лог «основная/резерв/breaker» |

### Тесты
| Файл | Что именно |
|---|---|
| `backend/tests/test_llm_fallback.py` | **новый** script-style (без torch, без ключей): успешный DeepSeek, изоляция `contextvars`, фолбэк на 402/429/таймауте, breaker и его окно, кэш SDK-клиента и пересоздание при смене loop, `Semaphore(1)`,`threading.Lock`, graceful-ошибка двух провайдеров, выключенный фолбэк, нет ключа, `stub`, `llm_status` без секретов, JSON-подсказка, kwargs GigaChat, host-фолбэк — **18 проверок** |
| `scraper/tests/test_llm_fallback.py` | **новый** (pytest): цепочка и обратный порядок, breaker, `SCRAPER_LLM_PROVIDER`/`_MODE`/`_FALLBACK_PROVIDER`, `stub`, сериализация GigaChat в двух потоках, модели по провайдерам, host-фолбэк, `llm_health` — **17 тестов** |

### Конфиги и документация
| Файл | Что именно |
|---|---|
| `.env.example` | `LLM_PROVIDER=deepseek`, `LLM_FALLBACK_PROVIDER=gigachat`, `LLM_COOLDOWN_SECONDS=300`, `DEEPSEEK_TIMEOUT`, `GIGACHAT_CREDENTIALS=`, `GIGACHAT_SCOPE`, `GIGACHAT_MODEL`, `GIGACHAT_BASE_URL`, `GIGACHAT_FALLBACK_BASE_URL`, `GIGACHAT_TIMEOUT`, `GIGACHAT_VERIFY_SSL`, `SCRAPER_LLM_PROVIDER=`, `SCRAPER_LLM_FALLBACK_PROVIDER=`; боевой `TELEGRAM_BOT_TOKEN` заменён на пустой шаблон (сам `.env` не тронут) |
| `docs/01_ARCHITECTURE.md` | §2.4 переписан под фолбэк/breaker/лимит 1 поток/host-фолбэк/health |
| `docs/05_CURRENT_STATE.md` | новые факты проверок и известное ограничение по официальному host GigaChat |

### Результаты проверок (факты)
| Проверка | Результат |
|---|---|
| `docker compose exec backend python -m tests.test_llm_fallback` | **ИТОГ: OK (18 тестов)** |
| `docker compose exec scraper python -m pytest tests/test_llm_fallback.py -q` | **17 passed** |
| `docker compose exec scraper python -m pytest tests -q` | **189 passed in 13.72s** (было 171) |
| `docker compose exec backend python -m tests.test_api_smoke` | **РЕЗУЛЬТАТ: OK** |
| `docker compose exec scraper python -m scraper selftest` | **РЕЗУЛЬТАТ: OK** (stub-режим, токены не тратились) |
| Живой мини-запрос GigaChat (~20 токенов) | **OK**: ответ `OK`, host `https://api.giga.chat/v1`, модель `GigaChat-2`, scope `GIGACHAT_API_PERS` |
| `GET /health/ready` | `{"ok":true,"checks":{…},"llm":{"primary":{"provider":"deepseek","configured":true,…},"fallback":{"provider":"gigachat","configured":true,…}}}` |
| `GET http://localhost:9100/health` | блок `llm` с `primary`/`fallback` (`configured: true`) |
| `docker stats --no-stream` | scraper **50.59 MiB / 512 MiB**, backend 504 MiB, worker 2.152 GiB, bot 159 MiB |

## 2026-12-10 — Фаза 4.0: доводка бэкенда до идеала (аудит + исправления)

Ветка: `feature/scraper`. Миграция: **`d9a4c1b7e2f5`** (`down_revision` `c4e7a91b2d38`,
`alembic current` → `d9a4c1b7e2f5 (head)`).
Контейнеры `backend`/`worker` только перезапущены (`docker compose restart backend worker`);
образы **не пересобирались**, том `hf_cache` **не пересоздавался**, `docker compose down` не выполнялся.
`.env` не изменялся: 4 новых параметра описаны в `.env.example` и имеют безопасные дефолты в коде.

### БД и миграции
| Файл | Что именно |
|---|---|
| `backend/alembic/versions/d9a4c1b7e2f5_materials_error_message_and_status.py` | **новый**: `materials.error_message TEXT` (причина падения/пометка «.doc не индексируется»), CHECK `ck_materials_status` (`processing\|ready\|failed`), `ix_materials_status`, `ix_reviews_teacher_date (teacher_id, review_date DESC)`, полный `downgrade` |
| `backend/app/models.py` | `Material.error_message`, `CheckConstraint`, `updated_at` с `onupdate=func.now()` (было только `server_default`), индекс `ix_materials_status` |

### Воркер: форматы, статусы, устойчивость
| Файл | Что именно |
|---|---|
| `backend/app/services/extractors.py` | **новый (без torch)**: `detect_kind`/`sniff_kind` (расширение → магические байты → MIME), `clean_extracted_text` (NUL/C0, NBSP, мягкий перенос, «ФизикаМеханика»), `split_text`, `extract_pdf_text` (lazy `fitz`), `extract_docx_text` (stdlib `zipfile` + `ElementTree`, `python-docx` в образе нет), `extract_plain_text` (utf-8 → cp1251), `extract_text`; константы `DOC_UNSUPPORTED_NOTE`/`NO_TEXT_NOTE`/`OCR_LIMIT_NOTE`, лимит 2 млн символов |
| `backend/app/worker.py` | переписан: единый `process_document` (PDF/DOCX/TXT/MD + честная пометка для `.doc`), `process_pdf_file` оставлен совместимой обёрткой для старых задач в Redis; `update_status(material_id, status, error_message)` с `updated_at=now()` и модульным engine (`pool_pre_ping`, вместо `create_engine` на каждый вызов); `acks_late`, `reject_on_worker_lost`, `prefetch_multiplier=1`, `task_time_limit=3600`; `error_message` пишется при любом падении; логирование через `logging` (INFO/ERROR вместо `print`) |
| `backend/app/services/materials_service.py` | `split_authors()` (разбор «Петербург А.И., Тычинский Ю.Д.»), `_match_teacher` матчит каждого автора отдельно и привязывает первого при `AUTO_LINK_FIRST_AUTHOR`; матч по одной фамилии проверяется на совместимость инициалов (`_initials_compatible`); `match_teacher_id`/`get_directory_cache`/`reset_directory_cache` (публичные обёртки для seed-скриптов и тестов); `create_material_record` ставит `status='processing'` только если задача реально поставлена, `.doc`/`.zip` больше не «висят в processing» |
| `backend/app/seeds/backfill_material_authors.py` | **новый**: идемпотентная привязка авторов по подписи (dry-run по умолчанию, `--apply`, `--create-missing` — по умолчанию выключен, справочник не засоряем) |
| `backend/app/seeds/reprocess_failed.py` | **новый**: последовательная доиндексация `failed`-материалов одной командой (`--limit`, `--ids`), постановка задачи по HTTP и ожидание статуса по БД — без импорта `app.worker`/torch |

### API: контракты под Фазу 4 UI, валидация, безопасность
| Файл | Что именно |
|---|---|
| `backend/app/routers/materials.py` | **`GET /materials`** — каталог (`q/status/type/institute_id/subject_id/teacher_id/course/page/page_size`, нормализация типа, 400 на мусор); `status`/`error_message`/`updated_at` в `MaterialOut`; `PATCH /{id}` и `POST /{id}/reprocess` за `require_admin`; `reprocess` ставит в очередь PDF/DOCX/TXT/MD и не «зависает» на `.doc`; скачивание: RFC 6266 (`filename*` + ASCII-фолбэк), `attachment` при `?download=1`, `Content-Length` из объекта MinIO, инкремент `downloads`; лимит размера загрузки `MAX_UPLOAD_MB` (413) |
| `backend/app/services/downloads.py` | **новый (чистый)**: `content_disposition`, `ascii_fallback_filename` (транслитерация для старых клиентов) |
| `backend/app/routers/search.py` | `page/page_size` с `ge/le` (регресс: `/search?page=-1` раньше давал **500**), `q` ≤ 1000 символов, `type` нормализуется (400 на мусор), `materials_version()` в ключе Redis (`count(*)+max(updated_at)` по `ready`) — новый PDF виден ИИ-поиску сразу, `debug_context` только при `AI_DEBUG_CONTEXT=true`; `MaterialListOut` дополнен `teacher/institute/course/downloads/status` |
| `backend/app/routers/tree.py` | `/tree/subjects/{id}/teachers`: `page`/`page_size` + заголовок `X-Total-Count`, `institute_number` в узле (формат ответа не изменился — список) |
| `backend/app/main.py` | CORS из `CORS_ORIGINS` (список через запятую) + `expose_headers` (`Content-Disposition`, `X-Total-Count`); **`GET /health/ready`** (БД + Redis + MinIO, 503 при деградации), `/health` остался liveness |
| `backend/app/config.py` | `cors_origins`, `ai_debug_context=False`, `auto_link_first_author=True`, `max_upload_mb=50`, свойство `cors_origin_list` |
| `backend/app/schemas.py` / `schemas_knowledge.py` | `MaterialPageOut`; поля статуса/ошибки в `MaterialOut`; карточные поля в `MaterialListOut`; `institute_number` в `TeacherNodeOut` |

### Тесты и чистка
| Файл | Что именно |
|---|---|
| `backend/tests/test_extractors.py` | **новый**: DOCX (stdlib), TXT utf-8/cp1251, санитайзер NUL/C0, `split_text` с перекрытием, `Content-Disposition` с кириллицей, PDF-roundtrip (если есть PyMuPDF); проверяет, что torch не импортирован |
| `backend/tests/test_api_smoke.py` | **новый**: живой HTTP — `/health`, `/health/ready`, `/openapi.json` (наличие `GET /materials`), дерево знаний + `X-Total-Count`, каталог материалов, скачивание (заголовки + размер), регресс `/search?page=-1|page_size=-5` → **422**, CORS-preflight, `/scraper/*`; `--with-ai` для дорогой проверки `/search/ai` |
| `backend/test_fts.py` | **удалён** (legacy-скрипт вне `tests/`, ссылок в проекте нет) |
| `.env.example` | 4 новых параметра (`CORS_ORIGINS`, `AI_DEBUG_CONTEXT`, `AUTO_LINK_FIRST_AUTHOR`, `MAX_UPLOAD_MB`); сам `.env` не тронут |

### Результаты проверок (факты)
| Проверка | Результат |
|---|---|
| `alembic current` / `alembic heads` | `d9a4c1b7e2f5 (head)` / `d9a4c1b7e2f5 (head)` |
| `python -m tests.test_extractors` | **OK** (6/6: docx, plain, sanitizer, split, download_header, pdf) |
| `python -m tests.test_api_smoke` | **OK** (включая `/search?page=-1` → 422, `GET /materials`, кириллический `Content-Disposition`, `/health/ready`) |
| `python -m tests.test_chunk_filters` / `test_teacher_detect` / `test_moderation_view` / `test_material_resolve` | **OK** |
| Переиндексация `#6` (`.doc`) | `ready`, 0 чанков, `error_message` = честная пометка |
| Переиндексация `#7` (`.docx`) | `ready`, **101 чанк** |
| Переиндексация `#12` (PDF, 209 стр., 111 NUL-байт) | `ready`, **834 чанка**, `content_text` 366 306 символов, управляющих символов в чанках — 0 |
| `python -m pytest tests -q` (scraper, полный прогон) | **171 passed in 7.13s** (включая `test_schema_parity` после миграции) |
| Загрузка `.txt` через `POST /materials` (проверка нового пути) | `processing` → `ready`, 4 чанка, тестовая запись и объект MinIO удалены после проверки |
| Ключ кэша `/search/ai` | содержит `:lib6:1796907321` — версия библиотеки инвалидирует старый ответ |


## 2026-12-10 — Фаза 3: автосбор из Telegram (Telethon) + полуавтоматическая модерация в боте

Ветка: `feature/scraper`. Изменения в рабочем дереве, **коммиты не делались**.
Миграция: **`c4e7a91b2d38`** (`telegram sources and moderation`, down_revision `b7d1f4c2a9e3`).

### БД и миграции
| Файл | Что именно |
|---|---|
| `backend/alembic/versions/c4e7a91b2d38_telegram_sources_and_moderation.py` | **новый**: поля Telegram-источника в `web_sources` (`chat_ref`, `tg_chat_id`, `default_institute_id/subject_id` (FK `SET NULL`), `last_message_id`, `history_limit=100`, `last_sync_at`), частичный unique `uq_sources_tg_chat`; `scraped_items_queue.notified_at` + частичный индекс `ix_queue_pending_notified`; новая таблица `telegram_messages` (`uq_tg_message (chat_id, message_id)`, `ix_tg_messages_source`); полный `downgrade` |
| `backend/app/models_knowledge.py` | `WebSource` — TG-поля и `uq_sources_tg_chat`; `ScrapedItem.notified_at` + `ix_queue_pending_notified`; **новая ORM** `TelegramMessage` |
| `scraper/scraper/models.py` | те же колонки + таблица `telegram_messages` (Core-контракт, parity-тест) |

### Scraper: Telegram-сборщик (`scraper/scraper/tg/`)
| Файл | Что именно |
|---|---|
| `settings.py` | 20 TG-переменных (`TG_*`), свойства `tg_ready`/`tg_max_file_bytes`, `tg_config_problems()`; `tg_proxy` с фолбэком на `ALL_PROXY` |
| `tg/types.py` | **новый**: `TgMessage`/`TgDocument`, `message_view()` (duck-typing без Telethon), `group_consecutive()` для бэкфилла |
| `tg/filters.py` | **новый**: allowlist расширений (`TG_ALLOWED_EXT`), лимит `TG_MAX_FILE_MB`, пропуск видео/кружков/стикеров/голосовых, `sanitize_filename` |
| `tg/limiter.py` | **новый**: `TgRateLimiter` (2–5 c между запросами) и `call_with_floodwait` (`await asyncio.sleep(e.seconds + 5)`, backoff, 3 попытки) без импорта Telethon |
| `tg/albums.py` | **новый**: `AlbumAccumulator` — буфер `grouped_id` с таймаутом `TG_ALBUM_WAIT` |
| `tg/merge.py` | **новый**: `photos_to_pdf` — Pillow (EXIF/даунскейл/JPEG) + `img2pdf.convert(..., nodate=True)`; детерминированный sha256 (кросс-чатовый дедуп) |
| `tg/staging.py` | **новый**: каталог `/staging/incoming/<sha[:2]>/…`, защита от path traversal, LRU-очистка по `TG_STAGING_MAX_MB` |
| `tg/decision.py` | **новый**: `decide_moderation()` (ровно 3 исхода: `rejected` / `approved` / `pending`), `merged_findings()` для ручных правок |
| `tg/cloud/detect.py` | **новый**: распознавание публичных ссылок Яндекс.Диска / Google Диска / GitHub, инвайты и чужие домены игнорируются |
| `tg/cloud/{stream,yandex,gdrive,github}.py` | **новые**: потоковое скачивание с лимитом и allowlist хостов; Яндекс REST (`public/resources/download`, листинг папки), Google (`drive.usercontent` + confirm-флоу), GitHub (`api` → branch, `codeload` zip, `blob→raw`, gist) |
| `tg/pipeline.py` | **новый**: `TgPipeline` — идемпотентность `(chat_id, message_id)`, дедуп по sha256, ИИ-классификация, пороги, очередь, staging, ingest из staging, журнал `telegram_messages` |
| `tg/telethon.py` | **новый**: единственная точка Telethon — `StringSession`, SOCKS/HTTP-прокси (`TG_PROXY`/`ALL_PROXY`), `flood_sleep_threshold=0`, read-only API, запрет инвайтов, `interactive_login()` для `tg login` |
| `tg/collector.py` | **новый**: `sync_source`/`sync_all` (бэкфилл с курсором), `listen` (+ FlushLoop альбомов), `probe`, `wait_mode` (без ключей не падаем) |
| `pipeline/staged.py` | **новый**: `ingest_approved_staged()` — до-ингест одобренного из staging на каждом тике (иначе ручное одобрение ждало бы обхода сайта до 168 ч) |
| `scheduler.py` | вызов `ingest_approved_staged()` в каждом тике |
| `crawler.py` | `run_source` отказывается обходить `source_type='telegram'` (двойная защита) |
| `repository.py` | `due_sources` **исключает** `source_type='telegram'`; новый `list_crawlable_sources()`; TG-функции (`tg_sources`, `get_tg_source`, `update_tg_source_state` c `GREATEST`-курсором, `tg_message_seen`, `record_tg_message`, `approved_staged_items`, `mark_item_failed`); health-счётчики `tg_sources_active`/`queue_pending_new` |
| `__main__.py` | подкоманды `tg login|sync|listen|probe`; `run --all` использует `list_crawlable_sources()`; `SOURCE_FIELDS` расширен TG-полями для сида |
| `requirements.txt` | `telethon`, `python-socks[asyncio]`, `Pillow`, `img2pdf`, `pypdf` (только для тестов) — без torch/transformers |
| `seed/telegram_sources.yaml` | **новый**: шаблон Telegram-источника (`is_active: false`) |

### Backend: модерация и бот
| Файл | Что именно |
|---|---|
| `backend/app/services/moderation_view.py` | **новый**: `format_card`, `moderation_keyboard`, `subject_keyboard`, `teacher_keyboard`, `callback_data`/`parse_callback` (лимит 64 байта) — чистая логика без aiogram/БД |
| `backend/app/bot.py` | **новое**: фоновый `moderation_worker` (только `status=pending&source_type=telegram&notified=false`), карточка файлом из `/staging` (`FSInputFile`), inline-модерация (`✅/🏷/❌`), FSM-уточнение предмета и преподавателя с быстрым выбором из `/directory/subjects` и `/teachers`, команда `/mod`, `dp.startup`/`dp.shutdown`, проверка `chat.id == TG_ADMIN_CHAT_ID` |
| `backend/app/routers/scraper_admin.py` | `GET /scraper/moderation` — фильтры `source_type`, `notified` + `source_name/source_type` в ответе; **новые** `POST /scraper/moderation/{id}/resolve` (approve/reject + `subject_id/teacher_id/institute_id/discipline/teacher/title/material_type` → `ai_classification.manual_override`) и `POST /scraper/moderation/{id}/notified` |
| `backend/app/schemas_knowledge.py` | `SourceOut`/`SourceCreateIn`/`SourceUpdateIn` — TG-поля и `source_type=telegram`, `adapter_name=telethon`; `QueueItemOut` — `payload_json`, `notified_at`, `source_name`, `source_type`, `reviewed_at`; **новая** `ModerationResolveIn` |

### Инфраструктура
| Файл | Что именно |
|---|---|
| `docker-compose.yml` | том `tg_staging` (общий для `scraper`, `bot`, `tg_collector`); **новый сервис** `tg_collector` (`build: ./scraper`, `mem_limit: 384m`, `profiles: ["tg"]`, команда `python -m scraper tg listen`); монтирование `/staging` в `scraper` и `bot` |
| `.env.example` | блок `TG_*` (пустые/безопасные дефолты) + `GITHUB_TOKEN`, `TG_MODERATION_POLL_SECONDS`; `.env` **не менялся** |

### Тесты
| Файл | Что именно |
|---|---|
| `scraper/tests/test_tg_filters.py` | медиа/расширения/размеры, `sanitize_filename` |
| `scraper/tests/test_tg_albums.py` | буфер альбомов, таймаут, порядок страниц, `drain` |
| `scraper/tests/test_tg_pdf_merge.py` | 3 страницы, **детерминированный sha256** (пауза 1.1 c между вызовами), отсутствие `/CreationDate`/`/ModDate`, `max_pages`, PNG→JPEG, даунскейл |
| `scraper/tests/test_tg_cloud_links.py` | детект Я.Диск/Google/GitHub, `public_key`, `file_id`, `blob/raw/gist`, отказ чужим хостам и инвайтам |
| `scraper/tests/test_tg_cloud_download.py` | `httpx.MockTransport`: Яндекс href, `Content-Length` сверх лимита, HTML вместо файла, чужой хост, Google confirm-флоу, GitHub `blob→raw` и `codeload` zip, `.exe` после скачивания |
| `scraper/tests/test_tg_decision.py` | границы 0.45/0.80, «предмет не распознан → pending», только 3 статуса, `merged_findings` |
| `scraper/tests/test_tg_dedup.py` | дубль `(chat_id, message_id)`, один файл из 3 чатов → одна строка очереди, rejected/approved/pending, staging-файл для карточки, видео пропускается |
| `scraper/tests/test_tg_floodwait.py` | `FloodWaitError` → ровно `seconds + 5`, backoff `2/4`, лимит 3 попытки, паузы только между запросами |
| `scraper/tests/test_tg_staging.py` | шардирование по sha, path traversal, перемещение файла, LRU-очистка |
| `scraper/tests/test_tg_settings_gate.py` | wait-mode без ключей, дефолты, фолбэк `ALL_PROXY` |
| `scraper/tests/test_tg_readonly_guard.py` | статический страж: нет `send_*`, реакций, инвайтов; Telethon только в адаптере/коллекторе |
| `scraper/tests/test_tg_scheduler_isolation.py` | `due_sources` исключает telegram (SQL + живая БД), `run_source` отказывается |
| `scraper/tests/test_schema_parity.py` | **дополнен**: TG-колонки `web_sources`, `notified_at`, таблица `telegram_messages`, `uq_tg_message` |
| `scraper/tests/test_no_ml_imports.py` | **дополнен**: импорт всех модулей `scraper.tg.*` и `pipeline.staged` не тянет torch/transformers |
| `backend/tests/test_moderation_view.py` | **новый** автономный скрипт: callback-данные ≤64 байт, клавиатуры, карточка (тип/предмет/уверенность/страницы), `manual_override`, устойчивость к битому payload |

### Документация
| Файл | Что именно |
|---|---|
| `docs/01_ARCHITECTURE.md` | сервис `tg_collector`, том `tg_staging`, поток §2.6 «Сбор из Telegram», схема БД |
| `docs/02_MODULES_OVERVIEW.md` | пакет `scraper/scraper/tg/*`, модерация в `bot.py` |
| `docs/04_SCRAPER_SPEC.md` | раздел «Telegram-источники»: конфиг, CLI, пороги, антибан, облачные ссылки |
| `docs/05_CURRENT_STATE.md` | фактическое состояние после Фазы 3 |

## 2026-12-10 — Фаза 2.6: кафедра 313, реальные PDF МАИ, масштабирование mai-sten, `reprofile`

Ветка: `feature/scraper`. Изменения в рабочем дереве, **коммиты не делались**. Миграций нет.

### Backend / БД
| Файл | Что именно |
|---|---|
| `backend/app/seeds/mai_directory.py` | в `DEPARTMENTS` добавлена кафедра **313** («Кафедра 313», институт №3) — полное название МАИ не публикует |
| `backend/app/seeds/backfill_department_313.py` | **новый**: идемпотентно привязывает 28 преподавателей `/control/staff-313/` к кафедре 313 по `normalized_name`, только при `department_id IS NULL`; печатает статистику и контрольные счётчики |
| `backend/app/seeds/backfill_material_links.py` | **новый шаг** `INSTITUTE_BY_SUBJECT_SQL`: `materials.institute_id` выводится из кафедры предмета, когда ИИ определил предмет, но не институт |
| `backend/app/worker.py` | **фикс 1 (NUL)**: `clean_extracted_text` вырезает управляющие символы C0 (реальные PDF содержат `0x00`, PostgreSQL такие параметры не принимает) — из-за этого материал №12 падал с `A string literal cannot contain NUL`; **фикс 2 (скорость)**: эмбеддинги считаются пачками по `EMBED_BATCH_SIZE = 16` вместо поштучного `get_embedding` (~14 с/чанк на CPU → ~0.7 с/чанк) |
| `backend/app/ai_service.py` | **новое** `get_embeddings(texts, batch_size=16)` — батч-эмбеддинги без нормализации (совместимо с существующим `get_embedding`) |

### Scraper
| Файл | Что именно |
|---|---|
| `scraper/scraper/settings.py` | `trusted_domains` (`SCRAPER_TRUSTED_DOMAINS`, дефолт `mai.ru,institutes.mai.ru`), `auto_approve_confidence_official` (`SCRAPER_AUTO_APPROVE_CONFIDENCE_OFFICIAL`, дефолт `0.6`), хелпер `_list()` |
| `scraper/scraper/ai/classifier.py` | `is_trusted_domain()`, `auto_approve_threshold()`: для официальных доменов порог ниже (0.6), но `is_educational` и `material_type != 'другое'` по-прежнему обязательны; в результат добавлен `auto_approve_threshold` |
| `scraper/scraper/adapters/base.py` | **новый ключ** `config_json.follow_link_regex` (regex по каноническому URL, стартовые URL проходят всегда) + общие `_canonical`/`_seed_set` (перенесены из `teacher_reviews.py`) |
| `scraper/scraper/crawler.py` | `_file_allowed()` — `robots.txt` проверяется **для файлов** (не только страниц) + `config_json.robots_ignore_paths`; `CrawlContext.robots`/`ignored_robot_paths`; `ingest_approved` качает файл доверенного домена клиентом `verify=False` (иначе `CERTIFICATE_VERIFY_FAILED` на цепочке Минцифры); `CrawlContext.resolve_institute_id()` + `repository.subject_institute_ids()` |
| `scraper/scraper/repository.py` | `subject_institute_ids()` — каноническое имя предмета → `institute_id` через кафедру |
| `scraper/scraper/__main__.py` | `reprofile --min-reviews N` (по умолчанию `SCRAPER_MIN_REVIEWS`) + печать выбранного порога |
| `scraper/seed/sources.yaml` | **11 источников**: mai-sten 01…12 + `languages` (25 страниц), новый алфавитный `/prepods/abc.html`, институт №3 (добавлены `staff-316/317`), новая кафедра 507, новые «учебные пособия кафедр (PDF)» с `follow_link_regex`; `307-library` **выключен** (`is_active: false`) — `files.mai.ru` закрыт robots |
| `scraper/tests/test_follow_regex.py` | **новый**: канонизация `?ID=`, `follow_link_regex` (карточки изданий да, навигация нет), seed-URL вне regex, `detail_link_regex` для нецифровых разделов mai-sten, извлечение PDF со страницы-карточки |
| `scraper/tests/test_trusted_domains.py` | **новый**: `is_trusted_domain`, пониженный порог, запрет обхода фильтров |
| `scraper/tests/test_robots_files.py` | **новый**: `files.mai.ru` блокируется, `robots_ignore_paths` включает исключение |

### Инфраструктура и документация
| Файл | Что именно |
|---|---|
| `docker-compose.yml` | убран устаревший `version: "3.9"`; том `hf_cache` помечен `external: true` (оба WARN Compose исчезли, контейнеры не пересоздавались) |
| `docs/04_SCRAPER_SPEC.md`, `docs/05_CURRENT_STATE.md` | новые ключи конфига, env-переменные, фактическое состояние после прогонов |

## 2026-12-10 — Фаза 2: дерево знаний, `homework`/`coursework`, прозвища, фильтры `/search/ai`

Ветка: `feature/scraper`. Изменения в рабочем дереве, **коммиты не делались**.
Миграция: **`b7d1f4c2a9e3`** (`materials tree links + teacher aliases`).

### БД и миграции
| Файл | Что именно |
|---|---|
| `backend/alembic/versions/b7d1f4c2a9e3_materials_tree_links_and_teacher_aliases.py` | **новый**: `materials.institute_id/subject_id/teacher_id` (nullable FK `ON DELETE SET NULL`), 3 составных индекса, `teachers.aliases JSONB NOT NULL DEFAULT '[]'`, комментарий допустимых `materials.type`; полный `downgrade` |
| `backend/app/seeds/backfill_material_links.py` | **новый**: идемпотентный backfill FK по текстовым полям (номер/имя института, канон/алиас предмета, фамилия/ФИО/прозвище); однофамильцы не привязываются, защита от `CardinalityViolation` (`DISTINCT ON` / `GROUP BY ... HAVING count(DISTINCT)=1`) |

### Backend
| Файл | Что именно |
|---|---|
| `backend/app/models.py` | `Material.institute_id/subject_id/teacher_id` + 3 составных `Index` в `__table_args__` |
| `backend/app/models_knowledge.py` | `Teacher.aliases` (JSONB, `NOT NULL DEFAULT '[]'`) |
| `backend/app/services/material_types.py` | **новый**: `MATERIAL_TYPES`, `MATERIAL_TYPE_LABELS` (`homework → «ДЗ»`, `coursework → «Курсовые»`), `normalize_material_type`, `type_label` |
| `backend/app/services/chunk_filters.py` | **новый**: `SearchFilters`, `filter_levels` (`full → without_type → without_institute → teacher_only → subject_only → global` с дедупликацией), `build_chunk_search_sql` (RRF + CTE `scope` по ветке дерева). Без torch |
| `backend/app/services/materials_service.py` | `resolve_material_links` + `_DirectoryCache` (TTL 60 c, `asyncio.Lock`, атомарная подмена ссылки, `teachers.aliases` через `nickname_forms`), `parse_institute_number`, `normalize_lookup_key`; `create_material_record` принимает `institute_id/subject_id/teacher_id` |
| `backend/app/services/teacher_context.py` | `nickname_forms` (падежи прозвищ), `normalize_aliases`, `TeacherBrief.aliases`, `_SURNAME_INDEX` + `asyncio.Lock` + атомарная подмена; `detect_teachers` ищет только по `{tok} ∪ surname_stems(tok)`; `load_dossier_by_pk`; в промпте «Студенты называют: …» |
| `backend/app/routers/tree.py` | **новый**: 5 эндпоинтов `/tree/*`; 404 на несуществующие id, 400 на неизвестный `type` |
| `backend/app/routers/search.py` | `/search/ai`: `institute_id/subject_id/teacher_id/material_type`, досье по PK при явном `teacher_id`, поиск чанков по лестнице фолбэка, `applied_context`/`requested_context`/`context_fallback`, фильтры в ключе Redis, `aliases` в `teachers[]` |
| `backend/app/routers/materials.py` | `POST /materials` и `PATCH /materials/{id}`: опциональные FK, пересчёт привязки при правке полей дерева, `MaterialOut` отдаёт FK |
| `backend/app/routers/ingest.py` | `POST /internal/ingest/material`: опциональные `institute_id/subject_id/teacher_id` |
| `backend/app/routers/teachers.py` | `PATCH /teachers/{id}`: `aliases` с нормализацией и явным `updated_at = now()`; `_brief` отдаёт `aliases`; материалы ищутся и по `teacher_id` |
| `backend/app/schemas.py`, `schemas_knowledge.py` | `MaterialOut` + FK; `TeacherBriefOut.aliases`; `TeacherUpdateIn.aliases`; схемы дерева (`InstituteNodeOut`, `SubjectNodeOut`, `TeacherNodeOut`, `MaterialTabOut`, `TeacherMaterialOut`, `TeacherMaterialsOut`, `TeacherCardOut`) |
| `backend/app/main.py` | роутер `tree` подключён |


### Scraper
| Файл | Что именно |
|---|---|
| `scraper/scraper/ai/schemas.py` | `MATERIAL_TYPE_TO_DB`: `дз → homework`, `курсовая → coursework`; `TeacherProfileLLM.nicknames` (≤5), `normalize_nicknames` (lower, ё→е, длина 3..30, стоп-слова, dedupe) |
| `scraper/scraper/ai/prompts.py` | правило про `nicknames` в `PROFILER_SYSTEM`, поле в `PROFILER_SCHEMA`, `nicknames: []` в stub |
| `scraper/scraper/ai/profiler.py` | `build_profile` возвращает `nicknames` |
| `scraper/scraper/repository.py` | `save_profile` мёржит прозвища в `teachers.aliases` (`jsonb_agg(DISTINCT)`, `updated_at = now()`); `institute_ids_by_number()` |
| `scraper/scraper/models.py` | `teachers.aliases`; новая таблица-контракт `materials` (с FK дерева) для parity-теста |
| `scraper/scraper/pipeline/materials.py` | `ingest_file(..., institute_id, subject_id, teacher_id)` — явные ID в теле ингеста |
| `scraper/scraper/crawler.py` | `CrawlContext` строит `institute_map`/`subject_map` и передаёт ID при ингесте |

### Frontend
| Файл | Что именно |
|---|---|
| `frontend/src/pages/UploadPage.tsx` | в `<select>` типа добавлены `homework` («ДЗ») и `coursework` («Курсовая») — аддитивно |

### Тесты
| Файл | Что именно |
|---|---|
| `scraper/tests/test_llm_schemas.py` | ожидания `дз → homework`, `курсовая → coursework` |
| `scraper/tests/test_profiler_nicknames.py` | **новый**: нормализация/стоп-слова/лимит, `nicknames` в `TeacherProfileLLM`, stub пуст, `build_profile` |
| `scraper/tests/test_material_type_db.py` | **новый**: маппинг типов ⊆ допустимых значений + комментарий колонки в БД |
| `scraper/tests/test_tree_indexes.py` | **новый**: наличие/порядок колонок составных индексов + `EXPLAIN` с `enable_seqscan = off` |
| `scraper/tests/test_schema_parity.py` | +2 теста: FK `SET NULL` у `materials`, `teachers.aliases JSONB NOT NULL` |
| `backend/tests/test_teacher_detect.py` | падежи прозвища («чеча/чечи/чече/чечу/чечей»), `nickname_forms`, негативы («чеченец»), восстановление алиасов |
| `backend/tests/test_chunk_filters.py` | **новый**: типы/ярлыки, лестница фолбэка, SQL-фрагменты, отсутствие ML-импортов |
| `backend/tests/test_material_resolve.py` | **новый**: `parse_institute_number`, `normalize_lookup_key`, живой резолв (текст→ID, ID→текст, прозвище, неизвестное → `None`) |

### Данные стенда
* `alembic current` → `b7d1f4c2a9e3`; backfill связал оба старых материала (`institute_id=8`, `subject_id=1`);
* `teachers.id=5` «Чечиков А.Б.»: `aliases=["чеча"]` (через `PATCH /teachers/5`);
* добавлены 2 демо-материала через `POST /materials`: `id=3` (`homework`, «ДЗ №1»), `id=4` (`lab`, «Лаба №2») —
  оба с `institute_id=8`, `subject_id=1`, `teacher_id=5` (второй — по прозвищу `teacher="Чеча"`).

### Исправленные проблемы
1. `homework`/`coursework` раньше сплющивались в `other`/`report` — теперь это отдельные категории во всех слоях.
2. `/tree/teachers/{id}/card` не тащит все отзывы в память: отдельный `SELECT … LIMIT 20`.
3. Кэш справочников в `materials_service` потокобезопасен (`asyncio.Lock` + атомарная подмена) и учитывает прозвища.
4. Однофамильцы без инициалов/кафедры больше не привязываются к случайному преподавателю (и в runtime-резолве, и в SQL-backfill).

## 2026-12-10 — DeepSeek как основной LLM, named volume `hf_cache`, типы `дз`/`курсовая`


Ветка: `feature/scraper`. Изменения в рабочем дереве, **коммиты не делались**.

### Инфраструктура
| Файл | Что именно |
|---|---|
| `docker-compose.yml` | `backend` и `worker` монтируют `hf_cache:/root/.cache/huggingface`; том объявлен с `name: mai_svalka_hf_cache` |
| `.env` | добавлены `LLM_PROVIDER=deepseek`, `DEEPSEEK_API_KEY` (значение только здесь), `DEEPSEEK_BASE_URL`, `DEEPSEEK_MODEL`; существующие ключи не тронуты |
| `.env.example` | шаблоны `LLM_PROVIDER=gigachat`, `DEEPSEEK_API_KEY=` (пусто), `DEEPSEEK_BASE_URL`, `DEEPSEEK_MODEL` |
| `docs/01_ARCHITECTURE.md` | §1 том `hf_cache`, новый §2.4 про LLM-провайдера, переписан §4 (перенос кэша) |

### Backend
| Файл | Что именно |
|---|---|
| `backend/app/llm_client.py` | **новый** лёгкий клиент без torch: `deepseek_chat`/`deepseek_chat_sync` на httpx, retry на таймауты и `429/5xx`, откат на GigaChat, `Authorization` не логируется |
| `backend/app/config.py` | `llm_provider`, `deepseek_api_key`, `deepseek_base_url`, `deepseek_model`, `deepseek_timeout` |
| `backend/app/ai_service.py` | вызовы LLM через `llm_client` (`chat`/`chat_sync`); сигнатуры функций сохранены, ветка GigaChat — резерв |
| `backend/app/routers/search.py` | заглушка в `/search/ai` только если пусты чанки **и** досье **и** статьи; реранкер выполняется только при наличии чанков |
| `backend/tests/test_teacher_detect.py` | фамилия `Чечиков`; тест больше не удаляет чужую запись (`INSERT ... RETURNING id`, удаление только созданной) |

### Scraper
| Файл | Что именно |
|---|---|
| `scraper/scraper/settings.py` | `llm_mode` → `llm_provider`; `deepseek_api_key/base_url/model`; резолвинг `SCRAPER_LLM_MODE` → `LLM_PROVIDER` → `gigachat` |
| `scraper/scraper/ai/client.py` | провайдер DeepSeek через httpx: `response_format={"type":"json_object"}`, `temperature=0.0`, гарантия слова `json` в промпте |
| `scraper/scraper/ai/schemas.py` | `MaterialType += дз, курсовая`; алиасы («домашка», «курсовая работа»…); маппинг `дз→other`, `курсовая→report` |
| `scraper/scraper/ai/prompts.py` | новые типы в `CLASSIFIER_SCHEMA` + правила про ДЗ/курсовую |
| `scraper/scraper/scheduler.py`, `scraper/scraper/__main__.py` | лог `llm_provider`; selftest форсирует `llm_provider="stub"` |
| `scraper/fixtures/demo_site/teachers.html`, `scraper/tests/*` | `Чечеков` → `Чечиков` (фикстуры, адаптеры, дедуп, нормализация) |
| `scraper/tests/test_llm_schemas.py` | +2 теста: типы `дз`/`курсовая`, гарантия слова `json` для DeepSeek |

### Данные стенда
* демо-преподаватель пересоздан `selftest`: `teachers.id=5` «Чечиков А.Б.» (`surname='чечиков'`),
  старое «Чечеков» удалено вместе с отзывами (иначе `review_hash` не совпал бы и появились дубли);
* досье id=5 заполнено через DeepSeek: `строгий теоретик`, `strictness_score=4.0`, 4 инструкции.

### Исправленные проблемы
1. Гонка при включении `hf_cache`: `up -d` стартовал раньше копирования → том наполняется **до**
   пересоздания контейнеров.
2. `docker cp > file` в PowerShell давал битый tar («Unexpected EOF») и терял симлинки HF-кэша →
   перенос через detached `cmd` и нативный пайп `docker cp | docker cp` (Linux→Linux).
3. `/search/ai` возвращал заглушку при пустой библиотеке чанков, даже когда есть досье/статьи.
4. `test_teacher_detect` удалял реальную запись преподавателя (совпадение по фамилии).

## 2026-12-10 — Подсистема сбора знаний МАИ (scraper) + досье преподавателей

Ветка: `feature/scraper`. Все изменения — в рабочем дереве, **коммиты не делались** (git read-only).

### Новое: сервис `scraper` (лёгкий, без ML)
| Файл | Зачем |
|---|---|
| `scraper/Dockerfile` | образ python:3.12-slim, без torch/ML |
| `scraper/requirements.txt` | httpx, bs4, lxml, markdownify, PyYAML, SQLAlchemy, psycopg2, gigachat, pytest |
| `scraper/seed/sources.yaml` | декларативный реестр источников (mai.ru + шаблон отзывов) |
| `scraper/fixtures/demo_site/*` | офлайн-фикстуры для E2E selftest |
| `scraper/scraper/settings.py` | env → frozen dataclass, нормализация DSN в psycopg2, `verify_ssl` |
| `scraper/scraper/db.py` | sync engine, короткие сессии (никогда не держим во время HTTP) |
| `scraper/scraper/models.py` | Core-таблицы (контракт upsert) |
| `scraper/scraper/repository.py` | SQL: источники, прогоны, страницы, очередь, досье, health-счётчики |
| `scraper/scraper/scheduler.py` | тики, ручной запуск, профилирование, health-сервер |
| `scraper/scraper/crawler.py` | обход: frontier, robots, rate-limit, дедуп, файлы, ингест |
| `scraper/scraper/fetching.py` | httpx-клиент на прогон, retry/backoff, robots, `verify` per-source |
| `scraper/scraper/ratelimit.py` | 1.5–3 с + джиттер на домен |
| `scraper/scraper/extract/urls.py` | `canonicalize_url`, `same_site`, детект файлов |
| `scraper/scraper/extract/html_to_markdown.py` | очистка HTML → Markdown, `content_hash` |
| `scraper/scraper/extract/links.py` | сбор/разделение ссылок |
| `scraper/scraper/extract/attachments.py` | потоковое скачивание 64 КБ, spool 1 МБ, лимит, sha256+md5 |
| `scraper/scraper/extract/dates.py` | парсинг дат (ru + ISO) |
| `scraper/scraper/adapters/{base,selectors,universal,mai_official,teacher_reviews,__init__}.py` | реестр адаптеров |
| `scraper/scraper/ai/{client,prompts,schemas,classifier,profiler,__init__}.py` | GigaChat JSON-клиент, валидация, классификатор, профилировщик |
| `scraper/scraper/teachers/{normalize,resolver,stats,__init__}.py` | ФИО, entity resolution, хэши отзывов |
| `scraper/scraper/pipeline/{materials,articles,reviews,__init__}.py` | ингест, статьи, отзывы |
| `scraper/scraper/http/health.py` | stdlib health-сервер `:9100` |
| `scraper/scraper/__main__.py` | CLI: scheduler/run/seed/profile/reprofile/selftest |
| `scraper/tests/*` | 8 файлов тестов (URL, ФИО, адаптеры, лимиты, схемы LLM, дедуп, ML-запрет, parity) |

### Новое: backend
| Файл | Зачем |
|---|---|
| `backend/app/models_knowledge.py` | ORM 10 новых таблиц |
| `backend/alembic/versions/3e56f369acad_scraper_knowledge_base.py` | миграция (+`material_files.file_hash → VARCHAR(64)`) |
| `backend/app/schemas_knowledge.py` | Pydantic-схемы API |
| `backend/app/services/materials_service.py` | единая точка создания материала (sha256 + md5-дедуп) |
| `backend/app/services/teacher_context.py` | in-memory индекс фамилий (падежи, O(1)), досье, статьи |
| `backend/app/deps.py` | `X-Ingest-Token`, `X-Admin-Token` |
| `backend/app/routers/directory.py` | `/directory/*` |
| `backend/app/routers/teachers.py` | `/teachers`, `/teachers/{id}`, `PATCH` |
| `backend/app/routers/scraper_admin.py` | `/scraper/sources|runs|moderation|health` |
| `backend/app/routers/ingest.py` | `/internal/ingest/material` |
| `backend/app/seeds/{__init__,mai_directory}.py` | сид 12 институтов, 69 кафедр, 24 предмета |
| `backend/tests/test_teacher_detect.py` | проверка падежей/нижнего регистра в `detect_teachers` |
| `backend/tests/__init__.py` | пакет тестов |

### Изменено
| Файл | Что именно |
|---|---|
| `backend/app/models.py` | `file_hash` → `String(64)`; импорт `models_knowledge` для Alembic |
| `backend/app/config.py` | `scraper_ingest_token`, `scraper_health_url`, `admin_api_token`, `ai_teacher_context` |
| `backend/app/main.py` | подключены 4 новых роутера |
| `backend/app/routers/materials.py` | тело `create_material` вынесено в сервис (контракт не изменён) |
| `backend/app/ai_service.py` | `ask_gigachat(..., extra_instructions=None)` |
| `backend/app/routers/search.py` | досье + статьи в `/search/ai`, ключ кэша с версией досье, `asyncio.to_thread` для CPU-bound |
| `docker-compose.yml` | новый сервис `scraper` (mem_limit 512m, порт 9100), комментарий про `hf_cache` |
| `.env` | **добавлены** `SCRAPER_INGEST_TOKEN=dev-ingest-token` и закомментированный `ADMIN_API_TOKEN` (существующие ключи не тронуты) |
| `.gitignore` | добавлены артефакты бэкапа кэша HF |

### Исправленные баги (найдены при верификации)
1. `ON CONFLICT (file_sha256)` не работал с **частичным** уникальным индексом → добавлен `index_where`.
2. `gigachat` SDK 0.2.x отдаёт `content` как `[ChatContentPart]`, а не dict → ответ читался как `''` (профили/классификация молча падали в stub).
3. GigaChat возвращает ключи с **кириллическими гомоглифами** (`ai_assистant_instructions`) → добавлен ремонт имён ключей через `difflib`.
4. `mai.ru` не проходит TLS-проверку (нет корневого сертификата Минцифры) → `config_json.verify_ssl` / `SCRAPER_VERIFY_SSL`.
5. В selftest порт фикстур занимался повторно → один сервер на обе фазы.
6. Созданные на Windows файлы получали CRLF → все **новые** файлы (`scraper/`, `docs/`,
   `.clinerules`, новые модули backend) приведены к LF; существующие файлы не трогались,
   чтобы не раздувать diff.

### Новое: документация
`docs/00_INDEX.md`, `docs/01_ARCHITECTURE.md`, `docs/02_MODULES_OVERVIEW.md`,
`docs/03_CHANGELOG.md`, `docs/04_SCRAPER_SPEC.md`, `docs/05_CURRENT_STATE.md`, `.clinerules`.

## Фаза 2.5 — боевой запуск сбора реальных знаний МАИ (2026-12-10)

### 1. Разведка сайтов (из контейнера `scraper`, вежливо: 1–3 GET на домен)

| Сайт | Результат разведки |
|---|---|
| `mai-sten.online` | **200**, `charset=windows-1251`, TLS ок, JS не нужен, Cloudflare нет. Каталог `/prepods/<факультет>/` → карточки `/prepods/<ф>/<slug>/` (anchor-текст = «Фамилия Имя Отчество»). На карточке ФИО в `<big><font><b>` в порядке «Имя Отчество Фамилия», кафедра — в `<small><font>` с меткой `<b>Кафедра:</b>`, отзывы — блоки `<small>` с `<b>Автор:/Источник:/Опубликовано:</b>`, текст идёт после `</small>`. **CSS-классов у контента нет** (legacy `<center>`, `<table>`, `<noindex>`). robots.txt целевые пути разрешает. |
| `mai-sten.online/info/handbook/` | **200**, «Маёвский словарь» (22 667 символов) → `knowledge_articles` |
| `institutes.mai.ru/control/staff-304/` | **200** только с `verify_ssl: false` (нет корневого сертификата Минцифры). `article > table.data-table`: `№ | ФИО | Должность | Ученая степень | Ученое звание`; ФИО — ссылка на `mai.ru/.../ppc.php?guid=…`. **Без завершающего `/` тот же URL отдаёт страницу института, а не список преподавателей.** |
| `institutes.mai.ru/control/305_books/` | **200**, библиография (10 577 символов), **ссылок на PDF/DOC нет** → это статья, а не файлы |
| `institutes.mai.ru/control/307-staff/` | **200**, карточная вёрстка: ФИО в заголовках `h2/h3`, таблицы `data-table` нет |
| `studzona.com/teacher/univer/1199` | **200**, UTF-8, без JS/капчи: список `div.swiper-slide.block > a[href^="/teacher/"]`, карточка `h1` + `div.ks-review` (`.ks-text`, `.ks-review-meta`) |
| `professorrating.org/ru/university/137` | **403** («Forbidden») для UA проекта, `curl` и Chrome; 200 отдаётся только при UA Googlebot → **не подключаем** (UA не подделываем). Селекторы зафиксированы в `seed/sources.yaml` на будущее |

### 2. Новое

| Файл | Зачем |
|---|---|
| `scraper/fixtures/mai_sten/card_abgaryan.html` | реальная карточка mai-sten (фрагмент, UTF-8, комментарии `subscribeBegin/End` сохранены) |
| `scraper/fixtures/mai_sten/list_faculty_03.html` | реальные ссылки каталога факультета №3 |
| `scraper/fixtures/studzona/card_malik.html` | карточка studzona с отзывом |
| `scraper/fixtures/studzona/list_univer_1199.html` | список преподавателей МАИ (6 карточек) |
| `scraper/fixtures/institutes/staff304.html` | таблица преподавателей кафедры 304 (34 строки) |
| `scraper/tests/test_adapters_real_sites.py` | **16 тестов** на реальной вёрстке: двухуровневый обход, `meta_blocks`, кафедра, кэш «ссылка→ФИО», `keep_trailing_slash`, `decode_html`, год-даты, карточная вёрстка |

### 3. Изменено

| Файл | Что именно |
|---|---|
| `scraper/scraper/adapters/teacher_reviews.py` | `detail_link_regex` + `should_follow` (стартовые URL проходят всегда); кэш «карточка → ФИО из списка»; `page_teacher_selector` + `page_teacher_name_order` (`surname_last` — реверс «Имя Отчество Фамилия»); `page_department_selector` + `department_code_regex` с перебором ВСЕХ узлов (первый `<small>` на живой странице — навигация); `review_mode: meta_blocks`; `_clean_name` (снимает прозвища в скобках); `min_text_chars`; вынесен `_parse_rating` |
| `scraper/scraper/adapters/mai_official.py` | приоритет `department_code`; `department_code_regex` берёт первую не-`None` группу (нужно для `staff-(\\d{3})|(\\d{3})-staff`); `SCIENCE_DEGREE_RE` приоритетнее звания («кандидат наук» вместо «профессор»); `scan_headings` — извлечение ФИО из заголовков (карточная вёрстка 307-staff) |
| `scraper/scraper/fetching.py` | `decode_html()`: BOM → charset из заголовка → `<meta charset>` → utf-8 → **cp1251**; страница парсится из раскодированного текста (раньше при отсутствии charset в заголовке кириллица ломалась) |
| `scraper/scraper/extract/dates.py` | «только год» (`2020 г.`, `весна 2007`) → 1 января соответствующего года |
| `scraper/scraper/extract/urls.py` | `canonicalize_url(..., keep_trailing_slash=True)` — сохраняет завершающий слэш |
| `scraper/scraper/crawler.py` | `_enqueue_links()`: ссылки собираются **и с неизменённых страниц** (иначе после первого прогона новые карточки в списке не находились); `keep_trailing_slash` для стартовых URL |
| `scraper/seed/sources.yaml` | 7 боевых источников с проверенными селекторами; `prepods/03` первым (склейка с институтом №3); professorrating задокументирован как недоступный |
| `backend/tests/test_material_resolve.py` | тест полностью автономен: создаёт временного преподавателя (с прозвищем), проверяет резолв по ФИО/прозвищу, удаляет в `finally`; демо-записи «Чечиков» больше не нужны |
| `scraper/tests/test_url_canonicalize.py` | тест `keep_trailing_slash` |

### 4. Данные

* Из локальной БД удалены демо-данные `selftest`: 4 материала + 2 файла, 2 преподавателя (id 3, 5) + 3 отзыва, 1 демо-статья, 2 демо-запуска, 3 источника (`SELFTEST demo`, `SELFTEST reviews`, шаблон `example-reviews.ru`). Справочники сохранены: `institutes=12`, `departments=69`, `subjects=24`.
* Первый боевой прогон: **191 преподаватель**, **45 отзывов**, **13 статей** (`+9` словарь/гайды mai-sten, `+1` кафедра 305), 40 страниц, 12 запусков — все `status=ok`.
* Досье DeepSeek: 7 реальных преподавателей, у 2 извлечены прозвища («арчи», «светлый джедай»).
* Склейка ФИО между сайтами подтверждена: «Афонин Александр Анатольевич» (mai-sten, 3 отзыва) слит с записью кафедры 305 (`institutes.mai.ru`) — получены степень «Кандидат технических наук» и ссылка на профиль `ppc.php`.

### 5. Тесты

`docker compose exec scraper python -m pytest tests -q` → **74 passed** (было 57, добавлено 17).
`python -m tests.test_material_resolve` → OK, `python -m tests.test_teacher_detect` → OK.