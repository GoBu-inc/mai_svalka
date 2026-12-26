# Поток 5: Клиентский стресс- и chaos-тест

Результаты 4 испытаний в изолированном браузере (`0` мутаций в живой БД/MinIO).

---

### [CFE-001] [P1] PdfViewerModal скачивает весь 46.7 МБ PDF целиком без HTTP Range/206 и накручивает счётчик скачиваний
- **Категория:** `MemoryLeak/Perf`
- **Локация:** `/m/1078` → кнопка «Открыть на весь экран (PDF)» → `frontend/src/pages/MaterialPage.tsx` (`getDownloadUrl(pdfModalFile.url, false)`), `frontend/src/components/PdfViewerModal.tsx` (`pdfjsLib.getDocument`), `backend/app/routers/materials.py` (`_serve_file_download`)
- **Суть проблемы:** При открытии карточки `/m/1078` фронтенд корректно загружает только WebP-превью. Однако при нажатии «Открыть на весь экран (PDF)» `pdfjs-dist` загружает **весь файл целиком** одним запросом `HTTP 200`, так как серверный эндпоинт `/api/materials/download/*` (и `/files/{id}/download`) не возвращает `Accept-Ranges: bytes` и не поддерживает `206 Partial Content`. Дополнительно `MaterialPage.tsx` передаёт в `PdfViewerModal` URL из `getDownloadUrl(pdfModalFile.url, false)` без `?preview=true`, из-за чего просмотр в модалке учитывается бэкендом как скачивание файла.
- **Доказательство (PoC / Замер / Визуальный факт):** Замер CDP `Network` на `/m/1078`:
  - Карточка до модалки: `226 229` байт всего (`4` WebP-превью = `209 983` байт), скачиваний PDF = `0`.
  - Открытие `PdfViewerModal`: `GET /api/materials/download/...pdf` → статус **`200`**, `Range` запрос = `null`, `Accept-Ranges` = `null`, `Content-Range` = `null`, скачано **`48 999 886` байт (`46.7 MiB` / `Content-Length: 48999367`)**, суммарный трафик модалки `49 716 387` байт, время до рендера 1-й страницы на localhost = `1653 мс`.
- **Как ощущает живой студент:** На студенческом мобильном интернете или в корпусе со слабым сигналом (~50 КБ/с) нажатие «Открыть на весь экран (PDF)» на крупном учебнике съест ~47 МБ трафика и заставит ждать ~16 минут только для просмотра первой страницы (даже если учебник нужен лишь для беглого оглавления).

---

### [CFE-002] [P1] Гонка при спам-клике по «В избранное» (`FavoriteStar`) на `Slow 3G`: 3 параллельных запроса за 180 мс
- **Категория:** `RaceCondition/State`
- **Локация:** `frontend/src/components/FavoriteStar.tsx`, `frontend/src/context/ProfileContext.tsx` (`toggleFavorite`), маршрут `/m/5`
- **Суть проблемы:** Кнопка «В избранное» не блокируется (`disabled` остаётся `false`) на время выполнения сетевого запроса, а `toggleFavorite` вычисляет действие из замыкания `favorites` и отправляет `POST`/`DELETE` без сериализации или очереди по ключу `(entityType, entityId)`.
- **Доказательство (PoC / Замер / Визуальный факт):** Замер CDP на `Slow 3G` (400 kbps, 400 ms RTT, искусственная задержка write-ответов `1500 мс` через `Fetch` interception, `0` мутаций БД):
  - До кликов: `aria-pressed="false"`, `disabled: false`.
  - `3` быстрых клика по «В избранное» на `/m/5` за `~180 мс` породили **`3` параллельных мутирующих запроса** (`POST`, `DELETE`, `POST`), при этом во время ожидания `disabled` оставался `false`.
  - Для сравнения: на `BugReportModal` (`disabledWhileSubmitting: true`, `1` запрос на 2 клика), `TeacherReviewsSection` (`disabledMid: true`, `1` запрос на 2 клика) и оценке материала (`disabledMid: true`, `1` запрос на 2 клика) защита от двойного клика сработала.
- **Как ощущает живой студент:** При слабом интернете в аудитории или метро студент нажимает на звёздочку повторно, думая, что клик не прошёл — параллельные `POST`/`DELETE` приходят в произвольном порядке, и после обновления страницы материал оказывается не в том статусе, который показывала кнопка.

---

### [CFE-003] [P1] Утечка `blob:` URL в `ModerationTab` админ-панели при просмотре файлов и уходе со страницы
- **Категория:** `MemoryLeak/Perf`
- **Локация:** `frontend/src/components/admin/ModerationTab.tsx` (`handleOpenFile`), маршрут `/admin`
- **Суть проблемы:** При открытии файла в очереди модерации `handleOpenFile` создаёт `URL.createObjectURL(blob)` и планирует его отзыв только через `window.setTimeout(..., 60_000)`. Таймеры не отменяются и `blob:` URL не отзываются при размонтировании компонента или уходе из админ-панели.
- **Доказательство (PoC / Замер / Визуальный факт):** Замер через перехват `URL.createObjectURL` / `URL.revokeObjectURL` в `/admin` (с CDP-моком очереди модерации):
  - После `10` открытий файла `test.txt` в `ModerationTab`: `blobsCreated: 10`, `blobsRevoked: 0`, `blobsActive: 10`.
  - После перехода из `/admin` на `/library` (`ModerationTab` размонтирован): **`blobsActive: 10`** (все `10` объектных URL остались висеть в памяти до срабатывания 60-секундных таймеров).
  - Для сравнения: в `UploadPage` после добавления/удаления `20` фото и размонтирования со страницы с ещё `4` фото: `blobsCreated: 24`, `blobsActive: 0`.
- **Как ощущает живой студент:** Модератор, просматривая подряд десятки тяжёлых PDF/сканов студентов и переходя между разделами, держит в RAM браузера десятки неосвобождённых бинарных `Blob`.

---

### [CFE-004] [P1] Каскадный лишний запрос `/api/materials` со старым `subject_id` при смене института на `/library`
- **Категория:** `RaceCondition/State`
- **Локация:** `frontend/src/pages/LibraryPage.tsx` (`DarkSelect` института, `updateParams`), маршрут `/library`
- **Суть проблемы:** При выборе другого института `LibraryPage` вызывает `updateParams({ institute_id: next || null })` без сброса `subject_id: null`. Эффект загрузки каталога мгновенно отправляет лишний запрос с новым `institute_id` и устаревшим `subject_id` предыдущего института.
- **Доказательство (PoC / Замер / Визуальный факт):** Замер CDP на `/library?institute_id=1&subject_id=10`:
  - Выбор 3-го института в селекте «Институт» сразу отправил `GET /api/materials?institute_id=3&subject_id=10&sort=created_at&page=1&page_size=12` (`staleSubjectRequestsCount: 1`).
  - Сами поисковые гонки (`1500 мс` vs `20 мс`) на `/library`, `/teachers`, `HeaderSearch`, `/tree` и `AiSearchWidget` защищены `AbortController`: при 30-кратном спаме фильтрами/поиском за 350–400 мс латентности `30–31` из `33` запросов отменяются на клиенте (`aborted`), старый ответ не перетирает новый экран.
- **Как ощущает живой студент:** Сменил институт в каталоге — на долю секунды (а если у института > 100 предметов — постоянно) получает пустую выдачу «Ничего не найдено» из-за невидимого старого фильтра предмета.

---

### [CFE-005] [P1] Потеря вопроса на `/ai` при обрыве SSE-потока с битым JSON, отсутствие кнопки «Повторить» и перекрытие формы тостом
- **Категория:** `ErrorResilience`
- **Локация:** `frontend/src/api/ai_stream.ts` (`dispatchFrames`), `frontend/src/pages/AiAssistantPage.tsx` (`onError`, позиция `ToastProvider`), маршрут `/ai`
- **Суть проблемы:**
  1. При получении повреждённого JSON в SSE-событии (`malformed JSON` до первого `delta`) `ai_stream` передаёт ошибку в `onError`, не попадая в `catch` `AiAssistantPage`; обработчик `onError` удаляет `activeTurn` и не восстанавливает текст вопроса в поле ввода, из-за чего запрос полностью пропадает с экрана.
  2. При обрыве SSE посреди ответа (`EOF mid-stream` или `event: error`) в истории сохраняется карточка `ПРЕРВАНО`, но рядом с ней нет кнопки «Повторить», а красный тост ошибки в правом нижнем углу перекрывает кнопку отправки «Спросить».
- **Доказательство (PoC / Замер / Визуальный факт):** Эмуляция `POST /api/search/ai/stream` через CDP `Fetch` (`0¥` DeepSeek) и осмотр скриншотов:
  - `chaos_sse_case_1.png` (`event: delta` с `{broken_json_here`): введённый вопрос «Тест обрыва SSE 1» исчез из ленты и из поля ввода (поле пустое с плейсхолдером «Задайте вопрос…»), отображён экран «С чего начать», красный тост «Соединение прервано до завершения ответа.» перекрывает правую часть строки ввода.
  - `chaos_sse_case_0.png` (EOF mid-stream) и `chaos_sse_case_2.png` (`event: error`): на карточке показана плашка `ПРЕРВАНО` с частичным текстом, кнопка «Повторить» отсутствует, тост перекрывает кнопку «Спросить». (Для сравнения: в `AiSearchWidget` на `/` при том же EOF — `chaos_sse_widget_eof_v2.png` — отображается явная панель ошибки с кнопкой «Повторить».)
- **Как ощущает живой студент:** Написал подробный вопрос к ИИ — из-за сбоя потока вопрос бесследно пропал и его нужно печатать заново; при обрыве на полуслове нельзя повторить запрос в один клик, а всплывашка с ошибкой загораживает кнопку отправки.

---

### [CFE-006] [P2] Сырые англоязычные ошибки (`Internal Server Error`, `Too Many Requests`), скрытый за верх экрана `[role="alert"]` на `/upload` и отсутствие «Повторить» на `/m/{id}`
- **Категория:** `ErrorResilience`
- **Локация:** `frontend/src/api/materials.ts` (`sendUgcXhr`), `frontend/src/pages/UploadPage.tsx`, `frontend/src/pages/MaterialPage.tsx`, `frontend/src/pages/LibraryPage.tsx`, `frontend/src/pages/TeacherDetailPage.tsx`, `frontend/src/pages/ForumPage.tsx`, `frontend/src/components/preview/DocumentPreviewLazy.tsx`
- **Суть проблемы:**
  1. `sendUgcXhr` (`POST /api/ugc/materials`) не парсит заголовок `Retry-After` при HTTP `429` и выводит сырой английский `detail` (`Too Many Requests`). Кроме того, инлайн-баннер `role="alert"` в `UploadPage` размещён вверху формы и при нажатии «Отправить на модерацию» внизу длинной формы оказывается **за пределами видимого экрана**.
  2. На `/m/{id}` (`MaterialPage`) при `HTTP 500` и `net::ERR_FAILED` отображается вводящая в заблуждение подпись «Возможно, материал был удалён или ссылка устарела» и **нет кнопки «Повторить»**.
  3. При `HTTP 500` с `{"detail": "Internal Server Error"}` маршруты `/library`, `/m/{id}`, `/teachers/{id}` и `/forum` выводят в UI и тостах нелокализованный английский текст `Internal Server Error`.
  4. В `DocumentPreviewLazy` (`/m/23`) при HTTP `451` показывается техническое сообщение «Не удалось загрузить файл для просмотра: Сервер вернул статус 451» с активной кнопкой «Скачать оригинал» (вместо локализованного текста причины из JSON-ответа).
- **Доказательство (PoC / Замер / Визуальный факт):** Инъекция ответов через CDP `Fetch` и осмотр скриншотов:
  - `/upload` с `429 Retry-After: 15` (`chaos_429_upload_v2.png`): тост в углу показывает `"Too Many Requests"`, а `role="alert"` имеет `getBoundingClientRect()` `top: -264, bottom: -222` (`inViewport: false`). При `428 pow_required` (`chaos_428_upload_v2.png`): выполнено 2 попытки (`ugcCalls: 2`), финальный `role="alert"` также вне экрана (`top: -264`, `inViewport: false`).
  - `/m/5` с `500` (`chaos_500_m5.png`) и `net::ERR_FAILED` (`chaos_ERR_FAILED_m5.png`): заголовок `"Internal Server Error"` / `"Сервер недоступен..."`, подпись «Возможно, материал был удалён...», кнопка «Повторить» отсутствует (`hasRetryBtn: false`).
  - `/library`, `/teachers/2176`, `/forum` с `500` (`chaos_500_library_v2.png`, `chaos_500_teacher2176.png`, `chaos_500_forum.png`): везде выводится английское `"Internal Server Error"`, но кнопка «Повторить» присутствует.
  - `/m/23` с `451` (`chaos_451_md_preview_v2.png`): `"Не удалось загрузить файл для просмотра: Сервер вернул статус 451"`.
  - Для сравнения: `HeaderSearch` и `BugReportModal` при `429 Retry-After: 15` (`chaos_429_header.png`, `chaos_429_bugreport.png`) и `/library` (`chaos_429_library_v2.png`) корректно переводят ошибку в «Слишком много запросов, повторите через 15 сек.»; `/m/5` при `451` (`chaos_451_material.png`) показывает понятный русский текст блокировки.
- **Как ощущает живой студент:** На странице загрузки студент видит англоязычный тост без таймера повтора и не замечает ошибку формы, уехавшую вверх за экран; при временном сбое сервера на карточке материала ему сообщают, что материал «удалён», без кнопки обновления.

---

### [CFE-007] [P2] На `/m/1186` (42.8 МиБ `.md`) кнопка «Открыть (MD)» ведёт на прямой download без `?preview=true`; спам вкладок `/admin` генерирует 116 запросов
- **Категория:** `MemoryLeak/Perf`
- **Локация:** `frontend/src/components/preview/MaterialFilesSection.tsx`, `frontend/src/pages/AdminPage.tsx` (вкладки админки), маршруты `/m/1186`, `/admin`
- **Суть проблемы:**
  1. На `/m/1186` (42.8 МиБ `.md`) автопредпросмотр в `DocumentPreviewLazy` корректно отсекается до сетевого запроса по `sizeBytes > 2 МБ` (`0` байт файла скачано, `0` Long Tasks), но в блоке «Прикреплённые файлы» ссылка `Открыть (MD)` формируется через `getDownloadUrl(file.url, false)` (без `?preview=true`), что при клике загружает весь 42.8 МиБ файл в новую вкладку браузера и учитывается бэкендом как скачивание.
  2. Вкладки `/admin` не кэшируют данные и при каждом переключении заново запрашивают 2–4 эндпоинта, что при быстром перелистывании создаёт шквал отменяемых HTTP-запросов.
- **Доказательство (PoC / Замер / Визуальный факт):**
  - `/m/1186` (`test3_m1186_huge_md.png`): при открытии страницы `longTasksCount: 0`, `fileRequests` на `/download` = `0`, но в UI присутствуют дублирующиеся кнопки скачивания (`Скачать (42.8 МБ)`, `Скачать оригинал`, `Скачать`) и кнопка `Открыть (MD)`. При эмуляции `.md` на грани лимита (`~1.98 МБ` / `2 208 000` байт на `/m/23`) `Long Tasks > 50 ms = 0` за счёт обрезки парсера по `MAX_PREVIEW_LINES = 800` / `MAX_PREVIEW_CHARS = 120 000`.
  - `/admin` (`30` переключений вкладок за `5851 мс`): отправлено **`116` HTTP-запросов**, из них **`58` отменено** (`AbortController`), **`58` завершено**, `0` ошибок в консоли.
- **Как ощущает живой студент:** Случайное нажатие «Открыть (MD)» вместо ожидаемого лёгкого превью начинает выкачивать 43 МБ текста прямо во вкладку браузера; администратор при быстром поиске нужной вкладки нагружает сервер десятками лишних запросов.

---

### [CFE-008] [P3] На `Slow 3G` без кэша dev-сборка не доходит до `h1` за 45.5 с; в 20-цикловом soak-тесте `ProfileModal + BugReportModal` зафиксировано `+54` DOM-узла после GC
- **Категория:** `MemoryLeak/Perf`
- **Локация:** `frontend/` (Vite dev-режим при холодном кэше), `frontend/src/components/ProfileModal.tsx`, `frontend/src/components/BugReportModal.tsx`
- **Суть проблемы:** При тёплом кэше на `Slow 3G` (400 kbps, 400 ms RTT) основные маршруты открываются за `6.6–7.2 с`, однако при `cacheDisabled: true` dev-сервер Vite отдаёт большое число непожатых ES-модулей, из-за чего за `45.5 с` первый рендер `h1` на `/` не завершается. В 20-цикловом soak-тесте совместного открытия/закрытия `ProfileModal + BugReportModal` после `HeapProfiler.collectGarbage` итоговое количество DOM-узлов осталось выше базового на `+54` узла (`275 -> 329`), при 5-цикловой изолированной проверке — `275 -> 275`.
- **Доказательство (PoC / Замер / Визуальный факт):**
  - `Slow 3G` (тёплый кэш): `/` — `6617 мс` (`ok: true`), `/library` — `7161 мс` (`ok: true`), `/m/5` — `6940 мс` (`ok: true`).
  - `Slow 3G` (холодный кэш, Vite dev): `/` — `45 582 мс` (`ok: false`).
  - Soak `ProfileModal + BugReportModal` (`20` циклов, `1440×900`): `usedJSHeapSize` `13.77 МБ` → пик `36.96 МБ` → после GC `16.26 МБ`; `domNodes` `275` → пик `329` → после GC `329`.
- **Как ощущает живой студент:** В обычной prod-сборке бандл минифицирован и кэшируется, но при первом холодном открытии на медленном 3G загрузка тяжёлых страниц и справочников ощутимо тормозит.

---

## Сводная таблица замеров по 4 испытаниям Потока 5

| Испытание | Сценарий / Маршрут | Ключевые замеры (цифры) | Итог / Статус |
|---|---|---|---|
| **1. UI Spam & Race** | `/library` 30x спам (обычная сеть, `6.62 с`) | `sent: 30`, `aborted: 0`, `responses: 30`, `busy: 0`, `skeletons: 0`, `logs: 0` | Стабильно, без зависаний |
| **1. UI Spam & Race** | `/library` 30x спам поиска (`100 мс` vs `400 мс` RTT) | `sent: 33`, **`aborted: 31`**, `fulfilled: 2`, итоговый экран актуален | `AbortController` отсекает гонки |
| **1. UI Spam & Race** | `/library` 30x спам фильтров (`~110 мс` vs `350 мс` RTT) | `sent: 33`, **`aborted: 30`**, `fulfilled: 3`, `busy: 0`, `skeletons: 0` | `AbortController` отсекает гонки |
| **1. UI Spam & Race** | `/library` смена института при выбранном `subject_id=10` | **`1` лишний запрос** `institute_id=3&subject_id=10` уходит сразу | Баг каскада (`CFE-004`) |
| **1. UI Spam & Race** | `/library` 15x спам пагинации (`300 мс` RTT) | `requestsSent: 3`, кнопка «Вперёд» блокируется на `loading` | Защищено |
| **1. UI Spam & Race** | `/teachers` 30x спам (`4.15 с`) + гонка `1500 vs 20 мс` | `sent: 30` (обычная); в гонке `slow_aborted`, `finalHasFresh: true` | Защищено |
| **1. UI Spam & Race** | `HeaderSearch` 30x ввод (`100 мс`, debounce `220 мс`) + гонка | `sent: 1`, `responses: 1`; в гонке `slow_aborted`, `finalHasFresh: true` | Защищено debounce + abort |
| **1. UI Spam & Race** | `/tree` 30x переключение институтов/курсов (`5.96 с`) + гонка | `sent: 25`, `responses: 25`; в гонке `slow_course1_aborted`, `finalHasFresh: true` | Защищено |
| **1. UI Spam & Race** | `AiSearchWidget` 30x смена вкладок + гонка `1400 vs 20 мс` | `finalHasFresh: true`, `finalHasStale: false`, `logs: 0` | Защищено `requestSeqRef` + abort |
| **1. UI Spam & Race** | `/admin` 30x смена вкладок (`5.85 с`, CDP mock) | **`sent: 116`**, **`aborted: 58`**, `responses: 58`, `logs: 0` | Без кэша вкладок (`CFE-007`) |
| **2. Memory / Heap / Blob** | `PdfViewerModal` (`/m/5`, 20 циклов) | Heap: `12.95 → 18.27 → 15.52 МБ` (`+2.57`); DOM: `215 → 273 → 215`; `blobs: 0` | Утечек DOM/blob нет |
| **2. Memory / Heap / Blob** | `DocumentPreviewLazy` (`.docx`/`.ipynb`/`.md`, 20 циклов) | Heap: `14.76 → 22.97 → 15.18 МБ` (`+0.42`); DOM: `1769 → 285` | Утечек нет |
| **2. Memory / Heap / Blob** | `ProfileModal + BugReportModal` (20 циклов, `1440×900`) | Heap: `13.77 → 36.96 → 16.26 МБ` (`+2.49`); DOM: **`275 → 329 → 329 (+54)`** | Небольшой остаток DOM (`CFE-008`) |
| **2. Memory / Heap / Blob** | Мобильный `Sheet` (`390×844`, 20 циклов) | Heap: `13.18 → 18.39 → 14.35 МБ` (`+1.17`); DOM: `275 → 275` | Чисто |
| **2. Memory / Heap / Blob** | `UploadPage` фото (20 удалений + 4 при уходе) | `blobsCreated: 24`, **`blobsActive: 0`** | `revokeObjectURL` корректен |
| **2. Memory / Heap / Blob** | `/admin` `ModerationTab` 10x открытие файла | `blobsCreated: 10`, `blobsRevoked: 0`, **`blobsActive: 10`** после ухода | Утечка `blob:` на 60 с (`CFE-003`) |
| **3. Hostile Payload** | `/m/1186` (`.md` `42.8 МиБ` / `44.9 МБ`) | `Long Tasks > 50 ms: 0`, автозагрузка файла: **`0` байт**; `Открыть (MD)` без `?preview=true` | Автопревью защищено, ссылка `Открыть` нет (`CFE-007`) |
| **3. Hostile Payload** | `/m/1078` (PDF `46.7 МБ`, `PdfViewerModal`) | Карточка: `226 КБ` (`4` WebP); модалка: **`48 999 886` байт** (`HTTP 200`, `Range: null`), `1653 мс` | Нет `Range`/`206` и `?preview=true` (`CFE-001`) |
| **3. Hostile Payload** | `/m/23` граничный `.md` (`~1.98 МБ`, CDP mock) | `Long Tasks > 50 ms: 0` (обрезано лимитами `800` строк / `120K` симв.) | Парсер не фризит main thread |
| **4. Network Chaos** | `Slow 3G` (400 kbps, RTT 400 ms) | Warm: `/` `6617 мс`, `/library` `7161 мс`, `/m/5` `6940 мс`; Cold (Vite dev): `45 582 мс` (`ok: false`) | Cold dev-сборка > 45 с (`CFE-008`) |
| **4. Network Chaos** | Двойной/тройной клик на `Slow 3G` | `FavoriteStar`: **3 клика → 3 запроса** (`POST/DELETE/POST`); `BugReport`, `Vote`, `Review`: `1` запрос | `FavoriteStar` без guard (`CFE-002`) |
| **4. Network Chaos** | `HTTP 429` (`Retry-After: 15`) | `/library`, `HeaderSearch`, `BugReport`: «через 15 сек.»; **`/upload` XHR: сырое `"Too Many Requests"`, alert вне экрана (`top: -264`)** | Баг XHR/UX на `/upload` (`CFE-006`) |
| **4. Network Chaos** | `HTTP 428` (`pow_required`) | `BugReport`: `2` попытки + текст PoW; `/upload`: `2` попытки + `role="alert"` вне экрана (`top: -264`) | Alert вне вьюпорта (`CFE-006`) |
| **4. Network Chaos** | `HTTP 451` (`takedown_blocked`) | `/m/5` страница: русский текст; `PdfViewer`: общий сбой; `/m/23` `DocumentPreviewLazy`: `"Сервер вернул статус 451"` + «Скачать» | Технический статус в превью (`CFE-006`) |
| **4. Network Chaos** | `HTTP 500` и `net::ERR_FAILED` | `/library`, `/teachers/2176`, `/forum`: на 500 сырое `"Internal Server Error"` + «Повторить»; `/m/5`: **`"Internal Server Error"` без «Повторить»** | Нелокализовано, нет retry на `/m/5` (`CFE-006`) |
| **4. Network Chaos** | Обрыв SSE `/api/search/ai/stream` (`0¥` mock) | `/ai` malformed JSON: **вопрос потерян**; EOF/`event:error`: нет «Повторить», тост перекрывает кнопку; Виджет `/`: есть «Повторить» | Потеря вопроса и перекрытие (`CFE-005`) |


