# Поток 2: Страницы, компоненты, shadcn/ui, навигация, URL-стейт и доступность

Строгий read-only аудит `App.tsx`, `main.tsx`, `index.css`, `tailwind.config.js`, `frontend/src/pages/**`, `frontend/src/components/**`.

---


### [FE-UI-001] [P1] Принудительный сброс скролла вверх при нажатии «Назад» в браузере
- **Категория:** `UX-Friction/EyeSore`
- **Локация:** `frontend/src/App.tsx:L43-L49`
- **Суть проблемы:** Компонент `ScrollToTop` вызывает `window.scrollTo({ top: 0, behavior: "auto" })` на каждое изменение `pathname` без проверки `useNavigationType()` (`PUSH`/`REPLACE` vs `POP`).
- **Доказательство (PoC / Замер / Визуальный факт):** В `App.tsx:L43-L49` эффект `[pathname]` срабатывает и при возврате по истории браузера (`POP`). Открытие `/library?page=2` → прокрутка до 8-й карточки → переход в `/m/{id}` → кнопка «Назад» браузера возвращает в начало страницы (`scrollY === 0`).
- **Как ощущает живой студент:** Пролистав список материалов или преподавателей, открыв карточку и вернувшись назад, студент каждый раз теряет место в списке и вынужден заново скроллить ленту.

### [FE-UI-002] [P1] Пагинация и смена фильтров/категорий используют `replace: true` и ломают кнопку «Назад»
- **Категория:** `UX-Friction/EyeSore`
- **Локация:** `frontend/src/pages/LibraryPage.tsx:L138-L145,L207,L219`; `frontend/src/pages/TeachersPage.tsx:L201,L212`; `frontend/src/pages/ForumPage.tsx:L18`; `frontend/src/pages/TeacherDetailPage.tsx:L109`
- **Суть проблемы:** Обновление `searchParams` при переключении страниц пагинации, фильтров, сортировки и категорий форума выполняется с `{ replace: true }`, перезаписывая текущую запись History API вместо добавления новой. В `ProfilePage.tsx:L49` активная вкладка избранного (`tab`) и в `LibraryPage.tsx:L50` / `TeachersPage.tsx:L69` мобильное состояние `filtersOpen` вообще не синхронизированы с URL.
- **Доказательство (PoC / Замер / Визуальный факт):** В `LibraryPage.tsx:L207` `updateParams` передаёт `{ replace: true }`, и кнопки пагинации `L499,L510` вызывают `updateParams({ page: ... }, false)`. Переход `/library` → стр. 2 → стр. 3 и нажатие «Назад» браузера уводит со страницы библиотеки на предыдущий сайт/главную вместо стр. 2. Аналогично в `ForumPage.tsx:L18` переключение плиток категорий не создаёт записей истории, а в `ProfilePage.tsx:L49` переход со вкладки «Материалы» в `/m/{id}` и возврат сбрасывает вкладку на `"teachers"`.
- **Как ощущает живой студент:** Кнопка «Назад» в браузере не возвращает на предыдущую страницу выдачи или прошлую категорию форума, а сразу выбрасывает из раздела; в личном кабинете постоянно сбрасывается выбранная вкладка.

### [FE-UI-003] [P1] Повторная отправка `?q=` в DeepSeek LLM и залипание `teacher_id` при возврате в `/ai`
- **Категория:** `RaceCondition/State`
- **Локация:** `frontend/src/pages/AiAssistantPage.tsx:L161-L194,L313-L336`
- **Суть проблемы:** Автозапуск запроса из `?q=...` в `AiAssistantPage` опирается на локальный `autoSentKeyRef` и не очищает параметр `q` из URL после отправки. Одновременно эффект синхронизации контекста (`L162-L170`) использует `urlCtx.teacher_id || prev.teacher_id` и ранний `if (!teacherId) return;`, из-за чего удаление параметров из URL не очищает ранее выбранного преподавателя.
- **Доказательство (PoC / Замер / Визуальный факт):** При переходе по ссылке `/ai?q=...` (из `TeacherDetailPage` или пустых состояний `LibraryPage`/`TeachersPage`) запрос отправляется в `askAiStream`, а `?q=...` остаётся в адресной строке. Переход по цитате `[1]` на `/m/{id}` и возврат кнопкой «Назад» заново монтирует `AiAssistantPage` с `autoSentKeyRef.current = null`, повторно запускает SSE-стрим в LLM и добавляет дубликат ответа в `sessionStorage` (`mai_ai_history_v2`). При переходе с `/ai?teacher_id=42` на `/ai` старые `context.teacher_id` и `teacherName` сохраняются.
- **Как ощущает живой студент:** Посмотрев рекомендованный ИИ файл и нажав «Назад», студент видит, что ИИ заново генерирует тот же ответ (тратя лимит запросов в минуту вплоть до 429) и дублирует сообщения в ленте.

### [FE-UI-004] [P2] Рассинхрон каскада фильтров «Институт → Предмет» в библиотеке и каталоге преподавателей
- **Категория:** `RaceCondition/State`
- **Локация:** `frontend/src/pages/LibraryPage.tsx:L132-L145,L291-L300`; `frontend/src/pages/TeachersPage.tsx:L122-L150,L277-L286`; `frontend/src/components/SearchableSelect.tsx:L69-L77`
- **Суть проблемы:**
  1. В `LibraryPage.tsx:L293` при смене института `subject_id` очищается только если `total <= items.length` (`limit: 100`, `L133`). Если у института более 100 предметов, `subject_id` предыдущего института остаётся в URL.
  2. В `TeachersPage.tsx:L279-L285` смена института сбрасывает `subject_id`, но не очищает `subjectLabel` и `subjectSearch`.
  3. В `SearchableSelect.tsx:L69-L77` `onSearch` вызывается только пока `open === true`. После поиска по подстроке, выбора элемента и закрытия списка родительский `subjectSearch` остаётся непустым до следующего открытия и истечения `250 ms` debounce.
- **Доказательство (PoC / Замер / Визуальный факт):** При выборе предмета в И3, а затем смене института на другой с `> 100` предметами `GET /materials` продолжает уходить с `institute_id` нового института и `subject_id` старого, возвращая 0 результатов. В `SearchableSelect` при повторном открытии в поле ввода пусто, но `options` в течение 250 мс показывает старый отфильтрованный список.
- **Как ощущает живой студент:** Сменил институт в фильтрах — получил пустую выдачу из-за невидимого залипшего фильтра предмета; повторно открыл селект предметов — на долю секунды видит старые результаты поиска вместо полного списка.

### [FE-UI-005] [P2] Вытеснение технических статусов (`ГОТОВ`, `ОШИБКА`) и сырого `error_message` на страницу материала
- **Категория:** `UX-Friction/EyeSore`
- **Локация:** `frontend/src/pages/MaterialPage.tsx:L278,L294,L312,L339`; `frontend/src/lib/labels.ts:L55-L63`
- **Суть проблемы:** В отличие от `MaterialCard.tsx:L25` (`item.status !== "ready"`), `MaterialPage.tsx:L278` безусловно рендерит бейдж статуса материала из `MATERIAL_STATUS_META` (`ГОТОВ`, `ИНДЕКСАЦИЯ…`, `ОШИБКА`). Кроме того, `L294` выводит `material.indexing_notice ?? material.error_message` напрямую в интерфейс студента.
- **Доказательство (PoC / Замер / Визуальный факт):** На каждой готовой странице `/m/{id}` в шапке метаданных отображается зелёный технический бейдж `ГОТОВ`, а при статусе `failed` — красный бейдж `ОШИБКА` и сырой текст `material.error_message` из бэкенда (`L339`). В `ThreadPage.tsx:L170` при жалобе на пост в заголовок модалки также подставляется технический `#${post.id}`.
- **Как ощущает живой студент:** Вместо чистого описания файла студент видит служебные статусы пайплайна индексации (`ГОТОВ` / `ОШИБКА`) и технические сообщения воркера.

### [FE-UI-006] [P2] Сырые англоязычные 404/ошибки API на страницах преподавателя и темы форума
- **Категория:** `ContractMismatch`
- **Локация:** `frontend/src/pages/TeacherDetailPage.tsx:L56-L63,L153-L160`; `frontend/src/pages/ThreadPage.tsx:L44-L47,L103-L110`
- **Суть проблемы:** В отличие от `MaterialPage.tsx:L72-L75`, где `ApiError` со статусом `404` переводится в понятный заголовок «Материал не найден», `TeacherDetailPage` и `ThreadPage` выводят `requestError.message` как есть (при 404 с бэкенда приходит английский `detail`, например `Teacher not found` / `Thread not found` / `Not Found`), а `TeacherDetailPage` дополнительно дублирует его красным тостом.
- **Доказательство (PoC / Замер / Визуальный факт):** При переходе на `/teachers/999999` или `/forum/999999` `fetchApi` (`api/client.ts:L196`) бросает `ApiError(404, detail)` с текстом от сервера, и пользователь видит экран ошибки с английским текстом вместо локализованной 404-страницы.
- **Как ощущает живой студент:** Открыв удалённую тему или неверную ссылку преподавателя, студент получает всплывающее окно с ошибкой и англоязычный заголовок вместо дружелюбного «Преподаватель не найден».

### [FE-UI-007] [P2] `ErrorBoundary` не сбрасывается при навигации и выводит сырой `error.message`
- **Категория:** `ErrorResilience`
- **Локация:** `frontend/src/App.tsx:L57-L60`; `frontend/src/components/ErrorBoundary.tsx:L59-L72`
- **Суть проблемы:** `ErrorBoundary` смонтирован над `<BrowserRouter>` и не отслеживает смену маршрута. Если любой маршрут падает в рендере, нажатие кнопки «Назад» в браузере меняет URL в адресной строке, но экран остаётся на заглушке «Интерфейс остановлен». Также `<pre>` на `L60` выводит необработанный `error.message`.
- **Доказательство (PoC / Замер / Визуальный факт):** В `App.tsx:L57-L59` дерево обёрнуто в `<ErrorBoundary><ToastProvider><TooltipProvider delayDuration={300}><BrowserRouter>`, а в `ErrorBoundary.tsx` сброс `state.error` происходит только вручную по кнопке «Попробовать снова» (`handleReset`).
- **Как ощущает живой студент:** Если одна из страниц упала с JS-ошибкой, кнопка «Назад» в браузере меняет адрес, но не выводит пользователя с экрана аварии до полной перезагрузки вкладки.

### [FE-UI-008] [P2] `PdfViewerModal` без focus-trap и компенсации скроллбара (скачок ширины + утечка `Tab`)
- **Категория:** `Accessibility`
- **Локация:** `frontend/src/components/PdfViewerModal.tsx:L48-L67,L204-L213`
- **Суть проблемы:** Полноэкранный просмотрщик PDF реализован вручную на `div[role="dialog"]` (без `Dialog` из `shadcn/ui`/Radix). В нём отсутствует захват фокуса (`focus-trap`), нет возврата фокуса на кнопку-триггер после закрытия, а блокировка прокрутки через `document.body.style.overflow = "hidden"` (`L50`) без `padding-right` или `scrollbar-gutter` сдвигает макет страницы на ширину скроллбара.
- **Доказательство (PoC / Замер / Визуальный факт):** В `PdfViewerModal.tsx:L48-L67` обработчик `keydown` слушает только `Escape`, `ArrowLeft`, `ArrowRight`. При нажатии `Tab` фокус выходит на элементы страницы под оверлеем; при открытии/закрытии на десктопе с полосой прокрутки контент `MaterialPage` под оверлеем сдвигается по горизонтали.
- **Как ощущает живой студент:** При открытии PDF на ноутбуке/ПК страница под модалкой «прыгает» в сторону, а при навигации с клавиатуры фокус теряется под тёмным фоном.

### [FE-UI-009] [P2] Битая ARIA-связка `Radix Tabs`: 4 компонента используют `TabsTrigger` без `TabsContent`
- **Категория:** `Accessibility`
- **Локация:** `frontend/src/pages/ProfilePage.tsx:L326-L346`; `frontend/src/components/AiSearchWidget.tsx:L231-L246`; `frontend/src/components/teachers/TeacherMaterialsSection.tsx:L50-L65`; `frontend/src/components/tree/GroupsLevel.tsx:L76-L90`
- **Суть проблемы:** Во всех четырёх компонентах рендерятся `<Tabs>`, `<TabsList>` и `<TabsTrigger>`, но отсутствуют `<TabsContent>` — содержимое рендерится отдельно ниже по JSX. Radix UI присваивает кнопкам вкладок `aria-controls="<id>-content-<value>"`, указывающий на несуществующий в DOM элемент, а у области содержимого отсутствует `role="tabpanel"` и `aria-labelledby`.
- **Доказательство (PoC / Замер / Визуальный факт):** В `ProfilePage.tsx:L326-L346` закрывается тег `</Tabs>`, и списки избранного (`L395-L515`) рендерятся вне `Tabs` без `TabsContent`. То же в `AiSearchWidget.tsx:L231-L246`, `TeacherMaterialsSection.tsx:L50-L65` и `GroupsLevel.tsx:L76-L90`.
- **Как ощущает живой студент:** При использовании клавиатуры и скринридера (NVDA/VoiceOver) вкладки объявляются как связанные с несуществующей панелью, затрудняя переход к содержимому выбранного раздела.

### [FE-UI-010] [P2] Невалидная ARIA-разметка `combobox`/`listbox` в `SearchableSelect` и `AiMissionFilters`
- **Категория:** `Accessibility`
- **Локация:** `frontend/src/components/SearchableSelect.tsx:L187-L191,L230-L248`; `frontend/src/components/AiMissionFilters.tsx:L255-L318`
- **Суть проблемы:** В `SearchableSelect` на `<input role="combobox">` отсутствуют `aria-controls` и `aria-activedescendant`, а внутри каждого `<li role="option">` вложен интерактивный элемент `<button type="button">`. В `AiMissionFilters` также вложен `<button>` внутрь `<li role="option">` и отсутствует `aria-activedescendant`. Дополнительно в `SearchableSelect.tsx:L202` используется `placeholder:text-slate-300`, из-за чего пустой плейсхолдер выглядит как уже выбранное значение.
- **Доказательство (PoC / Замер / Визуальный факт):** В `SearchableSelect.tsx:L230-L236` структура `<li role="option"><button type="button">...</button></li>` нарушает спецификацию WAI-ARIA Listbox (потомки `option` не должны быть интерактивными кнопками). В `AiMissionFilters.tsx:L298-L307` аналогично.
- **Как ощущает живой студент:** Скринридеры не озвучивают текущий подсвеченный пункт при листании стрелками `↑`/`↓`, а визуально пустой фильтр предметов легко спутать с выбранным значением.

### [FE-UI-011] [P2] Гонка при быстром двойном клике по кнопке «В избранное» (`FavoriteStar`)
- **Категория:** `RaceCondition/State`
- **Локация:** `frontend/src/components/FavoriteStar.tsx:L31-L35`; `frontend/src/context/ProfileContext.tsx:L183-L222`
- **Суть проблемы:** `toggleFavorite` не отслеживает выполняющийся запрос по ключу `entityType:entityId`. При быстром двойном клике по `FavoriteStar` запускаются два параллельных запроса (`addFavorite` / `removeFavorite` с состоянием `wasFavorite` на момент клика), которые могут прийти в произвольном порядке или выполнить некорректный откат состояния.
- **Доказательство (PoC / Замер / Визуальный факт):** В `FavoriteStar.tsx:L31-L35` кнопка не имеет `disabled`/блокировки во время запроса, а `ProfileContext.tsx:L183-L222` не хранит `Set` активных ключей `pendingRef`.
- **Как ощущает живой студент:** Случайный двойной тап по звёздочке может оставить карточку в противоположном статусе после перезагрузки страницы.

### [FE-UI-012] [P2] Потеря текста вопроса на `/ai` при ошибке SSE-стрима и сброс полей в `ProfileModal`
- **Категория:** `UX-Friction/EyeSore`
- **Локация:** `frontend/src/pages/AiAssistantPage.tsx:L236-L299`; `frontend/src/components/ProfileModal.tsx:L45-L46,L117-L127`
- **Суть проблемы:**
  1. В `AiAssistantPage.tsx:L238` поле `question` очищается сразу перед стартом запроса. Если запрос падает в `catch` (`L298`), текст восстанавливается (`setQuestion(...)`), но если сервер прислал SSE-событие `error` до генерации первого чанка (`onError`, `L272-L289`, когда `prev.text.trim() === ""`), вопрос не восстанавливается в поле ввода.
  2. В `ProfileModal.tsx:L45-L46` `manualInstitute` и `manualCourse` не инициализируются текущими значениями из `profile`, если студент открывает модалку повторно для изменения профиля.
- **Доказательство (PoC / Замер / Визуальный факт):** При ошибке 429/500 в SSE-событии `error` на первом чанке `onError` очищает `activeTurn`, показывает `toast.error(err.message)` и оставляет `question === ""`. В `ProfileModal` вкладка «Вручную» всегда открывается с пустыми селектами, даже если вверху отображается `Сейчас выбрано: И8 · 2 курс`.
- **Как ощущает живой студент:** Длинный сформулированный вопрос к ИИ пропадает при сбое генерации и его приходится набирать заново; при смене курса в профиле приходится повторно выбирать и институт.

### [FE-UI-013] [P3] Кнопка «Копировать» без HTTP-fallback и таймеры `setTimeout` без очистки
- **Категория:** `MemoryLeak/Perf`
- **Локация:** `frontend/src/components/preview/CodeTextView.tsx:L25-L35`; `frontend/src/components/preview/IpynbView.tsx:L98-L107`; `frontend/src/components/admin/TakedownsTab.tsx:L66-L74`; `frontend/src/components/AiMissionFilters.tsx:L268`; `frontend/src/components/tree/GroupQuickSearch.tsx:L76`; `frontend/src/components/admin/ModerationTab.tsx:L110`
- **Суть проблемы:**
  1. `CodeTextView`, `IpynbView` и `TakedownsTab` вызывают `navigator.clipboard.writeText(...)` напрямую без fallback-а через скрытый `<textarea>` + `execCommand("copy")` (который реализован в `ShareButton.tsx:L9-L36`), поэтому в небезопасном контексте (HTTP не на `localhost`) копирование гарантированно падает.
  2. В перечисленных компонентах `window.setTimeout` (`150ms` на `onBlur`, `1600–1800ms` сброс `copied`, `60_000ms` `URL.revokeObjectURL`) не сохраняются в `ref` и не очищаются при размонтировании; в `ModerationTab.tsx:L110` при уходе с `/admin` до 60 с `blob:` URL остаётся в памяти до срабатывания таймера (или закрытия вкладки).
- **Доказательство (PoC / Замер / Визуальный факт):** При проверке по локальному IP по HTTP `navigator.clipboard` равен `undefined`, нажатие «Копировать» в просмотре кода/`.ipynb` вызывает `catch` и тост «Не удалось скопировать текст».
- **Как ощущает живой студент:** На локальном или HTTP-стенде не работает копирование кода из методичек и ноутбуков, хотя кнопка «Поделиться» в шапке карточки работает.

### [FE-UI-014] [P3] Клиппинг `HeaderSearch` по вертикали на низких экранах и скрытые подписи в `UploadFilesDropzone`
- **Категория:** `Layout/Clipping/Overlap`
- **Локация:** `frontend/src/components/HeaderSearch.tsx:L157,L196`; `frontend/src/components/UploadFilesDropzone.tsx:L46-L66`
- **Суть проблемы:**
  1. В `HeaderSearch.tsx:L157` `DialogContent` сдвинут к верху через `top-[14vh] translate-y-0`. При высоте вьюпорта 360–420 px (альбомная ориентация телефона или открытая клавиатура в Telegram Mini App) отступ `14vh` + шапка + список `max-h-[52vh]` + футер могут упереться в `max-h-[90vh]` и потребовать двойного скролла для доступа к подсказке `Enter`.
  2. В `UploadFilesDropzone.tsx:L46-L66` `<div role="button" tabIndex={0}>` не имеет явного `aria-label`, и скринридер зачитывает весь внутренний текст блока как имя одной кнопки.
- **Доказательство (PoC / Замер / Визуальный факт):** `HeaderSearch.tsx:L157` переопределяет центрирование `DialogContent` на `top-[14vh] translate-y-0` без уменьшения `top` на малых по высоте экранах (`max-h-[52vh]` на `L196`).
- **Как ощущает живой студент:** В альбомной ориентации телефона или с открытой экранной клавиатурой окно быстрого поиска сдвигается вниз, и часть результатов или нижняя строка с подсказкой обрезается.

### [FE-UI-015] [P3] Отсутствие проверки протокола `card.official_url` в `TeacherHero`
- **Категория:** `ClientSecurity/XSS`
- **Локация:** `frontend/src/components/teachers/TeacherHero.tsx:L95-L104`
- **Суть проблемы:** Ссылка `Профиль на mai.ru` рендерится напрямую как `<a href={card.official_url}>` без валидации схемы `http:`/`https:`, в отличие от `AiAnswer.tsx:L34-L42` (`isSafeHttpUrl`) и `TeacherReviewsSection.tsx:L166` (`/^https?:\/\//i`). При попадании в БД некорректной/небезопасной схемы (например `javascript:` при импорте или ошибке данных) клик по ссылке выполнит её в браузере.
- **Доказательство (PoC / Замер / Визуальный факт):** `TeacherHero.tsx:L95`: `{card.official_url && (<a href={card.official_url} target="_blank" rel="noopener noreferrer" ...>)}`.
- **Как ощущает живой студент:** Если в базе окажется битый или небезопасный URL в `official_url`, ссылка на профиль преподавателя приведёт к ошибке перехода или выполнению небезопасного обработчика вместо блокировки не-HTTP ссылки.
