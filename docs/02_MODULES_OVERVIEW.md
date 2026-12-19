# docs/02_MODULES_OVERVIEW.md — модули проекта

## backend (`backend/app`)
| Модуль | Ответственность |
|---|---|
| `main.py` | сборка FastAPI, подключение роутеров |
| `config.py` | настройки (env), `scraper_ingest_token`, `admin_api_token`, `ai_teacher_context` |
| `db.py` / `models.py` | async SQLAlchemy, ядро моделей (materials, forum, chunks) |
| `models_knowledge.py` | ORM новых таблиц (справочники, досье, парсер, статьи) |
| `ai_service.py` | локальные ML-модели (эмбеддинги, реранкер) + DeepSeek (живые ответы/фон) |
| `worker.py` | Celery: `process_document` (PDF/DOCX/TXT-MD/**фото** → чанки + эмбеддинги, постраничный OCR сканов), статусы `processing/ready/failed` + `error_message`, `acks_late`/`reject_on_worker_lost` |
| `storage.py` | MinIO |
| `auth.py` / `deps.py` | анонимный cookie-пользователь; `X-Ingest-Token`, `X-Admin-Token` |
| `services/materials_service.py` | единая точка создания материала (MinIO+БД+Celery) + `resolve_material_links` (привязка к дереву, TTL-кэш справочников) |
| `services/teacher_context.py` | O(1)-индекс фамилий и прозвищ (`teachers.aliases` + падежи), досье в промпт, статьи |
| `services/material_types.py` | справочник `materials.type` (включая `homework`/`coursework`) + русские ярлыки вкладок |
| `services/extractors.py` | **новый (без torch)**: определение формата (расширение/магические байты/MIME, включая JPEG/PNG/WEBP), извлечение текста PDF/DOCX/TXT-MD, санитайзер NUL/C0, `split_text` на чанки |
| `services/image_ocr.py` | **Фаза 13 (без torch)**: OCR фото и PDF-сканов постранично (`tesseract rus+eng`), разделители `--- Страница N ---`, пустой лист не роняет воркер |
| `services/downloads.py` | **новый (чистый)**: `Content-Disposition` по RFC 6266 (`filename*` + ASCII-фолбэк для кириллицы) |
| `services/chunk_filters.py` | явные фильтры контекста `/search/ai`: `SearchFilters`, лестница фолбэка, SQL с CTE `scope` (без torch) |
| `services/material_naming.py` | **новый (7D-1)**: 3-ступенчатый авто-нейминг материалов — generic-детектор, заголовок из текста, DeepSeek JSON `{title, description}` (фон, под стоп-краном), фолбэк из метаданных, повторный `privacy.py` |
| `llm_budget.py` | **новый (Фаза 19)**: дневной стоп-кран backend/worker-bulk (Redis/JSON, 400 выз./100 Vision/3¥, МСК) |
| `services/vision.py` | **новый (Фаза 19)**: экономный DeepSeek Vision — двойной триггер OCR/правила, сжатие до 1280 px JPEG q75, строгий JSON + summary в `tsvector`/`document_chunks`; **Фаза 25** — `is_prohibited`/`prohibited_category` (none/nsfw/violence/drugs/gambling_spam/extremism/politics) |
| `services/censorship.py` | **новый (Фаза 25, чистый stdlib)**: единый модуль цензуры — `hard_block` (18+, наркотики, экстремизм, угрозы, казино/спам), `profanity`, `spam_links`; анти-обход (гомоглифы/leet/растягивание/разделители), `check_text`/`censor_mask`/`check_parts`/`detect_jailbreak`; 0 ложных срабатываний на обычных словах. **W0-02a**: NFKC + вырезание невидимых символов, гомоглифы RU/EN/греч. (основной и альтернативный вариант), leet только в буквенных токенах, контекстные правила (`промокод`, `пишите в лс`, `спайс`, `докс`, `деанон`, `вебкам`, `анал.`) и учебно-правовая рамка; анализ ссылок (`userinfo`, open-redirect, гомоглифные хосты, `utm_*`/git-`ref` не спам), `is_safe_link_host` с белым списком поддоменов `mai.ru`, `classify_links` (`safe`/`blocked`/`suspicious`/`unknown`) |
| `services/search_guard.py` | **новый (Фаза 25, чистый stdlib)**: `guard_ai_query` (вежливый отказ `/search/ai` до БД/кэша/DeepSeek), `sanitize_ai_answer` (выходная проверка ответа LLM), `guard_bot_query` (бот до `GET /search`) |
| `seeds/censor_teacher_reviews.py` | **новый (Фаза 25)**: идемпотентная цензура `teacher_reviews` (`--dry-run`/`--apply`): hard_block → `rejected`, мат → `[***]`, цитаты «…» не скрывают отзыв |
| `seeds/cleanup_material_tree.py` | **новый (Фаза 25)**: детерминированная дочистка дерева approved-материалов (discipline ← subject, subject_id ← справочник, institute_id ← subject/teacher, пересчёт `search_tsv`; `--dry-run`/`--apply`) |
| `seeds/backfill_material_titles.py` | **новый (7D-1)**: `--dry-run`/`--apply` переименование «Учебный материал N» и описание/очистка служебных описаний |
| `routers/materials.py` | каталог `GET /materials` (фильтры + пагинация), карточка, скачивание (RFC 6266 + счётчик), загрузка с лимитом; `PATCH`/`reprocess` — только с `X-Admin-Token` |
| `routers/search.py` | поиск, `/search/ai` (RAG + досье + фильтры дерева) |
| `routers/directory.py` | `/directory/institutes|departments|subjects` |
| `routers/teachers.py` | `/teachers`, `/teachers/{id}`, `PATCH /teachers/{id}` (в т.ч. `aliases`); **Пакет F2** — `POST /teachers/{id}/reviews` (отзыв из бота/сайта: цензура → 422, `mask_contacts`, `review_rate_limiter`: 5/час на пользователя, 20/час на IP, 100/сутки) |
| `routers/tree.py` | **новый**: `/tree/institutes`, `/tree/institutes/{id}/subjects`, `/tree/subjects/{id}/teachers`, `/tree/teachers/{id}/card`, `/tree/teachers/{id}/materials` |
| `routers/scraper_admin.py` | `/scraper/sources`, `/scraper/runs`, `/scraper/moderation` (+`resolve`/`notified`), `/scraper/health`; **Фаза 18** — `/scraper/sources/add-tg|add-github|add-site`; **Пакет D** — `GET/POST /scraper/discovered`, `POST /scraper/discovered/{id}/approve|reject`, `GET /scraper/discovered/summary` (все под `require_admin`) |
| `services/tsvector.py` | **Фаза 18**: `trim_for_tsvector`/`search_tsv_source` — безопасная обрезка текста до 500 КБ UTF-8 для `to_tsvector` |
| `services/source_commands.py` | **Фаза 18**: парсинг `/add_tg`/`/add_github`/`/add_site`, запись конфигов scraper, постановка `sync_single_source` в Redis; **Пакет D** — `approve_discovered_source` (регистрация кандидата из `discovered_sources`, SSRF-проверка сайтов/облачных папок) |
| `services/discovery_view.py` | **Пакет D (чистый stdlib)**: карточка `/discover` (`card_text`), клавиатура approve/reject/skip (`keyboard_rows`), разбор `disc:<action>:<id>`, тексты результата и дайджеста |
| `services/moderation_view.py` | **Фаза 3**: карточка и клавиатуры модерации Telegram (чистые функции без aiogram/БД) |
| `routers/ingest.py` | `POST /internal/ingest/material` (только docker-сеть) |
| `routers/ugc.py` | **Фаза 15**: `POST /ugc/materials` (cookie) и `POST /internal/ugc/materials` (`X-Bot-Token`), оба через `services/ugc_pipeline.py` |
| `routers/moderation.py` | **Фаза 15**: очередь карантина UGC (`/moderation/queue`, `/count`) + `approve`/`reject` (отказ удаляет объект MinIO и связанные строки) |
| `routers/autocomplete.py` | **Фаза 15**: `GET /autocomplete` (институты/предметы/преподаватели/группы), `/me/upload-prefs` (+ внутренние для бота) |
| `services/ugc_pipeline.py` | **Фаза 15**: единый UGC-пайплайн (5 слоёв) для сайта и бота |
| `services/ugc_limits.py` | **Фаза 15**: скользящее окно 5/10 мин и 20/сутки (Redis ZSET + память) |
| `services/ugc_validation.py` | **Фаза 15**: magic bytes, лимиты, ZIP/image-бомбы, min сторона, `safe_filename` |
| `services/ugc_photos.py` | **Фаза 15**: фото → детерминированный PDF (Pillow), очистка EXIF, маркеры `[Фото, N стр.]` |
| `services/ugc_dedup.py` | **Фаза 15**: dHash + антимусор (спам-слова, пустые файлы) |
| `services/upload_prefs.py` | **Фаза 15**: «больше не спрашивать» (owner_key без ПДн, upsert) |
| `services/tg_upload_flow.py` | **Фаза 15**: чистые тексты/логика бота (статусы, ошибки, prefs, callback-и) |
| `seeds/mai_directory.py` | идемпотентный сид институтов/кафедр/предметов |
| `seeds/backfill_material_links.py` | **новый**: идемпотентный backfill `materials.{institute_id,subject_id,teacher_id}` по текстовым полям |
| `seeds/backfill_material_authors.py` | **новый**: разбор многоавторных подписей («Петербург А.И., Тычинский Ю.Д.») и привязка к существующим `teachers` (dry-run по умолчанию, `--apply`, `--create-missing`) |
| `seeds/reprocess_failed.py` | **новый**: последовательная доиндексация `failed`-материалов одной командой (HTTP + ожидание статуса по БД, без torch) |

| `routers/threads.py`, `votes.py`, `auth.py` | форум, голосования, пользователь |

## scraper (`scraper/scraper`)
| Модуль | Ответственность |
|---|---|
| `__main__.py` | CLI: `scheduler`, `run`, `seed`, `profile`, `reprofile`, `selftest`, `tg login|sync|listen|probe`, `sync-mai-staff`, `sync-sveden-employees`, `sync-sveden-programs`, `queue-pending` (Фаза 10), `autonomous_maintenance` (Фаза 14), `sync-tg-mai`, `full-sync`, `tg-probe-chat` (Фаза 17); **Пакет D** — `discover [--dry-run]` (GitHub Search + репо автора → `discovered_sources`), `crawl-preview --url ...` (dry-run краулера: sitemap/BFS, SSRF, URL-фильтр) |
| `settings.py` | env → frozen dataclass, нормализация `DATABASE_URL` в psycopg2 |
| `db.py` | sync engine, короткие сессии |
| `models.py` | Core-описание таблиц (контракт для upsert) |
| `repository.py` | все SQL-операции: источники, прогоны, страницы, очередь, досье, авто-раскладка дерева/ПДн/сироты (Фаза 14) |
| `scheduler.py` | тики под `pipeline.lock`: due-источники, профилирование, health-сервер, ночной `maybe_run_nightly` (Фаза 14), инкрементальный `auto_tg_sync` каждые 3 ч и ночной `full_sync` (Фаза 17); **Пакет D** — `adaptive_interval_hours` (тихие источники → 168 ч), `maybe_run_discovery` (раз в сутки), порционный TG-бэкфилл `TG_SYNC_CHUNK_MESSAGES=200`; **Пакет H** — `maybe_run_tg_discovery` / `maybe_run_web_discovery` (отдельные интервалы 24 ч, cooldown FloodWait, статусы в `/health`) |
| `discovery.py` | **Пакет D (stdlib + адаптеры)**: нормализация `identifier`, маркеры МАИ/учёбы, спам-фильтр (`censorship.check_text`), скоринг 0..100, `propose_candidate` (дедуп/blacklist/approved), «снежный ком» Telegram (`scan_text_for_channels`/`scan_tg_posts`), внешние площадки/папки облаков (`propose_external_links`, `propose_yandex_folder`), GitHub-поиск + обход репо автора (`run_github_discovery`, `author_public_repos`, `run_discovery_tick`); **Пакет H** — `classify_discovery_url` (`t.me`→`telegram`, `disk.yandex.ru/d`/`yadi.sk/d`→`cloud_folder`, `github.com/o/r`→`github`, прочее→`website`), `run_discovery_tick(include_tg=, include_web=)` |
| `tg_discovery.py` | **новый (Пакет H)**: глобальный поиск публичных TG-каналов (`contacts.SearchRequest`) под `telegram.lock`, ротация 4–6 запросов/сутки, пауза 3–5 с, `FloodWaitError` → `tg_discovery_cooldown_until` (+60 с), строгий фильтр мусора/ботов/мемов и маркеров МАИ+учёбы → `propose_candidate("telegram")` |
| `web_discovery.py` | **новый (Пакет H)**: активный веб-поиск без платных ключей — DuckDuckGo HTML/Lite (`uddg=`), GitLab public projects, веб-превью `t.me/s/<handle>` и публичных папок Я.Диска; чёрный список доменов (`author24`, `studwork`, `vk.com`, новости…), SSRF, `fetch_page` через TLS Минцифры; 403/429/капча → `rate_limited` |
| `retro_discover.py` | **новый (Пакет H)**: ретро-проход по `materials`/`scraped_items_queue`/первых `document_chunks` и README/`.md` из `seed_repos` (ETag-кэш, лимит запросов) → строгие фильтры → `propose_candidate`; CLI `retro-discover --dry-run|--apply` |
| `ssrf.py` | **Пакет D (stdlib)**: `is_forbidden_host`/`url_is_forbidden`/`assert_public_url` — запрет localhost, приватных/link-local/reserved IP, docker-хостов и суффиксов `.local/.internal` |
| `site_filter.py` | **Пакет D**: deny URL-разделов до загрузки (`/news/`, `/priem/`, `/admission/`, `/events/`, `/press/`, `/vacancies/`, `/login`, `/auth`, `/search`, `/tag/`) и boost учебных (`/study/`, `/method/`, `/labs/`, `/materials/`, `/files/`, `/kaf/`, `/edu/`, `/ucheb/`) |
| `full_sync.py` | **новый (Фаза 17)**: `run_full_sync()` — под `pipeline.lock` последовательно `sync-tg-mai → sync-github-mai → harvest-materials → overnight → autonomous_maintenance`, маркеры этапов и лог; **Фаза 18** — SHA-пречек GitHub (`changed_repos`, `fetch_repo_head_shas`), `sync_single_github` |
| `autoheal.py` | **новый (Фаза 18)**: `run_autoheal_fast` (только грязные/новые, `heal_retry_count < 3`) и `run_autoheal_deep` (дубли, хранилище, дерево, жалобы); **Фаза 21** — `run_vision_audit` (15/60 фото-сканов и `pending` через `POST /internal/materials/{mid}/reprocess` в пределах остатка `vision_calls`) |
| `sync_queue.py` | **новый (Фаза 18)**: RESP2-клиент stdlib `socket` для Redis-списка `scraper:sync_requests` |
| `backfill_dhash.py` | **новый (Фаза 18)**: идемпотентный backfill dHash старых фото в `material_phashes` |
| `tg/telethon.py` | **Фаза 17**: `fetch_history(reverse=, reply_to=)`, `fetch_topics()` для форумов, file-lock `telegram.lock` вокруг сессии (gateway + `tg-login`) |
| `maintenance.py` | **новый (Фаза 14)**: `autonomous_maintenance` — дерево навигации, ПДн, досье преподавателей, гигиена MinIO; `ProgressReporter` каждые 10 %, `--dry-run`, `--only` |
| `pii_sanitizer.py` | **новый (Фаза 14)**: маскировка телефонов/почты/`t.me`/`@ников`/студбилетов без повреждения ФИО преподавателей, маркеров `[Фото…]` и доменов `mai.ru` |
| `crawler.py` | обход источника: frontier, robots, rate-limit, дедуп, файлы, ингест |
| `material_naming.py` | **новый (7D-1)**: generic-детектор и `clean_material_fields()` — безликие имена не уходят в библиотеку |
| `adapters/mai_sveden.py` | **новый (7D-1)**: HTML-справочники МАИ — `sync_mai_staff` (кафедры по `ppc.php?guid=` + названия кафедр), `sync_sveden_employees` (`subjects_json`/`bio_raw`), `sync_sveden_programs` (`study_programs`) |
| `fetching.py` | httpx-клиент на прогон, retry/backoff, robots |
| `ratelimit.py` | пауза 1.5–3 с + джиттер на домен |
| `extract/urls.py` | `canonicalize_url`, `same_site`, детект файлов |
| `extract/html_to_markdown.py` | очистка HTML → Markdown, `content_hash` |
| `extract/links.py` | сбор/разделение ссылок |
| `extract/attachments.py` | потоковое скачивание (64 КБ, spool 1 МБ, лимит, sha256/md5); **Фаза 13** — разрешены `image/*` для учебных фото |
| `extract/image_utils.py` | **Фаза 13**: EXIF-поворот/нормализация, минимальное разрешение, естественная сортировка страниц |
| `extract/image_filters.py` | **Фаза 13**: антишум GitHub/Web (логотипы, иконки, бейджи, баннеры, `assets/`) + сбор `<img>` со страницы |
| `extract/image_dedup.py` | **Фаза 13**: dHash (Pillow) и общий JSON-индекс перцептивного дедупа между источниками |
| `extract/page_grouping.py` | **Фаза 13**: альбомы/серии фото TG, группы по папкам GitHub, по страницам Web, деление на «части» |
| `photo_marking.py` | **Фаза 13**: маркировка `[Фото, N стр.]`/`[Скан, N стр.]` и теги `photo-material`/`scan-material` |
| `extract/dates.py` | парсинг дат (ru + ISO) |
| `adapters/base.py` | `BaseSiteAdapter`, dataclasses `ParsedPage`/`TeacherCandidate`/`ReviewItem` |
| `adapters/universal.py` | универсальный адаптер + эвристики статей |
| `adapters/mai_official.py` | структура МАИ: кафедры, преподаватели, степени |
| `adapters/teacher_reviews.py` | config-driven CSS-адаптер отзывов |
| `adapters/github_mai.py` | **Фаза 6**: студенческие архивы МАИ на GitHub (REST + `raw.githubusercontent.com`), фильтры мусора, PDF/DOCX → очищенный `.md`, `run_github_source()` |
| `adapters/yandex_disk.py` | **Пакет H / W0-02b**: сбор публичной папки Я.Диска (`cloud-api.yandex.net`, без токена) — дедуп по `md5`/`sha256` ДО скачивания, цензура до/после скачивания (`censored` счётчик, `pending` на `spam_links`), анонимизация по умолчанию (`is_anonymous_source=True`, `source_url=""`); `crawler.run_source` роутит `adapter_name='yandex_disk'` сюда |
| `privacy.py` | **Фаза 6**: обезличивание студенческих материалов (ФИО/контакты/ники/ссылки/шифры групп, PDF/DOCX метаданные, номер института из шифра) |
| `harvest.py` | **Фаза 6**: CLI `harvest-materials` — кафедры МАИ → mai904/strela → GitHub, бюджет 25 файлов на источник, lock `/tmp/overnight.lock` |
| `ai/client.py` | **Фаза 19**: единый DeepSeek JSON-клиент (`deepseek-flash`, `reasoning_effort=none`, `max_tokens=400`, usage/¥, стоп-кран); GigaChat отключён |
| `ai/budget.py` | **новый (Фаза 19)**: суточный учёт вызовов/токенов/¥ (Redis RESP2 + JSON fallback), сводная строка автохила |
| `ai/prompts.py` | промпты и стаб-ответы; статическая часть (схема JSON, справочник предметов) — в начале `system` для Context Caching |
| `ai/schemas.py` | Pydantic-валидация ответов LLM; маппинг типов в `materials.type` (`дз→homework`, `курсовая→coursework`); нормализация `nicknames`/`aliases`; **Фаза 5**: `normalize_subjects()` + `canonicalize_subjects()` (difflib 0.8 к справочнику `subjects`) |
| `ai/classifier.py` | классификация материалов + матчинг предметов |
| `ai/profiler.py` | досье преподавателя + извлечение прозвищ и **дисциплин** (`subjects` → `teachers.subjects_json`) |

| `teachers/normalize.py` | ФИО → фамилия/инициалы |
| `teachers/resolver.py` | Entity Resolution (склейка дублей) |
| `teachers/stats.py` | `review_hash`, средние оценки |
| `pipeline/censor_gate.py` | **новый (W0-02b, stdlib + `censorship`/`privacy`)**: общий шлюз цензуры и безопасного извлечения превью текста (`.pdf`/`.docx`/текстовые до 50 000 симв.) для конвейеров скрапера без ML и `fitz`/`pymupdf` |
| `pipeline/materials.py` | ингест файла в backend (потоком); **Фаза 14** — `pii_sanitizer`; **W0-02b** — pre-HTTP барьер цензуры и штатная обработка HTTP `422` (`censored:*`) |
| `pipeline/articles.py` | `knowledge_articles`; **W0-02b** — отсев `title` != `allow` и `hard_block`/`spam_links` в теле, маскирование мата `[***]` |
| `pipeline/reviews.py` | отзывы + преподаватели; **Фаза 25** — цензура отзывов (hard/spam не сохраняются, мат маскируется) |
| `censorship.py` | **новый (Фаза 25, stdlib)**: идентичная копия `backend/app/services/censorship.py` (W0-02a: побайтово, SHA-256 совпадает, LF) для лёгкого scraper (предфильтр TG до `GetFileRequest`/ингеста, цензура отзывов) |
| `pipeline/staged.py` | **Фаза 3**: до-ингест одобренных Telegram-элементов из `/staging`; **W0-02b** — повторная цензура метаданных и превью перед `ingest_file` (`hard_block` → `rejected` + удаление файла) |
| `http/health.py` | stdlib health-сервер |
| `locks.py` | **Фаза 5**: lock-файл `/tmp/overnight.lock` с PID — планировщик пропускает тики во время ночного прогона; **Фаза 17**: `FileLock` (`flock` в `/app/.state`), `pipeline_lock()` и `telegram_lock()` |
| `storage.py` | **Фаза 5**: подписанный DELETE объекта MinIO на stdlib (AWS SigV4), без зависимости `minio`; **Фаза 14**: `list_objects()` — `ListObjectsV2` для подсчёта осиротевших объектов |
| `overnight.py` | **Фаза 5**: ночной оркестратор `python -m scraper overnight` (институты → отзывы → материалы → досье, устойчив к ошибкам) |

### scraper: Telegram-сборщик (`scraper/scraper/tg`) — Фаза 3
| Модуль | Ответственность |
|---|---|
| `types.py` | `TgMessage`/`TgDocument`/`TgTopic`, `message_view()` (duck-typing, без Telethon), `topic_id_of()`/`topic_view()` (ветки форумов), `group_consecutive()` |
| `filters.py` | allowlist расширений, лимит размера, пропуск видео/стикеров/голосовых, `sanitize_filename` |
| `limiter.py` | `TgRateLimiter` (2–5 c) и `call_with_floodwait` (`e.seconds + 5`, backoff, 3 попытки) |
| `albums.py` | `AlbumAccumulator` — буфер `grouped_id` с таймаутом |
| `merge.py` | фото-альбом → PDF (Pillow + img2pdf, детерминированный sha256) |
| `staging.py` | общий том `/staging`: раскладка по sha, path-guard, LRU-очистка |
| `decision.py` | пороги модерации (3 исхода) + `merged_findings` для ручных правок |
| `cloud/` | `detect` (Яндекс/Google/GitHub) + `stream`/`yandex`/`gdrive`/`github` — потоковое скачивание с allowlist; **Пакет D** — рекурсивный `yandex.resolve_folder` (глубина ≤4, ≤40 файлов, лимит размера/расширений, `md5`/`sha256` и `folder_path` в `CloudFile`), SSRF-проверка хоста в `stream` |
| `pipeline.py` | идемпотентность сообщений, дедуп sha256, ИИ-классификация, очередь, ingest из staging |
| `telethon.py` | единственная точка Telethon: StringSession, прокси, read-only API, `interactive_login()` |
| `collector.py` | `sync_source`/`sync_all`, `listen`, `probe`, `wait_mode` |

## frontend (`frontend/src`)
React 18.3 + Vite 5.4 + Tailwind 3.4 + `lucide-react` (Фаза 4.1, дизайн-система
«MAI Aerospace UI»: токены в `tailwind.config.js`, классы `.tech-*` в `src/index.css`).

Структура:
`api.ts` (типизированный `request<T>()`: `ApiError`, `AbortController`, разбор FastAPI `detail`,
`getDownloadUrl`), `lib/labels.ts` (русские метки типов/статусов, `FORUM_CATEGORIES`,
`formatBytes`, `formatDiscipline` — скрывает `new_subject`), `components/`
(`ErrorBoundary`, `ToastProvider`, `Skeleton`, `MaterialCard`, `AiSearchWidget`).

Страницы/роуты: `/` — `HomePage` (hero + `AiSearchWidget` + живые счётчики из `/tree/institutes`),
`/library` — `LibraryPage` (каталог `GET /materials`, фильтры в URL), `/m/:id` — `MaterialPage`,
`/upload` — `UploadPage`, `/forum` — `ForumPage`, `/forum/new` — `CreateThreadPage`,
`/forum/:id` — `ThreadPage`, `*` — `NotFoundPage`.
Прокси `/api/*` → `http://backend:8000/*` (префикс `/api` срезается).
`UploadPage` (Фаза 15): единый UGC-эндпоинт `POST /ugc/materials` — превью фото с
нумерацией/перестановкой/удалением, бейдж «Соберётся в 1 PDF из N стр.», камера
(`capture="environment"`), автодополнение преподавателя (`/autocomplete`),
«Запомнить мой институт и группу (больше не спрашивать)» (localStorage +
`/me/upload-prefs`), шаги Проверка → Загрузка → На модерацию, toast при дубле.
Типы материалов включают `homework` («ДЗ») и `coursework` («Курсовая»).
UI «Преподаватели»/«Дерево знаний» (карточки досье, вкладки типов, переход
институт → предмет → преподаватель) пока отсутствует — данные доступны через API/Swagger
(`/tree/*`, `/teachers/*`).


## bot (`backend/app/bot.py`)
aiogram 3: поиск/фильтры/загрузка файлов через HTTP API backend.

**Фаза 3 — полуавтоматическая модерация.** Фоновая задача `moderation_worker`
(запускается через `dp.startup`) раз в `TG_MODERATION_POLL_SECONDS` забирает
`GET /scraper/moderation?status=pending&source_type=telegram&notified=false` и
отправляет в `TG_ADMIN_CHAT_ID` карточку с файлом из общего тома `/staging`.
Inline-кнопки: `✅ Одобрить как есть`, `🏷 Уточнить предмет`, `👩‍🏫 Уточнить
преподавателя`, `❌ Отклонить`. Уточнение — через FSM (`ModerationStates`) с быстрым
выбором из `/directory/subjects` и `/teachers`; решение уходит в
`POST /scraper/moderation/{id}/resolve`. Авто-одобренные материалы в админ-чат
**не** отправляются (анти-спам при бэкфилле). Команда `/mod` — ручной опрос очереди.

**Фаза 15 — UGC в 1 действие.** Студент просто кидает файл/фото/альбом: `document`,
`photo` и `media_group_id` (буфер с дебаунсом 2.5 c) уходят в
`POST /internal/ugc/materials` с `X-Bot-Token` → те же 5 слоёв защиты и карантин,
что на сайте. Ответ: «принято на модерацию / дубль со ссылкой / лимит / причина
отказа» (`services/tg_upload_flow.py`). Кнопка **«✅ Запомнить и больше не
спрашивать»**, `/settings` (институт кнопками, сброс через
`/internal/upload-prefs`), `/mod` показывает очередь UGC с ✅ Одобрить /
❌ Отклонить (отказ удаляет файл из MinIO). Старый 3-шаговый `/upload`-флоу
переведён на `/ugc/materials`.

**Пакет D — `/discover` и тихий дайджест.** `/discover` (только `TG_ADMIN_CHAT_ID`)
показывает топ кандидатов `discovered_sources(status='candidate')` с кнопками
`✅ Добавить в сбор` / `❌ В чёрный список` / `⏭ Пропустить` (callback `disc:<action>:<id>`
→ `POST /scraper/discovered/{id}/approve|reject`). Фоновая задача
`discovery_digest_worker` раз в `TG_DISCOVERY_POLL_SECONDS` (1800 c) запрашивает
`GET /scraper/discovered/summary?hours=24` и раз в сутки (`TG_DISCOVERY_DIGEST_SECONDS=86400`)
пишет короткое уведомление, только если есть новые кандидаты. Тексты и клавиатура —
чистые функции `services/discovery_view.py`.

**Пакет F2 — карманный двойник сайта (`backend/app/bot_routers/`).** Новые разделы
вынесены в отдельные `aiogram.Router` (без импорта `bot.py`), подключены в `bot.py`
через `dp.include_router(...)`; команды разделов объявлены и на `dp` (приоритет
собственных хэндлеров `Dispatcher` над роутерами — иначе их перехватил бы catch-all
`unknown_command`). Нижнее меню — 4×2 кнопки (`🌳 Дерево МАИ`, `📚 Библиотека`,
`🤖 ИИ-поиск`, `👨‍🏫 Преподаватели`, `💬 Форум`, `➕ Загрузить`, `🎓 Кабинет`,
`🔍 Поиск`); любой текст кнопки меню или `/cancel` в ЛЮБОМ FSM-состоянии сначала
сбрасывает состояние (`state.clear()`), затем открывает раздел.

| Модуль | Ответственность |
|---|---|
| `bot_routers/common.py` | HTTP-клиент к `backend` (детерминированные `anon_token`, `X-TG-User-Id`, `X-Forwarded-For` = псевдо-IP `198.18.x.y` → изоляция лимитов и профилей разных Telegram-пользователей), `esc`/`clip`/`split_html_safe` (≤ 4096), `btn` (callback_data ≤ 64 байт), `safe_edit`/`answer_callback`, пагинация, `get_main_keyboard`, `BOT_COMMANDS`, `router` с `cb:menu`/`cb:noop` |
| `bot_routers/tree.py` | «🌳 Дерево МАИ»: институты → курс/группа (поиск по шифру `tr:gq:`, пагинация) → предметы группы → карточка предмета → материалы/преподаватели; прямой путь «Предметы института» (`/tree/institutes/{id}/subjects`); кнопка «⚡ Моя группа» из профиля |
| `bot_routers/library.py` | «📚 Библиотека»: фильтры институт/предмет (`/directory/subjects?with_materials=true`) /тип/поиск (`lb:*`, TTL-кэш справочников 120 c); карточка материала (`mt:<id>`) со скачиванием файла в чат (`/materials/download/{key}`, ≤ 45 МБ → `send_document(BufferedInputFile)`, больше → ссылка `/api/materials/download/...` + `/m/<id>`), избранным (`mt:f:`), жалобой (`mt:r:`/`mt:rp:` → `POST /reports`, авто-триаж F1) и ссылкой на сайт |
| `bot_routers/teachers.py` | «👨‍🏫 Преподаватели»: поиск по фамилии (FSM) и по институту/предмету с пагинацией, карточка (кафедра, предметы, средняя оценка), отзывы (`approved`, маска контактов), материалы преподавателя, сценарий «✍️ Оставить отзыв» (оценка 1–5 → текст → `POST /teachers/{id}/reviews`; 422/429 показываются в чате) |
| `bot_routers/ai_search.py` | «🤖 ИИ-поиск»: `/ai вопрос` и интерактивный режим; `guard_bot_query` (0 вызовов LLM на запрещённый вопрос) + `ChatThrottle` (`BOT_AI_RATE_PER_MINUTE`, по умолчанию 5/мин); `GET /search/ai` → безопасный HTML, разбивка ≤ 4000, кнопки источников `mt:<id>` и преподавателей `tc:v:<id>`, обработка 429 |
| `bot_routers/forum.py` | «💬 Форум»: список веток (`/threads`), ветка с ответами (пагинация), «✍️ Новая ветка» (заголовок → текст) и «💬 Ответить» через `POST /threads` / `POST /threads/{id}/posts`; нормальные посты публикуются сразу (автопилот F1), мат/сокращатель → 422 в чат |
| `bot_routers/cabinet.py` | «🎓 Кабинет»: профиль (`GET/PUT /me/profile`) по детерминированному `anon_token` (`tg + sha256("telegram-bot:{id}")[:40]`), выбор/смена группы (поиск по шифру + по институту), избранное (`GET/POST/DELETE /me/favorites`), «📚 Материалы моей группы» (1 клик → предметы группы) |
| `bot.py` | постоянное нижнее меню, `/cancel`, `/upload`, `setup_bot_commands` (`bot.set_my_commands` при старте), диспетчер кнопок меню в любом FSM; прежние команды/поиск/фильтры/админ-команды (`/discover`, `/mod`, `/reports`, `/add_*`) сохранены; в текстовой выдаче поиска добавлены кнопки `1`–`5` (`mt:<id>`) |

