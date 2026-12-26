# Аудит 1A — Поток 2: Сервисы, репозитории, модели, миграции, воркеры и shared/mai_common (CORE-*)

## Поток 2A: Модели, БД, миграции и репозитории (`CORE-001`..`CORE-013`)

Зона покрытия: 60 файлов (`db.py`, `models.py`, `models_knowledge.py`, `alembic/env.py`, `alembic/script.py.mako`, 32 миграции `alembic/versions/*.py`, 23 модуля `repositories/*.py`), а также сверка с живой схемой PostgreSQL (`alembic_version = a6b7c8d9e011`).

### [CORE-001] [P1] Гонка (race condition) при пересчёте статистики отзывов и двойной UPDATE `teachers`
- **Категория:** Целостность данных / Конкурентность / ORM
- **Локация:** `backend/app/repositories/teachers_repo.py:L259-L311`
- **Суть бага:** В `insert_review_and_refresh_stats` вставка `TeacherReview` и агрегация `COUNT(*)` + `md5(string_agg(review_hash, ...))` по `teacher_reviews` выполняются под уровнем изоляции `READ COMMITTED` без блокировки строки `teachers` (`SELECT ... FOR UPDATE` или `pg_advisory_xact_lock`). Кроме того, и в `insert_review_and_refresh_stats` (`L285-L294`), и в `update_teacher_fields` (`L302-L309`) сначала изменяется ORM-объект `teacher`, а затем при активном `autoflush=True` вызывается `await db.execute(update(Teacher)...)`, что генерирует два отдельных `UPDATE teachers` на одну строку в рамках одной транзакции.
- **Доказательство / Воспроизведение (PoC):** При двух одновременных запросах `POST /teachers/{id}/reviews` для одного преподавателя транзакции T1 и T2 вставляют свои отзывы и выполняют `SELECT count(*) AS cnt, md5(string_agg(...)) FROM teacher_reviews WHERE teacher_id = :tid AND moderation_status = 'approved'` до коммита друг друга. Ни одна не видит ещё не зафиксированную строку соседа; в итоге вторая по коммиту транзакция перезаписывает `teachers.reviews_count` значением `N+1` вместо `N+2` и формирует неполный `reviews_hash`.
- **Реальный риск:** Постоянный рассинхрон `teachers.reviews_count` и `reviews_hash` с фактическими отзывами (потеря обновлений счётчика и срыв/искажение перегенерации ИИ-досье преподавателя), а также лишние блокировки строки и WAL-записи от двойного `UPDATE`.

### [CORE-002] [P1] Удержание открытой транзакции БД вокруг сетевых вызовов MinIO и открытие вложенной сессии
- **Категория:** Транзакции / Пул соединений / Сетевой I/O в транзакции
- **Локация:** `backend/app/repositories/reports_repo.py:L42-L53` (совместно с `backend/app/services/reports_service.py:L443-L515`, `L698-L710`)
- **Суть бага:** `create_and_triage_report` добавляет `UserReport` в сессию `db`, выполняет `await db.flush()` (открывая транзакцию с записью и FK-блокировками), а затем внутри этой же незакрытой транзакции вызывает `await triage_report(db, report)`. Для категории `broken_file` ветка `_triage_broken_file` вызывает `_minio_problems`, который: (1) открывает вторую независимую сессию `SessionLocal()` (`_db_select_files`) при уже занятой `db`; (2) выполняет серию синхронных сетевых вызовов `stat_object` к MinIO в цикле по всем файлам материала, удерживая открытую транзакцию PostgreSQL и соединение пула/PgBouncer; (3) затем вызывает `_set_quarantined` → `pg_advisory_xact_lock`, беря advisory lock уже после `INSERT`/`flush()`.
- **Доказательство / Воспроизведение (PoC):** В `reports_repo.py:L44-L47`: `await db.flush(); await triage_report(db, report); await db.commit()`. При медленном MinIO или массовых жалобах `broken_file` на материалы с несколькими файлами каждая открытая транзакция держит 1 слот `SessionLocal` в ожидании сети MinIO и дополнительно запрашивает 2-й слот в `_db_select_files`.
- **Реальный риск:** Нарушение архитектурного инварианта (`AGENTS.md` §4 — запрет удержания транзакции во время MinIO/HTTP), риск исчерпания пула соединений БД (`db_pool_size=10`, `max_overflow=10`) и деградация отдачи других эндпоинтов при замедлении MinIO.

### [CORE-003] [P2] Неэкранированные `LIKE`/`ILIKE` шаблоны в фильтрах справочников и карточки преподавателя
- **Категория:** SQL / Корректность поиска / Wildcard-инъекция
- **Локация:** `backend/app/repositories/directory_repo.py:L32-L34`, `L141-L150`; `backend/app/repositories/teachers_repo.py:L196-L200`
- **Суть бага:**
  1. В `directory_repo.list_departments` (`L33`) и `directory_repo.list_teachers_directory` (`L143-L149`) пользовательский параметр `q` подставляется в `LIKE`/`ILIKE` (`f"%{q.strip()}%"`, `f"{norm}%"`, `f"%{norm}%"`) без `_escape_like` и без `escape="\\"`, хотя в этом же файле (`directory_repo.py:L12`) определена функция `_escape_like`.
  2. В `teachers_repo.get_teacher_detail_bundle` (`L197-L198`) подстрочный поиск материалов по преподавателю использует неэкранированные `Material.teacher.ilike(f"%{teacher.surname}%")` и `ilike(f"%{teacher.full_name}%")`.
- **Доказательство / Воспроизведение (PoC):** Передача `q=%` или `q=___` в `GET /directory/departments` и `GET /directory/teachers` (проходит `guard_search_query` при наличии букв/символов вида `a_%` или `_`) трактуется PostgreSQL как wildcard-маски вместо литеральных символов; для коротких фамилий (например, 2 буквы «Ли») `ilike("%Ли%")` даёт ложные совпадения подстроки в других словах.
- **Реальный риск:** Искажение выдачи справочников и привязки материалов в карточке преподавателя, неэффективное сканирование при ведущих `%` без нормализованного `escape_like`.

### [CORE-004] [P2] Сломанный `downgrade()` в миграции `71fd826c9ab9` и необратимые сужения типов в `3e56f369acad` и `f1d62a9a0dd0`
- **Категория:** Миграции Alembic / Необратимость откатов
- **Локация:**
  - `backend/alembic/versions/71fd826c9ab9_add_file_hash_to_material_files.py:L22-L34`
  - `backend/alembic/versions/3e56f369acad_scraper_knowledge_base.py:L197-L211`
  - `backend/alembic/versions/f1d62a9a0dd0_change_embedding_dim_to_1024.py:L22-L35`
- **Суть бага:**
  1. В `71fd826c9ab9` ограничение уникальности создано с именем `None` (`op.create_unique_constraint(None, 'material_files', ['file_hash'])`, в БД создалось как `material_files_file_hash_key`), а в `downgrade()` оставлено `op.drop_constraint(None, 'material_files', type_='unique')`.
  2. В `3e56f369acad` `downgrade()` сжимает `material_files.file_hash` с `VARCHAR(64)` до `VARCHAR(32)` без усечения.
  3. В `f1d62a9a0dd0` `downgrade()` меняет `document_chunks.embedding` с `VECTOR(1024)` обратно на `VECTOR(384)` без `USING` / очистки.
- **Доказательство / Воспроизведение (PoC):** В самой миграции `71fd826c9ab9` присутствует автогенерированный комментарий `# WARNING: constraint name is None; this directive will fail as rendered.` — вызов `alembic downgrade` через `71fd826c9ab9` падает в SQLAlchemy/Alembic; откат `3e56f369acad` при наличии 64-символьных SHA-256 падает с `value too long for type character varying(32)`; откат `f1d62a9a0dd0` при наличии 1024-мерных векторов падает с ошибкой размерности `pgvector`.
- **Реальный риск:** Невозможность корректного отката схемы через Alembic в аварийной ситуации без ручного вмешательства в БД.

### [CORE-005] [P2] Отсутствующие `CHECK`-ограничения целостности для `votes.value` и `anon_favorites.entity_type`
- **Категория:** Целостность схемы БД
- **Локация:**
  - `backend/app/models.py:L278-L286` (`Vote`), `backend/alembic/versions/c842e970289a_initial.py:L74-L81`
  - `backend/app/models_knowledge.py:L492-L509` (`AnonFavorite`), `backend/alembic/versions/f3a7c1d9e5b2_schedule_structure_and_profiles.py:L196-L214`
- **Суть бага:** У таблицы `votes` в модели указано `# -1 or +1`, но ни в `models.py`, ни в миграциях, ни в живой БД (`pg_constraint` для `votes`) нет ограничения `CHECK (value IN (-1, 1))`. У таблицы `anon_favorites` отсутствует `CHECK (entity_type IN ('group', 'subject', 'teacher', 'material'))`.
- **Доказательство / Воспроизведение (PoC):** Запрос к `pg_constraint` в живой БД показал для `votes` только `votes_pkey`, `votes_material_id_fkey`, `votes_token_hash_fkey`; для `anon_favorites` — `anon_favorites_pkey`, `fk_anon_favorites_user`, `uq_anon_favorites`. На уровне БД допустима вставка `votes.value = 1000` или `anon_favorites.entity_type = 'invalid'`.
- **Реальный риск:** Отсутствие защиты целостности данных на уровне БД — при обходе роутера или ошибке клиента `SUM(value)` в `votes_repo.apply_vote_tx` может быть искажён произвольным числом.

### [CORE-006] [P2] Рассинхрон деклараций ORM (`models.py`, `models_knowledge.py`) и живой схемы PostgreSQL
- **Категория:** Паритет ORM и БД / Alembic autogenerate
- **Локация:**
  - `backend/app/models.py:L69`, `L113-L234` (`Material`), `L288-L321` (`Thread`, `Post`), `L438-L450` (`UploadPref`), `L464-L497` (`UserReport`)
  - `backend/app/models_knowledge.py:L166-L185` (`TeacherReview`), `L312-L347` (`ScrapedItem`), `L365-L398` (`TelegramMessage`)
- **Суть бага:** Независимая программная сверка `Base.metadata` с живой БД (`information_schema.columns`, `pg_indexes`, `pg_constraint`) выявила расхождения:
  1. Индексы присутствуют в БД, но отсутствуют в ORM: `materials.ix_materials_title_trgm` и `materials.ix_materials_teacher_trgm` (из `e2b8c4d7f9a1`), `telegram_messages.ix_tg_messages_file_unique_id` (из `d8f3a1c5e7b2`).
  2. Несовпадение имени индекса: в БД на `scraped_items_queue(file_unique_id)` создан `ix_queue_file_unique_id` (`d8f3a1c5e7b2`), а в `models_knowledge.py:L343` задано `index=True`, что генерирует в ORM имя `ix_scraped_items_queue_file_unique_id`.
  3. `CheckConstraint` присутствуют в БД (из `e5c2a9f7d1b3`), но отсутствуют в ORM: `threads.ck_threads_moderation_status`, `posts.ck_posts_moderation_status`, `teacher_reviews.ck_teacher_reviews_moderation_status`.
  4. `server_default` присутствуют в БД, но отсутствуют в ORM: `materials.moderation_status` (`'approved'`), `upload_prefs.skip_prompts` (`false`), `user_reports.description` (`''`), `user_reports.status` (`'open'`).
- **Доказательство / Воспроизведение (PoC):** Подтверждено прямым сравнением `sqlalchemy.inspect(sync_conn)` по `public` схеме контейнера `db` и `models.Base.metadata`.
- **Реальный риск:** Запуск `alembic revision --autogenerate` попытается удалить рабочие GIN trgm-индексы (`ix_materials_title_trgm`, `ix_materials_teacher_trgm`), удалить `ix_tg_messages_file_unique_id` и пересоздать индекс на `scraped_items_queue`.

### [CORE-007] [P2] Построение тяжёлых индексов без `CONCURRENTLY` внутри транзакционных миграций
- **Категория:** Миграции Alembic / Блокировки таблиц в проде
- **Локация:**
  - `backend/alembic/versions/d3e4f5a6b708_w3_01a_halfvec_toast_and_indexes.py:L88-L115`
  - `backend/alembic/versions/a4c4e7f0b504_chunks_file_id_and_meta.py:L111-L122`
  - `backend/alembic/versions/e9a4b6c2f1d3_document_chunks_unique_content.py:L40-L43`
  - `backend/alembic/versions/e2b8c4d7f9a1_trgm_index_on_materials_title.py:L24-L31`
- **Суть бага:** В `d3e4f5a6b708` только HNSW-индекс `ix_chunks_embedding_hv` создаётся в `autocommit_block()` с `CONCURRENTLY`, тогда как 7 остальных индексов (включая тяжёлые GIN `ix_materials_discipline_trgm`, `ix_teachers_full_name_trgm`, `ix_teachers_subjects_gin` и `ix_chunks_material_with_embed`) создаются обычным `CREATE INDEX IF NOT EXISTS` в той же транзакции, что и батч-обновление `materials.search_tsv`. Аналогично `a4c4e7f0b504` и `e9a4b6c2f1d3` строят B-Tree и `UNIQUE` индексы на таблице `document_chunks` без `CONCURRENTLY`.
- **Доказательство / Воспроизведение (PoC):** В указанных миграциях `CREATE [UNIQUE] INDEX` вызывается без `with op.get_context().autocommit_block():` и ключевого слова `CONCURRENTLY`.
- **Реальный риск:** Наложение `SHARE` lock (блокировка любых `INSERT`/`UPDATE`/`DELETE`) на `materials`, `document_chunks`, `teachers` и `teacher_reviews` на время построения индексов при применении миграций на рабочей БД.

### [CORE-008] [P2] Игнорирование `DB_STATEMENT_TIMEOUT_MS` в режиме PgBouncer и флага `DB_USE_PGBOUNCER` в `alembic/env.py`
- **Категория:** Конфигурация БД / PgBouncer
- **Локация:** `backend/app/db.py:L17-L29` (`build_async_connect_args`); `backend/alembic/env.py:L49-L54`
- **Суть бага:** При `use_pgbouncer=True` функция `build_async_connect_args` возвращает только отключение prepared statement cache и не передаёт `statement_timeout` (ни в `server_settings`, ни через транзакционный хук). Настройка `settings.db_statement_timeout_ms` (`15000`) молча игнорируется при работе через PgBouncer (работает только глобальный `statement_timeout = 15s` самого сервера Postgres). Кроме того, в `alembic/env.py:L49` передаётся `is_pgbouncer_enabled(url=_migration_url, flag=False)`, игнорирующий `settings.db_use_pgbouncer`, если `DATABASE_DIRECT_URL` пуст и URL PgBouncer не содержит подстроку `pgbouncer` или `:6432`.
- **Доказательство / Воспроизведение (PoC):** Вызов `build_async_connect_args(use_pgbouncer=True, statement_timeout_ms=15000)` в живом контейнере `backend` вернул `{'statement_cache_size': 0, 'prepared_statement_cache_size': 0}` без `statement_timeout`.
- **Реальный риск:** Переопределение `DB_STATEMENT_TIMEOUT_MS` в `.env` не действует в dev/prod с PgBouncer, а при запуске Alembic через PgBouncer на нестандартном хосте/порту без `DATABASE_DIRECT_URL` возможна ошибка `prepared statement "__asyncpg_stmt_..." does not exist`.

### [CORE-009] [P3] Загрузка не-approved постов (`pending`/`rejected`) при выборке треда в `forum_repo.py` и `og_repo.py`
- **Категория:** Изоляция карантина / Избыточная выборка
- **Локация:** `backend/app/repositories/forum_repo.py:L45-L51`; `backend/app/repositories/og_repo.py:L62-L68`
- **Суть бага:** Оба метода `get_approved_thread_with_posts` загружают `Thread.posts` через `.options(selectinload(Thread.posts))` без SQL-фильтра `Post.moderation_status == 'approved'` (фильтрация переложена на вызывающие роутеры `threads.py` и `og.py`).
- **Доказательство / Воспроизведение (PoC):** В обоих файлах запрос содержит `Thread.moderation_status == "approved"` и `.options(selectinload(Thread.posts))` без `with_loader_criteria` или `Thread.posts.and_(...)`.
- **Реальный риск:** Вычитывание в память всех отклонённых/спам-постов треда при его просмотре и риск утечки не-approved постов при повторном использовании метода новым сервисом/роутером.

### [CORE-010] [P3] Передача naive `datetime.now()` в колонку `timestamptz` (`threads.updated_at`)
- **Категория:** Типы данных / Работа со временем
- **Локация:** `backend/app/repositories/forum_repo.py:L88` (`create_post`)
- **Суть бага:** Обновление времени ветки выполняется выражением `.values(updated_at=datetime.now())` — передаётся naive `datetime` без часового пояса в колонку `DateTime(timezone=True)`, тогда как в остальной кодовой базе используются `func.now()` или `datetime.now(timezone.utc)`.
- **Доказательство / Воспроизведение (PoC):** Строка `L88`: `await db.execute(update(Thread).where(Thread.id == thread_id).values(updated_at=datetime.now()))`.
- **Реальный риск:** Зависимость от локального `TZ` контейнера при записи через `asyncpg` и риск расхождения/ошибок сравнения с aware-датами.

### [CORE-011] [P3] Ранний возврат без `rollback()` после захвата блокировок (`admin_ops_repo.py`, `moderation_repo.py`)
- **Категория:** Транзакции / Блокировки
- **Локация:** `backend/app/repositories/admin_ops_repo.py:L92-L120`; `backend/app/repositories/moderation_repo.py:L54-L60`, `L69-L75`
- **Суть бага:**
  1. `retry_outbox_event` захватывает строчную блокировку `with_for_update()` и в ветках `already_done` / `dedup_conflict` завершает функцию без `await db.rollback()`.
  2. `approve_material_tx` и `reject_material_tx` сначала вызывают `acquire_material_lock_async` (захватывает `pg_advisory_xact_lock`), а при `material is None` возвращают `False` без отката начатой транзакции.
- **Доказательство / Воспроизведение (PoC):** При `material is None` в `moderation_repo.py:L56-L59` или `dedup_conflict` в `admin_ops_repo.py:L119-L120` блокировка и транзакция остаются активными в сессии `db` до её закрытия в `get_db()`.
- **Реальный риск:** Если метод вызывается внутри более длинного обработчика или составного сценария, блокировка удерживается дольше необходимого (на уровне одиночного HTTP-запроса снимается при закрытии сессии).

### [CORE-012] [P3] Неоптимальные запросы: двойной `COUNT(*)`, глубокий `OFFSET`, многократные CTE и full-scan `takedown_hashes`
- **Категория:** Производительность SQL
- **Локация:**
  - `backend/app/repositories/materials_repo.py:L255, L313` (`list_materials`)
  - `backend/app/repositories/search_repo.py:L135-L136` (`search_materials_fts`)
  - `backend/app/repositories/structure_repo.py:L319-L339` (`list_group_subject_materials`)
  - `backend/app/repositories/admin_ops_repo.py:L39-L73` (`get_overview_counts`)
  - `backend/app/repositories/scraper_admin_repo.py:L140-L185` (`discovered_summary_counts`)
  - `backend/app/repositories/takedown_repo.py:L109-L116` (`list_dhash_candidates_async`/`sync`)
- **Суть бага:**
  1. `list_materials` и `search_materials_fts` дважды исполняют сложный поисковый запрос (`UNION` + `pg_trgm` + `FTS` + `scoped_materials`): один раз для `SELECT count(*) FROM (stmt.subquery())`, второй — для страницы `OFFSET ... LIMIT`. При этом на `page` отсутствует ограничение сверху на глубоких страницах.
  2. `list_group_subject_materials` прогоняет один и тот же `_SUBJECT_MATERIALS_CTE` трижды в 3 отдельных SQL-запросах.
  3. `get_overview_counts` и `discovered_summary_counts` выполняют по 4 последовательных `SELECT count(*)` вместо одного агрегатного запроса.
  4. `list_dhash_candidates_*` вычитывает все `dhash` из `takedown_hashes` целиком без `LIMIT` и без band-индексирования (в отличие от `material_phashes.b0..b6`).
- **Доказательство / Воспроизведение (PoC):** Анализ SQL-потоков в указанных модулях; подтверждается отсутствием `LIMIT` в `_LIST_DHASH_CANDIDATES_SQL` (`takedown_repo.py:L33-L36`) и 3 последовательными `db.execute` по `_SUBJECT_MATERIALS_CTE` (`structure_repo.py:L319-L339`).
- **Реальный риск:** Лишняя нагрузка на CPU/IO PostgreSQL под конкурентной нагрузкой на каталог/поиск и линейная деградация при росте `takedown_hashes` или глубоком `OFFSET`.

### [CORE-013] [P3] Нарушение инварианта окончаний строк LF (`CR=0`) в `alembic/script.py.mako` и 17 миграциях
- **Категория:** Дисциплина репозитория / Кодировки
- **Локация:** `backend/alembic/script.py.mako` и 17 файлов `backend/alembic/versions/*.py` (`61fb864796d6`, `71fd826c9ab9`, `770d3d143516`, `a7c4e1f8b2d6`, `b4e8d2f6a1c3`, `bbd4fa0a7fbb`, `bd6055631969`, `c7d2e9f4a1b8`, `c842e970289a`, `d8f3a1c5e7b2`, `d9a4c1b7e2f5`, `e2b8c4d7f9a1`, `e5c2a9f7d1b3`, `e9a4b6c2f1d3`, `f1d62a9a0dd0`, `f2b7c9d1a4e6`, `f3a7c1d9e5b2`)
- **Суть бага:** Перечисленные файлы сохранены с окончаниями строк CRLF (`\r\n`), а `script.py.mako` с CRLF автоматически создаёт CRLF при генерации каждой новой миграции Alembic.
- **Доказательство / Воспроизведение (PoC):** Проверка байтов показала `CR > 0` в 18 из 60 файлов зоны покрытия (UTF-8 BOM отсутствует во всех 60 файлах).
- **Реальный риск:** Нарушение регламента `AGENTS.md` §4 («строго UTF-8 без BOM и LF (`CR=0`)»), лишние diff по окончаниям строк при правках.

---

## Поток 2B: Сервисы, `shared/mai_common` и `eval`-скрипты (`CORE-101`..`CORE-108`)

### [CORE-101] [P1] Нарушение транзакционных границ и преждевременный `commit()` внутри `FOR UPDATE SKIP LOCKED` в `discovery_autopilot` / `source_commands`
- **Категория:** Транзакции БД / Блокировки / Сетевой и дисковый I/O
- **Локация:** `backend/app/services/discovery_autopilot.py:L431-L462, L566-L625, L938-L972, L1076-L1143`, `backend/app/services/source_commands.py:L911-L1111`
- **Суть бага:** В фазе 3 функции `run_auto_decide` открывается транзакция с блокировкой строк `SELECT ... FOR UPDATE SKIP LOCKED` по списку `write_ids`, после чего в цикле для каждого кандидата вызывается `apply_candidate_decision(db, live_row, verdict)` → `source_commands.approve_discovered_source(db, item)`. Методы `add_site_source`, `add_cloud_folder_source` и `add_github_source` внутри `source_commands.py`:
  1. выполняют DNS-резолв (`await parse_add_site_async(raw)`) внутри активной транзакции с `FOR UPDATE`-блокировками;
  2. вызывают `await db.commit()` (L953, L1005, L1070) и `await enqueue_sync_request(...)` (сетевой `RPUSH` в Redis) **до** того, как `apply_candidate_decision` проставит `item.status = "approved"` и до обработки остальных строк батча;
  3. для `telegram` (`add_tg_source`) и в `post_check_auto_sources` (`_disable_auto_source`, L953-L965) выполняют синхронный дисковый I/O (`_atomic_write` YAML/TXT-файлов) и Redis I/O прямо внутри открытой транзакции `AsyncSession` на event loop.
- **Доказательство / Воспроизведение (PoC):**
  1. В таблице `discovered_sources` есть 2+ кандидата со `status='candidate'` (например, `website` и `github`), оба одобрены в фазе 2.
  2. `run_auto_decide` открывает `write_db`, берёт `FOR UPDATE SKIP LOCKED` на оба `id`.
  3. На первом кандидате `add_site_source` делает `await parse_add_site_async(...)` (DNS под локом), затем `await db.commit()` (снимая `FOR UPDATE`-блокировки со второго кандидата и фиксируя `WebSource`), затем `enqueue_sync_request(...)` (отправка задачи в Redis), и только затем `apply_candidate_decision` меняет `live_row.status = 'approved'` уже в новой неявной транзакции.
  4. При ошибке на втором кандидате или обрыве до финального `await write_db.commit()` первый `WebSource` и задача в Redis уже зафиксированы, тогда как `DiscoveredSource.status` остаётся `'candidate'`.
- **Реальный риск:** Удержание соединений/блокировок PG/PgBouncer на время DNS/Redis/файлового I/O, преждевременное снятие `FOR UPDATE SKIP LOCKED` с батча, рассинхронизация `web_sources` / Redis-очереди и `discovered_sources.status`, блокировка event loop файловым I/O.

### [CORE-102] [P1] Вложенный `SessionLocal()` и сетевые вызовы `MinIO.stat_object` внутри открытой write-транзакции `reports_service.triage_report`
- **Категория:** Транзакции БД / Пул соединений / Сетевой I/O
- **Локация:** `backend/app/services/reports_service.py:L601-L669, L761-L793`
- **Суть бага:** При обработке жалобы категории `broken_file` функция `triage_report(db, report)` (вызываемая после `flush()` в уже открытой write-транзакции `db`) вызывает `await _triage_broken_file(db, report, material)` → `await _minio_problems(int(material.id))`. Внутри `_minio_problems`:
  1. открывается **второе параллельное соединение** с БД через `await _db_select_files(material_id)` (`async with SessionLocal() as session:`), пока внешняя сессия `db` ещё держит открытую транзакцию и соединение из пула;
  2. в цикле по каждому файлу материала выполняется сетевой запрос к MinIO (`await asyncio.to_thread(storage.client().stat_object, settings.minio_bucket, key)`) при открытой write-транзакции `db`.
- **Доказательство / Воспроизведение (PoC):**
  1. Пользователь отправляет `POST /reports` с `kind="material_report"`, `category="broken_file"` для материала с несколькими файлами.
  2. Роутер добавляет `UserReport` в `db`, вызывает `await db.flush()` (транзакция `db` открыта и удерживает коннект из пула) и передаёт `db` в `await triage_report(db, report)`.
  3. `_minio_problems` запрашивает второй коннект из того же пула (`SessionLocal()`) и затем последовательно ждёт сетевых `stat_object` в MinIO до окончания транзакции `db`.
- **Реальный риск:** Взаимная блокировка / исчерпание пула соединений БД (pool exhaustion deadlock) при параллельных жалобах с малым `pool_size` (особенно за `PgBouncer`), удержание блокировок и соединений PostgreSQL на время сетевых таймаутов MinIO.

### [CORE-103] [P1] Обход обезличивания ПДн и детектора `residual_pii` на строках, начинающихся с маркера преподавателя (`_TEACHER_LINE_RE`)
- **Категория:** Утечка ПДн / Обход `privacy_core` и `BinarySanitizer`
- **Локация:** `shared/mai_common/privacy_core.py:L207-L211, L873-L882, L898-L903, L1113-L1126, L1228-L1238`
- **Суть бага:** Если строка начинается со слова из `_TEACHER_LINE_RE` (`проверил`, `преподаватель`, `руководитель`, `доцент`, `профессор` и т.д.), логика защиты преподавателя безусловно пропускает всю строку целиком во всех четырёх функциях:
  - `sanitize_text` (L1228-L1238): делает `continue` после `_mask_links_and_contacts` / `_mask_group_codes` / `_STUDENT_ID_RE`, пропуская `_mask_persons`, `_strip_lone_surnames` и последующий `_strict_pass`;
  - `_mask_inline_student_signatures` (L1115-L1117): делает `continue`, не маскируя конструкции `Выполнил: студент Иванов И.И.` на той же строке;
  - `_strict_pass` (L875-L881): делает `continue` даже в режиме `strict=True`;
  - `residual_pii` (L898-L903): явно пропускает `name == "person"` и `_is_surname_line(line)` на таких строках.
- **Доказательство / Воспроизведение (PoC):**
  Двухколоночный блок подписей на титульном листе PDF/DOCX/текста, извлечённый PyMuPDF или OCR в одну строку:
  `line = "Проверил: доцент Смирнов А.В.   Выполнил: студент Петров И.И."`
  - `sanitize_text(line, strict=True)` вернёт `"Проверил: доцент Смирнов А.В.   Выполнил: студент Петров И.И."` (ФИО студента `Петров И.И.` не скрыто).
  - `residual_pii(result)` вернёт `[]` (пустой список).
  - `BinarySanitizer` признает документ `clean` и опубликует ФИО студента в `clean/`-файле.
- **Реальный риск:** Пропуск ФИО студентов в публикацию и ложноотрицательный результат `residual_pii` в `BinarySanitizer` на реальных титульных листах с табличной/двухколоночной вёрсткой.

### [CORE-104] [P2] HTTP-запрос и синхронный Redis/файл I/O внутри открытой транзакции `AsyncSession` в `alerts_service.collect_alerts_status`
- **Категория:** Транзакции БД / Блокировка event loop
- **Локация:** `backend/app/services/alerts_service.py:L18-L71`
- **Суть бага:** В `collect_alerts_status(db)` сначала выполняется `ob = await get_outbox_counts(db)` (SQL `SELECT ... FROM outbox_events`, открывающий транзакцию на `db` без последующего `await db.rollback()`). Далее при открытой транзакции:
  1. синхронно вызывается `llm_budget.budget_block_reason(settings, kind="text")` прямо в `async def` (синхронный Redis `MGET` / `flock` файла, блокирующий event loop);
  2. выполняется сетевой HTTP-запрос `await fetch_scraper_health_snapshot()` с таймаутом `2.5` сек.
- **Доказательство / Воспроизведение (PoC):**
  Вызов `collect_alerts_status(db)` при медленном или недоступном `scraper:9100` (или `redis:6379`) держит соединение `db` в состоянии `idle in transaction` до 2.5 секунд (вместо явного `await db.rollback()` до сетевых вызовов и `asyncio.to_thread` для `budget_block_reason`, как сделано в `admin_ops_service.py:L133-L135`).
- **Реальный риск:** Удержание коннектов пула PG/PgBouncer во время сетевых таймаутов и блокировка asyncio event loop при деградации Redis.

### [CORE-105] [P2] Обход фильтра ссылок голыми гомоглифными доменами в `shared/mai_common/censorship.py`
- **Категория:** Обход цензуры / Анализ ссылок
- **Локация:** `shared/mai_common/censorship.py:L793-L797, L933-L965`
- **Суть бага:** В `_iter_links(raw)` шаблоны `_URL_RE` и `_BARE_LINK_RE` выполняются по представлению `latin` (`_link_view(base)`, где кириллические/греческие гомоглифы сведены к латинице), а шаблон `_BARE_DOMAIN_RE` (ловящий домены без схемы `http(s)://` и без `www.`) выполняется по `lower` (`_low_view(base)`). Так как `_BARE_DOMAIN_RE` допускает только `[a-z0-9-]`, любой голый домен с хотя бы одной гомоглифной буквой (кроме `t.me` и коротких доменов из `_BARE_LINK_RE`) не совпадает ни с одним из трёх регулярных выражений.
- **Доказательство / Воспроизведение (PoC):**
  Вызовы с кириллической гомоглифной буквой (`о`, `х`, `а`):
  - `check_text("pоrnhub.com/video")` → `action == "allow"`, `matches == []` (ожидалось `reject` / `hard`);
  - `check_text("1хbet.com")` → `action == "allow"` (ожидалось `reject` / `hard`);
  - `classify_links("mаi.ru/?to=https://evil.com")` → все списки пусты (ожидалось `phishing`).
- **Реальный риск:** Свободный пропуск гомоглифных NSFW/казино/фишинговых/реферальных доменов без протокола `https://` через посты форума, отзывы, жалобы и UGC-поля.

### [CORE-106] [P2] Пробелы в санитизации и `residual_pii`-проверке OOXML в `BinarySanitizer` (XLSX заголовки/колонтитулы/рисунки, DOCX диаграммы/графики, SVG в `/media/`)
- **Категория:** Утечка ПДн / Пробелы `BinarySanitizer`
- **Локация:** `backend/app/services/binary_sanitizer.py:L1477-L1522, L1586-L1657`
- **Суть бага:** В `_sanitize_ooxml_bytes` и `_extract_all_ooxml_text`:
  1. Для `xlsx` обрабатываются только `xl/sharedStrings.xml`, `<x:is>` в `xl/worksheets/*.xml` и `name` в `xl/workbook.xml`. Не очищаются и не проверяются пост-проверкой `residual_pii`: печатные колонтитулы листов (`<oddHeader>`, `<evenHeader>`, `<firstHeader>`, `<oddFooter>` в `xl/worksheets/sheet*.xml`), надписи на фигурах/рисунках (`xl/drawings/*.xml`, `<a:t>`), заголовки диаграмм (`xl/charts/*.xml`, `<a:t>`) и кэшированные строковые результаты формул (`<c t="str">...<v>...</v></c>`).
  2. Для `docx` очищаются и проверяются только `<w:t>`, тогда как `<a:t>` внутри `word/diagrams/data*.xml` и `word/charts/chart*.xml` (SmartArt и графики) пропускаются обоими проходами.
  3. В ветке `/media/` (L1594-L1615) фильтруются только растровые `_IMAGE_EXTS`; векторные `.svg`-файлы (которые являются XML и могут содержать текст с ПДн) копируются в очищенный архив без изменений.
- **Доказательство / Воспроизведение (PoC):**
  1. `.xlsx`-файл с колонтитулом страницы `<oddHeader>Выполнил: студент М8О-211Б-23 Иванов И.И.</oddHeader>` или текстовым блоком в `xl/drawings/drawing1.xml` → `BinarySanitizer.sanitize(..., anonymous=True)` возвращает `ok=True, status="clean"`, сохраняя ПДн в итоговом `.xlsx`.
  2. `.docx`-файл с диаграммой/SmartArt (`word/diagrams/data1.xml` с `<a:t>Иванов И.И. М8О-211Б-23</a:t>`) → проходит `BinarySanitizer` со статусом `clean`.
- **Реальный риск:** Утечка ФИО, шифров групп и контактов студентов внутри студенческих отчётов Excel/Word при публикации `clean/`-файлов.

### [CORE-107] [P2] Пиковое удержание в RAM до 40 полноразмерных фотоальбомов в `ugc_pipeline` + `ugc_photos.build_pdf`
- **Категория:** Потребление памяти (OOM-риск)
- **Локация:** `backend/app/services/ugc_pipeline.py:L290-L320`, `backend/app/services/ugc_photos.py:L92-L128`
- **Суть бага:** При потоковой загрузке альбома фотографий (`MAX_ALBUM_PHOTOS = 40`, лимит файла `ugc_max_file_mb = 25` МБ) `ugc_pipeline.ingest_ugc` сначала вычитывает все `SpooledUpload` в список `image_blobs: list[bytes]` целиком в RAM (L291-L299), затем передаёт его в `ugc_photos.build_pdf(image_blobs)`:
  - `build_pdf` держит в памяти одновременно: исходный `image_blobs`, полный список пережатых JPEG-байтов `normalized` (L100-L102) и **все** `len(normalized)` открытых растровых `PIL.Image` объектов `images` (L103) до окончания `images[0].save(..., append_images=images[1:])`.
- **Доказательство / Воспроизведение (PoC):**
  При загрузке 25–40 фото по 5–15 МБ (допустимо лимитами `ugc_max_photos=40`, `ugc_max_file_mb=25`) в контейнере `backend` (`mem_limit: 512m`) суммарное потребление `image_blobs` + `normalized` + декодированных RGB-буферов `PIL.Image` превышает доступный запас памяти процесса (в то время как для экономии RAM достаточно нормализовать/закрывать страницы по одной через временный файл или сразу освобождать `image_blobs`).
- **Реальный риск:** OOM-kill контейнера `backend` при загрузке крупного фото-конспекта несколькими или даже одним пользователем.

### [CORE-108] [P3] Дублирование ключей кэша `/search/ai` для синонимичного запроса на холодном старте процесса
- **Категория:** Кэш-согласованность / Эффективность кэша
- **Локация:** `backend/app/services/ai_search_service.py:L522-L526, L253-L263`
- **Суть бага:** В `_prepare_ai_request` вызывается `norm_res = resolve_subject_query_sync_cached(q)`, который обращается только к in-memory кэшу `subject_alias_cache` без загрузки из БД. Если кэш процесса ещё холодный (первый запрос после старта/перезапуска контейнера `backend`), `norm_res` равен `None`, поэтому ключ кэша строится по сырому `q` (например `"матан"`). Затем внутри `retrieve_rag_context` вызывается `await resolve_subject_query(db, q)`, который прогревает кэш алиасов; начиная со следующего запроса для `"матан"` `norm_res.is_pure_subject=True` и ключ кэша строится по `canonical_name` (`"математический анализ"`).
- **Доказательство / Воспроизведение (PoC):**
  1. После рестарта `backend` первый `GET /search/ai?q=матан` пишет ответ в Redis под хэшем `"матан"`.
  2. Второй `GET /search/ai?q=матан` получает `norm_res.canonical_name == "математический анализ"`, ищет в Redis ключ под хэшем `"математический анализ"`, получает cache miss и повторно запускает RAG + LLM.
- **Реальный риск:** Лишний платный вызов DeepSeek LLM и двойная задержка на первом синонимичном запросе после старта каждого воркера `backend`, а также неиспользуемая запись в `redis-cache`.

---

## Поток 2C: Воркеры, LLM/ML-клиенты, seeds и Telegram-бот (`CORE-201`..`CORE-225`)

### [CORE-201] [P1] Потеря идемпотентности и ложный `failed` при Celery retry после санитизации (`quarantine-raw/`)
- **Категория:** Воркеры / Идемпотентность / Pipeline
- **Локация:** `backend/app/worker_pipeline.py:L138-162`, `backend/app/worker_sanitization.py:L231-285`
- **Суть бага:** При обработке карантинного файла `_process` сначала скачивает объект по переданному в Celery-задачу `storage_key` (`quarantine-raw/...`), затем `_sanitize_quarantined_file` переносит файл в `clean/...`, обновляет `material_files.storage_key = clean_key`, ставит удаление `old_raw_key` в `outbox_events` и немедленно вызывает `drain_outbox_sync_best_effort`, удаляя исходник из MinIO. Если на следующем шаге (OCR, Vision, `ml-service` `/embed`, БД) происходит транзиентный сбой или воркер убивается по OOM/`visibility_timeout`, Celery повторяет задачу `process_document(material_id, "quarantine-raw/...")` со старым `storage_key`. При повторном запуске `_download(storage_key)` падает с `S3Error(NoSuchKey)` (который в `_is_transient_worker_error` не является транзиентным и сразу переводит материал в `status='failed'`), а даже если объект ещё не удалён из MinIO, `_resolve_file_record(material_id, storage_key)` ищет по `WHERE storage_key = :key`, получает `None` (в БД уже `clean_key`) и обрывает обработку со статусом `failed` («Запись файла в карантине не найдена»).
- **Доказательство / Воспроизведение (PoC):**
  1. Загрузить PDF в `quarantine-raw/abc.pdf`; в Celery попадает `(material_id, "quarantine-raw/abc.pdf")`.
  2. `_sanitize_quarantined_file` успешно переносит файл в `clean/...pdf`, коммитит `material_files.storage_key = 'clean/...pdf'` и удаляет `quarantine-raw/abc.pdf` через outbox.
  3. На шаге `_index_text` -> `get_embeddings` возникает временный таймаут/разрыв (или воркер перезапускается).
  4. Celery выполняет retry с исходным аргументом `"quarantine-raw/abc.pdf"`: `_download("quarantine-raw/abc.pdf")` на `worker_pipeline.py:L138` падает с `NoSuchKey` -> материал навсегда переходит в `status='failed'`.
- **Реальный риск:** Любой рестарт воркера или временная деградация `ml-service`/БД/Vision после этапа санитизации безвозвратно ломает обработку студенческого материала в `failed`, хотя очищенный файл уже лежит в `clean/`.

### [CORE-202] [P1] `MLServiceError` не считается транзиентной ошибкой, а `moderation_status='approved'` коммитится до расчёта эмбеддингов
- **Категория:** Воркеры / Отказоустойчивость / Целостность состояния
- **Локация:** `backend/app/worker_helpers.py:L157-190`, `backend/app/worker_indexing.py:L217-375`
- **Суть бага:**
  1. В `_is_transient_worker_error` перечислены `VisionTransientError`, `LLMUnavailable`, `S3Error`, `DBAPIError`, `urllib3`, `httpx.TransportError`, но отсутствует `MLServiceError` из `app.services.ml_client`. При 502/503/504 или таймауте `ml-service` (свыше ~2.6 с внутренних ретраев `ml_client`) `get_embeddings()` выбрасывает `MLServiceError`, который воркер классифицирует как фатальный: Celery retry не выполняется, материал сразу падает в `status='failed'`.
  2. В `_index_text` в первой короткой транзакции (`worker_indexing.py:L217-343`) до вызова `get_embeddings()` уже выставляются `moderation_status='approved'`, `moderated_at=now()`, `content_text`, `search_tsv` и удаляются старые чанки. Если последующий вызов `get_embeddings()` падает (например на 2-м батче из 10), в БД остаётся материал со статусом `status='failed'`, неполным набором чанков, несинхронизированным `chunk_count`, но уже с `moderation_status='approved'`.
- **Доказательство / Воспроизведение (PoC):**
  1. Загрузить PDF на 50 чанков; Vision/UGC-аудит даёт `approve_moderation=True`.
  2. Выполняется первая транзакция `worker_indexing.py:L243-343` (`moderation_status` становится `'approved'`).
  3. Во время батча `get_embeddings()` (`L372`) `ml-service` уходит в рестарт > 3 с и выбрасывает `MLServiceError`.
  4. `_is_transient_worker_error(MLServiceError(...))` возвращает `False` (`worker_helpers.py:L190`) -> `_run_bound_index_task` не делает `task.retry`, ставит `status='failed'`, а материал остаётся `approved` с обрезанными чанками и неверным `chunk_count`.
- **Реальный риск:** Временная недоступность или рестарт `ml-service` приводит к публикации (`approved`) недоиндексированных материалов без эмбеддингов/части чанков и без автоматического Celery retry.

### [CORE-203] [P1] Синхронный блокирующий Redis и файловый `flock` вызываются внутри `async` LLM-цепочки (`/search/ai`)
- **Категория:** Производительность / Async Event Loop / Redis
- **Локация:** `backend/app/llm_client.py:L157-168, L222-226, L320-324, L553-601, L695-740`, `backend/app/llm_budget.py:L55-68, L189-208`
- **Суть бага:** Асинхронные функции `chat()`, `chat_stream()`, `deepseek_chat()` и `deepseek_chat_stream()`, работающие в основном event loop FastAPI (обслуживающем `/search/ai`), вызывают синхронные функции `_breaker_redis()` (`get_sync_redis`), `breaker_remaining()`, `_note_failure()`, `_note_success()` и `llm_budget.record_live_usage()`. При сбое или задержке Redis каждый такой вызов выполняет блокирующий TCP connect/read (до `1.5s + 2.0s` в `redis_client.py`) либо fallback на синхронный файловый I/O под `fcntl.flock` прямо в потоке event loop без `asyncio.to_thread` и без `get_async_redis`.
- **Доказательство / Воспроизведение (PoC):**
  1. Клиент вызывает `POST /search/ai` -> `rag_prompts.ask_llm` -> `llm_client.chat` (`async def`).
  2. В `chat()` (`L720`) вызывается `breaker_remaining("deepseek")` -> `_breaker_redis().get(...)` (sync Redis `get()`).
  3. В `deepseek_chat()` (`L226`) вызывается `_record_live_usage` -> `llm_budget.record_live_usage` -> `client.eval(INCR_METRICS_LUA, ...)` (sync Redis `eval()`) и далее `_note_success()` -> `client.delete(...)`.
  4. При паузе/недоступности Redis event loop FastAPI блокируется на несколько секунд на каждый запрос, останавливая все остальные HTTP-хендлеры и healthcheck `/health/live`.
- **Реальный риск:** Деградация Redis вызывает лавинообразную блокировку всего async-бэкенда и падение liveness-проб.

### [CORE-204] [P2] Outbox relay в фазе 3 не проверяет `locked_by`, допуская гонку при истечении `claim_timeout`
- **Категория:** Transactional Outbox / Конкурентность
- **Локация:** `backend/app/worker_relay.py:L46-112, L372-383, L436-447`
- **Суть бага:** При захвате пачки `_CLAIM_SQL` устанавливает `status = 'claimed'`, `claimed_at = now()`, `locked_by = :worker_id`. Однако в фазе 3 запросы `_MARK_DONE_SQL`, `_MARK_RETRY_SQL` и `_MARK_DEAD_SQL` обновляют строку по условию `WHERE id = :id AND status = 'claimed'` без проверки `AND locked_by = :worker_id`. Если обработка пачки в фазе 2 (например, затормозившее удаление в MinIO или отправка в Redis) занимает больше `claim_timeout`, второй relay перехватывает «зависшее» событие и ставит свой `locked_by`. После этого первый relay по завершении может перезаписать чужой `claimed` на `pending` (`_MARK_RETRY_SQL`) или `done` (`_MARK_DONE_SQL`). Кроме того, все процессы внутри одного контейнера имеют одинаковый `_worker_id()` (`hostname:pid`), а в async-процессе несколько корутин `drain_outbox_once` (вызов из HTTP `drain_outbox_best_effort` и фоновый `outbox_relay_loop`) используют один и тот же `_worker_id()`, поэтому токен захвата должен быть уникальным на каждый вызов/проход (UUID), а не `hostname:pid`.
- **Доказательство / Воспроизведение (PoC):**
  1. Relay A захватывает событие `id=42` в `worker_relay.py:L346`, `claimed_at = T0`.
  2. Пачка обрабатывается дольше `outbox_claim_timeout_seconds`; в момент `T0 + claim_timeout + 1s` Relay B (или параллельный `drain_outbox_best_effort`) снова захватывает `id=42` (`status='claimed'`).
  3. Relay A завершает фазу 2 с ошибкой таймаута и выполняет `_MARK_RETRY_SQL` (`WHERE id = 42 AND status = 'claimed'`), сбрасывая статус в `pending`, в то время как Relay B уже исполняет `id=42`.
- **Реальный риск:** Потеря блокировки владения, гонка статусов `claimed`/`pending`/`done` и лишнее дублирование задач в Celery.

### [CORE-205] [P2] Необработанный `json.JSONDecodeError` в ответах DeepSeek и ложный учёт `live_calls` при пустом стриме
- **Категория:** LLM-клиент / Обработка ошибок / Бюджет
- **Локация:** `backend/app/llm_client.py:L218-235, L317-335, L405-417, L496-508`
- **Суть бага:**
  1. В `deepseek_chat`, `deepseek_chat_sync` и `deepseek_vision_sync` вызов `response.json()` при HTTP 200 не обёрнут в `try/except (ValueError, json.JSONDecodeError)`. Если прокси/балансировщик/API вернёт HTTP 200 с HTML-заглушкой или обрезанным JSON, выбросится необработанный `json.JSONDecodeError` вместо `LLMUnavailable`, в результате `chat()`/`chat_sync()` не вызовут `_note_failure()` (circuit-breaker не сработает) и не вернут ожидаемый контракт ошибки `LLMUnavailable`.
  2. В `deepseek_chat_stream` (`L326-332`) вызов `_record_live_usage({"usage": usage_data or {}}, "text")` выполняется ДО проверки `if not emitted: raise LLMUnavailable(...)`. При пустом потоке без единого токена `live_calls` всё равно инкрементируется на 1; при сетевом обрыве посреди стрима (`emitted=True`) учёт токенов наоборот пропускается целиком.
- **Доказательство / Воспроизведение (PoC):**
  1. Upstream DeepSeek / WAF возвращает `200 OK` с телом `<html>502 Bad Gateway</html>`.
  2. `deepseek_chat()` на `L222` вызывает `response.json()` -> `JSONDecodeError` пробивает `except LLMUnavailable` в `chat()` (`L729`) и вызывает необработанный 500.
  3. В `deepseek_chat_stream()` upstream присылает `data: [DONE]` без delta content -> `L329` вызывает `_record_live_usage`, затем `L332` бросает `LLMUnavailable`.
- **Реальный риск:** Падение HTTP-ручек с 500 вместо graceful fallback/breaker и искажение счётчиков `live_calls`/`live_yuan`.

### [CORE-206] [P2] Отсутствует валидация типа JSON в `extract_metadata_from_text` и диапазона `course` в `extract_metadata_sync`
- **Категория:** LLM / Валидация выходных данных
- **Локация:** `backend/app/rag_prompts.py:L302-313, L354-367`
- **Суть бага:**
  1. В `extract_metadata_from_text` после `data = json.loads(clean_json)` не проверяется `isinstance(data, dict)`. Если LLM вернёт валидный JSON не-объект (например `[]`, `null`, `"..."`), функция вернёт его как `dict[str, Any]`, что приведёт к `AttributeError` при обращении к `.get(...)` у вызывающей стороны.
  2. В `extract_metadata_sync` строка `Курс: ...` парсится через `digits = "".join(filter(str.isdigit, v)); data["course"] = int(digits)` без ограничения диапазона (`1..6`). Ответ вида `Курс: 2024 год` или `Курс: 1-2` даст `course = 2024` или `12` (хотя в `worker_indexing_meta.py` используется `normalize_course`, сама функция `extract_metadata_sync` возвращает невалидное значение, нарушая контракт).
- **Доказательство / Воспроизведение (PoC):**
  1. `extract_metadata_from_text` получает от LLM ответ `"null"` или `"[]"` -> `json.loads` возвращает `None`/`[]`, функция возвращает `None`/`[]` вместо `{}`.
  2. `extract_metadata_sync` получает `"Курс: 1-2 (2025)"` -> `data["course"] == 122025`.
- **Реальный риск:** Неожиданное `AttributeError` у потребителей `extract_metadata_from_text` и некорректное значение `course` при прямом вызове `extract_metadata_sync`.

### [CORE-207] [P3] Дублирующее определение функции `chat_stream` в `llm_client.py`
- **Категория:** Качество кода / Дублирование
- **Локация:** `backend/app/llm_client.py:L744-789, L829-872`
- **Суть бага:** В модуле `backend/app/llm_client.py` функция `async def chat_stream(...)` определена дважды с практически идентичной реализацией (строки 744–789 и 829–872). Первое определение полностью затирается вторым при импорте модуля.
- **Доказательство / Воспроизведение (PoC):** Построчное чтение `backend/app/llm_client.py`: `async def chat_stream` на `L744` и повторно на `L829`.
- **Реальный риск:** Путаница при сопровождении и правках потокового клиента (правка первого определения не оказывает никакого эффекта).

### [CORE-208] [P3] Пул `http_clients.py` молча игнорирует параметры клиента при повторном запросе с тем же `name`
- **Категория:** HTTP-клиенты / Конфигурация пула
- **Локация:** `backend/app/http_clients.py:L40-72, L104-160`
- **Суть бага:** `get_async_http_client` и `get_sync_http_client` кэшируют экземпляры `httpx.AsyncClient`/`httpx.Client` только по ключу `(name, id(loop))` и `name` соответственно. Если два места кода вызывают `use_async_http_client` / `use_sync_http_client` с одинаковым `name`, но разными параметрами `follow_redirects`, `verify`, `trust_env`, `limits` или `setup`, второй вызов молча получает уже созданный клиент со старыми настройками.
- **Доказательство / Воспроизведение (PoC):**
  1. Первый вызов `get_async_http_client("ext", follow_redirects=False, verify=True)` кэширует клиент.
  2. Второй вызов `get_async_http_client("ext", follow_redirects=True, verify=False)` на строке `56` возвращает закэшированный клиент с `follow_redirects=False, verify=True`.
- **Реальный риск:** Непредсказуемое поведение HTTP-клиентов при разделении имени пула между разными вызовами с разными параметрами безопасности/редиректов.

### [CORE-209] [P3] Утечка `PoolManager` при сбое инициализации MinIO и остатки `preview/` в MinIO при частичной ошибке
- **Категория:** Ресурсы / MinIO / Утечки
- **Локация:** `backend/app/storage.py:L36-50`, `backend/app/worker_sanitization.py:L138-151`
- **Суть бага:**
  1. В `storage.client()` создаётся `http_pool = _build_http_pool()`, затем вызывается `instance.bucket_exists(...)`. Если MinIO недоступен в момент инициализации и `bucket_exists` выбрасывает исключение, `http_pool.clear()` не вызывается, и созданный `urllib3.PoolManager` утекает.
  2. В `_upload_clean_and_previews` при загрузке нескольких WebP-превью (`p1.webp`, `p2.webp`, ...) ошибка `storage.upload` на странице `idx > 1` ловится в `except Exception` и оставляет уже залитые `p1.webp` в MinIO (несмотря на то, что `preview_status` ставится в `'failed'`, а `uploaded_keys` дальше чистятся только при падении транзакции БД, но не при ошибке заливки превью).
- **Доказательство / Воспроизведение (PoC):**
  1. При недоступном MinIO повторные вызовы `storage.client()` каждый раз аллоцируют новый `urllib3.PoolManager` без `pool.clear()`.
  2. В `_upload_clean_and_previews` падает загрузка `p2.webp` -> `p1.webp` остаётся в бакете как orphan-объект.
- **Реальный риск:** Медленная утечка сокетов/пулов при сбое старта MinIO и накопление мусорных `p1.webp` в бакете при сбоях загрузки превью.

### [CORE-210] [P3] Нарушение контракта `.encode(list[str]).tolist()` в `_RemoteEmbedProxy`
- **Категория:** ML-клиент / Контракт совместимости
- **Локация:** `backend/app/ml_embed.py:L45-62`
- **Суть бага:** Локальный `SentenceTransformer.encode(texts)` возвращает `numpy.ndarray` как для строки, так и для списка строк (в обоих случаях поддерживается `.tolist()`). `_RemoteEmbedProxy.encode` при `isinstance(texts, str)` возвращает `_RemoteVector` (с `.tolist()`), а при `list[str]` возвращает обычный `list[_RemoteVector]`, у которого метода `.tolist()` нет.
- **Доказательство / Воспроизведение (PoC):** При `ML_SERVICE_URL != ""` вызов `get_embed_model().encode(["a", "b"]).tolist()` падает с `AttributeError: 'list' object has no attribute 'tolist'`, тогда как локальная модель работает штатно.
- **Реальный риск:** Скрытая несовместимость кода, использующего фасад `get_embed_model()`, при переключении между локальным режимом и `ml-service`.

### [CORE-211] [P1] `BackendHttpStorage` не отключает `trust_env=False`, направляя внутренние запросы FSM через внешний прокси
- **Категория:** Бот / FSM / Сеть и прокси
- **Локация:** `backend/app/bot_routers/storage.py:L62-112`
- **Суть бага:** Все прочие HTTP-клиенты бота к `backend` (`bot_core._api_call`, `common.api_call`, `ugc_upload._ugc_call`, `bot.wait_for_backend_ready`) явно передают `trust_env=False`, чтобы `ALL_PROXY` / `HTTP_PROXY` / `HTTPS_PROXY` (используемые для Telegram) не применялись к внутреннему хосту `backend:8000`. Однако в `bot_state_get`, `bot_state_put` и `bot_state_delete` вызовы `use_async_http_client("bot_state", ...)` оставлены с дефолтным `trust_env=True`.
- **Доказательство / Воспроизведение (PoC):**
  1. При заданном `HTTP_PROXY`/`HTTPS_PROXY`/`ALL_PROXY` в окружении контейнера `bot` `httpx.AsyncClient` в `bot_state_get`/`bot_state_put` (`storage.py:L63, L84, L101`) пытается проксировать `http://backend:8000/internal/bot/state/...` через внешний прокси.
  2. Запрос завершается ошибкой прокси, перехватывается `except Exception` и тихо откатывается в `_LOCAL_FALLBACK`.
- **Реальный риск:** Полная деградация персистентности FSM-состояний, дайджестов discovery, курсоров просмотренных жалоб и cooldown алертов при использовании системного прокси в контейнере бота.

### [CORE-212] [P2] Неограниченный рост словаря `_LOCAL_FALLBACK` в RAM процесса бота
- **Категория:** Бот / Память / Утечка состояния
- **Локация:** `backend/app/bot_routers/storage.py:L32, L42-55, L74-75, L83`
- **Суть бага:** Словарь `_LOCAL_FALLBACK: dict[str, tuple[float, Any]]` не имеет ни ограничения максимального размера, ни фоновой/пакетной очистки истёкших записей. Причём запись в `_LOCAL_FALLBACK` происходит не только при сбое backend, но и при **каждом** успешном `bot_state_get` (`L74`: `_fallback_put(key, val, _DEFAULT_FSM_TTL)`) и `bot_state_put` (`L83`). Устаревшая запись удаляется только при повторном запросе ровно того же ключа.
- **Доказательство / Воспроизведение (PoC):**
  1. Пользователи бота запускают FSM-диалоги (`fsm:{bot_id}:{chat_id}:{user_id}:data` и `:state`), каждый `get_data`/`get_state` вызывает `bot_state_get` -> `_fallback_put` (`L74`).
  2. Когда пользователь не возвращается к диалогу, запись с `expires_at = now + 86400` остаётся в `_LOCAL_FALLBACK` навсегда, так как к этому `user_id` больше никто не обращается.
- **Реальный риск:** Постепенное бесконтрольное накопление FSM-объектов в памяти долгоживущего контейнера `bot` (лимит `384m` RAM).

### [CORE-213] [P2] `split_html_safe` разрывает HTML-теги (`<pre>`, `<code>`, `<b>`), а продолжение ответа ИИ отправляется без plain-text fallback
- **Категория:** Бот / Форматирование / Потеря данных
- **Локация:** `backend/app/bot_routers/common.py:L215-237`, `backend/app/bot_routers/ai_search.py:L97-109`
- **Суть бага:** `split_html_safe` при разбивке длинного HTML-текста на части ≤ 3600 символов следит только за неразрывностью HTML-сущностей `&...;`, но не отслеживает открытые теги (`<pre>`, `<code>`, `<b>`) и не закрывает/открывает их на границе чанков. При этом в `ai_search._deliver_answer` 2-й и последующие чанки отправляются напрямую через `await placeholder.answer(chunk, parse_mode="HTML")` (`L101-106`), а при `TelegramBadRequest` ошибка просто логируется и цикл прерывается (`return`).
- **Доказательство / Воспроизведение (PoC):**
  1. Ответ ИИ содержит длинный блок кода/математики ```` ```...``` ```` или `**...**`, пересекающий границу 3600 символов.
  2. `md_to_tg_html` превращает его в `<pre>...(4000 симв.)...</pre>`.
  3. `split_html_safe` отрезает первые ~3600 символов (незакрытый `<pre>`), а во 2-м чанке остаётся висящий `</pre>`.
  4. `_edit_placeholder` для 1-го чанка откатывается на plain text через `c.send_html`, но 2-й чанк в `ai_search.py:L101` падает с `TelegramBadRequest: can't parse entities` и отбрасывается.
- **Реальный риск:** Молчаливая потеря второй половины длинных ответов ИИ в Telegram-боте.

### [CORE-214] [P2] `fsm_cancel` оставляет данные в FSM (`set_state(None)` вместо `clear()`) и отвечает в ЛС вместо текущего чата
- **Категория:** Бот / FSM / Навигация
- **Локация:** `backend/app/bot_routers/menu_and_filters.py:L205-225`
- **Суть бага:**
  1. В отличие от `cmd_cancel` и `menu_callback`, обработчик `fsm_cancel` вызывает `await state.set_state(None)` вместо `await state.clear()`, сохраняя в FSM `ai_teacher_id`, `fr_thread`, `fr_title`, `tr_inst`, `mod_item_id`, `lb_q` и прочие временные поля.
  2. Финальное сообщение отправляется через `bot.send_message(callback.from_user.id, ...)` вместо `callback.message.chat.id`. Если кнопка отмены нажата в групповом чате или пользователь не открывал диалог в ЛС, вызов падает с `TelegramForbiddenError`.
- **Доказательство / Воспроизведение (PoC):**
  1. Открыть в карточке преподавателя «🤖 Спросить по преподавателю» (`ai:t:5` записывает `ai_teacher_id=5` в FSM), затем нажать «❌ Отмена» (`fsm_cancel`).
  2. `ai_teacher_id=5` остаётся в FSM `data`.
  3. Нажатие «❌ Отмена» в группе пользователем, не писавшим боту в ЛС, вызывает необработанное `TelegramForbiddenError` на `L223`.
- **Реальный риск:** Утечка старого контекста FSM между разными сценариями и падение обработчика отмены в групповых чатах.

### [CORE-215] [P3] Двойное HTML-экранирование без `parse_mode="HTML"` в ответе о жалобе
- **Категория:** Бот / UI / Форматирование
- **Локация:** `backend/app/bot_routers/library.py:L651-653`
- **Суть бага:** `submit_material_report` вызывает `await message.answer(f"🚩 {c.esc(note)}")` без передачи `parse_mode="HTML"`.
- **Доказательство / Воспроизведение (PoC):** При наличии в `result["message"]` кавычек, `&` или `<>` пользователь получает в чате буквальные HTML-сущности `&quot;`, `&#x27;`, `&lt;`.
- **Реальный риск:** Искажение текста подтверждения жалобы для пользователя.

### [CORE-216] [P3] Неизвестные команды игнорируются ботом внутри любого активного FSM-состояния
- **Категория:** Бот / UX / Роутинг
- **Локация:** `backend/app/bot_routers/menu_and_filters.py:L433-444`
- **Суть бага:** Хендлер `unknown_command` зарегистрирован без `StateFilter("*")` (в aiogram 3 по умолчанию действует `StateFilter(None)`). Одновременно все текстовые FSM-хендлеры (`FilterStates`, `AiStates`, `ForumStates`, `TeacherStates`, `CabinetStates`, `LibraryStates`, `TreeStates`, `ModerationStates`, `UploadStates`) имеют фильтр `~F.text.startswith("/")`. При вводе неизвестной команды `/foo` внутри любого диалога апдейт не попадает ни в один хендлер.
- **Доказательство / Воспроизведение (PoC):** Перейти в `/ai` (`AiStates.waiting_question`), отправить `/unknown` -> бот никак не реагирует.
- **Реальный риск:** Пользователь не получает подсказку о доступных командах и способе выхода `/cancel`.

### [CORE-217] [P3] Жёсткое ограничение `limit=300` при получении списка групп института без пагинации
- **Категория:** Бот / Целостность данных
- **Локация:** `backend/app/bot_routers/tree.py:L49`, `backend/app/bot_routers/cabinet.py:L74`
- **Суть бага:** Функции `_groups` и `_institute_groups` запрашивают `/structure/groups` с фиксированным `limit=300` и не проверяют `total` или наличие следующих страниц.
- **Доказательство / Воспроизведение (PoC):** Если в институте более 300 активных учебных групп, группы после 300-й никогда не отображаются в списке выбора в `/tree` и `/cabinet`.
- **Реальный риск:** Часть студентов не сможет выбрать свою группу через список института (останется только поиск по шифру).

### [CORE-218] [P2] `_normalize_group_code` заменяет все нули `0` на букву `О` по всему шифру группы
- **Категория:** Seeds / Целостность данных
- **Локация:** `backend/app/seeds/backfill_w2_05_applicability.py:L101-104`
- **Суть бага:** Функция `_normalize_group_code` выполняет `s.replace("0", "О")` глобально по всей строке шифра группы, а не только в префиксе (`М80-` → `М8О-`). В результате все нули внутри номера группы и года заменяются на кириллическую букву `О`.
- **Доказательство / Воспроизведение (PoC):** `_normalize_group_code("М8О-307Б-23")` возвращает `"М8О-3ОО7Б-23"` вместо `"М8О-307Б-23"`, а `"М3О-101Б-24"` превращается в `"М3О-1О1Б-24"`.
- **Реальный риск:** Искажение `materials.origin_group_code` практически у всех групп с цифрой `0` в номере (101, 205, 307, 408 и т.п.).

### [CORE-219] [P2] `run_text_dupes_stage` оставляет orphan-объекты в MinIO (`legacy`/`raw`/`preview`) и записи в `material_phashes`
- **Категория:** Seeds / MinIO / Целостность данных
- **Локация:** `backend/app/seeds/dedup_w2_04_subjects_and_media.py:L908, L1035-1068`
- **Суть бага:** При отклонении текстовых дублей `run_text_dupes_stage` собирает только `mf.storage_key` (`array_agg(mf.storage_key)`), не собирая `raw_storage_key`, `legacy_storage_key` и превью `preview/{fid}/p*.webp` (`collect_file_minio_keys`). Кроме того, не удаляются записи `material_phashes` для отклонённого `loser_id` и не сбрасываются `centroid_embedding` / `material_applicability`.
- **Доказательство / Воспроизведение (PoC):** Если у дубля-материала есть `legacy_storage_key` (после B.1/W2-02b) или WebP-превью, при `--apply --stage text-dupes` строка `material_files` удаляется, а соответствующие объекты в MinIO никогда не ставятся в `outbox_events` и остаются в бакете навсегда.
- **Реальный риск:** Накопление осиротевших объектов в MinIO и висячих dHash/applicability-ссылок на отклонённый дубль.

### [CORE-220] [P2] `mask_chunks` в `sanitize_anonymous_materials.py` падает на `UniqueViolation` при совпадении чанков после маскирования ПДн
- **Категория:** Seeds / БД / Обработка ошибок
- **Локация:** `backend/app/seeds/sanitize_anonymous_materials.py:L330-355`
- **Суть бага:** Функция `mask_chunks` выполняет прямой `UPDATE document_chunks SET content = :content ... WHERE id = :id` без предварительной проверки md5-коллизий и без savepoint (`begin_nested()`). Если у одного материала два разных чанка отличались только фамилией студента (которая заменяется на `[скрыто]`), после санитизации их содержимое становится идентичным, и срабатывает уникальный индекс `uq_document_chunks_material_content_md5`.
- **Доказательство / Воспроизведение (PoC):** Материал имеет два похожих колонтитула/заголовка чанка («Выполнил: Иванов…» и «Выполнил: Петров…»). После `sanitize_text` оба дают одинаковый текст -> `L340` выбрасывает `IntegrityError (UniqueViolation)`, откатывая всю транзакцию.
- **Реальный риск:** Сбой `--mask-chunks` и невозможность замаскировать остаточные ПДн в чанках материала.

### [CORE-221] [P2] `_invalidate_ai_cache` в `quarantine_w0_01_pii.py` очищает основной `redis` вместо `redis-cache`
- **Категория:** Seeds / Redis / Кэш ИИ
- **Локация:** `backend/app/seeds/quarantine_w0_01_pii.py:L62-73, L417`
- **Суть бага:** После разделения Redis на `redis` (state/broker) и `redis-cache` (`ai_answer:v6:*`) функция `_invalidate_ai_cache()` продолжает обращаться к `get_sync_redis()` (основной `REDIS_URL`) вместо `get_sync_cache_redis()` или `bump_ai_cache_epoch_sync()`.
- **Доказательство / Воспроизведение (PoC):** При запуске `quarantine_w0_01_pii.py --apply` в окружении с раздельным `REDIS_CACHE_URL` `client.scan(match="ai_answer:*")` сканирует пустой для кэша брокерский Redis и возвращает `0`, оставляя старые закэшированные ответы ИИ с ПДн в `redis-cache`.
- **Реальный риск:** Утечка устаревших ответов ИИ из `redis-cache` после карантина/очистки ПДн скриптом.

### [CORE-222] [P3] `INSTITUTE_BY_NUMBER_SQL` извлекает первые 2 цифры трёхзначного номера кафедры
- **Категория:** Seeds / SQL / Точность сопоставления
- **Локация:** `backend/app/seeds/backfill_material_links.py:L23-33`
- **Суть бага:** Регулярное выражение `substring(m.institute from '(\d{1,2})')` без границ слова захватывает первые две цифры из трёхзначных чисел (например, номера кафедры `105` -> `10`, `112` -> `11`, `121` -> `12`), ложно сопоставляя их с институтами №10, №11 или №12.
- **Доказательство / Воспроизведение (PoC):** Строка `m.institute = "Кафедра 105"` матчится на `substring('Кафедра 105' from '(\d{1,2})')::int = 10` -> материал привязывается к институту №10 вместо института №1.
- **Реальный риск:** Ошибочная привязка `materials.institute_id` при наличии номера кафедры в поле `institute`.

### [CORE-223] [P3] Неполная зачистка объектов/счётчиков в `fix_library_quality.py` и некорректное имя для ПИШ №14
- **Категория:** Seeds / MinIO / Консистентность
- **Локация:** `backend/app/seeds/fix_library_quality.py:L129-145, L234, L273-290`
- **Суть бага:**
  1. `_delete_material_files` удаляет только `storage_key`, игнорируя `raw_storage_key`, `legacy_storage_key` и `preview/{fid}/p*.webp`, а при отклонении мусора (`rejected`) скрипт не обнуляет `chunk_count = 0` и `centroid_embedding = NULL`.
  2. На `L234` название института формируется как `f"Институт №{institute_number}"`, что для `institute_number == 14` (ПИШ) даёт устаревшее `"Институт №14"`.
- **Доказательство / Воспроизведение (PoC):** При отклонении материала с превью или обновлении предмета кафедры ПИШ в `fix_library_quality.py --apply` остаются превью в MinIO, `chunk_count > 0` при 0 чанках и строка `"Институт №14"`.
- **Реальный риск:** Несогласованность `chunk_count` и осиротевшие объекты превью/бэкапов в MinIO.

### [CORE-224] [P3] В `backfill_w2_02b_originals.py` `--limit` не ограничивает зачистку заголовков, а `TITLES_BACKUP_PATH` не поддерживается в `--rollback`
- **Категория:** Seeds / CLI-поведение
- **Локация:** `backend/app/seeds/backfill_w2_02b_originals.py:L766-769, L796-818`
- **Суть бага:** При запуске `--apply --stage false-pdf --limit N` параметр `limit` применяется только к `_process_github_batch`, но следующий цикл `for it in false_items:` перезаписывает заголовки всех `false_items` без ограничения `limit`. При этом создаётся файл бэкапа `TITLES_BACKUP_PATH`, который никак не читается и не восстанавливается флагом `--rollback` (принимающим только `int file_id`).
- **Доказательство / Воспроизведение (PoC):** Запуск `--apply --stage false-pdf --limit 5` обновит заголовки у всех материалов с ложным суффиксом формата, а откатить эти заголовки через `--rollback` невозможно.
- **Реальный риск:** Неожиданно широкий объём изменений заголовков при тестовом прогоне с `--limit`.

### [CORE-225] [P3] `run_phashes_stage` вычитывает файлы целиком в RAM без проверки `size`
- **Категория:** Seeds / Память
- **Локация:** `backend/app/seeds/dedup_w2_04_subjects_and_media.py:L786-795`
- **Суть бага:** При расчёте dHash в `run_phashes_stage` объект из MinIO целиком считывается в память (`raw_bytes = resp.read()`) без проверки `mf.size` и без потоковой выгрузки во временный файл.
- **Доказательство / Воспроизведение (PoC):** Крупный сканированный PDF (до 100 МБ) загружается целиком в `bytes` в процессе CLI, что в контейнере `backend` (`512m` RAM) или `worker-bulk` (`1024m`) создаёт риск OOM.
- **Реальный риск:** Аварийное завершение процесса бэкфилла по OOM на крупных PDF.
