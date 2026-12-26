# 02_scraper_adapters_tg_github_cloud.md — Аудит адаптеров, Telegram, GitHub, облаков и краулера

> Режим: STRICT READ-ONLY. Записи добавляются немедленно по протоколу «нашёл → сразу записал» (`ID: ADP-001, ADP-002...`).

## Метрики и сводка потока

- **Прочитано файлов:** `70 / 70` (ядро краулера `3`, `extract/` `10`, `adapters/` `18`, `tg/` `22`, `tg/cloud/` `7`, `fixtures/` `10`).
- **Проверено на живой БД (`SELECT`):** `materials` (`2 799`, из них `2 187` `approved`), `scraped_items_queue` (`2 096` `telethon`, `839` `github_mai`, `60+52+2` `universal`, `15` `mai_official`, `3` `teacher_reviews`), `telegram_messages` (`0`), `web_sources` (`47`), `discovered_sources` (`190`), `teachers` (`2 161`), `teacher_reviews` (`3 219`).
- **Всего находок:** `10` (`P0`: `0`, `P1`: `6`, `P2`: `3`, `P3`: `1`).

## Находки (`ADP-*`)

### [ADP-001] [P1] Потеря мультифайловых постов и альбомов документов/смешанных вложений в Telegram (`harvester_sync.py`, `tg/pipeline.py`)
- **Категория:** `DataLoss`
- **Локация:**
  - `scraper/scraper/tg/harvester_sync.py:L255-L300,L358-L416,L526`
  - `scraper/scraper/extract/page_grouping.py:L68-L120`
  - `scraper/scraper/tg/pipeline.py:L157-L246,L280-L315`
- **Суть бага:**
  1. В `harvester_sync.py:L255` сообщения группируются через `group_photo_series(posts, ...)`, внутри которой `group_by_grouped_id(posts)` (`page_grouping.py:L68-L90`) объединяет в один `unit` **любые** сообщения с одинаковым `grouped_id` (в т.ч. альбом из нескольких PDF/DOCX-документов или смешанный альбом `фото + документ`). Далее в `harvester_sync.py:L263-L265` фильтрация и выбор ветки выполняются только по `head = unit[0]`, а при `kind == "document"` в `staged_items` (`L401-L416`) ставится **только `head`**. При этом на `L358-L363` `deduper.mark_message` и `new_unique_ids` проставляются **для всех `item in unit`**, а на `L526` `_mark_processed(unit)` сдвигает чекпоинт `processed_last_id` поверх всех сообщений группы. В итоге `unit[1:]` (2-й..N-й документы в альбоме) теряются навсегда.
  2. В `tg/pipeline.py:L175` для любой группы `len(group) > 1` принудительно выставляется `kind = KIND_ALBUM`. В `_filter_problem` (`L213-L217`) для `KIND_ALBUM` отбираются только `KIND_ALBUM`/`KIND_PHOTO`; если в альбоме только документы (PDF/DOCX), возвращается `"album without photos"` и весь альбом отбрасывается. Если альбом смешанный (`фото + документ`), `_album_candidate` (`L283-L289`) пытается скачать каждый элемент через `download_photo`, игнорируя/ломая документную часть.
- **Доказательство (PoC / Цифры по БД):**
  ```sql
  SELECT siq.payload_json->>'material_kind' AS mkind, COUNT(*) AS cnt,
         COUNT(DISTINCT (siq.payload_json->>'tg_chat_id', siq.payload_json->>'tg_grouped_id')) AS distinct_gids
  FROM scraped_items_queue siq
  WHERE siq.payload_json->>'source' = 'tg_mai' AND COALESCE(siq.payload_json->>'tg_grouped_id', '') <> ''
  GROUP BY 1;
  ```
  Результат: `photo`: `660` записей (`558` `distinct_gids`), `scan`: `4` записи (`4` `distinct_gids`), документные альбомы (`material_kind IS NULL` с `tg_grouped_id`): **`0` записей**.
- **Влияние на студента / систему:** При отправке пачки лабораторных или билетов одним альбомом документов в Telegram-канал в библиотеку попадает максимум первый файл (в `harvester_sync`) либо не попадает ни одного (в `tg/pipeline`).

### [ADP-002] [P1] Потеря файлов, архивов и контекста в GitHub-адаптере (`MAX_FILES_PER_REPO = 15`, игнор `.zip`/кода, отрыв `README.md` от `tasks/*`)
- **Категория:** `DataLoss`
- **Локация:**
  - `scraper/scraper/adapters/github_consts.py:L88-L108` (`ALLOWED_EXT`, `MAX_FILES_PER_REPO = 15`, `README_MIN_CHARS = 1500`)
  - `scraper/scraper/adapters/github_scoring.py:L87-L162,L412-L426` (`select_files`, `read_source_text`)
  - `scraper/scraper/adapters/github_plan.py:L460-L552`
  - `scraper/scraper/adapters/github_ingest.py:L164-L285`
- **Суть бага:**
  1. **Усечение до 15 документов на репозиторий:** В `github_scoring.py:L148-L149` `select_files` обрывает сбор при `len(selected) >= limit` (`MAX_FILES_PER_REPO = 15`), а `github_plan.py:L464` дополнительно режет `documents[:per_repo]`. По завершении цикла (`github_plan.py:L550`) репозиторий помечается `done.add(entry.full_name)` в чекпоинте. Остальные файлы крупных архивов (`denfad/LabsMAI` 27 МБ, `DVDemon/mai_oop` 41 МБ, `calculation-methods/M8O-408B-20` 86 МБ) не загружаются никогда.
  2. **Игнор `.zip` и исходников кода:** `ALLOWED_EXT` (`github_consts.py:L88-L90`) содержит только `(".pdf", ".docx", ".doc", ".pptx", ".md", ".tex", ".txt", ".djvu", ".ipynb")` — отсутствуют `.zip`, `.rar`, `.7z` (хотя `.zip` есть в `extract/urls.py`, а архивы+код есть в `tg/filters.py`). Все `tasks/*.zip` и исходники лабораторных отсекаются на уровне `select_files()`.
  3. **Отрыв `README.md` от файлов папки:** `select_files` отбирает `README.md` как самостоятельный документ (при `useful >= 1500` и `not looks_like_toc`), не передавая текст `README.md` в контекст классификации/описания соседних файлов (`_process_file`), а оглавления со ссылками на задания отбрасываются (`readme_toc`).
  4. **Систематический сброс `.djvu`:** Формат `.djvu` разрешён в `ALLOWED_EXT`, но `read_source_text` (`github_scoring.py:L422-L424`) безусловно бросает `ValueError("djvu без текстового слоя")`, из-за чего `_process_file` (`github_ingest.py:L215`) отклоняет его как `unreadable_file` (без fallback в OCR-очередь, в отличие от PDF-сканов в TG).
- **Доказательство (PoC / Цифры по БД):**
  В `scraped_items_queue` (`source='github_mai'`, `839` записей) из многотомных репозиториев взяты только первые батчи документов: `calculation-methods/M8O-408B-20` (86 МБ) — `25` док., `calculation-methods/M8O-409B-20` (24 МБ) — `25` док., `denfad/LabsMAI` (27 МБ) — `24` док., `C4be/MAI-M8O-109CB-BD-2024-2025` — `24` док. (`id=386` `lab-10/Readme.md` со ссылкой на `lab-10/inf-book-task.pdf` сохранён в отрыве от `id=387`), `DVDemon/mai_oop` (41 МБ) — `13` док.; `.zip` и `.djvu` — **`0`**.
- **Влияние на студента / систему:** Крупные учебные архивы МАИ обрезаются по алфавиту на первых 12–15 файлах, задания в `.zip` и книги в `.djvu` не попадают в библиотеку, а поясняющие `README.md` оторваны от файлов лаб.

### [ADP-003] [P1] Недостижимый `resolve_folder()` в `tg/cloud/yandex.py` и отсутствие `deadline`/`institute_id` в `yandex_disk.py`
- **Категория:** `DataLoss` / `ScraperBug`
- **Локация:**
  - `scraper/scraper/tg/cloud/yandex.py:L113-L225` (`resolve_folder`, `resolve`)
  - `scraper/scraper/tg/pipeline.py:L445-L470` (`_cloud_candidates`)
  - `scraper/scraper/crawler.py:L880-L883` (`run_source` → `run_yandex_source`)
  - `scraper/scraper/adapters/yandex_disk.py:L100-L108,L353-L370`
- **Суть бага:**
  1. В `tg/cloud/yandex.py:L213-L216` функция `resolve()` сначала вызывает `href = _download_href(client, public_key)` и при непустом `href` сразу возвращает `[CloudFile(host="yandex", url=href, kind="file")]`. Однако публичный API Яндекс.Диска (`/v1/disk/public/resources/download`) возвращает `200 OK` с `href` на `.zip`-архив **и для папок тоже**. Из-за этого `resolve_folder(...)` (`L217`) в `tg.cloud.resolve()` не вызывается никогда, `folder_path`/`md5`/`sha256` теряются, условие `propose_yandex_folder` в `tg/pipeline.py:L451` остаётся мёртвым кодом, а папка целиком либо отбрасывается как `.zip`, либо не распаковывается.
  2. В самой `resolve_folder()` (`yandex.py:L55-L65,L154`) `_list_resource` читает только первую страницу (`limit=200` без `offset`), теряя хвост крупных папок.
  3. В `crawler.py:L880-L883` вызов `run_yandex_source(settings, source, trigger=trigger)` не передаёт `deadline` (в отличие от `run_github_source(..., deadline=deadline)`), а `yandex_disk.py:L353-L370` не передаёт `institute_id` и `quarantine_raw` в `ingest_file`.
- **Доказательство (PoC / Цифры по БД):**
  В `web_sources` (`47` записей) — **`0`** источников с `adapter_name='yandex_disk'`; в `discovered_sources` (`190` записей) — **`0`** записей `source_type='cloud_folder'`; в `scraped_items_queue` — **`0`** записей с `cloud_host='yandex'`.
- **Влияние на студента / систему:** Публичные папки Яндекс.Диска из Telegram не разбираются на отдельные учебные файлы и не попадают в очередь `discovered_sources(cloud_folder)`.

### [ADP-004] [P1] Мусорные заглушки (`Add your files`, `titlepage`), потеря контекста папки, утечка `new_subject` и слитных ФИО (`ИвченкоМатвей`) в `github_mai`
- **Категория:** `BadNaming` / `JunkContent` / `PII-Leak`
- **Локация:**
  - `scraper/scraper/adapters/github_consts.py:L131-L157,L226-L234` (`SKIP_FILENAMES`, `_TECHNICAL_STEM_RE`)
  - `scraper/scraper/adapters/github_scoring.py:L443-L482` (`title_from_path`, `is_technical_stem`, `looks_like_toc`)
  - `scraper/scraper/adapters/github_ingest.py:L118,L246-L289`
- **Суть бага:**
  1. `looks_like_toc` (`github_scoring.py:L472-L482`) проверяет только долю markdown-ссылок `](`, поэтому стандартные шаблоны пустого GitLab/GitHub `README.md` (`# Add your files / ## Getting started / To make it easy for you to get started with GitLab...`, длина > 1500 симв.) проходят фильтр и публикуются как материалы.
  2. `SKIP_FILENAMES` и `_TECHNICAL_STEM_RE` (`github_consts.py:L131-L157,L226-L234`) не отфильтровывают `titlepage.tex`, `titul.tex`, `Lab10Otchet`, `lab1CR report`, `stage a report`, `lr2 prez`, а `meaningful_length` засчитывает LaTeX-разметку титульника (`\begin{titlepage}`, `\vspace{48pt}`) за `>= 400` полезных символов.
  3. `title_from_path("2_course/difury/lections.pdf")` (`github_scoring.py:L447`) отбрасывает путь папок. При слитном ФИО студента в имени файла (`ИвченкоМатвей_М8О-307Б-23_lr2_prez.pdf`) `privacy.sanitize_title` не разделяет CamelCase-склейку `ИвченкоМатвей` и пропускает ПДн (фамилию+имя студента) в публичные `title` и `filename`. В ранних прогонах служебный маркер `_deterministic_classification` `"new_subject"` (`github_ingest.py:L118`) также просочился в публичные названия и имена файлов.
- **Доказательство (PoC / Цифры по БД):**
  ```sql
  SELECT COUNT(*) FILTER (WHERE m.title ~* '^[A-Za-zА-Яа-яЁё0-9_\-\s]{1,25}$' AND m.title ~* '(lr|lab|hw|prez|otchet|report|task|lec|readme|titlepage|add your files)') AS tech_title_cnt,
         COUNT(*) FILTER (WHERE m.title ~* '^(тема:|вы получите|команда для|я допустил|операция будет|когда я запись)') AS bad_readme_line_cnt
  FROM materials m WHERE m.moderation_status = 'approved';
  -- tech_title_cnt = 50, bad_readme_line_cnt = 36
  ```
  Конкретные `material_id` в `approved`:
  - GitLab-заглушки: `id=683` (`title='Add your files'`, `DYArtem/pioa-m6o-122bv-25/main/README.md`), `id=3177` (`title='Add your files'`, `arina280607-cell/risk-metrics-calculator/main/README.md`, `subject_id=NULL`, `institute_id=NULL`).
  - Титульники LaTeX: `id=3453` (`title='titlepage'`, `stud/Khajrullina/report_3/src/titlepage.tex`), `id=3454` (`title='titlepage'`, `stud/Zvereva/4.1/report4.1/src/titlepage.tex`), `id=506`, `id=580` (`Численные методы: titlepage`).
  - Слитные ФИО студента (`PII-Leak`): `id=3018` (`ИвченкоМатвей lr1`), `id=3019` (`ИвченкоМатвей lr2`), `id=3020` (`ИвченкоМатвей lr2 prez`, `filename='ИвченкоМатвей lr2 prez.pdf'`), `id=3021` (`ИвченкоМатвей lr3`), `id=3173` (`ИвченкоМатвей lr4`), `id=3174` (`ИвченкоМатвей lr4 prez`).
  - Технические/мусорные заголовки: `id=562..577` (`Lab10Otchet`..`Lab15Otchet`), `id=658,659` (`report 678`), `id=350,352,357,359,363` (`stage a/b report`), `id=640..642` (`laboratory 3`, `seminar 10`), `id=390` (`Вы получите сообщение об ошибке`), `id=391` (`Команда для создания таблицы может быть, например, такой`), `id=549` (`Когда я запись включил, вижу, что кто-то включился, кто-то нет`).
  - Утечка `new_subject`: `id=42` (`title='Курсовая работа · new_subject (1 курс)'`, `filename='Курсовая работа new subject (1 курс).docx'`), `id=2500` (`filename='new subject - AiDa4.ipynb'`).
- **Влияние на студента / систему:** Засорение выдачи пустыми шаблонами и неинформативными названиями, а также утечка ФИО студента-автора (`ИвченкоМатвей`) в публичный каталог.

### [ADP-005] [P1] Адаптер отзывов `teacher_reviews` (`mai-sten.online`) собирает картинки со страниц преподавателей как «учебные материалы»
- **Категория:** `JunkContent` / `WrongSubject`
- **Локация:**
  - `scraper/scraper/crawler.py:L70-L74,L405-L420,L1044-L1046`
  - `scraper/scraper/extract/image_filters.py:L55-L63,L178-L217`
- **Суть бага:**
  В `crawler.py:L1044-L1046` метод `_handle_page_images` вызывается для любого веб-источника, у которого `config_json.collect_images` не выставлен явно в `false` (по умолчанию `True`), включая `teacher_reviews`. В `WEB_PHOTO_PAGE_NOISE_RE` (`L70-L74`) домены/пути отзывов (`/prepods/`, `mai-sten.online`, `studzona.com`) не исключены. На странице преподавателя при появлении картинок с маркером из `EDU_IMAGE_MARKERS_RE` (`tasks`, `photo`, `scan` и т.п.) краулер забирает все изображения DOM, включая фотографию преподавателя, и склеивает их в PDF-материал.
- **Доказательство (PoC / Цифры по БД):**
  `material_id=1073` (`moderation_status='approved'`, `adapter_name='teacher_reviews'`): `title='Задачи на движение: примеры 25-01 и 25-02 (11 класс, МАИНО)'`, `filename='А_Н_3_Про_преподов_МАИ_СтЭн_Фото_5_стр.pdf'`, `url='https://mai-sten.online/prepods/03/gridin/'`, `file_url='https://mai-sten.online/prepods/03/gridin/prepods_308_gridin.jpg'`. В `payload_json.image_urls` первой страницей склеен портрет преподавателя с 4 школьными картинками.
- **Влияние на студента / систему:** В вузовскую библиотеку попадают портреты преподавателей и нерелевантные картинки со страниц отзывов.

### [ADP-006] [P1] Игнор облачных ссылок, преждевременный `mark_message` при лимите и 40.2% материалов без `institute_id` в `tg.harvester`
- **Категория:** `DataLoss` / `WrongSubject` / `ScraperBug`
- **Локация:**
  - `scraper/scraper/tg/harvester_context.py:L112-L120,L240-L270` (`select_post`, `binding_from_context`)
  - `scraper/scraper/tg/harvester_sync.py:L358-L374` (`deduper.mark_message` до `per_channel_limit`/`budget`)
  - `scraper/scraper/tg/harvester_publish.py:L202` (`check_parts(raw_text[:50000], ...)`)
- **Суть бага:**
  1. `harvester_context.py:select_post` (`L112-L120`) не проверяет наличие облачных ссылок (`detect_cloud_links`) в текстовых постах короче `MIN_GUIDE_CHARS = 1200` (в отличие от `tg/pipeline.py`). Короткие посты с Яндекс.Диском/GDrive/GitHub в каналах харвестера молча отбрасываются как `short_text`.
  2. В `harvester_sync.py:L358-L363` `deduper.mark_message` и `new_unique_ids.append(...)` выполняются **до** проверки лимита `if per_channel_limit and planned_here >= per_channel_limit: break` (`L368-L373`). Юнит, на котором срабатывает остановка по лимиту, не попадает в `staged_items`, но его `file_unique_id` сохраняется в чекпоинт (`L557`), из-за чего при следующем запуске с `--resume` он пропускается как `duplicate_unique_id`.
  3. В `harvester_publish.py:L202` и `github_ingest.py:L231` цензура тела документа проверяет только срез `[:50000]` символов.
  4. В `binding_from_context` (`harvester_context.py:L240-L270`) при отсутствии шифра группы в подписи/названии топика (например, `"24 вариант ИиКГ"`) и промахе `SubjectIndex` (аббревиатура `ИиКГ` не распознаётся) `institute_number` остаётся `None` (нет фолбэка на `default_institute_id` источника).
- **Доказательство (PoC / Цифры по БД):**
  Из `1 304` `approved`-материалов `tg_mai` в БД `524` (`40.2%`) имеют `institute_id IS NULL`. В `scraped_items_queue` для `tg_mai` есть 6 зависших записей со статусом `approved` и `moderation_note = 'ingest failed'` (`id=1354, 1562, 1563, 1622, 2226, 3010`), в т.ч. с нераспознанными топиками `"24 вариант ИиКГ"` / `"12 вариант ИиКГ"` (`subject_id = null`, `institute_number = null`).
- **Влияние на студента / систему:** Теряются облачные ссылки и граничные посты при лимитах в TG-каналах; 40% материалов из TG не привязаны ни к одному институту.

### [ADP-007] [P2] Загрузка страницы в RAM до проверки `MAX_PAGE_BYTES`, fail-open в `RobotsCache` и пробелы SSRF/редиректов (`fetching.py`, `ssrf.py`, `tg/cloud/*`)
- **Категория:** `Security/SSRF` / `Concurrency/Memory`
- **Локация:**
  - `scraper/scraper/fetching.py:L143-L157,L218,L274-L276`
  - `scraper/scraper/ssrf.py:L33-L57,L510-L525`
  - `scraper/scraper/adapters/github_ingest.py:L187`, `github_images.py:L97`
  - `scraper/scraper/tg/cloud/github.py:L39-L47`
  - `scraper/scraper/tg/cloud/stream.py:L247-L263`
- **Суть бага:**
  1. `fetching.py:L218` (`_get_with_manual_redirects`) использует `client.get(...)` без `stream=True`, полностью вычитывая ответ в `response.content` (RAM) **до** проверки `if len(response.content) > MAX_PAGE_BYTES:` (`L274`). При отдаче крупного файла под `text/html` возможен OOM контейнера `scraper` (`768m`). Аналогично `github_ingest.py:L187` и `github_images.py:L97` держат до 100 МБ / все фото группы целиком в RAM (`tmp.read()`).
  2. В `fetching.py:L150-L155` (`RobotsCache.allowed`) при превышении `ROBOTS_MAX_REDIRECTS` цикл завершается через `break` с пустым `lines = []`, что интерпретируется `RobotFileParser` как «разрешено всё» (fail-open), вместо запрета.
  3. В `ssrf.py:L33-L57` (`FORBIDDEN_HOSTS`) отсутствуют внутренние хосты `pgbouncer`, `ml-service`, `redis-cache`; в `install_ssrf_pinning` (`L510-L525`) пулы `HTTPProxy`/`SOCKSProxy` пропускаются (`return`), а `make_client` не отключает `trust_env=True`, поэтому при заданном системном `HTTP_PROXY` IP-pinning отключается.
  4. В `tg/cloud/github.py:L39-L47` `default_branch` при использовании `httpx.Client(follow_redirects=False)` получает `301` для переименованных репозиториев и молча откатывается к `"main"` вместо следования редиректу. В `tg/cloud/stream.py:L247-L263` расширение проверяется уже после полного скачивания файла (до 100 МБ) на диск.
- **Доказательство (PoC / Цифры по БД):**
  Трассировка `fetching.py:L218,L274`, `fetching.py:L150`, `ssrf.py:L510`, `tg/cloud/github.py:L39` (в `DEFAULT_SEED_REPOS` в `github_consts.py:L30` явно отмечен редирект `vitosotdihaet/mai-labs → mai-fundinf-labs`).
- **Влияние на студента / систему:** Риск OOM на больших HTML/GitHub ответах, лишний дисковый трафик при облачном скачивании и провал `codeload` для переименованных репо из TG-ссылок.

### [ADP-008] [P2] Пропуск слитных ФИО в HTML-адаптерах, игнор `deadline` в `yandex_disk` и ошибки `github_api` / `github_plan` при 304 и rate-limit
- **Категория:** `ScraperBug` / `DataLoss`
- **Локация:**
  - `scraper/scraper/adapters/mai_official.py:L14-L15,L92-L102`
  - `scraper/scraper/adapters/teacher_reviews.py:L35-L38,L120-L130`
  - `scraper/scraper/crawler.py:L880-L883`
  - `scraper/scraper/adapters/github_api.py:L247-L275`
  - `scraper/scraper/adapters/github_plan.py:L214-L218`
- **Суть бага:**
  1. `FIO_RE` (`mai_official.py:L14`) и `FIO_LIKE_RE` (`teacher_reviews.py:L35`) требуют разделитель `\s+` между фамилией и именем. Если в одном DOM-узле HTML ФИО записано слитно (`ИвченкоМатвей`), такие записи не распознаются (в `mai_schedule_structure.py:L257` это работает только при разнесении по разным тегам).
  2. `crawler.py:L880-L883` вызывает `run_yandex_source(settings, source, trigger=trigger)` без передачи `deadline`, из-за чего долгий обход Я.Диска не уступает тик планировщика.
  3. `GithubApi.get_json_conditional` (`github_api.py:L247-L275`) не делает ретраев на `429`/`502`/`503`/`504` и не ждёт `Retry-After` при secondary rate limit `403`. При этом `github_plan.py:L214-L218` при `304 Not Modified` полностью исключает репозиторий из плана, даже если в предыдущем запуске его файлы были не до конца выгружены из-за `budget` или `max_files_per_repo`.
- **Доказательство (PoC / Цифры по БД):**
  Трассировка `crawler.py:L880-L883` (в отличие от `L875`), `github_api.py:L263-L270`, `github_plan.py:L214-L218`.
- **Влияние на студента / систему:** Потеря части преподавателей при дефектах верстки и недовыгрузка больших репозиториев при условном кэшировании.

### [ADP-009] [P2] Ложное отсеивание галерей в `images/` (`image_filters.py`), блокировка повтора после `ReadTimeout` (`backfill_originals.py`) и обрыв чата в `collector.py`
- **Категория:** `DataLoss` / `ScraperBug`
- **Локация:**
  - `scraper/scraper/extract/image_filters.py:L20-L30,L87-L130`
  - `scraper/scraper/tg/backfill_originals.py:L364-L370`
  - `scraper/scraper/tg/collector.py:L149-L170`
  - `scraper/scraper/adapters/github_images.py:L231-L254`
- **Суть бага:**
  1. `filter_github_images` (`image_filters.py:L117-L119`) вызывает `is_noise_image_path` до подсчёта галерей по папкам (`by_dir >= 2`). Если 10 фото конспекта лежат в `physics/images/1.jpg..10.jpg` или `coursework/img/1.png..5.png`, где родительские папки не содержат слов из `EDU_IMAGE_MARKERS_RE` (`coursework` отсутствует в списке), наличие `images`/`img` в `ASSET_DIRS` отбрасывает всю папку целиком как UI-ассеты.
  2. В `tg/backfill_originals.py:L364` `"backend_http_error:ReadTimeout"` включён в список терминальных статусов чекпоинта, навсегда блокируя повторный добор оригинала после временного таймаута бэкенда.
  3. В `tg/collector.py:L164-L169` исключение на любой группе сообщений выполняет `break`, полностью прерывая чтение всех новых сообщений канала в этом запуске.
  4. В `github_images.py:L231-L254` вызов `ingest_file` идёт без `quarantine_raw=True` (в отличие от `crawler.py:L576` и `harvester_publish_file.py:L247`).
- **Доказательство (PoC / Цифры по БД):**
  Трассировка `image_filters.py:L117-L119`, `backfill_originals.py:L364`, `collector.py:L168`, `github_images.py:L231`.
- **Влияние на студента / систему:** Потеря фото-конспектов в папках `images/`/`img/` без ключевого слова в корне, незакрытые оригиналы при временных таймаутах и остановка сбора канала при единичной ошибке.

### [ADP-010] [P3] Ограничение поиска GitHub (`max_search_repos = 15`), игнор папок Google Drive в `detect.py` и дефекты URL/метрик (`mai_sveden.py`, `merge.py`)
- **Категория:** `DataLoss` / `ScraperBug` / `JunkContent`
- **Локация:**
  - `scraper/scraper/adapters/github_plan.py:L97-L105` (`max_search_repos = 15`)
  - `scraper/scraper/adapters/github_scoring.py:L460-L473` (`meaningful_length`)
  - `scraper/scraper/adapters/mai_sveden.py:L140-L157` (`_department_page_url`)
  - `scraper/scraper/tg/cloud/detect.py:L18,L45` (`URL_RE`, `CloudLink.is_supported`)
  - `scraper/scraper/tg/merge.py:L113-L116`
- **Суть бага:**
  1. При `35` поисковых запросах в `DEFAULT_SEARCH_QUERIES` (`_THEMATIC_QUERIES` + `М1О..М10О`) в `github_plan.py:L97` стоит дефолт `max_search_repos = 15`, поэтому первые 1–2 запроса выбирают лимит, а запросы по шифрам групп институтов `М1О..М10О` вообще не выполняются.
  2. `meaningful_length` (`github_scoring.py:L460-L473`) не очищает LaTeX-команды и JSON-разметку `.ipynb`, завышая длину пустых титульников и ноутбуков с пустыми выводами.
  3. В `mai_sveden.py:L156` `_department_page_url` использует `staff_url.rsplit("/", 2)[0]`, что при отсутствии завершающего `/` ломает URL страницы кафедры.
  4. В `tg/cloud/detect.py:L18` `URL_RE` обрывает URL на круглых скобках `()`, а папки Google Drive (`kind="folder"`) отсекаются в `is_supported` (`L45`) без предложения в `discovered_sources`. В `tg/merge.py:L113-L116` продублирована строка `__all__`.
- **Доказательство (PoC / Цифры по БД):**
  Трассировка `github_plan.py:L97` vs `github_consts.py:L55-L83`; `mai_sveden.py:L156`; `tg/merge.py:L113-L116`.
- **Влияние на студента / систему:** Перекос поиска GitHub в первые 1–2 общих запроса и пропуск папок Google Drive.
