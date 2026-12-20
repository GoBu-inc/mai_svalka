# mai_svalka (STUDENT DUMP) — паспорт проекта

## 1. Обязательный регламент документации (`docs/00_INDEX.md`)
- Каждую задачу начинай с чтения `docs/00_INDEX.md` и верхнего актуального среза `docs/05_CURRENT_STATE.md`, затем изучи затрагиваемый код.
- После завершения изменений обнови `docs/03_CHANGELOG.md`, `docs/05_CURRENT_STATE.md` и затронутые тематические доки (`01_ARCHITECTURE.md`, `02_MODULES_OVERVIEW.md`, `04_SCRAPER_SPEC.md`, `06_PROD_DEPLOY.md`) — фиксируй только **факты** (планы и идеи — в разделе «Следующие шаги»).
- В конце отчёта всегда прикладывай вывод `git status` и список созданных/изменённых файлов.
- Git строго read-only (`git status`, `git diff`, `git branch --show-current`); коммиты делает только пользователь.
- Локальный `.env` разрешено читать для проверки актуальных переменных, лимитов и подстановки `ADMIN_API_TOKEN` / `SCRAPER_INGEST_TOKEN` в локальных проверках и тестах; редактировать `.env` без просьбы пользователя, добавлять в Git и печатать значения секретов в отчётах запрещено. `.env.prod` и `*.session*` не читать и не редактировать.

## 2. Стек контейнеров и память (бюджет WSL: 7.6 GiB)
Все dev-порты привязаны строго к `127.0.0.1`, часовой пояс `TZ=Europe/Moscow`.

| Сервис | Порт (localhost) | Роль / очередь | Память |
|---|---|---|---|
| `db` | 5432 | PostgreSQL 16 + pgvector + ru_RU FTS (`Dockerfile.db`) | limit 768m |
| `redis` | 6379 | Celery broker/backend, кэш AI, rate-limit `rl:*`, бюджет LLM | limit 256m |
| `minio` | 9000 / 9001 | S3-хранилище (`pgsty/silo`, бакет `materials`) | limit 512m |
| `backend` | 8000 | FastAPI + локальные ML-модели (USER-bge-m3 + cross-encoder) | limit 1536m |
| `worker` | — | Celery `-Q high,celery` (живые загрузки/запросы пользователей) | limit 3072m |
| `worker-bulk` | — | Celery `-Q bulk --concurrency=1` (scraper, тяжёлый OCR, Vision, автохил) | limit 3g, 2 CPU |
| `frontend` | 5173 | React 18 + Vite 5 + Tailwind 3 (`/api/*` → `backend:8000`) | limit 512m |
| `bot` | — | Telegram-бот (aiogram 3), ходит в `http://backend:8000`, том `/staging` | limit 512m |
| `scraper` | 9100 | Лёгкий сборщик без ML (`python -u -m scraper scheduler`), bind `.state`/`seed` | limit 1536m |
| `tg_collector` | — | Профиль `tg` (`--profile tg`): Telethon read-only + `/staging`, без ML | limit 384m |

- **Кэш HuggingFace критичен:** `backend` и `worker`/`worker-bulk` используют общий внешний том **`mai_svalka_hf_cache`** (~2.1 ГБ моделей, `external: true`). **Запрещено** удалять `mai_svalka_hf_cache` и любые named volumes (`pgdata`, `miniodata`, `tg_staging`, `prod_*`), выполнять `docker compose down -v` или пересоздавать `backend`/`worker` без сохранения кэша (`docs/01_ARCHITECTURE.md` §4).

## 3. Применение правок в Docker
- Код смонтирован bind-mount'ами (`./backend:/app`, `./scraper:/app`, `./frontend:/app`): применяй правки через `docker compose restart <service>`, **не** пересобирай образ, если `Dockerfile` и зависимости не менялись.
- `docker compose restart` **не перечитывает** `.env` и `docker-compose.yml`: для подхвата env нужен `docker compose up -d --no-build <service>` (для `frontend` с `VITE_*` — `up -d --no-deps frontend`).
- Смоук `backend` проверяй по живому HTTP (`GET http://127.0.0.1:8000/health/ready`, `/openapi.json`, `tests.test_api_smoke`) — не импортируй `app.main` отдельным процессом (повторная загрузка PyTorch съест ~2 ГБ RAM).

## 4. Продуктовые и архитектурные инварианты
- **LLM — только DeepSeek (`deepseek-flash`).** `LLM_FALLBACK_PROVIDER=none`; GigaChat полностью отключён (legacy-функции — заглушки без сети). Бесплатные правила (`SubjectIndex`, эвристики) всегда отрабатывают ДО вызова LLM. Фоновые вызовы и Vision работают строго под дневным стоп-краном (`backend/app/llm_budget.py`, `scraper/scraper/ai/budget.py`, Redis `llm_budget:{YYYY-MM-DD}:*`, МСК); живой `/search/ai` стоп-краном не блокируется (свои лимиты `AI_RATE_*`).
- **Приватность (`anonymous-source`).** Студенческие материалы проходят строгую анонимизацию (`shared/mai_common/privacy_core.py`, обёртки `backend/app/services/privacy.py`, `scraper/scraper/privacy.py`, `scraper/scraper/pii_sanitizer.py`): ФИО/контакты/ники/шифры групп/ссылки на репо не попадают в публичные поля, файлы и `document_chunks`. При остаточных ПДн (`residual_pii`) воркер не индексирует чанки. Фамилии учёных защищены двухуровневым whitelist с жёстким приоритетом ПДн.
- **4-контурная цензура.** Единый stdlib-модуль `shared/mai_common/censorship.py` (побайтово идентичные тонкие обёртки `backend/app/services/censorship.py` и `scraper/scraper/censorship.py`) + `search_guard.py` защищают форум, UGC, отзывы, ИИ-поиск и бота до БД/кэша/LLM, с анти-обходом и нулём ложных срабатываний на обычной лексике.
- **Изоляция карантина (`moderation_status='approved'`).** Материалы/ветки/отзывы в `pending` и `rejected` никогда не утекают в публичный каталог, поиск, RAG (`document_chunks`), скачивание, дерево знаний, бота, избранное и OG-превью (`/og/*`).

## 5. Общие правила кода и БД
- Новые файлы — UTF-8 с окончаниями LF.
- **Единый stdlib-слой `shared/mai_common/`.** Общая логика `backend` и `scraper` (`censorship`, `privacy_core`, `title_quality`, `naming_core`, `tls_ca`, `llm_budget_core`) живёт строго в `shared/mai_common/` (монтируется как `/opt/mai_common:ro`, `PYTHONPATH=/app:/opt`). Внутри `shared/mai_common/` запрещены ML-зависимости и веб/БД-фреймворки (только чистый Python stdlib; единственное опциональное обращение — `try: import certifi` с stdlib-фолбэком в `tls_ca.py`). Не создавай расходящиеся локальные копии между `backend` и `scraper` — используй тонкие обёртки.
- Никогда не держи открытую сессию/транзакцию БД во время сетевых запросов (HTTP, LLM, MinIO, Telethon).
- Upsert'ы — через `INSERT ... ON CONFLICT` (для частичных уникальных индексов явно указывай `index_where`).
- Избегай N+1 (`selectinload` или SQL-агрегаты/CTE); тяжёлые выборки подтверждай индексами (`EXPLAIN`).
- Профильные правила по частям стека лежат в `.agents/rules/` (`backend.md`, `scraper.md`, `frontend.md`, `migrations_and_prod.md`, `testing_and_qa.md`), повторяемые процедуры — в `.agents/skills/` (`verify-stand`, `finish-task-docs`, `safe-docker-ops`).
