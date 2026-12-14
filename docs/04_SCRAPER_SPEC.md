# docs/04_SCRAPER_SPEC.md — спецификация подсистемы сбора знаний

## 1. Как добавить новый сайт за 10 секунд

### Вариант A. Через API (Swagger `/docs`)
```http
POST /scraper/sources
{
  "name": "Кафедра 806 — материалы",
  "base_url": "https://mai.ru/",
  "source_type": "edu_archive",
  "adapter_name": "universal",
  "crawl_interval_hours": 168,
  "max_pages": 20,
  "allowed_domains": ["mai.ru"],
  "config_json": {
    "seed_urls": ["https://mai.ru/education/"],
    "max_depth": 2,
    "save_articles": true,
    "max_files_per_page": 10
  },
  "is_active": true
}
```
`source_type`: `official_mai | department | teacher_reviews | edu_archive | wiki_guide`;
`adapter_name`: `universal | mai_official | teacher_reviews`.

Запуск: `POST /scraper/sources/{id}/run` (планировщик подхватит в течение тика) или сразу:
`docker compose exec scraper python -m scraper run --source {id} --max-pages 3 --force`.

### Вариант B. Декларативно (`scraper/seed/sources.yaml`)
```yaml
sources:
  - name: "Мой сайт"
    base_url: "https://site.ru/"
    source_type: teacher_reviews
    adapter_name: teacher_reviews
    crawl_interval_hours: 72
    max_pages: 20
    allowed_domains: ["site.ru"]
    is_active: true
    config_json: { }
```
```bash
docker compose exec scraper python -m scraper seed --file seed/sources.yaml
```
Сид идемпотентен: ключ — `name` (обновляет конфиг, не плодит дубли).

## 2. Выбор адаптера

| `adapter_name` | Когда использовать | Что извлекает |
|---|---|---|
| `universal` | любой сайт без JS-рендеринга | Markdown, ссылки, файлы, статьи |
| `mai_official` | `mai.ru`, страницы институтов/кафедр | кафедры, ФИО, степень, профиль, дисциплины |
| `teacher_reviews` | сайты/каталоги отзывов | имя, кафедра, предмет, текст, оценка, дата |

> JS-рендеринг (Playwright) **не используется**: тяжёлый headless-браузер несовместим с
> лимитом RAM. Если сайт отдаёт контент только через JS — данные не собираются (осознанно).

## 3. Формат `config_json`

### universal
| Ключ | Тип | По умолчанию | Смысл |
|---|---|---|---|
| `seed_urls` | list[str] | `[base_url]` | стартовые URL |
| `max_depth` | int | 2 | глубина обхода |
| `save_articles` | bool | true | сохранять текстовые страницы в `knowledge_articles` |
| `min_article_chars` | int | 700 | минимальная длина статьи |
| `max_files_per_page` | int | 20 | лимит файлов со страницы |
| `follow_link_regex` | regex | — | обходить только URL, подходящие под шаблон (**по каноническому URL целиком**; стартовые URL проходят всегда). Нужен на больших сайтах: без него `max_pages` сгорает на навигации |
| `robots_ignore_paths` | list[str] | `[]` | осознанные исключения из `robots.txt` по префиксу пути (по умолчанию пусто) |
| `keep_trailing_slash` | bool | false | сохранять `/` на конце при канонизации |

### mai_official (дополнительно)
| Ключ | Смысл |
|---|---|
| `teacher_link_pattern` | подстрока ссылки на профиль (например `/employees/`) |
| `department_code_regex` | regex кода кафедры, например `\((\d{3})\)` |
| `teacher_card_selector` | CSS карточек преподавателей (по умолчанию `tr`, `.employee`, `.person`, `li`) |

### teacher_reviews
| Ключ | Смысл |
|---|---|
| `list_urls` | список URL, `{n}` — номер страницы |
| `page_limit` | сколько страниц подставить вместо `{n}` |
| `selectors.review_container` | контейнер отзыва |
| `selectors.teacher_name`, `rating`, `date`, `text`, `subject`, `department` | CSS-селекторы полей |
| `name_mode` | `table` — если страница это таблица преподавателей |

Если селектор не найден — источник получает `last_status=partial`, мусор в БД не пишется.

## 4. Модерация и карантин

1. **жёсткие фильтры**: расширение (`.pdf .docx .doc .pptx .ppt .zip .txt .md`),
   размер ≤ `SCRAPER_MAX_FILE_MB` (25), `Content-Type` не HTML;
   **плюс `robots.txt` для самого файла** (`_file_allowed`): `files.mai.ru` отдаёт
   `Disallow: /`, поэтому его файлы не скачиваются; исключение — явный
   `config_json.robots_ignore_paths` (по умолчанию пусто);
2. **дедуп**: `sha256` + `md5` против `material_files.file_hash` и `scraped_items_queue.file_sha256`;
3. **ИИ-классификатор** → `is_educational`, `confidence`, `material_type`,
   `canonical_subject`, `course`, `institute_number`;
4. `moderation_status`:
   * `approved` — `is_educational && confidence >= порога && material_type != 'другое'`
     → сразу ингест (лимит `SCRAPER_MAX_INGEST_PER_RUN=5` за прогон);
   * порог по умолчанию `SCRAPER_AUTO_APPROVE_CONFIDENCE=0.75`; для файлов с
     доверенных доменов (`SCRAPER_TRUSTED_DOMAINS=mai.ru,institutes.mai.ru`) —
     `SCRAPER_AUTO_APPROVE_CONFIDENCE_OFFICIAL=0.6` (требования `is_educational`
     и `type != 'другое'` не отменяются);
   * `pending` — на ручное решение;
   * `rejected` — ИИ считает, что это не учебный материал;
5. Ручные решения: `POST /scraper/moderation/{id}/approve|reject`; одобренные ингестятся
   на следующем тике (файл скачивается повторно потоком).

Типы материалов → `materials.type`: конспект→lecture, лаба→lab, контрольная/типовик→test,
билеты→exam, **дз→homework**, **курсовая→coursework**, отчёт→report, методичка/другое→other.
Типы классификатора (`дз`, `курсовая`) распознаются и по алиасам: «домашнее задание»,
«домашка», «курсовая работа», «курсовой проект», «курсовик».

При ингесте scraper передаёт и явные ID дерева знаний, если определил их однозначно:
`institute_id` (по `institute_number` из классификатора) и `subject_id` (по каноническому
названию предмета из `subjects`). `teacher_id` резолвит backend по текстовому полю `teacher`
(по фамилии/ФИО/прозвищу); при однофамильцах привязки нет.


## 5. Досье преподавателей

1. Отзывы собираются адаптером `teacher_reviews`, `mai_official` добавляет ФИО/степень/кафедру.
2. Entity Resolution: `Чечиков` + `Чечиков А.Б.` + `Чечиков Александр Борисович` → одна запись
   (`surname='чечиков'`, `normalized_name='чечиков аб'`); порог слияния 0.86
   (инициалы + кафедра + похожесть строк).
3. Когда `reviews_hash` меняется и отзывов ≥ `SCRAPER_MIN_REVIEWS` (3), планировщик запускает
   ИИ-профилировщик: `teaching_style`, `strictness_score`, `requirements_summary`, `exam_tips`,
   `ai_assistant_instructions` (2–4 пункта для системного промпта) и `nicknames` (прозвища).
4. **Прозвища (`teachers.aliases`).** Профилировщик извлекает до 5 прозвищ, только если они явно
   встречаются в отзывах (ничего не выдумывает). Нормализация: lower, `ё→е`, без пунктуации,
   длина 3..30, отсев стоп-слов («препод», «преподаватель», «дед», «мужик», «дядька»,
   «женщина», «бабка» и т.п.). Сохранение — union с уже существующими алиасами
   (`jsonb_agg(DISTINCT)`) + явный `updated_at = now()`; ручные правки через
   `PATCH /teachers/{id}` не затираются. В `/search/ai` прозвище ловится во всех падежах
   («чеча», «чечи», «чече», «чечу», «чечей») благодаря O(1)-индексу.
5. Ручной запуск: `docker compose exec scraper python -m scraper profile --teacher {id}`.
6. В `/search/ai` досье подмешивается в системный промпт, если в вопросе есть фамилия/прозвище
   либо передан `?teacher_id=` (см. `docs/01_ARCHITECTURE.md` §2.3, §2.5). Кэш ответов
   версионируется по `teachers.updated_at`.


## 6. Переменные окружения

| Переменная | По умолчанию | Смысл |
|---|---|---|
| `SCRAPER_INGEST_TOKEN` | `dev-ingest-token` | токен `/internal/ingest/material` (общий с backend). **Backend fail-closed**: пустой/дефолтный токен → `503`, неверный → `403` (Фаза 10, C-1) |
| `SCRAPER_INGEST_URL` | `http://backend:8000/internal/ingest/material` | адрес ингеста |
| `SCRAPER_LLM_MODE` | — (пусто) | явный override провайдера: `stub` — детерминированные ответы для тестов, `deepseek`/`gigachat` — принудительно |
| `LLM_PROVIDER` | `gigachat` | общий провайдер LLM; используется, если `SCRAPER_LLM_MODE` пуст. **В TG-пайплайне и авто-нейминге материалов вызывается только бесплатный GigaChat**, DeepSeek оставлен для пользовательского чата на сайте (Фаза 10) |
| `DEEPSEEK_API_KEY` | — | ключ DeepSeek (только в локальном `.env`, в репозиторий не попадает) |
| `DEEPSEEK_BASE_URL` | `https://api.deepseek.com` | базовый URL OpenAI-совместимого API |
| `DEEPSEEK_MODEL` | `deepseek-chat` | модель DeepSeek |
| `SCRAPER_LLM_MODEL` | по провайдеру | явный override модели (`GigaChat-2` / `deepseek-chat`) |
| `SCRAPER_LLM_TIMEOUT` / `SCRAPER_LLM_RPS` | 60 / 0.5 | таймаут и троттлинг LLM |
| `SCRAPER_DELAY_MIN` / `SCRAPER_DELAY_MAX` | 1.5 / 3.0 | пауза между запросами к домену |
| `SCRAPER_MAX_FILE_MB` | 25 | лимит размера файла |
| `SCRAPER_MAX_INGEST_PER_RUN` | 5 | лимит ингестов за прогон (защита worker) |
| `SCRAPER_AUTO_APPROVE_CONFIDENCE` | 0.75 | порог автопубликации |
| `SCRAPER_TRUSTED_DOMAINS` | `mai.ru,institutes.mai.ru` | официальные домены: пониженный порог авто-одобрения |
| `SCRAPER_AUTO_APPROVE_CONFIDENCE_OFFICIAL` | 0.6 | порог автопубликации для доверенных доменов |
| `SCRAPER_TICK_SECONDS` | 60 | период планировщика |
| `SCRAPER_MIN_REVIEWS` | 3 | минимум отзывов для досье (`reprofile --min-reviews` переопределяет) |
| `SCRAPER_PROFILE_BATCH` | 2 | сколько досье обновлять за тик |
| `SCRAPER_ALLOW_LOCAL_DOMAINS` | false | разрешить localhost (только selftest) |
| `ADMIN_API_TOKEN` (backend) | пусто | включает проверку `X-Admin-Token` |
| `WORKER_LLM_PROVIDER` (backend/worker) | `gigachat` | провайдер фонового извлечения метаданных в `worker`. DeepSeek в фоне **не используется никогда** (только пользовательский чат): материалы `scraper`/`anonymous-source` LLM вообще не требуют |
| `TG_COLLECTOR_ENABLED` | false | включает Telegram-сборщик (без него сервис ждёт настройки) |
| `TG_API_ID` / `TG_API_HASH` | 0 / — | ключи приложения Telegram (my.telegram.org) |
| `TG_SESSION_STRING` | — | StringSession; получить: `python -m scraper tg login`. Фаза 10 (H-2): достаточно **либо** строки, **либо** файла `/app/.state/tg_user.session` |
| `TG_ADMIN_CHAT_ID` | 0 | чат, куда бот шлёт карточки модерации (0 — выключено) |
| `TG_PROXY` | фолбэк на `ALL_PROXY` | `socks5://host:port` для Telethon |
| `TG_MAX_FILE_MB` | 100 | жёсткий лимит файла из Telegram (согласован с backend `MAX_UPLOAD_MB=100`; потолок кода 100 МБ, скачивание потоково на диск) |
| `TG_CHATS_FILE` | пусто → `.state/tg_chats.txt` | локальный gitignored-список числовых id приватных учебных чатов/форумов |
| `TG_LOCK_WAIT_SECONDS` | 60 | ожидание file-lock `telegram.lock` (0 — сразу ошибка «сессия занята») |
| `TG_AUTO_SYNC_ENABLED` / `TG_SYNC_MINUTES` | true / 30 | автоинкрементальный `sync-tg-mai` из планировщика (legacy-ключ `TG_SYNC_INTERVAL_MINUTES` поддерживается) |
| `GITHUB_SYNC_HOURS` / `WEB_HARVEST_HOURS` / `REVIEWS_SYNC_DAYS` | 24 / 24 / 7 | гибкие интервалы GitHub (с SHA-пречеком), сайтов и отзывов (Фаза 18) |
| `AUTOHEAL_FAST_MINUTES` / `AUTOHEAL_DEEP_CRON` | 45 / `0 4 * * 0` | быстрый автохил и глубокая ревизия (cron, МСК) |
| `STARTUP_SYNC_IF_STALE_HOURS` | 6 | стартовый `full-sync` в фоне, если полного прогона не было дольше N ч |
| `GITHUB_MAX_FILE_MB` / `SCRAPER_MAX_FILE_MB` | 100 / 100 | единый лимит файла для GitHub и веб-скрапера |
| `OCR_MAX_SCAN_PAGES` (backend/worker) | 25 | скан без текстового слоя длиннее N стр. — OCR только первых N |
| `TG_SYNC_MAX_MESSAGES` | 1500 | сообщений на канал за проход (forward-обход от чекпоинта) |
| `TG_SYNC_MAX_FILES` / `TG_SYNC_MAX_PER_CHANNEL` | 0 / 0 | бюджеты файлов авто-TG-сбора (0 — без лимита) |
| `SCRAPER_FULL_SYNC_ENABLED` / `_HOUR_FROM` / `_HOUR_TO` / `_INTERVAL_HOURS` | true / 2 / 5 / 24 | ночное окно полного цикла (`full-sync`) по локальному времени контейнера (UTC) |
| `SCRAPER_FULL_SYNC_LOG` / `SCRAPER_SCHEDULER_STATE` | `/app/.state/full_sync.log` / `/app/.state/scheduler_state.json` | лог и состояние автоматики |
| `TG_DELAY_MIN` / `TG_DELAY_MAX` | 2 / 5 | пауза между запросами к Telegram (сек) |
| `TG_HISTORY_LIMIT` | 100 | глубина первого прохода по чату |
| `TG_ALBUM_WAIT` / `TG_MAX_ALBUM_PAGES` | 2.5 / 12 | буфер альбома и максимум страниц PDF |
| `TG_AUTO_APPROVE_CONFIDENCE` / `TG_REJECT_BELOW` | 0.80 / 0.45 | пороги модерации |
| `TG_STAGING_DIR` / `TG_STAGING_MAX_MB` | `/staging` / 2048 | общий staging-том и его LRU-лимит |
| `TG_CLOUD_ENABLED` / `GITHUB_TOKEN` | true / — | скачивание облачных ссылок; токен снимает лимит GitHub API |
| `TG_INGEST_BATCH` | 3 | сколько одобренных элементов до-ингестить за тик |
| `TG_ALLOWED_EXT` | `.pdf,.doc,.docx,.txt,.md,.py,.cpp,.c,.h,.ipynb,.zip,.rar,.7z` | allowlist документов |
| `TG_MAX_PHOTO_PAGES` / `TG_PHOTO_SERIES_MINUTES` / `TG_PHOTO_MIN_SIDE` | 40 / 12 / 360 | фото-конспект: максимум страниц, окно серии, минимальная сторона |
| `SCRAPER_IMAGE_MIN_SIDE` / `SCRAPER_IMAGE_MIN_BYTES` | 350 / 12288 | антишум изображений GitHub/сайтов |
| `SCRAPER_IMAGE_HASHES` / `SCRAPER_IMAGE_PHASH_DISTANCE` | `/app/.state/image_hashes.json` / 6 | общий индекс dHash и порог Хэмминга |
| `SCRAPER_GH_MAX_IMAGE_GROUPS` / `SCRAPER_GH_MAX_IMAGES_PER_GROUP` | 4 / 30 | сколько фото-групп с репозитория и страниц в группе |
| `SCRAPER_WEB_MAX_IMAGES_PER_PAGE` | 25 | максимум изображений одной веб-страницы в одном PDF |
| `WORKER_OCR_MAX_PAGES` / `WORKER_OCR_LANG` / `WORKER_OCR_DPI` | 40 / `rus+eng` / 200 | постраничный OCR фото и сканов в worker |
| `TG_MODERATION_POLL_SECONDS` | 30 | период опроса очереди ботом |

## 7. Троублшутинг

| Симптом | Что смотреть |
|---|---|
| источник не обходится | `SELECT * FROM web_sources WHERE is_active`; `last_status`, `last_error` |
| `status=partial` | `crawl_runs.error_summary` (например `ingest failures: N`) |
| нет новых элементов | `crawled_pages.content_hash` не менялся → инкрементальный обход работает |
| отзывы не пишутся | селекторы в `config_json` не совпадают с разметкой сайта |
| досье не появляется | `teachers.reviews_count`, `SCRAPER_MIN_REVIEWS`, доступность GigaChat |
| ошибки `ON CONFLICT` | `docker compose exec scraper python -m pytest tests/test_schema_parity.py` |
| RAM scraper растёт | `docker stats`; лимит `mem_limit: 512m`, файлы читаются потоково |


## 8. Реальные источники МАИ (Фаза 2.5) — расширенный `config_json`

### 8.1 `teacher_reviews` — двухуровневый обход «список → карточка»

| Ключ | Смысл |
|---|---|
| `list_urls` | стартовые страницы-каталоги (`{n}` — номер страницы, `page_limit` — сколько подставить) |
| `detail_link_regex` | regex по **пути** канонического URL: какие дочерние ссылки обходить. Стартовые URL из `list_urls` проходят всегда. `canonicalize_url` снимает завершающий `/`, поэтому шаблон пишется без него: `^/prepods/\\d+/[a-z0-9_-]+$`, `^/teacher/\\d+$` |
| `review_mode` | `containers` (по умолчанию) или `meta_blocks` — для legacy-вёрстки без классов |
| `selectors.review_container` / `text` / `date` / `rating` / `subject` / `department` | CSS-поля отзыва (режим `containers`) |
| `page_teacher_selector` | CSS ФИО на странице-карточке (берётся первый узел, похожий на ФИО) |
| `page_teacher_name_order` | `as_is` или `surname_last` — если сайт печатает «Имя Отчество Фамилия» |
| `page_department_selector` + `department_code_regex` | кафедра со страницы карточки; перебираются **все** узлы селектора (на legacy-страницах первый `<small>` — навигация) |
| `meta_labels` | метки, открывающие блок отзыва (по умолчанию `Автор`, `Источник`, `Опубликовано`) |
| `meta_date_regex` | как вытащить дату из блока (`(19|20)\\d{2}` для «Опубликовано: 2020 г.») |
| `min_text_chars` | минимальная длина текста отзыва (по умолчанию 15) |

Порядок работы: страница-список запоминает «ссылка на карточку → anchor-текст» (там ФИО в привычном
порядке «Фамилия Имя Отчество»), поэтому на карточке имя берётся из этого кэша; прозвища в скобках
снимаются (`Акбаров Сергей Саидмузафарович («Михайлович»)` → `Акбаров Сергей Саидмузафарович`).
В режиме `meta_blocks` текст отзыва = sibling-узлы после блока метаданных до следующего блока
(комментарии `subscribeBegin/End` игнорируются).

### 8.2 `mai_official` / `universal` — страницы кафедр

| Ключ | Смысл |
|---|---|
| `teachers_container` | где искать таблицы/карточки (`article` для institutes.mai.ru — иначе в выборку попадут пункты меню) |
| `department_code` | фиксированный код кафедры (приоритет выше всех эвристик) |
| `department_code_regex` | regex кода по URL/заголовку; берётся **первая непустая группа** (`staff-(\\d{3})|(\\d{3})-staff`) |
| `teacher_link_pattern` | подстрока ссылки на профиль (`ppc.php`, `/employees/`) |
| `scan_headings` | искать ФИО в заголовках `h2–h5` (карточная вёрстка `/control/307-staff/`), по умолчанию `true` |
| `keep_trailing_slash` | сохранять завершающий `/` при канонизации: `institutes.mai.ru` отдаёт **разный контент** для `/p` и `/p/` |
* `305_books`: страница-библиография без файлов → `save_articles: true`, `max_files_per_page: 0`;
* `info/handbook`: словарь/гайды mai-sten → статьи с `min_article_chars: 1200`.

### 8.3 Кодировки

`fetching.decode_html()` определяет кодировку в порядке BOM → charset в `Content-Type` → `<meta charset>`
→ UTF-8 → **windows-1251**. `mai-sten.online` отдаёт `windows-1251`; страницы без явного charset
больше не превращаются в «кракозябры».

### 8.4 Инкрементальность

Если `crawled_pages.content_hash` не изменился, страница не переразбирается, **но ссылки с неё всё равно
ставятся в очередь** (`crawler._enqueue_links`): иначе после первого прогона новые карточки в неизменённом
списке преподавателей никогда бы не находились.

### 8.5 Боевой набор источников

| id | Источник | Адаптер | `max_pages` |
|---|---|---|---|
| 1 | МАИ — официальный сайт | `mai_official` | 12 |
| 2 | МАИ — студенческие материалы (edu_archive) | `universal` | 10 |
| 32 | МАИ СтЭн — отзывы о преподавателях (`/prepods/03`, `/08`, `/09`) | `teacher_reviews` | 12 |
| 33 | МАИ СтЭн — информбюро (словарь и гайды) | `universal` | 10 |
| 34 | МАИ — кафедры института №3 (staff-301/304/305/313/315, 307-staff) | `mai_official` | 10 |
| 35 | МАИ — кафедра 305: учебные материалы | `universal` | 6 |
| 36 | Studzona — отзывы о преподавателях МАИ | `teacher_reviews` | 10 |

`professorrating.org` **не подключён**: `/ru/university/137` отдаёт 403 для честного UA (200 — только
при подмене UA на Googlebot). Условия и селекторы зафиксированы в `seed/sources.yaml` в комментарии.

## 9. Telegram-источники (Фаза 3)

Отдельный лёгкий сервис **`tg_collector`** (образ `./scraper`, `mem_limit: 384m`,
`profiles: ["tg"]`) — Telethon, **строго read-only**. Веб-планировщик Telegram-источники
не трогает: `repository.due_sources()` содержит `source_type <> 'telegram'`, а
`crawler.run_source()` отказывается их обходить (двойная защита + тест
`tests/test_tg_scheduler_isolation.py`).

### 9.1 Источник

Источник — строка `web_sources` с `source_type='telegram'`, `adapter_name='telethon'`,
`base_url='https://t.me/<name>'`, `chat_ref` (`@username` | ссылка | numeric id),
`history_limit` (по умолчанию 100), `last_message_id` (курсор), `default_institute_id` /
`default_subject_id` (подсказки дерева), `tg_chat_id` (резолвнутый id, частичный unique
`uq_sources_tg_chat`). Шаблон: `scraper/seed/telegram_sources.yaml` (`is_active: false`).

```bash
docker compose exec scraper python -m scraper seed --file seed/telegram_sources.yaml
```

### 9.2 Команды

| Команда | Что делает |
|---|---|
| `python -m scraper tg login` | интерактивная авторизация → печатает `TG_SESSION_STRING` в stdout (в `.env` ничего не пишет) |
| `python -m scraper tg probe [--source ID]` | проверка настроек и резолв чатов **без** скачивания файлов; без ключей — отчёт и «режим ожидания» |
| `python -m scraper tg sync [--source ID] [--limit N]` | разовый проход по истории (`min_id = last_message_id`), курсор двигается после каждой группы |
| `python -m scraper tg listen` | фоновый listener (сервис `tg_collector`) |
| `docker compose --profile tg up -d tg_collector` | запуск сервиса (по умолчанию не стартует — профиль `tg`) |

Без `TG_COLLECTOR_ENABLED=true` (или без ключей) `tg listen` **не падает**: пишет список
проблем и ждёт настройки (wait-mode, ~51 МБ RAM).

### 9.3 Политика антибана

1. Только чтение: `get_entity`, `get_messages`, `download_media`. Никаких сообщений,
   реакций и вступлений по инвайтам (`t.me/+…` → `TelegramReadOnlyError`); страж —
   `tests/test_tg_readonly_guard.py`.
2. Между любыми запросами — пауза `TG_DELAY_MIN..TG_DELAY_MAX` (2–5 с).
3. `FloodWaitError` → строго `await asyncio.sleep(e.seconds + 5)`; прочие временные
   ошибки — экспоненциальный backoff; максимум 3 попытки.
4. Видео, кружки, стикеры, голосовые, опросы, гео — пропуск до скачивания.
5. Документы — только из `TG_ALLOWED_EXT`, размер ≤ `TG_MAX_FILE_MB` (проверяется
   `document.size` ДО скачивания).
6. `TelegramClient(..., flood_sleep_threshold=0)` — FloodWait никогда не «съедается»
   библиотекой молча.

### 9.4 Обработка контента

| Вход | Что делаем |
|---|---|
| документ | скачиваем в `/staging` один раз → sha256/md5 → дедуп |
| фото / альбом (`grouped_id`) | буфер `TG_ALBUM_WAIT` → склейка в многостраничный PDF (Pillow + img2pdf, `nodate=True` + стабилизация `/ID` → одинаковый sha256 для одинаковых фото) |
| фото-серия в `sync-tg-mai` | альбомы + подряд идущие фото одного автора в окне `TG_PHOTO_SERIES_MINUTES` (12 мин) → **один PDF**; > `TG_MAX_PHOTO_PAGES` страниц делятся на «часть K» |
| PDF-скан без текста | **не отбрасывается** (`empty_or_scan` больше не приговор): файл сохраняется, OCR делает worker, заголовок получает `[Скан, N стр.]` |
| изображения GitHub/сайтов | группируются по папке/странице; антишум `logo/icon/badge/banner/assets`, минимум 350 px; dHash-дедуп; PDF + `[Фото, N стр.]`; веб — только при учебном маркере в URL/именах картинок (новости/приёмная/логотипы отсекаются) |
| текст с ссылками | Яндекс.Диск (`cloud-api.yandex.net/v1/disk/public/resources/download`, папка → первые N файлов), Google Диск (`drive.usercontent.google.com/download` + confirm-флоу), GitHub (`api` → default_branch, `codeload` zip, `blob→raw`, gist) |
| всё остальное | `telegram_messages.status='skipped'` с причиной |

Дедупликация двойная: `telegram_messages (chat_id, message_id)` — сообщение
обрабатывается один раз; `sha256` файла — против `material_files.file_hash` и
`scraped_items_queue.file_sha256` (частичный unique `uq_queue_sha`). Один конспект,
пересланный в три чата МАИ, даёт **одну** строку очереди.

### 9.5 Пороги и модерация

| Условие | Статус | Что происходит |
|---|---|---|
| `is_educational=false` **или** `confidence < TG_REJECT_BELOW` (0.45) | `rejected` | в библиотеку не идёт, карточка в админ-чат **не** отправляется |
| `confidence >= TG_AUTO_APPROVE_CONFIDENCE` (0.80) **и** предмет распознан | `approved` | сразу ingest в библиотеку |
| иначе | `pending` | карточка в `TG_ADMIN_CHAT_ID` с файлом и inline-кнопками |

Решения модератора: `POST /scraper/moderation/{id}/resolve`
(`decision=approve|reject`, плюс `subject_id`/`teacher_id`/`institute_id`/`discipline`/
`teacher`/`title`/`material_type`) — уточнения пишутся в
`ai_classification.manual_override` и применяются при ингесте, файл повторно не
скачивается. `POST /scraper/moderation/{id}/notified` — отметка «карточка отправлена»
(анти-спам при бэкфилле 100 сообщений).

Финальный ingest одобренного делает `scraper` на каждом тике
(`pipeline/staged.py::ingest_approved_staged`), беря файл из общего тома `/staging`;
после успеха staging-файл удаляется. Если файл истёк (LRU) —
`moderation_status='failed'` без бесконечных ретраев.

### 9.6 Троублшутинг Telegram

| Симптом | Что смотреть |
|---|---|
| `tg probe` показывает `ready: false` | список `problems` (ключи/сессия/админ-чат), `.env.example` |
| `FloodWait` в логах | это норма: ждём `seconds + 5`; участите паузы (`TG_DELAY_MIN/MAX`) |
| сессия не авторизуется | `python -m scraper tg login`, проверить `TG_PROXY` |
| нет карточек в боте | `TG_ADMIN_CHAT_ID`, `docker compose logs bot`, `GET /scraper/moderation?status=pending&source_type=telegram` |
| файла нет в карточке | `payload_json->>'staging_path'`, том `tg_staging`, `TG_STAGING_MAX_MB` |
| материал не появился в библиотеке после «Одобрить» | `docker compose logs scraper` (`ingest_approved_staged`), `moderation_status`/`moderation_note` |
| RAM | `docker stats`: `tg_collector` ~51 МБ в wait-mode, лимит 384 МБ |

## 10. Фаза 5: дисциплины в досье, все 12 институтов и ночной прогон

### 10.1 Дисциплины преподавателя (`subjects`)

| Ключ/поле | Смысл |
|---|---|
| `PROFILER_SCHEMA.subjects` | `["дисциплина"]` — до 6 названий, только из биографии/отзывов |
| `build_profiler_user(..., subjects=[…])` | печатает «СПИСОК ДОПУСТИМЫХ ПРЕДМЕТОВ» из справочника `subjects` (24 названия) |
| `normalize_subjects()` | trim, 2..80 симв., dedupe без учёта регистра, стоп-слова («разное», «другое», «предмет»), ≤6 |
| `canonicalize_subjects(names, canonical)` | `difflib.get_close_matches(cutoff=0.8)` → каноническое название; **если дисциплины нет в справочнике — сохраняется как есть** («Конструкция РДТТ», «Основы САПР») |
| `repository.save_profile()` | мёржит `subjects_json` через `jsonb_agg(DISTINCT)` (ручные правки не затираются) |
| `GET /tree/teachers/{id}/card` | `subjects` = `subjects_json` + предметы кафедры + `materials.discipline` (dedupe, ≤8) |

Каскад «Предмет → Преподаватель» использует `subjects_json @>` (точное совпадение названия),
поэтому каноникализация обязательна; иначе `GET /teachers?subject_id=` (ILIKE) нашёл бы
преподавателя, а дерево — нет.

### 10.2 Пересчёт досье

```bash
# только те досье, где subjects_json пуст (после смены промпта)
docker compose exec scraper python -m scraper reprofile --only-missing-subjects --min-reviews 1 --limit 25
# все досье с отзывами, игнорируя свежесть reviews_hash
docker compose exec scraper python -m scraper reprofile --force --min-reviews 1 --limit 25
# один преподаватель
docker compose exec scraper python -m scraper profile --teacher 219
```

`teachers_needing_profile(min_reviews, limit, force=False, only_missing_subjects=False)` —
без `--force` досье с неизменным `reviews_hash` НЕ пересчитываются (экономия токенов).

### 10.3 Ночной автономный прогон

```bash
docker compose exec -d scraper sh -c "python -u -m scraper overnight > /tmp/overnight.log 2>&1"
docker compose exec scraper tail -f /tmp/overnight.log
```

| Фаза | Что делает |
|---|---|
| 1 | все активные источники с `adapter_name: mai_official` (институты №1–12) |
| 2 | все `teacher_reviews` (mai-sten 400 страниц, алфавитный список 400, studzona 200) |
| 3 | материалы/статьи (`universal`), бюджет ингеста 15 файлов за прогон источника |
| 4 | досье: сначала `--only-missing-subjects`, затем все с `min_reviews=1`, батчами по 25 |

Защита от гонки: `/tmp/overnight.lock` (PID). Пока файл жив, `scheduler.tick()` пишет
`overnight job active, skipping tick` — один поток к GigaChat и никакого двойного обхода.

### 10.4 Реестр источников после Фазы 5

| id | Источник | `max_pages` |
|---|---|---|
| 110 | И1 `avia` — staff-101/102/104/105/106 | 12 |
| 111 | И2 `engines` — staff-201…208 | 16 |
| 112 | И4 `radioelectronics` — staff-402…410 | 14 |
| 113 | И6 `space` — staff-601…614 | 16 |
| 114 | И7 `robotics` — staff-701…704, 705b, 707b | 14 |
| 115 | И9 `engineering` — staff-902…914 | 14 |
| 116 | И10 `foreign` — staff-i11…i15 | 14 |
| 117 | И8 `computing` — staff-8 (институтский список) | 4 |
| 118 | И11 `materials` — staff-11 (институтский список) | 4 |
| 119 | И12 `production` — staff2/4/6/7/8/9 | 12 |
| 34 | И3 `control` — staff-301…317 | 30 |
| 32 / 54 | mai-sten отзывы / алфавитный список | 400 / 400 |
| 36 | Studzona отзывы | 200 |
| 60 | `mai.ru/publications` (PDF `upload/iblock`) | 60 |

Особенности: `institutes.mai.ru` отдаёт **HTTP 500 без User-Agent** (краулер всегда шлёт
`SCRAPER_USER_AGENT`); `keep_trailing_slash: true` обязателен; `verify_ssl: false` —
цепочка Минцифры; `ppc.php` — это ссылка на **расписание**, а не профиль сотрудника.

## 11. Фаза 6: материалы МАИ и строгая анонимизация студентов

### 11.1 Политика конфиденциальности (главное)

| Источник | Что делаем с авторами |
|---|---|
| Официальные (`mai.ru`, `files.mai.ru`, `institutes.mai.ru`, `mai904.ru`, `strela.mai.ru`) | авторы-преподаватели и официальные ссылки **сохраняются** |
| Студенческие (`github_mai`, любые открытые архивы) | **строгая анонимизация**: ФИО/инициалы, контакты, ники, ссылки на личные профили и репозитории, номера групп и студенческих билетов не попадают ни в публичные поля, ни в скачиваемый файл, ни в `document_chunks` |

Ключи `config_json` источника:

| Ключ | По умолчанию | Смысл |
|---|---|---|
| `anonymize_student_content` | `false` | включает строгий режим (обязателен для `github_mai`) |
| `respect_robots` | `true` | `false` — только для доверенных публичных учебных разделов МАИ; краулер поднимает задержку до ≥ 2.0 с |
| `skip_admin_documents` | `true` | пропуск приказов/положений/бланков/анкет/расписаний звонков на `mai.ru`/`files.mai.ru` |
| `default_institute` | — | номер института 1–12 для привязки материалов источника к дереву |

### 11.2 Модули

| Файл | Роль |
|---|---|
| `scraper/scraper/privacy.py` | `sanitize_text` / `sanitize_title` / `sanitize_filename` / `extract_institute_number` / `has_useful_text` / `pdf_text` / `sanitize_pdf_bytes` / `docx_text` / `sanitize_docx_bytes` / `neutral_description` |
| `backend/app/services/privacy.py` | тот же санитайзер для `worker` + `ANONYMOUS_TAG`, `public_tags`, `contains_pii` |
| `backend/app/worker.py` | при теге `anonymous-source` текст чистится **до** нарезки и записи чанков; `teacher` из LLM-метаданных не берётся |
| `backend/app/routers/ingest.py` | поле `is_anonymous_source` → тег + описание без URL |
| `backend/app/ai_service.py` | правило 6 промпта: ПДн студентов не раскрывать никогда |

Что именно вырезается (`[скрыто]`): строки `Выполнил(а)/Студент(ка)/Автор работы/Исполнитель`,
`Группа:`, `Студенческий билет`, email, телефоны, `@ник`, `t.me`, `vk.com`, `github.com/<user>`,
`gitlab.com`, `habr.com/users`, шифры групп (`М8О-211Б-23`), ник владельца репозитория и название репы.
**Не** вырезаются строки `Проверил(а)/Преподаватель/Научный руководитель/Рецензент`.

### 11.3 Правила санитайзера после аудита 11.12.2026 (обязательны)

| Правило | Зачем |
|---|---|
| Метка авторства распознаётся **без** обязательного `:` после неё: `Выполнила студентка группы М8О-307Б Довженко` | двоеточие в PDF/DOCX часто отсутствует |
| В начале строки допускаются маркеры комментариев и нумерация (`2 * `, `//`, `#`, `/*`, `12.`) | в конспектах подпись идёт после номера строки |
| Шифр группы матчится **без года**: `М8О-307Б`, `М8О-307`, `Т3О-205` (префиксы `М/Т`, 1–12) | год есть не всегда, а в RAG попадал именно укороченный код |
| ФИО и инициалы вырезаются вне строк преподавателя (`_PERSON_FULL_RE`, `_PERSON_INITIALS_RE`, фамилия после `гр.`/`группы`/`[скрыто]`) | `Клименко В. М.` оставался после маскировки группы |
| ФИО на следующей строке после метки сохраняется как преподавательское (`Проверил:` + ФИО) | подпись часто разорвана переносом |
| Одиночная фамилия убирается из `title`/`filename` (`ЛР4 6 Довженко` → `Лабораторная работа 4`), слово перед строчным словом не трогается | фамилия светилась в заголовке карточки и в URL скачивания |
| `residual_pii(text)` возвращает **категории** остаточных ПДн; `worker` при непустом результате делает строгий проход и, если ПДн остались, **не пишет чанки** (`WARNING privacy_residual`, `PRIVACY_RESIDUAL_NOTE`) | «обезличено 8916 → 8916» было ложным успехом |
| Автор публикуется только при точном совпадении в `teachers` (**фамилия + имя + отчество**, инициалы — по первой букве) и атрибутируемости записи (кафедра / отзывы / досье) | «Иванов Дмитрий Анатольевич» ≠ «Иванов Дмитрий Алексеевич»; мусор `Оценка:` отсекается |
| `Content-Disposition` анонимного материала — `material_<id>.<ext>`; ключ объекта в MinIO переименовывается скриптом очистки | фамилия не должна попадать ни в заголовок, ни в URL |

### 11.3 Адаптер `github_mai`

```yaml
- name: "GitHub — студенческие учебные архивы МАИ (анонимизация)"
  base_url: "https://github.com/"
  source_type: edu_archive
  adapter_name: github_mai
  allowed_domains: ["github.com", "raw.githubusercontent.com", "api.github.com"]
  config_json:
    anonymize_student_content: true
    classify_with_llm: false        # Фаза 8: классификация детерминированная (по БД), GigaChat — только в worker
    seed_repos: [18 подтверждённых репозиториев — см. `DEFAULT_SEED_REPOS`]
    search_repositories: true      # 44 запроса: тематика + М1О…М10О + M1O…M9O (`DEFAULT_SEARCH_QUERIES`)
    max_search_repos: 60           # отсев ложных срабатываний через mai_evidence()/looks_like_mai()
    min_repo_size_kb: 30           # отсев пустышек и форков
    min_file_kb: 0.5               # 500 Б
    max_file_mb: 15                # защита RAM scraper
    max_files_per_repo: 12         # одно гигантское репо не съест квоту
```

**Фаза 8 — контролируемый запуск:** `python -m scraper sync-github-mai --dry-run --max-repos 60`
(только поиск/скоринг/отбор файлов и отчёт, без записи в БД/MinIO), боевой прогон —
`--max-repos 50 --max-files 200 --max-per-repo 12`, чекпоинт
`/tmp/github_mai_sync_checkpoint.json` (`--resume`/`--fresh`), фильтр `--institutes 1,2,4,6,7,9,10`.
Отчёт `HarvestStats.report()` печатает воронку (`repos_found → repos_accepted → files_selected`),
распределение по институтам/типам и причины отказов каждого репозитория.

**Дедупликация:** `source_url` и Git blob SHA проверяются **до скачивания**, затем sha256/md5
очищенного `.md` и sha256 очереди — одинаковые PDF/методички из разных студенческих реп
не дублируются. Шифр МАИ в имени/README обязан содержать номер группы (`М8О-211Б`, `M3O-101`);
`M1OS`, `m2o` (Mafia 2 Online), «май» и «Mai»-персонажи — ложные совпадения.


**Кэш деревьев** (`SCRAPER_GH_CACHE=/tmp/github_mai_cache.json`, TTL 72 ч): без токена GitHub
даёт 60 запросов/час, поэтому дерево каждого проверенного репозитория сохраняется
(`branch`, отобранные `files`, `checked_at`) и повторный прогон не тратит квоту.
**Фильтр `looks_like_mai()`** отбрасывает `MainLoop.js`, `Start-MailGen.ps1`, `maimai-*`:
GitHub ищет по подстроке и без фильтра половина выдачи — мусор.
`institute_from_department()` привязывает материал к институту по коду кафедры с титульника
(«Кафедра 402» → И4), когда шифра группы в файле нет.


Порядок работы: `/repos/{o}/{r}` → `/git/trees/{branch}?recursive=1` → отбор `.pdf/.docx/.md/.txt`
(1.5 КБ–20 МБ, без `node_modules`/`.github`/тестов/логов/LICENSE/README) → скачивание с
`raw.githubusercontent.com` (лимит API не тратится) → `privacy` (институт из шифра группы,
очистка заголовка/имени файла/текста) → классификация GigaChat → очередь → ингест
с `is_anonymous_source=True`.

* PDF/DOCX не отдаются как бинарники: в образе `scraper` нет PyMuPDF, поэтому из них собирается
  очищенный `.md` (метаданные DOCX/PDF при этом не важны — бинарник не сохраняется).
* Скан без текстового слоя или пустышка (< 300 символов) → `skipped_empty_or_scan_pdf`.
* Без `GITHUB_TOKEN` — 60 запросов/час: при исчерпании запрос пропускается (не ждём час);
  токен задаётся в `.env` (`GITHUB_TOKEN=`).

### 11.4 Защита `worker` от OOM и CLI `harvest-materials`

```bash
docker compose exec -d scraper sh -c "python -u -m scraper harvest-materials > /tmp/harvest_materials.log 2>&1"
docker compose exec scraper tail -f /tmp/harvest_materials.log
# точечно и без GitHub:
docker compose exec scraper python -m scraper harvest-materials --skip-github --ingest-budget 5
```

* порядок: кафедры МАИ (`files.mai.ru` + `institutes.mai.ru`) → `mai904.ru`/`strela.mai.ru` → `github_mai`;
* бюджет **80** файлов на источник (`--ingest-budget`, Фаза 6.1: было 25 — при очереди ≤ 3 файла
  это безопасно и даёт заметный прирост за один проход);
* перед каждым файлом и между источниками — `wait_for_worker_slot()`: пока
  `materials.status='processing'` ≥ `SCRAPER_MAX_PROCESSING_MATERIALS` (деф. 3), пауза 7 с
  (максимум 15 минут на файл);
* общий lock `/tmp/overnight.lock` с ночным прогоном (планировщик тики пропускает).

### 11.5 Привязка к дереву и преподавателям

* `institute_id` = номер от ИИ → кафедра предмета → `config_json.default_institute` источника;
* `subject_id` — только точное каноническое название из `subjects` (иначе пусто, материал
  остаётся в институте);
* `teacher` для студенческих файлов берётся **только** из строки `Проверил/Преподаватель`, и
  backend линкует `teacher_id` лишь при совпадении со справочником `teachers`
  (студент в справочник не попадает никогда);
* для официальных пособий автопривязка по авторам работает как раньше
  (`resolve_material_links` → `split_authors` + инициалы).

### 11.6 Троублшутинг Фазы 6

| Симптом | Что смотреть |
|---|---|
| материал из GitHub не появился | `skipped_empty_or_scan_pdf` / `skipped_duplicate` / `skipped_tiny_file` в логе прогона |
| `GitHub API: лимит исчерпан` | задать `GITHUB_TOKEN` (60 → 5000 запросов/час); повторный прогон берёт деревья из `/tmp/github_mai_cache.json` |
| в выдаче поиска мусор (`MainLoop.js`, `MailGen`) | это отсекает `looks_like_mai()`; проверить `tests/test_github_mai.py::test_looks_like_mai_filters_foreign_repos` |
| материалы висят в `processing` | `docker compose logs worker --tail 50`; `SELECT count(*) FROM materials WHERE status='processing'` |
| в чанках остались ФИО | `docker compose logs worker | grep обезличен`; тег `anonymous-source` должен быть в `materials.tags` |
| `skipped_duplicate` на всех файлах | дедуп по sha256 контента — так и должно быть при повторном прогоне |


## 12. Фаза 9: расписание МАИ — полный обход 18 недель (`--group-first`)

Адаптер `scraper/scraper/adapters/mai_schedule_structure.py`, CLI
`python -m scraper sync-schedule-structure`. Схема БД не менялась: пишутся только
`study_groups` и агрегаты `group_subject_teachers` (предмет ↔ преподаватель ↔ типы занятий).

### 12.1 Три режима

| Режим | Команда | Когда |
|---|---|---|
| Структура с нуля | `sync-schedule-structure [--skip-synced]` | первичная заливка: `groups.php` → группы → 2 недели на группу |
| Докачка недель | `sync-schedule-structure --weeks 6,7 --checkpoint /tmp/w.json` | добавить конкретные недели по всем группам (прогресс `code:week`) |
| Полный обход (`--group-first`) | `sync-schedule-structure --group-first --weeks 1-5,8-18 --delay-min 1.2 --delay-max 1.8` | многочасовой фоновый прогон: все недели по каждой группе, чекпоинт по группам |

`--weeks` понимает диапазоны (`1-5,8-18`, в т.ч. en dash), `--exclude-weeks 6,7`
вычитает недели, `--groups М8О-202БВ-25,М3О-211БВ-25` ограничивает набор групп.
Некорректная запись (`0`, `19`, `5-1`, мусор) → сообщение и код возврата 2.

### 12.2 Почему одной/двух произвольных недель мало

Проверено 13.12.2026 на `М3О-211БВ-25` (1 прогрев + недели 1…18):

* «Алгоритмы и обработка данных» — **только недели 9–16** (модуль второго модуля);
* «Дифференциальные уравнения» — недели 2–14;
* «Теория графов» и «Программирование» — чередуются (1/2/3/4/5/7/9/11/13/15/17
  против 1/2/3/4/5/6/7/8/10/12/14/16);
* неделя 17 — 7 предметов, неделя 18 — 2 (хвост семестра).

Поэтому быстрый режим теперь **всегда** берёт недели 6 и 12 и объединяет пары, а
гарантированно полный результат даёт только `--group-first --weeks 1-5,8-18`.

### 12.3 Вёрстка, на которую опирается парсер

| Особенность | Как обрабатывается |
|---|---|
| название из двух узлов (`Алгоритмы и обработка ` + `<span>данных`) | `get_text(" ", …)` вместо конкатенации |
| тип занятия в `span.badge` (`title="Лекция"` + текст `ЛК`) | бейдж удаляется из дерева, тип нормализуется в `ЛК/ПЗ/ЛР`, иначе `Иное` |
| **подгруппы в одном слоте** (ЛР «Алгоритмы…» — Дмитриева + Лебедев) | пара создаётся **на каждого** `ppc.php`-линка блока (раньше — только первый) |
| «битый» `<h5>` внутри `<p>`, табы/переносы | `lxml` + `squash()` |
| заглушка ИОТ | `is_junk_subject()` отбрасывает |

### 12.4 Чекпоинт, лог и устойчивость к 403

* `403` от nginx МАИ: паузы **60/120/180/300 с × 3 раунда**, повтор **того же** URL.
  В обычном режиме — 60/120 с и остановка (`ScheduleBlocked`), данные не портятся.
* Чекпоинт `scraper/.state/schedule_18w_checkpoint.json` (в контейнере `/app/.state/...`)
  пишется **после каждой группы** атомарно (`tmp` + `replace`): `restart` контейнера или
  сон ноутбука не теряют прогресс. Папка в `.gitignore`.
* Лог `scraper/.state/schedule_18w.log`, строка на каждые 5 групп:
  `[25/947] М3О-211БВ-25 | new_links=+142 new_subjects=+18 new_teachers=+4 | 403_waits=0 | elapsed=12m | eta=7.4h`.
  `new_links` — новые пары «предмет + преподаватель» (уже существующие не считаются).
* Память: сырой HTML не сохраняется, `gc.collect()` каждые 5 групп; контейнер держится
  около 127 MiB из лимита 512 MiB.
* Запуск/возобновление (PowerShell):
  ```powershell
  docker compose exec -d scraper sh -c "python -m scraper sync-schedule-structure --group-first --weeks 1-5,8-18 --delay-min 1.2 --delay-max 1.8 --checkpoint /app/.state/schedule_18w_checkpoint.json > /app/.state/schedule_18w_run.log 2>&1"
  docker compose exec scraper tail -f /app/.state/schedule_18w.log
  ```
  Повторный запуск той же командой продолжает с чекпоинта (`--fresh` — начать заново).
* Связи только добавляются (`ON CONFLICT … DO UPDATE` объединяет `lesson_types`):
  недели 6/7 и ранее собранные пары не удаляются никогда.

## 13. Telegram-движок МАИ: сессии, Discovery и промышленный сбор (Фаза 9A)

Дополнение к §9: тот же read-only Telethon (`tg/telethon.py`), но задачи другие —
**найти** учебные каналы МАИ и **выкачать** материалы из каналов, утверждённых вручную.
Сервис `tg_collector` (§9) остаётся для «живого» слушания одного чата; новый движок
работает по требованию (`python -m scraper …`), без фоновых процессов.

### 13.1 Авторизация (`tg-login`)

```bash
docker compose exec -it scraper python -m scraper tg-login
# файл: /app/.state/tg_user.session  (каталог в .gitignore, в Git не попадёт)
```

* `TG_API_ID` + `TG_API_HASH` — из `.env` (значения не печатаются, проверяется только факт).
* `TG_SESSION_STRING` (если задан) **важнее** файла: `_make_session()` берёт строку,
  иначе `SQLiteSession` из `TG_SESSION_FILE` (дефолт `/app/.state/tg_user.session`).
* Без сессии команды не падают и не ждут SMS: печатают список проблем
  (`settings.tg_auth_problems()`) и точную команду `tg-login`.
* Страховка от коммита сессии: `.gitignore` — `*.session`, `*.session-journal`,
  `*.session-*`, `*.session.sqlite`.

### 13.2 Конфиг каналов (`scraper/seed/tg_channels.yaml`)

| Ключ | Смысл |
|---|---|
| `seeds` | стартовые публичные каналы для рекомендаций/упоминаний (`@name` или `t.me/name`) |
| `approved` | **только боевой сбор**; канал попадает сюда руками после таблицы `tg-discover` |
| `blocked` | новостные/мемные/рекламные каналы — игнорируются полностью |
| `queries` | запросы глобального поиска (по умолчанию 12: `МАИ`, `М8О`, `М3О`, `М1О`, `М4О`, `М6О`, `И8 МАИ`, `билеты МАИ`, `конспекты МАИ`, `методички МАИ`, `учёба МАИ`, `сессия МАИ`) |
| `blocked_keywords` | слова-маркеры шума в названии/описании (`новости`, `мем`, `флуд`, `реклам`, …) |

Приватные инвайты (`t.me/+hash`) отбрасываются: сборщик **не вступает** в каналы.

### 13.3 `python -m scraper tg-discover`

| Механика | Что делает |
|---|---|
| `contacts.Search` | глобальный поиск по `queries` (пауза 1–2 с между запросами) |
| `channels.GetChannelRecommendations` | «похожие каналы» от seed-каналов и от найденных релевантных |
| «Снежный ком» | `@username` и `t.me/...` из описания и последних постов (глубина `--depth 0–2`) |

Оценка **без скачивания файлов**: последние 40 сообщений (`--max-messages` не влияет),
подписчики, число учебных файлов, доля учебного текста (`looks_like_edu_text`), сила
подтверждения МАИ (`mai_evidence` из Фазы 8 — «май»/`mail`/`Mai`-персонаж отсекаются).

| Флаг | Смысл |
|---|---|
| `--dry-run` | те же read-only запросы, но **без записи** `tg_candidates.json` |
| `--limit-queries N` | первые N запросов поиска (короткая проверка подключения) |
| `--depth 0–2` | глубина «снежного кома» |
| `--max-channels N` | ограничитель на количество проверяемых каналов |
| `--channels @a,@b` | переопределить стартовые каналы (по умолчанию `seeds + approved`) |
| `--config` / `--candidates` / `--fresh` | пути конфига/кандидатов и старт «с нуля» |

Результат: `scraper/.state/tg_candidates.json` (атомарная запись) и таблица

```
название | @handle | подписчики | файлов в 40 постах | оценка МАИ | вердикт
```

Вердикты: `approve` (много учебных файлов/текста + strong МАИ + ≥30 подписчиков),
`review` (нужен взгляд человека), `reject` (нет подтверждения МАИ / нет учебного контента),
`noise` (блок-лист/слова-маркеры). **Автоматического утверждения нет** — только человек.

`FloodWaitError`: `e.seconds ≤ 120` → `sleep(e.seconds + 3)` и повтор;
больше — `DiscoveryStopped`: кандидаты сохранены, разведка завершается штатно.

### 13.4 `python -m scraper sync-tg-mai`

| Флаг | Смысл |
|---|---|
| `--channels @a,@b` | явный список вместо `approved + tg_chats.txt`; принимаются и числовые id приватных чатов (`--channels=-1001234567890`) |
| `--chats-file PATH` | файл с числовыми id приватных чатов (по умолчанию `.state/tg_chats.txt` / `TG_CHATS_FILE`) |
| `--dry-run` | только фильтры и счётчики: **ни одного скачивания**, ни одной записи в БД |
| `--max-messages N` | сообщений на канал за проход (по умолчанию `TG_SYNC_MAX_MESSAGES=1500`) |
| `--max-files N` | бюджет залитых файлов за прогон |
| `--max-per-channel K` | файлов с одного канала |
| `--resume` / `--fresh` | продолжить с `last_msg_id` чекпоинта (по умолчанию) / начать с `min_id=0` |
| `--checkpoint` / `--config` | пути чекпоинта и конфига каналов |

Без `--channels` читаются **оба** источника: публичные каналы из `approved` файла
`seed/tg_channels.yaml` и числовые id из локального `scraper/.state/tg_chats.txt`
(по одному на строку, комментарии `#` допустимы; файл в `.gitignore`).

**Форумы (мегагруппы с топиками).** Для `entity.forum` харвестер получает список веток
(`GetForumTopicsRequest`) и проставляет сообщениям `topic_id`/`topic_title` (у General-ветки
без `reply_to` — id 1). Название топика попадает в контекст привязки предмета («Ветка:
3 электротехника…», матчинг `SubjectIndex` с `min_len=4`) и в `payload_json` очереди
(`tg_topic_id`, `tg_topic_title`); альбомы склеиваются как раньше — по `grouped_id`/серии.

**Forward-обход и чекпоинт.** История читается от старых к новым (`reverse=True`,
`min_id=last_msg_id`), поэтому лимит сообщений не «перепрыгивает» непросмотренный хвост:
следующий прогон продолжает с места остановки. При обрыве по бюджету/лимиту канала чекпоинт
остаётся на последнем фактически обработанном сообщении. Чекпоинт всегда мёржится целиком
(другие каналы не теряются при `--fresh`). `tg_photos_checkpoint.json` — легаси прошлых
ручных скриптов, кодом не используется.

Антишум:

* документы `.pdf .docx .doc .pptx .md .tex .txt .djvu .ipynb`, **500 Б … `TG_MAX_FILE_MB`**
  (дефолт 50 МБ; фактический размер проверяется ещё раз после скачивания);
* текстовые гайды/конспекты ≥ **1 200 символов** с ≥ 2 разными учебными маркерами
  (билеты, формулы, вопросы к экзамену, разбор задач);
* голосовые, стикеры, мемы, фото без учебного контекста, реклама и короткие объявления —
  отказ **до** скачивания (антибан + RAM 512 MiB);
* контекст привязки = название топика форума + подпись к файлу + ±2 соседних сообщения
  того же автора/`grouped_id`.

Привязка к БД (Фаза 8, общий модуль `scraper/classify_index.py`): `institute_id`, `course`,
`subject_id`, `teacher_id`, `material_type`. Дедупликация: `(channel_id, message_id)`,
`document_id`, `sha256` контента и БД (`find_existing_file`, `find_queue_by_sha`).
Чекпоинт `scraper/.state/tg_sync_checkpoint.json` — `last_msg_id` по каждому каналу,
просмотренные `document_id` и `sha256`; запись атомарная (`tmp` + `os.replace`).

Публичные поля: заголовок/описание через `material_naming.clean_material_fields` и
`privacy.sanitize_title`; `source_url=""`, `is_anonymous_source=True`; ники, `t.me/...`,
«Переслано от …» и ФИО вычищаются `strip_identities` + `privacy.sanitize_text(strict=True)`.
Очередь модерации получает `source_id` реального `web_sources`-источника канала
(`ensure_tg_source`, `is_active=false`), поэтому карточки модерации не «висят» без источника.

### 13.5 Порядок работы

```bash
docker compose exec -it scraper python -m scraper tg-login
docker compose exec scraper python -m scraper tg-list-chats          # только группы/каналы аккаунта
docker compose exec scraper python -m scraper tg-discover --limit-queries 3 --dry-run
docker compose exec scraper python -m scraper tg-discover           # таблица кандидатов
# вручную: добавить @handle в `approved` (scraper/seed/tg_channels.yaml)
# приватные чаты: числовые id в scraper/.state/tg_chats.txt (gitignored)
docker compose exec scraper python -m scraper sync-tg-mai --dry-run --max-messages 100
docker compose exec scraper python -m scraper sync-tg-mai --resume --max-files 50
docker compose exec scraper python -m scraper tg-probe-chat --chat -1001234567890 --limit 500
docker compose exec scraper python -m scraper full-sync
```

### 13.6 Автоматика (Фаза 17): scheduler, `full-sync`, lock, `tg-probe-chat`

* **Entrypoint `scraper`:** `python -u -m scraper scheduler`, `restart: unless-stopped`;
  `./scraper/.state` явно смонтирован в `/app/.state` (у `tg_collector` тоже).
* **Планировщик (`scheduler.py`):** тик раз в 60 с под `pipeline.lock`:
  * `auto_tg_sync()` — инкрементальный `sync-tg-mai` каждые `TG_SYNC_INTERVAL_MINUTES`
    (180), состояние `last_tg_sync_at` в `/app/.state/scheduler_state.json`;
  * ночной `full_sync` — окно `SCRAPER_FULL_SYNC_HOUR_FROM/TO` (2–5 UTC), раз в 24 ч:
    `sync-tg-mai → sync-github-mai → harvest-materials → overnight → autonomous_maintenance`;
  * если `pipeline.lock` занят другим процессом — тик пропускается (лог
    `pipeline lock busy … skipping tick`).
* **CLI `full-sync`:** тот же цикл вручную; маркеры `[i/5] <этап>: START` и
  `[i/5] <этап>: OK|SKIPPED|FAILED за N c | детали`, лог `/app/.state/full_sync.log`.
* **Lock’и (`locks.py`):** `FileLock` на `fcntl.flock` в `/app/.state`:
  `pipeline.lock` (reentrant: тик/full-sync/harvest/overnight) и `telegram.lock`
  (все обращения к Telethon: gateway, `tg-login`, `tg login`). Второй процесс не может
  одновременно дёргать ту же TG-сессию.
* **`tg-probe-chat --chat ID --limit N`:** read-only probe без скачивания и без БД —
  форум/число топиков, сообщения, фото/документы, распределение по веткам, диапазон id.

### 13.7 `python -m scraper tg-list-chats` (Фаза 9B)

Безопасный список **только групп/каналов** аккаунта: личные переписки (`User`) и контакты
не выводятся вообще (фильтр в `types.dialog_view`).

```bash
docker compose exec scraper python -m scraper tg-list-chats            # таблица
docker compose exec scraper python -m scraper tg-list-chats --limit 50 # первые 50 диалогов
docker compose exec scraper python -m scraper tg-list-chats --json     # для отчётов/скриптов
```

```
Название                     | Тип       |              ID | @username
МАИ                          | channel   |  -1001059457982 | @MAIuniversity
Учебный чат группы           | megagroup |  -1001234567890 | —
```

* `channel` — `entity.broadcast`; `megagroup` — супергруппа; `group` — обычный `Chat`.
* ID те же, что понимает Telethon: `-100…` для каналов/супергрупп, `-id` для `Chat`.
* Read-only `get_dialogs`; `FloodWait` обрабатывает общий `call` (`e.seconds + 5`).
* Числовые id можно сразу передавать в сбор **приватных** учебных чатов:
  `python -m scraper sync-tg-mai --dry-run --channels=-1001234567890` (знак `=` обязателен,
  иначе argparse примет `-100…` за флаг). Публичные каналы удобнее задавать `@handle`.
* **Реальные id приватных чатов в Git не коммитятся**: они остаются в локальном
  `scraper/.state/tg_chats.txt` (`.gitignore`); `sync-tg-mai` без `--channels` читает
  этот файл автоматически вместе с `approved`.
* Для приватных чатов `source_url` в БД остаётся пустым (ссылка `t.me/c/...` не сохраняется),
  чтобы в публичные поля не попадали ссылки на личные чаты.
* **Резолв numeric id** (`tg/telethon.py::resolve_chat`): Telethon умеет `get_entity(-100…)`
  только когда знает `access_hash`; у свежей сессии кэш бывает пуст и приходит
  `Cannot find any entity corresponding to "-100…"`. Тогда шлюз один раз делает read-only
  `get_dialogs` и ищет entity по нормализованному id (`find_dialog_by_id`, кэш диалогов на
  весь прогон). Вступлений в чаты по-прежнему нет.
* `web_sources.name` приватного чата = `TG: <название>` (без числового id); `chat_ref` и
  `tg_chat_id` остаются техническими ключами чекпоинта и дедупликации.

### 13.8 Первая волна: что реально нашлось (2026-12-13)

Полный `tg-discover` (12 запросов, глубина 1) проверил **69 каналов**: `noise=5`,
`reject=57`, `review=7`, `approve=0`. Проба последних 40 постов показала, что учебный
архив среди них только один — `@mai_konspekty_pmi` («МАИ | Конспекты (ПМИ 25-26)»).
Остальные `review` — абитуриентские/новостные каналы (`@kosmos_mai`, `@institute7mai`,
`@exchange_programs_mai`, `@info307`, `@kaf311`, `@vi_maiuniversity`, `@mai_profkom`),
их файлы (учебные планы, анкеты ПГАС, инструкции личного кабинета) — **не учебные материалы**.

```bash
# разведка (пишет .state/tg_candidates.json и печатает таблицу кандидатов)
docker compose exec scraper python -m scraper tg-discover
# сбор: публичный архив из approved + приватные чаты по id из локального .state
docker compose exec scraper python -m scraper sync-tg-mai --dry-run \
  --channels="@mai_konspekty_pmi,$(docker compose exec -T scraper python /app/.state/tg_edu_chats.py ids)" \
  --max-messages 200 --max-per-channel 25
docker compose exec scraper python -m scraper sync-tg-mai \
  --channels="@mai_konspekty_pmi,$(docker compose exec -T scraper python /app/.state/tg_edu_chats.py ids)" \
  --max-messages 200 --max-files 120 --max-per-channel 25 --fresh
```

Итог первой волны: 5 источников, 812 сообщений, 13 документов прошло антишум,
**10 залито** (1 дубль по `sha256`, 2 скана без текстового слоя), `errors=0`.

Правила, подтверждённые на живых данных:

* лимит **15 МБ** отсекает большие конспекты (38–76 МБ) — поднимать его без расчёта
  чанков/RAM нельзя: один такой PDF даёт тысячи чанков;
* подписи-служебки (`ЛК // // 21.10.26 //`, `Тема 1.pdf`) больше не становятся `title`:
  `_title_hint` требует ≥2 смысловых слов, иначе включается авто-нейминг;
* привязка к дереву знаний из чата почти не работает (нет института/кафедры в контексте):
  `subject_id` дозаполняется `backfill_material_titles` или модерацией.




