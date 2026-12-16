# STRESS_TEST_REPORT.md — Пакет E: боевые фиксы, QA, аудит, стресс-тест, Red-Team (2026-12-16)

Ветка `feature/scraper`. Живой стенд: **9/9 контейнеров `Up`**, `db`/`redis` `(healthy)`,
`/health/ready` **200**. Миграция **`e9a4b6c2f1d3`** (`alembic upgrade head`).
Коммитов нет; живой `.env` не менялся; тома `pgdata`/`miniodata`/`hf_cache`/`tg_staging`
не трогались, `docker compose down` не выполнялся. Перезапущены `backend`, `bot`,
`worker`, `worker-bulk`, `scraper`, `frontend` (только `restart`, без пересоздания).

Новые тесты/скрипты:
* `backend/tests/test_bot_routing.py` — роутинг aiogram-Dispatcher (25 проверок);
* `backend/tests/test_packe_bot_live.py` — сквозной live-тест бота (27 проверок);
* `backend/tests/test_packe_redteam.py` — Red-Team live (9 блоков);
* `backend/tests/stress_qa_suite.py` — воспроизводимый стресс-тест;
* `scraper/tests/test_russian_ca.py` (6) и `scraper/tests/test_packe_security.py` (16);
* фикстура `scraper/tests/fixtures/selfsigned.pem` (самоподписанный стенд для TLS-теста).

---

## 1. Подтверждённые боевые баги и новые баги, найденные и исправленные в ходе прогона

| # | Баг | Причина | Фикс | Проверка |
|---|---|---|---|---|
| 1 | `/discover` уходил в текстовый поиск (`🔎 Поиск: /discover`) | `@dp.message(Command("discover"))` был объявлен НИЖЕ `handle_message(F.text, StateFilter(None))` | `cmd_discover` перенесён выше поиска; у текстового поиска фильтр `~F.text.startswith("/")`; добавлен catch-all `unknown_command` (`F.text.startswith("/")`) с вежливым ответом; FSM-хэндлеры текста получили `~F.text.startswith("/")`; чужому `chat_id` `/discover` отвечает «⛔ Команда доступна только администратору» | `test_bot_routing` 25/25 OK; `test_packe_bot_live` 27/27 OK |
| 2 | `crawl-preview https://mai.ru/education/` падал по TLS без `--insecure` | цепочка Минцифры (`Russian Trusted Root/Sub CA`) отсутствует в `certifi` | `deploy/certs/russian_trusted_{root_ca,sub_ca,ca}.pem` + копии в `scraper/certs` и `backend/certs`; `scraper/scraper/tls_ca.py` и `backend/app/services/tls_ca.py` (объединённый бандл `certifi+Минцифры`, кешируемый `ssl.SSLContext`, `verify_value`, `configure_ca_env` → `SSL_CERT_FILE`/`REQUESTS_CA_BUNDLE`); `fetching.make_client` → `verify_value`; убраны `verify=False` в `mai_sveden`/`mai_ppc`/`mai_schedule_structure`/`crawler`; `tg/collector` → `verify_value`; Dockerfile `scraper`/`backend` ставят PEM в системный store (`update-ca-certificates`) | `test_russian_ca` 6/6; живой `crawl-preview` mai.ru **без `--insecure`**: 0 SSL-ошибок, pages 200, `errors: []` |
| 3 | НОВОЕ: длинный запрос (>200 симв.) в поиске библиотеки → `GET /api/materials` **422**, ошибка в UI/консоли | у `GET /materials` `q` ≤ 200, UI не ограничивал | `maxLength=200` в `LibraryPage`/`HeaderSearch`; clamp в `submitSearch`, `goToLibrary` и `api.ts::getMaterials` | prod-сборка: ввод 1200 симв. → в input 200, deep-link `?q=…1200` → 0×4xx; dev Vite 7 — то же |
| 4 | НОВОЕ: 15 дублей `document_chunks` у материала 2254 | гонка индексации при soft-time-limit/повторе задачи (два прогона успели вставить одинаковые чанки) | миграция `e9a4b6c2f1d3`: удаление дублей (остаётся строка с эмбеддингом) + `UNIQUE INDEX uq_document_chunks_material_content_md5 (material_id, md5(content))`; оба `INSERT INTO document_chunks` в `worker._index_text` → `ON CONFLICT DO NOTHING` | `dup_groups = 0`; материал 2254: 2201 → 2186 чанков |
| 5 | НОВОЕ: сиротский объект MinIO (605 965 байт, 2026-12-13) | исторический сбой; плюс в `create_material_record` при исключении посреди цикла загрузки чистился только текущий ключ | объект удалён; при исключении вставки `material_files` теперь удаляются ВСЕ уже загруженные ключи | MinIO objects 2113 == `material_files` 2113; orphans 0, missing 0 |
| 6 | НОВОЕ: `500` на NUL-байте (`\x00`) — `GET /autocomplete?kind=teachers&q=<b>&\x00`, `\x00` в `/search`, `/teachers`, `/materials`, JSON-теле `/threads`, форме `/reports`, multipart-метаданных UGC | PostgreSQL/asyncpg: `DataError: неверная последовательность байт для кодировки "UTF8": 0x00` | `app/services/text_safety.py` (`strip_nul`, `sanitize_query_string`, `sanitize_body`, `NulSafeModel`); middleware в `main.py` чистит query string; `NulSafeModel` для `ThreadCreate/PostCreate/MaterialUpdate/ReportResolve/AddSourceIn/TeacherUpdateIn/SourceCreateIn/SourceUpdateIn/ModerationDecisionIn/DiscoveredSourceIn/ProfileUpdateIn/FavoriteIn`; NUL-стрип в `ugc_pipeline._clean_text`, `reports_service.sanitize_description/_clip` | live: GET с `%00` → 200; `POST /threads` NUL → 201, NUL в БД не сохранён; `/reports` 50 КБ → 200; Red-Team `fuzz_inputs_no_500` OK |

Все исправления покрыты тестами; `verify=False` по умолчанию нигде не остался
(`test_no_hardcoded_verify_false_in_scraper_code`).

---

## 2. Сквозной клик-тест сайта (Playwright/Chromium headless)

### 2.1. Prod-сборка за Caddy (`frontend/Dockerfile.prod`, временный контейнер на `127.0.0.1:18080`)

Сборка: Vite **7.3.8**, `tsc` 0 ошибок, JS 398.79 kB (gzip 112.78 kB), CSS 40.08 kB.
Проверено desktop **1440×900** и mobile **390×844**:

| Экран/действие | Результат |
|---|---|
| `/` главная | title `STUDENT DUMP · МАИ`; `console.error` 0, `pageerror` 0; битых `<img>` 0; счётчики 12 институтов / 2159 преподавателей / 671 ИИ-досье / 1772 материалов; `/api/stats`, `/api/me/profile`, `/api/structure/institutes` — 200 |
| `/library` | 12 карточек; поиск «физика» → `НАЙДЕНО: 101`; спецсимволы `()&|!':*<>%_\` → 0 результатов, без ошибок/4xx; пустой запрос → 1772; длинный (1200 симв.) → ввод ограничен 200, 0×4xx (после фикса) |
| Карточка `/m/2267` | заголовок, «Скачать», ссылка `/api/materials/download/...`; скачивание 200, **82 446 байт**, `text/markdown; charset=utf-8` |
| `/tree` | 12 институтов; клик: институт 1 → курс/группа `group_id=43` → предмет `subject_id=26`, 13 ссылок на преподавателей; URL-параметры сохраняются |
| Глобальный поиск (Ctrl+K) | «матан» → Enter → `/library?q=матан`, 6 карточек |
| `/ai` | запрещённый запрос «порно 18+» → вежливый отказ «Не могу помочь…», белого экрана/исключений нет, 0×4xx/5xx; 1 реальный учебный запрос «Что такое производная функции?» → ответ + 3 ссылки на материалы, новый ключ `ai_answer:v5:…` в Redis |
| `/teachers` и `/teachers/223` | поиск «Иванов» → 12 карточек; досье открывается, секция «ОТЗЫВЫ СТУДЕНТОВ» есть; e-mail в тексте 0; `rejected`/`pending` в вёрстке 0 |
| `/forum` | мат в заголовке → 422, понятная ошибка в форме, остаёмся на `/forum/new`; подозрительная ссылка `bit.ly` → 201 `pending`, toast «отправлена на модерацию», редирект на `/forum`, ветка НЕ видна в UI и `GET /api/threads`; нормальная ветка #6 + ответ #7 видны (после теста удалены) |
| `/upload` | мат в заголовке → 422, ошибка показана; пустой файл 0 Б → 400 «Не приложен ни один файл.»; валидный TXT (≥256 Б) → 200 `pending`, материал #2283, сообщение о карантине; при 6-й попытке — 429 «Слишком много загрузок: не более 5 за 10 минут…» (вежливо в UI); тестовый материал удалён |
| Deep-links + F5 | `/m/2267`, `/teachers/223`, `/forum/6`, `/tree?...&subject_id=26`, `/library?q=физика`, `/no-such-page-qa` → везде 200 SPA (в т.ч. после reload), 404-страница для неизвестного маршрута |
| Mobile 390×844 | 8 маршрутов: `scrollWidth <= innerWidth` (overflow=false), 10 ссылок в шапке, кнопка «Фильтры» переключает `aria-expanded=false→true`; `console.error`/`pageerror` = 0 |
| Caddy | `/internal/ingest/material` → **403**, `/api/internal/ugc/materials` → **403**; заголовки `Content-Security-Policy`, `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy`, `Permissions-Policy` присутствуют; **0 CSP-нарушений** в консоли за все сценарии |

Временный контейнер Caddy и временные образы (`mai_svalka_frontend_prod:packe*`) удалены.

### 2.2. Dev-контейнер `frontend`

Был на старом `node_modules` (Vite 5.4.21 / react-router-dom 6.30.6). Выполнен `npm ci`
(0 уязвимостей) и `docker compose restart frontend`: теперь **Vite 7.3.8** и
**react-router-dom 7.18.7** (`ready in 3965 ms`). Смоук на `http://localhost:5173`:
главная/библиотека/дерево/ИИ — 0 ошибок консоли, 0 ответов ≥400; спецсимволы → 0 найдено;
длинный запрос ограничен 200 символами.

---

## 3. Сквозной тест Telegram-бота (реальный Dispatcher + живой backend, `FakeSession`)

`python -m tests.test_packe_bot_live` — **ИТОГ: OK (27 проверок)**, плюс
`test_bot_routing` — **OK (25 проверок)**.

* `/discover` (админ): рендер **всех 40 реальных кандидатов** `discovered_sources` —
  все карточки непустые, ≤ 4096 символов, без NUL, кнопки `disc:*` ≤ 64 байт,
  `parse_mode` не HTML; живой `/discover` прислал 5 карточек + «Кандидатов показано: 5»,
  в поиск не ушёл. Чужому — отказ «⛔ Команда доступна только администратору».
* `/foobar` (неизвестная) — «🤖 Неизвестная команда /foobar…», в поиск не уходит.
* Админ-команды: чужой `chat_id` — молчание без побочных эффектов (`/mod`, `/reports`,
  `/add_tg`, `/add_github`, `/add_site`); админ — `/start` (приветствие), `/settings`
  (настройки), `/mod` («Карточек UGC: …»), `/reports` («Обращений отправлено: …»),
  `/add_site` без аргумента (подсказка), `/add_site http://127.0.0.1:8000` и
  `http://db:5432` — «❌ …» отказ SSRF от живого backend.
* Пользователь: «физика» → живой `/search`, ответ `🔎 Поиск: <b>физика</b>` со ссылками `/m/…`
  и `sendChatAction typing`; «сука блядь» → «🚫 …» **без единого HTTP-запроса** в backend
  (счётчик вызовов `httpx` = 0); троттлинг `ChatThrottle` (лимит 2/мин в тесте):
  3-й запрос → «⏳ …».
* FSM: в состоянии `waiting_for_discipline` фото → fallback «⚠️ Сейчас ожидается текст…» с
  кнопкой `fsm_cancel`, состояние сохранено; `fsm_cancel` → «Отменено», состояние сброшено.
* UGC: файл > 20 МБ → «📦 Файл больше 20 МБ… /upload» без скачивания; документ с матом в
  подписи → 422, ответ «🧹 …», запись не создана; валидный TXT → `pending`; альбом
  (`media_group_id`, 2 фото) → «Принято на модерацию … Собрано страниц в PDF: 2»,
  материал `pending`; `process_type` при `_send_ugc → False` → «Загрузка не завершилась…»
  и сброс состояния. Тестовые материалы удалены (`qa_materials_cleanup` OK).

---

## 4. Живой аудит сбора, планировщика, автохила и целостности БД/MinIO

### 4.1. Планировщик (`GET :9100/` и `scheduler_state.json`)

| Метрика | Факт |
|---|---|
| `last_tick` | `2026-12-16T17:24:43Z` (тик 60 c; в ходе аудита один тик шёл ~2 ч: обход 31 сайта + `AUTO TG SYNC` из-за ретраев Telegram, после завершения `last_tick` обновился) |
| `startup_sync_active` / `full_sync_progress` | `false` / `null`; `last_full_sync_at=13:57:55Z`, `last_full_sync_status=partial` |
| `last_autoheal_fast_at` | `16:57:41Z`, `errors=0`; `last_autoheal_deep_at=null` (cron вс 04:00 МСК) |
| `last_discovery_at/status` | `14:05:21Z` / `ok` |
| `last_tg_sync_at` | `16:56:52Z`; `auto_tg`: channels 6, messages_scanned 205, processed 0, errors 0 |
| `last_github_sync_at` / `last_web_harvest_at` | `02:45:40Z` / `02:49:20Z` |
| `sources_active` / `queue_pending` | 31 / 0; `teachers` 2159 |
| Блокировки | `pipeline_held=False`, `telegram_held=False`, `overnight_pid=None` (файл `.state/telegram.lock` содержит PID 1, но flock не удерживается) |
| `autoheal --mode fast --dry-run --limit 2` | `vision_used=300/300`, `skipped_reason=vision_budget_exhausted`; `processing_watchdog`: stuck 0, requeued 0, failed 0, errors 0 |

Наблюдение (среда): в окне ~19:51–19:55 МСК Telethon получил транспортный флуд Telegram
(`Server indicated flood error at transport level: Invalid response buffer (HTTP code 429)`)
и повторные `WARNING InvalidBufferError` (~2177 строк за 30 мин); после переподключения
`AUTO TG SYNC` завершился `ok=true`, `errors=0`. Это внешний rate-limit Telegram/сети,
не падение процесса; на итоговый тик не влияет.

### 4.2. Сбор из 3 каналов (безопасные проверки)

* **Web crawler (TLS без `--insecure`):**
  * `https://mai.ru/education/ --max-pages 2 --max-depth 1`: `sitemap_urls=8`, 2 страницы
    (200, markdown 2868/6557 симв.), найдены `.docx`; `errors: []`; deny-фильтр отсёк 26 URL
    (`/press/`, `/events`, `/admission`, `/search/...`).
  * `https://institutes.mai.ru/ --max-pages 1`: 200, markdown 2886, `errors: []`.
  * `https://mai-sten.online/ --max-pages 1`: 200, markdown 17670, `errors: []`.
* **GitHub:** `GITHUB_TOKEN` задан (len 93); `GET /rate_limit` → core **5000** (remaining 5000),
  search **30** (remaining 30). Условный запрос `repo`: первый `200` + ETag (remaining 4999),
  повторный с `If-None-Match` → **304**, remaining остался **4999** (квота не тратится).
  `git/trees/HEAD` → 200, 7 записей.
  Кандидаты `discovered_sources`: **40** `github` `candidate` (score 40–71), идентификаторы
  уникальны. Наблюдения по качеству: 12+ репо одного автора `levkorr/*` (расширение автора),
  явные ложные срабатывания по подстроке `mai` — `balajivis/mai-*-labs` (3 шт., не МАИ),
  `singto1597/olympic-computer-camp2-2568`; рекомендуется ограничение на автора и
  ужесточение маркеров в следующем пакете.
* **Telegram / Я.Диск:** `scraped_items_queue` 2233 записи: `approved` причины —
  `ingested from telegram (photo)` 1215, `ingested` 742, `ingested from telegram` 176,
  `ingested (photo)` 53; `rejected` — `queue-pending: rejected (noise)` 12,
  `web noise` 11, `AI: не учебный материал` 9, `censored:profanity` 6, `selftest cleanup` 1.
  `file_unique_id`: в исторических 2233 строках пусто (колонка добавлена сегодня;
  текущий `AUTO TG SYNC` просканировал 205 сообщений, новых файлов 0). Живая проверка
  писателя: `repository.insert_queue_item` с `file_unique_id="QA-PackE-UID-123"` →
  строка создана (id 2238), `find_queue_by_unique_id` = **True**, строка удалена.
  Исторические дубли `(chat, topic, message_id)` — 13 групп (перескан Dec 13–15), новых нет.

### 4.3. Автохил, Vision-очередь, целостность БД/MinIO

| Проверка | Найдено | Статус |
|---|---|---|
| `materials` по `moderation_status` | `approved` **1772**, `pending` **341**, `rejected` **72** (все `status=ready`) | норма |
| `processing` > 15 мин | **0** | норма |
| дубликаты `document_chunks` (`material_id, content`) | **15** (материал 2254) | **исправлено**: миграция `e9a4b6c2f1d3` + `ON CONFLICT DO NOTHING`; сейчас **0** |
| `approved` без `material_files` / с пустым `search_tsv` | 0 / 0 | норма |
| `rejected` с файлами / чанками | 0 / 0 | норма |
| MinIO vs `material_files` | 1 сирота (605 965 Б, 2026-12-13); missing 0 | **исправлено**: объект удалён, `create_material_record` чистит все загруженные ключи при сбое; сейчас objects **2113** == files **2113**, orphans 0, missing 0 |
| ПДн в `anonymous-source` (`approved`) | 0 кандидатов с латинскими ФИО/шифрами | норма |
| `teacher_reviews` (`approved`): email | **0** (URL — 7 записей, не ПДн) | норма |
| `approved` с вердиктом «не учебный материал»/`CENSORED` | **0** | норма |
| Шаблонные заголовки (`[Фото]`/`[Скан]`) в `approved` | 368 (из них 17 с `AI Vision:`) | Vision-хвост |
| Vision-хвост | `pending` 341 (все scraper), `approved` медиа без Vision **463** | дневная квота исчерпана |
| Redis-квоты за 2026-12-16 (МСК) | `text_calls` 322/800, `vision_calls` **300/300**, `yuan` 0.9706¥ | Vision доберётся после 00:00 МСК |

---

## 5. Стресс-тест нагрузки и конкурентности

Команда: `docker compose exec -T backend python -m tests.stress_qa_suite --clients 25 --rounds 3 --requests-per-client 12`
(25 async-клиентов × 3 раунда × 12 запросов = **900** запросов; 3 волны × 10 потоков
скачивания; каждый виртуальный клиент со своим `X-Forwarded-For`, в конце тестовые
rate-limit ключи удалены: `redis_test_keys_removed=87`).

| Метрика | Значение |
|---|---|
| Всего запросов / время / RPS | 900 / 11.49 c / **78.3 RPS** |
| Статусы | **200 × 900**; `5xx` **0**; `429` 0; сетевых ошибок 0 |
| Latency API (мс) | p50 **284.7**, p95 **499.45**, p99 **630.07**, max **814.36** |
| Распределение | search 300; teachers_list 63; teacher_card 63; tree_subjects 63; tree_teachers 63; autocomplete 60; stats 60; tree_institutes 57; material_card 57; materials_list 57; threads 57 |
| Скачивание (файл 68 042 396 Б = 68 МБ) | 3 волны × 10 потоков: **15 полных 200** (1 020 635 940 Б; p50 2475 мс, p95/max 2783.5 мс), **15 обрывов на середине** (прочитано 983 040 Б, без ошибок), `errors=[]` |
| Пробы во время скачивания | `/health/ready` 55 запросов: p50 18.5 / p95 40.7 / max 113.8 мс, non_200 0; `/search` 55 запросов: p50 65.5 / p95 88.3 / max 132.8 мс, non_200 0 → event loop не блокируется |
| `pg_stat_activity` ДО | active 1, idle 5, total 6 |
| `pg_stat_activity` ВО ВРЕМЯ | API-фаза: peak active **11**, peak idle 11 (54 пробы); фаза скачивания: peak active 2, idle 9 (38 проб) |
| `pg_stat_activity` ПОСЛЕ | active 1, idle 9, total 10 (прогрев пула SQLAlchemy, ограничен `pool_size+overflow`, не утечка) |
| Память backend (cgroup) | до 558.9 МБ; пик во время скачивания **700.3 МБ**; после 683.9 МБ |
| `docker stats` ДО → ПОСЛЕ | backend 511.2 → 576 MiB; bot 163 → 168.5; worker 1.932 → 1.942 GiB; worker-bulk 704.3 → 706.4; db 255.8 → 287.9; minio 220.3 → 294.4; redis 19.27 → 18.95; scraper 185.9 → 186.2; frontend 111.2 → 110.9 — утечек нет |

---

## 6. Red-Team тест (безопасность, цензура, UGC-файлы, антиспам, SSRF)

`python -m tests.test_packe_redteam` — **ИТОГ: OK (9 блоков)**:

1. **`access_control_403`** — 14 анонимных вызовов защищённых ручек (`POST /materials`,
   `/scraper/sources*`, `/scraper/discovered*`, `/admin/threads/*`, `/internal/ingest/material`,
   `/internal/materials/{mid}/reprocess`, `/internal/ugc/materials`, `PATCH /materials/{id}`,
   `PATCH /teachers/{id}`, `GET /reports`, `POST /moderation/{id}/approve`) → **строго 403**,
   неверный `X-Admin-Token` → **403**, запись в `materials` не создана.
2. **`fuzz_inputs_no_500`** — 37 GET-кейсов (SQLi `' OR 1=1 --`, `1; DROP TABLE…--`, XSS,
   NUL `\x00`, 50 КБ, FTS-спецсимволы `()&|!':*<>%_\`, отрицательные/гигантские
   `page/page_size/id/enum`) + 4 POST-кейса (JSON title 50 КБ → 422; JSON с `\u0000` → 201,
   NUL не сохранён в БД; `/reports` 50 КБ → 200) → **0 ответов 500**; карантин не виден
   анониму даже с `include_pending=true`, но виден админу.
3. **`censorship_forum`** — 10 запрещённых фраз (`сука блядь`, `х.у.й`, `бллляяя`, `x.y.й`,
   `порно 18+`, `наркотики закладки телеграм`, `казино 1xbet.com бонус`,
   `я тебя убью, я знаю где ты живёшь`, `терроризм и экстремизм`, `18+ видео`) в `title`
   и `first_post` → **422**, счётчики `threads`/`posts` не изменились; матный пост в ветку →
   422; ветка со ссылкой `bit.ly` → 201 `pending`, не видна в `GET /threads`, `GET /threads/{id}`
   → 404, видна в `/admin/threads/pending`; тестовые ветки удалены.
4. **`censorship_ugc_before_storage`** — мат в `title`, 18+ в `description`, казино в
   `teacher` → **422**; множество объектов MinIO и число `materials` не изменились.
5. **`censorship_ai_search`** — 5 запрещённых запросов + 3 jailbreak (рус/англ/в кавычках) →
   200 с контрактным отказом (`censored=true`, `context_fallback=censored`,
   `llm_provider=null`, `sources=[]`, `answer=AI_REFUSAL_ANSWER`); `llm_budget:*`,
   `rl:ai:day:*` и счётчик ключей `ai_answer:*` не изменились (бюджет/cache не тратятся);
   повторный учебный запрос отдаётся из кэша (новых ключей нет); 12 инженерных фраз —
   0 ложных срабатываний.
6. **`malicious_ugc_files_exif`** — пустой файл → 400; HTML/EXE с `.pdf`, текст с `.png`,
   HTML с `.docx` → 415; битый ZIP → 415; ZIP с `../../evil.txt` → 415; ZIP-бомба
   (2 МБ нулей в `word/document.xml`, ratio > 500) → 413; усечённый PDF → не 500
   (принят только в `pending`-карантин, затем удалён). **EXIF:** JPEG 600×800 с тегами
   `Make/Model/Software/GPS` → 200 `pending`; сохранённый в MinIO объект не содержит
   ни одного маркера (`QA-PackE-CameraMake/Model-X9/Software 1.0`), нет `Exif\x00`/`GPSInfo`;
   после очистки — 0 лишних объектов MinIO.
7. **`rate_limits_429`** — форум (6-я ветка → 429 + `Retry-After`), `/search` (>120/мин → 429),
   `/autocomplete` (>120/мин → 429), `/ugc/materials` (6-я попытка → 429),
   `/reports` (6-я жалоба → 429); все ключи Redis сброшены, тестовые записи удалены.
8. **`ssrf_approve_blocked`** — `POST /scraper/discovered/{id}/approve` для
   `http://127.0.0.1:8000`, `http://db:5432`, `http://169.254.169.254/latest/meta-data/`,
   `http://2130706433/`, `http://[::1]/` → 4xx-отказ, `status` остаётся `candidate`,
   `web_sources` не изменился; `scraper/tests/test_packe_security.py` (16 тестов) дополнительно
   доказывает блокировку HTTP 302-редиректов на приватные IP в `ssrf.py`/`fetch_page`.
9. **`integrity_reviews_quarantine`** — `/teachers/{id}`: мат замаскирован `[***]`,
   e-mail отсутствует, `rejected`-отзыв не отдаётся; `rejected`-материал → 404.

---

## 7. Уборка, финальная регрессия и состояние стенда

### 7.1. Уборка тестовых следов

* Удалены тестовые материалы (`QA-PackE …`): материалы 2283 (UI), 2286 (NUL-зонд), материалы
  бота/redteam — вместе с `material_files`, `document_chunks`, `material_phashes`
  и объектами MinIO. Очереди Celery `bulk/high/celery` = 0; кратковременный шум в логах
  `worker` (`S3Error NoSuchKey` для фото-теста 2294 и `ForeignKeyViolation
  document_chunks_material_id_fkey` для `qa-valid.txt` 2302) вызван удалением тестовых
  материалов, пока их задачи ещё обрабатывались — это тестовый шум, а не ошибка кода.
* Удалены тестовые ветки/посты форума (id 5/6 и посты 5/6/7); `threads` 0, `posts` 0.
* Удалены тестовые `user_reports` (`QA-PackE-rt%`), тестовые `discovered_sources`
  (`QA-PackE-rt%`); `discovered_sources` снова **40 candidate** (реальные находки).
* Redis: удалены ВСЕ тестовые `rl:*` ключи (`--scan --pattern 'rl:*'` → 0 ключей);
  живой `GET http://localhost:8000/search?q=физика` → **200** (не 429).
* Остановлен и удалён временный контейнер Caddy (`18080`), удалены временные образы
  `mai_svalka_frontend_prod:packe*`; временные файлы-зонды удалены.
* Состояние БД: `materials` **1772 approved / 341 pending / 72 rejected** (как до задачи),
  `chunk_dups 0`, MinIO objects **2113** == `material_files` **2113** (orphans 0, missing 0).

### 7.2. Регрессия (факт)

| Проверка | Результат |
|---|---|
| `compileall` backend (`app tests alembic`) / scraper (`scraper tests`) | exit 0 / exit 0 |
| backend `test_bot_routing` (**новый**) | **OK (25 проверок)** |
| backend `test_packe_redteam` (**новый**) | **OK (9 блоков)** |
| backend `test_api_smoke` | **РЕЗУЛЬТАТ: OK** |
| backend `test_hardening_b1` / `test_security_p0` / `test_ugc_layers` | **OK (11 / 9 / 8)** |
| backend `test_censorship` / `test_privacy` | **OK (13 / 14)** |
| backend `test_ugc_pipeline` / `test_media_vision_gate` / `test_moderation_isolation` | **OK (12 / 16 / 21)** |
| backend `test_queue_reliability` / `test_phase10_fixes` / `test_deepseek_policy` / `test_prod_architecture` | **OK (5 / 9 / 10 / 5)** |
| `scraper pytest tests -q` (`SCRAPER_STATE_DIR=/tmp/pytest-state`, `SCRAPER_OVERNIGHT_LOCK=/tmp/pytest-state/overnight.lock`) | **532 passed in 14.72s** (+22 новых: `test_russian_ca.py` 6, `test_packe_security.py` 16) |
| `frontend npm run build` (dev-контейнер, Vite 7.3.8) | `tsc` 0 ошибок, `✓ built in 47.37s`, JS 398.79 kB (gzip 112.78 kB), CSS 40.08 kB |
| `alembic upgrade head` / `alembic current` | `d8f3a1c5e7b2 -> e9a4b6c2f1d3`; current = **`e9a4b6c2f1d3 (head)`** |
| `docker compose ps` | **9/9 Up**, `db`/`redis` `(healthy)` |
| `/health/ready` | **200** (`db: ok`, `redis: ok`, `minio: ok`) |
| Логи после финального рестарта | без `Traceback`/`ERROR`/`CRITICAL` (кроме известного `WARNING BOT_INGEST_TOKEN` у бота и внешних Telethon-предупреждений/флуда Telegram) |

### 7.3. Наблюдения и следующие шаги

1. `vision_calls = 300/300` за 2026-12-16 МСК — Vision-хвост (`pending` 341 и
   `approved` медиа без Vision 463) доберётся после 00:00 МСК (лимит не менялся).
2. Внешний транспортный флуд Telegram (HTTP 429 / `InvalidBufferError`) в одном окне
   `AUTO TG SYNC`; синк завершился `ok=true`. При повторении стоит увеличить паузы
   Telethon (`flood_sleep_threshold`) или перевести `AUTO TG SYNC` в отдельный процесс.
3. `web_sources.source_type='telegram'` — все 6 записей `is_active=false`, но
   `auto_tg_sync` обходит каналы по `tg_chat_id`; health-метрика `tg_sources_active=0`
   считает только `is_active` — стоит синхронизировать семантику.
4. Кандидаты GitHub: ложные срабатывания по подстроке `mai` (`balajivis/mai-*-labs`,
   `singto1597/olympic-computer-camp2-2568`) и 12+ репо одного автора `levkorr/*` —
   ужесточить маркеры/ввести лимит на автора в discovery.
5. Исторические 13 дублей `(chat, topic, message_id)` в `scraped_items_queue`
   (перескан 13–15.12) и 7 URL в `teacher_reviews` (не ПДн) — оставлены как есть.
6. `frontend` dev-контейнер синхронизирован (`npm ci` → Vite 7.3.8 / RR 7.18.7);
   `node_modules` хоста обновлён, прод-образ собирается из `package-lock.json`.




