# Фаза F.5 — Инженерный план переработки Telegram-бота, связки Bot ↔ Backend ↔ TMA и UX (`STUDENT DUMP`)

Статус: **План (готово к реализации)** · Базовый срез: **2026-12-26** (`Alembic head a6b7c8d9e011`, ветка `feature/scraper`).  
Основания: [INDEX Аудита 3](file:///c:/Dev/mai_svalka/docs/audits/03_tgbot_ux/INDEX.md), [01_code_handlers_fsm_security.md](file:///c:/Dev/mai_svalka/docs/audits/03_tgbot_ux/01_code_handlers_fsm_security.md), [02_stress_fsm_albums_chaos.md](file:///c:/Dev/mai_svalka/docs/audits/03_tgbot_ux/02_stress_fsm_albums_chaos.md), [03_screens_ux_impatient_student.md](file:///c:/Dev/mai_svalka/docs/audits/03_tgbot_ux/03_screens_ux_impatient_student.md), [04_modern_tg_bot_blueprint.md](file:///c:/Dev/mai_svalka/docs/audits/03_tgbot_ux/04_modern_tg_bot_blueprint.md), [02_code_services_repos_models.md](file:///c:/Dev/mai_svalka/docs/audits/01a_backend_security_stress/02_code_services_repos_models.md) (`CORE-211..217`).

---

## 1. Цель, границы фазы и полный реестр закрываемых находок

### 1.1. Цель и границы фазы
Цель Фазы F.5 — превратить Telegram-бота `STUDENT DUMP` в надёжный, отказоустойчивый и современный клиент базы МАИ, полностью синхронизированный с Telegram Mini App (TMA) и backend, укладываясь в бюджет контейнера `bot` (`mem_limit: 384m`, `memswap_limit: 384m`, `read_only: true`, `tmpfs: /tmp 128m`) и лимит размера каждого модуля `<= 650 L` (`test_w5_02_architecture_and_contracts.py`).

**Входит в область Фазы F.5:**
- Полное закрытие всех **45 находок Аудита 3** (`TGB-CODE-001..021`, `TGB-STR-001..010`, `TGB-UX-001..014`), всех **9 симптомов владельца** (`BOT-OWN-01..09`), всех **7 бот-находок Аудита 1a** (`CORE-211..217`) и стыковых багов (`API-001`).
- Полная реализация продуктового дизайна по `04_modern_tg_bot_blueprint.md`: бренд `STUDENT DUMP`, 2-рядная Reply-клавиатура, `MenuButtonWebApp`, Smart Omnibox (`0¥`), Inline-режим `@student_dump_bot`, deep-links `start`/`startapp`, `md_to_tg_html` v2 (LaTeX → Unicode), полное ИИ-досье преподавателя, 4 типа избранного, единый стек возврата `nav_back`.
- ООП/модульная декомпозиция раздутых файлов `bot_routers/library.py` (`850 L`) и `bot_routers/common.py` (`769 L`) до `<= 350 L` на модуль.
- Обновление и расширение тестовой матрицы бота и TMA (`backend/tests/**`).

**Зависимости и стыки со смежными фазами (не дублируются, а интегрируются):**
- **Стык с `F.1` (`API-001`):** правка `bot_state_repo.py` / `bot_state.py` (`get_async_redis()` без `await`, `except RedisError` → `HTTP 503`). Если к моменту старта F.5 `F.1` уже влит, шаг `F5-1` верифицирует его контракты; если нет — закрывает синхронно в `F5-1`.
- **Стык с миграцией `M2` (`material_files.telegram_file_id`):** колонка `material_files.telegram_file_id VARCHAR(256)` + internal-ручка сохранения/чтения используются в F.5 как L2-кэш поверх горячего L1 Redis-кэша `bot:tg_file_id:{file_id}`. До применения `M2` (или при её отсутствии на стенде) L1 Redis-кэш работает автономно без падений.
- **Вне границ кода бота (данные БД из `TGB-UX-006`, `TGB-UX-011`):** разовые чистки существующих 17 заголовков `/guillemot*.cyr`, ПДн-названия `ИвченкоМатвей` (`/m/3174`), дублей преподавателей (`#2176`/`#1389`), нулевых сид-веток форума и `64` сложных `legacy`-сканов (`56 residual_pii + 8 scan_too_many_pages`) выполняются штатными скриптами/админ-редактурой данных без изменения логики скрапера. В коде F.5 жёстко ставятся защитные барьеры: блокировка отдачи `legacy` через бота и санитизация отображаемых строк/описаний.

### 1.2. Полный реестр закрываемых находок

#### A. Код, FSM, безопасность и стыки (`TGB-CODE-001..021`, `21/21`)

| ID | Приоритет | Суть проблемы | Целевой подшаг | Основные файлы |
|---|---|---|---|---|
| `TGB-CODE-001` | P0 | `common.router` не подключён в `dp`; `cabinet.py` перехватывает `cb:menu`/`cb:noop` | `F5-1` | `bot.py`, `common.py`, `cabinet.py` |
| `TGB-CODE-002` | P1 | `/start`, `/upload`, `/settings`, админ-команды без `StateFilter("*")` | `F5-2` | `menu_and_filters.py`, `ugc_upload.py`, `admin_panel.py` |
| `TGB-CODE-003` | P1 | `fsm_cancel` без `state.clear()` и шлёт в ЛС; утечка `lb_q`; потеря `ai_teacher_id` | `F5-2` | `menu_and_filters.py`, `library_handlers.py`, `ai_search.py` |
| `TGB-CODE-004` | P2 | Стикеры/голосовые/видео молча игнорируются в FSM; `open_teachers` сразу включает `waiting_query` | `F5-2`, `F5-5` | `menu_and_filters.py`, `teachers.py` |
| `TGB-CODE-005` | P1 | `split_html_safe` не балансирует теги; `safe_edit` не падает в plain-text; потеря хвоста `/ai` | `F5-1`, `F5-6` | `html_formatter.py`, `common.py`, `ai_search.py` |
| `TGB-CODE-006` | P2 | Нет `callback.answer()` и защиты `not modified` в фильтрах/`process_type`/`cancel_upload`; `ugcpref:reset` игнорирует HTTP-ошибку | `F5-1`, `F5-2` | `middlewares.py`, `menu_and_filters.py`, `ugc_upload.py` |
| `TGB-CODE-007` | P2 | Незащищённый `send_chat_action` и отсутствие глобального `@dp.errors()` | `F5-1` | `middlewares.py`, `bot.py`, `menu_and_filters.py` |
| `TGB-CODE-008` | P1 | `_ALBUM_BUFFER` (50 × 40 `bytes` в RAM) и загрузка документов в RAM → OOM в `384m`; задачи альбомов вне `_BACKGROUND_TASKS` | `F5-2` | `ugc_upload.py`, `bot_core.py`, `bot.py` |
| `TGB-CODE-009` | P3 | Нет кэша `telegram_file_id`; при `not api_path` ложное сообщение про «> 45 МБ» | `F5-2` | `library_handlers.py`, `routers/materials.py` |
| `TGB-CODE-010` | P2 | `_patch_card` правит временное сообщение вместо карточки; `ugcmod:*` трактует неизвестный action как `reject` | `F5-6` | `admin_moderation.py`, `admin_panel.py` |
| `TGB-CODE-011` | P1 | `seen`/`cooldown` ставятся до `send_message`; `_REPORTS_SEEDED=True` при сбое `GET /reports`; тихие ошибки `notified` | `F5-1` | `background_workers.py`, `alerts_worker.py` |
| `TGB-CODE-012` | P1 | Неатомарный `update_data` в `BackendHttpStorage`, split-brain, безлимитный рост `_LOCAL_FALLBACK`, нет `quote(key)` | `F5-1` | `storage.py` |
| `TGB-CODE-013` | P1 | Рассинхрон `owner_key` в `upload_prefs`: TMA `web:<sha256>` vs бот `tg:<hmac>` | `F5-3` | `upload_prefs.py`, `routers/autocomplete.py`, `routers/ugc.py` |
| `TGB-CODE-014` | P1 | `ugcpref:on` и `ugcpref:inst` шлют неполный `PUT` и затирают остальные поля `upload_prefs` | `F5-3` | `ugc_upload.py`, `upload_prefs.py`, `routers/autocomplete.py` |
| `TGB-CODE-015` | P1 | Cookie `tg_verified` ставится с `SameSite=Lax` вместо `None` в HTTPS (`iframe` Telegram Web) | `F5-3` | `routers/auth.py` |
| `TGB-CODE-016` | P1 | **`API-001`**: `/internal/bot/state/{key}` возвращает `500` вместо `503` (`await get_async_redis()` + `except RuntimeError`) | `F5-1` | `bot_state_repo.py`, `routers/bot_state.py` |
| `TGB-CODE-017` | P2 | `mem_limit: 384m` + `tmpfs /tmp 128m` конфликтуют с параллельными 45 МБ скачиваниями (`ENOSPC`/OOM) | `F5-2`, `F5-3` | `library_handlers.py`, `ugc_upload.py`, `docker-compose.prod.yml` |
| `TGB-CODE-018` | P2 | Нет валидации `X-TG-User-Id` в `/internal/ugc/materials` и `/internal/upload-prefs`; `uploader_hash=None` | `F5-3` | `routers/ugc.py`, `routers/autocomplete.py`, `tg_identity.py` |
| `TGB-CODE-019` | P2 | Протухший `initData` в `sessionStorage` не очищается при `401`; нет `startapp` (`tgWebAppStartParam`) | `F5-3` | `telegramWebApp.ts`, `ProfileContext.tsx`, `App.tsx` |
| `TGB-CODE-020` | P2 | `init_prod_env.py` не выводит `TG_WEBAPP_DATA_SECRET`; фиктивный `healthcheck` у `bot`; dev-URL `localhost:5173` | `F5-3` | `init_prod_env.py`, `docker-compose.prod.yml`, `docker-compose.yml` |
| `TGB-CODE-021` | P3 | `cabinet.py` читает/удаляет только `materials` из `/me/favorites`, игнорируя `teachers`, `subjects`, `groups` | `F5-5` | `cabinet.py`, `teachers.py`, `tree.py` |

#### B. Стресс- и chaos-находки (`TGB-STR-001..010`, `10/10`)

| ID | Приоритет | Суть проблемы | Целевой подшаг | Основные файлы |
|---|---|---|---|---|
| `TGB-STR-001` | P1 | 3× скачивания `44.5 MiB` = `133.5 MiB > 128m tmpfs` (`ENOSPC`); UGC `19 MiB` даёт `+38.87 MiB` RAM | `F5-2` | `library_handlers.py`, `ugc_upload.py`, `docker-compose.prod.yml` |
| `TGB-STR-002` | P1 | `legacy` PDF `/m/831` (`file_id=829`, `residual_pii`) отдаётся `HTTP 200` и отправляется ботом в чат | `F5-2` | `routers/materials.py`, `schemas.py`, `library_handlers.py` |
| `TGB-STR-003` | P1 | Альбом из 5 PDF (`media_group_id`) в `ugc_document` дробится на 5 заявок | `F5-2` | `ugc_upload.py` |
| `TGB-STR-004` | P2 | При `>50` параллельных альбомов старые молча отбрасываются без ответа пользователю | `F5-2` | `ugc_upload.py` |
| `TGB-STR-005` | P2 | Разная скорость скачивания фото в альбоме перемешивает порядок страниц (`p2` до `p1`) | `F5-2` | `ugc_upload.py` |
| `TGB-STR-006` | P1 | Старые inline-кнопки (`mt:*`, `tr:*` и др.) сохраняют активный FSM («угон контекста») | `F5-2` | `middlewares.py`, роутеры разделов |
| `TGB-STR-007` | P2 | Текст в `UploadStates.waiting_for_file`/`waiting_for_type` даёт `UNHANDLED`; фото → «ожидается текст» | `F5-2` | `ugc_upload.py`, `menu_and_filters.py` |
| `TGB-STR-008` | P1 | Отсутствует `callback.answer()` и перехват Telegram API ошибок в фильтрах/отмене загрузки | `F5-1` | `middlewares.py`, `menu_and_filters.py`, `ugc_upload.py` |
| `TGB-STR-009` | P2 | `safe_edit` не сбрасывает HTML при `can't parse entities`; `RetryAfter`/`Forbidden` роняют хендлеры | `F5-1` | `html_formatter.py`, `common.py`, `middlewares.py`, `bot.py` |
| `TGB-STR-010` | P3 | Сырой `HTTP 451` на английском; в Библиотеке `429`/`451`/`500` маскируются под «не найден» | `F5-1`, `F5-5` | `common.py`, `library_views.py`, `library_handlers.py` |

#### C. UX-находки и симптомы владельца (`TGB-UX-001..014` `14/14` + `BOT-OWN-01..09` `9/9`)

| ID (`TGB-UX` / `BOT-OWN`) | Приоритет | Суть проблемы | Целевой подшаг | Основные файлы |
|---|---|---|---|---|
| `TGB-UX-001` / `BOT-OWN-01` | P1 | Чужой бренд «Студенческий хаб»; пропадает `WebAppInfo` на dev HTTP; мало кнопок TMA | `F5-3`, `F5-4` | `menu_and_filters.py`, `keyboards.py`, `docker-compose.yml` |
| `TGB-UX-002` / `BOT-OWN-02` | P1 | 8-кнопочная Reply (4 ряда), дубль `🏠 Главное меню`, тусклый `➕`, потеря черновика на Форуме | `F5-4`, `F5-5` | `keyboards.py`, `common.py`, `forum.py` |
| `TGB-UX-003` / `BOT-OWN-03` | P1 | Заглушка `🔍 Поиск`, обманчивый placeholder «вопрос…», провал ввода фамилий/групп/вопросов | `F5-4` | `omnibox.py`, `menu_and_filters.py`, `keyboards.py` |
| `TGB-UX-004` / `BOT-OWN-04` | P2 | `1 · И1`, 2 страницы для 13 институтов, нет поиска по шифру с 1-го экрана, `7–10` тапов | `F5-5` | `tree.py`, `common.py` |
| `TGB-UX-005` / `BOT-OWN-05` | P1 | Оборванные кнопки `[:28]`, постоянный `♻️ Сброс`, нет курса/сортировки, потеря контекста «Назад», дубль 6-й кнопки | `F5-5` | `library_views.py`, `library_handlers.py` |
| `TGB-UX-006` | P1 | Карточки: игнор `status='failed'` (`/m/3532`), raw markdown (`/m/243`), сырой URL >45 МБ (`/m/1078`), `/guillemot*.cyr` и ПДн-титул в БД | `F5-5`, `F5-7` | `library_views.py`, `library_handlers.py`, data-скрипт |
| `TGB-UX-007` / `BOT-OWN-06` | P1 | В `➕ Загрузить` сырой URL и `.MD`, нет `/settings` и отмены, сырые ID в `/settings`, мёртвый `UploadStates` | `F5-2`, `F5-3`, `F5-5` | `ugc_upload.py`, `tg_upload_flow.py` |
| `TGB-UX-008` / `BOT-OWN-07` | P1 | 4 паттерна отмены FSM, грязный `fsm_cancel`, мёртвый `FilterStates` | `F5-2` | `menu_and_filters.py`, `bot_core.py`, `teachers.py`, `cabinet.py` |
| `TGB-UX-009` / `BOT-OWN-08` | P1 | В Кабинете только `materials` из 4 типов, активная `cb:gm` без группы, нет сброса/ручного выбора, нет подсказки `-24 → -25` | `F5-5` | `cabinet.py`, `teachers.py`, `tree.py` |
| `TGB-UX-010` / `BOT-OWN-09` | P1 | Пустой Форум с 5 фильтрами по пустоте и потерей категории при возврате | `F5-5` | `forum.py` |
| `TGB-UX-011` | P1 | Карточка преподавателя скрывает `strictness_score`, `aliases`, `requirements_summary`, `exam_tips`; `⭐ без оценки`; обрыв `[:28]` | `F5-5` | `teachers.py` |
| `TGB-UX-012` | P1 | ИИ-ответ: сырой LaTeX, `---`, `###`, таблицы, некликабельные `[1]`..`[N]` без нумерации и фильтрации источников | `F5-6` | `html_formatter.py`, `ai_search.py` |
| `TGB-UX-013` | P2 | Админ-панель: нет `/admin`, сырые метки `other`/`new_subject`, удаление в 1 клик `rep:delete`, `disc:skip` не снимает кнопки | `F5-6` | `admin_panel.py`, `admin_moderation.py`, `moderation_view.py` |
| `TGB-UX-014` | P3 | Срезы `[:28]`/`[:24]` без `…`, 5 форматов префиксов институтов, мёртвый legacy-код | `F5-2`, `F5-5` | `common.py`, `bot_core.py`, роутеры разделов |

#### D. Находки Аудита 1a (`CORE-211..217`, `7/7`)

| ID | Приоритет | Суть проблемы | Целевой подшаг | Основные файлы |
|---|---|---|---|---|
| `CORE-211` | P1 | `BackendHttpStorage` не передаёт `trust_env=False` в `use_async_http_client("bot_state")` | `F5-1` | `storage.py` |
| `CORE-212` | P2 | Неограниченный рост `_LOCAL_FALLBACK` в RAM | `F5-1` | `storage.py` |
| `CORE-213` | P2 | `split_html_safe` разрывает HTML-теги; продолжение ответа ИИ без plain-text fallback | `F5-1`, `F5-6` | `html_formatter.py`, `ai_search.py` |
| `CORE-214` | P2 | `fsm_cancel` делает `set_state(None)` вместо `clear()` и шлёт ответ в ЛС (`from_user.id`) | `F5-2` | `menu_and_filters.py` |
| `CORE-215` | P3 | Двойное HTML-экранирование без `parse_mode="HTML"` в ответе о жалобе (`library.py:651`) | `F5-1` | `library_handlers.py` |
| `CORE-216` | P3 | `unknown_command` игнорируется внутри активных FSM (нет `StateFilter("*")`) | `F5-2` | `menu_and_filters.py` |
| `CORE-217` | P3 | Жёсткий `limit=300` при получении списка групп института без пагинации/проверки `total` | `F5-5` | `routers/structure.py`, `structure_repo.py`, `tree.py`, `cabinet.py` |

---

## 2. Подшаги реализации (`F5-1` .. `F5-7`) по зависимостям

```text
F5-1 (Декомпозиция + Storage/Workers/Middlewares/ErrorBoundary + API-001)
  ├──▶ F5-2 (FSM-контракт + Память/Альбомы/Файлы + legacy-барьер)
  └──▶ F5-3 (Мост Bot ↔ Backend ↔ TMA + upload_prefs + prod healthcheck)
         │
         ▼
       F5-4 (Навигация STUDENT DUMP + Smart Omnibox 0¥ + Deep-links)
         ├──▶ F5-5 (Редизайн экранов: Дерево, Библиотека, Преподы, Кабинет, Форум)
         └──▶ F5-6 (md_to_tg_html v2 + tag-balanced ИИ + Админ-панель + Inline-режим)
                │
                ▼
              F5-7 (Регрессия + Новые unit/chaos/e2e тесты + Чистка данных/документации)
```

| Подшаг | Содержание и зависимости | Критерий приёмки (Gate) |
|---|---|---|
| **F5-1** | **Декомпозиция `common.py`/`library.py`, Error Boundary, `BackendHttpStorage`, `bot_state_repo`, Workers.**<br>1. Вынести из `common.py` (`769 L`) модули `html_formatter.py` и `keyboards.py`; разбить `library.py` (`850 L`) на `library_views.py` + `library_handlers.py` + `library.py` (`<= 250 L`).<br>2. Подключить `bot_common.router` в `dp` (`bot.py`) и удалить перехват `cb:menu`/`cb:noop` из `cabinet.py`.<br>3. Добавить `middlewares.py`: авто-сброс «залипшей» крутилки `CallbackQueryAnswerMiddleware`, регистрация `@dp.errors()` для `TelegramRetryAfter` (1 повтор после `sleep(min(retry_after, 10))`), `TelegramForbiddenError`, `TelegramBadRequest`.<br>4. Исправить `bot_state_repo.py` (`get_async_redis()` без `await`, `except RedisError` → `HTTP 503` в `bot_state.py`), в `storage.py` добавить `trust_env=False`, `quote(key, safe="")`, LRU/TTL-ограничение `_LOCAL_FALLBACK` (`max=2000`), per-key `asyncio.Lock` в `update_data`, проверку возврата `PUT`.<br>5. В `alerts_worker.py` и `background_workers.py` перенести отметки `seen`/`cooldown`/`_LAST_DISCOVERY_DIGEST_AT` строго после успешного `send_message`, не ставить `_REPORTS_SEEDED = True` при сбое всех `GET /reports`.<br>6. Починить `http_error_text` (`451` на русском), `parse_mode="HTML"` в ответе о жалобе (`CORE-215`), обёртку `send_chat_action` в `try/except`. | `cb:menu` сбрасывает FSM; `503` при сбое Redis; `0` падений в Telegram chaos; все модули `<= 650 L`. |
| **F5-2** | **FSM-контракт, удаление legacy и защита памяти (`384m` / `tmpfs 128m`).**<br>1. Добавить `StateFilter("*")` на `/start`, `/upload`, `/settings`, админ-команды и `unknown_command`.<br>2. Перевести `fsm_cancel` на `await state.clear()`, ответ в `callback.message.chat.id` (с fallback при удалённом сообщении).<br>3. Удалить мёртвые `FilterStates`, `FILTER_MAP`, `get_filter_keyboard`, `get_course_keyboard`, `UploadStates`, `get_type_keyboard`, неиспользуемые импорты `ReplyKeyboardRemove` (оставить только если используется на FSM-шагах).<br>4. Добавить авто-сброс активного FSM в middleware/обработчике старых просмотровых inline-кнопок (`mt:*`, `tr:*`, `lb:*`, `tc:*`, `fr:*`, `cb:*`) + единый стек возврата `nav_back`.<br>5. Добавить fallback в текстовых FSM на `F.sticker | F.voice | F.video | F.video_note | F.audio | F.photo | F.document`.<br>6. Внедрить `asyncio.Semaphore(2)` на тяжёлые скачивания, двухуровневый кэш `telegram_file_id` (L1 Redis + L2 `M2` `material_files.telegram_file_id`), исправление сообщения при `not api_path`.<br>7. В `ugc_upload.py` заменить `bytes` в `_ALBUM_BUFFER` на `tempfile.SpooledTemporaryFile(max_size=1_048_576)` (или `file_id` + потоковую выгрузку при flush), склеивать альбомы в `ugc_document` по `media_group_id`, сортировать элементы альбома по `message_id`, отвечать пользователю при переполнении очереди альбомов, регистрировать таски альбомов с безопасным shutdown.<br>8. Закрыть выдачу `sanitization_status == 'legacy'` через бота (передавать статус в `MaterialFileOut` / блокировать в боте и в публичном скачивании для `legacy` с `residual_pii` / `preview_status == 'none'`). | `36/36` старых кнопок сбрасывают чужой FSM; альбом 5 PDF даёт `1` заявку; фото в альбоме идут в порядке `message_id`; `3× 44.5 МБ` не падает с `ENOSPC`; `/m/831` не выдаёт PDF. |
| **F5-3** | **Единый мост Bot ↔ Backend ↔ TMA + Compose/Init.**<br>1. Канонизировать `owner_key` в `upload_prefs.py`: для TG-пользователя использовать `owner_key_web(hash_token(tg_anon_token(uid)))` с прозрачной одноразовой миграцией записей из `tg:<hmac>` и `legacy_tg_owner_key`.<br>2. Реализовать partial merge в `PUT /internal/upload-prefs` (`exclude_unset=True` в `UploadPrefsIn`) и передавать полные поля при обновлении из бота.<br>3. Добавить строгую валидацию `X-TG-User-Id` (`_parse_positive_int` → `400/422` при некорректном заголовке) в `/internal/ugc/materials` и `/internal/upload-prefs`, выставлять `uploader_hash = hash_token(tg_anon_token(uid))` и `title_source="filename"` при пустом `title`.<br>4. В `auth.py` выставить `samesite="none" if is_https else "lax"` на `TG_VERIFIED_COOKIE`.<br>5. В `telegramWebApp.ts` + `ProfileContext.tsx` + `App.tsx`: добавить чтение `tgWebAppStartParam` / `initDataUnsafe.start_param`, валидацию `auth_date` и очистку `sessionStorage` при `401`.<br>6. В `docker-compose.yml` добавить `WEBAPP_URL` (override над `PUBLIC_WEB_URL` для локального HTTPS-туннеля TMA); в `docker-compose.prod.yml` заменить фиктивный `healthcheck` у `bot` на проверку свежести `/tmp/bot_alive`; в `scripts/init_prod_env.py` добавить `--derive-tma` / автовывод `TG_WEBAPP_DATA_SECRET`. | Настройки `/upload` в TMA и `/settings` в боте совпадают; `ugcpref:on` не затирает институт; `tg_verified` уходит в `iframe`; `401` чистит `sessionStorage`. |
| **F5-4** | **Навигация `STUDENT DUMP`, Deep-links и Smart Omnibox (`0¥`).**<br>1. Обновить бренд в `/start` на `STUDENT DUMP`, объединить стартовый экран в 1 сообщение с инлайн-кнопками (`WebAppInfo`, `Выбрать группу`, `Библиотека`, `ИИ-поиск`, `Преподаватели`) и `set_chat_menu_button(MenuButtonWebApp)` при HTTPS.<br>2. Сократить постоянную Reply-клавиатуру до 2 рядов (`[📚 Библиотека][🌳 Дерево МАИ][🤖 ИИ-поиск]` / `[👨‍🏫 Преподаватели][📤 Загрузить][🎓 Кабинет]`), убрать кнопку `🔍 Поиск`, обновить placeholder.<br>3. Добавить разбор deep-links в `/start`: `m_{id}`, `t_{id}`, `g_{id}`, `ai_{query}`.<br>4. Создать `bot_routers/omnibox.py`: детерминированный бесплатный (`0¥`) роутер свободного текста в `StateFilter(None)`: группа (`М\d+[ОЗВ]-...`) → файлы/фото (превью/подтверждение при `not prefs_ready`) → вопрос (`?`/вопросные слова → быстрый поиск + кнопка `🤖 Спросить ИИ`, сохраняя `pending_ai_q`) → преподаватель → материалы/предметы с рядом кнопок `[1]..[5]`. | `0¥` LLM на роутинге любого свободного текста; шифр группы, фамилия и вопрос дают релевантные экраны. |
| **F5-5** | **Редизайн всех разделов и доработка структуры групп (`CORE-217`).**<br>1. **Дерево МАИ (`tree.py`):** 13 институтов на 1 экране в 2 колонки с короткими названиями (`И1 · Авиатехника (348)`, `ПИШ №14 (307)`), кнопка `🔎 Найти группу по шифру` на 1-м экране, скрытие/пометка пустых переходов (`0 мат.`), пагинация `/structure/groups` с `offset` (`CORE-217`).<br>2. **Библиотека (`library_views.py`/`library_handlers.py`):** компактный ряд `[1]..[5]`, фильтр по курсу (`1..6`) и сортировке (`created_at`, `score`, `downloads`, `relevance`), условная кнопка `♻️ Сбросить фильтры`, кнопка `🎓 Материалы моей группы`, контекстный возврат `nav_back`, удаление дубля «Скачать первый файл», чистка markdown в описаниях, честный статус `failed`, `url_btn` для >45 МБ.<br>3. **Преподаватели (`teachers.py`):** отображение `strictness_score`, `aliases`, `requirements_summary`, `exam_tips`; скрытие `⭐ без оценки` при `rating is None`; кнопка `⭐ В избранное`; не переводить в `waiting_query` до клика или не блокировать UGC/команды.<br>4. **Кабинет (`cabinet.py`):** вкладки 4 типов избранного (`materials`, `teachers`, `subjects`, `groups`) + кнопки `⭐` на карточках `tree.py`/`teachers.py`; при `cb:gm` без группы открывать выбор группы; сброс профиля (`DELETE /me/profile`) + выбор Институт+Курс; fallback шифра без суффикса года (`-24 → -25`).<br>5. **Форум (`forum.py`):** при `0` веток скрывать фильтры категорий, сохранять выбранную категорию в `fr:l:1:{cat}`, предупреждать/сохранять состояние при выходе.<br>6. **Загрузка (`ugc_upload.py`, `tg_upload_flow.py`):** формат подсказки без `.MD` (с `JPG/PNG`), кнопки `Настройки`/`Приложение`/`Отмена`, резолвинг имён института/группы/предмета в `/settings`. | `1` экран для институтов; все `[:N]` через `clip_field`; `4` типа в избранном; `5` параметров фильтров в Библиотеке; полное ИИ-досье преподавателя. |
| **F5-6** | **`md_to_tg_html` v2, tag-balanced ИИ-поиск, Админ-панель и Inline-режим.**<br>1. Расширить `md_to_tg_html` в `html_formatter.py`: LaTeX → Unicode (`\int` → `∫`, `\frac{a}{b}` → `(a)/(b)`, индексы `^0..9`/`_0..9`, греческие буквы, операторы), таблицы в `<pre>`, `---`, `###`, `*курсив*`, ссылки.<br>2. Реализовать tag-balanced `split_html_safe` (стек `<b>`, `<i>`, `<code>`, `<pre>`, `<a>`) и plain-text fallback в `safe_edit` и чанках `[1:]` в `ai_search.py`.<br>3. В `ai_search.py` пронумеровать источники `[1]..[N]` в соответствии с кнопками `[1] 📄 ...` и превратить сноски `[N]` в кликабельные ссылки (при HTTPS/публичном URL), фильтровать нерелевантные/дублирующиеся источники; сохранять `ai_teacher_id` при повторном вводе короткого вопроса.<br>4. В `admin_panel.py` + `admin_moderation.py`: добавить команду `/admin` со сводкой и кнопками, исправить `_patch_card` (хранить/передавать `card_message_id` в FSM `state.data` при уточнении предмета/препода), строгий whitelist `ugcmod:approve|reject`, 2-шаговое подтверждение на `rep:delete` (`rep:delconfirm`), `reply_markup=None` в `disc:skip`, человекочитаемые типы/метки в `moderation_view.py`.<br>5. Создать `bot_routers/inline_mode.py`: `@router.inline_query()` для `@student_dump_bot <запрос>` (материалы + преподаватели, `InlineQueryResultArticle`, `cache_time=30`). | Безопасный сплит `<pre>` и формул без `can't parse entities`; inline-результаты в 30 мс; `/admin` и подтверждение `rep:delete`. |
| **F5-7** | **Верификация, обновление тестов, data-фиксы и документация.**<br>1. Обновить устаревшие ассерты в `test_packf2_bot_parity.py`, `test_bot_routing.py`, `test_packe_bot_live.py`, `test_w4_04_bot_hardening.py`, `test_tg_upload_flow.py`.<br>2. Добавить новые тесты (см. §5), прогнать `test_w5_02_architecture_and_contracts.py` (бюджет `<= 650 L` на все модули `bot_routers/*` и 100% `response_model`).<br>3. Отдельной безопасной data-проверкой/фиксом закрыть 17 заголовков `/guillemot*.cyr` и ПДн-название `ИвченкоМатвей` (`/m/3174`), сид-ветки форума (при необходимости).<br>4. Обновить `docs/03_CHANGELOG.md`, `docs/05_CURRENT_STATE.md`, `docs/02_MODULES_OVERVIEW.md`, `docs/01_ARCHITECTURE.md`. | `100%` pass по всем сьютам бота, TMA и архитектуры; дельта `llm_budget` = `0¥` (ИИ замокан в тестах). |

---

## 3. Карта изменений по файлам (`текущие L -> прогноз L <= 650 L`)

Все текущие длины замерены по фактическим файлам на диске (`splitlines()`). Целевой лимит каждого модуля — строго **`<= 650 L`** (ключевые разделяемые модули — `<= 350 L`).

### 3.1. Telegram-бот (`backend/app/bot.py` и `backend/app/bot_routers/`)

| Файл | Статус | Текущие L | Прогноз L | Основные изменения |
|---|---|---:|---:|---|
| `backend/app/bot.py` | Изм. | 239 | ~230 | Регистрация `middlewares`, `bot_common.router`, `omnibox.router`, `inline_mode.router`, `@dp.errors()`, `MenuButtonWebApp`, heartbeat `/tmp/bot_alive`, таски альбомов |
| `backend/app/bot_routers/bot_core.py` | Изм. | 283 | ~210 | Удаление `UploadStates`, `FilterStates`, `FILTER_MAP`, `get_filter_keyboard`, `get_course_keyboard`, `get_type_keyboard`; добавление `WEBAPP_URL` и `TELEGRAM_BOT_USERNAME` |
| `backend/app/bot_routers/common.py` | Разб. | **769** | **~280** | Фасад общих утилит, API-клиентов (`api_get/post/put/delete`), `http_error_text` (включая `451`), `router` (`cb:menu`, `cb:noop`), `nav_back` стек; вынос рендера в `html_formatter.py` и клавиатур в `keyboards.py` |
| `backend/app/bot_routers/html_formatter.py` | **Нов.** | 0 | ~260 | `esc`, `clean_text`, `clip`, `clip_field`, `md_to_tg_html` v2 (LaTeX → Unicode, таблицы), tag-balanced `split_html_safe`, `strip_html_tags`, `safe_edit` с plain-text fallback, `send_html`, `fmt_size/fmt_date` |
| `backend/app/bot_routers/keyboards.py` | **Нов.** | 0 | ~190 | `get_main_keyboard` (2 ряда × 3), `kb`, `btn`, `url_btn`, `webapp_btn`, `tma_web_app_url` (учёт `WEBAPP_URL`), `pager_row`, `pager_custom`, `cancel_row`, `menu_row`, `format_institute_label` |
| `backend/app/bot_routers/middlewares.py` | **Нов.** | 0 | ~140 | `CallbackAnswerMiddleware` (гарантия `answer()`), `AutoResetFsmOnNavMiddleware` (сброс чужих FSM на старых `mt:/tr:/lb:/tc:/fr:/cb:` кнопках), global `error_handler` (`RetryAfter`, `ForbiddenError`, `BadRequest`) |
| `backend/app/bot_routers/storage.py` | Изм. | 156 | ~220 | `trust_env=False` (`CORE-211`), `quote(key)` в URL, LRU/TTL eviction `_LOCAL_FALLBACK` (`max=2000`, `CORE-212`), `asyncio.Lock` per-key для `update_data`, проверка ответа `PUT`, логирование сбоев |
| `backend/app/bot_routers/menu_and_filters.py` | Изм. | 434 | ~210 | Бренд `STUDENT DUMP`, единое приветствие `/start` + deep-links `m_/t_/g_/ai_`, `StateFilter("*")` на команды и `unknown_command` (`CORE-216`), чистый `fsm_cancel` (`state.clear()` + чат сообщения), fallback на медиа в FSM, удаление `FilterStates`/`handle_message` (перенесено в `omnibox.py`) |
| `backend/app/bot_routers/omnibox.py` | **Нов.** | 0 | ~240 | Детерминированный Smart Omnibox (`0¥`): роутинг шифра группы, вопроса (поиск + кнопка ИИ), фамилии преподавателя, предмета/материала с рядом `[1]..[5]` |
| `backend/app/bot_routers/inline_mode.py` | **Нов.** | 0 | ~160 | `@router.inline_query()` для `@student_dump_bot`: выдача материалов и преподавателей через `InlineQueryResultArticle`, `cache_time=30` |
| `backend/app/bot_routers/library.py` | Разб. | **850** | **~140** | Тонкий роутер `library` (`open_library`, `cmd_library`, `library_query_text`, `library_callback`, `material_callback`) + делегирование в `library_views.py` и `library_handlers.py` |
| `backend/app/bot_routers/library_views.py` | **Нов.** | 0 | ~320 | Экран Библиотеки с рядом `[1]..[5]`, курс, сортировка, условный `♻️ Сброс`, кнопка группы, фильтры, карточка материала (очистка md в описании, статус `failed`, скрытие скачивания для `legacy`) |
| `backend/app/bot_routers/library_handlers.py` | **Нов.** | 0 | ~290 | `Semaphore(2)` на скачивание, L1/L2 кэш `telegram_file_id`, `url_btn`/`WebAppInfo` для `>45 МБ`, отказ на `legacy` (`TGB-STR-002`), `vote_material`, `toggle_material_favorite`, `submit_material_report` с `parse_mode="HTML"` (`CORE-215`) |
| `backend/app/bot_routers/tree.py` | Изм. | 556 | ~560 | 13 институтов на 1 экране (2 колонки), кнопка `🔎 Найти группу по шифру` на 1-м экране, пометка/скрытие `0 мат.`, пагинация групп с `offset` (`CORE-217`), кнопка `⭐ В избранное` для группы/предмета, контекст `nav_back` |
| `backend/app/bot_routers/teachers.py` | Изм. | 547 | ~540 | Полное ИИ-досье (`strictness_score`, `aliases`, `requirements_summary`, `exam_tips`), скрытие `⭐ без оценки` при `rating=None`, `⭐ В избранное`, `clip_field` вместо `[:28]`, единая отмена FSM |
| `backend/app/bot_routers/ai_search.py` | Изм. | 260 | ~290 | Обработка `pending_ai_q` из Omnibox, сохранение `ai_teacher_id` при коротком вопросе, кликабельные сноски `[N]` + совпадение номеров с кнопками + фильтрация лишних источников, plain-text fallback для чанков `[1:]` |
| `backend/app/bot_routers/cabinet.py` | Изм. | 369 | ~440 | Удаление перехвата `cb:menu`/`cb:noop`, 4 вкладки избранного (`materials`, `teachers`, `subjects`, `groups`), автопереход `cb:gm → выбор группы` без группы, сброс профиля, ручной выбор Институт+Курс, нечёткий поиск шифра (`-24 → -25`), пагинация групп (`CORE-217`) |
| `backend/app/bot_routers/forum.py` | Изм. | 417 | ~420 | Скрытие фильтров при `0` веток, сохранение категории `fr:l:1:{cat}`, единый выход FSM |
| `backend/app/bot_routers/ugc_upload.py` | Изм. | 573 | ~480 | `SpooledTemporaryFile` в `_ALBUM_BUFFER`, склейка `media_group_id` в `ugc_document`, сортировка по `message_id`, уведомление при переполнении очереди, `StateFilter("*")` на `/upload`/`/settings`, удаление `UploadStates`, превью+подтверждение фото/файла без `prefs_ready`, резолвинг имён в `/settings`, полный merge `upload_prefs` |
| `backend/app/bot_routers/admin_panel.py` | Изм. | 449 | ~430 | Команда `/admin` (сводка + быстрые кнопки), whitelist `ugcmod:approve|reject`, подтверждение на `rep:delete`, `StateFilter("*")` на админ-команды, человеческие метки типов |
| `backend/app/bot_routers/admin_moderation.py` | Изм. | 386 | ~395 | Фикс `_patch_card` по сохранённому `card_message_id`, `reply_markup=None` на `disc:skip`, защита `ModerationStates` |
| `backend/app/bot_routers/alerts_worker.py` | Изм. | 188 | ~195 | Перенос установки cooldown строго после успешного `send_message`, обновление heartbeat `/tmp/bot_alive` |
| `backend/app/bot_routers/background_workers.py` | Изм. | 364 | ~380 | `_REPORTS_SEEDED` только при хотя бы одном успешном ответе, перенос `_SEEN_REPORT_IDS`/`_LAST_DISCOVERY_DIGEST_AT` после `send_message`, ограничение `_SEEN_REPORT_IDS` в памяти, логирование ошибки `/notified` |

### 3.2. Backend, Frontend, Инфраструктура и Тесты

| Файл | Статус | Текущие L | Прогноз L | Основные изменения |
|---|---|---:|---:|---|
| `backend/app/routers/bot_state.py` | Изм. | 77 | ~85 | Ловить `(RuntimeError, RedisError)` → `HTTP 503` (`TGB-CODE-016` / `API-001`) |
| `backend/app/repositories/bot_state_repo.py` | Изм. | 34 | ~35 | Вызов `get_async_redis()` без `await`, `ping`/обработка `RedisError` |
| `backend/app/routers/auth.py` | Изм. | 126 | ~128 | `samesite="none" if is_https else "lax"` для `TG_VERIFIED_COOKIE` (`TGB-CODE-015`) |
| `backend/app/routers/autocomplete.py` | Изм. | 233 | ~255 | Валидация `X-TG-User-Id` (`_parse_positive_int` → `400`), `exclude_unset` partial merge в `PUT /internal/upload-prefs` |
| `backend/app/services/upload_prefs.py` | Изм. | 167 | ~210 | Унификация `owner_key` через `owner_key_web(hash_token(tg_anon_token(uid)))` + миграция старых `tg:<hmac>` записей; `merge_prefs_tg` |
| `backend/app/routers/ugc.py` | Изм. | 262 | ~275 | Валидация `X-TG-User-Id` в `/internal/ugc/materials`, передача `uploader_hash=hash_token(tg_anon_token(uid))` и `title_source` |
| `backend/app/services/tg_upload_flow.py` | Изм. | 162 | ~180 | Человекочитаемый `settings_text(prefs, names=...)`, форматированный список разрешённых форматов |
| `backend/app/routers/materials.py` | Изм. | 634 | ~645 | Добавить `sanitization_status` (или `download_allowed: bool`) в `MaterialFileOut` (`schemas.py`); внутренний эндпоинт/кэш `telegram_file_id` (при необходимости — в `internal` роутер, не раздувая `materials.py` > 650 L!) |
| `backend/app/schemas.py` | Изм. | 163 | ~168 | Поле `sanitization_status: str = "clean"` (или `download_allowed: bool = True`) и `telegram_file_id: str | None = None` (опционально) в `MaterialFileOut` |
| `backend/app/routers/structure.py` | Изм. | 224 | ~228 | Опциональный `offset: int = Query(default=0, ge=0)` в `GET /structure/groups` (`CORE-217`) |
| `backend/app/repositories/structure_repo.py` | Изм. | 340 | ~345 | Поддержка `OFFSET :off` в `_GROUPS_SQL` (`CORE-217`) |
| `frontend/src/lib/telegramWebApp.ts` | Изм. | 110 | ~155 | `clearTmaInitData()`, проверка `auth_date` перед возвратом кэша, `getTmaStartParam()` (`tgWebAppStartParam` / `initDataUnsafe.start_param`) |
| `frontend/src/context/ProfileContext.tsx` | Изм. | 330 | ~340 | Сброс `clearTmaInitData()` при `401` от `/auth/telegram-webapp` (`TGB-CODE-019`) |
| `frontend/src/App.tsx` | Изм. | 149 | ~170 | Компонент `TmaStartParamRedirect` (роутинг `m_{id}`, `t_{id}`, `g_{id}`, `upload`, `ai_{q}` из `startapp`) |
| `scripts/init_prod_env.py` | Изм. | 130 | ~155 | Флаг `--derive-tma` / автозаполнение `TG_WEBAPP_DATA_SECRET` из `TELEGRAM_BOT_TOKEN` (`TGB-CODE-020`) |
| `docker-compose.yml` | Изм. | 441 | ~443 | Переменная `WEBAPP_URL=${WEBAPP_URL:-}` для сервиса `bot` |
| `docker-compose.prod.yml` | Изм. | 850 | ~855 | Честный `healthcheck` процесса `bot` (`/tmp/bot_alive` `< 60s`) + `TELEGRAM_BOT_USERNAME` |
| `backend/tests/test_packf2_bot_parity.py` | Изм. | 1270 | ~1380 | Обновление под `STUDENT DUMP`, 2-рядную Reply, новые кнопки + тесты `cb:menu`, 4 типов избранного, курсов/сортировки |
| `backend/tests/test_bot_routing.py` | Изм. | 423 | ~480 | Обновление под `STUDENT DUMP`, `StateFilter("*")` на команды и `unknown_command`, Smart Omnibox |
| `backend/tests/test_packe_bot_live.py` | Изм. | 721 | ~790 | Обновление под `STUDENT DUMP`, удаление `UploadStates`, тест альбома PDF + сортировки `message_id` |
| `backend/tests/test_w4_04_bot_hardening.py` | Изм. | 185 | ~240 | Проверка `RedisError -> 503`, `trust_env=False`, LRU `_LOCAL_FALLBACK`, `update_data` lock, `split_html_safe` баланса тегов |
| `backend/tests/test_w4_05_tma_auth.py` | Изм. | 316 | ~350 | Проверка `SameSite=None` для `tg_verified` в HTTPS, `WEBAPP_URL` в `tma_web_app_url` |
| `backend/tests/test_tg_upload_flow.py` | Изм. | 139 | ~165 | Проверка `settings_text` с именами справочников, `merge` контракта |
| `backend/tests/test_f5_bot_redesign_chaos.py` | **Нов.** | 0 | ~380 | Комплексный автотест F.5: chaos Telegram API (`BadRequest`, `RetryAfter`, `Forbidden`), матрица 18 FSM × старых кнопок, `legacy`-барьер `/m/831`, `Semaphore(2)` + `telegram_file_id`, `md_to_tg_html` v2 (LaTeX/таблицы), Smart Omnibox (`0¥`), Inline-режим, `upload_prefs` canonical key + partial merge |
| `backend/tests/test_w5_02_architecture_and_contracts.py` | Изм. | 318 | ~330 | Включить **все** `bot_routers/*.py` (вкл. `common`, `library*`, `omnibox`, `inline_mode`, `middlewares`) в `test_module_size_budgets` (`<= 650 L`) |

---

## 4. Конкретная инженерная механика

### 4.1. Middleware, Global Error Boundary и единый FSM-контракт
1. **Порядок роутеров в `bot.py`:**
   ```python
   dp.update.outer_middleware(ErrorBoundaryMiddleware())  # или @dp.errors() + CallbackAnswerMiddleware
   dp.callback_query.middleware(CallbackAnswerMiddleware())
   dp.callback_query.middleware(AutoResetFsmOnNavMiddleware())

   dp.include_router(bot_common.router)          # cb:menu, cb:noop (ПЕРВЫМ среди callback!)
   dp.include_router(_menu_filters.pre_router)   # StateFilter("*") Reply-кнопки и команды /start,/tree,/library,/ai,/teachers,/forum,/cabinet
   dp.include_router(_ugc_upload.router)         # StateFilter("*") /cancel, /upload, /settings, ugcpref:*
   dp.include_router(_admin_panel.router)        # StateFilter("*") /admin, /mod, /reports, /discover, /add_*
   for r in (_tree, _library, _teachers, _ai, _forum, _cabinet):
       dp.include_router(r.router)
   dp.include_router(_inline_mode.router)        # @router.inline_query()
   dp.include_router(_omnibox.router)            # F.text в StateFilter(None) (Smart Omnibox 0¥)
   dp.include_router(_ugc_upload.fsm_router)     # StateFilter(None) F.photo | F.document
   dp.include_router(_admin_panel.callbacks_router)
   dp.include_router(fallback_router)          # StateFilter("*") нетекст в FSM + unknown_command
   ```
2. **Гарантия `callback.answer()` и Error Boundary (`middlewares.py`):**
   - `CallbackAnswerMiddleware` оборачивает `await handler(event, data)` в `try ... finally`: если хендлер не ответил на `CallbackQuery` сам (флаг `data["_cb_answered"]` или перехват исключения), в `finally` вызывается `await answer_callback(event)` с `suppress(Exception)`. Это полностью исключает «вечную крутилку» (`TGB-STR-008`, `TGB-CODE-006`).
   - Глобальный `@dp.errors()` ловит:
     - `TelegramRetryAfter`: при чтении/отправке делает `await asyncio.sleep(min(exc.retry_after, 5))` (если задержка ≤ 5 с, иначе уведомляет логом), не падает traceback'ом;
     - `TelegramForbiddenError`: логирует `INFO` (`user blocked bot`), очищает FSM если возможно, не пробрасывает;
     - `TelegramBadRequest`: `"message is not modified"` игнорируется тихо; прочие ошибки логируются `WARNING`, а пользователю при интерактивном апдейте пробует ответить plain-text без HTML.
3. **Авто-сброс активного FSM на старых inline-кнопках (`TGB-STR-006`):**
   - Навигационные и просмотровые префиксы `NAV_RESET_PREFIXES = ("mt:", "tr:", "lb:", "tc:", "fr:", "cb:")` (кроме шагов ввода внутри самого диалога, например `tr:gq:`, `lb:q:`, `tc:wr:`, `tc:rate:`, `fr:new`, `fr:r:`, `cb:grp`, `cb:gq`, которые сами ставят свой целевой `State`).
   - Если перед обработкой `mt:1078` или `tr:i:1` у пользователя активно чужое состояние (например `AiStates.waiting_question` или `ForumStates.waiting_body`), `AutoResetFsmOnNavMiddleware` (или helper в начале хендлера) проверяет `current_state = await state.get_state()` и сбрасывает его (`await state.clear()`) до вызова хендлера. Никакой «угон» следующего текста в LLM/форум невозможен.
4. **Единый `fsm_cancel`, команды и медиа-fallback:**
   - Все команды (`/start`, `/upload`, `/settings`, `/cancel`, `/admin`, `/mod`, `/reports`, `/discover`, `/add_*`, и `unknown_command`) регистрируются с `StateFilter("*")`.
   - `fsm_cancel` вызывает `await state.clear()`, убирает клавиатуру с карточки отмены (`edit_reply_markup(reply_markup=None)`), и отправляет подтверждение в **`callback.message.chat.id`** (если `callback.message` отсутствует — fallback в `callback.from_user.id` под `except TelegramForbiddenError`).
   - В `fallback_router` на `StateFilter("*")` добавляются хендлеры:
     - `F.photo | F.document` при `current_state is not None` → одно сообщение на `media_group_id` (дедуп через короткий TTL-set `(chat_id, media_group_id)` на 10с, чтобы альбом из 10 фото не спамил 10 ответов!);
     - `F.sticker | F.voice | F.video | F.video_note | F.audio` при `current_state is not None` → `"⚠️ Сейчас ожидается текстовый ввод. Напишите сообщение или нажмите /cancel."`.
5. **Единый стек `nav_back`:**
   - При переходе в карточку материала `mt:{mid}` или преподавателя `tc:v:{tid}` из списка сохраняем в `state.data["nav_stack"]` (список до 5 последних `callback_data` экранов, например `"lb:p:2:8:0:a:created_at:0"` или `"tr:sm:12:5:1"`).
   - Кнопка `⬅️ Назад` использует последний валидный элемент стека (`pop`) с детерминированным fallback на `"lb:p:1:0:0:a"`, не сохраняя при этом лишний `lb_q`, если перешли из другого раздела.

### 4.2. Надёжность `BackendHttpStorage`, `bot_state_repo` и фоновых воркеров
1. **Фикс `API-001` (`TGB-CODE-016`):**
   - В `backend/app/repositories/bot_state_repo.py`: убрать `await` перед `get_async_redis()`, добавить `from redis.exceptions import RedisError` и пробрасывать `RedisError` (или оборачивать в `RuntimeError("State backend unavailable") from exc`).
   - В `backend/app/routers/bot_state.py`: ловить `(RuntimeError, RedisError)` и возвращать `HTTPException(status_code=503, detail="State backend unavailable")`.
2. **`BackendHttpStorage` (`storage.py`, `TGB-CODE-012`, `CORE-211`, `CORE-212`):**
   - Все вызовы `use_async_http_client("bot_state", client_cls=_REAL_ASYNC_CLIENT, trust_env=False, timeout=_STATE_TIMEOUT)` передают `trust_env=False`.
   - Ключи URL-экранируются через `urllib.parse.quote(key, safe=":")`.
   - `_LOCAL_FALLBACK`: заменить на `OrderedDict[str, tuple[float, Any]]` с лимитом `_MAX_FALLBACK_ENTRIES = 2000`; при вставке вытеснять просроченные ключи и, если размер ≥ 2000, удалять самый старый (LRU).
   - Атомарный `update_data`: в `BackendHttpStorage` держать слабый/LRU словарь `_KEY_LOCKS: dict[str, asyncio.Lock]` (ограниченный `max=2000` или `WeakValueDictionary`); переопределить `update_data(key, data)` под `async with lock:` (`get_data -> merge -> set_data`).
   - В `bot_state_put`: проверять `resp.status_code == 200`; при не-200 логировать `WARNING` (`bot_state_put failed status=...`) без тихого сокрытия сбоев.
3. **Фоновые воркеры (`TGB-CODE-011`):**
   - **`alerts_worker.py`:** разделить `_is_cooldown_active(key, now)` (только чтение локально + Redis) и `_mark_cooldown(key, now)`. Запись в `_LOCAL_COOLDOWNS` и `bot_state_put` выполнять **строго после** успешного `await _cur_bot().send_message(...)`.
   - **`background_workers.py`:**
     - `reports_poll_once`: отслеживать флаг `any_fetch_ok`; `_REPORTS_SEEDED = True` выставлять только если `any_fetch_ok is True`; добавлять `rid` в `_SEEN_REPORT_IDS` и сохранять в `bot_state_put` **только после** успешной отправки (или на первом тике для не-`auto_quarantined` тикетов); ограничивать `_SEEN_REPORT_IDS` в памяти до `_SEEN_REPORTS_MAX = 500` (не только при сериализации в Redis!).
     - `send_moderation_card`: при ошибке `POST /scraper/moderation/{id}/notified` логировать `WARNING` и держать короткий локальный TTL-сет `_RECENTLY_NOTIFIED` (на 300 с), чтобы не спамить карточками до восстановления backend.
     - `discovery_digest_once`: обновлять `_LAST_DISCOVERY_DIGEST_AT` и `bot_state_put(_DIGEST_STATE_KEY, ...)` строго после успешного `send_message`.

### 4.3. Память (`384m` / `tmpfs 128m`), файлы, альбомы и ПДн-барьер
1. **Защита от `ENOSPC` и OOM при скачивании (`TGB-STR-001`, `TGB-CODE-009`, `TGB-CODE-017`):**
   - Глобальный `DOWNLOAD_SEMAPHORE = asyncio.Semaphore(2)` в `library_handlers.py`: не более `2` одновременных скачиваний в `/tmp` (`2 × 45 МБ = 90 МБ < 128 МБ` `tmpfs`, оставляя запас под heartbeat и буферы UGC).
   - **Двухуровневый кэш `telegram_file_id`:**
     - L1: `bot:tg_file_id:{material_file_id}` через `bot_storage.bot_state_get/put` (TTL 30 дней).
     - L2 (стык с миграцией `M2`): колонка `material_files.telegram_file_id` (если приходит в `MaterialFileOut` или из внутреннего API — используем сразу без скачивания!).
     - При отправке через `bot.send_document(..., document=cached_file_id)` на `TelegramBadRequest` (протухший `file_id`) кэш инвалидируется и выполняется штатная загрузка с сохранением нового `msg.document.file_id`.
   - Если `not api_path` (нет URL/id файла), выводить честное `"📦 Файл временно недоступен для скачивания в чат — откройте страницу материала"`, а не ложное `"больше 45 МБ"`.
2. **ПДн-барьер на `legacy` (`TGB-STR-002`):**
   - В `MaterialFileOut` (`backend/app/schemas.py`, `backend/app/routers/materials.py`) добавить поле `sanitization_status: str` (либо `download_allowed: bool`).
   - В `library_views.py` и `library_handlers.py`: если `sanitization_status == "legacy"` (или `not download_allowed`), **блокировать** кнопку скачивания в чат и возвращать сообщение `"⚠️ Файл проходит проверку приватности и недоступен для скачивания в чат"`.
   - Дополнительно на backend (`materials.py:_serve_file_download`): заблокировать публичное скачивание для `sanitization_status == "legacy"` с `preview_status == "none"` (`64` проблемных скана с `residual_pii`/`scan_too_many_pages`) — `404 File not found` для не-админа.
3. **Потоковые альбомы (`TGB-CODE-008`, `TGB-STR-003`, `TGB-STR-004`, `TGB-STR-005`):**
   - Единый хендлер склейки альбомов для **обоих** типов: и `ugc_photo`, и `ugc_document` проверяют `message.media_group_id` и направляют в `_album_add`. При смешанном/документном альбоме все документы (до `MAX_ALBUM_FILES = 10` / фото до `40`) отправляются **одним** запросом `POST /internal/ugc/materials`!
   - Хранение элементов в `_ALBUM_BUFFER`: вместо сырых `bytes` в RAM хранить `tempfile.SpooledTemporaryFile(max_size=1_048_576)` (в dev `overlay`, в prod `tmpfs`) либо скачивать файлы по `file_id` **в момент flush** с жёстким лимитом, храня в `_ALBUM_BUFFER` только лёгкие метаданные `(message_id, file_id, filename, mime_type, size)` (~200 байт на элемент)!
     - *Преимущество хранения `(message_id, file_id, ...)` в `_ALBUM_BUFFER` со скачиванием через `SpooledTemporaryFile` в момент `_album_flush_later`:* `50` одновременных альбомов по `40` фото занимают в RAM **менее 500 КБ** (вместо 300+ МБ!), а в момент отправки файлы скачиваются последовательно под `DOWNLOAD_SEMAPHORE` и закрываются в `finally`.
   - Перед отправкой элементы альбома **строго сортируются по `message_id`** (`items.sort(key=lambda x: x.message_id)`), что полностью устраняет перемешивание страниц при разной скорости сети (`TGB-STR-005`).
   - При переполнении `_MAX_ALBUM_BUFFERS = 50`: вместо тихого удаления пользователю старого буфера отправляется уведомление `"⚠️ Очередь приёма перегружена, повторите отправку через минуту"`.
   - Активные задачи `_ALBUM_TASKS` очищаются с уведомлением или ожидаются при `on_shutdown()` (`asyncio.gather(..., return_exceptions=True)` с таймаутом 3 с).

### 4.4. Smart Omnibox (`0¥`) и навигация `STUDENT DUMP`
1. **Reply-клавиатура (2 ряда) и `MenuButtonWebApp`:**
   - `get_main_keyboard()` (`keyboards.py`):
     ```python
     [KeyboardButton(text="📚 Библиотека"), KeyboardButton(text="🌳 Дерево МАИ"), KeyboardButton(text="🤖 ИИ-поиск")],
     [KeyboardButton(text="👨‍🏫 Преподаватели"), KeyboardButton(text="📤 Загрузить"), KeyboardButton(text="🎓 Кабинет")],
     ```
     `input_field_placeholder="Предмет, препод, группа или вопрос…"`.
   - В `on_startup()`: при валидном `tma_web_app_url("/")` вызывать `await bot.set_chat_menu_button(menu_button=MenuButtonWebApp(text="📱 Открыть", web_app=WebAppInfo(url=...)))`.
2. **Deep-links в `/start` (`StateFilter("*")`, `TGB-UX-001`, §4.2 Blueprint):**
   - `/start m_{id}` → сразу вызывает `render_material_card(id, user_id)` (с проверкой `id > 0`);
   - `/start t_{id}` → сразу вызывает `render_teacher_card(id, user_id)`;
   - `/start g_{id}` → сразу вызывает `render_group_subjects(id, 1)`;
   - `/start ai_{query}` → сразу запускает `_ask_ai` с декодированным запросом (прошедшим `guard_bot_query`).
   - Без аргумента → **одно** приветственное сообщение `STUDENT DUMP` со встроенными инлайн-кнопками (`WebAppInfo` при HTTPS, `Выбрать группу`, `Библиотека`, `ИИ-поиск`, `Преподаватели`, `Форум`).
3. **Алгоритм Smart Omnibox (`bot_routers/omnibox.py`, `0¥` LLM):**
   - Срабатывает на `F.text, ~F.text.startswith("/"), StateFilter(None)` после `guard_bot_query(text)` и `search_throttle.check(chat_id)`.
   - **Шаг 1 (Шифр группы МАИ):** regex `re.match(r"^[МM]\d+[ОЗВ](?:-\d{1,3}[А-ЯA-Z]{0,3}(?:-\d{2})?)?$", text.strip(), re.I)`. Запрос `GET /structure/groups?q=...&limit=10`. Если пусто при суффиксе `-24`/`-23`, повтор с усечённым префиксом до последнего `-` (`М8О-211БВ`). Вывод кнопок `[👥 <код> → Предметы]` (`tr:s:{gid}:1`) и `[🎓 Сделать моей группой]` (`cb:setg:{gid}`).
   - **Шаг 2 (Учебный вопрос):** `"?" in text` или старт с вопросительных маркеров (`как`, `где`, `что такое`, `почему`, `зачем`, `кто`, `формула`, `метод`, `сдать`, `билет`, `решить`) при `len(words) >= 3`. Параллельный `asyncio.gather`: `GET /materials?q=...&sort=relevance&page_size=5` и (если есть слово с заглавной/длинное слово ≥ 4 симв.) `GET /teachers?q=...&page_size=3`. Сохраняет `pending_ai_q` в `state.update_data(pending_ai_q=text[:500])` (**0¥** до клика!) и выводит результаты + кнопку `[🤖 Спросить ИИ по базе МАИ]` (`ai:ask_pending`).
   - **Шаг 3 (Фамилия преподавателя):** `1 <= len(words) <= 3`, кириллица без цифр и расширений файлов. Параллельно `GET /teachers?q=...&page_size=5` + `GET /materials?q=...&page_size=5`. Если найдены преподаватели — блок `👨‍🏫 Преподаватели` с кнопками `tc:v:{tid}` + ниже `📄 Материалы` с рядом `[1]..[5]`.
   - **Шаг 4 (Предмет / материал):** `GET /materials?q=...&sort=relevance&page_size=5`. Список с типом, предметом и рейтингом + ряд кнопок `[1]..[5]` + кнопка `[🤖 Спросить ИИ по теме]`.
4. **Управляемый приём фото/файлов (`ugc_upload.py`):**
   - Если `prefs_ready(prefs)` → сразу отправляет на проверку (с учётом альбома).
   - Если `not prefs_ready(prefs)` и нет явного режима загрузки: для одиночного файла/альбома (после flush) перед отправкой или сразу после первого приёма можно либо сразу отправлять с кнопкой настройки (сохраняя текущую одношаговую UX-простоту из `test_packe_bot_live.py`!), либо при `UploadConfirm`? *Внимание:* по `test_packe_bot_live.py` (`ugc_document_valid_pending`, `ugc_album_pending`) отправка документа/альбома в `StateFilter(None)` ожидает немедленного `pending` и текста `"модерац"`! Поэтому сохраняем одношаговую отправку по умолчанию для `F.document`/`F.photo` (или делаем confirm опциональным для пустых фото без подписи — но проще и надёжнее уточнить этот момент в тестах `F5-7`, чтобы не ломать ожидание студента «скинул конспект → принят»). Лучше всего: в `StateFilter(None)` при наличии подписи или документа — отправлять сразу (как просит `04_modern_tg_bot_blueprint.md` в одном из сценариев «сразу»), а при случайном одиночном фото без подписи без `prefs_ready` — показать превью-подтверждение `[📤 Загрузить в базу]` / `[⚙️ Настроить]` / `[❌ Отмена]` (и адаптировать тест `test_packe_bot_live.py`, если нужно — там у `album` уже передаётся `caption=album_title`!).

### 4.5. `md_to_tg_html` v2, tag-balanced `split_html_safe` и ИИ-ответ
1. **Конвертер `md_to_tg_html` (`html_formatter.py`, `TGB-UX-012`):**
   - Сначала `html.escape(raw, quote=True)`.
   - Извлечение code blocks (```` ```...``` ````) и inline code (`` `...` ``) в плейсхолдеры `\x00CODE{i}\x00` (формулы внутри кода не трогаем).
   - Конвертация Markdown-таблиц (`| col1 | col2 |` + разделитель `|---|---|`) в выровненный моноширинный `<pre>...</pre>` блок.
   - Конвертация LaTeX → читаемый Unicode (только вне `<pre>`/`<code>`):
     - Снятие обёрток `$$...$$` и `$...$` (а также `\(...\)`, `\[...\]`).
     - Замена символов по словарю (`\int` → `∫`, `\sum` → `∑`, `\prod` → `∏`, `\sqrt` → `√`, `\le`/`\leq` → `≤`, `\ge`/`\geq` → `≥`, `\ne`/`\neq` → `≠`, `\approx` → `≈`, `\infty` → `∞`, `\cdot` → `·`, `\times` → `×`, `\pm` → `±`, `\to`/`\rightarrow` → `→`, `\partial` → `∂`, `\nabla` → `∇`, греческий алфавит `\alpha..\omega`, `\Delta`, `\Sigma`, `\Omega`).
     - Простые дроби `\frac{a}{b}` → `(a)/(b)` (для односложных `a`/`b` можно `a/b`), степени `^{...}` / `^0..9` → `⁰..⁹`, индексы `_{...}` / `_0..9` → `₀..₉`, очистка `\,` / `\;` / `\quad` → пробел.
   - Конвертация заголовков `^#{1,6}\s+(.+)$` → `\n<b>\1</b>`, горизонтальных линий `^-{3,}$` → `──────────`, `**bold**` → `<b>bold</b>`, `*italic*` / `_italic_` (на границах слов) → `<i>...</i>`, списков `^- ` → `• `, ссылок `[label](https?://...)` → `<a href="...">label</a>` (с проверкой URL-схемы `http/https`).
2. **Tag-balanced `split_html_safe(text, limit=3600)` (`TGB-CODE-005`, `CORE-213`):**
   - Поддерживаем стек открытых HTML-тегов (парсинг `<tag ...>` и `</tag>` для `b`, `i`, `u`, `s`, `code`, `pre`, `a`, `blockquote`).
   - При разрезе чанка на границе `cut` (не внутри `&...;` и не внутри `<...>`):
     - дописываем в конец текущего чанка закрывающие теги в обратном порядке (`</pre></b>`);
     - в начало следующего чанка подставляем открывающие теги с их атрибутами (`<b><pre>`).
   - `safe_edit` и цикл отправки чанков `[1:]` в `ai_search._deliver_answer` при `TelegramBadRequest` (кроме `message is not modified`) сбрасываются на `strip_html_tags(chunk)` и отправляют plain-text без падения.
3. **Синхронизация сносок и источников ИИ (`ai_search.py`, `TGB-UX-012`):**
   - Строим карту источников из `payload.get("source_items")` (`1..N`).
   - Если `sources` содержит больше записей, чем `source_items`, сопоставляем по нормализованному названию и фильтруем/нумеруем `[1]..[N]` в точном соответствии с кнопками `[1] 📄 <название>` (`mt:{mid}`).
   - В тексте ответа заменяем `[k]` (где `1 <= k <= len(source_items)` и известен `PUBLIC_WEB_URL`) на кликабельные `<a href="{PUBLIC_WEB_URL}/m/{mid}">[{k}]</a>` (при HTTPS; иначе оставляем `<b>[{k}]</b>`).

### 4.6. Единый мост Bot ↔ Backend ↔ TMA (`TGB-CODE-013..021`)
1. **Единый `owner_key` в `upload_prefs.py` (`TGB-CODE-013`, `TGB-CODE-014`):**
   - Для TG-пользователя вводим `canonical_tg_owner_key(tg_user_id) -> owner_key_web(hash_token(tg_anon_token(tg_user_id)))`.
   - `get_prefs_tg(db, tg_user_id)`: ищет сначала по `canonical_tg_owner_key`, затем при отсутствии — по `tg_owner_key(tg_user_id)` и `legacy_tg_owner_key(tg_user_id)`, мигрируя найденную строку в `canonical_tg_owner_key` и удаляя дубли.
   - `save_prefs_tg` и `delete_prefs_tg`: работают с `canonical_tg_owner_key` (и зачищают старые ключи `tg:*`).
   - **Partial merge (`TGB-CODE-014`):** в `UploadPrefsIn` (`autocomplete.py`) в `PUT /internal/upload-prefs` проверяем `payload.model_fields_set` (или передаём `fields_set: set[str]` в `merge_prefs_tg`): обновляются **только** те поля, которые реально пришли в JSON (`institute_id`, `group_id`, `subject_id`, `skip_prompts`), не обнуляя остальные сохранённые поля! В `ugc_upload.py` при клике `ugcpref:on` и `ugcpref:inst:*` также вызывается этот merge-контракт.
   - В `/internal/ugc/materials` и `/internal/upload-prefs` (`ugc.py`, `autocomplete.py`): парсить `X-TG-User-Id` через `_parse_positive_int` из `tg_identity.py`; при некорректном/пустом заголовке возвращать `HTTP 400` (`Invalid X-TG-User-Id`). В `upload_ugc_bot` передавать `uploader_hash = hash_token(tg_anon_token(uid))` и `title_source="filename"` при пустом `title` (`TGB-CODE-018`).
2. **TMA Cookie и Frontend (`TGB-CODE-015`, `TGB-CODE-019`):**
   - `backend/app/routers/auth.py:89-97`: выставлять `TG_VERIFIED_COOKIE` с `samesite="none" if is_https else "lax"` (идентично `anon_token`).
   - `frontend/src/lib/telegramWebApp.ts`:
     - добавить `clearTmaInitData()` (удаляет `mai_tma_init_data` из `sessionStorage`);
     - проверять `auth_date` внутри кэшированной строки (если старше 23ч — не возвращать протухшее значение из `sessionStorage`);
     - добавить `getTmaStartParam()` (читает `window.Telegram?.WebApp?.initDataUnsafe?.start_param` или query `tgWebAppStartParam`).
   - `frontend/src/context/ProfileContext.tsx`: при ошибке `401` от `authTelegramWebApp` вызывать `clearTmaInitData()`.
   - `frontend/src/App.tsx`: одноразовый редирект по `getTmaStartParam()`: `m_{id}` → `/m/{id}`, `t_{id}` → `/teachers/{id}`, `g_{id}` → `/tree?group_id={id}`, `upload` → `/upload`, `ai_{q}` → `/ai?q=...`.
3. **Инфраструктура (`TGB-CODE-020`):**
   - `docker-compose.yml`: добавить `WEBAPP_URL=${WEBAPP_URL:-}` в `bot.environment`; `tma_web_app_url(path)` использует `WEBAPP_URL` в приоритете над `PUBLIC_WEB_URL` (если задан валидный HTTPS URL, например ngrok-туннель в dev).
   - `scripts/init_prod_env.py`: если в `.env.prod` или env задан `TELEGRAM_BOT_TOKEN`, либо передан `--derive-tma` (обновление существующего файла), автоматически записывать `TG_WEBAPP_DATA_SECRET = derive_webapp_data_secret(token)`.
   - `docker-compose.prod.yml`: `bot` периодически обновляет `/tmp/bot_alive` (раз в 15с в основном event loop); `healthcheck` проверяет `time.time() - float(open('/tmp/bot_alive').read()) < 60`.

### 4.7. Inline-режим `@student_dump_bot`
- Файл `backend/app/bot_routers/inline_mode.py`:
  - `@router.inline_query()` принимает `query = inline_query.query.strip()[:120]`.
  - Цензура через `guard_bot_query(query)` (при отказе — пустой список с `switch_pm_text="Запрос отклонён"`, `cache_time=5`).
  - Пустой запрос → подсказка (`switch_pm_text="Открыть STUDENT DUMP"`, `switch_pm_parameter="start"`).
  - Префикс `препод ` / `п ` или короткий кириллический ввод без цифр: параллельный поиск `GET /teachers?q=...&page_size=5` + `GET /materials?q=...&sort=relevance&page_size=6`.
  - Карточки `InlineQueryResultArticle` (`id="m:{mid}"` / `id="t:{tid}"`):
    - заголовок, описание (предмет, тип, рейтинг, размер / кафедра, отзывы, строгость),
    - `InputTextMessageContent` в HTML,
    - кнопка `[📄 Открыть в боте]` (`https://t.me/{BOT_USERNAME}?start=m_{mid}` или `t_{tid}`) и при HTTPS кнопка `[🌐 Открыть на сайте]` (`{PUBLIC_WEB_URL}/m/{mid}`).
  - Ответ: `await inline_query.answer(results[:10], cache_time=30, is_personal=False)`.

---

## 5. План тестов и критерии приёмки

### 5.1. Обновление существующих тестов (без потери покрытия)

| Тестовый файл | Что корректируется под F.5 |
|---|---|
| `backend/tests/test_packf2_bot_parity.py` | 1. Ожидание бренда `STUDENT DUMP` вместо `"Студенческого хаба"`.<br>2. Проверка новой 2-рядной Reply-клавиатуры (`[Библиотека, Дерево МАИ, ИИ-поиск]` / `[Преподаватели, Загрузить, Кабинет]`).<br>3. Проверка компактных кнопок `[1]..[5]` в Библиотеке и обязательного `cb:menu` (редактирование/сброс FSM).<br>4. Тест кнопки `cb:gm` без группы (переводит в выбор группы вместо ошибки), 4 вкладок избранного, курса и сортировки в Библиотеке, полного досье преподавателя. |
| `backend/tests/test_bot_routing.py` | 1. Обновление строки приветствия `/start` на `STUDENT DUMP`.<br>2. Замена `FilterStates` на актуальное состояние FSM (например, `LibraryStates.waiting_query` / `AiStates.waiting_question`) для проверки `unknown_command` внутри FSM (`StateFilter("*")`, `CORE-216`).<br>3. Проверка маршрутизации команд `/start`, `/upload`, `/settings` из активного FSM (`TGB-CODE-002`). |
| `backend/tests/test_packe_bot_live.py` | 1. Замена `"Студенческого хаба"` на `STUDENT DUMP`.<br>2. Удаление теста legacy `UploadStates.waiting_for_type` (`process_type_send_error`), замена на тест ошибки `_send_ugc` в прямом сценарии или новом подтверждении загрузки.<br>3. Замена `FilterStates` в тесте `fsm_non_text_fallback` на `LibraryStates` / `AiStates`, проверка `fsm_cancel` (`state.clear()` + чат сообщения).<br>4. Добавление теста склейки альбома PDF (`ugc_document` + `media_group_id`) и сохранения порядка по `message_id`. |
| `backend/tests/test_w4_04_bot_hardening.py` | 1. Замена проверок удаляемого `_MAX_ALBUM_BUFFERS`/старого `bot_core` на актуальные контракты `SpooledTemporaryFile` / `trust_env=False` в `storage.py`.<br>2. Unit-тесты tag-balanced `split_html_safe` (`<pre>`, `<b>`, `<a>`), LRU-eviction `_LOCAL_FALLBACK` (`<= 2000`), `RedisError -> 503` на `/internal/bot/state/{key}`. |
| `backend/tests/test_w4_05_tma_auth.py` | Проверка `samesite=none` для `tg_verified` при `PUBLIC_WEB_URL=https://...`, проверка `WEBAPP_URL` в `tma_web_app_url`. |
| `backend/tests/test_tg_upload_flow.py` | Проверка `settings_text` с подставленными именами институтов/групп/предметов и partial merge параметров. |

### 5.2. Новые тесты (файл `backend/tests/test_f5_bot_redesign_chaos.py` + расширение `test_w5_02_architecture_and_contracts.py`)

Все тесты должны выполняться локально и в CI с **дельта расхода DeepSeek = `0.0000000¥`** (запросы `/search/ai` изолированы/замоканы).

1. **P0 `cb:menu` и FSM-матрица (`TGB-CODE-001`, `002`, `003`, `TGB-STR-006`, `CORE-214`, `216`):**
   - Клик `cb:menu` сбрасывает любое активное состояние (и `state.data`, включая `ai_teacher_id`, `lb_q`, `fr_title`).
   - Матрица `6` активных `StatesGroup` × `[mt:1078, tr:i:1, lb:p:1:0:0:a, tc:v:2176, /start, /upload, /settings, /unknown, стикер, голосовое]`: старые inline-кнопки сбрасывают чужой FSM (0 угонов текста в ИИ/форум), команды работают в любом состоянии, медиа не падают и дедуплицируются при альбоме.
   - `fsm_cancel` из группового чата отправляет сообщение в `callback.message.chat.id` (без `TelegramForbiddenError`).
2. **Telegram Chaos & Storage & Workers (`TGB-CODE-005`, `007`, `011`, `012`, `016`, `TGB-STR-008`, `009`, `CORE-211..213`):**
   - Эмуляция `TelegramBadRequest("message is not modified")`, `TelegramBadRequest("can't parse entities")`, `TelegramRetryAfter(1)`, `TelegramForbiddenError` по всем типам хендлеров → `0` необработанных исключений, `100%` закрытых `AnswerCallbackQuery`.
   - `split_html_safe` с вложенными `<pre><b>...</b></pre>` и длинными ссылками: каждый чанк парсится валидным HTML-парсером без незакрытых тегов.
   - `bot_state_repo` при мокнутом `RedisError` → `HTTP 503` (не `500`); `BackendHttpStorage` использует `trust_env=False`, не превышает 2000 ключей в `_LOCAL_FALLBACK`, конкурентный `asyncio.gather` из 20 вызовов `update_data` не теряет ключи.
   - `alerts_poll_once` и `reports_poll_once` при сбое `send_message` не выставляют cooldown / `seen_ids` / `_REPORTS_SEEDED=True`.
3. **Память, альбомы и ПДн-барьер (`TGB-CODE-008`, `009`, `TGB-STR-001..005`):**
   - Альбом из `5` PDF с общим `media_group_id` → ровно `1` вызов `/internal/ugc/materials` с `5` файлами.
   - Фото-альбом с обратной задержкой скачивания (`p1` медленнее `p2`) → файлы в запросе строго в порядке `message_id`.
   - Переполнение очереди `>50` альбомов → уведомление об ограничении без молчаливой потери.
   - `legacy` PDF (`sanitization_status="legacy"`) → отказ в отправке документа ботом (`SendDocument` не вызывается).
   - `DOWNLOAD_SEMAPHORE = Semaphore(2)` ограничивает конкурентные скачивания (`max_concurrent <= 2`); повторное скачивание берёт `telegram_file_id` из кэша (`0` обращений к потоковому скачиванию), а при `wrong file identifier` инвалидирует кэш и перекачивает.
4. **Smart Omnibox (`0¥`) и Inline-режим (`TGB-UX-003`, `012`):**
   - Вход `"М8О-211БВ-25"` (и `"М8О-211БВ-24"`) → роутинг в группы без вызова `/search/ai`.
   - Вход `"Как сдать дифуры Вестяку?"` → быстрый поиск материалов/преподавателя + кнопка `ai:ask_pending`, `0` вызовов `/search/ai` до клика.
   - Вход `"Вестяк"` → выдача преподавателей + материалов.
   - `md_to_tg_html`: `$$c(x) = \int q(x)\,dx$$` → `∫`, без `$$` и сырых `---`; markdown-таблица → `<pre>`.
   - `@student_dump_bot дифуры` → валидные `InlineQueryResultArticle` (`id`, `title`, `input_message_content`, `cache_time=30`).
5. **Мост Bot ↔ Backend ↔ TMA (`TGB-CODE-013..015`, `018`, `021`):**
   - Сохранение `upload_prefs` через `/me/upload-prefs` (TMA-пользователь с `tg_anon_token(uid)`) читается из `/internal/upload-prefs` с `X-TG-User-Id: uid`, и наоборот; старая запись `tg:<hmac>` мигрирует прозрачно.
   - `PUT /internal/upload-prefs` только с `{"skip_prompts": true}` не обнуляет `institute_id` и `subject_id`.
   - `PUT /internal/upload-prefs` с невалидным/пустым `X-TG-User-Id` возвращает `400`, а `POST /internal/ugc/materials` проставляет непустой `uploader_hash`.
   - `POST /auth/telegram-webapp` при HTTPS выставляет `tg_verified` с `SameSite=None; HttpOnly; Secure`.
6. **Архитектура и бюджеты (`test_w5_02_architecture_and_contracts.py`):**
   - Проверка `<= 650 L` на **все** файлы `backend/app/bot.py` и `backend/app/bot_routers/*.py` (включая `common.py`, `library*.py`, `omnibox.py`, `inline_mode.py`, `middlewares.py`).
   - Проверка `100%` `response_model` OpenAPI и AST-чистоты роутеров (`0` нарушений).
