# Индекс аудита 1A: Backend, безопасность, инфраструктура, ML-сервис и стресс-тестирование

Дата проведения: **2026-12-26** · Срез стенда: `Alembic head a6b7c8d9e011` (`12/12` dev-контейнеров `Up`)  
Объём кода в охвате: **`258 / 258` файлов (`100%`, `0` пропущенных)** · Итого находок: **`85`** (`0` P0, `17` P1, `42` P2, `26` P3).

---

## 1. Общая сводка и покрытие файлов (`00_FILE_COVERAGE.md`)

| Поток | Отчёт | Охват файлов | Статус |
|---|---|---|---|
| **Поток 1** — Роутеры, схемы, конфиг и авторизация | `01_code_routers_schemas_auth.md` | `31 / 31` (`100%`) | Завершён |
| **Поток 2A** — Модели, БД, миграции и репозитории | `02_code_services_repos_models.md` | `60 / 60` (`100%`) | Завершён |
| **Поток 2B** — Сервисы, `shared/mai_common` и `eval`-скрипты | `02_code_services_repos_models.md` | `73 / 73` (`100%`) | Завершён |
| **Поток 2C** — Воркеры, LLM/ML-клиенты, seeds и `bot_routers` | `02_code_services_repos_models.md` | `61 / 61` (`100%`) | Завершён |
| **Поток 3** — ML-сервис, инфраструктура, Docker/Caddy и CI | `03_code_ml_infra_ci.md` | `33 / 33` (`100%`) | Завершён |
| **Поток 4** — Живой пентест безопасности (`:8000`, `:5173`) | `04_pentest_security.md` | Интеграционный контур | Завершён |
| **Поток 5** — Стресс-тест, гонки и `EXPLAIN (ANALYZE, BUFFERS)` | `05_stress_concurrency_db.md` | Интеграционный контур | Завершён |
| **Итого** | — | **`258 / 258` (`100%`)** | **`[x] = 258`, `[ ] = 0`** |

---

## 2. Сводная таблица находок по критичности и потокам

| Файл отчёта | Префикс ID | `P0` | `P1` | `P2` | `P3` | Всего |
|---|---|---:|---:|---:|---:|---:|
| `01_code_routers_schemas_auth.md` | `API-*` | 0 | 4 | 7 | 1 | **12** |
| `02_code_services_repos_models.md` | `CORE-*` | 0 | 9 | 20 | 17 | **46** |
| `03_code_ml_infra_ci.md` | `INF-*` | 0 | 2 | 6 | 5 | **13** |
| `04_pentest_security.md` | `PEN-*` | 0 | 0 | 4 | 2 | **6** |
| `05_stress_concurrency_db.md` | `STR-*` | 0 | 2 | 5 | 1 | **8** |
| **Итого по аудиту 1A** | — | **0** | **17** | **42** | **26** | **85** |

*Примечание по безопасности (Поток 4):* критические инварианты аутентификации (админ/инжест/бот при явных токенах, изоляция карантина `pending`/`rejected`/`quarantine-raw/`, защита от IDOR по `user_reports.attachment_key` и `legacy_storage_key`, подпись `X-TG-User-Id`/`tg_verified`/TMA `initData`, блокировка `.svg`/`.html`, fail-closed `BinarySanitizer`, `HTTP 451 takedown_hashes`, атомарность PoW/NAT rate-limit) на живом стенде устояли (`0` P0, `0` P1 в пентесте).

---

## 3. Сводная таблица стресс-теста, гонок и БД (`05_stress_concurrency_db.md`)

### 3.1. Read Spike (`10 → 40 → 80` параллельных клиентов, 12 публичных эндпоинтов)

| Ступень | Запросов | RPS | `p50`, мс | `p95`, мс | `p99`, мс | Ошибки (`429`/`5xx`) | Пик `backend` CPU / RAM | Пик `db` CPU / RAM | `minio` RAM | `db` `idle in tx` |
|---:|---:|---:|---:|---:|---:|---|---|---|---:|---:|
| **`c = 10`** (30.2 с) | 1 199 | 39.66 | 174.64 | 650.74 | 1 131.42 | `0 / 0` (`0%`) | `101.53%` / `196.4 MiB` | `63.31%` / `572.7 MiB` | `329.0 MiB` (`85.7%`) | 6 |
| **`c = 40`** (30.7 с) | 1 363 | 44.37 | 749.10 | 2 115.99 | 2 966.01 | `0 / 0` (`0%`) | `98.96%` / `209.4 MiB` | `24.07%` / `610.6 MiB` | `325.0 MiB` (`84.6%`) | 12 |
| **`c = 80`** (31.1 с) | 1 376 | 44.19 | 1 449.85 | 4 729.79 | 6 834.78 | `0 / 0` (`0%`) | `99.01%` / `209.6 MiB` | `43.17%` / `633.5 MiB` | `325.2 MiB` (`84.7%`) | 14 |

- **Потолок `backend`:** однопоточный `uvicorn` упирается в `~100%` 1 CPU-ядра уже при `c=10` (плато `~44 RPS`), `GET /teachers/{id}` тормозит event loop синхронной regex-санитизацией 20 отзывов (`p50 = 461.45 мс` при `c=10`), а `AsyncSession` держит до **14** соединений PgBouncer в `idle in transaction` (`[STR-001]`).
- **Пик RAM БД и MinIO:** `minio` до `329.0 MiB / 384 MiB` (`85.7%`), `db` до `636.4 MiB / 768 MiB` (`82.9%`, с учётом `GET /search`); `OOMKilled` и рестартов не было (`[STR-007]`).

### 3.2. Streaming PDF и гонки (Concurrency Races, `0¥` DeepSeek)

| Испытание | Нагрузка / сценарий | Статусы | Фактический результат и инварианты |
|---|---|---|---|
| **25 PDF streaming + 13 abort** | `material_id=1078` (`46.73 MiB`): 13 обрывов на `64 КБ`, 12 полных | `25 × 200` (`0` ошибок) | Общее время `3.78 с`; RSS `backend` `214.4 → 218.0 MiB`, сокетов `0`, утечек нет. **`downloads` вырос `0 → 25` вместо `12`** (`[STR-002]`) |
| **20 parallel votes (1 user)** | 20× `POST /materials/812/vote` (`10×+1`, `10×-1`) | `20 × 200` | `votes` строк = `1`, `SUM(value) = -1`, `materials.score = -1` (строго сходится) |
| **20 parallel votes (20 users)** | 20× `POST /materials/812/vote` (`15×+1`, `5×-1`) | `20 × 200` | `votes` строк = `20`, `SUM(value) = 10`, `materials.score = 10` (строго сходится) |
| **15 parallel ingest** | 15× `POST /internal/ingest/material` (одинаковый `.doc`, `8 200 B`) | `15 × 200` | `1` победитель (`files_saved=1`), `14` проигравших (`files_saved=0`, `duplicate=false` — `[STR-008]`), `1` строка в БД, `1` объект в MinIO (`0` сирот) |
| **15 parallel `GET /search`** | 15 семантических запросов + разные XFF (FTS+trigram) | `15 × 200` | `elapsed = 0.245 с`, `p50 = 164.15 мс`, `p95 = 188.33 мс`, `p99 = 192.85 мс` |
| **15 parallel `ml-service /embed`** | `onnx_int8`, `ML_MAX_CONCURRENT=2`, `dim=1024` | `15 × 200` | `elapsed = 0.630 с`, `p50 = 422.66 мс`, `p95 = 580.55 мс`, `p99 = 613.76 мс`, `0` ошибок `503`, RAM `1.415 / 2.5 GiB` (`56.6%`) |

### 3.3. Ключевые выводы `EXPLAIN (ANALYZE, BUFFERS)` на живой БД

- **Гибридный поиск `document_chunks` (`[STR-003]`):**
  - Без фильтров (`NO_SCOPE`, `fts_q='физика'`): **`395.59 мс`**, `7 435` буферов (`shared hit=5980 read=1455`) — `text_matches` читает и сортирует все `7 220` чанков (`225.05 мс`) ради `LIMIT 40`, HNSW читает `539` блоков с диска (`149.89 мс`).
  - Со скоупом (`WITH_SCOPE`, `inst=8, subj=7, lecture`): **`170.27 мс`**, `5 663` буфера (`hit=4903 read=760`) — фильтр `material_id IN (SELECT id FROM scope)` полностью отключает индекс HNSW `ix_chunks_embedding_hv`, вызывая brute-force `Sort` по `1 011` `halfvec(1024)`-векторам (`150.96 мс`).
- **Каталог `GET /materials` (`[STR-004]`):** `sort=score` вызывает **`Seq Scan on materials`** (`4.89 мс`, `1 112` буф.); фильтрация по `institute_id=8` дважды пересчитывает `material_applicability` для `DATA` и `COUNT(*)` (`9.53 мс`, **`11 562` буферов**).
- **Дерево знаний `/tree` (`[STR-005]`):** `SCOPED_MATERIALS_CTE` делает `Seq Scan on materials` (`1 106` буф.), а `_institute_subjects_sql(inst=8)` материализует все `4 531` связей по всем 13 институтам (`20.50 мс`, `4 502` буф.).
- **Обслуживание и статистика (`[STR-006]`):** у `document_chunks` (`71 961` строк, `n_live_tup=10`!), `teachers`, `teacher_reviews`, `subjects` `last_analyze = NULL` и `last_autoanalyze = NULL`; накоплено **`19+ MB`** неиспользуемых индексов с `idx_scan = 0` (`ix_sps_embed_hnsw` `17 MB`, `ix_articles_tsv` `2.48 MB` и др.).

---

## 4. Топ-приоритеты исправления (все `17` P1 + критичные P2)

### Домен 1: Сессии БД, транзакционная гигиена и конкурентность
1. **`[STR-001]` [P1]** Многоворкерный `uvicorn` (`BACKEND_WORKERS >= 2` в рамках RAM-бюджета), вынос/оптимизация regex-санитизации 20 отзывов в `GET /teachers/{id}` и закрытие `AsyncSession` до сериализации.
2. **`[CORE-001]` [P1]** Атомарный `SELECT ... FOR UPDATE` / пересчёт статистики отзывов в `teachers_repo.py` без двойного `UPDATE` и race condition.
3. **`[CORE-002]` [P1], `[CORE-102]` [P1]** Убрать сетевые вызовы `MinIO` (`stat_object` и др.) и вложенный `SessionLocal()` из открытых write-транзакций (`reports_repo.py`, `reports_service.triage_report`).
4. **`[CORE-101]` [P1]** Устранить преждевременный `commit()` внутри `FOR UPDATE SKIP LOCKED` в `discovery_autopilot.py` и `source_commands.py`.
5. **`[CORE-203]` [P1]** Заменить синхронный Redis и файловый `flock` на неблокирующий async I/O внутри async-цепочки `/search/ai` (`llm_client.py`, `llm_budget.py`).
6. **`[CORE-104]` [P2], `[CORE-008]` [P2], `[INF-004]` [P3]** Вынести HTTP/Redis/file I/O за пределы `AsyncSession` в `alerts_service.py`; обеспечить рабочий `statement_timeout` через PgBouncer.

### Домен 2: Публичный API, TMA-авторизация, rate-limit и валидация ввода
1. **`[API-001]` [P1]** Исправить `await get_async_redis()` в `bot_state_repo.py` (возвращает корутину/объект синхронно или требует правильного клиента из `redis_client.py`), иначе `/internal/bot/state/{key}` возвращает `HTTP 500`.
2. **`[API-004]` [P1]** Согласовать `SameSite` для `tg_verified` и `anon_token` в `POST /auth/telegram-webapp` (`SameSite=None; Secure` в HTTPS/TMA, как у `anon_token`), чтобы cookie не отбрасывался iframe Telegram Mini App.
3. **`[API-002]` [P1]** Валидировать `ipaddress.ip_address()` в `client_ip()` (`rate_limit.py`) и игнорировать невалидные `X-Forwarded-For`, исключив засорение Redis/памяти произвольными строками.
4. **`[API-003]` [P1]** Добавить rate-limit и PoW на write-ручки `/me/profile`, `/me/favorites`, `/me/upload-prefs`, `/auth/telegram-webapp` и скорректировать `votes` лимиты.
5. **`[PEN-001]` [P2], `[API-006]` [P2], `[PEN-002]` [P2], `[API-007]` [P2]** Поставить верхнюю границу `le=2_147_483_647` на все int32 path/query/body-параметры, отбрасывать одинокие UTF-16 суррогаты (`\ud800`–`\udfff`) и `\x00` на уровне базового middleware/`NulSafeModel` до БД/HMAC.
6. **`[API-005]` [P2], `[CORE-003]` [P2], `[PEN-003]` [P2]** Применить `_escape_like(..., escape="\\")` в `directory_repo.py` (`list_departments`, `list_teachers_directory`) и `teachers_repo.py`; задать `max_length` строковым query-параметрам.
7. **`[API-008]` [P2], `[API-009]` [P2], `[API-010]` [P2], `[API-011]` [P2], `[PEN-004]` [P2]** Закрыть обход квоты `/search/ai` без cookie и списание до валидации; сделать `resolve_hmac_secret()` строго fail-closed в prod; унифицировать `require_admin`/`is_admin_token`; не буферизовать 10–100 МБ в RAM до лимитов/потока; разделить токены `bot`/`scraper`/`metrics` в `.env`.

### Домен 3: Приватность ПДн, цензура и бинарная санитизация
1. **`[CORE-103]` [P1]** Убрать обход обезличивания ПДн и детектора `residual_pii` на строках, начинающихся с маркера преподавателя (`_TEACHER_LINE_RE` в `shared/mai_common/privacy_core.py`) — маркер преподавателя не должен отключать проверку ПДн студентов/телефонов/почт/групп в остальной части строки.
2. **`[CORE-105]` [P2]** Перекрыть обход фильтра ссылок голыми гомоглифными доменами в `shared/mai_common/censorship.py`.
3. **`[CORE-106]` [P2]** Закрыть пробелы санитизации и `residual_pii` в `BinarySanitizer` для OOXML (XLSX заголовки/колонтитулы/рисунки, DOCX диаграммы/графики, SVG в `/media/`).
4. **`[CORE-107]` [P2], `[CORE-220]` [P2], `[CORE-221]` [P2]** Ограничить пиковую память при сборке фотоальбомов в `ugc_pipeline`/`ugc_photos`; обработать коллизию `UniqueViolation` в `mask_chunks`; переключить `_invalidate_ai_cache` в `quarantine_w0_01_pii.py` на `redis-cache`.

### Домен 4: Воркеры, Outbox, бот и ML-инференс
1. **`[CORE-201]` [P1]** Восстановить идемпотентность Celery retry в `worker_pipeline.py` / `worker_sanitization.py` после переноса файла из `quarantine-raw/` в `clean/`.
2. **`[CORE-202]` [P1]** Считать `MLServiceError` транзиентной ошибкой с ретраем в `worker_helpers.py` и не коммитить `moderation_status='approved'` до успешного расчёта эмбеддингов в `worker_indexing.py`.
3. **`[CORE-211]` [P1]** Передать `trust_env=False` в `httpx.AsyncClient` внутри `BackendHttpStorage` (`bot_routers/storage.py`), чтобы внутренние запросы FSM бота не уходили через внешний HTTP-прокси.
4. **`[INF-005]` [P1], `[INF-006]` [P2]** Ввести лимиты длины текста в `ml_service/schemas.py` и runtime-ограничение `max_seq_length` (вместо 8192) в `ml_service/backends.py`; объединить lock'и экспорта ONNX и разнести таймауты клиента/сервера.
5. **`[CORE-204]` [P2], `[CORE-205]` [P2], `[CORE-212]` [P2], `[CORE-213]` [P2], `[CORE-214]` [P2]** Проверять `locked_by` в фазе 3 `worker_relay.py`; обрабатывать `json.JSONDecodeError` и пустой стрим в `llm_client.py`; ограничить `_LOCAL_FALLBACK` в боте; починить `split_html_safe` и `fsm_cancel`.

### Домен 5: Производительность БД, планы запросов и инфраструктура / CI
1. **`[STR-003]` [P1]** Оптимизировать гибридный поиск `document_chunks` (`chunk_filters.py`): исключить чтение/сортировку 7 220 строк в `text_matches` до отсечения и решить проблему отключения HNSW при наличии скоупа (постфильтр / `pgvector` iterative scan / партиционированный или индексный план).
2. **`[STR-004]` [P2], `[STR-005]` [P2], `[STR-006]` [P2], `[STR-007]` [P2]** Добавить частичные индексы под `sort=score`/`downloads`, устранить двойной расчёт `material_applicability` и непараметризованный `SCOPED_MATERIALS_CTE`, прогнать `ANALYZE`, зачистить `19+ MB` неиспользуемых индексов и пересмотреть запас RAM у `minio`/`db`.
3. **`[INF-001]` [P1], `[INF-002]` [P2], `[INF-003]` [P2], `[INF-007]` [P2], `[INF-008]` [P2], `[INF-009]` [P2]** Починить healthcheck `proxy` при доменном `SITE_ADDRESS`, закрыть обход `@blocked` со trailing slash (`/api/metrics/`), исправить экранирование пароля в `pgbouncer/entrypoint.sh`, убрать `uid=0` и CLI-пароли Redis в `docker-compose.prod.yml`, перевести CI-сканы из fail-open в блокирующие и починить `scripts/restore.sh`.
4. **`[CORE-004]`..`[CORE-007]` [P2]** Синхронизировать ORM с живой БД, добавить `CHECK`-ограничения, исправить `downgrade()` миграций и использовать `CONCURRENTLY` для тяжёлых индексов.

---

## 5. Пробелы тестового покрытия (`backend/tests/**`)

Выборочный аудит **`75` тестовых файлов** `backend/tests/test_*.py` и `.github/workflows/ci.yml` выявил системные причины, по которым найденные P1/P2-дефекты не блокировались автотестами:

1. **Изоляция моками без вызова реального кода (`API-001`, `CORE-211`, `CORE-201/202`):**
   - `test_w4_04_bot_hardening.py` проверяет только валидацию ключа `bot_state._validate_key()` и fallback-режим `BackendHttpStorage` в памяти (без HTTP к `/internal/bot/state/{key}` и без проверки `trust_env=False`). `test_w5_04_observability_and_hardening.py` подменяет `bot_state_get`/`bot_state_put` на `AsyncMock`. Ни один тест не вызывает `bot_state_repo.py`, где падает `await get_async_redis()` (`API-001`).
   - `test_w1_04_outbox_and_worker.py` тестирует `storage.remove_strict` с моками `S3Error`, но не прогоняет повторную задачу Celery (`worker_pipeline` → `worker_sanitization`) после удаления исходника из `quarantine-raw/` (`CORE-201`) и не проверяет ретрай при `MLServiceError` (`CORE-202`).
2. **Закрепление ошибочного поведения ассертом (`API-004`) и оптимистичные входные данные (`API-002`, `API-003`):**
   - `test_a3_nat_ratelimit_and_pow.py` при проверке `POST /auth/telegram-webapp` явно утверждает `assert "httponly" in tg_hdr and "samesite=lax" in tg_hdr`, закрепив несовместимость `SameSite=Lax` для `tg_verified` с `SameSite=None` для `anon_token` в iframe TMA (`API-004`).
   - Для `client_ip()` (`API-002`) проверяются только валидные IP в `X-Forwarded-For`, а для write-ручек профиля/избранного/`upload-prefs`/`telegram-webapp` отсутствуют тесты rate-limit и PoW (`API-003`).
3. **Узкие юнит-кейсы без проверки пограничных условий (`CORE-103`, `INF-005`):**
   - `test_privacy.py` (`check_teacher_lines_survive`) проверяет лишь чистые строки вида `"Проверил: доц. Петров П.П.\nПреподаватель: Сидоров С.С."`, не тестируя гибридные строки с маркером преподавателя и студентческими ПДн (`CORE-103`).
   - `test_ml_onnx_parity.py` проверяет косинусное сходство на 20 коротких запросах (и в CI запускается с `SKIP_LIVE_ML=1`), но не проверяет пределы длины текста и `max_seq_length=8192` в `ml_service` (`INF-005`).
4. **Проверка конфигов подстроками вместо семантики (`INF-001`, `INF-002`, `INF-003`):**
   - `test_w5_04_observability_and_hardening.py` проверяет `deploy/Caddyfile` и `docker-compose.prod.yml` простым поиском подстрок (`"/metrics"`, `"dial_timeout 5s"`), пропуская падение healthcheck с доменным `SITE_ADDRESS` (`INF-001`) и обход `@blocked` через `/api/metrics/` (`INF-002`). Для `deploy/pgbouncer/entrypoint.sh` тестов нет вообще (`INF-003`).
5. **Отсутствие тестов на транзакционные границы I/O (`CORE-101`, `CORE-102`, `CORE-002`):**
   - `test_w0_04_async_and_sessions.py` тестирует `idle in transaction` только в `run_auto_decide`, `GET /search/ai` и `download` / `ingest`, оставляя вне проверки `source_commands` / approve-ветку `discovery_autopilot` (`CORE-101`) и `reports_service.triage_report` с `MinIO.stat_object` / вложенным `SessionLocal()` (`CORE-102`, `CORE-002`). Тест `test_reports.py` проверяет бизнес-результат триажа, но не отслеживает время удержания транзакции и пул соединений.
6. **Полное отсутствие boundary/fuzz-тестов и отключённые live-проверки в CI (`PEN-001`, `PEN-002`, `INF-008`, `STR-001`, `STR-003`):**
   - В `backend/tests/**` **0** тестов на переполнение `int32` (`2147483647` / `2147483648` → `PEN-001`) и **0** тестов на одинокие UTF-16 суррогаты (`\ud800`–`\udfff` → `PEN-002`).
   - В `.github/workflows/ci.yml` live-проверки в 6 сьютах (`test_a2`, `test_a3`, `test_b1`, `test_b2`, `test_b4`, `test_b5`) отключены флагом `SKIP_LIVE_DB=1`; `pip-audit` запускается с `|| true` и только на `scraper`, `trivy` имеет `exit-code: "0"`, а `alembic downgrade` не проверяется (`INF-008`). Также нет регрессионных тестов производительности и планов `EXPLAIN` (`STR-001`, `STR-003`).

---

## 6. Полная матрица всех находок (`85 / 85`)

| ID | Крит. | Отчёт | Краткий заголовок | Локация |
|---|---|---|---|---|
| `API-001` | `P1` | `01` | Нерабочий `await get_async_redis()` в `bot_state_repo.py` ломает `/internal/bot/state/{key}` (HTTP 500) | `backend/app/routers/bot_state.py:L42-L77`, `backend/app/repositories/bot_state_repo.py:L11-L34`, `backend/app/redis_client.py:L42-L72`, `backend/app/bot_routers/storage.py:L67-L153` |
| `API-002` | `P1` | `01` | Отсутствие валидации IP в `client_ip()` позволяет подменять ключ IP через `X-Forwarded-For` и засорять Redis/память | `backend/app/services/rate_limit.py:L423-L468`, `backend/app/services/tg_identity.py:L364-L426`, rate-limited роутеры |
| `API-003` | `P1` | `01` | Отсутствуют rate-limit и PoW на write-ручках профиля, избранного, `upload-prefs` и `/auth/telegram-webapp` (DoS БД и накрутка `anonymous_users`) | `backend/app/routers/profile.py:L88-L217`, `backend/app/routers/autocomplete.py:L157-L185`, `backend/app/routers/auth.py:L49-L110`, `backend/app/routers/votes.py:L16-L49` |
| `API-004` | `P1` | `01` | Несовместимость `SameSite` cookie `tg_verified` (`lax`) и `anon_token` (`none`) в Telegram Mini App | `backend/app/routers/auth.py:L87-L108` (`auth_telegram_webapp`) |
| `API-005` | `P2` | `01` | Неэкранированные `LIKE`/`ILIKE`-маски в `/directory/departments` и `/directory/teachers` и отсутствие `max_length` на строковых query-параметрах | `backend/app/routers/directory.py:L24-L116`, `backend/app/repositories/directory_repo.py:L26-L38, L126-L156`, `search.py`, `teachers.py`, `structure.py`, `tree.py` |
| `API-006` | `P2` | `01` | Отсутствие rate-limit на тяжёлых публичных GET-ручках и отсутствие верхней границы `page`/`offset` (риск `OFFSET` DoS и `bigint out of range` 500) | `teachers.py:L66-L110`, `materials.py:L255-L315`, `search.py:L26-L36`, `tree.py:L54-L243`, `directory.py:L45-L116`, `threads.py:L55-L69`, `admin_ops.py`, `admin_takedowns.py`, `moderation.py` |
| `API-007` | `P2` | `01` | NUL-байты (`\x00`) в path-параметре `/materials/download/{key:path}` и в `Form`/JSON-полях вызывают HTTP 500 (PostgreSQL UTF-8 0x00 DataError) | `backend/app/main.py:L113-L122`, `materials.py:L166-L197, L469-L488`, `ugc.py:L122-L203`, `ugc_pipeline.py:L377-L382`, `materials_service.py:L402-L406`, `schemas_api.py:L364-L388` |
| `API-008` | `P2` | `01` | Обход per-token квоты `/search/ai` при отсутствии cookie `anon_token` и сжигание лимита до валидации `material_type` | `backend/app/routers/search.py:L119-L209`, `backend/app/services/rate_limit.py:L213-L223` |
| `API-009` | `P2` | `01` | `resolve_hmac_secret()` в `tg_identity.py` не fail-closed в `prod` и откатывается к захардкоженному `_DEV_HMAC_FALLBACK` | `backend/app/services/tg_identity.py:L97-L125`, `auth.py:L73`, `app/auth.py:L115`, `upload_prefs.py:L25` |
| `API-010` | `P2` | `01` | Несогласованность проверок токенов `require_admin` vs `is_admin_token` (отсутствие `.strip()` и дефолт-проверки) | `backend/app/deps.py:L34-L43, L67-L70` |
| `API-011` | `P2` | `01` | Буферизация до 10 МБ в RAM до проверки rate-limit в `POST /reports` и до 100 МБ целиком в RAM в `upgrade_material_original` | `backend/app/routers/reports.py:L80-L176`, `backend/app/routers/ingest.py:L48-L60, L391` |
| `API-012` | `P3` | `01` | Расхождения схем, валидаций и контрактов (`MaterialListOut` vs TS `MaterialListItem`, `SubjectNodeOut`, `limit` в `refresh-missing`, `inline` PDF sniffing) | `schemas.py:L81-L98` vs `frontend/src/api/types.ts:L31-L48`, `tree.py:L67-L68`, `materials.py:L418-L426`, `ingest.py:L443-L457`, `scraper_admin.py:L385-L386`, `admin_ops.py`, `admin_takedowns.py`, `reports.py` |
| `CORE-001` | `P1` | `02` | Гонка (race condition) при пересчёте статистики отзывов и двойной UPDATE `teachers` | `backend/app/repositories/teachers_repo.py:L259-L311` |
| `CORE-002` | `P1` | `02` | Удержание открытой транзакции БД вокруг сетевых вызовов MinIO и открытие вложенной сессии | `backend/app/repositories/reports_repo.py:L42-L53`, `backend/app/services/reports_service.py:L443-L515, L698-L710` |
| `CORE-003` | `P2` | `02` | Неэкранированные `LIKE`/`ILIKE` шаблоны в фильтрах справочников и карточки преподавателя | `backend/app/repositories/directory_repo.py:L32-L34, L141-L150`; `backend/app/repositories/teachers_repo.py:L196-L200` |
| `CORE-004` | `P2` | `02` | Сломанный `downgrade()` в миграции `71fd826c9ab9` и необработанные сужения типов в `3e56f369acad` и `f1d62a9a0dd0` | `backend/alembic/versions/71fd826c9ab9_*.py:L22-L34`, `3e56f369acad_*.py:L197-L211`, `f1d62a9a0dd0_*.py:L22-L35` |
| `CORE-005` | `P2` | `02` | Отсутствующие `CHECK`-ограничения целостности для `votes.value` и `anon_favorites.entity_type` | `backend/app/models.py:L278-L286`, `c842e970289a_initial.py:L74-L81`, `models_knowledge.py:L492-L509`, `f3a7c1d9e5b2_*.py:L196-L214` |
| `CORE-006` | `P2` | `02` | Рассинхрон деклараций ORM (`models.py`, `models_knowledge.py`) и живой схемы PostgreSQL | `backend/app/models.py:L69, L113-L234, L288-L321, L438-L497`, `backend/app/models_knowledge.py:L166-L185, L312-L347, L365-L398` |
| `CORE-007` | `P2` | `02` | Построение тяжёлых индексов без `CONCURRENTLY` внутри транзакционных миграций | `backend/alembic/versions/d3e4f5a6b708_*.py:L88-L115`, `a4c4e7f0b504_*.py:L111-L122`, `e9a4b6c2f1d3_*.py:L40-L43`, `e2b8c4d7f9a1_*.py:L24-L31` |
| `CORE-008` | `P2` | `02` | Игнорирование `DB_STATEMENT_TIMEOUT_MS` в режиме PgBouncer и флага `DB_USE_PGBOUNCER` в `alembic/env.py` | `backend/app/db.py:L17-L29` (`build_async_connect_args`); `backend/alembic/env.py:L49-L54` |
| `CORE-009` | `P3` | `02` | Загрузка не-approved постов (`pending`/`rejected`) при выборке треда в `forum_repo.py` и `og_repo.py` | `backend/app/repositories/forum_repo.py:L45-L51`; `backend/app/repositories/og_repo.py:L62-L68` |
| `CORE-010` | `P3` | `02` | Передача naive `datetime.now()` в колонку `timestamptz` (`threads.updated_at`) | `backend/app/repositories/forum_repo.py:L88` (`create_post`) |
| `CORE-011` | `P3` | `02` | Ранний возврат без `rollback()` после захвата блокировок (`admin_ops_repo.py`, `moderation_repo.py`) | `backend/app/repositories/admin_ops_repo.py:L92-L120`; `backend/app/repositories/moderation_repo.py:L54-L60, L69-L75` |
| `CORE-012` | `P3` | `02` | Неоптимальные запросы: двойной `COUNT(*)`, глубокий `OFFSET`, многократные CTE и full-scan `takedown_hashes` | `materials_repo.py:L255, L313`, `search_repo.py:L135-L136`, `structure_repo.py:L319-L339`, `admin_ops_repo.py:L39-L73`, `scraper_admin_repo.py:L140-L185`, `takedown_repo.py:L109-L116` |
| `CORE-013` | `P3` | `02` | Нарушение инварианта окончаний строк LF (`CR=0`) в `alembic/script.py.mako` и 17 миграциях | `backend/alembic/script.py.mako` и 17 файлов `backend/alembic/versions/*.py` |
| `CORE-101` | `P1` | `02` | Нарушение транзакционных границ и преждевременный `commit()` внутри `FOR UPDATE SKIP LOCKED` в `discovery_autopilot` / `source_commands` | `backend/app/services/discovery_autopilot.py:L431-L462, L566-L625, L938-L972, L1076-L1143`, `backend/app/services/source_commands.py:L911-L1111` |
| `CORE-102` | `P1` | `02` | Вложенный `SessionLocal()` и сетевые вызовы `MinIO.stat_object` внутри открытой write-транзакции `reports_service.triage_report` | `backend/app/services/reports_service.py:L601-L669, L761-L793` |
| `CORE-103` | `P1` | `02` | Обход обезличивания ПДн и детектора `residual_pii` на строках, начинающихся с маркера преподавателя (`_TEACHER_LINE_RE`) | `shared/mai_common/privacy_core.py:L207-L211, L873-L882, L898-L903, L1113-L1126, L1228-L1238` |
| `CORE-104` | `P2` | `02` | HTTP-запрос и синхронный Redis/файл I/O внутри открытой транзакции `AsyncSession` в `alerts_service.collect_alerts_status` | `backend/app/services/alerts_service.py:L18-L71` |
| `CORE-105` | `P2` | `02` | Обход фильтра ссылок голыми гомоглифными доменами в `shared/mai_common/censorship.py` | `shared/mai_common/censorship.py:L793-L797, L933-L965` |
| `CORE-106` | `P2` | `02` | Пробелы в санитизации и `residual_pii`-проверке OOXML в `BinarySanitizer` (XLSX заголовки/колонтитулы/рисунки, DOCX диаграммы/графики, SVG в `/media/`) | `backend/app/services/binary_sanitizer.py:L1477-L1522, L1586-L1657` |
| `CORE-107` | `P2` | `02` | Пиковое удержание в RAM до 40 полноразмерных фотоальбомов в `ugc_pipeline` + `ugc_photos.build_pdf` | `backend/app/services/ugc_pipeline.py:L290-L320`, `backend/app/services/ugc_photos.py:L92-L128` |
| `CORE-108` | `P3` | `02` | Дублирование ключей кэша `/search/ai` для синонимичного запроса на холодном старте процесса | `backend/app/services/ai_search_service.py:L522-L526, L253-L263` |
| `CORE-201` | `P1` | `02` | Потеря идемпотентности и ложный `failed` при Celery retry после санитизации (`quarantine-raw/`) | `backend/app/worker_pipeline.py:L138-L162`, `backend/app/worker_sanitization.py:L231-L285` |
| `CORE-202` | `P1` | `02` | `MLServiceError` не считается транзиентной ошибкой, а `moderation_status='approved'` коммитится до расчёта эмбеддингов | `backend/app/worker_helpers.py:L157-L190`, `backend/app/worker_indexing.py:L217-L375` |
| `CORE-203` | `P1` | `02` | Синхронный блокирующий Redis и файловый `flock` вызываются внутри `async` LLM-цепочки (`/search/ai`) | `backend/app/llm_client.py:L157-L168, L222-L226, L320-L324, L553-L601, L695-L740`, `backend/app/llm_budget.py:L55-L68, L189-L208` |
| `CORE-204` | `P2` | `02` | Outbox relay в фазе 3 не проверяет `locked_by`, допуская гонку при истечении `claim_timeout` | `backend/app/worker_relay.py:L46-L112, L372-L383, L436-L447` |
| `CORE-205` | `P2` | `02` | Необработанный `json.JSONDecodeError` в ответах DeepSeek и ложный учёт `live_calls` при пустом стриме | `backend/app/llm_client.py:L218-L235, L317-L335, L405-L417, L496-L508` |
| `CORE-206` | `P2` | `02` | Отсутствует валидация типа JSON в `extract_metadata_from_text` и диапазона `course` в `extract_metadata_sync` | `backend/app/rag_prompts.py:L302-L313, L354-L367` |
| `CORE-207` | `P3` | `02` | Дублирующее определение функции `chat_stream` в `llm_client.py` | `backend/app/llm_client.py:L744-L789, L829-L872` |
| `CORE-208` | `P3` | `02` | Пул `http_clients.py` молча игнорирует параметры клиента при повторном запросе с тем же `name` | `backend/app/http_clients.py:L40-L72, L104-L160` |
| `CORE-209` | `P3` | `02` | Утечка `PoolManager` при сбое инициализации MinIO и остатки `preview/` в MinIO при частичной ошибке | `backend/app/storage.py:L36-L50`, `backend/app/worker_sanitization.py:L138-L151` |
| `CORE-210` | `P3` | `02` | Нарушение контракта `.encode(list[str]).tolist()` в `_RemoteEmbedProxy` | `backend/app/ml_embed.py:L45-L62` |
| `CORE-211` | `P1` | `02` | `BackendHttpStorage` не отключает `trust_env=False`, направляя внутренние запросы FSM через внешний прокси | `backend/app/bot_routers/storage.py:L62-L112` |
| `CORE-212` | `P2` | `02` | Неограниченный рост словаря `_LOCAL_FALLBACK` в RAM процесса бота | `backend/app/bot_routers/storage.py:L32, L42-L55, L74-L75, L83` |
| `CORE-213` | `P2` | `02` | `split_html_safe` разрывает HTML-теги (`<pre>`, `<code>`, `<b>`), а продолжение ответа ИИ отправляется без plain-text fallback | `backend/app/bot_routers/common.py:L215-L237`, `backend/app/bot_routers/ai_search.py:L97-L109` |
| `CORE-214` | `P2` | `02` | `fsm_cancel` оставляет данные в FSM (`set_state(None)` вместо `clear()`) и отвечает в ЛС вместо текущего чата | `backend/app/bot_routers/menu_and_filters.py:L205-L225` |
| `CORE-215` | `P3` | `02` | Двойное HTML-экранирование без `parse_mode="HTML"` в ответе о жалобе | `backend/app/bot_routers/library.py:L651-L653` |
| `CORE-216` | `P3` | `02` | Неизвестные команды игнорируются ботом внутри любого активного FSM-состояния | `backend/app/bot_routers/menu_and_filters.py:L433-L444` |
| `CORE-217` | `P3` | `02` | Жёсткое ограничение `limit=300` при получении списка групп института без пагинации | `backend/app/bot_routers/tree.py:L49`, `backend/app/bot_routers/cabinet.py:L74` |
| `CORE-218` | `P2` | `02` | `_normalize_group_code` заменяет все нули `0` на букву `О` по всему шифру группы | `backend/app/seeds/backfill_w2_05_applicability.py:L101-L104` |
| `CORE-219` | `P2` | `02` | `run_text_dupes_stage` оставляет orphan-объекты в MinIO (`legacy`/`raw`/`preview`) и записи в `material_phashes` | `backend/app/seeds/dedup_w2_04_subjects_and_media.py:L908, L1035-L1068` |
| `CORE-220` | `P2` | `02` | `mask_chunks` в `sanitize_anonymous_materials.py` падает на `UniqueViolation` при совпадении чанков после маскирования ПДн | `backend/app/seeds/sanitize_anonymous_materials.py:L330-L355` |
| `CORE-221` | `P2` | `02` | `_invalidate_ai_cache` в `quarantine_w0_01_pii.py` очищает основной `redis` вместо `redis-cache` | `backend/app/seeds/quarantine_w0_01_pii.py:L62-L73, L417` |
| `CORE-222` | `P3` | `02` | `INSTITUTE_BY_NUMBER_SQL` извлекает первые 2 цифры трёхзначного номера кафедры | `backend/app/seeds/backfill_material_links.py:L23-L33` |
| `CORE-223` | `P3` | `02` | Неполная зачистка объектов/счётчиков в `fix_library_quality.py` и некорректное имя для ПИШ №14 | `backend/app/seeds/fix_library_quality.py:L129-L145, L234, L273-L290` |
| `CORE-224` | `P3` | `02` | В `backfill_w2_02b_originals.py` `--limit` не ограничивает зачистку заголовков, а `TITLES_BACKUP_PATH` не поддерживается в `--rollback` | `backend/app/seeds/backfill_w2_02b_originals.py:L766-L769, L796-L818` |
| `CORE-225` | `P3` | `02` | `run_phashes_stage` вычитывает файлы целиком в RAM без проверки `size` | `backend/app/seeds/dedup_w2_04_subjects_and_media.py:L786-L795` |
| `INF-001` | `P1` | `03` | Healthcheck контейнера `proxy` (Caddy) гарантированно переходит в `unhealthy` при доменном `SITE_ADDRESS` в проде | `docker-compose.prod.yml:L818-L824` и `.env.prod.example:L16` |
| `INF-002` | `P2` | `03` | Обход блокировки `@blocked` в `deploy/Caddyfile` через trailing slash (`/api/metrics/`, `/api/openapi.json/`) | `deploy/Caddyfile:L44-L48` и `backend/app/main.py:L279-L325` |
| `INF-003` | `P2` | `03` | Некорректное экранирование пароля в `deploy/pgbouncer/entrypoint.sh` при генерации `userlist.txt` | `deploy/pgbouncer/entrypoint.sh:L23-L27` |
| `INF-004` | `P3` | `03` | Игнорирование `DB_STATEMENT_TIMEOUT_MS` через PgBouncer и несовместимость `worker_helpers.py` (`options`) с `ignore_startup_parameters` | `deploy/pgbouncer/entrypoint.sh:L43`, `deploy/pgbouncer/pgbouncer.ini:L17`, `backend/app/db.py:L21-L30`, `backend/app/worker_helpers.py:L207` |
| `INF-005` | `P1` | `03` | DoS / OOM в `ml-service`: отсутствие лимитов длины входного текста и runtime-ограничения `max_seq_length=8192` у эмбеддера | `ml_service/schemas.py:L18-L41`, `ml_service/models.py:L27-L31`, `ml_service/backends.py:L298-L304` |
| `INF-006` | `P2` | `03` | Раздельные lock'и экспорта ONNX (риск OOM на холодном старте) и retry-амплификация из-за равных таймаутов `60s` | `ml_service/models.py:L31, L45-L46, L102-L129` и `backend/app/services/ml_client.py:L16-L17, L32-L36, L54-L119` |
| `INF-007` | `P2` | `03` | Прод-контейнеры `redis`, `redis-cache` и `proxy` работают от `root` (`uid=0`), а `REDIS_PASSWORD` передаётся в CLI-аргументах без ACL | `docker-compose.prod.yml:L122-L179, L787-L835`, `frontend/Dockerfile.prod:L21-L26` |
| `INF-008` | `P2` | `03` | Пробелы CI: fail-open security-сканы (`|| true`, `exit-code: "0"`), отсутствие `pip-audit` для `backend`/`ml_service`, `SKIP_LIVE_DB=1` и отсутствие проверки `alembic downgrade` | `.github/workflows/ci.yml:L30-L65, L109-L115, L218-L255` |
| `INF-009` | `P2` | `03` | `scripts/restore.sh` падает при восстановлении MinIO на пустой том (отсутствующий бакет) и не останавливает `pgbouncer`/`tg_collector` | `scripts/restore.sh:L268-L310` |
| `INF-010` | `P3` | `03` | Гонки и мелкие дефекты в `scripts/backup.sh`, `scripts/init_prod_env.py` и `scripts/soak_monitor.py` | `scripts/backup.sh:L102-L111, L158, L237, L270-L325, L446-L450`, `scripts/init_prod_env.py:L24-L26, L99-L103`, `scripts/soak_monitor.py:L318-L320` |
| `INF-011` | `P3` | `03` | Риски RAM-лимитов в dev (`minio` 78%, `db` 66%), закрытый egress `ml-service` на холодном старте и непинованные образы/зависимости | `docker-compose.yml:L54, L126, L174-L176`, `docker-compose.prod.yml:L226-L240`, `deploy/pgbouncer/Dockerfile:L1`, `backend/Dockerfile`, `backend/pyproject.toml`, `ml_service/Dockerfile`, `frontend/Dockerfile.prod` |
| `INF-012` | `P3` | `03` | Нарушение инварианта `LF (CR=0)` в 7 файлах и неиспользуемые дубли сертификатов в `deploy/certs/` | `Dockerfile.db`, `backend/alembic.ini`, `backend/certs/*.pem`, `deploy/certs/*.pem` |
| `INF-013` | `P3` | `03` | Отсутствие `request_body max_size` на `/api/search/ai/stream` и лишний `header_up X-Forwarded-For` в `deploy/Caddyfile` | `deploy/Caddyfile:L55-L66, L70-L81, L93-L144` |
| `PEN-001` | `P2` | `04` | Массовые необработанные `HTTP 500 Internal Server Error` при переполнении `int32` в числовых path/query/body-параметрах | `materials.py`, `search.py`, `teachers.py`, `threads.py`, `og.py`, `tree.py`, `structure.py`, `directory.py`, `profile.py`, `autocomplete.py`, `votes.py` |
| `PEN-002` | `P2` | `04` | Необработанные `HTTP 500 Internal Server Error` при передаче одиноких UTF-16 суррогатов (`\ud800`–`\udfff`) в JSON | `backend/app/services/text_safety.py`, `auth.py`, `threads.py`, `teachers.py`, `reports.py` |
| `PEN-003` | `P2` | `04` | Неэкранированные LIKE-метасимволы (`%`, `_`) в `/directory/departments` и `/directory/teachers` | `backend/app/repositories/directory_repo.py:L33-L34, L140-L147` |
| `PEN-004` | `P2` | `04` | Неизолированные токены `bot`/`scraper`, деградация HMAC-секрета и открытый `/metrics` на текущем стенде | `.env` → `backend/app/services/tg_identity.py`, `backend/app/main.py:_check_metrics_access` |
| `PEN-005` | `P3` | `04` | `POST /ugc/materials` не проверяет тело `.txt`/`.md` словарём цензуры до записи в MinIO/БД и рвёт многобайтный UTF-8 в `detect_kind_from_head` | `backend/app/services/ugc_pipeline.py` (`_check_ugc_text`), `backend/app/services/ugc_validation.py` (`detect_kind_from_head`) |
| `PEN-006` | `P3` | `04` | На dev-стенде отключён PoW (`POW_WRITE_ENABLED=false`) и заголовок `X-Forwarded-For` принимается от любого клиента к `:8000` / `:5173` | `backend/app/config.py`, `backend/app/services/rate_limit.py:client_ip` |
| `STR-001` | `P1` | `05` | Однопоточный `uvicorn` упирается в 100% CPU (~44 RPS) и удерживает транзакции БД в `idle in transaction` | `docker-compose.yml`, `docker-compose.prod.yml:L274`, `backend/app/db.py`, `backend/app/routers/teachers.py:L135-L145` |
| `STR-002` | `P2` | `05` | Инкремент `materials.downloads` срабатывает при обрыве скачивания клиентом на первых 64 КБ | `backend/app/routers/materials.py:L488-L493`, `backend/app/services/material_delivery.py:L84-L96` |
| `STR-003` | `P1` | `05` | Медленные планы гибридного поиска `document_chunks`: 395 мс на глобальный FTS+HNSW (`7 435` буферов) и отключение HNSW-индекса при наличии скоупа | `backend/app/services/chunk_filters.py:L165-L248` |
| `STR-004` | `P2` | `05` | Каталог `GET /materials`: `Seq Scan` при `sort=score`/`downloads` и двойной пересчёт `material_applicability` (`11 562` буферов) | `backend/app/repositories/materials_repo.py:L130-L310`, `backend/app/services/material_scope.py:L124-L184` |
| `STR-005` | `P2` | `05` | Дерево знаний (`/tree`): `Seq Scan on materials` в `SCOPED_MATERIALS_CTE` и избыточная материализация по всем 13 институтам | `backend/app/services/material_scope.py:L42-L67`, `backend/app/repositories/tree_repo.py:L72-L135` |
| `STR-006` | `P2` | `05` | Отсутствие свежей статистики `ANALYZE` на ключевых таблицах и `19+ MB` неиспользуемых индексов (`idx_scan = 0`) | БД `forum` (`pg_stat_user_tables`, `pg_stat_user_indexes`) |
| `STR-007` | `P2` | `05` | Малый запас RAM у контейнеров `minio` (85.7%) и `db` (82.9%) при штатной нагрузке | `docker-compose.yml` (`minio mem_limit: 384m`, `db mem_limit: 768m`) |
| `STR-008` | `P3` | `05` | Мелкие эксплуатационные и контрактные несоответствия: PgBouncer admin/stats доступ, ответ `ingest` при гонке дубля и `ML_EXECUTOR_WORKERS=2` | `deploy/pgbouncer/entrypoint.sh:L34-L49`, `backend/app/routers/ingest.py:L303-L310`, `backend/app/ml_embed.py:L26, L70-L75` |

---

## 7. Итоговый чеклист состояния стенда и гигиены файлов

- **Файлы отчётов (`docs/audits/01a_backend_security_stress/`):** ровно `7` `.md` файлов (`00_FILE_COVERAGE.md`, `01_code_routers_schemas_auth.md`, `02_code_services_repos_models.md`, `03_code_ml_infra_ci.md`, `04_pentest_security.md`, `05_stress_concurrency_db.md`, `INDEX.md`), лишние `_part_*.md` отсутствуют; все `7` файлов строго UTF-8 без BOM и LF (`CR=0`).
- **Временные скрипты:** `/tmp/audit_1a_*` отсутствуют в контейнерах (`backend`, `db`, `ml-service`, `worker`, `scraper`).
- **Контейнеры (`docker compose ps`):** `12 / 12` `Up`, `restarts=0`, `oom=false` на всех 12 сервисах.
- **Чистота PostgreSQL:** `approved_materials = 2187`, `document_chunks = 71961`, `outbox_open = 0`, `takedown_hashes = 0`, `votes = 0`.
- **Бюджет DeepSeek (`llm_budget:2026-12-26:yuan`):** baseline `0.0127462¥` → финал `0.0154846¥` (дельта `+0.0027384¥ <= 0.05¥`, Поток 5 отработал на `0.0000000¥`).
- **Git (`git status --short`):** `0` изменённых отслеживаемых файлов, только `?? docs/audits/`.
