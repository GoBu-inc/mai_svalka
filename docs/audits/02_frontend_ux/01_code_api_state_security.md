# Поток 1: API-слой, стримы, память, безопасность, контракты и TMA/PoW

Строгий read-only аудит `frontend/src/api/**`, `frontend/src/lib/**`, `frontend/src/context/**`, конфигов и сверка с `backend/app/schemas*.py`.

---


### [FE-API-001] [P0] Утечка подписанного Telegram `tgWebAppData` через URL hash при шаринге и в жалобах
- **Категория:** `ClientSecurity/XSS`
- **Локация:** `frontend/src/lib/telegramWebApp.ts:31-67`, `frontend/src/components/ShareButton.tsx:58`, `frontend/src/components/ReportModal.tsx:91`, `frontend/src/components/BugReportModal.tsx:96`, `backend/app/services/reports_service.py:186-214`
- **Суть проблемы:** При запуске внутри Telegram Mini App без внешнего `telegram-web-app.js` параметры авторизации передаются через `window.location.hash` (`#tgWebAppData=...`). Функция `getTmaInitData()` сохраняет `initData` в `sessionStorage`, но **никогда не удаляет** `#tgWebAppData=...` из `window.location.hash` (например, через `history.replaceState`). Далее `ShareButton` копирует в буфер обмена `window.location.href` целиком, а `ReportModal` и `BugReportModal` отправляют `window.location.href` в поле `page_url`, которое бэкенд `sanitize_page_url` сохраняет в БД `user_reports` вместе с фрагментом `#...`.
- **Доказательство (PoC / Замер / Визуальный факт):**
  1. Открыть TMA с `#tgWebAppData=user%3D%7B%22id%22%3A12345%2C...%7D%26auth_date%3D...%26hash%3D...`.
  2. Нажать «Поделиться» (`ShareButton.tsx:58`: `const url = window.location.href; await copyText(url);`) — в буфере оказывается ссылка с валидной 24-часовой HMAC-подписью пользователя Telegram (`backend/app/routers/auth.py:66`, `tg_webapp_max_age_seconds = 86_400`) и его Telegram PII.
  3. Любой получатель такой ссылки, открыв её в браузере, автоматически выполняет `POST /api/auth/telegram-webapp` (`ProfileContext.tsx:118`) и получает `anon_token` и `tg_verified` cookie жертвы (доступ к профилю, избранному и обходу лимитов/PoW от имени жертвы). При отправке жалобы/бага этот же `#tgWebAppData=...` сохраняется в `user_reports.page_url` (видном админам и в `/reports/export.md`).
- **Как ощущает живой студент:** Поделился ссылкой на конспект или пожаловался на баг из Telegram Mini App — случайно отдал свой профиль, избранное и верифицированную Telegram-сессию другим студентам или в лог обращений.

### [FE-API-002] [P1] Несовпадение контракта `MaterialListItem.description`: поле отсутствует на бэкенде
- **Категория:** `ContractMismatch`
- **Локация:** `frontend/src/api/types.ts:27-44`, `frontend/src/components/MaterialCard.tsx:16,80-84`, `backend/app/schemas.py:85-100`, `backend/app/routers/materials.py:82-99`, `backend/app/routers/search.py:82-100`
- **Суть проблемы:** В TypeScript-интерфейсе `MaterialListItem` поле `description: string | null;` объявлено как обязательное, а `MaterialCard` пытается рендерить `formatMaterialDescription(item.description)`. На стороне бэкенда схема `MaterialListOut` (`backend/app/schemas.py:85-100`) и мапперы в `GET /api/materials` и `GET /api/search` вообще не содержат и не отдают поле `description`.
- **Доказательство (PoC / Замер / Визуальный факт):** В `backend/app/schemas.py:85-100` у `MaterialListOut` 16 полей (`id`, `title`, `teacher`, `discipline`, `type`, `tags`, `score`, `created_at`, `institute`, `course`, `downloads`, `status`, `chunk_count`, `source_kind`, `page_count`, `indexing_notice_code`), `description` отсутствует. В `MaterialCard.tsx:16` `item.description` в рантайме всегда `undefined`, блок описания в карточках каталога `/library` и виджета поиска никогда не появляется, а компилятор `tsc` не предупреждает об этом.
- **Как ощущает живой студент:** В каталоге и результатах поиска у материалов никогда не показывается краткое описание, даже если оно заполнено автором (видно только после перехода внутрь карточки `/m/:id`).

### [FE-API-003] [P1] Контракт `TeacherReview.rating`: бэкенд отдаёт `Decimal` (JSON-строку), фронт типизирует `number | null`
- **Категория:** `ContractMismatch`
- **Локация:** `frontend/src/api/types_knowledge.ts:96-103`, `frontend/src/components/teachers/TeacherReviewsSection.tsx:157-161`, `backend/app/schemas_knowledge.py:72-80`, `backend/app/models_knowledge.py:173`
- **Суть проблемы:** В `backend/app/schemas_knowledge.py:77` поле `TeacherReviewOut.rating` имеет тип `Decimal | None = None` (из колонки `Numeric(3, 1)`), и в `backend/app/main.py` не настроен кастомный числовой сериализатор. В Pydantic v2 `Decimal` сериализуется в JSON как строка (например `"5.0"`), тогда как во фронтенде `TeacherReview.rating` объявлено как `number | null`.
- **Доказательство (PoC / Замер / Визуальный факт):** `TeacherReviewOut` (`backend/app/schemas_knowledge.py:77`) отдаёт `rating: Decimal | None`; при сериализации в JSON приходит `"5.0"`. Текущий рендер в `TeacherReviewsSection.tsx:159` случайно выживает за счёт `Number(review.rating).toFixed(1)`, но контракт `types_knowledge.ts:100` (`rating: number | null`) ложный: прямой вызов `review.rating.toFixed(1)` или строгое сравнение `=== 5` в любом новом/существующем коде даст `TypeError` или `false`.
- **Как ощущает живой студент:** Сейчас оценка маскируется через `Number(...)`, но при любом прямом обращении к числу по TS-контракту UI упадёт с ошибкой времени выполнения.

### [FE-API-004] [P1] Несоответствие nullability в `UgcUploadResult` (`url`, `page_count`, `tags`)
- **Категория:** `ContractMismatch`
- **Локация:** `frontend/src/api/types.ts:242-250`, `backend/app/schemas_api.py:293-300`
- **Суть проблемы:** В `backend/app/schemas_api.py:293-300` поля `url: str | None = None`, `page_count: int | None = None`, `tags: list[str] | None = None` в ответе `POST /api/ugc/materials` могут иметь значение `null`. В `frontend/src/api/types.ts:242-250` эти поля описаны как `url?: string; page_count?: number; tags?: string[];` (без `| null`), что неверно при включённом `"strict": true` в `tsconfig.json`.
- **Доказательство (PoC / Замер / Визуальный факт):** Когда `page_count` или `tags` не применимы (например, при `rejected` или загрузке без тегов), FastAPI сериализует их в JSON как `"page_count": null, "tags": null`. Любая проверка вида `if (result.tags !== undefined)` или `result.tags.length` (после дефолта параметра `tags = []`, который в JS не срабатывает на `null`!) приведёт к `TypeError: Cannot read properties of null`.
- **Как ощущает живой студент:** Риск падения страницы загрузки материала при обработке ответа сервера с `null` в опциональных полях.

### [FE-API-005] [P1] Гонка состояний в `ProfileContext`: быстрые клики по «Избранному» и перезапись профиля без `AbortController`
- **Категория:** `RaceCondition/State`
- **Локация:** `frontend/src/context/ProfileContext.tsx:137-150, 189-286`, `frontend/src/lib/telegramWebApp.ts:40-67`
- **Суть проблемы:**
  1. `toggleFavorite` (`ProfileContext.tsx:189-231`) вычисляет `wasFavorite` из замыкания `favorites` текущего рендера и отправляет `POST`/`DELETE` без сериализации/очереди по ключу `(entityType, entityId)`. При быстром двойном клике по кнопке «Избранное» два запроса уходят параллельно с противоречивыми действиями или оба читают старое состояние, а порядок завершения на сервере не гарантирован.
  2. Методы `refreshProfile`, `saveGroupProfile`, `saveManualProfile`, `resetProfile` (`ProfileContext.tsx:137-150, 233-286`) не используют `AbortController` или счётчик эпохи запроса: медленный `getMyProfile()` / `refreshProfile()` может прийти позже `saveGroupProfile()` / `resetProfile()` и перезаписать свежий профиль устаревшими данными.
  3. В `ProfileContext.tsx:114-125` при неуспешной TMA-синхронизации (`401` на протухшем `initData` > 24 ч или `503`) закешированный в `sessionStorage.mai_tma_init_data` токен не очищается.
- **Доказательство (PoC / Замер / Визуальный факт):** В `ProfileContext.tsx:191`: `const wasFavorite = favoriteKeysHas(favorites, entityType, entityId);` — если дважды кликнуть `FavoriteStar` до перерендера/ответа, оба вызова могут попасть в одинаковую ветку или породить race между `addFavorite` и `removeFavorite`. В `saveGroupProfile`/`resetProfile`/`refreshProfile` отсутствует проверка актуальности запроса (`seq`/`AbortController`).
- **Как ощущает живой студент:** При двойном нажатии на звёздочку «Избранное» индикатор на UI может показывать противоположное тому, что реально сохранилось в БД; при быстрой смене/сбросе группы в кабинете может вернуться старая группа.

### [FE-API-006] [P1] Гонка фильтров и сломанный сброс `subject_id` при смене института на `LibraryPage`
- **Категория:** `RaceCondition/State`
- **Локация:** `frontend/src/pages/LibraryPage.tsx:114-198, 271-278`
- **Суть проблемы:** При смене института в селекте `DarkSelect` (`LibraryPage.tsx:274`) вызывается `updateParams({ institute_id: next || null })` **без сброса `subject_id: null`** (в отличие от `TeachersPage.tsx:327-333`). Из-за этого:
  1. Эффект загрузки каталога (`LibraryPage.tsx:167-198`) мгновенно отправляет лишний запрос `GET /materials?institute_id=NEW&subject_id=OLD` со старым предметом от другого института, показывая 0 результатов, пока параллельный эффект `getSubjectsPage` ещё загружает предметы.
  2. Сброс невалидного `subject_id` в эффекте предметов (`LibraryPage.tsx:139-151`) срабатывает только при `total <= items.length` (то есть `<= 100` предметов). Если у выбранного института больше 100 предметов (`limit: 100`), условие `total <= items.length` ложно, а `include_id` принудительно добирает старый предмет в список — в итоге старый `subject_id` вообще не сбрасывается.
  3. В `.then(...)` эффекта предметов (`LibraryPage.tsx:132-133`, а также `TeachersPage.tsx:140-141` и `UploadPage.tsx:151-152`) нет проверки `if (controller.signal.aborted) return;`.
- **Доказательство (PoC / Замер / Визуальный факт):** Сравнение `LibraryPage.tsx:274` (`onValueChange={(next) => updateParams({ institute_id: next || null })}`) и `LibraryPage.tsx:142` (`total <= items.length`) с `TeachersPage.tsx:329-331` (`updateParams({ institute_id: next || null, subject_id: null })`).
- **Как ощущает живой студент:** Выбрал предмет в институте №3, затем переключил институт на №8 — каталог сначала мигает «Ничего не найдено», а если у института №8 больше 100 предметов, фильтр по старому предмету залипает и каталог остаётся пустым.

### [FE-API-007] [P1] Недостаточная изоляция `blob:`-просмотра файлов в админке и отсутствие отмены `fetchAdminFileBlob`
- **Категория:** `ClientSecurity/XSS`
- **Локация:** `frontend/src/components/admin/ModerationTab.tsx:94-122`, `frontend/src/api/admin.ts:155-201`
- **Суть проблемы:**
  1. `ModerationTab.handleOpenFile` скачивает файл через `fetchAdminFileBlob` в `Blob` и открывает его в новой вкладке через `window.open(URL.createObjectURL(blob), "_blank", "noopener,noreferrer")`, если `contentType.includes("pdf") || contentType.startsWith("image/") || contentType.startsWith("text/")`. Для `text/html` или `image/svg+xml` (если в очередь модерации попадёт материал от скрапера/старого импорта с таким `mime_type` в БД, так как `materials.py:424` отдаёт `mime_raw` в `Content-Type`), `blob:`-URL открывается в контексте origin админки (`same-origin`), минуя строгие заголовки `Content-Security-Policy: default-src 'none'; script-src 'none'` роута скачивания в `deploy/Caddyfile:25-27` (и полностью без CSP в dev-режиме Vite).
  2. `fetchAdminFileBlob` (`admin.ts:155-201`) не принимает `signal?: AbortSignal`, поэтому скачивание файла до 60 сек нельзя отменить при переключении вкладки или закрытии админки.
  3. `window.setTimeout(() => URL.revokeObjectURL(url), 60_000)` (`ModerationTab.tsx:112`) не очищается при размонтировании компонента и удерживает крупный `Blob` в памяти даже после закрытия предпросмотра (или отзывает URL раньше, чем тяжёлый файл успел дочитаться в новой вкладке).
- **Доказательство (PoC / Замер / Визуальный факт):** `ModerationTab.tsx:99-103`: проверка `contentType.startsWith("image/") || contentType.startsWith("text/")` пропускает `image/svg+xml` и `text/html`, превращая защищённый в `Caddyfile` ответ `/api/materials/files/{id}/download` в same-origin `blob:` документ. В `admin.ts:155-158` сигнатура `fetchAdminFileBlob(fileId, options: { inline?: boolean; timeoutMs?: number })` не содержит `signal`.
- **Как ощущает живой студент:** Риск компрометации админ-сессии (`sessionStorage.sd_admin_token` / `anon_token`) при открытии вредоносного HTML/SVG в очереди модерации + утечка памяти/зависшие загрузки в браузере модератора.

### [FE-API-008] [P1] Telegram Mini App: не обрабатывается `viewportStableHeight` / клавиатура (используется `100vh`) и `postMessage(..., "*")`
- **Категория:** `ErrorResilience`
- **Локация:** `frontend/src/lib/telegramWebApp.ts:11-24, 77-110`, `frontend/src/index.css:84`, `frontend/src/pages/AiAssistantPage.tsx:419`
- **Суть проблемы:**
  1. Адаптер `telegramWebApp.ts` вызывает только `ready()` и `expand()`, но не подписывается на событие `viewportChanged`, не выставляет `viewportStableHeight` в CSS-переменную и не синхронизирует цвета шапки/фона (`setHeaderColor`/`setBackgroundColor`).
  2. В `.app-shell` (`index.css:84`) и `AiAssistantPage.tsx:419` используется `min-h-screen` / `min-h-[calc(100vh-72px)]` вместо `100dvh` или `var(--tg-viewport-stable-height, 100dvh)`.
  3. В `postWebAppEvent` (`telegramWebApp.ts:86`) используется `window.parent.postMessage(..., "*")` с wildcard `targetOrigin`.
- **Доказательство (PoC / Замер / Визуальный факт):** В `telegramWebApp.ts:11-15` интерфейс `TelegramWebAppApi` содержит только `initData`, `ready`, `expand`; обработчики `viewportChanged` / `viewportStableHeight` отсутствуют во всей кодовой базе `frontend/src/`. При открытии экранной клавиатуры на странице `/ai` внутри мобильного TMA `100vh` остаётся равным высоте всего экрана, из-за чего нижняя панель ввода и контент перекрываются.
- **Как ощущает живой студент:** При открытии ИИ-чата в Telegram Mini App на телефоне и появлении клавиатуры окно не подстраивается под видимую область экрана.

### [FE-API-009] [P2] Проблемы устойчивости SSE-стрима `askAiStream` и чтения ошибок в HTTP-клиентах
- **Категория:** `ErrorResilience`
- **Локация:** `frontend/src/api/ai_stream.ts:258-386`, `frontend/src/api/client.ts:165-177`, `frontend/src/api/admin.ts:138-148`, `frontend/src/lib/pow.ts:563-570`
- **Суть проблемы:**
  1. В `ai_stream.ts:302-316` вызовы `parseJsonPayload(...)` для событий `meta`, `delta`, `done` внутри `dispatchFrames` не обёрнуты в локальный `try/catch`. Если прокси или сервер отдаст повреждённый JSON в SSE-фрейме, `SyntaxError` улетает в общий `catch`, при этом `reader.cancel()` не вызывается (`finally` вызывает только `reader.releaseLock()`).
  2. Если вызывающий код не передал `handlers.onError`, то при `frame.event === "error"` функция `reportStreamError` (`ai_stream.ts:274`) синхронно бросает исключение внутри `dispatchFrames`, минуя `await reader.cancel()` в строках `347` и `357`.
  3. Во всех четырёх HTTP-модулях (`client.ts:165,177`, `ai_stream.ts:258`, `admin.ts:138`, `pow.ts:563`) таймер `timeoutMs` очищается (`clearTimer()` / `clearTimeout`) **до** `await extractDetail(res)` (`await res.text()`). Если сервер отдал заголовки ошибки (например `502`/`504`), но тело ответа зависло, клиент зависнет в `res.text()` без таймаута.
- **Доказательство (PoC / Замер / Визуальный факт):** В `ai_stream.ts:258-260`: при `!res.ok` сначала вызывается `clearTimer(); signal?.removeEventListener("abort", onExternalAbort);`, а только затем `const detail = await extractDetail(res);`. Аналогично в `client.ts:162-171`. В `ai_stream.ts:365-386` при `SyntaxError` из `parseJsonPayload` ветка `catch` доходит до `reportStreamError` без `reader.cancel()`.
- **Как ощущает живой студент:** При нестабильном интернете или сбое прокси во время ИИ-ответа/ошибки сервера запрос может зависнуть в бесконечном ожидании без таймаута или оставить незакрытый поток чтения.

### [FE-API-010] [P2] PoW-решатель работает в основном потоке UI без тайм-аута и без отмены при уходе со страниц
- **Категория:** `MemoryLeak/Perf`
- **Локация:** `frontend/src/lib/pow.ts:340-462, 616-639`, `frontend/src/api/forum.ts:17-31`, `frontend/src/api/teachers.ts:43-51`, `frontend/src/api/materials.ts:169-189`, `frontend/src/pages/UploadPage.tsx:314-340`
- **Суть проблемы:**
  1. `solvePowChallenge` (`pow.ts:340-462`) вычисляет до `25_000_000` итераций SHA-256 в основном UI-потоке (без Web Worker), уступая event loop каждые 2048 итераций, и **не имеет ограничения по времени** (таймаут `20_000 мс` есть только на `GET /auth/pow-challenge`). На слабом смартфоне или при троттлинге фоновой вкладки вычисление может занять дольше `expires_at` челленджа, затем получить HTTP `428` и повторить расчёт второй раз в `requestWithPow`.
  2. Функции `createThread`, `createPost`, `createTeacherReview`, `submitReport` не принимают `signal?: AbortSignal`, а `UploadPage.tsx:314` не передаёт `signal` в `uploadUgcMaterial` и не проверяет размонтирование после `await`.
  3. В `sendUgcXhr` (`api/materials.ts:97-167`) не задан `xhr.timeout`, и при `429` не парсится заголовок `Retry-After` (в отличие от `fetchApi`).
- **Доказательство (PoC / Замер / Визуальный факт):** В `pow.ts:388-456` отсутствует проверка дедлайна (`Date.now()` / `expires_at` / `timeoutMs`). В `UploadPage.tsx:314-336`: `const uploaded = await uploadUgcMaterial(data, { onProgress: ... }); ... navigate('/m/...')` — если уйти со страницы во время загрузки, `navigate` сработает после размонтирования.
- **Как ощущает живой студент:** На слабом телефоне при отправке поста, отзыва или файла интерфейс подтормаживает, загрузка может зависнуть без таймаута, а при уходе со страницы загрузки в процессе отправки браузер неожиданно перекинет на загруженный материал.

### [FE-API-011] [P2] Гонка URL-контекста и локальных фильтров в `AiAssistantPage`
- **Категория:** `RaceCondition/State`
- **Локация:** `frontend/src/pages/AiAssistantPage.tsx:160-180`
- **Суть проблемы:** При изменении `searchParams` эффект синхронизации контекста объединяет параметры из URL и предыдущий state через оператор `||`: `institute_id: urlCtx.institute_id || prev.institute_id`. Если страница была открыта по ссылке с query-параметром (например `/ai?institute_id=3&teacher_id=5`), а пользователь вручную выбрал «Любой» в селекте института (`onChangeContext` обнулил `context.institute_id`), то при следующем изменении `searchParams` (например, сбросе `teacher_id` через `resetContext`) параметр `institute_id=3` из URL снова перезапишет сброшенный локальный фильтр.
- **Доказательство (PoC / Замер / Визуальный факт):** `AiAssistantPage.tsx:163-168`: `urlCtx.institute_id` остаётся `"3"` в `searchParams`, так как `AiMissionFilters` обновляет только локальный state `context`, а не URL, кроме кнопок `resetContext` / `onResetAll`.
- **Как ощущает живой студент:** Снял фильтр института на странице ИИ-поиска, потом сбросил преподавателя — институт неожиданно вернулся обратно.

### [FE-API-012] [P3] Нарушение регламента окончаний строк (CRLF вместо LF) и отсутствие проверки схемы URL в `getDownloadUrl`/`TeacherHero`
- **Категория:** `ClientSecurity/XSS`
- **Локация:** `frontend/postcss.config.js`, `frontend/tsconfig.node.json`, `frontend/src/lib/env.ts`, `frontend/src/lib/usePageTitle.ts`, `frontend/src/api/materials.ts:36-59`, `frontend/src/components/teachers/TeacherHero.tsx:96`
- **Суть проблемы:**
  1. Четыре файла в репозитории (`frontend/postcss.config.js`, `frontend/tsconfig.node.json`, `frontend/src/lib/env.ts`, `frontend/src/lib/usePageTitle.ts`) сохранены с окончаниями строк CRLF (`CR > 0`), что нарушает инвариант `AGENTS.md` §4 («Все файлы проекта — строго UTF-8 без BOM и LF (`CR=0`)»).
  2. Хелперы `getDownloadUrl` и `getPreviewFetchUrl` (`api/materials.ts:36-59`), а также `<a href={card.official_url}>` (`TeacherHero.tsx:96`) доверяют URL от бэкенда без защитной клиентской проверки схемы (`http:`/`https:` или относительный `/`), в отличие от `isSafeHttpUrl` в `AiAnswer.tsx` и `normalizeExternalUrl` в `env.ts`.
- **Доказательство (PoC / Замер / Визуальный факт):** Проверка байтов (`buf.includes(13)`) показала наличие `0x0D` (`\r`) в указанных 4 файлах (`bom: false, cr: true`). В `materials.ts:36-59` при передаче `javascript:...` функция вернёт URL с добавленным `?download=true`.
- **Как ощущает живой студент:** Сейчас бэкенд санитизирует эти URL, но при сбое/изменении источника клиентский слой не страхует от опасных схем ссылок; CRLF ломает строгие проверки форматирования и диффы в Git.
