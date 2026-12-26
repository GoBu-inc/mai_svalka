# Фаза F.3 — Ядро Scraper, Адаптеры (GitHub/GitLab, Telegram, Облака, Web) и «Центр источников» в `/admin`

**Дата проектирования:** 2026-12-26 · **Базовая ветка / срез:** `feature/scraper`, Alembic head `a6b7c8d9e011`  
**Режим документа:** Инженерная спецификация реализации (по результатам Аудита 1B и инспекции кода).

---

## 1. Цель, границы фазы и закрываемые ID

### 1.1. Цель фазы
1. Устранить системные дефекты ядра `scraper` (`ModuleNotFoundError` в репозиториях, ложный `status: ok` в `full_sync`, зависания `staged.py`/`autoheal`, раздутие промпта DeepSeek, гонки файловых локов и `scheduler_state.json`, OOM-риски при скачивании и fail-open в `RobotsCache`).
2. Заблокировать автоудаление `1 054` живых оригиналов `legacy_storage_key` (`REC-001`) на время восстановительных миграций и закрыть утечку несанитизированных `legacy` PDF (`PII-004`).
3. Починить адаптеры сбора данных (`GitHub/GitLab`, `Telegram`, `Я.Диск/GDrive`, `teacher_reviews`/веб-краулер) для полноты извлечения учебных материалов без потери альбомов, архивов, контекста `README.md` и без захвата мусора (`prepods_*.jpg`, `Add your files`, `titlepage`).
4. Выполнить ООП-декомпозицию крупных файлов `scraper` в строгий бюджет `<= 650 L` (для новых UI-компонентов `/admin` — `<= 350 L`).
5. Реализовать **Решение B — «Центр источников»** во вкладке скрапера `/admin` (5 функциональных блоков end-to-end: Сайты, GitHub/GitLab репозитории, Telegram-каналы/группы с кликабельными ссылками, Журнал Discovery, безопасный импорт групповых TG-диалогов без передачи сессии в `backend`).

### 1.2. Границы фазы
- **Входит в Фазу F.3:**
  - Аварийная заморозка GC `legacy_storage_key` (`REC-001`) и закрытие публичной отдачи `legacy` PDF (`PII-004`, координация с F.1/F.2 по правилам санитайзера).
  - Рефакторинг и багфиксы всего контура `scraper/**` (`repository/`, `autoheal*`, `maintenance*`, `crawler*`, `full_sync`, `locks`, `fetching`, `storage`, `ssrf`, `pipeline/staged`, `ai/classifier`, `adapters/*`, `tg/*`, `web_discovery`).
  - Исключение `pytest` из prod-образа `scraper/Dockerfile` и расширение `test_no_ml_imports.py` на запрет `fitz`/`pymupdf`.
  - Миграция БД **M2** (`c8d9e0f1a223`, `down_revision = b7c8d9e0f112` — строго после `M1` из F.1): `materials.source_url`, `material_files.telegram_file_id` (для кэша F.5), `web_sources.{display_title,tg_username,tg_topic_id}`, таблицы `tracked_repositories` и `tg_dialog_candidates`, расширение `ck_discovered_source_type` (`'gitlab'`).
  - Backend API (`/scraper/*`, `/internal/*`) и Frontend UI («Центр источников» в `ScraperQuotasTab`).
- **Не входит в Фазу F.3 (смежные фазы):**
  - Переделка алгоритма `BinarySanitizer` и `privacy_core` (`PII-001..003, 005..010`), массовый запуск восстановительных кампаний Корзин `A/B/C/D` (выполняются в F.1/F.2/F.4 после выкладки фиксов кода F.3).
  - Изменение схемы RAG/эмбеддингов или фронтенда публичного каталога (кроме опциональной отдачи `source_url` в `MaterialOut`).

### 1.3. Матрица закрываемых ID находок и решений

| ID / Блок | Приоритет | Суть закрытия в Фазе F.3 |
|---|---|---|
| **`SCR-001`** | `P0` | Фикс 6 битых относительных импортов в `repository/{cleanup,materials,schedule}_repo.py` (`from .` → `from ..`); учёт `stats["error"]` в `full_sync._evaluate`. |
| **`REC-001`** | `P0` | Рубильник `LEGACY_BACKUP_GC_ENABLED=false` (по умолчанию на период миграций) в `backend/app/services/legacy_backup_gc.py`, роутере `/internal/maintenance/cleanup-legacy-backups` и `autoheal.run_legacy_backup_gc`. |
| **`PII-004`** *(барьер)* | `P0` | Включение `'legacy'` в `_BLOCKED_SANITIZATION_STATUSES` в `backend/app/routers/materials.py` (для публичного скачивания; админ-скачивание остаётся доступным). |
| **`SCR-002`** | `P1` | `SubjectMatcher` возвращает компактный список (24 базовых категории, без `1 654` строк в system-промпт); `classify_material` проставляет `subject_id`; `build_profiler_system` отбирает релевантные предметы по профилю/био вместо среза `[:40]` на «А». |
| **`SCR-003`** | `P1` | `autoheal`: `_post_reprocess` для `status='failed'` (`id=3532`), фильтр `moderation_status <> 'rejected'` в `AUTOHEAL_FAST_CANDIDATES_SQL`, обновление `subject_id` при `confidence < 0.7`, не сжигать `heal_retry_count` на частичном доборе `institute_id`, пересчёт `dirty` при уже заполненном `subject_id`. |
| **`SCR-004`** | `P1` | Префикс `"reports maintenance:"` в `LOCKED_QUARANTINE_NOTE_PREFIXES` и `VISION_AUDIT_CANDIDATES_SQL`; выборка `m.subject_id` в `open_report_rows`; отдельный матч `report_description` в `run_reports` для `wrong_meta`. |
| **`SCR-005`** | `P1` | В `staged.py`: счётчик `ingest_attempts` + `next_retry_at` backoff (`5м → 15м → 1ч → 6ч → 24ч`), после 5 неудач → `mark_item_failed` (выход из вечного ретрая `ingest failed`). |
| **`SCR-006`** | `P1` | Регистрозависимое `_INSTITUTE_FOLDER_RE` для `И\d+` (исключить ложное срабатывание союза «и»); фильтр падежей/стоп-слов и «Имя Фамилия» в `normalize_fio`/`TeacherIndex`; точный ключ `(inst, group_no, level)` в `GroupIndex`. |
| **`SCR-007`** | `P2` | Привязка `FileLock._HELD` к `(key, thread_id)` со счётчиком вложенности; проверка `acquired` в `__enter__`; атомарное создание lock-файла в `locks.acquire`; исключение запуска `autoheal_fast` без `pipeline.lock`; lock + уникальные `.tmp.<pid>.<tid>` для `scheduler_state.json`. |
| **`SCR-008`** | `P2` | GitLab discovery регистрируется как `gitlab` (в `tracked_repositories`, а не `website`), не блокируя весь `gitlab.com`; `follow_redirects=True` (с allowlist/SSRF) в `full_sync.fetch_repo_head_shas`. |
| **`SCR-009`** | `P2` | `run_anonymous_pii` не затирает подтверждённого/валидного `teacher` и не ловит английские заголовки (`02 thomas algoritm`); `run_pii` сохраняет `NULL` в `description`; `run_tree` запускает пересчёт `material_applicability` для изменившихся материалов. |
| **`SCR-010`** | `P2` | Чанковая цензура текста `>50 000` симв. (в т.ч. `articles.py`, `harvester_publish.py`, `github_ingest.py`); поддержка `cp1251` в `censor_gate.extract_text_preview`; проброс `manual_override` в `ingest_file`; `O(N)` band-поиск dHash по `b0..b6` в `duplicate_material_pairs`. |
| **`SCR-011`** | `P3` | Кэширование `/health` (5 с) + `Connection: close` + socket timeout; потоковое чтение с лимитом `max_bytes` в `storage.py`/`fetching.py`/`crawler.py`; пул `httpx.Client`; fail-closed `RobotsCache` на превышении редиректов; удаление `pytest` из prod `Dockerfile`; `pgbouncer`/`ml-service`/`redis-cache` + `trust_env=False` в `ssrf.py`. |
| **`ADP-001`** | `P1` | Полная обработка документных и смешанных альбомов (`media_group_id`) в `harvester_sync.py` и `tg/pipeline.py` (не терять `unit[1:]`). |
| **`ADP-002`** | `P1` | Снятие жёсткого `MAX_FILES_PER_REPO=15` (инкрементальные чекпоинты по оставшимся файлам в `tracked_repositories`); поддержка `.zip`/`.7z` и бандлинга кода/лаб; контекстная связка `README.md` с `tasks/*.zip`/`*.py`/`*.ipynb`; `quarantine_raw`/OCR-маршрут или честный skip без `ValueError` для `.djvu`. |
| **`ADP-003`** | `P1` | В `tg/cloud/yandex.py`: проверка `_list_resource` (`type=="dir"`) до `_download_href` (достижимый `resolve_folder()`), пагинация `offset` `>200`; проброс `deadline`, `institute_id` и `quarantine_raw` в `yandex_disk.py`. |
| **`ADP-004`** | `P1` | Фильтрация шаблонов `Add your files` / `titlepage` / `titul`, учёт контекста родительских папок в `title_from_path`, очистка LaTeX-разметки в `meaningful_length`, запрет утечки `"new_subject"`, фильтрация CamelCase-ФИО. |
| **`ADP-005`** | `P1` | Жёсткий запрет сбора изображений для `teacher_reviews` (`collect_images=False`), исключение `/prepods/`, `mai-sten.online`, `studzona.com` в `WEB_PHOTO_PAGE_NOISE_RE` и `prepods_` в `NOISE_PATH_MARKERS`. |
| **`ADP-006`** | `P1` | Детекция облачных ссылок в коротких постах (`select_post`); `mark_message`/`unique_id` строго после проверки лимитов/бюджета; `default_institute_id` и расширенный словарь аббревиатур (`ИиКГ`) в `binding_from_context`. |
| **`ADP-007`** | `P2` | `stream=True` в `fetching.py` с обрывом по `MAX_PAGE_BYTES`; `RobotsCache` fail-closed; `tg/cloud/github.py` follow redirects для 301; ранняя проверка расширения до записи 100 МБ в `tg/cloud/stream.py`. |
| **`ADP-008`** | `P2` | CamelCase-разделение ФИО в HTML-адаптерах (`mai_official.py`, `teacher_reviews.py`); ретраи 429/502/503/504 и `Retry-After` в `GithubApi.get_json_conditional`; проверка незавершённых файлов при `304` в `github_plan.py`. |
| **`ADP-009`** | `P2` | Исправление `image_filters.py` (галереи `by_dir >= 2` в `images/`/`img/` с учебными маркерами); удаление `ReadTimeout` из терминальных статусов `backfill_originals.py`; устойчивость `collector.py` при сбое одной группы сообщений; `quarantine_raw=True` в `github_images.py`. |
| **`ADP-010`** | `P3` | Увеличение `max_search_repos` (`15` → `50`) и курсорная ротация запросов `М1О..М10О`; поддержка URL со скобками и предложение GDrive-папок в `detect.py`; фикс `_department_page_url` в `mai_sveden.py` и дубля `__all__` в `tg/merge.py`. |
| **`CAT-006`** | `P1` | Ликвидация обрывков GitHub `README.md` (`58 / 293`) с битыми отн. ссылками через связку `extract_readme_links` + добор `tasks/*.zip`/`*.py`/`*.ipynb` и фильтр link-only `README` (совместно с `ADP-002`, `ADP-004`, `F.4` `UX-005` и пересбором `F.6`). |
| **`CAT-012`** | `P3` | Колонка `materials.source_url` (миграция **M2**) + заполнение при ингесте HTTP-источников (`github_mai`, `gitlab`, `universal`, `mai_official`) + отдача в `MaterialOut` (строго `NULL` для анонимных/закрытых TG-чатов). |
| **`Решение B`** | `P1` | Новый «Центр источников» в `/admin` (5 блоков: Web-сайты, реестр GitHub/GitLab репозиториев, TG-каналы/группы с названиями и `t.me` ссылками, Discovery-панель, безопасный импорт групповых чатов TG без утечки личных переписок и сессии). |

---

## 2. Логические подшаги реализации (`F3-0` .. `F3-6`)

```
[F3-0: Предохранители REC-001 / PII-004]
                 │
                 ▼
[F3-1: Миграция БД M2 + ORM/Core + parity]
                 │
      ┌──────────┴──────────┐
      ▼                     ▼
[F3-2: Ядро Scraper]  [F3-4: ООП-декомпозиция <=650L]  (выполнять совместно по модулям)
      │                     │
      └──────────┬──────────┘
                 ▼
[F3-3: Адаптеры GitHub/GitLab, TG, Облака, Web]
                 │
                 ▼
[F3-5: Центр источников (Backend + Scraper + Frontend)]
                 │
                 ▼
[F3-6: Комплексный тест-сьют + верификация инвариантов]
```

1. **`F3-0` — Аварийные предохранители (`REC-001`, `PII-004`):**
   - Добавить настройку `LEGACY_BACKUP_GC_ENABLED: bool = False` (в `backend/app/config.py`, `.env.example`, `.env.prod.example`). При `False` реальное удаление `legacy_storage_key` блокируется на уровне `legacy_backup_gc.py`, `/internal/maintenance/cleanup-legacy-backups` и `autoheal.run_legacy_backup_gc` (`dry_run=True` остаётся рабочим).
   - В `backend/app/routers/materials.py` добавить `"legacy"` в `_BLOCKED_SANITIZATION_STATUSES` для публичного эндпоинта скачивания (админский `require_admin` / токен по-прежнему может скачивать для ручного разбора).
2. **`F3-1` — Миграция БД `M2` (`c8d9e0f1a223`, `down_revision = "b7c8d9e0f112"`) и обновление моделей:**
   - Создание полей `materials.source_url`, `material_files.telegram_file_id`, `web_sources.{display_title, tg_username, tg_topic_id}`, таблиц `tracked_repositories` и `tg_dialog_candidates`, добавление `'gitlab'` в `ck_discovered_source_type`.
   - Backfill: `materials.source_url` для не-TG записей из `scraped_items_queue.url`, `tracked_repositories` из `web_sources.config_json.seed_repos` + `scraped_items_queue`, `web_sources.{display_title, tg_username}` из `name`/`base_url`/`chat_ref`.
   - Синхронизация `backend/app/models.py`, `backend/app/models_knowledge.py`, `scraper/scraper/models.py` и `test_schema_parity.py`.
3. **`F3-2` — Фиксы ядра `scraper` (`SCR-001..011`) и ООП-декомпозиция (`F3-4`):**
   - Починка импортов `repository/`, `full_sync._evaluate`, `SubjectMatcher` (`SCR-002`), `autoheal` (`SCR-003`, `SCR-004`), `staged.py` (`SCR-005`), `classify_index` (`SCR-006`), `locks.py` + `scheduler_state.json` (`SCR-007`), `web_discovery` + `fetch_repo_head_shas` (`SCR-008`), `maintenance` (`SCR-009`), цензуры/dHash (`SCR-010`), потокового I/O/SSRF/Dockerfile (`SCR-011`).
   - Одновременно с правками выполняется распил гигантов (`__main__.py`, `maintenance.py`, `crawler.py`, `autoheal.py`, `tg/pipeline.py`, `tg/discover.py`) в бюджет `<= 650 L` с сохранением фасадных реэкспортов.
4. **`F3-3` — Адаптеры (`ADP-001..010`, `CAT-012`):**
   - `github_*` + поддержка GitLab-дерева + снятие лимита 15 + `.zip`/`.7z`/код + `README.md` контекст + `.djvu` fallback + `304`/rate-limit + `max_search_repos`.
   - `tg/harvester_sync.py` + `tg/pipeline.py` (документные и смешанные альбомы, облачные ссылки в коротких постах, правильный порядок `mark_message`, `default_institute_id`, `collector.py`, `backfill_originals.py`).
   - `tg/cloud/yandex.py` + `adapters/yandex_disk.py` + `tg/cloud/{detect,github,stream}.py`.
   - `adapters/teacher_reviews.py` + `extract/image_filters.py` + `adapters/mai_official.py` + `adapters/mai_sveden.py` + проброс `source_url`.
5. **`F3-5` — Центр источников (`/admin`):**
   - Backend: расширение `scraper_admin_repo.py` / `scraper_admin.py` / `source_commands.py` (выделение `source_center_service.py` <= 350 L) + internal-эндпоинты для приёма списка TG-диалогов от `scraper` (`POST /internal/scraper/tg-dialogs`) и синхронизации статусов `tracked_repositories`.
   - Scraper: обработчики `sync_requests` (`tg_dialogs_refresh`, точечный `tg`, точечный `github`/`gitlab`), синхронизация `tracked_repositories` и `tg_dialog_candidates`.
   - Frontend: декомпозиция `ScraperQuotasTab.tsx` и добавление 5 модулей Центра источников (`<= 350 L` каждый) + типы в `types_admin.ts` и методы в `admin.ts`.
6. **`F3-6` — Автотесты и приёмка:**
   - Ликвидация всех 7 слепых зон в `scraper/tests/**` и `backend/tests/test_b5_admin_api.py`, прогон `test_w5_02_architecture_and_contracts.py`, `test_no_ml_imports.py`, `test_fresh_db_smoke.py`, `test_schema_parity.py`, `tsc && vite build`.

---

## 3. Карта изменений по файлам и ООП-декомпозиция (`<= 650 L`)

### 3.1. Рефакторинг и декомпозиция крупных модулей `scraper` (Бюджет `<= 650 L`)

| Модуль | Текущие `L` | Целевая структура (новые файлы и классы) | Прогноз `L` |
|---|---:|---|---:|
| `scraper/scraper/__main__.py` | `1 648` | Фасад `build_parser()` + `main()` в `__main__.py`;<br>• `scraper/cli/__init__.py`<br>• `scraper/cli/crawl_cmds.py` (`cmd_seed`, `cmd_run`, `cmd_harvest_materials`, `cmd_overnight`, `cmd_crawl_preview`, `cmd_selftest`)<br>• `scraper/cli/tg_cmds.py` (`cmd_tg`, `cmd_tg_login`, `cmd_tg_list_chats`, `cmd_tg_discover`, `cmd_sync_tg_mai`, `cmd_tg_probe_chat`, `cmd_backfill_tg_originals`)<br>• `scraper/cli/maintenance_cmds.py` (`cmd_autonomous_maintenance`, `cmd_autoheal`, `cmd_backfill_dhash`, `cmd_queue_pending`, `cmd_profile`, `cmd_reprofile`)<br>• `scraper/cli/discovery_cmds.py` (`cmd_discover`, `cmd_web_discovery`, `cmd_tg_discovery`, `cmd_retro_discover`, `cmd_full_sync`)<br>• `scraper/cli/sveden_cmds.py` (`cmd_sync_mai_staff`, `cmd_sync_sveden_employees`, `cmd_sync_sveden_programs`, `cmd_sync_schedule_*`) | `__main__.py`: `<= 280`<br>каждый `cli/*.py`: `<= 350` |
| `scraper/scraper/maintenance.py` | `1 220` | Фасад-оркестратор `run_maintenance()` + реэкспорты (`MODULES`, `ProgressReporter`, `read_state`, `write_state`, `maintenance_due`);<br>• `scraper/maintenance_tree.py` (`GroupRef`, `TreeMatch`, `TreeResolver`, `run_tree`)<br>• `scraper/maintenance_pii.py` (`run_pii`, `run_anonymous_pii`)<br>• `scraper/maintenance_storage.py` (`orphan_objects`, `run_storage`, `needs_dossier`, `run_dossiers`)<br>• `scraper/maintenance_reports.py` (`report_looks_like_noise`, `classify_report_row`, `metadata_updates_from_report`, `run_reports`) | `maintenance.py`: `<= 320`<br>каждый подмодуль: `<= 360` |
| `scraper/scraper/crawler.py` | `1 085` | Фасад `run_source()`, `CrawlContext`, `RunStats` в `crawler.py`;<br>• `scraper/crawler_links.py` (`enqueue_frontier`, `_enqueue_links`, `is_admin_document`, `_file_allowed`)<br>• `scraper/crawler_media.py` (`_handle_file`, `_handle_page_images`, `ingest_approved`) | `crawler.py`: `<= 380`<br>`crawler_links.py`: `<= 160`<br>`crawler_media.py`: `<= 450` |
| `scraper/scraper/autoheal.py` | `873` | Фасад и реэкспорты в `autoheal.py`;<br>• `scraper/autoheal_fast.py` (`is_clean_state`, `should_call_llm_for_material`, `_llm_repair_material`, `run_autoheal_fast`, `run_title_recheck`)<br>• `scraper/autoheal_deep.py` (`run_autoheal_deep`, `run_recheck_all`, `run_applicability_refresh_missing`, `run_legacy_backup_gc`)<br>• `scraper/autoheal_reports.py` (`_post_reprocess`, `run_vision_audit`, `run_ugc_pending_audit`, `run_processing_watchdog`) | `autoheal.py`: `<= 180`<br>подмодули: `<= 340` каждый |
| `scraper/scraper/tg/pipeline.py` | `726` | `TgPipeline` (`process`, `_process_candidate`, `_ingest`, `_record`) в `pipeline.py`;<br>• `scraper/tg/pipeline_candidates.py` (`_Candidate`, `hash_file`, `_collect_candidates`, `_document_candidate`, `_album_candidate`, `_cloud_candidates`) | `pipeline.py`: `<= 420`<br>`pipeline_candidates.py`: `<= 340` |
| `scraper/scraper/tg/discover.py` | `708` | Сетевой оркестратор `run_discover`, `DiscoveryStopped`, `floodwait_step` в `discover.py`;<br>• `scraper/tg/discover_scoring.py` (`PostSummary`, `ChannelCandidate`, `score_posts`, `score_candidate`, `verdict_for`, `evaluate_channel`, `load_candidates`, `save_candidates`, `render_table`, `load_channels_config`, `load_chat_list`) | `discover.py`: `<= 320`<br>`discover_scoring.py`: `<= 420` |
| `scraper/scraper/web_discovery.py` *(попутно при `SCR-008`)* | `843` | Вынести GitLab-поиск и парсинг DDG в `web_discovery_parsers.py` | `web_discovery.py`: `<= 520`<br>`web_discovery_parsers.py`: `<= 350` |

### 3.2. Остальные изменяемые и новые файлы (`scraper`, `backend`, `frontend`)

| Слой | Файл | Текущие `L` | Прогноз `L` | Изменения |
|---|---|---:|---:|---|
| **DB** | `backend/alembic/versions/c8d9e0f1a223_f3_f5_sources_center_and_bot_fields.py` | *(новый)* | `~200` | Миграция `M2` (`down_revision='b7c8d9e0f112'`): `materials.source_url`, `material_files.telegram_file_id`, `web_sources.*`, `tracked_repositories`, `tg_dialog_candidates`, `ck_discovered_source_type` + backfill. |
| **Backend** | `backend/app/models.py` | `628` | `~635` | `Material.source_url`, `MaterialFile.telegram_file_id` (строго `<= 650 L`). |
| **Backend** | `backend/app/models_knowledge.py` | `907` | `~640` *(с распилом)* | **Внимание:** файл уже `907 L`! Вынести новые ORM-модели (`TrackedRepository`, `TgDialogCandidate`) или разделить на `models_knowledge.py` + `models_sources.py` (`<= 450 L` каждый), реэкспорт в `models_knowledge.py` и `models.py`. |
| **Backend** | `backend/app/config.py` | — | `+4` | `legacy_backup_gc_enabled: bool = False`. |
| **Backend** | `backend/app/services/legacy_backup_gc.py` | `472` | `~490` | Гейт `legacy_backup_gc_enabled` для `dry_run=False`. |
| **Backend** | `backend/app/routers/materials.py` | `634` | `~636` | `'legacy'` в `_BLOCKED_SANITIZATION_STATUSES`. |
| **Backend** | `backend/app/routers/ingest.py` | `474` | `~530` | `source_url` в `ingest_material`, `manual_override` в `_check_and_mask_ingest_text`, `POST /internal/scraper/tg-dialogs`, `POST /internal/scraper/repositories/sync`, гейт GC. |
| **Backend** | `backend/app/routers/scraper_admin.py` | `401` | `~540` | Эндпоинты Центра источников (см. §4.3); строгая AST-чистота и `100% response_model`. |
| **Backend** | `backend/app/repositories/scraper_admin_repo.py` | `216` | `~480` | Агрегаты `queued/published` по `web_sources`, CRUD `tracked_repositories`, CRUD `tg_dialog_candidates`, пагинация/подсчёт `discovered_sources`. |
| **Backend** | `backend/app/schemas_knowledge.py` | `405` | `~560` | Pydantic v2 схемы для `SourceOut` (расширение `display_title`, `tg_username`, `tg_topic_id`, `tg_link`, `items_collected`, `materials_published`), `TrackedRepository*`, `TgDialogCandidate*`, `DiscoveredPageOut`. |
| **Backend** | `backend/app/services/source_commands.py` | `1 147` | `~580` | Разделить! Вынести SSRF-ядро в `backend/app/services/ssrf_guard.py` (`~420 L`), а оркестрацию Центра источников — в `backend/app/services/source_center_service.py` (`~320 L`). |
| **Scraper** | `scraper/scraper/models.py` | `454` | `~510` | `materials.source_url`, `web_sources.*`, `tracked_repositories`, `tg_dialog_candidates`. |
| **Scraper** | `scraper/scraper/repository/{cleanup,materials,schedule,maintenance,sources}_repo.py` | `290–522` | `<= 550` | Фикс `from ..` (6 мест), band-dHash SQL, `m.subject_id` в `open_report_rows`, `moderation_status <> 'rejected'`, методы `tracked_repositories` и `tg_dialog_candidates`, синхронизация `is_active`. |
| **Scraper** | `scraper/scraper/full_sync.py` | `554` | `~590` | Учёт `error` в `_evaluate`; `follow_redirects=True` + SSRF allowlist в `fetch_repo_head_shas`. |
| **Scraper** | `scraper/scraper/pipeline/{staged,censor_gate,articles,materials}.py` | `53–221` | `<= 250` | Backoff/max retries в `staged.py`; чанки цензуры `>50k`; `cp1251` в `censor_gate`; проброс `manual_override` и `source_url` в `materials.py`; пул `httpx`. |
| **Scraper** | `scraper/scraper/ai/{classifier,prompts,client}.py` | `170–398` | `<= 420` | Фикс `SCR-002`, пул `httpx` в `DeepSeekJSON`. |
| **Scraper** | `scraper/scraper/{locks,fetching,storage,ssrf,classify_index}.py` | `140–509` | `<= 530` | Потокобезопасный `FileLock`, streaming `MAX_PAGE_BYTES`/`max_bytes`, fail-closed `RobotsCache`, `pgbouncer`/`ml-service`/`redis-cache` + `trust_env=False`, фикс `_INSTITUTE_FOLDER_RE`. |
| **Scraper** | `scraper/scraper/{scheduler,scheduler_jobs,scheduler_state,sync_queue}.py` | `107–530` | `<= 550` | `autoheal_fast` под `pipeline.lock`, lock для `scheduler_state.json`, команда `tg_dialogs_refresh`, точечный `tg`/`gitlab`, 5-сек кэш `/health`. |
| **Scraper** | `scraper/scraper/adapters/{github_*,gitlab_mai.py,yandex_disk.py,teacher_reviews.py,mai_official.py,mai_sveden.py}` | `119–578` | `<= 600` | Снятие лимита 15 и чекпоинты в БД `tracked_repositories`; `.zip`/`.7z`/код + `README.md` контекст + `.djvu`; GitLab API адаптер; `teacher_reviews` без фото; `source_url`; фиксы `mai_sveden`/`mai_official`/`yandex_disk`. |
| **Scraper** | `scraper/scraper/tg/{harvester_sync,harvester_context,harvester_publish,collector,backfill_originals,telethon}.py`, `tg/cloud/{yandex,gdrive,detect,github,stream}.py` | `72–808` | `<= 620` *(пилим `telethon.py` на `<=580`)* | Альбомы документов/смешанные, облака в коротких постах, `mark_message` после лимитов, `default_institute_id`, `resolve_folder` + пагинация `>200`, `tg_dialog_candidates` экспорт из `list_dialogs` + `fetch_topics`. **Заодно:** вынести auth/session helpers из `telethon.py` (`808 L` → `telethon.py <= 550 L` + `telethon_session.py <= 280 L`). |
| **Docker** | `scraper/Dockerfile`, `scraper/requirements.txt`, `scraper/requirements-dev.txt` | `22–53` | `~55` | Удаление `pytest` из prod-образа (вынос в `requirements-dev.txt` + `target: test` в `Dockerfile` при необходимости). |
| **Frontend** | `frontend/src/api/{admin.ts,types_admin.ts}` | `364 / 277` | `~480 / ~390` | Типы и API-методы для 5 блоков Центра источников. |
| **Frontend** | `frontend/src/components/admin/ScraperQuotasTab.tsx` | `317` | `~220` | Контейнер вкладки с квотами, здоровьем и 5-блоковым «Центром источников» (субвкладки / аккордеоны). |
| **Frontend** | `frontend/src/components/admin/ScraperSourcesTable.tsx` | `229` | `~280` | Расширение под Web-сайты (кликабельная ссылка, счётчики `собрано/опубликовано`, форма добавления сайта). |
| **Frontend** | Новые компоненты `frontend/src/components/admin/`:<br>• `SourceCenterReposPanel.tsx`<br>• `SourceCenterTgPanel.tsx`<br>• `SourceCenterDiscoveryPanel.tsx`<br>• `SourceCenterTgImportModal.tsx`<br>• `SourceCenterAddForms.tsx` | *(новые)* | `<= 320` каждый | Компоненты UI на базе `shadcn/ui` (`Table`, `Badge`, `Dialog`, `Button`, `Checkbox`, `Select`), без `any` и `console.*`. |

---

## 4. Инженерная механика правок, спецификация БД, API и UI

### 4.1. Спецификация миграции БД `M2` (`c8d9e0f1a223`)

- **Файл:** `backend/alembic/versions/c8d9e0f1a223_f3_f5_sources_center_and_bot_fields.py` (`down_revision = "b7c8d9e0f112"` — линейно поверх `M1` из Фазы F.1).
- **Изменения схемы:**
  1. **`materials.source_url`** (`VARCHAR(1000)`, `nullable=True`) и **`material_files.telegram_file_id`** (`VARCHAR(256)`, `nullable=True` — L2-кэш `file_id` для бота в Фазе F.5):
     - Заполняется для не-TG источников при ингесте (для `anonymous-source` из `github_mai`/`gitlab` — ссылка на файл/репозиторий; для `universal`/`mai_official` — URL страницы/документа; для `telethon` — остаётся `NULL`, чтобы не светить закрытые чаты `-100...`).
     - Backfill в `upgrade()`: `UPDATE materials m SET source_url = LEFT(q.url, 1000) FROM scraped_items_queue q JOIN web_sources s ON s.id = q.source_id WHERE q.material_id = m.id AND m.source_url IS NULL AND s.adapter_name <> 'telethon' AND q.url ~ '^https?://'`.
  2. **`web_sources` — поля человекочитаемости Telegram и топиков:**
     - `display_title VARCHAR(300) NULL` — оригинальное название чата/канала из Telegram (или красивое название сайта).
     - `tg_username VARCHAR(100) NULL` — публичный username без `@` (для формирования `https://t.me/<tg_username>`).
     - `tg_topic_id INTEGER NULL` — id ветки форума (если источник привязан к топику супергруппы, для `https://t.me/c/<clean_id>/<tg_topic_id>`).
     - Backfill в `upgrade()`:
       - `tg_username`: извлекается из `chat_ref` / `base_url` (`^@([A-Za-z0-9_]+)` или `t.me/([A-Za-z0-9_]+)`).
       - `display_title`: `COALESCE(NULLIF(regexp_replace(name, '^TG:\s*@?', ''), ''), name)` для `source_type='telegram'`.
  3. **Таблица `tracked_repositories` (Блок 2 Центра источников + инкрементальный GitHub/GitLab обход):**
     - `id SERIAL PRIMARY KEY`
     - `source_id INTEGER NOT NULL REFERENCES web_sources(id) ON DELETE CASCADE` (индекс `ix_tracked_repos_source_id` — требование `58/58` индексированных FK!)
     - `provider VARCHAR(16) NOT NULL` (`CHECK (provider IN ('github', 'gitlab'))`)
     - `full_name VARCHAR(255) NOT NULL` (`owner/repo`, напр. `vitosotdihaet/mai-fundinf-labs`)
     - `html_url VARCHAR(600) NOT NULL` (`https://github.com/...` или `https://gitlab.com/...`)
     - `default_branch VARCHAR(100) NULL`
     - `last_commit_sha VARCHAR(64) NULL`
     - `etag VARCHAR(300) NULL`
     - `last_status VARCHAR(24) NULL` (`ok | partial | error | skipped | pending`)
     - `last_error TEXT NULL`
     - `files_total INTEGER NOT NULL DEFAULT 0`
     - `files_ingested INTEGER NOT NULL DEFAULT 0`
     - `pending_files_count INTEGER NOT NULL DEFAULT 0` (ключ для снятия потолка `15` без ложного `done`!)
     - `institute_number SMALLINT NULL`
     - `is_seed BOOLEAN NOT NULL DEFAULT false`
     - `is_active BOOLEAN NOT NULL DEFAULT true`
     - `last_crawled_at TIMESTAMPTZ NULL`
     - `created_at TIMESTAMPTZ NOT NULL DEFAULT now()`
     - `updated_at TIMESTAMPTZ NOT NULL DEFAULT now()`
     - Уникальный индекс: `uq_tracked_repos_provider_name (provider, lower(full_name))`.
     - Backfill в `upgrade()`: парсинг `web_sources.config_json->'seed_repos'` у `adapter_name='github_mai'` + уникальные `owner/repo` из `scraped_items_queue.url` (`github.com` / `raw.githubusercontent.com`) + `discovered_sources` (`source_type='github'` AND `status='approved'`).
  4. **Таблица `tg_dialog_candidates` (Блок 5 — безопасный импорт групповых чатов TG):**
     - `id SERIAL PRIMARY KEY`
     - `tg_chat_id BIGINT NOT NULL`
     - `topic_id INTEGER NOT NULL DEFAULT 0` (`0` = весь чат/канал, `>0` = отдельный форум-топик)
     - `title VARCHAR(300) NOT NULL`
     - `topic_title VARCHAR(300) NULL`
     - `kind VARCHAR(20) NOT NULL` (`CHECK (kind IN ('channel', 'megagroup', 'group'))`)
     - `tg_username VARCHAR(100) NULL`
     - `participants_count INTEGER NOT NULL DEFAULT 0`
     - `is_forum BOOLEAN NOT NULL DEFAULT false`
     - `is_enabled BOOLEAN NOT NULL DEFAULT false`
     - `source_id INTEGER NULL REFERENCES web_sources(id) ON DELETE SET NULL` (индекс `ix_tg_dialog_candidates_source_id` — 100% FK индексированы!)
     - `synced_at TIMESTAMPTZ NOT NULL DEFAULT now()`
     - `created_at TIMESTAMPTZ NOT NULL DEFAULT now()`
     - `updated_at TIMESTAMPTZ NOT NULL DEFAULT now()`
     - Уникальный индекс: `uq_tg_dialog_chat_topic (tg_chat_id, topic_id)`.

### 4.2. Инженерная механика правок по подсистемам

#### A. Аварийные предохранители и ядро `scraper` (`REC-001`, `PII-004`, `SCR-001..011`)
1. **Заморозка 14-дневного GC (`REC-001`):**
   - `backend/app/config.py`: `legacy_backup_gc_enabled: bool = False`.
   - `backend/app/services/legacy_backup_gc.py`: если `not dry_run and not settings.legacy_backup_gc_enabled`, метод не удаляет строки и возвращает `LegacyBackupGcSummary(..., dry_run=True, enqueued_deletes=0, cleared_rows=0)` с логированием `warning("legacy_backup_gc: disabled by LEGACY_BACKUP_GC_ENABLED=false")`; в `/internal/maintenance/cleanup-legacy-backups` при `dry_run=False` и выключенном флаге отдаётся `200 OK` с пометкой `disabled_during_migration` (либо `409` не ломает `autoheal-deep`, но `200` + `skipped=True` чище для cron!). Аналогично в `scraper/autoheal_deep.py:run_legacy_backup_gc` добавляется env `LEGACY_BACKUP_GC_ENABLED` (default `false`).
2. **Блокировка публичной отдачи `'legacy'` PDF (`PII-004`):**
   - В `backend/app/routers/materials.py`: `_BLOCKED_SANITIZATION_STATUSES = frozenset({"pending", "failed", "manual_review", "legacy"})`. При этом для `is_admin_token(x_admin_token)` скачивание остаётся разрешённым (админский разбор `64` сложных сканов). В `test_b1_legacy_pdf_backfill.py` обновляется контракт: анонимный запрос к `legacy` PDF получает `403/404`, админ с `X-Admin-Token` — `200`.
3. **Фикс 6 битых импортов и честный учёт ошибок (`SCR-001`):**
   - `cleanup_repo.py:L196,208,290,304`: `from ..pii_sanitizer import SQL_CONTACT_PATTERN`.
   - `materials_repo.py:L393`: `from ..extract.image_dedup import hamming_distance` (плюс перевод на SQL band-поиск).
   - `schedule_repo.py:L147`: `from ..teachers.normalize import normalize_fio`.
   - `full_sync.py:_evaluate`: для `"autonomous_maintenance"` проверять `bool(stats.get("error"))` у каждого модуля (`errors += sum(1 if stats.get("error") else int(stats.get("errors") or 0) for ...)`), возвращая `status="failed"`, если хоть один модуль упал с исключением.
4. **Классификатор и профилировщик DeepSeek (`SCR-002`):**
   - В `SubjectMatcher.__init__`: загружать `self.reference` не по признаку `if s.get("aliases")` (он теперь True у всех `1 654` предметов!), а по `scope_kind == 'university_core'` либо фиксированный топ-24 базовых дисциплин МАИ + предметы с наибольшим числом материалов (`len <= 24`, ~500 байт вместо `74.7 КБ`).
   - В `classify_material`: вычислять `resolved_id = matcher.subject_id_for(subject)` и возвращать `"subject_id": resolved_id` вместо `None`.
   - В `prompts.py:build_profiler_system(subjects, bio, reviews)`: если `len(subjects) > 40`, сначала ранжировать `subjects` по совпадению корней слов с `bio` + `reviews` (переиспользуя `SubjectIndex` / леммы) и только затем дополнять до 40-50 позиций, вместо алфавитного среза `[:40]` на букву «А».
5. **Автохил (`SCR-003`, `SCR-004`):**
   - `AUTOHEAL_FAST_CANDIDATES_SQL`: добавить `AND m.moderation_status <> 'rejected'`.
   - В `autoheal_fast.py`: если `row["status"] == "failed"` и у материала есть запись в `material_files` (проверяется лёгким `EXISTS`/запросом к `material_files`), вызывать `_post_reprocess(settings, material_id)` (при `dry_run=False`) вместо бесполезного подбора `subject_id`; если `is_clean_state` уже True (например, `subject_id` появился позже `retry=3`), перевести `markup_quality='clean'` отдельной функцией `heal_sync_clean_states()` без расхода LLM.
   - `update_material_tree` / новый `update_material_tree_force_subject`: если `subject_id` определён автохилом (или `ai_confidence < 0.7`), обновлять `subject_id` и записывать новую `ai_confidence` в `scraped_items_queue` (или `0.85`), чтобы не крутить 3 раза впустую; при нахождении только `institute_id` не сжигать попытку добора предмета, если LLM не вызывался.
   - `maintenance_repo.py`: добавить `"reports maintenance:"` в `LOCKED_QUARANTINE_NOTE_PREFIXES` и `NOT LIKE 'reports maintenance:%'` в `VISION_AUDIT_CANDIDATES_SQL` и `ugc_pending_audit_candidates`; добавить `m.subject_id` в `open_report_rows()`.
   - `maintenance_reports.py:run_reports`: при `category == "wrong_meta"` сначала пробовать `index.match(row.get("report_description"))` (описание жалобы пользователя!), и только если в жалобе нет явного предмета — вызывать DeepSeek с акцентом на `report_description`, не давая старому ошибочному `title`/`discipline` перебивать жалобу.
6. **Очередь staging (`SCR-005`):**
   - В `scraped_items_queue.payload_json` сохранять `ingest_attempts: int` и `next_retry_at: iso8601`.
   - `approved_staged_items()` фильтрует `WHERE moderation_status = 'approved' AND material_id IS NULL AND payload_json->>'staging_path' IS NOT NULL AND (payload_json->>'next_retry_at' IS NULL OR (payload_json->>'next_retry_at')::timestamptz <= now())`.
   - При ошибке ингеста (`_ingest_item` exception или отсутствие `material_id`): инкрементировать `ingest_attempts`; на шагах `1..4` ставить `next_retry_at = now() + 5m * 3^(attempts-1)`, на 5-й неудаче вызывать `mark_item_failed(item_id, reason)` и удалять staging-файл, чтобы очередь не зацикливалась.
7. **Индексы дерева (`SCR-006`) и `maintenance` (`SCR-009`):**
   - `_INSTITUTE_FOLDER_RE`: разделить на `(?:институт\s*№?\s*)(\d{1,2})` (case-insensitive) и `(?<![0-9A-Za-zА-Яа-яЁё])И[-_ ]?(?:0?([1-9]|1[0-4]))(?![0-9A-Za-zА-Яа-яЁё])` (строго **заглавная** кириллическая `И` без `re.IGNORECASE`, чтобы `"и 3D"`, `"1 и 2"` никогда не срабатывали!).
   - `TeacherIndex.resolve` и `teachers/normalize.py:normalize_fio`: добавить чёрный список нарицательных слов (`республика`, `доска`, `нет`, `бурятия`, `институт`, `кафедра`, `материал`), проверку падежных окончаний (`-ого/-его/-ому/-ему/-ой/-ей` не считаем канонической фамилией при автосоздании), словарь популярных имён/отчеств (`-ович/-евич/-овна/-евна`) для разворота «Имя Отчество Фамилия» → «Фамилия Имя Отчество».
   - `GroupIndex`: убрать `key[:6]` (коллизии `М10О-201` / `М8О-201М`); нормализовать к `(institute_num, group_num_3digits)` или полному префиксу без года (`м10о201б`).
   - `run_anonymous_pii`: расширить `ANONYMOUS_TITLE_PII_PATTERN` исключением англ. академических терминов (`lecture|algoritm|algorithm|integral|lesson|chapter|lab|part|task|variant`) и в коде очищать `teacher` только если это не подтверждённый `TeacherIndex` и не белый список (`privacy_core`), а `verify_author` при ингесте остаётся главным барьером.
   - `run_pii`: если `row.get("description") is None`, передавать `description=None` в `update_material_public_fields`.
   - `run_tree`: собирать `updated_material_ids`, в конце прогона вызывать `autoheal_deep.run_applicability_refresh_missing` (или специальный `POST /internal/applicability/refresh-missing` со списком `material_ids`, чтобы пересчитывались даже материалы, у которых строки `material_applicability` уже были созданы до появления `institute_id`/`teacher_id`).
8. **Гонки локов, `scheduler_state.json`, GitLab и 301 (`SCR-007`, `SCR-008`):**
   - `locks.py`: ключ в `_HELD` — `(key, threading.get_ident())`, хранить счётчик `refcount` (вместо bool `_borrowed`); `FileLock.__enter__()` при `timeout > 0` и неудаче либо явно проверяется, либо заводится `acquired` + обязательная проверка в местах вызова; `locks.acquire()` перевести на `FileLock(path, reentrant=False)` или `os.O_CREAT | O_EXCL` вместо TOCTOU `read+write`.
   - `scheduler.py`: если `pipeline.lock` занят, `tick()` НЕ запускает `autoheal_fast` параллельно (пропускает с `logger.info`), исключая конкуренцию за DeepSeek и `materials`.
   - `maintenance.py`: `write_state()` / модификация `scheduler_state.json` оборачивается в `FileLock(f"{path}.lock")` с уникальным временным файлом `f"{target}.{os.getpid()}.{threading.get_ident()}.tmp"` (атомарное чтение-обновление-запись через helper `update_state(path, mutator_fn)`).
   - `web_discovery.py`: проекты GitLab (`gitlab.com/<owner>/<repo>`) предлагаются в `discovered_sources` с `source_type="github"` или новым допустимым `source_type="gitlab"` (расширить `ck_discovered_source_type` в миграции **M2**: `('telegram', 'github', 'gitlab', 'website', 'cloud_folder')`!). В `known_source_hosts()` не добавлять хосты `github.com`/`gitlab.com` как целиковые домены (для них проверять `owner/repo` из `tracked_repositories` и `discovered_sources` до вызова `propose_candidate`).
   - `full_sync.py:fetch_repo_head_shas`: включить ручное следование 301/302/307/308 редиректам (через `GithubApi._get_with_redirects` с `GITHUB_ALLOWED_HOSTS` и `assert_public_url`) — при 301 сохранять/обновлять `full_name` и SHA под обоими ключами.
9. **Цензура, dHash, потоковое I/O, SSRF, Dockerfile (`SCR-010`, `SCR-011`):**
   - `articles.py`, `harvester_publish.py`, `github_ingest.py`: проверять весь текст скользящими окнами по `50 000` символов (с перекрытием `256` символов) вместо среза `[:50000]`.
   - `censor_gate.extract_text_preview`: переиспользовать `decode_plain(raw)` (`utf-8-sig` → `cp1251` → `utf-8 replace`).
   - `staged.py` + `backend/app/routers/ingest.py`: проброс `manual_override=1` в форму `/internal/ingest/material` (с проверкой `require_ingest_token`), при котором `PROFANITY_CATEGORY` в теле/заголовке маскируется `censor_mask` вместо `ACTION_REJECT`, но `HARD_CATEGORY` (`hard_blocked`) по-прежнему блокируется намертво.
   - `materials_repo.duplicate_material_pairs`: SQL-запрос с самосоединением `material_phashes a JOIN material_phashes b ON a.material_id < b.material_id AND (a.b0=b.b0 OR a.b1=b.b1 OR ... OR a.b6=b.b6)` (PostgreSQL автоматически строит `BitmapOr` по 7 B-tree индексам `ix_material_phashes_b0..b6`), затем точный `hamming_distance` в Python только по парам-кандидатам.
   - `fetching.py`: `_get_with_manual_redirects` перевести на `client.stream("GET", ...)` с подсчётом скачанных байт и немедленным закрытием соединения при `total > MAX_PAGE_BYTES`; в `RobotsCache.allowed` при превышении `ROBOTS_MAX_REDIRECTS` ставить `Disallow: /` (fail-closed) и кэшировать с TTL `3600 с`.
   - `storage.py`: добавить `download_to_temp(key, max_bytes=...)` (читает чанками по 256 КБ с проверкой `max_bytes`, возвращая `SpooledTemporaryFile`), ограничить `download_object(key, max_bytes=...)`, в `list_objects` логировать `logger.warning` при обрезке на `max_pages`.
   - `ssrf.py` & `backend/app/services/ssrf_guard.py`: добавить `pgbouncer`, `ml-service`, `redis-cache` в `FORBIDDEN_HOSTS`; в `fetching.make_client` передавать `trust_env=False` (запрет обхода IP-pinning через `HTTP_PROXY`/`HTTPS_PROXY`).
   - `http/health.py` + `scheduler_state.py`: выставлять `Connection: close`, `request_timeout=3.0`, кэшировать результат `health_state()` в памяти на `5.0 с` (чтобы частые healthcheck-запросы не парсили YAML/JSON и не дёргали `flock` повторно).
   - `ai/client.py`, `pipeline/materials.py`, `autoheal_reports.py`: общий потокобезопасный `httpx.Client` (с `Limits(max_connections=16, max_keepalive_connections=8)` и закрытием через `atexit`).
   - `scraper/requirements.txt` + `scraper/Dockerfile`: вынести `pytest>=8.0` в `scraper/requirements-dev.txt`; в `Dockerfile` `prod`-стадия устанавливает только `requirements.txt` (опциональная стадия `test` ставит `requirements-dev.txt`).

#### B. Адаптеры GitHub/GitLab, Telegram, Облака и Web (`ADP-001..010`, `CAT-012`)
1. **GitHub и GitLab (`ADP-002`, `ADP-004`, `ADP-008`, `ADP-010`, `SCR-008`):**
   - **Инкрементальный обход вместо потолка 15 файлов (`ADP-002`):**
     - `MAX_FILES_PER_REPO` заменяется на `FILES_PER_REPO_PER_RUN = 20` (пакет за один тик) при отсутствии потолка на общий размер репозитория.
     - В `tracked_repositories` (и в чекпоинте) хранится список/хэш уже обработанных `blob_sha` (дедуп `find_queue_by_blob_sha` уже есть в БД!). Репозиторий НЕ помечается полностью `done` / `last_commit_sha` актуальным до тех пор, пока число необработанных учебных файлов (`pending_files_count`) не станет равно `0`. На следующем тике скрапер добирает следующие 20 файлов с того же SHA!
   - **Расширение `ALLOWED_EXT` и умный бандлинг кода:**
     - Добавить `.zip`, `.7z` в `ALLOWED_EXT` (для архивов заданий `tasks/*.zip`: скачивается потоково до `MAX_FILE_BYTES`, проверяется список файлов внутри без распаковки zip-bomb — отсекаются `.exe`/`.dll`/бинарники/зависимости, извлекаются имена файлов и `README` внутри архива для классификации и FTS, сам `.zip` передаётся как оригинал в `quarantine_raw=True`!).
     - Исходники кода (`.py`, `.cpp`, `.c`, `.h`, `.hpp`, `.java`, `.go`, `.rs`, `.sql`, `.m`): чтобы не плодить сотни карточек из 20-строчных `.h`, группировать исходники по директории-работе (`lab_3/`, `src/hw2/`) в единый ZIP-бандл (или `.md`-сборник кода + оригиналы) при наличии минимум 1 учебного маркера в пути/описании и суммарном осмысленном объёме `>= MIN_TEXT_CHARS`.
   - **Связка `README.md` с дочерними файлами (`ADP-002`, `ADP-004`):**
     - Парсер `extract_readme_links(readme_text, readme_path)` извлекает относительные ссылки (`[задание](tasks/lab1.zip)`, `[код](src/main.py)`).
     - Контекст секции/абзаца вокруг ссылки в `README.md` передаётся в `_process_file` дочерних файлов (обогащая `page_markdown` и `subject_index`).
     - Если `README.md` является оглавлением (`looks_like_toc`) или содержит только ссылки на вложения репозитория (без самостоятельной теории `>= 1 500` симв. после вычета ссылок), сам `README.md` как отдельный материал НЕ публикуется (`readme_index_skipped`), а его полезный текст приклеивается к дочерним файлам.
     - Добавить в стоп-лист `SKIP_FILENAMES` и `_TECHNICAL_STEM_RE`: `titlepage.tex`, `titul.tex`, `titulnik.*`, `add your files`, шаблонные GitLab README (`_GITLAB_TEMPLATE_RE`: `To make it easy for you to get started with GitLab` + `Add your files` + `Integrate with your tools`), а в `meaningful_length` вырезать LaTeX-команды (`\begin{...}`, `\vspace{...}`, `\usepackage{...}`) до подсчёта символов.
     - Полностью убрать fallback-строку `"new_subject"` из публичных `title`/`filename`/`discipline` (заменять на `""` перед `material_naming`).
     - `title_from_path`: при техническом имени файла (`lections.pdf`, `lab1.pdf`, `report.docx`) поднимать контекст 1–2 родительских папок (`2_course/difury/lections.pdf` → `difury lections`) и прогонять через `privacy.sanitize_title` (вкл. разбиение кириллических CamelCase ФИО).
   - **`.djvu` (`ADP-002`):** не бросать `ValueError` в `read_source_text`. Если `extension == ".djvu"`, отправлять оригинал через `ingest_file(..., quarantine_raw=True)` или корректно пропускать в `stats.reject("djvu_unsupported_text")` (не увеличивая `ingest_failures`) — предпочтительно отправлять `keep_original=True, quarantine_raw=True` с тегом `scan-material` / честным `indexing_notice_code='unsupported_format'`, чтобы учебники `.djvu` оставались доступными для скачивания (после проверки на ПДн или как официальные пособия).
   - **Rate-limit / 304 / Search (`ADP-008`, `ADP-010`):**
     - `GithubApi.get_json_conditional`: добавить ретраи (до 3 попыток) на `429`, `500`, `502`, `503`, `504` и ожидание `Retry-After` при secondary rate limit `403`.
     - `github_plan.py`: при `304 Not Modified` проверять в `tracked_repositories` флаг `pending_files_count > 0`; если файлы ещё не докачаны — не пропускать репо.
     - `collect_repo_rows`: поднять дефолт `max_search_repos` с `15` до `50` и выбирать `DEFAULT_SEARCH_QUERIES` по круговому курсору из `scheduler_state.json` (чтобы тематические и `М1О..М10О` запросы выполнялись равномерно).
   - **GitLab-адаптер (`SCR-008`):** создать `scraper/adapters/gitlab_mai.py` (использует REST API `https://gitlab.com/api/v4/projects/{url_encoded_path}/repository/tree?recursive=true&per_page=100` и raw-URL `.../repository/files/{encoded_path}/raw?ref={branch}`, переиспользуя `github_scoring` и `github_ingest` для дедупа, скоринга, `README`-связки и `source_url`).

2. **Telegram (`ADP-001`, `ADP-006`, `ADP-009`):**
   - **Документные и смешанные альбомы (`harvester_sync.py`, `tg/pipeline.py`):**
     - В `harvester_sync.py`: для каждого `unit` с `grouped_id` разделять сообщения на `photo_items = [m for m in unit if is_photo_item(m)]` и `doc_items = [m for m in unit if m.has_document and not is_photo_item(m)]`.
     - `photo_items` обрабатываются одной группой `kind="photo"` (склейка в PDF); каждый элемент `doc_items` обрабатывается как **отдельный** `kind="document"` кандидат, получая общий контекст альбома (`context_text` с подписью всей группы `unit`)!
     - `deduper.mark_message`, `new_unique_ids` и `_mark_processed` вызываются **только для фактически поставленных в план/обработанных элементов** и **строго ПОСЛЕ** проверок `per_channel_limit`, `budget` и `deadline` (если цикл прервался по лимиту перед этим `unit`, `unit` не помечается в `deduper` и в чекпоинт, чтобы добраться на следующем тике!).
     - В `tg/pipeline.py`: в `_filter_problem` для `KIND_ALBUM` допускать и фото, и документы (`valid = [m for m in group if m.kind in (KIND_ALBUM, KIND_PHOTO) or (m.kind == KIND_DOCUMENT and not message_problem(m, ...))]`); в `_collect_candidates` формировать список кандидатов `[album_pdf_candidate_if_photos, *doc_candidates]`.
   - **Облачные ссылки в коротких постах (`ADP-006`):**
     - В `harvester_context.py:select_post`: для текстового поста без медиа до отсева по `len(text) < min_guide_chars` проверять `detect_cloud_links(text, limit=3)`. При наличии поддерживаемой ссылки возвращать `(True, "", "cloud")`. В `harvester_sync.py` добавить обработчик `kind == "cloud"` (на базе `tg/cloud/*` + `discovery.propose_external_links`).
   - **`default_institute_id` и аббревиатуры (`ADP-006`):**
     - В `harvester_sync.py` загружать `source = repository.get_source(source_id)` и передавать `default_institute_id = source.get("default_institute_id")` и `default_subject_id = source.get("default_subject_id")` в `binding_from_context` (и далее в `ingest_file`). Расширить синонимы частых аббревиатур (`ИиКГ` → «Инженерная и компьютерная графика», `ТАУ`, `ТОЭ`, `СОПР`, `ТММ` и т.п. в `subject_aliases` / `SubjectIndex`).
   - **Устойчивость `collector.py` и `backfill_originals.py` (`ADP-009`):**
     - `collector.py`: в `sync_source` при исключении на группе сообщений записывать её id в `failed_ids` и переходить к следующей группе (или останавливать только после 3 ошибок подряд), а курсор `last_message_id` в БД поднимать только до `min(failed_ids) - 1` (если `failed_ids` непуст), не теряя ни упавшее сообщение, ни остальные сообщения канала.
     - `backfill_originals.py`: убрать `"backend_http_error:ReadTimeout"` (и любые `backend_http_error:*`) из списка терминальных статусов чекпоинта.

3. **Облака (`ADP-003`, `ADP-007`, `ADP-010`):**
   - `tg/cloud/yandex.py`:
     - В `resolve()` сначала вызывать `_list_resource(client, public_key)` и проверять `root.get("type")`. Если `type == "dir"` — сразу вызывать `resolve_folder()`; только если `type == "file"` — брать `_download_href()`. (При недоступности `_list_resource` — fallback на прежнее поведение).
     - В `_list_resource` / `resolve_folder()` добавить цикл пагинации `offset` (`0, 200, 400, ...`) пока количество элементов в `_embedded.items` равно `LIST_PAGE_LIMIT` (`200`) и `len(files) < cap`.
   - `crawler.py:L880-883` + `adapters/yandex_disk.py`: передать `deadline=deadline` в `run_yandex_source`, проверять `deadline` в цикле файлов, прокидывать `institute_id` из `source.default_institute_id` и `quarantine_raw=(ext not in {'.md', '.txt'})` в `ingest_file`.
   - `tg/cloud/github.py`: `default_branch` проверяет редиректы вручную по `GITHUB_ALLOWED_HOSTS` + `assert_public_url`.
   - `tg/cloud/stream.py`: извлекать имя файла и проверять расширение по `Content-Disposition` / `final_url` **до** потокового сохранения тела на диск (`client.stream("GET", ...)`), отсекая неразрешённые типы на первых байтах ответа.
   - `tg/cloud/detect.py`: поправить `URL_RE`, чтобы сбалансированные скобки в URL (или текст без обрыва) корректно парсились, и разрешить `detect_cloud_links` возвращать GDrive-папки (`kind="folder"`) либо отдельной функцией `detect_cloud_folders` передавать их в `discovery.propose_external_links` (`source_type="cloud_folder"`).

4. **Web, `teacher_reviews`, `image_filters`, `source_url` (`ADP-005`, `ADP-008`, `ADP-009`, `CAT-012`):**
   - `crawler.py` & `teacher_reviews.py`:
     - В `crawler_media.py:_handle_page_images` жёстко возвращать `return` при `adapter.name == "teacher_reviews"` или `source.get("source_type") == "teacher_reviews"`.
     - В `WEB_PHOTO_PAGE_NOISE_RE` добавить `/prepods/`, `mai-sten\.online`, `studzona\.com`, `/teachers/`.
     - В `extract/image_filters.py`: добавить `prepods_` в `NOISE_PATH_MARKERS`. Для `ASSET_DIRS` (`images`, `img`, `media`): если в родительских папках есть маркеры `coursework`, `diplom`, `report`, `otchet`, `practice`, `семестр`, `тема`, `вариант`, OR если в этой директории `>= 2` изображений (проверка `by_dir >= 2` в `filter_github_images` делается для кандидатов, не содержащих явных `NOISE_PATH_MARKERS`/`NOISE_NAME_RE`), галерея не отсеивается ложно!
   - `mai_official.py`, `teacher_reviews.py`: перед матчингом `FIO_RE` / `FIO_LIKE_RE` применять `_split_camelcase_fio` (`re.sub(r"([а-яё])([А-ЯЁ])", r"\1 \2", text)`).
   - `mai_sveden.py:_department_page_url`: использовать `urlsplit`/`urljoin`, чтобы URL корректно собирался и без хвостового `/`.
   - `crawler.py`, `github_ingest.py`, `yandex_disk.py`, `pipeline/materials.py`: передавать `source_url` в `POST /internal/ingest/material` для HTTP-источников (`github_mai`, `gitlab`, `universal`, `mai_official`, `yandex_disk`) и сохранять его в `materials.source_url`. Для `telethon` (и приватных чатов) `source_url=""` (`NULL` в `materials`).

---

### 4.3. Решение B: Спецификация «Центра источников» в `/admin`

#### Инварианты безопасности и архитектуры
1. **Изоляция секретов Telegram (Least Privilege):** `backend` **не имеет доступа** к `tg_user.session`, `TG_SESSION_STRING`, `TG_API_ID`, `TG_API_HASH`. Вся работа с Telethon (`list_dialogs`, `fetch_topics`, резолв `username`/`chat_id`) выполняется строго в `scraper` / `tg_collector` под `telegram.lock`.
2. **Защита личных переписок:** `tg/types.py:dialog_view()` на уровне парсера Telethon отсекает все личные диалоги (`is_user=True`, `User` entity). `scraper` отправляет в `backend` **исключительно** каналы, супергруппы, группы и публичные топики форумов (`channel|megagroup|group`).
3. **AST-чистота и `100% response_model`:** `backend/app/routers/scraper_admin.py` не импортирует `redis`, `minio`, `sqlalchemy.select/text`; работа с очередью Redis `scraper:sync_requests` инкапсулирована в `source_center_service.py` / `source_commands.py`, SQL — в `scraper_admin_repo.py`. Все новые ручки имеют строгий Pydantic v2 `response_model`.

#### Спецификация Backend API (роутеры `/scraper/*` и `/internal/scraper/*`)

**Публичные (Admin, `Depends(require_admin)`):**
1. **Блок 1 — Сайты (`Web`) и общие источники:**
   - `GET /scraper/sources` (`response_model=list[SourceOut]`) — расширенная отдача `SourceOut`:
     - Новые поля: `display_title: str | None`, `tg_username: str | None`, `tg_topic_id: int | None`, `tg_link: str | None` (вычисляемая ссылка `https://t.me/<tg_username>` или `https://t.me/c/<clean_id>/<topic_id>`), `items_collected: int = 0` (`COUNT(*) FROM scraped_items_queue WHERE source_id=...`), `materials_published: int = 0` (`COUNT(DISTINCT m.id) FROM scraped_items_queue q JOIN materials m ON m.id=q.material_id WHERE q.source_id=... AND m.moderation_status='approved'`).
     - Агрегация выполняется одним `GROUP BY source_id` в `scraper_admin_repo.list_sources()` (без N+1).
   - `POST /scraper/sources/{source_id}/run` (`response_model=SourceRunOut`):
     - Помимо `request_source_run(db, source)` (выставления `run_requested_at = now()`), если `source.source_type == 'telegram'`, кладёт задачу `{"kind": "tg", "ref": source.chat_ref or str(source.tg_chat_id)}` в `scraper:sync_requests`! Если `adapter_name == 'yandex_disk'` или `universal` — кладёт `{"kind": "site", "source_id": source.id, "url": source.base_url}`.
   - `PATCH /scraper/sources/{source_id}` (`response_model=SourceOut`):
     - При изменении `is_active` у `source_type == 'telegram'` синхронизирует состояние с конфигами (`tg_channels.yaml` / `tg_chats.txt` через `source_commands`) и `tg_dialog_candidates.is_enabled`.
   - `POST /scraper/sources/add-site` (существует) — поддержка в UI для ручного добавления сайта/Я.Диск-папки.

2. **Блок 2 — Реестр GitHub и GitLab репозиториев (`tracked_repositories`):**
   - `GET /scraper/repositories` (`response_model=TrackedRepoListOut`) — параметры `provider: all|github|gitlab`, `status: all|active|paused|error`, `q: str`, `limit`, `offset`. Возвращает `items: list[TrackedRepositoryOut]`, `total: int`, `counts: dict`.
     - `TrackedRepositoryOut`: `id`, `source_id`, `provider`, `full_name`, `html_url`, `default_branch`, `last_commit_sha`, `last_status`, `last_error`, `files_total`, `files_ingested`, `pending_files_count`, `materials_published` (из join с `scraped_items_queue`+`materials`), `institute_number`, `is_seed`, `is_active`, `last_crawled_at`.
   - `POST /scraper/repositories` (`response_model=AddRepoOut`, заменяет/дополняет `add-github`): принимает `{value: str}` (URL GitHub, URL GitLab или `owner/repo`), валидирует формат и SSRF, создаёт/активирует запись в `tracked_repositories` (и добавляет в `seed_repos` при `github`), ставит задачу `{"kind": "github"|"gitlab", "repo": full_name, "repo_id": repo.id}` в `scraper:sync_requests`.
   - `PATCH /scraper/repositories/{repo_id}` (`response_model=TrackedRepositoryOut`): включение/пауза (`is_active`), сброс статуса.
   - `POST /scraper/repositories/{repo_id}/run` (`response_model=RepoRunOut`): ставит точечную задачу обхода конкретного репозитория в `scraper:sync_requests`.

3. **Блок 3 — Telegram-каналы и закрытые группы:**
   - Использует расширенный `GET /scraper/sources?source_type=telegram` (или фильтрацию на клиенте/бэкенде по `source_type='telegram'`) + `POST /scraper/sources/add-tg` + `PATCH /scraper/sources/{id}` + `POST /scraper/sources/{id}/run`.
   - Для отображения ссылок: сервис формирует `tg_link`:
     - если `tg_username` задан → `https://t.me/{tg_username}` (если есть `tg_topic_id > 0` → `https://t.me/{tg_username}/{tg_topic_id}`);
     - иначе если `tg_chat_id` начинается с `-100` → `clean_id = str(abs(tg_chat_id))[3:]`, ссылка `https://t.me/c/{clean_id}/{tg_topic_id or 1}`.

4. **Блок 4 — Журнал Discovery (`discovered_sources`):**
   - Расширение `GET /scraper/discovered` (`response_model=DiscoveredPageOut` или новый `GET /scraper/discovered/list` `response_model=DiscoveredListOut`, чтобы не ломать существующий контракт для бота, если бот вызывает `/scraper/discovered` как `list[DiscoveredSourceOut]`! Проверим: бот/тесты ждут `list[DiscoveredSourceOut]` от `GET /scraper/discovered`, поэтому либо добавить `GET /scraper/discovered/page` с `total` и фильтрами `status`, `source_type`, `q`, `limit`, `offset`, либо использовать `GET /scraper/discovered` с `limit=200` + `discovered/summary`!). Лучше завести явный `GET /scraper/discovered/page` (`response_model=DiscoveredPageOut` с `items`, `total`, `counts_by_status`), сохранив 100% обратную совместимость `GET /scraper/discovered`.
   - Существующие `POST /scraper/discovered/{id}/approve` и `POST /scraper/discovered/{id}/reject` при `approve` автоматически обновляют и `tracked_repositories` (для `github`/`gitlab`), и `web_sources` (для `telegram`/`website`/`cloud_folder`).

5. **Блок 5 — Безопасный импорт учебных чатов из Telegram (`tg_dialog_candidates`):**
   - `GET /scraper/tg-dialogs` (`response_model=TgDialogListOut`): возвращает `{items: list[TgDialogCandidateOut], total: int, last_synced_at: datetime | None, refresh_queued: bool}` с фильтрами `q` и `kind` (`all|channel|megagroup|group`).
   - `POST /scraper/tg-dialogs/refresh` (`response_model=OkOut`): ставит в Redis `scraper:sync_requests` команду `{"kind": "tg_dialogs_refresh"}`. `scraper` на ближайшем тике (интервал 30–60 с) читает `gateway.list_dialogs()` (+ топики для форумов) и пушит отфильтрованный список в `POST /internal/scraper/tg-dialogs`.
   - `POST /scraper/tg-dialogs/enable` (`response_model=TgDialogEnableOut`): тело `{dialog_ids: list[int], default_institute_id: int | None = None, trigger_sync: bool = True}`. Для каждого выбранного диалога (с `kind IN ('channel', 'megagroup', 'group')`) создаёт/активирует запись в `web_sources` (`display_title`, `tg_username`, `tg_chat_id`, `tg_topic_id`, `default_institute_id`, `is_active=True`), проставляет `tg_dialog_candidates.is_enabled=True, source_id=...`, синхронизирует `tg_channels.yaml` / `tg_chats.txt`, и при `trigger_sync=True` ставит задачи `{"kind": "tg", "ref": ...}` в `scraper:sync_requests`.
   - `POST /scraper/tg-dialogs/disable` (`response_model=TgDialogDisableOut`): отключает выбранные диалоги в `web_sources` и конфигах.

**Внутренние (Scraper → Backend, `Depends(require_ingest_token)`):**
- `POST /internal/scraper/tg-dialogs` (`response_model=OkOut`): принимает батч групповых диалогов от `scraper`, валидирует `kind in ('channel', 'megagroup', 'group')` (на уровне Pydantic `Literal` — личные чаты не пройдут даже валидацию схемы!) и делает upsert в `tg_dialog_candidates`.
- `POST /internal/scraper/repositories/sync` (`response_model=OkOut`): обновление статуса, `last_commit_sha`, `files_total`, `files_ingested`, `pending_files_count`, `last_error` в `tracked_repositories` после каждого прохода GitHub/GitLab.

#### Потоки UI во вкладке `/admin` → «Скрапер и квоты DeepSeek»
Декомпозируем `ScraperQuotasTab.tsx` (`<= 220 L`) как навигационный хаб с внутренними подвкладками (`Tabs` из `shadcn/ui`):
1. **Обзор, квоты и запуски** (текущие `DeepSeekQuotaCards` + карточки здоровья `scraper` + `CrawlRuns` таблица).
2. **Сайты (`Web`):** `ScraperSourcesTable.tsx` (`<= 280 L`, отфильтровано `source_type != 'telegram' && adapter_name != 'github_mai'`), кликабельная ссылка `base_url`, колонка «Собрано / В каталоге», inline-форма добавления URL сайта / Я.Диск (`SourceCenterAddForms.tsx`).
3. **GitHub и GitLab (`tracked_repositories`):** `SourceCenterReposPanel.tsx` (`<= 320 L`) — фильтр по провайдеру (`Все`, `GitHub`, `GitLab`) и статусу, поиск по `owner/repo`, кликабельная ссылка на репозиторий, короткий SHA, счётчик `скачано / осталось / в каталоге`, кнопки «Запустить» и «Пауза/Включить», форма добавления нового репозитория.
4. **Telegram-каналы и группы (`source_type='telegram'`):** `SourceCenterTgPanel.tsx` (`<= 320 L`) — человеческое название (`display_title`), кликабельная ссылка `https://t.me/...` или `https://t.me/c/...`, топик (если форум), привязанный институт, счётчик материалов, статус последней синхронизации, кнопки «Синхронизировать», «Пауза/Включить», форма ручного добавления (`@handle` / `-100...`) и кнопка **«Импорт из аккаунта Telegram»**, открывающая `SourceCenterTgImportModal.tsx` (`<= 300 L`).
   - Внутри `SourceCenterTgImportModal`: кнопка «Обновить список из Telegram» (запускает refresh и опрашивает `GET /scraper/tg-dialogs` каждые 3 с до появления свежего `synced_at` с таймаутом 30 с), поиск по названию, фильтр типа (`Канал / Группа / Форум`), чекбоксы для массового выбора, выбор института по умолчанию (`Select` из `shadcn/ui`) и кнопка «Подключить выбранные и запустить сбор».
5. **Журнал Discovery (`discovered_sources`):** `SourceCenterDiscoveryPanel.tsx` (`<= 320 L`) — сводка за 24 ч, табы статуса (`Кандидаты`, `Одобренные`, `Отклонённые`), фильтр по типу (`telegram`, `github`, `gitlab`, `website`, `cloud_folder`), скор, источник находки (`discovered_from`), `preview_meta` бейджи, кликабельный URL, кнопки «Одобрить» и «Отклонить».

---

## 5. План тестов (закрытие слепых зон + приёмка F.3)

### 5.1. Ликвидация слепых зон Аудита 1B (`scraper/tests/**` и `backend/tests/**`)
1. **`test_f3_repository_imports_and_sql.py`** *(закрывает слепую зону `SCR-001`, `SCR-004`, `SCR-010`)*:
   - Без моков вызывает реальные функции `repository.count_materials_with_contacts`, `materials_with_contacts`, `count_chunks_with_contacts`, `chunks_with_contacts`, `duplicate_material_pairs`, `resolve_schedule_teacher` (на мокнутой БД-сессии) — гарантируя отсутствие `ModuleNotFoundError` на ленивых импортах.
   - Проверяет `full_sync._evaluate("autonomous_maintenance", {"modules": {"pii": {"error": "Boom"}}})` → строго `status == "failed"`.
   - Проверяет наличие `"reports maintenance:"` в `LOCKED_QUARANTINE_NOTE_PREFIXES` и `VISION_AUDIT_CANDIDATES_SQL`, наличие `m.subject_id` в `open_report_rows`, и что `AUTOHEAL_FAST_CANDIDATES_SQL` исключает `moderation_status = 'rejected'`.
   - Проверяет SQL `duplicate_material_pairs` на band-пересечении `b0..b6`.
2. **`test_f3_core_resilience.py`** *(закрывает `SCR-002..011`, `REC-001`, `PII-004`)*:
   - `SubjectMatcher` на 1 654 предметах с непустыми алиасами: `len(matcher.reference) <= 24`, размер system-промпта `< 5 000` символов, `classify_material` возвращает непустой `subject_id`; `build_profiler_system` учитывает релевантность био, а не только срез `[:40]` на «А».
   - `staged.py`: 5 ошибок ингеста с проверкой `next_retry_at` переводят элемент в `failed` (нет бесконечного ретрая).
   - `classify_index`: `_INSTITUTE_FOLDER_RE` не срабатывает на `"упражнения 4.1.1 и 4.1.2"`, `"проекций и 3D"`, `"билеты 14 и 6"`, но срабатывает на `"И-8"` / `"Институт №3"`; `normalize_fio` отсекает `"Республика Бурятия"`, `"Алексея Аркадьевича"`.
   - `locks.py`: многопоточный тест `FileLock(reentrant=True)` из 2 потоков — второй поток не крадёт `fd` первого; конкурентная запись `scheduler_state.json` из 4 потоков не теряет ключи и не падает с `FileNotFoundError`.
   - `fetching.py` / `ssrf.py`: `RobotsCache` fail-closed при редиректах `> 3`; `stream=True` обрывает ответ `> MAX_PAGE_BYTES` до чтения всего тела в RAM; `pgbouncer`, `ml-service`, `redis-cache` запрещены в `ssrf.py` и `ssrf_guard.py`; `make_client` имеет `trust_env=False`.
   - `legacy_backup_gc`: при `LEGACY_BACKUP_GC_ENABLED=false` `dry_run=False` не создаёт `outbox_events` и не очищает `legacy_storage_key`.
   - Обновление `test_b1_legacy_pdf_backfill.py` и тест `PII-004`: анонимный `GET /materials/files/{id}/download` для `sanitization_status='legacy'` → `403`, админ с `X-Admin-Token` → `200`.
3. **`test_f3_adapters_github_tg_cloud.py`** *(закрывает `ADP-001..010`)*:
   - **GitHub/GitLab:** мок-репозиторий с 35 файлами, `tasks/lab1.zip`, `src/main.py`, `README.md` (оглавление со ссылками на `tasks/lab1.zip`), `Add your files` шаблоном GitLab (>1500 симв.), `titlepage.tex`, `doc.djvu` и 301-редиректом `fetch_repo_head_shas` → проверяется добор всех >15 файлов за 2 тика без ложного `done`, передача контекста `README.md` в `tasks/lab1.zip`, отброс `Add your files` и `titlepage.tex`, отсутствие `ValueError` на `.djvu`, корректный парсинг GitLab-дерева.
   - **Telegram:** документный альбом из 3 PDF и смешанный альбом (2 фото + 2 PDF) через `harvester_sync.sync_tg_channels` и `tg.pipeline.TgPipeline` — все документы доходят, ни один из `unit[1:]` не потерян; при срабатывании `per_channel_limit` граничный `unit` не пишется в `deduper`; короткий пост с `https://disk.yandex.ru/d/...` принимается в `select_post`; проброс `default_institute_id`; `backfill_originals` не пропускает `ReadTimeout`.
   - **Я.Диск:** `yandex.resolve()` на папке с `250` элементами и `200 OK` на `/download` у папки всё равно вызывает `resolve_folder()` и добирает все `250` элементов по `offset=200`.
   - **Web / `teacher_reviews`:** фикстура HTML страницы `mai-sten.online/prepods/03/gridin/` с `prepods_308_gridin.jpg` и 4 картинками — `TeacherReviewsAdapter` извлекает только отзывы, `0` материалов-картинок; `filter_github_images` пропускает галерею `coursework/images/{1,2}.jpg`.
4. **`test_no_ml_imports.py` (расширение):**
   - Добавить `fitz` и `pymupdf` в `FORBIDDEN` и импортировать все новые модули (`scraper.cli.*`, `scraper.maintenance_*`, `scraper.autoheal_*`, `scraper.crawler_*`, `scraper.adapters.gitlab_mai`, `scraper.tg.pipeline_candidates`, `scraper.tg.discover_scoring`) + проверить `scraper/Dockerfile` и `scraper/requirements.txt` на отсутствие `pytest` в prod-зависимостях.
5. **Backend & Frontend тесты Центра источников (`test_b5_admin_api.py` + `test_f3_sources_center.py` + `test_w5_02_architecture_and_contracts.py`):**
   - ASGI и live-E2E тесты всех новых ручек `/scraper/repositories*`, `/scraper/tg-dialogs*`, `/scraper/discovered/page`, `/internal/scraper/tg-dialogs` (`0` личных чатов `User` — проверка `422` при попытке передать `kind='user'`), проверка `tg_link` для публичных `@username` и приватных `-100...` чатов, проброс и сохранность `materials.source_url` (`NULL` для `telethon`, URL для `github_mai`).
   - Обязательные регрессии после всех правок:
     - `python -m tests.test_w5_02_architecture_and_contracts` (100% `response_model`, AST-чистота роутеров, все модули `<= 650 L`, `redis`/`minio` SDK);
     - `python -m tests.test_schema_parity` и `python -m tests.test_fresh_db_smoke` (`100%` индексированных FK, 1 head Alembic);
     - `pytest` всего сьюта `scraper/tests/`;
     - `npm run lint` / `tsc --noEmit && npm run build` во `frontend/` (`0` `: any`, `0` `console.*`, все новые UI-компоненты `<= 350 L`);
     - Проверка `llm_budget:*` дельта = `0.0000000¥` во всех тестах (все LLM-вызовы под `stub`/моками).
