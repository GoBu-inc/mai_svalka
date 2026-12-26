# 07. Фаза F.6 (48-часовой чистый пересбор, soak-мониторинг, сверка) и Трек C (завершающий ООП-рефакторинг `<= 650 L`)

**Статус:** Инженерный план · **Базовый срез:** `2026-12-26`, ветка `feature/scraper`, Alembic head `a6b7c8d9e011` · **Предшествующие фазы:** `F.1..F.5` (починка `BinarySanitizer`/`privacy_core`, цензуры/нейминга/предметов, адаптеров `github_*`/`telethon`/`yandex_disk`/`teacher_reviews`, `SubjectMatcher` и гейтов качества).

---

## 0. Порядок исполнения: почему Трек C строго предшествует Фазе F.6

```text
F.1..F.5 (фиксы логики, ПДн, адаптеров, моделей БД)
   │
   ▼
Трек C (ООП-декомпозиция всех остаточных файлов > 600 L + жёсткий Gate <= 650 L на 100% файлов)
   │
   ▼  [Full Gate: CI + live backend/scraper/ml/frontend tests + 100% <= 650 L]
F.6 (F6-1 Холодный бэкап -> F6-2 Чистка teachers/reviews/web_sources -> F6-3 Чистый сброс ->
     F6-4 48h Soak Rescrape -> F6-5 Сверка diff_old_vs_new и добор ценных карточек)
```

**Инженерное обоснование строгой последовательности `Трек C → F.6`:**
1. **Тестируемый 48-часовой прогон на финальном коде.** В 48-часовом пересборе (`F.6`) напрямую участвуют именно те модули, которые подлежат декомпозиции в Треке C: `ai_search_service.py` (`924 L`), `original_upgrade.py` (`866 L`), `extractors.py` (`771 L`), `worker_indexing.py` (`624 L`), `discovery.py` (`969 L`), `web_discovery.py` (`917 L`), `full_sync.py` (`619 L`), `tg/telethon.py` (`910 L`), `tg/harvester_sync.py` (`623 L`), `tg/harvester_media.py` (`575 L`), `adapters/mai_schedule_structure.py` (`1102 L`), `adapters/github_plan.py` (`619 L`), `adapters/mai_sveden.py` (`603 L`), а также наблюдатель `scripts/soak_monitor.py` (`1033 L`) и `scripts/soak_soft_reset.py` (`748 L`). Если провести ООП-декомпозицию *после* F.6, то 48-часовой soak-тест окажется невалидным (проверялся старый монолитный код), а новые импорты и границы сервисов останутся без длительного нагрузочного прогона.
2. **Закрытие архитектурного долга до заливки чистого каталога.** В текущем `test_w5_02_architecture_and_contracts.py` проверка `<= 650 L` охватывает только отдельные glob-списки (`worker*.py`, `repository/`, `scheduler*.py`, `github_*.py`, `harvester*.py`, часть `bot_routers/` и `frontend`), пропуская **29** production/tooling-модулей `> 650 L` (см. аудит ниже). В Треке C проверка `<= 650 L` расширяется на **100% файлов проекта**, и 48-часовой сбор стартует только после прохождения полного Gate.

---

## 1. Трек C — Завершающий ООП-рефакторинг и принудительный лимит `<= 650 L`

### 1.1. Инвентаризация всех файлов `> 550 L` на базовом срезе

По фактическому замеру строк (`feature/scraper`, до выполнения F.1..F.5) в репозитории:

- **Группа 1 — крупные файлы, закрываемые в `F.1..F.5` (пререквизит для 100% Gate `<= 650 L`):**
  - `backend/app/services/binary_sanitizer.py` (`2329 L`) — декомпозиция в пакет `services/sanitizer/` в `F.1`/`F.2`.
  - `shared/mai_common/censorship.py` (`1497 L`), `privacy_core.py` (`1439 L`), `subject_normalizer.py` (`690 L`), `naming_core.py` (`570 L`) — декомпозиция на подмодули в `shared/mai_common/{censorship,privacy,subjects,naming}/` в `F.1`–`F.3` с сохранением фасадных реэкспортов и побайтового SHA-256 паритета обёрток.
  - `scraper/scraper/__main__.py` (`1869 L`), `maintenance.py` (`1343 L`), `crawler.py` (`1181 L`), `autoheal.py` (`943 L`), `tg/discover.py` (`798 L`), `tg/pipeline.py` (`797 L`) — декомпозиция в `F.3`/`F.4`.
  - `backend/app/services/discovery_autopilot.py` (`1159 L`), `source_commands.py` (`1147 L`), `reports_service.py` (`970 L`), `materials_service.py` (`833 L`), `models_knowledge.py` (`907 L`), `llm_client.py` (`872 L`), `bot_routers/library.py` (`850 L`), `bot_routers/common.py` (`769 L`) — декомпозиция в `F.4`/`F.5`.
- **Группа 2 — целевой объём Трека C (все остаточные runtime-файлы `> 550 L`, `seeds/*.py`, `scripts/*.py` и крупный `ml_service`):** описана поимённо в таблицах ниже. Целевой бюджет каждого нового модуля — **`<= 500 L`** (жёсткий потолок — **`<= 650 L`**).
- **Группа 3 — тесты `> 650 L` (`12` тестовых файлов от `653 L` до `1270 L`, например `test_packf2_bot_parity.py`, `test_a2_incremental_applicability.py`, `test_w1_03_cache_and_quarantine.py`):** при включении `tests/` в глобальный чек `<= 650 L` разбиваются на тематические test-модули (`*_part1.py` / `*_unit.py` + `*_integration.py`) без изменения утверждений.

### 1.2. ООП-декомпозиция runtime-модулей `backend/`, `scraper/`, `ml_service/`

| Исходный файл (строк) | Проблема монолита | Целевой пакет / модули (ориентир строк) | Ключевые ООП-классы и контракты | Фасад обратной совместимости |
|---|---|---|---:|---|
| `backend/app/services/ai_search_service.py` (`924 L`) | Смешаны: DTO контекста, формирование промпта/чанков, RRF+rerank retrieval, singleflight/кэш-оркестрация, JSON и SSE-стриминг | `services/ai_search/`<br>• `models.py` (`~160 L`)<br>• `retriever.py` (`~320 L`)<br>• `responder.py` (`~280 L`)<br>• `streaming.py` (`~180 L`) | `ChunkRow`, `RagPreparedContext`; `RagRetriever` (SQL-пул, `CrossEncoder` rerank, `ConfidenceGate`); `AiSearchOrchestrator` (кэш v6, singleflight, `NO_CONFIDENT_CONTEXT_ANSWER`); `SseStreamRenderer` | `services/ai_search_service.py` (`~70 L`) реэкспортирует `handle_ai_search`, `handle_ai_search_stream`, `retrieve_rag_context`, `ChunkRow`, `RagPreparedContext` |
| `backend/app/services/original_upgrade.py` (`866 L`) | В одном файле и DB-запросы, и MinIO I/O, и `UpgradeResult`, и 350-строчная `upgrade_material_file` + rollback | `services/original_upgrade/`<br>• `models.py` (`~170 L`)<br>• `storage_ops.py` (`~210 L`)<br>• `upgrader.py` (`~320 L`)<br>• `rollback.py` (`~190 L`) | `UpgradeResult`, `FileNamePolicy`; `OriginalUpgradeStorage` (MinIO read/upload/cleanup); `OriginalUpgrader` (`upgrade_material_file`, dedup guard); `UpgradeRollbackService` | `services/original_upgrade.py` (`~60 L`) реэкспортирует `UpgradeResult`, `upgrade_material_file`, `rollback_upgraded_file`, `compute_safe_filename` |
| `backend/app/services/extractors.py` (`771 L`) | В одном файле и `ChunkPiece`/чанкинг с заголовками, и все форматные экстракторы (`PDF`, `DOCX`, `PPTX`, `XLSX`, `IPYNB`, `TEX`) | `services/extractors/`<br>• `types.py` (`~180 L`)<br>• `chunker.py` (`~280 L`)<br>• `readers.py` (`~310 L`) | `ChunkPiece`, `DocumentExtractor` (Protocol), `PdfExtractor`, `OoxmlExtractor` (`docx`/`pptx`/`xlsx`), `NotebookExtractor`, `TextChunker` (`split_text_with_meta`, `split_text`) | `services/extractors.py` (`~80 L`) реэкспортирует `KIND_*`, `ChunkPiece`, `extract_text`, `split_text`, `split_text_with_meta`, `detect_kind`, `sniff_kind` |
| `backend/app/services/legacy_pdf_backfill.py` (`636 L`) | На грани лимита (`636 L`): смешивает выборку кандидатов, MinIO-стриминг и 2 сценария пересанитизации/rollback | `services/legacy_backfill/`<br>• `models.py` (`~160 L`)<br>• `runner.py` (`~300 L`)<br>• `rollback.py` (`~180 L`) | `LegacyPdfCandidate`, `BackfillItemResult`, `RollbackItemResult`, `LegacyPdfProcessor`, `LegacyPdfRollback` | `services/legacy_pdf_backfill.py` (`~60 L`) реэкспортирует публичные функции/DTO для `seeds/backfill_b1_legacy_pdfs.py` и тестов `test_b1_*` |
| `backend/app/services/takedown_service.py` (`650 L`) | Ровно на границе `650 L` — любое добавление логики сломает лимит | `services/takedown/`<br>• `hashing.py` (`~210 L`)<br>• `matcher.py` (`~220 L`)<br>• `registry.py` (`~240 L`) | `TakedownMatch`, `TakedownBlockedError`, `PayloadHasher` (`SHA-256` + `dHash`), `TakedownMatcher`, `TakedownRegistryService` (`takedown_material_and_register_hashes`) | `services/takedown_service.py` (`~60 L`) реэкспортирует весь публичный API для `routers/admin_takedowns.py`, `reports.py`, `test_b4_*` |
| `backend/app/worker_indexing.py` (`624 L`) | Близко к лимиту (`624 L`): одна функция `_index_text` на `~540 L` с двумя транзакциями и батчингом эмбеддингов | `worker_indexing.py` (`~240 L`) + `worker_indexing_db.py` (`~260 L`) + `worker_indexing_embed.py` (`~150 L`) | `MaterialIndexWriter` (advisory lock + chunks/material UPDATE + `applicability` hook), `ChunkEmbedder` (батч `ML_SERVICE` + fallback) | `worker_indexing.py` сохраняет `_index_text(...)` и все импорты `app.worker` |
| `scraper/scraper/discovery.py` (`969 L`) | Монолит для всех типов находок: эвристики, TG-посты, внешние ссылки, GitHub API, тик планировщика | `scraper/discovery/`<br>• `filters.py` (`~230 L`)<br>• `tg_scanner.py` (`~240 L`)<br>• `github_finder.py` (`~260 L`)<br>• `orchestrator.py` (`~240 L`) | `CandidateNormalizer`, `TgPostScanner`, `ExternalLinkScanner`, `GithubRepoFinder`, `DiscoveryRunner` (`run_discovery_tick`, `apply_auto_decide`) | `scraper/discovery.py` (`~70 L`) реэкспортирует `propose_candidate`, `scan_tg_posts`, `run_github_discovery`, `run_discovery_tick` |
| `scraper/scraper/web_discovery.py` (`917 L`) | В одном файле и DDG HTML-парсер, и GitLab API, и верификация сайтов/TG-web/Я.Диска, и курсоры state | `scraper/web_discovery_pkg/`<br>• `filters.py` (`~210 L`)<br>• `search_clients.py` (`~220 L`)<br>• `verifiers.py` (`~290 L`)<br>• `runner.py` (`~230 L`) | `WebFilterPolicy`, `DdgSearchClient`, `GitlabSearchClient`, `SourceVerifier` (website / `t.me/s` / Yandex), `WebDiscoveryRunner` | `scraper/web_discovery.py` (`~70 L`) сохраняет `run_web_discovery`, `verify_*`, `strict_web_filter` |
| `scraper/scraper/full_sync.py` (`619 L`) | Нарушает модульность при расширении проверок (`_evaluate`, прогресс, этапы) | `scraper/full_sync_pkg/`<br>• `progress.py` (`~140 L`)<br>• `stages.py` (`~280 L`)<br>• `runner.py` (`~210 L`) | `FullSyncProgressStore`, `SyncStageRegistry`, `FullSyncOrchestrator` | `scraper/full_sync.py` (`~60 L`) реэкспортирует `run_full_sync`, `stage_*`, `_evaluate` |
| `scraper/scraper/tg_discovery.py` (`693 L`) | Превышает `650 L`: state/cooldown + blacklist фильтры + Telethon `contacts.Search` loop | `scraper/tg_discovery_pkg/`<br>• `filters.py` (`~240 L`)<br>• `state.py` (`~160 L`)<br>• `runner.py` (`~280 L`) | `TgChannelFilter`, `TgDiscoveryState`, `TgChannelDiscoverer` | `scraper/tg_discovery.py` (`~60 L`) реэкспортирует `run_tg_discovery`, `strict_tg_channel_filter` |
| `scraper/scraper/retro_discover.py` (`658 L`) | Превышает `650 L`: URL-экстрактор + DB-скан + GitHub README scan с ETag | `scraper/retro_discover_pkg/`<br>• `extract.py` (`~160 L`)<br>• `db_scanner.py` (`~230 L`)<br>• `readme_scanner.py` (`~270 L`) | `UrlExtractor`, `DatabaseLinkScanner`, `GithubReadmeScanner`, `RetroDiscoveryRunner` | `scraper/retro_discover.py` (`~50 L`) реэкспортирует `run_retro_discover`, `scan_database`, `scan_github_readmes` |
| `scraper/scraper/adapters/mai_schedule_structure.py` (`1102 L`) | HTML-парсер расписания, `ScheduleClient`, resolution предметов/преподавателей и 3 стратегии обхода (`structure`, `weeks`, `group_first`) | `adapters/schedule/`<br>• `models.py` (`~190 L`)<br>• `parser.py` (`~260 L`)<br>• `client.py` (`~240 L`)<br>• `syncer.py` (`~380 L`) | `GroupCode`, `Pair`, `SyncStats`, `ScheduleParser`, `ScheduleClient`, `ScheduleStructureSyncer` | `adapters/mai_schedule_structure.py` (`~70 L`) реэкспортирует `sync_schedule_*`, `parse_schedule_page`, `parse_group_code`, `ScheduleClient` |
| `scraper/scraper/adapters/github_plan.py` (`619 L`) | Крупный `build_plan` + `run_github_source` (в F.3/C растёт из-за фиксов `ADP-002`) | `adapters/github_plan.py` (`~300 L`) + `adapters/github_plan_builder.py` (`~320 L`) | `PlanEntry`, `RepoPlanBuilder`, `GithubSourceRunner` | `adapters/github_plan.py` сохраняет все публичные точки входа |
| `scraper/scraper/adapters/mai_sveden.py` (`603 L`) | 3 разных парсера/синкера в одном модуле (`staff`, `employees`, `programs`) | `adapters/sveden/`<br>• `staff.py` (`~250 L`)<br>• `employees_programs.py` (`~330 L`) | `SvedenStats`, `MaiStaffSyncer`, `SvedenEmployeesParser`, `SvedenProgramsParser` | `adapters/mai_sveden.py` (`~60 L`) реэкспортирует `sync_mai_staff`, `sync_sveden_employees`, `sync_sveden_programs` |
| `scraper/scraper/tg/telethon.py` (`910 L`) | Огромный `TelegramGateway` (~540 L) + управление сессией/прокси + интерактивный логин | `scraper/tg/gateway/`<br>• `session.py` (`~250 L`)<br>• `gateway.py` (`~450 L`)<br>• `login.py` (`~180 L`) | `SessionResolver` (file/string, lock path, proxy), `TelegramGateway` (`_rpc_lock`, FloodWait, read-only guard), `InteractiveAuthFlow` | `scraper/tg/telethon.py` (`~60 L`) реэкспортирует `TelegramGateway`, `build_client`, `Telegram*Error`, `interactive_login*` |
| `scraper/scraper/tg/harvester_sync.py` (`623 L`) | Включает сложную маршрутизацию постов/альбомов (`ADP-001`), при фиксе уйдёт за `650 L` | `scraper/tg/harvester_sync.py` (`~320 L`) + `scraper/tg/harvester_channel_loop.py` (`~300 L`) | `ChannelSyncRunner`, `MessageBatchProcessor` | `scraper/tg/harvester_sync.py` сохраняет `sync_tg_channels` |
| `scraper/scraper/tg/harvester_media.py` (`575 L`) | Скачивание и пайплайн-диспетчер документов/гайдов/фото-альбомов (будет расти при `ADP-001`) | `scraper/tg/harvester_media.py` (`~290 L`) + `scraper/tg/harvester_media_dl.py` (`~290 L`) | `TgMediaDownloader`, `TgMediaIngestHandler` | `scraper/tg/harvester_media.py` сохраняет `_process_*` и публичный API |
| `ml_service/onnx_exporter.py` (`629 L`) | Смешаны метаданные/блокировки кэша, torch-wrapper/FP32 экспорт и INT8 оркестрация | `ml_service/onnx_meta.py` (`~240 L`) + `ml_service/onnx_exporter.py` (`~390 L`) | `OnnxModelMeta`, `OnnxArtifactStore` (`flock`, staging publish), `OnnxExporter` (`--step fp32`/`int8`) | `ml_service/onnx_exporter.py` сохраняет `ensure_onnx_artifact`, `OnnxModelMeta`, `_main` |

### 1.3. Декомпозиция / архивация historical `backend/app/seeds/*.py`

Все исторические one-off/backfill-скрипты `> 550 L` и смежные миграционные утилиты не должны нарушать лимит `<= 650 L` и при этом должны оставаться запускаемыми по прежним командам `python -m app.seeds.<name>` (и импортируемыми тестами вроде `test_w2_02b_backfill_originals.py`):

| Файл `backend/app/seeds/` (строк) | Назначение | Действие в Треке C | Целевая структура (каждый модуль `<= 450 L`) |
|---|---|---|---:|
| `backfill_w2_03_naming_and_chunks.py` (`1480 L`) | Исторический бэкфилл W2-03 | Разбить на пакет с тонким CLI-фасадом | `seeds/w2_03/` (`helpers.py`, `vision_split.py`, `titles.py`, `chunks.py`, `rollback.py`) + фасад `backfill_w2_03_naming_and_chunks.py` (`~140 L`) |
| `backfill_w2_05_applicability.py` (`1187 L`) | Бэкфилл применимости W2-05 (ещё используется `--stage missing` как ручной CLI) | Разбить на пакет по этапам `origin` / `programs` / `bge` | `seeds/w2_05/` (`common.py`, `origin_stage.py`, `programs_stage.py`, `bge_stage.py`) + фасад `backfill_w2_05_applicability.py` (`~120 L`) |
| `dedup_w2_04_subjects_and_media.py` (`1156 L`) | Историческая дедупликация W2-04 | Разбить на пакет по 5 этапам | `seeds/w2_04/` (`subjects.py`, `aliases.py`, `phashes.py`, `reviews_text.py`) + фасад `dedup_w2_04_subjects_and_media.py` (`~110 L`) |
| `backfill_w2_02b_originals.py` (`883 L`) | Исторический бэкфилл оригиналов `.md` (W2-02b) | Разбить на пакет `w2_02b` (и переиспользовать чистые хелперы для `F6-5`) | `seeds/w2_02b/` (`inventory.py`, `github_batch.py`, `audit.py`) + фасад `backfill_w2_02b_originals.py` (`~130 L`) |
| `repair_w1_01b_scientist_titles.py` (`880 L`) | Исторический ремонт заголовков W1-01b | Разбить на пакет `w1_01b` | `seeds/w1_01b/` (`rules.py`, `repairer.py`, `runner.py`) + фасад `repair_w1_01b_scientist_titles.py` (`~110 L`) |
| `backfill_b1_legacy_pdfs.py` (`555 L`) | Возобновляемый CLI Трека B.1 | Оставить (уже `<= 650 L`, `555 L`) или вынести форматирование отчёта при росте | `555 L` (в бюджете) |
| `quarantine_w0_01_pii.py` (`535 L`), `sanitize_anonymous_materials.py` (`511 L`), `fix_library_quality.py` (`371 L`), `backfill_material_links.py` (`178 L`) | Исторические скрипты W0/F1; **внимание:** `quarantine_w0_01_pii.py` и `sanitize_anonymous_materials.py` имеют жёстко зашитые ID и исторические правила ПДн, но вызываются в тестах (`test_w0_01_*`) | Перенести реализацию исторических one-off (W0-01/W1-01b/W2-02b/W2-03/W2-04) в `seeds/archive/` или пакеты `seeds/w*/` с сохранением реэкспорт-обёрток `<= 150 L` в `seeds/<name>.py` | Ни один файл не превышает `550 L`, все исторические `python -m app.seeds.*` и тесты сохраняют 100% совместимость |

### 1.4. Декомпозиция `scripts/soak_monitor.py` (`1033 L`) и `scripts/soak_soft_reset.py` (`748 L`)

Оба скрипта работают на Windows-хосте **строго на stdlib Python** без зависимостей от `backend/` и `scraper/`. В Треке C они декомпозируются в пакет `scripts/soak/` (все модули `<= 450 L`):

- `scripts/soak/__init__.py` (`~15 L`)
- `scripts/soak/shell_clients.py` (`~220 L`): `DockerCli`, `run_cmd`, `compose_cmd`, `http_get`, `discover_services`, `parse_mem_mib`, `safe_print`, чтение/атомарная запись `.state/*.json` в контейнере.
- `scripts/soak/collectors.py` (`~320 L`): `MetricsCollector` (`collect_stats` + `RestartCount`/`OOMKilled`, `collect_health`, `collect_db` с расширенным `TICK_SQL_TEMPLATE`, `collect_redis`, `collect_minio`).
- `scripts/soak/log_analyzer.py` (`~220 L`): `LogClassifier` (`ERROR_PATTERNS`, `WARN_PATTERNS`, `log_signature`, `collect_logs` с дедупом и группировкой).
- `scripts/soak/report_md.py` (`~320 L`): `SoakMarkdownReporter` (сборка `soak_<ts>_summary.md` и обновление `docs/audits/soak_run_report.md` для режима `--rescrape-soak`).
- `scripts/soak/rescrape_checks.py` (`~250 L`): логика режима `--rescrape-soak` (воронка `BinarySanitizer`, `legacy` доля, качество заголовков, суммарный расход `llm_budget:*` по дням МСК, проверка алертов и отправка в TG-бот).
- `scripts/soak/soft_reset_ops.py` (`~360 L`): чистые трансформации `scheduler_state.json`, `tg_sync_checkpoint.json`, `github_mai_sync_checkpoint.json`, SQL-константы `BASELINE_SQL`/`PLAN_SQL`/`APPLY_SQL`, `SoftResetExecutor`.
- **Тонкие CLI-фасады:** `scripts/soak_monitor.py` (`~190 L`) и `scripts/soak_soft_reset.py` (`~170 L`).

### 1.5. Глобальный Gate `<= 650 L` (100% файлов проекта)

В `backend/tests/test_w5_02_architecture_and_contracts.py` добавляется тест `test_repo_100pct_module_size_budgets()`:
- Сканирует **все** `.py`, `.ts`, `.tsx`, `.sh` файлы во всех рабочих каталогах (`backend/app/`, `backend/scripts/`, `backend/tests/`, `scraper/scraper/`, `scraper/tests/`, `shared/mai_common/`, `ml_service/`, `frontend/src/`, `scripts/`, `.agents/hooks/`).
- Исключаются только автогенерируемые/сторонние каталоги (`alembic/versions/`, `node_modules/`, `.venv/`, `dist/`, `__pycache__/`, `.git/`, `backups/`).
- Порог: **`<= 650` строк** для каждого файла без исключений (`0` override-списков).

---

## 2. Фаза F.6 — Стратегия Решения A и закрытие рисков `REC-001..005`

### 2.1. Обоснование перехода от гибридного лечения (`05_rescrape_vs_local_recovery.md`) к чистому пересбору (Решение A)

В аудите `05_rescrape_vs_local_recovery.md` гибридное восстановление рекомендовалось при трёх допущениях: (а) неизвестна судьба закрытых `-100...` TG-каналов и живость Telethon-сессии, (б) жёсткое ограничение бюджета DeepSeek (`<= 4 ¥`), (в) дефицит времени (2–4 ч вместо 48 ч).

При Решении A владелец проекта снимает эти ограничения и фиксирует более сильные целевые требования:
1. **Живая Telethon-сессия подтверждена:** в `/app/.state/` присутствуют `tg_user.session` и `tg_session_string.txt` (`tg_session_source.txt`), а все 5 закрытых `-100...` чатов (`324, 325, 326, 327, 362`) и публичные каналы (`323, 415, 420, 482`) сохранены в `web_sources`.
2. **Окно 48 часов + достаточный бюджет LLM (~15–35+ ¥):** владелец поднимает дневной лимит `LLM_MAX_DAILY_YUAN` в `.env`, что позволяет заново прогнать **весь** цикл сбора, `BinarySanitizer`, `naming_core`, `SubjectMatcher` и DeepSeek Vision с нуля без унаследованного технического долга.
3. **Устранение необратимых повреждений не-PDF (`REC-003`):** для `122` `.docx`, `11` `.pptx`, `27` `.ipynb`, `13` `.tex`, `24` `.txt`, `156` `.md` (где старые оригиналы были утеряны in-place в MinIO без `legacy_storage_key`) и `375` PDF от 20–21.12 чистый пересбор на починенных адаптерах (`github_*`, `harvester_sync`, `yandex_disk`) и починенном санитайзере `F.1`/`F.2` даёт **оригинальные чистые файлы без `[скрыто]` и без ложных чёрных прямоугольников** на 100% доступных источников — плюс добирает ранее потерянные документные альбомы TG (`ADP-001`) и файлы сверх `MAX_FILES_PER_REPO = 15` (`.zip`/`.py`/`.ipynb`/`.djvu`, `ADP-002`).
4. **Чистая верификация Gate (48h Soak):** пересбор с пустого каталога проверяет в реальных условиях весь обновлённый пайплайн `F.1..F.5` + `Трек C` (дедупликацию, `BinarySanitizer`, `takedown_hashes`, `Outbox`, `material_applicability`, лимиты памяти `7680 MiB` и баланс DeepSeek).

### 2.2. Матрица закрытия рисков `REC-001..005` в Решении A

| Код риска | Суть риска из аудита `05_rescrape_vs_local_recovery.md` | Как закрывается в Фазе F.6 (Решение A) |
|---|---|---|
| **`REC-001`** (`P0`) | Утрата 663 старых бэкапов и риск автоудаления оставшихся 1 054 живых `legacy_storage_key` автосборщиком `cleanup_b2_legacy_backups` (`autoheal-deep`) | 1) **Шаг F6-1:** до любых сбросов делается холодный снапшот на хост (`C:\Backups\mai_svalka_pre_rescrape_<ts>\`: `db.dump` + все `5 391` объектов MinIO `~3.21 GiB` + `.state/`).<br>2) **Отключение старого GC до выверки:** на время пересбора и до завершения Шага F6-5 `run_legacy_backup_gc` в `autoheal-deep` отключается (`LEGACY_BACKUP_GC_ENABLED=false` / фича-флаг в `autoheal.py`), чтобы ни один новый/временный `legacy_storage_key` не исчез до аудита. |
| **`REC-002`** (`P0`) | `1 333` `telethon`-материалов (`60.2%` БД) не имеют HTTP `source_url`, а `1 316` идут из 5 закрытых `-100...` чатов с `is_active = false` | 1) **Предполётная проверка сессии:** до сброса БД запускается `tg-list-chats` и dry-run probe по всем 5 `-100...` чатам; если какой-то чат недоступен — он фиксируется **до** сброса.<br>2) **Шаг F6-2:** `web_sources` НЕ удаляются; нужные 5 закрытых `-100...` и проверенные публичные каналы переводятся в `is_active = true`, курсоры сбрасываются.<br>3) **Страховка холодным снапшотом + Шаг F6-5:** если часть сообщений в закрытых чатах была удалена авторами, `diff_old_vs_new.py --restore-missing` точечно поднимает оригинал прямо из локального `minio/`-бэкапа (предпочитая `legacy_storage_key`) и пропускает через новый пайплайн. |
| **`REC-003`** (`P1`) | Необратимая in-place порча не-PDF (`122` `.docx`, `11` `.pptx`, `27` `.ipynb`, `13` `.tex`, `24` `.txt`, `156` `.md`) с вшитым `[скрыто]` | Чистый пересбор с нуля скачивает неповреждённые оригиналы из GitHub/TG/Web заново и пропускает их через исправленный в `F.1`/`F.2` `BinarySanitizer` (без ложных замазок `strict=True`, с защитой научных терминов и графиков). Для единичных TG-документов из удалённых постов — ручной/манифестный контроль через `missing_valuable.json`. |
| **`REC-004`** (`P1`) | 58 `approved` + 6 `pending` `legacy` PDF доступны по HTTP `200` без превью + 3 осиротевших файла в `clean/` (`CAT-011`) | 1) Закрыто на уровне кода в `F.1`/`F.2` (`_BLOCKED_SANITIZATION_STATUSES` включает `'legacy'`).<br>2) В **Шаге F6-3** бакет `materials` очищается от всех старых объектов материалов (вкл. 3 осиротевших файла `3543/3609/3660` и зависшие `legacy`/`preview='none'` из `CAT-011`), после чего новый пересбор пропускает все PDF через обновлённый `BinarySanitizer` с генерацией WebP-превью. |
| **`REC-005`** (`P2`) | Отсутствует локальный ре-ингест из `legacy_storage_key` без `quarantine-raw` (причина `id=3532` `NoSuchKey`) | В **Шаге F6-5** `scripts/diff_old_vs_new.py --restore-missing` реализует чистый добор файла из локального бэкапа MinIO через стандартный HTTP-контракт `POST /internal/ingest/material` (через `quarantine-raw/` → `BinarySanitizer` → `clean/` + `preview/` + `Outbox`), полностью исключая ручные обращения к удалённым ключам. |

---

## 3. Пошаговый инженерный план Фазы F.6

### 3.1. Шаг F6-1: Предполетный холодный снапшот на хост (вне Docker-томов)

**Инварианты безопасности:**
- **Никаких** `docker compose down -v`, `docker volume rm/prune` или удаления named volumes (`pgdata`, `miniodata`, `mai_svalka_hf_cache`, `tg_staging`).
- На Windows-хосте системный `bash` в `PATH` является WSL-stub'ом, поэтому дамп и зеркалирование выполняются напрямую из PowerShell с помощью `docker compose exec` и `docker run --rm` (по схеме `scripts/backup.sh`, проверенной на DR-учениях W5-05).

**Процедура:**
1. **Предполётная проверка TG-доступа (до остановки и до сброса):**
   ```powershell
   docker compose exec -T scraper python -m scraper tg-list-chats
   ```
   Убедиться, что сессия авторизована и все целевые чаты (`323, 324, 325, 326, 327, 362, 415, 420, 482` + новые чаты владельца) видны.
2. **Остановка пишущих сервисов (при запущенных `db`, `minio`, `redis`):**
   ```powershell
   docker compose stop scraper worker worker-bulk bot backend
   ```
3. **Создание целевого каталога на хосте:**
   `C:\Backups\mai_svalka_pre_rescrape_<YYYYMMDDTHHMMSSZ>\` (подкаталоги `minio\`, `state\`). Свободного места на диске требуется минимум `~8 GiB` (размер дампа `~3.7 GiB` + запас).
4. **Дамп PostgreSQL (custom format + TOC проверка через bind-mount `/dump:ro`):**
   ```powershell
   $BACKUP_DIR = "C:\Backups\mai_svalka_pre_rescrape_$(Get-Date -Format 'yyyyMMddTHHmmssZ')"
   New-Item -ItemType Directory -Force -Path "$BACKUP_DIR\minio", "$BACKUP_DIR\state" | Out-Null

   cmd /c "docker compose exec -T db pg_dump -U forum -d forum -Fc --no-owner --no-acl > `"$BACKUP_DIR\db.dump`""
   docker run --rm -v "${BACKUP_DIR}:/dump:ro" (docker inspect -f '{{.Config.Image}}' (docker compose ps -q db)) pg_restore --list /dump/db.dump | Out-File -Encoding utf8 "$BACKUP_DIR\db.toc.txt"
   ```
   *Проверка:* `(Select-String -Path "$BACKUP_DIR\db.toc.txt" -Pattern ' TABLE ').Count -ge 35` и размер `db.dump > 100 MiB` (ожидаемо `~440 MiB`).
5. **Зеркало бакета MinIO (`~3.21 GiB`, `5 391+` объектов) через одноразовый контейнер с `--network container:<minio>`:**
   ```powershell
   $MINIO_CID = (docker compose ps -q minio).Trim()
   $MINIO_IMG = (docker inspect -f '{{.Config.Image}}' $MINIO_CID).Trim()
   $MINIO_USER = (docker compose exec -T minio printenv MINIO_ROOT_USER).Trim()
   $MINIO_PASS = (docker compose exec -T minio printenv MINIO_ROOT_PASSWORD).Trim()
   docker run --rm --network "container:$MINIO_CID" -e "MINIO_ROOT_USER=$MINIO_USER" -e "MINIO_ROOT_PASSWORD=$MINIO_PASS" `
     -v "${BACKUP_DIR}\minio:/backup-out" --entrypoint sh $MINIO_IMG -c `
     'mc --config-dir /tmp/.mc alias set local http://127.0.0.1:9000 "$MINIO_ROOT_USER" "$MINIO_ROOT_PASSWORD" >/dev/null && mc --config-dir /tmp/.mc mirror --overwrite local/materials /backup-out >/dev/null'
   ```
   *Проверка:* количество файлов в `$BACKUP_DIR\minio` совпадает со снимком `minio` (`>= 5391`, `~3.21 GiB`).
6. **Архив `.state/` (вкл. `tg_user.session`, `tg_session_string.txt`, `tg_chats.txt`, чекпоинты) + контрольные суммы `SHA256SUMS`:**
   - Скопировать/запаковать `scraper/.state` и `scraper/seed` (и `backend/.state` при наличии) в `$BACKUP_DIR\state\`.
   - В том же Linux-контейнере (либо PowerShell `Get-FileHash`) сгенерировать `$BACKUP_DIR\SHA256SUMS` для `db.dump`, `db.toc.txt`, всех файлов `minio/` и `state/` и выполнить контрольную верификацию (`sha256sum -c SHA256SUMS`).
   - Отдельная зашифрованная резервная копия допустима поверх через `scripts/backup.sh` внутри Linux-контейнера, но для быстрого шага F6-5 (`diff_old_vs_new.py`) рабочий снапшот держится готовым к чтению на `C:\Backups\...` с ограниченными ACL.

---

### 3.2. Шаг F6-2: Справочник преподавателей, отзывов и источников (`scripts/cleanup_teachers_and_reviews.py`)

**Фактическая база по результатам read-only `SELECT` на живой БД (`2 161` `teachers`, `3 219` `teacher_reviews`, `47` `web_sources`):**
- В `teachers`: `1 498` записей с `reviews_count = 0`, `18` двухсловных записей (часть — реальные преподаватели вроде `1458 Игорь Кан` (17), `1435 Екатерина Давиденко` (4), `1408 Любовь Волкова` (1), `206 Пантюх Дарья` (0), часть — падежные/бесфамильные формы `1389 Анатолий Васильевич` (97), `1656 Зои Ивановны` (39), `1518 Алексея Аркадьевича` (8), и откровенный мусор `2210 Республика Бурятия` (0), `2236 Доска Нет` (0)); `2 143` трёхсловных (включая перестановки слов как `1390 Владимир Анатольевич Вестяк` vs `1712 Вестяк Владимир Анатольевич`).
- Внешние ключи на `teachers.id`: `teacher_reviews(teacher_id)` (`CASCADE`), `subject_teachers(teacher_id)` (`CASCADE`), `group_subject_teachers(teacher_id)` (`SET NULL`), `materials(teacher_id)` (`SET NULL`), `materials(origin_teacher_id)` (`SET NULL`).
- Ограничения `teachers`: `uq_teachers_norm_dept(normalized_name, department_id)`, `uq_teachers_norm_nodept(normalized_name) WHERE department_id IS NULL`, `uq_teachers_schedule_guid`, `ck_teachers_surname_len CHECK (length(surname) >= 2)`.
- В `teacher_reviews`: `18` строк с сырыми контактами/ссылками (`11` URL/`t.me`, `14` `@handle`, `6` email, `2` телефона).

**Архитектура `scripts/cleanup_teachers_and_reviews.py` (`<= 500 L`, `--dry-run` по умолчанию, `--apply`, `--report-json`):**

1. **Безопасная склейка дублей `teachers` (`merge_teacher_pair(source_id -> target_id)`):**
   - **Подтверждённые пары + алгоритмический поиск:**
     - Явные пары: `#1389 -> #2176` (`Анатолий Васильевич` → `Вестяк Анатолий Васильевич`, оба `dept=74`), `#1390 -> #1712` (`Владимир Анатольевич Вестяк` → `Вестяк Владимир Анатольевич`, выбор `target` по приоритету: наличие корректного порядка `Ф И О` + `schedule_guid` + `official_url` + большее `reviews_count`), `#1458 -> #1816` (`Игорь Кан` → `Кан Игорь Давидович`), `#1435 -> #1728` (`Екатерина Давиденко` → `Давиденко Екатерина Валерьевна`), `#1408 -> #2177` (`Любовь Волкова` → `Волкова Любовь Васильевна`), `#206 -> #2093` (`Пантюх Дарья` → `Пантюх Дарья Витальевна`).
     - Алгоритмические правила поиска кандидатов на склейку (в `--dry-run` строят план с указанием confidence, автосклейка только для `HIGH`, `MEDIUM` — в ручное подтверждение):
       1) **Exact sorted-word-bag match:** одинаковый набор слов без учёта порядка и `ё→е` (ловит `И О Ф` vs `Ф И О`).
       2) **Unique Name+Patronymic / Name+Surname subset:** 2-словная запись полностью совпадает с `(Имя, Отчество)` или `(Имя, Фамилия)` единственного 3-словного преподавателя той же кафедры (или единственного во всей БД при `department_id IS NULL`). *Важно:* если совпадений > 1 (как `Анатолий Васильевич` — 4 преподавателя в БД: `#238, #1481, #1575, #2176`), выбор в пользу `#2176` делается только при совпадении `department_id` (`74 == 74`) или явном правиле/подтверждении.
       3) **Normalized key / initials match:** совпадение `normalized_name` (для одного человека в разных кафедрах, обходящее `uq_teachers_norm_dept`).
   - **Транзакционный порядок переноса при склейке `src_id -> dst_id`:**
     1) Перенос отзывов: `UPDATE teacher_reviews SET teacher_id = :dst WHERE teacher_id = :src AND NOT EXISTS (SELECT 1 FROM teacher_reviews d WHERE d.teacher_id = :dst AND d.review_hash = teacher_reviews.review_hash)` (и проверка нормализованного `raw_text`, чтобы не плодить дубли; конфликтующие дубликаты удаляются).
     2) Перенос связей предметов (`subject_teachers`): `INSERT INTO subject_teachers (subject_id, teacher_id, ...) SELECT ... ON CONFLICT DO NOTHING`, затем `DELETE FROM subject_teachers WHERE teacher_id = :src`.
     3) Перенос расписания (`group_subject_teachers`): обработка составного уникального индекса (перенос только отсутствующих комбинаций `(group_id, subject_id)`, удаление дублей `src`, `UPDATE` остальных).
     4) Перенос `materials.teacher_id` и `materials.origin_teacher_id` (`src -> dst`, хотя перед F.6 материалы обнуляются).
     5) Обогащение профиля `dst`: объединение `teachers.aliases` (добавление `src.full_name` и его `aliases` в JSONB без дублей), объединение `subjects_json`, заполнение пустых `department_id`, `academic_degree`, `official_url`, `schedule_guid`, `bio_raw` из `src` (при условии отсутствия коллизии `uq_teachers_norm_dept`).
     6) Удаление `src` из `teachers` и пересчёт `reviews_count` + `reviews_hash` у `dst` по SQL из `teachers_repo.refresh_review_stats`.
2. **Фильтрация и удаление не-преподавательского мусора:**
   - Детектор мусора:
     - Географические/служебные/стоп-слова (`республика|область|край|доска|нет|неизвестно|кафедра|институт|университет|отсутствует|админ|студент|тест|не указан`), цифры в имени, 1-словные записи без кафедры.
     - Падежные обломки без фамилии (`Зои Ивановны`, `Алексея Аркадьевича`).
   - **Жёсткий предохранитель:** записи с `reviews_count = 0` и `department_id IS NULL` из стоп-листа (`#2210 Республика Бурятия`, `#2236 Доска Нет`) помечаются к удалению; любые записи с `reviews_count > 0` (`#1656 Зои Ивановны` = 39 отзывов, `#1518 Алексея Аркадьевича` = 8 отзывов) в авто-режиме **НЕ удаляются**, а выводятся в `--dry-run` отчёт для указания целевого `target_id` через `--merge-map` (или явного `--delete-ids`).
3. **Маскирование сырых контактов в `teacher_reviews.raw_text`:**
   - Прогон всех `3 219` строк через `mai_common.privacy_core.mask_public_contacts(raw_text, strict=True)`.
   - Пересчёт `review_hash` (или сохранение уникальности `(teacher_id, norm_text)` — при совпадении замаскированного текста с уже имеющимся отзывом у того же `teacher_id` дубликат удаляется) и массовый пересчёт `teachers.reviews_count` / `teachers.reviews_hash`.
   - Логирование строго по `review_id` и типу паттерна (`url`/`handle`/`email`/`phone`), **без вывода сырых ПДн в stdout или отчёт**.
4. **Подготовка `web_sources` (`47` строк в БД + новые каналы владельца):**
   - Сохранение всех актуальных сайтов (`mai_official`, `universal`, `github_mai`, `teacher_reviews`, `wiki_guide`).
   - Включение TG-источников: установка `is_active = true` для 5 закрытых чатов `-100...` (`324, 325, 326, 327, 362`), проверенных публичных каналов (`323, 415, 420, 482`) и новых каналов владельца (загружаемых опционально из `--extra-tg-sources`).
   - **Явная защита от мусора и тестовых заглушек:** `509` (`@mai_test`, `tg_chat_id=1234567890`), `91` (`SELFTEST demo site`), `92` (`SELFTEST reviews`), а также `401`/`419` (или персональные чаты `421`/`422` до явного `--activate-ids`) остаются `is_active = false`.
   - Сброс курсоров всех активных источников: `last_message_id = NULL`, `last_sync_at = NULL`, `last_crawled_at = NULL`, `last_new_item_at = NULL`, `etag = NULL`, `last_modified = NULL`, `empty_runs_count = 0`, `last_status = NULL`, `last_error = NULL`, `run_requested_at = now()`.

---

### 3.3. Шаг F6-3: Чистый сброс материалов и чекпоинтов (`scripts/clean_rescrape_reset.py`)

**Точный аудит всех `35` таблиц БД (подтверждено `SELECT` из `pg_tables`):**

| Режим | Таблицы | Детали и обоснование |
|---|---|---|
| **Сохраняются целиком (`20` — `19` текущих + `tg_dialog_candidates` из M2)** | `alembic_version`, `institutes`, `departments`, `subjects`, `subject_aliases`, `subject_redirects`, `study_programs`, `study_program_subjects`, `study_groups`, `group_subject_teachers`, `subject_teachers`, `teachers`, `teacher_reviews`, `web_sources`, `tg_dialog_candidates`, `knowledge_articles`, `takedown_hashes`, `anonymous_users`, `anon_profiles`, `upload_prefs` | Структура МАИ (`W2-05`), очищенные на Шаге F6-2 преподаватели/отзывы/источники, список групповых TG-кандидатов из M2, база знаний wiki, реестр takedown-запретов (`B.4`) и профили/предпочтения пользователей. |
| **Сохраняются с точечной фильтрацией/сбросом курсоров (`3`)** | `anon_favorites` (`DELETE WHERE entity_type = 'material'`), `user_reports` (`DELETE WHERE kind = 'material_report' OR material_id IS NOT NULL`, сохраняя `bug_report` с `material_id IS NULL`), `tracked_repositories` (`UPDATE SET last_commit_sha=NULL, etag=NULL, last_status='pending', last_error=NULL, files_total=0, files_ingested=0, pending_files_count=0, last_crawled_at=NULL` — сохраняя seed/approved репо из M2!) | Избранное по преподавателям/группам/предметам, баг-репорты платформы и реестр GitHub/GitLab репозиториев выживают; курсоры обхода и ссылки на удаляемые материалы сбрасываются. |
| **Очищаются полностью (`15` — `TRUNCATE ... RESTART IDENTITY CASCADE`)** | `document_chunks`, `material_files`, `material_phashes`, `material_applicability`, `materials`, `scraped_items_queue`, `telegram_messages`, `crawl_runs`, `crawled_pages`, `discovered_sources`, `votes`, `outbox_events`, `threads`, `posts` *(0 строк)* | Полный чистый сброс каталога, векторов, очереди скрапера, логов краулера, открытых/выполненных задач Outbox и голосований. *(Опция `--keep-rejected-discovered` позволяет при желании сохранить ручной чёрный список `discovered_sources WHERE status = 'rejected'`, но по умолчанию в чистом пересборе очищается полностью).* |

**Операции вне PostgreSQL в `clean_rescrape_reset.py` (строго после подтверждения наличия валидного бэкапа Шага F6-1!):**
1. **MinIO (`materials`):** удаление всех объектов материалов и превью под префиксами `clean/`, `quarantine-raw/`, `preview/`, а также корневых UUID-объектов (`^[0-9a-f]{32}/`), с сохранением системных/баг-репортных ключей (`report-attachments/` для выживших `bug_report`, если есть). Проверка `objects_left == 0` для префиксов материалов.
2. **Redis (`redis` + `redis-cache`):**
   - В `redis-cache` (`6380→6379`): `FLUSHDB` (полный сброс `ai_answer:v6:*`, версий каталога/профилей, `mv:*`).
   - В `redis` (`6379`): `DEL celery high bulk`, очистка `rl:*` / `singleflight:*` — **без** удаления `llm_budget:*` (дневной учёт уже потраченного за текущие сутки сохраняется).
3. **`scraper/.state/`:**
   - **ЖЁСТКО СОХРАНЯЮТСЯ:** `tg_user.session`, `tg_session_string.txt`, `tg_session_source.txt`, `tg_chats.txt`, директория `backup_before_reset/`.
   - **Сбрасываются / очищаются:** `tg_sync_checkpoint.json` (либо удаляется, либо `last_msg_id=0` и чистые дедуп-списки — в чистом пересборе именно **очистка дедупа**!), `github_mai_sync_checkpoint.json` (`done_repos=[]`), `github_mai_priority_checkpoint.json`, `github_photos_checkpoint.json`, `tg_photos_checkpoint.json`, `retro_discover_etags.json` (`{}`), `image_hashes.json`, `scheduler_state.json` (очистка `github_repo_shas`, интервалов и прогресса; сохранение активного `tg_discovery_cooldown_until`, если он ещё в будущем!), временные `*.log`, старые `soak_backup_*` (после попадания в F6-1).
4. **Preflight-чек `.env` (выполняет сам владелец до старта F6-4):**
   - Проверка наличия `DEEPSEEK_API_KEY`, `TG_API_ID`, `TG_API_HASH`.
   - Подъём суточных квот в `.env`: в коде `backend/app/config.py` и `scraper/scraper/settings.py` используются переменные `LLM_MAX_DAILY_YUAN` (дефолт `4.0`, владелец поднимает до `20.0`–`40.0` под 48h бюджет ~15–35+ ¥; также проверить алиас/связанные лимиты `LLM_MAX_CALLS_PER_DAY`, `VISION_MAX_CALLS_PER_DAY`, при наличии в конфиге `DEEPSEEK_DAILY_BUDGET_YUAN` — синхронизировать), и отключение старого GC на время прогона (`LEGACY_BACKUP_GC_ENABLED=false`).
   - Подхват новых env строго через: `docker compose up -d --no-build backend worker worker-bulk scraper bot`.

---

### 3.4. Шаг F6-4: Автономный 48-часовой мониторинг (`scripts/soak_monitor.py --rescrape-soak`)

После Трека C (`scripts/soak/`) добавляется флаг `--rescrape-soak` (рекомендуемый запуск на 48 ч: `python scripts/soak_monitor.py --rescrape-soak --duration-minutes 2880 --interval-minutes 10`).

**Конкретные доработки наблюдателя (`scripts/soak/rescrape_checks.py` + `collectors.py` + `report_md.py`):**
1. **Контейнеры и OOM/рестарты:** помимо `docker stats --no-stream` (`ram_mib`, `cpu_pct`, `pids`), каждый тик проверяется `docker inspect --format '{{.RestartCount}}|{{.State.OOMKilled}}'` по всем 12 сервисам (`backend`, `worker`, `worker-bulk`, `ml-service`, `bot`, `scraper`, `frontend`, `db`, `pgbouncer`, `redis`, `redis-cache`, `minio`).
2. **Воронка `scraped_items_queue` и `materials`:**
   - `scraped_items_queue` по `moderation_status` и по адаптерам (`telethon`, `github_mai`, `universal`, `yandex_disk`, `teacher_reviews`).
   - `materials` по `moderation_status` (`approved`/`pending`/`rejected`) и `status` (`ready`/`processing`/`failed`/`pending`), число `chunk_count = 0` среди `approved`, `outbox_events` (`pending`/`claimed`/`dead`), застрявшие `processing > 15 мин`.
3. **Телеметрия `BinarySanitizer` (контроль `OWN-01`/`OWN-02` в реальном времени):**
   - Распределение `material_files.sanitization_status` (`clean`, `skipped_official`, `legacy`, `quarantined`).
   - Доля файлов с редакциями (`;red>0` в `indexing_notice_code`/`moderation_note` или теге) и среднее число редакций на файл — **защита от возврата массовых ложных замазок** (порог предупреждения: доля `redacted > 65%` или доля `legacy > 10%`).
4. **Качество заголовков и метаданных:**
   - Расширенный SQL-срез `needs_rename` (вкл. `titlepage`, `Add your files`, `/guillemotleft.cyr`, `Описание изображения (DeepSeek Vision)`, голые `Конспект`/`Лабораторная работа`, `CamelCase`-ФИО без пробела), доля `subject_id IS NULL` / `subject_id = 24` и `origin_institute_id IS NULL`.
5. **Учёт расхода `llm_budget:*` на многодневном горизонте (48 часов = 2–3 календарных дня МСК):**
   - При сбросе ключей `llm_budget:{YYYY-MM-DD}:*` в `00:00 МСК` наблюдатель аккумулирует `max_daily_yuan` за каждый уникальный `day_msk` прогона, считая суммарный расход за все 48 часов в юанях (`¥`) и рублях (`~10–13 ₽/¥` или настраиваемый курс `--yuan-to-rub`), отдельно по `text_calls`, `vision_calls`, `live_*`.
6. **Отчётность и TG-алерты:**
   - На каждом тике перезаписывается живой отчёт `docs/audits/soak_run_report.md` (помимо raw JSONL в `docs/soak_logs/`).
   - Опциональный алертинг в Telegram администратору (читает `TELEGRAM_BOT_TOKEN` и `TG_ADMIN_CHAT_ID` из `.env` или env-переменных, с анти-спам cooldown `>= 30 мин` на сигнатуру) при событиях:
     - `OOMKilled == true` или рост `RestartCount` любого контейнера;
     - `backend /health/ready != 200` или `scraper /health` `last_tick` не двигался `>= 15 мин` (`pipeline.lock`/`telegram.lock` застрял > 45 мин);
     - `outbox_events` `dead > 0` или `materials failed > 10`;
     - исчерпание суточной квоты DeepSeek (`>= 85%` и `>= 100%` от `LLM_MAX_DAILY_YUAN`);
     - всплеск аномалий `BinarySanitizer` (`legacy > 10%`) или `AuthKeyDuplicated` в логах `scraper`.

---

### 3.5. Шаг F6-5: Пост-прогонная сверка со старым снапшотом (`scripts/diff_old_vs_new.py`)

**Инвариант:** Основная рабочая БД `forum` в режиме сверки открывается строго read-only; старый дамп `db.dump` разворачивается во **временную изолированную БД `mai_old_snapshot`** (на том же инстансе PG через `createdb` + `pg_restore`, с удалением временной БД по `--cleanup-snapshot` или после завершения).

**1. Иерархия сопоставления `old` (`mai_old_snapshot`) ↔ `new` (`forum`):**

| Приоритет | Ключ сопоставления | Таблицы / поля | Назначение |
|---:|---|---|---|
| `1` | **Точный `file_sha256`** | `material_files.file_hash` (и `legacy` hash, если доступен из манифеста) | Точное совпадение оригиналов (PDF, `.docx`, `.md`, без перекодирования) |
| `2` | **Визуальный `dHash`** | `material_phashes.phash_hex` (7-band `b0..b6`, расстояние Хэмминга `<= 4`) | Скан/PDF/фото, пересобранные санитайзером в новом качестве/формате |
| `3` | **Telegram-координаты** | `scraped_items_queue.payload_json ->> 'tg_chat_id'`, `'tg_message_id'` | Точный матч постов TG-каналов (независимо от пережатия файла санитайзером!) |
| `4` | **Канонический `source_url` / `file_url`** | `scraped_items_queue.url`, `file_url` (нормализованный URL без query/trailing slash) | Точный матч GitHub / Web / Я.Диск материалов |
| `5` | **Нормализованный `(title + subject)`** | `lower(yo->e(title))` + `subjects.canonical_name` (токенный Jaccard `>= 0.85` внутри одного предмета) | Страховочный матч переименованных карточек |

**2. Два обязательных отчёта сверки:**
- **Отчёт 1 — Контроль отсева мусора (0 утечек):** проверка всех **`583` старых `rejected`** и **`79` карточек Корзины C** (по списку ID из аудита `04`/`05` и маркерам `1186`, `titlepage`, `Add your files`, `prepods_308_gridin.jpg`, ведомостей). Если хотя бы одна карточка из старого `rejected` или Корзины C попала в новый `approved`, скрипт помечает её как `CRITICAL: leaked_junk` с причиной (`sha256`/`dhash`/`tg_id`/`url`) для немедленного отклонения и при необходимости внесения в `takedown_hashes`.
- **Отчёт 2 — Поиск недостающих ценных материалов (`missing_valuable.json`):** среди всех старых `approved` за вычетом Корзины C (`2 187 - 79 = 2 108`) определяются карточки, не сматченные ни одним из 5 уровней в новой БД. Для каждой сохраняется запись в `missing_valuable.json`:
  `old_material_id`, `title`, `subject_name`, `type`, `adapter_name`, `tg_chat_id`, `tg_message_id`, `source_url`, `old_storage_key`, `old_legacy_storage_key`, `resolved_backup_relpath` (приоритет выбора локального файла в бэкапе: **сначала `old_legacy_storage_key`**, если файл существует в `$BACKUP_DIR\minio\` и `size > 100`, иначе `old_storage_key`), `has_dark_rect_or_redacted_warning`.

**3. Однокомандный добор из локального MinIO-бэкапа:**
```powershell
python scripts/diff_old_vs_new.py --restore-missing `
  --manifest missing_valuable.json `
  --backup-dir C:\Backups\mai_svalka_pre_rescrape_<ts> `
  --ids 101,205,314
```
- **Механизм добора (закрывает `REC-005`):** скрипт НЕ пишет напрямую в MinIO/таблицы в обход пайплайна. Он читает локальный файл из `$BACKUP_DIR\minio\<resolved_backup_relpath>` и отправляет его через штатный HTTP `POST /internal/ingest/material` (`X-Ingest-Token`, `quarantine_raw=1`, `is_anonymous_source=1` для студенческих материалов) с исходными метаданными (очищенными от старых сломанных тегов). Таким образом каждый добранный материал проходит все актуальные барьеры `F.1..F.5`: `takedown_hashes`, `BinarySanitizer`, генерацию WebP-превью, `naming_core`, `SubjectMatcher`, индексацию `worker` и `Outbox`.
- **Завершение цикла:** только после того, как отчёты `diff_old_vs_new.py` подтвердили `leaked_junk == 0` и завершён добор по `missing_valuable.json`, владелец включает обратно `LEGACY_BACKUP_GC_ENABLED=true` и удаляет временную БД `mai_old_snapshot`. Холодный бэкап `C:\Backups\mai_svalka_pre_rescrape_<ts>` хранится дополнительно минимум 14–30 дней.

---

## 4. План тестирования для Трека C и Фазы F.6

| Область проверки | Тестовый модуль | Режим / условия | Что проверяется (конкретные инварианты) |
|---|---|---|---|
| **Трек C: `<= 650 L` на 100% файлов** | `backend/tests/test_w5_02_architecture_and_contracts.py` (`test_repo_100pct_module_size_budgets`) | Автономный CI (0 БД/сети) | Все `.py`, `.ts`, `.tsx`, `.sh` в `backend/`, `scraper/`, `shared/`, `ml_service/`, `frontend/src/`, `scripts/`, `.agents/hooks/` строго `<= 650` строк; сохранение AST-чистоты 21 роутера и `100%` `response_model` OpenAPI |
| **Трек C: эквивалентность фасадов ООП-пакетов** | `backend/tests/test_track_c_facades.py` + `scraper/tests/test_track_c_facades.py` + существующие `test_w3_02_*`, `test_extractors.py`, `test_w2_02b_*`, `test_b1_*`, `test_b4_*`, `test_ml_onnx_parity.py` | Автономный CI + live ML/backend | Обратная совместимость импортов всех декомпозированных модулей (`ai_search_service`, `original_upgrade`, `extractors`, `legacy_pdf_backfill`, `takedown_service`, `worker_indexing`, `discovery`, `web_discovery`, `full_sync`, `tg_discovery`, `retro_discover`, `mai_schedule_structure`, `github_plan`, `mai_sveden`, `tg/telethon`, `harvester_*`, `onnx_exporter`, `seeds/*`) |
| **F6-2: `cleanup_teachers_and_reviews.py`** | `backend/tests/test_f6_cleanup_teachers_reviews.py` | Unit + синтетическая SQLite/PG-схема (`0` мутаций боевой БД) | 1) `--dry-run` не делает `UPDATE`/`DELETE` и находит дубли `#1389->#2176`, `#1390->#1712`, `sorted-word-bag`, `First+Patronymic`;<br>2) merge переносит `teacher_reviews`, `subject_teachers`, `group_subject_teachers` без `IntegrityError` (`uq_teachers_norm_dept`, `review_hash`), объединяет `aliases`, пересчитывает `reviews_count`/`reviews_hash`;<br>3) мусор с `reviews_count == 0` удаляется, а записи с `reviews_count > 0` (`Зои Ивановны`) защищены от silent-delete;<br>4) `mask_public_contacts` маскирует URL/`@`/email/телефоны в `raw_text` без утечки ПДн в логи;<br>5) `@mai_test` (`509`) и `SELFTEST*` (`91, 92`) НЕ активируются |
| **F6-3: `clean_rescrape_reset.py`** | `backend/tests/test_f6_clean_rescrape_reset.py` | Unit + mock Docker/MinIO/Redis + tmp `.state/` | 1) `--dry-run` ничего не мутирует;<br>2) проверка белого списка `18` сохраняемых таблиц и фильтрации `anon_favorites`/`user_reports`;<br>3) блокировка `--apply`, если не передан существующий проверенный `--backup-dir` с валидным `SHA256SUMS` и `db.dump`;<br>4) `.state/tg_user.session`, `tg_session_string.txt`, `tg_chats.txt` **не трогаются**, тогда как `tg_sync_checkpoint.json` и `github_mai_sync_checkpoint.json` сбрасываются;<br>5) `llm_budget:*` в `redis` сохраняются, `redis-cache` очищается |
| **F6-4: `scripts/soak/*` (`--rescrape-soak`)** | `backend/tests/test_f6_soak_monitor.py` | Unit (stdlib, без Docker) | 1) Корректный парсинг `docker stats`, `RestartCount`/`OOMKilled` и логов с сигнатурами;<br>2) корректный многодневный подсчёт расхода `llm_budget:*` через границу `00:00 МСК` (48h прогон);<br>3) срабатывание триггеров алертов (`BinarySanitizer` `legacy > 10%`, `redacted > 65%`, `stale tick >= 15m`, `budget >= 85%`) и дедуп/cooldown уведомлений;<br>4) генерация `docs/audits/soak_run_report.md` в UTF-8 без BOM (`CR=0`) |
| **F6-5: `diff_old_vs_new.py`** | `backend/tests/test_f6_diff_old_vs_new.py` | Unit + синтетические old/new дампы + mock HTTP ingest | 1) Все 5 уровней матчинга (`sha256`, `dhash`, `tg_chat_id+tg_message_id`, `source_url`, `title+subject`);<br>2) детектор утечки старых `rejected` / Корзины C в новый `approved`;<br>3) генерация `missing_valuable.json` с приоритетом `old_legacy_storage_key > old_storage_key`;<br>4) `--restore-missing --ids ...` читает локальный файл бэкапа и вызывает `POST /internal/ingest/material` (не записывая напрямую в таблицы БД/MinIO) |

### Критерии приёмки перед закрытием Трека C и Фазы F.6
1. **Gate после Трека C (до старта F.6):** `100%` модулей проекта `<= 650 L`, `pytest` (`backend` + `scraper` + `ml_service`), `npm run test:pow/sse/preview` + `tsc && vite build`, `test_w5_02_architecture_and_contracts.py` — все зелёные.
2. **Gate после Шага F6-4 (48h Soak):** `0` `OOMKilled`, `0` необработанных `Traceback`/`AuthKeyDuplicated`, `0` `approved` карточек со статусом `failed` или `chunk_count=0` (кроме допустимых неиндексируемых `.zip`/`.doc` при наличии, если политика их разрешает), `0` открытых `'legacy'` PDF в публичном доступе (`HTTP 403/451`), доля ложных замазок по контрольной выборке 50 PDF `< 5%`.
3. **Gate после Шага F6-5 (`diff_old_vs_new.py`):** `leaked_junk == 0`, все критичные записи `missing_valuable.json` разобраны/восстановлены, `run_legacy_backup_gc` возвращён в штатный режим.
