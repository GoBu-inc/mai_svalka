# Глубокий Аудит 2 (`02_frontend_ux`) — Сводный реестр и карта улучшений

Дата завершения: **2026-12-26** · Режим: **строгий READ-ONLY** (`0` правок отслеживаемых файлов, `0` мутаций БД/MinIO, расход DeepSeek `<= 0.03¥`).

---

## 1. Сводная статистика находок и покрытие

Всего по 5 потокам зафиксирована **61 находка** (ряд корневых дефектов подтверждён одновременно кодом и живыми замерами в браузере):

| Поток | Файл отчёта | P0 | P1 | P2 | P3 | Всего |
|---|---|---:|---:|---:|---:|---:|
| **Поток 1:** API, контракты, стримы, память, безопасность, TMA/PoW | [`01_code_api_state_security.md`](./01_code_api_state_security.md) | 1 | 7 | 3 | 1 | **12** |
| **Поток 2:** Страницы, компоненты, `shadcn/ui`, URL-стейт, a11y | [`02_code_pages_components_a11y.md`](./02_code_pages_components_a11y.md) | 0 | 3 | 9 | 3 | **15** |
| **Поток 3:** Геометрия и визуальная вёрстка (5 разрешений) | [`03_visual_geometry_layout_qa.md`](./03_visual_geometry_layout_qa.md) | 0 | 2 | 6 | 1 | **9** |
| **Поток 4:** UX «глазами нетерпеливого студента» + 38 карточек | [`04_impatient_student_35_cards_ux.md`](./04_impatient_student_35_cards_ux.md) | 0 | 7 | 10 | 0 | **17** |
| **Поток 5:** Клиентский стресс-, heap- и network chaos-тест | [`05_client_stress_chaos_perf.md`](./05_client_stress_chaos_perf.md) | 0 | 5 | 2 | 1 | **8** |
| **ИТОГО** | [`00_FILE_COVERAGE.md`](./00_FILE_COVERAGE.md) | **1** | **24** | **30** | **6** | **61** |

### Метрики покрытия аудита
- **Покрытие файлов (`00_FILE_COVERAGE.md`):** `34/34` конфигов/API/lib/context (Поток 1) + `75/75` страниц/компонентов/UI (Поток 2) + `3/3` бинарных ассета и `@fontsource/*` + `7/7` файлов тестов прочитаны постфактум (`119/119` строк `[x]`, `100%` боевого кода `frontend/**`).
- **Визуальная QA-матрица (Поток 3):** `14` маршрутов + все модалки/попапы/`Sheet` + 5 вкладок `/admin` и `/ai` проверены на `5` разрешениях (`1440×900`, `1280×800`, `768×1024`, `390×844`, `360×640`). Глобального `overflow-x` (`scrollWidth > clientWidth`) не обнаружено (`0` случаев).
- **Живой UX-обход карточек (Поток 4):** визуально осмотрены **`38` реальных карточек `/m/{id}`** на десктопе `1440×900` и мобильном `390×844` (`.pdf` clean/legacy/failed/scan, `.md` включая `42.8 МиБ` и GitHub README, `.docx`, `.pptx`, `.ipynb`, `.tex`, `.txt`, `.doc`, `.zip`) + все 6 пользовательских сценариев.
- **Стресс- и chaos-тест (Поток 5):** 10 сценариев 30-кратного спама и гонок (`1500 vs 20 мс`), 6 soak-прогонов по 20 циклов с `HeapProfiler.collectGarbage`, гигантские файлы `/m/1186` (`42.8 МиБ`) и `/m/1078` (`46.7 МБ`), `Slow 3G` + инъекции `428/429/451/500`/`ERR_FAILED`/обрывов SSE через CDP `Fetch`.

---

## 2. Критические и высокоприоритетные находки (`P0` и ключевые `P1`)

### `P0` (блокирующий дефект безопасности)
1. **`[FE-API-001]` Утечка подписанного Telegram `tgWebAppData` через URL hash при шаринге и в жалобах:** `getTmaInitData()` сохраняет токен в `sessionStorage`, но не очищает `#tgWebAppData=...` из адресной строки (`history.replaceState`). В результате `ShareButton` копирует `window.location.href` с 24-часовой HMAC-подписью и Telegram PII пользователя, а `ReportModal`/`BugReportModal` отправляют её в БД `user_reports.page_url`. Любой, кто откроет такую ссылку, автоматически авторизуется в чужой TMA-сессии (`POST /api/auth/telegram-webapp`).

### `P1` — Безопасность клиента, контракты и утечки ресурсов
2. **`[FE-API-007]` + `[CFE-003]` Небезопасный `blob:`-просмотр и утечка URL в `ModerationTab` (`/admin`):** `ModerationTab.handleOpenFile` открывает `image/*` и `text/*` (включая `image/svg+xml` и `text/html`) как same-origin `blob:`-документы в обход строгого CSP роута скачивания; кроме того, `fetchAdminFileBlob` не принимает `AbortSignal`, а 60-сек. таймеры `URL.revokeObjectURL` не очищаются при размонтировании (после 10 открытий и ухода с `/admin` в памяти висят все `10/10` `blob:` URL).
3. **`[FE-API-002]` Контракт `MaterialListItem.description`:** фронт объявляет обязательное поле и рендерит его в `MaterialCard`, но `MaterialListOut` на бэкенде вообще не отдаёт `description` — в каталоге/поиске описания никогда не отображаются.
4. **`[FE-API-003]` Контракт `TeacherReview.rating`:** бэкенд отдаёт `Decimal` как JSON-строку (`"5.0"`), тогда как TS-тип объявлен как `number | null`.
5. **`[FE-API-004]` Контракт `UgcUploadResult`:** поля `url`, `page_count`, `tags` на бэкенде nullable (`| null`), во фронте описаны только как опциональные (`?:`).
6. **`[FE-API-008]` Telegram Mini App `viewportStableHeight` и `postMessage(..., "*")`:** не обрабатывается событие `viewportChanged`, верстка `/ai` и `.app-shell` опирается на `100vh` (при открытии клавиатуры в TMA нижняя панель ввода перекрывается), а `postWebAppEvent` шлёт `postMessage(..., "*")`.

### `P1` — Состояние, гонки и навигация
7. **`[FE-API-005]` + `[CFE-002]` Гонка в `FavoriteStar` / `ProfileContext`:** кнопка не блокируется во время запроса, `toggleFavorite` берёт состояние из замыкания; на `Slow 3G` 3 клика за 180 мс ушли как 3 параллельных `POST/DELETE/POST`. В `ProfileContext` также нет `AbortController`/эпохи для `refreshProfile`/`saveGroupProfile`/`resetProfile`.
8. **`[FE-API-006]` + `[CFE-004]` Каскадная гонка «Институт → Предмет» на `/library`:** смена института не сбрасывает `subject_id` (если предметов > 100, старый `subject_id` вообще залипает); подтверждено в CDP отправкой лишнего `GET /api/materials?institute_id=3&subject_id=10`.
9. **`[FE-UI-001]` Принудительный `scrollTo(0, 0)` в `ScrollToTop` при «Назад» (`POP`):** при возврате из `/m/{id}` или `/teachers/{id}` студент каждый раз теряет позицию скролла.
10. **`[FE-UI-002]` Пагинация и фильтры с `replace: true`:** в `LibraryPage`, `TeachersPage`, `ForumPage` переключение страниц/фильтров перезаписывает историю браузера вместо `PUSH`, а вкладка в `ProfilePage` не хранится в URL — кнопка «Назад» выкидывает из раздела.
11. **`[FE-UI-003]` Повторный автозапуск `?q=` в DeepSeek LLM и залипание `teacher_id` на `/ai`:** возврат кнопкой «Назад» с рекомендованного материала `/m/{id}` на `/ai?q=...` повторно запускает SSE-стрим и дублирует ответ в `sessionStorage`.
12. **`[CFE-005]` Потеря вопроса на `/ai` при malformed JSON в SSE + отсутствие «Повторить» и перекрытие формы тостом:** если до первого `delta` приходит битый JSON, `onError` удаляет карточку вопроса и оставляет инпут пустым; при EOF/`event:error` в ленте нет кнопки «Повторить» (в отличие от `AiSearchWidget`), а тост в правом нижнем углу перекрывает кнопку «Спросить».

### `P1` — Производительность, вёрстка и живой UX студента
13. **`[CFE-001]` `PdfViewerModal` скачивает весь 46.7 МБ PDF одним запросом `HTTP 200` без `Range/206` и накручивает счётчик скачиваний:** URL передаётся без `?preview=true`, сервер не отдаёт `Accept-Ranges: bytes` — просмотр `/m/1078` качает `48 999 886` байт вместо подгрузки первых страниц.
14. **`[VIS-001]` Коллапс центральной колонки `TeacherHero` на `768×1024`:** заголовок `<h1>` сжимается до `53px` ширины и наползает на кнопку «В избранное», бейджи превращаются в `в...`, `Анал...`, `Лине...`.
15. **`[VIS-002]` Выход `SearchableSelect` за нижний край viewport на `360×640`:** список предметов в фильтрах `/library` уходит на `147px` ниже экрана (`bottom: 787` при `640px`).
16. **`[UX-001]` Агрессивный онбординг `ProfileModal`:** полноэкранная модалка выбора группы перекрывает контент при первом заходе на любую прямую ссылку (`/library`, `/teachers`, `/m/{id}`).
17. **`[UX-002]` Битые WebP-превью с `HTTP 404` без `onError` fallback (`/m/124`, `/m/3174`):** 3 белые полоски со сломанными иконками и невидимым белым `alt` на белом фоне.
18. **`[UX-003]` Красная плашка `ОШИБКА` и пугающий алерт на рабочих файлах (`/library`, `/m/3532`):** статус пайплайна индексации торчит наружу, отпугивая студента от материала с полностью рабочим PDF и превью.
19. **`[UX-004]` Утечка ФИО студентов и API-ключа в контент/заголовки:** `ИвченкоМатвей lr4 prez` (`/m/3174`), `ИвченкоМатвей lr1` (`/m/3018`), `Клименко В. М.` + bash-логин (`/m/24`), открытый `api_key='4bPbjJshpACAq3bvhyOT'` в `.ipynb` (`/m/280`).
20. **`[UX-005]` Оторванные GitHub `README.md` со ссылками в пустоту и сырой Markdown (`/m/243`, `/m/172`, `/m/683`, `/m/165`):** карточки содержат только оглавление без вложений или шаблон GitLab `Add your files` и рендерятся как сырой код с номерами строк.
21. **`[UX-006]` Массовая утечка технических ключей и кракозябр в заголовки/описания:** `new_subject` (`/m/42`, `/m/61`), `Описание изображения (DeepSeek Vision)` (`/m/1500`), `\linebreak` (`/m/278`), `/guillemotleft.cyr` (`/m/124`), `titlepage` (`/m/3453`), OCR-мусор (`ig'5xtF...` на `/m/51`, `/m/52`).
22. **`[UX-013]` Шумный поиск и отсутствие фильтра по курсу в `/library`:** запрос «лабы по численным методам 3 курс» возвращает `1652` материала (75% базы, включая 4 курс и лекции), а отдельного фильтра `Курс` в панели фильтров нет.

---

## 3. Полный реестр `P2` и `P3` находок (краткая карта)

- **`P2` — API, устойчивость и стресс (`14` находок):**
  - `FE-API-009`: в `askAiStream` `parseJsonPayload` не обёрнут в `try/catch` (без `reader.cancel()`), в `client.ts`/`admin.ts`/`ai_stream.ts`/`pow.ts` таймаут снимается до `res.text()`.
  - `FE-API-010`: PoW-решатель в main thread без ограничения времени, нет `AbortSignal` в форме/отзывах/форуме, в XHR нет `timeout`.
  - `FE-API-011`: возврат старого `institute_id` из URL при локальном сбросе в `AiAssistantPage`.
  - `CFE-006`: на `/upload` XHR при `429` выводит сырое `"Too Many Requests"`, а `role="alert"` оказывается за пределами экрана (`top: -264`); на `/m/{id}` при `500`/`ERR_FAILED` нет кнопки «Повторить» и пишется ложное «Возможно, материал был удалён»; на `/library`, `/teachers/{id}`, `/forum`, `/m/{id}` выводится английское `"Internal Server Error"`; в `DocumentPreviewLazy` при `451` — `"Сервер вернул статус 451"`.
  - `CFE-007`: на `/m/1186` (`42.8 МиБ` `.md`) кнопка `Открыть (MD)` не ставит `?preview=true` (но автопредпросмотр даёт `0` байт и `0` Long Tasks); спам 30 переключений вкладок `/admin` отправляет `116` запросов (`58` отменено).
  - `FE-UI-004`..`FE-UI-012`: рассинхрон `subjectSearch`/`subjectLabel` в `SearchableSelect`; вывод `ГОТОВ`/`error_message` на `/m/{id}`; сырые английские `404` на `/teachers/{id}` и `/forum/{id}`; `ErrorBoundary` не сбрасывается при смене URL; `PdfViewerModal` без `focus-trap` и `scrollbar-gutter`; битая ARIA-связка `Tabs` без `TabsContent` в 4 компонентах; невалидная вложенность `<button>` внутри `role="option"` в `SearchableSelect`/`AiMissionFilters`; повтор `FavoriteStar` гонки; потеря вопроса при SSE `error` и сброс селектов в `ProfileModal`.
- **`P2` — Визуалка и UX карточек (`16` находок):**
  - `VIS-003`..`VIS-008`: нет `aspect-ratio`/`width`/`height` у WebP-превью (CLS до `1200px`); низкий контраст `--ink-dim` (`2.59:1` в футере, `2.94:1` в `/profile`, `3.70–4.21:1` на панелях); `truncate` без `title` в предпросмотре файлов и `ВЫБРАТЬ ГР...` в шапке `1024–1280px`; перенос табов `ProfileModal` и скрытый скролл табов `/admin` на `360×640`; перекрытие стартовых примеров на `/ai` sticky-инпутом на `390×844`; мелкие touch-таргеты (`24×24`, `29–31px < 36px`).
  - `UX-007`..`UX-012`, `UX-014`..`UX-017`: ложное `формат MD` для `.docx` (`/m/42`, `/m/1868`) и обрезание 1-го слова имени файла (`/m/5`, `/m/802`, `/m/6`); дублирование `vision_summary` и `description` или повтор `h1`; лишняя кнопка `Открыть (DOC/ZIP/oversize)` рядом со «Скачать»; дубль преподавателя `/teachers/1389` («Анатолий Васильевич») vs `/teachers/2176` («Вестяк А. В.»); бейдж `3 СТР.` в быстром просмотре вместо `Первые 3 из N`, боковые сканы без поворота (`/m/1500`, `/m/47`) и белые пустые 1-е страницы (`/m/10`, `/m/43`, `/m/51`, `/m/52`); спам-описания и съеденные слова (`и задачи` в `/m/716`, `" "` в `/m/3531`, сплошь замазанный `/m/3185`); `HeaderSearch` не ищет преподавателей без файлов, а `/search` отдаёт `404`; на `390×844` кнопка скачивания уходит ниже 1-го экрана; фраза «ещё нет картинок» на legacy PDF (`/m/831`, `/m/854`, `/m/979`); пустой `/forum` (`0 тем`).
- **`P3` (`6` находок):** `FE-API-012` (CRLF в 4 файлах, схема URL в `getDownloadUrl`/`TeacherHero`), `FE-UI-013` (нет HTTP-fallback для копирования в `CodeTextView`/`IpynbView`/`TakedownsTab`, таймеры без очистки), `FE-UI-014` (клиппинг `HeaderSearch` на низком экране, нет `aria-label` на dropzone), `FE-UI-015` (`official_url`), `VIS-009` (усечённый placeholder поиска на `360px`), `CFE-008` (холодный Vite dev на `Slow 3G` > `45.5 с` vs `6.6–7.2 с` тёплый кэш; `+54` DOM-узла после 20 циклов `ProfileModal + BugReportModal`).

---

## 4. Ключевые цифры клиентского стресс-теста (Поток 5)

| Проверка | Фактический замер | Вывод |
|---|---|---|
| **Спам поиска/фильтров `/library` (30x, RTT 350–400 мс)** | `30–31` из `33` запросов отменено (`AbortController`), `0` ошибок в консоли, `finalHasStale = false` | Гонки поиска защищены; сломан только каскад `institute_id → subject_id` (`CFE-004`) |
| **Спам `HeaderSearch` / `/teachers` / `/tree` / `AiSearchWidget`** | `HeaderSearch`: `1` запрос на 30 вводов (debounce `220 мс`); везде `finalHasFresh = true`, `finalHasStale = false` | Защищено `AbortController` + seq |
| **Спам вкладок `/admin` (30x за 5.85 с)** | `116` HTTP-запросов (`58` отменено, `58` завершено) | Нет клиентского кэша вкладок (`CFE-007`) |
| **Спам кликов на `Slow 3G`** | `FavoriteStar`: **3 клика → 3 параллельных запроса**; `BugReport`, `Vote`, `Review`: `1` запрос | `FavoriteStar` без guard/очереди (`CFE-002`) |
| **Soak-тест памяти (20 циклов)** | `PdfViewerModal` (`12.95→15.52 МБ`, DOM `215→215`), `DocumentPreviewLazy` (`14.76→15.18 МБ`, DOM `1769→285`), Mobile `Sheet` (`13.18→14.35 МБ`, DOM `275→275`), `UploadPage` `blobsActive: 0`, **`ModerationTab` `blobsActive: 10`** | Утечка `blob:` URL в `ModerationTab` (`CFE-003`), `+54` DOM в `Profile+BugReport` (`CFE-008`) |
| **Тяжёлые файлы** | `/m/1186` (`42.8 МиБ` `.md`): автозагрузка `0` байт, `0` Long Tasks `>50 мс`; `/m/23` (`~1.98 МиБ` `.md`): `0` Long Tasks; `/m/1078` (`46.7 МБ` PDF): модалка скачала **`48 999 886` байт** (`HTTP 200`, `Range: null`, `1653 мс`) | Автопредпросмотр `.md` безопасен, но `PdfViewerModal` качает весь PDF целиком без `Range` и `?preview=true` (`CFE-001`) |
| **`Slow 3G` и Chaos-инъекции** | Warm `Slow 3G`: `6.6–7.2 с`; `429` на `/upload`: `"Too Many Requests"`, alert при `top: -264`; `500` на `/m/5`: нет «Повторить» + «удалён»; `/ai` SSE malformed JSON: вопрос потерян | Критичны исправления на `/ai`, `/upload` и `/m/{id}` (`CFE-005`, `CFE-006`) |

---

## 5. Анализ пробелов `frontend/tests/**` (прочитано после 100% аудита кода)

В репозитории присутствуют только **3 юнит-набора** (`ai_stream.test.ts` — 6 кейсов, `filePreview.test.ts` — 6 кейсов, `pow.test.ts` — 8 кейсов; итого ~20 тестов), 3 `esbuild`-раннера (`run_pow_tests.mjs`, `run_preview_tests.mjs`, `run_sse_tests.mjs`) и устаревший скомпилированный артефакт `frontend/tmp/ai_stream.test.mjs`.

**Что полностью НЕ покрыто существующими тестами:**
1. **Zero UI/DOM и маршрутных тестов:** ни одного теста на React-компоненты, роутинг, `App.tsx`, `ErrorBoundary`, `ProfileContext`, `LibraryPage`, `MaterialPage`, `AiAssistantPage`, `UploadPage`, `AdminPage`, `PdfViewerModal`, `SearchableSelect`, `FavoriteStar`, `ShareButton` (поэтому остались незамеченными `FE-UI-001..015`, `CFE-002..006`).
2. **Безопасность TMA и `blob:` URL:** `telegramWebApp.ts` вообще не тестируется — не проверяются ни утечка `#tgWebAppData=...` (`FE-API-001`), ни `viewportStableHeight`, ни `ModerationTab` с `image/svg+xml`/`text/html` и `revokeObjectURL` (`FE-API-007`, `CFE-003`).
3. **Пробел даже внутри `ai_stream.test.ts`:** тестируются `event: error` и EOF без `done`, но **нет теста на повреждённый JSON** в `meta`/`delta`/`done` (`FE-API-009`, `CFE-005`), нет теста на зависание `res.text()` после снятия таймера, и нет теста на `sendUgcXhr` при `429 Retry-After` (`CFE-006`).
4. **Контрактная сверка TypeScript ↔ OpenAPI/Pydantic:** нет автоматической проверки схем, поэтому просочились `MaterialListItem.description`, `TeacherReview.rating` (`Decimal` → string) и `UgcUploadResult` nullability (`FE-API-002..004`).
5. **Автоматический Browser/A11y/Visual smoke в CI:** в `.github/workflows/ci.yml` нет проверки вёрстки на `360–1440px`, ARIA-валидности (`TabsContent`, `combobox`), `Range/206` при просмотре PDF и `Line Ending = LF`.

---

## 6. Приоритизированная карта улучшений UI/UX и кода

1. **Спринт 0 (Немедленно — Безопасность и потери данных):**
   - Очищать `#tgWebAppData=...` через `history.replaceState` в `getTmaInitData()` до любого шаринга и отправки `page_url` (`FE-API-001`).
   - В `ModerationTab` запретить same-origin `blob:`-открытие для `text/html`/`image/svg+xml` (только скачивание или sandboxed `iframe`), добавить `AbortSignal` в `fetchAdminFileBlob` и отзывать `blob:` URL при `unmount` (`FE-API-007`, `CFE-003`).
   - Починить обработку malformed JSON и `onError` в `ai_stream.ts` + `AiAssistantPage` (возвращать вопрос в инпут, добавить кнопку «Повторить», сдвинуть тост выше нижней формы) и убрать повторный автозапуск `?q=` при «Назад» (`FE-API-009`, `FE-UI-003`, `CFE-005`).
2. **Спринт 1 (Навигация, гонки и контракты):**
   - Добавить сериализацию/блокировку `FavoriteStar` по ключу `(entityType, entityId)` (`FE-API-005`, `CFE-002`).
   - В `LibraryPage` сбрасывать `subject_id: null` при смене института (`FE-API-006`, `CFE-004`), добавить фильтр **`Курс` (1–6)** и улучшить многословный поиск (`UX-013`).
   - Сохранять скролл при `POP`-навигации (`ScrollToTop`), убрать `replace: true` у пагинации/фильтров и вынести вкладку `ProfilePage` в URL (`FE-UI-001`, `FE-UI-002`).
   - Синхронизировать контракты `types.ts`/`types_knowledge.ts` с бэкендом (`description`, `Decimal`, nullable поля `UgcUploadResult`, `sendUgcXhr` `Retry-After`) и перевести `PdfViewerModal` на `?preview=true` + поддержку `Accept-Ranges` / `206` (`FE-API-002..004`, `CFE-001`, `CFE-006`).
3. **Спринт 2 (Вёрстка, A11y и UX карточек «до уровня вау»):**
   - Починить `TeacherHero` на `768px` (`VIS-001`), flip/ограничение высоты `SearchableSelect` на `360px` (`VIS-002`), отступ под sticky-инпут `/ai` (`VIS-007`), контраст `--ink-dim` (`VIS-004`) и `aspect-ratio` у превью (`VIS-003`).
   - Поставить `onError` fallback на WebP-превью (`UX-002`), убрать технические бейджи `ГОТОВ`/`ОШИБКА` и кнопку `Открыть (...)` у `unsupported`/`oversize` (`UX-003`, `UX-009`), рендерить `.md` в читаемую типографику (`UX-005`), не дублировать `vision_summary` и `description` (`UX-008`), убрать агрессивный модал онбординга на прямых ссылках (`UX-001`), добавить кнопку «Повторить» на `/m/{id}` и скролл к `role="alert"` на `/upload` (`CFE-006`).
   - На стороне данных/бэкенда: дочистить деанон (`ИвченкоМатвей`, `Клименко В. М.`, `api_key=...`, `UX-004`), отфильтровать пустые README-индексы (`UX-005`), мусорные заголовки (`new_subject`, `DeepSeek Vision`, `\linebreak`, `/guillemotleft.cyr`, `UX-006`), смержить дубль `/teachers/1389 → 2176` (`UX-010`).

---

## 7. Целостность стенда после завершения аудита

- **Контейнеры:** `12/12` `Up` (`backend`, `db`, `pgbouncer`, `redis`, `redis-cache`, `minio`, `ml-service`, `frontend`, `bot`, `scraper`, `worker`, `worker-bulk`), `restarts=0`, `oom=false`.
- **БД PostgreSQL / Outbox / Redis:** зафиксировано `approved_materials = 2 189`, `pending_materials = 29`, `document_chunks = 71 964`, `outbox_open = 0` (`0` мутаций от браузера/аудита; последние записи БД `3847`/`3848` датированы `14:23:10 UTC` до начала прогонов); `llm_budget:2026-12-26:yuan = 0.020362` (`<= 0.03¥`).
- **Репозиторий и кодировка:** `git diff --stat` пустой (`0` изменённых отслеживаемых файлов); `git status --short` содержит только `?? docs/audits/02_frontend_ux/`; все файлы `00_FILE_COVERAGE.md`, `01..05_*.md` и `INDEX.md` в UTF-8 без BOM и с окончаниями строк LF (`CR=0`).
