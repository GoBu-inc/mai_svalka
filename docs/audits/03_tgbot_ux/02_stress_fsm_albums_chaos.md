# 02_stress_fsm_albums_chaos — Стресс- и chaos-тестирование FSM, медиагрупп и памяти

Дата проведения: **2026-12-26** · Стенд: `mai_svalka-bot-1` (`aiogram 3.34.0`, `mem_limit: 384m`, `Alembic head a6b7c8d9e011`).
Инвариант безопасности: `0` записей в живую БД/MinIO/Redis, `0` вызовов `docker compose restart`, `0.0000000¥` расходов DeepSeek (`/search/ai`, `/internal/*`, `/me/*`, `/threads*`, `/teachers/*/reviews`, Telegram Bot API изолированы в harness; временные `/tmp/audit_03_*` скрипты удалены).

---

## 1. Сводка замеров по 4 испытаниям

### 1.1. Испытание 1 — Полная матрица переходов FSM (`18` состояний × `15` стимулов = `270` прогонов + `5` доп. граничных проверок)

Проверены все `9` `StatesGroup` (`18` состояний): `TreeStates` (`waiting_group_query`), `LibraryStates` (`waiting_query`), `TeacherStates` (`waiting_query`, `waiting_review`), `AiStates` (`waiting_question`), `ForumStates` (`waiting_title`, `waiting_body`, `waiting_reply`), `CabinetStates` (`waiting_group`), `UploadStates` (`waiting_for_file`, `waiting_for_title`, `waiting_for_discipline`, `waiting_for_type`), `FilterStates` (`waiting_for_discipline`, `waiting_for_teacher`, `waiting_for_institute`), `ModerationStates` (`waiting_subject`, `waiting_teacher`).

| Группа стимулов | Прогонов | Сброс FSM в целевое состояние | Обработано (`handled=True`) | Исключений | Выявленная проблема |
|---|---:|---:|---:|---:|---|
| 8 Reply-кнопок меню (`🌳 Дерево МАИ` … `🔍 Поиск`) | 144 | 144/144 (`pre_router` перехватывает до FSM) | 144/144 | 0 | Текст кнопки **не** утекает в поиск/LLM/отзыв (`0` ложных вызовов) |
| Команда `/start` | 18 | 18/18 (`None`) | 18/18 | 0 | Корректный выход из любого состояния |
| Команда `/cancel` | 18 | 18/18 (`None`) | 18/18 | 0 | Корректный выход из любого состояния |
| Команда `/unknown` | 18 | 18/18 (остаётся текущее FSM) | 18/18 | 0 | Штатная справка по командам от `fallback_router` |
| Медиа: `F.photo` | 18 | 18/18 (остаётся текущее FSM) | 18/18 | 0 | В `UploadStates.waiting_for_file` отвечает *«ожидает текстовый ответ»* (**TGB-STR-007**) |
| Медиа: `F.document` (`.pdf`) | 18 | `UploadStates.waiting_for_file → waiting_for_title`, остальные сохраняют FSM | 18/18 | 0 | — |
| Старые inline-кнопки (`mt:1078`, `tr:i:1`) | 36 | **0/36** (все 18 FSM остаются активны!) | 36/36 (`ans=36`) | 0 | **Угон следующего текста** в зависший FSM / LLM (**TGB-STR-006**) |
| Доп.: обычный текст в `UploadStates.waiting_for_file` / `waiting_for_type` | 2 | Остаётся в FSM | **0/2 (`UNHANDLED`)** | 0 | Бот молчит без ответа пользователю (**TGB-STR-007**) |

### 1.2. Испытание 2 — Гонка медиагрупп (Album Race) и 25 конкурентных колбэков

| Сценарий | Параметры | Фактический результат | Буфер / задачи после | Статус |
|---|---|---|---|---|
| **2a. Альбом из 10 фото** (`media_group_id`) | Задержки `0..600 мс` (суммарно `0.60 с`), дебаунс `2.5 с` | **1** вызов `POST /internal/ugc/materials`, `files_count=[10]` | `_ALBUM_BUFFER=0`, `_ALBUM_TASKS=0` | Склейка ОК; при разной скорости скачивания порядок фото сбивается (**TGB-STR-005**) |
| **2b. Альбом из 5 PDF** (`media_group_id`) | 5 PDF по `50 КБ`, задержки `0..400 мс` | **5** отдельных вызовов `POST /internal/ugc/materials`, `files_count=[1,1,1,1,1]` | `—` | **Баг:** `ugc_document` не склеивает альбомы (**TGB-STR-003**) |
| **2c. Переполнение буфера альбомов** | 55 разных `media_group_id` одновременно (`_MAX_ALBUM_BUFFERS=50`) | `buf_peak=50`, отправлено **50** материалов, **5 альбомов тихо потеряны** | `_ALBUM_BUFFER=0`, `_ALBUM_TASKS=0` | **Баг:** тихая потеря без ответа пользователю (**TGB-STR-004**) |
| **2d. 25 параллельных callback** (`asyncio.gather`, 1 `user_id`) | Микс `lb:p:2:0:0:a`, `mt:v:812:1`, `mt:f:812` | `0.0438 с`, `exceptions=0`, `AnswerCallbackQuery=25/25`, `backend_calls=73` | — | Успешно, 0 гонок в боте |
| **2d. 25 параллельных callback** (`asyncio.gather`, 25 разных `user_id`) | То же на 25 `user_id` | `0.0352 с`, `exceptions=0`, `AnswerCallbackQuery=25/25`, `backend_calls=73` | — | Успешно |

### 1.3. Испытание 3 — Тяжёлые файлы и память (`mem_limit: 384m`, prod `/tmp` `tmpfs: 128m`)

Базовые замеры `docker stats mai_svalka-bot-1`: до прогона `165.6 MiB / 384 MiB` (`43.12%`), на старте прогона `171.4 MiB / 384 MiB` (`44.64%`), после завершения и очистки `161.1 MiB / 384 MiB` (`41.96%`).

| Сценарий / карточка | Размер файла / данных | Поведение бота | Пик памяти (`tracemalloc` / `VmHWM`) | Оценка риска OOM / отказа |
|---|---|---|---|---|
| **`/m/1078`** (`file_id=1058`, `skipped_official`) | `48 999 367` Б (`46.73 MiB`) | Ранний отказ по `size > 45 MiB`, выдача ссылки на сайт/TMA без скачивания (`AnswerCallbackQuery` + `SendMessage`) | `0` Б скачано | Низкий (если `size` в БД корректен) |
| **Мультифайл** (мок 7 файлов, `/m/9999`) | 7 × `500 КБ` | Карточка показывает 5 кнопок + *«…и ещё 2 файл(ов) на сайте»*; клик `mt:d:9999:2002` качает и шлёт `Лаба_2.pdf` | — | Штатно |
| **`/m/831` (`legacy` PDF, `file_id=829`)** | `1 322 443` Б (`1.26 MiB`), `sanitization_status='legacy'`, `preview_status='none'` | `GET /materials/files/829/download` отдаёт **HTTP 200**; бот скачивает и отправляет **неочищенный** `legacy` PDF в чат (`SendDocument`) | — | **Высокий риск утечки ПДн** (**TGB-STR-002**) |
| **1× скачивание `44.5 MiB`** (`46 661 632` Б) | Под порогом `45 MiB` | Потоковая запись в `/tmp/mai_dl_*.bin` чанками 64 КБ, `SendDocument` (`0.075 с`), `tempfile` удалён | `tracemalloc_peak = 0.12 MiB`, `VmRSS = 176.86 MiB` (`+0.00 MiB`) | В dev `overlay` OK; в prod `tmpfs: 128m` занимает 35% `/tmp` |
| **3× параллельных скачиваний `44.5 MiB`** | `3 × 44.5 MiB = 133.5 MiB` | `0.151 с`, `leftover_tmp_files = []` | `tracemalloc_peak = 0.20 MiB`, `VmRSS = 176.86 MiB` | **КРИТИЧНО для prod:** `133.5 MiB > 128m` `tmpfs` `/tmp` + выбивает `384m` RAM (**TGB-STR-001**) |
| **UGC загрузка `19 MiB` документа** | `19 922 944` Б | `buffer.read()` + `httpx` multipart полностью в RAM | `tracemalloc_peak = 38.87 MiB`, `VmHWM: 195.87 → 233.25 MiB` (`+37.38 MiB`) | При 4–5 параллельных загрузках или альбоме 40 фото → **OOM Kill `384m`** (**TGB-STR-001**) |

### 1.4. Испытание 4 — Chaos & Telegram API Errors

| Контур | Проверенные сбои | Необработанные исключения | Потерян `callback.answer()` («крутилка») | Примечание |
|---|---|---:|---:|---|
| **Backend chaos** (`500`, `429 Retry-After: 45`, `451`, `ReadTimeout` × 10 сценариев = `40`) | `search_text`, `library_list`, `material_vote`, `material_dl`, `ai_question`, `forum_reply`, `teacher_review`, `ugc_doc`, `admin_mod_approve`, `admin_rep_resolve` | **0** | **0** | `451` выводится как сырой код (`TGB-STR-010`) |
| **Telegram chaos (однократный сбой)** (`56` прогонов) | `not_modified`, `cant_parse_entities`, `RetryAfter(5)`, `Forbidden` × 8 действий | **18** | **21** | Падают `cmd_start`, `set_f_*`, `c_*`, `cancel_upload` (**TGB-STR-008**, **TGB-STR-009**) |
| **Telegram chaos (персистентный сбой)** (`36` прогонов) | `RetryAfter`, `Forbidden`, `cant_parse_entities` × 12 действий | **21** | **12** | Падают также `search_text`, `ai_question`, `mt_dl` (`except` падает на `message.answer`), `safe_edit` (**TGB-STR-009**) |
| **Фоновые воркеры** (`alerts`, `moderation`, `reports`, `digest`) | `TelegramForbiddenError`, `TelegramRetryAfter(5)` | **0** | — | Все 4 воркера корректно логируют ошибку и не роняют цикл |

---

## 2. Реестр выявленных проблем (`TGB-STR-*`)

### `[TGB-STR-001]` P1 — Риск переполнения `tmpfs` (`/tmp`, 128 МБ) и OOM-kill (`mem_limit: 384m`) при параллельных скачиваниях и UGC-загрузках
- **Категория:** Память / Отказоустойчивость (`mem_limit: 384m`)
- **Локация:** `backend/app/bot_routers/library.py:391-470` (`send_material_file`), `backend/app/bot_routers/ugc_upload.py:139-160, 173-233` (`_download_document`, `_download_photo`, `_send_ugc`), `docker-compose.prod.yml:656-662`
- **Суть проблемы:**
  1. В prod-конфигурации контейнер `bot` жёстко ограничен `mem_limit: 384m`, `read_only: true` и `tmpfs: /tmp:rw,nosuid,size=128m`. `send_material_file` качает файлы до `45 МБ` в `/tmp/mai_dl_*.bin`. При 3 одновременных скачиваниях файлов по `44.5 МБ` суммарный объём на `/tmp` составляет `133.5 МБ > 128 МБ`, что приводит к отказу `ENOSPC`, а в совокупности с базовым RSS Python (`~165–177 МБ`) приближается к лимиту `384 МБ`.
  2. `ugc_upload.py` буферизует входящие файлы и альбомы целиком в RAM (`buffer.read()` в `_download_photo`/`_download_document`, хранение `bytes` в `_ALBUM_BUFFER`, затем сериализация multipart в `httpx`), вызывая ~2× всплеск памяти относительно размера файла.
- **Доказательство:** Замер внутри `mai_svalka-bot-1`: на 1 документе `19 MiB` в `ugc_upload` `tracemalloc_peak = 38.87 MiB`, `VmHWM` вырос с `195.87 MiB` до `233.25 MiB` (`+37.38 MiB`). На 3 параллельных скачиваниях `44.5 MiB` в `library.py` Python-куча выросла на `0.20 MiB`, но объём временных файлов составил `133.5 MiB > 128 MiB` (`docker-compose.prod.yml:657`).
- **Влияние:** Массовые отказы скачивания в prod (`ENOSPC`) при ≥3 одновременных запросах крупных PDF и риск OOM-kill контейнера `bot` при одновременных UGC-загрузках (крупных файлов или альбомов до 40 фото).

---

### `[TGB-STR-002]` P1 — Бот скачивает и отдаёт в чат неочищенный `legacy` PDF `/m/831`
- **Категория:** Приватность / Безопасность ПДн
- **Локация:** `backend/app/bot_routers/library.py:345-470` (`send_material_file`), `backend/app/routers/materials.py:57, 404-410`
- **Суть проблемы:** В `docs/05_CURRENT_STATE.md` указано, что 64 проблемных студенческих скана оставлены в `sanitization_status='legacy'` с `preview_status='none'` (включая `56` `residual_pii` и `8` `scan_too_many_pages`). Однако `_BLOCKED_SANITIZATION_STATUSES` в `materials.py` блокирует только `{"pending", "failed", "manual_review"}`, разрешая скачивание `legacy`. Бот по клику `mt:d:831:829` скачивает и отправляет этот файл пользователю в Telegram.
- **Доказательство:**
  - Запрос в БД: `material_files.id=829` (`material_id=831`), `size=1322443`, `sanitization_status='legacy'`, `preview_status='none'`.
  - Живой запрос `GET http://backend:8000/materials/files/829/download` вернул `200 application/pdf` (`1 322 443` Б).
  - Прогон `mt:d:831:829` в harness: `calls = ["AnswerCallbackQuery", "SendChatAction", "SendDocument"]`, `sent_document = true`.
- **Влияние:** Неочищенные (в т.ч. содержащие остаточные ПДн `residual_pii`) PDF-файлы выдаются студентам через кнопку «📥 Скачать» в боте, обходя блокировку предпросмотра.

---

### `[TGB-STR-003]` P1 — Альбом из PDF-документов (`media_group_id`) не склеивается и дробится на N отдельных материалов
- **Категория:** Гонка медиагрупп / Потеря целостности UGC
- **Локация:** `backend/app/bot_routers/ugc_upload.py:367-395` (`ugc_document` vs `ugc_photo`)
- **Суть проблемы:** `ugc_photo` агрегирует сообщения по `media_group_id` через `_album_add`, а `ugc_document` вызывает `_send_ugc` напрямую на каждый файл без проверки `message.media_group_id`.
- **Доказательство:** В Испытании 2b при отправке альбома из 5 PDF с общим `media_group_id="grp_pdf_5"` (`0..400 мс`) зафиксировано `ugc_calls = 5`, `file_counts_per_call = [1, 1, 1, 1, 1]` (вместо `1` вызова с `5` файлами, как в тесте фото-альбома `ugc_calls = 1`, `file_counts_per_call = [10]`).
- **Влияние:** При отправке пакета документов альбомом создаются N отдельных материалов (N-1 из них без `caption`/названия), загрязняется очередь модерации и срабатывают rate-лимиты UGC.

---

### `[TGB-STR-004]` P2 — При превышении `_MAX_ALBUM_BUFFERS = 50` старые альбомы молча уничтожаются без уведомления
- **Категория:** Ограничение памяти / Потеря пользовательских данных
- **Локация:** `backend/app/bot_routers/ugc_upload.py:259-277` (`_album_add`)
- **Суть проблемы:** При достижении `len(_ALBUM_BUFFER) >= 50` `_album_add` удаляет старейший буфер и отменяет его `asyncio.Task` (`task.cancel()`), ничего не сообщая пользователю, чьи фото уже были скачаны и подтверждены Telegram.
- **Доказательство:** В Испытании 2c при одновременной отправке 55 альбомов (`media_group_id`) `buf_peak=50`, в `POST /internal/ugc/materials` ушли ровно `50` запросов, `dropped_silently = 5` (0 сообщений об ошибке в чат).
- **Влияние:** При пиковой одновременной загрузке >50 альбомов первые пользователи теряют загруженные материалы, полагая, что они приняты ботом.

---

### `[TGB-STR-005]` P2 — Нарушение порядка страниц в фото-альбоме при разной скорости скачивания фото
- **Категория:** Гонка медиагрупп (Concurrency Race)
- **Локация:** `backend/app/bot_routers/ugc_upload.py:356-364, 279-301` (`ugc_photo`, `_album_add`)
- **Суть проблемы:** `await _download_photo(...)` выполняется до помещения элемента в `_ALBUM_BUFFER`, а сортировка `entry["items"]` по `message.message_id` перед отправкой не выполняется.
- **Доказательство:** В дополнительной проверке `audit_03_probe2.py` (альбом `order_grp`: фото №1 с задержкой скачивания `300 мс`, фото №2 — `0 мс`) в `POST /internal/ugc/materials` ушёл порядок `["photo-p2_second.jpg", "photo-p1_first.jpg"]`.
- **Влияние:** Страницы отсканированных конспектов/билетов склеиваются в итоговый PDF в перепутанном порядке.

---

### `[TGB-STR-006]` P1 — Старые inline-кнопки других разделов не сбрасывают активный FSM, что приводит к «угону» ввода в LLM/форум/отзывы
- **Категория:** Матрица переходов FSM / Потеря контекста
- **Локация:** `backend/app/bot_routers/library.py:790-828`, `tree.py:482-538`, `teachers.py:432-527`, `forum.py:345-401`, `cabinet.py:293-355`
- **Суть проблемы:** Callback-хендлеры просмотра карточек и навигации (`mt:*`, `tr:*`, `lb:*`, `tc:*`, `fr:*`, `cb:*`) не вызывают `await state.clear()`. Если пользователь переходит по старой кнопке (например, открывает карточку материала из истории чата), находясь в FSM (`AiStates.waiting_question`, `ForumStates.*`, `TeacherStates.waiting_review`, `UploadStates.*`, `FilterStates.*`, `ModerationStates.*`), старое состояние сохраняется.
- **Доказательство:**
  - В Испытании 1 во всех `36/36` прогонах (`18` состояний × `mt:1078` и `tr:i:1`) `final_state` остался прежним.
  - В проверке `old_cb_hijack` (`AiStates:waiting_question` → клик `mt:1078` → текст `"сопромат"`): `state_after_cb = "AiStates:waiting_question"`, текст `"сопромат"` отправлен в `GET /search/ai` (`hijacked_to_ai = true`), а не в обычный поиск.
- **Влияние:** Случайный текст после нажатия на старую карточку расходует лимит DeepSeek ИИ-поиска или публикуется как ветка/ответ на форуме или отзыв о преподавателе.

---

### `[TGB-STR-007]` P2 — `UploadStates.waiting_for_file` и `UploadStates.waiting_for_type` молчат на текст (`UNHANDLED`) и вводят в заблуждение на фото
- **Категория:** Граничные переходы FSM
- **Локация:** `backend/app/bot_routers/ugc_upload.py:463-573`, `backend/app/bot_routers/menu_and_filters.py:415-422` (`file_in_wrong_fsm_state`)
- **Суть проблемы:**
  1. Для `UploadStates.waiting_for_file` зарегистрирован только `F.document`, а для `UploadStates.waiting_for_type` — только `callback_query`. Отправка текста в обоих состояниях не попадает ни в один роутер (`UNHANDLED`).
  2. Отправка фото (`F.photo`) в `UploadStates.waiting_for_file` перехватывается `file_in_wrong_fsm_state` с текстом *«⚠️ Сейчас бот ожидает текстовый ответ»*, хотя бот ждёт файл.
- **Доказательство:** Прогон `audit_03_probe2.py`: `UploadStates:waiting_for_file + text` → `handled=false`, `reply=""`; `UploadStates:waiting_for_type + text` → `handled=false`, `reply=""`; `UploadStates:waiting_for_file + photo` → ответ `«⚠️ Сейчас бот ожидает текстовый ответ...»`.
- **Влияние:** Пользователь в шагах загрузки не получает подсказки при текстовом вводе и видит противоречивое сообщение при отправке фото.

---

### `[TGB-STR-008]` P1 — Отсутствие `callback.answer()` и перехвата исключений Telegram API в фильтрах и отмене загрузки («вечная крутилка»)
- **Категория:** Chaos / Telegram API Errors
- **Локация:** `backend/app/bot_routers/menu_and_filters.py:338-365` (`choose_filter_text`, `save_course`, `back_to_filters`, `reset_filters`), `backend/app/bot_routers/ugc_upload.py:499-573` (`process_type`, `cancel_upload`)
- **Суть проблемы:** В перечисленных 6 callback-хендлерах `await callback.answer()` либо не вызывается вообще, либо не гарантируется, а вызовы `callback.message.edit_text` / `answer` не защищены от `TelegramBadRequest` / `TelegramRetryAfter` / `TelegramForbiddenError`.
- **Доказательство:** В Испытании 4 зафиксировано `tg_no_cb = 21` (однократный сбой) и `12` (персистентный сбой) с бесконечным спиннером на inline-кнопках `set_f_discipline`, `c_2`, `back_to_filters`, `reset_filters`, `cancel_upload`, а также необработанные `TelegramBadRequest`, `TelegramRetryAfter`, `TelegramForbiddenError` при редактировании/отправке.
- **Влияние:** «Зависание» кнопок фильтров и отмены загрузки на клиенте Telegram и падения хендлеров в логах.

---

### `[TGB-STR-009]` P2 — `safe_edit` не сбрасывает HTML при `can't parse entities`, а `TelegramRetryAfter` / `TelegramForbiddenError` роняют пользовательские хендлеры
- **Категория:** Chaos / Telegram API Errors
- **Локация:** `backend/app/bot_routers/common.py:485-541` (`safe_edit`, `send_html`, `send_text`), `backend/app/bot_routers/menu_and_filters.py:169-185, 255-335` (`cmd_start`, `handle_message`), `backend/app/bot_routers/ai_search.py:143`, `backend/app/bot_routers/library.py:461-467`
- **Суть проблемы:**
  1. `safe_edit` при `TelegramBadRequest("can't parse entities")` в fallback-ветке вызывает `await message.answer(body, parse_mode="HTML", ...)` с тем же невалидным HTML вместо plain-text (как это делает `send_html`), из-за чего ответ теряется.
  2. `TelegramRetryAfter` и `TelegramForbiddenError` не обрабатываются в `cmd_start`, `send_html`, `send_text`, `ai_question_text` (первый `placeholder = await message.answer(...)`), а в `handle_message` и `send_material_file` блок `except Exception` сам делает повторный `await message.answer(...)`, который при 429/403 от Telegram выбрасывает необработанное исключение.
- **Доказательство:** Прогон `audit_03_probe2.py` (персистентные `TelegramRetryAfter` / `TelegramForbiddenError` / `can't parse entities`): `21` падение с необработанным исключением (включая `search_text`, `ai_question`, `mt_dl_831`, `cmd_start`), а в `safe_edit` при `can't parse entities` — лог `INFO:root:Не удалось обновить сообщение: Telegram server says - Bad Request: can't parse entities` без доставки текста пользователю.
- **Влияние:** При блокировке бота пользователем или временном flood-control от Telegram хендлеры падают со stacktrace, а сбой парсинга HTML в карточках оставляет пользователя без ответа. (Фоновые воркеры `alerts_worker`, `moderation_poll_once`, `reports_poll_once`, `discovery_digest_once` перехватывают эти ошибки корректно: `0` падений.)

---

### `[TGB-STR-010]` P3 — Сырое сообщение об ошибке при `HTTP 451` и скрытие причины `429`/`451`/`500` в списках/карточках Библиотеки
- **Категория:** Chaos / Backend HTTP Errors
- **Локация:** `backend/app/bot_routers/common.py:452-470` (`http_error_text`), `backend/app/bot_routers/library.py:103-114, 311-320`
- **Суть проблемы:** В `http_error_text` отсутствует ветка для `451` (takedown-блокировка), из-за чего пользователь видит английское техническое `❌ Ошибка 451: Unavailable For Legal Reasons (takedown)`. В `render_library` и `_material` при любом `status_code != 200` код ответа теряется (`"Список материалов временно недоступен"` / `"Материал не найден"` даже при `429` или `451`).
- **Доказательство:** Прогон Trial 4 (`http_451`): `search_text` / `forum_reply` / `teacher_review` выводят `❌ Ошибка 451: Unavailable For Legal Reasons (takedown)`, `material_vote` / `material_dl` отвечают `Материал не найден`.
- **Влияние:** При обращении к заблокированному по 451 материалу или при rate-limit 429 студент получает вводящий в заблуждение текст «Материал не найден».
