# docs/05_CURRENT_STATE.md — фактическое состояние стенда

## 0.-6 Фаза 7A — структура МАИ в БД, парсер расписания, профиль и избранное (2026-12-13)

Ветка `feature/scraper`. Применена миграция **`f3a7c1d9e5b2`** (`alembic current` → head),
образы **не пересобирались**, `docker compose down` не выполнялся, том `hf_cache` не тронут,
`.env` не изменялся. Применение: `docker compose exec backend alembic upgrade head` →
`docker compose restart backend scraper`. Фронтенд (Фаза 7B) не трогался; старые `/tree/*` не изменены.

### Что появилось

| Слой | Реализация |
|---|---|
| Схема | `institutes.is_active_schedule/kind` (+Институт №14, И12 → `is_active_schedule=false`), `teachers.schedule_guid` (backfill 1116 UUID из `official_url`), `study_groups`, `group_subject_teachers` (`lesson_types text[]`), `anon_profiles`, `anon_favorites`, `materials.track_key` |
| Парсер | `python -m scraper sync-schedule-structure` (`scraper/scraper/adapters/mai_schedule_structure.py`): список групп `groups.php`, расписание `index.php?group=…&week=N`, разбор шифров, стыковка преподавателей (guid → ФИО → создание) и предметов (имя/алиас → создание), запись только агрегатов. Флаги: `--limit-groups`, `--institutes 8,3,14`, `--delay-min/--delay-max`, `--dry-run`, `--skip-synced` |
| API | `GET /structure/institutes`, `GET /structure/groups`, `GET /structure/groups/{id}/subjects`, `GET /structure/groups/{id}/subjects/{subject_id}`; `GET/PUT/DELETE /me/profile`, `GET/POST /me/favorites`, `DELETE /me/favorites/{entity_type}/{entity_id}` |
| ИИ | `/search/ai`: мягкий контекст «Институт №X, N курс» в промпте + буст релевантности (+0.03 институт, +0.02 курс), ключ кэша `v5`. Порог реранка не менялся, «чужие» материалы не отсекаются |

### Механика расписания МАИ (важно для эксплуатации)

* `groups.php?department=Институт №N&course=all` — серверный HTML со ссылками
  `index.php?group=<шифр>`; `index.php?group=<шифр>&week=K` — расписание недели (18 недель,
  01.09.2026–03.01.2027).
* **Composite-кэш Bitrix**: первый GET по URL отдаёт «заготовку» без пар (~491 КБ), данные
  появляются со второго запроса. Поэтому на группу 2 запроса: прогрев + неделя 6 (одна неделя
  покрывает 100 % предметов; вторая неделя — только фолбэк для позднего старта).
* **Nginx-лимит МАИ**: после ~450 запросов за ~4 минуты сайт отвечает `403` на минуты.
  Парсер это распознаёт (паузы 60/120 c), при повторе 403 останавливает прогон
  (`ScheduleBlocked`), уже сохранённые группы не портятся; докачка — `--skip-synced`
  с паузой 1.2–1.8 c (первый прогон шёл с 2.0–2.8 c и всё равно упирался в лимит).
  Институт №КНАГУ 1 пропускается как `skipped_branch`.
* Преподаватели: `teachers.schedule_guid` = UUID из `ppc.php?guid=…` (1116 записей уже были в
  `official_url`); новые преподаватели создаются с `official_url`, однофамильцы не склеиваются.
* Предметы: сначала поиск по `canonical_name`/`aliases` (подтягиваются существующие 24 предмета
  с материалами), иначе создаётся новый.

### Тесты

| Проверка | Результат |
|---|---|
| `pytest tests -q` (scraper) | **244 passed** |
| `backend/tests/test_structure_profile.py` (6 проверок, без сети) | ИТОГ: OK |
| `backend/tests/test_structure_profile.py --live` | ИТОГ: OK |
| `test_api_smoke` (13 институтов, И14) | РЕЗУЛЬТАТ: OK |
| `test_qa_batch2` / `test_privacy` / `test_security_p0` / `test_teacher_card_subjects` / `test_worker_llm` | OK (9) / OK (13) / OK (9) / OK / OK (6) |

### Статистика структуры

Полный прогон `sync-schedule-structure` (2026-12-13, два окна из-за nginx-лимита 403;
повтор — `--skip-synced`). Сырой HTML не сохранялся.

| Метрика | До Фазы 7A | После |
|---|---|---|
| `study_groups` | — | **947** (И1 137, И2 87, И3 182, И4 92, И5 63, И6 106, И7 64, И8 77, И9 44, И10 30, И11 28, И14 37) |
| `group_subject_teachers` | — | **8 687** связей (7 940 с преподавателем, 747 без — физкультура/военка/ин.яз.) |
| `subjects` | 24 | **1 435** (+1 411; существующие 24 подтянуты по имени/алиасу, материалы не потеряны) |
| `teachers` | 1 625 | **2 074** (+449 новых из расписания) |
| `teachers.schedule_guid` | 1 116 (backfill из `official_url`) | **1 667** (+551: новые преподаватели из расписания и существующие, найденные по ФИО) |
| `teachers` без кафедры | 130 | 579 (новые из расписания: кафедру расписание не отдаёт) |
| `materials` | 205 | 205 (не трогали) |
| Группы без связей | — | 9 (8 × `empty_schedule` + сетевые обрывы; докачка `--skip-synced`) |

Сводка последнего прогона: `groups_found=717`, `groups_synced=712`, `pairs=10 675`,
`links=6 558`, `subjects_created=1 055`, `teachers_created=270`, `teachers_guid=815`,
`teachers_matched=69`, `teachers_ambiguous=0`, `errors=5` (транзиентные `Server disconnected` /
`Connection refused`), аномалии: 8 `empty_schedule`, `М6О-409БВ-25: курс 4 != 2 (год 2025)`.

Качество данных (проверки SQL): слипшихся ФИО — **0**, ФИО в CAPS — **0**, заглушек ИОТ в
`subjects` — **0**, дублей `normalized_name` — **0**, дублей `schedule_guid` — **0**.


### Ограничения Фазы 7A

1. **Направления (`09.03.04`) с группами не связаны**: в расписании у группы нет ни направления,
   ни потока — только шифр. Названия направлений живут отдельно (`napravleniya_podgotovki`,
   `priem.mai.ru`), связь «направление ↔ институт» требует карты соответствий (Фаза 7B).
2. **`*XX` в шифре — номер группы внутри курса (01…77), а не поток**: лекция может идти на
   несколько групп с разными номерами (`М3О-101` + `М3О-126`). Поток в БД пока не выделен;
   `track_key` (`8-01-БВ`) — ключ преемственности курсов.
3. **`group_subject_teachers` — агрегат без дат**: расписание по дням/аудиториям намеренно не
   хранится (задача 7A), поэтому «во сколько пара» в API нет.
4. **Nginx-лимит МАИ** делает полный обход длительным: ~950 групп × 2 запроса; при 403 прогон
   останавливается и продолжается `--skip-synced`.
5. **И12 в расписании отсутствует** — оставлен в справочнике с `is_active_schedule=false`;
   `structure/institutes` отдаёт его для обратной совместимости, фронт 7B должен скрывать.

## 0.-5 Пачка 2 — UX, дерево знаний, типы материалов и качество данных (2026-12-12)

Ветка `feature/scraper`. Миграций **нет**, образы не пересобирались, `hf_cache` не тронут,
`.env` не изменялся (в `.env.example` дописаны `MAX_UPLOAD_FILES` и `UPLOAD_RATE_*`).
Применение: `docker compose restart backend` + `docker compose restart scraper`.
Vite dev-сервер подхватил `.tsx` сам, `frontend` не перезапускался.

### Снимок БД (dbhub, до → после)

| Метрика | До | После |
|---|---|---|
| `materials` | 207 | **205** (удалены мусорные #145/#146) |
| `document_chunks` | 13 259 | **11 807** (−1452 = 726×2 чанка словаря) |
| `materials.institute_id IS NULL` | 109 | **56** (после `backfill_material_links`) |
| `materials` #145/#146 в БД | 2 | **0** |
| `#8` / `#178` / `#179` типы | `other` / `coursework` / `coursework` | **`lab` / `report` / `report`** |
| `teachers` / с досье | 1625 / 590 | 1625 / 590 |
| `knowledge_articles` / `institutes` | 25 / 12 | 25 / 12 |

### Что теперь показывает UI (живая проверка Playwright)

| Страница | Факт |
|---|---|
| `/` | `12 ИНСТИТУТОВ · 1625 ПРЕПОДАВАТЕЛЕЙ · 590 ИИ-ДОСЬЕ · 205 МАТЕРИАЛОВ В RAG` — всё из `GET /stats`, хардкода нет |
| `/tree` | `12 ИНСТИТУТОВ · 1625 ПРЕПОДАВАТЕЛЕЙ · 205 МАТЕРИАЛОВ`; И11/И12 — неактивные плашки «МАТЕРИАЛЫ СОБИРАЮТСЯ · СКОРО» |
| `/tree?institute_id=8` | 14 предметов (сумма 68 материалов) + карточка **«Без предмета» 31** = **99** = плашка И8 |
| `/library?institute_id=8&no_subject=true` | `НАЙДЕНО: 31` (совпадает с карточкой) |
| `/m/6` | бейджи `ФИЗИКА · ДРУГОЕ · ГОТОВ · ТОЛЬКО СКАЧИВАНИЕ` + «Файл доступен для скачивания (текст не индексировался)» |
| `/m/999999` | `h1 = «Материал не найден»`; из кода приложения `console.error` нет (в консоли только сетевая строка браузера «Failed to load resource: 404») |
| `/teachers/41` | кикер `AI DOSSIER`; слов `DEEPSEEK`/`GIGACHAT` на странице нет |
| `/ai` | `<option>` в DOM — **47** (13 институтов + 25 предметов + 9 типов); автокомплит по «Чечик» отдаёт «Чечиков А.Б. каф. 304» и «Чечиков Юрий Борисович каф. 304», выбор ставит чипс; платный вопрос не отправлялся |
| `/library?q=%` | `НАЙДЕНО: 0` + «Ничего не найдено» (раньше отдавало всю базу) |
| Mobile `390×844` (`/`, `/tree`, `/tree?institute_id=8`, `/ai`, `/library`) | `overflow = 0` на всех |

### Тесты

| Проверка | Результат |
|---|---|
| `backend/tests/test_qa_batch2.py` (новый) | **ИТОГ: OK (9 проверок)** |
| `tests.test_api_smoke` | **РЕЗУЛЬТАТ: OK** (после фикса: `/scraper/*` проверяются с `X-Admin-Token`) |
| `tests.test_privacy` / `test_security_p0` / `test_worker_llm` | **OK (13)** / **OK (9)** / **OK (6)** |
| `pytest tests -q` (scraper) | **236 passed in 34.23s** (было 231) |
| `frontend`: `npm run build` (`tsc && vite build`) | `tsc` — 0 ошибок; `✓ 2250 modules transformed`, `✓ built in 2m 44s`, JS 291.75 kB, CSS 33.42 kB |

### Важные детали реализации

1. **Институт материала = `COALESCE(materials.institute_id, departments.institute_id предмета)`**
   (общий CTE `eff` в `routers/tree.py`). Это гарантирует, что `Σ предметы + «Без предмета»`
   всегда равно счётчику института, даже если `institute_id` пуст.
2. **`teachers_count` уровня 2** = объединение трёх источников: кафедра предмета,
   `teachers.subjects_json @> [canonical_name]`, явная привязка материалов
   (`materials.teacher_id`) — те же условия, что в `/tree/subjects/{id}/teachers`.
   Поэтому у предмета с кафедрой другого института число большое (например «Безопасность
   жизнедеятельности» → 155, кафедра 614): это честный размер множества преподавателей
   предмета, а не ноль. Нули в UI не рендерятся.
3. **`POST /materials`**: `title` 1…200, ≤5 файлов, лимитер `rl:upload:*`
   (10/час cookie, 30/час IP, 200/сутки) → `429` + `Retry-After`. Проверка лимита стоит
   **до** чтения файлов в память.
4. **`/stats`** — без кэша: пять `count(*)` одним запросом, цифры всегда равны PostgreSQL.
5. **Фоновая переиндексация** `sanitize_anonymous_materials --apply --index --batch 3`
   на момент задачи **не работала**: `/tmp/reindex.log` остановился на «волна 6/51»
   (12:17:05), живого процесса в `/proc` нет (контейнер `backend` перезапускался).
   ПДн из RAG удалены ранее быстрым `--mask-chunks`, поэтому безопасность от этого не зависит.
   Продолжить при необходимости:
   `docker compose exec -d backend sh -c "python -u -m app.seeds.sanitize_anonymous_materials --apply --index --batch 3 > /tmp/reindex.log 2>&1"`.
6. **Смоук-тест был «зелёным» только на бумаге**: после P0-4 админ-ручки fail-closed,
   а `test_api_smoke` ждал от них 200 без токена. Теперь `Smoke.expect(headers=...)`,
   `/scraper/*` вызываются с `X-Admin-Token` (или ожидается 403, если токен не задан).
7. **MinIO**: при удалении #145/#146 объекты `Учебный_материал.md` удалены явно
   (`purge_garbage_materials`, 2 объекта), остатков в бакете нет.

### Известные ограничения после пачки 2

1. **56 материалов без института и 103 без предмета** — те, у которых ни `institute`, ни
   `discipline` не совпали со справочником (в основном анонимные GitHub-конспекты с
   шаблонным title «Учебный материал»). Они видны в `/library`, но не в дереве.
2. **`teachers_count` у `«Другое»` (subject 24)** = 0: у предмета нет кафедры, а
   `subjects_json` его ни у кого не содержит. Бейдж скрыт, а не показан нулём.
3. **Автокомплит `/ai` каскадный**: при выбранном институте/предмете поиск идёт только
   внутри них (осознанно, как и прежний каскадный селект).
4. **Mobile 390×844** проверен через CDP `Emulation.setDeviceMetricsOverride` (окно
   Playwright-браузера в этом окружении шире 312 px не поднимается).


## 0.-4 Пачка 1 — закрытие P0 сквозного аудита (2026-12-12)

Ветка `feature/scraper`. Миграций **нет**, образы не пересобирались, `hf_cache` не тронут.
`.env`: раскомментирован и заполнен `ADMIN_API_TOKEN` (32 символа; значение в отчёты не выводится).
Применение: `docker compose up -d --no-build backend` → `restart worker scraper` →
`python -m app.seeds.sanitize_anonymous_materials --apply --mask-chunks [--index]`.

### Что было (аудит 11.12.2026)
| Находка | Факт |
|---|---|
| P0-1 | `document_chunks`: 104 чанка с фамилиями студентов и 28 с шифрами (`М8О-307Б`, `М8О-307`, `М8О-407Б`); ИИ называл группу в ответе |
| P0-2 | `materials.teacher` = ФИО студентов у 49 материалов (`Никулин С.П.`, `Чернышов Л.Н.`, `Оценка:`) |
| P0-3 | `title` «ЛР4 6 Довженко», `filename` «ЛР4_6_Довженко.md», фамилия в `Content-Disposition` |
| P0-4 | `GET /scraper/moderation` без авторизации отдавал `raw.githubusercontent.com/<user>/…` |
| P0-5 | `/search/ai` без rate limit и без `max_length` (платный DeepSeek) |
| P1-5 | `ai_assistant_instructions` в публичных схемах преподавателя |

### Что сделано
1. **Санитайзер** (`backend/app/services/privacy.py`, `scraper/scraper/privacy.py`): метка авторства
   без обязательного `:`, префиксы комментариев/нумерации (`2 * `, `//`, `#`), шифр группы без года
   (`М8О-307Б`), ФИО и инициалы вне строк преподавателя, «бюджет преподавателя» (ФИО на строке после
   `Проверил:`), правило «строка = фамилия», очистка коротких строк-заголовков, `residual_pii()`.
2. **Worker**: `residual_pii()` после очистки → при остатке строгий проход; если ПДн всё ещё есть —
   `WARNING privacy_residual` и **чанки не пишутся** (`PRIVACY_RESIDUAL_NOTE`).
3. **Автор** (`services/teacher_verify.py`): публикуется только при точном совпадении
   «фамилия + имя + отчество» (инициалы — по буквам) и атрибутируемости записи (кафедра/отзывы/досье).
   «Иванов Дмитрий Анатольевич» ≠ «Иванов Дмитрий Алексеевич» (баг «первых букв» поймали и закрыли).
4. **Файлы**: `Content-Disposition` анонимного материала — `material_<id>.<ext>`; ключи объектов MinIO
   переименованы (`CopySource`) — фамилия ушла и из URL.
5. **Админка**: `require_admin` **fail-closed**; `require_admin` на всех `GET /scraper/*`.
6. **Промпт ИИ**: правило 6 запрещает шифры групп, пол/курс и поимённые подписи; ключ кэша `ai_answer:v4`.
7. **Бюджет DeepSeek**: `q` 2…500 символов; Redis-лимитер (10/час на cookie, 60/час на IP,
   300/сутки, in-memory fallback) — проверка **до** кэша и до любых вызовов LLM; `429` + `Retry-After`.
8. **Скрипт очистки** `app/seeds/sanitize_anonymous_materials.py`: сверка авторов, `title`/`filename`,
   переименование объектов, обезличивание `content_text`, быстрый `--mask-chunks` (маскировка прямо в
   `document_chunks` без пересчёта эмбеддингов) и `--index` (переиндексация через worker волнами по 3).

### Результат (снимок 12:30, dbhub)
| Проверка | До | После |
|---|---|---|
| `document_chunks` с `клименко|довженко|М<N>О-###` | 104 + 28 | **0** |
| Публичные поля (`title`/`teacher`) с ПДн | 49 | **0** |
| `filename`/`storage_key` с фамилией | 2 | **0** |
| `teacher_id` у анонимных материалов | 6 (ошибочно) | **0** |
| `ai_assistant_instructions` в `/teachers/{id}` | есть | **нет** |
| `GET /scraper/moderation` без токена | 200 + GitHub-URL | **403** |
| `/search/ai?q=` 600 симв. / 1 символ | 200 / 200 | **422 / 422** |
| `/search/ai` при исчерпанном лимите | — | **429** + `Retry-After` |
| `api.deepseek.com` в логах worker за переиндексацию | — | **0** |
| `pytest tests -q` (scraper) | 225 | **231 passed** |
| `tests.test_privacy` / `tests.test_security_p0` (backend) | 7 / — | **OK (13) / OK (9)** |

### Фоновый процесс
`python -m app.seeds.sanitize_anonymous_materials --apply --index --batch 3` запущен в `backend`
и идёт волнами (лог `/tmp/reindex.log`). Переиндексация пересобирает эмбеддинги на CPU — это часы;
ПДн из RAG уже удалены быстрым `--mask-chunks`, поэтому безопасность не зависит от её завершения.
Мониторинг: `docker compose exec backend tail -f /tmp/reindex.log`, RAM — `docker stats --no-stream`.
Остановить: `docker compose exec backend pkill -f sanitize_anonymous_materials`.


## 0.-3 Хотфикс worker: `NameError: _log_provider_once` и платный DeepSeek в фоне (2026-12-12)

Применение: `docker compose restart backend worker` (код scraper не менялся). `.env` не тронут
(в `.env.example` добавлен `WORKER_LLM_PROVIDER=gigachat`), образы не пересобирались.

**Было (по логам `worker`):** на каждом индексируемом файле — `POST https://api.deepseek.com/chat/completions 200 OK`,
сразу за ним `WARNING Ошибка извлечения метаданных: name '_log_provider_once' is not defined`.
То есть платный DeepSeek дёргался на материалах, уже классифицированных `scraper` бесплатным
GigaChat, а извлечённые метаданные всё равно терялись из-за `NameError`.

**Стало:**
1. `llm_client.deepseek_chat_sync` больше не вызывает несуществующую `_log_provider_once`
   (метаданные не теряются, если DeepSeek всё же выбран явно).
2. `backend/app/services/metadata_policy.py`: `should_skip_metadata_llm(tags)` — материалы с тегом
   `scraper` или `anonymous-source` **не требуют LLM** (метаданные пришли при ингесте, а `teacher`
   для студенческих архивов всё равно игнорируется).
3. Для остальных (пользовательские загрузки) `worker` использует **GigaChat**
   (`WORKER_LLM_PROVIDER=gigachat`); `metadata_provider()` при любом некорректном значении
   возвращает `gigachat`, поэтому DeepSeek в фоне невозможен.
4. `chat_sync(..., providers=[...])` — явный override цепочки провайдеров.

**Проверки:** `tests.test_worker_llm` — **OK (6 проверок)**; `test_privacy` — **OK (7)**;
`test_api_smoke` — **OK**. Переобработка материала #30: в логе
«студенческий архив — текст обезличен», «метаданные заданы scraper — LLM не вызывается»,
задача `succeeded` за 7.3 с. Последнее упоминание `api.deepseek.com` — **10:49:17**, до рестарта
(10:53:26); после рестарта новых нет.


## 0.-2 Фаза 6 — материалы МАИ, `files.mai.ru`, GitHub-архивы и анонимизация студентов (2026-12-11)

Миграций **нет**: признак студенческого источника — тег `anonymous-source` в `materials.tags`
(поэтому `worker` понимает, что текст надо чистить перед записью чанков).
Применение: `docker compose restart backend`, `restart worker`, `restart scraper`
(`up -d scraper` не перезапускает уже работающий контейнер, а планировщику нужен новый код).
Образы **не пересобирались**, том `hf_cache` не трогался, `.env` не изменялся
(в `.env.example` добавлены `SCRAPER_MAX_PROCESSING_MATERIALS=3` и комментарий к `GITHUB_TOKEN`).

### Политика анонимизации студенческих материалов (обязательна)

| Что | Как |
|---|---|
| Публичные поля (`title`, `description`, `teacher`, `material_files.filename`) | без ФИО/инициалов студента, без ников, без `github.com/<user>`, без шифра группы (`М8О-211Б-23` → `[скрыто]`); описание — «Открытый студенческий архив МАИ» |
| Содержимое файла | PDF/DOCX из GitHub **не сохраняются как бинарники**: из них собирается очищенный `.md`; скан без текстового слоя (< 300 симв.) → `skipped_empty_or_scan_pdf` |
| `document_chunks` | `worker` повторно чистит текст (`backend/app/services/privacy.py`) до нарезки и записи |
| Ответы ИИ | правило 6 системного промпта: ПДн студентов не раскрывать, по ФИО — только преподаватели и авторы официальных пособий |
| Что сохраняется | строки `Проверил/Преподаватель/Рецензент`; авторы официальных пособий МАИ и официальные ссылки |
| Внутренние данные | исходный URL и sha256 — только в `scraped_items_queue` (админ-API), в публичный API не попадают |

Служебный тег `anonymous-source` не отдаётся в API (`public_tags()`), а фронтенд `materials.tags`
вообще не рендерит (`MaterialCard`/`MaterialPage`) — маркер остаётся чисто внутренним.

### Что сделано
1. **Слой конфиденциальности**: `scraper/scraper/privacy.py` (санитайзер текста/заголовка/имени файла,
   номер института из шифра группы, `pdf_text`/`sanitize_pdf_bytes` через `pypdf`,
   `docx_text`/`sanitize_docx_bytes` на stdlib) и `backend/app/services/privacy.py` (то же для `worker`).
2. **`robots` точечно**: `config_json.respect_robots: false` только для доверенных публичных учебных
   разделов МАИ + задержка ≥ 2.0 с; «анти-мусор» (`skip_admin_documents`) отсекает приказы,
   положения, бланки, анкеты, расписания звонков, конкурсы ППС на `mai.ru`/`files.mai.ru`.
3. **Источник 59 включён** (`307-library`), добавлено **9 источников**: И1 `avia` (101/102/106_book),
   И2 `engines` (201…208_book), И4 `radioelectronics` (408_book), И6 `space` (610_book),
   И7 `robotics` (files-703), И9 `engineering` (902/921_book + files/), `mai904.ru/literature.php`,
   `strela.mai.ru`, `github_mai`.
4. **Адаптер `github_mai`**: GitHub REST + `raw.githubusercontent.com`, 5 seed-реп + автопоиск,
   фильтры мусора, конвертация в очищенный `.md`, `is_anonymous_source=True`, `source_url=""`.
5. **Защита RAM**: `wait_for_worker_slot()` (пока `processing` ≥ `SCRAPER_MAX_PROCESSING_MATERIALS`,
   пауза 7 с, таймаут 15 мин) перед каждым файлом и между источниками.
6. **CLI `harvest-materials`**: кафедры МАИ → mai904/strela → GitHub, бюджет 25 файлов на источник,
   lock `/tmp/overnight.lock`, лог `/tmp/harvest_materials.log`.
7. **Ночной оркестратор**: защита от «карусели» — если очередной батч `--only-missing-subjects`
   приносит те же `teacher_id`, прогон выходит с записью в лог (ночь 11.12.2026 крутила 400 батчей).

### Живая разведка источников (2026-12-11)

| URL | HTTP | Ссылок на файлы |
|---|---|---|
| `institutes.mai.ru/control/307-library/` | 200 | 7 |
| `institutes.mai.ru/engineering/files/` | 200 | 11 |
| `institutes.mai.ru/engineering/902_book/` | 200 | 14 |
| `institutes.mai.ru/engines/207_book/` | 200 | 0 (подстраницы) |
| `mai904.ru/literature.php` | 200 | **106** |
| `mai904.ru/tasks/` | 403 | — (не подключён) |
| `strela.mai.ru/` | 200 | 0 на главной (обход со `max_depth: 1`) |

Дополнительно найдены живые `*_book`-страницы: И1 `avia/101_book,102_book,106_book`,
И2 `engines/201…208_book`, И3 `control/305_books,307-library`, И4 `radioelectronics/408_book`,
И6 `space/610_book`, И7 `robotics/files-703`, И9 `engineering/902_book,921_book,files`.
И5/И8/И10/И11/И12 страниц с файлами не публикуют.

### Проектные проверки Фазы 6

| Проверка | Результат |
|---|---|
| `pytest tests -q` (scraper) | **221 passed in 16.77s** (было 189; +11 `test_privacy`, +10 `test_github_mai`, +1 `test_robots_files`) |
| `python -m tests.test_privacy` (backend) | **ИТОГ: OK (7 проверок)**, torch не тянется |
| `python -m scraper run --source 154` (GitHub) | `status=ok`, файлов 8, создано 5, пропущено 3 (дедуп) |
| `python -m scraper run --source 151` (И9 `engineering`) | `respect_robots=false, задержка 2.0–3.0 c`, файлы скачиваются с `files.mai.ru` |
| Аудит ПДн в `document_chunks` (материалы 20–23 из GitHub) | `pii_hits = 0` (regex по `github`, `vk.com`, `t.me`, `@ник`, `М[0-9]О`, «студенческий билет», «выполнил») |
| Поля живых GitHub-материалов | `description` = «Открытый студенческий архив МАИ», `tags = {scraper, anonymous-source}`, `teacher = «Никулин С.П.»` (реальный преподаватель, `teacher_id=1607`), `institute_id = 8` (из `М8О`), имена файлов нейтральные (`Учебный_материал_N.md`) |
| `worker` | индексирует последовательно (в очереди ≤ 3 файла), чанки пишутся (46/64/24/24) |
| Библиотека после мини-прогонов | **38 → 52 материалов** (51 `ready`), из них **13** — `anonymous-source` (GitHub); материалы появились в И1/И8/И9 (фон `harvest-materials` продолжает заливку) |
| `document_chunks` с меткой `[скрыто]` | **8 чанков** — обезличивание дошло до RAG-хранилища |
| `harvest-materials` (фоновый) | старт `09:58:29`: 14 источников, бюджет ингеста 25, `Traceback` = **0**; планировщик в это время пишет `overnight job active (pid=14), skipping tick` |

### Известные ограничения Фазы 6
1. **`GITHUB_TOKEN` не задан** → 60 запросов/час; при исчерпании адаптер пропускает запрос
   (не ждёт час), поэтому за один прогон берётся 1–2 репозитория. С токеном — 5000/час.
2. **`subject_id` у студенческих файлов часто пуст**: дисциплина из конспекта редко совпадает
   с каноническим справочником `subjects`; материал остаётся привязанным к институту.
3. **`mai904.ru/tasks/` = 403**, `studfile.net`/`studizba.com` не подключались (Cloudflare/таймаут
   из контейнера) — в источники не добавлены осознанно.
4. **`files.mai.ru`**: robots по-прежнему `Disallow: /`; обходим только разделы МАИ, где методички
   открыто опубликованы, с задержкой ≥ 2 с и фильтром административных документов.
5. **PDF из GitHub** не отдаются как PDF (нет PyMuPDF в `scraper`): пользователь получает `.md`
   с очищенным текстом. Для оригинального PDF нужна пересборка образа с PyMuPDF.

### 0.-2.1 Фаза 6.1 — расширение каталога и максимизация GitHub-сбора (2026-12-12)

Миграций нет, образы не пересобирались, `hf_cache` не тронут, `.env` не изменялся.
Применение: `docker compose restart scraper`; тесты backend прогонялись отдельно.

**Разведка открытых площадок (без VPN, из контейнера):**

| Площадка | HTTP | Что внутри | Итог |
|---|---|---|---|
| `institutes.mai.ru/*/_book/` | 200 | списки литературы, **файлов нет** | добавлены как статьи |
| `institutes.mai.ru/*/program/` (12) | 200 | редирект на `priem.mai.ru` | не подключаем |
| `mai904.ru/literature.php` | 200 | **53 прямые ссылки на файлы** | подключён ранее |
| `mai904.ru/tasks/` | 403 | — | не подключаем |
| `strela.mai.ru/` | 200 | файлов на главной нет, `/files/` → 403 | оставлен как есть |
| `studfile.net/mai/` | 200 | 223 карточки `/preview/<id>/`, скачивание через **JS** | **не подключаем** |
| `studizba.com/files/mai/` | 200 | карточки файлов рендерятся JS | **не подключаем** |
| `mai-library.ru/` | 200 | лендинг мобильного приложения | **не подключаем** |
| `faq8.ru/` | 200 | форум (`login.php`/`register.php`) | **не подключаем** |

**Что изменилось в коде:**
1. `github_mai`: seed-репозиториев **5 → 18** (найдены через GitHub API: `denfad/LabsMAI`,
   `Esillicher/MAI-projects`, `DVDemon/mai_oop[_examples_public]`, `calculation-methods/M8O-408B/409B-20`,
   `Diwan1337/MAI-M8O-110BV`, `C4be/MAI-M8O-109CB-BD-2024-2025`, `andreysk0304/*`, `MilenaFugutova/Python-MAI`,
   `zggff/MAI_OS`, `Lidne/BigDataConspects`), запросов автопоиска **9 → 16**, `max_search_repos` 10 → 15.
2. **Кэш деревьев** `/tmp/github_mai_cache.json` (TTL 72 ч) — повторный прогон не тратит квоту API.
3. **`looks_like_mai()`** — отсев мусора GitHub-поиска (`MainLoop.js`, `Start-MailGen.ps1`, `maimai-*`).
4. **`privacy.institute_from_department()`** — институт по коду кафедры с титульника («Кафедра 402» → И4),
   когда шифра группы нет.
5. Бюджет `harvest-materials` **25 → 80** файлов на источник (очередь `worker` по-прежнему ≤ 3).
6. Новый источник «МАИ — библиографии кафедр И1/И2/И4/И6/И7/И9 (текст)» (13 seed-URL, `save_articles`).

**Проверки:** `pytest tests -q` (scraper) — **225 passed**; `python -m tests.test_privacy` (backend) —
**OK (7)**; `python -m tests.test_api_smoke` (backend) — **РЕЗУЛЬТАТ: OK**.

**Состояние библиотеки на момент отчёта:** материалов **93** (все `ready`), из них **38**
`anonymous-source`; `knowledge_articles` — 25; `document_chunks` — 10 110.
Материалы по институтам: И8 — 19, И9 — 26, И3 — 6, И7 — 5, И2 — 1 (остальные привязываются по мере
сбора; часть GitHub-конспектов идёт без шифра группы и без кода кафедры).
RAM: `scraper` 153 MiB / 512 MiB, `worker` 2.85 GiB, `backend` 632 MiB.
Фоновый `harvest-materials` (бюджет 80) идёт без `Traceback`; GitHub-этап видит **33 репозитория**
(18 seed + 15 из автопоиска) против 15 в Фазе 6, кэш деревьев `/tmp/github_mai_cache.json` создан
(повторный прогон не тратит квоту API). Новых материалов в этом проходе пока 0 — сработал дедуп
по sha256: библиотека уже содержала всё, что отдают эти страницы и репозитории.




Дата снимка: **2026-12-11** (ветка `feature/scraper`, коммиты не делались).

## 0.-1 Фаза 5 — предметы в досье, все 12 институтов, ночной автономный сбор (2026-12-11)

Миграций нет (`teachers.subjects_json` был с `3e56f369acad`). `docker compose restart backend`
+ `docker compose up -d scraper` (без `--build`); `worker` не пересоздавался, том `hf_cache`
на месте (`mai_svalka_hf_cache`), `.env` не менялся (добавлена только строка в `.env.example`).

### Что закрыто
1. **Дисциплины преподавателя.** Профилировщик извлекает `subjects` (правило 5 промпта + поле
   схемы), нормализует (2..80 симв., dedupe, ≤6) и каноникализирует по справочнику `subjects`
   (difflib `cutoff=0.8`). Реальные дисциплины МАИ вне справочника **сохраняются**
   («Конструкция РДТТ», «Основы САПР»). `save_profile()` мёржит их в `teachers.subjects_json`,
   карточка `/tree/teachers/{id}/card` отдаёт `subjects_json` + предметы кафедры + дисциплины
   материалов (≤8). Каскад «Предмет → Преподаватель» (`/tree/subjects/{id}/teachers`,
   `GET /teachers?subject_id=`) теперь видит досье-предметы.
2. **Все 12 институтов.** +10 источников `institutes.mai.ru` (вёрстка проверена живыми
   запросами; сайт отдаёт HTTP 500 без User-Agent — краулер всегда шлёт `SCRAPER_USER_AGENT`).
   Потолки сняты: mai-sten 25→400, алфавитный список 25→400, studzona 10→200, И3 12→30,
   публикации 20→60 и `max_files_per_page` 8→12.
3. **Планировщик vs ночной прогон.** `SCRAPER_MAX_RUNS_PER_TICK=2` (деф. 2) вместо жёстких 3;
   `locks.overnight_pid()` → если жив `/tmp/overnight.lock`, `scheduler.tick()` пишет
   `overnight job active, skipping tick` и НЕ обходит сайты и НЕ зовёт LLM
   (`/health` → `overnight_pid`).
4. **Ночной оркестратор** `python -m scraper overnight` (`scraper/scraper/overnight.py`):
   фазы «институты → отзывы → материалы (бюджет ингеста 15) → досье батчами по 25»,
   `try/except` на каждый источник и батч, ожидание `cooldown+10 c` при 429/breaker,
   итоговая сводка по 12 институтам. Лог — `/tmp/overnight.log` (вне репозитория).
5. **Чистка тестового мусора.** `demo-material #18` удалён из `materials` (каскад
   `material_files`/`document_chunks`), объект удалён из bucket `materials` (подписанный
   DELETE в `scraper/scraper/storage.py`, без зависимости `minio`), элемент очереди #24 →
   `rejected`. `python -m scraper selftest` теперь сам подчищает созданный материал (проверено).

### Покрытие по институтам (снимок на старте ночи, 2026-12-11 22:47)

| № | Институт | Кафедр | Преподавателей | С отзывами | Досье | Отзывов | Материалов |
|---|---|---|---|---|---|---|---|
| 1 | Авиационная техника | 5 | 127 | 1 | 1 | 2 | 0 |
| 2 | Авиац. ракетные двигатели и ЭУ | 7 | 143 | 3 | 3 | 11 | 0 |
| 3 | Системы управления, информатика | 12 | 237 | 11 | 10 | 58 | 0 |
| 4 | Радиоэлектроника и ИБ | 6 | 126 | 2 | 2 | 23 | 0 |
| 5 | Инженерная экономика | 11 | 24 | 2 | 2 | 13 | 0 |
| 6 | Аэрокосмический | 7 | 140 | 3 | 3 | 17 | 0 |
| 7 | Робототехнические системы | 6 | 84 | 0 | 0 | 0 | 0 |
| 8 | Компьютерные науки | 8 | 6 | 6 | 5 | 23 | 10 |
| 9 | Общеинженерная подготовка | 5 | 87 | 0 | 0 | 0 | 0 |
| 10 | Иностранные языки | 5 | 122 | 1 | 1 | 36 | 0 |
| 11 | Материаловедение | 0 | 0 | 0 | 0 | 0 | 0 |
| 12 | Аэронаукоёмкие технологии | 0 | 0 | 0 | 0 | 0 | 0 |

Всего `teachers` ≈ **1096** (+ 81 без кафедры) против 288 до Фазы 5; `teacher_reviews` = 271.
И11/И12 ещё не обойдены (их источники созданы и ждут ночного прогона).

### Известные ограничения Фазы 5
1. **И8 и И11** публикуют ОДИН институтский список преподавателей (`computing/staff-8`,
   `materials/staff-11`) без разбивки по кафедрам → у этих преподавателей `department_id`
   заполняется только после склейки с отзывами mai-sten (там есть строка «Кафедра: NNN»).
2. **И12** (`production/staffN`) не публикует коды кафедр в URL/тексте — кафедра тоже
   уточняется отзывами. Кафедры И11/И12 при необходимости создаёт `repository.ensure_department()`
   (код `1101` → институт №11), справочник не засоряется: принимаются только 3–4-значные коды
   с валидным префиксом института.
3. **`official_url`** у преподавателей с `institutes.mai.ru` — это ссылка на РАСПИСАНИЕ
   (`/education/studies/schedule/ppc.php?guid=…`), а не карточка сотрудника: персональных
   страниц сайт не публикует (проверено).
4. **`files.mai.ru` закрыт robots** (`Disallow: /`) → методички кафедр по-прежнему не
   собираются; реальные PDF берутся только с `mai.ru/upload/iblock/…` (источник 60).
5. **GigaChat 1 поток** (`GIGACHAT_API_PERS`): досье идут строго последовательно, ~7–17 с
   на досье; при 429 breaker ждёт `LLM_COOLDOWN_SECONDS` (300 с) — ночной прогон это переживает.
6. **`worker` concurrency = 12** + `worker_prefetch_multiplier=1`: ночной прогон отправляет
   до 15 файлов за прогон источника, поэтому первые минуты индексации могут идти параллельно
   (RAM `worker` ~2.1 GiB базово, лимита в compose нет).

### Команды Фазы 5
```bash
# ночной сбор (отвязанно, лог вне репозитория)
docker compose exec -d scraper sh -c "python -u -m scraper overnight > /tmp/overnight.log 2>&1"
docker compose exec scraper tail -f /tmp/overnight.log          # прогресс
docker compose exec scraper sh -c "cat /tmp/overnight.lock"     # PID живого прогона

# досье
docker compose exec scraper python -m scraper reprofile --only-missing-subjects --min-reviews 1 --limit 25
docker compose exec scraper python -m scraper reprofile --force --min-reviews 1 --limit 25
docker compose exec scraper python -m scraper profile --teacher 219

# источники и проверки
docker compose exec scraper python -m scraper seed --file seed/sources.yaml
docker compose exec scraper python -m pytest tests -q
docker compose exec backend python -m tests.test_teacher_card_subjects
```


Дата снимка: **2026-12-10** (ветка `feature/scraper`, коммиты не делались).
Применены: миграция **`b7d1f4c2a9e3`** (дерево знаний + прозвища), **Фаза 2.5** (боевой сбор знаний МАИ),
**Фаза 2.6** — кафедра 313, реальные PDF-материалы МАИ, масштабирование mai-sten, `reprofile`,
**Фаза 3** — автосбор из Telegram (Telethon + полуавтоматическая модерация в боте) и
**Фаза 4.0** — доводка бэкенда/БД (форматы воркера, статусы, каталог, скачивание, кэш);
последняя миграция **`d9a4c1b7e2f5`** (`alembic current` → `d9a4c1b7e2f5 (head)`).

## 0.0 LLM-фолбэк DeepSeek ↔ GigaChat (2026-12-10)

Цепочка провайдеров: `LLM_PROVIDER` → `LLM_FALLBACK_PROVIDER` (дефолт `deepseek` → `gigachat`).
Автоматический переход на резерв при `401/402/403/429/5xx`, таймауте, сетевой ошибке и при
отсутствии ключа у основного провайдера; circuit-breaker (`LLM_COOLDOWN_SECONDS=300`) пропускает
провайдера после «жёсткой» ошибки. GigaChat вызывается **строго по одному запросу**:
`asyncio.Semaphore(1)` (на каждый event loop) в backend и `threading.Lock` в scraper.
Контейнеры `backend`, `worker`, `scraper` перезапущены (`restart`), образы не пересобирались,
`hf_cache` не трогался, `.env` не изменялся (только `.env.example`).

| Проверка | Результат |
|---|---|
| `python -m tests.test_llm_fallback` (backend) | **ИТОГ: OK (18 тестов)** — фолбэк, breaker, `contextvars`, `Semaphore(1)`/`Lock`, кэш SDK, host-фолбэк |
| `python -m pytest tests/test_llm_fallback.py -q` (scraper) | **17 passed** |
| `python -m pytest tests -q` (scraper, полный прогон) | **189 passed in 13.72s** (было 171) |
| `python -m tests.test_api_smoke` (backend) | **РЕЗУЛЬТАТ: OK** |
| `python -m scraper selftest` (scraper) | **РЕЗУЛЬТАТ: OK** (stub-режим, токены не тратятся) |
| Живой мини-запрос GigaChat (~20 токенов) | **OK**: ответ `OK`, host `https://api.giga.chat/v1`, модель `GigaChat-2`, scope `GIGACHAT_API_PERS` |
| `/health/ready` | `checks` = `db/redis/minio: ok` + новый блок `llm` (`primary`/`fallback`: `provider`, `configured`, `cooldown`) |
| `http://localhost:9100/health` | добавился блок `llm` (те же поля), счётчики планировщика не изменились |
| `/search/ai` | новое поле `llm_provider` — кто реально ответил в этом запросе (`deepseek`/`gigachat`/`null`) |
| RAM (`docker stats --no-stream`) | `scraper` **50.59 MiB / 512 MiB**, backend 504 MiB, worker 2.152 GiB |

**Известное ограничение (host GigaChat).** С текущими `GIGACHAT_CREDENTIALS` официальный
`https://gigachat.devices.sberbank.ru/api/v1` отвечает **403** (проверено и для `GIGACHAT_API_PERS`,
и для `B2B`/`CORP`; OAuth на `ngw.devices.sberbank.ru` при этом отвечает 200). Рабочий endpoint для
этих credentials — `https://api.giga.chat/v1`. Поэтому в коде есть **фолбэк host**:
`GIGACHAT_BASE_URL` (официальный) → `GIGACHAT_FALLBACK_BASE_URL` (по умолчанию `api.giga.chat`).
Переключение происходит только при `401/403`, рабочий host запоминается на процесс («липкий»),
поэтому лишних запросов нет. Когда официальный API станет доступен для ключа — он будет
использован первым, `GIGACHAT_FALLBACK_BASE_URL` можно опустить в `""`.


## 0.2 Фаза 4.1 — фронтенд: дизайн-система «MAI Aerospace UI» (2026-12-10)

Backend/БД/`.env`/`worker`/`scraper`/`docker-compose.yml` не изменялись. Контейнеры не
пересоздавались; `frontend` — dev-сервер Vite 5.4.21. Добавлен `lucide-react@^1.89.0`
(установка внутри контейнера падала на `EACCES`/`rename` Windows bind-mount, пакет поставлен
npm хоста в тот же `frontend/node_modules`).

| Проверка | Результат |
|---|---|
| `docker compose exec frontend npm run build` (`tsc && vite build`) | **EXIT 0**, `2244 modules transformed`, `✓ built in 19.32s`; `dist/index.html 1.22 kB`, CSS 29.33 kB, JS 234.64 kB |
| `tsc --noEmit` | 0 ошибок |
| `GET /`, `/library`, `/forum`, `/upload`, `/unknown-route` | **200** (SPA-fallback) |
| `GET /api/materials?page_size=5`, `/api/tree/institutes`, `/api/directory/institutes`, `/api/directory/subjects?limit=5`, `/api/threads` | **200** |
| `docker compose logs frontend --tail 40` | чисто, без ошибок HMR/TS |

Что закрыто из аудита Фазы 4.0:
1. **«Кнопки не нажимаются»**: мёртвый `Link to="/"` («Библиотека») заменён отдельным `/library`;
   битый `href="#search"` заменён прокруткой + фокусом инпута; после загрузки материала — переход
   на `/m/{id}` с toast (раньше материал «исчезал» на главной); добавлен `path="*"` → 404-экран.
2. **Белый экран** от `m.files.map` на `{detail: "Not Found"}` — `api.ts` проверяет `res.ok`,
   страница материала показывает аккуратную ошибку.
3. **Мигание**: `ThreadPage` не вызывает `setLoading(true)` при отправке ответа; `ForumPage`
   гасит список через `opacity-60` + `AbortController`; «Ничего не найдено» появляется только
   при `!loading && searched`.
4. **Лживый «0 ответов»** и дубли категорий — убраны, `FORUM_CATEGORIES` в `lib/labels.ts`.
5. **`position: sticky` шапки** починен (`overflow-x: clip` вместо `hidden`), favicon 404 закрыт
   inline SVG, PNG-hero (2.17 МБ) больше не вызывает скачка вёрстки.
6. **Стили**: удалены все 15 `!important`-правил; единые токены Tailwind + `.tech-*` классы.
7. **Устойчивость**: `ErrorBoundary`, toast-уведомления, скелетоны, отмена запросов.

Ограничения API, из-за которых UI сделан иначе, чем хотелось бы (правки бэкенда вне Фазы 4.1):
* `GET /search/ai` → `sources` — **только названия документов**, без `id`, поэтому плашки
  «Источники» не кликабельны (ссылка на `/m/:id` появится, когда API начнёт отдавать id);
* `teachers` в ответе ИИ — `{id, full_name, aliases}`, **кафедры нет** → чипсы без кафедры;
* `/directory/subjects` не фильтруется по институту (только `department_code`) → селект предметов
  глобальный;
* `GET /search` не принимает `institute_id/subject_id` → каталог и виджет работают через
  `GET /materials` (у него есть ID-фильтры и `total`), `searchMaterials()` сохранён в `api.ts`;
* `GET /search` отдаёт nullable `materials.discipline` в обязательное поле `discipline: str`
  (`schemas.py`) — потенциальный 500 на материале без дисциплины; фронт показывает toast, но
  исправление нужно в бэкенде.

Следующее по фронтенду: страницы `/teachers` и дерева знаний (`/tree/institutes` →
`/tree/institutes/{id}/subjects` → `/tree/subjects/{id}/teachers` → `/tree/teachers/{id}/card`),
кликабельные источники ИИ (после добавления `id` в `sources`).

> **Обновлено в Фазе 4.2 (§0.3):** все четыре ограничения из списка выше устранены —
> `sources` получил `source_items` с `id`, `teachers` в ответе ИИ содержат `department_code`,
> `MaterialListOut.discipline` стал nullable, а `/teachers` и дерево знаний реализованы
> (`/teachers`, `/teachers/:id`, `/tree`).

## 0.4 Фаза 4.2.1 — багфикс по живым скринам (2026-12-10)

Миграций нет. `docker compose restart backend frontend`; образы не пересобирались,
`.env`/`hf_cache`/`worker`/`scraper` не трогались.

### 0.4.1 🔴 500 на `GET /materials/{id}` — причина и фикс

В логах `backend` был `sqlalchemy.exc.MissingGreenlet: greenlet_spawn has not been called`,
в трейсбеке — `materials.py:316 get_material` → `materials.py:77 _to_out` → `pool.connect()` →
`_do_ping_w_event` → `do_ping`.

Причина: `get_material` собирал ответ **после** `UPDATE materials SET views = views + 1`.
ORM-UPDATE помечает `updated_at` как устаревший (`onupdate=func.now()`), а ленивая догрузка
атрибута ORM-объекта в `AsyncSession` выполняется синхронно и требует нового соединения —
отсюда `MissingGreenlet` (500 на **любом** материале, не только на `failed`).

Фикс: `payload = _to_out(m)` собирается до инкремента, затем `UPDATE` + `commit()`,
затем `payload.views += 1`. В `download_file` `mime_type` читается до `commit()`
(та же ловушка). Проверено: `/materials/5`, `/16`, `/18` → **200**.

### 0.4.2 🟡 Каскадные справочники и все преподаватели А–Я

| Что | Как |
|---|---|
| `GET /directory/subjects` | новый `institute_id`: предметы кафедр института ИЛИ предметы его материалов; `404` на неизвестный институт. Живьём: `?institute_id=8` → **10 предметов** (было 24 глобально) |
| `GET /directory/teachers` | **новый** лёгкий эндпоинт: `institute_id`, `subject_id`, `q`, `limit` → `{items, total}`; `items` содержит `id, full_name, department_code, institute_id, institute_number`. Живьём: **288 записей** (items == total), последняя по алфавиту — «Яковлев Андрей Алексеевич» |
| `GET /teachers` | новый `subject_id` (кафедра предмета / материалы / `subjects_json`), `page_size` до **500**. Живьём: `?institute_id=3&page_size=500` → items == total, последний — «Яковлев Андрей Алексеевич» |
| `backend/app/services/teacher_search.py` | общее условие «преподаватель относится к предмету» для обоих эндпоинтов |

Отзывы (`teacher_reviews`) в фильтр по предмету **не входят**: колонки `subject` в таблице нет.

### 0.4.3 🟡 Умный русский поиск `GET /materials?q=…`

`ILIKE` по `title/description/discipline/teacher` + `ILIKE` по каждому слову отдельно +
русский FTS (`search_tsv` и `to_tsvector(title+description+discipline+teacher)`) с расширением
студенческих сокращений (`методичк→методическ`, `лаб→лабораторн`, `курсач→курсов`,
`домашк→домашн`, `лекц→лекци`, `шпор→билет`). Термы объединяются через **OR**
(`to_tsquery`), потому что `plainto_tsquery` склеивает их через AND и «методичка методическ»
не находится никогда.

Живьём: `?q=методичка` → **6 материалов** (в т.ч. «Методические указания к лабораторным
работам…»), `?q=лаба` → **5 материалов**.

### 0.4.4 🟡 Промпт ИИ: ответ по досье без оговорки

`backend/app/ai_service.py`: блок «Если контекст не содержит нужной информации…» добавляется
в системный промпт **только когда досье преподавателя не передано**. Если досье есть —
модель обязана отвечать сразу по нему и не писать «В загруженных материалах нет ответа…».
Ключ кэша `/search/ai` поднят до `ai_answer:v3:`.

Живьём `GET /search/ai?q=Кто такой светлый джедай?` → `teachers = [{id: 26, department_code: "305"}]`,
`sources = 0`, `source_items = 0`, фраза «нет ответа» **отсутствует**; ответ:
> Согласно досье преподавателя, «светлым джедаем» студенты называют **Афонина Александра Анатольевича** — кандидата технических наук, преподавателя кафедры 305.

### 0.4.5 Фронтенд

* `frontend/vite.config.ts` — `server.watch: { usePolling: true, interval: 500 }` (Windows + Docker
  bind-mount: правки `.tsx` подхватываются без ручного рестарта контейнера).
* `App.tsx` + `index.css` — `.no-scrollbar` (`scrollbar-width:none` + `::-webkit-scrollbar{display:none}`),
  `overflow-y-hidden`, `md:overflow-visible`: стрелки ▲▼ в шапке больше не появляются.
* `AiAssistantPage` / `LibraryPage` / `TeachersPage` — каскад институт → предмет → преподаватель
  с счётчиками в опциях (`Любой (288)` → `Любой (237)` → `Любой (12)`); несовпадающие
  предмет/преподаватель сбрасываются.
* `TeacherDetailPage` — «Быстрые вопросы к ИИ» с полным ФИО и нормальным падежом
  («…у преподавателя Абашев В.М.?»), чипсы предметов и названия кафедры под шапкой,
  нулевые строки сводки скрыты.

### 0.4.6 Факты из БД (read-only)

| Проверка | Результат |
|---|---|
| `teachers` по маске `чеч%` / алиасы | `id=41` Чечиков Юрий Борисович, `id=319` Чечиков А.Б. (кафедра 14), `aliases = []` — прозвища «чеча» в БД нет (тест восстанавливает его после прогона) |
| `teacher_reviews` | колонки `subject` нет: id, teacher_id, source_id, source_url, raw_text, rating, review_date, review_hash, created_at |
| Откуда `subjects` в карточке | предметы кафедры преподавателя (`subjects.department_id`) + `materials.discipline` его материалов; у Афонина (кафедра 305) предметов нет → показывается название кафедры |
| `materials` #5/#16/#18 | `discipline`/`institute`/`teacher`/`description` — без NULL (500 был именно из-за `MissingGreenlet`) |

## 0.3 Фаза 4.2 — фиксы RAG, дерево знаний, преподаватели и полноэкранный ИИ (2026-12-10)


Миграций нет. `backend` перезапущен (`docker compose restart backend`), образы не пересобирались,
`.env` / `hf_cache` / `worker` / `scraper` / `docker-compose.yml` не трогались. Проверено
`docker compose logs backend` — старт без ошибок.

### 0.3.1 Причина и фикс бага «Кто такой светлый джедай?»

Две независимые причины, обе устранены:

1. **Детект преподавателя.** `backend/app/services/teacher_context.py`: `normalize_token()` вырезал
   пробел, поэтому многословный алиас из БД (`teachers.aliases = ["светлый джедай"]`, Афонин А.А.
   `id=26`) попадал в `_SURNAME_INDEX` «склеенным» ключом `светлыйджедай`. Вопрос же токенизируется
   по словам (`кто · такой · светлый · джедай`) — совпадения нет. Знак `?` и регистр были ни при чём.
   Теперь многословные прозвища живут в отдельном списке `_ALIAS_PHRASES` (ключи каждого слова:
   слово + падежные формы + основы), а `detect_teachers()` сравнивает окна 2–3 слов позиционно.
   Плюс `nickname_forms()` корректно склоняет слова на `й` (`джедай → джедая/джедаю/джедаем`).
2. **Мусорный PDF в `sources`.** `build_chunk_search_sql()` всегда возвращает 20 ближайших чанков
   без порога, а реранкер не фильтровал результат → на вопрос без совпадений в документах в
   источники попадал случайный PDF по физике. Добавлен `AI_RERANK_MIN_SCORE=0.30` (сигмоида
   cross-encoder): чанки ниже порога отбрасываются с логом `реранк отбросил N чанков ниже порога`.

### 0.3.2 Новые/расширенные контракты API (всё аддитивно)

| Эндпоинт | Что добавлено |
|---|---|
| `GET /search/ai` | `source_items: [{"id": int, "title": str}]` (кликабельные источники), `department_code` в каждом элементе `teachers`; `sources` теперь упорядочен (было `list({...})`); ключ кэша `ai_answer:v2:…` — старые ответы без новых полей не отдаются |
| `GET /teachers` | `institute_id`, `has_profile` (фильтр «Только с ИИ-досье»), поиск `q` по прозвищам (`aliases`), `institute_number` в элементах |
| `GET /tree/institutes/{id}/subjects` | `department_code`, `department_teachers_count` |
| `GET /tree/subjects/{id}/teachers` | `has_profile` |
| `GET /tree/teachers/{id}/card` | `profile_updated_at` |
| `GET /search` | `MaterialListOut.discipline` стал `str \| None` — 500 на материале без дисциплины больше невозможен |

### 0.3.3 Фронтенд

Новые экраны: `/tree` (`TreePage`), `/teachers` (`TeachersPage`), `/teachers/:id`
(`TeacherDetailPage`), `/ai` (`AiAssistantPage`); новые компоненты `TeacherCard`, `AiAnswer`
(общий рендер ответа ИИ — используется и на главной в `AiSearchWidget`). Навигация в шапке
расширена до 6 пунктов (+ `+ Загрузить`), на главной — 4 карточки-входа, на форуме при активном
разделе «Преподаватели» появился баннер-мост в каталог. Селекты институтов показывают
`№N · Полное название` вместо `№N · ИN`, бейдж авторов в `MaterialCard` усечён с `title`.

Блок «ИИ-ДОСЬЕ» в карточке преподавателя использует только публичные поля:
`teaching_style`, шкала `strictness_score` (1–5 в БД → `x/10`; ≤4 emerald, 5–7 amber, ≥8 red),
`requirements_summary`, `exam_tips`. Поле `ai_assistant_instructions` (внутренняя инструкция для
промпта LLM) на публичной карточке **не выводится**.

### 0.3.4 Фактические данные стенда (read-only проверки)

| Проверка | Результат |
|---|---|
| `teachers` / с досье | **288** / **38** |
| `materials` | **13** (11 привязаны к институту №8) |
| Алиас `["светлый джедай"]` | Афонин Александр Анатольевич `id=26`, кафедра **305**, институт **3**, 3 отзыва, `has_profile=true` |
| `GET /tree/institutes/8/subjects` | предмет 5 «Физика»: `department_code="801"`, `teachers_count=0`, `department_teachers_count=2`, `materials_count=10` |

### 0.3.5 Известные ограничения (актуально на 4.2)

1. **Уровень 3 дерева** отдаёт преподавателей по трём источникам (материалы предмета,
   `teachers.subjects_json`, «та же кафедра»), поэтому для крупных кафедр это десятки человек —
   список пагинируется по `X-Total-Count`.
2. **`teachers_count` у предмета** считается по `materials.teacher_id`, а он `NULL` у всех
   материалов → UI показывает `department_teachers_count`, пока `teachers_count == 0`.
3. **`/directory/subjects` не фильтруется по институту** — селект предметов в `/ai` остаётся
   глобальным (ограничение бэкенда, отдельная задача).
4. **Материалы преподавателей** (`teacher_id`) по-прежнему пусты — карточка преподавателя честно
   показывает empty-state с кнопкой загрузки; массовая привязка —
   `python -m app.seeds.backfill_material_authors --apply`.
5. **Селект преподавателей в `/ai`** грузит 200 записей (`page_size=200`); преподаватель из URL
   (`?teacher_id=`) добавляется в список отдельной опцией, если не попал в первые 200.

## 0. Фаза 4.0 — доводка бэкенда и БД (2026-12-10)

Миграция **`d9a4c1b7e2f5`**: `materials.error_message`, CHECK `ck_materials_status`,
`ix_materials_status`, `ix_reviews_teacher_date`. Контейнеры `backend`/`worker` перезапущены
(`docker compose restart`), образы **не пересобирались**, том `hf_cache` не трогали, `.env` не изменялся.

| Проверка | Результат |
|---|---|
| `python -m tests.test_extractors` | **OK** (docx / plain / sanitizer / split / download_header / pdf) |
| `python -m tests.test_api_smoke` | **OK** — `/search?page=-1` → **422** (было 500), `GET /materials`, кириллический `Content-Disposition`, `/health/ready` |
| `test_chunk_filters` / `test_teacher_detect` / `test_moderation_view` / `test_material_resolve` | **OK** |
| `alembic current` / `heads` | `d9a4c1b7e2f5 (head)` / `d9a4c1b7e2f5 (head)` |
| `#6` (`.doc`) | `ready` + `error_message` «формат .doc не индексируется», **0 чанков**, файл скачивается |
| `#7` (`.docx`) | `ready`, **101 чанк** — stdlib-парсер (`python-docx` не нужен, образ не пересобирали) |
| `#12` (PDF, 209 стр., 111 NUL-байт) | `ready`, **834 чанка** — санитайзер вычистил NUL, падений нет |

Что исправлено:
1. **500 на `/search`** при `page<1` / `page_size<0` — добавлены `ge=1`/`le=100`.
2. Появился **`GET /materials`** (каталог: фильтры + `total/page/page_size`) — основа ленты UI.
3. `PATCH /materials/{id}` и `POST /materials/{id}/reprocess` закрыты `X-Admin-Token`.
4. Воркер индексирует **DOCX/TXT/MD** (стандартная библиотека) и честно помечает `.doc`;
   `status`/`error_message` теперь видны в API и в БД.
5. **`acks_late` + `reject_on_worker_lost`**: рестарт воркера больше не «съедает» задачи
   (именно так в декабре пропали 8 PDF).
6. Причина 9 `failed`: **NUL-байты в PDF** (у №12 — 111 шт., старый процесс воркера падал
   на `INSERT ... to_tsvector`) + потеря задач при рестарте. Санитайзер вычищает NUL,
   `error_message` сохраняет причину любого будущего падения.
7. Кэш `/search/ai` инвалидируется при появлении новых `ready`-материалов
   (в ключе Redis — версия библиотеки `count(*) + max(updated_at)`).
8. Многоавторные подписи разбираются (`split_authors`), а матч по одной фамилии теперь
   проверяется на инициалы («Одинцова Г.А.» больше не привязывается к «Одинцова Е.И.»).
   **Авторов физических пособий нет в `teachers`** (на кафедре 801 было 2 преподавателя),
   поэтому `python -m app.seeds.backfill_material_authors` (dry-run) показывает
   5 материалов и **0 кандидатов**, `--apply` → `linked=0, skipped=5`.
   Завести авторов можно только осознанно: `--apply --create-missing` (по умолчанию выключено).


## 0.1 Фаза 3 — что сделано и чем проверено

| Проверка | Результат |
|---|---|
| `python -m pytest tests -q` (scraper) | **171 passed** (было 86; +85 тестов Фазы 3, все офлайн — `TG_API_ID` не нужен) |
| `python -m tests.test_moderation_view` (backend) | **OK** (8 проверок: callback ≤64 байт, клавиатуры, карточка, `manual_override`, битый payload) |
| `python -m tests.test_chunk_filters` | **OK** (4 проверки, в т.ч. «нет ML-импортов») |
| `python -m tests.test_material_resolve` | **OK** (резолв по ФИО и прозвищу, временный преподаватель удалён) |
| `python -m tests.test_teacher_detect` | **OK** (падежи, прозвища, однофамильцы) |
| `python -m scraper tg probe` (без ключей) | `ready: false`, 5 понятных `problems`, «Режим ожидания», **exit 0** (не падает) |
| `tg_collector` в wait-mode | лог «Telegram-сборщик ждёт настройки: …», **50.9 MiB / 384 MiB** |
| `/openapi.json` | добавлены `/scraper/moderation/{item_id}/resolve` и `/scraper/moderation/{item_id}/notified`; `/scraper/moderation` принимает `source_type` и `notified` |
| Детерминированность PDF-альбомов | два прогона с паузой 1.1 с → **одинаковый sha256** (ключ к кросс-чатовому дедупу) |
| `docker stats --no-stream` | `scraper` **50 MiB** / 512 MiB, `bot` 157 MiB, `tg_collector` 51 MiB / 384 MiB, `worker` не пересоздавался |

**Порядок обновления контейнеров (Фаза 3).** `alembic upgrade head` →
`docker compose restart backend` → `docker compose build scraper` →
`docker compose up -d scraper bot` (подключение тома `tg_staging`).
`worker` и том `hf_cache` **не** пересоздавались, `docker compose down` не выполнялся.

## 1. Контейнеры (`docker stats --no-stream`)

| Сервис | Статус | RAM (факт, после Фазы 4.0) |
|---|---|---|
| `db` | Up | 123 MiB |
| `redis` | Up | 24 MiB |
| `minio` | Up | 166 MiB |
| `backend` | Up (`/health` + `/health/ready` → все зависимости `ok`), перезапущен `restart` | 767 MiB |
| `worker` | Up, **не пересоздавался** (только `restart`) | 2.45 GiB |
| `frontend` | Up (HTTP 200) | 101 MiB |
| `bot` | Up | 159 MiB |
| **`scraper`** | **Up** (планировщик + до-ингест из staging) | **69 MiB** (limit 512 MiB) |
| `tg_collector` | **остановлен** (`profiles: ["tg"]`); в wait-mode | ~51 MiB (limit 384 MiB) |

Кэш HuggingFace — во внешнем томе `mai_svalka_hf_cache`
(`hf_cache: external: true` в compose, `docker compose down -v` запрещён).
Новый том `tg_staging` (общий для `tg_collector`, `scraper`, `bot`) — обычный, не `external`.

## 2. БД (фактические данные)

| Таблица | Строк | Комментарий |
|---|---|---|
| `teachers` | **286** | было 191; +95 (mai-sten 01…12 + `languages` + `abc.html`, staff-316/317, кафедра 507) |
| `teacher_reviews` | **268** | было 45; mai-sten + studzona |
| `knowledge_articles` | **16** | mai.ru/press + mai-sten информбюро + кафедры |
| `crawled_pages` | 100+ | инкрементальный обход (`content_hash`) |
| `crawl_runs` | 25 | прогоны Фаз 2.5–2.6 (`status=ok`) |
| `web_sources` | **11** | см. §3 |
| `materials` | **12** | 6 `ready` (#5, #6, #7, #8, #12, #15), 6 `failed` (#9, #10, #11, #13, #14, #16) — добиваются `app.seeds.reprocess_failed` |
| `material_files` | 12 | 10 PDF + 1 DOC + 1 DOCX |
| `document_chunks` | **2 935** | #5 — 526, #8 — 802, #15 — 672, #7 (DOCX) — 101, **#12 (PDF с NUL) — 834**; управляющих символов в чанках — 0 |
| `scraped_items_queue` | 20 | 12 `approved` (все загружены), 8 `rejected` ИИ |
| `institutes` / `departments` / `subjects` | 12 / **70** / 24 | добавлена кафедра **313** («Кафедра 313», институт №3) |

Распределение преподавателей по кафедрам: 307 — 40, 304 — 37, 315 — 30, **313 — 28** (привязаны
`backfill_department_313`), 317 — 28, 301 — 27, 507 — 23, 305 — 23, 316 — 18, 309 — 4, 801 — 2,
**без кафедры — 12** (3 из studzona + 9 карточек mai-sten без строки «Кафедра»).

Привязка материалов к дереву: 10 из 12 имеют `institute_id = 8` (физика) и `subject_id = 5`;
2 материала (`Другое`) остались без института. `teacher_id` **всё ещё NULL у всех 12**, но причина
установлена и устранена в коде: (а) строка «Петербург А.И., Тычинский Ю.Д.» раньше матчилась целиком
(теперь `split_authors` + матч по каждому автору), (б) самих авторов физических пособий **нет**
в справочнике `teachers` — на кафедре 801 «Физика» было 2 преподавателя.
Массовая привязка — `python -m app.seeds.backfill_material_authors --apply` (без создания записей),
с созданием авторов — `--apply --create-missing` (по умолчанию выключено).

## 3. Боевые источники (`scraper/seed/sources.yaml`)

| id | Источник | Адаптер | `max_pages` | Интервал |
|---|---|---|---|---|
| 1 | МАИ — официальный сайт | `mai_official` | 12 | 168 ч |
| 2 | МАИ — студенческие материалы (edu_archive) | `universal` | 10 | 168 ч |
| 32 | МАИ СтЭн — отзывы (01…12 + `languages`) | `teacher_reviews` | 25 | 168 ч |
| 54 | МАИ СтЭн — алфавитный список (`/prepods/abc.html`) | `teacher_reviews` | 25 | 336 ч |
| 33 | МАИ СтЭн — информбюро (словарь и гайды) | `universal` | 10 | 168 ч |
| 34 | МАИ — кафедры института №3 (301/304/305/307/313/315/**316/317**) | `mai_official` | 12 | 168 ч |
| 57 | МАИ — институт №5: кафедра **507** | `mai_official` | 8 | 168 ч |
| 35 | МАИ — кафедра 305: учебные материалы | `universal` | 6 | 168 ч |
| 59 | МАИ — институт №3: файлы кафедр (`307-library`) — **выключен** | `universal` | 4 | 336 ч |
| 60 | МАИ — учебные пособия кафедр (`publications` → PDF) | `universal` | 20 | 336 ч |
| 36 | Studzona — отзывы о преподавателях МАИ | `teacher_reviews` | 10 | 168 ч |

Ограничения вежливости: `SCRAPER_DELAY_MIN/MAX = 1.5/3.0` с, `SCRAPER_MAX_INGEST_PER_RUN=5`,
ручные прогоны — `--max-pages 8…25`. `robots.txt` проверяется (`RobotsCache`) и для страниц,
и **для файлов**; целевые пути mai-sten.online и studzona.com разрешены.

**Источник 59 выключен осознанно**: все 7 файлов кафедры 307 (`gost_7.32-2017.pdf`, `pract.doc`,
`dp.zip`, `metod.zip`, `chiptest.zip`, `fanuc.pdf`, `UGO01.pdf`) лежат на `files.mai.ru`, а его
`robots.txt` = `User-agent: * / Disallow: /`. Включать только с письменным разрешением МАИ:
`is_active: true` + `config_json.robots_ignore_paths: ["/site/unit/control/"]`.

**Источник 60** — реальные PDF: список «Учебные пособия кафедры NNN» → карточки изданий →
файлы `https://mai.ru/upload/iblock/…pdf` (robots `mai.ru` это разрешает). `follow_link_regex`
не даёт краулеру уйти в навигацию сайта.
## 4. Что протестировано (факты)

| Проверка | Результат |
|---|---|
| `python -m pytest tests -q` (scraper, полный прогон) | **171 passed in 7.13s** (включая `test_schema_parity` после миграции `d9a4c1b7e2f5`) |
| `python -m tests.test_material_resolve` (backend) | **OK**, автономен: создаёт временного преподавателя с прозвищем, проверяет резолв по ФИО/прозвищу, удаляет в `finally` |
| `python -m tests.test_teacher_detect` (backend) | **OK**: падежи, нижний регистр, прозвища; однофамилец «Чечиков Ю.Б.» из кафедры 304 находится рядом и не мешает |
| Прогон 43 (mai-sten, 13 списков, `--max-pages 25`) | `status=ok`, 25 страниц, **+12 преподавателей** (191→203), **+36 отзывов** (45→81) |
| Прогон 44 (`/prepods/abc.html`, `--max-pages 25`) | `status=ok`, 24 страницы, отзывы добраны до **268** |
| Прогон 45 (кафедры института №3, 8 seed-URL) | `status=ok`, 8 страниц, +`staff-316`/`staff-317` (28 преподавателей обработано) |
| Прогон 46 (кафедра 507, `--max-pages 8`) | `status=ok`, 1 страница, **22 преподавателя** |
| Прогон 33 (информбюро) | `status=ok`, 10 страниц, **9 статей** (9 126–39 832 символов) |
| Прогон 34 (кафедры института №3, 6 страниц) | `status=ok`, **143 преподавателя** (34+23+28+28+30) + **40** с карточной вёрстки `307-staff` |
| Прогон 35 (кафедра 305) | `status=ok`, 1 страница → статья 10 577 символов (после фикса `keep_trailing_slash`) |
| Прогон 36 (studzona) | `status=ok`, 10 страниц, 3 преподавателя / 3 отзыва |
| Склейка ФИО между сайтами | «Афонин Александр Анатольевич» (mai-sten, 3 отзыва) + кафедра 305 (`institutes.mai.ru`) → одна запись: степень «Кандидат технических наук», `official_url` `ppc.php` |
| Досье DeepSeek | 7 из 7 преподавателей с отзывами; прозвища «арчи» (Артамонов), «светлый джедай» (Афонин) |
| Прогон 41/42 (публикации mai.ru, `--max-pages 20`) | `status=ok`, 17 страниц, **20 элементов в очереди** (12 `approved`, 8 `rejected`), 12 реальных файлов скачано и загружено в библиотеку |
| Реальные PDF в `materials` | «Тенденции и принципы проектирования сложных систем» (3.37 МБ), «Практический курс физики» (механика, оптика, квантовая, молекулярная), «Лабораторные работы по физике ч.1/ч.2», «Типовой лабораторный журнал» — все с `mai.ru/upload/iblock/…` |
| `worker` → `document_chunks` | материал №5 — **526 чанков** `ready`; материалы №8 и №15 пишутся пачками по 16 (видно в БД: 48 → рост) |
| `/search/ai?q=…паттерны проектирования` | ответ построен по чанкам реального PDF (`sources = ["Тенденции и принципы проектирования сложных систем"]`, rerank `0.92/0.91/0.87`) |
| `/search/ai?q=…лабораторные работы по физике, часть 1` | ответ по чанкам PDF «Лабораторные работы по физике, ч. 1…» (`sources` = этот документ, rerank `0.95/0.95/0.95`) |
| `reprofile --limit 25 --min-reviews 1` | **38** досье с `profile_updated_at` = все преподаватели с отзывами (30 из них имеют ≥3 отзыва), провайдер DeepSeek |
| `/tree/institutes` | 12 институтов; институт №3 → `departments_count=12`, **`teachers_count=236`**; институт №5 → `teachers_count=24` |
| `/tree/teachers/26/card` | полное досье: кафедра 305, институт 3, `aliases=["светлый джедай"]`, `strictness_score=4.0`, 4 пункта `ai_assistant_instructions`, 3 отзыва |
| `/search/ai?q=что спрашивает афонин на экзамене` | преподаватель найден (`id=26`), ответ построен по досье + статье «Кафедра 305. Учебно-методические материалы» |
| `decode_html` | `windows-1251` (mai-sten) читается верно и при charset в заголовке, и только в `<meta>` |
| RAM `scraper` | 59 MiB при обходе (лимит 512 MiB) |

## 5. Известные ограничения и особенности

1. **`professorrating.org` недоступен**: `/ru/university/137` → **403** для UA проекта, `curl` и Chrome;
   200 отдаётся только при подмене UA на Googlebot. UA не подделываем (этика + контракт краулера).
   Разметка снята и записана в комментарии `scraper/seed/sources.yaml` — источник можно включить,
   если появится разрешение или рабочий способ доступа.
2. **Кафедра 313 добавлена** (`departments = 70`): полное название МАИ не публикует, в справочнике
   стоит «Кафедра 313»; 28 преподавателей привязаны идемпотентным
   `python -m app.seeds.backfill_department_313` (по `normalized_name`, только при `department_id IS NULL`).
3. **TLS `mai.ru` / `institutes.mai.ru`**: цепочка подписана корневым сертификатом Минцифры, которого нет
   в контейнере → у этих источников `config_json.verify_ssl: false`. Дополнительно `ingest_approved`
   качает файл доверенного домена отдельным клиентом `verify=False` (иначе загрузка «чужих» элементов
   падала с `CERTIFICATE_VERIFY_FAILED`). Правильное решение — добавить корневой сертификат в образ.
4. **Завершающий слэш значим**: `institutes.mai.ru/control/staff-304` (без `/`) отдаёт страницу института.
   Для таких источников включён `config_json.keep_trailing_slash: true`.
5. **JS-сайты** не собираются (Playwright не используется — RAM). Контент, отрисованный на клиенте, теряется.
6. **`files.mai.ru` закрыт robots** (`User-agent: * / Disallow: /`) — 7 методичек кафедры 307
   (`307-library`) не скачиваются; источник 59 держим `is_active: false`. Реальные PDF берём с
   `mai.ru/upload/iblock/…` (robots разрешает).
7. **Воркер и форматы (Фаза 4.0)**: индексируются PDF (с OCR-фолбэком на первые 5 страниц),
   DOCX/TXT/MD (стандартная библиотека, `python-docx` не требуется); `.doc` (Word 97-2003)
   не индексируется — материал получает `ready` + `error_message` и остаётся доступен для
   скачивания. `.zip`/картинки — `ready` + пометка «формат не индексируется».
8. **Скорость эмбеддингов**: поштучный `get_embedding` давал ~14 с/чанк (реальный PDF = часы) →
   перешли на батчи по 16 (`get_embeddings`): ~0.7–1 с/чанк. Полная индексация 10 PDF кафедры 801
   занимает десятки минут, поэтому прогоны делаем порциями и следим за `docker stats`.
9. **Длинная транзакция воркера устранена**: раньше `UPDATE materials` держался всё время эмбеддингов
   (`idle in transaction`) и блокировал `backfill_material_links`; теперь метаданные коммитятся сразу,
   чанки пишутся пачками по 16 (прогресс виден в БД, лок не держится).
10. **`teacher_id` у материалов**: разбор многоавторных подписей исправлен (`split_authors`,
    `AUTO_LINK_FIRST_AUTHOR=true` — привязывается первый найденный автор), но у физических PDF
    авторов нет в `teachers`. Решение: `python -m app.seeds.backfill_material_authors` (dry-run),
    затем `--apply` (только существующие) или `--apply --create-missing` (завести авторов
    в кафедре предмета; по умолчанию выключено, чтобы не засорять справочник).
11. **Даты отзывов с mai-sten — только год** («Опубликовано: 2020 г.») → нормализуется в 1 января.
12. **Досье обновляет планировщик** (`SCRAPER_PROFILE_BATCH=2` за тик) при изменении `reviews_hash`
   и `reviews_count >= SCRAPER_MIN_REVIEWS=3`; вручную — `python -m scraper profile --teacher {id}`.
13. **Кэш справочника материалов** (`materials_service._CACHE`) живёт 60 с — свежесозданные преподаватели
   видны резолву после истечения TTL (в тесте кэш сбрасывается явно).
14. **Секреты**: `DEEPSEEK_API_KEY` только в локальном `.env`; перед продом сменить ключи и
    `SCRAPER_INGEST_TOKEN`, задать `ADMIN_API_TOKEN`.

## 6. Следующие шаги

1. Догрузить остальные методички кафедр (в источнике 60 пока пять seed-страниц публикаций).
   Оставшиеся `failed` PDF доиндексируются одной командой:
   `docker compose exec backend python -m app.seeds.reprocess_failed` (по одному, с `--limit N`).
2. `teacher_id` у материалов: прогнать `backfill_material_authors` (dry-run → `--apply`) и решить,
   заводить ли авторов физических пособий (`--create-missing`).
3. `.doc` (Word 97-2003): при необходимости — конвертер в образ (сейчас честная пометка вместо чанков).
4. Корневой сертификат Минцифры в образы `scraper`/`backend` → убрать `verify_ssl: false`
   и `verify=False` в `ingest_approved`.
5. Письменное разрешение МАИ на `files.mai.ru` → включить источник 59 (`robots_ignore_paths`).
6. UI дерева знаний и досье на фронтенде (`/tree/*` уже отдаёт готовые данные): в Фазе 4.1
   сделаны библиотека-каталог и ИИ-виджет; остались страницы `/teachers` и
   «институт → предмет → преподаватель → материалы».
7. ГИБРИД: при росте библиотеки — GIN на `teachers.aliases`, индексы `(teacher_id, created_at DESC)`,
   пересмотр размера чанков (600 символов даёт 500–900 чанков на пособие).
8. **GigaChat**: официальный host `gigachat.devices.sberbank.ru/api/v1` для текущих
   `GIGACHAT_CREDENTIALS` отвечает 403 → работает host-фолбэк на `api.giga.chat/v1`.
   Когда доступ к официальному API откроют (или появится сертификат Минцифры), проверить
   `docker compose exec backend python -m tests.test_llm_fallback` и убрать
   `GIGACHAT_FALLBACK_BASE_URL`; при переходе на платный тариф — поднять `GIGACHAT_MODEL`
   до `GigaChat-2-Pro`/`GigaChat-2-Max`.

### Фаза 3 — что осталось включить руками

1. **Ключи Telegram**: заполнить в локальном `.env` `TG_API_ID`, `TG_API_HASH`,
   `TG_SESSION_STRING` (`docker compose exec scraper python -m scraper tg login`) и
   `TG_ADMIN_CHAT_ID`; затем `TG_COLLECTOR_ENABLED=true` и
   `docker compose --profile tg up -d tg_collector`. До этого сервис в wait-mode
   (~51 МБ) и ничего не делает — это ожидаемое поведение, а не ошибка.
   При блокировке Telegram — раскомментировать `TG_PROXY=socks5://host.docker.internal:10808`
   (тот же прокси, что у `bot`).
2. **Источники**: `python -m scraper seed --file seed/telegram_sources.yaml`
   (шаблон `is_active: false`), затем включить нужные каналы и `python -m scraper tg probe`
   для проверки резолва.
3. **Живая проверка антибана** возможна только с реальной сессией: смотреть
   `docker compose logs tg_collector` на `FloodWait` и `telegram_messages.reason`.
4. **Приватные чаты** (`t.me/+hash`) осознанно не поддерживаются: сборщик не вступает
   по инвайтам (политика read-only). Для закрытых чатов нужен аккаунт, который уже
   состоит в них, и numeric `chat_id` в `chat_ref`.
5. **OCR/чанки Telegram-материалов**: `.doc/.docx/.zip` попадают в библиотеку
   (`material_files`), но чанков не дают — нужен DOCX-парсер (см. п. 3 выше).
6. **Уведомление об авто-одобренных** намеренно не отправляется (анти-спам при бэкфилле);
   если нужен отчёт, добавлять отдельную команду бота, а не карточку на каждый файл.
