# Фаза F.4 — Frontend, UI/UX, безопасность клиента и геометрия вёрстки

Инженерный план закрытия **всех 61 находок Аудита 2 (`docs/audits/02_frontend_ux/*`)** и стыковых контрактов с фазами `F.1`, `F.2`, `F.3`, `F.6`.  
Базовый срез кода на диске: ветка `feature/scraper`, `frontend` (React 18 + Vite 7.3.8 + Tailwind 3 + shadcn/ui/Radix + `pdfjs-dist` 4.10.38).

---

## 1. Цель, границы фазы и полный реестр закрываемых ID (`61/61`)

### 1.1. Цели фазы
1. **Ликвидировать клиентские уязвимости и утечки ресурсов (`P0` / `P1`):** очистка `#tgWebAppData=...` из URL hash до шаринга/жалоб, запрет same-origin `blob:` для SVG/HTML в админке, отзыв `blob:` URL и `AbortSignal` при размонтировании, PoW в Web Worker с дедлайном.
2. **Выровнять контракты и устойчивость к сбоям:** синхронизация TS-типов с Pydantic v2 (`MaterialListItem`, `TeacherReview`, `UgcUploadResult`), защита `askAiStream` от битого JSON и зависшего `res.text()`, русская локализация `404`/`429 Retry-After`/`451`/`500`/`ERR_FAILED`, сохранность вопроса и кнопка «Повторить» на `/ai` и `/m/{id}`.
3. **Починить навигацию, гонки состояния и кэширование:** сохранение скролла при `POP` в `ScrollToTop`, переход пагинации/фильтров с `replace: true` на `PUSH`, URL-вкладка `/profile`, сериализация `FavoriteStar` по ключу `(entityType, entityId)`, каскадный сброс `subject_id` при смене института, TTL-кэш вкладок `/admin`, сброс `ErrorBoundary` при смене URL.
4. **Довести вёрстку (`360–1440px`), WCAG/ARIA и студенческий UX:** поддержка `HTTP Range/206` + `?preview=true` в `PdfViewerModal`, `focus-trap` и `scrollbar-gutter`, фикс `TeacherHero` на `768px`, flip `SearchableSelect` на `360px`, контраст `--ink-dim >= 4.5:1` (WCAG AA), touch-таргеты `>= 36–44px`, мягкий баннер вместо блокирующей модалки онбординга, фильтр **`Курс` (1–6)**, `HeaderSearch` (`Ctrl+K`) по 3 сущностям, редирект `/search -> /library`, безопасный Markdown-рендерер для `.md`, `onError` fallback превью, кнопка поворота `90°`, уборка `ГОТОВ`/`ОШИБКА` и дублей описаний.
5. **Соблюсти архитектурные инварианты (`AGENTS.md` §4):** все модули `<= 650 L` (целевой бюджет после декомпозиции `pow.ts`, `UploadPage.tsx`, `AiAssistantPage.tsx` — `<= 450 L`), `0` `: any`, `0` `console.*`, `0` внешних CDN/шрифтов, `UTF-8 без BOM`, `LF (CR=0)`.

### 1.2. Границы и стыки с соседними фазами (`F.1`, `F.2`, `F.3`, `F.6`)

На клиенте закрываются **100%** клиентских, контрактных, визуальных и UX-проблем. Для 5 находок с серверной/данной частью зафиксированы явные интерфейсные стыки:

| Смежная фаза | Стык / Серверный контракт | Что делает F.4 на клиенте (и минимальный backend-стык) |
|---|---|---|
| **F.1 (`STR-002`, `TGB-CODE-019`)** | 1) `GET /api/materials/files/{id}/download` и `/download/{key}` обязаны поддерживать `Accept-Ranges: bytes` + `206 Partial Content` и проброс `?preview=true` без инкремента `downloads` (`CFE-001`).<br>2) `POST /api/auth/telegram-webapp` возвращает `401` на протухший `initData` (`TGB-CODE-019`). | 1) `MaterialPage` передаёт в `PdfViewerModal` URL с `?preview=true`, а `pdfjs-dist` настраивается на range-чтение (`disableAutoFetch: true`, `rangeChunkSize: 65536`).<br>2) `ProfileContext` / `telegramWebApp.ts` очищает `sessionStorage.mai_tma_init_data` при `401`, поддерживает `tgWebAppStartParam` и `viewportStableHeight`. |
| **F.2 / F.3 (Санитайзер, БД, Поиск)** | 1) Деанон ФИО/API-ключей в БД и санитайзере (`UX-004`).<br>2) Удаление/скрытие пустых GitHub `README`-индексов без вложений и `Add your files` (`UX-005`).<br>3) Очистка технических токенов (`new_subject`, `DeepSeek Vision`, `\linebreak`, `/guillemotleft.cyr`, OCR-мусора) в БД и генераторе описаний (`UX-006`, `UX-007`, `UX-012`), пересъёмка/пропуск белых первых страниц превью (`UX-011`).<br>4) Слияние дубля преподавателя `1389 -> 2176` (`UX-010`).<br>5) В `MaterialListOut` добавить `description: str \| None = None` (`FE-API-002`) + в `materials_repo.py` улучшить многословный поиск (стоп-слова «по/для/курс», извлечение `N курс`, `AND`-ранжирование — `UX-013`). | 1) Клиентская страховка `labels.ts` скрывает утечки (`new_subject`, `DeepSeek Vision`, LaTeX/Type1-артефакты, OCR-мусор, заглушки «фрагменты неизвестного содержания», несовпадение `формат MD` для `.docx`) и до прихода бэкенд-патчей не даёт им портить карточки.<br>2) В `LibraryPage` добавляется фильтр `Курс (1–6)` (параметр `course` уже принимается `GET /api/materials`) и чип «Мой курс».<br>3) Тип `MaterialListItem.description` выравнивается с бэкенд-патчем (nullable/optional), чтобы не падать при отсутствии поля. |
| **F.6 (Контент форума и финал QA)** | Наполнение `/forum` стартовыми закреплёнными тредами-рубрикаторами (`UX-017`) и сквозная приёмка всех фаз. | В F.4 пустое состояние `/forum` заменяется полезным рубрикатором-онбордингом с быстрыми шаблонами тем (сброс фильтра на `/forum/new?category=...&template=...`), чтобы раздел не выглядел «мёртвым» даже до сидирования. |

### 1.3. Полный реестр закрываемых ID (`61 / 61`)

#### Поток 1 — API, контракты, стримы, память, безопасность, TMA/PoW (`12/12`)
| ID | Приоритет | Суть дефекта | Подшаг | Целевые файлы / стык |
|---|---|---|---|---|
| `FE-API-001` | **P0** | Утечка `#tgWebAppData=...` в URL hash при шаринге и в `user_reports.page_url` | `F4-1` | `telegramWebApp.ts`, `ShareButton.tsx`, `ReportModal.tsx`, `BugReportModal.tsx` |
| `FE-API-002` | P1 | `MaterialListItem.description` отсутствует в `MaterialListOut` | `F4-2` | `api/types.ts`, `MaterialCard.tsx` + стык `backend/app/schemas.py`, `routers/materials.py` |
| `FE-API-003` | P1 | `TeacherReview.rating` — `Decimal` (строка в JSON) vs `number \| null` в TS | `F4-2` | `api/types_knowledge.ts`, `TeacherReviewsSection.tsx`, `lib/labels.ts` |
| `FE-API-004` | P1 | Nullability полей `url`, `page_count`, `tags` в `UgcUploadResult` | `F4-2` | `api/types.ts`, `UploadPage.tsx` (`useUploadForm.ts`) |
| `FE-API-005` | P1 | Гонка `FavoriteStar` / `ProfileContext` без очереди, `AbortController` и очистки протухшего TMA `401` | `F4-3` | `ProfileContext.tsx`, `telegramWebApp.ts`, `FavoriteStar.tsx` |
| `FE-API-006` | P1 | Каскад `institute_id -> subject_id` на `/library` + отсутствие проверки `signal.aborted` в `.then` | `F4-3` | `LibraryPage.tsx`, `TeachersPage.tsx`, `UploadPage.tsx` |
| `FE-API-007` | P1 | Same-origin `blob:` для `image/svg+xml`/`text/html` в `ModerationTab` + нет `AbortSignal` в `fetchAdminFileBlob` | `F4-1` | `ModerationTab.tsx`, `api/admin.ts` |
| `FE-API-008` | P1 | Не обрабатывается `viewportChanged`/`viewportStableHeight`, используется `100vh`, `postMessage(..., "*")` | `F4-1` | `telegramWebApp.ts`, `index.css`, `AiAssistantPage.tsx` |
| `FE-API-009` | P2 | `parseJsonPayload` в `askAiStream` без `try/catch` + `reader.cancel()`; таймаут снимается до `res.text()` | `F4-2` | `api/ai_stream.ts`, `api/client.ts`, `api/admin.ts`, `lib/pow.ts` |
| `FE-API-010` | P2 | PoW в main thread без дедлайна, нет `AbortSignal` в форме/форуме/отзывах, нет `xhr.timeout` | `F4-2`, `F4-5` | `lib/pow.ts` -> `workers/powWorker.ts`, `api/{materials,forum,teachers}.ts`, `UploadPage.tsx` |
| `FE-API-011` | P2 | Возврат сброшенного `institute_id` из URL в `AiAssistantPage` (`urlCtx.* \|\| prev.*`) | `F4-3`, `F4-4` | `AiAssistantPage.tsx` (`useAiChat.ts`) |
| `FE-API-012` | P3 | CRLF вместо LF (10 файлов на диске) и отсутствие проверки схемы URL в `getDownloadUrl`/`TeacherHero` | `F4-1` | 10 файлов LF + `lib/urlSafety.ts`, `api/materials.ts`, `TeacherHero.tsx` |

#### Поток 2 — Страницы, компоненты, `shadcn/ui`, URL-стейт и A11y (`15/15`)
| ID | Приоритет | Суть дефекта | Подшаг | Целевые файлы / стык |
|---|---|---|---|---|
| `FE-UI-001` | P1 | `ScrollToTop` сбрасывает скролл в `0` при «Назад» (`POP`) | `F4-3` | `App.tsx` |
| `FE-UI-002` | P1 | Пагинация/фильтры с `replace: true`, вкладка `/profile` и `filtersOpen` не в URL | `F4-3` | `LibraryPage.tsx`, `TeachersPage.tsx`, `ForumPage.tsx`, `TeacherDetailPage.tsx`, `ProfilePage.tsx` |
| `FE-UI-003` | P1 | Повторный автозапуск `?q=` в DeepSeek при «Назад» + залипание `teacher_id` на `/ai` | `F4-4` | `AiAssistantPage.tsx` (`useAiChat.ts`) |
| `FE-UI-004` | P2 | Рассинхрон `subjectSearch`/`subjectLabel` при смене института и закрытии `SearchableSelect` | `F4-3` | `LibraryPage.tsx`, `TeachersPage.tsx`, `SearchableSelect.tsx` |
| `FE-UI-005` | P2 | Бейджи `ГОТОВ`/`ОШИБКА`, сырой `error_message` на `/m/{id}` и `#${post.id}` в `ThreadPage` | `F4-6` | `MaterialPage.tsx`, `MaterialCard.tsx`, `ThreadPage.tsx` |
| `FE-UI-006` | P2 | Сырые англоязычные 404/ошибки на `TeacherDetailPage` и `ThreadPage` | `F4-8` | `lib/errorMessages.ts`, `TeacherDetailPage.tsx`, `ThreadPage.tsx` |
| `FE-UI-007` | P2 | `ErrorBoundary` не сбрасывается при смене URL и выводит сырой `error.message` | `F4-3` | `App.tsx`, `ErrorBoundary.tsx` |
| `FE-UI-008` | P2 | `PdfViewerModal` без `focus-trap`, возврата фокуса и `scrollbar-gutter` | `F4-6` | `PdfViewerModal.tsx`, `index.css` |
| `FE-UI-009` | P2 | Битая ARIA-связка `Radix Tabs` (`TabsTrigger` без `TabsContent`) в 4 компонентах | `F4-7` | `ProfilePage.tsx`, `AiSearchWidget.tsx`, `TeacherMaterialsSection.tsx`, `GroupsLevel.tsx` |
| `FE-UI-010` | P2 | `<button>` внутри `role="option"`, нет `aria-controls`/`aria-activedescendant`, `placeholder:text-slate-300` | `F4-7` | `SearchableSelect.tsx`, `AiMissionFilters.tsx` |
| `FE-UI-011` | P2 | Гонка при быстром двойном клике по `FavoriteStar` | `F4-3` | `FavoriteStar.tsx`, `ProfileContext.tsx` |
| `FE-UI-012` | P2 | Потеря вопроса на `/ai` при SSE `error` до `delta` и сброс селектов в `ProfileModal` | `F4-3`, `F4-4` | `AiAssistantPage.tsx` (`useAiChat.ts`), `ProfileModal.tsx` |
| `FE-UI-013` | P3 | «Копировать» без HTTP-fallback и таймеры `setTimeout` без cleanup при `unmount` | `F4-1` | `lib/clipboard.ts`, `CodeTextView.tsx`, `IpynbView.tsx`, `TakedownsTab.tsx`, `AiMissionFilters.tsx`, `GroupQuickSearch.tsx`, `ModerationTab.tsx` |
| `FE-UI-014` | P3 | Клиппинг `HeaderSearch` по высоте на низком экране и отсутствие `aria-label` на dropzone | `F4-7` | `HeaderSearch.tsx`, `UploadFilesDropzone.tsx` |
| `FE-UI-015` | P3 | Отсутствие проверки протокола `card.official_url` в `TeacherHero` | `F4-1` | `lib/urlSafety.ts`, `TeacherHero.tsx` |

#### Поток 3 — Визуальная геометрия и вёрстка (`9/9`)
| ID | Приоритет | Суть дефекта | Подшаг | Целевые файлы / стык |
|---|---|---|---|---|
| `VIS-001` | P1 | Коллапс центральной колонки `TeacherHero` на `768×1024` и наложение `<h1>` на кнопку | `F4-7` | `TeacherHero.tsx` |
| `VIS-002` | P1 | Выпадающий список `SearchableSelect` вылезает ниже viewport на `360×640` | `F4-7` | `SearchableSelect.tsx` |
| `VIS-003` | P2 | Отсутствие `aspect-ratio`/габаритов у WebP-превью и изображений (CLS до `1200px`) | `F4-6` | `MaterialFilesSection.tsx` |
| `VIS-004` | P2 | Контраст `--ink-dim` (`#64748b`) и `text-ink-dim/70` ниже WCAG AA `4.5:1` (`2.59–4.21:1`) | `F4-7` | `index.css`, `tailwind.config.js`, `App.tsx` |
| `VIS-005` | P2 | Обрезание `truncate` без `title` (превью/алиасы) и усечение `ProfileChip` на `1024–1280px` | `F4-7` | `MaterialFilesSection.tsx`, `TeacherHero.tsx`, `ProfileChip.tsx` |
| `VIS-006` | P2 | Перенос табов в `ProfileModal` и скрытый скролл табов `/admin` на `360×640` | `F4-7` | `ProfileModal.tsx`, `AdminPage.tsx` |
| `VIS-007` | P2 | Sticky-форма `/ai` перекрывает стартовые примеры на `390×844` | `F4-4`, `F4-7` | `AiAssistantPage.tsx` |
| `VIS-008` | P2 | Мелкие touch-таргеты (`24×24`, `29–31px < 36px`) в 6 компонентах | `F4-7` | `AdminLoginGate.tsx`, `CodeTextView.tsx`, `MaterialFilesSection.tsx`, `AiSearchWidget.tsx`, `ProfilePage.tsx`, `App.tsx` |
| `VIS-009` | P3 | Усечённый placeholder поиска на `/library` и `/teachers` при `360×640` | `F4-7` | `LibraryPage.tsx`, `TeachersPage.tsx` |

#### Поток 4 — Продуктовый UX студента и досмотр карточек (`17/17`)
| ID | Приоритет | Суть дефекта | Подшаг | Целевые файлы / стык |
|---|---|---|---|---|
| `UX-001` | P1 | Блокирующая модалка `ProfileModal` при первом заходе на любую прямую ссылку | `F4-8` | `ProfileContext.tsx`, `OnboardingBanner.tsx`, `App.tsx` |
| `UX-002` | P1 | Битые WebP-превью `404` без `onError` fallback и белый `alt` на белом фоне | `F4-6` | `MaterialFilesSection.tsx` |
| `UX-003` | P1 | Красная плашка `ОШИБКА` и пугающий алерт на рабочих файлах с превью | `F4-6` | `MaterialCard.tsx`, `MaterialPage.tsx`, `lib/labels.ts` |
| `UX-004` | P1 | Утечка ФИО студентов (`ИвченкоМатвей`, `Клименко В. М.`) и API-ключа в `.ipynb` | `F4-6` + **F.2/F.3** | Стык с санитайзером/БД `F.2/F.3` + страховка вывода в `labels.ts` |
| `UX-005` | P1 | Оторванные GitHub `README.md` и рендер `.md` как сырого кода с номерами строк | `F4-6` + **F.2/F.3** | `MarkdownDocView.tsx`, `DocumentPreviewLazy.tsx`, `labels.ts` + фильтр README в `F.2/F.3` |
| `UX-006` | P1 | Утечка `new_subject`, `DeepSeek Vision`, `\linebreak`, `/guillemotleft.cyr`, OCR-мусора | `F4-6` + **F.2/F.3** | `lib/labels.ts` (санитарная очистка title/description) + БД `F.2/F.3` |
| `UX-007` | P2 | Ложное `формат MD` для `.docx` и обрезанное первое слово в `download_filename` | `F4-6` + **F.2/F.3** | `lib/labels.ts`, `MaterialPage.tsx` + фикс санитайзера имён в `F.2/F.3` |
| `UX-008` | P2 | Блок `vision_summary` дублирует `description` или повторяет `h1` | `F4-6` | `MaterialPage.tsx`, `lib/labels.ts` |
| `UX-009` | P2 | Бесполезная кнопка `Открыть (MD/DOC/ZIP/IPYNB)` для `unsupported`/`oversize` | `F4-6` | `MaterialFilesSection.tsx` |
| `UX-010` | P2 | Дубль преподавателя `/teachers/1389` («Анатолий Васильевич») vs `/teachers/2176` | `F4-8` + **F.2/F.6** | Слияние в БД `F.2/F.6`; на фронте скрытие явных бесфамильных дублей без потери карточки |
| `UX-011` | P2 | Бейдж `3 стр.` вместо `Первые 3 из N`, нет поворота на `90°` в превью, белые 1-е стр. | `F4-6` + **F.2/F.3** | `MaterialFilesSection.tsx` (текст + поворот `90°`) + регенерация превью в `F.2/F.3` |
| `UX-012` | P2 | Спам-описания (`обезличенный фрагмент`, `License GPLv3+`) и съеденные слова ПДн | `F4-6` + **F.2/F.3** | `lib/labels.ts` + перегенерация/очистка описаний в `F.2/F.3` |
| `UX-013` | P1 | Шумный многословный поиск (`1652` рез.) и отсутствие фильтра `Курс` (1–6) на `/library` | `F4-8` + **F.3** | `LibraryPage.tsx` (фильтр `Курс` + «Мой курс») + стык `backend/app/repositories/materials_repo.py` |
| `UX-014` | P2 | `HeaderSearch` ищет только материалы; `/search` возвращает `404` | `F4-5`, `F4-8` | `HeaderSearch.tsx` (Материалы+Преподаватели+Группы), `App.tsx` (`/search -> /library`) |
| `UX-015` | P2 | На `390×844` кнопки «Открыть/Скачать» уезжают ниже первого экрана `/m/{id}` | `F4-6` | `MaterialPage.tsx` |
| `UX-016` | P2 | Вводящая в заблуждение фраза «ещё нет картинок» на `legacy` PDF (`preview_status='none'`) | `F4-6` | `MaterialFilesSection.tsx` |
| `UX-017` | P2 | Пустой раздел `/forum` (`0 тем` во всех категориях) | `F4-8` + **F.6** | `ForumPage.tsx` (стартовые шаблоны) + сид-треды `F.6` |

#### Поток 5 — Клиентский стресс, heap и network chaos (`8/8`)
| ID | Приоритет | Суть дефекта | Подшаг | Целевые файлы / стык |
|---|---|---|---|---|
| `CFE-001` | P1 | `PdfViewerModal` качает весь 46.7 МБ PDF одним `200` без `Range/206` и без `?preview=true` | `F4-6` + **F.1** | `MaterialPage.tsx`, `PdfViewerModal.tsx` + `backend/app/routers/materials.py` (`STR-002`) |
| `CFE-002` | P1 | Гонка при спаме `FavoriteStar` на `Slow 3G` (3 клика → 3 параллельных запроса) | `F4-3` | `FavoriteStar.tsx`, `ProfileContext.tsx` |
| `CFE-003` | P1 | Утечка `10/10` `blob:` URL в `ModerationTab` после ухода с `/admin` | `F4-1` | `ModerationTab.tsx`, `api/admin.ts` |
| `CFE-004` | P1 | Каскадный лишний запрос `/api/materials` со старым `subject_id` при смене института | `F4-3` | `LibraryPage.tsx` |
| `CFE-005` | P1 | Потеря вопроса на `/ai` при битом JSON в SSE, нет «Повторить», тост перекрывает «Спросить» | `F4-4` | `api/ai_stream.ts`, `AiAssistantPage.tsx`, `AiChatTurn.tsx`, `ToastProvider.tsx` |
| `CFE-006` | P2 | Сырые `Internal Server Error`/`Too Many Requests`, `role="alert"` за экраном `/upload`, нет Retry на `/m/{id}`, `451` в превью | `F4-2`, `F4-6`, `F4-8` | `lib/errorMessages.ts`, `api/materials.ts`, `UploadPage.tsx`, `MaterialPage.tsx`, `DocumentPreviewLazy.tsx` |
| `CFE-007` | P2 | `Открыть (MD)` на `/m/1186` без `?preview=true`; спам вкладок `/admin` даёт 116 запросов | `F4-5`, `F4-6` | `MaterialFilesSection.tsx`, `AdminPage.tsx`, `lib/adminTabCache.ts` |
| `CFE-008` | P3 | Медленный холодный Vite dev на `Slow 3G` + `+54` DOM-узла после 20 циклов `ProfileModal+BugReportModal` | `F4-3`, `F4-8` | `ProfileModal.tsx`, `BugReportModal.tsx`, `vite.config.ts` (pre-bundle warmup / cleanup) |

---

## 2. Подшаги (`F4-1` .. `F4-8`) по зависимостям

```
F4-1 (TMA / blob: / URL / Clipboard / LF)
  └─▶ F4-2 (Контракты TS↔Pydantic / HTTP & SSE resilience / ErrorMapper / XHR)
        ├─▶ F4-3 (Состояние / Гонки / History PUSH & POP / ErrorBoundary / Modal GC)
        │     ├─▶ F4-4 (ИИ-ассистент /ai: SSE state machine, ?q=, Повторить, тост)
        │     └─▶ F4-5 (Декомпозиция powWorker, UploadPage, AiAssistantPage, /admin TTL cache)
        ├─▶ F4-6 (Viewer & Card UX: Range/206 + ?preview=true, Markdown, fallback, метаданные)
        └─▶ F4-7 (CSS/Layout/WCAG/ARIA: TeacherHero, SearchableSelect flip, --ink-dim, Tabs, touch)
              └─▶ F4-8 (Продукт: мягкий онбординг, Курс + поиск, Ctrl+K x3, /search, /forum, QA & CI)
```

| Подшаг | Зависимости | Закрываемые ID | Ключевой результат и критерий готовности (Exit Gate) |
|---|---|---|---|
| **F4-1. Безопасность TMA, `blob:` и гигиена утилит** | — | `FE-API-001`, `FE-API-007`, `FE-API-008`, `FE-API-012`, `FE-UI-013`, `FE-UI-015`, `CFE-003` | `#tgWebAppData=` вырезается `history.replaceState` до рендера/шаринга; `viewportStableHeight` задаёт CSS-переменную; `postWebAppEvent` шлёт на проверенный origin; `ModerationTab` не открывает HTML/SVG в same-origin `blob:` и чистит все URL на `unmount`; единые `clipboard.ts` и `urlSafety.ts`; все `frontend/**` в `LF (CR=0)`. |
| **F4-2. Контракты API, устойчивость HTTP/SSE/XHR и локализация ошибок** | `F4-1` | `FE-API-002`, `FE-API-003`, `FE-API-004`, `FE-API-009`, `FE-API-010` (XHR/Signal), `CFE-006` (маппер + XHR) | `types.ts`/`types_knowledge.ts` совпадают с Pydantic v2; `askAiStream` оборачивает `JSON.parse` в `try/catch` и вызывает `reader.cancel()`; таймаут в `client.ts`/`admin.ts`/`ai_stream.ts`/`pow.ts` активен до конца `res.text()`; `sendUgcXhr` имеет `timeout` и парсит `Retry-After`; единый `errorMessages.ts` переводит `429`/`451`/`500`/`ERR_FAILED`. |
| **F4-3. Состояние, гонки, история браузера и утечки DOM** | `F4-1`, `F4-2` | `FE-API-005`, `FE-API-006`, `FE-API-011`, `FE-UI-001`, `FE-UI-002`, `FE-UI-004`, `FE-UI-007`, `FE-UI-011`, `FE-UI-012` (`ProfileModal`), `CFE-002`, `CFE-004`, `CFE-008` (DOM) | `FavoriteStar` сериализуется по ключу `(type, id)`; `ProfileContext` защищён `AbortController`/эпохой и чистит `sessionStorage` при `401`; смена института сбрасывает `subject_id` и `subjectSearch`; `ScrollToTop` не скроллит на `POP`; фильтры/пагинация используют `PUSH`; вкладка `/profile` в URL; `ErrorBoundary` сбрасывается при смене `location.key`; 20 циклов `ProfileModal+BugReportModal` дают `0` лишних DOM-узлов. |
| **F4-4. Машина состояний `/ai` и SSE UX** | `F4-2`, `F4-3` | `FE-UI-003`, `FE-UI-012` (`/ai`), `CFE-005`, `VIS-007` | После автозапуска `?q=` URL очищается через `replaceState`/router `replace`, исключая повтор в DeepSeek при «Назад»; `teacher_id` честно сбрасывается при уходе на `/ai`; ошибка SSE до `delta` возвращает вопрос и показывает кнопку «Повторить» в `AiChatTurn`; тосты смещаются выше sticky-инпута. |
| **F4-5. Декомпозиция тяжёлых модулей, PoW WebWorker и кэш `/admin`** | `F4-2`, `F4-3` | `FE-API-010` (Worker/deadline), `CFE-007` (`/admin` кэш), `FE-API-012` (удаление `tmp/ai_stream.test.mjs`) | `pow.ts` выносит вычисления в `powWorker.ts` с таймаутом `15 с` и фолбэком; `UploadPage.tsx` и `AiAssistantPage.tsx` декомпозированы до `<= 450 L` с корректным скроллом к `role="alert"` (`CFE-006`); `/admin` переиспользует `adminTabCache.ts` (`TTL 30 с`, при 30 переключениях вкладок уходит `<= 5` запросов вместо `116`); `frontend/tmp/ai_stream.test.mjs` удалён, `run_sse_tests.mjs` переведён на `os.tmpdir()`. |
| **F4-6. Просмотрщики, PDF `Range/206`, Markdown и чистота `/m/{id}`** | `F4-2` + стык `F.1/F.2/F.3` | `CFE-001`, `CFE-006` (`451`/`500` на `/m/{id}`), `CFE-007` (`Открыть MD`), `FE-UI-005`, `FE-UI-008`, `VIS-003`, `UX-002..009`, `UX-011`, `UX-012`, `UX-015`, `UX-016` | `PdfViewerModal` работает через `?preview=true` + `Range/206` (на `/m/1078` первые 2 страницы грузятся диапазонами вместо 49 МБ), имеет `focus-trap` и `scrollbar-gutter`; `.md` рендерится через безопасный `MarkdownDocView` («Читать / Исходник»); WebP-превью имеют `onError` fallback, `aspect-ratio`, поворот `90°`, честный бейдж `Первые 3 из N стр.`; убраны `ГОТОВ`/`ОШИБКА`, дубли `vision_summary`, кнопка `Открыть (DOC/ZIP/oversize)` и мусорные строки; на `390×844` панель «Открыть · Скачать» видна на 1-м экране. |
| **F4-7. Вёрстка, контраст WCAG AA и доступность (ARIA/Touch)** | `F4-3` | `VIS-001`, `VIS-002`, `VIS-004`, `VIS-005`, `VIS-006`, `VIS-008`, `VIS-009`, `FE-UI-009`, `FE-UI-010`, `FE-UI-014` | `TeacherHero` не схлопывается на `768px`; `SearchableSelect` переворачивается вверх или ужимает `max-height` на `360px` и не содержит `<button>` внутри `role="option"`; `--ink-dim` поднят до `#8899B0` (`>= 4.5:1` везде); все 4 `Tabs` имеют `TabsContent`; все touch-таргеты `>= 36px`; на `360px` нет переноса табов `ProfileModal` и усечения `ProfileChip`. |
| **F4-8. Продуктовый UX студента, `Курс` + `Ctrl+K` и финальная QA/CI матрица** | `F4-5`, `F4-6`, `F4-7` + стык `F.2/F.3/F.6` | `UX-001`, `UX-010`, `UX-013`, `UX-014`, `UX-017`, `FE-UI-006`, `CFE-006` (финал), `CFE-008` (warmup) | Прямые ссылки не блокируются `ProfileModal` (показывается мягкий `OnboardingBanner`); в `/library` добавлен фильтр `Курс (1–6)` + чип «Мой курс» и улучшен многословный поиск; `HeaderSearch` (`Ctrl+K`) ищет по Материалам + Преподавателям + Группам; `/search` редиректит на `/library`; `/teachers/:id` и `/forum/:id` локализованы; пустой `/forum` даёт шаблоны тем; все новые DOM/контракт/Browser QA тесты зелены в CI. |

---

## 3. Карта изменений по файлам (`текущие L -> прогноз L <= 650 L`)

### 3.1. Существующие файлы `frontend/`

| Файл | Текущие L | Прогноз L | Основные изменения |
|---|---:|---:|---|
| `frontend/package.json` | 40 | ~52 | Добавить dev-скрипты (`test:unit`, `test:contracts`, `test:lf`) и легковесный DOM-тест раннер (`jsdom` + `@testing-library/react` или `happy-dom` — без тяжёлых фреймворков) |
| `frontend/vite.config.ts` | 33 | ~42 | `optimizeDeps.include` для ключевых Radix/Lucide модулей (ускорение холодного старта dev на `Slow 3G` — `CFE-008`) |
| `frontend/index.html` | 36 | ~36 | Проверка viewport-fit и мета-тегов для TMA |
| `frontend/tailwind.config.js` | 77 | ~79 | Обновить `ink-dim` (`#8899B0`), `ink-muted` (`#A5B4C9`) |
| `frontend/src/index.css` | 441 | ~470 | `--ink-dim: #8899B0`, `--ink-muted: #A5B4C9`; `html { scrollbar-gutter: stable; }`; `.app-shell { min-height: var(--tg-viewport-stable-height, 100dvh); }`; класс `--toast-bottom-offset` |
| `frontend/src/App.tsx` | 150 | ~185 | `ScrollToTop` с проверкой `useNavigationType() !== "POP"`; `<ErrorBoundary resetKey={location.key}>`; `<Route path="/search" ...>` редирект на `/library`; `<OnboardingBanner />`; убрать `text-ink-dim/70` и увеличить `min-h-[36px]` кнопок футера |
| `frontend/src/lib/telegramWebApp.ts` | 111 | ~195 | Вырезка `#tgWebAppData=...` через `history.replaceState`, `clearTmaInitData()`, парсинг `tgWebAppStartParam`, подписка на `viewportChanged` (`--tg-viewport-stable-height`), строгий `targetOrigin` в `postWebAppEvent` |
| `frontend/src/lib/pow.ts` | **640** | **~240** | Вынесение SHA-256 перебора в `workers/powWorker.ts` + дедлайн `15 с` + обвязка `fetchPowChallenge` / `requestWithPow` (`timeout` покрывает `res.text()`) |
| `frontend/src/lib/filePreview.ts` | 430 | ~445 | Экспорт безопасного парсера для `MarkdownDocView`, санитизация инлайн-ссылок/заголовков в `.md` |
| `frontend/src/lib/labels.ts` | 330 | ~385 | `parseReviewRating()`, клиентская санитарная очистка `cleanMaterialTitle()`/`formatMaterialDescription()` от `new_subject`, `DeepSeek Vision`, `\linebreak`, `/guillemotleft.cyr`, OCR-мусора и заглушек; удаление `ГОТОВ`/`ОШИБКА` из пользовательского UI; проверка расширения `.docx` vs `формат MD` |
| `frontend/src/api/client.ts` | 214 | ~235 | Удержание `AbortController` таймаута до завершения `extractDetail(res)` / `res.text()` |
| `frontend/src/api/admin.ts` | 365 | ~380 | `signal?: AbortSignal` в `fetchAdminFileBlob`, удержание таймаута до `res.text()`/`res.blob()` |
| `frontend/src/api/ai_stream.ts` | 388 | ~415 | `parseJsonPayload` внутри `try/catch` с `await reader.cancel()` перед `reportStreamError`; удержание таймера до `extractDetail(res)` |
| `frontend/src/api/materials.ts` | 207 | ~235 | `xhr.timeout = 120_000`, `ontimeout`, `formatRateLimitMessage` (`Retry-After`) в `sendUgcXhr`; `signal` в `submitReport`; `safeFileUrl` в `getDownloadUrl`/`getPreviewFetchUrl` |
| `frontend/src/api/forum.ts` | 32 | ~38 | Параметр `signal?: AbortSignal` в `createThread` и `createPost` |
| `frontend/src/api/teachers.ts` | 52 | ~58 | Параметр `signal?: AbortSignal` в `createTeacherReview` |
| `frontend/src/api/types.ts` | 294 | ~300 | `MaterialListItem.description?: string \| null`; `UgcUploadResult` (`url?: string \| null`, `page_count?: number \| null`, `tags?: string[] \| null`); `ReportSubmitOptions` |
| `frontend/src/api/types_knowledge.ts` | 345 | ~348 | `TeacherReview.rating: string \| number \| null` |
| `frontend/src/context/ProfileContext.tsx` | 331 | ~375 | Пер-ключевой мьютекс/очередь `pendingFavoritesRef` + `favoritesRef`; `AbortController` + epoch в `refreshProfile`/`save*`/`resetProfile`; очистка `initData` при `401`; мягкий флаг `onboardingBannerVisible` вместо `autoOpened` модалки; обработка `startapp` |
| `frontend/src/components/ErrorBoundary.tsx` | 76 | ~88 | Проп `resetKey: string` (`componentDidUpdate`), сокрытие сырого `error.message` под спойлер «Технические детали» |
| `frontend/src/components/ToastProvider.tsx` | 121 | ~130 | Поддержка `bottom-[var(--toast-bottom-offset,1.25rem)]` и переход на `LF` |
| `frontend/src/components/FavoriteStar.tsx` | 74 | ~82 | Подписка на `isFavoritePending(entityType, entityId)` (`disabled={pending}`, `aria-busy={pending}`) |
| `frontend/src/components/ShareButton.tsx` | 86 | ~55 | Использование `lib/clipboard.ts`, вырезка TMA hash через `sanitizeShareUrl()`, `min-h-[36px]`, `LF` |
| `frontend/src/components/ReportModal.tsx` | 267 | ~272 | Очистка `#tgWebAppData` в `page_url` перед отправкой; проброс `AbortController` на unmount |
| `frontend/src/components/BugReportModal.tsx` | 250 | ~258 | Очистка `#tgWebAppData` в `page_url`; проверка cleanup listener-ов и state при закрытии (`CFE-008`) |
| `frontend/src/components/HeaderSearch.tsx` | 315 | ~420 | Параллельный поиск по 3 секциям (Материалы + Преподаватели + Группы); адаптивная позиция `top-[6vh] sm:top-[12vh]` и `max-h-[46vh]` на низких экранах |
| `frontend/src/components/SearchableSelect.tsx` | 276 | ~340 | Расчёт свободного пространства снизу/сверху (flip вверх + динамический `maxHeight`); ARIA `aria-controls` + `aria-activedescendant`, замена `<li role="option"><button>` на `<li role="option">` без вложенного интерактива; корректный `placeholder:text-ink-dim`; сброс `query` при закрытии/смене `value` |
| `frontend/src/components/ProfileChip.tsx` | 51 | ~55 | Увеличенный `max-w` на `lg/xl`, чтобы «Выбрать группу» не обрезалось (`ВЫБРАТЬ ГР...`) |
| `frontend/src/components/ProfileModal.tsx` | 339 | ~355 | Инициализация `manualInstitute`/`manualCourse` из `profile` при открытии; однострочные табы на `360px` (`Найти группу` / `Вручную`); подсказка при достижении `limit: 12`; чистый unmount |
| `frontend/src/components/MaterialCard.tsx` | 161 | ~165 | Убрана плашка `ГОТОВ`/`ОШИБКА`, поддержка optional `description` |
| `frontend/src/components/PdfViewerModal.tsx` | 398 | ~450 | `disableAutoFetch: true`, `disableStream: false`, `rangeChunkSize: 65536`; `focus-trap` и возврат фокуса на кнопку-триггер при закрытии |
| `frontend/src/components/preview/DocumentPreviewLazy.tsx` | 236 | ~265 | Передача в `MarkdownDocView` для `.md`/`.markdown`; локализация `451` (парсинг JSON `detail` и скрытие «Скачать оригинал» при `451`) и `500` через `errorMessages.ts` |
| `frontend/src/components/preview/MaterialFilesSection.tsx` | 421 | ~485 | `onError` fallback для 404 WebP-превью; `aspect-[3/4]` / `min-h-[260px]` скелетон без CLS; честный бейдж `Первые N из M стр.` + поворот `90°` для WebP; удаление кнопки `Открыть (DOC/ZIP/oversize)` и страховка `?preview=true`; замена «ещё нет картинок» на `legacy` PDF; `title` на `truncate` имени файла; `min-h-[36px]` кнопок |
| `frontend/src/components/preview/CodeTextView.tsx` | 123 | ~125 | `copyTextWithFallback` из `lib/clipboard.ts`, cleanup таймера `copied`, кнопки `min-h-[36px]` |
| `frontend/src/components/preview/IpynbView.tsx` | 217 | ~220 | `copyTextWithFallback` из `lib/clipboard.ts`, cleanup таймера `copied` |
| `frontend/src/components/AiAnswer.tsx` | 505 | ~505 | Повторное использование `InlineText` / `RichText` для `MarkdownDocView` (без дублирования парсера) |
| `frontend/src/components/AiChatTurn.tsx` | 166 | ~195 | Кнопка «Повторить» (`onRetry`) у карточек с `incompleteError` или ошибкой генерации |
| `frontend/src/components/AiMissionFilters.tsx` | 408 | ~415 | Фикс `<button>` внутри `role="option"`, `aria-activedescendant`, cleanup `onBlur` timer |
| `frontend/src/components/AiSearchWidget.tsx` | 454 | ~465 | Добавление `<TabsContent>` для `files`/`ai` (`FE-UI-009`), `min-h-[36px]` у `TabsTrigger` |
| `frontend/src/components/UploadFilesDropzone.tsx` | 212 | ~216 | Явный `aria-label` на dropzone-кнопке (`FE-UI-014`) |
| `frontend/src/components/teachers/TeacherHero.tsx` | 110 | ~118 | Фикс сетки/обёртки на `768px` (`w-full lg:w-auto` у блока кнопок); `title` у алиасов; `isSafeHttpUrl(card.official_url)` |
| `frontend/src/components/teachers/TeacherMaterialsSection.tsx` | 151 | ~160 | Обёртывание списка материалов в `<TabsContent>` (`FE-UI-009`) |
| `frontend/src/components/teachers/TeacherReviewsSection.tsx` | 195 | ~200 | `parseReviewRating(review.rating)` (строка/число), передача `AbortSignal` при unmount |
| `frontend/src/components/tree/GroupsLevel.tsx` | 174 | ~180 | Обёртывание контента курса в `<TabsContent>` (`FE-UI-009`) |
| `frontend/src/components/tree/GroupQuickSearch.tsx` | 140 | ~145 | Cleanup `onBlur` таймера при unmount (`FE-UI-013`) |
| `frontend/src/components/admin/AdminLoginGate.tsx` | 136 | ~138 | Увеличение touch-таргета кнопки «Показать токен» до `h-9 w-9` (`36×36px`) |
| `frontend/src/components/admin/ModerationTab.tsx` | 318 | ~360 | Безопасный inline whitelist MIME + sandboxed iframe/download для HTML/SVG; передача `AbortSignal` в `fetchAdminFileBlob`; отслеживание и мгновенный `revokeObjectURL` на `unmount`; интеграция с `adminTabCache.ts` |
| `frontend/src/components/admin/TakedownsTab.tsx` | 305 | ~310 | `copyTextWithFallback` из `lib/clipboard.ts`, cleanup таймера `copied`, `adminTabCache.ts` |
| `frontend/src/components/admin/ReportsTab.tsx` | 329 | ~335 | Интеграция с `adminTabCache.ts` |
| `frontend/src/components/admin/OutboxDlqTab.tsx` | 348 | ~355 | Интеграция с `adminTabCache.ts` |
| `frontend/src/components/admin/ScraperQuotasTab.tsx` | 333 | ~340 | Интеграция с `adminTabCache.ts` |
| `frontend/src/pages/AdminPage.tsx` | 339 | ~360 | Градиентный индикатор прокрутки табов на `360px` (`VIS-006`); проброс `invalidateAdminCache()` при `onDataChanged` и `handleLogout` |
| `frontend/src/pages/LibraryPage.tsx` | 521 | ~565 | Фильтр **`Курс` (1–6)** + чип «Мой курс»; сброс `subject_id: null` и `subjectSearch`/`subjectLabel` при смене института; `PUSH` вместо `replace: true` для фильтров/пагинации; `filtersOpen` в URL или `sessionStorage`; проверка `signal.aborted`; короткий placeholder на `360px`; русские ошибки через `errorMessages.ts` |
| `frontend/src/pages/MaterialPage.tsx` | 480 | ~510 | `?preview=true` в `PdfViewerModal` (`getPreviewFetchUrl`); кнопка «Повторить» на `500`/`ERR_FAILED` + русские ошибки; убран бейдж `ГОТОВ`/`ОШИБКА` и сырое `error_message`; дедупликация `vision_summary` vs `description`/`title`; компактная мобильная панель «Открыть · Скачать» на первом экране (`390×844`) |
| `frontend/src/pages/AiAssistantPage.tsx` | **618** | **~330** | Декомпозиция в `hooks/useAiChat.ts` + `components/ai/AiChatHeader.tsx`; `100dvh`/`--tg-viewport-stable-height`; сдвиг `--toast-bottom-offset`; отступ `pb-32` над sticky-формой; кнопка «Повторить» |
| `frontend/src/pages/UploadPage.tsx` | **631** | **~320** | Декомпозиция в `hooks/useUploadForm.ts` + `components/upload/UploadMetadataFields.tsx`; авто-скролл к `role="alert"`; передача `AbortSignal` в `uploadUgcMaterial` |
| `frontend/src/pages/TeachersPage.tsx` | 465 | ~475 | Сброс `subjectLabel`/`subjectSearch` при смене института, `PUSH` для пагинации/фильтров, проверка `signal.aborted`, короткий placeholder на `360px` |
| `frontend/src/pages/TeacherDetailPage.tsx` | 299 | ~310 | Русская локализация `404`/`500` через `errorMessages.ts`, без дубля тостом на `404`, `PUSH` для `type`/`page` |
| `frontend/src/pages/ProfilePage.tsx` | 526 | ~540 | Синхронизация `tab` с URL `?tab=`; `<TabsContent>` для 4 вкладок; `min-h-[36px]` у `TabsTrigger`; контрастный счётчик на активной вкладке |
| `frontend/src/pages/ForumPage.tsx` | 256 | ~285 | `PUSH` при смене категории; улучшенное пустое состояние со стартовыми шаблонами тем; локализация ошибок |
| `frontend/src/pages/ThreadPage.tsx` | 258 | ~270 | Локализация `404`/`500` через `errorMessages.ts`; удаление технического `#${post.id}` из заголовка жалобы |
| `frontend/tests/run_sse_tests.mjs` | 24 | ~26 | Замена `/tmp/ai_stream.test.mjs` на `join(tmpdir(), ...)` |
| `frontend/tmp/ai_stream.test.mjs` | **685** | **УДАЛИТЬ** | Удаление устаревшего скомпилированного артефакта (и добавление `frontend/tmp/` в проверку чистоты) |
| **10 файлов с `CRLF`** (`postcss.config.js`, `tsconfig.node.json`, `ShareButton.tsx`, `Skeleton.tsx`, `ToastProvider.tsx`, `LessonTypeBadges.tsx`, `TreeBreadcrumbs.tsx`, `lib/env.ts`, `lib/usePageTitle.ts`, `NotFoundPage.tsx`) | — | те же | Конвертация окончаний строк строго в `LF (CR=0)` (`FE-API-012`) |

### 3.2. Новые файлы `frontend/src/**` и `frontend/tests/**` (все `<= 450 L`)

| Новый файл | Прогноз L | Назначение |
|---|---:|---|
| `frontend/src/workers/powWorker.ts` | ~220 | Web Worker для SHA-256 PoW (short-block + multi-block + deadline) (`FE-API-010`) |
| `frontend/src/lib/clipboard.ts` | ~45 | Единый `copyTextWithFallback` (Clipboard API + hidden `textarea`) (`FE-UI-013`) |
| `frontend/src/lib/urlSafety.ts` | ~50 | `isSafeHttpUrl`, `isSafeInternalOrHttpUrl`, `stripTmaHashFromUrl` (`FE-API-001`, `FE-API-012`, `FE-UI-015`) |
| `frontend/src/lib/errorMessages.ts` | ~95 | Единый словарь/маппер `toRussianErrorMessage(err, context)` (`404`, `428`, `429 Retry-After`, `451`, `500–504`, `0`/`ERR_FAILED`) (`CFE-006`, `FE-UI-006`) |
| `frontend/src/lib/adminTabCache.ts` | ~65 | TTL-кэш (`30 с`) и реестр инвалидации для 5 вкладок `/admin` (`CFE-007`) |
| `frontend/src/hooks/useAiChat.ts` | ~290 | Выделенная логика SSE-стрима, `sessionStorage`-истории, очистки `?q=`, `teacher_id` и повтора (`FE-UI-003`, `CFE-005`, декомпозиция `AiAssistantPage.tsx`) |
| `frontend/src/components/ai/AiChatHeader.tsx` | ~75 | Шапка, бейдж контекста профиля и кнопка очистки истории (`/ai`) |
| `frontend/src/hooks/useUploadForm.ts` | ~270 | Выделенное состояние загрузки, валидации файлов, XHR/AbortSignal и `uploadPrefs` (`FE-API-010`, декомпозиция `UploadPage.tsx`) |
| `frontend/src/components/upload/UploadMetadataFields.tsx` | ~160 | Поля названия, описания, института, предмета, типа и преподавателя (`UploadPage.tsx`) |
| `frontend/src/components/preview/MarkdownDocView.tsx` | ~150 | Безопасный рендерер `.md` без `innerHTML` с переключателем «Читать / Исходник» (`UX-005`) |
| `frontend/src/components/OnboardingBanner.tsx` | ~75 | Ненавязчивый баннер выбора группы поверх/внизу без блокировки прямых маршрутов (`UX-001`) |
| `frontend/tests/telegramWebApp.test.ts` | ~120 | Юнит-тесты `telegramWebApp.ts` + `urlSafety.ts` (`FE-API-001`, `FE-API-008`, `TGB-CODE-019`) |
| `frontend/tests/errorAndModeration.test.ts` | ~160 | Юнит-тесты `errorMessages.ts`, `adminTabCache.ts`, фильтра MIME `ModerationTab` и `sendUgcXhr` (`429`/`timeout`) |
| `frontend/tests/uiStateAndA11y.test.ts` | ~240 | DOM/React-тесты (`SearchableSelect` flip+ARIA, `TabsContent`, `FavoriteStar` queue, `LibraryPage` cascade+Курс, `ErrorBoundary` reset, `ScrollToTop` POP) |
| `frontend/tests/check_contracts_and_lf.mjs` | ~140 | Автосверка `OpenAPI <-> types*.ts` + проверка `LF (CR=0)` и отсутствия `frontend/tmp` / `: any` / `console.*` |

### 3.3. Минимальный стык в `backend/` (согласован с `F.1` / `F.3`)

| Файл `backend/` | Изменение (в границах стыка) | Связь |
|---|---|---|
| `backend/app/schemas.py`, `routers/materials.py`, `routers/search.py` | Добавить `description: str \| None = None` в `MaterialListOut` (обрезка до `240` симв. в `_to_list` после санитарной очистки) | `FE-API-002` |
| `backend/app/routers/materials.py`, `services/material_delivery.py` | Поддержка `Range` / `Accept-Ranges: bytes` / `206 Partial Content` (стык с `F.1 STR-002`) | `CFE-001` |
| `backend/app/repositories/materials_repo.py` | Фильтрация стоп-слов («по», «для», «курс»), извлечение `N курс` при `course is None` и `AND`-первый проход для многословных запросов (стык с `F.3`) | `UX-013` |

---

## 4. Конкретная инженерная механика

### 4.1. Безопасность TMA (`FE-API-001`, `FE-API-008`, `TGB-CODE-019`)

1. **Очистка `#tgWebAppData=...` до рендера и шаринга (`telegramWebApp.ts` + `urlSafety.ts`):**
   - Вынести вызов `stripTmaHashParams()` прямо внутрь `readInitDataFromHash()` и дополнительно вызывать его при инициализации `initTelegramWebApp()` **до** монтирования страниц.
   - Парсинг и очистка:
     ```ts
     const TMA_HASH_KEYS = [
       "tgWebAppData",
       "tgWebAppVersion",
       "tgWebAppPlatform",
       "tgWebAppThemeParams",
       "tgWebAppStartParam",
     ];
     ```
     Из `window.location.hash` сначала читаются `tgWebAppData` (сохраняется в `sessionStorage.mai_tma_init_data`) и `tgWebAppStartParam` (сохраняется в `sessionStorage.mai_tma_start_param`). Затем все `tgWebApp*` ключи удаляются из hash, а `window.history.replaceState(null, "", pathname + search + remainingHash)` перезаписывает адресную строку **без перезагрузки и без потери query/path**.
   - `ShareButton`, `ReportModal` и `BugReportModal` используют `sanitizePublicPageUrl(window.location.href)` из `urlSafety.ts`, который дополнительно вырезает `#tgWebAppData=...` на уровне строки, даже если сторонний код восстановит фрагмент.
2. **Обработка `401` на протухший `initData` (`TGB-CODE-019`, `FE-API-005`):**
   - В `ProfileContext` при `authTelegramWebApp(initData, signal)` если вернулся `ApiError` со статусом `401` или `403`, вызывается `clearTmaInitData()` (удаляет `sessionStorage.mai_tma_init_data`), чтобы браузер не зацикливал битую подпись при каждом обновлении.
3. **`startapp` (`tgWebAppStartParam`):**
   - На старте `ProfileContext` после синхронизации сессии проверяет `consumeTmaStartParam()`:
     - `m_<id>` → `navigate("/m/<id>", { replace: true })`
     - `t_<id>` → `navigate("/teachers/<id>", { replace: true })`
     - `g_<id>` → `navigate("/tree?group_id=<id>", { replace: true })`
     - `lib` / `ai` / `upload` → соответствующий маршрут.
4. **Viewport, клавиатура и `postMessage` (`FE-API-008`):**
   - `initTelegramWebApp()` считывает `webApp.viewportStableHeight` и подписывается на `webApp.onEvent?.("viewportChanged", syncViewportVar)`, выставляя `document.documentElement.style.setProperty("--tg-viewport-stable-height", `${height}px`)` (и синхронизируя `setHeaderColor("#05080e")` / `setBackgroundColor("#05080e")`).
   - `.app-shell` (`index.css`) и корневой контейнер `AiAssistantPage` используют `min-h-[var(--tg-viewport-stable-height,100dvh)]` вместо `100vh`.
   - `postWebAppEvent(eventType)` определяет `targetOrigin` из `document.referrer` (разрешены только `https://web.telegram.org`, `https://webk.telegram.org`, `https://webz.telegram.org`, `window.location.origin`), никогда не передавая `"*"` в `window.parent.postMessage`.

### 4.2. Изоляция `blob:`-просмотра в админке (`FE-API-007`, `CFE-003`)

1. **Строгий whitelist inline-просмотра (`ModerationTab.tsx`):**
   - Разрешённые для `window.open` / inline MIME: `application/pdf`, растровые `image/png`, `image/jpeg`, `image/webp`, `image/gif`, `image/bmp`, чистый `text/plain`.
   - **Запрещённые для same-origin `blob:`:** `image/svg+xml`, `text/html`, `application/xhtml+xml`, `application/javascript`, `text/javascript`, `application/xml`. При их встрече `ModerationTab` **не** вызывает `window.open(blobUrl)`, а:
     - для `text/html` / `image/svg+xml` либо принудительно инициирует скачивание (`<a download>`), либо отображает превью внутри модального `<iframe sandbox="" srcDoc={safeText} />` (строго **без** `allow-same-origin` и **без** `allow-scripts`).
2. **Управление жизненным циклом и отменой:**
   - `fetchAdminFileBlob(fileId, { inline, timeoutMs, signal })` принимает внешний `AbortSignal`, объединяя его с таймаутом.
   - В `ModerationTab` создаётся `blobUrlsRef = useRef<Set<string>>(new Set())` и `revokeTimersRef = useRef<Map<string, number>>(new Map())`, а также `fetchAbortRef = useRef<AbortController | null>(null)`.
   - При размонтировании `ModerationTab` (`useEffect` cleanup): отменяется активный `fetchAbortRef.current?.abort()`, очищаются все таймеры из `revokeTimersRef` и немедленно вызывается `URL.revokeObjectURL(url)` для каждого оставшегося URL в `blobUrlsRef`. Отзыв для `download` выполняется через 5 с после клика (вместо 60 с).

### 4.3. Контракты, HTTP/SSE-устойчивость, XHR и PoW WebWorker (`FE-API-002..004`, `FE-API-009`, `FE-API-010`, `CFE-006`)

1. **Выравнивание TS-типов:**
   - `MaterialListItem.description?: string | null` (синхронизировано с добавлением поля в `MaterialListOut` на бэкенде + защита на клиенте если поле `undefined`).
   - `TeacherReview.rating: string | number | null` + утилита `parseReviewRating(raw: string | number | null | undefined): number | null` (`Number(raw)` с проверкой `Number.isFinite`).
   - `UgcUploadResult`: `url?: string | null`, `page_count?: number | null`, `tags?: string[] | null`.
   - `lib/urlSafety.ts`: `safePublicUrl(url)` (`http:`/`https:` или относительный `/`) используется в `getDownloadUrl`, `getPreviewFetchUrl` и `TeacherHero.official_url`.
2. **Таймауты на чтение тела ошибки и отмена SSE (`FE-API-009`):**
   - В `fetchApi` (`client.ts`), `adminFetch` (`admin.ts`), `askAiStream` (`ai_stream.ts`) и `fetchPowChallenge` (`pow.ts`) таймер `timeoutMs` **не очищается до `await extractDetail(res)`**. Очистка переносится в блок после чтения тела (`finally` / после `extractDetail`), чтобы зависшее тело 502/504 гарантированно отменялось по `controller.abort()`.
   - В `askAiStream` (`dispatchFrames`): каждый вызов `parseJsonPayload` для `meta` / `delta` / `done` оборачивается в локальный `try/catch`. При ошибке парсинга JSON немедленно вызывается `await reader.cancel().catch(() => undefined)`, затем `reportStreamError(new ApiError(502, "Повреждённый фрагмент ответа от сервера. Повторите запрос."))`. Если `handlers.onError` не задан, `reader.cancel()` также выполняется **до** выброса исключения.
3. **Устойчивость `sendUgcXhr` и единый маппер ошибок (`CFE-006`):**
   - В `sendUgcXhr`: `xhr.timeout = 120_000`, `xhr.ontimeout` → `ApiError(408, ...)`; при `xhr.status === 429` парсится `xhr.getResponseHeader("Retry-After")` (переиспользуется общий хелпер `formatRateLimitSeconds(headerVal, detail)`).
   - Новый `lib/errorMessages.ts` маппит сырые технические ответы (`"Internal Server Error"`, `"Too Many Requests"`, `"Not Found"`, `"Teacher not found"`, `"Thread not found"`, статус `451`, `0`/`ERR_FAILED`) на понятные русские формулировки.
4. **PoW в Web Worker с жёстким дедлайном (`FE-API-010`):**
   - Алгоритм `compressSha256Block` + `sha256ShortBlock` переносится в `src/workers/powWorker.ts` (`40–220 L`).
   - В `solvePowChallenge` добавляется `deadlineMs` (`Math.min(15_000, Math.max(2_000, (expires_at - nowSec - 3) * 1000))`).
   - Если `typeof Worker === "function"` (браузер), запускается `new Worker(new URL("../workers/powWorker.ts", import.meta.url), { type: "module" })` с поддержкой `AbortSignal` (`worker.terminate()` мгновенно при отмене/таймауте). В Node-тестах и окружениях без `Worker` используется компактный fallback-импорт общего чистого модуля с проверкой `Date.now() > deadlineAt` каждые `YIELD_INTERVAL` итераций.
   - `createThread`, `createPost`, `createTeacherReview`, `submitReport` принимают `signal?: AbortSignal`; `UploadPage` прокидывает `AbortController.signal` и отменяет загрузку при `unmount`.

### 4.4. Гонки состояния, навигация, история браузера и TTL-кэш `/admin`

1. **Сериализация `FavoriteStar` и эпохи в `ProfileContext` (`FE-API-005`, `FE-UI-011`, `CFE-002`):**
   - В `ProfileContext`:
     - `favoritesRef = useRef<FavoriteRef[]>(favorites)` — всегда актуальный снимок.
     - `favoriteQueueRef = useRef<Map<string, Promise<void>>>(new Map())` + состояние `pendingFavoriteKeys: ReadonlySet<string>` — повторные клики по одному `(entityType, entityId)` либо блокируются на кнопке (`disabled={pending}`, `aria-busy={pending}`), либо строго сериализуются в цепочку `prevPromise.then(...)`.
     - `profileEpochRef = useRef(0)` + `profileAbortRef` в `refreshProfile`, `saveGroupProfile`, `saveManualProfile`, `resetProfile`: устаревший запрос не может перезаписать результат более поздней мутации.
2. **Каскад «Институт → Предмет» (`FE-API-006`, `FE-UI-004`, `CFE-004`):**
   - В `LibraryPage` при смене `institute_id` вызывается `updateParams({ institute_id: next || null, subject_id: null })`, одновременно очищаются `subjectSearch("")` и `subjectLabel("")` (аналогично исправляется очистка в `TeachersPage`).
   - Удаляется ограничение `total <= items.length`: если `subject_id` не валиден для нового института (`!items.some(...)` при отсутствии поискового фильтра, либо бэкенд не вернул `include_id`), `subject_id` сбрасывается детерминированно.
   - Во всех `getSubjectsPage(...).then(...)` добавляется `if (controller.signal.aborted) return;`.
   - В `SearchableSelect` при закрытии списка (`close()`) вызывается `onSearchRef.current?.("")` (если список открывался с непустым `query`), чтобы родительские `options` не оставались отфильтрованными при следующем открытии.
3. **История браузера (`FE-UI-001`, `FE-UI-002`, `FE-UI-007`):**
   - `ScrollToTop`: `const navType = useNavigationType();` — скролл в `(0, 0)` выполняется **только** при `navType !== "POP"` (при нажатии «Назад» браузер сохраняет/восстанавливает позицию в списке).
   - `LibraryPage`, `TeachersPage`, `ForumPage`, `TeacherDetailPage`: `updateParams` по умолчанию использует `{ replace: false }` (`PUSH`), чтобы пагинация, смена категории форума и переключение фильтров формировали переходы истории браузера.
   - `ProfilePage`: активная вкладка `tab` читается из `searchParams.get("tab")` и обновляется через `setSearchParams({ tab: next }, { replace: false })`.
   - `ErrorBoundary`: оборачивается внутренним компонентом `<RouteAwareErrorBoundary>` внутри `<BrowserRouter>`, передающим `resetKey={location.pathname + location.search}`; в `componentDidUpdate(prevProps)` при `prevProps.resetKey !== this.props.resetKey` выполняется `this.setState({ error: null })`. Сырой `error.message` скрыт за `<details>` («Техническая информация»).
4. **TTL-кэш вкладок `/admin` (`CFE-007`):**
   - `lib/adminTabCache.ts`: `Map<string, { data: unknown; expiresAt: number }>` с `TTL = 30_000 мс` и методом `invalidateAdminCache(prefix?)`.
   - Вкладки `ModerationTab`, `ReportsTab`, `OutboxDlqTab`, `TakedownsTab`, `ScraperQuotasTab` при монтировании мгновенно рендерят свежие данные из кэша (0 HTTP-запросов при быстром перелистывании вкладок в течение 30 с). Любая мутация (`approve`/`reject`/`takedown`/`resolve`/`retry`/`delete`/`run`), нажатие кнопки «Обновить» или `handleLogout()` сбрасывают кэш.

### 4.5. SSE State Machine на `/ai` (`FE-UI-003`, `FE-UI-012`, `CFE-005`, `VIS-007`)

```
[Mount /ai?q=X&teacher_id=Y]
   │  (consume ?q=X -> replace URL to /ai?teacher_id=Y without q)
   ▼
[IDLE] ──submit(q)──▶ [STREAMING: turn={question:q, text:""}]
   ▲                        │
   │                        ├─ onMeta + onDelta ──▶ text += chunk
   │                        │
   │                        ├─ onDone ──▶ appendHistory(completed) -> [IDLE]
   │                        │
   │                        └─ error (JSON broken / EOF / event:error / 429):
   │                             ├─ if text.trim() === "":
   │                             │     restore question into input (if empty)
   │                             │     AND appendHistory({..., incompleteError: msg, answer: empty})
   │                             └─ if text.trim() !== "":
   │                                   appendHistory({..., incompleteError: msg, answer: partial})
   │                                   (card renders "Прервано" + button "Повторить")
```

- **Отмена повторного автозапуска `?q=` (`FE-UI-003`):** как только эффект автозапуска на `/ai` подхватил `initialQuestion`, вызывается `setSearchParams(nextWithoutQ, { replace: true })` (и ключ запуска пишется в `window.history.state`). Возврат по кнопке «Назад» с `/m/{id}` открывает `/ai` уже без `q=...` в URL, показывая сохранённый в `sessionStorage` диалог без повторного вызова DeepSeek.
- **Сброс `teacher_id` и контекста (`FE-API-011`, `FE-UI-003`):** эффект синхронизации `searchParams` обновляет `context` из URL **только** при изменении самого URL (`prevSearchParamsRef`), не перетирая ручные сбросы пользователя; при отсутствии `teacher_id` в URL на свежем переходе `teacherName` и `teacherQuery` очищаются.
- **Позиция тоста (`CFE-005`) и отступ (`VIS-007`):** `AiAssistantPage` устанавливает `--toast-bottom-offset: 6.25rem` (`100px`) на `document.documentElement` на время монтирования, чтобы уведомления `ToastProvider` всплывали над sticky-формой ввода, не перекрывая кнопку «Спросить». Для ленты примеров на `/ai` нижний отступ задаётся `pb-32` (`128px`).

### 4.6. Просмотрщики документов, PDF `Range/206` и UX карточки `/m/{id}`

1. **PDF Range/206 + `?preview=true` (`CFE-001`, `FE-UI-008`):**
   - `MaterialPage` передаёт в `PdfViewerModal` `fileUrl={getPreviewFetchUrl(pdfModalFile.url)}` (ставит `?preview=true`, чтобы просмотр в модалке не накручивал `downloads`).
   - `PdfViewerModal` вызывает `pdfjsLib.getDocument({ url: fileUrl, withCredentials: true, enableXfa: false, isEvalSupported: false, disableAutoFetch: true, disableStream: false, rangeChunkSize: 65536 })`.
   - На стыке с `F.1 (STR-002)` серверный `_serve_file_download` обрабатывает заголовок `Range: bytes=start-end` через `storage.client().get_object(..., offset=start, length=end - start + 1)`, отдаёт `206 Partial Content`, `Content-Range`, `Accept-Ranges: bytes`.
   - В `PdfViewerModal` добавляется `focus-trap` (циклирование `Tab` / `Shift+Tab` внутри модального заголовка и области просмотра, сохранение `document.activeElement` при открытии и возврат `.focus()` при закрытии), а в `index.css` для `html` добавляется `scrollbar-gutter: stable` (исключает сдвиг макета на `15–17px` при `overflow: hidden`).
2. **Безопасный Markdown-рендерер (`UX-005`):**
   - Новый `components/preview/MarkdownDocView.tsx` использует `parseSafeMarkdownBlocks` + безопасный текстовый рендерер (заголовки `h1–h4`, списки, код-блоки с подсветкой границы, таблицы, ссылки только `http:`/`https:`, 0 `dangerouslySetInnerHTML`) с переключателем режима в шапке: **`Читать` (по умолчанию для `.md`/`.markdown`) | `Исходник`**.
3. **UX превью и чистоты карточки (`UX-002`, `UX-003`, `UX-006..009`, `UX-011`, `UX-015`, `UX-016`, `VIS-003`):**
   - **WebP `onError` + `aspect-ratio` + поворот `90°` (`UX-002`, `UX-011`, `VIS-003`):** каждое превью-`<img>` оборачивается в контейнер с `min-h-[260px]` / `aspect-[3/4]` до `onLoad` (после загрузки переключается на натуральные `aspectRatio = img.naturalWidth / img.naturalHeight`), имеет кнопку поворота на `90°` в шапке быстрого просмотра (`transform: rotate(${deg}deg)` + коррекция контейнера), бейдж **`Первые ${preview_pages} из ${material.page_count} стр.`** (если `page_count > preview_pages`). При `onError` битая страница помечается в state: если упали все страницы, блок автоматически переключается в режим `pdf_modal` с кнопкой «Открыть PDF во встроенном просмотрщике» (никаких белых полос с битыми картинками).
   - **Удаление лишних кнопок (`UX-009`, `CFE-007`):** в списке «Прикреплённые файлы» для `unsupported` и `exceedsLimit` файлов кнопка `Открыть (DOC/ZIP/MD/IPYNB)` **не рендерится** — остаётся одна честная кнопка `Скачать`.
   - **Мобильная панель действий (`UX-015`):** на `MaterialPage` сразу под заголовком и мета-строкой (на `< sm` или если есть файлы) выводится компактная строка действий `Открыть` (модалка PDF / скролл к превью) + `Скачать (размер)`, чтобы на `390×844` файл скачивался в 1 тап с первого экрана.
   - **Уборка технических кишок (`UX-003`, `UX-006..008`, `UX-012`, `UX-016`, `FE-UI-005`):**
     - В `MaterialCard` и `MaterialPage` не рендерятся бейджи `ГОТОВ`/`ОШИБКА` и пугающий жёлтый алерт «обратитесь к модератору»; вместо этого при `status === "failed"` или `chunk_count === 0` показывается спокойная сноска: *«Текст файла не распознан для ИИ-поиска, но документ доступен для просмотра и скачивания»*.
     - Блок `vision_summary` на `MaterialPage` скрывается, если его нормализованный текст (без пробелов/пунктуации/регистра) совпадает или является префиксом `title` или `description` (`UX-008`).
     - `labels.ts`: `cleanMaterialTitle()` и `formatMaterialDescription()` отсеивают технические токены (`new_subject`, `DeepSeek Vision`, `\linebreak`, `\fancyhead`, `/guillemotleft.cyr`, OCR-мусор с высокой долей небуквенных символов, шаблоны `Обезличенный фрагмент текста неизвестного содержания`, `License GPLv3+`) и исправляют ложное `формат MD`, если у материала файл с расширением `.docx`/`.pdf`/`.pptx`.
     - В `MaterialFilesSection` строка «ещё нет картинок» на `legacy` PDF заменяется на «Доступен встроенный просмотрщик PDF (страницы подгружаются по мере чтения)».

### 4.7. CSS, геометрия (`360–1440px`), контраст и WCAG/ARIA (`VIS-001..009`, `FE-UI-009`, `FE-UI-010`, `FE-UI-014`)

1. **Контрастность (`VIS-004`):**
   - Расчёт WCAG AA против палитры стенда (`--bg: #05080E`, `--panel: #0A111D`, `--panel-2: #0F1929`, активная вкладка `#0F2E46`):
     - Было `--ink-dim: #64748B` → `4.21:1` / `3.97:1` / `3.70:1` / `2.94:1` (в футере с `/70` — `2.59:1`).
     - Станет **`--ink-dim: #8899B0`** → **`6.90:1`** (`--bg`), **`6.51:1`** (`--panel`), **`6.07:1`** (`--panel-2`), **`4.82:1`** (активная вкладка `#0F2E46`).
     - **`--ink-muted: #A5B4C9`** (вместо `#94A3B8`) сохраняет чёткое визуальное разделение уровней `--ink` (`#F1F5F9`) → `--ink-muted` (`#A5B4C9`) → `--ink-dim` (`#8899B0`).
   - В футере `App.tsx` убирается полупрозрачность `text-ink-dim/70` → `text-ink-dim`.
2. **`TeacherHero` на `768×1024` (`VIS-001`):**
   - Блок кнопок действий (`FavoriteStar`, `ShareButton`, «Спросить ИИ», `mai.ru`) получает `w-full lg:w-auto lg:shrink-0`, а текстовый блок `min-w-[220px] flex-1` — гарантирует перенос блока кнопок на вторую строку при ширине `< 1024px`, исключая сжатие `<h1>` до `53px`.
3. **`SearchableSelect` flip/max-height и ARIA (`VIS-002`, `FE-UI-010`):**
   - При открытии (`open === true`) `useLayoutEffect` измеряет `rootRef.current.getBoundingClientRect()` и `window.innerHeight`:
     - `spaceBelow = window.innerHeight - rect.bottom - 12`
     - `spaceAbove = rect.top - 12`
     - Если `spaceBelow < 220 && spaceAbove > spaceBelow`, список открывается вверх (`bottom-full mb-1`) с `maxHeight: Math.min(256, spaceAbove)px`; иначе вниз (`top-full mt-1`) с `maxHeight: Math.min(256, Math.max(140, spaceBelow))px`. Пересчёт вешается на `resize` / `scroll` с `passive: true`.
   - ARIA-разметка в `SearchableSelect` и `AiMissionFilters`:
     - На `<input role="combobox">` добавляются `aria-controls={listboxId}` и `aria-activedescendant={open && activeOption ? optionId(activeOption) : undefined}`.
     - Внутри `<li id={...} role="option" aria-selected={...} tabIndex={-1}>` убирается вложенный `<button>` — клик/hover вешаются на сам `<li>` (валидный WAI-ARIA `listbox`).
     - Плейсхолдер пустого поля меняется с `placeholder:text-slate-300` на `placeholder:text-ink-dim` (визуально отличается от выбранного значения).
4. **Табы (`FE-UI-009`, `VIS-006`) и мобильные детали (`VIS-005..009`, `FE-UI-014`):**
   - Во всех 4 компонентах (`ProfilePage`, `AiSearchWidget`, `TeacherMaterialsSection`, `GroupsLevel`) панели содержимого оборачиваются в `<TabsContent value={...}>`.
   - `ProfileModal`: укороченные подписи вкладок (`Найти группу` и `Вручную`) с `flex-nowrap whitespace-nowrap`, чтобы помещаться в 1 ряд на `360px`.
   - `AdminPage`: вокруг ленты вкладок добавляется wrapper с правым градиентным индикатором скролла на `< md` (`after:pointer-events-none after:bg-gradient-to-l after:from-canvas`) и `scroll-px-3`.
   - `ProfileChip`: на `lg`/`xl` убирается жёсткое сжатие `lg:max-w-[7.5rem]` (или текст сокращается до «Группа» только на узком `< lg`, а на `lg+` даётся `min-w-fit` за счёт скрытия вторичного текста «STUDENT DUMP» на `lg` как уже сделано в `AppHeader`).
   - Touch-таргеты (`VIS-008`): кнопка глазка в `AdminLoginGate` → `h-9 w-9` (`36×36px`), кнопки `CodeTextView`/`MaterialFilesSection` → `min-h-[36px]`, кнопки футера и табы `ProfilePage`/`AiSearchWidget` → `min-h-[36px]`.
   - `MaterialFilesSection` и `TeacherHero` (алиасы): добавляется `title={...}` на все элементы с `truncate`.
   - `HeaderSearch`: `top-[6vh] sm:top-[12vh]` и `max-h-[45vh]` списка результатов, чтобы на низких экранах (400px) футер с `Esc` не клиппировался (`FE-UI-014`).
   - `LibraryPage`/`TeachersPage`: лаконичные плейсхолдеры (`Название, предмет или автор…`, `ФИО или прозвище…`) для `360px` (`VIS-009`).

### 4.8. Продуктовые UX-фичи (`UX-001`, `UX-013`, `UX-014`, `UX-017`)

1. **Мягкий онбординг вместо блокирующей модалки (`UX-001`):**
   - `ProfileContext` больше **не** открывает полноэкранный `ProfileModal` автоматически на старте (`setOnboardingOpen(true)` вызывается только по явному клику пользователя на чип в шапке, кнопку «Выбрать группу» или в `OnboardingBanner`).
   - Вместо этого при `!hasProfile && !dismissed && !isAdminRoute` показывается компактный неблокирующий `OnboardingBanner` внизу/под шапкой: *«Укажите свою группу — подскажем предметы семестра и отфильтруем материалы»* + кнопки `Выбрать группу` и `Скрыть` (`localStorage.mai_onboarding_dismissed=1`).
2. **Фильтр `Курс` (1–6) на `/library` и улучшение многословного поиска (`UX-013`):**
   - В `LibraryPage` добавляется селект **`Курс`** (`1–6 курс`, URL-параметр `?course=1..6`, который уже поддерживается в `GET /api/materials` и `MaterialsQuery`) + рядом с «Мой институт» добавляется быстрый чип **`Мой курс (${profile.course} курс)`** (при наличии `profile.course`). Панель фильтров на `lg` раскладывается аккуратно (`grid-cols-2 lg:grid-cols-5` или 2 строки).
   - На бэкенде (`materials_repo.py`, стык с F.3): перед построением FTS-запроса удаляются русские предлоги/стоп-слова (`по`, `для`, `на`, `в`, `к`, `о`, `об`, `от`, `с`), из текста извлекается паттерн `([1-6])\s*курс` (если `course` не задан явно в URL, применяется мягкий фильтр/буст по курсу), а для многословных запросов (`>= 2` значимых слов) строится `AND`-ветка (`&`) в качестве первичных кандидатов с фолбэком на `OR` только при `0` точных совпадений.
3. **Spotlight `HeaderSearch` (`Ctrl+K`) по 3 сущностям и редирект `/search` (`UX-014`):**
   - `HeaderSearch` выполняет 3 параллельных отменяемых запроса (`Promise.allSettled` с общим `AbortController`, debounce `220 мс`):
     1. `getMaterials({ q, sort: "relevance", page_size: 4 })` → секция **Материалы** (`/m/{id}`)
     2. `getTeacherList({ q, sort: "relevance", page_size: 4 })` → секция **Преподаватели** (`/teachers/{id}`)
     3. `getStructureGroups({ q, limit: 4 })` → секция **Группы** (`/tree?institute_id=...&course=...&group_id=...`)
   - Клавиатурная навигация `↑`/`↓` проходит единым плоским индексом по всем найденным пунктам 3 секций.
   - В `App.tsx` добавляется `<Route path="/search" element={<SearchRedirect />} />`, который перенаправляет `/search?q=...` на `/library?q=...` (`replace`).
4. **Дружелюбное пустое состояние `/forum` (`UX-017`):**
   - Пока тем `0` (до и помимо сид-тредов в `F.6`), в пустом состоянии `ForumPage` отображаются 3 быстрые кнопки-шаблона («Найти напарника на лабу», «Спросить про экзамен у преподавателя», «Разобрать типовик/РК»), ведущие на `/forum/new?category=...&template=...` с предзаполненным заголовком.

---

## 5. План тестов и QA-проверок

### 5.1. Автоматизированные unit, DOM и контрактные тесты (`frontend/tests/*`)

1. **Расширение `frontend/tests/ai_stream.test.ts` (`FE-API-009`, `CFE-005`):**
   - Битый JSON в событиях `meta`, `delta`, `done` → гарантированный вызов `reader.cancel()` и передача `ApiError(502, ...)` в `onError` без необработанного `SyntaxError`.
   - Выброс при отсутствии `onError` также закрывает/отменяет reader.
   - Зависший `res.text()` при `502` обрывается по `timeoutMs` (таймер не снимается до чтения тела).
2. **Расширение `frontend/tests/pow.test.ts` (`FE-API-010`, `CFE-006`):**
   - `sendUgcXhr` при `429` с заголовком `Retry-After: 15` формирует `Слишком много запросов, повторите через 15 сек.`.
   - `sendUgcXhr` при срабатывании `xhr.timeout` отклоняется с `ApiError(408, ...)`.
   - PoW с истёкшим/коротким дедлайном завершается по таймауту без бесконечного цикла.
3. **Новый `frontend/tests/telegramWebApp.test.ts` (`FE-API-001`, `FE-API-008`, `TGB-CODE-019`):**
   - `getTmaInitData()` при `#tgWebAppData=...&tgWebAppStartParam=m_42` сохраняет данные в `sessionStorage`, вызывает `history.replaceState` и убирает все `tgWebApp*` параметры, сохраняя `pathname` и `?q=...`.
   - `sanitizePublicPageUrl` вырезает `#tgWebAppData=...` перед передачей в `ShareButton` / `ReportModal` / `BugReportModal`.
   - `initTelegramWebApp` подписывается на `viewportChanged`, выставляет `--tg-viewport-stable-height` и не вызывает `postMessage(..., "*")`.
   - `clearTmaInitData()` очищает `sessionStorage` при `401`.
4. **Новый `frontend/tests/errorAndModeration.test.ts` (`FE-API-007`, `CFE-003`, `CFE-006`, `CFE-007`, `FE-UI-006`):**
   - Фильтр inline-просмотра `ModerationTab`: `application/pdf`, `image/png`, `text/plain` разрешены; `image/svg+xml`, `text/html`, `application/xhtml+xml` заблокированы от same-origin `blob:` `window.open`.
   - `fetchAdminFileBlob` пробрасывает `AbortSignal`; при размонтировании отзываются все созданные `blob:` URL.
   - `toRussianErrorMessage`: `500 Internal Server Error`, `429 Too Many Requests`, `451`, `404`, сетевая ошибка `0` → 100% русские сообщения без англицизмов.
   - `adminTabCache`: кэш возвращает данные за `0` запросов в пределах TTL и сбрасывается на `invalidateAdminCache()`.
5. **Новый `frontend/tests/uiStateAndA11y.test.ts` (DOM-тесты на `jsdom` + `@testing-library/react`):**
   - `FavoriteStar` + `ProfileContext`: 3 быстрых клика за 50 мс порождают не более 1 активного запроса (кнопка `disabled`, состояние консистентно).
   - `LibraryPage`: смена института сбрасывает `subject_id`, `subjectSearch` и не шлёт запрос со старым `subject_id`; фильтр `Курс` передаёт `course=...` в `getMaterials`; пагинация вызывает `PUSH` (`window.history.length` растёт).
   - `ScrollToTop`: при `POP` скролл не сбрасывается в `0`.
   - `ErrorBoundary`: восстанавливается при изменении `resetKey` (переход на другой маршрут).
   - `SearchableSelect` + `AiMissionFilters`: внутри `role="option"` нет `<button>`, у `combobox` заданы `aria-controls` и `aria-activedescendant`.
   - `Tabs` во всех 4 компонентах: каждому `[role="tab"]` соответствует существующий в DOM `[role="tabpanel"]` по `aria-controls`.
   - `MarkdownDocView` + `filePreview`: XSS (`<script>`, `javascript:`) в `.md` полностью нейтрализованы.
   - `AiAssistantPage`: ошибка SSE до `delta` сохраняет текст вопроса и отображает «Повторить»; повторный визит через `POP` не перезапускает `?q=` в `askAiStream`.
6. **Новый `frontend/tests/check_contracts_and_lf.mjs` (`FE-API-002..004`, `FE-API-012`):**
   - Проверка `LF (CR=0)` и отсутствия `UTF-8 BOM` по всем текстовым файлам `frontend/`.
   - Проверка отсутствия `: any`, `console.*`, внешних CDN-ссылок, `frontend/tmp/` и соблюдения бюджета `<= 650 L` на каждый файл `frontend/src/**`.
   - Контрактная сверка типов (`MaterialListItem`, `Material`, `TeacherReview`, `UgcUploadResult`, `AiSearchResponse`) с JSON-схемой OpenAPI бэкенда (`backend/tests` генерирует `openapi.json` без live DB/LLM → скрипт валидирует соответствие полей и nullability).

### 5.2. Матрица живого Browser QA (`Playwright` / CDP, `0` мутаций БД/MinIO, `0¥` LLM)

Прогон обязателен на `6` вьюпортах: **`1440×900`**, **`1280×800`**, **`1024×768`**, **`768×1024`**, **`390×844`**, **`360×640`**:
1. **Геометрия и контраст:** `0` горизонтального скролла (`scrollWidth <= clientWidth`), `0` наложений в `TeacherHero` (`768px`), `SearchableSelect` не выходит за нижнюю/верхнюю границу (`360px`), табы `ProfileModal` в 1 строку (`360px`), `ProfileChip` не обрезает «Выбрать группу» (`1024–1280px`), computed-контраст `--ink-dim` и футера `>= 4.5:1`, все кликабельные элементы на мобильных `>= 36px`.
2. **TMA & `blob:` безопасность:** заход на `/#tgWebAppData=mock` мгновенно очищает `location.hash`; нажатие `ShareButton` копирует чистый URL без `tgWebAppData`; в `ModerationTab` 10 открытий + уход с `/admin` оставляют `blobsActive === 0`; HTML/SVG не открываются как same-origin `blob:`.
3. **PDF `Range/206` и карточки:** открытие `PdfViewerModal` на `/m/1078` уходит с `?preview=true` (`downloads` дельта = `0`) и запросами `Range: bytes=...` (`HTTP 206`, первичный трафик `< 2 МБ` вместо `49 МБ`); `/m/124` при `404` превью показывает кнопку PDF-просмотрщика вместо битых иконок; `/m/243` (`.md`) рендерится как типографика с переключателем «Читать / Исходник»; на `/m/3532` нет плашки `ОШИБКА` и дубля `vision_summary`; на `/m/1186` нет кнопки `Открыть (MD)`.
4. **Стресс и Chaos (`Slow 3G` + CDP Fetch mock):**
   - `3` клика по `FavoriteStar` за 180 мс → ровно `1` запрос, итоговый статус совпадает с сервером.
   - Смена института при выбранном `subject_id` на `/library` → `0` запросов со старым `subject_id`.
   - `30` переключений вкладок `/admin` за 5 с → `<= 5` HTTP-запросов (работает TTL-кэш).
   - Инъекция malformed JSON и `event: error` в `/api/search/ai/stream` (`0¥` mock) → вопрос не теряется, кнопка «Повторить» работает, тост не перекрывает «Спросить».
   - Инъекция `429 Retry-After: 15`, `451`, `500`, `ERR_FAILED` на `/upload`, `/m/5`, `/teachers/2176`, `/forum/1` → все сообщения на русском, `role="alert"` прокручен в viewport, на `/m/5` есть кнопка «Повторить».
   - `20` циклов открытия/закрытия `ProfileModal + BugReportModal` → после GC `domNodes` возвращается к базовому уровню (`delta === 0`).

### 5.3. Обновление CI (`.github/workflows/ci.yml`, джоба `frontend`)

В джобу `frontend` добавляются шаги:
1. `npm run test:lf-and-contracts` (проверка `LF`, 0 `: any`, 0 `console.*`, отсутствие `frontend/tmp/`, лимит `<= 650 L`, сверка OpenAPI ↔ TS).
2. `npm run test:sse` (включая кейсы битого JSON, `reader.cancel()` и таймаута `res.text()`).
3. `npm run test:pow` (включая `sendUgcXhr` `429`/`timeout` и PoW дедлайн).
4. `npm run test:preview` (включая Markdown-рендерер и XSS-тесты).
5. `npm run test:tma` и `npm run test:ui` (DOM/ARIA/State тесты).
6. `npm run build` (`tsc && vite build` с `strict: true`).
