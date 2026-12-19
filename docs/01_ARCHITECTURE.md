# docs/01_ARCHITECTURE.md — архитектура mai_svalka

## 1. Сервисы (docker compose)

| Сервис | Образ | Порт(ы) | RAM (факт) | Назначение |
|---|---|---|---|---|
| `db` | `Dockerfile.db` (pgvector/pgvector:pg16 + ru_RU локаль) | 5432 | ~60 MiB | PostgreSQL 16 + pgvector, русский FTS |
| `redis` | redis:7-alpine | 6379 | ~15 MiB | Celery broker/backend + кэш AI-ответов |
| `minio` | pgsty/silo | 9000/9001 | ~125 MiB | S3-хранилище файлов (`materials`) |
| `backend` | `backend/Dockerfile` | 8000 | ~1.2–2.5 GiB | FastAPI + локальные ML-модели (эмбеддинги + реранкер) |
| `worker` | `backend/Dockerfile` | — | ~2.8 GiB | Celery очередь `high` (+ `celery` для совместимости): загрузки/запросы живых пользователей, OCR, чанкинг, эмбеддинги |
| `worker-bulk` | `backend/Dockerfile` | — | limit 3 GiB (`cpus: 2.0`) | Celery очередь `bulk`: фоновый scraper, тяжёлый OCR, backfill, автохил |
| `frontend` | node:20-alpine | 5173 | ~130 MiB | React 18 + Vite 5 |
| `bot` | `backend/Dockerfile` | — | ~160 MiB | aiogram 3, ходит в `http://backend:8000` |
| `scraper` | `scraper/Dockerfile` (python:3.12-slim, без ML) | 9100 | **~90–150 MiB** | веб-парсинг, ИИ-классификация, досье преподавателей |
| `tg_collector` | `scraper/Dockerfile` (тот же образ) | — | **~50 MiB** (limit 384 MiB, `profiles: ["tg"]`) | Telegram-сборщик (Telethon, read-only) + до-ингест одобренного из `/staging` |

`backend` и `worker` используют **общий named volume `hf_cache`** (`mai_svalka_hf_cache`),
смонтированный в `/root/.cache/huggingface` (~2.1 ГБ моделей). Кэш переживает пересоздание
контейнеров, `docker compose up -d` и правку `.env` — повторного скачивания нет.

Бюджет памяти WSL в этой среде: **7.6 GiB** на все контейнеры.
`scraper` имеет `mem_limit: 1536m` (Фаза 18: файлы до 100 МБ стримятся на диск, запас под
манипуляции с PDF), `tg_collector` — `mem_limit: 384m`
(Фаза 3: Telethon + Pillow + img2pdf, без torch; фактически ~50 МБ в wait-mode).
Все сервисы работают в `TZ=Europe/Moscow` (Фаза 18).

Общий named volume **`tg_staging`** монтируется в `/staging` у `tg_collector`, `scraper` и
`bot`: юзербот скачивает файл **один раз**, бот отправляет его карточкой админу, а
`scraper` ингестит с диска — повторных запросов в Telegram нет (антибан).

**Dev-порты и прод-стек (Фаза 24, Пакет B2).** В `docker-compose.yml` все dev-порты
привязаны к `127.0.0.1` (`db 5432`, `redis 6379`, `minio 9000/9001`, `backend 8000`,
`frontend 5173`, `scraper 9100`), у сервисов есть `restart: unless-stopped`, healthcheck,
`depends_on` с `condition: service_healthy`, `mem_limit` и ротация логов `json-file`
(10 МБ × 3). Продакшен-стек — отдельный `docker-compose.prod.yml` (`name: mai_svalka_prod`):
наружу только `80/443` у `proxy` (Caddy + статика React из `frontend/Dockerfile.prod`),
образы non-root (стадия `prod` в `backend/Dockerfile`/`scraper/Dockerfile`), секреты
обязательны (`.env.prod`, генератор `scripts/init_prod_env.py`), Redis с паролем,
PostgreSQL-тюнинг и prod-тома `prod_*` (не пересекаются с dev-томами). Runbook —
`docs/06_PROD_DEPLOY.md`.

**Состояние `scraper` (Фаза 17).** Каталог `scraper/.state` (в контейнере `/app/.state`)
примонтирован на хост явным bind-mount у `scraper` и `tg_collector` (плюс `./scraper:/app`):
`tg_sync_checkpoint.json`, `tg_user.session`, `tg_chats.txt`, `image_hashes.json`,
`maintenance_state.json`, `scheduler_state.json`, `full_sync.log` переживают рестарт и
пересоздание контейнера. `tg_chats.txt` (числовые id приватных учебных чатов/форумов) —
локальный, `.gitignore` содержит `scraper/.state/`.

**Entrypoint `scraper`:** `python -u -m scraper scheduler` (`restart: unless-stopped`).
Планировщик раз в 60 с под `pipeline.lock` (`/app/.state/pipeline.lock`, `flock`) запускает
гибкие расписания Фазы 18: инкрементальный `sync-tg-mai` каждые `TG_SYNC_MINUTES` (30 мин;
`approved` + `.state/tg_chats.txt`), GitHub раз в `GITHUB_SYNC_HOURS` (24 ч) с SHA-пречеком
последних коммитов, сайты раз в `WEB_HARVEST_HOURS` (24 ч), отзывы раз в `REVIEWS_SYNC_DAYS`
(7 дн.), быстрый автохил раз в `AUTOHEAL_FAST_MINUTES` (45 мин) и глубокая ревизия по cron
`AUTOHEAL_DEEP_CRON=0 4 * * 0` (вс 04:00 МСК). Плюс очередь точечных задач
`scraper:sync_requests` (Redis, `/add_tg|/add_github|/add_site` из админ-бота).
При старте, если `last_full_sync_at` старше `STARTUP_SYNC_IF_STALE_HOURS` (6 ч), фоновый поток
под `pipeline.lock` запускает полный сбор (`run_full_sync(trigger="startup")`), не блокируя
цикл. Legacy-цикл `full-sync` остаётся CLI-командой (`SCRAPER_FULL_SYNC_ENABLED=false`).
Любой доступ к Telethon-сессии дополнительно берёт `telegram.lock` — две задачи не дёргают
одну сессию одновременно. `scratch`/`seed` примонтированы в `/app/seed` и `/app/.state` и
перечитываются с диска на каждом цикле (без кеша в памяти).

## 2. Потоки данных

### 2.1 Загрузка материала пользователем (Фаза 15: UGC)
`POST /ugc/materials` (сайт, cookie) или `POST /internal/ugc/materials`
(Telegram-бот, `X-Bot-Token`) → `app/services/ugc_pipeline.py`:
1. **слой 4** — `title`/`description` через `privacy.mask_contacts`;
2. **слой 2** — magic bytes (`%PDF`, ZIP+DOCX/PPTX, JPEG/PNG/WebP, текст), 25 МБ,
   ≤40 фото, ZIP/image-бомбы, min сторона 350 px, `safe_filename`;
3. **слой 3** — sha256 + dHash (Хэмминг 6) **до** MinIO, спам-слова → отказ;
4. фото → один детерминированный PDF (Pillow: EXIF-поворот, очистка метаданных,
   1600 px, q80, фиксированные даты + стабилизация `/ID`), маркеры `[Фото, N стр.]`;
5. **слой 1** — скользящее окно 5/10 мин и 20/сутки (Redis ZSET) в роутере;
6. **слой 5** — материал получает `moderation_status='pending'` (админ — сразу
   `approved`), файлы идут в MinIO + `process_document.delay` → чанки, но в
   каталог/поиск/RAG попадают только после `approve`.

Старый `POST /materials` (без карантина) оставлен как совместимый вход.
Ingest парсера (`/internal/ingest/material`) по-прежнему сразу `approved`.

### 2.2 Сбор материалов парсером
`scraper` (планировщик) → обход источника → жёсткие фильтры файла (расширение, размер, sha256/md5)
→ бесплатные правила (`SubjectIndex`/эвристики) → при неопределённости DeepSeek (`deepseek-flash`, отдельного резерва нет) → `scraped_items_queue`
→ если `approved` → `POST http://backend:8000/internal/ingest/material` (X-Ingest-Token)
→ тот же сервис `materials_service` → MinIO + Celery (без дублирования OCR-логики).

### 2.3 Досье преподавателей и `/search/ai`
Отзывы/официальные страницы → `teachers` + `teacher_reviews` (дедуп по `review_hash`)
→ при появлении новых отзывов: `teachers.reviews_hash` меняется
→ ИИ-профилировщик заполняет `requirements_summary`, `exam_tips`, `ai_assistant_instructions`.

При запросе пользователя:
`GET /search/ai?q=...` → `services/teacher_context.py`:
1. `dossier_version` = `count(*):max(updated_at)` по `teachers` (для версии кэша);
2. in-memory индекс фамилий (падежные основы) → O(1) поиск упоминаний;
3. `load_dossiers` — один запрос по найденным id;
4. FTS по `knowledge_articles`;
5. RAG по `document_chunks` (вектор + FTS + реранкер) → LLM (DeepSeek, `deepseek-flash`)
   с блоком досье в системном промпте;
6. кэш Redis `ai_answer:<md5(q)>:i<inst>:s<subj>:t<teach>:mt<type>:lib<версия библиотеки>:d<версия досье>`
   (`x` для незаданных фильтров — ответы для разных веток дерева не перемешиваются;
   `lib` = `count(*):max(updated_at)` по `materials WHERE status='ready'` — после индексации
   нового материала старый ответ больше не отдаётся).

**Явные фильтры контекста (Фаза 2).** `GET /search/ai` принимает
`institute_id`, `subject_id`, `teacher_id`, `material_type` (алиасы вроде `дз`
нормализуются в `homework`). Если передан `teacher_id`, досье грузится напрямую
по PK (приоритет над текстовым автодетектом). Поиск чанков идёт по
`services/chunk_filters.py`:

1. CTE `scope` = `SELECT id FROM materials WHERE <фильтры>` (составные индексы);
2. в обе ветки RRF (`vector_matches`, `text_matches`) добавлено
   `c.material_id IN (SELECT id FROM scope)`;
3. если ветка пуста — детерминированная лестница расширения
   `full → without_type → without_institute → teacher_only → subject_only → global`
   (одинаковые уровни дедуплицируются), чтобы студент не получил пустой ответ;
4. в ответе аддитивно возвращаются `applied_context` (что реально применилось),
   `requested_context` (что просили) и `context_fallback` (имя ступени).

### 2.5 Дерево знаний «Институт → Предмет → Преподаватель → Категории»

Роутер `backend/app/routers/tree.py` (все счётчики — SQL-агрегаты, N+1 нет):

| Эндпоинт | Что отдаёт |
|---|---|
| `GET /tree/institutes` | 12 институтов + `departments_count/subjects_count/teachers_count/materials_count` (CTE c `GROUP BY`) |
| `GET /tree/institutes/{id}/subjects?q=` | предметы института (кафедры ∪ `materials.institute_id`) + счётчики |
| `GET /tree/subjects/{id}/teachers?institute_id=` | преподаватели предмета: материалы ∪ `teachers.subjects_json` ∪ кафедра предмета |
| `GET /tree/teachers/{id}/card?subject_id=` | досье + последние 20 отзывов отдельным запросом + `tabs` **только непустых** категорий (один `GROUP BY type`) |
| `GET /tree/teachers/{id}/materials?subject_id=&type=&page=&page_size=` | пагинация вкладки (`count(*) OVER()`), `type` нормализуется, неизвестный → 400 |

Несуществующие `institute_id/subject_id/teacher_id` → 404.

Привязка материала к дереву (`materials_service.resolve_material_links`): по явным
ID или по текстовым полям (`institute` в т.ч. «Институт №8», `discipline` по
канону/алиасу, `teacher` по фамилии/ФИО/прозвищу). Справочники кэшируются в
процессе (TTL 60 c, `asyncio.Lock`, атомарная подмена ссылки); неоднозначный матч
(однофамильцы) → FK остаётся `NULL`.


Если `document_chunks` пуст, но найдены досье преподавателей или статьи, ответ всё равно
генерируется по ним (`search.py`: заглушка только когда пусты **все три** источника).

### 2.4 LLM: только DeepSeek (`deepseek-flash`), GigaChat полностью отключён (Фаза 19)

* Провайдер один: `LLM_PROVIDER=deepseek`, `DEEPSEEK_BASE_URL=https://api.deepseek.com`,
  `DEEPSEEK_MODEL=deepseek-flash`. `LLM_FALLBACK_PROVIDER=none`; GigaChat удалён из цепочки
  (`backend/app/llm_client.py`, `scraper/scraper/ai/client.py`), его legacy-функции — заглушки без сети.
  Legacy-значения `gigachat` в `SCRAPER_LLM_PROVIDER`/`LLM_PROVIDER` нормализуются в `deepseek`.
* Клиенты: backend — `backend/app/llm_client.py` (живые ответы + фон + Vision, без torch),
  scraper — `scraper/scraper/ai/client.py` (`DeepSeekJSON`, sync, JSON-режим). Ключ нигде не логируется.
* Экономия токенов:
  * бесплатные правила (`SubjectIndex` по имени файла/пути GitHub/ветке Telegram, эвристики)
    отрабатывают ДО DeepSeek; при `subject_id` с уверенностью ≥0.7 и без жалобы LLM не вызывается;
  * `LLM_MAX_INPUT_CHARS=3000` (только метаданные + начало/оглавление текста), `LLM_MAX_OUTPUT_TOKENS=400`;
  * Thinking Mode выключен: фон `reasoning_effort=none` (`DEEPSEEK_AUTOHEAL_REASONING_EFFORT`),
    живые ответы студентам `DEEPSEEK_CHAT_REASONING_EFFORT=low`; строгий `response_format=json_object`;
  * Context Caching: статическая часть (правила/схема/справочник предметов) — в начале `system`
    без динамических вставок, меняющиеся данные — в `user`;
  * досье преподавателей: `DOSSIER_MIN_NEW_REVIEWS=3` (пересборка только при ≥3 новых отзывах
    или отсутствии досье при ≥3 отзывах).
* Дневной стоп-кран фона (`scraper/scraper/ai/budget.py`, `backend/app/llm_budget.py`):
  Redis-ключи `llm_budget:{YYYY-MM-DD}:*` с TTL до конца суток МСК (fallback JSON
  `LLM_BUDGET_STATE=/app/.state/llm_budget.json`); лимиты `LLM_MAX_CALLS_PER_DAY=400`,
  `VISION_MAX_CALLS_PER_DAY=100`, `LLM_MAX_DAILY_YUAN=3.0`; учитываются `prompt_tokens`,
  `prompt_cache_hit_tokens`, `completion_tokens` и расчётная стоимость в ¥. При достижении лимита
  фоновые вызовы пропускаются с WARNING; живые ответы `/search/ai` не блокируются (свои `AI_RATE_*`).
  После цикла автохила в лог пишется одна сводная строка расхода (за прогон и за сегодня).
* Vision (`backend/app/services/vision.py`, `worker.py`): двойной триггер (изображение/скан-PDF +
  OCR < `VISION_MIN_OCR_CHARS=80` или шумный OCR + предмет не определён правилами) и **обязательный
  гейт** `force_media=True` для всех изображений, материалов с тегами `photo-material`/`scan-material`
  и PDF-сканов (игнорирует `subject_id`/порог OCR). Отправляются первые `VISION_MAX_PAGES` страниц,
  сжатые до `VISION_MAX_IMAGE_PX=1280` JPEG q=75, `image_url` base64 + `detail=auto`,
  `reasoning_effort=none`, `max_tokens=400`. Результат — строгий JSON (`title`, `subject_hint`,
  `teacher_hint`, `material_type`, `summary`, `is_educational`, `reject_reason`, `confidence`);
  `summary` попадает в `tsvector` и `document_chunks`. Фото/сканы создаются в карантине `pending`
  (`POST /internal/ingest/material`), `is_educational=false` → `rejected` с чисткой файлов/чанков
  (`AI Vision: …`), `true` → `approved` (`moderated_at=now()`), недоступный Vision → `pending`.
  Старые фото/сканы и отложенные `pending` добирает `run_vision_audit` в автохиле через
  `POST /internal/materials/{mid}/reprocess` (очередь `bulk`, в пределах `VISION_MAX_CALLS_PER_DAY`).
* Circuit-breaker: после `401/402/403` DeepSeek пропускается `LLM_COOLDOWN_SECONDS` (300 c),
  после транзиентной ошибки — не дольше 30 c; статус виден в `/health/ready` (`llm.primary.cooldown`)
  и в `/health` scraper.
* Ключи хранятся **только** в локальном `.env`; в `.env.example` — пустые шаблоны.


### 2.6 Сбор материалов из Telegram (Фаза 3)

`tg_collector` (Telethon, StringSession, read-only, паузы 2–5 с) →
`get_messages` по `web_sources.source_type='telegram'` → фильтры (видео/стикеры/размер/расширение)
→ скачивание **один раз** в общий том `/staging` (документ; фото-альбом → многостраничный PDF
через Pillow+img2pdf; публичные ссылки Яндекс.Диска / Google Диска / GitHub) →
дедуп `telegram_messages (chat_id, message_id)` + sha256 (`material_files`, `scraped_items_queue`)
→ ИИ-классификатор (+подсказки канала `default_subject_id/institute_id`)
→ пороги: `rejected` (мусор, без уведомления) / `approved` (ingest сразу) / `pending`.

Далее `pending`:

1. `bot` (aiogram, фоновая задача) → `GET /scraper/moderation?status=pending&source_type=telegram&notified=false`
   → карточка с файлом из `/staging` в `TG_ADMIN_CHAT_ID` + inline-кнопки
   (`✅ Одобрить`, `🏷 Уточнить предмет`, `👩‍🏫 Уточнить преподавателя`, `❌ Отклонить`);
2. решение → `POST /scraper/moderation/{id}/resolve` → `ai_classification.manual_override`
   + `moderation_status`;
3. `scraper` на каждом тике (`pipeline/staged.py`) ингестит одобренное из `/staging`
   → `POST /internal/ingest/material` → MinIO + Celery → `document_chunks`;
4. авто-одобренные материалы **не** попадают в админ-чат (анти-спам при бэкфилле),
   staging-файл удаляется после успешного ингеста, LRU-очистка — по `TG_STAGING_MAX_MB`.

Веб-планировщик Telegram-источники не обслуживает: `repository.due_sources()` содержит
`source_type <> 'telegram'`, а `crawler.run_source()` отказывается их обходить
(регрессия закрыта тестом `tests/test_tg_scheduler_isolation.py`).

### 2.6 Индексация файлов в воркере (Фаза 4.0)

`process_document(material_id, storage_key)` — единая задача Celery (`process_pdf_file`
оставлен обёрткой для задач, уже лежавших в Redis):

1. `services/extractors.detect_kind` — расширение → магические байты → MIME;
2. извлечение текста: PDF — `PyMuPDF` (+ OCR первых 5 страниц, если текстового слоя нет),
   DOCX — `zipfile` + `ElementTree` (стандартная библиотека; `python-docx` в образе нет,
   поэтому тяжёлый образ не пересобирали), TXT/MD — utf-8 → cp1251;
3. `clean_extracted_text` — NUL/C0, NBSP, мягкий перенос, «ФизикаМеханика» → «Физика Механика»
   (PostgreSQL не принимает NUL — именно на этом падали материалы в `failed`);
4. метаданные через LLM, `split_text` (600/100) → эмбеддинги пачками по 16 → `document_chunks`
   (метаданные коммитятся сразу, чанки — пачками: прогресс виден, локов нет);
5. `status` + `error_message` в `materials`: `processing` → `ready` | `failed`.
   `.doc` (Word 97-2003) не индексируется: `ready` + честная пометка, файл скачивается.

Устойчивость: `task_acks_late=True`, `task_reject_on_worker_lost=True`,
`worker_prefetch_multiplier=1`, `task_ignore_result=True`
(`task_store_errors_even_if_ignored=False` — ключи `celery-task-meta-*` в Redis не копятся),
`worker_max_tasks_per_child=100`, `broker_transport_options={"visibility_timeout": VISIBILITY_TIMEOUT}`
(`CELERY_VISIBILITY_TIMEOUT`, дефолт `900` с). Оба воркера (`worker` на `-Q high,celery` и
`worker-bulk` на `-Q bulk`) запускаются с `--concurrency=1` (`WORKER_HIGH_CONCURRENCY=1`);
в prod-образе `backend` число воркеров `uvicorn` задаётся через `BACKEND_WORKERS=1`.
Массовую доиндексацию делаем по одному материалу:
`python -m app.seeds.reprocess_failed [--limit N]` (ставит задачу через HTTP, ждёт статус по БД,
не грузит torch в отдельный процесс).

Фаза 20 + W0-03 (`P0-01`): у задач индексации `soft_time_limit=840`, `time_limit=880`
(`INDEX_TASK_SOFT_TIME_LIMIT`/`INDEX_TASK_TIME_LIMIT`, жёстко ограничены относительно
`VISIBILITY_TIMEOUT=900`, чтобы Redis не переотдавал задачу второму воркеру). Аномальные файлы: эмбеддинги
считаются для первых `MAX_EMBED_CHUNKS=1500` чанков, остальные сохраняются с
`embedding IS NULL` (поиск по `search_tsv` работает), в `document_chunks` пишется не более
`MAX_INDEX_CHUNKS=5000` строк; файл в MinIO, `materials.content_text` и
`materials.search_tsv` сохраняются полностью. `SoftTimeLimitExceeded` не переводит материал
в `failed`: остаток чанков сохраняется без эмбеддингов, статус `ready` + пометка.

Тюнинг PostgreSQL (`docker-compose.yml`, `mem_limit: 768m`): `shared_buffers=256MB`,
`work_mem=8MB`, `maintenance_work_mem=128MB`, `effective_cache_size=512MB`,
`random_page_cost=1.1`, `jit=off`, `statement_timeout=15000`, `lock_timeout=5000`,
`idle_in_transaction_session_timeout=30000`.

## 3. Схема БД (расширение scraper)


Новые таблицы: `institutes`, `departments`, `subjects`, `teachers`, `teacher_reviews`,
`web_sources`, `crawl_runs`, `crawled_pages`, `scraped_items_queue`, `knowledge_articles`.
Изменение существующей: `material_files.file_hash VARCHAR(32) → VARCHAR(64)` (SHA-256).
Миграция: `backend/alembic/versions/3e56f369acad_scraper_knowledge_base.py`.

Фаза 2 (миграция `b7d1f4c2a9e3_materials_tree_links_and_teacher_aliases.py`):
* `materials.institute_id/subject_id/teacher_id` — nullable FK `ON DELETE SET NULL`
  (старые строки живут только с текстовыми полями);
* `teachers.aliases JSONB NOT NULL DEFAULT '[]'` — студенческие прозвища («чеча»);
* допустимые `materials.type`: `lecture|lab|test|exam|report|homework|coursework|other`
  (CHECK не вводим ради обратной совместимости — набор зафиксирован комментарием колонки).

Фаза 15 (миграция `f2b7c9d1a4e6_ugc_moderation_and_phashes.py`):
* `materials.moderation_status` (`pending|approved|rejected`, `server_default='approved'`),
  `moderation_note`, `moderated_at`, `uploader_kind`, CHECK и индекс
  `(moderation_status, created_at)`;
* `material_phashes` — 64-битный dHash (hex) для перцептивного дедупа фото;
* `upload_prefs` — институт/группа/предмет по умолчанию + `skip_prompts`
  («больше не спрашивать») для сайта и Telegram-бота.

Фазы 7A/7D-1: `study_groups`, `group_subject_teachers`, `anon_profiles`, `anon_favorites`,
`materials.track_key` (миграция `f3a7c1d9e5b2`); `study_programs` (миграция `a7c4e1f8b2d6`) —
справочник программ `sveden/education/obrazovanie_5` с уникальным ключом
`(code, name, level, form)` и ссылками на PDF (`EP_*`, `Annotations_*`, `Description_*`, `EGr_*`).

Фаза 3 (миграция `c4e7a91b2d38_telegram_sources_and_moderation.py`):
* `web_sources` — поля Telegram-источника: `chat_ref`, `tg_chat_id` (частичный unique
  `uq_sources_tg_chat`), `default_institute_id`/`default_subject_id` (FK `ON DELETE SET NULL`),
  `last_message_id` (курсор, BIGINT), `history_limit=100`, `last_sync_at`;
* `scraped_items_queue.notified_at` + частичный индекс `ix_queue_pending_notified`
  (бот отправляет карточку один раз и только для `pending`);
* новая `telegram_messages` — идемпотентность `(chat_id, message_id)` (`uq_tg_message`),
  аудит пропусков (`kind`, `status`, `reason`), `queue_item_id`, `ix_tg_messages_source`.

Ключевые индексы:
* `ix_teachers_surname` (btree) — точный поиск фамилии;
* `ix_teachers_normalized_pattern` (varchar_pattern_ops) — prefix LIKE без Seq Scan;
* `uq_teachers_norm_dept` / `uq_teachers_norm_nodept` — уникальность ФИО+кафедра;
* `uq_queue_sha` (partial unique по `file_sha256`) — идемпотентность очереди;
* `ix_articles_tsv` (GIN) — FTS статей;
* **дерево знаний** (Фаза 2, составные B-Tree — проверены `EXPLAIN` c `enable_seqscan = off`,
  планировщик даёт `Index Only Scan`):
  * `ix_materials_teacher_subject_type (teacher_id, subject_id, type)` — вкладки карточки
    (`GROUP BY type WHERE teacher_id = ?`) и список материалов вкладки;
  * `ix_materials_subject_teacher (subject_id, teacher_id)` — преподаватели предмета;
  * `ix_materials_institute_subject (institute_id, subject_id)` — предметы института.


## 4. Кэш HuggingFace — критично

Модели (`deepvk/USER-bge-m3`, `DiTy/cross-encoder-russian-msmarco`, ~2.1 ГБ) лежат в
named volume **`hf_cache`** (`mai_svalka_hf_cache` → `/root/.cache/huggingface`),
общем для `backend` и `worker`. Writable-слой контейнеров больше не используется.

**Можно:** `docker compose restart backend worker`, `docker compose up -d` (в т.ч. после
правки `.env`), правка кода в смонтированном `./backend:/app` (uvicorn `--reload`).

**Нельзя без подготовки:** `docker compose down -v` (удаляет тома), удаление
`mai_svalka_hf_cache`, `up --build backend worker` (пересборка образа, не тома, — кэш
сохраняется, но занимает время).

### Процедура переноса кэша в том (без скачивания из сети)

`docker cp` не умеет контейнер→контейнер, а пайп через PowerShell портит бинарный поток.
Поэтому перенос делается **detached `cmd`** с нативным пайпом (симлинки `snapshots/* → ../../blobs/*`
сохраняются, хост не участвует):

```powershell
# 0) проверить одинаковость наборов моделей
docker compose exec -T backend ls /root/.cache/huggingface/hub
docker compose exec -T worker  ls /root/.cache/huggingface/hub
# 1) создать том с явным именем и helper-контейнер для записи в него
docker volume create mai_svalka_hf_cache
docker run -d --name hf_cache_filler -v mai_svalka_hf_cache:/dest mai_svalka-backend:latest sleep 900
# 2) в docker-compose.yml добавить hf_cache для backend и worker (том уже наполняется ниже)
# 3) перенос: нативный пайп docker cp, запускать через cmd и отдельным процессом
#    .hf_cache_backup/migrate.bat:
#      docker cp mai_svalka-backend-1:/root/.cache/huggingface/. - | docker cp - hf_cache_filler:/dest/
# 4) сверить полноту (должно совпасть с контейнером)
docker exec hf_cache_filler sh -c "du -sb /dest; find /dest -type f | wc -l; find /dest -type l | wc -l"
# 5) только теперь пересоздать контейнеры — модели читаются из тома
docker compose up -d backend worker
# 6) в логах не должно быть Downloading/Fetching
docker compose logs backend --tail 50
# 7) убрать helper и временный бэкап
docker rm -f hf_cache_filler
Remove-Item -Recurse -Force ./.hf_cache_backup
```

Важно: **не** запускать `up -d` до наполнения тома — иначе `backend` начнёт качать модели
в пустой том раньше, чем завершится копирование. `.hf_cache_backup/` уже в `.gitignore`.
