# Фаза F.2 — Инженерный план: ПДн, `BinarySanitizer`, цензура, нейминг, классификация предметов и анти-мусорный гейт

**Дата:** 2026-12-26 · **Срез базы:** ветка `feature/scraper`, Alembic head `a6b7c8d9e011` · **Режим:** проектный инженерный документ (без правок кода/БД).

---

## 1. Цель, границы фазы и полный список закрываемых ID

### 1.1. Цель фазы
Устранить корневые причины ложных замазок (`OWN-01`: 68.3% выборки PDF с ложными редакциями, 56.7% испорчены при 0 ПДн), утечек ПДн и секретов (`OWN-02`: 58 публичных `legacy` PDF, `_Бадрихин П. А.`, латинские OCR-инициалы, искажённые группы, `CamelCase`-ФИО, локальные пути, `api_key=...`, гибридные PDF, пробелы OOXML и `teacher_reviews`), мусорного нейминга (`OWN-03`: 296 плохих заголовков в `approved`), системной пересортицы предметов и 74.7 КБ промпта DeepSeek (`OWN-04`, `SCR-002`) и пропуска явного неучебного мусора (`OWN-06`: 79 карточек в `approved`, 19 в `pending`, `id=1186` на 44.9 МБ), одновременно проведя OOP-декомпозицию трёх god-files (`binary_sanitizer.py` `2329 L`, `privacy_core.py` `1439 L`, `censorship.py` `1497 L`) в модули `<= 650 L` с сохранением контрактов импорта и SHA-256 паритета обёрток.

### 1.2. Границы фазы F.2 (что входит и что вынесено в смежные фазы)
- **Входит в F.2 (код и тесты контуров ПДн/Цензуры/Нейминга/Предметов/Гейта):**
  1. OOP-декомпозиция `shared/mai_common/privacy_core.py`, `shared/mai_common/censorship.py`, `backend/app/services/binary_sanitizer.py` (плюс укладка `shared/mai_common/subject_normalizer.py` `690 L` в бюджет `<= 650 L`) без ломки API и с паритетом SHA-256.
  2. Полный фикс детекторов ПДн, контекстного окна (многострочность, преподаватели, учёные, ГОСТ, история), гибридных PDF, OOXML/SVG, секретов в коде/ноутбуках и блокировки `sanitization_status='legacy'` в API/боте.
  3. Фикс цензуры: голые гомоглифные домены, `POST /ugc/materials` (тело `.txt`/`.md` + UTF-8 срез 1024 B), `articles.py`, `censor_gate.py`, `materials.py`/`staged.py` (`manual_override`), `teacher_reviews` сид-очистка, `mask_chunks` `UniqueViolation`.
  4. Единый нейминг `backend` ↔ `scraper`, бан заглушек/LaTeX/мат/чат-цитат/CJK-мусора (`id=1186`), запрет съедания первого слова в `download_filename` и слайдах.
  5. 2-ступенчатый `SubjectMatcher` (топ-K кандидатов вместо 1 654 строк / 74.7 КБ), `subject_id` в `classify_material`, отказ от `[:40]` в `build_profiler_system`, резолв Vision через `subject_aliases`, фикс союза «и» в `_INSTITUTE_FOLDER_RE`, `normalize_fio` и `GroupIndex`.
  6. Жёсткий гейт учебной ценности на входе, в `VISION_SYSTEM`, `ugc_audit`, текстовом/OCR-анализе и защита карантина `reports maintenance:` (`SCR-004`).
- **Граница со смежными фазами (не дублируется в F.2):**
  - Непосредственная кампания по прогону данных MinIO/БД (заморозка 14-дневного GC `REC-001`, ре-санитизация Корзины A, HTTP-докач GitHub Корзины B и удаление Корзины C) выполняется в фазе восстановления данных после выкатки кода F.2 (в F.2 обеспечиваются код-механизмы, `CORE-220` и сид `sanitize_teacher_reviews.py`).
  - Фикс сломанных относительных импортов `SCR-001` (`cleanup_repo.py`, `materials_repo.py`, `schedule_repo.py`, `full_sync._evaluate`), адаптеры GitHub/Telegram/Я.Диск (`ADP-001`..`ADP-010`) и рендеринг `.md` / UI-бейджей на фронтенде (`UX-005`, `UX-008`, `UX-009`, `CAT-001` `status='failed'` на клиенте, `CAT-012` колонка `source_url` в БД) относятся к смежным фазам F.1/F.3/F.4 (при этом F.2 гарантирует корректную генерацию заголовков, `download_filename`, `vision_summary` и `indexing_notice` со стороны бэкенда).

### 1.3. Полный реестр закрываемых ID

| Контур | Закрываемые ID (полностью или в части области F.2) |
|---|---|
| **ПДн и `BinarySanitizer`** | `OWN-01`, `OWN-02`, `PII-001`, `PII-002`, `PII-003`, `PII-004`, `PII-005`, `PII-006`, `PII-007`, `PII-008`, `PII-009`, `PII-010`, `PII-011`, `CAT-011` (закрытие публичной отдачи `legacy` без превью до пересбора в F.6), `CORE-103`, `CORE-106`, `CORE-220`, `TGB-STR-002`, `UX-004` (данные/секреты/ФИО), `UX-007` (съедание 1-го слова в `download_filename` и слайдах) |
| **Цензура и UGC-шлюзы** | `CORE-105`, `PEN-005`, `SCR-010` (цензура `articles.py`, `cp1251` в `censor_gate.py`, `manual_override` в `materials.py`/`staged.py` + `O(N^2)` dHash), `CAT-002` (мат/группы/ФИО в заголовках и тексте) |
| **Нейминг и качество текста** | `OWN-03`, `CAT-003`, `CAT-007` (входная защита от CJK/бинарного мусора как у `id=1186`), `CAT-008`, `CAT-009`, `CAT-010`, `UX-006` (в части заголовков/описаний/LaTeX-глифов/заглушек), `OWN-05` (часть `id=1186` + заглушки `Add your files`) |
| **Предметы и дерево МАИ** | `OWN-04` (часть классификации предметов/институтов), `CAT-005`, `SCR-002`, `SCR-006` (`_INSTITUTE_FOLDER_RE` союз «и», `normalize_fio`, `GroupIndex`) |
| **Анти-мусорный гейт и жалобы** | `OWN-06`, `CAT-004`, `SCR-004` (`reports maintenance:` в `LOCKED_QUARANTINE_NOTE_PREFIXES` и `VISION_AUDIT_CANDIDATES_SQL`, `subject_id` в `open_report_rows`, `wrong_meta` без старых полей) |

---

## 2. Логические подшаги (`F2-1` .. `F2-8`) в порядке зависимостей

| Подшаг | Содержание | Зависимости | Выходной артефакт / проверка |
|---|---|---|---|
| **`F2-1`** | **Экстренное закрытие дыр отдачи `legacy` и сид-фиксов ПДн** (`PII-004`, `TGB-STR-002`, `CORE-220`, `PII-011`) | Нет (немедленный барьер) | Блокировка `legacy` PDF/изображений/студенческих файлов в `materials.py` и `library.py`; safe `mask_chunks` в `sanitize_anonymous_materials.py`; полный regex `sanitize_teacher_reviews.py` |
| **`F2-2`** | **OOP-декомпозиция `shared/mai_common/privacy_core` + фикс `OWN-01` / `OWN-02` / `CORE-103`** | Перед `F2-4`, `F2-5` | Пакет `shared/mai_common/privacy_core/` (`<= 450 L`/модуль, чистый stdlib), `SanitizeContext`, словарь имён, морфологический фильтр не-фамилий, фиксы `_Бадрихин`, латинских OCR-инициалов, групп, `CamelCase`, `_LOCAL_PATH_RE`, секретов |
| **`F2-3`** | **OOP-декомпозиция `shared/mai_common/censorship` + `CORE-105` + `PEN-005` + `SCR-010`** | Параллельно с `F2-2` | Пакет `shared/mai_common/censorship/` (`<= 450 L`/модуль, чистый stdlib), голые гомоглифные домены в `_iter_links`, проверка тела `.txt`/`.md` и UTF-8 среза в `ugc_pipeline`/`ugc_validation`, фиксы `articles.py`/`censor_gate.py`/`staged.py`/`materials.py` |
| **`F2-4`** | **OOP-декомпозиция `backend/app/services/binary_sanitizer` + гибридный PDF + OOXML/SVG** (`PII-001`, `PII-008`, `CORE-106`) | После `F2-2` | Пакет `backend/app/services/binary_sanitizer/` (`<= 450 L`/модуль), постраничный контекст в OCR/PDF, детектор гибридных страниц с растрами, XLSX колонтитулы/рисунки/графики, DOCX SmartArt/графики, `/media/*.svg`, API-ключи в коде/`.ipynb` |
| **`F2-5`** | **Единый нейминг, `title_quality` и входной CJK/бинарный анти-мусор** (`OWN-03`, `CAT-003`, `CAT-007`..`010`, `UX-006`, `UX-007`) | После `F2-2`, `F2-3` | Обновление `naming_core.py`, `title_quality.py`, единый `material_naming.py` (`backend` ↔ `scraper`), зачистка `/guillemot*.cyr`, `\linebreak`, `new_subject`, `DeepSeek Vision`, бан `Add your files`/`titlepage`, защита от CJK/мусора в `extractors`/`ugc_validation`/`censor_gate` |
| **`F2-6`** | **2-ступенчатый `SubjectMatcher` top-K, `profiler`, `subject_aliases` и `classify_index`** (`SCR-002`, `SCR-006`, `CAT-005`) | Независимо от `F2-4` | Разделение `MAI_SLANG_SEED` (укладка `subject_normalizer` `<= 650 L`), top-K подбор ~24 кандидатов (лексика + эмбеддинг `ml-service`) вместо 74.7 КБ промпта, возврат `subject_id`, отказ от `[:40]` в `profiler`, `subject_aliases` в `worker_vision.py`, фикс союза «и» и `normalize_fio` |
| **`F2-7`** | **Жёсткий гейт учебной ценности и защита карантина жалоб** (`OWN-06`, `CAT-004`, `SCR-004`) | После `F2-2`, `F2-5` | Обновление `VISION_SYSTEM`, `NOT_EDUCATIONAL_TEXT_RE`, `_AUDIT_SYSTEM`, детектор одиночных титульников/ведомостей/расписаний/лицензий/шаблонов на входе и при OCR, защита `reports maintenance:` в `maintenance_repo.py`/`worker_helpers.py`, фикс `open_report_rows`/`run_reports` |
| **`F2-8`** | **Верификация: золотой корпус `OWN-01..06`, обновление `test_b1_legacy_pdf_backfill.py` и паритет** | После `F2-1`..`F2-7` | Прохождение всех юнит-, контрактных (`test_w5_02`), паритетных (`SHA-256`) и интеграционных тестов с реальными PDF/DOCX/XLSX/IPYNB/MD кейсами |

---

## 3. Точная карта изменений по файлам

> Все целевые файлы укладываются в жёсткий архитектурный лимит **`<= 650 L`** (`test_w5_02_architecture_and_contracts.py`).

### 3.1. `shared/mai_common/` (строго stdlib, UTF-8 без BOM, LF)

| Текущий путь (`L`) | Целевая структура / класс / пакет | Прогноз `L` | Основные изменения |
|---|---|---:|---|
| `shared/mai_common/privacy_core.py` (`1439 L`) | **Пакет `shared/mai_common/privacy_core/`**:<br>• `__init__.py` (реэкспорт полного `__all__` + приватных алиасов для совместимости)<br>• `patterns.py` (`_PERSON_*`, `_GROUP_*`, `_LOCAL_PATH_RE`, `_SECRET_TOKEN_RE`)<br>• `scientists.py` (`_SCIENTIST_EPONYM_FORMS`, `_AMBIGUOUS_SCIENTIST_FORMS`, `_HISTORICAL_PERSONS`, `_NON_SURNAME_SUFFIX_RE`)<br>• `names_dict.py` (`_FIRST_NAMES`, `_SURNAME_SUFFIXES`, `_NON_SURNAME_WORDS`, антропоним-классификатор)<br>• `text_sanitizer.py` (`SanitizeContext`, `TextSanitizer`, `sanitize_text`, `sanitize_student_pii`, `residual_pii`)<br>• `title_sanitizer.py` (`TitleSanitizer`, `sanitize_title`, `sanitize_filename`, `CamelCase` сплит)<br>• `public_contacts.py` (`mask_public_contacts`, `has_public_contacts`, `PERSONAL_JOURNAL_RE`, `is_personal_journal`) | `~110 L`<br><br>`~240 L`<br>`~340 L`<br><br>`~320 L`<br><br>`~360 L`<br><br>`~260 L`<br>`~250 L` | Декомпозиция + `SanitizeContext` для многострочного окна, фикс `_` в lookbehind, латинских OCR-инициалов, групп (`МЗО-`, `Н30-`, `30-111БВ-25`, пробелы), 2-словных ФИО, `1Агафонов`, `CamelCase`, `_LOCAL_PATH_RE`, исключение предлогов/союзов из слепого съедания слов, расширение `PERSONAL_JOURNAL_RE` |
| `shared/mai_common/censorship.py` (`1497 L`) | **Пакет `shared/mai_common/censorship/`**:<br>• `__init__.py` (реэкспорт + `check_text`, `check_parts`, `combine_results`, `censor_mask`)<br>• `normalizer.py` (`_prepare`, `_cyr_view`, `_lat_view`, `_link_view`, `normalize_cyrillic`, `normalize_latin`)<br>• `rules_profanity.py` (`_PROF_RU_PATTERNS`, `_PROF_EN_PATTERNS`, `_spaced_profanity_span`)<br>• `rules_hard.py` (`_HARD_PATTERNS_A/B`, `_CONTEXT_*`, `_LEGAL_*`)<br>• `link_analyzer.py` (`_iter_links`, `classify_links`, `is_safe_link_host`, `SAFE_LINK_DOMAINS`)<br>• `jailbreak.py` (`_JAILBREAK_PATTERNS`, `detect_jailbreak`) | `~160 L`<br><br>`~280 L`<br><br>`~180 L`<br><br>`~320 L`<br>`~300 L`<br>`~110 L` | Декомпозиция + фикс `CORE-105` (`_BARE_DOMAIN_RE` по `latin`-виду в `_iter_links`) |
| `shared/mai_common/subject_normalizer.py` (`690 L`) | • `shared/mai_common/subject_normalizer.py`<br>• `shared/mai_common/subject_slang.py` (`MAI_SLANG_SEED`, `SHORT_ACADEMIC_TERMS`, `AMBIGUOUS_SHORT_ALIASES`, `_ACADEMIC_CONTEXT_WORDS`) | `~340 L`<br>`~360 L` | Вынос словарей сленга, чтобы соблюсти `<= 650 L` (обратная совместимость реэкспортом в `subject_normalizer.py`) |
| `shared/mai_common/naming_core.py` (`570 L`) | `shared/mai_common/naming_core.py` (+ при росте >600 L вынос констант в `naming_patterns.py`) | `<= 600 L` | Расширение `GENERIC_TITLE_RE`, `TECH_NAME_RE`, `GENERIC_DISCIPLINES`, бан `Add your files`, `titlepage`, `Untitled`, `DeepSeek Vision`, чат-цитат, фикс `is_noise_title` для коротких заглушек и гибридов |
| `shared/mai_common/title_quality.py` (`201 L`) | `shared/mai_common/title_quality.py` | `~290 L` | Детекция `/guillemot*.cyr`, `\linebreak`/`\fancyhead`, `CamelCase` ФИО, чат-заголовков, битой кодировки/CJK-доли (`is_junk_text_content`) |

### 3.2. `backend/` (сервисы, роутеры, воркеры, сиды, бот)

| Текущий путь (`L`) | Целевая структура / изменения | Прогноз `L` | Основные изменения |
|---|---|---:|---|
| `backend/app/services/binary_sanitizer.py` (`2329 L`) | **Пакет `backend/app/services/binary_sanitizer/`**:<br>• `__init__.py` (фасад `BinarySanitizer`, `SanitizeResult`, `sanitize_binary`, `generate_webp_previews`, реэкспорт констант и тестовых `_`-хелперов)<br>• `models.py` (константы лимитов, MIME, `SanitizeResult`)<br>• `text_shield.py` (`_sanitize_text_strict`, `_detect_residual_pii`, `_find_changed_token_indices`, `SanitizeContext`-окно)<br>• `image_redactor.py` (`_redact_pil_image`, многострочный OCR-контекст с `SanitizeContext`, `_clean_image_pixels`)<br>• `pdf_sanitizer.py` (`_sanitize_pdf_bytes`, детектор гибридных страниц `PII-008`, `_rasterize_and_ocr_pdf_pages`, `_pdf_verify_text`, `_strip_pdf_*`)<br>• `ooxml_sanitizer.py` (`_sanitize_ooxml_bytes`, `_extract_all_ooxml_text`, XLSX колонтитулы/рисунки/диаграммы/формулы, DOCX `diagrams`/`charts`, `/media/*.svg` `CORE-106`)<br>• `code_notebook_sanitizer.py` (`_sanitize_code_text`, `_sanitize_ipynb_bytes`, `_sanitize_plain_or_code`, `_SECRET_TOKEN_RE`)<br>• `preview_generator.py` (`generate_webp_previews`) | `~140 L`<br><br><br>`~150 L`<br>`~260 L`<br><br>`~280 L`<br><br>`~440 L`<br><br><br>`~430 L`<br><br><br>`~340 L`<br><br>`~150 L` | Полная OOP-декомпозиция + многострочный контекст в OCR/PDF, отказ от слепых замазок, гибридные PDF, пробелы OOXML/SVG, секреты в коде/`.ipynb`, проверка мусорности/титульников |
| `backend/app/services/censorship.py` (`69 L`) | `backend/app/services/censorship.py` (SHA-256 = `scraper/scraper/censorship.py`) | `69 L` | Без изменений (или 1:1 паритет, т.к. публичные символы реэкспортируются из `mai_common.censorship.__init__`) |
| `backend/app/services/subject_normalizer.py` (`37 L`) | `backend/app/services/subject_normalizer.py` (SHA-256 = `scraper/scraper/subject_normalizer.py`) | `37 L` | Без изменений (реэкспорт из `mai_common.subject_normalizer`) |
| `backend/app/services/privacy.py` (`59 L`) | `backend/app/services/privacy.py` | `~65 L` | Реэкспорт новых символов (`mask_local_paths`, `mask_secrets`, `is_junk_document`) при необходимости |
| `backend/app/services/material_naming.py` (`364 L`) | `backend/app/services/material_naming.py` | `~390 L` | Синхронизация `SILENT_FORMATS`/`subject_replaces_other`, зачистка `new_subject`/`/guillemot*`/`\linebreak`/`DeepSeek Vision`, бан чат-цитат |
| `backend/app/services/vision.py` (`474 L`) | `backend/app/services/vision.py` | `~530 L` | Расширенный `VISION_SYSTEM`, `NOT_EDUCATIONAL_TEXT_RE`, детектор чистого титульника/ведомости/лицензии |
| `backend/app/services/ugc_audit.py` (`210 L`) | `backend/app/services/ugc_audit.py` | `~250 L` | Усиление `_AUDIT_SYSTEM` (бан титульников/ведомостей/расписаний/лицензий/CJK-мусора), прогон `sanitize_title` и `is_noise_title` над ответом |
| `backend/app/services/ugc_pipeline.py` (`438 L`) | `backend/app/services/ugc_pipeline.py` | `~475 L` | `PEN-005`: проверка декодированного тела `.txt`/`.md` через `check_text` и `is_junk_text_content` до MinIO/БД |
| `backend/app/services/ugc_validation.py` (`234 L`) | `backend/app/services/ugc_validation.py` | `~265 L` | `PEN-005`: безопасная обрезка многобайтных UTF-8 хвостов в `detect_kind_from_head` / `detect_kind` + проверка на CJK/бинарный мусор |
| `backend/app/services/extractors.py` (`771 L`) | `backend/app/services/extractors.py` + `backend/app/services/text_quality_guard.py` (`~140 L`) | `~640 L`<br>`~140 L` | Вынос `clean_extracted_text` + зачистка `/guillemot*.cyr`, защита `id=1186` (CJK/PUA/энтропия и ранний лимит до раздутия в `extract_plain_text`), возврат `extractors.py` в `<= 650 L` |
| `backend/app/services/downloads.py` (`259 L`) | `backend/app/services/downloads.py` | `~270 L` | Запрет потери 1-го слова в `build_public_download_filename` (`UX-007`), зачистка остатков PS/LaTeX-глифов |
| `backend/app/services/public_sanitize.py` (`362 L`) | `backend/app/services/public_sanitize.py` | `~390 L` | Усиление `sanitize_vision_summary` (2-словные ФИО, OCR-группы, бан `titlepage`/`DeepSeek Vision`), `sanitize_review_text` |
| `backend/app/routers/materials.py` (`634 L`) | `backend/app/routers/materials.py` | `~645 L` | `PII-004`: блокировка `sanitization_status == 'legacy'` для не-админа (`_BLOCKED_SANITIZATION_STATUSES` + проверка в `_serve_file_download` и `get_file_preview`), опционально флаг `download_available` в `MaterialFileOut` |
| `backend/app/bot_routers/library.py` (`850 L`) | `backend/app/bot_routers/library.py` (или вынос `library_download.py` `~180 L`) | `<= 650 L` (при выделении) | `TGB-STR-002`: проверка `sanitization_status == 'legacy'` / HTTP 404/403 от backend с понятным сообщением пользователю |
| `backend/app/worker_helpers.py` (`580 L`) | `backend/app/worker_helpers.py` | `~590 L` | Добавление `"reports maintenance:"` в `LOCKED_QUARANTINE_NOTE_PREFIXES` (`SCR-004`) |
| `backend/app/worker_indexing_meta.py` (`406 L`) | `backend/app/worker_indexing_meta.py` | `~440 L` | Финальный барьер `is_generic_title` + `is_noise_title` + `check_text` + гейт одиночного титульника (`<=2` стр. и `<250` полезного текста) |
| `backend/app/worker_vision.py` (`350 L`) | `backend/app/worker_vision.py` | `~375 L` | `_resolve_vision_subject` через `subject_alias_cache` (`subject_aliases` + `pg_trgm`) |
| `backend/app/worker_moderation.py` (`403 L`) | `backend/app/worker_moderation.py` | `~420 L` | Фильтр мусорных/журнальных ответов в `_sanitize_vision_text` |
| `backend/app/rag_prompts.py` (`386 L`) | `backend/app/rag_prompts.py` | `~410 L` | `ALLOWED_DISCIPLINES` синхронизация с `subject_aliases`, защита от секретов/путей в контексте |
| `backend/app/seeds/sanitize_anonymous_materials.py` (`511 L`) | `backend/app/seeds/sanitize_anonymous_materials.py` | `~545 L` | `CORE-220`: savepoint + проверка/дедуп `md5(content)` в `mask_chunks` перед `UPDATE document_chunks` |
| `backend/app/seeds/sanitize_teacher_reviews.py` (`84 L`) | `backend/app/seeds/sanitize_teacher_reviews.py` | `~115 L` | `PII-011`: расширение выборки с `EMAIL_LIKE_SQL` на `SQL_CONTACT_PATTERN` + групповой паттерн и обработка через `sanitize_review_text` |

### 3.3. `scraper/` (классификатор, нейминг, индексы, цензура, жалобы)

| Текущий путь (`L`) | Целевая структура / изменения | Прогноз `L` | Основные изменения |
|---|---|---:|---|
| `scraper/scraper/censorship.py` (`69 L`) | `scraper/scraper/censorship.py` | `69 L` | Побайтово идентична `backend/app/services/censorship.py` |
| `scraper/scraper/subject_normalizer.py` (`37 L`) | `scraper/scraper/subject_normalizer.py` | `37 L` | Побайтово идентична `backend/app/services/subject_normalizer.py` |
| `scraper/scraper/material_naming.py` (`163 L`) | `scraper/scraper/material_naming.py` | `~195 L` | `CAT-010`: синхронизация `SILENT_FORMATS`/`subject_replaces_other` с backend (или общий helper в `naming_core`), вызов `is_noise_title` + ветка `else: fallback_title(...)` |
| `scraper/scraper/classify_index.py` (`386 L`) | `scraper/scraper/classify_index.py` | `~420 L` | `SCR-006`: фикс `_INSTITUTE_FOLDER_RE` (без союза «и» и `4.1.1`), улучшение `GroupIndex` (8-симв. ключ + уровень `Б/М/С`), фильтр `_GENERIC_ALIAS_KEYS` |
| `scraper/scraper/teachers/normalize.py` (`83 L`) | `scraper/scraper/teachers/normalize.py` | `~130 L` | `SCR-006`: валидатор ФИО (отсев «Республика Бурятия», «Доска Нет», родительного падежа и «Имя Отчество» без фамилии) |
| `scraper/scraper/ai/classifier.py` (`346 L`) | `scraper/scraper/ai/classifier.py` + `scraper/scraper/ai/subject_candidates.py` (`~220 L`) | `~310 L`<br>`~220 L` | `SCR-002`: 2-ступенчатый `SubjectMatcher` (лексико-алиасный + top-K кандидаты ~24 шт. через TF-IDF/Jaccard + опциональный `ml-service` `/embed`), возврат `subject_id = matcher.subject_id_for(...)` |
| `scraper/scraper/ai/prompts.py` (`194 L`) | `scraper/scraper/ai/prompts.py` | `~225 L` | `SCR-002`: отказ от `[:40]` в `build_profiler_system`, передача top-K кандидатов в `user`-промпт (или компактный базовый справочник `<= 25` в `system` для Context Caching), запрет титульников/лицензий/ведомостей в `CLASSIFIER_RULES` |
| `scraper/scraper/ai/profiler.py` (`118 L`) | `scraper/scraper/ai/profiler.py` | `~150 L` | `SCR-002`: подбор релевантных предметов из `subjects` по тексту `bio`/`reviews`/кафедры вместо слепых первых 40 |
| `scraper/scraper/pipeline/articles.py` (`60 L`) | `scraper/scraper/pipeline/articles.py` | `~75 L` | `SCR-010`: проверка полного текста `content_md` чанками по `50_000` (с перекрытием 500 симв.), а не только `[:50_000]` |
| `scraper/scraper/pipeline/censor_gate.py` (`203 L`) | `scraper/scraper/pipeline/censor_gate.py` | `~245 L` | `SCR-010` + `CAT-007`: декодирование `utf-8-sig` → `cp1251` → `utf-8(replace)` + проверка CJK/бинарного мусора |
| `scraper/scraper/pipeline/materials.py` (`238 L`) | `scraper/scraper/pipeline/materials.py` | `~250 L` | `SCR-010`: флаг `allow_profanity_override: bool = False` (при `manual_override` мат в `title`/`description` маскируется, `hard_block` по-прежнему отклоняется) |
| `scraper/scraper/pipeline/staged.py` (`148 L`) | `scraper/scraper/pipeline/staged.py` | `~155 L` | `SCR-010`: передача `allow_profanity_override=has_manual_override` в `ingest_file` |
| `scraper/scraper/repository/maintenance_repo.py` (`579 L`) | `scraper/scraper/repository/maintenance_repo.py` | `~600 L` | `SCR-004`: `"reports maintenance:"` в `LOCKED_QUARANTINE_NOTE_PREFIXES` и `VISION_AUDIT_CANDIDATES_SQL`, `m.subject_id` в `open_report_rows` |
| `scraper/scraper/repository/materials_repo.py` (`500 L`) | `scraper/scraper/repository/materials_repo.py` | `~520 L` | `SCR-010`: B-tree `b0..b6` SQL-префильтр для `duplicate_material_pairs` вместо `O(N^2)` в Python + `from ..extract.image_dedup` (при совместимости) |
| `scraper/scraper/maintenance.py` (`1343 L`) | `scraper/scraper/maintenance.py` (вынос отчётов/ретраев при правке >0 — или в рамках модуля `reports_maintenance.py` `~180 L`) | `<= 650 L` (для нового файла) | `SCR-004`: в `run_reports` для `wrong_meta` сопоставлять только `report_description`, не подавляя вызов LLM совпадением со старым `title`/`discipline` |

---

## 4. Конкретная инженерная механика правок

### 4.1. `privacy_core` + `BinarySanitizer`: устранение ложных замазок (`OWN-01`) и утечек (`OWN-02`, `CORE-103`, `CORE-106`, `PII-001..011`)

#### А. Переход от «презумпции виновности Capitalized-слова» к позитивной и морфологической детекции (`OWN-01`, `PII-001`, `PII-010`, `UX-007`)
1. **Морфологический фильтр `_is_non_surname_word(word)` (в `privacy_core/scientists.py` и `names_dict.py`):**
   - Расширить `_TITLE_KEEP_WORDS` базовыми терминами графиков, вёрстки, слайдов, штампов ГОСТ и образования (`количество`, `идеальное`, `идеальная`, `стоимость`, `последовательный`, `релаксация`, `сходимость`, `прочее`, `тригонометрическая`, `вычислительные`, `индивидуальная`, `пояснительная`, `прототип`, `блок-схема`, `цели`, `тенденции`, `требования`, `выкладки`, `формат`, `масштаб`, `лит`, `листов`, `разраб`, `пров`, `утв`, `н.контр`, `отлично`, `хорошо`, `удовлетворительно`, `неудовлетворительно`, `зачтено`).
   - Ввести детерминированную проверку не-фамильных суффиксов `_NON_SURNAME_SUFFIX_RE`:
     ```python
     _NON_SURNAME_SUFFIX_RE = re.compile(
         r"(?:ость|ости|остью|ение|ения|ению|ание|ания|анию|тие|тия|ство|ства|"
         r"ция|ции|цию|ика|ики|ике|ура|уры|грамма|метрия|логия|графия|"
         r"ическ(?:ий|ая|ое|ие|ого|ой|ому|им|их)|"
         r"альн(?:ый|ая|ое|ые|ого|ой|ому|ым|ых)|"
         r"ельн(?:ый|ая|ое|ые|ого|ой|ому|ым|ых)|"
         r"ационн(?:ый|ая|ое|ые)|ованн(?:ый|ая|ое|ые)|"
         r"еств(?:енный|енная|енное))$",
         re.IGNORECASE,
     )
     ```
     Если токен не входит в `_KNOWN_LEAKED_SURNAMES_RE` и совпадает с `_NON_SURNAME_SUFFIX_RE` (например, `Количество`, `Стоимость`, `Релаксация`, `Сходимость`, `Тригонометрическая`, `Последовательный`, `Вычислительные`, `Пояснительная`, `Индивидуальная`), он **никогда** не считается фамилией в `_is_surname_line` и `_strip_lone_surnames`.
2. **Запрет слепого `_strip_lone_surnames` и `_is_surname_line` в теле документов (`BinarySanitizer`):**
   - В `TextSanitizer.sanitize_text(..., strict=True, body_mode=True)` для длинного/многострочного тела документа (`BinarySanitizer` на PDF/OCR/DOCX/PPTX/XLSX/MD/TXT) одиночные Capitalized-слова на осях графиков (`Идеальное S = p`, `Стоимость Cp`), в заголовках и обычных предложениях НЕ удаляются слепо только потому, что за ними идёт латиница, формула или знак препинания.
   - Одиночная фамилия вырезается в `body_mode=True` **только если** выполнено хотя бы одно условие:
     1) токен в текущей строке или в окне `SanitizeContext` (`student_budget > 0`, т.е. в пределах 2 предыдущих строк была метка студента / `[скрыто]` / шифр группы);
     2) токен совпадает со словарём реальных фамилий (`_KNOWN_LEAKED_SURNAMES_RE` или встроенным компактным словарём частых русских фамилий / фамильным суффиксом `-ов/-ев/-ин/-ын/-енко/-ский/-цкий/-ук/-юк/-ич` при одновременном отсутствии не-фамильных суффиксов и при изолированности строки `<= 3` слов без формул `=`, `≈`, `%`, `$`, латинских переменных `Cp`, `MPI`);
     3) строка является элементом ведомости / нумерованного списка (`^\s*\d{1,3}[.)]?\s+[А-ЯЁ]`).
   - Контракты `privacy.residual_pii("Марков") == ["person"]` и `"Карпов" not in privacy.sanitize_text("Карпов")` (`test_w1_01a_mai_common.py`) сохраняются полностью, т.к. `Марков` и `Карпов` имеют суффикс `-ов` и не окружены научным контекстом.
3. **Запрет съедания первого слова в заголовках, `download_filename` и слайдах (`UX-007`, `PII-010`):**
   - Убрать предлоги и союзы (`и`, `или`, `а`, `но`, `с`, `к`, `от`, `на`, `по`, `в`, `о`, `об`, `для`, `при`) из `_NON_SAVING_NEXT_WORDS`.
   - Единственное исключение «союз `и` между двумя фамилиями» (`Рябинин и Мазурина`) обрабатывать точечным правилом: удалять пару `Word1 + (и|,) + Word2`, только если **оба** слова (`Word1` и `Word2`) проходят положительный антропоним-критерий (имеют фамильный суффикс или в словаре фамилий/имён, и ни одно не входит в `_TITLE_KEEP_WORDS`/`_NON_SURNAME_SUFFIX_RE` и не защищено как учёный/историческая персона).
   - В `downloads.py:build_public_download_filename` убрать риск усечения начала заголовка: если `sanitize_title(raw_title)` короче исходника за счёт удаления первого слова (остался начинаться со строчной буквы или предлога `и ...`, `к ...`, `по ...`), считать удаление первого слова ложным и использовать `raw_title` после очистки только явных ФИО/групп/ссылок (`_mask_persons`, `_mask_group_codes`, `_mask_links_and_contacts`, `CamelCase`-ФИО).
4. **Защита исторических личностей, библиографии (ГОСТ) и многострочного окна преподавателя (`PII-010`):**
   - Добавить `_HISTORICAL_PERSONS` (в ед. числе падежных форм: `Пётр`, `Екатерина`, `Пугачёв`, `Емельян`, `Романовы`, `Василий`, `Иван Грозный`, `Рюрик`, `Ломоносов`, `Суворов`, `Кутузов`, `Александр Невский`, `Ленин`, `Сталин` и др.) с защитой при отсутствии студенческого контекста и инициалов.
   - В распознавании библиографии (`Список литературы`, `Источники`, ссылки с годом `19\d\d|20[0-2]\d` и `— М.:` / `С. \d+`) в `body_mode` не замазывать фамилии авторов учебников с инициалами (`Левншкий В.С.`, `Ермакова В.А.`) — кроме случаев, когда строка находится в блоке подписей титульника (первые 2 страницы при наличии `Выполнил`/`Студент`/`Группа`).
   - В `image_redactor.py` и `pdf_sanitizer.py` передавать в `TextSanitizer` общий объект `SanitizeContext` по всем строкам страницы сверху вниз (`y`-сортировка), а не вызывать `_sanitize_text_strict` изолированно на каждой строке: тогда `Преподаватель:\nУшаков И.В.` сохранит `Ушаков И.В.` (`teacher_budget = 2`), а `Выполнил:\nИванов И.И.` затрёт `Иванов И.И.` (`student_budget = 2`).

#### Б. Устранение всех пропусков ПДн (`OWN-02`, `PII-002..009`, `CORE-103`, `CORE-106`, `UX-004`)
1. **Символ `_` и нумерованные склейки (`PII-002`, `PII-006`):**
   - Во всех ФИО-регулярках (`_PERSON_INITIALS_RE`, `_PERSON_FULL_RE`, `_KNOWN_LEAKED_SURNAMES_RE`) заменить `\w` в lookbehind/lookahead на явный буквенно-цифровой класс без `_`: `(?<![0-9A-Za-zА-Яа-яЁё])` и `(?![0-9A-Za-zА-Яа-яЁё])`.
   - При наличии ведущего `_` (как `_Бадрихин П. А.` на бланке подписи) или числового префикса списка (`1Агафонов`, `3Бабиан`, `1Вкноградов`) перед `[А-ЯЁ][а-яё]{2,}` в строке с ФИО/ведомостью:
     ```python
     # Ведущие подчёркивания или 1..3 цифры перед заглавной кириллицей:
     _LEADING_NOISE_BEFORE_CAP_RE = re.compile(r"(?:^|(?<=\s))(_+|\d{1,3})(?=[А-ЯЁ][а-яё]{2,})")
     ```
     Предварительно нормализовать пробел/границу для сопоставления и в `_find_changed_token_indices` помечать весь исходный склеенный токен целиком на закраску прямоугольником.
2. **Латинские OCR-инициалы и строки `> 80` символов (`PII-003`):**
   - Расширить `_PERSON_INITIALS_RE` для OCR-гомоглифов инициалов (разрешить латинские буквы-двойники `A, B, C, E, H, K, M, O, P, T, X` в инициалах рядом с кириллической фамилией):
     ```python
     _OCR_INIT_CHAR = r"[А-ЯЁABCEHKMOPTX]"
     _PERSON_INITIALS_OCR_RE = re.compile(
         rf"(?<![0-9A-Za-zА-Яа-яЁё])[А-ЯЁ][а-яё\-]{{1,20}}\s+{_OCR_INIT_CHAR}\.\s*(?:{_OCR_INIT_CHAR}\.?)?"
     )
     ```
     Плюс вариант `И.О. Фамилия` (`{_OCR_INIT_CHAR}\.\s*{_OCR_INIT_CHAR}\.\s*[А-ЯЁ][а-яё\-]{2,20}`).
   - Убрать отсечение `len(masked.strip()) <= 80` для **позитивного** поиска ФИО/подписей/групп/секретов: длинные строки вроде `* Воронко: выполнен вариант 3 вместо назначенного по журналу варианта 2...` при наличии двоеточия/подписи/студенческого контекста (`вариант`, `журнал`, `штраф`, `выполнен`, `студент`) должны маскироваться по позитивному детектору (`Фамилия:` / 2-словное ФИО).
3. **2-словные ФИО студентов и `CamelCase`-склейки (`PII-005`, `PII-007`, `UX-004`):**
   - Ввести в `privacy_core/names_dict.py` компактный словарь ~500 русских/СНГ личных имён (мужских и женских, с падежными окончаниями и уменьшительными формами: `арина`, `любовь`, `софья`, `матвей`, `давид`, `анастасия`, `иван`, `александр`, ...).
   - Добавить `_PERSON_TWO_WORD_RE`: срабатывает в `strict=True`, `sanitize_vision_summary`, `sanitize_title` и `sanitize_filename`, когда пара `Word1 Word2` образует `(Фамилия + Имя)` или `(Имя + Фамилия)` (одно слово — из `_FIRST_NAMES` с учётом регистра, второе — слово с заглавной буквы не из `_TITLE_KEEP_WORDS` и не из `_SCIENTIST_EPONYM_FORMS`, если нет научного/исторического контекста).
   - Для `CamelCase`-склеек (`ИвченкоМатвей`, `ParyevDataAnalisys`):
     ```python
     _CAMEL_CYR_SPLIT_RE = re.compile(r"(?<=[а-яё])(?=[А-ЯЁ])")
     ```
     Разбивать слитные токены в `sanitize_title`, `sanitize_filename`, `residual_pii` и `sanitize_text`: если одна из частей в `_FIRST_NAMES` или обе части похожи на фамилию/имя (и не являются термином вроде `ФизикаМеханика` или `ИнкапсуляцияИнкапсуляция` — для удвоения схлопывать дубль в `title_quality`!), маскировать/удалять токен.
4. **Снятие обхода `_TEACHER_LINE_RE` (`CORE-103`):**
   - В `TextSanitizer` (`sanitize_text`, `_strict_pass`, `residual_pii`, `_mask_inline_student_signatures`) заменить безусловный `continue` на сегментацию строки:
     1) Преподавательский префикс + **ровно одно** ФИО преподавателя после него защищаются;
     2) Остальная часть строки (особенно после 3+ пробелов, `\t`, `;`, `|`, или любого студенческого маркера `_STUDENT_SIGNATURE_RE` / `_STUDENT_CONTEXT_RE`) прогоняется через полную маскировку ПДн (`_mask_persons`, 2-словные ФИО, `_mask_group_codes`, `_mask_local_paths`, `_mask_secrets`) и проверяется в `residual_pii`.
5. **Унификация шифров групп МАИ с OCR-подменами (`PII-006`):**
   - Перенести `_OCR_GROUP_FUZZY_RE` / `_looks_like_group_code` из `binary_sanitizer.py` прямо в `shared/mai_common/privacy_core/patterns.py` и включить в `_mask_group_codes` и `residual_pii` (при этом не задевая физ. единицы `220В`, `380V`, `100К`, `430-105` без суффикса):
     - разрешить `З`/`3` в `МЗО-`, `H`/`Н` в `Н30-`, пропуск `М` при наличии буквенного суффикса уровня и года (`30-111БВ-25`, `430-105 6Д-25`), пробелы вместо дефисов (`МЗО 111БВ 25`, `М8О 211БВ 23`).
6. **Локальные пути ОС и API-ключи/секреты (`PII-009`, `UX-004`):**
   - Перенести `_LOCAL_PATH_RE` из `binary_sanitizer.py` в `privacy_core/patterns.py`, дополнив bash/zsh-приглашениями вида `[a-z0-9._-]+@[a-z0-9._-]+:(?:~|/[^\s$#]*)[$#]`, и включить в `sanitize_text`, `sanitize_student_pii` и `residual_pii` (категория `"local_path"`).
   - Добавить `_SECRET_TOKEN_RE` (в `privacy_core/patterns.py` и `code_notebook_sanitizer.py`):
     ```python
     _SECRET_TOKEN_RE = re.compile(
         r"(?i)(?:api[_-]?key|apikey|secret[_-]?key|access[_-]?token|auth[_-]?token|password|passwd|bot_token)"
         r"\s*[:=]\s*['\"]([A-Za-z0-9_\-./+=]{12,128})['\"]"
         r"|\b(?:sk-[A-Za-z0-9]{20,}|ghp_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{30,}|xox[baprs]-[A-Za-z0-9-]{20,}|AIza[0-9A-Za-z\-_]{35})\b"
         r"|\bBearer\s+[A-Za-z0-9\-._~+/]+=*"
     )
     ```
     Маскирует значения секретов на `[скрыто]` (с сохранением имени переменной `api_key='[скрыто]'` для читаемости учебного кода) и добавляет категорию `"secret"` в `_detect_residual_pii`.
7. **Гибридные PDF (`PII-008`):**
   - В `pdf_sanitizer.py` после прохода текстовой редакции проверяется каждая страница PDF:
     - `page_imgs = page.get_images(full=True)`: фильтруем встроенные растровые изображения по размеру (`width >= 150 and height >= 150`, либо суммарная площадь bbox >= 5% площади страницы, исключая 1×1 маски и мелкие иконки).
     - Если страница содержит такие растровые изображения (и `anonymous and not official_source`), страница помечается в `hybrid_ocr_pages: set[int]`.
     - Если `len(hybrid_ocr_pages) <= MAX_OCR_REDACT_PAGES` (25 стр.), только эти конкретные страницы прогоняются через `_rasterize_and_ocr_pdf_pages(..., page_indices=hybrid_ocr_pages)` (остальные страницы копируются векторно через `out_doc.insert_pdf`, сохраняя чёткий текст и низкое потребление памяти!). Если > 25 гибридных страниц — fail-closed `manual_review` (`hybrid_too_many_pages`).
8. **OOXML и SVG (`CORE-106`):**
   - В `ooxml_sanitizer.py`:
     - **XLSX:** дополнительно обрабатывать `xl/worksheets/sheet*.xml` узлы `<oddHeader>`, `<evenHeader>`, `<firstHeader>`, `<oddFooter>`, `<evenFooter>`, `<firstFooter>`, кэшированные строковые формулы `<c t="str">...<v>...</v></c>`, а также `<a:t>` в `xl/drawings/drawing*.xml` и `xl/charts/chart*.xml` (и в `_extract_all_ooxml_text` тоже!).
     - **DOCX:** дополнительно обрабатывать `<a:t>` внутри `word/diagrams/data*.xml` и `word/charts/chart*.xml`.
     - **`/media/*.svg`:** при `anonymous and not official_source` парсить XML (после XXE-проверки), удалять `<script>`, `<foreignObject>` и `on*=` атрибуты (или fail-closed `manual_review`), прогонять текст `<text>`/`<tspan>` через `_sanitize_text_strict` и пост-проверку `residual_pii`.
9. **Блокировка `legacy` и очистка БД (`PII-004`, `TGB-STR-002`, `CORE-220`, `PII-011`):**
   - В `backend/app/routers/materials.py`: включить `"legacy"` в `_BLOCKED_SANITIZATION_STATUSES = frozenset({"pending", "failed", "manual_review", "legacy"})` и убрать `"legacy"` из `_ALLOWED_PREVIEW_SANITIZATION_STATUSES` (не-админ получает `404 File not found` на `/download` и `/preview`). При этом в `MaterialFileOut` можно опционально добавить `download_blocked: bool = False` (либо ориентироваться на `404`/статус), чтобы фронт и бот (или при получении `403`/`404` от API) сразу показывали заглушку *«Файл проходит проверку приватности и временно недоступен для скачивания»* (`TGB-STR-002`).
   - В `backend/app/seeds/sanitize_anonymous_materials.py:mask_chunks`: перед `UPDATE document_chunks` вычислять `md5(clean)` и отслеживать `seen_md5_by_material[material_id]`; выполнять `UPDATE` внутри `async with db.begin_nested()` (savepoint) и при `IntegrityError` (`UniqueViolation`) удалять дублирующийся чанк (`DELETE FROM document_chunks WHERE id = :id`) вместо падения всего скрипта (`CORE-220`).
   - В `backend/app/seeds/sanitize_teacher_reviews.py`: заменить `EMAIL_LIKE_SQL` на `raw_text ~* :sql_contact_pattern OR raw_text ~* 'групп\\w*\\s+\\d{3}'` и прогонять `sanitize_review_text` (`PII-011`).

---

### 4.2. Цензура и UGC-вход (`CORE-105`, `PEN-005`, `SCR-010`)
1. **`CORE-105` (`link_analyzer.py`):** в `_iter_links` запускать `_BARE_DOMAIN_RE` по `latin = _link_view(base)`, а не по `lower = _low_view(base)`. Оригинальное написание сохраняется в `raw_host = _host_of(lower[start:end])`, поэтому `pоrnhub.com/video` даст `host="pornhub.com"` → `kind="hard"`, `1хbet.com` → `kind="hard"`, а `mаi.ru/?to=https://evil.com` → `raw_host="mаi.ru" != host="mai.ru"` → `kind="homoglyph"` (`phishing`).
2. **`PEN-005` (`ugc_validation.py` + `ugc_pipeline.py`):**
   - В `detect_kind_from_head` и `detect_kind` при декодировании `sample = head[:1024]` отрезать 1..3 неполных trailing UTF-8 continuation-байта перед `decode("utf-8")` (или проверять `for trim in range(4): try: sample[:len(sample)-trim].decode("utf-8"); break`).
   - В `ugc_pipeline.ingest_ugc` для файлов с `kind == KIND_TXT` (`.txt`/`.md`) до `create_material_record` читать префикс (до `256 КБ`, `utf-8-sig` → `cp1251` → `utf-8(replace)`), прогонять через `check_text` (отказ `422` при `ACTION_REJECT` или `PROFANITY_CATEGORY`) и через входной детектор бинарного/CJK-мусора (`CAT-007`).
3. **`SCR-010` (`articles.py`, `censor_gate.py`, `materials.py`, `staged.py`, `materials_repo.py`):**
   - `articles.py`: проверять `content_md` скользящими окнами по `50_000` симв. (шаг `49_500`, чтобы не резать слова/ссылки на границе), а не только `[:50_000]`.
   - `censor_gate.py`: `extract_text_preview` декодирует `utf-8-sig` → `cp1251` → `utf-8(errors="ignore")`.
   - `staged.py` + `pipeline/materials.py`: добавить `allow_profanity_override: bool = False` в `ingest_file()`. Когда `allow_profanity_override=True`, `hard_block` и `spam_links` по-прежнему блокируются, а `profanity` в `title`/`description` маскируется `censor_mask` и проходит без `ACTION_REJECT` (и игнорируется в `discipline`/`teacher`/`filename`, если нет `hard_block`).
   - `materials_repo.py:duplicate_material_pairs`: заменить Python `O(N^2)`-сравнение на SQL self-join через 7 B-tree индексов `b0..b6` (`WHERE a.material_id < b.material_id AND (a.b0 = b.b0 OR a.b1 = b.b1 OR ... OR a.b6 = b.b6)` с последующим точным `hamming <= threshold` по кандидатам).

---

### 4.3. Нейминг, `title_quality` и защита от CJK/бинарного мусора (`OWN-03`, `CAT-003`, `CAT-007..010`, `UX-006`)
1. **Фикс `naming_core.py`:**
   - В `is_noise_title`:
     - Убрать ограничение `len(text) > 12` для явных технических/английских заглушек (отдельным `_ENGLISH_STUB_RE`: `titlepage`, `untitled`, `presentation`, `add your files`, `getting started`, `license`, `eula`, `readme`, `main`, `report`, `test results`, `data analysis` и т.п. — ловить независимо от длины).
     - Ловить **смешанную** кириллицу+латиницу (если кириллицы и латиницы >= 2 букв и латинские слова являются транслитом/техническим суффиксом вроде `lr4 prez`, `raport chm kp`, `DZ №2`, `lab5`, кроме белого списка языков/технологий `Python`, `Java`, `SQL`, `C++`, `OpenCV`, `MPI`, `Docker`, `Linux`).
     - Ловить `CamelCase`-склейки без пробелов (`[а-яё][А-ЯЁ]` при отсутствии в белом списке аббревиатур или при совпадении с `_FIRST_NAMES`) и склеенные дубли слов (`ИнкапсуляцияИнкапсуляция`).
     - Ловить разговорные чат-фразы Telegram: начало со строчной буквы (кроме формул/`c++`/`iOS`), а также маркеры разговорной речи (`у меня вот`, `народ,`, `что думаете`, `подскажите`, `кто делал`, `надеюсь никого`, `открываем набор`, `уже завтра состоится`).
   - Расширить `GENERIC_TITLE_RE` на многословные пустышки с номерами (`Курсовая работа 6`, `Методические указания`, `Лекции (№84)`, `Лабораторная работа (№24)`, `Пояснительная записка к курсовой работе`, `Вариант по списку группы: 8`) и запретить `"описание изображения (deepseek vision)"` / `"new_subject"` / `"new subject"`.
2. **Фикс `title_quality.py` и `extractors.py` (`CAT-007`, `CAT-008`, `UX-006`):**
   - В `title_quality.py`: проверка `_has_real_cyrillic_words` не должна отключать `is_garbage_title` при наличии PS/LaTeX-артефактов (`/guillemotleft.cyr`, `/guillemotright.cyr`, `\linebreak`, `\fancyhead`, `\textit`, `}}`, `**` без пары).
   - В `extractors.py` / `text_quality_guard.py`:
     - Преобразование/вырезка битых Type1-глифов и LaTeX-управляющих токенов (`/guillemotleft.cyr` → `«`, `/guillemotright.cyr` → `»`, `\linebreak` → ` `) в `clean_extracted_text` и при очистке заголовков.
     - **Анти-мусорный валидатор кодировки (`is_junk_text_content`, защита от `id=1186`):**
       - Лимит размера загружаемого plain-text файла `.txt`/`.md`/`.rst` на входе (`ugc_validation`, `ingest`): `MAX_PLAIN_TEXT_BYTES = 5 * 1024 * 1024` (5 МБ).
       - Проверка выборки текста (первые `64 КБ` + середина `64 КБ` + хвост `64 КБ`): если при длине `>= 500` символов доля символов из диапазонов CJK Unified Ideographs (`\u4e00-\u9fff`), Hangul (`\uac00-\ud7af`), Private Use (`\ue000-\uf8ff`), суррогатов или `U+FFFD` превышает **`15%`** (и это не учебный файл курса китайского языка по явному тегу), либо длина строки без пробелов > 10 000 симв. — немедленный fail-closed отказ (`corrupt_binary_in_text`, не индексируется и не публикуется).
       - В `extract_plain_text` применять `MAX_EXTRACT_CHARS = 2_000_000` к сырому декодированному тексту **до** `re.sub(r"\n+", "\n\n", text)`.
3. **Устранение рассинхрона `material_naming.py` (`CAT-010`):**
   - В `scraper/scraper/material_naming.py` выровнять `fallback_title` с `backend` (общие `SILENT_FORMATS` и `subject_replaces_other` — через единую политику в `naming_core.py`), добавить проверку `is_noise_title` и `is_noisy_ocr`, и добавить финальный `else: resolved = fallback_title(...)` в `clean_material_fields`.
   - В `backend/app/worker_indexing_meta.py`: проверять на выходе `is_generic_title(final_title) or is_noise_title(final_title) or is_garbage_or_broken_title(final_title)` даже при `skip_naming_llm=True` и наличии `vision_meta`.

---

### 4.4. 2-ступенчатый классификатор предметов `SubjectMatcher`, `profiler` и `classify_index` (`SCR-002`, `SCR-006`, `CAT-005`)
1. **Разгрузка системного промпта (`74.7 КБ` → `<= 2.5 КБ`) и 2-ступенчатый `SubjectMatcher`:**
   - **Проблема:** после `W2-03` все `1 654` предметов получили алиасы, из-за чего `[s for s in subjects if s.get("aliases")]` вернул все `1 654` строк в `build_classifier_system`.
   - **Решение в `scraper/ai/classifier.py` + `subject_candidates.py`:**
     - **Статический `system` (Context Caching DeepSeek):** содержит `CLASSIFIER_RULES`, `CLASSIFIER_SCHEMA` и только компактный базовый список из `~20` общеуниверситетских дисциплин (`_CORE_DISCIPLINES`, без 1 654 узких спецкурсов; длина `system` `<= 2.5 КБ`).
     - **Ступень 1 (бесплатные правила):** `SubjectIndex.match(...)` + нормализованные ключи `subject_aliases`. Если `confidence >= 0.7`, DeepSeek не вызывается (`subject_id` заполнен сразу).
     - **Ступень 2 (подбор top-K кандидатов для LLM, `K = 24`):** если правила дали `none` или `ambiguous`, класс `SubjectCandidateRanker` собирает контекст материала (`filename`, `page_title`, `anchor_text`, `topic_title`, `page_markdown[:1500]`) и ранжирует все `1 654` предметов:
       1) **Лексико-триграммный/токенный скоринг** (нормализованные 3-граммы + пересечение корней слов с названиями и алиасами из `subject_aliases`);
       2) **Опциональный эмбеддинг-матч через `ml-service` `/embed`** (если доступен кэш эмбеддингов `subjects` в памяти/файле скрапера и `ML_SERVICE_URL` задан — косинусная близость вектора сниппета с векторами `1 654` предметов даёт top-20 за ~5 мс без загрузки моделей в процесс `scraper`!).
       3) Топ-K (`20–25` наиболее релевантных кандидатов, включая все из `ambiguous`-конфликта) передаются в `user`-промпт DeepSeek в секцию `КАНДИДАТЫ ПРЕДМЕТОВ (выбери отсюда или из базового списка, иначе new_subject)`.
   - **Возврат `subject_id` из `classify_material()`:** после `subject = matcher.match(subject_source)` обязательно резолвить `subject_id = matcher.subject_id_for(subject)` (если `subject != "new_subject"`), а не хардкодить `None`.
2. **Отказ от `[:40]` в профилировщике (`prompts.py`, `profiler.py`):**
   - В `build_profiler_system` убрать срез `(subjects or [])[:40]`, оставив либо только базовые 20–25 предметов в `system` (для кэша), либо в `profiler.build_profile` отбирать top-40 релевантных предметов по пересечению токенов `bio + reviews + department_code` со справочником `subjects` (через `SubjectCandidateRanker`) и передавать их в `build_profiler_user`.
3. **Резолв в `worker_vision.py` через `subject_aliases` + `pg_trgm` (`CAT-005`):**
   - В `_resolve_vision_subject(hint)` заменить устаревший SQL по `subjects.aliases` (jsonb) на запрос в `subject_aliases` (по `normalize_alias_key(hint)` и fallback по `pg_trgm` GIN-индексу с порогом `>= 0.65`, исключая `subject_id = 24` «Другое», аналогично `subject_alias_cache.py`), с проверкой цепочки `subject_redirects`.
4. **Фиксы `classify_index.py` и `teachers/normalize.py` (`SCR-006`):**
   - `_INSTITUTE_FOLDER_RE`: убрать глобальный `re.IGNORECASE` для буквы `И`; разрешить строчный регистр только для полного слова `институт`, а сокращение `И` — **строго заглавной** и только после начала строки или разделителя папки `/`, `\`, `_` без точки после числа:
     ```python
     _INSTITUTE_FOLDER_RE = re.compile(
         r"(?:(?<![0-9A-Za-zА-Яа-яЁё])(?i:институт)\s*№?\s*|(?<=^|[/\\_])И\s*[-_]?\s*)(\d{1,2})(?![0-9.])"
     )
     ```
     Проверяем: `"варианты 23 и 14"`, `"проекций и 3D"`, `"упражнения 4.1.1 и 4.1.2"` больше **не** срабатывают, а `"И4/Лекции"`, `"Институт № 8"` срабатывают.
   - `GroupIndex`: заменить `key[:6]` префикс на структурный ключ `(institute_number, course_digit, level_letter)` или `key[:7]` + проверять совпадение института/уровня, чтобы `М10О-201Б` не коллидировал с `М10О-202Б` и `М8О-201Б` не коллидировал с `М8О-201М`.
   - `teachers/normalize.py`: отбрасывать географические/организационные/нарицательные биграммы (`республика`, `область`, `университет`, `институт`, `кафедра`, `доска`, `нет`, `аудитория`), прилагательные/родительный падеж (`-ого/-его/-ой/-ей` в качестве имени/отчества без именительного ФИО) и пары `Имя + Отчество` без фамилии (`Анатолий Васильевич`, `Алексея Аркадьевича` определяются проверкой окончания `-ович/-евич/-ич/-овна/-евна/-ична` на **втором** токене из двух при отсутствии третьего токена-фамилии!).

---

### 4.5. Жёсткий гейт учебной ценности и защита карантина жалоб (`OWN-06`, `CAT-004`, `SCR-004`)
1. **Расширение `VISION_SYSTEM` и `NOT_EDUCATIONAL_TEXT_RE` (`backend/app/services/vision.py`):**
   - В `VISION_SYSTEM` явно прописать `is_educational=false` для следующих категорий (закрывает `CAT-004`):
     1) **Одиночные титульные листы** без содержания самой работы (только название вуза, кафедры, темы, ФИО и год — нет формул, задач, конспекта или текста работы);
     2) **Пустые страницы**, пустые листы тетради, фото обложек учебников без текста страниц;
     3) **Организационные документы**: ведомости оценок/баллов, журналы посещаемости, списки групп/студентов, списки распределения вариантов, расписания занятий/экзаменов (в т.ч. скриншоты `my.mai.ru`), учебные планы;
     4) **Неучебные объекты и артефакты**: портреты людей/преподавателей, скриншоты интерфейса GitHub/GitLab без учебного контента, лицензии ПО/EULA.
   - Расширить `NOT_EDUCATIONAL_TEXT_RE`: добавить `(?:без\s+учебного|пустая\s+страница|не\s+заполнен\w*|только\s+титульн\w+|титульная\s+страница\s+без|обложк\w*\s+(?:учебник|пособи)|ведомост[ьи]\s+(?:групп|оценок|баллов|успеваемост)|список\s+(?:с\s+оценками|группы|вариантов|распределения)|расписание\s+(?:занятий|экзаменов)|скриншот\s+(?:репозитория|страницы)|портрет\s+преподавателя)`.
   - Расширить `PERSONAL_JOURNAL_RE` (`privacy_core/public_contacts.py`): добавить `ведомость группы`, `список с оценками`, `сводная ведомость`, `таблица успеваемости`, `список распределения вариантов`, `расписание занятий/экзаменов`.
2. **Детерминированный анти-мусорный гейт для текстовых и OCR-материалов (`worker_indexing_meta.py`, `ugc_audit.py`, `censor_gate.py`):**
   - **Детектор шаблонов GitLab/лицензий (`_JUNK_BOILERPLATE_RE`):** `Add your files` + `To make it easy for you to get started with GitLab`, чистые OSS-лицензии (`Permission is hereby granted, free of charge` / `MIT License` / `Apache License, Version 2.0` / `BSD 3-Clause` / `End User License Agreement`) без учебного контекста (`лабораторная`, `лекция`, `конспект`, `теорема`) → немедленный отказ (`rejected`, `junk_boilerplate`).
   - **Детектор одиночного титульника (`is_cover_page_only`):** если `page_count <= 2` (или `None` для одного фото) и после удаления шапок МАИ (`Московский авиационный институт`, `Институт №`, `Кафедра`, `Выполнил`, `Проверил`, `Группа`, `Москва 20\d\d`, `Вариант`) остаётся `< 180` осмысленных символов (и нет формул/листингов кода) → не публиковать в `approved` (в `ugc_audit` / `Vision` / `worker` отклонять как `cover_only`).
   - В `ugc_audit._AUDIT_SYSTEM` явно добавить запрет на одиночные титульники, ведомости, расписания, лицензии ПО и бинарный/CJK-мусор.
3. **Защита карантина жалоб (`SCR-004`):**
   - В `scraper/repository/maintenance_repo.py` и `backend/app/worker_helpers.py`: добавить `"reports maintenance:"` в `LOCKED_QUARANTINE_NOTE_PREFIXES` и `AND BTRIM(COALESCE(m.moderation_note, '')) NOT LIKE 'reports maintenance:%'` в `VISION_AUDIT_CANDIDATES_SQL`.
   - В `maintenance_repo.py:open_report_rows()`: добавить `m.subject_id` в `SELECT`.
   - В `scraper/maintenance.py:run_reports()`: при `category == "wrong_meta"` выполнять бесплатный `index.match(row.get("report_description"))` ТОЛЬКО по тексту жалобы студента, а не по старым ошибочным `title`/`description`/`discipline` карточки.

---

## 5. План тестов (регрессионные, золотой корпус и CI)

### 5.1. Исправление анти-паттернов в существующих тестах
1. **`backend/tests/test_b1_legacy_pdf_backfill.py:L576-580` (`PII-004`):**
   - **Было:** тест откатывал файл в `sanitization_status='legacy'` и проверял `dl.status_code == 200` (закрепляя утечку ПДн).
   - **Стало:** после `run_rollback()` (возврат в `sanitization_status='legacy'`) публичные запросы `GET /materials/files/{fid}/download` и `GET /materials/{mid}/files/{fid}/preview/1` без `X-Admin-Token` обязаны возвращать **`HTTP 404`**, а с валидным `X-Admin-Token` на `/download` — `HTTP 200`.
2. **`backend/tests/test_w0_02a_censorship_gates.py` (`test_parity_and_stdlib_only`):**
   - Обновить проверку ядра `mai_common.censorship` под пакетную структуру `shared/mai_common/censorship/*.py`: проверять каждый `.py` файл пакета на `LF`, отсутствие `BOM`, чистоту импортов (`STDLIB_IMPORTS` + только подмодули `mai_common.censorship.*`). Сохранить строгий побайтовый `SHA-256` паритет между `backend/app/services/censorship.py` и `scraper/scraper/censorship.py` (и аналогично для `subject_normalizer.py`).
3. **`backend/tests/test_w5_02_architecture_and_contracts.py`:**
   - В `test_module_size_budgets()` добавить проверки `<= 650 L` для всех модулей новых пакетов: `shared/mai_common/**/*.py`, `backend/app/services/binary_sanitizer/*.py`, `backend/app/services/extractors.py`, `scraper/scraper/ai/*.py`.

### 5.2. Золотой корпус реальных кейсов `OWN-01` .. `OWN-06` (новый автономный сьют `backend/tests/test_f2_golden_corpus.py` + `scraper/tests/test_f2_subjects_and_gates.py`)

| Блок корпуса | Реальные кейсы (на базе аудита `03` и `04`) | Проверяемый инвариант |
|---|---|---|
| **1. Анти-ложные замазки (`OWN-01`, `PII-001`, `PII-010`, `UX-007`)** | • Титульник МАИ (`Институт № 3 «Системы управления...»`, `Вычислительные машины`, `на тему: «Игровая программа "..."»`, `mid=3531`)<br>• График MPI (`Количество МР!-процессов`, `Идеальное S = p`, `Идеальная E = 100%`, `Стоимость Cp`, `Последовательный`, `Релаксация`, `Сходимость`, `Прочее`, `mid=3192`)<br>• Конспекты и слайды (`Тригонометрическая и показательная формы`, `Цели и задачи`, `Тенденции и принципы проектирования`, `Требования к оформлению`, `Выкладки по дискретной математике`)<br>• ГОСТ штампы (`Формат`, `Масштаб`, `Лит.`, `Листов`, `Разраб.`, `Пров.`, `(Фамилия)`) и история (`Петра`, `Екатерины`, `Емельяна Пугачева`, `Романовыми`)<br>• Многострочное `Преподаватель:\nУшаков И.В.` и `Профессор Иванов И.И.` | `0` ложных замазок / `[скрыто]` на всём корпусе; `build_public_download_filename` не отрезает первое слово (`Тенденции и принципы...pdf`); `Ушаков И.В.` сохранён; `test_w1_01a` (`Марков`/`Карпов` без научного контекста) по-прежнему маскируется |
| **2. Детекция ПДн и секретов (`OWN-02`, `PII-002..009`, `CORE-103`, `CORE-106`, `UX-004`)** | • `_Бадрихин П. А.` (`mid=3626`), `1Агафонов Давид Алексеевич`, `3Бабиан` (`mid=2748`)<br>• Латинские OCR-инициалы: `A.A.`, `E. А.`, `H. П.` (`mid=2906, 2894`)<br>• Длинная строка `> 80` симв.: `* Воронко: выполнен вариант 3...` (`mid=3158`)<br>• `CORE-103`: `Проверил: доцент Смирнов А.В.   Выполнил: студент Петров И.И.`<br>• Группы: `МЗО-109БЗ-25`, `Н30-109БП-25`, `30-111БВ-25`, `430-105 6Д-25`, `МЗО 111БВ 25`<br>• 2-словные ФИО Vision (`Семенова Любовь`, `Гривцова Арина`) и `CamelCase` (`ИвченкоМатвей lr4 prez`)<br>• Пути ОС (`C:\Users\vitos\...`, `/home/vitos/Studying/...`, `vitos@pop:~/labs$`) и секреты (`api_key='4bPbjJshpACAq3bvhyOT'`, `sk-proj-...`)<br>• Гибридный PDF (`text_layer >= 50` + скан с ПДн на стр. 2)<br>• XLSX `<oddHeader>` / `drawings` / `charts`, DOCX `diagrams/data1.xml`, `/media/diagram.svg` | Все 100% ПДн и секретов вырезаны (`clean` не содержит ни одного токена, `residual_pii` до очистки ловит `local_path`/`secret`/`person`/`group`, после очистки — `[]`); гибридный PDF замазывает растровую страницу |
| **3. Цензура и UGC (`CORE-105`, `PEN-005`, `SCR-010`)** | • Голые гомоглифные домены: `pоrnhub.com/video`, `1хbet.com`, `mаi.ru/?to=https://evil.com`<br>• `POST /ugc/materials` с обсценным `.txt` (ожидается `422` до MinIO/БД)<br>• Кириллический `.txt` ровно 1024+ байт (2-байтный символ на границе `1024` B)<br>• `articles.py` с запрещённой ссылкой на позиции `55_000`; `cp1251` файл в `censor_gate`; `manual_override=True` в `staged.py` | Гомоглифы отклоняются/помечаются как `hard`/`phishing`; кириллический `.txt` не получает `415`; `manual_override` проходит в `ingest_file` с маскировкой мата, но блокирует `hard_block` |
| **4. Нейминг и CJK-мусор (`OWN-03`, `CAT-003`, `CAT-007..010`, `UX-006`)** | • Заглушки: `titlepage`, `Add your files`, `Untitled (1)`, `Описание изображения (DeepSeek Vision)`, `new_subject`, `ИвченкоМатвей lr4 prez`, `Курсовая работа 6`, `Лекции (№84)`, `у меня вот такое есть`, `народ, что думаете...`<br>• Глифы/LaTeX: `/guillemotleft.cyrДискретный анализ/guillemotright.cyr`, `\linebreak`, `\fancyhead`<br>• Синтетический 100 КБ файл с `50%` случайного CJK/PUA (аналог `id=1186`)<br>• Паритет `backend.material_naming` ↔ `scraper.material_naming` | `needs_naming` / `is_noise_title` / `is_generic_title` отлавливают 100% мусорных заголовков; `id=1186`-подобный файл отсеивается до чанковки; `clean_extracted_text` зачищает `/guillemot*.cyr` |
| **5. Предметы, `classify_index` и гейт учебности (`OWN-04`, `OWN-06`, `SCR-002`, `SCR-004`, `SCR-006`, `CAT-004`)** | • `SubjectMatcher` с `1 654` синтетическими предметами с алиасами (`len(system_prompt) <= 3000`, `subject_id != None`)<br>• `build_profiler_system` для предмета на букву «Ф» (`Физика`) и «М» (`Математический анализ`) при `1 654` предметах<br>• `detect_institute_number`: `"варианты 23 и 14"`, `"проекций и 3D"`, `"упражнения 4.1.1 и 4.1.2"` → `None`; `"И4/Лекции"` → `4`<br>• `normalize_fio`: `"Республика Бурятия"`, `"Доска Нет"`, `"Анатолий Васильевич"` → отфильтрованы/не инвертированы<br>• `VISION_SYSTEM` / `parse_vision_json` / `is_personal_journal`: титульник, ведомость группы, расписание, лицензия, `Пустая страница` → `is_educational=False`<br>• `SCR-004`: материал с `moderation_note='reports maintenance: ...'` не попадает в `VISION_AUDIT_CANDIDATES_SQL` | Промпт `< 3 КБ`, `subject_id` заполнен, `Физика` видна профилировщику, союз «и» не даёт ложных институтов, мусорные документы/фото не проходят в `approved`, карантин жалоб защищён |

### 5.3. Команды приёмки после реализации F.2 (ворота проверки)
1. **Паритет, чистота слоёв и бюджеты `<= 650 L`:**
   - `docker compose exec -T backend python -m tests.test_w0_02a_censorship_gates`
   - `docker compose exec -T backend python -m tests.test_w1_01a_mai_common`
   - `docker compose exec -T backend python -m tests.test_w5_02_architecture_and_contracts`
   - Проверка `backend/app/services/subject_normalizer.py` == `scraper/scraper/subject_normalizer.py` по SHA-256 и `LF` без `BOM` во всех изменённых файлах.
2. **Юнит- и интеграционные сьюты ПДн, санитайзера, UGC и Vision:**
   - `docker compose exec -T backend python -m tests.test_privacy`
   - `docker compose exec -T backend python -m tests.test_binary_sanitizer`
   - `docker compose exec -T backend python -m tests.test_b1_legacy_pdf_backfill`
   - `docker compose exec -T backend python -m tests.test_w0_01_pii_and_moderation`
   - `docker compose exec -T backend python -m tests.test_media_vision_gate`
   - `docker compose exec -T backend python -m tests.test_f2_golden_corpus`
3. **Сьют `scraper` (вкл. запрет ML/`fitz` и классификатор):**
   - `docker compose exec -T scraper python -m pytest tests/test_no_ml_imports.py tests/test_privacy.py tests/test_deepseek_policy.py tests/test_profiler_subjects.py tests/test_f2_subjects_and_gates.py -q`
   - Полный регрессионный прогон `scraper`: `docker compose exec -T scraper python -m pytest -q` (дельта `llm_budget` = `0¥`, все тесты с замоканным или локальным контуром).
