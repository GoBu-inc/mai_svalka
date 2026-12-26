# Аудит 1A — Поток 1: Роутеры, схемы, конфиг и авторизация (API-*)


### [API-001] [P1] Нерабочий `await get_async_redis()` в `bot_state_repo.py` ломает `/internal/bot/state/{key}` (HTTP 500)
- **Категория:** Cross-module / Runtime crash (`async` vs `sync` Redis factory)
- **Локация:** `backend/app/routers/bot_state.py:L42-L77`, `backend/app/repositories/bot_state_repo.py:L11-L34`, `backend/app/redis_client.py:L42-L72`, `backend/app/bot_routers/storage.py:L67-L153`
- **Суть бага:** Функция `get_async_redis()` в `backend/app/redis_client.py:L42` является синхронной и возвращает готовый экземпляр `aioredis.Redis` (не coroutine). Однако во всех трёх функциях `bot_state_repo.py` (`get_state`, `set_state`, `delete_state`) вызывается `client = await get_async_redis()`. Это выбрасывает `TypeError: object Redis can't be used in 'await' expression`, который не перехватывается блоком `except RuntimeError` в `routers/bot_state.py`, приводя к HTTP 500 на любой запрос бота к `/internal/bot/state/{key}`. В результате `BackendHttpStorage` в `bot_routers/storage.py` деградирует в локальный `_LOCAL_FALLBACK` в RAM процесса и не сохраняет FSM-состояния и курсоры бота в Redis.
- **Доказательство / Воспроизведение (PoC):** `GET /internal/bot/state/test-key` (или `PUT /internal/bot/state/test-key` с валидным `X-Bot-Token`) -> `await get_async_redis()` -> `TypeError` (500 Internal Server Error).
- **Реальный риск:** Полный отказ персистентного FSM-хранилища и state-ключей Telegram-бота в Redis (`digest:last_sent_at`, `reports:seen_ids`, пользовательские FSM-диалоги теряются при перезапуске контейнера `bot` и дублируют уведомления).

### [API-002] [P1] Отсутствие валидации IP в `client_ip()` позволяет подменять ключ IP через `X-Forwarded-For` и засорять Redis/память
- **Категория:** Rate-limit bypass / Header spoofing / Memory & Redis key inflation
- **Локация:** `backend/app/services/rate_limit.py:L423-L468` (`_is_trusted_proxy`, `client_ip`), используется в `resolve_rate_limit_identity()` (`backend/app/services/tg_identity.py:L364-L426`) и всех rate-limited роутерах (`search.py`, `votes.py`, `threads.py`, `teachers.py`, `ugc.py`, `reports.py`, `autocomplete.py`, `auth.py`)
- **Суть бага:** Когда `request.client.host` входит в `TRUSTED_PROXIES` (например, Docker-сеть `172.16.0.0/12`), `client_ip()` перебирает `X-Forwarded-For` справа налево и возвращает первый элемент, для которого `_is_trusted_proxy(candidate)` вернул `False`. Поскольку `_is_trusted_proxy()` при `ValueError` в `ipaddress.ip_address(value)` возвращает `False`, любая произвольная не-IP строка (произвольной длины, с любыми символами вроде `:`, пробелов, префиксов) принимается за IP-адрес клиента без проверки `ipaddress.ip_address(...)` и без ограничения длины.
- **Доказательство / Воспроизведение (PoC):** При запросе через доверенный прокси, который пробрасывает или не перетирает клиентский заголовок (либо при локальном/внутрисетевом обращении с подменой XFF): `X-Forwarded-For: spoofed-<random>` -> `_is_trusted_proxy("spoofed-<random>") == False` -> `client_ip()` возвращает `"spoofed-<random>"`, формируя новый ключ `rl:{ns}:ip:spoofed-<random>:{hour}` в Redis / `_memory`.
- **Реальный риск:** При ошибке конфигурации прокси (или на путях, где XFF не заменяется полностью) возможен полный обход всех per-IP rate-лимитов (`/search`, `/search/ai`, `/materials/{id}/vote`, `/threads`, `/ugc/materials`, `/reports`, `/autocomplete`) и раздувание ключей в Redis (`noeviction`) / вытеснение кэша в LRU fallback.

### [API-003] [P1] Отсутствуют rate-limit и PoW на write-ручках профиля, избранного, `upload-prefs` и `/auth/telegram-webapp` (DoS БД и накрутка `anonymous_users`)
- **Категория:** Missing rate-limit / Missing PoW (`require_pow_for_anon`)
- **Локация:** `backend/app/routers/profile.py:L88-L217`, `backend/app/routers/autocomplete.py:L157-L185`, `backend/app/routers/auth.py:L49-L110`, `backend/app/routers/votes.py:L16-L49`
- **Суть бага:**
  1) Write-эндпоинты `PUT /me/profile`, `DELETE /me/profile`, `POST /me/favorites`, `DELETE /me/favorites/{entity_type}/{entity_id}`, `PUT /me/upload-prefs`, `DELETE /me/upload-prefs` и `POST /auth/telegram-webapp` не имеют ни rate-limiter, ни `Depends(require_pow_for_anon)` (при том что `POW_WRITE_ENABLED=true` в prod призван защищать анонимные операции записи от автоматического спама).
  2) В `POST /materials/{mid}/vote` (`votes.py:L16`) есть `vote_rate_limiter`, но отсутствует `Depends(require_pow_for_anon)`, что позволяет скриптам при сбросе cookie `anon_token` создавать до 60 мусорных записей `anonymous_users` в час с одного IP.
- **Доказательство / Воспроизведение (PoC):** Серия запросов `PUT /api/me/profile` (`{"institute_id": 1, "course": 1}`) или `POST /api/me/favorites` без cookie `anon_token` и без заголовка `X-Pow-Solution` вызывает `current_user()` -> `INSERT INTO anonymous_users` + `INSERT INTO anon_profiles`/`anon_favorites` на каждый запрос со статусом 200 без каких-либо ограничений частоты.
- **Реальный риск:** Засорение таблиц `anonymous_users`, `anon_profiles`, `anon_favorites`, `upload_prefs` и деградация PostgreSQL под флудом без прохождения PoW и rate-limit.

### [API-004] [P1] Несовместимость `SameSite` cookie `tg_verified` (`lax`) и `anon_token` (`none`) в Telegram Mini App
- **Категория:** Auth / Cookie policy mismatch
- **Локация:** `backend/app/routers/auth.py:L87-L108` (`auth_telegram_webapp`)
- **Суть бага:** После валидации `initData` для TMA при `is_https=True` cookie `anon_token` выставляется с `samesite="none"`, `secure=True` (чтобы передаваться внутри iframe/WebView Telegram, например `web.telegram.org`), однако подписанная cookie `tg_verified` в том же ответе выставляется с `samesite="lax"`.
- **Доказательство / Воспроизведение (PoC):** При открытии TMA в third-party iframe (Telegram Web) `POST /api/auth/telegram-webapp` выставляет `Set-Cookie: anon_token=...; SameSite=None; Secure` и `Set-Cookie: tg_verified=...; SameSite=Lax; Secure`. При последующих `POST`/`PUT` запросах (загрузка материала, отзыв, форум, жалоба) из iframe браузер блокирует отправку `tg_verified` (как SameSite=Lax в cross-site контексте), оставляя только `anon_token`.
- **Реальный риск:** `resolve_rate_limit_identity()` не видит `tg_verified` и понижает авторизованного TMA-пользователя до `anon_web`, из-за чего он получает HTTP 428 (`pow_required`) и лишается NAT-устойчивого множителя `×8` на общем IP.

### [API-005] [P2] Неэкранированные `LIKE`/`ILIKE`-маски в `/directory/departments` и `/directory/teachers` и отсутствие `max_length` на строковых query-параметрах
- **Категория:** Input validation / LIKE-wildcard injection
- **Локация:** `backend/app/routers/directory.py:L24-L43, L45-L75, L77-L116`, `backend/app/repositories/directory_repo.py:L26-L38, L126-L156`, `backend/app/routers/search.py:L28-L32`, `backend/app/routers/teachers.py:L67-L73`, `backend/app/routers/structure.py:L97, L100`, `backend/app/routers/tree.py:L57`
- **Суть бага:**
  1) В `directory_repo.py:list_departments` (`pattern = f"%{q.strip()}%"`) и `directory_repo.py:list_teachers_directory` (`pattern = f"%{q.strip()}%"`, `like(f"{norm}%")`, `ilike(f"%{norm}%")`) спецсимволы `%`, `_`, `\` не экранируются через `escape_like` и не передаётся `escape="\\"` (в отличие от `list_subjects` в том же файле).
  2) В `directory.py` (`q`, `department_code`), `search.py` (`discipline`, `type`, `institute`, `teacher`), `teachers.py` (`q`, `department_code`, `subject`), `structure.py` (`q`, `level`), `tree.py` (`q`) отсутствует `max_length` на `Query(...)`-параметрах.
- **Доказательство / Воспроизведение (PoC):** `GET /api/directory/teachers?q=%` или `GET /api/directory/departments?q=___` возвращает все записи вместо поиска буквальных символов `%`/`_`; передача `q` длиной 100 000 символов в `GET /api/teachers?q=...` передаёт огромную строку в `ILIKE`/`CASE`-выражения PostgreSQL.
- **Реальный риск:** Обход фильтрации маской поиска и излишняя нагрузка на БД при передаче сверхдлинных строк в `LIKE`/`ILIKE`.

### [API-006] [P2] Отсутствие rate-limit на тяжёлых публичных GET-ручках и отсутствие верхней границы `page`/`offset` (риск `OFFSET` DoS и `bigint out of range` 500)
- **Категория:** Missing rate-limit / Unbounded pagination (`page`, `offset`)
- **Локация:** `backend/app/routers/teachers.py:L66-L110`, `backend/app/routers/materials.py:L255-L315`, `backend/app/routers/search.py:L26-L36`, `backend/app/routers/tree.py:L54-L119, L178-L243`, `backend/app/routers/directory.py:L45-L116`, `backend/app/routers/threads.py:L55-L69`, `backend/app/routers/admin_ops.py:L43`, `backend/app/routers/admin_takedowns.py:L38`, `backend/app/routers/moderation.py:L59`
- **Суть бага:**
  1) Тяжёлые поисковые эндпоинты `GET /teachers` (`page_size` до 500, `count() OVER()`, multi-branch `ILIKE`), `GET /materials` (`page_size` до 100, `UNION` + `similarity()` + `ts_rank_cd()`), `GET /directory/teachers` (`limit` до 1000) не имеют rate-limiter (в отличие от `/search` и `/autocomplete`).
  2) В `GET /threads` и `GET /tree/institutes/{id}/subjects` нет пагинации (`limit`/`offset`) — отдаётся вся выборка целиком.
  3) Параметры `page: int = Query(default=1, ge=1)` (в `search.py`, `materials.py`, `teachers.py`, `tree.py`) и `offset: int = Query(default=0, ge=0)` (в `teachers.py`, `admin_ops.py`, `admin_takedowns.py`, `moderation.py`) не имеют верхней границы `le=...`.
- **Доказательство / Воспроизведение (PoC):** `GET /api/materials?page=1000000000000000000` -> `offset = (page - 1) * 20` превышает `int64` (`BIGINT`) в PostgreSQL -> `asyncpg.exceptions.DataError` / `OverflowError` (HTTP 500), либо `page=1000000` заставляет БД сканировать и отбрасывать миллионы строк.
- **Реальный риск:** Падение эндпоинтов с 500 при больших значениях `page`/`offset` и DoS БД на нелимитированных поисковых ручках.

### [API-007] [P2] NUL-байты (`\x00`) в path-параметре `/materials/download/{key:path}` и в `Form`/JSON-полях вызывают HTTP 500 (PostgreSQL UTF-8 0x00 DataError)
- **Категория:** Input sanitization gap (`\x00` null-byte)
- **Локация:** `backend/app/main.py:L113-L122` (`sanitize_nul_inputs`), `backend/app/routers/materials.py:L166-L197, L469-L488`, `backend/app/routers/ugc.py:L122-L135, L190-L203`, `backend/app/services/ugc_pipeline.py:L377-L382`, `backend/app/services/materials_service.py:L402-L406`, `backend/app/schemas_api.py:L364-L388`
- **Суть бага:** Middleware `sanitize_nul_inputs` в `main.py` удаляет `\x00`/`%00` только из `query_string`, но не из пути запроса (`path`) и не из тела `Form`/`JSON`:
  1) В `GET /materials/download/{key:path}` декодированный `%00` в пути попадает в `MaterialFile.storage_key == key` и вызывает `asyncpg DataError: invalid byte sequence for encoding "UTF8": 0x00` -> HTTP 500.
  2) В `POST /ugc/materials` и `POST /internal/ugc/materials` поля `discipline`, `institute`, `teacher` из `Form(...)` проходят `clean_placeholder(...)`, но не очищаются от `\x00` (в отличие от `title` и `description` в `ugc_pipeline.py:_clean_text`), а в `POST /materials` (`materials.py:L166`) не очищается ни одно `Form`-поле (`title`, `description`, `discipline`, `institute`, `teacher`).
  3) `TakedownHashCreateIn` и `MaterialTakedownIn` в `schemas_api.py` (а также `TmaAuthIn`, `UploadPrefsIn`, `BotStatePutIn`) наследуются от `BaseModel`, а не от `NulSafeModel` (в `admin_takedowns.py` приходится вручную вызывать `_strip_nul`).
- **Доказательство / Воспроизведение (PoC):** `GET /api/materials/download/test%00.pdf` -> HTTP 500 вместо 404; `POST /api/ugc/materials` с `Form` полем `discipline="Математика\x00"` -> HTTP 500 при `INSERT INTO materials`.
- **Реальный риск:** 500-ошибки в логах/мониторинге на тривиально конструируемых запросах с `%00` / `\x00`.

### [API-008] [P2] Обход per-token квоты `/search/ai` при отсутствии cookie `anon_token` и сжигание лимита до валидации `material_type`
- **Категория:** Rate-limit bypass / Check ordering
- **Локация:** `backend/app/routers/search.py:L119-L209`, `backend/app/services/rate_limit.py:L213-L223`
- **Суть бага:** В `ai_search` и `ai_search_stream` (`search.py:L132, L175`) вычисляется `rate_token = identity.subject_key if identity.is_verified_tg else request.cookies.get(ANON_COOKIE)`. Если клиент не передаёт cookie `anon_token`, `rate_token` равен `None`, и в `RateLimiter.check()` условие `if token:` не срабатывает. Таким образом per-token лимит (`ai_rate_per_token_hour = 10`) полностью обходится, оставляя пользователю per-IP лимит (`60/час`), что в 6 раз выше персонального лимита (и критично за общим NAT). Кроме того, проверка `ai_rate_limiter.check()` выполняется в роутере ДО валидации `material_type` внутри `ai_search_service._prepare_ai_request()`, что сжигает квоту на заведомо невалидный `400` запрос.
- **Доказательство / Воспроизведение (PoC):** `curl "http://localhost:8000/search/ai?q=закон+Ома"` без cookie `anon_token` пропускает ключ `rl:ai:tok:*` и позволяет сделать 60 запросов в час с одного IP вместо 10.
- **Реальный риск:** Ускоренный расход платной квоты DeepSeek (`live_calls`) без cookie.

### [API-009] [P2] `resolve_hmac_secret()` в `tg_identity.py` не fail-closed в `prod` и откатывается к захардкоженному `_DEV_HMAC_FALLBACK`
- **Категория:** Auth / Fail-open fallback secret
- **Локация:** `backend/app/services/tg_identity.py:L97-L125` (используется в `backend/app/routers/auth.py:L73`, `backend/app/auth.py:L115`, `backend/app/services/upload_prefs.py:L25`)
- **Суть бага:** В отличие от `resolve_strict_hmac_secret()` (`tg_identity.py:L155-L185`), функция `resolve_hmac_secret()` не проверяет `APP_ENV=prod|production`: если `ANON_TOKEN_HMAC_SECRET` не задан (или попал в `_INSECURE_HMAC_SECRETS`), в prod происходит тихий откат на `BOT_INGEST_TOKEN`, а при его отсутствии — на публичный захардкоженный секрет `_DEV_HMAC_FALLBACK = b"mai-svalka-dev-hmac-fallback"`.
- **Доказательство / Воспроизведение (PoC):** При запуске сервиса с пустым `ANON_TOKEN_HMAC_SECRET` `tg_anon_token(user_id)` генерируется предсказуемо с помощью `_DEV_HMAC_FALLBACK` (или `BOT_INGEST_TOKEN`), позволяя перебирать/вычислять `anon_token` любого Telegram-пользователя по его числовому `user_id`.
- **Реальный риск:** При мисконфигурации `.env` в prod возможен захват профилей, избранного и истории голосов пользователей Telegram/TMA вместо явного fail-closed отказа.

### [API-010] [P2] Несогласованность проверок токенов `require_admin` vs `is_admin_token` (отсутствие `.strip()` и дефолт-проверки)
- **Категория:** Auth / Token validation inconsistency
- **Локация:** `backend/app/deps.py:L34-L43, L67-L70`
- **Суть бага:** `is_admin_token()` нормализует `expected = (settings.admin_api_token or "").strip()`, тогда как `require_admin()` проверяет `expected = settings.admin_api_token` без `.strip()` и без проверки на пробельную/небезопасную строку. Если `ADMIN_API_TOKEN` в `.env` содержит пробелы (например `"   "` или ведущий/хвостовой пробел), `require_admin()` считает токен валидным (и при `"   "` пустит заголовок из одних пробелов), в то время как `is_admin_token()` вернёт `False` в `/metrics` и `GET /materials/{mid}`.
- **Доказательство / Воспроизведение (PoC):** При `ADMIN_API_TOKEN="   "` вызов `GET /admin/overview` с `X-Admin-Token:    ` пройдёт `require_admin()`, а `GET /metrics` с тем же заголовком отклонит запрос (`is_admin_token` вернёт `False`).
- **Реальный риск:** Рассинхронизация авторизации админских эндпоинтов и уязвимость к случайно пробельному/пустому значению `ADMIN_API_TOKEN`.

### [API-011] [P2] Буферизация до 10 МБ в RAM до проверки rate-limit в `POST /reports` и до 100 МБ целиком в RAM в `upgrade_material_original`
- **Категория:** Resource exhaustion / Check ordering
- **Локация:** `backend/app/routers/reports.py:L80-L176`, `backend/app/routers/ingest.py:L48-L60, L391`
- **Суть бага:**
  1) В `reports.py:create_report` парсинг `multipart/form-data` и чтение файла-вложения до `reports_max_attachment_mb` (10 МБ) в память (`bytearray` в `_read_upload`) происходят ДО проверки `report_rate_limiter.check(...)`. Пользователь с `verified_tg` (минует PoW) или при выключенном PoW может гонять по 10 МБ на каждый запрос сверх лимита до получения 429.
  2) В `ingest.py:upgrade_material_original` файл читается в память через `_read_upload_limited` (`bytearray` + `bytes`, до `MAX_UPLOAD_MB = 100 МБ`), вместо потокового `spool_upload_file`, используемого в `ingest_material` и `ugc.py`.
- **Доказательство / Воспроизведение (PoC):** Запрос `POST /api/reports` с вложением 10 МБ и заголовком/cookie `tg_verified` сначала аллоцирует ~20 МБ (буфер + `bytes`) и только потом получает `429 Too Many Requests`.
- **Реальный риск:** Лишнее давление на RAM (при лимите контейнера `backend` в 512 MiB в dev / 1 GiB в prod) при флуде вложениями или параллельных апгрейдах крупных файлов.

### [API-012] [P3] Расхождения схем, валидаций и контрактов (`MaterialListOut` vs TS `MaterialListItem`, `SubjectNodeOut`, `limit` в `refresh-missing`, `inline` PDF sniffing)
- **Категория:** Schema / Contract mismatch & Minor validation
- **Локация:**
  - `backend/app/schemas.py:L81-L98` vs `frontend/src/api/types.ts:L31-L48`
  - `backend/app/routers/tree.py:L67-L68` vs `backend/app/schemas_knowledge.py:L254-L266`
  - `backend/app/routers/materials.py:L418-L426`
  - `backend/app/routers/ingest.py:L443-L457`
  - `backend/app/routers/scraper_admin.py:L385-L386`
  - `backend/app/routers/admin_ops.py:L74`, `backend/app/routers/admin_takedowns.py:L118, L138`, `backend/app/routers/ingest.py:L368`, `backend/app/routers/reports.py:L259`
- **Суть бага:**
  1) В `frontend/src/api/types.ts:L33` у `MaterialListItem` объявлено обязательное поле `description: string | null`, но в `schemas.py:MaterialListOut` (`GET /materials`, `GET /search`) поле `description` отсутствует (приходит `undefined`).
  2) В `routers/tree.py:L68` (`list_institute_subjects`) в словарь строки `SubjectNodeOut` записывается `data["teaching_style"] = ...`, хотя ни SQL, ни `SubjectNodeOut` не имеют такого поля (мёртвый код, молча отбрасываемый Pydantic).
  3) В `routers/materials.py:L418-L426` при `inline=True` флаг `is_pdf` доверяет клиентскому `mime_type == "application/pdf"` без проверки magic bytes `%PDF-` (magic bytes проверяются только когда `not is_pdf and ext == "pdf"`). Хотя `X-Content-Type-Options: nosniff` и `Content-Type: application/pdf` предотвращают исполнение HTML/XSS, поддельный файл отдаётся с `Content-Disposition: inline`.
  4) В `routers/ingest.py:L445` `refresh_missing_applicability_endpoint` принимает `limit: int = Form(200)` без границ `ge=1, le=...` (возможны `limit <= 0` или миллионы).
  5) В `routers/scraper_admin.py:L386` `scraper_health` возвращает сырое `str(exc)` (внутренний URL/ошибки сети) вместо `type(exc).__name__` (хотя ручка закрыта `require_admin`).
  6) В `admin_ops.py`, `admin_takedowns.py`, `ingest.py`, `reports.py`, `materials.py`, `threads.py`, `teachers.py`, `tree.py`, `structure.py`, `votes.py` path-параметры ID (`mid`, `event_id`, `takedown_id`, `report_id`, `thread_id`, `teacher_id`, `file_id`, `page`, `group_id`, `subject_id`) не имеют `Path(..., ge=1)` (кроме `page` в `get_file_preview`, проверяемого вручную).
- **Доказательство / Воспроизведение (PoC):** `GET /api/materials` не содержит ключа `description` в элементах `items`; `POST /api/internal/applicability/refresh-missing` с `limit=99999999` принимается без 422.
- **Реальный риск:** Потенциальные runtime-несоответствия на фронтенде при обращении к `item.description === null` и мелкие расхождения валидации параметров.
