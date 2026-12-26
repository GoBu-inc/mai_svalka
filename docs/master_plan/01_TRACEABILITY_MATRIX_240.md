# Матрица трассировки всех 240 находок четырёх аудитов и стратегических требований (`01_TRACEABILITY_MATRIX_240.md`)

**Назначение документа:** гарантировать `100%` охват (`240 / 240`) всех выявленных проблем в мастер-плане фаз `F.1`–`F.6` и Трека C без единого потерянного ID, с отражением сквозных связей между аудитами и новой стратегии полного бэкапа и чистого 48-часового пересбора (**Решение A**).

---

## 1. Аудит 1A: Backend, безопасность, инфраструктура, ML-сервис и стресс (`85 / 85`)

| ID находки | Крит. | Краткая суть | Сквозной кластер | Целевая фаза и шаг | Целевые файлы |
|---|---|---|---|---|---|
| `API-001` | `P1` | `await get_async_redis()` в `bot_state_repo.py` даёт HTTP 500 вместо 503 | `TGB-CODE-016` | **F.1** (`F1-1`), стык **F.5** (`F5-1`) | `backend/app/repositories/bot_state_repo.py`, `routers/bot_state.py`, `bot_routers/storage.py` |
| `API-002` | `P1` | Отсутствие `ipaddress` валидации `client_ip()` в `X-Forwarded-For` | `PEN-006` | **F.1** (`F1-1`) | `backend/app/services/rate_limit.py`, `config.py` |
| `API-003` | `P1` | Отсутствуют rate-limit и PoW на `/me/*` и `/auth/telegram-webapp` | `PEN-006` | **F.1** (`F1-1`) | `backend/app/routers/profile.py`, `routers/auth.py`, `services/rate_limit.py` |
| `API-004` | `P1` | `tg_verified` ставится с `SameSite=Lax` вместо `None; Secure` в HTTPS TMA | `TGB-CODE-015` | **F.1** (`F1-1`), стык **F.5** (`F5-3`) | `backend/app/routers/auth.py`, `tests/test_a3_nat_ratelimit_and_pow.py` |
| `API-005` | `P2` | Неэкранированные `LIKE`/`ILIKE` и отсутствие `max_length` у строковых query | `CORE-003`, `PEN-003` | **F.1** (`F1-1`) | `backend/app/services/text_safety.py`, `repositories/directory_repo.py`, `routers/*.py` |
| `API-006` | `P2` | Нет лимитов и `le=2_147_483_647` на `int32` path/query/body ID и `offset` | `PEN-001` | **F.1** (`F1-1`) | `backend/app/schemas.py`, `schemas_api.py`, `schemas_knowledge.py`, `routers/*.py` |
| `API-007` | `P2` | NUL-байты `\x00` и суррогаты вызывают `HTTP 500` PostgreSQL `DataError` | `PEN-002` | **F.1** (`F1-1`) | `backend/app/middleware_safety.py`, `schemas.py` (`NulSafeModel`) |
| `API-008` | `P2` | Обход квоты `/search/ai` без cookie и списание до валидации `material_type` | `PEN-006` | **F.1** (`F1-1`) | `backend/app/routers/search.py`, `services/rate_limit.py` |
| `API-009` | `P2` | `resolve_hmac_secret()` не fail-closed в prod и откатывается к dev-константе | `PEN-004` | **F.1** (`F1-1`) | `backend/app/services/tg_identity.py`, `auth.py`, `main.py` |
| `API-010` | `P2` | Несогласованность `require_admin` vs `is_admin_token` (`.strip()`, дефолты) | `PEN-004` | **F.1** (`F1-1`) | `backend/app/deps.py`, `auth.py` |
| `API-011` | `P2` | Буферизация до 10–100 МБ в RAM в `/reports` и `upgrade_material_original` | `CORE-107` | **F.1** (`F1-3`) | `backend/app/routers/reports.py`, `routers/materials.py`, `services/material_download_service.py` |
| `API-012` | `P3` | Расхождения схем: `MaterialListOut.description`, `SubjectNodeOut`, sniffing | `FE-API-002`, `FE-API-004` | **F.1** (`F1-1`), **F.4** (`F4-2`) | `backend/app/schemas.py`, `schemas_api.py`, `repositories/materials_repo.py` |
| `CORE-001` | `P1` | Гонка при пересчёте статистики отзывов и двойной UPDATE `teachers` | — | **F.1** (`F1-5`) | `backend/app/repositories/teachers_repo.py` (`SELECT ... FOR UPDATE`) |
| `CORE-002` | `P1` | Открытая транзакция БД вокруг MinIO I/O и вложенная сессия в `reports` | `CORE-102` | **F.1** (`F1-2`) | `backend/app/repositories/reports_repo.py`, `services/reports_service.py`, `reports_triage.py` |
| `CORE-003` | `P2` | Неэкранированные `LIKE`/`ILIKE` в `directory_repo.py` и `teachers_repo.py` | `API-005`, `PEN-003` | **F.1** (`F1-1`) | `backend/app/repositories/directory_repo.py`, `teachers_repo.py` |
| `CORE-004` | `P2` | Сломанный `downgrade()` в `71fd826c9ab9`, `3e56f369acad`, `f1d62a9a0dd0` | `INF-008` | **F.1** (`F1-5`) | `backend/alembic/versions/{71fd826c9ab9,3e56f369acad,f1d62a9a0dd0}*.py` |
| `CORE-005` | `P2` | Отсутствующие `CHECK` на `votes.value` и `anon_favorites.entity_type` | `TGB-CODE-021` | **F.1** (`F1-5`) | `backend/app/models.py`, `models_knowledge.py`, миграция `M1` (`b7c8d9e0f112`) |
| `CORE-006` | `P2` | Рассинхрон ORM (`models.py`, `models_knowledge.py`) и живой схемы БД | — | **F.1** (`F1-5`) | `backend/app/models.py`, `models_knowledge.py`, миграция `M1` |
| `CORE-007` | `P2` | Построение тяжёлых индексов без `CONCURRENTLY` внутри транзакций | — | **F.1** (`F1-5`) | `backend/alembic/versions/b7c8d9e0f112_*.py` (`autocommit_block`) |
| `CORE-008` | `P2` | Игнор `DB_STATEMENT_TIMEOUT_MS` в PgBouncer и `DB_USE_PGBOUNCER` в Alembic | `INF-004` | **F.1** (`F1-5`, `F1-8`) | `backend/app/db.py`, `backend/alembic/env.py`, `deploy/pgbouncer/pgbouncer.ini` |
| `CORE-009` | `P3` | Утечка `pending`/`rejected` постов в `forum_repo.py` и `og_repo.py` | — | **F.1** (`F1-5`) | `backend/app/repositories/forum_repo.py`, `og_repo.py` |
| `CORE-010` | `P3` | Naive `datetime.now()` в `timestamptz` (`threads.updated_at`) | — | **F.1** (`F1-5`) | `backend/app/repositories/forum_repo.py` |
| `CORE-011` | `P3` | Ранний возврат без `rollback()` после блокировок (`admin_ops`, `moderation`) | — | **F.1** (`F1-2`) | `backend/app/repositories/admin_ops_repo.py`, `moderation_repo.py` |
| `CORE-012` | `P3` | Двойной `COUNT(*)`, глубокий `OFFSET`, full-scan `takedown_hashes` | `STR-004`, `STR-005` | **F.1** (`F1-5`) | `materials_repo.py`, `search_repo.py`, `structure_repo.py`, `takedown_repo.py` |
| `CORE-013` | `P3` | Нарушение `LF (CR=0)` в `alembic/script.py.mako` и 17 миграциях | `INF-012` | **F.1** (`F1-8`) | `backend/alembic/script.py.mako`, `backend/alembic/versions/*.py` |
| `CORE-101` | `P1` | Преждевременный `commit()` внутри `FOR UPDATE SKIP LOCKED` (`discovery`/`source`) | — | **F.1** (`F1-2`) | `discovery_autopilot.py` + `discovery_{probes,decisions}.py`, `source_commands.py` |
| `CORE-102` | `P1` | Вложенный `SessionLocal()` и `MinIO.stat_object` внутри транзакции триажа | `CORE-002` | **F.1** (`F1-2`) | `reports_service.py` + `reports_{triage,rollback}.py` |
| `CORE-103` | `P1` | Обход ПДн/residual_pii после `_TEACHER_LINE_RE` в `privacy_core.py` | `OWN-02`, `PII-003` | **F.2** (`F2-2`), стык **F.1** | `shared/mai_common/privacy_core/{text_sanitizer,patterns}.py` |
| `CORE-104` | `P2` | HTTP/Redis/file I/O внутри `AsyncSession` в `alerts_service.py` | — | **F.1** (`F1-2`) | `backend/app/services/alerts_service.py` |
| `CORE-105` | `P2` | Обход фильтра ссылок голыми гомоглифными доменами в `censorship.py` | — | **F.2** (`F2-3`) | `shared/mai_common/censorship/link_analyzer.py` |
| `CORE-106` | `P2` | Пробелы OOXML-санитизации (XLSX/DOCX колонтитулы, графики, SVG в `/media/`) | `OWN-02`, `PII-008` | **F.2** (`F2-4`) | `backend/app/services/binary_sanitizer/ooxml_sanitizer.py` |
| `CORE-107` | `P2` | Пиковое удержание в RAM до 40 фотоальбомов в `ugc_pipeline`/`ugc_photos` | `API-011`, `TGB-CODE-008` | **F.1** (`F1-3`) | `backend/app/services/ugc_pipeline.py`, `ugc_photos.py` |
| `CORE-108` | `P3` | Дублирование ключей кэша `/search/ai` на холодном старте | — | **F.1** (`F1-2`) | `backend/app/services/ai_search_service.py` |
| `CORE-201` | `P1` | Потеря идемпотентности Celery retry после удаления из `quarantine-raw/` | `CAT-001` (`id=3532`) | **F.1** (`F1-4`) | `backend/app/worker_pipeline.py`, `worker_sanitization.py` |
| `CORE-202` | `P1` | `MLServiceError` не транзиентен; `approved` коммитится до эмбеддингов | `CAT-001` (`chunk=0`) | **F.1** (`F1-4`) | `backend/app/worker_helpers.py`, `worker_indexing.py` |
| `CORE-203` | `P1` | Синхронный Redis и `flock` внутри `async` цепочки `/search/ai` | — | **F.1** (`F1-2`, `F1-4`) | `backend/app/llm_client.py`, `llm_streaming.py`, `llm_budget.py` |
| `CORE-204` | `P2` | Outbox relay фазы 3 не проверяет `locked_by` | — | **F.1** (`F1-4`) | `backend/app/worker_relay.py` |
| `CORE-205` | `P2` | Необработанный `JSONDecodeError` DeepSeek и `live_calls` на пустом стриме | — | **F.1** (`F1-4`) | `backend/app/llm_client.py`, `llm_streaming.py` |
| `CORE-206` | `P2` | Нет проверки типа JSON и диапазона `course` в `rag_prompts.py` | — | **F.1** (`F1-4`) | `backend/app/rag_prompts.py` |
| `CORE-207` | `P3` | Дублирующее определение функции `chat_stream` в `llm_client.py` | — | **F.1** (`F1-2`, `F1-4`) | `backend/app/llm_client.py`, `llm_streaming.py` |
| `CORE-208` | `P3` | `http_clients.py` молча игнорирует параметры при повторном имени пула | — | **F.1** (`F1-2`) | `backend/app/http_clients.py` |
| `CORE-209` | `P3` | Утечка `PoolManager` в `storage.py` и хвосты `preview/` при сбое | — | **F.1** (`F1-3`, `F1-4`) | `backend/app/storage.py`, `worker_sanitization.py` |
| `CORE-210` | `P3` | Нарушение `.encode().tolist()` в `_RemoteEmbedProxy` | — | **F.1** (`F1-2`) | `backend/app/ml_embed.py` |
| `CORE-211` | `P1` | `BackendHttpStorage` не ставит `trust_env=False` для `httpx` | `TGB-CODE-012` | **F.1** (`F1-1`) + **F.5** (`F5-1`) | `backend/app/bot_routers/storage.py` |
| `CORE-212` | `P2` | Безлимитный рост `_LOCAL_FALLBACK` в RAM бота | `TGB-CODE-012` | **F.1** (`F1-1`) + **F.5** (`F5-1`) | `backend/app/bot_routers/storage.py` |
| `CORE-213` | `P2` | `split_html_safe` режет теги; продолжение ИИ без plain-text fallback | `TGB-CODE-005`, `TGB-STR-009` | **F.5** (`F5-1`, `F5-6`), стык **F.1** | `backend/app/bot_routers/html_formatter.py`, `ai_search.py` |
| `CORE-214` | `P2` | `fsm_cancel` без `clear()` и шлёт ответ в ЛС вместо текущего чата | `TGB-CODE-003` | **F.5** (`F5-2`), стык **F.1** | `backend/app/bot_routers/menu_and_filters.py` |
| `CORE-215` | `P3` | Двойной HTML-эскейп без `parse_mode="HTML"` в ответе о жалобе | — | **F.5** (`F5-1`), стык **F.1** | `backend/app/bot_routers/library_handlers.py` |
| `CORE-216` | `P3` | Неизвестные команды игнорируются внутри любого активного FSM | `TGB-CODE-002` | **F.5** (`F5-2`), стык **F.1** | `backend/app/bot_routers/menu_and_filters.py` |
| `CORE-217` | `P3` | Жёсткий `limit=300` без пагинации при загрузке групп института | `TGB-UX-004` | **F.1** (`F1-1`, BE) + **F.5** (`F5-5`, Bot) | `routers/structure.py`, `structure_repo.py`, `bot_routers/{tree,cabinet}.py` |
| `CORE-218` | `P2` | `_normalize_group_code` меняет все нули `0` на `О` в `backfill_w2_05` | — | **F.1** (`F1-6`), **Трек C** | `backend/app/seeds/backfill_w2_05_applicability.py` |
| `CORE-219` | `P2` | `run_text_dupes_stage` оставляет orphan MinIO и записи `material_phashes` | — | **F.1** (`F1-6`), **Трек C** | `backend/app/seeds/dedup_w2_04_subjects_and_media.py` |
| `CORE-220` | `P2` | `mask_chunks` падает на `UniqueViolation` после маскирования ПДн | — | **F.1** (`F1-6`), **F.2** (`F2-1`) | `backend/app/seeds/sanitize_anonymous_materials.py` |
| `CORE-221` | `P2` | `_invalidate_ai_cache` чистит `redis` брокер вместо `redis-cache` | — | **F.1** (`F1-6`) | `backend/app/seeds/quarantine_w0_01_pii.py` |
| `CORE-222` | `P3` | `INSTITUTE_BY_NUMBER_SQL` рвёт 3-значный номер кафедры по первым 2 цифрам | — | **F.1** (`F1-6`) | `backend/app/seeds/backfill_material_links.py` |
| `CORE-223` | `P3` | Неполная зачистка объектов/счётчиков и неверное имя ПИШ №14 | — | **F.1** (`F1-6`) | `backend/app/seeds/fix_library_quality.py` |
| `CORE-224` | `P3` | `--limit` не ограничивает заголовки и нет `TITLES_BACKUP_PATH` в rollback | — | **F.1** (`F1-6`), **Трек C** | `backend/app/seeds/backfill_w2_02b_originals.py` |
| `CORE-225` | `P3` | `run_phashes_stage` вычитывает файлы целиком в RAM без лимита `size` | — | **F.1** (`F1-6`), **Трек C** | `backend/app/seeds/dedup_w2_04_subjects_and_media.py` |
| `INF-001` | `P1` | Healthcheck Caddy гарантированно падает при доменном `SITE_ADDRESS` в prod | — | **F.1** (`F1-8`) | `deploy/Caddyfile`, `docker-compose.prod.yml` |
| `INF-002` | `P2` | Обход `@blocked` в Caddyfile через trailing slash (`/api/metrics/`) | — | **F.1** (`F1-8`) | `deploy/Caddyfile`, `backend/app/main.py` |
| `INF-003` | `P2` | Неверное экранирование пароля в `deploy/pgbouncer/entrypoint.sh` | — | **F.1** (`F1-8`) | `deploy/pgbouncer/entrypoint.sh` |
| `INF-004` | `P3` | Игнор `DB_STATEMENT_TIMEOUT_MS` через PgBouncer и конфликт `options` | `CORE-008` | **F.1** (`F1-8`) | `deploy/pgbouncer/{entrypoint.sh,pgbouncer.ini}`, `backend/app/{db,worker_helpers}.py` |
| `INF-005` | `P1` | DoS/OOM в `ml-service`: нет лимитов текста и `max_seq_length=8192` | — | **F.1** (`F1-7`) | `ml_service/{schemas,models,backends}.py` |
| `INF-006` | `P2` | Раздельные локи экспорта ONNX и retry-амплификация равных таймаутов `60s` | — | **F.1** (`F1-7`) | `ml_service/models.py`, `backend/app/services/ml_client.py` |
| `INF-007` | `P2` | Прод-контейнеры `redis`/`redis-cache`/`proxy` под `root` и пароль в CLI | — | **F.1** (`F1-8`) | `docker-compose.prod.yml`, `deploy/redis/users.acl`, `frontend/Dockerfile.prod` |
| `INF-008` | `P2` | Fail-open security-сканы в CI (`|| true`, `exit-code:0`, `SKIP_LIVE_DB=1`) | `CORE-004` | **F.1** (`F1-8`) | `.github/workflows/ci.yml` |
| `INF-009` | `P2` | `scripts/restore.sh` падает на пустом бакете MinIO и не стопит `pgbouncer` | — | **F.1** (`F1-8`) | `scripts/restore.sh` |
| `INF-010` | `P3` | Гонки и дефекты в `backup.sh`, `init_prod_env.py`, `soak_monitor.py` | `TGB-CODE-020` | **F.1** (`F1-8`), **F.5** (`F5-3`) | `scripts/{backup.sh,init_prod_env.py,soak_monitor.py}` |
| `INF-011` | `P3` | Запас RAM `minio`/`db`, egress `ml-service`, непинованные образы | `STR-007` | **F.1** (`F1-8`) | `docker-compose*.yml`, `Dockerfile*` |
| `INF-012` | `P3` | Нарушение `LF (CR=0)` в 7 файлах и дубли сертификатов в `deploy/certs/` | `CORE-013` | **F.1** (`F1-8`) | `Dockerfile.db`, `backend/alembic.ini`, `backend/certs/*`, `deploy/certs/*` (удалить) |
| `INF-013` | `P3` | Нет `request_body max_size` на `/api/search/ai/stream` и лишний `X-Forwarded-For` | — | **F.1** (`F1-8`) | `deploy/Caddyfile` |
| `PEN-001` | `P2` | Массовые `HTTP 500` при переполнении `int32` в числовых параметрах | `API-006` | **F.1** (`F1-1`) | `backend/app/schemas.py`, `routers/*.py` |
| `PEN-002` | `P2` | Необработанные `HTTP 500` при одиноких UTF-16 суррогатах `\ud800..\udfff` | `API-007` | **F.1** (`F1-1`) | `backend/app/middleware_safety.py`, `schemas.py` (`NulSafeModel`) |
| `PEN-003` | `P2` | Неэкранированные `%` и `_` в `/directory/departments` и `/teachers` | `API-005`, `CORE-003` | **F.1** (`F1-1`) | `backend/app/repositories/directory_repo.py` |
| `PEN-004` | `P2` | Неизолированные токены, fallback HMAC-секрета и открытый `/metrics` | `API-009`, `API-010` | **F.1** (`F1-1`, `F1-8`) | `backend/app/services/tg_identity.py`, `main.py`, `.env.example` |
| `PEN-005` | `P3` | `POST /ugc/materials` не цензурирует `.txt`/`.md` и рвёт UTF-8 в `sniff` | `SCR-010` | **F.2** (`F2-3`), стык **F.1** | `backend/app/services/ugc_pipeline.py`, `ugc_validation.py` |
| `PEN-006` | `P3` | На dev выключен PoW и XFF принимается от любого клиента | `API-002`, `API-003` | **F.1** (`F1-1`) | `backend/app/config.py`, `services/rate_limit.py` |
| `STR-001` | `P1` | 1-поточный `uvicorn` (~44 RPS) и `idle in tx` на regex в `GET /teachers/{id}` | — | **F.1** (`F1-8`) | `docker-compose*.yml`, `routers/teachers.py`, `services/public_sanitize.py` |
| `STR-002` | `P2` | Инкремент `downloads` при обрыве на 64 КБ + нет `Accept-Ranges` / `206` | `CFE-001` | **F.1** (`F1-3`), стык **F.4** (`F4-6`) | `backend/app/routers/materials.py`, `services/material_download_service.py`, `material_delivery.py` |
| `STR-003` | `P1` | Медленный гибридный поиск `document_chunks` и отключение HNSW со скоупом | — | **F.1** (`F1-5`) | `backend/app/services/chunk_filters.py`, `repositories/search_repo.py` |
| `STR-004` | `P2` | `Seq Scan` при `sort=score`/`downloads` и двойной скан `material_applicability` | — | **F.1** (`F1-5`) | `backend/app/repositories/materials_repo.py`, миграция `M1` |
| `STR-005` | `P2` | `Seq Scan` в `SCOPED_MATERIALS_CTE` и скан всех 13 институтов в `/tree` | — | **F.1** (`F1-5`) | `backend/app/services/material_scope.py`, `repositories/tree_repo.py` |
| `STR-006` | `P2` | `ANALYZE = NULL` на `document_chunks` (`n_live_tup=10`) и 19+ MB мёртвых индексов | — | **F.1** (`F1-5`) | Миграция `M1` (`b7c8d9e0f112`) |
| `STR-007` | `P2` | Малый запас RAM `minio` (`85.7%`) и `db` (`82.9%`) под нагрузкой | `INF-011` | **F.1** (`F1-8`) | `docker-compose.yml` (`7680 MiB` бюджет WSL) |
| `STR-008` | `P3` | PgBouncer admin access, ответ `ingest` при гонке дубля, `ML_EXECUTOR_WORKERS` | — | **F.1** (`F1-3`, `F1-8`) | `deploy/pgbouncer/pgbouncer.ini`, `routers/ingest.py`, `ml_embed.py` |

---

## 2. Аудит 1B: `scraper`, ПДн/санитайзер и тотальный скан каталога (`49 / 49`)

| ID находки | Крит. | Краткая суть | Сквозной кластер | Целевая фаза и шаг | Целевые файлы |
|---|---|---|---|---|---|
| `SCR-001` | `P0` | Сломанные импорты `scraper/repository/` (`run_pii`, `dHash`, `schedule`) и маскировка ошибок в `full_sync._evaluate` | `OWN-02` | **F.3** (`F3-2`) | `scraper/repository/{cleanup,materials,schedule}_repo.py`, `full_sync.py` |
| `SCR-002` | `P1` | `SubjectMatcher` шлёт 74.7 КБ (`1 654` предм.) в DeepSeek, `subject_id=None`, срез `[:40]` на «А» в профилировщике | `OWN-04`, `CAT-005` | **F.2** (`F2-6`) + **F.3** (`F3-2`) | `scraper/ai/{classifier,prompts,profiler,subject_candidates}.py`, `subject_slang.py` |
| `SCR-003` | `P1` | `autoheal` губит `failed` (`id=3532`), тратит LLM на `354` `rejected` и оставляет `675` без института | `OWN-04`, `CAT-001` | **F.3** (`F3-2`) | `scraper/autoheal_{fast,deep,reports}.py`, `repository/maintenance_repo.py` |
| `SCR-004` | `P1` | Карантин жалоб (`reports maintenance:`) переутверждается Vision-аудитом; нет `subject_id` в `open_report_rows` | `OWN-06`, `CAT-004` | **F.2** (`F2-7`) + **F.3** (`F3-2`) | `scraper/repository/maintenance_repo.py`, `maintenance_reports.py`, `backend/app/worker_helpers.py` |
| `SCR-005` | `P1` | `staged.py` крутит `ingest failed` в бесконечном ретрае до LRU-сброса | — | **F.3** (`F3-2`) | `scraper/pipeline/staged.py`, `repository/sources_repo.py` |
| `SCR-006` | `P1` | `_INSTITUTE_FOLDER_RE` ловит союз «и» (`24` коллизии); `normalize_fio` плодит мусор вроде «Республика Бурятия» | `OWN-04`, `UX-010` | **F.2** (`F2-6`) + **F.3** (`F3-2`) + **F.6** (`F6-2`) | `scraper/classify_index.py`, `teachers/normalize.py`, `scripts/cleanup_teachers_and_reviews.py` |
| `SCR-007` | `P2` | Гонки `FileLock._HELD`, `locks.acquire`, параллельный `autoheal_fast`, потери `scheduler_state.json` | — | **F.3** (`F3-2`) | `scraper/locks.py`, `scheduler.py`, `maintenance.py` |
| `SCR-008` | `P2` | GitLab регистрируется как `website` и блокирует `gitlab.com`; `full_sync` игнорирует 301 GitHub | — | **F.3** (`F3-2`, `F3-3`) | `scraper/web_discovery.py`, `full_sync.py`, `adapters/gitlab_mai.py` |
| `SCR-009` | `P2` | `run_anonymous_pii` трёт `teacher`, `run_pii` ставит `""` вместо `NULL`, `run_tree` не обновляет `applicability` | — | **F.3** (`F3-2`) | `scraper/maintenance_{pii,tree}.py` |
| `SCR-010` | `P2` | Цензура `[:50000]`/`cp1251`/`manual_override` и `O(N^2)` поиск dHash в Python | `PEN-005` | **F.2** (`F2-3`) + **F.3** (`F3-2`) | `scraper/pipeline/{articles,censor_gate,materials,staged}.py`, `repository/materials_repo.py` |
| `SCR-011` | `P3` | Нагрузка `/health`, RAM 100 МБ в `storage.py`, нет пула `httpx`, `pytest` в prod-образе, gaps `ssrf.py` | `INF-004` | **F.3** (`F3-2`) | `scraper/{http/health,storage,fetching,ssrf}.py`, `scraper/Dockerfile` |
| `ADP-001` | `P1` | Потеря документных и смешанных альбомов (`media_group_id`) в TG (`harvester_sync`, `tg/pipeline`) | `OWN-05`, `TGB-STR-003` | **F.3** (`F3-3`) | `scraper/tg/{harvester_sync,pipeline,pipeline_candidates}.py` |
| `ADP-002` | `P1` | В GitHub `MAX_FILES_PER_REPO=15`, игнор `.zip`/кода, отрыв `README.md`, падение `.djvu` | `OWN-05`, `CAT-006`, `UX-005` | **F.3** (`F3-3`) | `scraper/adapters/github_*.py`, `tracked_repositories` (`M2`) |
| `ADP-003` | `P1` | Недостижимый `resolve_folder()` в `tg/cloud/yandex.py`, нет пагинации `>200` и `deadline`/`institute_id` | — | **F.3** (`F3-3`) | `scraper/tg/cloud/yandex.py`, `adapters/yandex_disk.py`, `crawler.py` |
| `ADP-004` | `P1` | Шаблоны `Add your files`/`titlepage`, утечка `new_subject` и слитных ФИО в `github_mai` | `OWN-03`, `UX-006` | **F.2** (`F2-5`) + **F.3** (`F3-3`) | `scraper/adapters/github_*.py`, `shared/mai_common/naming_core.py` |
| `ADP-005` | `P1` | `teacher_reviews` (`mai-sten.online`) качает фото преподавателей как учебные материалы | `OWN-06`, `CAT-004` | **F.3** (`F3-3`) | `scraper/crawler_media.py`, `adapters/teacher_reviews.py`, `extract/image_filters.py` |
| `ADP-006` | `P1` | Игнор облачных ссылок в `select_post`, ранний `mark_message`, 40.2% TG без `institute_id` | — | **F.3** (`F3-3`) | `scraper/tg/{harvester_context,harvester_sync}.py` |
| `ADP-007` | `P2` | RAM до `MAX_PAGE_BYTES`, `RobotsCache` fail-open, пробелы `tg/cloud/{github,stream}.py` | `SCR-011` | **F.3** (`F3-3`) | `scraper/fetching.py`, `tg/cloud/{github,stream}.py` |
| `ADP-008` | `P2` | Слитные ФИО в HTML-адаптерах, ретраи 429/5xx и проверка незавершённых репо при `304` | — | **F.3** (`F3-3`) | `scraper/adapters/{mai_official,teacher_reviews,github_api,github_plan}.py` |
| `ADP-009` | `P2` | Ложный фильтр галерей `images/`, `ReadTimeout` в `backfill_originals`, обрыв чата `collector` | — | **F.3** (`F3-3`) | `scraper/extract/image_filters.py`, `tg/{backfill_originals,collector}.py` |
| `ADP-010` | `P3` | `max_search_repos=15`, GDrive-папки в `detect.py`, `_department_page_url`, дубль `__all__` | — | **F.3** (`F3-3`) | `scraper/adapters/{github_search,mai_sveden}.py`, `tg/{cloud/detect,merge}.py` |
| `PII-001` | `P0` | Массовая ложная замазка титульников МАИ, графиков MPI и заголовков (`41/60` PDF повреждены) | `OWN-01`, `UX-007` | **F.2** (`F2-2`, `F2-4`) + **F.6** (чистый пересбор) | `shared/mai_common/privacy_core/*`, `backend/app/services/binary_sanitizer/*` |
| `PII-002` | `P0` | Пропуск `_Бадрихин П. А.` из-за `_` в `\w` у `_PERSON_INITIALS_RE` | `OWN-02` | **F.2** (`F2-2`) | `shared/mai_common/privacy_core/patterns.py` |
| `PII-003` | `P0` | Пропуск латинских OCR-инициалов (`A.A.`), имён/отчеств и строк `> 80` симв. | `OWN-02`, `CORE-103` | **F.2** (`F2-2`) | `shared/mai_common/privacy_core/{patterns,text_sanitizer}.py` |
| `PII-004` | `P0` | 58/64 `legacy` PDF (вкл. 50 с `residual_pii`) публично отдаются по `HTTP 200` | `OWN-02`, `TGB-STR-002`, `REC-004` | **F.2** (`F2-1`) + **F.3** (`F3-0`) + **F.1** (seam) | `backend/app/routers/materials.py`, `services/material_download_service.py`, `bot_routers/library*` |
| `PII-005` | `P0` | Утечка 2-словных ФИО, групп и 9 ведомостей через DeepSeek Vision | `OWN-02`, `OWN-06` | **F.2** (`F2-2`, `F2-7`) | `shared/mai_common/privacy_core/*`, `services/{public_sanitize,vision}.py` |
| `PII-006` | `P0` | Пропуск искажённых групп (`МЗО-`, `Н30-`, `30-111БВ-25`) и `1Агафонов` | `OWN-02` | **F.2** (`F2-2`) | `shared/mai_common/privacy_core/patterns.py` |
| `PII-007` | `P1` | Слитные `CamelCase` ФИО (`ИвченкоМатвей`) не ловятся в заголовках/именах | `OWN-03`, `UX-004` | **F.2** (`F2-2`, `F2-5`) | `shared/mai_common/privacy_core/title_sanitizer.py`, `title_quality.py` |
| `PII-008` | `P1` | Гибридные PDF (`text_layer >= 50` + встроенные растры) обходят OCR-санитайзер | `OWN-02`, `CORE-106` | **F.2** (`F2-4`) | `backend/app/services/binary_sanitizer/pdf_sanitizer.py` |
| `PII-009` | `P1` | Локальные пути ОС (`C:\Users\...`, `/home/...`) в 40 материалах + секреты `.ipynb` | `OWN-02`, `UX-004` | **F.2** (`F2-2`, `F2-4`) | `shared/mai_common/privacy_core/patterns.py`, `binary_sanitizer/code_notebook_sanitizer.py` |
| `PII-010` | `P2` | Ложные замазки из-за союза «и», переноса строки `Преподаватель:`, ГОСТ, истории | `OWN-01` | **F.2** (`F2-2`, `F2-4`) | `shared/mai_common/privacy_core/{scientists,text_sanitizer}.py`, `binary_sanitizer/image_redactor.py` |
| `PII-011` | `P3` | Сырые контакты и группы в БД `teacher_reviews.raw_text` (15–18 записей) | `OWN-02` | **F.2** (`F2-1`) + **F.6** (`F6-2`) | `backend/app/seeds/sanitize_teacher_reviews.py`, `scripts/cleanup_teachers_and_reviews.py` |
| `CAT-001` | `P1` | `id=3532` с бейджем `ОШИБКА` (`NoSuchKey quarantine-raw`) + `22` с `chunk_count=0` | `OWN-04`, `CORE-201`, `UX-003` | **F.1** (`F1-4`) + **F.3** (`F3-2`) + **F.4** (`F4-6`) + **F.6** | `worker_pipeline.py`, `autoheal_reports.py`, `MaterialPage.tsx`, clean rescrape |
| `CAT-002` | `P1` | Утечка мата (`id=1532`), групп (`МЗО 111БВ 25`), ФИО и ПДн в `.md` | `OWN-03`, `UX-004` | **F.2** (`F2-2`, `F2-3`, `F2-5`) + **F.6** | `privacy_core/*`, `censorship/*`, `naming_core.py`, clean rescrape |
| `CAT-003` | `P1` | Системный пропуск `296` плохих заголовков в `approved` и `21` в `pending` | `OWN-03`, `UX-006` | **F.2** (`F2-5`) | `shared/mai_common/{naming_core,title_quality}.py`, `material_naming.py` |
| `CAT-004` | `P1` | `70+` карточек неучебного мусора в `approved` (титульники, ведомости, мемы, лицензии) | `OWN-06`, `SCR-004` | **F.2** (`F2-7`) + **F.6** (`F6-3`, `F6-5`) | `vision.py`, `ugc_audit.py`, `worker_indexing_meta.py`, clean rescrape + `diff_old_vs_new` |
| `CAT-005` | `P1` | `112` предметных коллизий + `176` без предмета + `724` `other` + `927` без института | `OWN-04`, `SCR-002` | **F.2** (`F2-6`) + **F.3** (`F3-2`, `F3-3`) | `scraper/ai/classifier.py`, `worker_vision.py`, `classify_index.py` |
| `CAT-006` | `P1` | `58/293` `.md` — обрывки GitHub `README.md` и битые отн. ссылки | `OWN-05`, `ADP-002`, `UX-005` | **F.3** (`F3-3`) + **F.4** (`F4-6`) + **F.6** | `scraper/adapters/github_*.py`, `MarkdownDocView.tsx`, clean rescrape |
| `CAT-007` | `P0` | `.md`-файл `id=1186` на `44.9 МБ` (`15.2 млн` симв. CJK-мусора, `4 379` чанков) | `OWN-05`, `CFE-007` | **F.2** (`F2-5`) + **F.6** (`F6-3`) | `services/{extractors,text_quality_guard,ugc_validation}.py`, `censor_gate.py`, clean rescrape |
| `CAT-008` | `P2` | Битый LaTeX-глиф `/guillemotleft.cyr` в 17 `approved` заголовках | `OWN-03`, `UX-006`, `TGB-UX-006` | **F.2** (`F2-5`) + **F.4** (`F4-6`) + **F.6** | `shared/mai_common/title_quality.py`, `services/extractors.py`, `frontend/src/lib/labels.ts` |
| `CAT-009` | `P2` | Заглушка `Описание изображения (DeepSeek Vision)` стала `title` у 3 карточек | `OWN-03`, `UX-006` | **F.2** (`F2-5`) + **F.4** (`F4-6`) | `shared/mai_common/naming_core.py`, `services/public_sanitize.py`, `labels.ts` |
| `CAT-010` | `P2` | Рассинхрон `material_naming.py` между `backend` и `scraper` | `OWN-03` | **F.2** (`F2-5`) | `backend/app/services/material_naming.py`, `scraper/scraper/material_naming.py` |
| `CAT-011` | `P2` | `140` `approved` + `6` `pending` в `legacy` + `preview='none'` и 29 `pending` | `PII-004`, `REC-004` | **F.2** (`F2-1`) + **F.6** (`F6-3`, `F6-4`) | `routers/materials.py`, `F.6` clean rescrape пересанитизирует и перегенерирует превью |
| `CAT-012` | `P3` | Потеря `source_url` в публичной схеме `materials` | `OWN-05` | **F.3** (`F3-1`, `F3-3`) | Миграция `M2` (`c8d9e0f1a223`), `models.py`, `routers/ingest.py`, адаптеры |
| `REC-001` | `P0` | Риск автоудаления `1 054` `legacy_storage_key` через 14-дневный GC `autoheal-deep` | `Решение A` | **F.3** (`F3-0`) + **F.6** (`F6-1`, `F6-3`) | **Закрыто Решением A:** `LEGACY_BACKUP_GC_ENABLED=false` + полный холодный снапшот БД+MinIO на хост до сброса |
| `REC-002` | `P0` | У `1 333` TG-материалов нет HTTP URL, 5 приватных `-100...` чатов выключены | `Решение A` | **F.6** (`F6-1..F6-5`) | **Закрыто Решением A:** preflight проверка живой Telethon-сессии, сохранение `web_sources` с `is_active=true`, холодный бэкап + `diff_old_vs_new.py --restore-missing` для удалённых постов |
| `REC-003` | `P1` | Необратимая порча не-PDF (`122` `.docx`, `11` `.pptx`, `27` `.ipynb`, `156` `.md`) без `legacy` | `OWN-01`, `Решение A` | **F.2** (`F2-2`, `F2-4`) + **F.6** (`F6-3`, `F6-4`) | **Закрыто Решением A:** 48-часовой чистый пересбор скачивает чистые оригиналы заново и пропускает их через исправленный `BinarySanitizer` |
| `REC-004` | `P1` | `64` проблемных `legacy` PDF доступны по HTTP 200 без превью + 3 осиротевших файла в `clean/` | `PII-004`, `CAT-011`, `Решение A` | **F.2** (`F2-1`) + **F.3** (`F3-0`) + **F.6** (`F6-3`) | **Закрыто Решением A:** блок `legacy` в коде + полная очистка старых объектов MinIO (вкл. 3 сироты) + чистая пересанитизация при сборе |
| `REC-005` | `P2` | Нет безопасного ре-ингеста из бэкапа через пайплайн (без обращения к удалённому `quarantine-raw/`) | `CAT-001`, `Решение A` | **F.6** (`F6-5`) | **Закрыто Решением A:** `scripts/diff_old_vs_new.py --restore-missing` загружает недостающий оригинал из локального бэкапа строго через `POST /internal/ingest/material` |

---

## 3. Аудит 2: Frontend, вёрстка, клиентский стресс и UX (`61 / 61`)

| ID находки | Крит. | Краткая суть | Сквозной кластер | Целевая фаза и шаг | Целевые файлы |
|---|---|---|---|---|---|
| `FE-API-001` | `P0` | Утечка `#tgWebAppData=...` в URL hash при шаринге и жалобах | — | **F.4** (`F4-1`) | `frontend/src/lib/telegramWebApp.ts`, `ShareButton.tsx`, `ReportModal.tsx`, `BugReportModal.tsx` |
| `FE-API-002` | `P1` | `MaterialListItem.description` отсутствует в `MaterialListOut` | `API-012` | **F.1** (`F1-1`) + **F.4** (`F4-2`) | `backend/app/schemas_api.py`, `frontend/src/api/types.ts`, `MaterialCard.tsx` |
| `FE-API-003` | `P1` | `TeacherReview.rating` — строка `Decimal` vs TS `number \| null` | — | **F.4** (`F4-2`) | `frontend/src/api/types_knowledge.ts`, `TeacherReviewsSection.tsx`, `lib/labels.ts` |
| `FE-API-004` | `P1` | Поля `url`, `page_count`, `tags` в `UgcUploadResult` не отмечены как `\| null` | `API-012` | **F.4** (`F4-2`) | `frontend/src/api/types.ts`, `hooks/useUploadForm.ts` |
| `FE-API-005` | `P1` | Гонка `FavoriteStar` / `ProfileContext`, нет `AbortController` и сброса `401` TMA | `CFE-002`, `TGB-CODE-019` | **F.4** (`F4-3`) | `frontend/src/context/ProfileContext.tsx`, `FavoriteStar.tsx`, `telegramWebApp.ts` |
| `FE-API-006` | `P1` | Каскад `institute_id -> subject_id` на `/library` и `.then` без `signal.aborted` | `CFE-004` | **F.4** (`F4-3`) | `frontend/src/pages/LibraryPage.tsx`, `TeachersPage.tsx`, `UploadPage.tsx` |
| `FE-API-007` | `P1` | Same-origin `blob:` для SVG/HTML в `ModerationTab` + нет `AbortSignal` | `CFE-003` | **F.4** (`F4-1`) | `frontend/src/components/admin/ModerationTab.tsx`, `api/admin.ts` |
| `FE-API-008` | `P1` | Не обрабатывается `viewportStableHeight`, используется `100vh`, `postMessage("*")` | — | **F.4** (`F4-1`) | `frontend/src/lib/telegramWebApp.ts`, `index.css`, `AiAssistantPage.tsx` |
| `FE-API-009` | `P2` | `parseJsonPayload` в `askAiStream` без `try/catch`; таймаут снимается до `res.text()` | `CFE-005` | **F.4** (`F4-2`) | `frontend/src/api/{ai_stream,client,admin}.ts`, `lib/pow.ts` |
| `FE-API-010` | `P2` | PoW в main thread, нет `AbortSignal` в формах и `xhr.timeout` | — | **F.4** (`F4-2`, `F4-5`) | `frontend/src/workers/powWorker.ts`, `lib/pow.ts`, `api/{materials,forum,teachers}.ts` |
| `FE-API-011` | `P2` | Возврат сброшенного `institute_id` из URL в `AiAssistantPage` | `FE-UI-003` | **F.4** (`F4-3`, `F4-4`) | `frontend/src/hooks/useAiChat.ts`, `pages/AiAssistantPage.tsx` |
| `FE-API-012` | `P3` | CRLF в 10 файлах `frontend/` и нет проверки схемы URL в `getDownloadUrl`/`TeacherHero` | `FE-UI-015` | **F.4** (`F4-1`) | `frontend/src/lib/urlSafety.ts`, `api/materials.ts`, `TeacherHero.tsx`, 10 CRLF-файлов |
| `FE-UI-001` | `P1` | `ScrollToTop` сбрасывает скролл вверх при нажатии «Назад» (`POP`) | — | **F.4** (`F4-3`) | `frontend/src/App.tsx` |
| `FE-UI-002` | `P1` | Пагинация/фильтры с `replace: true`, вкладка `/profile` не в URL | — | **F.4** (`F4-3`) | `LibraryPage.tsx`, `TeachersPage.tsx`, `ForumPage.tsx`, `TeacherDetailPage.tsx`, `ProfilePage.tsx` |
| `FE-UI-003` | `P1` | Повторный автозапуск `?q=` в DeepSeek при «Назад» и залипание `teacher_id` | `FE-API-011` | **F.4** (`F4-4`) | `frontend/src/hooks/useAiChat.ts`, `AiAssistantPage.tsx` |
| `FE-UI-004` | `P2` | Рассинхрон `subjectSearch`/`subjectLabel` при смене института | `FE-API-006` | **F.4** (`F4-3`) | `LibraryPage.tsx`, `TeachersPage.tsx`, `SearchableSelect.tsx` |
| `FE-UI-005` | `P2` | Плашки `ГОТОВ`/`ОШИБКА`, сырой `error_message` и `#${post.id}` в интерфейсе | `UX-003` | **F.4** (`F4-6`) | `MaterialPage.tsx`, `MaterialCard.tsx`, `ThreadPage.tsx`, `lib/labels.ts` |
| `FE-UI-006` | `P2` | Сырые англоязычные 404/ошибки на `TeacherDetailPage` и `ThreadPage` | `CFE-006` | **F.4** (`F4-8`) | `frontend/src/lib/errorMessages.ts`, `TeacherDetailPage.tsx`, `ThreadPage.tsx` |
| `FE-UI-007` | `P2` | `ErrorBoundary` не сбрасывается при смене маршрута и показывает `error.message` | — | **F.4** (`F4-3`) | `frontend/src/App.tsx`, `components/ErrorBoundary.tsx` |
| `FE-UI-008` | `P2` | `PdfViewerModal` без `focus-trap`, возврата фокуса и `scrollbar-gutter` | `CFE-001` | **F.4** (`F4-6`) | `frontend/src/components/PdfViewerModal.tsx`, `index.css` |
| `FE-UI-009` | `P2` | 4 компонента используют `Radix TabsTrigger` без `TabsContent` | — | **F.4** (`F4-7`) | `ProfilePage.tsx`, `AiSearchWidget.tsx`, `TeacherMaterialsSection.tsx`, `GroupsLevel.tsx` |
| `FE-UI-010` | `P2` | `<button>` внутри `role="option"`, нет `aria-controls`/`aria-activedescendant` | `VIS-002` | **F.4** (`F4-7`) | `SearchableSelect.tsx`, `AiMissionFilters.tsx` |
| `FE-UI-011` | `P2` | Гонка при быстром двойном клике по `FavoriteStar` | `FE-API-005`, `CFE-002` | **F.4** (`F4-3`) | `FavoriteStar.tsx`, `ProfileContext.tsx` |
| `FE-UI-012` | `P2` | Потеря вопроса при ошибке SSE и сброс селектов в `ProfileModal` | `CFE-005` | **F.4** (`F4-3`, `F4-4`) | `hooks/useAiChat.ts`, `ProfileModal.tsx` |
| `FE-UI-013` | `P3` | «Копировать» без HTTP-fallback и таймеры `setTimeout` без cleanup | — | **F.4** (`F4-1`) | `lib/clipboard.ts`, `CodeTextView.tsx`, `IpynbView.tsx`, `TakedownsTab.tsx` и др. |
| `FE-UI-014` | `P3` | Клиппинг `HeaderSearch` по высоте и отсутствие `aria-label` на dropzone | — | **F.4** (`F4-7`) | `HeaderSearch.tsx`, `UploadFilesDropzone.tsx` |
| `FE-UI-015` | `P3` | Отсутствие проверки протокола `card.official_url` в `TeacherHero` | `FE-API-012` | **F.4** (`F4-1`) | `lib/urlSafety.ts`, `TeacherHero.tsx` |
| `VIS-001` | `P1` | Коллапс центральной колонки `TeacherHero` на `768×1024` | — | **F.4** (`F4-7`) | `frontend/src/components/teachers/TeacherHero.tsx` |
| `VIS-002` | `P1` | Выход выпадающего списка `SearchableSelect` за нижний край на `360×640` | `FE-UI-010` | **F.4** (`F4-7`) | `frontend/src/components/SearchableSelect.tsx` |
| `VIS-003` | `P2` | Отсутствие `aspect-ratio`/габаритов у WebP-превью (CLS до 1200px) | `UX-002` | **F.4** (`F4-6`) | `frontend/src/components/preview/MaterialFilesSection.tsx` |
| `VIS-004` | `P2` | Контраст `--ink-dim` (`#64748b`) ниже WCAG AA `4.5:1` (`2.59–4.21:1`) | — | **F.4** (`F4-7`) | `frontend/src/index.css`, `tailwind.config.js`, `App.tsx` |
| `VIS-005` | `P2` | `truncate` без `title` и обрезание `ProfileChip` на `1024–1280px` | — | **F.4** (`F4-7`) | `MaterialFilesSection.tsx`, `TeacherHero.tsx`, `ProfileChip.tsx` |
| `VIS-006` | `P2` | Перенос табов `ProfileModal` и скрытый скролл табов `/admin` на `360×640` | — | **F.4** (`F4-7`) | `ProfileModal.tsx`, `AdminPage.tsx` |
| `VIS-007` | `P2` | Sticky-форма `/ai` перекрывает стартовые примеры на `390×844` | `CFE-005` | **F.4** (`F4-4`, `F4-7`) | `AiAssistantPage.tsx` |
| `VIS-008` | `P2` | Мелкие touch-таргеты (`15–31px < 36px`) на мобильных/планшетах | — | **F.4** (`F4-7`) | `AdminLoginGate.tsx`, `CodeTextView.tsx`, `MaterialFilesSection.tsx`, `AiSearchWidget.tsx`, `ProfilePage.tsx`, `App.tsx` |
| `VIS-009` | `P3` | Усечённый placeholder строки поиска в `/library` и `/teachers` на `360px` | — | **F.4** (`F4-7`) | `LibraryPage.tsx`, `TeachersPage.tsx` |
| `UX-001` | `P1` | Блокирующая модалка `ProfileModal` на прямых ссылках | — | **F.4** (`F4-8`) | `ProfileContext.tsx`, `OnboardingBanner.tsx`, `App.tsx` |
| `UX-002` | `P1` | Битые WebP-превью `404` без `onError` fallback и белый `alt` на белом фоне | `VIS-003` | **F.4** (`F4-6`) | `MaterialFilesSection.tsx` |
| `UX-003` | `P1` | Красная плашка `ОШИБКА` и пугающий алерт на рабочих материалах (`id=3532`) | `CAT-001`, `FE-UI-005` | **F.4** (`F4-6`) + **F.3** + **F.6** | `MaterialCard.tsx`, `MaterialPage.tsx`, `lib/labels.ts` |
| `UX-004` | `P1` | Утечка ФИО студентов (`ИвченкоМатвей`) и API-ключа в `.ipynb` | `OWN-02`, `OWN-03`, `PII-007`, `PII-009` | **F.2** (`F2-2`, `F2-4`) + **F.4** (`F4-6`) + **F.6** | `labels.ts` + `privacy_core/*`, `code_notebook_sanitizer.py`, clean rescrape |
| `UX-005` | `P1` | Оторванные GitHub `README.md` и сырой Markdown вместо рендера | `OWN-05`, `ADP-002`, `CAT-006` | **F.3** (`F3-3`) + **F.4** (`F4-6`) + **F.6** | `MarkdownDocView.tsx`, `DocumentPreviewLazy.tsx`, `github_*.py` |
| `UX-006` | `P1` | Утечка `new_subject`, `DeepSeek Vision`, `\linebreak`, `/guillemotleft.cyr` | `OWN-03`, `CAT-008`, `CAT-009` | **F.2** (`F2-5`) + **F.4** (`F4-6`) + **F.6** | `lib/labels.ts`, `naming_core.py`, `title_quality.py` |
| `UX-007` | `P2` | Ложное `формат MD` для `.docx` и съедание 1-го слова в `download_filename` | `OWN-01`, `PII-010` | **F.2** (`F2-2`, `F2-5`) + **F.4** (`F4-6`) | `downloads.py`, `privacy_core/*`, `lib/labels.ts`, `MaterialPage.tsx` |
| `UX-008` | `P2` | Блок `vision_summary` дублирует `description` или повторяет `h1` | — | **F.4** (`F4-6`) | `MaterialPage.tsx`, `lib/labels.ts` |
| `UX-009` | `P2` | Бесполезная кнопка `Открыть (MD/DOC/ZIP/IPYNB)` для `unsupported`/`oversize` | — | **F.4** (`F4-6`) | `MaterialFilesSection.tsx` |
| `UX-010` | `P2` | Дубль преподавателя `/teachers/1389` vs `/teachers/2176` | `SCR-006` | **F.6** (`F6-2`) + **F.4** (`F4-8`) | `scripts/cleanup_teachers_and_reviews.py`, `TeachersPage.tsx` |
| `UX-011` | `P2` | `3 стр.` вместо `Первые 3 из N`, нет поворота `90°`, белые 1-е стр. | — | **F.4** (`F4-6`) + **F.6** | `MaterialFilesSection.tsx` + регенерация превью в чистом сборе |
| `UX-012` | `P2` | Спам-описания и съеденные слова после старого маскирования | `OWN-01` | **F.2** (`F2-2`) + **F.4** (`F4-6`) + **F.6** | `lib/labels.ts`, `privacy_core/*`, clean rescrape |
| `UX-013` | `P1` | Шумный многословный поиск (1652 рез.) и отсутствие фильтра `Курс` (1–6) | — | **F.4** (`F4-8`) + **F.1** (стык repo) | `LibraryPage.tsx`, `backend/app/repositories/materials_repo.py` |
| `UX-014` | `P2` | `HeaderSearch` (`Ctrl+K`) не ищет преподавателей и группы; `/search` даёт `404` | — | **F.4** (`F4-5`, `F4-8`) | `HeaderSearch.tsx`, `App.tsx` (`/search -> /library`) |
| `UX-015` | `P2` | На `390×844` кнопки «Открыть/Скачать» уезжают ниже 1-го экрана `/m/{id}` | — | **F.4** (`F4-6`) | `MaterialPage.tsx` |
| `UX-016` | `P2` | Фраза «ещё нет картинок» на `legacy` PDF (`preview_status='none'`) | `PII-004` | **F.4** (`F4-6`) | `MaterialFilesSection.tsx` |
| `UX-017` | `P2` | Раздел `/forum` полностью пуст (`0 тем` во всех категориях) | `BOT-OWN-09`, `TGB-UX-010` | **F.4** (`F4-8`) + **F.6** | `ForumPage.tsx` (шаблоны тем) + опциональный сид рубрикаторов |
| `CFE-001` | `P1` | `PdfViewerModal` качает весь 46.7 МБ PDF без `Range/206` и `?preview=true` | `STR-002` | **F.1** (`F1-3`) + **F.4** (`F4-6`) | `PdfViewerModal.tsx`, `MaterialPage.tsx`, `material_download_service.py` |
| `CFE-002` | `P1` | Гонка `FavoriteStar` на `Slow 3G`: 3 параллельных запроса | `FE-API-005`, `FE-UI-011` | **F.4** (`F4-3`) | `FavoriteStar.tsx`, `ProfileContext.tsx` |
| `CFE-003` | `P1` | Утечка `10/10` `blob:` URL в `ModerationTab` при уходе с `/admin` | `FE-API-007` | **F.4** (`F4-1`) | `ModerationTab.tsx`, `api/admin.ts` |
| `CFE-004` | `P1` | Лишний запрос `/api/materials` со старым `subject_id` при смене института | `FE-API-006` | **F.4** (`F4-3`) | `LibraryPage.tsx` |
| `CFE-005` | `P1` | Потеря вопроса при битом SSE JSON, нет «Повторить», тост перекрывает форму | `FE-API-009`, `FE-UI-012` | **F.4** (`F4-4`) | `api/ai_stream.ts`, `hooks/useAiChat.ts`, `AiChatTurn.tsx`, `ToastProvider.tsx` |
| `CFE-006` | `P2` | Сырые `Internal Server Error`/`Too Many Requests`, `role="alert"` вне экрана, `451` | `FE-UI-006` | **F.4** (`F4-2`, `F4-5`, `F4-6`, `F4-8`) | `lib/errorMessages.ts`, `api/materials.ts`, `UploadPage.tsx`, `MaterialPage.tsx`, `DocumentPreviewLazy.tsx` |
| `CFE-007` | `P2` | `Открыть (MD)` без `?preview=true`; спам вкладок `/admin` даёт 116 запросов | — | **F.4** (`F4-5`, `F4-6`) | `MaterialFilesSection.tsx`, `lib/adminTabCache.ts`, `AdminPage.tsx` |
| `CFE-008` | `P3` | Холодный Vite dev на `Slow 3G` + `+54` DOM-узла после 20 циклов модалок | — | **F.4** (`F4-3`, `F4-8`) | `vite.config.ts`, `ProfileModal.tsx`, `BugReportModal.tsx` |

---

## 4. Аудит 3: Telegram-бот, связка TMA и продуктовый UX (`45 / 45`)

| ID находки | Крит. | Краткая суть | Сквозной кластер | Целевая фаза и шаг | Целевые файлы |
|---|---|---|---|---|---|
| `TGB-CODE-001` | `P0` | `common.router` не подключён в `dp`; `cabinet.py` перехватывает `cb:menu`/`cb:noop` | — | **F.5** (`F5-1`) | `backend/app/bot.py`, `bot_routers/{common,cabinet}.py` |
| `TGB-CODE-002` | `P1` | `/start`, `/upload`, `/settings`, админ-команды без `StateFilter("*")` | `CORE-216` | **F.5** (`F5-2`) | `bot_routers/{menu_and_filters,ugc_upload,admin_panel}.py` |
| `TGB-CODE-003` | `P1` | `fsm_cancel` без `clear()`, шлёт в ЛС; утекает `lb_q`; теряется `ai_teacher_id` | `CORE-214`, `BOT-OWN-07` | **F.5** (`F5-2`, `F5-6`) | `bot_routers/{menu_and_filters,library_handlers,ai_search}.py` |
| `TGB-CODE-004` | `P2` | Стикеры/голосовые молчат в FSM; `open_teachers` сразу включает `waiting_query` | — | **F.5** (`F5-2`, `F5-5`) | `bot_routers/{menu_and_filters,teachers}.py` |
| `TGB-CODE-005` | `P1` | `split_html_safe` рвёт теги; `safe_edit` не падает в plain-text | `CORE-213` | **F.5** (`F5-1`, `F5-6`) | `bot_routers/{html_formatter,common,ai_search}.py` |
| `TGB-CODE-006` | `P2` | Нет `callback.answer()` и защиты `not modified`; `ugcpref:reset` игнорит ошибку | `TGB-STR-008` | **F.5** (`F5-1`, `F5-2`) | `bot_routers/{middlewares,menu_and_filters,ugc_upload}.py` |
| `TGB-CODE-007` | `P2` | Незащищённый `send_chat_action` и нет глобального `@dp.errors()` | `TGB-STR-009` | **F.5** (`F5-1`) | `bot_routers/middlewares.py`, `bot.py`, `menu_and_filters.py` |
| `TGB-CODE-008` | `P1` | `_ALBUM_BUFFER` (50×40 `bytes` в RAM) и загрузка документов в RAM → OOM `384m` | `TGB-STR-001` | **F.5** (`F5-2`) | `bot_routers/{ugc_upload,bot_core}.py`, `bot.py` |
| `TGB-CODE-009` | `P3` | Нет кэша `telegram_file_id`; при `not api_path` ложное «> 45 МБ» | `TGB-STR-001` | **F.5** (`F5-2`) + **M2** (`F.3`) | `bot_routers/library_handlers.py`, `models.py` (`telegram_file_id`) |
| `TGB-CODE-010` | `P2` | `_patch_card` правит не то сообщение; `ugcmod:*` трактует неизвестное как `reject` | `TGB-UX-013` | **F.5** (`F5-6`) | `bot_routers/{admin_moderation,admin_panel}.py` |
| `TGB-CODE-011` | `P1` | `seen`/`cooldown` ставятся до `send_message`; `_REPORTS_SEEDED` при ошибке | — | **F.5** (`F5-1`) | `bot_routers/{background_workers,alerts_worker}.py` |
| `TGB-CODE-012` | `P1` | Неатомарный `update_data` в `BackendHttpStorage`, split-brain, безлимитный `_LOCAL_FALLBACK` | `CORE-211`, `CORE-212` | **F.5** (`F5-1`) | `bot_routers/storage.py` |
| `TGB-CODE-013` | `P1` | Рассинхрон `owner_key` в `upload_prefs` (`web:<sha256>` vs `tg:<hmac>`) | `CORE-003` | **F.1** (`F1-1`) + **F.5** (`F5-3`) | `services/upload_prefs.py`, `routers/{autocomplete,ugc}.py` |
| `TGB-CODE-014` | `P1` | `ugcpref:on` и `ugcpref:inst` шлют неполный `PUT` и затирают остальные поля | — | **F.1** (`F1-1`) + **F.5** (`F5-3`) | `bot_routers/ugc_upload.py`, `services/upload_prefs.py`, `routers/autocomplete.py` |
| `TGB-CODE-015` | `P1` | Cookie `tg_verified` с `SameSite=Lax` вместо `None` в HTTPS TMA iframe | `API-004` | **F.1** (`F1-1`) + **F.5** (`F5-3`) | `backend/app/routers/auth.py` |
| `TGB-CODE-016` | `P1` | `/internal/bot/state/{key}` возвращает `500` вместо `503` | `API-001` | **F.1** (`F1-1`) + **F.5** (`F5-1`) | `repositories/bot_state_repo.py`, `routers/bot_state.py` |
| `TGB-CODE-017` | `P2` | `384m` + `tmpfs 128m` конфликтуют с параллельными 45 МБ скачиваниями | `TGB-STR-001` | **F.5** (`F5-2`, `F5-3`) | `bot_routers/{library_handlers,ugc_upload}.py`, `docker-compose.prod.yml` |
| `TGB-CODE-018` | `P2` | Нет валидации `X-TG-User-Id` в `/internal/ugc/*` и `uploader_hash=None` | `API-010` | **F.1** (`F1-1`) + **F.5** (`F5-3`) | `routers/{ugc,autocomplete}.py`, `deps.py`, `tg_identity.py` |
| `TGB-CODE-019` | `P2` | Протухший `initData` в `sessionStorage` не чистится при `401`; нет `startapp` | `FE-API-005` | **F.4** (`F4-3`) + **F.5** (`F5-3`) | `frontend/src/lib/telegramWebApp.ts`, `ProfileContext.tsx`, `App.tsx` |
| `TGB-CODE-020` | `P2` | `init_prod_env.py` без `TG_WEBAPP_DATA_SECRET`; фиктивный `healthcheck` у `bot` | `INF-010` | **F.1** (`F1-8`) + **F.5** (`F5-3`) | `scripts/init_prod_env.py`, `docker-compose*.yml` |
| `TGB-CODE-021` | `P3` | `cabinet.py` показывает/удаляет только `materials`, игнорируя 3 других типа | `BOT-OWN-08` | **F.5** (`F5-5`) | `bot_routers/{cabinet,teachers,tree}.py` |
| `TGB-STR-001` | `P1` | `3× 44.5 MiB > 128m tmpfs` (`ENOSPC`); UGC `19 MiB` даёт `+38.87 MiB` RAM | `TGB-CODE-008`, `TGB-CODE-017` | **F.5** (`F5-2`) | `bot_routers/{library_handlers,ugc_upload}.py` (`Semaphore(2)`, `SpooledTemporaryFile`) |
| `TGB-STR-002` | `P1` | `legacy` PDF `/m/831` отдаётся ботом в чат с риском утечки ПДн | `PII-004` | **F.2** (`F2-1`) + **F.5** (`F5-2`) | `routers/materials.py`, `schemas.py`, `bot_routers/library_handlers.py` |
| `TGB-STR-003` | `P1` | Альбом из 5 PDF в `ugc_document` дробится на 5 отдельных заявок | `ADP-001` | **F.5** (`F5-2`) | `bot_routers/ugc_upload.py` |
| `TGB-STR-004` | `P2` | При `>50` параллельных альбомах старые удаляются без уведомления | — | **F.5** (`F5-2`) | `bot_routers/ugc_upload.py` |
| `TGB-STR-005` | `P2` | Разная скорость скачивания фото в альбоме путает порядок страниц | — | **F.5** (`F5-2`) | `bot_routers/ugc_upload.py` (сортировка по `message_id`) |
| `TGB-STR-006` | `P1` | Старые inline-кнопки (`mt:*`, `tr:*`) сохраняют чужой активный FSM | — | **F.5** (`F5-2`) | `bot_routers/middlewares.py` (`AutoResetFsmOnNavMiddleware`) |
| `TGB-STR-007` | `P2` | Текст в `UploadStates` даёт `UNHANDLED`; фото → «ожидается текст» | `TGB-CODE-004` | **F.5** (`F5-2`) | `bot_routers/{ugc_upload,menu_and_filters}.py` |
| `TGB-STR-008` | `P1` | Нет `callback.answer()` и перехвата ошибок Telegram в фильтрах/отмене | `TGB-CODE-006` | **F.5** (`F5-1`) | `bot_routers/middlewares.py` (`CallbackAnswerMiddleware`) |
| `TGB-STR-009` | `P2` | `safe_edit` теряет сообщение при HTML-ошибке; `RetryAfter`/`Forbidden` падают | `TGB-CODE-005`, `TGB-CODE-007` | **F.5** (`F5-1`) | `bot_routers/{html_formatter,middlewares}.py`, `bot.py` |
| `TGB-STR-010` | `P3` | Сырой `HTTP 451` на английском; `429`/`451`/`500` маскируются под «не найден» | — | **F.5** (`F5-1`, `F5-5`) | `bot_routers/{common,library_views,library_handlers}.py` |
| `TGB-UX-001` | `P1` | Чужой бренд «Студенческий хаб»; нет `WebAppInfo` на dev HTTP и в разделах | `BOT-OWN-01` | **F.5** (`F5-3`, `F5-4`) | `bot_routers/{menu_and_filters,keyboards}.py`, `docker-compose.yml` |
| `TGB-UX-002` | `P1` | 8-кнопочная 4-рядная Reply-клавиатура, дубль `🏠`, потеря черновика на Форуме | `BOT-OWN-02` | **F.5** (`F5-4`, `F5-5`) | `bot_routers/{keyboards,common,forum}.py` |
| `TGB-UX-003` | `P1` | Заглушка `🔍 Поиск`, обманчивый placeholder, провал вопросов/фамилий/групп | `BOT-OWN-03` | **F.5** (`F5-4`) | `bot_routers/omnibox.py` (Smart Omnibox `0¥`), `keyboards.py` |
| `TGB-UX-004` | `P2` | `1 · И1`, 2 страницы для 13 институтов, нет поиска группы на 1-м экране, `7–10` тапов | `BOT-OWN-04`, `CORE-217` | **F.5** (`F5-5`) | `bot_routers/{tree,common}.py` |
| `TGB-UX-005` | `P1` | Оборванные кнопки `[:28]`, вечный `♻️ Сброс`, нет курса/сортировки, потеря «Назад» | `BOT-OWN-05` | **F.5** (`F5-5`) | `bot_routers/{library_views,library_handlers}.py` |
| `TGB-UX-006` | `P1` | Игнор `failed` (`/m/3532`), сырой MD, сырой `%`-URL >45 МБ, `/guillemot*.cyr` | `CAT-001`, `CAT-008`, `UX-003..006` | **F.5** (`F5-5`) + **F.2** + **F.6** | `bot_routers/{library_views,library_handlers}.py`, clean rescrape |
| `TGB-UX-007` | `P1` | В `➕ Загрузить` сырой localhost URL и `.MD`, сырые ID в `/settings`, мёртвый `UploadStates` | `BOT-OWN-06` | **F.5** (`F5-2`, `F5-3`, `F5-5`) | `bot_routers/ugc_upload.py`, `services/tg_upload_flow.py` |
| `TGB-UX-008` | `P1` | 4 паттерна отмены FSM, грязный `fsm_cancel`, мёртвый `FilterStates` | `BOT-OWN-07` | **F.5** (`F5-2`) | `bot_routers/{menu_and_filters,bot_core,teachers,cabinet}.py` |
| `TGB-UX-009` | `P1` | В Кабинете только 1/4 типов избранного, активная `cb:gm` без группы, нет `-24 → -25` | `BOT-OWN-08`, `TGB-CODE-021` | **F.5** (`F5-5`) | `bot_routers/{cabinet,teachers,tree}.py` |
| `TGB-UX-010` | `P1` | Пустой Форум с 5 фильтрами по пустоте и потерей категории при возврате | `BOT-OWN-09`, `UX-017` | **F.5** (`F5-5`) | `bot_routers/forum.py` |
| `TGB-UX-011` | `P1` | Карточка препода скрывает `strictness_score`, `aliases`, `exam_tips`; `⭐ без оценки` | — | **F.5** (`F5-5`) | `bot_routers/teachers.py` |
| `TGB-UX-012` | `P1` | ИИ-ответ в боте: сырой LaTeX, `---`, таблицы, некликабельные `[1]..[N]` | — | **F.5** (`F5-6`) | `bot_routers/{html_formatter,ai_search}.py` |
| `TGB-UX-013` | `P2` | Админ-бот: нет `/admin`, сырые метки, удаление в 1 клик `rep:delete`, `disc:skip` | `TGB-CODE-010` | **F.5** (`F5-6`) | `bot_routers/{admin_panel,admin_moderation}.py`, `moderation_view.py` |
| `TGB-UX-014` | `P3` | Срезы `[:28]`/`[:24]` без `…`, 5 форматов префиксов институтов, мёртвый код | — | **F.5** (`F5-2`, `F5-5`) | `bot_routers/{html_formatter,bot_core}.py` |

---

## 4. Сквозные требования владельца (`OWN-01..06`, `BOT-OWN-01..09`, Решения `A/B`, `Трек C`)

| Символ / Решение | Суть требования | Фазы и шаги закрытия |
|---|---|---|
| `OWN-01` | Убрать ложные замазки `BinarySanitizer` на титульниках МАИ, графиках и слайдах | **F.2** (`F2-2`, `F2-4`: `SanitizeContext`, морфология не-фамилий, запрет слепого `body_mode` сноса) + **F.6** (чистый пересбор) |
| `OWN-02` | Закрыть пропуски `_Бадрихин П. А.`, `МЗО-`, `1Агафонов`, путей ОС, гибридных PDF и `legacy` | **F.2** (`F2-1`, `F2-2`, `F2-4`) + **F.3** (`F3-0`, `F3-2`) + **F.6** (`F6-2`) |
| `OWN-03` | Убрать слитные ФИО (`ИвченкоМатвей`), заглушки (`titlepage`, `Add your files`), `/guillemot*.cyr` | **F.2** (`F2-5`) + **F.3** (`F3-3`) + **F.4** (`F4-6`) + **F.6** |
| `OWN-04` | Починить `id=3532` (`failed`), 74.7 КБ промпт `SubjectMatcher`, союз «и» и `other` предметы | **F.1** (`F1-4`) + **F.2** (`F2-6`) + **F.3** (`F3-2`) + **F.4** (`F4-6`) |
| `OWN-05` | Починить `.md` / обрывки GitHub `README.md`, альбомы TG, `MAX_FILES_PER_REPO=15`, `id=1186` | **F.2** (`F2-5`) + **F.3** (`F3-3`) + **F.4** (`F4-6`) + **F.6** |
| `OWN-06` | Отсечь мусор без учебной ценности (титульники, ведомости, лицензии, фото `prepods_*`) | **F.2** (`F2-7`) + **F.3** (`F3-3`) + **F.6** (`F6-3`, `F6-5`) |
| `BOT-OWN-01`..`09` | Бренд `STUDENT DUMP`, 2-рядная Reply, Smart Omnibox (`0¥`), 1-экранное Дерево, `[1..5]` Библиотека, `/settings`, чистый `fsm_cancel`, 4 типа избранного, чистый Форум | **F.5** (`F5-1` .. `F5-7`) |
| **Решение A** | Полный холодный бэкап (БД + MinIO) → чистка справочников → сброс материалов → 48ч пересбор с `soak_monitor.py` → `diff_old_vs_new.py` | **F.6** (`F6-1` .. `F6-5`) |
| **Решение B** | «Центр источников» в `/admin`: Web, реестр GitHub/GitLab, TG с названиями и `t.me`/`t.me/c/` ссылками, Discovery, безопасный импорт групповых чатов TG | **F.3** (`F3-1`, `F3-5`) |
| **Трек C** | Завершающая ООП-декомпозиция всех модулей `> 600 L` + 100% Gate `<= 650 L` строго до 48-часового сбора | **F.1..F.5** (критичные монолиты на месте) + **Трек C** (`07_PHASE_F6_RESCRAPE_SOAK_AND_TRACK_C_OOP.md` §1) |

---

## 5. Итоговая сверка счётчиков (`240 / 240`, пропущено: `0`)

| Аудит | Префикс | Ожидалось по `INDEX.md` / отчётам | Включено в матрицу | Покрытие |
|---|---|---:|---:|---:|
| **1A** (`01a_backend_security_stress`) | `API-*` | `12` (`API-001..012`) | `12` | `100%` |
| **1A** (`01a_backend_security_stress`) | `CORE-*` | `46` (`CORE-001..013`, `CORE-101..108`, `CORE-201..225`) | `46` | `100%` |
| **1A** (`01a_backend_security_stress`) | `INF-*` | `13` (`INF-001..013`) | `13` | `100%` |
| **1A** (`01a_backend_security_stress`) | `PEN-*` | `6` (`PEN-001..006`) | `6` | `100%` |
| **1A** (`01a_backend_security_stress`) | `STR-*` | `8` (`STR-001..008`) | `8` | `100%` |
| **1B** (`01b_scraper_data_pii`) | `SCR-*` | `11` (`SCR-001..011`) | `11` | `100%` |
| **1B** (`01b_scraper_data_pii`) | `ADP-*` | `10` (`ADP-001..010`) | `10` | `100%` |
| **1B** (`01b_scraper_data_pii`) | `PII-*` | `11` (`PII-001..011`) | `11` | `100%` |
| **1B** (`01b_scraper_data_pii`) | `CAT-*` | `12` (`CAT-001..012`) | `12` | `100%` |
| **1B** (`01b_scraper_data_pii`) | `REC-*` | `5` (`REC-001..005`) | `5` | `100%` |
| **2** (`02_frontend_ux`) | `FE-API-*` | `12` (`FE-API-001..012`) | `12` | `100%` |
| **2** (`02_frontend_ux`) | `FE-UI-*` | `15` (`FE-UI-001..015`) | `15` | `100%` |
| **2** (`02_frontend_ux`) | `VIS-*` | `9` (`VIS-001..009`) | `9` | `100%` |
| **2** (`02_frontend_ux`) | `UX-*` | `17` (`UX-001..017`) | `17` | `100%` |
| **2** (`02_frontend_ux`) | `CFE-*` | `8` (`CFE-001..008`) | `8` | `100%` |
| **3** (`03_tgbot_ux`) | `TGB-CODE-*` | `21` (`TGB-CODE-001..021`) | `21` | `100%` |
| **3** (`03_tgbot_ux`) | `TGB-STR-*` | `10` (`TGB-STR-001..010`) | `10` | `100%` |
| **3** (`03_tgbot_ux`) | `TGB-UX-*` | `14` (`TGB-UX-001..014`) | `14` | `100%` |
| **ИТОГО** | **18 префиксов** | **`240`** (`85 + 49 + 61 + 45`) | **`240`** | **`100% (missing_ids = [])`** |
