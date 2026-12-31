# docs/07_MAI_PILLARS_SPEC.md — каноническая архитектура 4 официальных столпов МАИ

Спецификация фиксирует фактическую архитектуру, источники истины, регламент синхронизации и контрольные SQL-инварианты четырёх официальных столпов данных МАИ (`Alembic head e0f1a2b3c445`, `M4`, срез стенда `2026-12-31`).

---

## 1. Обзор 4 столпов МАИ

| Столп | Сущности БД | Первичный источник истины | Живой срез БД (после выверки и планового синка) |
|---|---|---|---|
| **1. Структура и источники** | `institutes`, `departments`, `web_sources` | `mai.ru/education/studies/institutes/`, `mai.ru/sveden/struct/`, `institutes.mai.ru/sitemap.xml`, `scraper/seed/sources.yaml` | `13` институтов (`И1–И12 + И14 ПИШ`), `113` кафедр, `66` `web_sources` (`55` активных, `31` с `default_institute_id`, `0` `SELFTEST`) |
| **2. Преподаватели и отзывы** | `teachers`, `teacher_reviews`, `subject_teachers` | `mai.ru/education/studies/schedule/` (`groups.php`, `ppc.php?guid=`), `institutes.mai.ru/*/staff*`, `mai.ru/sveden/employees/` | База после чистки `2 144` → текущий срез **`2 232`** (`1 730` с `schedule_guid`), `3 459` отзывов (`3 456` `approved`, `0` рассинхрона `reviews_count`) |
| **3. Группы и расписание** | `study_groups`, `group_subject_teachers` | `mai.ru/education/studies/schedule/groups.php` + `index.php` (перспектива: `public.mai.ru` JSON + `schedule_lessons`) | База после перепривязки `947` (`74` `program_id IS NULL`) → текущий срез **`950`** активных групп (`77` без `program_id`, `И12 = 0`), `13 030` связей `gst` |
| **4. Закрытый реестр дисциплин и учебные планы** | `subjects`, `subject_aliases`, `subject_redirects`, `study_programs`, `study_program_subjects` | `mai.ru/sveden/education/` (`obrazovanie_5`, векторные `EP_*.pdf` / `Annotations_*.pdf`) + закрытый реестр `subjects` | **`1 643`** предмета (`0` `unknown`, `18` `subject_redirects`, `1 876` `subject_aliases`), **`223`** программы (`0` дублей, `0` оборванных кавычек), `semesters`: **`96.02%`** `ep_pdf` (`4 801 / 5 000`) + **`100%`** `gst_inferred` (`927 / 927`) |

---

## 2. Столп 1: Институты, кафедры и `web_sources`

### 2.1. Состав институтов и снятие хардкодов `1..12`
* В МАИ исторически отсутствует институт №13 — канонический набор состоит из **`13`** записей: `И1–И12` (`kind = 'institute'`) и **`И14` Передовая инженерная школа** (`kind = 'school'`).
* `mai_structure_discovery.py` (`KNOWN_INSTITUTE_SLUGS`) и `scheduler_pillars._apply_structure_discovery` явно отфильтровывают фиктивный номер `13` (`if num != 13`) и автоматически принимают `И14` (`kind = 'school'`).
* Диапазоны проверки номера института расширены с `1..12` до `1..14` (с исключением `13`):
  * `backend/app/services/material_links_service.py` (`parse_institute_number`: `1 <= number <= 14`);
  * `backend/app/seeds/sync_pillars_ops.py` (`infer_institute_number_for_source`: `1 <= num <= 14 and num != 13`);
  * `scraper/scraper/adapters/mai_ppc.py` (`_institute_by_department_code`: `1 <= number <= 12 or number == 14`).

### 2.2. Политика Института №12 (аэрокосмических технологий)
* У И12 отсутствуют общие группы в публичном расписании `mai.ru/.../schedule/groups.php`, поэтому в таблице `institutes` для `number = 12` сохраняется технический флаг **`is_active_schedule = false`** (сигнал для скрапера расписания и бейдж на витрине).
* **Полная разблокировка в интерфейсах:** И12 больше не блокируется и не скрывается:
  * **Frontend:** `frontend/src/components/tree/InstitutesLevel.tsx` рендерит кликабельную карточку И12 с бейджем `«Без расписания»` (вместо некликабельной заглушки); `frontend/src/components/ProfileModal.tsx` разрешает выбор И12 в профиле с пометкой `(без расписания)`; `frontend/src/pages/TreePage.tsx` и `backend/app/repositories/stats_repo.py` (`GET /stats`) учитывают все `13` институтов.
  * **API и Bot:** `backend/app/repositories/structure_repo.py` отдаёт И12 наряду с остальными институтами; `backend/app/bot_routers/ugc_upload.py` (`_prefs_keyboard`) и `tree_views.py` позволяют выбирать И12 в настройках загрузки и навигации.
* **Кафедры и сайт И12:** в БД заведены все **`6`** кафедр И12 (`1201`–`1206` с `institutes.mai.ru/production/`); живой официальный сайт **`https://institute12mai.ru/`** добавлен в `web_sources` (`id=649`, `default_institute_id=12`, `is_active=True`).

### 2.3. Кафедры и синхронизация `scraper/seed/sources.yaml → web_sources`
* Всего в таблице `departments` **`113`** кафедр по институтам: `И1: 10`, `И2: 7`, `И3: 16`, `И4: 9`, `И5: 15`, `И6: 11`, `И7: 6`, `И8: 10`, `И9: 18`, `И10: 5`, `И11: 0` (образовательный центр `/materials/edu/` без кафедральной нумерации), `И12: 6`, `И14: 0` (лаборатории `/advanced/lab-1..3/`).
* Синхронизация `scraper/seed/sources.yaml` (`46` источников, из них `31` с привязкой к институту) с таблицей `web_sources` (`sync_pillars_ops.sync_sources_and_i12_depts`):
  * Перенесены новые `edu_urls`, `files_urls`, `staff_urls`, `institute12mai.ru` и внешние учебные сайты/филиалы (`aeromai.ru`, `arkt.mai.ru`, `avia.mai.ru`, `sfmai.ru`, `voshod.mai.ru`, `vzlet.mai.ru`).
  * Проставлены `default_institute_id` (`31` источник) и `tls_policy` / `verify_ssl` в `config_json`.
  * Тестовые `SELFTEST`-источники (`id IN (91, 92)` с `127.0.0.1:8123`) удалены (`0` в БД).

---

## 3. Столп 2: Преподаватели и отзывы

### 3.1. Иерархия источников истины
1. **Эталон ФИО и привязки к расписанию:** `mai.ru/education/studies/schedule/` (`groups.php`, `ppc.php?guid=`) — записи с непустым `schedule_guid` (`1 730` преподавателей) считаются каноническим реестром. `scraper/scraper/adapters/mai_ppc.py` обновляет `full_name`, `surname` и `normalized_name` по официальному `<h1>` на `ppc.php` (с проверкой уникальности `(normalized_name, department_id)` и защитой от мусорных заголовков `_INVALID_PPC_HEADINGS`).
2. **Эталон кафедр и должностей:** `70` страниц `staff-*` на `institutes.mai.ru` (`sync-mai-staff`) + `mai.ru/sveden/employees/` (`sync-sveden-employees`).
3. **Вторичные источники (отзывы):** `mai-sten.online`, `studzona.com` (`scraper/scraper/adapters/teacher_reviews.py`) — имеют более низкий приоритет и не должны создавать дубли или перезаписывать эталонные ФИО.

### 3.2. Канонизация ФИО и защита от дефектов парсинга
* **HTML-разрывы (`teacher_reviews.py`):** вместо `node.get_text(" ", strip=True)`, разрывавшего слова вокруг inline-тегов (`Б<font>а</font>лыш` → `Б а лыш`), применяется `_block_aware_text()` — пробелы вставляются только на границах блочных тегов `_BLOCK_TAGS` и `<br>`.
* **2-словные имена (`Имя Фамилия` / `Фамилия Имя`):** в `teacher_reviews.py` используется словарь русских личных имён (`_russian_first_names()` из `mai_common.privacy_core.names_dict`) для корректного приведения к каноническому порядку «Фамилия Имя».
* **Нормализация и автоочистка (`scripts/f6_cleanup_norm.py` и `scripts/f6_cleanup_ops.py`):**
  * `strip_display_diacritics_and_homoglyphs` / `strip_diacritics_and_homoglyphs`: снимает постороннюю диакритику (`é → е`, сохраняя отображаемые `й` и `ё`) и заменяет латинские гомоглифы (`a, c, e, k, o, p, x, y, A, B, C, E, H, K, M, O, P, T, X, Y`) в кириллических словах.
  * `glue_html_fragments`: склеивает разорванные HTML-фрагменты (в т.ч. `ь евич` → `ьевич` и однобуквенные осколки через `build_canonical_teacher_registry` по `schedule_guid IS NOT NULL`).
  * `normalize_dative_genitive_fio`: приводит 3-словные обращения в дательном/родительном падежах (`Аркадию Максимовичу Медведеву` → `Медведев Аркадий Максимович`).
  * `build_teacher_merge_plan`: при сопоставлении 2-словной записи с 3-словным каноном выполняется fallback на `len(all_matches) == 1` даже при заданном несовпадающем `department_id`, а при слиянии переносится `teacher_reviews` (с дедупликацией по `canonical_review_hash`), `subject_teachers`, `group_subject_teachers`, `materials.{teacher_id, origin_teacher_id}`, объединяются `aliases` и `subjects_json`, сохраняется `schedule_guid` и пересчитывается `reviews_count`.
  * `detect_selftest_teacher_ids` / `is_test_review`: удаляет артефакты `127.0.0.1:8123` (`SELFTEST`) и `f1test_*`.

### 3.3. Защита полных тёзок и живые итоги выверки
* **Защита тёзок:** в живой БД выявлено **`28` пар** 3-словных тёзок с совпадающими `(surname, first_name)` и разными отчествами/кафедрами (на срезе до слияний фиксировалось до `29` пар). Для 2-словной карточки при `len(all_matches) > 1` автослияние **строго запрещено** (кандидат отправляется в `manual_review_candidates` с причиной `ambiguous_two_word_subset`); аналогично `schedule_repo._resolve_teacher` при `len(rows) > 1` возвращает `(None, "ambiguous")` вместо случайного склеивания.
* **Итоги выверки (`cleanup_teachers_and_reviews.py --apply` + плановый синк):**
  * Базовый срез сразу после очистки — **`2 144`** преподавателя: слиты **5** подтверждённых пар дублей (`1283→1694`, `1430→1849`, `1562→1125`, `1248→434`, `1492→2178` с переносом и сохранением **52** отзывов), восстановлены **5** одиночных повреждённых карточек (`1238`, `1251`, `1467`, `1520`, `1615`), удалены `SELFTEST`-преподаватели (`319`, `320`) и `3` тестовых отзыва `f1test_*` у преподавателя `#22`.
  * Текущий срез БД (после догрузки `+88` официальных преподавателей с `schedule_guid` через `scheduler_pillars`): **`2 232`** преподавателя (`1 730` с `schedule_guid`, `1 797` с `official_url`, `357` с `department_id IS NULL`, `655` с отзывами), **`3 459`** отзывов (`3 456` `approved`, `3` `rejected`, `0` тестовых артефактов, **`0`** расхождений `teachers.reviews_count`).

---

## 4. Столп 3: Учебные группы и база под расписание

### 4.1. Группы и привязка к образовательным программам
* Базовый срез после дедупликации `study_programs` и перепривязки `relink_null_program_groups_tx`: **`947`** активных групп по `12` институтам расписания (`И12 = 0`), доля групп без программы (`program_id IS NULL`) снижена с **`227`** до **`74`** (`-153` привязки по совместимости `institute_id`, `level`, `form` и пересечению предметов `gst ∩ sps`).
* Текущий живой срез (после добавления `+3` групп `М4О-108Ап-26`, `М3О-507С-22`, `М3О-506С-22` плановым синком): **`950`** активных групп (`873` привязаны к `study_programs`, **`77`** с `program_id IS NULL`), распределение по институтам: `И1: 137`, `И2: 87`, `И3: 184`, `И4: 93`, `И5: 63`, `И6: 106`, `И7: 64`, `И8: 77`, `И9: 44`, `И10: 30`, `И11: 28`, `И12: 0`, `И14: 37`.
* В таблице `group_subject_teachers` — **`13 030`** связей (`943` уникальные группы, `1 642` предмета, `1 564` преподавателя).

### 4.2. Фикс `schedule_repo.py` (`B4.1`) и задел под полноценное расписание
* В `scraper/scraper/repository/schedule_repo.py` исправлена ошибка `TypeError: 'CursorResult' object is not subscriptable` (добавлен `.first()` при fallback-выборке после `ON CONFLICT DO NOTHING`), введена строгая валидация UUID для `schedule_guid`, защита от перезаписи `COALESCE(teachers.schedule_guid, EXCLUDED.schedule_guid)` и резолв предметов с учётом `subject_redirects`.
* **Задел на следующий этап (после контролируемого пересбора):** на базе очищенных `study_groups` и `group_subject_teachers` заложена дальнейшая интеграция таблицы слотов `schedule_lessons` (день недели, время, чётность/номер недели, аудитория, семестр), JSON-адаптера `public.mai.ru/schedule/data/{md5(group_code)}.json` + `groups.json` и записи результатов `scraper/scraper/adapters/mai_schedule_session.py` в БД.

---

## 5. Столп 4: Закрытый реестр дисциплин, программы и семестры

### 5.1. Закрытый реестр `subjects`
* Таблица `subjects` работает в режиме **закрытого реестра**: скрапер и воркер не создают новые предметы автоматически (несопоставленные названия складываются в `unmapped_subject_candidates` и сопоставляются через `SubjectResolutionService`).
* Итоги санации (`sync_pillars_mai.py --only subjects`):
  * Удалена служебная заглушка `id=24 («Другое», scope_kind='unknown')` со снятием/очисткой всех внешних ключей.
  * Исправлены `8` опечаток, регистров аббревиатур и пробелов вокруг дефисов (`id IN (149, 155, 199, 254, 642, 644, 854, 908)`) с сохранением прежних написаний в `subject_aliases` (`alias_type='typo'`).
  * Слиты `10` подтверждённых дублей (`967→177`, `1032→986`, `241→18`, `665→18`, `183→152`, `747→700`, `571→213`, `678→773`, `1520→713`, `1479→908`) через `w2_04_subjects._merge_subject_pair` с объединением массивов `semesters` в `study_program_subjects` (`ON CONFLICT DO UPDATE` через `unnest` + `DISTINCT`).
* Текущий срез БД: **`1 643`** предмета (`1 328` `narrow_dept`, `229` `multi_institute`, `86` `university_core`, **`0` `unknown`**), **`1 876`** записей в `subject_aliases`, **`18`** записей в `subject_redirects`.

### 5.2. Дедупликация `study_programs` и парсер семестров `EP_*.pdf`
* В `study_programs` исправлены все оборванные кавычки (`repair_program_name`), объединены дубликаты по ключу `(institute_id, code, level, form)` с переносом `study_program_subjects`, `study_groups.program_id` и `material_applicability` (`merge_program_loser_tx`). Текущий срез: **`223`** программы (`207` с `institute_id`, `16` общих/филиальных без `institute_id`), **`0`** оборванных кавычек, **`0`** дублей.
* Извлечение столбцов «Распределение по семестрам» из векторных `EP_*.pdf` реализовано в `backend/app/seeds/sync_pillars_ops.py` (`extract_ep_rows_from_pdf` — `page.find_tables()` + `_extract_rows_from_words` fallback, `parse_semesters_cell` для семестров `1..12`) и подключено в `backend/app/seeds/w2_05_programs.py` (`_parse_ep_subjects_with_semesters`) и `backend/app/seeds/sync_pillars_mai.py` (`backfill_ep_semesters`).
* Для связей `source_kind = 'gst_inferred'` при пустых семестрах применяется детерминированный бэкфил `{course*2-1, course*2}` по курсам привязанных `study_groups`.
* Живой срез `study_program_subjects` (`5 927` записей, `5 728` с заполненными `semesters` = **`96.64%`**):
  * `ep_pdf`: **`4 801 / 5 000`** (**`96.02%`**);
  * `gst_inferred`: **`927 / 927`** (**`100.00%`**).

---

## 6. Регламент синхронизации столпов (`scheduler_pillars.py` и CLI)

### 6.1. Автоматический регламент (`scraper/scraper/scheduler_pillars.py`)
Функция `maybe_run_pillars_sync` вызывается из `_run_autoheal_tasks` (`scraper/scraper/scheduler_jobs.py`) под Redis-локом `scraper:pillars_sync:lock` (TTL `3600 с`) и хранит время последнего запуска в `scheduler_state` (`pillars_last_sync_at`) и Redis (`scraper:pillars_last_sync_at`, TTL `14` суток).

* **Периодичность (`pillars_sync_due`):**
  1. Каждые **`7` дней** (`PILLARS_SYNC_INTERVAL_DAYS = 7`);
  2. Либо внеочередно при переходе **границы семестра** — `1–3 февраля` и `1–3 сентября` (`is_semester_boundary`), если последний запуск был до 1-го числа этого месяца и не ранее `12` часов назад.
* **Конвейер `run_pillars_sync` (3 последовательных шага в рамках `deadline`):**
  1. `mai_structure_discovery.discover_mai_structure` + `_apply_structure_discovery` (подхватывает новые подразделения, отбрасывая фиктивный №13);
  2. `mai_schedule_structure.sync_schedule_structure(skip_synced=True)` (синхронизирует новые группы, предметы и преподавателей из `groups.php`);
  3. `mai_sveden.sync_mai_staff` (обновляет кафедры преподавателей и названия кафедр по `70` `staff-*` страницам `institutes.mai.ru`).

### 6.2. Ручные CLI-инструменты

| Назначение | Команда | Режим по умолчанию |
|---|---|---|
| Синхронизация Столпов 1, 3, 4 (`sources.yaml`, И12, `subjects`, `study_programs`, `EP_*.pdf`) | `python scripts/sync_pillars_mai.py [--apply] [--only pillars1,subjects,programs,semesters]` (в контейнере: `python -m app.seeds.sync_pillars_mai`) | `--dry-run` |
| Выверка и очистка Столпа 2 (`teachers`, `teacher_reviews`, `web_sources`) | `python scripts/cleanup_teachers_and_reviews.py [--apply]` | `--dry-run` |
| Структура расписания МАИ (группы и `gst`) | `docker compose exec -T scraper python -m scraper sync-schedule-structure [--skip-synced] [--dry-run]` | запись (без `--dry-run`) |
| Кафедры и `staff-*` `institutes.mai.ru` | `docker compose exec -T scraper python -m scraper sync-mai-staff [--dry-run]` | запись (без `--dry-run`) |
| Профили, степени и канонические `<h1>` ФИО из `ppc.php` | `docker compose exec -T scraper python -m scraper sync-mai-ppc [--dry-run]` | запись (без `--dry-run`) |
| Автообнаружение институтов и `sitemap.xml` | `docker compose exec -T scraper python -m scraper.adapters.mai_structure_discovery --dry-run` | `--dry-run` |

---

## 7. Контрольные SQL-инварианты чистоты 4 столпов

Запросы выполняются в read-only режиме (`SET TRANSACTION READ ONLY`) для периодического аудита стенда:

```sql
-- Столп 1: ровно 13 институтов (без И13), 6 кафедр И12, нет SELFTEST-источников
SELECT count(*) AS inst_cnt,
       count(*) FILTER (WHERE number = 13) AS fake_i13_cnt
FROM institutes;
-- Ожидание: inst_cnt = 13, fake_i13_cnt = 0

SELECT count(*) AS i12_depts
FROM departments d
JOIN institutes i ON i.id = d.institute_id
WHERE i.number = 12;
-- Ожидание: i12_depts >= 6

SELECT count(*) AS selftest_ws
FROM web_sources
WHERE name ILIKE '%SELFTEST%' OR base_url LIKE '%127.0.0.1%';
-- Ожидание: selftest_ws = 0

-- Столп 2: нет латинских гомоглифов в кириллических ФИО, нет тестовых отзывов,
-- счётчик reviews_count строго согласован с approved-отзывами
SELECT count(*) AS bad_chars_teachers
FROM teachers
WHERE full_name ~ '[A-Za-z]';
-- Ожидание: 0

SELECT count(*) AS test_reviews
FROM teacher_reviews
WHERE source_url LIKE '%127.0.0.1%' OR raw_text ILIKE '%f1test_%';
-- Ожидание: 0

SELECT count(*) AS reviews_count_mismatch
FROM teachers t
WHERE t.reviews_count != (
    SELECT count(*) FROM teacher_reviews r
    WHERE r.teacher_id = t.id AND r.moderation_status = 'approved'
);
-- Ожидание: 0

-- Столп 3: у И12 нет групп расписания, активны все группы остальных 12 институтов
SELECT count(*) AS i12_groups
FROM study_groups g
JOIN institutes i ON i.id = g.institute_id
WHERE i.number = 12;
-- Ожидание: 0

-- Столп 4: закрытый реестр без 'unknown'/id=24, чистые программы без дублей и оборванных кавычек,
-- покрытие семестров ep_pdf >= 95% и gst_inferred = 100%
SELECT count(*) AS invalid_subjects
FROM subjects
WHERE id = 24 OR scope_kind = 'unknown';
-- Ожидание: 0

SELECT count(*) FILTER (WHERE name LIKE '%"%' AND length(name) - length(replace(name, '"', '')) = 1) AS odd_quotes,
       (SELECT count(*) FROM (
           SELECT institute_id, code, level, form
           FROM study_programs
           WHERE institute_id IS NOT NULL
           GROUP BY 1, 2, 3, 4
           HAVING count(*) > 1
       ) dups) AS prog_dups
FROM study_programs;
-- Ожидание: odd_quotes = 0, prog_dups = 0

SELECT source_kind,
       count(*) AS total,
       count(*) FILTER (WHERE cardinality(semesters) > 0) AS with_semesters,
       round(100.0 * count(*) FILTER (WHERE cardinality(semesters) > 0) / GREATEST(1, count(*)), 2) AS pct
FROM study_program_subjects
GROUP BY source_kind
ORDER BY source_kind;
-- Ожидание: ep_pdf pct >= 95.00, gst_inferred pct = 100.00
```
