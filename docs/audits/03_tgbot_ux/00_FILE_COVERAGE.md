# 00_FILE_COVERAGE — Чеклист построчного чтения файлов (Аудит 3: Telegram-бот и связка Backend/TMA)

Правило: чекбокс `[ ]` переводится в `[x]` **строго после полного построчного чтения файла от 1-й до последней строки**. Чтение `backend/tests/**` запрещено до 100% закрытия этого списка.

Статус закрытия: **27 / 27 (100%)** — все боевые файлы прочитаны построчно от 1-й до последней строки.

## 1. Ядро и роутеры Telegram-бота (`backend/app/bot.py`, `backend/app/bot_routers/*`)
- [x] `backend/app/bot.py` (`1..239`, 239 L) — точка входа, запуск Dispatcher, регистрация роутеров и воркеров
- [x] `backend/app/bot_routers/__init__.py` (`1..24`, 24 L) — экспорт роутеров и порядок подключения
- [x] `backend/app/bot_routers/bot_core.py` (`1..283`, 283 L) — Bot/Dispatcher/Storage, API-клиент к backend, утилиты
- [x] `backend/app/bot_routers/storage.py` (`1..156`, 156 L) — `BackendHttpStorage` (FSM поверх `/internal/bot/state/{key}`)
- [x] `backend/app/bot_routers/common.py` (`1..769`, 769 L) — общие хелперы, рендер, клавиатуры, лимиты, форматирование
- [x] `backend/app/bot_routers/menu_and_filters.py` (`1..434`, 434 L) — `/start`, главное меню, reply-кнопки, фильтры, поиск
- [x] `backend/app/bot_routers/library.py` (`1..850`, 850 L) — каталог/поиск материалов, карточка, скачивание/отправка файлов, голос/жалобы/избранное
- [x] `backend/app/bot_routers/tree.py` (`1..556`, 556 L) — дерево МАИ (институты, курсы, предметы, группы)
- [x] `backend/app/bot_routers/ai_search.py` (`1..260`, 260 L) — ИИ-поиск `/ai`, FSM, стриминг/рендер ответа
- [x] `backend/app/bot_routers/teachers.py` (`1..547`, 547 L) — поиск преподавателей, карточка, отзывы, пагинация
- [x] `backend/app/bot_routers/forum.py` (`1..417`, 417 L) — форум, треды, посты, FSM
- [x] `backend/app/bot_routers/cabinet.py` (`1..369`, 369 L) — личный кабинет, профиль, группа, избранное
- [x] `backend/app/bot_routers/ugc_upload.py` (`1..573`, 573 L) — загрузка материалов, альбомы (`media_group_id`), FSM
- [x] `backend/app/bot_routers/admin_panel.py` (`1..449`, 449 L) — админ-панель, статистика, управление
- [x] `backend/app/bot_routers/admin_moderation.py` (`1..386`, 386 L) — очередь модерации, аппрув/реджект, жалобы
- [x] `backend/app/bot_routers/alerts_worker.py` (`1..188`, 188 L) — фоновые алерты администраторам
- [x] `backend/app/bot_routers/background_workers.py` (`1..364`, 364 L) — фоновые воркеры и дайджесты

## 2. Стык с Backend и Telegram Mini App
- [x] `backend/app/routers/bot_state.py` (`1..77`, 77 L) — эндпоинты `/internal/bot/state/{key}`
- [x] `backend/app/repositories/bot_state_repo.py` (`1..34`, 34 L) — репозиторий состояния бота
- [x] `backend/app/routers/ugc.py` (`1..262`, 262 L) — приём UGC (в т.ч. из бота)
- [x] `backend/app/services/tg_upload_flow.py` (`1..162`, 162 L) — сервис потоковой загрузки из Telegram
- [x] `backend/app/services/upload_prefs.py` (`1..167`, 167 L) — настройки загрузки по умолчанию (`upload-prefs`)
- [x] `backend/app/services/tg_identity.py` (`1..451`, 451 L) — идентификация и связка TG-пользователя
- [x] `backend/app/services/tma_auth.py` (`1..123`, 123 L) — валидация `initData` Telegram Mini App (`TG_WEBAPP_DATA_SECRET`)
- [x] `frontend/src/lib/telegramWebApp.ts` (`1..110`, 110 L) — клиентская интеграция TMA

## 3. Конфигурация контейнера `bot`
- [x] `docker-compose.yml` (`1..441`, 441 L) — секция `bot`, лимиты памяти (`384m`), env, volumes, depends_on
- [x] `docker-compose.prod.yml` (`1..850`, 850 L) — prod-секция `bot`, сети, least-privilege, read_only/cap_drop

*(Дополнительно в ходе трассировки прочитаны полностью: `backend/app/services/discovery_view.py` 1..105, `backend/app/services/moderation_view.py` 1..192, `backend/app/routers/auth.py`, `backend/app/routers/autocomplete.py`, `backend/app/routers/profile.py`, `backend/app/repositories/profile_repo.py`, `frontend/src/context/ProfileContext.tsx`, `frontend/src/pages/UploadPage.tsx`, `deploy/Caddyfile`, `scripts/init_prod_env.py`.)*
