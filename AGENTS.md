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
Все dev-порты привязаны к `127.0.0.1`, часовой пояс `TZ=Europe/Moscow`.

| Сервис | Порт (localhost) | Роль / очередь | Лимит RAM |
|---|---|---|---|
| `db` | 5432 | PostgreSQL 16 + pgvector (`halfvec(1024)`) + `ru_RU` FTS (`Dockerfile.db`) | `768m` (prod `2g`) |
| `redis` | 6379 | Celery broker, AI-кэш v6, Lua rate-limit/LLM-бюджет (`192mb`, `volatile-lru`) | `256m` |
| `minio` | 9000 / 9001 | S3 (`pgsty/silo`, бакет `materials`: `quarantine-raw/`, `clean/`, `preview/`) | `512m` |
| `backend` | 8000 | FastAPI + `lifespan` + Outbox relay + ленивые ML (`ml_embed`, `ml_rerank`) | `1536m` |
| `worker` | — | Celery `-Q high,celery --concurrency=1` (живые загрузки, без `CrossEncoder`) | `3072m` |
| `worker-bulk` | — | Celery `-Q bulk --concurrency=1` (scraper, OCR, Vision, автохил; без `CrossEncoder`) | `3g`, `2 CPU` |
| `frontend` | 5173 | React 18 + Vite 7.3.8 + Tailwind 3 + lazy `pdfjs-dist` + `@fontsource/*` | `512m` |
| `bot` | — | aiogram 3 (HTTP-only к `backend:8000`, `BackendHttpStorage`, том `/staging`) | `512m` |
| `scraper` | 9100 | Лёгкий сборщик без ML и без `fitz`/`pymupdf` (`python -u -m scraper scheduler`) | `1536m` |
| `tg_collector` | — | Профиль `tg` (`--profile tg`): Telethon read-only + `/staging`, без ML | `384m` |

- **Внешний том `mai_svalka_hf_cache` (~2.1 ГБ, `external: true`) критичен.** Запрещены `docker compose down -v`, удаление любых named volumes (`mai_svalka_hf_cache`, `pgdata`, `miniodata`, `tg_staging`, `prod_*`) и пересборка тяжёлых образов без необходимости.

## 3. Применение правок в Docker
- Код смонтирован bind-mount'ами (`./backend:/app`, `./scraper:/app`, `./frontend:/app`, `./shared/mai_common:/opt/mai_common:ro`): применяй правки через `docker compose restart <service>`.
- Для подхвата изменений `docker-compose.yml`/env используй `docker compose up -d --no-build <service>` (`restart` не перечитывает env).
- Смоук `backend` проверяй через живой HTTP (`/health/ready`, `/openapi.json`, `tests.test_api_smoke`) — не импортируй `app.main` с ML в лишнем процессе.
- Синтаксис `/opt/mai_common` в контейнере проверяй через `py_compile.compile(..., cfile='/tmp/_chk.pyc', doraise=True)` (том смонтирован `:ro`).

## 4. Архитектурные инварианты (нарушать запрещено)
- **Единый stdlib-слой `shared/mai_common/`.** Общая логика `backend` и `scraper` (`censorship`, `privacy_core`, `title_quality`, `naming_core`, `tls_ca`, `llm_budget_core`, `subject_normalizer`, `text_dedup`) живёт строго в `shared/mai_common/` (`PYTHONPATH=/app:/opt`, только stdlib; единственное опциональное — `certifi` в `tls_ca.py`). Обёртки `censorship.py` и `subject_normalizer.py` в `backend` и `scraper` обязаны сохранять побайтовый паритет SHA-256.
- **Запрет ML и `PyMuPDF` в `scraper`.** В `scraper` запрещены `torch`, `transformers`, `sentence_transformers`, `fitz`/`pymupdf` (`scraper/tests/test_no_ml_imports.py`).
- **Least privilege (`docker-compose.prod.yml`, `W1-05`).** У 5 app-сервисов нет общего `env_file`. `bot` не получает DB/Redis/MinIO/DeepSeek/Scraper секретов (FSM и курсоры идут через `/internal/bot/state/{key}`); `backend` не получает `TELEGRAM_BOT_TOKEN` (TMA проверяется производным `TG_WEBAPP_DATA_SECRET`); `BOT_INGEST_TOKEN != SCRAPER_INGEST_TOKEN`.
- **LLM — только DeepSeek (`deepseek-flash`).** GigaChat полностью удалён. Бесплатные правила (`SubjectIndex`, `query_expansion.py`) отрабатывают до LLM. Фон и Vision работают под атомарным Lua-стоп-краном (`llm_budget:{date}:*`) и общим Redis circuit-breaker; живой `/search/ai` пишется в `live_*` и не блокируется фоновым лимитом.
- **Приватность и бинарная редакция.** Входные бинарники `anonymous-source`/UGC идут в `quarantine-raw/` (`404` наружу) → `BinarySanitizer` → `clean/` + WebP-превью `preview/{fid}/p1..3.webp` + Outbox-удаление исходника. При `residual_pii` или сбое санитайзера — fail-closed карантин. Фамилии учёных защищены двухуровневым whitelist с приоритетом ПДн.
- **4-контурная цензура и изоляция карантина.** Форум, UGC, отзывы, жалобы, поиск, `/search/ai` и бот защищены до БД/кэша/LLM. Записи с `moderation_status != 'approved'` не утекают ни в один публичный API/RAG/OG/бот.
- **БД и надёжность:**
  - Никогда не держи открытую `AsyncSession`/транзакцию во время HTTP, LLM, MinIO, ML-инференса, SSE-стрима или Telethon.
  - Задачи индексации и удаления объектов MinIO ставятся транзакционно через `outbox_events` (`services/outbox.py` + `worker_relay.py`).
  - Счётчики институтов едины через `services/material_scope.py` (`/tree == /structure == /materials`).
  - `materials.search_tsv` пересчитывается триггером `trg_materials_sync_search_tsv` (`content_text` ≤ `16 000` симв.).
  - Все файлы проекта — строго **UTF-8 без BOM и LF (`CR=0`)**; в `frontend/src/` — `strict: true`, `0` `: any`, `0` `console.*`, `0` внешних CDN/шрифтов.
- Профильные правила лежат в `.agents/rules/`, повторяемые процедуры — в `.agents/skills/`.