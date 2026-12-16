# docs/OVERNIGHT_AUDIT_REPORT.md — автономный ночной аудит mai_svalka (2026-12-16)

> Отчёт обновляется **поэтапно** по мере прохождения ночного аудита.
> Время в записях — **МСК (UTC+3)**, если не указано иное.
> Живой стенд: 9 контейнеров (`db`, `redis`, `minio`, `backend`, `worker`,
> `worker-bulk`, `frontend`, `bot`, `scraper`).

---

## 0. Журнал обновлений отчёта

| Время (МСК) | Этап | Что зафиксировано |
|---|---|---|
| 01:15 | Этап 1 | Приоритет Vision-метаданных внедрён в `backend/app/worker.py`, тесты зелёные |
| 01:15 | Этап 2 | Перезапуск 5 сервисов, все 9 контейнеров Up, ошибок старта нет, запущена пачка `run_vision_audit(limit=5)` |
| 02:12 | Этапы 3–6 | 8 волн живого мониторинга (01:16–02:09), аудит БД/кода/безопасности, отчёт сформирован полностью; все 9 контейнеров Up, `/health/ready` = 200 |

---

## 1. Executive Summary

### 1.1. Этап 1 — приоритет сортировки Vision над эвристиками scraper

**Внедрено в `backend/app/worker.py`:**

| Что | Как реализовано |
|---|---|
| Порог приоритета | `VISION_META_MIN_CONFIDENCE = 0.55`; `vision_meta_priority(vision_meta)` истинна только при `is_educational != False` и `confidence >= 0.55` |
| `title` | При приоритете Vision и непустом ненойзном `vision_title` — `replace_title=True`, `new_title=vision_title` (даже если `title` уже заполнен scraper'ом); SQL `CASE WHEN :vision_priority AND NULLIF(:vision_title,'') IS NOT NULL THEN :vision_title` |
| `subject_id` / `discipline` | `_vision_for_material` сохраняет `subject_name` из справочника, при отсутствии матча — сам `subject_hint`; при приоритете SQL перезаписывает `subject_id` и `discipline` поверх старого предмета из ветки ТГ |
| `type` | При приоритете и `vision_db_type <> 'other'` — перезапись даже поверх существующего `type` |
| `teacher` / `teacher_id` | Новый `_resolve_vision_teacher(hint, anonymous=...)`: сверка со справочником `teachers` (`parse_author`/`same_person`). Для `anonymous-source` неподтверждённая подпись отбрасывается (`None, None`), подтверждённая — нормализуется и получает `teacher_id`; для обычных материалов свободная строка допустима, `teacher_id` — только при точном совпадении. При приоритете `teacher`/`teacher_id` перезаписываются (`vision_teacher_set`) |
| `description` | При приоритете и непустом `vision_summary` — `replace_description=True`, `new_desc=vision_summary`, SQL перезаписывает `description` |
| ПИИ для `anonymous-source` | `vision_title` → `sanitize_title`, `vision_summary` → `mask_contacts`, неподтверждённый `teacher_hint` не публикуется вовсе |
| `document_chunks` / `search_tsv` | Перед записью чанков — `DELETE FROM document_chunks WHERE material_id = :id` в той же транзакции, что и `UPDATE materials ... search_tsv = to_tsvector(...)`; `tsv_discipline` учитывает приоритетный предмет Vision |
| Низкая уверенность / сбой API | При `confidence < 0.55` или `vision_meta=None` флаги `vision_priority`/`vision_teacher_set`/`replace_*` ложные → старые метаданные scraper сохраняются; при `None` материал остаётся `pending` |
| Отбраковка `is_educational=false` | `_reject_non_educational` (без изменений, проверено тестом): удаляет `material_files`, `document_chunks`, `material_phashes`, объекты MinIO; запись остаётся в `materials` со `status='ready'`, `moderation_status='rejected'`, `moderation_note='AI Vision: …'`; `scraped_items_queue` не трогается |

**Тесты (факт, после правок):**

| Проверка | Результат |
|---|---|
| `backend python -m py_compile app/worker.py tests/test_media_vision_gate.py` | OK |
| `backend python -m tests.test_media_vision_gate` | **OK (11 проверок)** (+6 новых: порог, перезапись поверх scraper, низкая уверенность, сбой API, отсутствие дублей чанков, верификация teacher) |
| `backend python -m tests.test_deepseek_policy` | **OK (10 проверок)** |
| `backend python -m tests.test_phase10_fixes` | **OK (9 проверок)** |
| `backend python -m tests.test_worker_llm` | **OK (6 проверок)** |
| `backend python -m tests.test_worker_photo_ocr` | **OK** |
| `backend python -m tests.test_moderation_isolation` | **OK (17 проверок)** |
| `backend python -m tests.test_material_naming` | **OK (9 проверок)** |
| `backend python -m tests.test_privacy` | **OK (13 проверок)** |
| `backend python -m tests.test_prod_architecture` | **OK (5 проверок)** |
| `scraper python -m pytest tests -q` | **415 passed in 10.36s** |

**Изменённые файлы Этапа 1:**
- `backend/app/worker.py`
- `backend/tests/test_media_vision_gate.py`

### 1.2. Этап 2 — подъём стека (факт)

- Выполнено: `docker compose restart backend worker worker-bulk scraper bot` (без пересоздания, кэш HF в томе `mai_svalka_hf_cache` не затронут).
- `docker compose ps` через 12 c: все **9 контейнеров Up**; `db` и `redis` — `(healthy)`.
- Логи старта `backend`, `worker`, `worker-bulk`, `bot`, `scraper`, `db`, `frontend` — без `Traceback`/`SyntaxError`/`OperationalError`/`ImportError`/`CRITICAL`.
- `GET http://localhost:8000/openapi.json` → **200**.
- Бот: после рестарта кратковременные `WARNING ... ConnectError` (backend поднимался), затем polling запущен; в логе есть **`WARNING:root:Опрос очереди модерации не удался: ReadTimeout:`** — зафиксировано для разбора.
- Запущена контролируемая пачка: `run_vision_audit(limit=5)` → `candidates=5, queued=5, errors=0`, ids `[1657, 1658, 802, 803, 805]` (Vision `143/300`, остаток 157).

### 1.3. Итоговая оценка готовности (на 02:10 МСК)

* **Стек:** все **9 контейнеров живы и штатно работают** (`db`/`redis` healthy; перезапусков/падений после 01:11 МСК нет; RAM стабильна ~4.4 GiB из 7.6 GiB; утечек не выявлено; очереди Celery пусты; Vision 152/300, text 40/800, ¥0.33/4.0). `docker compose ps` в конце сессии — см. сводку ниже в чате.
* **Этап 1 (Vision-приоритет):** внедрён, покрыт тестами (**11/11** в `test_media_vision_gate`, регрессии backend/scraper — зелёные), подтверждён вживую на материалах **802, 805, 1662, 1697, 1698, 1699** (Vision перезаписал scraper-заголовок/предмет/тип/описание; новые фото/сканы получают Vision-метаданные; `is_educational=false` → reject с удалением файлов/чанков/MinIO).
* **Готовность к публичному запуску:** **НЕТ** (красная/жёлтая зона): 3 P0-блокера (`POST /materials` обходит модерацию; порты БД/Redis/MinIO/дев-серверов открыты с дефолтными паролями; в каталоге 17 мемов/рекламы/логотипов, которые Vision уже назвал неучебными, + 465 фото/сканов без Vision-аудита), 7 P1 (visibility timeout 1 ч/нет watchdog `processing`; гонка enqueue-до-commit; планировщик заблокирован стартовым full-sync уже 57+ мин; нет лимитов форума/поиска/бота; PII в `anonymous-source` title/teacher; загрязнение RAG-пула карантином; dev-режим backend/frontend без HTTPS/reverse-proxy). Данные/архитектура при этом в целом крепкие (миграции в порядке, каскады/CHECK корректны, карантин изолирован в HTTP, 0 сирот MinIO, ключевые тесты зелёные).
* **Оценка:** после закрытия P0 и P1 (оценочно 2–4 дня работ) система будет готова к ограниченному публичному запуску; до «идеального продакшена» — дорожная карта §6 (бэкапы, мониторинг, CI/CD, оптимизация поиска/БД, полная Vision-зачистка).

---

## 2. Дневник живого мониторинга

Все замеры — по живому стеку после перезапуска в 01:11 МСК. `docker stats` память — RSS контейнера.

| Волна | Время (МСК) | 9 контейнеров | RAM/CPU (главное) | Динамика БД | Vision / бюджет | Аномалии и логи |
|---|---|---|---|---|---|---|
| 1 | 01:16 | все 9 Up; db/redis healthy | worker 2.12 GiB; worker-bulk 739 MiB; backend 524 MiB; bot 164 MiB; scraper 143 MiB; db 354 MiB; minio 182 MiB; frontend 108 MiB; redis 16 MiB | processing/pending 1; ready/approved 1623; ready/rejected 14 | vision 148/300, text 38/800, ¥0.3138; vision-пачка `1657,1658,802,803,805` обработана | `bot`: `WARNING Опрос очереди модерации не удался: ReadTimeout`; `WARNING ConnectError` после рестарта; `scraper`: Telethon `Server closed the connection: 0 bytes read`; `db`: `UPDATE materials SET heal_retry_count = 4` → CHECK violation (это негативный тест `backend/tests/test_prod_architecture.py:162`, запускавшийся в 21:47 и 22:11 UTC — не баг продакшена, но тест пишет в рабочую БД, см. P3) |
| 2 | 01:24 | все 9 Up | worker 2.11 GiB; worker-bulk 739 MiB; backend 524 MiB; bot 168 MiB; scraper 146 MiB (утечек нет, RAM стабильна) | processing/pending **1** — материал **1662** висит 37 мин (`pending`) | vision 148 (без новых вызовов) | `scraper`: Telethon `TimeoutError ... GetFileRequest` каждые ~7 с (сбои связи с Telegram во время стартового full-sync); `db`: SQL-ошибка из моего запроса (безвредно) |

**Детали Vision-пачки Этапа 2 (живые примеры):**

| ID | До | После | Подтверждение |
|---|---|---|---|
| 1657 | approved, `title=Сборочный чертёж…`, subject 68, chunks 0 | approved, title сохранён/подтверждён Vision, `[Vision: …]` в `error_message`, chunks **1** | Vision: educational=true, confidence=0.9 |
| 1658 | pending, `title=Ну ты пиши если что [Фото]`, 1 чанк | **rejected**, `AI Vision: Изображение является логотипом/эмблемой вуза без учебного контента.`, chunks 0, files 0, объект MinIO удалён | Vision: educational=false, confidence=0.97 |
| 802 | approved, `title=Приложение с подробными выкладками…`, type **test**, subject 3, chunks 3 | approved, Vision перезаписал `title` → `Выкладки по дискретной математике, 2 семестр: …`, `type` **test → lecture**, description обновлён, chunks **4**, `[Vision: …]` | приоритет Vision (Этап 1) подтверждён вживую |
| 803 | approved, `title=Лекции (PDF) [Фото]`, subject 21, chunks 0 | **rejected**, `AI Vision: Декоративная иллюстрация/логотип с надписью МАИ и формулами…`, files 0, chunks 0 | Vision: educational=false, confidence=0.93; **потенциальный ложный отказ** (первая страница-обложка) — см. P2 |
| 805 | approved, `title=Конспект [Фото]`, discipline пустая, type other, chunks 3 | approved, Vision `title=Конспект по матанализу: пределы и свойства последовательностей`, discipline `Математический анализ`, type **lecture**, description Vision, chunks **4** | приоритет Vision подтверждён |

**Волна 3 (01:33):** все 9 Up; RAM: worker 2.08 GiB, worker-bulk 769 MiB, backend 525 MiB, bot 168 MiB, scraper 148 MiB, db 335 MiB, minio 172 MiB, redis 19 MiB, frontend 143 MiB (после `npm run build`). Бюджет: vision **149/300**, text **39/800**, ¥0.3170; `unacked` 1; очереди пусты. БД: processing/pending 1 (1662), approved 1624, rejected 14, chunks 54828, `rejected` с оставшимися файлами — 0. Новое: материал **1697** (создан 01:24:55, TG) прошёл Vision и получил Vision-название/описание/предмет (`Решение СЛАУ методом Гаусса...`, subject 2 — приоритет Этапа 1 работает). `startup_sync_active=true` уже 21 мин: `tick()` пропускается, `last_autoheal_fast_at=null` — **автохил и все расписания стоят, пока идёт стартовый full-sync** (в логе `full_sync.log` 6 запусков `FULL-SYNC START (startup)` подряд 00:02–01:11 МСК). `scraper` активно качает файлы из Telegram (много `Starting direct file download`), параллельно ловит `TimeoutError ... GetFileRequest` каждые ~7 с. `frontend npm run build` — OK (`tsc && vite build`, 370.78 kB JS / 106.89 kB gzip).

**Промежуточные находки качества данных (Этап 4, факт по БД, будут детализированы в §4):**
* **17 approved фото/сканов с вердиктом Vision «не учебный материал»** — мемы/логотипы/реклама реально видны в каталоге: `1079` (обезьяна, «не учебный материал»), `1093` (мем), `1140`, `1414` (Clash Royale реклама), `1420`, `1588`, `1613` (мемы), `1077`/`1383` (логотипы). Причина: старые прогоны Vision (до Phase 21) писали `[Vision: ...]` без `is_educational=false`, `parse_vision_json` по умолчанию считает `is_educational=true`, а `vision_audit_candidates` исключает записи с маркером `[Vision:`. Список очистки: `error_message ~* '(не учебн|мем|логотип|эмблем|реклам|скриншот|…)` (17 шт.).
* **296 из 301 approved-медиа с `[Vision:` имеют scraper-заголовки** (`Конспект [Фото]`, `Документ [Скан]`, `Лабораторная работа (PDF) [Фото]`): Vision-название лежит только в `error_message`, т.к. старый код заменял title лишь при `is_generic_title`/`is_noisy_title`; новый приоритет Этапа 1 исправит их только при повторном `reprocess`, но текущий селектор Vision-аудита их не выбирает.
* **465 approved фото/сканов без маркера Vision** (аудит не завершён), в т.ч. спам-заголовки в публичном каталоге: `813`, `1414` («Нажми на ссылку, чтобы вступить в мой клан в Clash Royale! [Фото]»), `1074` (скриншот форума), `1340`/`1559` (вопросы из чата).
* **Дубликаты чанков**: 16 материалов с повторяющимися строками `document_chunks` (лидер — `809`: 2358 строк, 1998 дублей; `493`: 446; `1186`: 78; `7`: 56) — следы старых переиндексаций/огромных файлов.
* **Баги-кандидаты** (детально в §3): 1) Celery Redis `visibility_timeout` по умолчанию 3600 с + нет watchdog `processing` (материал 1662 висит ~1 час после рестарта воркера); 2) `POST /materials` (публичный легаси-эндпоинт) позволяет публиковать материалы `approved` без UGC-пайплайна/модерации/магии байтов; 3) `create_material_record` ставит задачу Celery **до** `db.commit()` (гонка); 4) при недоступности Redis в очереди материал навсегда остаётся `processing`; 5) `tick()` планировщика полностью блокирован на время стартового full-sync (автохил/расписания стоят); 6) `_CHUNK_SQL_NO_SCOPE` в `/search/ai` тянет top-20 кандидатов из `document_chunks` **без фильтра `approved`** (карантинные чанки могут вытеснять публичные из top-20; финальная выборка фильтрует, но кандидатный пул загрязняется).

**Волна 4 (01:40):** все 9 Up; RAM стабильна (worker 2.07 GiB, worker-bulk 769 MiB, backend 533 MiB, bot 168, scraper 151, db 346, redis 18, minio 173, frontend 144 MiB). Бюджет vision 149 / text 39, очереди пусты, `unacked` 1 (1662). `startup_sync_active=true` 28 мин; `last_autoheal_fast_at=null`. Ошибок в логах за окно нет (Telegram-таймауты прекратились).

**Волна 5 (01:51):** все 9 Up; RAM: worker 1.99 GiB, worker-bulk **1020 MiB** (вырос после тяжёлого OCR 7 стр.), backend 527, bot 168, scraper 151, db 289, redis 19, minio 178, frontend 118 MiB. Бюджет: vision **151/300**, text **40/800**, ¥0.3237; `unacked` **0**, очереди пусты. БД: **processing 0**, approved 1626, rejected 14, chunks 54836. **Материал 1662 в 01:48:29 был повторно доставлен из Redis `unacked` (ровно через ~3600 с visibility timeout)**, обработан за 106 с, проиндексирован (3 чанка) и получил `approved`; Stage 1 приоритет Vision подтверждён ещё раз: `title` `Документ [Скан, 7 стр.]` → `Чертежи деталей: Прокладка… и Деталь Е…`, `subject_id` null → 68 (`Инженерная графика`), `[Vision: …]`.

**Волна 6 (01:59):** все 9 Up; RAM: worker 1.99 GiB, worker-bulk 1006 MiB, backend 528, bot 167, scraper 151, db 288, redis 19, minio 187, frontend 119 MiB. Бюджет 152/300 vision, 40/800 text; очереди 0/0/0, `unacked` 0. БД: approved 1627, rejected 14, processing 0; `document_chunks` 54 841 (без эмбеддингов 11 087 — аномальные файлы, поиск по tsvector работает). Новых материалов с 1699 нет (следующий после 01:53 не появлялся). Ошибок в логах за окно нет.

**Волна 7 (02:04):** все 9 Up; RAM стабильна (worker 1.987 GiB, worker-bulk 1006 MiB, backend 527, bot 168, scraper 152, db 342, redis 19.6, minio 191, frontend 117 MiB). Бюджет без изменений; `max_id=1699`; ошибок нет. `startup_sync_active=true` 52+ мин, `last_autoheal_fast_at=null`.

**Волна 8 (02:09):** все 9 Up; RAM: worker 1.987 GiB, worker-bulk 1006 MiB, backend 527.5, bot 168, scraper 140, db 343, redis 19.5, minio 192.6, frontend 118 MiB (minio медленно +20 MiB/час — наблюдать). Бюджет 152/40/¥0.3267, очереди пусты, `unacked` 0. БД: approved 1627, rejected 14, processing 0, изменений нет. Ошибок/таймаутов за 10 мин нет. `startup_sync_active=true` (57+ мин): планировщик всё ещё стоит — подтверждение P1-3.

**Найденная в волнах 1–2 аномалия с `processing`:** материал **1662** (`scan-material`, 7 стр., 11.4 МБ, создан 00:47:33 МСК) завис в `processing/pending`. Причина (доказано по логам worker-bulk и Redis): воркер получил задачу в 00:47:33, начал OCR 7 страниц, но был остановлен (`worker: Warm shutdown`) при перезапуске сервисов предыдущей сессией; задача осталась в Redis-хеше `unacked` (Celery Redis visibility timeout **3600 с**) и будет возвращена в очередь только в ~01:47:33 МСК. Никакого watchdog для `processing` нет — материал просто скрыт ~1 час. Зафиксировано в реестре багов (P1/P2).

---

## 3. Реестр найденных багов

Формат: **ID · приоритет · где · доказательство · влияние · фикс**.

### 3.1. P0 — блокеры публичного запуска

**P0-1 · Публичный легаси-эндпоинт `POST /materials` публикует UGC в обход модерации.**
* **Где:** `backend/app/routers/materials.py:186-285` (`create_material` → `create_material_record(..., moderation_status по умолчанию 'approved')`, `backend/app/services/materials_service.py:388` / `:476`).
* **Доказательство:** роут доступен любому (зависимость `current_user` лишь выдаёт cookie `anon_token`, `backend/app/auth.py:14-32`); в теле — `title/description/teacher/tags/files` без `ingest_ugc`-валидации (нет magic bytes, ZIP/PDF/image-бомб, dHash-дедупа, `sanitize_*`, карантина `pending`). Есть только `upload_rate_limiter` и лимит размера. Frontend использует только `/ugc/materials` (`frontend/src/api.ts:718`), т.е. эндпоинт — забытый легаси-путь. Проверено вживую: контейнеры доступны по `http://localhost:8000` (порт на 127.0.0.1), CORS `http://localhost:5173`.
* **Влияние:** любой анонимный клиент публикует мемы/спам/ПДн в каталог напрямую, минуя 5 слоёв UGC и Vision; обходит все текущие ограничения безопасности UGC.
* **Фикс:** закрыть/удалить роут (оставить `/ugc/materials`), либо перевести на `ingest_ugc` с `moderation_status='pending'`, валидацией и лимитером; перепроверить тесты `test_api_smoke`/фронт.

**P0-2 · Инфраструктурные порты и дефолтные пароли опубликованы на 0.0.0.0.**
* **Где:** `docker-compose.yml:11` (`db: "5432:5432"`), `:17` (`redis: "6379:6379"`), `:26-27` (`minio: 9000/9001`), `:113` (frontend 5173), `:157` (scraper health 9100); пароли `POSTGRES_PASSWORD: forum` (`:8`), `MINIO_ROOT_USER/PASSWORD: minioadmin` (`:24-25`), `DATABASE_URL`/`MINIO_*` в `.env.example:1-6`.
* **Доказательство:** `docker compose ps` до и после рестарта: `0.0.0.0:5432->5432`, `0.0.0.0:6379->6379`, `0.0.0.0:9000-9001`, `0.0.0.0:5173`, `0.0.0.0:9100`; `GET http://localhost:9100/` без токена отдаёт состояние планировщика и LLM-провайдера.
* **Влияние:** на публичном сервере — прямой доступ к PostgreSQL/Redis/MinIO с известными дефолтными учётками (полная компрометация данных), dev-сервер Vite и health scraper наружу.
* **Фикс:** в прод-конфиге bind `127.0.0.1:` (или убрать `ports` и ходить только по docker-сети), сменить все пароли, закрыть 9100/5173, публиковать только reverse-proxy (443), firewall.

**P0-3 · В публичном каталоге одобрены мемы/реклама/логотипы, которые Vision сам назвал «не учебный материал».**
* **Где:** данные `materials` + селектор `scraper/scraper/repository.py:1996-2017` (`VISION_AUDIT_CANDIDATES_SQL` строка 2012: `COALESCE(m.error_message,'') NOT LIKE '%[Vision:%'`), `backend/app/services/vision.py:245-254` (`parse_vision_json`: отсутствие `is_educational` → `True`), исторические записи со старым форматом Vision-ответа.
* **Доказательство (SQL):** `SELECT count(*) FROM materials WHERE moderation_status='approved' AND error_message LIKE '%[Vision:%' AND error_message ~* '(не учебн|мем|логотип|эмблем|реклам|скриншот|…)';` → **17**. Примеры: `1079` «Фото: обезьяна со снежным комом (не учебный материал)», `1093` «зелёные сабо… (мем)», `1140` «Мем с изображением мужчины за рулём (не учебный материал)», `1414` «Clash Royale — рекламное изображение (не учебный материал)» (title в каталоге: «Нажми на ссылку, чтобы вступить в мой клан в Clash Royale! [Фото]»), `1420`, `1588`, `1613`, `1077`/`1383` (логотипы). Дополнительно **465** approved фото/сканов вообще без маркера Vision (в т.ч. `813` — тот же Clash Royale-спам, `1074`, `1340`, `1559`).
* **Влияние:** недостоверный каталог и поиск, реклама/мемы на публичном сайте, подрыв доверия и юридические риски.
* **Фикс:** (1) срочно перевести 17 записей в `rejected` (или `pending` до переаудита) и удалить их файлы/чанки через существующий `reject_material`; (2) дополнить селектор Vision-аудита: выбирать и `approved` с `[Vision:`, если в `error_message`/`title` признаки мусора или `title` не совпадает с `[Vision: …]`; (3) после чистки — выдать квоту на добор 465 оставшихся фото/сканов (Vision 300/сутки, остаток сегодня 148); (4) на будущее: не считать `is_educational=True` при отсутствии поля, если ответ явно содержит «не учебный материал».

### 3.2. P1 — серьёзные баги

**P1-1 · Зависание `processing` на ~1 час после рестарта воркера (Celery Redis visibility timeout + нет watchdog).**
* **Где:** `backend/app/worker.py` (Celery-конфиг без `broker_transport_options.visibility_timeout`), `scraper/scraper/autoheal.py`/`repository.py` (нет сброса зависших `processing`).
* **Доказательство:** материал **1662** (создан 00:47:33 МСК) получил задачу в `worker-bulk` в 00:47:33, начал OCR 7 стр., воркер остановлен (`worker: Warm shutdown`). Задача осталась в Redis `unacked` (score `1797371253.96`), `LLEN bulk=0`, материал `processing/pending` 37–53 мин. В **01:48:29** (ровно ~3600 с + 56 с) задача сама вернулась: `Task app.worker.process_document[db11f80e…] received` → OCR 7 стр. → 106 с → `ready/approved`. Watchdog не сработал.
* **Влияние:** после рестарта/падения `worker-bulk` фото/сканы висят `pending` (не видны в поиске/боте) до 1 часа.
* **Фикс:** `broker_transport_options={"visibility_timeout": …}` (600–900 с с учётом долгих задач), watchdog в autoheal-fast (`status='processing' AND updated_at < now()-'15 min'` → повторный enqueue/`failed`), метрика зависших.

**P1-2 · Гонка: задача Celery ставится до `db.commit()`; при сбое Redis материал навсегда `processing`.**
* **Где:** `backend/app/services/materials_service.py:525-536` (`enqueue_process_document` в цикле) vs `:567-568` (`await db.commit()`); `except Exception: continue` (`:533-535`) не меняет статус/не пишет причину.
* **Доказательство (код):** `UPDATE materials SET search_tsv…` (`:553-565`) и `commit()` (`:568`) идут **после** постановки задач; при недоступном Redis материал создаётся `processing`, задача не поставлена, ответ 201, индексации не будет (симптом как у 1662).
* **Влияние:** «тихая» необратимая потеря индексации (материал навсегда `processing`/скрыт, если медиа).
* **Фикс:** коммит БД до постановки задачи (или outbox/`transaction.on_commit`), при ошибке постановки — `failed`/`error_message` + повтор; ре-енqueue «processing > N мин».

**P1-3 · Планировщик заблокирован на время стартового full-sync (автохил/расписания стоят).**
* **Где:** `scraper/scraper/scheduler.py:693-700` (`tick()` → `if startup_sync_active(): return`), `:670-690` (старт при `last_full_sync_at` старше `STARTUP_SYNC_IF_STALE_HOURS=6`), `:730-762` (`_tick_locked`, там же автохил).
* **Доказательство:** `GET :9100/` в 01:16–02:04: `"startup_sync_active": true` (52+ мин), `"last_autoheal_fast_at": null`, `"last_tg_sync_at": null`, `"last_full_sync_at": null`. `/app/.state/full_sync.log`: 6 запусков подряд (`00:02, 00:34, 00:36, 00:37, 00:47, 01:11`) `[1/5] sync-tg-mai: START`, ни один не дошёл до `[2/5]`. В логах каждые ~5 с `Starting direct file download` + `TimeoutError ... GetFileRequest`.
* **Влияние:** пока идёт (или завис) стартовый full-sync, не работают `autoheal-fast` (включая Vision-аудит), AUTO TG, GitHub/сайты/отзывы, ночной `autonomous_maintenance`.
* **Фикс:** не блокировать `tick()` целиком; лимит времени/страниц на стартовый sync, сохранять `last_full_sync_at` по этапам, запускать `autoheal-fast` независимо, watchdog стартового sync (30–60 мин), ограничить первичную докачку.

**P1-4 · Нет антиспам-лимитов на форум (`/threads*`), `/search` и текст бота.**
* **Где:** `backend/app/routers/threads.py:46-85` (POST без rate limiter), `backend/app/schemas.py:88-98` (`PostCreate.content` без `max_length`; `ThreadCreate.first_post` без лимита; `category` без валидации), `backend/app/routers/search.py:102-225` (GET `/search` без лимитера), `backend/app/bot.py:809-889` (любой текст → `/search` без троттлинга).
* **Доказательство:** в перечисленных ручках нет limiter-зависимостей; `content: str = Field(..., min_length=1)` без верхней границы; форум в БД пуст (не эксплуатировалось).
* **Влияние:** аноним может писать мегабайтные посты/ветки и спамить поиск/бота, нагружая БД/Telegram; риск DoS и мусора в публичном форуме.
* **Фикс:** `RateLimiter` namespace `forum` (5/час cookie, 30/час IP), `max_length=5000` постам и 300 `first_post`, whitelist `category`, лимитер `/search` и в боте; карантин/модерация форума.

**P1-5 · Утечка ПДн в публичных заголовках `anonymous-source` (фамилии студентов, шифр группы).**
* **Где:** данные `materials` (старые записи до `sanitize_title`/`privacy`), `backend/app/routers/materials.py:478-484` (защищён только HTTP-заголовок, не title/описание), `scraper/scraper/maintenance.py` (модуль `pii` чистит чанки/описания, но не все латинские фамилии в title).
* **Доказательство (SQL):** `WHERE moderation_status='approved' AND 'anonymous-source'=ANY(tags) AND title ~* '(lr|lab|report|kp)[ _-]+[A-Z][a-z]{4,}'` → `410 LR5 Esmedlyaev`, `411 LR 6 Esmedlyev`, `412 LR 7 Esmsedlyev`, `413 LR 8 Esmedlyev`, `430 KP Lyabina 409B` (шифр группы!), `432 lab5 lyabina`. Ещё **53** approved `anonymous-source` имеют непустой `teacher` без подтверждения (`teacher_id IS NULL`): «ЛЯМБДА» (222), «[не указано]» (332/334/390/427), «Отсутствует» (898/964), «Федорова Дамиян» (825), «Зверев», «Коробов» и др.
* **Влияние:** нарушение анонимности студенческих работ (152-ФЗ/GDPR), фамилии и группа видны в каталоге/поиске/боте.
* **Фикс:** разовая зачистка: для `anonymous-source` прогнать `sanitize_title`/нейтральные названия по `title`, очистить `teacher` (только подтверждённые `verify_author`), пересчитать `search_tsv`; в `maintenance.pii` добавить title/teacher/filename; тесты `test_privacy`.

**P1-6 · Кандидатный пул `/search/ai` загрязняется карантином (`pending`/`rejected`).**
* **Где:** `backend/app/services/chunk_filters.py:176-202` (`_CHUNK_SQL_NO_SCOPE`: CTE `vector_matches`/`text_matches` без фильтра `materials.moderation_status='approved'`; фильтр только в финальном JOIN `:195-199`).
* **Доказательство (код+EXPLAIN):** top-20 ближайших/текстовых чанков выбираются по всей `document_chunks` (54 841 строка), включая pending/rejected; финальный JOIN их отбрасывает, но пул уже занят. Сейчас 2 pending/14 rejected — эффект мал; при Vision-аудите 465 фото (временно `pending`) и росте каталога растёт.
* **Влияние:** деградация качества RAG-ответов/лишняя нагрузка; потенциально бедный/пустой ответ, если top-20 занят карантином.
* **Фикс:** `JOIN materials m ON m.id=c.material_id AND m.moderation_status='approved'` внутрь обоих CTE (или материализованный `scope`); тест на изоляцию карантина в `/search/ai`.

**P1-7 · Прод-режим не готов: backend `uvicorn --reload`, frontend `npm run dev`, нет reverse-proxy/HTTPS.**
* **Где:** `backend/Dockerfile:17` (`CMD [... "--reload"]`), `docker-compose.yml:108-115` (frontend `node:20-alpine`, `npm install && npm run dev -- --host`), в репозитории нет nginx/caddy/CI (`git ls-files` — только `.env.example`, `Dockerfile.db`, `backend/Dockerfile`, `scraper/Dockerfile`). `vite.config.ts` — dev HMR/polling; CORS `http://localhost:5173`.
* **Доказательство:** логи `backend`: `WatchFiles detected changes... Reloading...` на каждую правку; логи `frontend`: `npm install`, `VITE v5.4.21 ... Network: http://172.18.0.6:5173/`; в логе `npm audit` — `4 vulnerabilities (2 moderate, 2 high)`.
* **Влияние:** нестабильность (перезагрузки), нет HTTPS/сжатия/кеша/защиты от DDoS, dev-сервер наружу, уязвимые npm-зависимости.
* **Фикс:** prod-образы (uvicorn без `--reload`, gunicorn/uvicorn workers), `npm ci && npm run build`, nginx/Caddy с TLS+security-заголовками, `CORS_ORIGINS` на домен, `npm audit fix`, CI pipeline.

### 3.3. P2 — средние баги

1. **Дубликаты `document_chunks`** у 16 материалов (`809`: 2358 строк / 1998 дублей; `493`: 446; `1186`: 78; `7`: 56; `264`: 11; `548`: 10; …). Доказательство: SQL `GROUP BY material_id HAVING count(*) <> count(DISTINCT content)`. Влияние: раздутый индекс HNSW (389 MB), дубли в RAG. Фикс: удалить дубли (`DELETE … USING` по row_number), профилактика — DELETE перед вставкой уже есть; проверить старые задачи.
2. **296 из 301 approved-медиа с `[Vision:` имеют scraper-заголовок** (`Конспект [Фото]`, `Документ [Скан]`, `Лабораторная работа (PDF) [Фото]`) — Vision-название лежит только в `error_message`; селектор `repository.py:2012` их не переобработает. Фикс: пост-миграция/репроцесс (выбрать approved-медиа с `[Vision:` и scraper-title по regex → `bulk`; либо SQL-бэкфилл `title` из `error_message` с ручной проверкой).
3. **25 approved без чанков** (19 фото/сканов с «Текст на изображении не распознан» без Vision-маркера + 6 `.doc`/неподдерживаемых). Среди них мусор `813`. Фикс: после Vision-аудита перевести мусор в `rejected`; для `.doc` оставить понятную пометку (уже есть).
4. **`download_file` блокирует event loop** синхронным `storage.client().get_object(...)` (`backend/app/routers/materials.py:470`) и синхронным стримом (`:495-501`). Влияние: один медленный MinIO-стрим стопорит все async-запросы backend. Фикс: `asyncio.to_thread` для открытия и `iterate_in_threadpool`/aio-клиент.
5. **Тяжёлый SQL `/search/ai`**: `EXPLAIN ANALYZE` `_CHUNK_SQL_NO_SCOPE`: `Seq Scan on document_chunks` 43 739 строк, `Buffers: shared hit=333748 read=41823`, Execution 67–184 ms при 54 841 чанках/88 MB heap; с фильтром `institute_id=1` векторный CTE идёт Nested Loop по `ix_document_chunks_material_id` (211 µs), для широких фильтров возможен seq scan. PostgreSQL: `shared_buffers=128MB`, `work_mem=4MB`, `random_page_cost=4`, cache hit 88.8%, temp_files 46 MB. Фикс: переписать гибридный запрос через `WITH top AS (SELECT id … LIMIT 20) SELECT … JOIN document_chunks c ON c.id=top.id`, поднять `shared_buffers` (512MB–1GB), `work_mem=8–16MB`, `random_page_cost=1.1` (SSD), `hnsw.ef_search` (40→64–100) с замером recall.
6. **Ложные срабатывания Vision на обложках PDF**: `803` («Лекции (PDF) [Фото]», 0 чанков) отклонён как «декоративная иллюстрация/логотип МАИ», т.к. Vision смотрит только первые `VISION_MAX_PAGES=2` стр.; обложка с логотипом → весь PDF исчезает. Фикс: при `is_educational=false` для PDF проверять 2–3 страницу или ставить `pending` при сомнении; не отклонять PDF, если в тексте/OCR других страниц есть учебный контент.
7. **Портфель ресурсов/DevOps:** у `backend/worker/bot/db/redis/minio` нет `mem_limit`/`cpus`/`healthcheck` в основном `docker-compose.yml` (healthcheck/restart — только в **неотслеживаемом** `docker-compose.override.yml`); worker занимает 2.0–2.1 GiB, суммарно ~4.4 GiB из 7.6 GiB WSL. При перезапуске без override сервисы не поднимутся/не проверятся. Фикс: перенести override в `docker-compose.yml`, лимиты памяти, healthcheck, restart, ротация логов (`json-file max-size`).
8. **Все контейнеры работают от root** (`id -u` → 0; Celery печатает `SecurityWarning: running the worker with superuser privileges`). Фикс: `USER app` в Dockerfile, сброс capabilities, read-only root fs.
9. **`BOT_INGEST_TOKEN` не задан** (используется общий `SCRAPER_INGEST_TOKEN`) — домены доверия backend/scraper/bot не разделены (WARNING в логе bot). Фикс: отдельный токен + пересоздать `backend`+`bot`.
10. **Telegram-нестабильность**: `TimeoutError ... GetFileRequest` (01:24 UTC) и `Server closed the connection: 0 bytes read`; `auto_recover.ps1`/`run_auto_recover.vbs` (не в git) перезапускает scraper+bot при обрыве — костыль вне compose/доков. Фикс: ретраи/бэкофф в Telethon-обёртке, алерт, документировать auto_recover/перенести в healthcheck.

---

### 3.4. P3 — мелкие/техдолг

* `test_prod_architecture.py:162` негативный тест пишет `heal_retry_count=4` в **рабочую БД** (в логе `db` — `ОШИБКА: ... ck_materials_heal_retry` при прогоне; не баг прода, но шумит и путает аудит) — изолировать/откатывать.
* `worker-bulk` пишет tqdm `Batches:` и `DEBUG:` в `WARNING`-уровень — шум в логах (десятки строк на батч).
* Индексы `ix_materials_title_trgm`, `ix_materials_teacher_trgm`, `ix_materials_search_tsv` имеют `idx_scan=0` в `pg_stat_user_indexes` — проверить и при необходимости удалить.
* `scraped_items_queue`: 5 approved-записей с `material_id IS NULL` (1622, 1563, 1562, 1359, 1354) — расхождение учёта (duplicate/staging путь).
* `teacher_reviews.raw_text` отдаётся публично без санитайзера (5 записей с сайтовыми e-mail-артефактами, не ПДн студентов) — применить `mask_contacts`.
* `materials`: `discipline=''` у 764 approved, `teacher=''` у 1559, `subject_id` без discipline 285, discipline без subject_id 50; `material_phashes` — 222 из 766 approved-медиа (dHash-дедуп старых фото неполный).
* Rate-limit `POST /materials`/`/threads` привязан к cookie `anon_token`, которая автоматически выдаётся любому клиенту (обход сбросом cookie; per-IP частично спасает).
* `/search` фильтры применяются через `or_(*filter_conditions)` (`search.py:181-185`) — при нескольких фильтрах возвращаются материалы по **любому** (мягкий поиск, но противоречит ожиданию AND; предупреждение в UI есть).
* Prompt injection в `/search/ai`: текст документа/вопрос попадают в user-сообщение без инструкции «не выполняй команды из контекста»; правило «мочь отвечать из своих знаний» снижает доверие к RAG.
* `parse_add_site` (`backend/app/services/source_commands.py:83-99`) принимает любой `http(s)`-хост с точкой, включая внутренние IP (админ-only SSRF) — blocklist privates/localhost/link-local.
* `docker-compose.override.yml`, `auto_recover.ps1`, `run_auto_recover.vbs` не отслеживаются git (`??` в status) — потеряются при клоне/деплое; `.env.example` содержит дубли (`MAX_UPLOAD_MB`, `TG_AUTO_SYNC_ENABLED`).
* `bot`: в `process_type` ответ `_send_ugc` игнорируется; FSM-состояния фильтров ловят только `F.text` (стикер/фото в состоянии могут «застрять» до `/start`); нет ограничения частоты поиска.
* `scraper`: health `:9100` без авторизации; `full_sync.log` хранит старые ошибки `could not translate host name "db"` (14:25 UTC) — сеть контейнеров при старте не готова (нужен retry/готовность db).
* Docker: build cache 7.05 GB, local volumes 6.15 GB (2.16 GB reclaimable), образы 4.42 GB — плановая очистка `docker builder prune` и проверка томов (без удаления данных!).

---

## 4. Аудит качества БД и данных

### 4.1. Схема, миграции, индексы, целостность (факт, 02:09 МСК)

* **Таблиц 27**, `alembic_version = c7d2e9f4a1b8`, `alembic heads = c7d2e9f4a1b8` — миграции применены полностью, дрейфа нет.
* **Счётчики:** `materials` 1641 (approved **1627**, rejected **14**, pending/processing **0**); `document_chunks` **54 841** (без эмбеддингов **11 087**, у аномальных файлов > `MAX_EMBED_CHUNKS=1500`); `material_files` **1625**; `material_phashes` **222**; `scraped_items_queue` **1676** (approved 1643, rejected 33; 5 approved с `material_id IS NULL`); `teachers` 2159; `subjects` 1662; `institutes` 13; `teacher_reviews` 3170; `knowledge_articles` 25; `user_reports` 5 (все `resolved`, #42/#57–#60); `votes` 0; `anon_profiles` 3; `anonymous_users` 35; `upload_prefs` 0.
* **Размеры:** `document_chunks` **760 MB** (heap 87 MB, индексы 389 MB, основной потребитель — HNSW `ix_chunks_embedding`); `materials` 61 MB (heap 1.9 MB, индексы 19 MB); `teacher_reviews` 4.2 MB; `teachers` 3.3 MB. Индексы `materials`: 13 шт., GIN `search_tsv`, trgm по `title`/`teacher`; `document_chunks`: GIN `search_tsv`, HNSW `vector_cosine_ops`, btree `material_id`.
* **Внешние ключи:** 39 FK; каскады корректные (`document_chunks/material_files/material_phashes/votes → CASCADE`, `materials.{institute,subject,teacher}_id → SET NULL`, `scraped_items_queue.material_id → SET NULL`, `user_reports.material_id → SET NULL`); у `materials.uploader_hash`, `votes/threads/posts.author_hash` — `NO ACTION` (блокирует удаление `anonymous_users`, не критично).
* **CHECK:** `materials.moderation_status ∈ {pending,approved,rejected}`, `status ∈ {processing,ready,failed}`, `heal_retry_count 0..3`, `markup_quality ∈ {clean,dirty,unknown}`; `user_reports.status/kind` валидны.
* **Консистентность:** `rejected` с висячими `material_files`/`document_chunks` — **0/0**; `approved` без файлов — **0**; MinIO `autonomous_maintenance --only storage --dry-run`: объектов **1624** (01:20), сирот **0**, `orphan_bytes=0`, `deleted=0` (после создания 1699 файлов 1625 — расхождение ожидаемое); `approved` без чанков — **25** (19 фото без OCR и без Vision-маркера, 6 `.doc`/неподдерживаемых).
* **Дубликаты:** по `file_hash` — 0; по `phash` (точные) — 0; по `title` — generic-дубли («Конспект [Фото]» ×226 и т.п.); **дубликаты `document_chunks`** — 16 материалов (P2-1). `material_phashes` покрывает 222 из 766 approved-медиа.
* **Медленные запросы (`EXPLAIN ANALYZE`):** FTS по чанкам (`search_tsv @@ websearch_to_tsquery('russian','физика')`) — Bitmap Index Scan `ix_chunks_search_tsv`, **30.8 ms** (6193 строки); FTS по `materials` — 40.8 ms; гибридный `/search/ai` `_CHUNK_SQL_NO_SCOPE` — **67 ms** warm (Seq Scan 54k чанков, ~10k buffers), холодный/CTE-вариант — до **1480 ms**; с фильтром `institute_id=1` — Nested Loop 0.2 ms. PostgreSQL: `shared_buffers=128MB`, `work_mem=4MB`, `maintenance_work_mem=64MB`, `effective_cache_size=4GB`, `random_page_cost=4`, cache hit **88.8%**, `temp_files=3` (46 MB), rollback/commit 2071/9452 (18%).
* **Прочее:** `materials.search_tsv IS NULL` — 0; долгих/`idle in transaction` сессий нет; deadlocks 0.

---

### 4.2. Качество данных (что именно чистить)

| Проблема | Кол-во | Примеры / детали | План |
|---|---|---|---|
| Мемы/логотипы/реклама в `approved` (вердикт Vision «не учебный материал») | **17** | 1079, 1093, 1140, 1414 (Clash Royale), 1420, 1588, 1613, 1077, 1383, … | Немедленно `rejected` + чистка файлов/чанков; расширить селектор (P0-3) |
| `approved` фото/сканы без Vision-аудита | **465** | 813 (Clash Royale-спам в заголовке), 1074, 1340, 1559, … | Добор через `run_vision_audit` (лимит 300/сутки, остаток 148); затем чистка мусора |
| `approved` медиа с `[Vision:`, но scraper-заголовком | **296 из 301** | 1076 `Документ [Скан]` ↔ Vision «Чертёж детали Е…», 1089, 1091, 1095… | Бэкфилл/репроцесс с приоритетом Vision (Этап 1 уже умеет) |
| ПДн в `anonymous-source` title/teacher | **6+ title** (`410–413`, `430`, `432`: Esmedlyaev/Lyabina, `KP Lyabina 409B`), **53** непустых неподтверждённых `teacher` | «ЛЯМБДА», «[не указано]», «Отсутствует», «Федорова Дамиян» | `sanitize_title`, очистить `teacher` (только `verify_author`), пересчёт `search_tsv`; расширить `maintenance.pii` |
| Дубликаты `document_chunks` | 16 материалов (~2 585 лишних строк: 809→1998, 493→446, 1186→78, 7→56…) | RAG-дубли, раздутый HNSW | `DELETE` дублей + vacuum/reindex HNSW |
| Мусорные/чат-заголовки | >10 | 1340, 1379, 1447, 1559, 1576, 1638, 1663, 1667, 1686, 1689 | `is_noisy_title`/Vision-приоритет (частично уже), переаудит |
| `approved` без чанков | 25 | 19 фото без OCR + 6 `.doc`/неподдерживаемых | После Vision-аудита отсеять мусор; `.doc` оставить с пометкой |
| Дыры дерева | subject_id NULL **529**, institute_id NULL **747**, teacher_id NULL **1580**, discipline пуст **764**, teacher пуст **1562** | `subject_id` без discipline 285, discipline без subject_id 50 | Ночной `run_tree`/LLM-автохил с бюджетом; бэкфилл discipline по `subjects.canonical_name` |
| Форумы/отзывы | форум пуст; 5 `user_reports` закрыты; `teacher_reviews` 5 e-mail-артефактов | — | Санитайз `raw_text`, лимиты форума (P1-4) |
| Очередь `scraped_items_queue` | 5 approved без `material_id` | 1622, 1563, 1562, 1359, 1354 | Разобрать duplicate/staging путь, связать или закрыть |

**PII-скан (факт):** в `title/description/filename` approved-материалов e-mail/`t.me`/`vk.com`/`github.com` — **0** (1 `http://gnu.org` в описании 24 — лицензия GNU; 1 «телефон»-regex — ложное срабатывание); в `document_chunks` e-mail/`t.me`/`vk.com`/`github.com` — **0**, «телефоны» 3624 — ложные (числа/код); в `teacher_reviews` — 5 сайтовых e-mail-артефактов (не студенты). Основные реальные ПДн — латинские фамилии/шифр группы в `anonymous-source` title (P1-5) и неподтверждённые `teacher`.

### 4.3. Поиск/RAG/изоляция (факт)

* Карантин изолирован в HTTP-ручках (`test_moderation_isolation` 17/17; `tree.py`/`stats.py`/`teachers.py` фильтруют `approved`; `download_file`/`get_material` — 404 для не-approved; `search` — `Material.moderation_status=='approved'`).
* `/search/ai`: rate-limit `10/час cookie, 60/час IP, 300/сутки` (Redis + memory fallback), кэш Redis `ai_answer:v5:...` TTL 24ч с версией библиотеки/досье/профиля; пустой контекст → заглушка без LLM; реранкер + порог `0.30`; `AI_DEBUG_CONTEXT=false`. Проблемы: кандидатный пул без фильтра approved (P1-6), тяжёлый SQL (P2-5), prompt injection без guard (P3).
* `/search`: FTS `to_tsquery` из очищенных слов с `:*`, LIKE-экранирование фильтров; `or_` для нескольких фильтров (P3), нет лимитера (P1-4).

---

## 5. Аудит архитектуры, структуры и безопасности

### 5.1. Безопасность

| Область | Состояние | Вердикт |
|---|---|---|
| Авторизация админ-ручек | `require_admin` fail-closed (без токена 403), `ADMIN_API_TOKEN` задан (bool=True); все `/scraper/*`, `PATCH /materials/{id}`, `/moderation/*`, `/reports` (GET/PATCH), `PATCH /teachers/{id}` — с require_admin; `/internal/*` — `X-Ingest-Token` fail-closed, токен задан; `/internal/ugc/*`, upload-prefs internal — `X-Bot-Token` (fallback на `SCRAPER_INGEST_TOKEN`, `BOT_INGEST_TOKEN` не задан) | ok, см. P0-1, P2-9 |
| Карантин/публикация | `pending`/`rejected` скрыты в каталоге, карточке (404), download (404), поиске, дереве, статистике, голосах/избранном; `test_moderation_isolation` 17/17 | ✅ |
| Загрузки/парсеры | UGC: magic bytes, ZIP/image-бомбы (`ugc_validation`), лимиты 100 МБ, EXIF-очистка, PDF OCR постранично ≤25 стр.; `.docx` через `zipfile` без `extractall`; `tg_cloud_download` — whitelist хостов (Я.Диск/Google/GitHub), лимит Content-Length | ✅ (кроме P0-1) |
| Инъекции | SQL — параметризованные запросы/SQLAlchemy, LIKE-экранирование, `tsquery` из очищенных слов; XSS — React без `dangerouslySetInnerHTML`, HTML в боте `html.escape`; `eval`/`pickle`/`os.system`/`subprocess` нет | ✅ |
| Prompt injection / LLM | контекст + вопрос в одном user-сообщении без guard; правило «отвечай из своих знаний»; ключ API не логируется, circuit-breaker; бюджет общий в Redis (`llm_budget:{day}:*`), файловый fallback у сервисов не общий (backend пишет в контейнерный `/app/.state`) | ⚠️ P3 |
| Секреты | `.env` не в git (`.gitignore`), в логах ключей нет; но дефолтные пароли БД/MinIO в compose/`.env.example` (P0-2); `TG_SESSION_STRING` в `.env` — допустимо, файл сессии gitignored | ⚠️ P0-2 |
| CORS/заголовки | CORS — `http://localhost:5173`, `allow_credentials=True`, методы/заголовки `*`; нет CSP/HSTS/X-Frame-Options/Referrer-Policy, нет reverse proxy | ⚠️ P1-7 |
| Rate limiting | `/search/ai` (10/час cookie, 60/час IP, 300/сутки), `POST /materials` (10/час, 30/час, 200/сутки), отчёты (5/час, 25/сутки), UGC (5/10мин, 20/сутки); **нет** на `/search`, `/threads*`, autocomplete, бот-поиск | ⚠️ P1-4 |
| ПДн/приватность | `mask_contacts` во всех материалах; строгий `sanitize_text`/`residual_pii` для `anonymous-source`; `verify_author` для ФИО преподавателей; `neutral_anonymous_filename`; НО исторические title/teacher `anonymous-source` содержат фамилии/группу (P1-5), 53 teacher без подтверждения | ❌ P1-5 |
| Публичные утечки | `/health/ready` — только статусы; `:9100` раскрывает провайдера/счётчики без авторизации (P0-2); `debug_context` выключен; ошибки MinIO → 404 | ⚠️ P0-2 |

### 5.2. Надёжность и архитектура

* **Потоки данных:** `scraper` (TG/GitHub/сайты/автохил/Vision-аудит) → `backend /internal/ingest` → MinIO + PostgreSQL + Celery (`bulk`); web/бот → `/ugc/materials` → `high`; `worker-bulk` (1 процесс, 2 CPU/3 GiB) — OCR/Vision/эмбеддинги; `worker` (high,celery) — живые загрузки; `backend` — API + реранкер/эмбеддинг-модели в памяти; `bot` — aiogram + опрос модерации/жалоб; `frontend` — Vite dev.
* **Гонки/согласованность:** `ingest` ставит задачу до commit (P1-2); `reprocess` ставит в `bulk` и сразу `processing`, `DELETE FROM document_chunks` + вставка батчами — при аварии чанки частичные (восстановится повторным reprocess); `autoheal`/`scraper` пишут `moderation_status`/`heal_retry_count` атомарными UPDATE (CHECK/LEAST ok); `.state` + `telegram.lock` защищают Telethon, `pipeline.lock` сериализует tick/full-sync.
* **Отказоустойчивость:** DeepSeek недоступен → `LLMUnavailable`, Vision `None` → `pending` (fail-closed), breaker 300 с; Redis недоступен → rate-limit in-memory, бюджет в файл (не общий), Celery-очередь — материал навсегда `processing` (P1-2); падение БД/MinIO — 503 `/health/ready`; при падении воркера — visibility timeout 1 ч (P1-1); Telegram-обрывы — предупреждения + `auto_recover.ps1` (P2-10); диск C: 287 GB free, staging 12K; RAM 4.4/7.6 GiB, OOM-лимиты частично.
* **Производительность:** backend держит 2 ML-модели (~520 MiB) + worker (~2 GiB) + worker-bulk (~1 GiB) = ~4.4 GiB; дублирующая загрузка моделей в backend/worker (общий том HF) — можно вынести реранк/эмбеддинги в отдельный сервис; N+1 точечно не найдено (`selectinload`), но `GET /materials/{id}` пишет views/commit; `_CHUNK_SQL` seq scan (P2-5); `storage.get_object` блокирует loop (P2-4); `materials_version()` — `count(*)+max(updated_at)` на каждый `/search/ai` (приемлемо), кэш 24ч.
* **Архитектурные риски:** стартовый full-sync блокирует планировщик (P1-3); Vision-аудит ограничен 300/сутки и не видит `[Vision:` (P0-3/P2-2); `uploader_kind='scraper'` только у новых материалов (старые 1021 без kind).

---

### 5.3. Telegram-бот и фронтенд

* **Бот (`backend/app/bot.py`):** админ-команды (`/add_tg`, `/add_github`, `/add_site`, `/reports`, `/mod`) проверяют `TG_ADMIN_CHAT_ID`; UGC-загрузка идёт через `/internal/ugc/materials` с `X-Bot-Token`; альбомы склеиваются по `media_group_id`, фото → детерминированный PDF; лимит 20 МБ Telegram → ссылка на веб-форму; HTML-экранирование ответов; ошибки API логируются. Найдено: нет троттлинга поиска; `process_type` игнорирует результат `_send_ugc`; FSM-фильтры ловят только текст (P3); `_SEEN_REPORT_IDS` в памяти (после рестарта первый проход «молчит» — допустимо); `BOT_INGEST_TOKEN` WARNING.
* **Фронтенд (`frontend/src`, 13 страниц):** `npm run build` (`tsc && vite build`) — **OK**, `dist` 370.78 kB JS / 106.89 kB gzip, 40.16 kB CSS; API-клиент `request<T>()` с `credentials: include`, строгим `res.ok`/`ApiError`; загрузка идёт через `/ugc/materials`; XSS-опасных вставок нет; мобильная вёрстка/фильтры из прошлых фаз; **но** в проде крутится dev-сервер Vite (P1-7), `npm audit` 4 уязвимости (2 high), нет e2e-тестов фронта.
* **Контракты API:** типы `api.ts` синхронизированы с `schemas.py`; при `pending`/404 фронт показывает «Материал не найден»; `429` с `Retry-After` обрабатывается.
* **Форум:** страницы `ForumPage`/`CreateThreadPage`/`ThreadPage` есть, но в БД 0 веток — функционал не наполнен и не защищён лимитами (P1-4).

### 5.4. Инфраструктура и деплой

* `docker-compose.yml` — dev-конфиг: `--reload`, Vite dev, все порты на 0.0.0.0, дефолтные пароли (P0-2, P1-7); `docker-compose.override.yml` (restart/healthcheck) **не в git**; `Dockerfile.db`/`backend/Dockerfile`/`scraper/Dockerfile` без `USER` (root), без multi-stage/оптимизации (backend образ с torch + tesseract ~4.4 GB); нет nginx/Caddy/TLS, нет CI/CD (`.github`/`.gitlab-ci` отсутствуют).
* Бэкапы: автоматических `pg_dump`/реплики MinIO **нет** (только ручная процедура для HF-кэша в `docs/01_ARCHITECTURE.md §4`); при потере тома `pgdata`/`miniodata` данные не восстановить.
* Мониторинг/алерты: `/health`, `/health/ready`, `:9100` health scraper (без авторизации), логи Docker без ротации (`json-file` без лимитов); нет Prometheus/Grafana/Sentry/алертов о падении контейнеров/бюджета/очереди.
* Диск/ресурсы: Docker build cache 7.05 GB, local volumes 6.15 GB (2.16 GB reclaimable), образы 4.42 GB; C: 287 GB free. Лимиты RAM заданы только `worker-bulk` (3g), `scraper` (1536m), `tg_collector` (384m); логи Docker не ограничены.
* Внешние зависимости: Telegram (нестабилен), DeepSeek API (один провайдер, брейкер/бюджет); GitHub token не задан (лимит 60 req/h на публичный API в логах? не критично).
* Локальные Windows-костыли `auto_recover.ps1`/`run_auto_recover.vbs` не в репозитории — при переносе на Linux-сервер пропадут.

---

## 6. Пошаговая дорожная карта до идеального релиза

### 6.1. До публичного запуска (блокеры — 0–3 дня)

1. **Закрыть `POST /materials`** (P0-1): удалить роут или перевести на `ingest_ugc` (`pending`, валидация, ПДн, дедуп), прогнать backend-тесты; проверить, что фронт/бот/внешние клиенты не используют его.
2. **Сетевая изоляция и секреты** (P0-2): в прод-compose убрать `ports` у `db/redis/minio/frontend/scraper-health` (только internal network + `127.0.0.1` для отладки), сменить `POSTGRES_*`, `MINIO_ROOT_*`, `DATABASE_URL`, `MINIO_*` в `.env`, закрыть 9100/5173; оставить наружу только reverse proxy (Caddy/Nginx, TLS, security headers).
3. **Контент-зачистка Vision** (P0-3): 17 мемов/рекламы/логотипов перевести в `rejected` (+удалить объекты MinIO/чанки) через скрипт/админку; расширить `VISION_AUDIT_CANDIDATES_SQL` (в т.ч. переаудит `approved` с `[Vision:` и признаками мусора, и 296 медиа со scraper-заголовками); запускать `run_vision_audit` порциями по остатку квоты (сегодня доступно 148 вызовов, завтра +300).
4. **P1-блокеры надёжности:** `visibility_timeout` + watchdog `processing` (P1-1); коммит БД до постановки Celery/обработка ошибки Redis (P1-2); разблокировать планировщик от стартового sync (P1-3); лимиты/rate-limit форума, `/search`, бота (P1-4); PII-зачистка `anonymous-source` title/teacher (P1-5); фильтр `approved` в CTE `/search/ai` (P1-6); prod-режим backend/frontend и HTTPS (P1-7).
5. **Проверка:** `pytest tests` (scraper 415), все backend-тесты, `npm run build`, smoke `/openapi.json`, `/health/ready`, `test_moderation_isolation`, сценарии бота (поиск/загрузка/жалоба/модерация), `run_vision_audit(limit=2)` вживую.

### 6.2. Сразу после запуска (1–2 недели)

1. **База/поиск:** дедупликация `document_chunks` (SQL + reindex HNSW), `VACUUM (ANALYZE)`, поднять `shared_buffers`/`work_mem`/`random_page_cost`, переписать гибридный SQL `/search/ai` через top-20 ID, замерить p95 latency/latency recall, `hnsw.ef_search`; убрать неиспользуемые индексы (P3).
2. **Vision/качество:** бэкфилл 296 заголовков из Vision (репроцесс по расписанию), дочистка 465 фото/сканов (квота 300/сутки), разбор ложных отказов PDF-обложек (проверка 2–3 страниц), отсев чат-заголовков (`is_noisy_title`).
3. **Надёжность scraper:** не блокировать tick стартовым sync, сохранять этапы `full_sync`, ограничить первичную TG-докачку/бэкофф таймаутов, дедуп до скачивания (Telegram `file_reference`/sha), мониторить длительность `sync-tg-mai`; перенести auto-recover в compose/healthcheck.
4. **Бот/фронтенд:** троттлинг поиска, возврат результата UGC в боте, FSM-устойчивость, лимиты форума; e2e/смоук-тесты фронта; `npm audit fix`.
5. **Безопасность:** `BOT_INGEST_TOKEN` отдельный, `USER` в Dockerfile, read-only rootfs, capabilities; blocklist private IP для `/add_site`; system-guard против prompt injection в `/search/ai`; санитайз `teacher_reviews`.

### 6.3. Продакшен-уровень (1–2 месяца)

1. **Инфраструктура:** отдельный прод-compose (без `--reload`/dev Vite), multi-stage образы, Caddy/Nginx TLS + HTTP/2, gzip/brotli, статика фронта, healthchecks/restart для всех сервисов, лимиты CPU/RAM, ротация логов (json-file 10m×3 или Loki/ELK).
2. **Данные:** автоматические бэкапы `pg_dump`/WAL-архив + minio `mc mirror`/версионирование с проверкой восстановления; регламент ретенции; мониторинг размера БД/индекса/очередей.
3. **Наблюдаемость:** Prometheus/Grafana/Sentry (или Uptime Kuma + Telegram-алерты), метрики: очередь `bulk/high`, `unacked`, время задач, Vision/LLM бюджет, ошибки API, RAM/CPU, latency `/search/ai`, `processing` > 15 мин, доля rejected/approved, размер staging/диска.
4. **Пайплайн:** CI (lint/typecheck/pytest/tests/brain build), защита веток, миграции Alembic в deploy, staging-стенд; зафиксировать `docker-compose.override.yml`/скрипты в git.
5. **Продукт/качество:** прогнать полный Vision-аудит до нуля pending-медиа, добить дерево предметов/преподавателей (ночной автохил), вычистить PII-хвосты, наполнить форум модерацией, расширить e2e-покрытие фронта и бота, нагрузочный тест поиска (k6/locust) и план масштабирования (реплика БД/отдельный search-сервис).

### 6.4. Критерии готовности (Definition of Done)

* `docker compose ps`: 9 контейнеров `Up`, `db`/`redis` healthy; логи без `ERROR/Traceback`.
* Нет `pending`/`processing` старше 15 минут; Vision-бэклог (approved-медиа без Vision) = 0; мемы/реклама/логотипы в `approved` = 0.
* PII-скан public-полей и чанков для `anonymous-source` = 0; все `teacher` у anonymous подтверждены `teacher_id` или пусты.
* `pytest` (scraper), все backend-тесты, `npm run build` — зелёные; `/health/ready` = 200; `429`-лимиты работают на `/search`, `/search/ai`, `/threads*`, UGC, жалобы, бота.
* Бэкапы БД+MinIO проверены восстановлением; алерты приходят в Telegram; `docker stats` в лимитах, нет утечек RAM (стабильно 8+ часов).
