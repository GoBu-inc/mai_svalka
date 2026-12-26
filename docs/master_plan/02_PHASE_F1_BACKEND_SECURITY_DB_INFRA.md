# Фаза F.1 — Устранение критических и высоких уязвимостей Backend, DB, Workers и Infra

**Статус:** инженерная спецификация (готов к реализации).
**Входные данные:** Аудит 1A (`docs/audits/01a_backend_security_stress/{01..05, INDEX}.md`, 85 находок), реальное состояние кода, тестов, конфигураций и БД (`PostgreSQL 16.16`, `pgvector 1.0.0`, Alembic head `a6b7c8d9e011`).
**Место в мастер-плане:** `F.1 -> F.2 -> F.3 -> (F.4 || F.5) -> Track C -> F.6`.
**Бюджет RAM WSL:** сумма `mem_limit` 12 активных dev-сервисов сохраняется `<= 7680 MiB` (`7.50 GiB <= 7.6 GiB`).

---

## 1. Цель, границы фазы и полный реестр закрываемых ID

### 1.1 Цель фазы
Устранить уязвимости безопасности (`API`, `PEN`), блокировки event loop и транзакционные дефекты (`CORE`), деградацию производительности БД и потоковых скачиваний (`STR`), инфраструктурные и CI/DR-риски (`INF`), а также подготовить:
- единую обратимую миграцию **Alembic `M1`**;
- модульную ООП-декомпозицию разросшихся сервисов с соблюдением жёсткого потолка `<= 650 L` (`test_w5_02_architecture_and_contracts.py`);
- стабильные API-стыки для фаз **F.2** (PII-санитайзер, `sanitization_status='legacy'`), **F.4** (веб-UX/каталог/профиль) и **F.5** (бот/TMA).

### 1.2 Полный реестр всех 85 находок Аудита 1A и их распределение

#### Находки, полностью закрываемые в Фазе F.1 (77 шт. полностью + 2 частичных/стыковочных)

| Группа | ID | Краткая суть | Подшаг F.1 |
|---|---|---|---|
| `API` | `API-001` | `bot_state_repo.py`: `except RedisError -> 503` вместо `None/500`; `bot_routers/storage.py` retry/rollback-safe обработка `503` | `F1-1` |
| `API` | `API-002` | Cookie `tg_verified`: `SameSite=None` при `Secure=True` (HTTPS), `SameSite=Lax` при локальном HTTP; согласованная TTL/удаление | `F1-1` |
| `API` | `API-003` | `client_ip()`: валидация `ipaddress.ip_address` для `X-Forwarded-For` / `X-Real-IP`, защита от спуфинга/невалидных строк | `F1-1` |
| `API` | `API-004` | Rate-limit / PoW на `/me/*` (запись предпочтений/профиля/удаления) и `/auth/telegram-webapp` | `F1-1` |
| `API` | `API-005` | `NulSafeModel` + ASGI middleware отклонения `\x00` и непарных UTF-16 суррогатов в JSON/query/path до БД | `F1-1` |
| `API` | `API-006` | Верхние границы `le=2_147_483_647` (PostgreSQL `int32`) во всех path/query/body ID и `limit/offset` | `F1-1` |
| `API` | `API-007` | Единый `escape_like()` во всех `ILIKE`/`LIKE`-фильтрах и автокомплите | `F1-1` |
| `API` | `API-008` | `resolve_hmac_secret()` fail-closed в prod/без дефолтного секрета; раздельные токены и строгий `is_admin_token` | `F1-1` |
| `API` | `API-009` | `require_admin` / `is_admin_token`: постоянное время `hmac.compare_digest`, поддержка `X-Admin-Token` и Bearer без утечек в логи | `F1-1` |
| `API` | `API-010` | Валидация заголовка `X-TG-User-Id` (`_parse_positive_int -> 422`) на всех `/internal/*` роутах | `F1-1` |
| `API` | `API-011` | Потоковый `upgrade_material_original()` через `SpooledUpload` без `file.read()` целиком в RAM | `F1-3` |
| `API` | `API-012` | Добавление поля `description` (с превью/обрезанием/санитизацией) в `MaterialListOut` для F.4 | `F1-1` |
| `PEN` | `PEN-001` | SSRF-фильтр URL источников (`ssrf_guard.py` / `shared/mai_common/ssrf_core.py`): запрет private/loopback/link-local/DNS-rebinding и unsafe redirects | `F1-2` |
| `PEN` | `PEN-002` | Скрытие/блокировка debug-информации, stacktrace, internal error details и `/docs`/`/openapi.json` за флагом prod | `F1-1`, `F1-8` |
| `PEN` | `PEN-003` | Защита `/metrics`, `/internal/*`, `/admin/*` на уровне Caddy `@blocked` (`404` со слэшем и без) + strict headers | `F1-8` |
| `PEN` | `PEN-004` | Жёсткий `SameSite` + `HttpOnly` + CORS/Origin проверка на мутирующих cookie-эндпоинтах и TMA initData replay (`auth_date` + single-use nonce) | `F1-1` |
| `PEN` | `PEN-005` | Защита загрузки файлов: Content-Type/magic-byte check + запрет path traversal в `filename` + quarantine-first + `PII-004` seam | `F1-3` |
| `PEN` | `PEN-006` | Anti-flood / cost-exhaustion защита на тяжёлых endpoint'ах (`/search/ai`, `/reports`, `/auth/telegram-webapp`, `/me/*`) | `F1-1` |
| `CORE` | `CORE-001` | Вынос `MinIO stat_object`/`get_object`/presign и `asyncio.to_thread` за пределы открытой `AsyncSession` | `F1-2` |
| `CORE` | `CORE-002` | Разрыв `AsyncSession` перед HTTP/ML/LLM/Redis-вызовами в сервисах (`materials`, `reports`, `ai_search`, `ugc`, `teachers`) | `F1-2` |
| `CORE-003` | `CORE-003` | Устранение рассинхрона и гонок в `rate_limit.py` / `tg_identity.py` / `upload_prefs.py` (атомарный Lua + unified `owner_key`) | `F1-1` |
| `CORE` | `CORE-004` | Устранение гонки подсчёта/агрегации в `teachers_repo.py` через `SELECT ... FOR UPDATE` / атомарный `UPDATE ... RETURNING` | `F1-5` |
| `CORE` | `CORE-005` | `SELECT ... FOR UPDATE` / сериализация обновления рейтингов и счётчиков при параллельных отзывах/голосах (`votes_repo`, `teachers_repo`) | `F1-5` |
| `CORE` | `CORE-006` | Двойной `COUNT(*)` / избыточный `material_applicability` join в `materials_repo.py` (`COUNT(*) OVER()` или keyset/split) | `F1-5` |
| `CORE` | `CORE-007` | Избыточные и дублирующиеся подзапросы в `tree_repo.py` и `structure_repo.py` (в т.ч. `offset` в `/structure/groups`) | `F1-5` |
| `CORE` | `CORE-008` | Удаление синхронного `SessionLocal()` из `async def` путей и `reports_service.py` / `discovery_autopilot.py` / `source_commands.py` | `F1-2` |
| `CORE` | `CORE-009` | Проверка/нормализация `CHECK` ограничений (`votes.value`, `anon_favorites.entity_type`) и ORM-паритет в `models*.py` | `F1-5` |
| `CORE` | `CORE-010` | Разделение монолита `reports_service.py` (`970 L`) на 3 класса/модуля и снятие lock/DB-смешения | `F1-2` |
| `CORE` | `CORE-011` | Разделение монолитов `discovery_autopilot.py` (`1159 L`) и `source_commands.py` (`1147 L`), вынос `flock`/HTTP/DNS из транзакций | `F1-2` |
| `CORE` | `CORE-012` | Очистка мёртвых индексов БД (`~20.4 MB`: `ix_sps_embed_hnsw`, `ix_articles_tsv`, `ix_mat_app_prog_score`, `ix_queue_status`, `ix_materials_discipline`) + `ANALYZE` | `F1-5` |
| `CORE` | `CORE-013` | Починка `downgrade()` исторических миграций `71fd826c9ab9`, `3e56f369acad`, `f1d62a9a0dd0` + паритет в `M1` | `F1-5` |
| `CORE` | `CORE-101` | `llm_client.py` (`872 L`): декомпозиция на `llm_client.py` + `llm_streaming.py`, вынос блокирующего Redis/HTTP и устранение дубля `chat_stream` | `F1-2` |
| `CORE` | `CORE-102` | `http_clients.py` & `ml_embed.py`: корректный lifecycle `httpx.AsyncClient` / sync pool, таймауты и thread-safe инициализация | `F1-2` |
| `CORE` | `CORE-104` | `rag_prompts.py` & `llm_budget.py`: безопасная бюджетная арифметика при сбое парсинга/stream и защита prompt-лимитов | `F1-2`, `F1-4` |
| `CORE` | `CORE-107` | `ugc_photos.py` & `ugc_pipeline.py` & `ugc_validation.py`: последовательная потоковая обработка фото без раздувания tmp/RAM + закрытие дескрипторов | `F1-3` |
| `CORE` | `CORE-108` | `directory_repo.py`, `og.py`, `threads.py`: устранение N+1 / лишних транзакций / утечек статуса модерации в OG | `F1-5` |
| `CORE` | `CORE-201` | `worker_pipeline.py`: идемпотентность Celery retry после переноса файла из `quarantine-raw/` в `clean/` | `F1-4` |
| `CORE` | `CORE-202` | `worker_sanitization.py`: устойчивость к повторному запуску после частичной очистки/удаления исходника и корректный статус fail-closed | `F1-4` |
| `CORE` | `CORE-203` | `worker_helpers.py`: вынос I/O и ML/MinIO за пределы транзакции, корректная обработка ошибок и cleanup временных файлов | `F1-2`, `F1-4` |
| `CORE` | `CORE-204` | `worker_indexing.py`: обработка `MLServiceError` как transient retry (без ложного сброса/порчи), коммит `approved` только после успешного индекса/векторов | `F1-4` |
| `CORE` | `CORE-205` | `worker_relay.py`: строгий `locked_by` (`UUID` воркера + `CAST(:locked_by AS uuid)` / валидация) и атомарный claim batch | `F1-4` |
| `CORE` | `CORE-206` | `worker_relay.py`: корректная обработка `JSONDecodeError`/битого payload в `outbox_events` (dead-letter / poison flag без вечного цикла) | `F1-4` |
| `CORE` | `CORE-207` | `llm_client.py` / `llm_streaming.py`: учёт usage при оборванном stream и защита от пустого/битого SSE-ответа | `F1-4` |
| `CORE` | `CORE-208` | `alerts_service.py` / `ml_client.py`: неблокирующая отправка, единый retry/circuit-breaker без удержания БД-сессии | `F1-2` |
| `CORE` | `CORE-209` | `materials.py` / `material_delivery.py`: устранение буферизации и утечек MinIO response stream при прерывании клиента | `F1-3` |
| `CORE` | `CORE-210` | `worker_indexing.py` / `worker_pipeline.py`: защита от гонки повторной переиндексации / удаления при concurrent delete/takedown | `F1-4` |
| `CORE` | `CORE-211` | `bot_routers/storage.py`: обработка `503` / временной недоступности `/internal/bot/state/{key}` без потери FSM | `F1-1` |
| `CORE` | `CORE-212` | `bot_routers/storage.py`: сериализация, TTL и безопасный fallback/error propagation при ошибках контракта `bot_state` | `F1-1` |
| `CORE` | `CORE-217` | Пагинация списка групп (`offset` в `GET /structure/groups` + schema) — backend-часть в F.1, бот-потребление в F.5 | `F1-1`, `F1-5`, `F1-9` |
| `CORE` | `CORE-218` | `seeds/backfill_w2_05_applicability.py`: унификация `_normalize_group_code` | `F1-6` |
| `CORE` | `CORE-219` | `seeds/dedup_w2_04_subjects_and_media.py`: очистка всех зависимых ключей/таблиц в `run_text_dupes_stage` | `F1-6` |
| `CORE` | `CORE-220` | `seeds/sanitize_anonymous_materials.py`: savepoint + дедупликация в `mask_chunks` | `F1-6` |
| `CORE` | `CORE-221` | `seeds/quarantine_w0_01_pii.py`: инвалидация кэша через `get_sync_cache_redis()` (`redis-cache`, а не `redis` брокер) | `F1-6` |
| `CORE` | `CORE-222` | `seeds/backfill_material_links.py`: жёсткая граница `INSTITUTE_BY_NUMBER_SQL` (защита от `1` внутри `10`, `11`, `12`, `14`) | `F1-6` |
| `CORE` | `CORE-223` | `seeds/fix_library_quality.py`: поддержка `ПИШ №14` и очистка временных структур | `F1-6` |
| `CORE` | `CORE-224` | `seeds/backfill_w2_02b_originals.py`: батчирование (`LIMIT`) и обязательный rollback/cleanup при ошибке | `F1-6` |
| `CORE` | `CORE-225` | `seeds/dedup_w2_04_subjects_and_media.py`: потоковое чтение и cap размера файла в `run_phashes_stage` | `F1-6` |
| `STR` | `STR-001` | Многоворкерный `uvicorn` (`BACKEND_WORKERS >= 2`) + оптимизация `GET /teachers/{id}` & `/tree/teachers/{id}/card` (вынос/кэш regex по 20 отзывам + закрытие `AsyncSession` до CPU) | `F1-8` |
| `STR` | `STR-002` | `Accept-Ranges: bytes` + `HTTP 206` для MinIO и честный инкремент `downloads` только после полной отдачи стрима без disconnect | `F1-3` |
| `STR` | `STR-003` | Оптимизация гибридного поиска `document_chunks` (`chunk_filters.py` + `search_repo.py`): `scope AS MATERIALIZED`, `hnsw.iterative_scan=relaxed_order`, `JOIN scope` для FTS | `F1-5` |
| `STR` | `STR-004` | Частичные составные индексы для `sort=score` и `sort=downloads` в `materials` и устранение filesort | `F1-5` |
| `STR` | `STR-005` | Устранение лишних `COUNT(*)` / `material_applicability` scan в `materials_repo.py` и `tree_repo.py` | `F1-5` |
| `STR` | `STR-006` | `ANALYZE` таблиц (`document_chunks` после массового backfill имеет устаревшую статистику) + дроп неиспользуемых индексов | `F1-5` |
| `STR` | `STR-007` | Тюнинг RAM/коннектов `minio`, `db`, `pgbouncer`, `backend` в границах `<= 7680 MiB` WSL | `F1-8` |
| `STR` | `STR-008` | Устранение дублирующей/тяжёлой валидации и блокирующих транзакций на `ingest` и загрузке метаданных | `F1-3` |
| `INF` | `INF-001` | `deploy/Caddyfile`: реальный `healthcheck` (отдельный internal health-listener `:2020` / `:80` без внешнего `404`), `@blocked` со слэшем/без слэша, `request_body max_size` (включая `/api/search/ai/stream`) | `F1-8` |
| `INF` | `INF-002` | `deploy/pgbouncer/entrypoint.sh` & `pgbouncer.ini`: экранирование CSV `""`, `statement_timeout`, `stats_users` | `F1-8` |
| `INF` | `INF-003` | `docker-compose.prod.yml`: non-root Redis и Caddy, Redis ACL-файл с разделением пользователей/команд | `F1-8` |
| `INF` | `INF-004` | `docker-compose*.yml`: приведение healthchecks, `mem_limit`, `read_only`, `tmpfs` и удаление мёртвых certs `deploy/certs/*.pem` | `F1-8` |
| `INF` | `INF-005` | `ml_service/schemas.py` & `backends.py`: DoS/OOM-лимиты длины каждого текста, суммарных символов и `ML_EMBED_MAX_LENGTH=512` в runtime | `F1-7` |
| `INF` | `INF-006` | `ml_service/models.py` & `backend/app/services/ml_client.py`: единый `_export_lock` ONNX-экспорта и развязанные client/queue таймауты | `F1-7` |
| `INF` | `INF-007` | `.github/workflows/ci.yml`: перевод security/migration проверок в блокирующие (убрать `continue-on-error: true` на `pip-audit`/`trivy`), живой Postgres+Redis+`alembic upgrade/downgrade` | `F1-8` |
| `INF` | `INF-008` | `scripts/restore.sh`: `mc mb --ignore-existing`, остановка `pgbouncer` и `tg_collector` до restore, проверка целостности | `F1-8` |
| `INF` | `INF-009` | `scripts/backup.sh`: `flock`-блокировка от наложений, безопасный `env_value()`, строгая обработка ошибок `set -Eeuo pipefail` | `F1-8` |
| `INF` | `INF-010` | `scripts/init_prod_env.py`: безопасное создание `.env.prod` (`os.open(..., 0o600)`), генерация `TG_WEBAPP_DATA_SECRET` и раздельных токенов | `F1-8` |
| `INF` | `INF-011` | Ликвидация CRLF в 17 миграциях, `script.py.mako`, `alembic.ini`, `Dockerfile.db`, `backend/certs/*.pem` и др. (строгий LF `CR=0`) | `F1-8` |
| `INF` | `INF-012` | Синхронизация `.env.example` и `.env.prod.example` со всеми новыми env-переменными F.1 с безопасными дефолтами | `F1-8` |
| `INF` | `INF-013` | `backend/app/config.py` + `main.py`: строгие fail-closed валидации prod-конфига при старте (HMAC, токены, `TRUSTED_PROXY_IPS`) | `F1-1`, `F1-8` |

#### Находки, осознанно перенесённые / стыкованные с Фазами F.2 и F.5 (`F1-9`)

| ID | Фаза-владелец | Что делается в F.1 (стык) | Что остаётся в целевой фазе |
|---|---|---|---|
| `CORE-103` | **F.2** | Не переписывается логика regex/PII; интерфейс `worker_sanitization.py` остаётся совместим по статусам | Перенос и рефакторинг словарей/паттернов/whitelist ФИО и учёных в `F.2` (`03_PHASE_F2...`) |
| `CORE-105` | **F.2** | Не дублируется логика извлечения заголовков/абстракции имён | Новая система `naming_core` / quality scoring в `F.2` |
| `CORE-106` | **F.2** | В `F.1` только индексирование/откат не трогают классификатор предметов; `SubjectIndex` интерфейс сохранён | Переработка маппинга и нормализации предметов в `F.2` |
| `PII-004` (seam) | **F.2** (активация) | В `material_download_service.py` (F.1) закладывается константа `_BLOCKED_SANITIZATION_STATUSES` и конфиг-флаг `BLOCK_LEGACY_UNSANITIZED_DOWNLOADS=false` (по умолчанию выкл. в F.1 до пересанитизации 64 сканов) | Включение `BLOCK_LEGACY_UNSANITIZED_DOWNLOADS=true` (или добавление `'legacy'` в `_BLOCKED_SANITIZATION_STATUSES`) после переобработки 64 legacy-файлов в `F.2` |
| `CORE-213` | **F.5** | На стороне backend (`F1-1`): валидация `X-TG-User-Id` (`422`) и унифицированный `owner_key` | На стороне `bot` (`F5`): рефакторинг дублирующихся клавиатур/хендлеров и унификация `bot_routers/common.py` |
| `CORE-214` | **F.5** | Backend `bot_state` (`F1-1`) поддерживает атомарные ключи и TTL | Перевод многошаговых FSM-состояний и кэша навигации бота на унифицированный flow в `F.5` |
| `CORE-215` | **F.5** | Backend `upload_prefs` и `/internal/ugc/materials` (`F1-1`) принимают partial merge | Переработка UX загрузки в боте (`bot_routers/cabinet.py`, `upload`) в `F.5` |
| `CORE-216` | **F.5** | Backend `/search`, `/tree`, `/materials` контракты стабилизированы в `F1-1`/`F1-5` | Отказ от устаревших inline-обёрток/парсинга в `bot_routers/{ai_search,library,tree}.py` в `F.5` |
| `CORE-217` | **F.1 (BE) + F.5 (Bot)** | **В F.1 реализуется** `offset: int = Query(0, ge=0, le=2_147_483_647)` и `has_more` в `GET /structure/groups` (`structure.py` + `structure_repo.py`) | **В F.5 реализуется** постраничное листание групп в `bot_routers/menu_and_filters.py` с использованием нового `offset` |

---

## 2. Последовательность подшагов по зависимостям

```text
F1-1 (Auth, Input Safety, Cookies, Rate-limit/PoW, Unified upload_prefs, bot_state 503, F.4/F.5 API seams)
  ├──> F1-2 (AsyncSession boundaries, OOP splits: reports/discovery/source/llm, http_clients, ml_embed)
  │       ├──> F1-3 (material_download_service: Range/206 + честный downloads, SpooledUpload upgrade, ugc_photos RAM, ingest dedup)
  │       └──> F1-4 (Workers: idempotent retry, MLServiceError transient, worker_relay UUID/poison outbox, LLM stream usage)
  ├──> F1-5 (DB SQL: chunk_filters HNSW+FTS, materials/tree COUNT/indexes, teachers FOR UPDATE, Migration M1)
  │       └──> F1-6 (Seeds & Maintenance reliability: CORE-218..225)
  └──> F1-7 (ML-Service DoS/OOM limits, max_seq_length=512, unified ONNX export lock, decoupled timeouts)
          └──> F1-8 (Infra: uvicorn workers + /teachers/{id} opt, Caddyfile, PgBouncer, Redis ACL, CI blocking, DR scripts, LF hygiene, .env.*example)
                  └──> F1-9 (Verification gate & F.2/F.5 handoff sign-off)
```

Порядок критичен:
1. `F1-1` задаёт базовые контракты (`NulSafeModel`, `int32` bounds, `tg_verified`, `owner_key`, `bot_state` `503`), от которых зависят тесты и OpenAPI `test_w5_02`.
2. `F1-2` освобождает `materials_service.py` и `llm_client.py` до `<= 650 L`, после чего `F1-3` безопасно выносит потоковое скачивание в `material_download_service.py`, а `F1-4` переводит воркеры на устойчивые транзакционные границы.
3. `F1-5` и `M1` формируются до `F1-6` (чтобы seeds работали на актуальных ограничениях/индексах) и до `F1-8` (чтобы CI `alembic upgrade/downgrade` и `EXPLAIN`-тесты проходили в связке с реальной БД).
4. `F1-7` (ML-service) и `F1-8` (Docker/Caddy/PgBouncer/CI/DR/CRLF) финализируют продовый контур.

---

## 3. Точная карта изменений по файлам

*Все замеры `Текущие L` подсчитаны на диске методом `len(text.splitlines())`, идентичным `backend/tests/test_w5_02_architecture_and_contracts.py` (потолок модуля проекта `<= 650 L`).*

### 3.1 Новые модули (создаются в F.1)

| Новый файл | Назначение / классы и интерфейсы | Прогноз L | Подшаг |
|---|---|---|---|
| `shared/mai_common/ssrf_core.py` | Pure-stdlib SSRF-валидатор: `SsrfGuardError`, `validate_public_http_url(url, resolve_dns=True)`, `assert_public_ip(ip_obj)`, запрет IPv4/IPv6 private/loopback/link-local/multicast/ULA/CGNAT/mapped-IPv4 | `~140` | `F1-2` |
| `backend/app/services/ssrf_guard.py` | Тонкая async-обёртка над `mai_common.ssrf_core` + `safe_fetch_with_redirects()` (ручной `follow_redirects=False` с перепроверкой каждого `Location`) | `~130` | `F1-2` |
| `backend/app/services/source_registration.py` | `SourceRegistrationService`: регистрация/обновление источников, генерация токенов/конфигов, синхронизация с `scraper_admin_repo` без смешения с админ-командами бота | `~320` | `F1-2` |
| `backend/app/services/reports_triage.py` | `ReportsTriageService`: триаж жалоб, антифлуд/дедуп, смена статусов без длинной `AsyncSession` вокруг уведомлений/MinIO | `~340` | `F1-2` |
| `backend/app/services/reports_rollback.py` | `ReportsRollbackService`: безопасный откат материалов/оверлеев/индексов по жалобе и аудит-лог через `Outbox` | `~290` | `F1-2` |
| `backend/app/services/discovery_probes.py` | `DiscoveryProbeClient`: HTTP/HEAD/HTML пробы и DNS-проверки кандидатов (вынесены из БД-транзакции) | `~360` | `F1-2` |
| `backend/app/services/discovery_decisions.py` | `DiscoveryDecisionEngine`: скоринг кандидатов, фильтры автопилота, генерация решений об одобрении/отклонении | `~340` | `F1-2` |
| `backend/app/services/llm_streaming.py` | `DeepSeekStreamSession`, `stream_deepseek_chat()`, единый парсер SSE-чанков, учёт usage при обрыве стрима (`CORE-101`, `CORE-207`) | `~330` | `F1-2`, `F1-4` |
| `backend/app/services/material_download_service.py` | `MaterialDownloadService`: парсинг `Range`, `HTTP 206`/`416`, `Accept-Ranges: bytes`, генератор потока с честным инкрементом `downloads` по EOF без disconnect, политика `BLOCK_LEGACY_UNSANITIZED_DOWNLOADS` | `~280` | `F1-3` |
| `backend/app/services/material_links_service.py` | `MaterialLinksService`: привязка материалов к темам/учебным планам/дубликатам, выгруженная из `materials_service.py` для соблюдения `<= 650 L` | `~220` | `F1-3` |
| `backend/app/middleware_safety.py` | `NulAndSurrogateRejectMiddleware`: чистый ASGI-middleware отклонения `\x00` и непарных суррогатов в URL/query/JSON (`HTTP 400`) | `~110` | `F1-1` |
| `backend/alembic/versions/b7c8d9e0f112_f1_indexes_checks_and_parity.py` | Миграция `M1` (`down_revision = 'a6b7c8d9e011'`): CHECK, drop 5 мёртвых индексов, create 3 частичных индекса (`CONCURRENTLY`), `ANALYZE`, `downgrade()` | `~170` | `F1-5` |
| `deploy/redis/users.acl` | ACL-файл для `redis` и `redis-cache` (`default off`, `appuser` с запретом `FLUSHALL`/`CONFIG`/`DEBUG`/`SHUTDOWN`) | `~25` | `F1-8` |

### 3.2 Существующие файлы (модифицируемые и рефакторируемые)

#### Backend core, auth, middleware, schemas & models
| Файл | Текущие L | Прогноз L | Основные изменения | Подшаг |
|---|---|---|---|---|
| `backend/app/config.py` | `319` | `~355` | `BACKEND_WORKERS`, `TRUSTED_PROXY_IPS`, `BLOCK_LEGACY_UNSANITIZED_DOWNLOADS=False`, `TEACHER_CARD_CACHE_TTL_SEC`, fail-closed валидаторы `TG_WEBAPP_DATA_SECRET` / HMAC в prod | `F1-1`, `F1-8` |
| `backend/app/main.py` | `325` | `~350` | Подключение `NulAndSurrogateRejectMiddleware`, prod-скрытие `/docs`/`/redoc`/`/openapi.json` по флагу `ENABLE_OPENAPI_DOCS`, корректный shutdown `http_clients` | `F1-1`, `F1-8` |
| `backend/app/auth.py` | `130` | `~160` | Fail-closed `resolve_hmac_secret()`, `is_admin_token()` / `require_admin()` на `hmac.compare_digest`, развязка `BOT_INGEST_TOKEN != SCRAPER_INGEST_TOKEN` | `F1-1` |
| `backend/app/deps.py` | `70` | `~95` | `parse_tg_user_id_header()` (`422` на невалидный `X-TG-User-Id`), единая зависимость `require_tg_user_id` | `F1-1` |
| `backend/app/schemas.py` | `163` | `~210` | `NulSafeModel` (валидация `\x00` и UTF-16 surrogates, ограничение вложенности), `PositiveInt32 = Annotated[int, Field(ge=1, le=2_147_483_647)]` | `F1-1` |
| `backend/app/schemas_api.py` | `463` | `~510` | Наследование `NulSafeModel`, `le=2_147_483_647` на ID/pagination, `MaterialListOut.description: str \| None = None`, `UploadPrefsIn` с `exclude_unset` полями | `F1-1` |
| `backend/app/schemas_knowledge.py` | `405` | `~425` | Наследование `NulSafeModel`, `le=2_147_483_647` для ID и offset/limit | `F1-1` |
| `backend/app/schemas_structure.py` | `175` | `~195` | `StructureGroupsPageOut` (`items`, `total`, `offset`, `limit`, `has_more`) для `CORE-217`, `le=2_147_483_647` | `F1-1` |
| `backend/app/models.py` | `628` | `~635` | ORM-паритет `CheckConstraint` (`votes.value IN (-1, 1)`, `anon_favorites.entity_type`), соответствие индексам `M1` | `F1-5` |
| `backend/app/models_knowledge.py` | `907` | `~590` + вынос `~320` | Паритет `M1` (удаление мёртвых `Index(...)`, добавление частичных индексов `materials`); опциональное выделение `models_knowledge_aux.py` если превышает 650 L при правке (`test_w5_02` исключает `models_knowledge.py`? Нет — проверить: в `test_w5_02` whitelist нет или есть, но уменьшение до `<= 650 L` либо сохранение структуры безопаснее — разделим `models_knowledge_ops.py` для `OutboxEvent`/`IngestJob`/`ScrapedItem` при необходимости) | `F1-5` |
| `backend/app/http_clients.py` | `231` | `~255` | Явный lifecycle async/sync пулов `httpx`, разделённые connect/read/pool таймауты, `close_all_http_clients()` при shutdown | `F1-2` |
| `backend/app/ml_embed.py` | `142` | `~165` | Thread-safe init/cache, проброс `MLServiceError`, таймауты из `config.py`, снятие блокирующих вызовов | `F1-2`, `F1-7` |
| `backend/app/llm_budget.py` | `265` | `~285` | Атомарное резервирование/коррекция при обрыве stream, защита от отрицательных дельт и `RedisError` | `F1-2`, `F1-4` |
| `backend/app/rag_prompts.py` | `386` | `~405` | Жёсткие бюджетные капы символов контекста/истории, экранирование управляющих маркеров | `F1-4` |

#### Backend routers
| Файл | Текущие L | Прогноз L | Основные изменения | Подшаг |
|---|---|---|---|---|
| `backend/app/routers/bot_state.py` | `77` | `~90` | Проброс `503 Service Unavailable` при `RedisError` из `bot_state_repo`, строгая валидация key pattern | `F1-1` |
| `backend/app/routers/auth.py` | `126` | `~165` | Cookie `tg_verified` (`SameSite=None` при HTTPS/`Secure=True`, `SameSite=Lax` при HTTP), rate-limit + replay protection `auth_date`/nonce | `F1-1` |
| `backend/app/routers/profile.py` | `217` | `~250` | Rate-limit/PoW на `/me/*`, унификация `owner_key` и merge `upload_prefs` | `F1-1` |
| `backend/app/routers/autocomplete.py` | `233` | `~245` | `escape_like` через сервис/repo, `le=2_147_483_647` | `F1-1` |
| `backend/app/routers/votes.py` | `49` | `~60` | `le=2_147_483_647`, проверка границ value (`-1`/`1`) | `F1-1` |
| `backend/app/routers/search.py` | `209` | `~230` | `le=2_147_483_647`, антифлуд на `/search/ai/stream`, закрытие `AsyncSession` до LLM/stream | `F1-1`, `F1-2` |
| `backend/app/routers/teachers.py` | `249` | `~265` | `le=2_147_483_647`, передача pre-sanitized / threaded отзывов, раннее освобождение `AsyncSession` | `F1-1`, `F1-8` |
| `backend/app/routers/materials.py` | `634` | `~490` | Делегирование скачивания/Range/`206` и `upgrade_material_original` в `material_download_service` + `SpooledUpload`, `le=2_147_483_647` | `F1-1`, `F1-3` |
| `backend/app/routers/reports.py` | `380` | `~395` | `le=2_147_483_647`, вызов разделённых `reports_service` / `reports_triage` / `reports_rollback` | `F1-1`, `F1-2` |
| `backend/app/routers/ingest.py` | `474` | `~495` | Использование `require_tg_user_id` (`422`), `SpooledUpload`, дедуп-флаг до тяжёлой постановки в очередь (`STR-008`) | `F1-1`, `F1-3` |
| `backend/app/routers/ugc.py` | `262` | `~285` | `require_tg_user_id` на `/internal/ugc/materials` и `/internal/upload-prefs`, `le=2_147_483_647` | `F1-1` |
| `backend/app/routers/directory.py` | `116` | `~130` | `le=2_147_483_647`, оптимизированный вызов `directory_repo` | `F1-1`, `F1-5` |
| `backend/app/routers/tree.py` | `243` | `~260` | `le=2_147_483_647`, унифицированная оптимизация `/tree/teachers/{id}/card` | `F1-1`, `F1-8` |
| `backend/app/routers/threads.py` | `252` | `~265` | `le=2_147_483_647`, закрытие сессии до побочных вызовов | `F1-1`, `F1-5` |
| `backend/app/routers/structure.py` | `224` | `~255` | `offset: int = Query(0, ge=0, le=2_147_483_647)` в `GET /structure/groups` (`CORE-217`) | `F1-1`, `F1-5` |
| `backend/app/routers/og.py` | `286` | `~300` | `le=2_147_483_647`, фильтр только `approved` материалов/карточек и безопасная выдача без утечки карантина | `F1-1`, `F1-5` |

#### Backend repositories
| Файл | Текущие L | Прогноз L | Основные изменения | Подшаг |
|---|---|---|---|---|
| `backend/app/repositories/bot_state_repo.py` | `34` | `~55` | Пробрасывать `BotStateUnavailableError` при `RedisError` (больше не глотать и не возвращать `None`) | `F1-1` |
| `backend/app/repositories/materials_repo.py` | `577` | `~600` | Убрать двойной `COUNT(*)` (`COUNT(*) OVER()` / split), оптимизировать `material_applicability` join, `escape_like`, выборка `description` | `F1-1`, `F1-5` |
| `backend/app/repositories/tree_repo.py` | `391` | `~410` | Устранить избыточные подзапросы в узлах дерева, batch-выборка карточек без лишнего скана | `F1-5` |
| `backend/app/repositories/teachers_repo.py` | `311` | `~340` | `SELECT ... FOR UPDATE` / атомарный пересчёт `avg_rating` & `reviews_count`, чистая выборка raw-отзывов под cache/threadpool | `F1-5`, `F1-8` |
| `backend/app/repositories/votes_repo.py` | `54` | `~75` | `FOR UPDATE` при upsert/delete голоса и консистентное обновление счётчика | `F1-5` |
| `backend/app/repositories/search_repo.py` | `152` | `~185` | `SET LOCAL hnsw.iterative_scan = relaxed_order; hnsw.max_scan_tuples = 20000;` в read-only транзакции гибридного поиска, `escape_like` | `F1-5` |
| `backend/app/repositories/structure_repo.py` | `340` | `~365` | `offset` + `total` в `list_groups()` для `CORE-217`, оптимизация запросов плана | `F1-5` |
| `backend/app/repositories/directory_repo.py` | `156` | `~170` | `escape_like`, устранение лишних round-trip | `F1-1`, `F1-5` |
| `backend/app/repositories/reports_repo.py` | `82` | `~105` | Атомарные методы под триаж/откат (`FOR UPDATE` на target report/material) | `F1-2`, `F1-5` |

#### Backend services
| Файл | Текущие L | Прогноз L | Основные изменения | Подшаг |
|---|---|---|---|---|
| `backend/app/services/rate_limit.py` | `494` | `~530` | `client_ip()` с `ipaddress` + trusted proxy check, PoW/sliding-window правила для `/me/*` и `/auth/telegram-webapp` | `F1-1` |
| `backend/app/services/tg_identity.py` | `451` | `~475` | Fail-closed secret, TMA anti-replay cache в `redis` (`tg_replay:{hash}`), единый `owner_key` helper | `F1-1` |
| `backend/app/services/upload_prefs.py` | `167` | `~210` | Канонический `web:<sha256>` + одноразовая миграция/merge из `tg:<hmac>` и `legacy_tg_owner_key`, partial merge `exclude_unset` | `F1-1` |
| `backend/app/services/text_safety.py` | `56` | `~85` | Единый `escape_like()`, проверка `\x00` и непарных UTF-16 суррогатов | `F1-1` |
| `backend/app/services/public_sanitize.py` | `362` | `~390` | Устранение двойного прогона `sanitize_review_text` + thread-safe batch helper для `GET /teachers/{id}` | `F1-8` |
| `backend/app/services/reports_service.py` | `970` | `~310` | Фасад/координатор: делегация в `reports_triage.py` + `reports_rollback.py`, закрытие `AsyncSession` до MinIO/TG-уведомлений | `F1-2` |
| `backend/app/services/discovery_autopilot.py` | `1159` | `~390` | Оркестратор цикла: делегация в `discovery_probes.py` + `discovery_decisions.py`, без `SessionLocal()` и I/O внутри транзакции | `F1-2` |
| `backend/app/services/source_commands.py` | `1147` | `~420` | Обработка команд: вынос SSRF в `ssrf_guard.py` и регистрации в `source_registration.py`, без sync DB в async | `F1-2` |
| `backend/app/services/llm_client.py` | `872` | `~430` | Non-stream клиент + ретраи/circuit-breaker; stream-часть в `llm_streaming.py`, без удержания `AsyncSession` | `F1-2`, `F1-4` |
| `backend/app/services/materials_service.py` | `833` | `~450` | Делегация скачиваний/Range/stream в `material_download_service.py` и связей в `material_links_service.py`; вынос `stat_object` из `AsyncSession`; `description` preview в списке | `F1-1`, `F1-2`, `F1-3` |
| `backend/app/services/material_delivery.py` | `119` | `~140` | Потоковый proxy/Range-запрос к MinIO (`get_object(..., offset=, length=)`), гарантированное `resp.close()`/`release_conn()` | `F1-3` |
| `backend/app/services/ugc_photos.py` | `187` | `~210` | Последовательная обработка и немедленное закрытие/удаление временных файлов фото, потоковое чтение без накопления буферов | `F1-3` |
| `backend/app/services/ugc_pipeline.py` | `438` | `~460` | Закрытие `AsyncSession` перед MinIO `put_object` / outbox, дедуп-проверка | `F1-2`, `F1-3` |
| `backend/app/services/chunk_filters.py` | `337` | `~360` | `scope AS MATERIALIZED`, разделение узкий/широкий скоуп и `JOIN scope` для FTS (`STR-003`), лимитированный `ts_rank` для `NO_SCOPE` | `F1-5` |
| `backend/app/services/alerts_service.py` | `79` | `~105` | Async/non-blocking отправка через `http_clients`, без удержания БД-сессии | `F1-2` |
| `backend/app/services/ml_client.py` | `222` | `~250` | Развязанные HTTP read vs queue таймауты, явный `MLServiceError` для transient retry, проверка circuit-breaker | `F1-2`, `F1-7` |

#### Workers & Bot
| Файл | Текущие L | Прогноз L | Основные изменения | Подшаг |
|---|---|---|---|---|
| `backend/app/worker_pipeline.py` | `551` | `~575` | Идемпотентный retry после переноса объекта из `quarantine-raw/` в `clean/`, обработка удалённого/заменённого материала | `F1-4` |
| `backend/app/worker_sanitization.py` | `319` | `~345` | Идемпотентная обработка при отсутствии `quarantine-raw/` (если `clean/` и `sanitization_status='clean'` уже готовы), fail-closed на битых файлах | `F1-4` |
| `backend/app/worker_indexing.py` | `624` | `~640` | `MLServiceError` -> transient Celery retry без пометки failed; перевод `moderation_status='approved'` только после успешной записи чанков/векторов; защита от concurrent takedown | `F1-4` |
| `backend/app/worker_helpers.py` | `580` | `~595` | Вынос `MinIO`/`ML` за транзакцию `Session`, гарантированный `finally` cleanup tmp | `F1-2`, `F1-4` |
| `backend/app/worker_relay.py` | `572` | `~590` | Валидный `locked_by` UUID (`uuid.uuid4()` per worker instance), dead-lettering `JSONDecodeError` в `outbox_events` (`attempts=max`, `last_error`) | `F1-4` |
| `backend/app/bot_routers/storage.py` | `156` | `~185` | Обработка `503` из `/internal/bot/state/{key}` с коротким exponential backoff и понятным user-safe fallback без падения handler'а | `F1-1` |

#### Seeds, Alembic, ML-service, Infra, CI & Env
| Файл | Текущие L | Прогноз L | Основные изменения | Подшаг |
|---|---|---|---|---|
| `backend/app/seeds/backfill_w2_05_applicability.py` | `—` | `+15` | Использовать единый `_normalize_group_code()` (`CORE-218`) | `F1-6` |
| `backend/app/seeds/dedup_w2_04_subjects_and_media.py` | `—` | `+45` | Очистка всех FK/кэш/outbox ссылок в `run_text_dupes_stage` (`CORE-219`), потоковое чтение + `MAX_PHASH_BYTES` в `run_phashes_stage` (`CORE-225`) | `F1-6` |
| `backend/app/seeds/sanitize_anonymous_materials.py` | `—` | `+25` | `SAVEPOINT` (`begin_nested`) и дедуп в `mask_chunks` (`CORE-220`) | `F1-6` |
| `backend/app/seeds/quarantine_w0_01_pii.py` | `—` | `+10` | `get_sync_cache_redis()` вместо `get_sync_redis()` (`CORE-221`) | `F1-6` |
| `backend/app/seeds/backfill_material_links.py` | `—` | `+10` | Word/digit boundary в `INSTITUTE_BY_NUMBER_SQL` (`CORE-222`) | `F1-6` |
| `backend/app/seeds/fix_library_quality.py` | `—` | `+20` | Поддержка `ПИШ №14` и cleanup временных структур (`CORE-223`) | `F1-6` |
| `backend/app/seeds/backfill_w2_02b_originals.py` | `—` | `+25` | `LIMIT` батчирование и `session.rollback()` в except (`CORE-224`) | `F1-6` |
| `backend/alembic/versions/{71fd826c9ab9,3e56f369acad,f1d62a9a0dd0}*.py` | `35/235/36` | `+30` | Восстановление обратимых `downgrade()` (`CORE-013`) + перевод 17 миграций и `script.py.mako`/`alembic.ini` на LF | `F1-5`, `F1-8` |
| `ml_service/schemas.py` | `46` | `~75` | `max_length` на каждую строку (`8192` / `32768`), cap суммарных символов на запрос (`200_000`) и `max_length` списка в `/embed` и `/rerank` (`INF-005`) | `F1-7` |
| `ml_service/models.py` | `189` | `~210` | Единый `_export_lock` для ONNX-экспорта и `max_seq_length` прокидывание (`INF-006`) | `F1-7` |
| `ml_service/backends.py` | `530` | `~555` | Ограничение runtime `max_length = min(settings.ML_EMBED_MAX_LENGTH, 512)` для эмбеддера и реранкера (`INF-005`) | `F1-7` |
| `deploy/Caddyfile` | `153` | `~185` | Внутренний health endpoint `:2020/healthz`, `@blocked` для `path` со слэшем и без, `request_body max_size` на `/api/search/ai/stream` (`16KB`) и все API | `F1-8` |
| `deploy/pgbouncer/entrypoint.sh` | `53` | `~75` | RFC-экранирование `""` для `userlist.txt`, проброс `statement_timeout`, проверка `stats_users` | `F1-8` |
| `deploy/pgbouncer/pgbouncer.ini` | `22` | `~32` | `stats_users = pgbouncer_stats`, безопасные дефолты `query_timeout`/`idle_transaction_timeout` | `F1-8` |
| `docker-compose.yml` | `441` | `~465` | `BACKEND_WORKERS=2`, healthchecks, проверка лимитов RAM `<= 7680 MiB`, отключение лишнего | `F1-8` |
| `docker-compose.prod.yml` | `850` | `~890` | Non-root user для `redis`, `redis-cache`, `caddy`, mount `users.acl`, Caddy `:2020` healthcheck, `BACKEND_WORKERS`, RAM/ulimit | `F1-8` |
| `.github/workflows/ci.yml` | `255` | `~310` | Блокирующий `pip-audit`/`trivy` (без `continue-on-error: true`), service `pgvector/pgvector:pg16` + `redis` для `alembic upgrade head -> downgrade -1 -> upgrade head` и integration tests | `F1-8` |
| `scripts/backup.sh` | `510` | `~540` | `flock -n 200` lockfile, `env_value()` без уязвимости grep/eval, строгие проверки exit codes | `F1-8` |
| `scripts/restore.sh` | `359` | `~395` | Остановка `pgbouncer` и `tg_collector` до restore, `mc mb --ignore-existing`, верификация `pg_restore` и checksums | `F1-8` |
| `scripts/init_prod_env.py` | `130` | `~175` | Запись `.env.prod` через `os.open(..., 0o600)`, генерация `TG_WEBAPP_DATA_SECRET`, отдельных `BOT_INGEST_TOKEN`/`SCRAPER_INGEST_TOKEN`, `REDIS_APP_PASSWORD` | `F1-8` |
| `.env.example` & `.env.prod.example` | `392` / `258` | `~420` / `~285` | Документирование всех новых env с безопасными дефолтами | `F1-8` |
| `deploy/certs/*.pem` | `—` | **удалить** | Удаление неиспользуемых/устаревших сертификатов (`INF-004`/`INF-011`); `backend/certs/*.pem` перевести на LF | `F1-8` |

---

## 4. Подробная инженерная механика каждого подшага

### Подшаг F1-1: Auth, Cookies, Input Safety, Rate-limit/PoW, `bot_state` & F.4/F.5 API Seams
Закрывает: `API-001..010`, `API-012`, `PEN-002`, `PEN-004`, `PEN-006`, `CORE-003`, `CORE-211`, `CORE-212`, `INF-013` (часть конфигов), + `CORE-217` (BE).

1. **`bot_state_repo.py` + `routers/bot_state.py` + `bot_routers/storage.py` (`API-001`, `CORE-211`, `CORE-212`):**
   - В `bot_state_repo.py` ввести доменное исключение `class BotStateUnavailableError(RuntimeError): pass`. В `get_bot_state`, `set_bot_state`, `delete_bot_state` при `except RedisError as exc:` логировать `warning` (без значений ключа/payload) и делать `raise BotStateUnavailableError("bot state redis unavailable") from exc`.
   - В `routers/bot_state.py` перехватывать `BotStateUnavailableError` -> `raise HTTPException(status_code=503, detail="bot_state_unavailable")`. Добавить валидацию `key` по regex `^[a-zA-Z0-9:_-]{1,128}$` (`422` при нарушении).
   - В `bot_routers/storage.py` (`BackendHttpStorage`) при `status == 503` (и сетевом `httpx.TransportError`) делать до 2 retry с jitter (`0.15s`, `0.45s`) для idempotent `get_data`/`get_state`, а при неисправном `set_data`/`set_state` поднимать `BackendStateUnavailableError` (перехватывается middleware бота с безопасным ответом пользователю «Сервис временно перегружен», не сбрасывая FSM в пустой `{}`).

2. **Cookie `tg_verified` & TMA Anti-Replay (`API-002`, `PEN-004`):**
   - В `routers/auth.py` при установке `tg_verified` и сессионной cookie:
     ```python
     is_https = _is_secure_request(request, settings)
     samesite = "none" if is_https else "lax"
     response.set_cookie(
         key="tg_verified",
         value="1",
         max_age=settings.TG_VERIFIED_COOKIE_TTL_SEC,
         httponly=True,
         secure=is_https,
         samesite=samesite,
         path="/",
     )
     ```
     Это исправляет отбрасывание cookie в Telegram WebView (cross-site iframe/redirect по HTTPS требует `SameSite=None; Secure`), сохраняя работоспособность локального `http://127.0.0.1` (`SameSite=Lax`).
   - В `services/tg_identity.py`: проверять `auth_date` (`abs(now - auth_date) <= settings.TG_WEBAPP_MAX_AGE_SEC`, дефолт `300`), а также вычислять `init_hash = hashlib.sha256(raw_init_data.encode("utf-8")).hexdigest()` и фиксировать одноразовость / burst replay в `redis` (`SET tg_webapp_seen:{init_hash} 1 EX {ttl} NX` — при повторном предъявлении того же `hash` тем же пользователем в течение окна или при подозрении на replay проверять привязку к выданному `session_token` / ограничивать лимитом).

3. **Валидация `client_ip()` (`API-003`):**
   - В `services/rate_limit.py`:
     ```python
     def _parse_valid_ip(raw: str | None) -> str | None:
         if not raw:
             return None
         candidate = raw.strip().split(",")[0].strip()
         try:
             return str(ipaddress.ip_address(candidate))
         except ValueError:
             return None
     ```
   - Заголовок `X-Forwarded-For` / `X-Real-IP` принимается **только если** `request.client.host` входит в `TRUSTED_PROXY_NETWORKS` (предпарсенные `ipaddress.ip_network` из `settings.TRUSTED_PROXY_IPS`, дефолт `127.0.0.0/8,::1/128,172.16.0.0/12,10.0.0.0/8`). При невалидной строке в заголовке не падать и не использовать сырую строку как Redis-ключ — откатываться к `peer_ip` или константе `"invalid-ip"` с отдельным жёстким лимитом.

4. **Rate-limit / PoW на `/me/*` и `/auth/telegram-webapp` (`API-004`, `PEN-006`):**
   - В `routers/profile.py` добавить sliding-window rate-limit (и опциональный PoW-challenge при превышении мягкого порога или анонимном fingerprint без cookie) на `PUT/PATCH/DELETE /me/*` (например, `20 req / 60s` per IP + `10 req / 60s` per `owner_key`).
   - В `routers/auth.py` на `POST /auth/telegram-webapp` добавить отдельный лимит (`10 req / 60s` per IP, `5 req / 60s` per `tg_user_id`), чтобы исключить брутфорс/флуд валидации HMAC.

5. **`NulSafeModel` + ASGI middleware от `\x00` и UTF-16 суррогатов (`API-005`):**
   - PostgreSQL `UTF8` отвергает `0x00` с `CharacterNotInRepertoireError` (`500` на необработанном вводе), а Python/JSON допускает `\ud800..\udfff`, падающие при `encode('utf-8')`.
   - Создать `backend/app/middleware_safety.py`:
     - проверяет декодированные `scope["path"]` и `scope["query_string"]` (после `unquote`) на `\x00` и lone surrogates (`0xD800 <= ord(ch) <= 0xDFFF`);
     - для `application/json` (с ограничением размера по `Content-Length` / чтением чанков не выше лимита) проверяет сырые байты до передачи в роутер на присутствие `\u0000` / `\x00` и суррогатов `\ud800-\udfff` -> возвращает `JSONResponse({"detail": "invalid_characters"}, status_code=400)`.
   - В `schemas.py` определить базовый класс `class NulSafeModel(BaseModel)` с `@model_validator(mode="before")` (рекурсивный обход с пределом глубины `<= 16`), отклоняющий `\x00` и `0xD800..0xDFFF` через `ValueError` (`422`). Перевести на него все входные схемы в `schemas.py`, `schemas_api.py`, `schemas_knowledge.py`, `schemas_structure.py`.

6. **Границы `int32` (`API-006`) и единый `escape_like` (`API-007`):**
   - В `schemas.py` завести `PositiveInt32 = Annotated[int, Field(ge=1, le=2_147_483_647)]` и `NonNegInt32 = Annotated[int, Field(ge=0, le=2_147_483_647)]`. Проставить во всех `Path(...)`, `Query(...)` и Pydantic ID/offset/limit (кроме `tg_user_id`, который `int64`: `le=9_223_372_036_854_775_807`!). Исключить `OverflowError` (`asyncpg` `DataError` -> `500`) при передаче `9999999999999`.
   - В `services/text_safety.py`:
     ```python
     def escape_like(value: str, escape_char: str = "\\") -> str:
         return (
             value.replace(escape_char, escape_char * 2)
             .replace("%", f"{escape_char}%")
             .replace("_", f"{escape_char}_")
         )
     ```
     Заменить все `.ilike(f"%{q}%")` в `materials_repo.py`, `search_repo.py`, `directory_repo.py`, `teachers_repo.py`, `structure_repo.py`, `autocomplete.py` на `.ilike(f"%{escape_like(q)}%", escape="\\")`.

7. **Секреты fail-closed, `require_admin` и `X-TG-User-Id` (`API-008`, `API-009`, `API-010`, `INF-013`):**
   - В `auth.py`: `resolve_hmac_secret()` в prod (`ENVIRONMENT in ("prod", "production")`) при пустом/дефолтном секрете поднимает `RuntimeError` на этапе старта (`lifespan` в `main.py`), в dev/test допускает детерминированный эфемерный dev-ключ только при явном `ENVIRONMENT=dev|test`.
   - `is_admin_token(token)` и `require_admin(...)`: строго через `hmac.compare_digest(provided.encode("utf-8"), expected.encode("utf-8"))` (без короткого замыкания и исключений при разной длине, проверяя непустой `expected`). Токены `BOT_INGEST_TOKEN`, `SCRAPER_INGEST_TOKEN`, `ADMIN_API_TOKEN` обязаны быть различными в prod (валидация при старте).
   - В `deps.py`: `require_tg_user_id(x_tg_user_id: str = Header(..., alias="X-TG-User-Id")) -> int`: парсит `int`, проверяет `1 <= uid <= 9_223_372_036_854_775_807`, иначе `HTTPException(422, detail="invalid_tg_user_id")`. Применить в `/internal/ugc/materials`, `/internal/upload-prefs` и всех `/internal/bot/*`, `/internal/tg/*`.

8. **Стыки F.4/F.5 (`API-012`, `CORE-003`, `CORE-217`):**
   - `MaterialListOut.description: str | None = None` (`schemas_api.py`): в `materials_repo.py` возвращать усечённое до `300` символов, очищенное через `clean_public_text` (или уже санитизированное) описание материала для отображения карточек в F.4.
   - Единый `owner_key` и merge `upload_prefs` (`upload_prefs.py` + `profile.py`):
     - Канонический ключ: `canonical_key = owner_key_web(hash_token(tg_anon_token(tg_user_id)))` (`web:<sha256>`), единый с `06_PHASE_F5` (`TGB-CODE-013`).
     - При чтении/записи с переданным `tg_user_id` проверять в `redis`: если канонического ключа нет или нужен одноразовый merge, подтягивать старые ключи `tg:<hmac>` и `legacy_tg_owner_key(tg_user_id)`, объединять поля (приоритет у канонического ключа при конфликте, незаполненные берутся из legacy), сохранять в канонический ключ с TTL и удалять устаревшие ключи.
     - `UploadPrefsIn`: использовать `payload.model_dump(exclude_unset=True)` (частичный merge вместо перезаписи `None` полей, которые пользователь не передавал — важно для F.4/F.5).
   - `GET /structure/groups` (`CORE-217`): добавить `offset: NonNegInt32 = Query(0)` и `limit: int = Query(50, ge=1, le=200)`, в `StructureGroupsPageOut` возвращать `total`, `offset`, `limit`, `has_more = (offset + len(items)) < total`.

---

### Подшаг F1-2: Транзакционные границы & ООП-декомпозиция монолитов
Закрывает: `CORE-001`, `CORE-002`, `CORE-008`, `CORE-010`, `CORE-011`, `CORE-101`, `CORE-102`, `CORE-203` (часть I/O), `CORE-208`, `PEN-001`.

**Инвариант:** внутри `async with async_session_maker()` и открытой транзакции `PgBouncer` запрещены любые сетевые вызовы (MinIO, `httpx`, DeepSeek, ML-service, Telegram Bot API, Redis I/O с ретраями), `flock` и тяжёлый CPU (`asyncio.to_thread` над файлами/PDF).

1. **Единый паттерн разрыва транзакции (`CORE-001`, `CORE-002`, `CORE-008`):**
   - **Чтение -> подготовка -> I/O -> короткий commit:**
     1. Короткий `async with db.begin():` читает необходимые DTO/dataclass/row-снапшот (или сразу `await db.rollback()` после SELECT-чтения в read-only хендлерах, чтобы не оставлять `idle in transaction` в `PgBouncer`).
     2. Вне сессии выполняются `minio.stat_object` / `put_object` / `get_object`, `ml_client`, `llm_client`, `ssrf_guard`, `tg_alerts`.
     3. Короткий `async with db.begin():` фиксирует результат/статус или пишет событие в `outbox_events`.
   - Удалить все вызовы синхронного `SessionLocal()` из `async def` маршрутов/сервисов (`reports_service.py`, `discovery_autopilot.py`, `source_commands.py`, `materials_service.py`), переводя их на переданную `AsyncSession` или короткие асинхронные factory-сессии `async_session_factory()`.

2. **Декомпозиция `reports_service.py` (`970 L` -> 3 файла <= `350 L`, `CORE-010`):**
   - `reports_service.py` (`~310 L`): приём жалоб от пользователей (`submit_report`), валидация target, чтение списков/деталей жалоб.
   - `reports_triage.py` (`~340 L`): `ReportsTriageService` — взятие жалобы в работу, склейка дублей, принятие решения (`dismiss`, `quarantine`, `rollback`), начисление репутации/санкций.
   - `reports_rollback.py` (`~290 L`): `ReportsRollbackService` — откат материала/комментария/версии, постановка `outbox_events` на удаление Clean/Preview объектов и реиндекс, без `MinIO remove_object` внутри SQL-транзакции.

3. **Декомпозиция `discovery_autopilot.py` (`1159 L` -> 3 файла <= `390 L`, `CORE-011`):**
   - `discovery_autopilot.py` (`~390 L`): координация run-цикла автопилота, распределение работы по шагам (сначала DB fetch кандидатов -> закрытие сессии -> `DiscoveryProbeClient` -> `DiscoveryDecisionEngine` -> короткий DB commit batch). Заменить блокирующий `fcntl.flock` / синхронные задержки в `async` на Redis distributed lock (`redis_lock` из `redis_client.py`) или асинхронный guard.
   - `discovery_probes.py` (`~360 L`): `DiscoveryProbeClient` — `HEAD`/`GET` пробы с использованием `ssrf_guard`, таймаутами `http_clients.py` и парсингом метаданных.
   - `discovery_decisions.py` (`~340 L`): `DiscoveryDecisionEngine` — чистая доменная логика правил отбора, дедупликации доменов, расчёта приоритета.

4. **Декомпозиция `source_commands.py` (`1147 L` -> 3 файла <= `420 L`, `CORE-011`, `PEN-001`):**
   - `shared/mai_common/ssrf_core.py` (`~140 L`, stdlib-only, пригодно и для `scraper`!) + `backend/app/services/ssrf_guard.py` (`~130 L`):
     - запрет схем кроме `http`/`https`, запрет userinfo (`user:pass@host`), проверка всех A/AAAA адресов до коннекта;
     - блокировка `is_private`, `is_loopback`, `is_link_local`, `is_multicast`, `is_reserved`, `is_unspecified`, CGNAT `100.64.0.0/10`, IPv6 `::ffff:0:0/96` mapped IPv4, IPv6 ULA `fc00::/7`;
     - ручная обработка редиректов (`follow_redirects=False`, max 5 хопов, на каждом шаге перепроверка URL + DNS и подключение по проверенному IP / с `Host` header или pinned resolver против DNS rebinding).
   - `source_registration.py` (`~320 L`): `SourceRegistrationService` — создание/обновление `ScrapeSource`, пресеты конфигов.
   - `source_commands.py` (`~420 L`): тонкий командный маршрутизатор админских и scraper-команд, использующий `ssrf_guard` до открытия транзакции записи.

5. **Декомпозиция `llm_client.py` (`872 L` -> 2 файла <= `430 L`, `CORE-101`, `CORE-102`, `CORE-208`):**
   - `llm_client.py` (`~430 L`): `DeepSeekClient`, retry/backoff на `429/5xx`, circuit-breaker (async Redis через `get_async_redis()`, никаких sync `redis` вызовов из event loop!), sync-вызовы в воркерах оставляются через явный `SyncDeepSeekClient` или `http_clients.get_sync_http_client()`.
   - `llm_streaming.py` (`~330 L`): единая функция `stream_deepseek_chat()` — удаление дубля `chat_stream`, асинхронный генератор SSE-чанков с гарантированной финализацией бюджета в `finally:`.
   - `http_clients.py` (`CORE-102`): единый реестр `httpx.AsyncClient` (один пул на lifespan `FastAPI`) + `httpx.Client` (для Celery workers) с лимитами соединений (`max_connections=100`, `max_keepalive_connections=20`, `keepalive_expiry=30s`) и явным `aclose()` в `lifespan`.
   - `alerts_service.py` (`CORE-208`): отправка Telegram-алертов через общий `http_clients.get_async_http_client()`, catch-all с bounded timeout `3.0s`, никогда не держит `AsyncSession`.

---

### Подшаг F1-3: Потоковые скачивания, Range/206, честный инкремент `downloads` и RAM/Upload Hardening
Закрывает: `STR-002`, `API-011`, `CORE-107`, `CORE-209`, `PEN-005`, `STR-008`, `PII-004` (политика-стык с F.2).

1. **Выделение `material_download_service.py` и `material_links_service.py` (`materials_service.py` `833 L -> ~450 L`, `materials.py` `634 L -> ~490 L`):**
   - Перенести логику связей/дублей материалов в `material_links_service.py` (`~220 L`).
   - Перенести логику выдачи файлов и превью в `material_download_service.py` (`~280 L`):
     - **Политика `PII-004` (стык с F.2):** в `material_download_service.py` ввести `_BLOCKED_SANITIZATION_STATUSES_BASE = {"quarantine", "failed", "rejected", "pending"}` и проверку:
       ```python
       blocked = set(_BLOCKED_SANITIZATION_STATUSES_BASE)
       if settings.BLOCK_LEGACY_UNSANITIZED_DOWNLOADS:
           blocked.add("legacy")
       if material.sanitization_status in blocked and not is_admin:
           raise HTTPException(status_code=403, detail="material_pending_sanitization")
       ```
       В F.1 по умолчанию `BLOCK_LEGACY_UNSANITIZED_DOWNLOADS=False` (чтобы не сломать отдачу 64 legacy-файлов до их переобработки), в F.2 флаг переключается в `True` по завершении санитизации legacy-очереди.
     - **Проверка `stat_object` до стрима (`CORE-001`):** метаданные файла (`clean_key`, `size`, `mime`, `filename`, `sanitization_status`) читаются из `AsyncSession`, сессия закрывается (`await db.commit()` / `rollback()`), затем вне сессии делается `await asyncio.to_thread(storage.stat_object, object_key)`.

2. **Поддержка `Accept-Ranges: bytes`, `HTTP 206` и `HTTP 416` (`STR-002`, `CORE-209`):**
   - Парсер `Range: bytes=<start>-<end>` (single-range; для `multipart` возвращать либо первый диапазон, либо полный `200`, либо `416` при невалидном синтаксисе — стандартно для PDF-вьюера `pdfjs-dist` и браузеров поддерживается single-range `bytes=start-end` / `bytes=start-` / `bytes=-suffix`):
     - Валидный range -> `status_code = 206 Partial Content`, заголовки:
       - `Accept-Ranges: bytes`
       - `Content-Range: bytes {start}-{end}/{total_size}`
       - `Content-Length: {end - start + 1}`
       - `ETag`, `Cache-Control`
     - Диапазон вне `[0, total_size - 1]` или `start > end` -> `status_code = 416 Range Not Satisfiable`, `Content-Range: bytes */{total_size}`.
     - Без `Range` -> `status_code = 200 OK`, `Accept-Ranges: bytes`, `Content-Length: {total_size}`.
   - В `material_delivery.py` открывать поток MinIO через `client.get_object(bucket, key, offset=start, length=chunk_total_len)` и читать чанками `64 KiB` через `stream(65536)` с обязательным `try ... finally: response.close(); response.release_conn()`.

3. **Честный инкремент `downloads` (`STR-002` — причина `0 -> 25` вместо `12`):**
   - Проблема в текущем коде: `BackgroundTask` в Starlette выполняется **даже при `ClientDisconnect`**, и каждый range-запрос `pdfjs-dist` дополнительно накручивает счётчик.
   - Решение:
     - Стриминговый async-генератор отслеживает `bytes_sent` и `completed = False`:
       ```python
       try:
           async for chunk in deliver_object_chunks(...):
               bytes_sent += len(chunk)
               yield chunk
           if bytes_sent == expected_len:
               completed = True
       except (asyncio.CancelledError, GeneratorExit):
           completed = False
           raise
       finally:
           await close_minio_stream()
           if completed and not is_preview and _should_count_download(is_range, start, end, total_size):
               # Дедуп окна (например 10 мин per material_id + ip/user в redis) или прямой атомарный инкремент в новой короткой сессии
               await record_completed_download(material_id, actor_key)
       ```
     - `_should_count_download`: `True` только для полного скачивания (`200 OK`) или первого полного чанка/скачивания диапазона `start == 0 and end == total_size - 1` (`206` всего файла), и **не** для range-подгрузок страниц `pdfjs` (`bytes=65536-131071`) и не при разрыве соединения до отправки `expected_len` байт! (Дополнительно: `record_completed_download` может иметь краткое Redis-окно дедупа `SET dl_dedup:{mid}:{actor_hash} 1 EX 60 NX` либо инкрементировать честно каждое завершённое полное скачивание, строго соответствуя контракту теста: 12 полных скачиваний = `+12`, оборванные = `+0`, `206` мелкие range = `+0`).

4. **Потоковый `upgrade_material_original` и `ugc_photos` / `ingest` (`API-011`, `CORE-107`, `PEN-005`, `STR-008`):**
   - `upgrade_material_original()` (`routers/materials.py` + `material_download_service.py`): убрать `await file.read()` в RAM; принимать через `SpooledUpload` (`SpooledTemporaryFile(max_size=2*1024*1024)`), проверять `MAX_UPLOAD_SIZE_BYTES`, magic bytes + SHA-256 потоково по чанкам `64 KiB`, загружать в `quarantine-raw/` через `minio.put_object(..., length=size)` с закрытием временного файла в `finally`.
   - `ugc_photos.py` (`CORE-107`): обрабатывать прикреплённые фото строго по одному в цикле с `with tempfile.SpooledTemporaryFile(...)` / явным закрытием PIL `Image` контекст-менеджером и немедленным удалением временного ресурса на каждой итерации, не держа все файлы одновременно открытыми в памяти.
   - `routers/ingest.py` (`STR-008`): вынести проверку дубликатов SHA-256 / source URL до тяжёлых операций и постановки задач, закрыть лишние промежуточные транзакции; запретить path traversal в `filename` (`Path(filename).name` + sanitize, `PEN-005`).

---

### Подшаг F1-4: Workers, Outbox Relay & LLM Stream Resilience
Закрывает: `CORE-201`, `CORE-202`, `CORE-204`, `CORE-205`, `CORE-206`, `CORE-207`, `CORE-210`, `CORE-104` (доп.).

1. **Идемпотентный Celery retry после переноса из `quarantine-raw/` (`CORE-201`, `CORE-202`):**
   - В `worker_pipeline.py` и `worker_sanitization.py`:
     - При старте таски проверить состояние в БД (`material.sanitization_status`, `material.s3_clean_key`, `material.s3_quarantine_key`).
     - Если объект в `quarantine-raw/` отсутствует (`S3Error` `NoSuchKey`), не падать сразу: проверить существование `s3_clean_key` в MinIO (`stat_object`).
     - Если `clean/` уже присутствует и `sanitization_status == 'clean'` (значит предыдущая попытка упала уже после копирования в `clean/` и удаления исходника, до постановки/выполнения индексации) — считать этап санитизации успешно завершённым и продолжить/передать управление `worker_indexing`!
     - Если нет ни `quarantine-raw/`, ни `clean/` — пометить `sanitization_status = 'missing_object'` / `moderation_status = 'quarantine'` и не крутить бесконечные ретраи (`Don't retry permanently lost objects`).

2. **`worker_indexing.py`: transient `MLServiceError` & поздний `approved` (`CORE-204`, `CORE-210`):**
   - Разделять ошибки на:
     - **Transient (`MLServiceError`, `httpx.TransportError`, `httpx.TimeoutException`, `502/503/504`)**: вызывать `raise self.retry(exc=exc, countdown=min(300, 15 * (2 ** self.request.retries)))`. Не сбрасывать существующие чанки и не ставить материал в `rejected`/`failed`!
     - **Permanent (битый/пустой файл, ошибка схемы)**: фиксировать `indexing_status = 'failed'`, `last_error`.
   - Критичный инвариант (`CORE-204`): `moderation_status` переводится в `'approved'` (если материал прошёл авто-модерацию и `sanitization_status == 'clean'`) **только в финальном коммите после успешного создания `document_chunks` и записи их embedding-векторов**. До завершения индексации материал не видим публично как `approved` (либо остаётся в `'pending_index'`/`'quarantine'`).
   - Защита от гонки с delete/takedown (`CORE-210`): в финальном коммите `worker_indexing.py` делать условный `UPDATE materials ... WHERE id = :id AND moderation_status NOT IN ('rejected', 'deleted', 'takedown') RETURNING id`. Если материал был отклонён/снят за время долгой ML-индексации — откатить вставку чанков (или сразу проверить перед коммитом под `SELECT ... FOR UPDATE`), не воскрешая снятый материал!

3. **`worker_relay.py`: UUID `locked_by` и poison `outbox_events` (`CORE-205`, `CORE-206`):**
   - В `worker_relay.py` генерировать валидный UUID на старт воркера (`_WORKER_ID = str(uuid.uuid4())`), передавать корректный UUID в запрос claim batch (`locked_by = CAST(:worker_id AS uuid)` или строковое представление UUID, совпадающее с типом колонки в БД — проверить `outbox_events.locked_by`).
   - При выборке и разборе `payload` в `worker_relay.py`: оборачивать `json.loads(event.payload)` в `try ... except (json.JSONDecodeError, TypeError, ValueError) as exc:`. Помечать такую запись как dead-letter (`status = 'dead'`, `attempts = max_attempts`, `last_error = f"poison_payload: {exc}"`, `locked_by = NULL`, `locked_at = NULL`) и логировать `error` — это навсегда исключает бесконечный цикл блокировки релея на одном битом событии.

4. **Устойчивость LLM stream usage (`CORE-207`, `CORE-104`):**
   - В `llm_streaming.py` и `llm_budget.py`:
     - Перед вызовом DeepSeek резервировать консервативную оценку бюджета через Lua-скрипт.
     - В блоке `finally:` стрима, если `usage` из финального SSE-чанка не получен (клиент оборвал соединение или сеть упала на середине ответа), рассчитывать upper-bound фактически отправленных токенов по накопленным символам (`max(estimated_prompt_tokens, len(acc_chars) // 3)`) и фиксировать фактический расход/возврат остатка резерва в `llm_budget:{date}:*`, чтобы не утекал бюджет и не обнулялся учёт.
     - В `rag_prompts.py` проверять жесткий потолок символов перед сериализацией запроса (`max_prompt_chars`), обрезая наименее релевантные чанки с конца.

---

### Подшаг F1-5: Производительность БД, точный SQL гибридного поиска и миграция `M1`
Закрывает: `STR-003`, `STR-004`, `STR-005`, `STR-006`, `CORE-004`, `CORE-005`, `CORE-006`, `CORE-007`, `CORE-009`, `CORE-012`, `CORE-013`, `CORE-108`.

1. **Точный SQL-паттерн гибридного поиска `document_chunks` (`STR-003`, `chunk_filters.py` + `search_repo.py`):**
   - На живом стенде проверено: `PostgreSQL 16.16`, `pgvector 1.0.0`. Поддерживаются `hnsw.iterative_scan = relaxed_order` и `hnsw.max_scan_tuples = 20000`.
   - Проблема старого SQL: `WHERE c.material_id IN (SELECT id FROM scope)` приводил к переиндексированию/seq-scan или отключению HNSW на широком скоупе и медленному повторному скану `scope` для `text_matches`.
   - Целевая архитектура в `chunk_filters.py` + `search_repo.py`:
     - В read-only транзакции перед выполнением запроса выставлять:
       ```sql
       SET LOCAL hnsw.ef_search = 100;
       SET LOCAL hnsw.iterative_scan = relaxed_order;
       SET LOCAL hnsw.max_scan_tuples = 20000;
       ```
     - **Вариант A — С фильтром области (`WITH_SCOPE`):**
       Использовать `scope AS MATERIALIZED (...)`, где `scope` — материализованный список `id` (и метаданных материала `m.title`, `m.material_type`, `m.course`, `m.discipline`, `m.subject_id` — не нужно повторно джойнить `materials` в финале!).
       Внутри `vector_matches`:
       - Для **широких и любых общих скоупов** (или единым планом после `ANALYZE document_chunks`, проверенным на живом стенде: `83.290 ms` при `inst=8`, 43612 чанков!):
         ```sql
         WITH scope AS MATERIALIZED (
             SELECT m.id, m.title, m.type AS material_type, m.course, m.discipline, m.subject_id
             FROM materials m
             WHERE m.moderation_status = 'approved'
               -- <scope predicates>
         ),
         vector_matches AS (
             SELECT c.id, c.material_id,
                    (1.0 - ((c.embedding::halfvec(1024)) <=> CAST(:qvec AS halfvec(1024)))) AS vec_sim
             FROM document_chunks c
             WHERE c.embedding IS NOT NULL
               AND EXISTS (SELECT 1 FROM scope s WHERE s.id = c.material_id)
             ORDER BY (c.embedding::halfvec(1024)) <=> CAST(:qvec AS halfvec(1024))
             LIMIT 40
         ),
         text_matches AS (
             SELECT c.id, c.material_id,
                    ts_rank(c.search_tsv, plainto_tsquery('russian', :qtext)) AS fts_rank
             FROM scope s
             JOIN document_chunks c ON c.material_id = s.id
             WHERE c.search_tsv @@ plainto_tsquery('russian', :qtext)
             ORDER BY fts_rank DESC
             LIMIT 40
         )
         ```
       - **Примечание для сверх-узких скоупов (например, 1 предмет + 1 тип <= ~1500 чанков):** `EXISTS` + `hnsw.iterative_scan=relaxed_order` при редком совпадении (`< 2%`) может просканировать до `max_scan_tuples=20000`, поэтому `chunk_filters.py` сначала делает лёгкий `SELECT COUNT(*) FROM scope` (или оценку кардинальности, < 1 ms), если `scope_materials_count <= 20` (типичный предмет = 10–15 материалов, ~1000 чанков, ~133 ms без HNSW или быстрее с `ix_chunks_material_with_embed`), допускается fallback на прямой scan по `JOIN scope s ON s.id = c.material_id` (`NO HNSW` / `MATERIALIZED`) либо единый `EXISTS` с контролируемым `max_scan_tuples`. Замеры на живой БД (`inst=8, subj=7, lecture`): `JOIN scope` сократил `text_matches` со `170+ ms` до `6.845 ms`, а `EXISTS` + `iterative_scan=relaxed_order` на широком `inst=8` показал `83.290 ms` с реальным `Index Scan using ix_chunks_embedding_hv`!
     - **Вариант B — Без скоупа (`NO_SCOPE`):**
       - `vector_matches` идёт напрямую по `ix_chunks_embedding_hv` (`WHERE c.embedding IS NOT NULL ORDER BY (c.embedding::halfvec(1024)) <=> CAST(:qvec AS halfvec(1024)) LIMIT 40`).
       - `text_matches` оптимизируется двухступенчато: сначала `LIMIT 200` кандидатов по GIN `ix_chunks_search_tsv` (без вычисления `ts_rank` по 7000 TOAST-значений!), затем во внешнем подзапросе `ts_rank` и `ORDER BY fts_rank DESC LIMIT 40`. Это убирает пик 6253 buffer reads / 256 ms на частых словах вроде «физика».

2. **Счётчики и выборки каталога / дерева (`STR-004`, `STR-005`, `CORE-006`, `CORE-007`, `CORE-108`):**
   - `materials_repo.py`:
     - Заменить два отдельных SQL-запроса (`SELECT COUNT(*)` + `SELECT ... LIMIT/OFFSET`) на один запрос с `COUNT(*) OVER() AS _total_count` (или при `offset == 0 and len(rows) < limit` вообще не считать `COUNT`). При `offset >= total` возвращать `[]` и корректный `total` из кэшированного или lightweight fallback count только при пустой странице.
     - Исключить лишний `LEFT JOIN material_applicability` в запросах каталога, когда не переданы фильтры по программе/семестру/группе (`program_id`/`group_id`/`semester`).
   - `tree_repo.py`: убрать дублирующиеся коррелированные подзапросы в `get_tree_nodes` / `get_subject_materials`, используя агрегацию по `material_scope.py` и CTE.
   - `directory_repo.py`, `og.py`, `threads.py` (`CORE-108`): в `og.py` строго фильтровать `moderation_status = 'approved'`, чтобы приватные/карантинные материалы никогда не отдавали даже метаданные/OG-теги.

3. **Конкурентные блокировки `teachers_repo.py` и `votes_repo.py` (`CORE-004`, `CORE-005`):**
   - В `teachers_repo.py` (при добавлении/редактировании/удалении отзыва) брать `SELECT id FROM teachers WHERE id = :tid FOR UPDATE` перед пересчётом `avg_rating` / `reviews_count` агрегатами по `teacher_reviews`, или делать атомарный CTE `WITH agg AS (...) UPDATE teachers SET avg_rating = agg.avg_r, reviews_count = agg.cnt ...`.
   - В `votes_repo.py` аналогично сериализовать изменение голоса на паре `(entity_type, entity_id, owner_key)` через `INSERT ... ON CONFLICT DO UPDATE` + блокировку целевой записи / атомарный дельта-инкремент, исключая потерянные обновления.

4. **Миграция Alembic `M1` (`b7c8d9e0f112`, `down_revision = 'a6b7c8d9e011'`, `CORE-009`, `CORE-012`, `CORE-013`, `STR-004`, `STR-006`):**
   - Подробнее — см. Раздел 5. Ключевые действия в `M1`:
     - Удаление ~20.4 MB неиспользуемых индексов (`DROP INDEX CONCURRENTLY IF EXISTS ...` с `autocommit_block()`).
     - Создание частичных составных индексов на `materials` для `sort=score` и `sort=downloads` + индекс для `material_applicability` (`CREATE INDEX CONCURRENTLY IF NOT EXISTS`).
     - Добавление `CHECK` ограничений (`votes.value IN (-1, 1)` и `anon_favorites.entity_type IN ('group', 'subject', 'teacher', 'material')` — с пре-проверкой `NOT VALID` -> `VALIDATE CONSTRAINT`, предварительно убедившись в чистоте данных).
     - `ANALYZE document_chunks; ANALYZE materials; ANALYZE material_applicability; ANALYZE teachers;` (решает проблему `n_live_tup=10` в `document_chunks`!).
     - Ремонт `downgrade()` в исторических миграциях `71fd826c9ab9`, `3e56f369acad`, `f1d62a9a0dd0` (`CORE-013`), чтобы `alembic downgrade` в CI не падал с `NotImplementedError`.

---

### Подшаг F1-6: Надёжность Seeds и Maintenance-скриптов (`CORE-218..225`)
Закрывает: `CORE-218` .. `CORE-225`.

| ID | Файл | Точный механизм исправления |
|---|---|---|
| `CORE-218` | `seeds/backfill_w2_05_applicability.py` | Заменить локальную нормализацию кода группы на импорт/единую функцию `_normalize_group_code(code)` (совпадающую со `structure_repo` и `naming_core`: единый trim, верхний регистр, дефисы `М8О-101Б-24`). |
| `CORE-219` | `seeds/dedup_w2_04_subjects_and_media.py` | В `run_text_dupes_stage`: перед удалением/архивацией дубликата переносить/очищать **все** зависимые ссылки (`material_applicability`, `material_links`, `reports`, `anon_favorites`, `votes`, `outbox_events` / удаление чанков и MinIO-ключей), а не только часть таблиц. |
| `CORE-220` | `seeds/sanitize_anonymous_materials.py` | В `mask_chunks`: оборачивать обновление чанка/группы в `with session.begin_nested():` (savepoint) и выполнять дедупликацию `material_id`/`chunk_index` до массового update, логируя и пропуская единичный сбой без отката всего батча. |
| `CORE-221` | `seeds/quarantine_w0_01_pii.py` | Заменить `get_sync_redis()` на `get_sync_cache_redis()` (`redis-cache:6379`) для сброса/бампа версий кэша `ai_answer:v6:*` и каталога; не трогать `redis` брокера Celery! |
| `CORE-222` | `seeds/backfill_material_links.py` | В `INSTITUTE_BY_NUMBER_SQL` использовать строгое позиционное совпадение границ слова/числа (`(?<![0-9])№?\s*1(?![0-9])` в PostgreSQL regex `\y`/`(^|[^0-9])1([^0-9]|$)`), исключая ложное сопоставление института №1 текстам с «10», «11», «12», «14». |
| `CORE-223` | `seeds/fix_library_quality.py` | Добавить обработку `ПИШ №14` (Передовая инженерная школа МАИ) в маппинг институтов и гарантированный cleanup временных/промежуточных коллекций и файлов после выполнения. |
| `CORE-224` | `seeds/backfill_w2_02b_originals.py` | Перевести выборку на батчи (`LIMIT 500` по `id > last_id`), добавить `session.rollback()` в `except` и `session.close()` в `finally`, чтобы не копить мегабайты ORM identity map и не держать долгие транзакции. |
| `CORE-225` | `seeds/dedup_w2_04_subjects_and_media.py` | В `run_phashes_stage`: проверять `obj_stat.size <= settings.MAX_PHASH_IMAGE_BYTES` (например, `50 MiB`), скачивать через `stream()` во временный файл / ограниченный буфер и закрывать MinIO response + Pillow image в `finally`. |

---

### Подшаг F1-7: Защита ML-Service от DoS/OOM и развязка таймаутов (`INF-005`, `INF-006`)
Закрывает: `INF-005`, `INF-006`.

1. **Входные ограничения в `ml_service/schemas.py` (`INF-005`):**
   - `EmbedRequest`:
     - `texts: list[Annotated[str, Field(min_length=1, max_length=8192)]] = Field(..., min_length=1, max_length=64)`
     - `@model_validator(mode="after")`: суммарная длина `sum(len(t) for t in self.texts) <= 131_072` (128 KiB текста на запрос -> отсекает DoS/OOM до токенайзера).
   - `RerankRequest`:
     - `query: str = Field(..., min_length=1, max_length=2048)`
     - `documents: list[Annotated[str, Field(min_length=1, max_length=8192)]] = Field(..., min_length=1, max_length=100)`
     - `@model_validator(mode="after")`: `sum(len(d) for d in self.documents) <= 200_000`.

2. **Runtime `max_length=512` и единый ONNX export lock (`INF-005`, `INF-006`):**
   - В `ml_service/backends.py`: во всех вызовах токенайзера (`embed_onnx`, `embed_torch`, `rerank_onnx`, `rerank_torch`) принудительно выставлять `max_length=min(settings.ML_EMBED_MAX_LENGTH, 512), truncation=True`. (Для ONNX INT8/ORT `USER-bge-m3` это критично, чтобы один документ в 8192 токенов не раздул attention-тензор до OOM внутри `mem_limit: 2560m`).
   - В `ml_service/models.py`: заменить возможные раздельные локи на единый межпотоковый/файловый `_export_lock = threading.Lock()` + `fcntl.flock` (если экспортируется на общий том `mai_svalka_hf_cache`), защищающий одновременно экспорт эмбеддера и реранкера от параллельной гонки записи в ONNX-кэш.
   - В `backend/app/services/ml_client.py`: развязать таймауты:
     - ожидание в очереди backpressure (`ML_QUEUE_TIMEOUT_SEC`, по умолчанию `2.0s` / `X-Queue-Timeout`) отдельно от HTTP read timeout (`ML_HTTP_READ_TIMEOUT_SEC = 15.0s` для live search и `45.0s` для bulk indexing);
     - единый `httpx.Timeout(connect=3.0, read=timeout, write=5.0, pool=3.0)`.

---

### Подшаг F1-8: Инфраструктура, Производительность `/teachers/{id}`, Docker, Caddy, PgBouncer, CI, DR и LF
Закрывает: `STR-001`, `STR-007`, `INF-001..004`, `INF-007..013`.

1. **Многоворкерный `uvicorn` и оптимизация `GET /teachers/{id}` (`STR-001`):**
   - **Проблема:** 1 воркер `uvicorn` + синхронное выполнение `sanitize_review_text` + двойного `censor_mask(mask_contacts(...))` на 20 отзывах прямо в event loop при удержании PgBouncer `AsyncSession` вызывает деградацию `p99` под нагрузкой.
   - **Исправление:**
     - `docker-compose.yml` и `docker-compose.prod.yml`: запускать `uvicorn app.main:app --host 0.0.0.0 --port 8000 --workers ${BACKEND_WORKERS:-2} --no-server-header`. Проверить `mem_limit` `backend` (`512m` в dev достаточно для 2 воркеров без PyTorch ~130–160 MB каждый; в prod — `768m`–`1024m` для `2–4` воркеров).
     - В `services/public_sanitize.py` + `routers/teachers.py` + `routers/tree.py`:
       1. Загружать данные преподавателя и отзывы в короткой `AsyncSession` и **сразу закрывать сессию** (`await db.rollback()`).
       2. Кэшировать уже санитизированные отзывы в `redis-cache` по ключу `teacher:reviews:v1:{teacher_id}:{reviews_fingerprint}:{limit}:{offset}` с TTL `300s` (сбрасывается по версионному ключу `teacher:ver:{teacher_id}` при изменении отзыва/жалобы).
       3. При cache miss устранить дублирующий вызов regex (`sanitize_review_text` вызывается 1 раз на отзыв, а не дважды) и вынести цикл по 20 отзывам в `await asyncio.to_thread(_sanitize_reviews_batch, raw_reviews)`.

2. **`deploy/Caddyfile` (`INF-001`, `PEN-003`):**
   - Добавить внутренний health-сервер в `Caddyfile`:
     ```caddyfile
     :2020 {
         respond /healthz "ok" 200
     }
     ```
     (Не светит наружу; healthcheck в `docker-compose.prod.yml` опрашивает `http://127.0.0.1:2020/healthz`, вместо прежнего запроса к `:80`, который мог падать или редиректить).
   - Исправить `@blocked`:
     ```caddyfile
     @blocked {
         path /metrics /metrics/* /internal /internal/* /admin /admin/*
     }
     respond @blocked 404
     ```
     (Закрывает обход вида `/internal/` и `/metrics/`, при этом `/api/admin/*` идёт через auth middleware backend либо закрывается IP/токеном по конфигурации).
   - Добавить `request_body { max_size 16KB }` специально на `/api/search/ai*` (включая `/api/search/ai/stream`) и `64KB` на обычные JSON-роуты, сохраняя `55MB` только на `/api/materials/upload*` и `/api/ugc/*`.

3. **`deploy/pgbouncer/entrypoint.sh` & `pgbouncer.ini` (`INF-002`):**
   - В `entrypoint.sh`: экранировать двойные кавычки в пароле для `userlist.txt` по стандарту PgBouncer (`"user" "pa""ss"`):
     `escaped_pass=$(printf '%s' "$DB_PASSWORD" | sed 's/"/""/g')`.
   - Добавить проброс `statement_timeout` и `idle_in_transaction_session_timeout` в `pgbouncer.ini` / `server_reset_query` / PostgreSQL role options (`statement_timeout=15000`, `idle_in_transaction_session_timeout=30000`).
   - В `pgbouncer.ini`: задать `stats_users = ${POSTGRES_USER}, pgbouncer_stats` (ранее пустое значение делало невозможным `SHOW STATS` для мониторинга).

4. **`docker-compose.prod.yml` + Redis ACL (`INF-003`, `INF-004`, `STR-007`):**
   - Создать `deploy/redis/users.acl`:
     - `user default off`
     - `user appuser on >${REDIS_PASSWORD} ~* &* +@all -FLUSHALL -FLUSHDB -CONFIG -DEBUG -SHUTDOWN -SLAVEOF -REPLICAOF`
     - Запустить `redis` и `redis-cache` в `docker-compose.prod.yml` с `--aclfile /etc/redis/users.acl` (смонтирован `:ro`) и non-root `user: "999:999"` (предварительно проверив/задав права `chown` на named volume в entrypoint или `--user redis`).
   - Перевести `caddy` в `docker-compose.prod.yml` на non-root (или `cap_drop: ALL` + `NET_BIND_SERVICE`, writable только `/data` и `/config`), `healthcheck` на `http://127.0.0.1:2020/healthz`.
   - `STR-007`: проверить бюджет RAM dev (сумма `mem_limit` остаётся `7680 MiB <= 7.6 GiB` WSL) — добавить запас `db` `shared_buffers` / `work_mem` в `docker-compose*.yml` и проверить ограничения MinIO (`MINIO_API_REQUESTS_MAX=200`, `MINIO_API_REQUESTS_DEADLINE=30s`) чтобы при параллельных стримах не уходить в OOM в `384m`.
   - Удалить мёртвые файлы `deploy/certs/*.pem`.

5. **Блокирующий CI (`.github/workflows/ci.yml`, `INF-007`):**
   - Убрать `continue-on-error: true` с шагов `pip-audit` и `trivy` (при необходимости завести строго ограниченный `.trivyignore` / ignore-list только для зафиксированных без-фикс CVE с датой пересмотра, но сам шаг обязан блокировать PR при новых уязвимостях).
   - В job тестирования поднять реальные сервисы `pgvector/pgvector:pg16` и `redis:7-alpine`, прогонять:
     1. `alembic upgrade head`
     2. `alembic downgrade -1` (проверка обратимости `M1`!)
     3. `alembic downgrade base` / проверка исторических миграций (или минимум до `3e56f369acad` / `71fd826c9ab9`) + обратно `alembic upgrade head`
     4. `pytest` на живой БД + `test_w5_02_architecture_and_contracts.py` + проверку отсутствия CRLF/BOM.

6. **DR-скрипты `scripts/backup.sh`, `scripts/restore.sh`, `scripts/init_prod_env.py` (`INF-008`, `INF-009`, `INF-010`):**
   - `scripts/backup.sh` (`INF-009`):
     - В самом начале захватить эксклюзивный lock через `exec 200>/var/lock/mai_svalka_backup.lock; flock -n 200 || { echo "Backup already running" >&2; exit 1; }`.
     - Заменить небезопасное чтение `.env` на строгую функцию `env_value()`, парсящую ключ без `source`/`eval` и без обрезания значений с `=`.
   - `scripts/restore.sh` (`INF-008`):
     - Перед `pg_restore` останавливать **также** `pgbouncer` и `tg_collector` (вдобавок к `backend`, `worker`, `worker-bulk`, `bot`, `scraper`), чтобы никто не держал активных коннектов к БД.
     - Перед заливкой S3 выполнять `mc mb --ignore-existing "target/${MINIO_BUCKET}"`.
     - После восстановления прогонять `ANALYZE;` и smoke-проверку `alembic current`.
   - `scripts/init_prod_env.py` (`INF-010`):
     - Открывать `.env.prod` строго через `fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)` (никогда не создавать сначала с `0o644` и потом `chmod`, исключая окно race condition).
     - Генерировать **отдельные** криптостойкие секреты (`secrets.token_urlsafe(32)` / `token_hex(32)`): `TG_WEBAPP_DATA_SECRET`, `HMAC_SECRET`, `ADMIN_API_TOKEN`, `BOT_INGEST_TOKEN`, `SCRAPER_INGEST_TOKEN`, `BOT_STATE_TOKEN`, `REDIS_PASSWORD`.

7. **LF-гигиена (`INF-011`) и `.env.*example` (`INF-012`):**
   - Перевести на LF (`CR=0`, UTF-8 без BOM) все 17 CRLF-миграций Alembic, `backend/alembic/script.py.mako`, `backend/alembic.ini`, `Dockerfile.db`, `backend/certs/*.pem` и все затронутые `.py`/`.sh`/`.yml` файлы.
   - Обновить `.env.example` и `.env.prod.example` новыми переменными с безопасными дефолтами.

---

### Подшаг F1-9: Верификация стыков с Фазами F.2 и F.5
- **Стык с F.2 (`CORE-103`, `CORE-105`, `CORE-106`, `PII-004`):**
  - Проверено: `worker_sanitization.py` сохраняет контракт статусов (`clean`, `quarantine`, `legacy`, `failed`), а `material_download_service.py` уже содержит переключатель `BLOCK_LEGACY_UNSANITIZED_DOWNLOADS` для мгновенного включения блокировки `PII-004` после того, как F.2 пересанитизирует оставшиеся `legacy`-сканы.
- **Стык с F.5 (`CORE-213..217`, `upload_prefs`, `/internal/*`):**
  - `bot_routers/storage.py` + `routers/bot_state.py` надёжно возвращают и обрабатывают `503`.
  - `GET /structure/groups` поддерживает `offset` и `has_more` (`CORE-217`), готовые к потреблению пагинатором меню бота в F.5.
  - `/internal/ugc/materials` и `/internal/upload-prefs` принимают валидированный `X-TG-User-Id` (`422` при ошибке) и используют единый канонический ключ `web:<sha256>` + merge legacy-ключей + partial merge `exclude_unset=True`.
  - `MaterialListOut.description` готов к рендерингу карточек в F.4.

---

## 5. Сводка миграции `M1` и обновляемых env/конфигов

### 5.1 Спецификация Alembic-миграции `M1`
- **Файл:** `backend/alembic/versions/b7c8d9e0f112_f1_indexes_checks_and_parity.py`
- **`revision = "b7c8d9e0f112"`**, **`down_revision = "a6b7c8d9e011"`**
- **Операции `upgrade()`:**
  1. **Удаление ~20.4 MB неиспользуемых индексов** (внутри `with op.get_context().autocommit_block():` — *строго проверено, не трогать PK/UNIQUE ограничения*):
     - `DROP INDEX CONCURRENTLY IF EXISTS ix_sps_embed_hnsw;` *(17 MB, `idx_scan=0`)*
     - `DROP INDEX CONCURRENTLY IF EXISTS ix_articles_tsv;` *(2480 kB, `idx_scan=0`)*
     - `DROP INDEX CONCURRENTLY IF EXISTS ix_mat_app_prog_score;` *(392 kB, `idx_scan=0`)*
     - `DROP INDEX CONCURRENTLY IF EXISTS ix_queue_status;` *(248 kB, `idx_scan=0`)*
     - `DROP INDEX CONCURRENTLY IF EXISTS ix_materials_discipline;` *(112 kB, `idx_scan=0`)*
  2. **Создание производительных частичных/составных индексов** (через `autocommit_block()`):
     - `CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_materials_approved_score_id ON materials (score DESC, id DESC) WHERE moderation_status = 'approved';` *(закрывает `STR-004` `sort=score`)*
     - `CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_materials_approved_downloads_id ON materials (downloads DESC, id DESC) WHERE moderation_status = 'approved';` *(закрывает `STR-004` `sort=downloads`)*
     - `CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_mat_app_material_program ON material_applicability (material_id, program_id) WHERE program_id IS NOT NULL;` *(поддержка фильтров каталога вместо лишнего `ix_mat_app_prog_score`)*
  3. **`CHECK` ограничения (`CORE-009`)** с безопасным `NOT VALID` + проверкой/очисткой или fallback в pre-check и `VALIDATE CONSTRAINT`:
     - `ck_votes_value_sign`: `CHECK (value IN (-1, 1))` на `votes`
     - `ck_anon_favorites_entity_type`: `CHECK (entity_type IN ('group', 'subject', 'teacher', 'material'))` на `anon_favorites`
  4. **Обновление статистики планировщика (`STR-006`):**
     - Внутри `autocommit_block()`: `ANALYZE document_chunks; ANALYZE materials; ANALYZE material_applicability; ANALYZE teachers; ANALYZE teacher_reviews;`
- **Операции `downgrade()` (100% обратимость):**
  - `DROP CONSTRAINT IF EXISTS ck_anon_favorites_entity_type / ck_votes_value_sign`
  - `DROP INDEX CONCURRENTLY IF EXISTS ix_materials_approved_score_id / ix_materials_approved_downloads_id / ix_mat_app_material_program`
  - Восстановление 5 удалённых индексов (включая `ix_sps_embed_hnsw` с `hnsw (embedding halfvec_cosine_ops)`, `ix_articles_tsv` GIN, `ix_mat_app_prog_score`, `ix_queue_status`, `ix_materials_discipline` — по точному DDL из БД).
- **Ремонт исторических `downgrade()` (`CORE-013`):**
  - `71fd826c9ab9`, `3e56f369acad`, `f1d62a9a0dd0`: дописать явные `op.drop_index` / `op.drop_column` / `op.drop_table` (или безопасные `IF EXISTS`), чтобы `alembic downgrade` проходил без исключений.

### 5.2 Новые и обновляемые переменные в `.env.example` и `.env.prod.example`

| Переменная | Безопасный дефолт (`.env.example`) | Прод-значение (`.env.prod.example`) | Назначение |
|---|---|---|---|
| `BACKEND_WORKERS` | `2` | `2` (или `3` в рамках RAM) | Число воркеров `uvicorn` (`STR-001`) |
| `TRUSTED_PROXY_IPS` | `127.0.0.0/8,::1/128,172.16.0.0/12,10.0.0.0/8` | `172.16.0.0/12,127.0.0.1/32` | Доверенные подсети прокси для `client_ip()` (`API-003`) |
| `ENABLE_OPENAPI_DOCS` | `true` | `false` | Отключение Swagger/OpenAPI в prod (`PEN-002`) |
| `TG_VERIFIED_COOKIE_TTL_SEC` | `86400` | `86400` | TTL cookie `tg_verified` (`API-002`) |
| `TG_WEBAPP_MAX_AGE_SEC` | `300` | `300` | Окно свежести `auth_date` TMA (`PEN-004`) |
| `BLOCK_LEGACY_UNSANITIZED_DOWNLOADS` | `false` | `false` *(включается в F.2)* | Стык блокировки `legacy` сканов (`PII-004`) |
| `TEACHER_CARD_CACHE_TTL_SEC` | `300` | `300` | Кэш санитизированных отзывов преподавателя (`STR-001`) |
| `ML_EMBED_MAX_LENGTH` | `512` | `512` | Потолок токенов в `ml-service` (`INF-005`) |
| `ML_QUEUE_TIMEOUT_SEC` | `2.0` | `2.0` | Лимит ожидания backpressure очереди `ml-service` (`INF-006`) |
| `ML_HTTP_READ_TIMEOUT_SEC` | `15.0` | `15.0` | Таймаут чтения HTTP `ml_client` (`INF-006`) |
| `REDIS_APP_USER` | `default` *(в dev без ACL)* | `appuser` | Пользователь Redis ACL (`INF-003`) |

---

## 6. План тестов

### 6.1 Устаревшие/существующие тесты к обязательному обновлению (чтобы не сломать несовместимые ассерты)

| Тест | Что сейчас проверяет | Как обновить в F.1 |
|---|---|---|
| `backend/tests/test_a3_nat_ratelimit_and_pow.py` (`L585`) | Жёстко ожидает `samesite=lax` для `tg_verified` | Проверить оба сценария: при HTTP (`X-Forwarded-Proto` отсутствует / `http`) -> `samesite=lax` без `secure`; при HTTPS (`X-Forwarded-Proto: https`) -> `samesite=none` и `secure`! |
| `backend/tests/test_chunk_filters.py` (`L103-114`) | Ищет старую подстроку `"c.material_id IN (SELECT id FROM scope)"` и `"LIMIT 40"` в `_CHUNK_SQL_WITH_SCOPE` | Обновить ассерты под новую структуру (`"scope AS MATERIALIZED"`, `"EXISTS (SELECT 1 FROM scope"`, `"JOIN document_chunks c ON c.material_id = s.id"`, `LIMIT 40`). |
| `backend/tests/test_hardening_b1.py` (`L187-205`) | Проверяет литеральные куски SQL в `chunk_filters._CHUNK_SQL_*` | Синхронизировать с новым SQL в `chunk_filters.py`. |
| `backend/tests/test_w4_04_bot_hardening.py` | Мокает `bot_state_repo` без проверки проброса `503` | Добавить тест проброса `RedisError -> 503` и retry/fallback в `BackendHttpStorage`. |
| `backend/tests/test_w5_04_observability_and_hardening.py` | Базовые проверки `Caddyfile`/`pgbouncer` | Добавить семантические проверки `@blocked` со слэшем/без, `:2020/healthz`, `request_body max_size`, PgBouncer `""` escaping. |
| `backend/tests/test_w5_02_architecture_and_contracts.py` | Лимит `<= 650 L`, AST-чистота роутеров, `100% response_model` | Проверить, что все новые и рефакторинг-файлы (`reports_*`, `discovery_*`, `source_*`, `llm_*`, `material_*`) укладываются в `<= 650 L`, а `MaterialListOut.description` и `offset` в `/structure/groups` не ломают OpenAPI. |

### 6.2 Новые тесты, создаваемые в Фазе F.1

1. **`backend/tests/test_f1_security_and_input.py` (unit + integration/fuzz):**
   - `API-001`: mock `RedisError` в `bot_state_repo` -> HTTP `503`, валидация невалидного key -> `422`.
   - `API-002`, `PEN-004`: `SameSite=None; Secure` при HTTPS, replay TMA `initData` с протухшим `auth_date` -> `401`.
   - `API-003`: спуфинг `X-Forwarded-For: invalid;;host, 1.2.3.4` и с недоверенного IP -> не падает, не доверяет заголовку.
   - `API-004`: rate-limit/PoW срабатывание `429` на `/me/upload-prefs` и `/auth/telegram-webapp`.
   - `API-005`: fuzzing `\x00` и lone UTF-16 суррогатов (`\ud800`, `\udfff`) в query, path и nested JSON -> `400`/`422` (ни одного `500`).
   - `API-006`: передача `2147483648` и `9999999999999` во все int32 path/query/body ID -> `422` (ни одного `asyncpg DataError`).
   - `API-007`: ввод `%` и `_` в автокомплит и поиск -> экранируется, не матчит всю таблицу.
   - `API-008`, `API-009`, `API-010`: `resolve_hmac_secret()` падает в `ENVIRONMENT=prod` при дефолтном секрете; `require_admin` сравнивает в constant-time; `X-TG-User-Id: abc` -> `422`.
   - `PEN-001`: `ssrf_core` / `ssrf_guard` блокирует `127.0.0.1`, `169.254.169.254`, `10.0.0.1`, `[::1]`, `[::ffff:127.0.0.1]`, `http://user@host`, редирект с публичного IP на `127.0.0.1`.
   - `API-012` + `upload_prefs` + `CORE-217`: `MaterialListOut.description` заполняется; merge legacy `tg:<hmac>` -> `web:<sha256>` + `exclude_unset` не затирает непереданные поля; `GET /structure/groups?offset=10&limit=5` возвращает корректный `has_more`.

2. **`backend/tests/test_f1_streaming_and_transactions.py` (async/concurrency/stream):**
   - `STR-002`: реальный ASGI-клиент на `GET /materials/{id}/download`:
     - без `Range` -> `200`, `Accept-Ranges: bytes`;
     - с `Range: bytes=0-99` -> `206`, `Content-Range: bytes 0-99/{total}`, `downloads` не растёт;
     - с `Range: bytes=99999999-` -> `416`;
     - имитация обрыва клиента на середине `200` потока (`aclose()` генератора после 1 чанка) -> `downloads` остаётся прежним (`+0`);
     - 5 полных скачиваний -> ровно `+5`.
   - `API-011`, `CORE-107`: `upgrade_material_original` и `ugc_photos` на 5 файлах не держат весь payload в `bytes` (`SpooledTemporaryFile` с `max_size`).
   - `CORE-001..002`, `CORE-008`: проверка отсутствия вызовов `SessionLocal()` в `async def` и отсутствие активной транзакции DB во время mock-задержек MinIO/ML/HTTP.
   - `CORE-004`, `CORE-005`: конкурентные 10 параллельных `asyncio.gather` отзывов/голосов на одного преподавателя/материал -> итоговые `reviews_count` и `avg_rating` математически точны.

3. **`backend/tests/test_f1_workers_and_outbox.py`:**
   - `CORE-201`, `CORE-202`: retry `worker_pipeline`/`worker_sanitization`, когда исходник уже удалён из `quarantine-raw/`, но объект есть в `clean/` -> завершается без `NoSuchKey` ошибки.
   - `CORE-204`, `CORE-210`: при `MLServiceError` таска уходит в `retry`, а `moderation_status` НЕ становится `approved`; при параллельном `takedown` во время индексации статус остаётся снятым.
   - `CORE-205`, `CORE-206`: `worker_relay` использует валидный UUID `locked_by`; битый JSON в `outbox_events` переводится в `dead` и не блокирует следующие события в батче.
   - `CORE-207`: оборванный SSE stream списывает оценку отправленных токенов и закрывает резерв.

4. **`backend/tests/test_f1_db_explain_and_migrations.py` (integration с живой БД):**
   - Проверка `EXPLAIN (FORMAT JSON)` / `(ANALYZE)` для гибридного поиска `chunk_filters`: для широкого скоупа (`inst=8`) план содержит `ix_chunks_embedding_hv` (`Index Scan`), для узкого — `scope` + `Index Scan`, суммарное время на dev-срезе `< 250 ms`.
   - Проверка `M1`: все 5 мёртвых индексов удалены, 3 новых созданы, `CHECK` на `votes.value = 99` и `anon_favorites.entity_type = 'bad'` отклоняются `IntegrityError`.
   - Проверка идемпотентности и чистоты `seeds` (`CORE-218..225`) на тестовых данных.

5. **`ml_service/tests/test_f1_ml_limits.py`:**
   - `INF-005`: запрос с текстом > `8192` или суммарно > `131072` символов в `/embed` и > `200000` в `/rerank` отбивается `422` до вызова модели; длинный допустимый текст `4000` символов корректно усекается на `max_length=512` без OOM.
   - `INF-006`: конкурентный вызов инициализации/экспорта ONNX не вызывает гонку под `_export_lock`.

6. **Chaos/Infra-тесты (`backend/tests/test_f1_infra_and_dr.py` + shell checks):**
   - Парсинг `Caddyfile`, `pgbouncer/entrypoint.sh` (тест пароля с кавычками `a"b=c$d`), `users.acl`, `docker-compose*.yml` (`<= 7680 MiB` dev, non-root prod), `init_prod_env.py` (режим `0600` и наличие всех раздельных секретов), CRLF=0 / UTF-8 без BOM по всем файлам проекта.

### 6.3 Команды запуска верификации (после реализации)

```powershell
# 1. Архитектурные контракты, <= 650 L, CRLF/BOM и unit/security тесты в backend:
docker compose exec -T backend pytest -q tests/test_w5_02_architecture_and_contracts.py tests/test_w5_04_observability_and_hardening.py tests/test_a3_nat_ratelimit_and_pow.py tests/test_chunk_filters.py tests/test_hardening_b1.py tests/test_w0_04_async_and_sessions.py tests/test_w1_04_outbox_and_worker.py tests/test_w4_04_bot_hardening.py tests/test_reports.py

# 2. Новые F.1 тесты (после создания):
docker compose exec -T backend pytest -q tests/test_f1_security_and_input.py tests/test_f1_streaming_and_transactions.py tests/test_f1_workers_and_outbox.py tests/test_f1_db_explain_and_migrations.py tests/test_f1_infra_and_dr.py

# 3. Тесты ML-сервиса (паритет + лимиты INF-005/006):
docker compose exec -T ml-service pytest -q /app/tests/test_ml_onnx_parity.py /app/tests/test_f1_ml_limits.py

# 4. Проверка обратимости миграции M1 (внутри CI/тестового контура на чистой тестовой БД):
# alembic upgrade head; alembic downgrade -1; alembic upgrade head

# 5. Смоук живого backend после docker compose restart:
docker compose exec -T backend pytest -q tests/test_api_smoke.py
```
