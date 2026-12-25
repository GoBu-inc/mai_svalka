# mai_svalka (STUDENT DUMP) — паспорт проекта

## 1. Регламент документации и экономия контекста
- Начинай задачу с чтения `docs/00_INDEX.md` и `docs/05_CURRENT_STATE.md` (оба компактные), затем изучай только затрагиваемые модули.
- **Не читай `docs/03_CHANGELOG.md` целиком на старте** — это архив; в конце задачи просто добавляй новый блок сверху (первые 30–50 строк).
- **Не раздувай `docs/05_CURRENT_STATE.md`:** файл хранит только актуальный срез стенда (целевой размер ≤ 180 строк) — обновляй существующие таблицы и блок «Последний выполненный пакет», а не дописывай поверх старых волн.
- После изменений обновляй `docs/03_CHANGELOG.md`, `docs/05_CURRENT_STATE.md` и затронутые тематические файлы (`01_ARCHITECTURE.md`, `02_MODULES_OVERVIEW.md`, `04_SCRAPER_SPEC.md`, `06_PROD_DEPLOY.md`) — строго факты; планы — только в «Следующие шаги».
- В финальном отчёте всегда прикладывай `git status --short` и `git diff --stat`.
- Git строго **read-only** (`git status`, `git diff`, `git branch --show-current`). Коммиты делает только пользователь.
- `.env` без явной просьбы не редактируй и не печатай секреты; `.env.prod` и `*.session*` не читай и не создавай в корне репозитория.

## 2. Стек контейнеров и бюджет памяти (WSL: 7.6 GiB)
Все dev-порты привязаны к `127.0.0.1`, часовой пояс `TZ=Europe/Moscow`. Сумма `mem_limit` **12 активных dev-сервисов** — **`7680 MiB` (`7.50 GiB <= 7.6 GiB` WSL)** (актуально на срезе `W5-05`, Alembic head `f5a6b7c8d910`).

| Сервис | Порт (`127.0.0.1`) | Роль / очередь | Лимит RAM |
|---|---|---|---|
| `db` | 5432 | PostgreSQL 16 + pgvector (`halfvec(1024)`) + `ru_RU` FTS (`Dockerfile.db`, `shm_size: 256m`) | `768m` (prod `2g`) |
| `pgbouncer` | 6432 (внутр.) | Transaction pooling перед `db` (`max_client_conn=200`, `default_pool_size=25`) | `64m` |
| `redis` | 6379 | Broker/state: Celery, локи, Lua rate-limit/LLM-бюджет/circuit-breaker, бот FSM (`128mb`, `noeviction`, AOF) | `160m` |
| `redis-cache` | 6380 (`→6379`) | Чистый кэш: `ai_answer:v6:*`, версии каталога/профиля (`128mb`, `allkeys-lru`, без AOF) | `160m` |
| `minio` | 9000 / 9001 | S3 (`pgsty/silo`, бакет `materials`: `quarantine-raw/`, `clean/`, `preview/`) | `384m` |
| `ml-service` | 8090 | Изолированный ML-инференс: `USER-bge-m3` (`/embed`) + `CrossEncoder` (`/rerank`), backpressure | `2560m` |
| `backend` | 8000 | FastAPI без PyTorch в RAM + `lifespan` + Outbox relay + Prometheus `/metrics` | `512m` |
| `worker` | — | Celery `-Q high,celery --concurrency=1` без PyTorch (живые загрузки, `BinarySanitizer`, OCR, HTTP к `ml-service`) | `512m` |
| `worker-bulk` | — | Celery `-Q bulk --concurrency=1` без PyTorch (scraper, тяжёлый OCR, Vision, автохил, HTTP к `ml-service`) | `1024m`, `2 CPU` |
| `frontend` | 5173 | React 18 + Vite 7.3.8 + Tailwind 3 + lazy `pdfjs-dist` + self-hosted `@fontsource/*` | `384m` |
| `bot` | — | aiogram 3 (HTTP-only к `backend:8000`, `BackendHttpStorage`, TG-алерты, том `/staging`) | `384m` |
| `scraper` | 9100 | Автономный сборщик без ML и без `fitz`/`pymupdf` (`redis`/`minio` SDK, JSON-логи, HTTP `503` на unhealthy) | `768m` |
| `tg_collector` | — | Опциональный профиль `tg` (`--profile tg`): Telethon read-only + `/staging`, без ML | `384m` *(опц.)* |

- **Внешний том `mai_svalka_hf_cache` (~2.1 ГБ, `external: true`, подключён к `ml-service`) критичен.** Запрещены `docker compose down -v`, удаление любых named volumes (`mai_svalka_hf_cache`, `pgdata`, `miniodata`, `tg_staging`, `prod_*`) и пересборка тяжёлых образов без необходимости.

## 3. Применение правок в Docker
- Код смонтирован bind-mount'ами (`./backend:/app`, `./ml_service:/app/ml_service:ro`, `./scraper:/app`, `./frontend:/app`, `./shared/mai_common:/opt/mai_common:ro`): применяй правки через `docker compose restart <service>`.
- Для подхвата изменений `docker-compose.yml`/env используй `docker compose up -d --no-build <service>` (`restart` не перечитывает env).
- Смоук `backend` проверяй через живой HTTP (`/health/live`, `/health/ready`, `/openapi.json`, `tests.test_api_smoke`) — не поднимай лишний процесс приложения поверх живого контейнера.
- Синтаксис `/opt/mai_common` в контейнере проверяй через `py_compile.compile(..., cfile='/tmp/_chk.pyc', doraise=True)` (том смонтирован `:ro`).

## 4. Архитектурные инварианты (нарушать запрещено)
- **Единый stdlib-слой `shared/mai_common/`.** Общая логика `backend` и `scraper` (`censorship`, `privacy_core`, `title_quality`, `naming_core`, `tls_ca`, `llm_budget_core`, `subject_normalizer`, `text_dedup`) живёт строго в `shared/mai_common/` (`PYTHONPATH=/app:/opt`, только stdlib; единственное опциональное — `certifi` в `tls_ca.py`). Обёртки `censorship.py` и `subject_normalizer.py` в `backend` и `scraper` обязаны сохранять побайтовый паритет SHA-256.
- **Чистые слои `routers → services → repositories` и `100%` `response_model` OpenAPI (`W5-02`).** Все 19 роутеров `backend/app/routers/*.py` — тонкие HTTP-контроллеры без прямых обращений к SQL/MinIO/Redis/Celery/Outbox (`0` AST-нарушений; SQL инкапсулирован в 18 модулях `backend/app/repositories/*_repo.py`, модули проекта `<= 650 L`). Все `99` `APIRoute` типизированы (`89` JSON с Pydantic v2 `response_model`, `10` non-JSON с явным `response_class` и `response_model=None`; охраняется `test_w5_02_architecture_and_contracts.py`).
- **Изоляция ML (`ml-service`) и запрет ML/`PyMuPDF` в `scraper`.** При заданном `ML_SERVICE_URL` процессы `backend`, `worker`, `worker-bulk` ходят в `ml-service:8090` по HTTP и не загружают `torch`/`sentence_transformers` в RAM. В `scraper` физически запрещены `torch`, `transformers`, `sentence_transformers`, `fitz`/`pymupdf` (`scraper/tests/test_no_ml_imports.py`), а для Redis/S3 используются официальные SDK `redis` и `minio`.
- **Least privilege и сетевая сегментация (`W1-05`, `W5-04`).** В `docker-compose.prod.yml` сети разделены на `edge-net`, `data-net` (`internal: true`) и `egress-net`, у 5 app-сервисов нет общего `env_file`, включены `read_only: true` и `cap_drop: ["ALL"]`. `bot` не получает DB/Redis/MinIO/DeepSeek/Scraper секретов (FSM и курсоры идут через `/internal/bot/state/{key}`); `backend` не получает `TELEGRAM_BOT_TOKEN` (TMA проверяется производным `TG_WEBAPP_DATA_SECRET`); `BOT_INGEST_TOKEN != SCRAPER_INGEST_TOKEN`.
- **LLM — только DeepSeek (`deepseek-flash`).** GigaChat полностью удалён. Бесплатные правила (`SubjectIndex`, `query_expansion.py`) отрабатывают до LLM. Фон и Vision работают под атомарным Lua-стоп-краном (`llm_budget:{date}:*`) и общим Redis circuit-breaker; живой `/search/ai` пишется в `live_*` и не блокируется фоновым лимитом.
- **Приватность, потоковая загрузка и бинарная редакция.** Входные файлы принимаются потоково через `SpooledUpload` (`SpooledTemporaryFile(2 MiB)`), проверяются по SHA-256 и 7-band dHash (`material_phashes.b0..b6`), пишутся в `quarantine-raw/` (`404` наружу) → `BinarySanitizer` → `clean/` + WebP-превью `preview/{fid}/p1..3.webp` + Outbox-удаление исходника. При `residual_pii` или сбое санитайзера — fail-closed карантин. Фамилии учёных защищены двухуровневым whitelist с приоритетом ПДн.
- **4-контурная цензура и изоляция карантина.** Форум, UGC, отзывы, жалобы, поиск, `/search/ai` и бот защищены до БД/кэша/LLM. Записи с `moderation_status != 'approved'` не утекают ни в один публичный API/RAG/OG/бот; логи маскируют ПДн (`safe_query_meta`, `safe_filename_meta`).
- **БД, Redis и надёжность:**
  - Никогда не держи открытую `AsyncSession`/транзакцию во время HTTP, LLM, MinIO, ML-инференса, SSE-стрима или Telethon; через `PgBouncer` работай со `statement_cache_size=0` (миграции Alembic — через `DATABASE_DIRECT_URL`).
  - Разделяй `redis` (`noeviction`, AOF: брокер/локи/лимиты/FSM) и `redis-cache` (`allkeys-lru`: `ai_answer:v6:*` и версии каталога) строго через `backend/app/redis_client.py`.
  - Задачи индексации и удаления объектов MinIO ставятся транзакционно через `outbox_events` (`services/outbox.py` + `worker_relay.py`).
  - Счётчики институтов едины через `services/material_scope.py` (`/tree == /structure == /materials`).
  - `materials.search_tsv` пересчитывается триггером `trg_materials_sync_search_tsv` (`content_text` ≤ `16 000` симв.).
  - Все файлы проекта — строго **UTF-8 без BOM и LF (`CR=0`)**; в `frontend/src/` — `strict: true`, `0` `: any`, `0` `console.*`, `0` внешних CDN/шрифтов.
- Профильные правила лежат в `.agents/rules/`, повторяемые процедуры — в `.agents/skills/`, локальные предохранители режима Turbo (`PreToolUse` / `PostToolUse`) — в `.agents/hooks.json` и `.agents/hooks/*.py`.
