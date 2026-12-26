# 01_scraper_core_pipeline_db.md — Аудит ядра `scraper`, пайплайна, автохила и БД

> Режим: STRICT READ-ONLY. Записи добавляются немедленно по протоколу «нашёл → сразу записал» (`ID: SCR-001, SCR-002...`).

## Метрики и сводка потока

- **Проверено файлов (построчно, от 1-й до последней строки):** `65 / 65`
- **Находок зафиксировано:** `11` (`P0`: `1`, `P1`: `5`, `P2`: `4`, `P3`: `1`)
- **Ключевые факты живого стенда (SELECT-срез на 2026-12-26):**
  - `web_sources`: 47 записей (вкл. `id=401` `Сайт: gitlab.com` с `is_active=false`, `id=509` `TG: @mai_test`, `empty_runs_count=24..26` у 12 источников).
  - `scraped_items_queue`: 2 810 `approved` (из них **12** без `material_id`, в т.ч. **6** с `moderation_note='ingest failed'`), 256 `rejected`, 1 `pending`.
  - `materials`: 2 799 всего (`2 187` `approved`, `583` `rejected`, `29` `pending`), в т.ч. `354` `ready|rejected|dirty` с `heal_retry_count=3`, `81` `ready|approved|dirty` с `heal_retry_count=3` (из них 47 имеют `subject_id`), `675` `approved` без `institute_id` (`422` с `markup_quality='unknown'`), `4` `status='failed'` (`NoSuchKey` в MinIO).
  - Невычищенные ПДн/контакты в БД (из-за падения `run_pii`): `2` `approved` материала (`id=487, 2255`) и `728` чанков `document_chunks` подпадают под `SQL_CONTACT_PATTERN`; `10` `approved` материалов `anonymous-source` подпадают под `ANONYMOUS_TITLE_PII_PATTERN` (включая `id=3020` `'ИвченкоМатвей lr2 prez'` и `id=3174` `'ИвченкоМатвей lr4 prez'`).
  - `subjects` / `subject_aliases`: `1 654 / 1 654` предметов имеют алиасы → `SubjectMatcher.reference` раздут до `1 654` строк (`74 689` символов в системном промпте DeepSeek вместо 24).
  - `teachers`: мусорные/инвертированные записи (`id=1389` `'Анатолий Васильевич'`, `1458` `'Игорь Кан'`, `1518` `'Алексея Аркадьевича'`, `1656` `'Зои Ивановны'`, `2210` `'Республика Бурятия'`, `2236` `'Доска Нет'`).

## Находки (`SCR-*`)

### [SCR-001] [P0] Сломанные относительные импорты в `scraper/repository/` выводят из строя `run_pii`, `duplicate_material_pairs` и `resolve_schedule_teacher`
- **Категория:** `PII-Leak` / `ScraperBug`
- **Локация:**
  - `scraper/scraper/repository/cleanup_repo.py:L196, L208, L290, L304` (`count_materials_with_contacts`, `materials_with_contacts`, `count_chunks_with_contacts`, `chunks_with_contacts`)
  - `scraper/scraper/repository/materials_repo.py:L393` (`duplicate_material_pairs`)
  - `scraper/scraper/repository/schedule_repo.py:L147` (`resolve_schedule_teacher`)
  - `scraper/scraper/full_sync.py:L396-L404` (`_evaluate`)
- **Суть бага:** При декомпозиции `repository.py` в пакет `scraper/repository/*.py` (W5-02) в 6 ленивых импортах внутри функций остался одноточечный относительный импорт `from .<module>` вместо `from ..<module>`:
  1. `cleanup_repo.py` импортирует `from .pii_sanitizer import SQL_CONTACT_PATTERN` → `ModuleNotFoundError: No module named 'scraper.repository.pii_sanitizer'`. Из-за этого модуль `pii` (`maintenance.run_pii` и вложенный `run_anonymous_pii`) падает при первом же запросе и **не работает вообще**.
  2. `materials_repo.py` импортирует `from .extract.image_dedup import hamming_distance` → `ModuleNotFoundError: No module named 'scraper.repository.extract'`. Ломает поиск дублей в `autoheal-deep` и `recheck-all`.
  3. `schedule_repo.py` импортирует `from .teachers.normalize import normalize_fio` → `ModuleNotFoundError: No module named 'scraper.repository.teachers'`. Ломает привязку/создание преподавателей в `sync-schedule-structure`.
  4. Дополнительно `full_sync._evaluate("autonomous_maintenance", ...)` (`full_sync.py:L396-L404`) суммирует только числовое поле `stats.get("errors")` и игнорирует строковый ключ `stats.get("error")` (который ставит `maintenance.py:L1257` при исключении в модуле). Поэтому провал `pii` маскируется в `scheduler_state.json` как `status: "ok", ошибок=0`.
- **Доказательство (PoC / Цифры по БД):**
  - В `/app/.state/maintenance.log` (прогоны `2026-12-26 03:05:58` и `2026-12-26 14:45:12`):
    `"pii": {"error": "ModuleNotFoundError: No module named 'scraper.repository.pii_sanitizer'"}`.
  - При этом в `/app/.state/scheduler_state.json`:
    `"autonomous_maintenance": {"status": "ok", "detail": "модули=tree,pii,dossiers,storage,reports, ошибок=0"}`.
  - Живой вызов `repository.duplicate_material_pairs()` в контейнере `scraper` падает с `ModuleNotFoundError: No module named 'scraper.repository.extract'`.
  - Следствие в БД: `2` `approved|ready` материала (`id=487, 2255`) и `728` чанков `document_chunks` содержат совпадения `SQL_CONTACT_PATTERN`, а `10` `approved` материалов `anonymous-source` подпадают под `ANONYMOUS_TITLE_PII_PATTERN` (включая `id=3020` `'ИвченкоМатвей lr2 prez'` и `id=3174` `'ИвченкоМатвей lr4 prez'`).
- **Влияние на студента / систему:** Ретро-очистка ПДн (телефоны, почты, `t.me`, ники, латинские фамилии в заголовках) полностью отключена и молча рапортует об успехе; поиск дублей в `autoheal-deep` и резолвер преподавателей расписания неработоспособны.

### [SCR-002] [P1] `SubjectMatcher` раздувает системный промпт DeepSeek до 74.7 КБ (`1 654` предметов), `classify_material` возвращает `subject_id=None`, а `build_profiler_system` берёт только первые 40 предметов на «А»
- **Категория:** `ScraperBug` / `WrongSubject`
- **Локация:**
  - `scraper/scraper/ai/classifier.py:L73-L84` (`SubjectMatcher.__init__`), `L312-L338` (`classify_material`)
  - `scraper/scraper/ai/prompts.py:L114-L122` (`build_profiler_system`)
  - `scraper/scraper/repository/teachers_repo.py:L102-L133` (`list_subjects`)
- **Суть бага:**
  1. В `SubjectMatcher.__init__` комментарий обещает компактный список из «24 базовых предметов» (`reference = [s for s in self.subjects if s.get("aliases")]`, и срез `[:24]` стоит только в ветке `if not reference:`). После миграции `subject_aliases` (`W2-03`) функция `repository.list_subjects()` объединяет алиасы из `subject_aliases` и возвращает непустой `aliases` для **всех 1 654 предметов**. В итоге в `build_classifier_system(matcher.reference)` попадают все `1 654` названий вместо 24.
  2. При ответе DeepSeek `classify_material()` жёстко возвращает `"subject_id": None` (`L326`), хотя название уже сопоставлено через `matcher.match(subject_source)` и в `SubjectMatcher` есть метод `subject_id_for()`.
  3. В профилировщике `build_profiler_system(subjects)` делает `(subjects or [])[:40]` по списку из `list_subjects()`, отсортированному `ORDER BY canonical_name`. В результате модель в промпте «СПИСОК ДОПУСТИМЫХ ПРЕДМЕТОВ» видит только первые 40 предметов на букву «А» (нет ни «Математический анализ», ни «Физика», ни «Программирование»).
- **Доказательство (PoC / Цифры по БД):**
  - В БД `subjects = 1 654`, `subject_aliases` покрывает `1 654 / 1 654` предметов.
  - Выполнение `build_classifier_system(SubjectMatcher(repository.list_subjects()).reference)` в контейнере `scraper` дало: `reference len: 1654`, `system_prompt chars: 74689` (~20–25 тыс. входных токенов на каждый вызов DeepSeek).
- **Влияние на студента / систему:** Каждый вызов DeepSeek-классификатора сжигает в ~20 раз больше входных токенов и денег, снижается точность выбора канонических названий дисциплин в досье преподавателей, а потребители `classify_material()` без обходного вызова `subject_id_for()` получают `subject_id=None`.

### [SCR-003] [P1] `autoheal_fast` и `reset_stale_processing` гробят `failed`-материалы, тратят DeepSeek на `354` `rejected`-записи и оставляют `675` `approved`-материалов без института
- **Категория:** `ScraperBug` / `DataLoss`
- **Локация:**
  - `scraper/scraper/repository/maintenance_repo.py:L57-L84` (`AUTOHEAL_FAST_CANDIDATES_SQL`), `L161-L178` (`reset_stale_processing`)
  - `scraper/scraper/repository/cleanup_repo.py:L131-L163` (`update_material_tree`)
  - `scraper/scraper/autoheal.py:L119-L144` (`_llm_repair_material`), `L670-L796` (`run_autoheal_fast`)
  - `scraper/scraper/maintenance.py:L884-L896` (`run_storage`)
- **Суть бага:**
  1. `AUTOHEAL_FAST_CANDIDATES_SQL` не фильтрует по `m.moderation_status`, поэтому берёт в работу материалы с `moderation_status = 'rejected'`. `run_autoheal_fast` гоняет их через `TreeResolver` и DeepSeek LLM (`_llm_repair_material`), пока `heal_retry_count` не дойдёт до 3.
  2. `reset_stale_processing(1)` в ночном `run_storage` переводит зависшие `processing > 1 ч` сразу в `status = 'failed'` (минуя `run_processing_watchdog`). При этом `run_autoheal_fast` хотя и выбирает `m.status = 'failed'`, но **не вызывает `_post_reprocess`**, а лишь пытается дозаполнить `subject_id` и сжигает попытки `heal_retry_count`.
  3. Если у материала уже есть `subject_id IS NOT NULL`, но `ai_confidence < 0.7`, `_llm_repair_material` возвращает `subject_id`, однако `update_material_tree` использует `COALESCE(m.subject_id, :subject_id)` и не обновляет ни `subject_id`, ни `scraped_items_queue.ai_confidence`. Материал 3 раза вызывает LLM и застревает в `dirty`.
  4. Если при `subject_id IS NULL` `TreeResolver` нашёл только `institute_id` (`updates = {"institute_id": ...}`), условие `if not updates` (`autoheal.py:L722`) не пускает в LLM, но `heal_retry_count` инкрементируется.
  5. Материалы, у которых `subject_id` появился позже (после исчерпания `heal_retry_count = 3`), никогда не перепроверяются из-за `WHERE m.heal_retry_count < 3` и навсегда остаются `markup_quality = 'dirty'`. Обратно: материалы с `subject_id IS NOT NULL`, но `institute_id IS NULL` и `markup_quality = 'unknown'` старше 24 ч никогда не попадают в `autoheal_candidates`.
- **Доказательство (Цифры по БД):**
  - `ready | rejected | dirty`: **354** строки (все 354 с `no_subj=354` и `heal_retry_count=3`).
  - `ready | approved | dirty`: **81** строка (все 81 с `heal_retry_count=3`; из них **47** уже имеют `subject_id` и `ai_conf >= 0.9`, например `id=716, 827, 838, 844, 849, 856`, и для них `is_clean_state() == True`, но статус остался `dirty`).
  - `failed | approved | dirty`: **1** строка (`id=3532`, `heal_retry_count=3`).
  - `approved` с `institute_id IS NULL`: **675** материалов (из них `422` с `markup_quality='unknown'`, `466` с `heal_retry_count=0`).
- **Влияние на студента / систему:** Бесполезный расход лимита DeepSeek на отклонённый мусор; `failed`-материалы не восстанавливаются; почти треть одобренных материалов (`675 / 2 187`) остаётся непривязанной к институту в дереве навигации.

### [SCR-004] [P1] Материалы из карантина жалоб (`reports`) не защищены от `Vision-аудита`; в `open_report_rows` потерян `subject_id`, а `wrong_meta` матчит старые поля
- **Категория:** `JunkContent` / `ScraperBug`
- **Локация:**
  - `scraper/scraper/repository/maintenance_repo.py:L39-L45` (`LOCKED_QUARANTINE_NOTE_PREFIXES`), `L109-L115` (`VISION_AUDIT_CANDIDATES_SQL`), `L361-L407` (`open_report_rows`, `quarantine_material_for_report`)
  - `scraper/scraper/maintenance.py:L997-L999` (`metadata_updates_from_report`), `L1034-L1085` (`run_reports`)
- **Суть бага:**
  1. При подтверждении жалобы `category='trash'` функция `run_reports` переводит материал в карантин (`moderation_status = 'pending'`, `moderation_note = "reports maintenance: подозрение на мусор"`). Однако префикс `"reports maintenance:"` **не включён** ни в `LOCKED_QUARANTINE_NOTE_PREFIXES`, ни в `NOT LIKE`-условия `VISION_AUDIT_CANDIDATES_SQL`. На следующем тике `autoheal-fast` (`run_vision_audit`) такой материал будет подобран как `pending` от `scraper` и отправлен в `reprocess`, где DeepSeek Vision может повторно перевести его в `approved`.
  2. SQL в `open_report_rows()` (`maintenance_repo.py:L361-L370`) не выбирает `m.subject_id`. Поэтому в `metadata_updates_from_report()` выражение `int(found_id) != int(row.get("subject_id") or 0)` всегда истинно (`!= 0`).
  3. В `run_reports()` для жалоб `wrong_meta` вызывается `index.match(row.get("title"), row.get("description"), row.get("discipline"), row.get("report_description"))` на объединённом тексте со старыми полями материала. Если старое ошибочное название/дисциплина содержит более длинное совпадение в `SubjectIndex`, бесплатное правило вернёт старый предмет (`free_skipped`), LLM не вызовется, `update_material_meta_fields` вернёт `changes={}` и жалоба останется висеть открытой.
- **Доказательство (Трассировка кода):**
  - `maintenance_repo.py:L394-L407` пишет `moderation_note = :note`, куда `maintenance.py:L1065` передаёт `"reports maintenance: подозрение на мусор"`.
  - `maintenance_repo.py:L109-L115` исключает только `'W0-01:%'`, `'AI Vision: карантин ПДн%'`, `'auto-quarantine:%'`, `'auto_quarantine:%'`, `'Карантин %'`.
- **Влияние на студента / систему:** Забракованные по жалобам студентов мусорные файлы могут возвращаться в выдачу через Vision-аудит; жалобы `wrong_meta` на неверный предмет пропускаются без вызова LLM.

### [SCR-005] [P1] `staged.py` теряет или бесконечно переотправляет `approved` элементы из `scraped_items_queue` через `mark_item_ingested(..., None, "ingest failed")`
- **Категория:** `DataLoss` / `ScraperBug`
- **Локация:**
  - `scraper/scraper/pipeline/staged.py:L112-L129` (`ingest_approved_staged`)
  - `scraper/scraper/repository/materials_repo.py:L97-L103` (`mark_item_ingested`), `L193-L209` (`approved_staged_items`)
- **Суть бага:** При исключении в `_ingest_item` или возврате `ingest_file` без `material_id` (HTTP 5xx, таймаут сети или HTTP 200 дубля без ключа `material_id`) `ingest_approved_staged()` вызывает `mark_item_ingested(item_id, None, "ingest failed")`. Это сохраняет `moderation_status = 'approved'` и `material_id = NULL` без счётчика попыток и backoff. На каждом тике планировщика элемент заново выбирается и отправляется в `backend`, пока staging-файл не удалится по LRU-лимиту (`tg_staging_max_mb`), после чего `staging.resolve_file` вернёт `None` и элемент уйдёт в `failed` или останется висеть `approved` с `material_id IS NULL`.
- **Доказательство (Цифры по БД):**
  - В `scraped_items_queue` найдено **12** записей с `moderation_status = 'approved' AND material_id IS NULL`:
    - **6** записей с `moderation_note = 'ingest failed'` (`id = 1354, 1562, 1563, 1622, 2226, 3010`, все с `staging_path = NULL` — файлы потеряны);
    - **6** записей с `ingested from telegram (photo)` / `deterministic anti-noise (tg_mai photo)` (`id = 862, 863, 1359, 2224, 2231, 3168`) без `material_id`.
- **Влияние на студента / систему:** Одобренные модератором учебные материалы из Telegram не попадают в библиотеку или порождают цикличную нагрузку на `/internal/ingest/material` до удаления файла из `/staging`.

### [SCR-006] [P1] Ложное определение института по союзу «и» в `_INSTITUTE_FOLDER_RE` и инвертированные/мусорные ФИО в `normalize_fio` / `TeacherIndex.resolve`
- **Категория:** `WrongSubject` / `BadNaming` / `ScraperBug`
- **Локация:**
  - `scraper/scraper/classify_index.py:L25-L27` (`_INSTITUTE_FOLDER_RE`), `L232-L242` (`TeacherIndex.resolve`), `L245-L270` (`GroupIndex`)
  - `scraper/scraper/teachers/normalize.py:L27-L60` (`normalize_fio`)
- **Суть бага:**
  1. `_INSTITUTE_FOLDER_RE` использует флаг `re.IGNORECASE` для шаблона `И\s*[-_ ]?(\d{1,2})(?!\d)`. Русский союз «и» перед числом 1..14 в любом названии/пути/тексте (`"варианты 1 и 2"`, `"чертежи и 3D-модель"`, `"билеты 14 и 6"`) ложно определяется как Институт №1..14 в `detect_institute_number()`.
  2. `TeacherIndex.resolve()` и `normalize_fio()` всегда считают `tokens[0]` фамилией. Для имён в формате `"Имя Отчество Фамилия"` / `"Имя Фамилия"`, родительного падежа или мусорных строк из HTML в таблицу `teachers` попадают невалидные фамилии и сущности.
  3. `GroupIndex` использует 6-символьный префикс `key[:6]`, что создаёт коллизии для двузначных институтов (`М10О-201Б-25` и `М10О-202Б-25` оба → `м10о20`) и разных уровней (`М8О-201Б-25` и `М8О-201М-25` → `м8о201`).
- **Доказательство (PoC / Цифры по БД):**
  - Прогон `_INSTITUTE_FOLDER_RE` по заголовкам `approved`-материалов в БД дал **24** совпадения, из них большинство ложные:
    - `id=835` (`institute_id=10`): `'§1. Present Simple vs. Present Continuous упражнения 4.1.1 и 4.1.2'` → ложный Инст. №4;
    - `id=1156` (`institute_id=8`): `'Задания по математическому анализу: варианты 23 и 14'` → ложный Инст. №14;
    - `id=2026` (`institute_id=NULL`): `'Конспект по начертательной геометрии: построение проекций и 3D моделирование'` → ложный Инст. №3;
    - `id=2963` (`institute_id=3`): `'Билеты по электротехнике... (билеты 14 и 6)'` → ложный Инст. №6;
    - `id=3001` (`institute_id=NULL`): `'Экзаменационные билеты по ТОЭ (Тема 3, билеты 8 и 9)...'` → ложный Инст. №9.
  - В таблице `teachers` реально присутствуют сломанные записи: `id=1389` (`'Анатолий Васильевич'`, `surname='анатолий'`, `98` отзывов), `id=1458` (`'Игорь Кан'`, `surname='игорь'`, `17` отзывов), `id=1518` (`'Алексея Аркадьевича'`, `surname='алексея'`), `id=1656` (`'Зои Ивановны'`, `surname='зои'`, `39` отзывов), `id=2210` (`'Республика Бурятия'`, `surname='республика'`), `id=2236` (`'Доска Нет'`, `surname='доска'`).
- **Влияние на студента / систему:** Материалы попадают в неверные институты при сборке; в поиске и профилях преподавателей появляются мусорные карточки и дубли из-за неверной фамилии.

### [SCR-007] [P2] Гонки блокировок (`FileLock._HELD`, `locks.acquire`, параллельный `autoheal_fast`) и потеря обновлений `scheduler_state.json`
- **Категория:** `Concurrency/Memory`
- **Локация:**
  - `scraper/scraper/locks.py:L55-L176` (`FileLock`), `L232-L256` (`acquire`, `release`)
  - `scraper/scraper/scheduler.py:L97-L108` (`tick`)
  - `scraper/scraper/scheduler_jobs.py:L150-L153, L222, L480-L505` (`auto_tg_sync`, `_startup_sync_worker`)
  - `scraper/scraper/maintenance.py:L1119-L1138` (`read_state`, `write_state`)
- **Суть бага:**
  1. `FileLock` (`reentrant=True`) хранит `_HELD[key]` без привязки к `threading.get_ident()` и без счётчика вложенности. Два потока в одном процессе (`scheduler` и `_startup_sync_worker`) при обращении к `pipeline_lock()` оба получат `acquired=True` (`_borrowed=True` у второго), а выход первого закроет `fd` во время работы второго.
  2. `FileLock.__enter__()` не проверяет возврат `self.acquire()`, позволяя войти в блок `with` без лока при забытой проверке `plock.acquired`.
  3. `locks.acquire()` / `locks.release()` для `overnight.lock` и `maintenance.lock` используют неатомарную пару «чтение PID → `write_text`» (TOCTOU-гонка).
  4. Когда `pipeline.lock` занят внешним процессом (`full-sync` / `overnight` / `autonomous_maintenance`), `scheduler.tick()` запускает `_run_autoheal_tasks(..., names=("autoheal_fast",))` **вне `pipeline.lock`** — в результате два процесса одновременно обращаются к DeepSeek и обновляют `materials`.
  5. Несколько потоков/процессов (`scheduler`, `startup-sync`, `web_discovery`, `tg_discovery`, `full-sync`) выполняют неблокирующий цикл `read_state` → модификация → `write_state` над одним файлом `scheduler_state.json` и одним и тем же временным именем `scheduler_state.json.tmp`, что ведёт к потере обновлений (lost update) или `FileNotFoundError` на `.tmp`.
- **Доказательство (Трассировка кода):** `locks.py:L116-L120`, `scheduler.py:L97-L108`, `maintenance.py:L1128-L1137`.
- **Влияние на студента / систему:** Риск параллельного исчерпания квоты/rate-limit DeepSeek, гонок при обновлении `materials` и потери курсоров/прогресса в `scheduler_state.json`.

### [SCR-008] [P2] `web_discovery` регистрирует GitLab как `website` и блокирует весь `gitlab.com`; `full_sync._github_precheck` игнорирует 301-редиректы GitHub
- **Категория:** `ScraperBug`
- **Локация:**
  - `scraper/scraper/web_discovery.py:L164-L189` (`known_source_hosts`, `is_known_source_host`), `L846-L853` (`run_web_discovery`)
  - `scraper/scraper/full_sync.py:L164-L186` (`fetch_repo_head_shas`)
  - `scraper/seed/sources.yaml:L741-L742` (`vitosotdihaet/mai-labs`)
- **Суть бага:**
  1. `run_web_discovery` добавляет найденные репозитории GitLab с `source_type="website"` и `identifier="https://gitlab.com/<owner>/<repo>"`. Когда хотя бы один проект одобряется или попадает в `web_sources`, `known_source_hosts()` извлекает чистый домен `"gitlab.com"`, после чего `is_known_source_host()` отсекает все остальные проекты на `gitlab.com` как `known_domain`. Кроме того, для GitLab-кандидатов в `run_web_discovery` отсутствует проверка на `known`/`rejected` до вызова `propose_candidate`.
  2. `fetch_repo_head_shas()` использует `httpx.Client(timeout=timeout, headers=headers)` без `follow_redirects=True` (по умолчанию в `httpx` редиректы отключены). Переименованные репозитории из `seed_repos` (например `vitosotdihaet/mai-labs` → `mai-fundinf-labs`) отдают HTTP 301, пропускаются при SHA-пречеке и не попадают в `github_repo_shas`.
- **Доказательство (Цифры по БД и state):**
  - В БД есть запись `web_sources`: `id=401, name='Сайт: gitlab.com', source_type='edu_archive', is_active=false`.
  - В `/app/.state/scheduler_state.json` в `github_repo_shas` отсутствует `vitosotdihaet/mai-labs`, хотя он первым указан в `seed/sources.yaml:L742`.
- **Влияние на студента / систему:** Потеря новых учебных проектов с GitLab после первого одобренного проекта; пропуск обновлений в переименованных GitHub-репозиториях при SHA-пречеке.

### [SCR-009] [P2] `maintenance.run_anonymous_pii` безоговорочно стирает `teacher` без `teacher_id`, `run_pii` заменяет `NULL` на `""`, а `run_tree` не обновляет `material_applicability`
- **Категория:** `DataLoss` / `ScraperBug`
- **Локация:**
  - `scraper/scraper/maintenance.py:L651-L681` (`run_anonymous_pii`), `L717-L735` (`run_pii`), `L559-L633` (`run_tree`)
  - `scraper/scraper/repository/cleanup_repo.py:L36-L41` (`ANONYMOUS_TITLE_PII_PATTERN`), `L192-L214` (`anonymous_materials`)
- **Суть бага:**
  1. `anonymous_materials()` выбирает все `approved` `anonymous-source` материалы с `m.teacher_id IS NULL AND coalesce(m.teacher, '') <> ''`, а `run_anonymous_pii()` очищает `teacher = ""` без проверки того, что это реальное ФИО преподавателя (которого нет в справочнике `teachers` или которое вписал модератор). Также `ANONYMOUS_TITLE_PII_PATTERN` (`^[[:space:]]*[0-9]{1,3}[[:space:]]+[a-z]{4,}`) даёт ложные выборки на англоязычных темах (`id=310 '2 lecture linear regression'`, `id=373 '02 thomas algoritm'`).
  2. `run_pii()` при изменении `title` передаёт в `update_material_public_fields` результат `pii_sanitizer.mask_contacts(row.get("description"))` — если `description` был `NULL`, он перезаписывается на `""`.
  3. Вызов `run_tree()` внутри `autonomous_maintenance` (`maintenance.py:L1244`) заполняет `institute_id`/`subject_id`/`teacher_id`, но (в отличие от `autoheal_fast`/`autoheal_deep`) не запускает пересчёт `material_applicability`. В свою очередь, `run_applicability_refresh_missing` в `autoheal.py` обновляет только материалы без записей в `material_applicability`, пропуская те, у которых строки уже были созданы по `subject_id` до появления `institute_id`/`teacher_id`.
- **Доказательство (Цифры по БД):**
  - В выборке `anonymous_materials()` на живой БД 8 из 10 записей (`id=310, 373, 374, 375, 376, 378, 380, 381`) — это учебные заголовки вида `'02 thomas algoritm'`, `'10 integral'`, попавшие под `^[[:space:]]*[0-9]{1,3}[[:space:]]+[a-z]{4,}`.
- **Влияние на студента / систему:** Потеря текстовых имён преподавателей при отсутствии `teacher_id`, лишние перезаписи `description`, устаревшая таблица применимости `material_applicability` после автодоразметки дерева.

### [SCR-010] [P2] Пробелы цензуры в `articles.py`/`censor_gate.py`/`materials.py` и `O(N^2)` поиск dHash в Python
- **Категория:** `ScraperBug` / `Concurrency/Memory`
- **Локация:**
  - `scraper/scraper/pipeline/articles.py:L25-L53` (`save_article`)
  - `scraper/scraper/pipeline/censor_gate.py:L93-L102` (`extract_text_preview`)
  - `scraper/scraper/pipeline/materials.py:L117-L138` (`ingest_file`)
  - `scraper/scraper/pipeline/staged.py:L88-L105` (`ingest_approved_staged`)
  - `scraper/scraper/repository/materials_repo.py:L390-L433` (`duplicate_material_pairs`)
- **Суть бага:**
  1. `save_article()` проверяет `censorship.check_parts` только на первых `50 000` символов (`content_md[:50_000]`), но в `knowledge_articles` сохраняет `content_md` целиком — запрещённый контент/ссылки после 50 000 символов проходят без блокировки.
  2. `extract_text_preview()` декодирует текстовые файлы через `raw.decode("utf-8", errors="ignore")`. Для файлов старых кафедр в `cp1251` это удаляет весь кириллический текст перед цензурой превью.
  3. В `staged.py` флаг `has_manual_override` разрешает нецензурную лексику при проверке `verdict`, однако сразу вслед за этим вызывается `ingest_file()` (`materials.py:L117`), где `pre_verdict = censorship.check_parts(title, description, discipline, teacher, filename)` запускается с `mask_profanity=False` (по умолчанию) и отклоняет `ACTION_REJECT` мат не только в `title`/`description`, но и в `discipline`/`teacher`/`filename` — делая `manual_override` нерабочим.
  4. `duplicate_material_pairs()` выгружает в память все строки `material_phashes` (`1 173` сейчас) и сравнивает их в цикле `O(N^2)` в Python вместо использования 7 B-tree индексов `b0..b6`.
- **Доказательство (Трассировка кода):** `articles.py:L27, L49`, `censor_gate.py:L102`, `materials.py:L117-L120`, `materials_repo.py:L408-L430`.
- **Влияние на студента / систему:** Риск пропуска нежелательного контента в длинных статьях и `cp1251`-файлах, невозможность провести ручной `manual_override` для staging-элемента, деградация CPU при росте `material_phashes`.

### [SCR-011] [P3] Нагрузка на `/health`, буферизация файлов в `storage.py`, отсутствие HTTP connection pooling и `pytest` в prod-образе
- **Категория:** `Concurrency/Memory`
- **Локация:**
  - `scraper/scraper/http/health.py:L14-L43` (`start_health_server`)
  - `scraper/scraper/scheduler_state.py:L212-L275` (`health_state`)
  - `scraper/scraper/storage.py:L97-L147` (`download_object`, `list_objects`)
  - `scraper/scraper/ai/client.py:L299` (`_call_deepseek`)
  - `scraper/requirements.txt:L22`, `scraper/Dockerfile:L27`
- **Суть бага:**
  1. `http/health.py` выставляет `protocol_version = "HTTP/1.1"` без `Connection: close` и без `socket` timeout на `ThreadingHTTPServer` — keep-alive клиенты могут удерживать потоки бесконечно. На каждый запрос `/health` функция `health_state()` заново парсит YAML/JSON-файлы с диска (`_configured_tg_channels_count`, `read_state`) и дважды дёргает `flock` (`lock_is_held`).
  2. `storage.download_object()` делает `bytes(response.read())` без ограничения размера (до 100 МБ целиком в RAM при общем `mem_limit: 768m`), а `storage.list_objects(max_pages=200)` молча обрезает листинг на `200 000` объектов без ошибки/предупреждения (опасно при росте бакета — `orphan_objects` не увидит хвост, хотя и не удалит лишнего).
  3. `DeepSeekJSON._call_deepseek`, `pipeline/materials.py:ingest_file` и `autoheal.py:_post_reprocess` создают и закрывают новый `httpx.Client` на каждый запрос вместо переиспользования пула соединений.
  4. `requirements.txt` содержит `pytest>=8.0`, который устанавливается в финальный `prod` Docker-образ (`Dockerfile:L27`).
- **Доказательство (Трассировка кода):** `health.py:L16`, `storage.py:L110, L130-L142`, `client.py:L299`, `requirements.txt:L22`.
- **Влияние на студента / систему:** Лишние I/O, TLS-handshake и пики потребления RAM в контейнере `scraper` (`mem_limit: 768m`).
