# 01_code_handlers_fsm_security — Построчный аудит кода Telegram-бота, FSM, безопасности и стыков

Статус: завершён (прочитаны все 17 целевых файлов от первой до последней строки).

---

### [TGB-CODE-001] [P0] Кнопка «🏠 Главное меню» (`cb:menu`) не работает во всех разделах бота: `common.router` не подключён в `bot.py`, а `cabinet_callback` перехватывает префикс `cb:`
- **Категория:** `FSM-Collision/StuckState`
- **Локация:** `backend/app/bot.py:L157-L176`, `backend/app/bot_routers/common.py:L668-L690`, `backend/app/bot_routers/cabinet.py:L259-L266` и кнопка «🏠 Главное меню» (`cb:menu`) / счётчик страниц (`cb:noop`)
- **Суть проблемы:** В `common.py` определён `router = Router(name="common")` с хендлерами `noop_callback` (`F.data == "cb:noop"`) и `menu_callback` (`F.data == "cb:menu"`, который должен вызывать `await state.clear()` и отправлять главное меню). Однако `common.router` нигде не включён в `dp` в `bot.py`. Одновременно с этим в `cabinet.py` зарегистрирован `@router.callback_query(F.data.startswith("cb:"))`, который перехватывает `action in ("menu", "noop")` и делает только `await c.answer_callback(callback); return`.
- **Доказательство (PoC / Трассировка / Фактический рендер):**
  1. Студент открывает любой экран (`Дерево`, `Библиотека`, `Преподаватели`, `ИИ-поиск`, `Форум`, `Кабинет`), где `c.menu_row()` генерирует кнопку `InlineKeyboardButton(text="🏠 Главное меню", callback_data="cb:menu")`.
  2. При нажатии `dp` перебирает роутеры по списку `bot.py:L157-L176` (`_menu_filters.pre_router`, `_ugc_upload.router`, `_admin_panel.router`, `_tree_section.router`, `_library_section.router`, `_teachers_section.router`, `_ai_section.router`, `_forum_section.router`, `_cabinet_section.router`, ...). `common.router` отсутствует в `dp`.
  3. Срабатывает `cabinet_callback` (`cabinet.py:L259`): ветка `if action in ("menu", "noop"): await c.answer_callback(callback); return` (L264-L266).
  4. `menu_callback` из `common.py:L677` никогда не вызывается; FSM не сбрасывается, сообщение с Reply-клавиатурой не отправляется.
- **Влияние на студента / систему:** Нажатие «🏠 Главное меню» на любой инлайн-карточке визуально лишь гасит спиннер и ничего не делает. Пользователь остаётся в прежнем разделе и, если находился в FSM-состоянии, остаётся в нём.

### [TGB-CODE-002] [P1] Команды `/start`, `/upload`, `/settings` и админ-команды без `StateFilter("*")` не работают внутри FSM-состояний
- **Категория:** `FSM-Collision/StuckState`
- **Локация:** `backend/app/bot_routers/menu_and_filters.py:L171`, `backend/app/bot_routers/menu_and_filters.py:L428-L434`, `backend/app/bot_routers/ugc_upload.py:L330`, `backend/app/bot_routers/ugc_upload.py:L372`, `backend/app/bot_routers/admin_panel.py:L227,L294,L371,L379,L387,L395`
- **Суть проблемы:** Команды `cmd_start` (`menu_and_filters.py:L171`), `cmd_upload` (`ugc_upload.py:L330`), `cmd_settings` (`ugc_upload.py:L372`) и все админ-команды (`/mod`, `/reports`, `/discover`, `/add_tg`, `/add_github`, `/add_site`) объявлены без `StateFilter("*")` (то есть с фильтром по умолчанию `StateFilter(None)`). Текстовые FSM-хендлеры во всех модулях имеют фильтр `~F.text.startswith("/")`, поэтому команда не обрабатывается ими и проваливается в `fallback_router.unknown_command`.
- **Доказательство (PoC / Трассировка / Фактический рендер):**
  1. Студент нажимает «🤖 ИИ-поиск» (переходит в `AiStates.waiting_question`) или «👨‍🏫 Преподаватели» (`open_teachers` сразу переводит в `TeacherStates.waiting_query`, `teachers.py:L386`).
  2. Студент отправляет `/start`, `/upload` или `/settings`.
  3. `cmd_start`, `cmd_upload`, `cmd_settings` не проходят `StateFilter(None)`.
  4. Сообщение перехватывается `unknown_command` (`menu_and_filters.py:L428`), который отвечает: `🤖 Неизвестная команда /start. Доступны: /start, /tree, /library, /ai, /teachers, /forum, /upload, /cabinet, /cancel, /settings...`.
- **Влияние на студента / систему:** Стандартный для Telegram способ выхода/сброса через `/start` или перехода в `/upload` / `/settings` внутри любого FSM-шага не работает и выдаёт противоречивое сообщение об ошибке.

### [TGB-CODE-003] [P1] Грязные ключи в `state.data` и ошибки сброса FSM: `fsm_cancel` не очищает `state.data` и шлёт ответ в ЛС вместо чата; утечка `lb_q` и потеря `ai_teacher_id`
- **Категория:** `FSM-Collision/StuckState`
- **Локация:** `backend/app/bot_routers/menu_and_filters.py:L199-L216`, `backend/app/bot_routers/library.py:L330,L686,L720`, `backend/app/bot_routers/ai_search.py:L125-L133,L235-L246`
- **Суть проблемы:**
  1. `fsm_cancel` (`menu_and_filters.py:L199`) вызывает `await state.set_state(None)` и `await state.update_data(active_filter="all")`, но не вызывает `await state.clear()`. Все накопленные ключи (`lb_q`, `lb_inst`, `lb_subj`, `ai_teacher_id`, `fr_title`, `fr_thread`, `tc_teacher`, `tc_rating`, `tr_inst`, `mod_item_id`) остаются в `state.data`. Кроме того, ответ отправляется в `callback.from_user.id` (L214-L216) без `try/except TelegramForbiddenError` — при нажатии в групповом чате или админ-чате сообщение улетает в ЛС (или роняет хендлер, если пользователь не запускал бота в ЛС).
  2. В `library.py:L686` текстовый запрос сохраняется в `state.update_data(lb_q=query)`. В карточке материала кнопка «⬅️ Назад к списку» (`library.py:L330`, `callback_data="lb:p:1:0:0:a"`) сбрасывает институт/предмет/тип, но в `library_callback` (`L720`) `lb_q` продолжает читаться из `state.get_data()` — старый запрос продолжает фильтровать все переходы по Библиотеке, пока не будет нажат полный сброс `lb:x`.
  3. В `ai_search.py:L235-L246` (`ai_question_text`) при переходе из карточки преподавателя (`ai:t:<tid>`) `await state.clear()` выполняется до вызова `_ask_ai(..., teacher_id=teacher_id)` (L245-L246). Если пользователь ввёл 1 символ (например `?`), `_ask_ai` (`L125-L133`) переводит обратно в `AiStates.waiting_question` и просит повторить, но `ai_teacher_id` в `state.data` уже стёрт — повторный вопрос уйдёт без контекста преподавателя.
- **Доказательство (PoC / Трассировка / Фактический рендер):**
  - `fsm_cancel` (`menu_and_filters.py:L201-L216`): `await state.set_state(None)` + `await _cur_bot.send_message(callback.from_user.id, ...)`.
  - `library.py:L330`: `rows.append([c.btn("⬅️ Назад к списку", "lb:p:1:0:0:a")])`; `L720`: `query = c.clean_text(state_data.get("lb_q")).strip()`.
  - `ai_search.py:L245`: `await state.clear()` перед `await _ask_ai(message, state, question, teacher_id=teacher_id)` -> `L127`: `await state.set_state(AiStates.waiting_question)` (без восстановления `ai_teacher_id`).
- **Влияние на студента / систему:** Побочная фильтрация Библиотеки старым поисковым запросом без видимого способа его очистить на кнопке «Назад», потеря контекста преподавателя при повторном вводе вопроса ИИ и сбой/неверный чат ответа при нажатии «❌ Отмена» в группе.

### [TGB-CODE-004] [P2] Молчаливое игнорирование нетекстовых медиа (стикеры, голосовые, видео) в текстовых FSM-состояниях и блокировка UGC в `open_teachers`
- **Категория:** `UX-Friction/Clutter`
- **Локация:** `backend/app/bot_routers/menu_and_filters.py:L189,L418-L425`, `backend/app/bot_routers/teachers.py:L386-L390`, `backend/app/bot_routers/ugc_upload.py:L336,L349`
- **Суть проблемы:** Хендлер `file_in_wrong_fsm_state` (`menu_and_filters.py:L418`) ловит только `F.photo | F.document`, а `filter_state_non_text` (`L189`) ловит `~F.text` только для `FilterStates`. Для остальных FSM (`AiStates`, `TeacherStates`, `ForumStates`, `LibraryStates`, `CabinetStates`, `TreeStates`, `UploadStates`, `ModerationStates`) отправка стикера, голосового сообщения, кружка или видео остаётся без какого-либо ответа от бота. При этом `open_teachers` (`teachers.py:L386`) сразу переводит пользователя в `TeacherStates.waiting_query`, где также перестают работать быстрый поиск и UGC-загрузка фото/документов (`StateFilter(None)`).
- **Доказательство (PoC / Трассировка / Фактический рендер):**
  - В `menu_and_filters.py:L418`: `@fallback_router.message(StateFilter("*"), F.photo | F.document)`.
  - При получении `F.voice`, `F.sticker`, `F.video` в состоянии `AiStates.waiting_question` или `ForumStates.waiting_body` ни один хендлер в `dp` не матчится.
- **Влияние на студента / систему:** Пользователь не получает обратной связи при случайной отправке голосового/стикера в режиме ожидания текста; при отправке альбома из 10 фото в таком состоянии `file_in_wrong_fsm_state` отвечает 10 раз подряд на каждое фото.

### [TGB-CODE-005] [P1] Потенциальный `TelegramBadRequest: can't parse entities` и потеря хвоста ответа ИИ в `split_html_safe`, `safe_edit` и `ai_search._deliver_answer`
- **Категория:** `TelegramLimit/Crash`
- **Локация:** `backend/app/bot_routers/common.py:L212-L254,L608-L643`, `backend/app/bot_routers/ai_search.py:L97-L116`, `backend/app/bot_routers/forum.py:L113-L135`, `backend/app/bot_routers/teachers.py:L255-L263`
- **Суть проблемы:**
  1. `split_html_safe` (`common.py:L232-L254`) предотвращает разрыв HTML-сущностей `&...;`, но не отслеживает открытые/закрытые HTML-теги (`<b>`, `<code>`, `<pre>`), которые генерирует `md_to_tg_html` (`common.py:L361-L396`). Если ответ ИИ длиннее 3600 символов и разрез приходится внутрь `<pre>...</pre>` или `<b>...</b>`, первый чанк содержит незакрытый тег, а второй — лишний закрывающий тег. В `ai_search.py:L104-L115` чанки `[1:]` отправляются через `placeholder.answer(chunk, parse_mode="HTML", ...)` напрямую (без `c.send_html` fallback в plain text), поэтому `TelegramBadRequest` прерывает цикл на `return` — хвост ответа и клавиатура с кнопками источников (`reply_markup=keyboard if is_last else None`) теряются.
  2. `safe_edit` (`common.py:L608-L643`) обрезает HTML-строку через `clip(text, MAX_MESSAGE_CHARS)` (`L616`: тупой срез `text[:3999] + "…"` без защиты от разрыва тега/сущности), а при `TelegramBadRequest` (если это не `message is not modified`) повторяет отправку того же сломанного `body` с `parse_mode="HTML"` (`L631-L636`) без очистки тегов в plain text (в отличие от `send_html` на L659). В `forum.render_thread` (4 поста × 700 символов до `esc()`) и `teachers.render_reviews` (3 отзыва × 700 символов до `esc()`) экранирование кавычек `"` -> `&quot;` (×6) и `<` -> `&lt;` (×4) способно раздуть строку > 4000 символов, что приведёт к обрезке посреди тега/сущности и двойному `TelegramBadRequest`.
- **Доказательство (PoC / Трассировка / Фактический рендер):**
  - Вход в `split_html_safe`: `f"<pre>{'x' * 4000}</pre>"` при `limit=3600` -> `chunks[0] == "<pre>xxx..."` (unclosed `<pre>`), `chunks[1] == "...xxx</pre>"` (unexpected `</pre>`).
  - `ai_search.py:L105-L115`: `await placeholder.answer(chunk, parse_mode="HTML", ...)` -> `except Exception: ... return`.
  - `common.py:L616,L631-L636`: `body = clip(text, MAX_MESSAGE_CHARS)` и повторный `await message.answer(body, parse_mode="HTML", ...)`.
- **Влияние на студента / систему:** Длинные ответы ИИ с блоками кода обрезаются с потерей продолжения и кнопок материалов; карточки форума/отзывов со спецсимволами не обновляются при перелистывании.

### [TGB-CODE-006] [P2] Отсутствие `callback.answer()` и защиты от `message is not modified` в старых фильтрах и пошаговой загрузке UGC
- **Категория:** `TelegramLimit/Crash`
- **Локация:** `backend/app/bot_routers/menu_and_filters.py:L318-L353`, `backend/app/bot_routers/ugc_upload.py:L386-L433,L474-L573`
- **Суть проблемы:**
  1. В `menu_and_filters.py` коллбэк-хендлеры `choose_filter_text` (`L318`), `save_course` (`L335`), `back_to_filters` (`L343`), `reset_filters` (`L349`) не вызывают `await callback.answer()` и не перехватывают `TelegramBadRequest: message is not modified` в `callback.message.edit_text(...)`. Повторное нажатие «Сбросить фильтры» падает с исключением.
  2. В `ugc_upload.py`:
     - `process_type` (`L474`) и `cancel_upload` (`L570`) не вызывают `await callback.answer()` (прогресс-индикатор на кнопке висит до окончания HTTP-загрузки до 180с или до таймаута Telegram). В `process_type` при отсутствии ключа `data["file_id"]` (например, истёк TTL хранилища) возникает неперехваченный `KeyError` (L482).
     - `ugc_prefs_callback` (`L386`) при `action in ("on", "inst")` вызывает `await callback.message.edit_text(...)` без защиты от `TelegramBadRequest`, а при `action == "reset"` (`L423-L430`) не проверяет `response.status_code` от `_ugc_call("DELETE", ...)` — при HTTP 500/404 от backend пользователь всё равно получает ответ «♻️ Настройки загрузки сброшены».
- **Доказательство (PoC / Трассировка / Фактический рендер):**
  - `ugc_upload.py:L423-L430`: `await _ugc_call("DELETE", UGC_PREFS_API, user_id)` (не бросает исключение на статус 500) -> сразу `await callback.answer("Сброшено")`.
  - `menu_and_filters.py:L349-L353`: нет `await callback.answer()`, нет `try/except TelegramBadRequest`.
- **Влияние на студента / систему:** Зависающая «крутилка» на кнопках, ложное подтверждение сброса настроек при ошибке backend и падения при двойном клике.

### [TGB-CODE-007] [P2] Незащищённый вызов `send_chat_action` в поиске и отсутствие `try/except` на Telegram-исключения (`TelegramRetryAfter`, `TelegramForbiddenError`)
- **Категория:** `TelegramLimit/Crash`
- **Локация:** `backend/app/bot.py:L236-L239`, `backend/app/bot_routers/menu_and_filters.py:L215-L216,L253,L307-L314`, `backend/app/bot_routers/common.py:L659`
- **Суть проблемы:** В `menu_and_filters.py:L253` вызов `await _cur_bot.send_chat_action(chat_id=message.chat.id, action="typing")` находится вне блока `try/except`. При `TelegramRetryAfter`, `TelegramForbiddenError` или временном сетевом сбое Telegram API поиск падает до обращения к backend. Аналогично, в `send_html` (`common.py:L659`) повторная отправка plain-text в `except TelegramBadRequest` и `handle_message` (`menu_and_filters.py:L307-L314`) при длине ответа > 4096 символов или сетевой ошибке не имеют глобального `@dp.errors()` перехватчика в `bot.py`.
- **Доказательство (PoC / Трассировка / Фактический рендер):**
  - `menu_and_filters.py:L253` (до `try:` на L261): `await _cur_bot.send_chat_action(chat_id=message.chat.id, action="typing")`.
  - `menu_and_filters.py:L294-L306`: для очень длинного запроса (до 4096 символов в `message.text`) + 5 результатов `response_text` превышает 4096 символов; `TelegramBadRequest` ловится на L307, но `await message.answer(...)` внутри `except` (L310, L314) также не защищён от `TelegramRetryAfter`/`TelegramForbiddenError`.
- **Влияние на студента / систему:** Случайный флуд-контроль или сетевой сбой на `typing` полностью срывает выполнение поискового запроса вместо деградации.

### [TGB-CODE-008] [P1] Риск OOM в `384m`-контейнере при буферизации альбомов и UGC-загрузках в памяти (`_ALBUM_BUFFER`) + потеря активных альбомов при остановке бота
- **Категория:** `Memory/FileSize`
- **Локация:** `backend/app/bot_routers/bot_core.py:L88-L89`, `backend/app/bot_routers/ugc_upload.py:L140-L162,L201-L208,L234-L292`, `backend/app/bot.py:L229-L233`
- **Суть проблемы:**
  1. `_download_document` (`ugc_upload.py:L140-L155`) и `_download_photo` (`L158-L161`) вычитывают файлы полностью в память (`buffer.read()` -> `bytes` до 20 МБ на документ), после чего `httpx` формирует multipart-запрос в памяти (`_send_ugc`, L201-L208).
  2. `_album_add` (`ugc_upload.py:L234-L281`) накапливает в глобальном словаре `_ALBUM_BUFFER` до `_MAX_ALBUM_BUFFERS = 50` альбомов одновременно, каждый из которых может содержать до `flow.MAX_ALBUM_PHOTOS = 40` фото в сырых `bytes`. При одновременной отправке альбомов несколькими студентами суммарный объём буферов в RAM превышает лимит памяти контейнера `bot` (`mem_limit: 384m`).
  3. Задачи `_ALBUM_TASKS` создаются через `asyncio.create_task(_album_flush_later(group))` (`L281`) без регистрации в `_BACKGROUND_TASKS` (`bot.py:L229-L233`) — при рестарте контейнера буферизированные фото пользователей отбрасываются без ответа.
- **Доказательство (PoC / Трассировка / Фактический рендер):**
  - `bot_core.py:L88`: `_MAX_ALBUM_BUFFERS = 50`, `_ALBUM_TTL_SECONDS = 60.0`; `tg_upload_flow.py:L16`: `MAX_ALBUM_PHOTOS = 40`.
  - `ugc_upload.py:L274-L275`: `if len(entry["items"]) < flow.MAX_ALBUM_PHOTOS: entry["items"].append(item)`, где `item` содержит `bytes` фото целиком.
  - 10 параллельных альбомов по 20 фото (по ~1.5 МБ) = ~300 МБ только в `_ALBUM_BUFFER`, не считая процесса Python, `aiogram` и буферов `httpx`.
- **Влияние на студента / систему:** Падение контейнера `bot` по OOMKilled (`Exit 137`) при параллельных загрузках альбомов/крупных документов и тихая потеря файлов при рестарте.

### [TGB-CODE-009] [P3] В `library.send_material_file` отсутствует кэширование `telegram_file_id` и при `not api_path` выводится ложное сообщение о размере «> 45 МБ»
- **Категория:** `Memory/FileSize`
- **Локация:** `backend/app/bot_routers/library.py:L360-L476`
- **Суть проблемы:** Потоковое скачивание на диск (`tempfile.mkstemp`, чанки 64 КБ, `L404-L450`) корректно защищает RAM от OOM. Однако:
  1. При условии `if not api_path or size > c.MAX_DOWNLOAD_BYTES:` (`L376`) выводится фиксированный текст `f"📦 Файл «...» больше 45 МБ ({c.fmt_size(size)}) — Telegram не примет его в чат."` даже если `api_path == ""` (например, отсутствует `url` и `id` файла при `size == 0` / «—»).
  2. Отсутствует кэширование `telegram_file_id` после успешного `bot.send_document` — каждое скачивание одного и того же популярного файла разными студентами заново тянет до 45 МБ через backend и диск.
- **Доказательство (PoC / Трассировка / Фактический рендер):**
  - `library.py:L376-L381`: `if not api_path or size > c.MAX_DOWNLOAD_BYTES:` -> текст всегда утверждает, что файл «больше 45 МБ».
  - `library.py:L464-L469`: возвращаемый объект `Message.document.file_id` от `bot.send_document` никак не сохраняется.
- **Влияние на студента / систему:** Дезинформирующее сообщение при отсутствии пути к файлу и избыточная нагрузка на сеть/диск backend при повторных скачиваниях.

### [TGB-CODE-010] [P2] Ошибки UI и валидации в админ-модерации (`_patch_card` редактирует не то сообщение, `ugcmod:*` трактует неизвестный action как `reject`)
- **Категория:** `BotSecurity/Auth`
- **Локация:** `backend/app/bot_routers/admin_moderation.py:L108-L120,L163-L195,L285-L333`, `backend/app/bot_routers/admin_panel.py:L250-L275`
- **Суть проблемы:**
  1. Все админ-хендлеры в `admin_panel.py` и `admin_moderation.py` корректно проверяют `_is_admin(...)`, однако при уточнении предмета/преподавателя (`tgmod:subject`, `tgmod:teacher` -> `admin_moderation.py:L285-L309`) бот отправляет **новое** сообщение «Выберите предмет/преподавателя». Когда админ нажимает на нём `tgmod:teacher_set:...` или `tgmod:skip_teacher:...`, `_resolve()` вызывает `_patch_card(callback, status)` (`L195`), который редактирует и удаляет кнопки у **временного сообщения**, оставляя исходную карточку материала в админ-чате нетронутой с активными кнопками `Одобрить / Отклонить`.
  2. В `admin_panel.py:L263-L273` (`ugc_moderation_callback`) используется бинарное ветвление `if action == "approve": ... else: ... /reject`. Любой непредвиденный `action` с префиксом `ugcmod:` (кроме `approve`) автоматически вызывает `POST /moderation/{id}/reject` (удаление материала).
- **Доказательство (PoC / Трассировка / Фактический рендер):**
  - `admin_moderation.py:L289-L292`: `await callback.message.answer(...)` создаёт новое сообщение -> при нажатии на кнопку этого нового сообщения `callback.message` указывает на него, а не на исходную карточку; `_patch_card` (L110) правит только `callback.message`.
  - `admin_panel.py:L263-L273`: `if action == "approve": ... else: response = await ... /reject`.
- **Влияние на студента / систему:** В админ-чате остаются «висящие» необработанные карточки с активными кнопками после модерации с уточнением, а опечатка/нестандартный `action` в `ugcmod:` приводит к отклонению материала.

### [TGB-CODE-011] [P1] Потеря/дублирование жалоб, алертов и карточек модерации при сбоях API/Telegram в фоновых воркерах
- **Категория:** `RaceCondition/Album`
- **Локация:** `backend/app/bot_routers/background_workers.py:L138-L169,L219-L271,L292-L350`, `backend/app/bot_routers/alerts_worker.py:L97-L119,L154-L160`
- **Суть проблемы:**
  1. В `reports_poll_once` (`background_workers.py:L219-L271`):
     - Если при первом проходе после рестарта `backend` вернул ошибку на `GET /reports` (`L226-L239`), список `items` пуст, но `_REPORTS_SEEDED = True` всё равно выставляется на L256. На следующем тике, когда `backend` отвечает, `seeded == True`, и бот массово пересылает в админ-чат до 20 старых `open`-обращений.
     - `_SEEN_REPORT_IDS.add(rid)` и запись в `bot_state_put(_SEEN_REPORTS_STATE_KEY, ...)` происходят **до** `send_message` (L250-L266). Если `send_message` падает с `TelegramRetryAfter`/таймаутом (L264-L269), жалоба навсегда считается доставленной и теряется. Кроме того, in-memory множество `_SEEN_REPORT_IDS` в отличие от Redis никогда не обрезается по `_SEEN_REPORTS_MAX`.
  2. В `alerts_worker.py:L154-L160` `_should_send_alert` записывает cooldown (на 3600с) **до** вызова `send_message` — при временном сбое Telegram критичный алерт глушится на 1 час.
  3. В `send_moderation_card` (`background_workers.py:L164-L168`) ошибка `POST /scraper/moderation/{item_id}/notified` глушится через `logging.info`, из-за чего уже отправленная карточка с файлом продолжает дублироваться в админ-чат каждые `MODERATION_POLL_SECONDS` (30с).
  4. В `discovery_digest_once` (`L325-L348`) отметка `_LAST_DISCOVERY_DIGEST_AT` и запись в Redis также выполняются до `send_message` — сбой отправки отменяет дайджест на следующие 24 часа.
- **Доказательство (PoC / Трассировка / Фактический рендер):**
  - `background_workers.py:L250-L269`: `_SEEN_REPORT_IDS.add(rid)` -> `await bot_storage.bot_state_put(...)` -> `await _cur_bot().send_message(...)`.
  - `alerts_worker.py:L113-L118` + `L155-L160`: `_LOCAL_COOLDOWNS[alert_key] = now` и `bot_state_put` до `send_message`.
- **Влияние на студента / систему:** Админы пропускают критичные алерты и новые жалобы при кратковременных сбоях Telegram, либо получают шквал старых жалоб/дублей карточек после старта или таймаута.

### [TGB-CODE-012] [P1] Гонки состояния, split-brain и утечка памяти в `BackendHttpStorage` (`storage.py`)
- **Категория:** `RaceCondition/Album`
- **Локация:** `backend/app/bot_routers/storage.py:L32,L49-L152`
- **Суть проблемы:**
  1. **Неатомарный read-modify-write в `update_data`:** `BackendHttpStorage` не переопределяет `update_data()`, используя реализацию `aiogram.fsm.storage.base.BaseStorage` (`get_data()` -> `dict.update()` -> `set_data()`), что порождает два раздельных HTTP-запроса (`GET` + `PUT` через `_STATE_TIMEOUT = 3.0`) без блокировки/CAS. При быстрых параллельных кликах или конкурентной обработке апдейтов одного пользователя обновления затирают друг друга.
  2. **Тихий split-brain и игнорирование ошибок записи:** `bot_state_put` (`L91-L106`) сначала пишет в `_LOCAL_FALLBACK`, затем делает `PUT`. Если backend возвращает `500`/`429`/`403` или падает по таймауту, `bot_state_put` возвращает `False`, но `set_state` (`L132`) и `set_data` (`L145`) полностью игнорируют результат (`bool`). На следующем `get_state`/`get_data` при ответе `200` от backend `_fallback_put` перезапишет локальное состояние устаревшим значением из Redis. И наоборот, любая не-200 ошибка в `bot_state_get` (`L81-L90`, включая 403/500/429) без единого `warning` отбрасывает пользователя на `_LOCAL_FALLBACK`.
  3. **Неограниченный рост `_LOCAL_FALLBACK`:** словарь `_LOCAL_FALLBACK: dict[str, tuple[float, Any]] = {}` (`L32`) удаляет просроченные записи только при повторном чтении того же самого ключа (`L45-L47`). Ключи ушедших пользователей накапливаются в памяти процесса `bot` бессрочно.
  4. **Отсутствие URL-экранирования `key`:** в `L77, L98, L113` ключ подставляется в путь `/internal/bot/state/{key}` напрямую без `urllib.parse.quote`.
- **Доказательство (PoC / Трассировка / Фактический рендер):**
  - `storage.py:L119-L152`: в классе `BackendHttpStorage` реализованы только `set_state`, `get_state`, `set_data`, `get_data`, `close` (нет `update_data`).
  - `storage.py:L132,L145`: `await bot_state_put(...)` без проверки возвращаемого `bool`.
  - `storage.py:L32,L45-L51`: `_fallback_put` только добавляет ключи в `_LOCAL_FALLBACK`, фоновой/лимитной очистки нет.
- **Влияние на студента / систему:** Потеря/откат FSM-шагов при кратковременных ошибках backend или быстрых кликах и постепенная утечка RAM в `384m`-контейнере.


---

## Стык Telegram-бота с Backend, TMA и Docker (`TGB-CODE-013` .. `TGB-CODE-021`)

### [TGB-CODE-013] [P1] Рассинхрон `owner_key` в `upload_prefs` между Telegram-ботом и TMA/сайтом (`ex TGB-BRIDGE-B01`)
- **Категория:** `TMA-Bridge`
- **Локация:** `backend/app/services/upload_prefs.py:L16-L24,L59-L72,L108-L137`, `backend/app/routers/autocomplete.py:L153-L230`, `backend/app/routers/ugc.py:L221-L226`, `backend/app/routers/auth.py:L72-L82`, `frontend/src/pages/UploadPage.tsx:L520-L526`
- **Суть проблемы:** Профиль (`anon_profiles`) и избранное (`anon_favorites`) у студента в Telegram-боте и Telegram Mini App общие за счёт единого `anon_token = tg_anon_token(tg_user_id)` (в БД `user_token_hash = sha256(tg_anon_token(uid))`). Однако для таблицы `upload_prefs` TMA/web-ручки `/me/upload-prefs` используют ключ `owner_key_web(user.token_hash)` вида `web:<sha256(tg_anon_token(uid))>`, а бот (`/internal/upload-prefs`, `/internal/ugc/materials`) использует `tg_owner_key(tg_user_id)` вида `tg:<hmac("upload-prefs:" + uid)[:32]>`. В результате один и тот же студент в TMA и в боте получает две несвязанные записи `upload_prefs`.
- **Доказательство (PoC / Трассировка / Фактический рендер):**
  1. `auth.py:L72-L82`: при входе через TMA выставляется `COOKIE = tg_anon_token(tma_user.user_id)`.
  2. `UploadPage.tsx:L113` вызывает `GET /api/me/upload-prefs` -> `autocomplete.py:L158` передаёт `owner_key_web(user.token_hash)` (`"web:" + value[:64]`).
  3. `bot_routers/ugc_upload.py:L117` вызывает `GET /internal/upload-prefs` с `X-TG-User-Id` -> `autocomplete.py:L199` вызывает `get_prefs_tg(db, x_tg_user_id)` -> `tg_owner_key(uid)` (`"tg:" + digest[:32]`).
  4. `UploadPage.tsx:L524` обещает пользователю синхронизацию с сайтом и Telegram-ботом, но на практике настройки не синхронизируются.
- **Влияние на студента / систему:** Настройки института и предмета, сохранённые на странице `/upload` в TMA, не применяются при отправке файлов в Telegram-бота, и наоборот — настройки из `/settings` бота не подтягиваются в TMA-форму загрузки.

### [TGB-CODE-014] [P1] Кнопка «Запомнить и больше не спрашивать» и выбор института в `/settings` затирают поля `upload_prefs` (`ex TGB-BRIDGE-B02`)
- **Категория:** `TMA-Bridge`
- **Локация:** `backend/app/bot_routers/ugc_upload.py:L124-L129,L427-L455`, `backend/app/services/tg_upload_flow.py:L77-L83`, `backend/app/routers/autocomplete.py:L42-L46,L200-L214`, `backend/app/services/upload_prefs.py:L75-L105`
- **Суть проблемы:** Эндпоинт `PUT /internal/upload-prefs` принимает модель `UploadPrefsIn`, где `institute_id`, `group_id`, `subject_id` по умолчанию равны `None`, а `save_prefs_tg` делает полный `ON CONFLICT DO UPDATE` всех колонок. Бот вызывает `_save_prefs` только с одним изменяемым полем (`skip_prompts=True` или `institute_id=..., skip_prompts=True`), что обнуляет остальные сохранённые поля. Более того, `tg_upload_flow.prefs_ready(prefs)` считает режим готовым только при `bool(prefs.get("institute_id") or prefs.get("group_id"))`.
- **Доказательство (PoC / Трассировка / Фактический рендер):**
  1. Нажатие `ugcpref:on` (`ugc_upload.py:L428`) вызывает `_save_prefs(user_id, skip_prompts=True)` -> `PUT /internal/upload-prefs` с `{"skip_prompts": true}` -> `institute_id=None, group_id=None, subject_id=None, skip_prompts=True`.
  2. На следующей загрузке `flow.prefs_ready(prefs)` (`tg_upload_flow.py:L83`) возвращает `False`, так как `institute_id` и `group_id` равны `None`.
  3. Если ранее в `/settings` был выбран институт, нажатие `ugcpref:on` стирает `institute_id` в `NULL`.
- **Влияние на студента / систему:** Кнопка «✅ Запомнить и больше не спрашивать» после первой загрузки фактически не включает молчаливый режим и стирает ранее выбранный институт/предмет.

### [TGB-CODE-015] [P1] `TG_VERIFIED_COOKIE` (`tg_verified`) выставляется с `SameSite=Lax`, из-за чего не работает в `iframe` Telegram Web (`ex TGB-BRIDGE-B03`)
- **Категория:** `BotSecurity/Auth`
- **Локация:** `backend/app/routers/auth.py:L73-L97`, `backend/app/services/tg_identity.py:L394-L447`, `deploy/Caddyfile:L33`
- **Суть проблемы:** При успешной валидации `initData` в `POST /auth/telegram-webapp` для основной cookie `anon_token` в HTTPS-окружении корректно выставляется `samesite="none"` (для работы внутри cross-site `iframe`), тогда как подписанная cookie `tg_verified` (`TG_VERIFIED_COOKIE`) жёстко выставляется с `samesite="lax"`.
- **Доказательство (PoC / Трассировка / Фактический рендер):**
  - `deploy/Caddyfile:L33` разрешает встраивание TMA в `https://web.telegram.org`, `https://webk.telegram.org`, `https://webz.telegram.org` через `frame-ancestors`.
  - `auth.py:L74-L82`: `COOKIE` -> `samesite="none" if is_https else "lax"`; `auth.py:L89-L97`: `TG_VERIFIED_COOKIE` -> `samesite="lax"` без учёта `is_https`.
  - В `resolve_rate_limit_identity` (`tg_identity.py:L424-L447`) при отсутствии `tg_verified` пользователь классифицируется как `anon_web` вместо `verified_tg`.
- **Влияние на студента / систему:** Студенты, открывающие TMA через Telegram Web, теряют NAT-множитель (`×8`) на общих IP вуза/общежития и принудительно проходят SHA-256 Proof-of-Work при каждом действии записи, несмотря на пройденную проверку `initData`.

### [TGB-CODE-016] [P1] `/internal/bot/state/{key}` возвращает `500` вместо `503` при сбое Redis и содержит мёртвый код в `bot_state_repo.py` (`API-001`, `ex TGB-BRIDGE-B04`)
- **Категория:** `FSM-Collision/StuckState`
- **Локация:** `backend/app/repositories/bot_state_repo.py:L10-L34`, `backend/app/routers/bot_state.py:L43-L76`, `backend/app/redis_client.py:L41-L70`
- **Суть проблемы:** В `bot_state_repo.py` во всех трёх функциях вызывается `client = await get_async_redis()` с проверкой `if client is None: raise RuntimeError("State backend unavailable")`, а `bot_state.py` ловит только `except RuntimeError` для возврата `503`. В действительности `get_async_redis()` (`redis_client.py:L41`) — синхронная функция, всегда возвращающая объект `redis.asyncio.Redis` (никогда `None`). Конструкция `await get_async_redis()` работает в штатном режиме только потому, что `redis.asyncio.Redis` реализует `__await__` (`initialize()`), однако при сбое подключения к Redis выбрасывается `redis.exceptions.RedisError`, не перехватываемый `except RuntimeError`.
- **Доказательство (PoC / Трассировка / Фактический рендер):**
  - Проверка в контейнере `backend`: `inspect.iscoroutinefunction(get_async_redis) -> False`, `hasattr(aioredis.Redis, '__await__') -> True`.
  - Живой запрос из `bot`: `GET http://backend:8000/internal/bot/state/audit_nonexistent_key_123` -> `200 {"found":false,"value":null}`.
  - При сбое Redis выбрасывается `redis.exceptions.ConnectionError` (`RedisError`), минуя `except RuntimeError` в `bot_state.py:L47,L61,L72`.
- **Влияние на студента / систему:** При деградации/перезапуске Redis внутренние запросы бота к `/internal/bot/state/{key}` получают необработанный `500 Internal Server Error` вместо штатного `503 Service Unavailable`.

### [TGB-CODE-017] [P2] В `docker-compose.prod.yml` лимиты `bot` (`384m`, swap=0, `tmpfs 128m`) конфликтуют с параллельной обработкой файлов до 45 МБ и хранением альбомов в RAM (`ex TGB-BRIDGE-B05`)
- **Категория:** `Memory/FileSize`
- **Локация:** `docker-compose.prod.yml:L626-L648`, `backend/app/bot_routers/library.py:L364-L420`, `backend/app/bot_routers/ugc_upload.py:L131-L156,L221-L271`, `backend/app/bot_routers/storage.py:L31,L40-L56`
- **Суть проблемы:** У контейнера `bot` заданы `mem_limit: 384m`, `memswap_limit: 384m` (swap=0) и `tmpfs: /tmp:rw,nosuid,size=128m` (расходуется из RAM cgroup). Три одновременных скачивания в `library.py` по `45 МБ` занимают `135 МБ > 128 МБ` (`ENOSPC`), а в `ugc_upload.py` буферизация до `50 × 40` фото в `_ALBUM_BUFFER` и чтение файлов в RAM суммарно угрожают `OOMKilled`.
- **Доказательство (PoC / Трассировка / Фактический рендер):**
  - `docker-compose.prod.yml:L626-L628,L641-L642`: `tmpfs: - /tmp:rw,nosuid,size=128m`, `read_only: true`, `mem_limit: 384m`, `memswap_limit: 384m`.
  - `common.py:L38`: `MAX_DOWNLOAD_BYTES = 45 * 1024 * 1024`; `bot_core.py:L86-L87`: `_MAX_ALBUM_BUFFERS = 50`.
- **Влияние на студента / систему:** При всплеске параллельных скачиваний крупных PDF или массовой загрузке альбомов фото контейнер `bot` получает `ENOSPC` в `/tmp` либо `OOMKilled` на `384m`.

### [TGB-CODE-018] [P2] Отсутствие валидации `X-TG-User-Id` в internal-ручках и `uploader_hash=None` в `upload_ugc_bot` (`ex TGB-BRIDGE-B06`)
- **Категория:** `BotSecurity/Auth`
- **Локация:** `backend/app/routers/ugc.py:L201-L247`, `backend/app/routers/autocomplete.py:L192-L230`, `backend/app/services/upload_prefs.py:L21-L24,L59-L72,L108-L137`
- **Суть проблемы:** В `/internal/ugc/materials` и `/internal/upload-prefs` заголовок `X-TG-User-Id` объявлен как `Header(default=None)` без валидации на положительный integer (`_parse_positive_int`). При пустом `X-TG-User-Id` `PUT /internal/upload-prefs` отвечает `200 OK` без сохранения (`_prefs_out(None)`). Также `upload_ugc_bot` (`ugc.py:L237`) передаёт `uploader_hash=None` вместо `hash_token(tg_anon_token(x_tg_user_id))` и не передаёт `title_source="filename"` при пустом `title`.
- **Доказательство (PoC / Трассировка / Фактический рендер):**
  - `ugc.py:L202-L211,L237,L242`: `uploader_hash=None`, отсутствует проверка `_parse_positive_int(x_tg_user_id)`.
  - `autocomplete.py:L211`: `return _prefs_out(await save_prefs_tg(db, x_tg_user_id, **payload.model_dump()))`.
- **Влияние на студента / систему:** Материалы, загруженные через бота, не связываются с анонимным аккаунтом автора, а некорректный/отсутствующий `X-TG-User-Id` на `/internal/upload-prefs` маскируется кодом `200 OK` без сохранения данных.

### [TGB-CODE-019] [P2] Протухший `initData` в `sessionStorage` не очищается при `401` и нет поддержки `startapp` deep-link (`ex TGB-BRIDGE-B07`)
- **Категория:** `TMA-Bridge`
- **Локация:** `frontend/src/lib/telegramWebApp.ts:L40-L75`, `frontend/src/context/ProfileContext.tsx:L113-L125`, `backend/app/bot_routers/common.py:L424-L451`
- **Суть проблемы:** `getTmaInitData()` кэширует строку `initData` в `window.sessionStorage["mai_tma_init_data"]`. При протухании `initData` (> `TG_WEBAPP_MAX_AGE_SECONDS` = 24ч) `POST /auth/telegram-webapp` отвечает `401`, но `ProfileContext.tsx:L120-L122` глушит ошибку и не очищает `sessionStorage`. Также на фронтенде отсутствует разбор `tgWebAppStartParam` / `startapp` для deep-links вида `https://t.me/<bot>?startapp=...`.
- **Доказательство (PoC / Трассировка / Фактический рендер):**
  - `telegramWebApp.ts:L60-L66`: возврат кэша из `sessionStorage` без проверки `auth_date` и функции сброса.
  - Поиск по `frontend/src/`: 0 упоминаний `tgWebAppStartParam` / `startapp`.
- **Влияние на студента / систему:** При долго открытой вкладке TMA (> 24 ч) авторизация перестаёт обновляться и спамит `401`, а прямые `startapp`-ссылки не ведут на целевой материал/страницу.

### [TGB-CODE-020] [P2] Прод-конфигурация TMA (`TG_WEBAPP_DATA_SECRET`) и фиктивный `healthcheck` у `bot`; dev-ссылка `http://localhost:5173/upload` (`ex TGB-BRIDGE-B08`)
- **Категория:** `TMA-Bridge`
- **Локация:** `docker-compose.yml:L366`, `docker-compose.prod.yml:L416,L608-L640`, `backend/app/services/tma_auth.py:L42-L59`, `scripts/init_prod_env.py:L25-L44,L118-L122`, `.env.prod.example:L103-L105`
- **Суть проблемы:** В `init_prod_env.py` функция `derive_webapp_data_secret` определена, но не вызывается — без ручного заполнения `TG_WEBAPP_DATA_SECRET` TMA в prod отвечает `503`. В `docker-compose.prod.yml:L634-L640` `healthcheck` контейнера `bot` проверяет `http://backend:8000/health/live` вместо самого процесса бота. В dev `PUBLIC_WEB_URL=http://localhost:5173` просачивается в сообщения бота (`/upload`) и отключает TMA-кнопки.
- **Доказательство (PoC / Трассировка / Фактический рендер):**
  - `docker compose exec -T bot`: `PUBLIC_WEB_URL='http://localhost:5173'`, `WEBAPP_URL=None`.
  - `docker-compose.prod.yml:L638`: `urllib.request.urlopen('http://backend:8000/health/live', timeout=3)`.
- **Влияние на студента / систему:** В dev-стенде студент в Telegram получает мёртвую ссылку `http://localhost:5173/upload`, а в prod-деплое при пропуске ручного шага TMA деградирует с `503` и зависание бота не детектируется `healthcheck`.

### [TGB-CODE-021] [P3] Неполный паритет `favorites` в Telegram-боте (только `material` из 4 типов сущностей) (`ex TGB-BRIDGE-B09`)
- **Категория:** `TMA-Bridge`
- **Локация:** `backend/app/routers/profile.py:L139-L217`, `backend/app/repositories/profile_repo.py:L29-L48,L179-L228`, `backend/app/bot_routers/cabinet.py:L92-L97,L194-L224,L320-L330`
- **Суть проблемы:** Backend (`/me/favorites`) корректно хранит и отфильтровывает карантин для всех 4 типов (`group`, `subject`, `teacher`, `material`). Однако `cabinet.py` в боте читает, считает и удаляет только `materials`, полностью игнорируя `groups`, `subjects` и `teachers`, а в `teachers.py` и `tree.py` отсутствуют кнопки добавления в избранное.
- **Доказательство (PoC / Трассировка / Фактический рендер):**
  - `cabinet.py:L92-L97`: фильтрация только `entity_type == "material"`; `cabinet.py:L202`: читает только `payload.get("materials")`.
- **Влияние на студента / систему:** Преподаватели, предметы и группы, сохранённые студентом в TMA или на сайте, не видны в «Моём избранном» бота.
