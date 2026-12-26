# INDEX — Сводный отчёт Аудита 3 (Telegram-бот, связка Backend/TMA, стресс-тест FSM/альбомов и продуктовый UX-аудит)

Дата проведения: **2026-12-26** · Среда: **strict read-only** (`backend/tests/**` прочитаны строго после 100% закрытия `00_FILE_COVERAGE.md`; отслеживаемые файлы проекта, БД, MinIO и Redis без тестового мусора).

---

## 1. Артефакты аудита (`docs/audits/03_tgbot_ux/`)

| Файл | Назначение | Ключевой результат |
|---|---|---|
| [`00_FILE_COVERAGE.md`](file:///c:/Dev/mai_svalka/docs/audits/03_tgbot_ux/00_FILE_COVERAGE.md) | Чеклист построчного чтения | **27 / 27 (100%)** боевых файлов + смежные модули прочитаны от 1-й до последней строки |
| [`01_code_handlers_fsm_security.md`](file:///c:/Dev/mai_svalka/docs/audits/03_tgbot_ux/01_code_handlers_fsm_security.md) | Построчный аудит кода, FSM, безопасности и стыков Backend/TMA/Docker | **21 находка** (`TGB-CODE-001`..`021`: `1` P0, `10` P1, `8` P2, `2` P3) |
| [`02_stress_fsm_albums_chaos.md`](file:///c:/Dev/mai_svalka/docs/audits/03_tgbot_ux/02_stress_fsm_albums_chaos.md) | Стресс- и chaos-тестирование FSM, альбомов, памяти и ошибок API | **4 испытания** (270 FSM-переходов, альбомы/25 гонок, файлы/RAM, chaos) → **10 находок** (`TGB-STR-001`..`010`: `5` P1, `4` P2, `1` P3) |
| [`03_screens_ux_impatient_student.md`](file:///c:/Dev/mai_svalka/docs/audits/03_tgbot_ux/03_screens_ux_impatient_student.md) | Разбор `BOT-OWN-01`..`09` и живой рендер всех экранов бота | Все 9 симптомов подтверждены + **14 UX-находок** (`TGB-UX-001`..`014`: `11` P1, `2` P2, `1` P3), дельта DeepSeek `+0.0043508¥` |
| [`04_modern_tg_bot_blueprint.md`](file:///c:/Dev/mai_svalka/docs/audits/03_tgbot_ux/04_modern_tg_bot_blueprint.md) | Продуктовый и архитектурный план редизайна бота | 2-рядная Reply + `WebAppInfo`, Smart Omnibox (`0¥`), компактные карточки, LaTeX→Unicode, Inline-режим, deep-links, фикс `tmpfs`/`384m` |

---

## 2. Сводный реестр находок (`45` записей: `1 × P0`, `26 × P1`, `14 × P2`, `4 × P3`)

### 2.1. Код, FSM, безопасность и стык Backend/TMA/Docker (`TGB-CODE-001`..`021`)

| ID | Приоритет | Категория | Суть проблемы | Локация |
|---|---|---|---|---|
| `TGB-CODE-001` | **P0** | `FSM-Collision/StuckState` | Кнопка «🏠 Главное меню» (`cb:menu`) не работает во всех разделах: `common.router` не подключён в `dp`, а `cabinet.py` перехватывает `cb:` и гасит `menu`/`noop` | `bot.py:L157-176`, `common.py:L668-690`, `cabinet.py:L259-266` |
| `TGB-CODE-002` | **P1** | `FSM-Collision/StuckState` | Команды `/start`, `/upload`, `/settings` и админ-команды без `StateFilter("*")` падают в `unknown_command` внутри FSM | `menu_and_filters.py:L171`, `ugc_upload.py:L330,372`, `admin_panel.py:L227..395` |
| `TGB-CODE-003` | **P1** | `FSM-Collision/StuckState` | `fsm_cancel` делает `set_state(None)` вместо `clear()` и шлёт ответ в ЛС `from_user.id`; застревает `lb_q` при «Назад к списку»; теряется `ai_teacher_id` | `menu_and_filters.py:L199-216`, `library.py:L330,720`, `ai_search.py:L125-133,245` |
| `TGB-CODE-004` | **P2** | `UX-Friction/Clutter` | Стикеры/голосовые/видео молча игнорируются в текстовых FSM; `open_teachers` сразу включает `TeacherStates.waiting_query` | `menu_and_filters.py:L189,418-425`, `teachers.py:L386` |
| `TGB-CODE-005` | **P1** | `TelegramLimit/Crash` | `split_html_safe` не балансирует HTML-теги (`<pre>`, `<b>`); `safe_edit` режет HTML тупым `clip()` и не падает в plain-text при `can't parse entities` | `common.py:L212-254,608-643`, `ai_search.py:L97-116` |
| `TGB-CODE-006` | **P2** | `TelegramLimit/Crash` | Нет `callback.answer()` и защиты от `message is not modified` в `filter_*`/`process_type`/`cancel_upload`; `ugcpref:reset` игнорирует HTTP-ошибку `DELETE` | `menu_and_filters.py:L318-353`, `ugc_upload.py:L386-433,474-573` |
| `TGB-CODE-007` | **P2** | `TelegramLimit/Crash` | Незащищённый `send_chat_action` в поиске и отсутствие глобального `@dp.errors()` для `TelegramRetryAfter`/`TelegramForbiddenError` | `bot.py:L236-239`, `menu_and_filters.py:L253,307-314` |
| `TGB-CODE-008` | **P1** | `Memory/FileSize` | Буфер альбомов `_ALBUM_BUFFER` (50 × 40 фото в `bytes` в RAM) + вычитывание документов целиком в RAM угрожают OOM в `384m` | `bot_core.py:L88`, `ugc_upload.py:L140-162,234-292` |
| `TGB-CODE-009` | **P3** | `Memory/FileSize` | Нет кэша `telegram_file_id` при выдаче файлов; при `not api_path` выводится ложное сообщение про «> 45 МБ» | `library.py:L360-476` |
| `TGB-CODE-010` | **P2** | `BotSecurity/Auth` | `_patch_card` редактирует временное сообщение вместо карточки модерации; `ugcmod:*` трактует любой неизвестный `action` как `reject` | `admin_moderation.py:L108-195,285-333`, `admin_panel.py:L263-273` |
| `TGB-CODE-011` | **P1** | `RaceCondition/Album` | Воркеры ставят `seen`/`cooldown` до `send_message`; сбой `GET /reports` на первом тике взводит `_REPORTS_SEEDED=True` → спам старых жалоб | `background_workers.py:L138-350`, `alerts_worker.py:L97-160` |
| `TGB-CODE-012` | **P1** | `RaceCondition/Album` | Неатомарный `update_data` в `BackendHttpStorage`, split-brain между `_LOCAL_FALLBACK` и Redis, unbounded-рост `_LOCAL_FALLBACK` | `storage.py:L32,49-152` |
| `TGB-CODE-013` | **P1** | `TMA-Bridge` | Рассинхрон `owner_key` в `upload_prefs`: TMA использует `web:<sha256>`, а бот — `tg:<hmac>`; настройки не синхронизируются | `upload_prefs.py:L16-137`, `autocomplete.py:L153-230`, `ugc.py:L221-226` |
| `TGB-CODE-014` | **P1** | `TMA-Bridge` | Кнопка «✅ Запомнить» (`ugcpref:on`) и выбор института (`ugcpref:inst`) шлют неполный `PUT` и затирают остальные поля `upload_prefs` | `ugc_upload.py:L124-129,427-455`, `tg_upload_flow.py:L77-83` |
| `TGB-CODE-015` | **P1** | `BotSecurity/Auth` | Cookie `tg_verified` ставится с `SameSite=Lax` (вместо `None` при HTTPS), из-за чего не уходит в `iframe` Telegram Web | `auth.py:L73-97`, `tg_identity.py:L394-447`, `Caddyfile:L33` |
| `TGB-CODE-016` | **P1** | `FSM-Collision/StuckState` | **`API-001`**: `/internal/bot/state/{key}` возвращает `500` вместо `503` при сбое Redis (`await get_async_redis()` синхронная + `except RuntimeError` не ловит `RedisError`) | `bot_state_repo.py:L10-34`, `bot_state.py:L43-76` |
| `TGB-CODE-017` | **P2** | `Memory/FileSize` | В prod `mem_limit: 384m` (0 swap) + `tmpfs: /tmp 128m` конфликтуют с параллельными скачиваниями до 45 МБ (`3 × 45 = 135 МБ → ENOSPC`) и буфером альбомов | `docker-compose.prod.yml:L626-648`, `library.py:L364-420` |
| `TGB-CODE-018` | **P2** | `BotSecurity/Auth` | Нет валидации `X-TG-User-Id` в `/internal/ugc/materials` и `/internal/upload-prefs` (`PUT` без заголовка даёт `200 OK`); `uploader_hash=None` в `upload_ugc_bot` | `ugc.py:L201-247`, `autocomplete.py:L192-230` |
| `TGB-CODE-019` | **P2** | `TMA-Bridge` | Протухший `initData` в `sessionStorage` не очищается при `401` (вечный спам 401); нет поддержки `startapp` (`tgWebAppStartParam`) | `telegramWebApp.ts:L40-75`, `ProfileContext.tsx:L113-125` |
| `TGB-CODE-020` | **P2** | `TMA-Bridge` | `init_prod_env.py` не заполняет `TG_WEBAPP_DATA_SECRET` (TMA → `503` в prod); `healthcheck` `bot` в prod проверяет `backend`; dev-ссылка `localhost:5173` | `docker-compose.prod.yml:L634-640`, `init_prod_env.py:L25-122` |
| `TGB-CODE-021` | **P3** | `TMA-Bridge` | `cabinet.py` читает и удаляет из `/me/favorites` только `material`, игнорируя `groups`, `subjects`, `teachers` | `cabinet.py:L92-97,194-224`, `profile.py:L139-217` |

### 2.2. Стресс- и chaos-тестирование (`TGB-STR-001`..`010`)

| ID | Приоритет | Категория | Суть проблемы и замер |
|---|---|---|---|
| `TGB-STR-001` | **P1** | `Memory/FileSize` | 3× скачивания `44.5 MiB` = `133.5 MiB > 128 MiB` `tmpfs` `/tmp` в prod (`ENOSPC`); 1× UGC `19 MiB` даёт `tracemalloc_peak = 38.87 MiB`, `VmHWM +37.38 MiB` → OOM `384m` |
| `TGB-STR-002` | **P1** | `BotSecurity/Auth` | Карточка `/m/831` (`file_id=829`, `sanitization_status='legacy'`, `preview_status='none'`) отдаётся `HTTP 200` и отправляется ботом в чат (`SendDocument`) с риском утечки ПДн |
| `TGB-STR-003` | **P1** | `RaceCondition/Album` | Альбом из 5 PDF (`media_group_id`) в `ugc_document` не склеивается и создаёт `5` отдельных заявок (`files=[1,1,1,1,1]`) |
| `TGB-STR-004` | **P2** | `Memory/FileSize` | При `55` одновременных альбомах (`_MAX_ALBUM_BUFFERS=50`) `5` старых альбомов молча удаляются без ответа пользователям |
| `TGB-STR-005` | **P2** | `RaceCondition/Album` | При разной скорости скачивания фото в альбоме порядок страниц перемешивается (`p2` раньше `p1`, нет сортировки по `message_id`) |
| `TGB-STR-006` | **P1** | `FSM-Collision/StuckState` | В `36/36` прогонах старые inline-кнопки (`mt:1078`, `tr:i:1`) сохраняют активный FSM → следующий текст улетает в ИИ/форум/отзыв («угон контекста») |
| `TGB-STR-007` | **P2** | `FSM-Collision/StuckState` | `UploadStates.waiting_for_file` / `waiting_for_type` молчат на текст (`UNHANDLED 0/2`) и отвечают про «ожидается текст» на фото |
| `TGB-STR-008` | **P1** | `TelegramLimit/Crash` | `choose_filter_text`, `save_course`, `back_to_filters`, `reset_filters`, `cancel_upload`, `process_type` не вызывают `callback.answer()` и падают (`21` зависшая «крутилка») |
| `TGB-STR-009` | **P2** | `TelegramLimit/Crash` | `safe_edit` при `can't parse entities` теряет сообщение; `TelegramRetryAfter`/`Forbidden` дают `21` необработанное падение в пользовательских хендлерах (`0` в воркерах) |
| `TGB-STR-010` | **P3** | `UX-Friction/Clutter` | Сырой `HTTP 451` выводится английской ошибкой; в Библиотеке `429`/`451`/`500` маскируются под «Материал не найден» |

### 2.3. Экраны и UX-находки (`TGB-UX-001`..`014`) + трассировка `BOT-OWN-01`..`09`

| Симптом владельца | ID в отчёте | Приоритет | Подтверждённая причина в коде и рендере |
|---|---|---|---|
| `BOT-OWN-01` | `TGB-UX-001` | **P1** | Чужой бренд «Студенческий хаб» в `/start`; на HTTP dev `tma_web_app_url()` скрывает `WebAppInfo`; кнопка TMA есть не во всех разделах |
| `BOT-OWN-02` | `TGB-UX-002` | **P1** | Огромная Reply-клавиатура 4×2 + дубль `🏠 Главное меню` (шлёт новое сообщение из-за `TGB-CODE-001` сейчас вообще мертва); `➕` монохромный; на Форуме перехват Reply стирает черновик |
| `BOT-OWN-03` | `TGB-UX-003` | **P1** | `🔍 Поиск` — текстовая заглушка; placeholder обещает «вопрос…», но весь свободный ввод («Как сдать дифуры Вестяку?», «Вестяк», «М8О-211БВ-24») улетает в лексический поиск файлов |
| `BOT-OWN-04` | `TGB-UX-004` | **P2** | В Дереве МАИ `1 · И1`, `PAGE_SIZE=8` дробит 13 институтов на 2 страницы, висит пустой `И12 (0 мат.)`, нет поиска группы по шифру с 1-го экрана, `7–10` тапов до файла |
| `BOT-OWN-05` | `TGB-UX-005` | **P1** | Кнопки `1..5` в Библиотеке дублируют текст и обрываются `title[:28]` без `…`; `♻️ Сброс` висит всегда; нет фильтра курса и сортировки; «Назад» сбрасывает фильтры; 6-я дубль-кнопка при `>5` файлах |
| `BOT-OWN-06` | `TGB-UX-007` | **P1** | В `➕ Загрузить` торчит `http://localhost:5173/upload` и `.MD`, нет кнопок `⚙️ Настройки` / отмены; в `/settings` сырые ID (`13`, `1009`, `11`); мёртвый `UploadStates` |
| `BOT-OWN-07` | `TGB-UX-008` | **P1** | 4 разных паттерна отмены FSM (`❌ Отмена` vs дубль с `🏠 Главное меню` vs без кнопки); `fsm_cancel` оставляет мусор в `state.data`; мёртвый `FilterStates` |
| `BOT-OWN-08` | `TGB-UX-009` | **P1** | Кабинет показывает только избранные `materials` (потеряны `teachers`, `subjects`, `groups`); `📚 Материалы моей группы` активна при `Группа: не выбрана` и бьёт алертом |
| `BOT-OWN-09` | `TGB-UX-010` | **P1** | Пустой Форум (`Веток: 0 · стр. 1/1`) с 5 фильтрами по пустоте и потерей категории при возврате |
| *(Новые UX)* | `TGB-UX-006` | **P1** | Дефекты живых карточек: игнор `status='failed'` (`/m/3532`), 17 артефактов `/guillemotleft.cyr` (`/m/124`), ПДн-ФИО `ИвченкоМатвей` (`/m/3174`), сырой MD/42.8 МБ `.md` (`/m/243`, `/m/1186`), сырой `%`-URL >45 МБ (`/m/1078`) |
| *(Новые UX)* | `TGB-UX-011` | **P1** | `/teachers/2176` (Вестяк А.В.) скрывает `strictness_score`, `aliases`, `requirements_summary`, `exam_tips`; дубли преподавателей в поиске; мусор `⭐ без оценки` |
| *(Новые UX)* | `TGB-UX-012` | **P1** | Ответ ИИ: сырой LaTeX (`$$...$$`, `\int`), `---`, некликабельные `[1]`..`[4]` без совпадения номеров со списком источников и нерелевантные кнопки |
| *(Новые UX)* | `TGB-UX-013` | **P2** | Админ-модерация: нет `/admin`, сырые `new_subject`/`other`, удаление материала по жалобе в 1 клик, `disc:skip` не снимает кнопки |
| *(Новые UX)* | `TGB-UX-014` | **P3** | Срезы `[:28]`/`[:24]` без `…`, 5 разных форматов префиксов институтов, мёртвый legacy-код |

---

## 3. Почему существующие тесты (`backend/tests/**`) пропустили найденные баги

Анализ проведён строго после 100% закрытия `00_FILE_COVERAGE.md` по файлам `test_bot_routing.py`, `test_packe_bot_live.py`, `test_packf2_bot_parity.py`, `test_w4_04_bot_hardening.py`, `test_w4_05_tma_auth.py`, `test_tg_upload_flow.py`, `test_bot_api_probe.py`, `test_bot_api_urls.py`.

1. **Почему пропущен `API-001` (`TGB-CODE-016` — `500` на `/internal/bot/state/{key}`):**
   - `test_w4_04_bot_hardening.py` проверяет только `_validate_key()` как чистую функцию и гоняет `BackendHttpStorage` против **выключенного** backend (попадая в `_LOCAL_FALLBACK`). Ни один тест не тестировал `GET/PUT/DELETE /internal/bot/state/{key}` через FastAPI/HTTP при упавшем или недоступном Redis, поэтому `await get_async_redis()` + `except RuntimeError` (вместо `RedisError`) остался незамеченным.
2. **Почему пропущен P0 `TGB-CODE-001` (неработающая кнопка `🏠 Главное меню` `cb:menu`):**
   - В 1270-строчном `test_packf2_bot_parity.py` тестируются `cb:grp`, `cb:fav:1`, `cb:gm`, `fsm_cancel`, `/cancel`, Reply-кнопки, но **ни разу не нажимается `cb:menu`**.
   - В `test_packe_bot_live.py` проверялся только `fsm_cancel`, который отправлял «главное меню» напрямую через `menu_and_filters.py`, минуя `common.router`.
3. **Почему пропущены `BOT-OWN-01`..`09` и `TGB-UX-*`:**
   - Тесты **зафиксировали старые UX-ошибки в виде эталонных assert'ов**: `test_packf2_bot_parity.py` и `test_bot_routing.py` буквально проверяют `"Студенческого хаба" in texts[0]` (`BOT-OWN-01`), 8-кнопочную 4-рядную клавиатуру (`BOT-OWN-02`), и в них нет проверок на свободный ввод вопросов/фамилий/групп (`BOT-OWN-03`), длину/обрыв кнопок `title[:28]` (`BOT-OWN-05`), поля ИИ-досье преподавателя (`TGB-UX-011`), конвертацию LaTeX в ИИ-ответе (`TGB-UX-012`), наличие 4 типов в избранном (`BOT-OWN-08`) или нулевое состояние Форума (`BOT-OWN-09`).
4. **Почему пропущены `TGB-STR-*` и `TGB-CODE-*`:**
   - `FakeSession` в `test_packf2_bot_parity.py` и `test_packe_bot_live.py` всегда возвращает успех (`True` / `Message`) и не эмулирует `TelegramBadRequest` (`message is not modified`, `can't parse entities`), `TelegramRetryAfter`, `TelegramForbiddenError` (`TGB-STR-008`, `TGB-STR-009`).
   - Тесты не проверяют матрицу «старая inline-кнопка в активном FSM» (`TGB-STR-006`), команды `/start`/`/upload`/`/settings` внутри FSM (`TGB-CODE-002`), склейку альбомов PDF (`TGB-STR-003`), гонку 55 альбомов (`TGB-STR-004`), отказ на `legacy` PDF `/m/831` (`TGB-STR-002`), параллельное скачивание >128 МБ в `tmpfs` (`TGB-STR-001`), а `test_w4_05_tma_auth.py` проверяет только `httponly` для `anon_token`, пропуская `samesite="lax"` на `tg_verified` (`TGB-CODE-015`) и рассинхрон `owner_key` в `upload_prefs` (`TGB-CODE-013`, `014`).

---

## 4. Приоритизированный план доработок

### Спринт 1 — Критические исправления (`P0` + `P1` надёжность и безопасность, 1–2 дня)
1. **Включить `common.router` в `dp` и убрать перехват `cb:menu`/`cb:noop` в `cabinet.py`** (`TGB-CODE-001` [P0]).
2. **Закрыть FSM-ловушки и ошибки Telegram/Redis:**
   - добавить `StateFilter("*")` на `/start`, `/upload`, `/settings`, админ-команды и просмотровые inline-кнопки (`TGB-CODE-002`, `TGB-STR-006`);
   - перевести `fsm_cancel` на `state.clear()` и ответ в `callback.message.chat.id` (`TGB-CODE-003`);
   - гарантировать `callback.answer()` и обработку `TelegramBadRequest` (`not modified`, `can't parse entities` → plain-text) + глобальный `@dp.errors()` (`TGB-CODE-005`, `006`, `007`, `TGB-STR-008`, `009`);
   - исправить `bot_state_repo.py` (`RedisError` → `503`) и `BackendHttpStorage` (TTL/LRU-лимит, атомарность) (`TGB-CODE-012`, `016`);
   - перенести отметки `seen`/`cooldown` в `alerts_worker`/`background_workers` строго после `send_message` (`TGB-CODE-011`).
3. **Защита ПДн, памяти и TMA-авторизации:**
   - заблокировать отдачу `sanitization_status == 'legacy'` через бота (`TGB-STR-002`);
   - добавить `Semaphore(2)` на тяжёлые скачивания, кэш `telegram_file_id` и `SpooledTemporaryFile` + склейку альбомов PDF + сортировку по `message_id` (`TGB-CODE-008`, `TGB-STR-001`, `003`, `005`);
   - исправить `tg_verified` `samesite="none"` в HTTPS (`TGB-CODE-015`), объединить `owner_key` и merge-сохранение `upload_prefs` (`TGB-CODE-013`, `014`), добавить валидацию `X-TG-User-Id` (`TGB-CODE-018`).

### Спринт 2 — Продуктовый UX-редизайн (по [`04_modern_tg_bot_blueprint.md`](file:///c:/Dev/mai_svalka/docs/audits/03_tgbot_ux/04_modern_tg_bot_blueprint.md))
1. Бренд `STUDENT DUMP`, 2-рядная Reply-клавиатура + `MenuButtonWebApp` + `WebAppInfo` на `/start` и в разделах (`BOT-OWN-01`, `02`, `06`).
2. **Smart Omnibox** (роутинг шифров групп, фамилий, вопросов и файлов без кнопки-пустышки `🔍 Поиск`) (`BOT-OWN-03`).
3. Компактные карточки: ряд `[ 1 ]..[ 5 ]` + курс/сортировка + условный `Сброс` в Библиотеке (`BOT-OWN-05`), 2-колоночное Дерево МАИ на 1 экране + поиск группы (`BOT-OWN-04`), полное ИИ-досье преподавателя (`TGB-UX-011`), LaTeX→Unicode + нумерация источников ИИ (`TGB-UX-012`), 4 типа избранного и прямая смена группы в Кабинете (`BOT-OWN-08`), скрытие фильтров при пустом Форуме (`BOT-OWN-09`).

### Спринт 3 — Wow-фичи и полировка (`P2`–`P3`)
1. Inline-режим `@student_dump_bot` для чатов МАИ + `start`/`startapp` deep-links + очистка `initData` в `sessionStorage` при `401` (`TGB-CODE-019`, `020`).
2. Очистка 17 заголовков `/guillemot*.cyr` и ПДн-названия `ИвченкоМатвей` в данных, единый формат институтов, подтверждение на `rep:delete` и `/admin`-меню (`TGB-UX-006`, `013`, `014`).
3. Расширение регрессии в `backend/tests/` (проверка `cb:menu`, `RedisError→503`, chaos Telegram API, альбомы PDF, `legacy` ПДн-барьер, Smart Omnibox и `tg_verified` `SameSite=None`).
