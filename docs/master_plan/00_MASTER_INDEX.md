# Мастер-план исправлений, редизайна, ООП-декомпозиции и чистого пересбора базы (`00_MASTER_INDEX.md`)

**Дата проектирования:** 2026-12-26 · **Базовый срез:** ветка `feature/scraper`, Alembic head `a6b7c8d9e011` (`PostgreSQL 16.16`, `pgvector 1.0.0`, 12 активных dev-сервисов `7680 MiB <= 7.6 GiB` WSL) · **Статус:** утверждённая инженерная архитектура (режим проектирования — strict read-only по коду и БД).

---

## 1. Карта документов мастер-плана (`docs/master_plan/`)

| Документ | Область и содержание | Объём покрытия |
|---|---|---|
| [`00_MASTER_INDEX.md`](./00_MASTER_INDEX.md) | Архитектура и граф фаз, стратегия ООП-декомпозиции, сводный план миграций Alembic (`M1`, `M2`), реестр всех файлов `> 550 L`, Quality Gates | Сводный оркестрационный индекс |
| [`01_TRACEABILITY_MATRIX_240.md`](./01_TRACEABILITY_MATRIX_240.md) | Сквозная матрица трассировки всех `240` находок (`85 + 49 + 61 + 45`), `OWN-01..06`, `BOT-OWN-01..09`, Решений `A/B` и Трека C | `240 / 240` (`0` пропущенных) |
| [`02_PHASE_F1_BACKEND_SECURITY_DB_INFRA.md`](./02_PHASE_F1_BACKEND_SECURITY_DB_INFRA.md) | Backend Core, Auth/TMA, input safety, транзакционные границы, `Range/206` и `downloads`, Workers/Outbox, `ml-service`, гибридный поиск HNSW со скоупом, миграция `M1`, Caddy/PgBouncer/Redis ACL/CI/DR | `85` находок Аудита 1A (вкл. стыки F.2/F.4/F.5) |
| [`03_PHASE_F2_PII_SANITIZER_NAMING_SUBJECTS_GATE.md`](./03_PHASE_F2_PII_SANITIZER_NAMING_SUBJECTS_GATE.md) | ООП-декомпозиция и реформа `BinarySanitizer` + `privacy_core` (`OWN-01`/`OWN-02`), `censorship`, `naming_core`/`title_quality`, 2-ступенчатый `SubjectMatcher` top-K (`74.7 КБ → ~500 Б`), жёсткий анти-мусорный гейт | `OWN-01..06`, `PII-*`, `CAT-*`, `CORE-103/105/106/220`, `PEN-005`, `SCR-002/004/006/010` |
| [`04_PHASE_F3_SCRAPER_ADAPTERS_ADMIN_SOURCES.md`](./04_PHASE_F3_SCRAPER_ADAPTERS_ADMIN_SOURCES.md) | Ядро `scraper` (`SCR-001..011`), адаптеры GitHub/GitLab, TG-альбомы, Я.Диск/GDrive, `teacher_reviews`, миграция `M2`, **Решение B («Центр источников» в `/admin`)** с импортом групповых TG-диалогов | `SCR-001..011`, `ADP-001..010`, `CAT-006/012`, `REC-001`, `PII-004`, `Решение B` |
| [`05_PHASE_F4_FRONTEND_UX_LAYOUT.md`](./05_PHASE_F4_FRONTEND_UX_LAYOUT.md) | Безопасность TMA/blob, контракты TS↔Pydantic, история `PUSH`/`POP`, SSE `/ai` state machine, PDF `Range/206` + `MarkdownDocView`, геометрия `360–1440px`, WCAG AA `--ink-dim`, мягкий онбординг, `Курс (1–6)`, `Ctrl+K` | `61 / 61` находок Аудита 2 (`FE-API-*`, `FE-UI-*`, `VIS-*`, `UX-*`, `CFE-*`) |
| [`06_PHASE_F5_TGBOT_TMA_REDESIGN.md`](./06_PHASE_F5_TGBOT_TMA_REDESIGN.md) | `common.router` (`cb:menu`), `StateFilter("*")`, `Middlewares`/`ErrorBoundary`, защита `384m`/`128m tmpfs` (`Semaphore(2)`, `file_id`, `SpooledTemporaryFile`, альбомы PDF), `STUDENT DUMP`, 2-рядная Reply, **Smart Omnibox `0¥`**, `md_to_tg_html` v2 (LaTeX→Unicode), Inline `@bot`, мост `upload_prefs` + TMA | `45 / 45` находок Аудита 3 + `BOT-OWN-01..09` + `CORE-211..217` |
| [`07_PHASE_F6_RESCRAPE_SOAK_AND_TRACK_C_OOP.md`](./07_PHASE_F6_RESCRAPE_SOAK_AND_TRACK_C_OOP.md) | **Трек C** (ООП-декомпозиция всех остаточных файлов `> 550 L` + 100% Gate `<= 650 L`) и **Фаза F.6 (Решение A)**: холодный снапшот БД+MinIO → чистка `teachers`/`teacher_reviews`/`web_sources` → чистый сброс → 48-часовой сбор с `soak_monitor.py` → `diff_old_vs_new.py` | `REC-001..005`, `Решение A`, `Трек C`, `soak_monitor`, `diff_old_vs_new` |

---

## 2. Граф выполнения фаз и решение по размещению ООП-декомпозиции

### 2.1. Оптимальная последовательность (`F.1 → F.2 → F.3 → (F.4 || F.5) → Трек C → F.6`)

```text
  [F.1: Backend Core, Security, DB HNSW/M1, Workers, ML-Service, Infra]
          │
          ▼
  [F.2: ПДн BinarySanitizer + privacy_core, Цензура, Нейминг, SubjectMatcher, Гейт]
          │
          ▼
  [F.3: Ядро Scraper, Адаптеры, M2 + «Центр источников» /admin + TG-импорт диалогов]
          │
          ├──────────────────────────┐
          ▼                          ▼
  [F.4: Frontend, UX, Вёрстка]  [F.5: Telegram-бот STUDENT DUMP + TMA мост]
          │                          │
          └──────────┬───────────────┘
                     ▼
  [Трек C: Остаточная ООП-декомпозиция >600 L + 100% Gate <= 650 L + Полный CI/E2E Gate]
                     │
                     ▼  (Владелец настраивает учебные TG-чаты в /admin и лимит LLM_MAX_DAILY_YUAN)
  [F.6 (Решение A): Холодный бэкап -> Чистка teachers/reviews -> Сброс -> 48h Soak -> diff_old_vs_new]
```

**Почему именно этот порядок исключает повторную работу и конфликты:**
1. **`F.1` идёт строго первой**, потому что задаёт фундамент транзакционных границ (`AsyncSession`), ASGI-безопасности, контрактов API (`MaterialListOut.description`, `Accept-Ranges: bytes` / `206`, `X-TG-User-Id -> 422`, `bot_state -> 503`, `SameSite=None`, `upload_prefs` canonical `owner_key`) и производительных планов БД (`M1`, HNSW со скоупом `iterative_scan`, `ANALYZE`).
2. **`F.2` идёт второй (до `F.3` и до `F.6`)**, потому что меняет алгоритмическое ядро (`shared/mai_common/*`, `BinarySanitizer`, `naming_core`, `SubjectMatcher`, `VISION_SYSTEM`), от которого зависят и адаптеры `F.3` (`censor_gate`, `material_naming`, `SubjectMatcher`), и барьеры отдачи в `F.4`/`F.5` (`legacy` PDF `PII-004`).
3. **`F.3` идёт третьей**, объединяя ремонт ядра/адаптеров скрапера, миграцию `M2` (включающую `materials.source_url`, `material_files.telegram_file_id` для F.5 и таблицы Центра источников) и полную сквозную реализацию «Центра источников» (Backend + Scraper + Admin UI).
4. **`F.4` (Frontend) и `F.5` (Telegram-бот) выполняются параллельно после `F.1–F.3`**: к этому моменту контракты бэкенда (`M1`, `M2`, `Range/206`, `MaterialListOut.description`, `upload_prefs`, `telegram_file_id`, `structure/groups offset`, `legacy`-блок) уже зафиксированы. Единственная общая точка на фронте (`AdminPage`/`ScraperQuotasTab` в `F.3` vs кэш вкладок `F.4`) разведена по отдельным компонентам (`adminTabCache.ts` и `SourceCenter*`).
5. **Критическое архитектурное решение по ООП-декомпозиции (`<= 650 L`) — двухуровневая стратегия:**
   - **Уровень 1 (внутри `F.1`–`F.5`, «Structural First»):** все крупные модули, которые и так подвергаются глубокому переписыванию в рамках своих фаз (иначе правки сломают лимит `650 L` или заставят переписывать монолит дважды), декомпозируются на ООП-классы и пакеты **сразу внутри соответствующей фазы**:
     * **F.1:** `reports_service.py` (`970 L`), `discovery_autopilot.py` (`1159 L`), `source_commands.py` (`1147 L` + вынос `shared/mai_common/ssrf_core.py`), `llm_client.py` (`872 L`), `materials_service.py` (`833 L`) + `materials.py` (`634 L`).
     * **F.2:** `binary_sanitizer.py` (`2329 L`), `privacy_core.py` (`1439 L`), `censorship.py` (`1497 L`), `subject_normalizer.py` (`690 L`), `extractors.py` (`771 L` -> вынос `text_quality_guard.py` / подготовка к Треку C).
     * **F.3:** `scraper/__main__.py` (`1869 L`), `maintenance.py` (`1343 L`), `crawler.py` (`1181 L`), `autoheal.py` (`943 L`), `tg/discover.py` (`798 L`), `tg/pipeline.py` (`797 L`), `models_knowledge.py` (`907 L`).
     * **F.4:** `pow.ts` (`639 L`), `UploadPage.tsx` (`630 L`), `AiAssistantPage.tsx` (`617 L`).
     * **F.5:** `bot_routers/library.py` (`850 L`), `bot_routers/common.py` (`769 L`).
   - **Уровень 2 (`Трек C` — строго ДО `F.6` 48-часового пересбора!):** оставшиеся крупные runtime-модули (`ai_search_service.py` `924 L`, `original_upgrade.py` `866 L`, `extractors.py` `771 L`, `legacy_pdf_backfill.py` `636 L`, `takedown_service.py` `650 L`, `worker_indexing.py` `624 L`, `discovery.py` `969 L`, `web_discovery.py` `917 L`, `mai_schedule_structure.py` `1102 L`, `tg/telethon.py` `910 L`, `tg_discovery.py` `693 L`, `retro_discover.py` `658 L`, `full_sync.py` `619 L`, `github_plan.py` `619 L`, `mai_sveden.py` `603 L`, `tg/harvester_sync.py` `623 L`, `tg/harvester_media.py` `575 L`, `ml_service/onnx_exporter.py` `629 L`), а также исторические `seeds/*.py`, `scripts/soak_*.py` и тесты `> 650 L` рефакторятся в Треке C **до старта 48-часового сбора**, а не после него. *Причина:* эти runtime-модули и `soak_monitor.py` непосредственно работают на протяжении 48-часового пересбора, поэтому 48-часовой прогон обязан тестировать финальный декомпозированный код под 100% Gate `<= 650 L`.

---

## 3. Сводный план миграций Alembic (обратимая цепочка из 2 миграций)

Базовый `head`: **`a6b7c8d9e011`** (`b4_takedown_hashes`). Вместо дробления на десятки мелких ревизий схема меняется двумя чистыми обратимыми миграциями:

| Ревизия | `down_revision` | Фаза | Точные изменения схемы (`upgrade` / `downgrade`) |
|---|---|---|---|
| **`M1`: `b7c8d9e0f112`** (`f1_indexes_checks_and_parity`) | `a6b7c8d9e011` | **F.1** (`F1-5`) | 1. **Удаление ~20.4 MB мёртвых индексов** (`CONCURRENTLY` в `autocommit_block`): `ix_sps_embed_hnsw`, `ix_articles_tsv`, `ix_mat_app_prog_score`, `ix_queue_status`, `ix_materials_discipline`.<br>2. **Создание 3 горячих индексов** (`CONCURRENTLY`): `ix_materials_approved_score_id` (`(score DESC, id DESC) WHERE moderation_status = 'approved'`), `ix_materials_approved_downloads_id` (`(downloads DESC, id DESC) WHERE moderation_status = 'approved'`), `ix_mat_app_material_program` (`(material_id, program_id) WHERE program_id IS NOT NULL`).<br>3. **`CHECK`-ограничения (`NOT VALID` → `VALIDATE`):** `ck_votes_value_sign` (`value IN (-1, 1)`), `ck_anon_favorites_entity_type` (`entity_type IN ('group', 'subject', 'teacher', 'material')`).<br>4. **`ANALYZE`** ключевых таблиц (`document_chunks`, `materials`, `material_applicability`, `teachers`, `teacher_reviews`).<br>5. **Бонус в том же подшаге (`CORE-004`):** ремонт сломанных `downgrade()` в исторических миграциях `71fd826c9ab9`, `3e56f369acad`, `f1d62a9a0dd0`.<br>**`downgrade()`:** удаляет `CHECK` и 3 новых индекса, восстанавливает 5 старых индексов по точным DDL. |
| **`M2`: `c8d9e0f1a223`** (`f3_f5_sources_center_and_bot_fields`) | `b7c8d9e0f112` | **F.3** (`F3-1`, покрывает также нужды **F.5**) | 1. **`materials.source_url`** (`VARCHAR(1000) NULL`) + backfill из `scraped_items_queue.url` для HTTP-источников (`adapter_name <> 'telethon'`).<br>2. **`material_files.telegram_file_id`** (`VARCHAR(256) NULL`) — L2-кэш Telegram `file_id` для бота (`F.5`).<br>3. **`web_sources`:** `display_title VARCHAR(300) NULL`, `tg_username VARCHAR(100) NULL`, `tg_topic_id INTEGER NULL` + backfill из `name`/`chat_ref`/`base_url`.<br>4. **Таблица `tracked_repositories`:** реестр GitHub/GitLab (`source_id FK` с индексом `ix_tracked_repos_source_id`, `provider CHECK ('github','gitlab')`, `full_name`, `html_url`, `default_branch`, `last_commit_sha`, `etag`, `last_status`, `last_error`, `files_total`, `files_ingested`, `pending_files_count`, `institute_number`, `is_seed`, `is_active`, `last_crawled_at`, `uq_tracked_repos_provider_name`) + backfill из `seed_repos`, `scraped_items_queue` и `discovered_sources`.<br>5. **Таблица `tg_dialog_candidates`:** безопасный буфер групповых TG-диалогов (`tg_chat_id`, `topic_id`, `title`, `topic_title`, `kind CHECK ('channel','megagroup','group')`, `tg_username`, `participants_count`, `is_forum`, `is_enabled`, `source_id FK` с индексом `ix_tg_dialog_candidates_source_id`, `uq_tg_dialog_chat_topic`).<br>6. **Обновление `ck_discovered_source_type`:** добавление `'gitlab'` (`('telegram','github','gitlab','website','cloud_folder')`).<br>**`downgrade()`:** удаляет `tg_dialog_candidates`, `tracked_repositories`, новые колонки и возвращает прежний `ck_discovered_source_type`. |

---

## 4. Реестр всех файлов проекта `> 550` строк и план удержания в `<= 650 L`

По фактическому замеру `len(text.splitlines())` на базовом срезе `feature/scraper` выявлено **`85` файлов >= `550 L`** (из них **`49` файлов > `650 L`**). В таблице ниже зафиксировано распределение **всех 85 файлов**:

### 4.1. Критичные runtime-модули, разделяемые внутри фаз `F.1`–`F.5` (`21` файл)

| Текущие L | Файл | Фаза | Целевая декомпозиция (`<= 650 L` каждый модуль) |
|---:|---|---|---|
| `2 329` | `backend/app/services/binary_sanitizer.py` | **F.2** | Пакет `services/binary_sanitizer/`: `__init__`, `models`, `text_shield`, `image_redactor`, `pdf_sanitizer`, `ooxml_sanitizer`, `code_notebook_sanitizer`, `preview_generator` (все `<= 440 L`) |
| `1 869` | `scraper/scraper/__main__.py` | **F.3** | Пакет `scraper/cli/`: `crawl_cmds`, `tg_cmds`, `maintenance_cmds`, `discovery_cmds`, `sveden_cmds` + фасад `__main__.py` (`<= 350 L`) |
| `1 497` | `shared/mai_common/censorship.py` | **F.2** | Пакет `shared/mai_common/censorship/`: `__init__`, `normalizer`, `rules_profanity`, `rules_hard`, `link_analyzer`, `jailbreak` (все `<= 320 L`) |
| `1 439` | `shared/mai_common/privacy_core.py` | **F.2** | Пакет `shared/mai_common/privacy_core/`: `__init__`, `patterns`, `scientists`, `names_dict`, `text_sanitizer`, `title_sanitizer`, `public_contacts` (все `<= 360 L`) |
| `1 343` | `scraper/scraper/maintenance.py` | **F.3** | Фасад `maintenance.py` (`<= 320 L`) + `maintenance_tree.py`, `maintenance_pii.py`, `maintenance_storage.py`, `maintenance_reports.py` (`<= 360 L`) |
| `1 181` | `scraper/scraper/crawler.py` | **F.3** | `crawler.py` (`<= 380 L`) + `crawler_links.py` (`<= 160 L`) + `crawler_media.py` (`<= 450 L`) |
| `1 159` | `backend/app/services/discovery_autopilot.py` | **F.1** | `discovery_autopilot.py` (`<= 390 L`) + `discovery_probes.py` (`<= 360 L`) + `discovery_decisions.py` (`<= 340 L`) |
| `1 147` | `backend/app/services/source_commands.py` | **F.1** + **F.3** | `shared/mai_common/ssrf_core.py` (`~140 L`) + `ssrf_guard.py` (`~130 L`) + `source_registration.py` (`~320 L`) + `source_center_service.py` (`~320 L`) + `source_commands.py` (`<= 420 L`) |
| `970` | `backend/app/services/reports_service.py` | **F.1** | `reports_service.py` (`<= 310 L`) + `reports_triage.py` (`<= 340 L`) + `reports_rollback.py` (`<= 290 L`) |
| `943` | `scraper/scraper/autoheal.py` | **F.3** | `autoheal.py` (`<= 180 L`) + `autoheal_fast.py`, `autoheal_deep.py`, `autoheal_reports.py` (`<= 340 L`) |
| `907` | `backend/app/models_knowledge.py` | **F.1** / **F.3** | Разделение на `models_knowledge.py` (`<= 590 L`) и `models_sources.py` (`<= 350 L`) с реэкспортом для Alembic |
| `872` | `backend/app/llm_client.py` | **F.1** | `llm_client.py` (`<= 430 L`) + `llm_streaming.py` (`<= 330 L`) |
| `850` | `backend/app/bot_routers/library.py` | **F.5** | `library.py` (`<= 140 L`) + `library_views.py` (`<= 320 L`) + `library_handlers.py` (`<= 290 L`) |
| `833` | `backend/app/services/materials_service.py` | **F.1** | `materials_service.py` (`<= 450 L`) + `material_download_service.py` (`<= 280 L`) + `material_links_service.py` (`<= 220 L`) |
| `798` | `scraper/scraper/tg/discover.py` | **F.3** | `tg/discover.py` (`<= 320 L`) + `tg/discover_scoring.py` (`<= 420 L`) |
| `797` | `scraper/scraper/tg/pipeline.py` | **F.3** | `tg/pipeline.py` (`<= 420 L`) + `tg/pipeline_candidates.py` (`<= 340 L`) |
| `769` | `backend/app/bot_routers/common.py` | **F.5** | `common.py` (`<= 280 L`) + `html_formatter.py` (`<= 260 L`) + `keyboards.py` (`<= 190 L`) |
| `690` | `shared/mai_common/subject_normalizer.py` | **F.2** | `subject_normalizer.py` (`~340 L`) + `subject_slang.py` (`~360 L`) |
| `639` | `frontend/src/lib/pow.ts` | **F.4** | `lib/pow.ts` (`~240 L`) + `workers/powWorker.ts` (`~220 L`) |
| `630` | `frontend/src/pages/UploadPage.tsx` | **F.4** | `UploadPage.tsx` (`~320 L`) + `hooks/useUploadForm.ts` (`~270 L`) + `components/upload/UploadMetadataFields.tsx` (`~160 L`) |
| `617` | `frontend/src/pages/AiAssistantPage.tsx` | **F.4** | `AiAssistantPage.tsx` (`~330 L`) + `hooks/useAiChat.ts` (`~290 L`) + `components/ai/AiChatHeader.tsx` (`~75 L`) |

### 4.2. Остаточные runtime-модули, `seeds/`, `scripts/` и тесты `> 550 L`, закрываемые в `Треке C` (`64` файла)

- **Runtime-модули (`18` файлов, все декомпозируются в пакеты `<= 450 L`/модуль в `Треке C` до `F.6`):**
  `mai_schedule_structure.py` (`1102 L`), `discovery.py` (`969 L`), `ai_search_service.py` (`924 L`), `web_discovery.py` (`917 L`), `tg/telethon.py` (`910 L` — частичная разгрузка возможна уже в F.3), `original_upgrade.py` (`866 L`), `extractors.py` (`771 L` — вынос `text_quality_guard.py` в F.2 + полный пакет в Треке C), `tg_discovery.py` (`693 L`), `retro_discover.py` (`658 L`), `takedown_service.py` (`650 L`), `legacy_pdf_backfill.py` (`636 L`), `backend/scripts/eval_metrics.py` (`636 L` -> `<= 450 L`), `routers/materials.py` (`634 L` -> в F.1 снижается до `~490 L`), `ml_service/onnx_exporter.py` (`629 L`), `models.py` (`628 L`, в пределах `<= 650 L` или вынос UGC-моделей), `worker_indexing.py` (`624 L`), `tg/harvester_sync.py` (`623 L`), `full_sync.py` (`619 L`), `adapters/github_plan.py` (`619 L`), `adapters/mai_sveden.py` (`603 L`), `tg/harvester_media.py` (`575 L`).
- **Мониторинг и утилиты (`2` файла, `Треке C` до `F.6`):** `scripts/soak_monitor.py` (`1033 L` -> пакет `scripts/soak/*` + фасад `~190 L`), `scripts/soak_soft_reset.py` (`748 L` -> `scripts/soak/soft_reset_ops.py` + фасад `~170 L`).
- **Historical `backend/app/seeds/*.py` (`6` файлов `> 550 L`, `Трек C`):** `backfill_w2_03_naming_and_chunks.py` (`1480 L`), `backfill_w2_05_applicability.py` (`1187 L`), `dedup_w2_04_subjects_and_media.py` (`1156 L`), `backfill_w2_02b_originals.py` (`883 L`), `repair_w1_01b_scientist_titles.py` (`880 L`), `backfill_b1_legacy_pdfs.py` (`555 L`) — разносятся в пакеты `seeds/w*/` с сохранением CLI-фасадов `<= 150 L`.
- **Пограничные файлы `550–599 L` (`14` файлов, удерживаются под жёстким контролем `<= 650 L`):** `adapters/github_scoring.py` (`587 L`), `scraper/ssrf.py` (`582 L`), `worker_helpers.py` (`580 L`), `repository/maintenance_repo.py` (`579 L`), `scheduler_jobs.py` (`578 L`), `repositories/materials_repo.py` (`577 L`), `bot_routers/ugc_upload.py` (`573 L`), `worker_relay.py` (`572 L`), `shared/mai_common/naming_core.py` (`570 L`), `.agents/hooks/guard_command.py` (`564 L`), `bot_routers/tree.py` (`556 L`), `worker_pipeline.py` (`551 L`). При росте свыше `600 L` выносится вспомогательный модуль по правилам Трека C.
- **Тестовые файлы `> 550 L` (`23` файла, из них `12` > `650 L` от `653 L` до `1270 L`, начиная с `test_packf2_bot_parity.py` `1270 L` и `test_a2_incremental_applicability.py` `1230 L`):** разбиваются на пары `*_part1.py` / `*_part2.py` в `Треке C`, чтобы **100% файлов репозитория без исключений** проходили `test_repo_100pct_module_size_budgets <= 650 L`.

---

## 5. Quality Gates (обязательные критерии перехода между этапами)

| Gate | Момент проверки | Обязательные проверки и пороговые метрики (`PASS` условия) |
|---|---|---|
| **Gate F.1** | После `F.1` (до старта `F.2`) | 1. Alembic `M1` проходит `upgrade head → downgrade -1 → upgrade head` на чистой БД и живом дампе.<br>2. `EXPLAIN (ANALYZE)` `chunk_filters`: широкий скоуп (`inst=8`) использует `ix_chunks_embedding_hv` (`< 120 мс`), узкий скоуп `< 25 мс`; `sort=score`/`downloads` без `Seq Scan`.<br>3. `test_f1_security_and_input`, `test_f1_streaming_and_transactions` (`206 Range`, 13 abort = `+0` `downloads`, 12 full = `+12`), `test_f1_workers_and_outbox`, `test_ml_limits`, `test_api_smoke` — `100% PASS`.<br>4. Нагрузка 35 RPS: `backend` (2 workers) `0` 5xx, `GET /teachers/{id}` `p95 < 100 мс`, `max_idle_in_tx_gt_1s = 0`. |
| **Gate F.2** | После `F.2` (до старта `F.3`) | 1. Золотой корпус `OWN-01..06` (60 реальных PDF/DOCX/IPYNB/MD): ложные замазки `0%` на титульниках МАИ / графиках MPI / слайдах; утечки ПДн (`_Бадрихин`, `A.A.`, `МЗО-`, `1Агафонов`, `ИвченкоМатвей`, пути ОС, `api_key`, гибридные PDF, OOXML/SVG) = `0%`.<br>2. `legacy` PDF возвращают `HTTP 403/404` для анонима (`PII-004`).<br>3. SHA-256 паритет обёрток `censorship.py` и `subject_normalizer.py` = `True`; `SubjectMatcher` system-промпт `< 5 КБ` (`<= 25` базовых / top-K кандидатов); все тесты F.2 зелены при `llm_budget` дельта `0.0000000¥`. |
| **Gate F.3** | После `F.3` (до старта `F.4`/`F.5`) | 1. `M2` `upgrade/downgrade`, `test_schema_parity` и `test_fresh_db_smoke` (`100%` индексированных FK, 1 head `c8d9e0f1a223`).<br>2. `scraper/tests/**` (вкл. `test_no_ml_imports` с запретом `fitz`/`pymupdf`, `test_f3_repository_imports_and_sql`, `test_f3_core_resilience`, `test_f3_adapters_github_tg_cloud`) — `100% PASS`.<br>3. «Центр источников» `/admin`: Web, GitHub/GitLab реестр (`tracked_repositories`), TG с кликабельными `t.me`/`t.me/c/`, Discovery, импорт TG-диалогов (`0` личных `User`-переписок, `422` при попытке инъекции `kind='user'`).<br>4. `LEGACY_BACKUP_GC_ENABLED=false` подтверждён. |
| **Gate F.4 & F.5** | После `F.4` и `F.5` (до `Трека C`) | 1. `frontend/`: `npm run test:pow/sse/preview/unit/contracts`, `tsc --noEmit && vite build`, `0` `: any`, `0` `console.*`, `0` CRLF, Browser QA на `360–1440px` (`0` перекрытий, `Range/206` на `/m/1078`, `--ink-dim >= 4.5:1`, `#tgWebAppData` удалён из URL).<br>2. Бот `F.5`: `test_packf2_bot_parity`, `test_bot_routing`, `test_packe_bot_live`, `test_f5_bot_redesign_chaos` — `100% PASS` (`cb:menu`, 18 FSM × старые кнопки, 5 PDF альбом = 1 заявка, `legacy`-барьер, Smart Omnibox `0¥`, Inline `@bot`, `upload_prefs` canonical key). |
| **Gate Pre-Rescrape (после Трека C)** | Строго ДО запуска `F.6` | 1. `test_repo_100pct_module_size_budgets`: **100% файлов** репозитория `<= 650 L` (`0` исключений), `CR = 0`, `BOM = False`.<br>2. Полный прогон CI (`backend` + `scraper` + `ml_service` + `frontend` + `alembic upgrade/downgrade` + security scans `pip-audit`/`trivy` `RC=0`).<br>3. Предполётная проверка `tg-list-chats` на живой сессии, настройка владельцем нужных TG-чатов в «Центре источников» и подъём `LLM_MAX_DAILY_YUAN` в `.env`. |
| **Gate Final (после `F.6`)** | После 48ч сбора и `diff_old_vs_new.py` | 1. 48ч Soak (`docs/audits/soak_run_report.md`): `0` `OOMKilled`, `0` `AuthKeyDuplicated`, `0` `approved` с `status='failed'` / без чанков, `0` открытых `legacy` PDF.<br>2. Контрольная выборка 50 свежих PDF: доля ложных замазок `< 5%`, утечек ПДн `0%`.<br>3. `diff_old_vs_new.py`: `leaked_junk == 0` (ни одна из `583` старых `rejected` и `79` мусора Корзины C не прошла в `approved`), ценные пропуски разобраны и при необходимости дотянуты `--restore-missing`; после приёмки включён `LEGACY_BACKUP_GC_ENABLED=true`. |
