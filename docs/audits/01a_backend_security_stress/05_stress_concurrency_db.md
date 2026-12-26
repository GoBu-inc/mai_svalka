# Аудит 1A — Поток 5: Стресс-тест, гонки и EXPLAIN ANALYZE БД (STR-*)

Дата проведения: **2026-12-26** · Стенд: локальный Docker Compose (`12/12` сервисов `Up`, `Alembic head a6b7c8d9e011`).
Инвариант расхода LLM: `llm_budget:2026-12-26:yuan` **до = `0.0154846`**, **после = `0.0154846`**, **дельта = `0.0000000¥`** (0 обращений к DeepSeek).

---

## 1. Сводка замеров по всем 4 испытаниям

### 1.1. Испытание 1 — Read Spike (`10 → 40 → 80` параллельных клиентов, по 30 сек на ступень)

Микс из 12 публичных эндпоинтов: `GET /materials` (`created_at`, `institute_id`, `q=...&sort=relevance`), `GET /materials/{id}`, `GET /tree/institutes`, `GET /tree/institutes/{id}/subjects`, `GET /structure/institutes`, `GET /structure/groups`, `GET /teachers`, `GET /teachers/{id}`, `GET /materials/{mid}/files/{fid}/preview/1` (WebP), `GET /materials/files/{fid}/download?preview=true`.

| Ступень (concurrency) | Длит., с | Запросов | RPS | p50, мс | p95, мс | p99, мс | Max, мс | Статусы (`200`/`429`/`5xx`) | Ошибки, % | `backend` CPU% / RAM | `db` CPU% / RAM | `minio` RAM | `db` `idle in tx` |
|---:|---:|---:|---:|---:|---:|---:|---:|---|---:|---|---|---|---:|
| **10** | 30.23 | 1 199 | 39.66 | 174.64 | 650.74 | 1 131.42 | 1 358.65 | `1199 / 0 / 0` | 0.00% | `101.53%` / `196.4 MiB` (`38.4%`) | `63.31%` / `572.7 MiB` (`74.6%`) | `329.0 MiB` (`85.7%`) | 6 |
| **40** | 30.72 | 1 363 | 44.37 | 749.10 | 2 115.99 | 2 966.01 | 4 867.22 | `1363 / 0 / 0` | 0.00% | `98.96%` / `209.4 MiB` (`40.9%`) | `24.07%` / `610.6 MiB` (`79.5%`) | `325.0 MiB` (`84.6%`) | 12 |
| **80** | 31.14 | 1 376 | 44.19 | 1 449.85 | 4 729.79 | 6 834.78 | 9 699.09 | `1376 / 0 / 0` | 0.00% | `99.01%` / `209.6 MiB` (`40.9%`) | `43.17%` / `633.5 MiB` (`82.5%`) | `325.2 MiB` (`84.7%`) | 14 |

**Детализация по эндпоинтам (`p50 / p95`, мс):**

| Эндпоинт | `c=10` (`p50 / p95`) | `c=40` (`p50 / p95`) | `c=80` (`p50 / p95`) |
|---|---|---|---|
| `GET /materials` (`created_at`) | 105.82 / 567.28 | 765.32 / 2 006.26 | 1 488.36 / 5 303.82 |
| `GET /materials?institute_id=...` | 210.13 / 634.62 | 780.23 / 1 801.96 | 1 507.85 / 4 606.38 |
| `GET /materials?q=...&sort=relevance` | 174.64 / 743.14 | 784.17 / 1 764.84 | 1 386.71 / 4 199.44 |
| `GET /materials/{id}` | 118.43 / 633.03 | 765.47 / 2 412.75 | 1 448.60 / 5 455.07 |
| `GET /tree/institutes` | 96.85 / 526.48 | 645.34 / 2 107.80 | 1 239.04 / 4 417.77 |
| `GET /tree/institutes/{id}/subjects` | 124.59 / 607.50 | 762.85 / 1 971.73 | 1 639.91 / 4 466.57 |
| `GET /structure/institutes` | 186.53 / 808.11 | 577.28 / 2 214.16 | 1 232.90 / 3 912.82 |
| `GET /structure/groups` | 85.86 / 490.76 | 673.60 / 1 955.88 | 1 493.96 / 4 436.18 |
| `GET /teachers` | 94.34 / 548.20 | 493.41 / 1 960.07 | 1 104.06 / 3 718.85 |
| `GET /teachers/{id}` | **461.45 / 1 148.62** | **996.86 / 2 188.28** | 1 284.56 / 4 836.30 |
| `GET /materials/{mid}/files/{fid}/preview/1` | 210.25 / 581.44 | 712.86 / 1 940.18 | 1 346.81 / 6 587.21 |
| `GET /materials/files/{fid}/download?preview=true` | 226.84 / 726.66 | 943.17 / 2 588.17 | 1 876.81 / 5 820.36 |

*Примечание по PgBouncer:* `SHOW POOLS` / `SHOW STATS` не удалось снять штатно (`FATAL: not allowed` даже через unix-сокет `/tmp/pgbouncer` под пользователем `forum` — см. `[STR-008]`).

---

### 1.2. Испытание 2 — 25 параллельных streaming-скачиваний крупного PDF (`46.73 MiB`) с обрывом 13 на 64 КБ

Объект: `material_id=1078`, `file_id=1058`, размер `48 999 367` байт (`46.73 MiB`), `sanitization_status='skipped_official'`.

| Метрика | Значение |
|---|---|
| Общее время выполнения 25 потоков | `3.78 с` |
| Статус-коды (`200` / ошибки) | `25 × 200` / `0` ошибок |
| Группа A (13 обрывов на 64 КБ) | `13/13 OK`, прочитано ровно `65 536` байт, время `210.89–291.72 мс` |
| Группа B (12 полных скачиваний) | `12/12 OK`, прочитано `48 999 367` байт, время `3 623.46–3 740.20 мс` |
| `backend` RSS: до / после / через 15 с | `214.4 MiB` / `218.3 MiB` / `218.0 MiB` (утечки памяти нет) |
| `minio` RSS: до / после / через 15 с | `316.6 MiB` / `278.5 MiB` / `279.5 MiB` |
| Сокеты `backend → minio:9000` (до / после) | `0` / `0` (утечек сокетов нет, ошибок `BrokenPipe`/`Traceback` в логах `backend` нет) |
| Инкремент `materials.downloads` (`id=1078`) | **`0 → 25` (ожидалось `12`, см. `[STR-002]`)** |

---

### 1.3. Испытание 3 — Гонки (Concurrency Races, 0¥ DeepSeek)

| Под-тест | Сценарий | Статус-коды | Результат инварианта / состояние БД & MinIO |
|---|---|---|---|
| **3a (Раунд 1)** | 20 одновременных `POST /materials/812/vote` от **1** пользователя (`10×+1`, `10×-1`) | `20 × 200` | `votes` строк = `1`, `SUM(value) = -1`, `materials.score = -1` (строго сходится) |
| **3a (Раунд 2)** | 20 одновременных `POST /materials/812/vote` от **20** разных пользователей (`15×+1`, `5×-1`) | `20 × 200` | `votes` строк = `20`, `SUM(value) = 10`, `materials.score = 10` (строго сходится) |
| **3b** | 15 одновременных `POST /internal/ingest/material` с идентичным `.doc` (`8 200 B`, `sha256=64e73cb...`) | `15 × 200` | `1` победитель (`files_saved=1`), `14` проигравших (`files_saved=0`, но `duplicate=false` — см. `[STR-008]`). В БД ровно `1` `materials` и `1` `material_files`; `14` событий `duplicate_race_orphan` в `outbox_events` (`status=done`); в MinIO ровно `1` объект (`0` сирот) |
| **3c-1** | 15 параллельных `GET /search?q=...` (разные семантические запросы + разные XFF) | `15 × 200` | `elapsed = 0.245 s`, `p50 = 164.15 мс`, `p95 = 188.33 мс`, `p99 = 192.85 мс` *(FTS+trigram без `ml-service`)* |
| **3c-2** | 15 параллельных `POST http://ml-service:8090/embed` (`onnx_int8`, `ML_MAX_CONCURRENT=2`) | `15 × 200` | `elapsed = 0.630 s`, `p50 = 422.66 мс`, `p95 = 580.55 мс`, `p99 = 613.76 мс`, `dim = 1024`; `ml-service` RAM `1.415 GiB / 2.5 GiB` (`56.6%`), `0` ошибок `503` |

---

### 1.4. Испытание 4 — `EXPLAIN (ANALYZE, BUFFERS)` на живой БД (`db:5432`)

| Запрос (репозиторий) | Время, мс | Buffers (`hit` / `read`) | Ключевой план / узкое место |
|---|---:|---:|---|
| **1a.** Каталог default (`created_at DESC, LIMIT 20`) | 0.155 | `33 / 0` | `Index Scan` по `ix_materials_approved_created` |
| **1a-cnt.** Каталог default `COUNT(*)` | 0.902 | `473 / 0` | `Index Only Scan` (`Heap Fetches: 563`) |
| **1b.** Каталог `sort=score` (`LIMIT 20`) | 4.892 | `1 112 / 0` | **`Seq Scan on materials`** (`Rows Removed: 612`) + `top-N heapsort` (`[STR-004]`) |
| **1c.** Каталог `institute_id=8` (`applicable`) `LIMIT 20` | 6.052 | `7 070 / 0` | `Append` + `Nested Loop` `1025 × materials_pkey` + `1002 × materials_pkey` (`[STR-004]`) |
| **1c-cnt.** Каталог `institute_id=8` `COUNT(*)` | 3.479 | `4 492 / 0` | Повторное построение всего `_ms` CTE с нуля (`[STR-004]`) |
| **1d.** Каталог `inst=8 + subj=7 + lecture + q='физика'` | 5.426 | `4 472 / 2` | `Nested Loop` с `Join Filter` отбрасывает `5 244` строк (`159 × 33`) |
| **2a.** Гибридный поиск `NO_SCOPE` (`fts_q='физика'`) | **395.592** | `5 980 / 1 455` | `Bitmap Heap Scan` (`7 220` строк) + `Sort` `418 kB` (`225 мс`) + HNSW `150 мс` (`[STR-003]`) |
| **2b.** Гибридный поиск `WITH_SCOPE` (`inst=8,subj=7,lecture`) | **170.265** | `4 903 / 760` | **Brute-force `Sort` по `halfvec(1024)` без HNSW** (`1 011` чанков, `151 мс`) (`[STR-003]`) |
| **3a.** `tree_repo._institutes_sql()` | 12.567 | `3 022 / 0` | `Seq Scan on materials` (`1 106` буф.) + скан `15 357` строк `material_applicability` (`[STR-005]`) |
| **3b.** `tree_repo._institute_subjects_sql(inst=8)` | 20.502 | `4 502 / 0` | CTE `scoped_materials` по всем 13 инст. (`4 531` строк) + `Seq Scan on materials/subjects` (`[STR-005]`) |
| **4a.** `moderation_repo.list_queue(pending, 50)` | 0.105 | `33 / 0` | `Index Scan` по `ix_materials_moderation` + `Incremental Sort` |
| **4b.** `moderation_repo.count_by_status()` | 0.837 | `645 / 0` | `Index Only Scan` по `ix_materials_moderation` (`Heap Fetches: 778`) |
| **5.** `reports_repo.list_reports(open, 50)` | 0.020 | `1 / 0` | `Seq Scan on user_reports` (5 строк в таблице) |
| **6a/6b.** `maintenance_repo.storage_keys()` | 0.634 / 0.041 | `201 / 0` / `1 / 0` | Полный `Seq Scan on material_files` (2 216 строк) — ожидаемо по семантике GC |

---

## 2. Подтверждённые находки (`STR-*`)

### [STR-001] [P1] Однопоточный `uvicorn` упирается в 100% CPU (~44 RPS) и удерживает транзакции БД в `idle in transaction`
- **Категория:** Performance / Concurrency / Connection Pooling
- **Локация:** `docker-compose.yml` (`backend` command), `docker-compose.prod.yml:274` (`BACKEND_WORKERS:-1`), `backend/app/db.py`, `backend/app/routers/teachers.py:135-145`
- **Суть бага:**
  1. Контейнер `backend` запускается в 1 воркер (`uvicorn app.main:app`, в `docker-compose.prod.yml` дефолт `BACKEND_WORKERS=1`). Уже при 10 параллельных клиентах CPU `backend` достигает `101.53%`, пропускная способность выходит на жёсткое плато `~44 RPS`, а при 80 клиентах `p95` вырастает в `7.3×` (`650.74 ms → 4729.79 ms`, `p99 = 6834.78 ms`).
  2. На `GET /teachers/{id}` при практически мгновенном SQL (запрос материалов `0.18 ms`) `p50` составляет `461.45 ms` даже при `c=10` из-за синхронного прогона regex-цепочек `censor_mask(mask_contacts(...))` + `sanitize_review_text` в event loop для каждого из 20 отзывов.
  3. За время ожидания перегруженного event loop и сериализации ответа `AsyncSession` (SQLAlchemy autobegin) удерживает открытую транзакцию в PgBouncer (`transaction` pool mode): в `pg_stat_activity` зафиксировано до **14** серверных соединений в состоянии `idle in transaction` (`age_s = 0.11–0.23 s`) при `default_pool_size=25`.
- **Доказательство / Воспроизведение (PoC):**
  - Замеры Испытания 1: `c=10 → 39.66 RPS (p50=174.64 ms, p95=650.74 ms, CPU=101.53%, idle_in_tx=6)`; `c=40 → 44.37 RPS (p50=749.10 ms, p95=2115.99 ms, CPU=98.96%, idle_in_tx=12)`; `c=80 → 44.19 RPS (p50=1449.85 ms, p95=4729.79 ms, p99=6834.78 ms, CPU=99.01%, idle_in_tx=14)`.
  - Снимок `pg_stat_activity` при `c=80` показал `14` соединений `idle in transaction` с запросами `WITH scoped_materials AS ...` и `SELECT count(*) ...` возрастом до `0.233 s`.
- **Реальный риск:** Любой всплеск трафика или DoS на `GET /teachers/{id}` полностью блокирует event loop единственного воркера (включая раздачу лёгких WebP-превью: `p95` вырос до `6.59 s`) и исчерпывает пул серверных соединений PgBouncer.

---

### [STR-002] [P2] Инкремент `materials.downloads` срабатывает при обрыве скачивания клиентом на первых 64 КБ
- **Категория:** Business Logic / Streaming Lifecycle
- **Локация:** `backend/app/routers/materials.py:488-493`, `backend/app/services/material_delivery.py:84-96`
- **Суть бага:** Комментарий `M-8` в `material_delivery.py` утверждает: `«+1 к downloads ПОСЛЕ полной отдачи файла клиенту»`. Однако используется `StreamingResponse(..., background=make_downloads_background_task(material_id))`. В Starlette `BackgroundTask` запускается после выхода из ASGI-цикла отправки ответа **даже при досрочном разрыве соединения клиентом** (`ClientDisconnect`). В результате клиент, скачавший только первые `64 КБ` (или браузерный менеджер загрузок / range-запрос / обрыв сети), накручивает `downloads`.
- **Доказательство / Воспроизведение (PoC):**
  - В Испытании 2 запущено 25 одновременных streaming-запросов `GET /materials/files/1058/download` (`material_id=1078`, `46.73 MiB`, начальный `downloads=0`): 13 клиентов прочитали ровно `65 536` байт и закрыли соединение (`resp.aclose()`), 12 клиентов скачали все `48 999 367` байт.
  - После теста `SELECT downloads FROM materials WHERE id = 1078` вернул **`25`** вместо ожидаемых `12` (накрутка `+13` от оборванных соединений).
- **Реальный риск:** Недостоверная статистика скачиваний (влияет на `GET /materials?sort=downloads`), лёгкая накрутка популярности материалов простыми обрывными GET-запросами без скачивания тела файла.

---

### [STR-003] [P1] Медленные планы гибридного поиска `document_chunks`: 395 мс на глобальный FTS+HNSW (`7 435` буферов) и отключение HNSW-индекса при наличии скоупа
- **Категория:** Database / Query Plan (`EXPLAIN ANALYZE`)
- **Локация:** `backend/app/services/chunk_filters.py:165-248` (`_CHUNK_SQL_WITH_SCOPE_BODY_TPL`, `_CHUNK_SQL_NO_SCOPE_TPL`)
- **Суть бага:**
  1. **Без фильтров (`NO_SCOPE`, `395.59 ms`, `shared hit=5980 read=1455`):** ветка `text_matches` при частотном термине (`'физика'`) извлекает через `Bitmap Heap Scan` все **`7 220`** чанков (`2 251` heap-блоков), джойнит с `materials` и сортирует все `7 220` строк (`418 kB`) по `ts_rank(...) DESC` ради `LIMIT 40`, тратя **`225.0 ms` (`57%` запроса)**. При этом `vector_matches` читает `539` блоков HNSW с диска (`149.9 ms`).
  2. **С фильтрами (`WITH_SCOPE`, `170.27 ms`, `shared hit=4903 read=760`):** условие `WHERE c.embedding IS NOT NULL AND c.material_id IN (SELECT id FROM scope)` в сочетании с `ORDER BY (c.embedding::halfvec(1024)) <=> :vec` заставляет планировщик полностью отказаться от HNSW-индекса `ix_chunks_embedding_hv`: выполняется `Index Scan` по `ix_chunks_material_with_embed` + полный brute-force `Sort` всех векторов скоупа (`150.96 ms`).
- **Доказательство / Воспроизведение (PoC):**
  - `EXPLAIN (ANALYZE, BUFFERS)` на `2a` (`fts_q='физика'`): `Execution Time: 395.592 ms`, `Sort Method: quicksort Memory: 418kB` на `7220` строках в `text_matches` (`225.052 ms`), `Index Scan using ix_chunks_embedding_hv` (`149.890 ms`, `read=539`).
  - `EXPLAIN (ANALYZE, BUFFERS)` на `2b` (`institute_id=8, subject_id=7, type='lecture'`): в `vector_matches` вместо `ix_chunks_embedding_hv` используется `Nested Loop -> ix_chunks_material_with_embed` (`1011` строк) -> `Sort` (`150.959 ms`, `Buffers: shared hit=4084 read=680`).
- **Реальный риск:** При широком скоупе (например, только `institute_id=8` — ~30 000+ чанков) brute-force `Sort` 1024-мерных векторов и чтение их с диска может превысить `statement_timeout` / резко нагрузить I/O и CPU `db`. На глобальных запросах с частыми словами один RAG-поиск требует ~58 MiB чтения страниц БД.

---

### [STR-004] [P2] Каталог `GET /materials`: `Seq Scan` при `sort=score`/`downloads` и двойной пересчёт `material_applicability` (`11 562` буферов)
- **Категория:** Database / Query Plan (`EXPLAIN ANALYZE`)
- **Локация:** `backend/app/repositories/materials_repo.py:130-310`, `backend/app/services/material_scope.py:124-184`
- **Суть бага:**
  1. `materials_repo.list_materials` имеет частичный индекс `ix_materials_approved_created` только для `sort=created_at`. При `sort=score` (и `sort=downloads`) планировщик выполняет полный **`Seq Scan on materials`** (`Rows Removed by Filter: 612`) + `top-N heapsort` (`4.892 ms`, `1 112` буферов).
  2. `list_materials` выполняет два отдельных SQL-запроса (`SELECT COUNT(*)` и `SELECT m.* ... LIMIT 20`), и при `institute_id` **дважды** с нуля строит подзапрос `_ms` (`build_institute_material_ids_sql`), который делает `Nested Loop` `material_applicability × materials_pkey` (`1 025` lookup'ов) для отсева `origin_institute_id <> ma.institute_id`, а индекс `ix_mat_app_inst_score` не покрывает `match_kind` (из-за чего отфильтровываются `344` строки на куче).
  3. При комбинированном запросе с `q=...` + фильтрами (`1d`) планировщик занижает оценку (`rows=4`) и выбирает `Nested Loop` с `Join Filter: (m.id = materials.id)`, перебирая `159 × 33 = 5 244` отброшенных пар.
- **Доказательство / Воспроизведение (PoC):**
  - `1b` (`sort=score`): `Seq Scan on materials Filter: (moderation_status = 'approved')`, `Execution Time: 4.892 ms`, `Buffers: shared hit=1112`.
  - `1c` + `1c-cnt` (`institute_id=8`): `6.052 ms (7 070 buffers)` + `3.479 ms (4 492 buffers)` = `9.531 ms` и **`11 562` shared buffers** на 1 запрос страницы каталога.
  - `1d`: `Nested Loop ... Rows Removed by Join Filter: 5244`.
- **Реальный риск:** При росте каталога в 10–20× `sort=score`/`downloads` и фильтрация по институту станут основным источником CPU/buffer contention в PostgreSQL.

---

### [STR-005] [P2] Дерево знаний (`/tree`): `Seq Scan on materials` в `SCOPED_MATERIALS_CTE` и избыточная материализация по всем 13 институтам
- **Категория:** Database / Query Plan (`EXPLAIN ANALYZE`)
- **Локация:** `backend/app/services/material_scope.py:42-67` (`SCOPED_MATERIALS_CTE`), `backend/app/repositories/tree_repo.py:72-135` (`_institute_subjects_sql`)
- **Суть бага:**
  1. Вторая ветка `SCOPED_MATERIALS_CTE` (`FROM material_applicability ma JOIN materials m`) провоцирует полный **`Seq Scan on materials`** (`1 106` буферов, отброшено `612` не-`approved` строк) и сканирует `uq_mat_app_target_kind` по `scope_type = 'institute'` (`15 357` строк, из которых `10 747` отбрасывается по `match_kind` и `1 292` по `origin_institute_id <> ma.institute_id`).
  2. В `tree_repo._institute_subjects_sql()` (`GET /tree/institutes/{id}/subjects`) CTE `scoped_materials` не параметризован по `:institute_id`: он каждый раз материализует все `4 531` связей по всем 13 институтам и затем дважды фильтруется по `institute_id = 8` (отбрасывая `3 537` и `4 179` строк).
- **Доказательство / Воспроизведение (PoC):**
  - `3a` (`tree_repo._institutes_sql()`): `12.567 ms`, `Buffers: shared hit=3022`, `Seq Scan on materials` + `Index Only Scan using uq_mat_app_target_kind (Rows Removed by Filter: 10747)`.
  - `3b` (`tree_repo._institute_subjects_sql(inst=8)`): `20.502 ms`, `Buffers: shared hit=4502`, `CTE Scan on scoped_materials (Rows Removed by Filter: 3537)` + второй скан (`Rows Removed by Filter: 4179`) + `Seq Scan on subjects`.
- **Реальный риск:** Лишняя нагрузка на буферный кэш и CPU БД при открытии вкладок институтов и предметов в UI/боте.

---

### [STR-006] [P2] Отсутствие свежей статистики `ANALYZE` на ключевых таблицах и `19+ MB` неиспользуемых индексов (`idx_scan = 0`)
- **Категория:** Database / Maintenance & Indexes
- **Локация:** БД `forum` (`pg_stat_user_tables`, `pg_stat_user_indexes`)
- **Суть бага:**
  1. У таблиц `document_chunks` (`71 961` строк, `n_live_tup=10` в `pg_stat_user_tables`!), `teachers` (`2 161` строк, `n_live_tup=1`), `teacher_reviews` (`n_live_tup=14` при `reltuples=3193`) и `subjects` (`n_live_tup=1`) поля `last_analyze` и `last_autoanalyze` равны `NULL` — статистика планировщика не обновлялась после массовых вставок/восстановления.
  2. Накоплено значительное число индексов с `idx_scan = 0`, замедляющих `INSERT/UPDATE` и занимающих место в shared buffers / на диске: крупнейшие — `study_program_subjects.ix_sps_embed_hnsw` (`17 MB`, `idx_scan=0`), `knowledge_articles.ix_articles_tsv` (`2 480 kB`, `idx_scan=0`), `material_applicability.ix_mat_app_prog_score` (`392 kB`, `idx_scan=0`), `scraped_items_queue.ix_queue_status` (`248 kB`), `materials.ix_materials_autoheal` (`112 kB`), `materials.ix_materials_discipline` (`112 kB`), `materials.ix_materials_origin_department_id` (`idx_scan=0`).
- **Доказательство / Воспроизведение (PoC):**
  - Запрос к `pg_stat_user_tables` и `pg_stat_user_indexes`: `document_chunks` (`n_live_tup=10, last_analyze=NULL, last_autoanalyze=NULL`), `ix_sps_embed_hnsw` (`17 MB, idx_scan=0`), `ix_articles_tsv` (`2480 kB, idx_scan=0`).
- **Реальный риск:** Субоптимальные планы JOIN/Scan планировщика PostgreSQL из-за устаревших гистограмм и лишнее давление на память/диск (особенно с учётом `shared_buffers=256MB` и `mem_limit: 768m` у `db`).

---

### [STR-007] [P2] Малый запас RAM у контейнеров `minio` (85.7%) и `db` (82.9%) при штатной нагрузке
- **Категория:** Infrastructure / Resource Limits
- **Локация:** `docker-compose.yml` (`minio mem_limit: 384m`, `db mem_limit: 768m`)
- **Суть бага:** Даже до начала стресс-теста `minio` потребляет `312.5 MiB / 384 MiB (81.38%)`, а под Read Spike `c=10` поднимался до `329 MiB (85.69%)`. Контейнер `db` вырос с `572.7 MiB (74.57%)` до `636.4 MiB / 768 MiB (82.87%)` под нагрузкой `c=80` + `GET /search`. Запас до `mem_limit` составляет всего `55–130 MiB`.
- **Доказательство / Воспроизведение (PoC):**
  - `docker stats --no-stream`: пики `mai_svalka-minio-1: 329MiB / 384MiB (85.69%)`, `mai_svalka-db-1: 636.4MiB / 768MiB (82.87%)`. Фактического `OOMKilled` не допущено (`oom=false` на всех 12 сервисах).
- **Реальный риск:** В dev-окружении (WSL 7.6 GiB) одновременная загрузка нескольких тяжёлых PDF + фоновый autoheal/backfill может приблизить `minio` или `db` к OOMKill (в `docker-compose.prod.yml` у `db` `2g`, но у `minio` стоит проверить запас под реальный объём бакета `3.2+ GiB`).

---

### [STR-008] [P3] Мелкие эксплуатационные и контрактные несоответствия: PgBouncer admin/stats доступ, ответ `ingest` при гонке дубля и `ML_EXECUTOR_WORKERS=2`
- **Категория:** Observability / API Contract / Concurrency
- **Локация:** `deploy/pgbouncer/entrypoint.sh:34-49`, `backend/app/routers/ingest.py:303-310`, `backend/app/ml_embed.py:26,70-75`
- **Суть бага:**
  1. В `deploy/pgbouncer/entrypoint.sh` не заданы `stats_users` / `admin_users`, поэтому админ-команды `SHOW POOLS` / `SHOW STATS` к виртуальной БД `pgbouncer` отклоняются (`FATAL: not allowed`) даже через локальный unix-сокет `/tmp/pgbouncer`.
  2. В `POST /internal/ingest/material` (`routers/ingest.py:303`) при гонке `ON CONFLICT (file_hash) DO NOTHING` 14 проигравших запросов возвращают `{"duplicate": false, "files_saved": 0, "material_id": 3832}` вместо `duplicate: true` (так как `duplicate: True` возвращается только в ранней ветке `find_duplicate_file`).
  3. В `backend/app/ml_embed.py` для удалённого `ml-service /embed` используется синхронный `httpx.Client` через `ThreadPoolExecutor(max_workers=ML_EXECUTOR_WORKERS=2)` вместо `async` HTTP (`rerank_pairs_async`), что ограничивает параллелизм `/embed` из `backend` до 2 одновременных запросов даже при свободном event loop.
- **Доказательство / Воспроизведение (PoC):**
  - `docker compose exec -T pgbouncer psql -h /tmp/pgbouncer -p 6432 -U forum pgbouncer -c "SHOW POOLS;"` → `FATAL: not allowed`.
  - В Испытании 3b все 14 проигравших гонку запросов к `/internal/ingest/material` вернули `"duplicate": false, "files_saved": 0`.
- **Реальный риск:** Затруднённая диагностика очередей PgBouncer в инцидентах; ложная интерпретация клиентом `scraper` результата гонки как не-дубликата (хотя на стороне БД/MinIO дедуп и очистка сирот отработали корректно); искусственный потолок 2 concurrent `/embed` запросов на процесс `backend`.

---

## 3. Проверка чистоты стенда после зачистки

- **БД:** `materials`: `approved=2187`, `pending=29`, `rejected=583`, `total=2799`; `document_chunks=71961`; `votes=0`; `outbox_events` открытых `0` (`total=508`); `takedown_hashes=0`; `anonymous_users=890`; `material_files=2216`. Восстановлены счётчики затронутых карточек (`views=0` для тестовой десятки и `83`, `downloads=0` для `1078`).
- **MinIO & Redis:** тестовые объекты удалены (`0` сирот), удалены временные ключи `mv:*` (`325`) и `rl:*` (`53`).
- **DeepSeek бюджет:** `llm_budget:2026-12-26:yuan = 0.0154846` (дельта `0`).
- **Контейнеры:** `12/12` `Up`, `restarts=0`, `oom=false`; временные скрипты `/tmp/audit_1a_*.py` удалены.
