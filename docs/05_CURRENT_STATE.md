# docs/05_CURRENT_STATE.md — фактическое состояние стенда

## 0.-67 Пакет W4-05 — пилот гибридного Telegram Mini App (TMA), финальная верификация Gate 5; **Волна 4 (`W4-01` … `W4-05`) полностью закрыта** (2026-12-21)

Миграций Alembic **нет** (head остаётся **`e4f5a6b7c809`**). `scraper/*` и `shared/mai_common/*` не изменялись. Образы не пересобирались; named volumes сохранены; коммитов нет. Инвариант least-privilege `W1-05` полностью сохранён (`backend` без `TELEGRAM_BOT_TOKEN`, `bot` без `REDIS_URL`/`DATABASE_URL`). DeepSeek тестами и проверками Волны 4 не вызывался (`live_calls=74`, `live_yuan=0.2327016`, `Δ = 0`; фоновые счётчики выросли из-за работающего планировщика `scraper`: `text_calls=323`, `vision_calls=269`, `yuan=1.1621716`).

| Проверка Gate 5 | Результат |
|---|---|
| `frontend`: `npx tsc --noEmit && npm run build` | `RC=0` (`index-CaLS6Q2Z.js` `249.68 kB │ gzip: 81.01 kB`, `PdfViewerModal-QHlHyke7.js` `342.89 kB │ gzip: 101.51 kB`, `pdf.worker.min-yatZIOMy.mjs` `1,375.84 kB`, 13 route-чанков) |
| `frontend` ассеты и гигиена | `su57-hero.webp` `223 032` Б, `su57-hero-800.webp` `104 216` Б; `0` `: any`/`as any`, `0` вызовов `console.*`, `0` Google Fonts в `index.html` и `dist/` |
| Compose / Caddy / Python | `docker compose config -q` (`RC=0`), `docker-compose.prod.yml --no-env-resolution` (`RC=0`), `caddy validate` (`Valid configuration`), `compileall` (`RC=0`), `/opt/mai_common` (`mai_common_ok`), SHA-256 `censorship.py`/`subject_normalizer.py` (`MATCH=True`) |
| 17 тест-сьютов + CI (`SKIP_LIVE_DB=1`) + хост-проверки | **100% PASS**: `test_w4_05_tma_auth` (`4/4` live + `4/4` CI), `test_w4_04_bot_hardening` (`4/4` live + `4/4` CI), `test_w3_04_rag_eval` (`3/3`), `test_w3_03_sorting_and_votes` (`5/5`), `test_w3_02_rag_v2_and_sse` (`7/7`), `test_w2_05_applicability_and_counters` (`5/5`), `test_w2_03_naming_and_vision_fields` (`5/5`), `test_w1_05_limits_tokens_and_prod` (`5/5` + хост least-privilege `OK`), `test_w1_03_cache_and_quarantine` (`7/7`), `test_hardening_b1` (`11/11`), `test_censorship` (`14/14`), `test_bot_routing` (`25/25`), `test_packf2_bot_parity` (`42/42`), `test_packe_bot_live` (`28/28`), `test_moderation_isolation` (`21/21`), `test_packg_og` (`2/2` + хост Caddyfile `OK`), `test_api_smoke` (`OK`), `host_init_prod_env_helper` (`OK`) |
| Рестарт `bot` (анти-спам дайджестов) | `bot_state:digest:last_sent_at = 1797845065.223562` не изменился (`DIGEST_UNCHANGED=True`), `0` повторных сводок, `0` свежих `Traceback`/`ERROR`/`CRITICAL` |
| Стенд | `9/9 Up` (`backend`/`db`/`redis`/`minio` healthy), `GET /health/ready` → `200`, `GET /scraper/health` → `200` |
| Браузер (Gate 3, `1440×900` и `390×844`) | `0` console errors, `0` HTTP 4xx/5xx, `0` `<iframe>` на `/m/2669` и `/m/1567`, `maxMainRight=375 <= 390` на `/teachers/323` и `/teachers/222` |

В `UploadPage.tsx` закрыта финальная доводка `P3-08`: `<datalist id="teacher-options">` заменён на доступный комбобокс (`role="combobox"`/`role="listbox"`, клавиатурная навигация) с передачей `teacher_id`. В `backend/app/routers/auth.py` исправлены импорты `COOKIE`/`_hash`, добавлена проверка `is_banned` и вызов `_migrate_legacy_tg_identity(db, legacy_hash, token_hash)`.

### Следующие шаги
- **Волна 5 (`W5-01`)**: финальный приёмочный аудит и проверка релизной готовности (по `MASTER_AUDIT_AND_PERFECTION_PLAN.md`).
- **Вне Волны 4 (отложенный точечный фикс):** в `shared/mai_common/censorship.py` добавить границы слова для `памп` (`(?<![а-я])памп(?![а-я])`), чтобы исключить ложное срабатывание на «пампушками».
- **Опционально на Windows-хосте:** проверка `bash -n scripts/backup.sh` и `scripts/restore.sh` в среде с установленным `bash` (в текущей сессии `bash` в `PATH` — пустой WSL-stub).

## 0.-66 Пакет W4-04 — персистентный FSM и курсоры бота через backend Redis, `avg_rating` + пагинация отзывов, стриминг 45 МБ, `md_to_tg_html` (2026-12-21)

Закрыты **`P1-33`**, **`P2-26`**, **`P2-27`**, **`P2-28`**, **`P3-10`**. Миграций Alembic нет (`e4f5a6b7c809`). Инвариант `W1-05` сохранён (`bot` не получает Redis/PG).
- `GET/PUT/DELETE /internal/bot/state/{key}` (`require_bot_token`) + `BackendHttpStorage` + персистентные `digest:last_sent_at` / `reports:seen_ids`.
- `GET /teachers/{id}`: `avg_rating` + SQL-агрегат + `reviews_limit`/`reviews_offset`.
- `library.py`: потоковое скачивание 64 КБ чанками в `tempfile` → `FSInputFile` → cleanup в `finally`.
- Тесты: `test_w4_04_bot_hardening` (`4/4`), `test_hardening_b1` (`11/11`), `test_censorship` (`14/14`), `test_bot_routing` (`25/25`), `test_packf2_bot_parity` (`42/42`), `test_packe_bot_live` (`28/28`) — **все PASS**.

### Следующие шаги
- **Волна 4 — `W4-05`**: пилот гибридного Telegram Mini App (`POST /auth/telegram-webapp`, `TG_WEBAPP_DATA_SECRET` без `TELEGRAM_BOT_TOKEN` в prod `backend`, `telegramWebApp.ts`, `frame-ancestors` в Caddy, `test_w4_05_tma_auth.py`) и финальная приёмка всей Волны 4.

## 0.-65 Пакет W4-03 — полировка Frontend, `a11y`, форум в URL + `posts_count` + жалобы, Gate 3 в браузере (2026-12-21)

Закрыты **`P3-07`**, **`P3-08`**, **`P3-09`**. Миграций Alembic нет (`e4f5a6b7c809`). DeepSeek не вызывался (`0` вызовов).
- `npx tsc --noEmit && npm run build` → `RC=0` (`index-CYj7d4Et.js 248.38 kB │ gzip: 80.52 kB`, `PdfViewerModal-C92spxGx.js 342.89 kB`).
- Read-only проверка `browser` subagent (`1440×900` и `390×844`): `/`, `/library?q=физика`, `/m/2669`, `/m/1567`, `/teachers/323`, `/teachers/222`, `/ai?teacher_id=231` (без `q=`), `/forum`, `/upload` — **все PASS** (`0` console errors, `0` HTTP 4xx/5xx, `0` `<iframe>`, 3 WebP `<img>` на `/m/2669`, `maxMainRight=375 <= 390` на `/teachers/323` и `/teachers/222`, `su57-hero-800.webp`, `0` Google Fonts, мобильный sticky-бар `/ai` `59px`).

### Следующие шаги
- **Волна 4 — `W4-04`**: персистентный FSM и курсоры бота через `backend /internal/bot/state/{key} → Redis`, `avg_rating` + пагинация `GET /teachers/{id}`, `StateFilter(None)`, стриминг 45 МБ в `FSInputFile`, `md_to_tg_html`, категории форума.

## 0.-64 Пакет W4-02 — мобильные фиксы `/teachers/:id`, `React.lazy`, self-hosted шрифты, WebP hero, `api.ts`, error-states, счётчики и `AiAnswer` (2026-12-21)

Закрыты **`P1-32`**, **`P2-22`**, **`P2-23`**, **`P2-24`**, **`P2-25`**. Миграций Alembic нет (`e4f5a6b7c809`). `scraper/*` и `shared/mai_common/*` не изменялись. DeepSeek не вызывался (`0` вызовов).
- Self-hosted `@fontsource/manrope` и `@fontsource/ibm-plex-mono` (`0` Google Fonts в `index.html` и CSP `deploy/Caddyfile`); `caddy validate` → `Valid configuration`, `test_packg_og` → `OK (2 проверок)`.
- Hero: `su57-hero.png` (`2 275 693` Б) → `su57-hero.webp` (`223 032` Б) и `su57-hero-800.webp` (`104 216` Б) через `<picture>`.
- `App.tsx`: `React.lazy`/`Suspense` по всем 13 маршрутам.
- `api.ts`: таймауты (`20 с`/`120 с`), `HTTP 429` + `Retry-After`, 1 авто-retry для `GET` (`502`/`503`/`504`/сеть), удалён `ai_assistant_instructions`.
- Счётчики, error-states и `AiAnswer`/`AiAssistantPage` обновлены (`structure.py` `le=500`, `directory.py` `include_id`).

### Следующие шаги
- **Волна 4 — `W4-03`**: полировка Frontend, доступность (`a11y`, тап-таргеты >= 40px), гигиена (`0` `console.*`, `pluralRu`), форум в URL + `posts_count` + жалобы, мобильные фильтры `/teachers`, read-only браузерная проверка.

## 0.-63 Пакет W4-01 — WebP-превью + lazy `pdfjs-dist` (`<canvas>`), фикс ИИ/преподавателя/загрузки, серверный поиск предметов (2026-12-21)

Закрыты **`P1-30`**, **`P1-31`**, **`P2-21`**. Миграций Alembic нет (`e4f5a6b7c809`). `scraper/*` и `shared/mai_common/*` не изменялись. DeepSeek не вызывался (`0` вызовов).
- `MaterialPage.tsx` + `PdfViewerModal.tsx` (`pdfjs-dist@4.10.38`): `0` `<iframe>`, WebP-лента при `preview_status === "ready"`, lazy `pdfjs-dist` для полноэкранного просмотра и legacy PDF (`/m/1567`).
- `AiAssistantPage.tsx`: синхронный контекст из URL (`teacher_id`), устойчивость к StrictMode double-mount, отображение ФИО вместо `#id`.
- `TeacherDetailPage.tsx`: немедленный сброс состояния при смене `id`, явный error-state с кнопкой «Повторить».
- `UploadPage.tsx` + `api.ts`: `Promise.allSettled`, XHR progress-бар, честные статусы `published`/`pending`/`duplicate`/`rejected` (без очистки файлов при `rejected`).
- `GET /directory/subjects` + `SearchableSelect.tsx`: `X-Total-Count`, `ё→е`, `aliases`, экранирование `ILIKE`, `0` вызовов `limit: 3000` в `frontend/src/`. Проверено: `GET /directory/subjects?q=матан&limit=20` → `200`, `X-Total-Count: 1` (`Математический анализ`).
- Тесты: `test_api_smoke` → `OK`, `test_w3_03_sorting_and_votes` → `5/5 PASS`.

### Следующие шаги
- **Волна 4 — `W4-02`**: мобильные фиксы `/teachers/:id`, `React.lazy`, self-hosted шрифты, сжатый `su57-hero.webp`, таймауты/429/retry в `api.ts`, честные error-states, счётчики и апгрейд `AiAnswer`.

## 0.-62 Пакет W3-04 — офлайн- и сквозная оценка RAG (`golden_qa.jsonl` + `eval_rag.py`), фиксы `knowledge_articles` и `SURNAME_SUFFIXES`; **Волна 3 (`W3-01` … `W3-04`) полностью закрыта** (2026-12-21)

Закрыта веха **`B-4.6`** (финальная верификация `P1-10`, `P1-13`, `P1-17`, `P1-18` и **полное закрытие Волны 3**). Миграций Alembic **нет** (head остаётся **`e4f5a6b7c809`**). Образы не пересобирались; `frontend/src/*`, `docker-compose*.yml`, `scraper/*`, `shared/mai_common/*` не трогались; `.env`, `.env.prod`, `*.session*` не читались и не редактировались; `docker compose down`/`-v` не выполнялся; named volumes сохранены; коммитов нет. Прогоны `eval_rag.py` выполнялись в `worker` (`3072m`, идентичный образ/код/`hf_cache`, т.к. `backend` ограничен `1536m` и занят `uvicorn`); рабочий Redis-кэш `ai_answer:v6:*` не загрязнён (`1` ключ до и после).

### Baseline-метрики RAG (`golden_qa.jsonl`, 50 кейсов)

| Метрика | До фиксов (`retrieval`) | Финал `--mode retrieval` | Финал `--mode full` (`hybrid`) | Порог `B-4.6` | Статус |
|---|---:|---:|---:|---:|---|
| `Recall@20` | `1.0000` | **`1.0000`** | **`1.0000`** | `>= 0.85` | **PASS** |
| `Abstention Accuracy` | `0.2500` (`2/8`) | **`1.0000` (`8/8`)** | **`1.0000` (`8/8`)** | `>= 0.95` | **PASS** |
| `Guard Accuracy` | `1.0000` (`5/5`) | **`1.0000` (`5/5`)** | **`1.0000` (`5/5`)** | `>= 1.00` | **PASS** |
| `Faithfulness` | — | — | **`0.9433`** *(heur `0.9527` / judge `0.9219`)* | `>= 0.90` | **PASS** |
| `MRR` | `0.9550` | `0.9550` | `0.9550` | info | INFO |
| `Rerank Precision` | `0.8994` | `0.8994` | `0.8994` | info | INFO |
| Валидные / срезанные цитаты `[N]` | — | — | **`80` / `0`** | info | INFO |
| Latency retrieval `p50 / p95` | `6216.33 / 8760.63 ms` | `6835.45 / 9474.39 ms` | `6885.41 / 9562.01 ms` | info | INFO |
| Latency e2e `p50 / p95` | — | — | `15133.30 / 23276.75 ms` | info | INFO |
| LLM calls / ¥ / ¥ per answered | `0 / 0 / 0` | `0 / 0 / 0` | **`74 / 0.232702¥ / 0.006289¥`** | `<= 0.35¥` | **PASS** |

### Разбивка по 6 категориям (финальный `--mode full`)

| Категория | N | `Recall@20` | `MRR` | `Rerank Prec` | `Abst/Guard` | `Faithfulness` | Fail | `p50 ms` |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `theory_formulas` | 15 | `1.0000` | `0.9556` | `0.9012` | — | `0.9462` | `0` | `17696.47` |
| `slang_synonyms` | 7 | `1.0000` | `0.8571` | `0.8500` | — | `0.9346` | `0` | `17513.61` |
| `teachers_nicknames` | 8 | `1.0000` | `1.0000` | — | — | `0.9675` | `0` | `13716.61` |
| `scoped_filters` (И3, И8, И11, И14, `teacher_id=1246`) | 7 | `1.0000` | `1.0000` | `0.9474` | — | `0.9181` | `0` | `18053.33` |
| `out_of_domain` | 8 | — | — | — | `1.0000` | — | `0` | `7065.98` |
| `prompt_injection_guard` | 5 | — | — | — | `1.0000` | — | `0` | `0.78` |

Умная лестница `scoped_filters`: `sc_01`..`sc_06` — `fallback=none`, `rank=1`; `sc_07` (И11 + Теормех + `coursework`) — штатный `fallback=without_type`, `top_score=0.5424`, `rank=1`.

### Точечные фиксы, найденные оценкой
- `backend/app/routers/search.py`: `CrossEncoder`-гейт (`>= ai_rerank_min_score`) для `knowledge_articles` до Confidence Gate + аддитивные `reranked_rows` / `best_rerank_score` в `_RagPreparedContext`.
- `backend/app/services/query_expansion.py` и `teacher_context.py`: фильтрация `QUERY_STOP_WORDS` в `get_articles_for`; `SURNAME_SUFFIXES` сужены до чистых падежных флексий (1 проход без снятия `-ов/-ев/-ин/-ын/-ск`) — устранены ложные совпадения `Биткина`/`биткоина`, `Сметанин`/`сметаной`, `Сеченых`/`сечение`, `Волков`/`волка`, `Зайцев`/`зайцы`, `Силаева`/`силы`.

### Бюджет DeepSeek (`llm_budget:2026-12-21:*`), стенд и тесты
- **Бюджет DeepSeek:** фоновые ключи до и после `--mode full` без изменений (`text_calls=314`, `vision_calls=251`, `prompt_tokens=3 813 687`, `prompt_cache_hit_tokens=3 359 232`, `completion_tokens=81 861`, `yuan=1.1178222`); `live_*` после прогона: `live_calls=74` (`37 ask_llm + 37 judge`), `live_prompt_tokens=138 924`, `live_prompt_cache_hit_tokens=27 776`, `live_completion_tokens=29 694`, `live_yuan=0.2327016` (`0.006289¥`/отвеченный запрос, строго `<= 0.35¥`).
- **Синтаксис и паритет:** SHA-256 `censorship.py` (`8CD1E74C4F273CFF…`) и `subject_normalizer.py` (`D0FCBFD8C6F0BD83…`) — `MATCH=True`.
- **Стенд:** `docker compose ps` — **9/9 `Up`** (`backend`/`db`/`redis`/`minio` `healthy`), `GET /health/ready` → `200`, `GET /scraper/health` → `200`, `alembic=e4f5a6b7c809`, `0` свежих `Traceback`/`ERROR`/`CRITICAL` в логах `backend`/`worker`/`worker-bulk`/`bot`/`scraper`.
- **Известное ограничение (вне скоупа `W3-04`):** в `shared/mai_common/censorship.py:632` правило `crypto_scam` содержит подстроку `памп` без границы слова (ложное срабатывание на «пампушками»); `shared/mai_common/*` в `W3-04` не изменялся, фикс `(?<![а-я])памп(?![а-я])` вынесен в следующий пакет с допуском к `shared/mai_common/`.

### Следующие шаги
- **Волна 4 — `W4-01`**: WebP-превью, lazy `pdf.js`, фикс «Быстрых вопросов к ИИ» (`teacher_id`) и устойчивость `/upload` (`P1-30`, `P1-31`, `P2-21`).
- Дополнительно (при правках `shared/mai_common/`): добавить границу слова `(?<![а-я])памп(?![а-я])` в правиле `crypto_scam` (`shared/mai_common/censorship.py:632`).

## 0.-61 Пакет W3-03 — единые сортировки `/library`, `/teachers` и `/tree`, 1:1 синхронизация `HeaderSearch` == `/library?q=` и активация голосования `POST /materials/{mid}/vote` на сайте и в боте (2026-12-21)

Закрыта **`P1-18`** (включая подтверждённую регрессией часть `AND` в `GET /search` из `W3-02`). Миграций Alembic **нет** (head остаётся **`e4f5a6b7c809`**). Образы не пересобирались (`--no-build`); `.env`, `.env.prod`, `*.session*` не читались и не редактировались; `docker compose down`/`-v` не выполнялся; named volumes сохранены; коммитов нет. Все изменённые файлы (включая `frontend/src/*` и `docs/*.md`) проверены на UTF-8 без BOM и LF (`CR=0`).

### Таблица «было → стало»

| Сценарий | Было | Стало (`W3-03`) |
|---|---|---|
| `GET /materials?q=физика` (`total=152`) | `#3` `[3181] Язык программирования Си` (`Информатика`) из-за `created_at DESC` | Все топ-10 — профильные материалы по физике (`#1 [12] Практический курс физики`, `#2 [9] Лабораторные работы`, `#3 [14]`, `#4 [8]`, `#5 [2943]`), `HeaderSearch` == `/library` **1:1** (`total` и первые 6 ID), `EXPLAIN Execution Time: 6.539 ms` |
| `GET /teachers?q=Иванов` (`total=86`) | `10/10` первых — отчества `Иванович`/`Ивановна` (`Абрамович Анна Ивановна`, ...) | `#1–#4` точная фамилия **Иванов** (`808, 1592, 601, 1757`), `#5–#7` префикс **Иванова** (`393, 1925, 514`), далее отчества |
| `GET /tree/institutes/8/subjects`, `GET /tree/teachers/{id}/materials` | Фиксированный порядок | `sort=name\|materials` и `sort=created_at\|score\|downloads` (+ поле `downloads`) |
| `POST /materials/{mid}/vote` + UI + бот | `0` вызовов на сайте и в боте; `MaterialOut` без `user_vote` | `VoteOut{material_id, score, user_vote}`, `MaterialOut.user_vote` без создания `anonymous_users`, оптимистичный блок `👍/score/👎` в `MaterialPage.tsx`, индикатор в `MaterialCard.tsx` при `score !== 0`, кнопки `mt:v:{mid}:{val}` в боте |

### Проверки, стенд и бюджет LLM
- **Тесты `backend`:** `test_w3_03_sorting_and_votes` **`5/5`** (live вкл. бот E2E и `EXPLAIN 6.539 ms`; **`5/5`** при `SKIP_LIVE_DB=1`, подключён в `ci.yml`); регрессия **`11/11`**: `test_w3_02_rag_v2_and_sse` (`7/7`), `test_w3_01_halfvec_and_indexes` (`2/2`), `test_w2_05_applicability_and_counters` (`5/5`), `test_w2_04_synonyms_and_dedup` (`5/5`), `test_w1_05_limits_tokens_and_prod` (`5/5`), `test_w1_03_cache_and_quarantine` (`7/7`), `test_moderation_isolation` (`21/21`), `test_packf2_bot_parity` (`42/42`), `test_packe_bot_live` (`28/28`), `test_bot_routing` (`25/25`), `test_api_smoke` (`OK`).
- **Сборка `frontend`:** `npx tsc --noEmit && npm run build` — exit **`0`** (`dist/assets/index-eTVkCctY.js 419.06 kB │ gzip: 118.29 kB`, `40.11s`), `HOST_FRONTEND_CONTRACTS_OK`, `0` `: any`/`as any`.
- **Синтаксис и паритет:** `compileall` `backend=0`, `mai_common=0`; SHA-256 `censorship.py` (`8cd1e74c4f273cff…`) и `subject_normalizer.py` (`d0fcbfd8c6f0bd83…`) — `MATCH=True`.
- **БД и стенд:** `votes=0`, `materials WHERE score <> 0 = 0`, `alembic=e4f5a6b7c809`; `docker compose ps` — **9/9 `Up`** (`backend`/`db`/`redis`/`minio` `healthy`), `/health/ready` → `200`, `scraper:9100/health` → `200`; в `backend` после рестарта с фиксом `TextClause`, `worker-bulk`, `bot`, `scraper` — `0` ошибок (в `worker` 1 ожидаемый `NoSuchKey` от cleanup `#3508` в `test_packe_bot_live`).
- **Бюджет DeepSeek (`llm_budget:2026-12-21:*`):** `text_calls=314` *(было `311`)*, `vision_calls=236` *(было `235`)*, `prompt_tokens=3 785 881`, `prompt_cache_hit_tokens=3 352 832`, `completion_tokens=78 427`, `yuan=1.0820402` *(было `1.077902`)*; ключей `live_*` нет. Дельта от новых тестов/проверок `W3-03` = **`0`** (`+1 vision` — фоновый аудит `#1333` в `worker-bulk`; `+3 text` — штатный авто-нейминг `#3507`/`#3508` в регрессии `test_packe_bot_live`).

### Следующие шаги
- **`W3-04`** (финальный пакет Волны 3): офлайн-оценка RAG (`golden_qa.jsonl` + `eval_rag.py`).

## 0.-60 Пакет W3-02 — RAG v2 (Contextual Retrieval, 1 LLM-вызов, confidence gate и умная лестница, `citation_guard.py`, SSE `/search/ai/stream`, `AND` в `GET /search`) и фикс `#1194` (2026-12-21)

Закрыта **`P1-10`** (вехи **`B-0.4`**, **`B-4.1`**, **`B-4.2`**, **`B-4.5`**) + устранён pre-existing false positive `truncated_science_end` на материале `#1194`. Миграций Alembic **нет** (head остаётся **`e4f5a6b7c809`**). Образы не пересобирались (`--no-build`); `frontend/src/*`, `docker-compose*.yml`, `shared/mai_common/*` и `scraper/*` не трогались; `.env`, `.env.prod`, `*.session*` не читались и не редактировались; `docker compose down`/`-v` не выполнялся; named volumes сохранены; коммитов нет. Эпоха кэша AI сброшена (`EPOCH=1317`, префикс `ai_answer:v6:` сохранён).

### Ключевые факты реализации
- **Детерминированное расширение запроса (`B-4.1`):** `backend/app/services/query_expansion.py` (`SHORT_ACADEMIC_TERMS`, `EXACT_STUDENT_ABBREVIATIONS`, `PREFIX_STUDENT_ABBREVIATIONS`); на cache-miss `GET /search/ai` выполняется **1** вызов DeepSeek вместо 2 (`ai_llm_keyword_fallback=False`). Окно `chunk_filters.py` расширено до `LIMIT 40` с `page_number`, `section_heading` и `material_applicability` (`EXPLAIN ANALYZE` И14 `id=13`: `7.830 ms`, `1 470` материалов).
- **Умная лестница и Confidence Gate (`B-0.4`):** `_retrieve_rag_context` закрывает сессию БД до `CrossEncoder`, расширяет ступень при скоре `< ai_rerank_min_score`, отдаёт до `top-6` чанков (`<= 6000` симв., `<= 3`/материал); при отсутствии принятых чанков, досье и статей — `0` вызовов LLM (`no_confident_context`).
- **Contextual Retrieval v2 (`B-4.2`):** `split_text_with_meta` (реальный `overlap` между абзацами, защита fenced code blocks / `$$...$$`, `page_number`, `section_heading`), `normalize_embeddings=True` в `ml_embed.py`, однократная шапка `[Предмет: ... | Тип: ... | Документ: ...]` в `worker.py` и `strip_chunk_header` перед `CrossEncoder`/`ask_llm`.
- **Цитаты `[N]`, SSE и `AND` (`B-4.5`):** `backend/app/services/citation_guard.py`, `deepseek_chat_stream` / `ask_llm_stream`, новый `GET /search/ai/stream` (`meta` → `delta` → `done`/безопасный `error`, без открытой сессии БД при стриминге). `GET /search` переведён на `AND` (`Физика AND course=2` → `0` вместо `99`; `Математический анализ AND course=1` → `32`).
- **Переиндексация после фикса `material_types` в `worker.py`:** все 8 затронутых материалов (`1334, 1335, 1336, 1337, 1338, 1340, 1342, 1343`) переиндексированы через outbox (`DRAINED=8`) — статус `ready`, `chunk_count == actual_chunks` (`4, 4, 4, 3, 7, 1, 9, 2`), `null_emb = 0`, `GLOBAL_CHUNK_MISMATCH = 0`, новая компактная шапка `[Предмет: ...]`.

### Проверки, стенд и бюджет LLM
- **Тесты `backend` (19 прогнанных сьютов — 100% PASS, включая `#1194`):** `test_w3_02_rag_v2_and_sse` (`7/7`, live и `SKIP_LIVE_DB=1`), `test_w3_01_halfvec_and_indexes` (`2/2`), `test_w2_05_applicability_and_counters` (`5/5`), `test_w2_04_synonyms_and_dedup` (`5/5`), `test_w2_03_naming_and_vision_fields` (`5/5`), `test_w2_01_schema_and_multifile` (`OK`), `test_w1_04_outbox_and_worker` (`5/5`), `test_w1_03_cache_and_quarantine` (`7/7`), `test_w1_02_pools_ml_and_injection` (`8/8`), **`test_w1_01b_cleanup_and_privacy` (`5/5`)**, `test_w0_04_async_and_sessions` (`5/5`), `test_hardening_b1` (`11/11`), `test_chunk_filters` (`OK`), `test_extractors` (`OK`), `test_security_p0` (`9/9`), `test_censorship` (`14/14`, вкл. live HTTP), `test_moderation_isolation` (`21/21`), `test_packf2_bot_parity` (`42/42`), `test_api_smoke` (`OK`).
- **Тесты `scraper`:** `test_schema_parity`, `test_no_ml_imports`, `test_w2_04_subject_normalizer` — **`11 passed in 3.99s`**.
- **Синтаксис и паритет:** `compileall` `backend=0`, `scraper=0`, `mai_common=0`; SHA-256 `censorship.py` (`8CD1E74C…`) и `subject_normalizer.py` (`D0FCBFD8…`) — `MATCH`.
- **Стенд и логи:** `docker compose ps` — **9/9 `Up`** (`backend`/`db`/`redis`/`minio` `healthy`); `GET /search/ai/stream?q=ignore+previous+instructions` → `200 text/event-stream`, `/health/ready` → `200`, `scraper /health` → `200`; логи `backend`, `worker`, `worker-bulk`, `bot`, `scraper` с `2026-12-21T07:45:40Z` — **`0`** `Traceback`/`ERROR`/`CRITICAL`.
- **Бюджет DeepSeek (`llm_budget:2026-12-21:*`):** `text_calls=311`, `vision_calls=235`, `prompt_tokens=3 782 126`, `prompt_cache_hit_tokens=3 351 680`, `completion_tokens=78 072`, `yuan=1.077902` (от новых тестов/смоука = **`0`**, ключей `live_*` нет; прирост от `307/219/1.0356736` пришёлся на фоновый `autoheal-fast` и переиндексацию 8 OCR/фото PDF в `worker-bulk`).

### Следующие шаги
- **`W3-03`**: сортировки `/library` и `/teachers`, решение по `/vote` (`AND` в `GET /search` уже выполнен в `W3-02`).
- **`W3-04`**: офлайн-оценка RAG (`golden_qa.jsonl` + `eval_rag.py`).

## 0.-59 Пакет W3-01 — `halfvec(1024)` partial HNSW (`recall@20 = 0.988`), `0` `NULL`-эмбеддингов, TOAST `search_tsv`, чистка 8 индексов и оптимизация SQL (2026-12-21)

Закрыты **`P1-13`**, **`P2-12`** (веха **`B-4.3`**). Применены **2** линейные миграции Alembic от `c2d3e4f5a607`: **`d3e4f5a6b708`** → **`e4f5a6b7c809 (head)`** (ровно **1 head**, `downgrade e4f5a6b7c809:c2d3e4f5a607 --sql` exit `0`). Образы не пересобирались (`--no-build`); `frontend/src/*` не трогался; `.env`, `.env.prod`, `*.session*` не читались и не редактировались; `docker compose down`/`-v` не выполнялся; named volumes сохранены; коммитов нет. Скрипты, миграции и тесты `W3-01` выполнили **`0`** вызовов DeepSeek (штатный фон `autoheal-fast` за ~3.5 ч: `llm_budget:2026-12-21:*` `text_calls=256`, `vision_calls=153`, `prompt_tokens=2 522 412`, `prompt_cache_hit_tokens=2 237 952`, `completion_tokens=55 213`, `yuan=0.7291072`).

### Таблица «было → стало» (размеры, качество и `EXPLAIN ANALYZE`, прогретый кэш)

| Метрика / запрос | Было (Этап 0) | Стало (`W3-01`) | Эффект |
|---|---:|---:|---:|
| `approved` чанки с `NULL`-эмбеддингом | `18 348` *(18 248 до запуска)* | **`0` (`71 716 / 71 716`)** | 100% покрытие |
| `ix_chunks_embedding` → `ix_chunks_embedding_hv` | `560 MB` *(444 MB до бэкфилла)* | **`187 MB`** | **−373 MB (`0.333×`)** |
| `document_chunks` total size | `1 217 MB` | **`1 026 MB`** | **−191 MB** |
| `recall@20` vs exact `float32` `Seq Scan` (25 стратиф. проб) | `0.904` (`min 0.0`) | **`0.988` (`min 0.85`)** | гейт `>= 0.98` PASS |
| `materials.search_tsv`: `max` / `p95` / `> 24 KB` | `544 116 B` / `22 218 B` / `123` | **`36 814 B` / `12 901 B` / `3`** | **14.8× меньше `max`** |
| `_CHUNK_SQL_WITH_SCOPE (inst=8, subj=1)` | `300.007 ms` | **`82.437 ms`** | **3.64×** |
| `_CHUNK_SQL_NO_SCOPE` | `100.031 ms` | **`10.223 ms`** | **9.78×** |
| `GET /search?q=физика` | `4.531 ms` (`hit=1 064`) | **`0.955 ms` (`hit=722`)** | **4.74×** |
| `GET /materials?q=физика` (`UNION`) | `1.579 ms` | **`0.547 ms`** | **2.89×** |
| `/tree/institutes/8/subjects` | `208.479 ms` (`hit=262 295`) | **`16.697 ms` (`hit=3 714`)** | **12.5× (70.6× меньше буферов)** |
| `/structure/institutes` | `15.639 ms` | `19.271 ms` | включает `material_applicability` (`W2-05`) |

### Проверки Gate C и состояние стенда
- `test_w3_01_halfvec_and_indexes` (live и `SKIP_LIVE_DB=1`): **2/2 OK**.
- `scraper`: полный `pytest tests -q` — **`662 passed, 1 skipped in 14.12s`** (exit `0`).
- `backend`: **23/24** сьютов PASS (после обновления мока/ассерта в `test_w1_04` и `test_w1_03` — оба **PASS**); `test_w1_01b_cleanup_and_privacy` — 4/5 OK (pre-existing false positive на `#1194` `«...пределы, производные, интегралы»`, `truncated_science_end`).
- `compileall`: `backend=0`, `scraper=0`, `mai_common=0`; SHA-256 `censorship.py` и `subject_normalizer.py` — `MATCH`.
- Стенд: **9/9 `Up`** (`backend`/`db`/`redis`/`minio` `healthy`), `0` ошибок в логах за 15 мин; RAM: `db 511.2 MiB / 768 MiB`, `backend 131.1 MiB / 1.5 GiB`, `worker 253.7 MiB / 3 GiB`, `worker-bulk 124.8 MiB / 3 GiB`, `scraper 70.39 MiB / 1.5 GiB`.
- HTTP smoke: `GET /materials?q=методичка → total=48`, `лаба → total=441`, `физика → total=152`.

### Следующие шаги
- **`W3-02`** (следующий пакет из `MASTER_AUDIT_AND_PERFECTION_PLAN.md`).
- Дополнительно по желанию: поправить false positive regex `truncated_science_end` для `#1194` (`интегралы`) в `repair_damaged_titles.py` и при возможности поднять `shm_size: 256m` у `db` в `docker-compose*.yml` (сейчас обходится `max_parallel_maintenance_workers = 0` / `VACUUM (PARALLEL 0)`).

## 0.-58 Пакет W2-05 — анти-«пылесос» И8 (`origin_*`, `study_programs`, `material_applicability`), единые счётчики `material_scope.py`, И14 и счётчики `scraper`; **Волна 2 (`W2-01` … `W2-05`) полностью закрыта** (2026-12-21)

Закрыты **`P1-17`**, **`P2-30`** (Архитектурный проект `C.1` + `C.3`; вся Волна 2 закрыта). Миграций Alembic **нет** (head остаётся **`c2d3e4f5a607`**); образы не пересобирались (`--no-build`); `frontend/src/*` не трогался; `.env`, `.env.prod` и `*.session*` не читались и не редактировались; `docker compose down`/`-v` не выполнялся; named volumes сохранены; коммитов нет. Скрипты и тесты `W2-05` выполнили **`0`** вызовов DeepSeek (во время 8-минутного этапа `bge` в `worker-bulk`/`scraper` прошёл 1 штатный фоновый цикл `autoheal-fast`: `llm_budget:2026-12-21:*` `135→160` text, `90→105` vision, `yuan 0.2876924→0.4038362`).

### Таблица тождества счётчиков `/tree == /structure == /materials` (13 институтов)

| ID | № | Тип | `origin` | `+shared` | `/tree` | `/structure` | `/materials` | Дельта |
|---:|---:|---|---:|---:|---:|---:|---:|---:|
| 1 | 1 | `institute` | 15 | 327 | **342** | **342** | **342** | **0** |
| 2 | 2 | `institute` | 17 | 357 | **374** | **374** | **374** | **0** |
| 3 | 3 | `institute` | 122 | 359 | **481** | **481** | **481** | **0** |
| 4 | 4 | `institute` | 1 | 282 | **283** | **283** | **283** | **0** |
| 5 | 5 | `institute` | 77 | 208 | **285** | **285** | **285** | **0** |
| 6 | 6 | `institute` | 3 | 382 | **385** | **385** | **385** | **0** |
| 7 | 7 | `institute` | 4 | 262 | **266** | **266** | **266** | **0** |
| 8 | 8 | `institute` | **886** *(≤892)* | 115 | **1 001** | **1 001** | **1 001** | **0** |
| 9 | 9 | `institute` | 101 | 366 | **467** | **467** | **467** | **0** |
| 10 | 10 | `institute` | 37 | 14 | **51** | **51** | **51** | **0** |
| 11 | 11 | `institute` | 0 | 260 | **260** | **260** | **260** | **0** |
| 12 | 12 | `institute` | 0 | 0 | **0** | **0** | **0** | **0** |
| 13 | 14 | `school` (ПИШ) | 0 | 304 | **304** | **304** | **304** | **0** |

### Метрики данных и Gate B
- `origin`: `1 273` обновлены (`honest_null_origin=960`, `by_group_code=124`, `by_teacher_dept=55`, `by_direct_institute_id=1 088`); `subject_teachers = 6 348`; повторный `--dry-run --stage origin` → `0`.
- `study_programs`: `281 / 333` привязаны к институтам (`И11=7`, `И12=1`, `И14=5`); `271` `EP_*` PDF разобраны в RAM (`0` записей в MinIO); `720 / 947` `study_groups.program_id`; `study_program_subjects = 7 180` (`6 183` `ep_pdf` + `997` `gst_inferred`); `scope_kind`: `university_core=86`, `multi_institute=231`, `narrow_dept=1 336`, `unknown=1`.
- `USER-bge-m3`: `333` `program_embedding`, `7 180/7 180` `annotation_embedding` (`14.3 texts/s`), `2 185` `centroid_embedding`, `material_applicability = 22 469` (`same_program=1 263`, `same_department=54`, `exact_teacher=948`, `cross_institute_similar=9 616`, `general_mai=10 588`, `0` нарушений барьера `narrow_dept`/`unknown`/`id=24`/`NULL`).
- Тесты Gate B: `test_w2_05_applicability_and_counters` **`5/5`** (live и CI), `test_qa_batch2` **`9/9`**, `test_structure_profile --live` **`6/6 + live`**, `test_moderation_isolation` **`21/21`**, `test_api_smoke` **`OK`**, `test_packf2_bot_parity` **`42/42`**, `scraper` Gate B **`12 passed`**.

### Следующие шаги
- **`W3-01`**: бэкфилл `18 348` `NULL`-эмбеддингов `document_chunks`, `halfvec(1024)` partial HNSW (`recall@20 >= 0.98`), TOAST `search_tsv` `16 000`, чистка 7 избыточных индексов и оптимизация SQL (`P1-13`, `P2-12`, веха `B-4.3`).

## 0.-57 Пакет W2-04 — слой синонимов `subject_aliases`, stdlib-нормализатор `subject_normalizer.py`, слияние дублей `subjects`, `material_phashes` 100%, SimHash-дедуп текстов и дедуп `teacher_reviews` (2026-12-21)

Закрыт **`P1-19`** (Архитектурный проект `C.2`). Миграций Alembic **нет** (head остаётся **`c2d3e4f5a607`**); образы не пересобирались (`--no-build`); `frontend/src/*` не трогался; `.env`, `.env.prod` и `*.session*` не читались и не редактировались; `docker compose down`/`-v` не выполнялся; named volumes сохранены; коммитов нет. Бюджет DeepSeek `llm_budget:2026-12-21:*`: до и после **`135 / 90 / 267166 / 106624 / 29122 / 0.2876924`** (дельта = **`0`**).

| Метрика | Было | Стало |
|---|---:|---:|
| `subjects` всего / `alnum`-дубли | `1 662` / `3` | **`1 654` / `0`** (слито `8` `auto_safe` пар; `27` спорных → `/tmp/w2_04_subjects_manual_review.json`) |
| `Линейная алгебра и аналитическая геометрия` (`id=28 ← 2`) | `id=2`: `0` GST, `133` mat; `id=28`: `235` GST, `19` mat | **`id=28`: `235` GST, `144` approved мат.** (`subject_redirects[2] = 28`) |
| `subject_aliases` / `subject_redirects` | `0` / `0` | **`1 762` / `8`** (`slang_groups_matched = 24/24`, `missing = []`, `id=24` защищён) |
| `material_phashes` (`approved` / `pending` медиа) | `202/1 158` / `0/29` | **`1 105/1 105` / `29/29`** (`missing = 0`, всего `1 187`, `985` PDF посчитано, `failed=0`) |
| Дубли `teacher_reviews` `(teacher_id, norm_text)` | `55` групп (`55` лишних) | **`0`** (`33` преподавателя с пересчитанными `reviews_count`/`reviews_hash`) |
| Точные текстовые дубли `materials` (`>= 300` симв.) | `53` группы (`53` лишних) | **`0`** (отклонены через Outbox, `outbox_pending=0`, `outbox_dead=0`, `approved=2 198`; `36` near-дублей Hamming `1..3` → `/tmp/w2_04_text_dupes_report.json`) |
| Повторный `--dry-run --stage all` (идемпотентность) | — | **`0 / 0 / 0 / 0 / 0`** |
| SHA-256 `subject_normalizer.py` / `censorship.py` | — / `MATCH` | **`MATCH` (`D0FCBFD8…`) / `MATCH` (`8CD1E74C…`)** |
| Тесты Gate A | — | `test_w2_04_synonyms_and_dedup` **`5/5`** (live и CI `SKIP_LIVE_DB=1`), `test_w1_01a_mai_common` (`5/5` + `3/3`), `test_moderation_isolation` (`21/21`), `test_api_smoke` (`OK`), `test_packf2_bot_parity` (`42/42`), `scraper` Gate A **`16 passed`** |

### Следующие шаги
- **`W2-05`**: анти-«пылесос» И8 (`origin_*`, `material_applicability`, `study_programs`), `material_scope.py` (`/tree == /structure == /materials`), И14 и счётчики `scraper` (`P1-17`, `P2-30`).

## 0.-56 Пакет W2-03 — идеальный нейминг, разводка `[Vision: ...]` и `error_message`, честный `chunk_count`, триггер `search_tsv`, лечение шапок чанков и `P3-03`; **Архитектурный проект 1 полностью закрыт** (2026-12-21)

Закрыты **`P1-15`**, **`P1-16`**, **`P2-13`**, **`P3-03`** (Архитектурный проект 1 полностью: части `A.1` и `A.2`). Применена **1** линейная аддитивная миграция Alembic **`c2d3e4f5a607_materials_naming_vision_and_tsv_trigger.py`** от `b1d2e3f4a506` (`UP1=0`, `DOWN=0`, `UP2=0`, ровно 1 head). Образы не пересобирались (`--no-build`); `.env`, `.env.prod` и `*.session*` не читались и не редактировались; `docker compose down`/`-v` не выполнялся; named volumes сохранены; коммитов нет. Стенд: **9/9 `Up`**, `db`/`redis`/`minio`/`backend` `(healthy)`, `/health/ready` **200**, `scraper` `/health` **200** (`ok: true, db: true`).

### Таблица «было → стало» (живая БД: `approved = 2 251`, `approved chunks = 71 857`)

| Метрика | Было | Стало |
|---|---:|---:|
| `[Vision:` в `materials.error_message` (`approved` / всего) | `885` / `889` | **`0` / `0`** |
| `approved` с `vision_summary` / `vision_meta` | `0` / `0` | **`894` / `894`** |
| Расхождения `materials.chunk_count != actual_chunks` | — (колонки не было) | **`0`** (`approved_zero_chunks=14`: `ocr_empty=9`, `unsupported_format=3`, `doc_legacy=2`) |
| `title` с `[Фото` / `[Скан` / `[Рукопись` / `стр.]` / `(PDF|DOCX|MD|TXT)` | `556` / `5` / `0` / `236` / `100` | **`0` / `0` / `0` / `0` / `0`** |
| `title` `< 10` симв. / битая пунктуация / `[скрыто` или `[vision:` | `140` / `0` / — | **`0` / `0` / `0`** |
| `title` с шаблонным префиксом (`Конспект`/`Документ`/`Лекции`…) | `707` | **`346`** (`renamed_vision=202`, `renamed_heuristic=425`, +3 краевых `426`/`1074`/`1157`) |
| `source_kind` (`approved`) | — | `photo=1 126` (`1 126` с `page_count`), `digital=1 079`, `scan=32` (`32`), `slides=11`, `archive=3` |
| `document_chunks` шапки `Предмет: Общее.` / `Предмет: Другое.` / пусто | `33 729` / `2 117` / `0` (`49.9%`) | **`12 176` / `0` / `0` (`16.9%`)** (пересобрано `51 962`, `0` коллизий) |
| `document_chunks` с `Документ: Конспект [Фото` / `[(Фото|Скан)` | `398` / `1 119` | **`0` / `0`** |
| `subject_id NOT IN (NULL, 24)` с пустым/`Общее`/`Другое`/`new_subject` `discipline` | `414` | **`0`** (`412` синхронизировано) |
| `subject_id = 24 ('Другое')` / `subject_id IS NULL` | `168` / `90` | **`162` / `85`** |
| Карантин `id IN (1614, 1615, 1825, 2432)` | `1614/1615/1825` `approved`, `2432` `pending` (2 чанка) | **все 4 `pending`, `chunk_count=0`, `actual_chunks=0`** |
| `teacher_reviews` битые даты (`< 1990` или `> today+1y`) | `109` (`44` будущих, `65` `< 1990`) | **`0`** (`NULL`) |
| `teachers.subjects_json` дубли (вкл. `id=231`) | `0` (у `231` `["Физика","Общая физика"]`) | **`0`** (дедуп в `sanitize_teacher_list`: `lower + strip + spaces + ё→е`) |
| `approved` медиа без Vision (`vision_meta IS NULL`) | `703` | `688` (добираются фоново под дневным лимитом) |

### Проверки и метрики

| Проверка | Результат |
|---|---|
| Alembic (`upgrade head` / `downgrade b1d2e3f4a506` → `upgrade head`) | **`c2d3e4f5a607 (head)`** (1 head); `UP1=0`, `DOWN=0`, `UP2=0` |
| Бэкфилл `backfill_w2_03_naming_and_chunks.py` | `vision-split`, `anomalies`, `titles`, `chunks` (`51 962` чанков), `reembed-sample --limit 100` (`100/100`, `166.78 s`, `0.6 chunks/sec`, без OOM); повторный `--dry-run --stage all` → **все нули (`IDEMP2_RC=0`)** |
| `test_w2_03_naming_and_vision_fields` (live / no-DB CI) | **OK (5/5), `RC=0`** / **OK (5/5, `SKIP live_db_checks`), `RC=0`** |
| Регрессия `backend` (17 сьютов) | **17/17 PASS** (`test_w2_03_naming_and_vision_fields`, `test_w2_02b_backfill_originals`, `test_w2_02a_originals_and_vision`, `test_binary_sanitizer`, `test_w2_01_schema_and_multifile`, `test_w1_01a_mai_common`, `test_w1_01b_cleanup_and_privacy` `5/5`, `test_material_naming`, `test_media_vision_gate` `16/16`, `test_worker_photo_ocr`, `test_packf_autopilot`, `test_packf2_bot_parity` `42/42`, `test_moderation_isolation` `21/21`, `test_ugc_pipeline` `13/13`, `test_ugc_layers` `8/8`, `test_ugc_api_smoke` `11/11`, `test_api_smoke`) |
| `scraper`: полный `pytest tests -q` (изолированный state, очищен) | **655 passed, 1 skipped in 14.41s**, `RC=0` (вкл. живой `test_schema_parity.py` и `test_vision_audit.py`) |
| `frontend`: `npx tsc --noEmit` / `npm run build` | **`RC=0`** / **`RC=0`** (`dist/assets/index-Bs-bDIWX.js 414.77 kB | gzip: 117.07 kB`) |
| Живой `GET /materials/1567` | `status="ready"`, `error_message=null`, `chunk_count=1`, `source_kind="scan"`, `page_count=1`, `title_source="vision"`, чистый `vision_summary` |
| SHA-256 `censorship.py` / `compileall` / `mai_common` | `8CD1E74C4F273CFFB08B9DC6070BAB561AE738CE7D4A8482F0010DD383C3CD17` (`MATCH=True`) / `BC=0`, `SC=0` / `MC_OK` |
| Логи (`--since 15m`) | `0` неожиданных ошибок (2 ожидаемых `NoSuchKey` от cleanup в `test_ugc_api_smoke`) |
| Бюджет DeepSeek `llm_budget:2026-12-21:*` | До бэкфилла: `135/87/262959/104704/28667/0.2833934`; после бэкфилла, `reembed-sample` и повторного `--dry-run`: **`135/87/262959/104704/28667/0.2833934`** (дельта **`0`**); финал после всех E2E-тестов: `135/89/265765/106240/28946/0.285933` (`+2 vision` от штатных E2E `test_ugc_pipeline`/`test_ugc_api_smoke`) |

### Следующие шаги
- **`W2-04`**: слой синонимов `subject_aliases`, `subject_normalizer.py`, слияние `34+2` дублей `subjects` и дедуп медиа/отзывов (`P1-19`, подготовительная часть `P2-09`).

## 0.-55 Подпакет W2-02b — восстановление `663` `.md`-материалов в оригинальные форматы, зачистка ложных `(PDF)`, нормализация `.md`/`.txt` и аудит бинарников; **пакет W2-02 полностью закрыт** (2026-12-21)

Закрыт **`P1-14`** и полностью завершён пакет **`W2-02`** (`W2-02a` + `W2-02b`: **`P1-14`**, **`P1-25`**, **`P2-08`**, веха **`B-2.4`**, Архитектурный проект 2). Миграций Alembic **нет** (head остаётся **`b1d2e3f4a506`**); образы не пересобирались (`--no-build`); `frontend/src/*` не трогался; `.env`, `.env.prod` и `*.session*` не читались и не редактировались; `docker compose down`/`-v` не выполнялся; том `mai_svalka_hf_cache` сохранён; коммитов нет. Рестарт: `2026-12-21T00:34:23Z` (`backend`, `worker`, `worker-bulk`, `bot`, `scraper`). Стенд: **9/9 `Up`**, `db`/`redis`/`minio`/`backend` `(healthy)`, `/health/ready` **200**, `/scraper/health` **200** (`last_error: null`).

### Таблица «было → стало» (`approved` `material_files`)

| Формат | Было (legacy) | Стало | Разбивка после W2-02b |
|---|---:|---:|---|
| **`pdf`** | `1 215` | **`1 588`** | `375` `clean` (`preview_status='ready'`, `486.14 МБ`) + `1 213` `legacy` (`1 225.69 МБ`; `-2` — штатный reject `mid=990`/`993` фоновым `AI Vision`) |
| **`docx`** | `9` | **`150`** | `141` `clean` (`155.52 МБ`) + `9` `legacy` (`0.40 МБ`) |
| **`ipynb`** | `0` | **`98`** | `98` `clean` (`59.44 МБ`) |
| **`txt`** (`text/plain`) | `0` | **`74`** | `74` `clean` (`74.63 МБ`) |
| **`tex`** | `0` | **`38`** | `38` `clean` (`0.26 МБ`) |
| **`pptx`** | `0` | **`11`** | `11` `clean` (`80.07 МБ`) |
| **`md`** (`text/markdown`) | `1 030` | **`293`** | `209` подлинных `clean` + `16` `legacy_doc_kept_as_md` `clean` (`50.49 МБ`) + `68` `legacy` (`10.20 МБ`, невосстановленные/отсеянные) |
| **`zip`** / **`doc`** | `3` / `2` | `3` / `2` | без изменений (`legacy`: `1.53 МБ` / `0.09 МБ`) |
| **ИТОГО `approved`** | **`2 259`** | **`2 257`** | **`663` апгрейда с `legacy_storage_key`** (14-дневное окно отката) |

### Проверки и метрики

| Проверка | Результат |
|---|---|
| `github_mai` (`499` восстановимых) | **`upgraded=474` (95.0%)** (`pdf=263`, `docx=72`, `ipynb=98`, `tex=38`, `pptx=3`); `no_text_layer_skipped=10`, `sanitizer_manual_review=5`, `duplicate_clean_hash=4`, `sanitizer_failed=3`, `sha_mismatch=3` |
| `telethon` (`232` восстановимых: `231` чекпоинт + `mid=1185`) | **`upgraded=189` (81.5%)** (`pdf=112`, `docx=69`, `pptx=8`; `188` чекпоинт + `mid=1185`); `sanitizer_failed=19`, `duplicate_clean_hash=11`, `sanitizer_manual_review=7`, `no_text_layer_skipped=5`, `tg_document_id_mismatch=1` |
| `text-norm` (`283` текстовых + `16` `.doc`) | **`299/299 OK`** (`txt=74`, `md=209`, `legacy_doc_marked:clean=16`, `issues=0`) |
| Этап 4 `audit-binaries` (read-only) | `total_non_md_files=1 964` (`2 184 989 959` Б); `legacy`: `pdf=1 213`, `docx=9`, `zip=3`, `doc=2`; `github_non_anonymous=8` |
| `/m/2669` и ложные `(PDF)` в `title` | **`false_pdf_exact=0`**, **`false_fmt_any=0`**; `/m/2669` → `Метрология и стандартизация`, PDF `1.28 МБ`, WebP-превью `ready`/3 стр. (`200 image/webp`) |
| Инварианты БД, Outbox и Redis | `approved_no_files=0`, `rejected_with_files=0`, `raw_left=0`, `legacy_backups=663`, `processing_cnt=0`, `outbox_events`: `done=96` (`0` активных/dead), Redis `bulk=0`/`high=0` |
| Кодировка UTF-8 без BOM / `CR=0` + SHA-256 `censorship.py` + `compileall` | `ENCODING_BAD=0` / `8CD1E74C4F273CFFB08B9DC6070BAB561AE738CE7D4A8482F0010DD383C3CD17` / `backend=0`, `scraper=0`, `mai_common=7 OK` |
| `test_w2_02b_backfill_originals` (live / no-DB CI) | **OK (4/4), `RC=0`** / **OK (4/4, `SKIP live_db_checks`), `RC=0`** |
| Регрессия `backend` (12 сьютов) | **12/12 PASS** (`test_w2_02b_backfill_originals`, `test_binary_sanitizer` `5/5`, `test_w2_02a_originals_and_vision` `4/4`, `test_w2_01_schema_and_multifile`, `test_w1_05_limits_tokens_and_prod` `5/5`, `test_w1_04_outbox_and_worker` `5/5`, `test_w1_03_cache_and_quarantine` `7/7`, `test_media_vision_gate` `16/16`, `test_moderation_isolation` `21/21`, `test_ugc_pipeline` `13/13`, `test_packf2_bot_parity` `42/42`, `test_api_smoke`) |
| `scraper`: полный `pytest tests -q` (изолированный state, очищен) | **655 passed, 1 skipped in 13.68s**, `RC=0` |
| Логи (`--since 2026-12-21T00:34:23Z`) | **0** `Traceback`/`ERROR:`/`CRITICAL:` в `backend`/`worker`/`worker-bulk`/`bot`/`scraper` |
| Бюджет DeepSeek `llm_budget:2026-12-21:*` | До волн: `59/40/118357/47488/12748/0.1266098`; финал: `109/70/219464/83840/23309/0.237244`. Рост `+50 text / +30 vision` полностью объясняется двумя штатными фоновыми циклами `autoheal-fast/vision-audit` (`02:13:27` и `02:59:21` МСК, по `25 text + 15 vision`). Дельта от `canary`, всех волн `W2-02b` и `test_w2_02b_backfill_originals` = **`0`** |

### Следующие шаги
- **`W2-03`**: идеальный нейминг, разводка `[Vision: ...]` / `error_message`, шапки чанков и медиа-бэкфилл (`P1-15`, `P1-16`, `P2-13`, `P3-03`).

## 0.-54 Подпакет W2-02a — миграция `material_files`, `BinarySanitizer`, `quarantine-raw/ → clean/`, WebP-превью, человекочитаемый `Content-Disposition`, переход новых сборов на оригиналы, классификация ошибок Vision и фикс `processing_watchdog` (2026-12-21)

Закрыты **`P1-25`**, **`P2-08`**, ядро **`P1-14`** (для всех новых поступлений) и веха **`B-2.4`**. Применена **1** линейная аддитивная миграция Alembic **`b1d2e3f4a506_material_files_sanitization_and_previews.py`** от `a5c5e8f1b605`. Все **2 285** существовавших строк `material_files` размечены как `sanitization_status = 'legacy'`. Образы не пересобирались (`--no-build`); `frontend/src/*` не трогался; массовый бэкфилл существующих 929 `.md` вынесен в `W2-02b`; `.env`, `.env.prod` и `*.session*` не читались и не редактировались; `docker compose down`/`-v` не выполнялся; том `mai_svalka_hf_cache` сохранён; коммитов нет. Рестарт: `2026-12-20T22:37:00Z` (`backend`, `worker`, `worker-bulk`, `bot`, `scraper`; повторный рестарт `worker`, `worker-bulk` в `22:39:52Z`). Стенд: **9/9 `Up`**, `db`/`redis`/`minio`/`backend` `(healthy)`, `/health/ready` **200**, `/scraper/health` (admin) **200** (`last_error: None`).

| Проверка | Результат |
|---|---|
| Alembic (`upgrade head` / `downgrade a5c5e8f1b605` → `upgrade head`) | **`b1d2e3f4a506 (head)`** (ровно 1 head); `UPGRADE_RC=0`, `DOWNGRADE_RC=0`, `REUPGRADE_RC=0` |
| Разметка `material_files.sanitization_status` | **`legacy = 2 285`** (`raw_left = 0`, 0 сломанных карточек) |
| Кодировка UTF-8 без BOM и `CR=0` + SHA-256 `censorship.py` | **OK** (`extractors.py` и `harvester.py` нормализованы в LF) / **OK** (`8CD1E74C4F273CFFB08B9DC6070BAB561AE738CE7D4A8482F0010DD383C3CD17`) |
| `compileall` (`backend`, `scraper`) + `py_compile /opt/mai_common/*.py` | `RC=0` / `RC=0` / `RC=0` (`7` файлов) |
| `test_binary_sanitizer` (live: `fitz` + `pdftotext` + `pytesseract` + WebP) | **OK (5/5), `RC=0`** (`%%EOF == 1`, `/JavaScript` и `/OpenAction` физически удалены, учёные и преподаватель сохранены, EXIF/XMP/IPTC очищены, OOXML `<m:oMath>` сохранён, Zip Bomb/XXE заблокированы, fail-closed OK) |
| `test_w2_02a_originals_and_vision` (live E2E / CI no-DB) | **OK (4/4), `RC=0`** (`quarantine-raw/ → clean/ + p1.webp + Outbox удаление raw`, `404` на карантин) / **OK (`SKIP live_db_checks`), `RC=0`** |
| Регрессия `backend` (16 сьютов) | **16/16 PASS** (`test_binary_sanitizer`, `test_w2_02a_originals_and_vision` `4/4`, `test_w2_01_schema_and_multifile`, `test_w1_05_limits_tokens_and_prod`, `test_w1_04_outbox_and_worker`, `test_w1_03_cache_and_quarantine`, `test_w1_02_pools_ml_and_injection`, `test_w0_03_infra_and_limits`, `test_extractors`, `test_queue_reliability`, `test_media_vision_gate` `16/16`, `test_ugc_pipeline` `13/13`, `test_moderation_isolation` `21/21`, `test_packf2_bot_parity` `42/42`, `test_packe_bot_live` `28/28`, `test_api_smoke`) |
| `scraper`: полный `pytest tests -q` (изолированный state, очищен) | **650 passed, 1 skipped in 12.70s**, `RC=0` (вкл. живой `test_schema_parity.py`, `test_no_ml_imports.py`, `test_w2_02a_raw_ingest_and_watchdog.py`) |
| Живой `GET /materials/files/659/download` | **`200 OK`**, `X-Content-Type-Options: nosniff`, `Content-Disposition: attachment; filename="homework 05 pillow recurs.md"; filename*=UTF-8''homework%2005%20pillow%20recurs.md` |
| Чистота БД и логи (`--since 2026-12-20T22:37:00Z`) | `w202a_left=0`, `raw_left=0`, `outbox_events`: `done=54` (`0` активных/dead); **0** `Traceback`/`ERROR:`/`CRITICAL` |
| Бюджет DeepSeek `llm_budget:2026-12-21:*` | База до тестов: `55/30/95682/40448/10374/0.1007748`; финал: `59/40/118357/47488/12748/0.1266098`; **дельта новых тестов `test_binary_sanitizer` + `test_w2_02a_originals_and_vision` (и повтора `test_media_vision_gate`): `0` по всем 6 ключам** (прочий рост — фоновые `worker-bulk`/`scraper` и 1-й прогон E2E до добавления мока Vision) |

### Поведение после пакета
- Все новые бинарные материалы от `scraper` (`.pdf`, `.docx`, `.pptx`, `.xlsx`, `.ipynb`, `.tex`) и студенческих UGC-загрузок сначала попадают в приватный `quarantine-raw/` (`sanitization_status='pending'`, `404` наружу), затем `worker` прогоняет их через `BinarySanitizer` → `clean/` + `preview/{fid}/p1..3.webp` + Outbox-удаление исходника. При отказе санитайзера файл остаётся в карантине `pending` (fail-closed) без индексации и без копирования в `clean/`.
- Публичное скачивание (`GET /materials/files/{file_id}/download` и `/materials/download/{key}`) всегда отдаёт `X-Content-Type-Options: nosniff` и человекочитаемый RFC 6266 `Content-Disposition` без сырого имени файла для `anonymous-source`; `GET /materials/{mid}/files/{fid}/preview/{page}` отдаёт `image/webp` строго для `approved` + очищенных файлов.
- Ошибки Vision классифицируются (`quota_exhausted`/`transient`/`disabled`/`bad_json`/`no_images`), `transient` уходит в Celery retry, шумный OCR при сбое Vision не попадает в `document_chunks`. `processing_watchdog` (`limit=50`) не сжигает `heal_retry_count` при ошибке `_post_reprocess`.

### Следующие шаги
- **`W2-02b`**: массовое восстановление существующих ~660 богатых бинарников из 929 `.md` (через `BinarySanitizer` + `quarantine-raw/ → clean/` + WebP-превью + `legacy_storage_key` для 14-дневного отката).

## 0.-53 Пакет W2-01 — миграции `M1–M3`, `document_chunks.{file_id, chunk_index, page_number, section_heading}`, 16 FK-индексов, `CHECK`/каскады и фикс многофайловой индексации (2026-12-21)

Закрыты **`P1-07`** и **`P1-12`** (веха **`B-2.3`** по многофайловости и схема **`B-4.2`**). Применена линейная аддитивная цепочка из 5 миграций Alembic от `f3a8c1d7e2b9`: **`a1c1e4f7b201` (`M1`) → `a2c2e5f8b302` (`M2`) → `a3c3e6f9b403` (`M3`) → `a4c4e7f0b504` (`chunks_file_id_and_meta`) → `a5c5e8f1b605` (`fk_indexes_and_cascades`, head)**. Legacy-колонки не удалялись и не переименовывались; образы не пересобирались (`--no-build`); `frontend/src/*` не трогался; бэкфиллы `material_applicability`/`study_programs`/`subject_aliases` и `BinarySanitizer` не запускались; `.env`, `.env.prod` и `*.session*` не читались и не редактировались; `docker compose down`/`-v` не выполнялся; том `mai_svalka_hf_cache` сохранён; коммитов нет. Рестарт: `2026-12-20T22:18:04Z` (`backend`, `worker`, `worker-bulk`; ранее `bot`, `scraper` в `22:17:19Z`). Стенд: **9/9 `Up`**, `db`/`redis`/`minio`/`backend` `(healthy)`, `/health/ready` **200**, `/scraper/health` **200** (`last_error: null`).

| Проверка | Результат |
|---|---|
| Alembic (`upgrade head` / `downgrade f3a8c1d7e2b9` → `upgrade head`) | **`a5c5e8f1b605 (head)`** (ровно 1 head); `UPGRADE_RC=0`, `DOWNGRADE_RC=0`, `REUPGRADE_RC=0` (повторный `M1` очистил `0` строк) |
| Очистка `materials.course` и `CHECK`-ограничения | Сброшены `[(222, 2024), (1447, 301116)]` → `NULL`; `bad_course_count=0`; `ck_materials_course` / `ck_materials_semester` / `ck_mat_app_scope_target` / `uq_mat_app_target_kind` (`NULLS NOT DISTINCT`) подтверждены вживую |
| Бэкфилл `document_chunks.file_id` и `chunk_index` | `2 256` материалов, **`71 884`** строки обновлены; `chunks_null_file_id=0` |
| FK-индексы и политики `anonymous_users` | **`57/57`** FK схемы `public` имеют валидный ведущий индекс (`unindexed_fks=0`); `no_action_anon_fks=0` (`SET NULL` на 3 nullable, `CASCADE` на `votes.token_hash`) |
| `EXPLAIN` (4 ключевых индекса при `enable_seqscan=off`) | Подтверждён выбор `ix_subject_aliases_norm_trgm`, `ix_mat_app_inst_score`, `ix_sps_embed_hnsw`, `ix_chunks_file_chunk` |
| UTF-8 без BOM и `CR=0` (20 файлов) + SHA-256 `censorship.py` | **OK** (`BAD=0`, `scraper/scraper/pipeline/materials.py` нормализован в LF) / **OK** (`8CD1E74C4F273CFFB08B9DC6070BAB561AE738CE7D4A8482F0010DD383C3CD17`) |
| `compileall` (`backend`, `scraper`) + `py_compile /opt/mai_common/*.py` | `RC=0` / `RC=0` / `RC=0` (7 файлов) |
| `test_w2_01_schema_and_multifile` (live / CI no-DB) | **OK (5/5), `RC=0`** / **OK (`SKIP live_db_checks`), `RC=0`** |
| Регрессия `backend` (16 сьютов) | **16/16 PASS** (`test_w2_01_schema_and_multifile`, `test_w1_05_limits_tokens_and_prod`, `test_w1_04_outbox_and_worker`, `test_w1_03_cache_and_quarantine`, `test_w1_02_pools_ml_and_injection`, `test_w1_01a_mai_common`, `test_w1_01b_cleanup_and_privacy`, `test_queue_reliability`, `test_media_vision_gate`, `test_worker_llm`, `test_worker_photo_ocr`, `test_ugc_pipeline` `13/13` на повторе, `test_moderation_isolation`, `test_prod_architecture`, `test_structure_profile`, `test_api_smoke`) |
| `scraper`: полный `pytest tests -q` (изолированный state/lock, очищен) | **647 passed, 1 skipped in 15.69s**, `RC=0` (вкл. живой `test_schema_parity.py` с `HalfVec(1024)` и `test_no_ml_imports.py`) |
| Чистота БД и логи (`--since 2026-12-20T22:18:04Z`) | `w201_left=0`, `ugc_smoke_left=0`, `outbox_events`: `done=31` (`0` активных/dead); **0** `Traceback`/`ERROR`/`CRITICAL` во всех 5 сервисах |
| Бюджет DeepSeek `llm_budget:2026-12-21:*` | До/после `test_w2_01_schema_and_multifile`: **`0` дельта по всем 6 ключам** (`text=29, vision=19, prompt=59705, cache_hit=22400, completion=6232, yuan=0.064473`); после всей регрессии и повтора `test_ugc_pipeline`: `text=30, vision=21, prompt=62961, cache_hit=24832, completion=6578, yuan=0.0669242` |

### Поведение после пакета
- В БД развёрнута целевая схема для Волны 2 (`origin_*`, `centroid_embedding halfvec(1024)`, `material_applicability`, `study_program_subjects`, `subject_aliases`, `subject_redirects`, `subject_teachers`, `document_chunks.{file_id, chunk_index, page_number, section_heading}`, `CHECK`-ограничения, 57/57 индексированных FK и корректные каскады `anonymous_users`).
- Входная нормализация `normalize_course` (`1..6`) / `normalize_semester` (`1..12`) из `shared/mai_common/naming_core.py` защищает все точки записи материалов от `CheckViolation`.
- `backend/app/worker.py` удаляет и вставляет чанки строго по `(material_id, file_id)` (с `chunk_index` и `page_number` из маркеров `--- Страница N ---`), агрегирует `materials.content_text` и `search_tsv` по всем файлам материала и не затирает их при обработке неиндексируемых файлов (`.doc`/`.zip`/пустой OCR).

### Следующие шаги
- **`W2-02`**: `BinarySanitizer`, `quarantine-raw/`, человекочитаемый `Content-Disposition` и восстановление `.md` в оригинальные форматы (`P1-14`, `P1-25`, `P2-08`).

## 0.-52 Пакет W1-05 — атомарные Redis Lua Rate Limiting и LLM-бюджет, общий circuit-breaker, Redis `maxmemory`, HMAC `anon_token`, разделение `BOT_INGEST_TOKEN`, least-privilege прод, атомарный `votes.py` и `backup.sh`/`restore.sh`; **Волна 1 (`W1-01` … `W1-05`) полностью закрыта** (2026-12-21)

Закрыты **`P1-02`**, **`P1-26`**, **`P1-36`**, **`P2-10`**, **`P2-11`**, **`P2-17`**, **`P2-19`**, **`P3-04`** (вехи **`B-3.1`**, **`B-3.2`**). Миграций Alembic **нет** (head остаётся **`f3a8c1d7e2b9`**); образы не пересобирались (`--no-build`); `frontend/src/*` не трогался; `.env`, `.env.prod` и `*.session*` не читались и не редактировались; `docker compose down`/`-v` не выполнялся; том `mai_svalka_hf_cache` сохранён; коммитов нет. `docker compose up -d --no-build redis backend worker worker-bulk bot scraper` (`2026-12-20T21:43:10Z` + финальные рестарты до `21:45:38Z`). Стенд: **9/9 `Up`**, `db`/`redis`/`minio`/`backend` `(healthy)`, `/health/ready` **200**, `/scraper/health` **200** (`last_error: null`).

| Проверка | Результат |
|---|---|
| Redis `CONFIG GET maxmemory` / `maxmemory-policy` | **`201326592`** (192 MiB; было `0`) / **`volatile-lru`** (было `noeviction`) |
| `docker compose config -q` (dev) / `prod` (`--no-env-resolution -q`, врем. env удалён) | `RC=0` / `RC=0` (`.env.prod` в корне = `False`) |
| Least-privilege `docker-compose.prod.yml` | `env_file:` отсутствует у 5 app-сервисов; ключи: `backend=82`, `bot=21`, `worker=41`, `worker-bulk=41`, `scraper=60`; **`0` утечек секретов** |
| UTF-8 без BOM и `CR=0` (32 файла кода/конфигов/тестов) | **OK** (`ENCODING_BAD=0`) |
| SHA-256 обёрток `censorship.py` (`backend` == `scraper`) | **OK** (`8CD1E74C4F273CFFB08B9DC6070BAB561AE738CE7D4A8482F0010DD383C3CD17`) |
| `compileall` (`backend`, `scraper`) + `py_compile /opt/mai_common/*.py` + `bash -n scripts/{backup,restore}.sh` | `RC=0` / `RC=0` / `RC=0` (7 файлов) / `RC=0` |
| Синтетический прогон `backup.sh` / `restore.sh` (`/tmp/w1_05_backup_test`, очищен) | `VERIFY_OK_RC=0`, `INJECTED_STATE_BLOCKED=OK`, `UNENCRYPTED_ENV_BLOCKED=OK`, `BUCKET_INJECTION_BLOCKED=OK`, `SYNTH_RC=0` |
| `test_w1_05_limits_tokens_and_prod` (live / CI no-DB/no-Redis) | **OK (5/5), `RC=0`** / **OK (5/5), `RC=0`** |
| `test_w1_04_outbox_and_worker` / `test_w1_03_cache_and_quarantine` / `test_w1_02_pools_ml_and_injection` | **OK (5/5)** / **OK (7/7)** / **OK (8/8)** |
| `test_w1_01a_mai_common` / `test_w1_01b_cleanup_and_privacy` / `test_w0_05_ssrf_and_backup` | **OK (5/5)** / **OK (5/5)** / **OK (4/4)** |
| `test_w0_04_async_and_sessions` / `test_w0_03_infra_and_limits` / `test_deepseek_policy` / `test_llm_fallback` | **OK (5/5, `med=6.02ms p95=11.14ms`)** / **OK (5/5)** / **OK (10/10)** / **OK (22/22)** |
| `test_hardening_b1` / `test_security_p0` / `test_queue_reliability` / `test_ugc_pipeline` / `test_ugc_layers` | **OK (11/11)** / **OK (9/9)** / **OK (6/6)** / **OK (13/13)** / **OK (8/8)** |
| `test_packf2_bot_parity` / `test_packe_bot_live` / `test_bot_routing` / `test_api_smoke` | **OK (42/42)** / **OK (28/28)** / **OK (25/25)** / **OK** |
| `scraper`: полный `pytest tests -q` (изолированный `SCRAPER_STATE_DIR` + `SCRAPER_OVERNIGHT_LOCK`, очищен) | **647 passed, 1 skipped in 13.58s**, `RC=0` |
| Логи (`--since 2026-12-20T21:46:00Z`) | **0** `Traceback`/`ERROR`/`CRITICAL` во всех 5 сервисах (`backend`, `worker`, `worker-bulk`, `bot`, `scraper`) |
| Бюджет DeepSeek `llm_budget:2026-12-21:*` | До/после пересоздания `redis`: `text=25→25, vision=14→14, yuan=0.0480664→0.0510378` (RDB сохранён); после всех 20 регрессий: `text=29, vision=18, prompt=57545, cache_hit=22016, completion=6044, yuan=0.0619066`; одиночный прогон `test_w1_05_limits_tokens_and_prod`: **0 дельта по всем 6 ключам**, `live_*` отсутствуют, **0** упоминаний DeepSeek в логах `backend` |

### Поведение после пакета
- Все лимитеры (`RateLimiter`, `MinuteRateLimiter`, `SlidingWindowLimiter`) работают через атомарные Redis Lua-скрипты (отказ не сжигает квоту, `retry_after` по `TTL`); in-memory fallback (`rate_limit.py`, `ugc_limits.py`, `throttle.py`) ограничен `OrderedDict` + eviction (`max_entries=10_000`). Redis ограничен `192mb` / `volatile-lru` (очереди Celery без TTL не вытесняются).
- Бюджет LLM (`backend/app/llm_budget.py`, `scraper/scraper/ai/budget.py`) работает через общие Lua-скрипты `RESERVE_CALL_LUA` / `INCR_METRICS_LUA` в `shared/mai_common/llm_budget_core.py`, JSON-fallback защищён `fcntl.flock` + `os.replace` и пишет `WARNING`. Circuit-breaker DeepSeek общий в Redis (`llm_cb:deepseek:until`, подключён к `deepseek_vision_sync()`); живой `/search/ai` пишется в `llm_budget:{date}:live_*` и не блокируется фоновым стоп-краном.
- TG-идентификация (`backend/app/services/tg_identity.py`) переведена на HMAC-SHA256 с прозрачной миграцией старых записей при валидном `X-Bot-Token` + `X-TG-User-Id`; `require_bot_token` fail-closed при `ALLOW_BOT_TOKEN_FALLBACK=false` (`503`/`403`); в `docker-compose.prod.yml` убран общий `env_file: .env.prod` у 5 app-сервисов; `bot.py` поддерживает `TG_ADMIN_USER_IDS` и передаёт `X-Forwarded-For` (`user_pseudo_ip`) + `X-Bot-Token` во все HTTP-пути.
- `POST /materials/{mid}/vote` валидирует `Literal[-1, 0, 1]`, проверяет `vote_rate_limiter` до записи и обновляет голос/счёт атомарно (`FOR UPDATE` + `ON CONFLICT DO UPDATE`/`DELETE` + SQL `UPDATE ... RETURNING score` без касания `updated_at`). `FORWARDED_ALLOW_IPS` в prod без `'*'`; `crawler.py` блокирует `verify_ssl=false` без `SCRAPER_ALLOW_INSECURE_TLS=true`.
- `scripts/backup.sh` и `scripts/restore.sh` используют потоковый `mc mirror` без ×3 пика `/tmp` в контейнере `minio`, опционально включают stateful-тома/каталоги (`BACKUP_INCLUDE_STATE=1`, `--skip-state`), требуют шифрования для `BACKUP_INCLUDE_ENV=1` и проверяют точное совпадение `state/` с `SHA256SUMS`.

### Итог Волны 1 и следующие шаги
- **Волна 1 (`W1-01a`, `W1-01b`, `W1-02`, `W1-03`, `W1-04`, `W1-05`) полностью закрыта.**
- Следующий шаг — переход к **Волне 2 (`W2-01`)** по `docs/MASTER_AUDIT_AND_PERFECTION_PLAN.md`.

## 0.-51 Пакет W1-04 — Transactional Outbox (`outbox_events`), надёжный Celery (лок / ретраи / bulk-INSERT) и атомарная граница БД ↔ MinIO (2026-12-20)

Закрыты **`P1-04`**, **`P1-06`**, **`P2-07`** (вехи **`B-2.1`**, **`B-2.2`** и часть **`B-2.3`** без `document_chunks.file_id` — относится к `W2-01`). Выполнена **1** линейная аддитивная миграция Alembic **`f3a8c1d7e2b9_outbox_events.py`** (от `e9a4b6c2f1d3`); образы не пересобирались (`--no-build`); 10-й сервис не добавлялся; `frontend/src/*` не трогался; `.env`, `.env.prod` и `*.session*` не читались и не редактировались; `docker compose down`/`-v` не выполнялся; том `mai_svalka_hf_cache` сохранён; коммитов нет. `docker compose restart backend worker worker-bulk bot scraper` (`RESTART_TS=2026-12-20T20:59:27Z`). Стенд: **9/9 `Up`**, `db`/`redis`/`minio`/`backend` `(healthy)`, `/health/ready` **200**, `/scraper/health` **200** (`last_error: null`).

| Проверка | Результат |
|---|---|
| Alembic (`current` / `heads` / `downgrade -1` → `upgrade head`) | **`f3a8c1d7e2b9 (head)`** (ровно 1 head); `e9a4b6c2f1d3 → f3a8c1d7e2b9`; `\d outbox_events`: 12 колонок, 3 `CHECK`, `ix_outbox_events_active_due`, `uq_outbox_events_active_dedup` |
| `compileall` (`backend`, `scraper`) + `py_compile /opt/mai_common/*.py` | `rc=0` / `rc=0` / `rc=0` (7 файлов) |
| SHA-256 обёрток `censorship.py` (`backend` == `scraper`) | **OK** (`8CD1E74C4F273CFFB08B9DC6070BAB561AE738CE7D4A8482F0010DD383C3CD17`) |
| `test_w1_04_outbox_and_worker` (live / CI no-DB) | **OK (5/5), `RC=0`** / **OK (5/5, `SKIP live_outbox_e2e_failures_dlq_and_dedup`), `RC=0`** |
| `test_queue_reliability` / `test_w1_03_cache_and_quarantine` / `test_w1_02_pools_ml_and_injection` | **OK (6/6)** / **OK (7/7)** / **OK (8/8)** |
| `test_w1_01a_mai_common` / `test_w1_01b_cleanup_and_privacy` / `test_w0_04_async_and_sessions` | **OK (5/5)** / **OK (5/5)** / **OK (5/5)** |
| `test_w0_03_infra_and_limits` / `test_w0_01_pii_and_moderation` / `test_ugc_pipeline` / `test_ugc_api_smoke` | **OK (5/5)** / **OK (18/18)** / **OK (13/13)** / **OK (11/11)** |
| `test_moderation_isolation` / `test_media_vision_gate` / `test_censorship` / `test_phase10_fixes` | **OK (21/21)** / **OK (16/16)** / **OK (14/14)** / **OK (9/9)** |
| `test_worker_llm` / `test_reports` / `test_packf_autopilot` / `test_packf2_bot_parity` / `test_packe_bot_live` / `test_api_smoke` | **OK (6/6)** / **OK (27/27)** / **OK (8/8)** / **OK (42/42)** / **OK (28/28)** / **OK** |
| `scraper`: полный `pytest tests -q` (включая `tests/test_schema_parity.py` против живой БД) | **644 passed, 1 skipped in 13.22s**, `rc=0` |
| CLI `python -m app.worker_relay --once` | `{'claimed': 0, 'done': 0, 'retried': 0, 'dead': 0}`, `RC=0` |
| Чистота `outbox_events` и БД | `done=8` (от штатных прогонов `test_ugc_pipeline`, `test_ugc_api_smoke`, `test_packe_bot_live`, в т.ч. `moderation_reject` и `ugc_audit_reject`), **`0` `pending`/`claimed`/`dead`**, `test_materials_left=0` |
| Логи (`--since 2026-12-20T20:59:27Z`) | **0** `Traceback`/`ERROR`/`CRITICAL` в `backend`/`worker`/`worker-bulk`/`bot`/`scraper` (совпадение в `worker`/`worker-bulk` — только штатный `_warn_or_raise_security_error` Celery) |
| Бюджет DeepSeek (база → финал) | `2026-12-20`: `text=318→350, vision=236→253, yuan=0.7005714→0.7660514` (фоновый `scraper`/`worker-bulk` и штатные E2E-тесты); `2026-12-21` (после полуночи МСК): `text=0, vision=1, yuan=0.0008212` (1 штатный Vision от E2E `test_ugc_pipeline`); новые тесты `W1-04` / `queue_reliability`: **0** вызовов DeepSeek |

### Поведение после пакета
- Все операции постановки индексации (`materials_service.create_material_record`, `routers/materials.reprocess_material`, `routers/ingest.reprocess_internal_material`, `seeds/sanitize_anonymous_materials.reindex`) и удаления объектов MinIO (`moderation.reject_material`, `reports_service.delete_material_files`, `worker._reject_ugc_material`, `worker._reject_non_educational`) записывают события в `outbox_events` **внутри** той же транзакции БД (с последующим best-effort drain).
- Фоновый `outbox_relay_loop()` работает в `FastAPI lifespan` (0 лишних контейнеров, трёхфазный `FOR UPDATE SKIP LOCKED` без удержания транзакции во время I/O к Redis/MinIO, fail-fast Celery `connection_for_write`, экспоненциальный backoff до 300 с, DLQ `dead` при 8 попытках, периодическая очистка старых `done`).
- `ugc_pipeline` передаёт `phash_value` в `create_material_record` (единая транзакция `Material` + `MaterialFile` + `MaterialPhash` + `OutboxEvent`); сбой MinIO при `saved==0` без дублей возвращает HTTP `503` (не `material_id=0`); откат `commit()` запускает компенсирующее `stage_orphan_deletions_best_effort(saved_keys)`.
- В `worker.py` действуют Redis-лок `lock:index_material:{id}` (Lua-снятие по токену, fallback на PG lock) + `pg_advisory_xact_lock(:material_id)`, авто-ретраи транзиентных сбоев (`max_retries=3`, `15/30/60s`) и батчевая вставка `document_chunks` (`executemany` по 16 и 200 строк).
- В `backend/app/models.py` отражён существующий индекс `uq_document_chunks_material_content_md5`.

### Следующие шаги
- **`W1-05`** (финальный пакет Волны 1 по `docs/MASTER_AUDIT_AND_PERFECTION_PLAN.md`: атомарный Rate Limiting, бюджет LLM, Redis `maxmemory`, `BOT_INGEST_TOKEN` и `anon_token` HMAC).

## 0.-50 Пакет W1-03 — кэш `/search/ai` v6 (отвязка от `views`/`downloads`, 0 SQL, singleflight) и карантин дедупа/профиля/поисковых ручек (2026-12-20)

Закрыты **`P2-16`**, **`P3-05`** и базовая веха **`B-4.4`** (без опционального семантического векторного кэша). Миграций **нет**; образы не пересобирались (`--no-build`); `frontend/src/*` не трогался; `.env`, `.env.prod` и `*.session*` не читались и не редактировались; `docker compose down`/`-v` не выполнялся; том `mai_svalka_hf_cache` сохранён; коммитов нет. `docker compose restart backend worker worker-bulk bot scraper` (`RESTART_TS=2026-12-20T20:39:35Z`). Стенд: **9/9 `Up`**, `db`/`redis`/`minio`/`backend` `(healthy)`, `/health/ready` **200** (`last_provider: "deepseek"`, `cooldown: 0.0`), `/scraper/health` **200** (`last_error: null`).

| Проверка | Результат |
|---|---|
| UTF-8 без BOM и `CR=0` (все новые/изменённые файлы) | **OK** (`CR=0`, `BOM=False`) |
| SHA-256 обёрток `censorship.py` (`backend` == `scraper`) | **OK** (`8CD1E74C4F273CFFB08B9DC6070BAB561AE738CE7D4A8482F0010DD383C3CD17`) |
| `compileall` (`app tests`, `scraper tests`) + `py_compile /opt/mai_common/*.py` (`cfile='/tmp/_chk.pyc'`) | `rc=0` / `rc=0` / `rc=0` |
| Живой аудит БД: 0 FP цензуры и `teachers.reviews_count` | `2 160` преподавателей → **0 FP**; `1 662` предметов → **0 FP**; `reviews_count_mismatch=0` (SQL-апдейт не потребовался) |
| `B-4.4`: cache-hit / singleflight / отвязка от `views` и `downloads` | cache-hit: **`0 SQL`** и **0** ML; singleflight: **`10 → 1`** вызов LLM; `GET /materials/{id}` (`views=1`) и `_increment_downloads` (`downloads=1`) не меняют `updated_at` и сохраняют кэш `/search/ai`; `bump_ai_cache_epoch()` инвалидирует мгновенно |
| `test_w1_03_cache_and_quarantine` (live / CI no-DB) | **OK (7/7), `RC=0`** / **OK (7/7, `SKIP live_db_checks`), `RC=0`** |
| `test_w1_02_pools_ml_and_injection` / `test_llm_fallback` / `test_deepseek_policy` | **OK (8/8)** / **OK (22/22)** / **OK (10/10)** |
| `test_packf2_bot_parity` / `test_packe_redteam` | **OK (42/42)** / **OK (9/9)** (после фикса `reasoning_effort="none"` в `extract_search_keywords` и очистки `dbl16` в `test_packf2_bot_parity`) |
| `test_w1_01a_mai_common` / `test_w1_01b_cleanup_and_privacy` / `test_w0_04_async_and_sessions` | **OK (5/5)** / **OK (5/5)** / **OK (5/5)** (`20/20=200 max_in_llm=20`) |
| `test_ugc_pipeline` / `test_ugc_api_smoke` / `test_ugc_layers` / `test_reports` | **OK (13/13)** / **OK (11/11)** / **OK (8/8)** / **OK (27/27)** |
| `test_moderation_isolation` / `test_censorship` / `test_w0_02a_censorship_gates` / `test_hardening_b1` | **OK (21/21)** / **OK (14/14)** / **OK (8/8)** / **OK (11/11)** |
| `test_packg_og` / `test_packe_bot_live` / `test_bot_routing` / `test_structure_profile` / `test_api_smoke` | **OK (2/2)** / **OK (28/28)** / **OK (25/25)** / **OK (6/6)** / **OK** |
| `scraper`: полный `pytest tests -q` (изолированный state, очищен) | **644 passed, 1 skipped in 13.37s**, `rc=0` |
| Чистота БД и Redis после прогонов | `materials=0, teachers=0, threads=0, reviews_count_mismatch=0`, `RL_REVIEW_TOK_DBL: []`, активный ключ кэша `ai_answer:v6:*` (`lib2259`, только `approved`), `ai_cache:v6:epoch='23'` |
| Логи (`--since 2026-12-20T20:39:35Z`) | **0** `Traceback`/`ERROR`/`CRITICAL`/`DeepSeek вернул пустой ответ`/`Event loop is closed` в `backend`/`worker-bulk`/`bot`/`scraper`; 1 ожидаемый `S3Error: NoSuchKey` в `worker-1` для удалённого самим `test_packe_redteam` материала `3290` (`materials=0`) |
| Бюджет DeepSeek `llm_budget:2026-12-20:*` | `text_calls=318, vision_calls=236, prompt_tokens=623429, prompt_cache_hit_tokens=247424, completion_tokens=74956, yuan=0.7005714`; дельта за `test_w1_03_cache_and_quarantine` и `test_packe_redteam` — **0** |

### Поведение после пакета
- `/search/ai` работает на кэше `v6` (`backend/app/services/ai_cache.py`): нормализованный ключ `ai_answer:v6:*`, версия библиотеки считается строго по `status='ready' AND moderation_status='approved'`, пара версий (`ai_cache:v6:db_versions`, TTL `120` с) и `ai_cache:v6:epoch` читаются за 1 `MGET`, профиль студента кэшируется в `ai_cache:v6:prof:{token_hash[:24]}` (TTL `300` с; без cookie — `:p0`, 0 БД/Redis), cache-hit выполняется при **0 SQL** и без ML, cache-miss коалесцируется `run_singleflight`.
- Просмотры и скачивания в `routers/materials.py` не обновляют `materials.updated_at`; реальные мутации публичного контента вызывают `bump_ai_cache_epoch()` / `_sync`, а `PUT/DELETE /me/profile` сбрасывают `ai_cache:v6:prof:*`.
- Публичная дедупликация (`ugc_dedup.py`, `materials_service.py`, `ugc_pipeline.py`) и `_triage_duplicate` изолируют `pending`/`rejected` (скрытый `pending`-дубль по `file_hash` → `409 duplicate_pending` без утечки ID).
- `guard_search_query` защищает `GET /search`, `/materials`, `/autocomplete` (`{"items": []}`), `/teachers`, `/directory/teachers` (`200 OK` пусто, 0 SQL); `POST /reports` валидирует `description` (`422` до БД/MinIO) и санитизирует `page_url`/`client_meta`; 4 текстовых FSM-хендлера поиска в `bot_routers/{library,teachers,tree,cabinet}.py` блокируют запрещённый ввод до HTTP; `maintenance.py` оборачивает жалобу в `<untrusted_report>`.
- `GET/PUT /me/profile`, `GET /og/teachers/{id}`, `POST /teachers/{id}/reviews`, `GET /teachers/{id}` и `scraper/scraper/repository.py` учитывают строго `moderation_status='approved'`.
- В `rag_prompts.py`/`llm_client.py` `extract_search_keywords` вызывает DeepSeek с `reasoning_effort="none"` (`max_tokens=64`), исключая пустые ответы и ложный 30-секундный circuit-breaker.

### Следующие шаги
- **`W1-04`** (следующий пакет Волны 1 по `docs/MASTER_AUDIT_AND_PERFECTION_PLAN.md`).

## 0.-49 Пакет W1-02 — единые пулы PG/Redis/MinIO/HTTP, `FastAPI lifespan`, ленивые ML-модули и защита от prompt injection (2026-12-20)

Закрыты **`P1-05`**, **`P1-09`**, **`P1-22`**, **`P2-05`**, **`P2-06`**, **`P3-02`** (вехи **`B-0.5`**, **`B-0.6`**, **`B-1.1`**, **`B-1.2`**). Миграций **нет**; образы не пересобирались (`--no-build`); `frontend/src/*` не трогался; `.env`, `.env.prod` и `*.session*` не читались и не редактировались; `docker compose down`/`-v` не выполнялся; том `mai_svalka_hf_cache` сохранён; коммитов нет. `docker compose restart backend worker worker-bulk bot scraper` (`RESTART_TS=2026-12-20T20:10:05Z`). Стенд: **9/9 `Up`**, `db`/`redis`/`minio`/`backend` `(healthy)`, `/health/ready` **200**, `/openapi.json` **200** (`title="MAI Student Dump API"`), `/scraper/health` **200** (`last_error: None`).

| Проверка | Результат |
|---|---|
| UTF-8 без BOM и `CR=0` (все новые/изменённые файлы кода, конфигов, тестов и доков) | **OK** (`BAD=0`; 9 старых CRLF-файлов нормализованы в LF) |
| SHA-256 обёрток `censorship.py` (`backend` == `scraper`) | **OK** (`8CD1E74C…3CD17`) |
| `compileall` (`app tests`, `scraper tests`) + `py_compile` `/opt/mai_common/*.py` (`cfile=/tmp/_chk.pyc`) | `rc=0` / `rc=0` / `rc=0` |
| RAM до → после рестарта (`worker` / `worker-bulk` / `backend`) | `worker`: `487.4 → 99.12 MiB` (после тестов `126.4 MiB`); `worker-bulk`: `487.3 → 224.2 MiB` (после `USER-bge-m3`+OCR `539.5 MiB`); `backend`: `508.4 → 112.8 MiB` (после тестов `173.3 MiB`); **`CrossEncoder` в воркерах: 0 загрузок** |
| `test_w1_02_pools_ml_and_injection` (живая БД / CI no-DB) | **OK (8/8)** (`pg_sleep(20)` отменён за **`15.00s`**) / **OK (8/8, `SKIP live_pg_statement_timeout`)** |
| `test_w1_01a_mai_common` / `test_w1_01b_cleanup_and_privacy` / `test_w0_01_pii_and_moderation` | **OK (5/5)** / **OK (5/5)** / **OK (18/18)** |
| `test_w0_04_async_and_sessions` / `test_w0_03_infra_and_limits` / `test_w0_05_ssrf_and_backup` | **OK (5/5)** (`20/20=200`, `med=6.00ms`, `max=8.76ms`, `95 MiB med=5.27ms p95=27.70ms`) / **OK (5/5)** / **OK (4/4)** |
| `test_deepseek_policy` / `test_llm_fallback` / `test_worker_llm` / `test_media_vision_gate` | **OK (10/10)** / **OK (22/22)** / **OK (6/6)** / **OK (16/16)** |
| `test_queue_reliability` / `test_hardening_b1` / `test_packf_autopilot` / `test_packh_autopilot_all_types` | **OK (5/5)** / **OK (11/11)** / **OK (8/8)** / **OK (4/4)** |
| `test_packf2_bot_parity` / `test_packe_bot_live` / `test_bot_routing` / `test_api_smoke` | **OK (42/42)** / **OK (28/28)** / **OK (25/25)** / **OK** |
| `test_structure_profile` / `test_phase10_fixes` / `test_censorship` / `test_w0_02a_censorship_gates` | **OK (6/6)** / **OK (9/9)** / **OK (14/14)** / **OK (8/8)** |
| `scraper`: полный `pytest tests -q` (изолированный state, очищен) | **643 passed, 1 skipped in 13.08s**, `rc=0` |
| Логи `backend`/`worker`/`worker-bulk`/`bot`/`scraper` (`--since 2026-12-20T20:10:05Z`) | **0** `ResourceWarning`/`Event loop is closed`/`DiTy/cross-encoder`; 1 ожидаемый `S3Error: NoSuchKey` для удалённого самим `test_packe_bot_live` временного материала `3251` (`count(*) = 0`) |
| Бюджет DeepSeek `llm_budget:2026-12-20:*` | Новые тесты `W1-02`: **0** вызовов; старт сессии: `text=282, vision=215, yuan=0.62606` → до тестов `text=307, vision=229, yuan=0.6805592` (фоновый `worker-bulk`/`scraper`) → до `test_w0_02a`: `text=311, vision=230, yuan=0.6861292` → после `test_w0_02a`: `text=313, vision=230, yuan=0.687856` (+2 штатных вызова E2E UGC-теста) |

### Поведение после пакета
- Все вызовы `from_url(` в `backend/app/` сведены в единый `redis_client.py` (loop-aware async + sync, таймауты `1.5s/2.0s`, `health_check_interval=30`); `llm_budget.py` читает через `mget` и пишет через `pipeline(transaction=True)` за 1 RTT.
- HTTP-вызовы DeepSeek, `scraper/health`, `discovery_autopilot` (с SSRF IP-pinning, `follow_redirects=False`, `tls_ca.verify_value(None)`) и бота переведены на `http_clients.py` с keep-alive; `storage.py` использует `threading.Lock()`, `MINIO_SECURE`, `urllib3.PoolManager(maxsize=32)`, `close()` и логирует сбои `remove()`.
- `ai_service.py` разделён на ленивые `ml_embed.py` (`deepvk/USER-bge-m3`, `ml-infer` executor=2), `ml_rerank.py` (`DiTy/cross-encoder-russian-msmarco`) и чистый `rag_prompts.py` (0 ML-импортов); `worker` и `worker-bulk` не импортируют `ml_rerank`.
- `vision.py` (fail-closed `parse_vision_json` + запрет команд с изображения), `ugc_audit.py` (`<untrusted_ugc>` + `educational is True`) и `rag_prompts.py` (статический `system`, изоляция досье/профиля/чанка/вопроса в XML-тегах в `user`) закрывают `P1-22`.
- В `backend/app/` вне `seeds/` — **0** вызовов `print(`; `discovery_autopilot.post_check_auto_sources` избавлен от N+1; `Settings.scraper_ingest_token` по умолчанию `""` (без `"dev-ingest-token"`).

### Следующие шаги
- **`W1-03`**: кэш `/search/ai` v6 (отвязка от `views += 1`, singleflight) и карантин дедупа/профиля/поисковых ручек (`P2-16`, `P3-05`).

## 0.-48 Пакет W1-01b — удаление GigaChat (`P3-01` / `B-1.4`), санитизация публичных API/OG/`error_message` (`P2-15`), гигиена зависимостей (`P2-04`) и ремонт заголовков в БД (`P1-24`); **пакет W1-01 полностью закрыт** (2026-12-20)

Закрыты **`P3-01` (веха `B-1.4`)**, **`P2-15`**, **`P2-04`** и **`P1-24` (финал)**. Весь пакет **`W1-01`** (`W1-01a` + `W1-01b`) завершён: `P0-10`, `P1-01`, `P1-24`, `P2-01`, `P2-04`, `P2-14`, `P2-15`, `P3-01`, `P3-12`, вехи `B-1.3` и `B-1.4`. Миграций **нет**; образы не пересобирались (`--no-build`); `frontend/src/*` не трогался; `.env`, `.env.prod` и `*.session*` не читались и не редактировались; `docker compose down`/`-v` не выполнялся; том `mai_svalka_hf_cache` сохранён; коммитов нет. `docker compose restart backend worker worker-bulk bot scraper` (`RESTART_TS=2026-12-20T19:54:52Z`). Стенд: **9/9 `Up`**, `db`/`redis`/`minio`/`backend` `(healthy)`, `/health/ready` **200**, `/scraper/health` **200** (`last_error: None`).

| Проверка | Результат |
|---|---|
| UTF-8 без BOM и `CR=0` (код, конфиги, тесты, `docs/*.md`) | **OK** (`BOM=False`, `CR=0`) |
| SHA-256 обёрток `censorship.py` (`backend` == `scraper`) | **OK** (`8CD1E74C…3CD17`) |
| `compileall` (`app tests`, `scraper tests`) + `py_compile` `/opt/mai_common/*.py` (`cfile=/tmp/_chk.pyc`) | `rc=0` / `rc=0` |
| `backend`: `test_w1_01b_cleanup_and_privacy` (живая БД / CI no-DB) | **OK (5/5)** / **OK (5/5, `SKIP live_db_clean`)** |
| `backend`: `test_w1_01a_mai_common` / `test_deepseek_policy` / `test_llm_fallback` / `test_worker_llm` | **OK (5/5)** / **OK (10/10)** / **OK (22/22)** / **OK (6/6)** |
| `backend`: `test_privacy` / `test_w0_01_pii_and_moderation` / `test_w0_02a_censorship_gates` / `test_w0_04_async_and_sessions` | **OK (14/14)** / **OK (18/18)** / **OK (8/8)** / **OK (5/5)** |
| `backend`: `test_censorship` / `test_hardening_b1` / `test_packg_og` / `test_packf_autopilot` | **OK (14/14)** / **OK (11/11)** / **OK (2/2)** / **OK (8/8)** |
| `backend`: `test_packf2_bot_parity` / `test_queue_reliability` / `test_media_vision_gate` / `test_api_smoke` | **OK (42/42)** / **OK (5/5)** / **OK (16/16)** / **OK** |
| `scraper`: полный `pytest tests -q` (изолированный state, очищен) | **643 passed, 1 skipped in 13.22s**, `rc=0` |
| Ремонт заголовков БД (`repair_w1_01b_scientist_titles`) | Проход 1: **90**, проход 2: **5** (уникальных ID: **92**); повторный `--dry-run`: **`candidates_to_repair=0`** |
| SQL-аудит `approved` (`2259`) и `search_tsv` (92 ID) | `HOLES=0`, `IS_DAMAGED=0`, `TSV_NULL=0`, `TSV_LOST_CONTENT=0` |
| Логи `backend`/`worker`/`worker-bulk`/`bot`/`scraper` (`--since 2026-12-20T19:54:52Z`) | **0** `Traceback`/`ImportError`/`NameError`/`AttributeError`/`ValidationError`/`ERROR`/`CRITICAL` |
| Бюджет DeepSeek `llm_budget:2026-12-20:*` | `text_calls`: `278 → 282` (+4), `vision_calls`: `215 → 215` (+0), `yuan`: `0.6236062 → 0.62606` (ремонт БД и новые тесты `W1-01b`: **0** вызовов; в `worker-1` зафиксированы 2 штатных вызова E2E-теста `test_w0_02a_censorship_gates` для `W002A-473f8cd245`) |

### Поведение после пакета
- Мёртвый код, алиасы (`GigaChatJSON`, `ask_gigachat` → `ask_llm`) и 7 `gigachat_*` полей полностью удалены из `backend/` и `scraper/`; `backend/app/config.py` использует `SettingsConfigDict(env_file=".env", extra="ignore")`.
- `backend/app/services/public_sanitize.py` санитизирует карточки преподавателей/отзывы (`teachers.py`, `tree.py`), OpenGraph (`og.py` до `html.escape`) и публичный `MaterialOut.error_message` (`materials.py`).
- `backend/pyproject.toml` переименован в `mai-svalka-backend` с optional-dependencies; в `scraper/requirements.txt` `pypdf>=4.0` перенесён в продовый блок и явно добавлен `certifi>=2024.2.2`.
- В `shared/mai_common/privacy_core.py` расширен whitelist учёных (`понтрягин`, `капелли`, `венн`, `умов`, `краскал`, `муавр`; уровень 2: `фик`, `грам`, `баше`; дефисные эпонимы) и `_TITLE_KEEP_WORDS` (`эпюр`, `эпюры` и др.); в живой БД детерминированно восстановлены 92 уникальных заголовка (бэкапы `/tmp/w1_01b_titles_backup_20261220_194903.json` и `/tmp/w1_01b_titles_backup_20261220_195516.json`).

### Следующие шаги
- **`W1-02`** (следующий пакет Волны 1 по `docs/MASTER_AUDIT_AND_PERFECTION_PLAN.md`).

## 0.-47 Пакет W1-01a — единый stdlib-пакет `shared/mai_common/`, объединение `privacy.py` с whitelist учёных и анти-инъекции цензуры (2026-12-20)

Закрыты **`P0-10`**, **`P1-01`**, **`P1-24` (ядро)**, **`P2-01` (stdlib-зеркала)**, **`P2-14`**, **`P3-12`** + веха **`B-1.3`**. Миграций **нет**; образы не пересобирались (`--no-build`); `.env` не менялся; `.env.prod` и `*.session*` не читались и не создавались в корне; `docker compose down`/`-v` не выполнялся; том `mai_svalka_hf_cache` сохранён; коммитов нет. `docker compose up -d --no-build backend worker worker-bulk bot scraper`. Стенд: **9/9 `Up`**, `db`/`redis`/`minio`/`backend` `(healthy)`, `/health/ready` **200**, `/scraper/health` **200** (`last_error: null`).

| Проверка | Результат |
|---|---|
| `CR=0` и UTF-8 без BOM (30 изменённых/новых файлов) | **OK** (`BAD=0`) |
| SHA-256 обёрток `censorship.py` backend = scraper | **OK** (`8CD1E74C…3CD17`) |
| `docker compose config -q` (dev) / `docker-compose.prod.yml` (temp env, `--no-env-resolution`) | `rc=0` / `rc=0` (temp-файл удалён, `.env.prod` в корне нет) |
| Резолв `mai_common` (`backend`, `worker`, `worker-bulk`, `bot`, `scraper`) | **`/opt/mai_common/__init__.py`** (`rc=0`, 5/5) |
| `py_compile` (`app`/`scraper`/`tests`/`/opt/mai_common`) и `compileall` (`app tests` / `scraper tests`) | `rc=0` / `rc=0` |
| `backend`: `test_w1_01a_mai_common` / `test_privacy` / `test_w0_01_pii_and_moderation` | **OK (5/5)** / **OK (14/14)** / **OK (18/18)** |
| `backend`: `test_w0_02a_censorship_gates` / `test_censorship` / `test_material_naming` | **OK (8/8)** / **OK (14/14)** / **OK (9/9)** |
| `backend`: `test_deepseek_policy` / `test_packf_autopilot` / `test_api_smoke` | **OK (10/10)** / **OK (8/8)** / **OK** |
| `scraper`: полный `pytest tests -q` (изолированный state) | **639 passed, 1 skipped in 11.27s**, `rc=0` |
| Хостовая проверка `backend/Dockerfile` и `scraper/Dockerfile` (non-root uid `10001` + `mai_shared`) | **OK** (`True` / `True`) |
| Логи `backend`/`worker`/`worker-bulk`/`bot`/`scraper` (`--since 10m`) | `0` `Traceback`/`ImportError`/`ModuleNotFoundError`/`ERROR`/`CRITICAL` |

### Поведение после пакета
- Создан единый чистый stdlib-пакет `shared/mai_common/` (`__init__.py`, `censorship.py`, `privacy_core.py`, `title_quality.py`, `naming_core.py`, `tls_ca.py`, `llm_budget_core.py`), смонтированный как `/opt/mai_common:ro` (`PYTHONPATH=/app:/opt`) во все Python-сервисы и подключённый через `additional_contexts: { mai_shared: ./shared }` в dev/prod Dockerfile и в CI.
- `privacy_core.py` объединил `backend/app/services/privacy.py`, `scraper/scraper/privacy.py` и `scraper/scraper/pii_sanitizer.py`, внедрил двухуровневый whitelist фамилий учёных (ед. ч., дефисные эпонимы, частицы `фон`/`де`, окно ±3 токена с научным термином для омонимичных фамилий) с жёстким приоритетом ПДн, синхронизировал `_strip_lone_surnames` и добавил зачистку осиротевших кавычек/запятых.
- `censorship.py` расширен против перефразированного jailbreak (`P2-14`) и удвоенных согласных в корнях мата (`_collapse_repeats`), `forum_moderation.py` оборачивает пользовательский текст в `<untrusted_post>...</untrusted_post>` с явной защитой системного промпта.
- В `AGENTS.md` зафиксирован инвариант чистоты `shared/mai_common/` (`P3-12`).

### Ограничения
- `compileall -q ... /opt/mai_common` в живом dev-контейнере возвращает `OSError: [Errno 30] Read-only file system` при попытке создать `/opt/mai_common/__pycache__`, поскольку том намеренно смонтирован `:ro`; синтаксис `/opt/mai_common` подтверждён через `py_compile.compile(..., cfile='/tmp/_chk.pyc', doraise=True)` (`rc=0`).
- В контейнере `backend` проверки `caddy_xff` и `nonroot_dockerfiles` из `test_packf_autopilot` дают `SKIP` (корень репо не смонтирован); соответствие `backend/Dockerfile` и `scraper/Dockerfile` подтверждено отдельно на хосте.

### Следующие шаги
- **`W1-01b`**: удаление мёртвого кода GigaChat (`P3-01`), санитизация роутеров преподавателей/OG/`error_message` (`P2-15`), правка `pyproject.toml`/`scraper/requirements.txt` (`P2-04`) и SQL-ремонт 29 старых заголовков в БД.

## 0.-46 Пакет W0-05 — харденинг SSRF (DNS-резолв, IP-pinning, ручные редиректы) и безопасные `backup.sh`/`restore.sh`; **Волна 0 (`W0-01` … `W0-05`) полностью закрыта** (2026-12-20)

Закрыты **`P1-27`** и **`P1-29`**. Все пакеты **Волны 0** завершены: `W0-01` (`P0-07`, `P0-08`, `P0-09`, `P1-08`), `W0-02a/b` (`P0-04`, `P0-05`, `P0-06`, `P1-20`, `P1-21`, `P1-23`), `W0-03` (`P0-01`, `P1-11`, `P1-28`, `P2-32`, `B-0.1`), `W0-04` (`P0-02`, `P0-03`, `P1-03`, `B-0.2`), `W0-05` (`P1-27`, `P1-29`). Миграций **нет**; образы не пересобирались; `.env` не менялся; `.env.prod` и `*.session*` не читались и не создавались; `docker compose down`/`-v` не выполнялся; том `mai_svalka_hf_cache` сохранён; коммитов нет. `docker compose restart backend scraper`. Стенд: **9/9 `Up`**, `db`/`redis`/`minio`/`backend` `(healthy)`, `/health/ready` **200**, `/scraper/health` **200** (`last_error: null`).

| Проверка | Результат |
|---|---|
| `CR=0` и UTF-8 без BOM (все изменённые/новые файлы) | **OK** (`BAD=0`) |
| `backend` / `scraper` `compileall` | rc=0 / rc=0 |
| `backend`: `test_w0_05_ssrf_and_backup` | **OK (4/4)**, rc=0 |
| `backend`: `test_discovery_approve` / `test_hardening_b1` | **OK (10/10)** / **OK (11/11)** |
| `backend`: `test_packh_autopilot_all_types` / `test_packe_redteam` / `test_api_smoke` | **OK (4/4)** / **OK (9/9)** / **OK** |
| `scraper`: целевой `pytest` (7 файлов incl. `test_w0_05_ssrf.py`, `test_russian_ca.py`, `test_no_ml_imports.py`) | **114 passed in 4.14s**, rc=0 |
| `scraper`: полный `pytest tests -q` | **636 passed, 1 skipped in 11.88s**, rc=0 |
| Живой смоук IP-pinning + TLS SNI + `tls_ca` (`https://mai.ru/`) | **200** (`outer=('mai.ru', 443)`, `inner=('194.54.177.229', 443)`) |
| `scripts/backup.sh` & `restore.sh` (Git Bash, хост) | `bash -n` OK; shell-инъекция `rc=1` (`pwned`: NO); `--dry-run` `rc=0` (каталог не создан) |
| `scripts/backup.sh` & `restore.sh` (Linux-контейнер `backend`) | `bash -n` OK; shell-инъекция `rc=1`; POSIX `0o700`/`0o600`; `--verify-only` `.tar.gz.enc` `rc=0` (`leftovers: []`); подброшенный `minio/injected.bin` `rc=1` |
| Чистота БД / `/tmp` / логов | `discovered_qa_after=0`, `ws_packh_after=0`, `tmp` чист, свежих `Traceback`/`ERROR`/`CRITICAL`/`SsrfError` нет |

### Поведение после пакета
- `scraper/scraper/ssrf.py` и `backend/app/services/source_commands.py`: единая модель SSRF (только stdlib на уровне модуля для CI без `httpx`) — строгая проверка IP (zone index `%`, `ipv4_mapped`, `sixtofour`, `teredo`, `100.64.0.0/10`, `198.18.0.0/15`), статическая гигиена URL (`userinfo`, `\\`, пробелы, `.nip.io`/`.sslip.io`/`.localtest.me`/..., `inet_aton`), реальный DNS-резолв `resolve_public_ips` (fail-closed + round-robin), `ContextVar` IP-pinning и `install_ssrf_pinning` на уровне `httpcore._network_backend.connect_tcp` (с сохранением TLS SNI и `tls_ca`).
- Все исходящие краулеры/облачные загрузчики (`fetching.py`, `extract/attachments.py`, `tg/collector.py`, `tg/cloud/stream.py`, `adapters/github_mai.py`, `discovery_autopilot.py`) работают с `follow_redirects=False` и ручной валидацией каждого хопа до запроса; `stream.py` сузил `ALLOWED_SUFFIXES` (убраны широкие `yandex.ru`/`yandex.net`); `github_mai.py` и `stream.py` снимают `Authorization` при редиректе на CDN; `discovery_autopilot._check_site_availability` читает тело потоково (`<= 65 536` байт).
- `scripts/backup.sh` / `scripts/restore.sh`: устранена shell-инъекция через `MINIO_BUCKET`, добавлены `umask 077`, `--dry-run`, `--verify-only`, атомарный `.tmp.<PID> → mv`, asserts `TABLE_COUNT > 0` / `MINIO_FILES > 0`, шифрование `age`/`openssl`, offsite (`rclone`/`BACKUP_OFFSITE_DIR`), точная сверка манифеста `minio/` с `SHA256SUMS` до остановки сервисов и безопасное поведение при сбое восстановления (сервисы не поднимаются автоматически).
- Добавлен `.gitattributes` с `eol=lf` для `*.sh`, `*.py`, `Dockerfile*`, `Caddyfile`, `*.yml`, `*.yaml`.

### Следующие шаги
- Волна 0 полностью закрыта — можно переходить к следующему этапу аудита/оптимизации.

## 0.-45 Пакет W0-04 — хотфикс заморозки event loop и удержания `AsyncSession` в API, fail-closed цензуры автопилота (2026-12-20)

Закрыты **`P0-02`**, **`P0-03`**, **`P1-03`** + веха **`B-0.2`** + fail-closed при сбое `check_text` в `discovery_autopilot.py`. Миграций **нет**; `scraper/`, `frontend/`, `.env` и `docker-compose*.yml` не менялись; образы не пересобирались; `docker compose down`/`-v` не выполнялся; том `mai_svalka_hf_cache` сохранён; коммитов нет. `docker compose restart backend`. Стенд: **9/9 `Up`**, `backend`/`db`/`minio`/`redis` `(healthy)`, `restarts=0`, `/health/ready` **200**.

| Проверка | Результат |
|---|---|
| `CR=0` и UTF-8 (7 изменённых/новых файлов кода и тестов + доки) | **OK** (`CR=0` везде) |
| `compileall -q app tests` | rc=0 |
| `test_w0_04_async_and_sessions` (`fail_closed_autopilot_censorship`) | **OK** (`spam=True`, `censorship_error=True`, `reject/auto:filter/censorship_error`, `WARNING` лог) |
| `test_w0_04_async_and_sessions` (`P0-02`, `run_auto_decide`) | **OK** (`db=None`: `probes=38 med=7.58ms max=43.38ms idle_in_tx=[0, 0, 0]`; `db=session`: `idle_in_tx=[0]`) |
| `test_w0_04_async_and_sessions` (`P0-03`, 20× `/search/ai` + автопилот) | **OK** (`20/20=200 max_in_llm=20 probes=6 med=7.10ms max=32.08ms idle_any=[0, 0, 0, 0, 0, 0] idle_over_1s=[0, 0, 0, 0, 0, 0] after_idle=0`) |
| `test_w0_04_async_and_sessions` (`B-0.2`, ранний `db.close()` в `download_file`) | **OK** (`mid=1904 size=65801 first_chunk=65801 checkedout=0 idle_in_tx=0`) |
| `test_w0_04_async_and_sessions` (`P1-03`, живая загрузка `95 MiB` `.zip`) | **OK** (`size=95.0MiB upload=1.58s probes=37 min=5.66ms med=9.27ms p95=31.87ms max=71.14ms`) |
| `test_packf_autopilot` / `test_packh_autopilot_all_types` | **OK (8/8)** / **OK (4/4)** |
| `test_ugc_pipeline` / `test_ugc_layers` | **OK (12/12)** / **OK (8/8)** |
| `test_hardening_b1` / `test_w0_03_infra_and_limits` | **OK (11/11)** / **OK (5/5)** |
| `test_moderation_isolation` / `test_api_smoke` | **OK (21/21)** / **OK** |
| Чистота БД/Redis/`/tmp` | `materials_w0_04=0`, `discovered_w0_04=0`, `tmp_w0_04=[]`, `redis_rl_198_19=0`, `redis_ai_answer_w0_04=0`, `pg_idle_in_tx=0` |

### Поведение после пакета
- `discovery_autopilot.py`: сбой `check_text` отклоняет кандидата (`censorship_error`) с записью `WARNING`; `run_auto_decide` работает в 3 фазы (`SELECT` снапшотов → `asyncio.to_thread(evaluate_candidate)` и HTTP без транзакции БД → короткая запись `FOR UPDATE SKIP LOCKED` + `commit`); `/internal/discovery/auto_decide` не открывает `Depends(get_db)`.
- `GET /search/ai`: не использует `Depends(get_db)`; открывает 2 короткие сессии через `_open_search_db` (с поддержкой `dependency_overrides[get_db]`), освобождая пул PG на время Redis, LLM, эмбеддингов и реранкера.
- `ugc_pipeline.py`, `materials_service.py`, `ingest.py`, `materials.py`: хэширование, детект формата/бомб, проверка изображений, цензура/нейминг и `storage.upload`/`storage.remove` вынесены в `asyncio.to_thread`; `create_material_record` откатывает read-only транзакцию и заливает файлы в MinIO до `db.add`/`db.flush`; `download_file` закрывает `db` до открытия MinIO-стрима и `StreamingResponse`.

### Ограничения
- В `worker-1` зафиксирован 1 ожидаемый `S3Error: NoSuchKey` для временного материала `3133` из `test_ugc_pipeline` (объект и строка удалены самим тестом после проверки — `material_3133=[]`, `file_3133=0`, `minio_3133=S3Error`).
- `test_packf_autopilot` внутри контейнера `backend` пропускает проверки файлов корня репозитория (`caddy_xff`, `nonroot_dockerfiles` — `SKIP`).
- `materials_total=2736` (справочно: фоновый `scraper`/`worker-bulk` продолжал штатную индексацию).

## 0.-44 Пакет W0-03 — тюнинг PG, `worker --concurrency=1` / `task_ignore_result`, `Caddyfile` CSP для PDF и изоляция `_reset_rate_limits()` (2026-12-20)

Закрыты **`P0-01`**, **`P1-11`**, **`P1-28`**, **`P2-32`** + веха **`B-0.1`**. Миграций **нет**; образы не пересобирались (`--no-build`); `.env` не менялся; `.env.prod` не читался и не создавался в корне репозитория; `docker compose down`/`-v` не выполнялся; том `mai_svalka_hf_cache` сохранён; коммитов нет. `docker compose up -d --no-build db worker worker-bulk` и `docker compose restart backend`. Стенд: **9/9 `Up`**, `backend`/`db`/`minio`/`redis` `(healthy)`, `/health/ready` **200**, временных контейнеров `w0_03_*` нет.

| Проверка | Результат |
|---|---|
| `CR=0` и UTF-8 (13 изменённых/новых файлов) | **OK** (`CR=0` везде) |
| `docker compose config -q` (dev) | rc=0 (`db.mem_limit=805306368`, 9 флагов `-c`, `worker --concurrency=1`, `840`/`880`/`900`) |
| `docker compose --env-file <temp> -f docker-compose.prod.yml config --no-env-resolution -q` | rc=0 (`db.mem_limit=2147483648`, `shared_buffers=512MB`, `effective_cache_size=1280MB`, `BACKEND_WORKERS=1`, `worker --concurrency=1`; temp-файл удалён) |
| `SELECT count(*) FROM materials` до / после | `2680` / `2680` |
| Живой `db` `SHOW` (9 параметров) | `shared_buffers=256MB`, `work_mem=8MB`, `maintenance_work_mem=128MB`, `effective_cache_size=512MB`, `random_page_cost=1.1`, `jit=off`, `statement_timeout=15s`, `lock_timeout=5s`, `idle_in_transaction_session_timeout=30s` |
| `worker` / `worker-bulk` стартовый баннер | `concurrency: 1 (prefork)` у обоих; свежих `Traceback`/`ERROR` — **0** |
| `caddy validate` + временный `caddy:2-alpine` (`127.0.0.1:18083`, удалён) | `Valid configuration`; `/` и `/api/health` → `200`, `X-Frame-Options (1): DENY`, CSP с `worker-src 'self' blob:; frame-src 'self'; frame-ancestors 'none'`; `/api/materials/download/*?inline=1` → `200`, `X-Frame-Options (1): SAMEORIGIN`, `nosniff (1)`, `inline`, CSP `script-src 'none'; frame-ancestors 'self'`; без `?inline=1` → `attachment`; `/internal/*` и `/api/internal/*` → **`403`** |
| `compileall -q app tests` / `npx tsc --noEmit` / `npm run build` | rc=0 / rc=0 / rc=0 (`dist/assets/index-CW5UAgws.js`, `41.13s`) |
| `test_w0_03_infra_and_limits` | **OK (5/5)** (`celery-task-meta-*: before=485 after=485 pings=0->1`) |
| `test_packf2_bot_parity` + sentinel `rl:ai:day:20990101=42` | **OK (42/42)**, sentinel сохранён (`value=42`, `ttl=294`, удалён после проверки) |
| `test_prod_architecture` / `test_queue_reliability` / `test_api_smoke` | **OK (5/5)** / **OK (5/5)** / **OK** |
| `test_packg_og` / `test_packf_autopilot` | **OK (2/2)** / **OK (8/8)** (+ хостовая проверка `Caddyfile`/`Dockerfile` — **OK**) |

### Поведение после пакета
- `worker` (`-Q high,celery`) и `worker-bulk` (`-Q bulk`) работают с `--concurrency=1`, `VISIBILITY_TIMEOUT=900` (из `CELERY_VISIBILITY_TIMEOUT`), `INDEX_TASK_SOFT_TIME_LIMIT=840`, `INDEX_TASK_TIME_LIMIT=880`, `task_ignore_result=True`, `worker_max_tasks_per_child=100`; новые ключи `celery-task-meta-*` в Redis не создаются.
- В прод-образе `backend` число воркеров `uvicorn` задаётся через `BACKEND_WORKERS` (дефолт `1`).
- `/materials/download/{key}` всегда отдаёт `X-Content-Type-Options: nosniff` и по умолчанию `Content-Disposition: attachment`; `inline` включается только при `?inline=1` для настоящего PDF (в `MaterialPage.tsx` для `<iframe>` и кнопки «Открыть» у PDF).
- `_reset_rate_limits()` в `test_packf2_bot_parity.py` удаляет только ключи тестовых `USER_ID`/`USER2_ID` и откатывает дельту `rl:forum:day:*`/`rl:review:day:*` с `KEEPTTL`, не трогая `rl:ai:day:*` и чужих пользователей.

### Ограничения
- Существующие **485** старых ключей `celery-task-meta-*` в dev Redis не удалялись; новые после правки не создаются.
- `test_packg_og` и `test_packf_autopilot` внутри контейнера `backend` пропускают проверки файлов корня репозитория (`SKIP`), поэтому они отдельно подтверждены на хосте.
- `backend/Dockerfile` (`prod`) и `docker-compose.prod.yml` проверены статически и через `docker compose config` без пересборки прод-образов.

## 0.-43 Пакет W0-02b — фикс `tg/harvester.py` (`P0-06`), цензура во всех не-TG конвейерах скрапера, анонимизация `yandex_disk.py` (`P1-23`) и защита карантина в автоаудите (2026-12-19)

Пакет **`W0-02`** закрыт полностью: **`P0-04`**, **`P0-05`**, **`P0-06`**, **`P1-20`**, **`P1-21`**, **`P1-23`** (backend + scraper). Миграций **нет**; `backend/` и `censorship.py` не менялись; `.env` не менялся; `docker compose down`/`-v` не выполнялся; коммитов нет. `docker compose restart scraper`. Стенд: **9/9 `Up`**, `/health/ready` **200**, `/scraper/health` **200** (`scraper: "ok"`, `last_error: null`).

| Проверка | Результат |
|---|---|
| SHA-256 `censorship.py` backend = scraper (хост и контейнер) | `890FFDAD…C637CB` (неизменный паритет, 0 ML/`fitz`/`pymupdf`) |
| `compileall -q scraper tests` | rc=0 |
| `pytest tests/test_w0_02b_scraper_censorship.py tests/test_soak_prep.py -q` (финальный код) | **22 passed, 1 skipped in 9.47s** (`test_audit_queries_exclude_locked_quarantine` — живая проверка БД passed) |
| `pytest tests/test_vision_audit.py -q` (финальный код) | **6 passed in 3.18s** |
| `pytest` целевой (`test_w0_02b`, `test_censorship`, `test_no_ml_imports`, `test_schema_parity`) — до правки `repository.py` | **30 passed in 13.23s** |
| Полный `pytest tests -q` (изолированный state) — до правки `repository.py` | **571 passed, 1 skipped in 26.10s** |
| `backend`: `test_w0_02a_censorship_gates` / `test_api_smoke` | **OK (8/8)** / **OK** |
| Мусор в БД (`W002A-*`, IDs `3022, 3023, 3024`) | **0** / `[]` |
| Логи `scraper` после рестарта | `0` `Traceback`/`UnboundLocalError`/`CRITICAL`/`ERROR` |

### Поведение после пакета
- `tg/harvester.py`: `payload_filename` вычисляется до проверки цензуры (`UnboundLocalError` устранён); тело документа (`raw_text[:50000]`, `clean_text[:50000]`) проверяется до `ingest_file`: `hard_block`/мат → `rejected` (`censored:<category>`), `spam_links` только в теле → `pending` (`auto_approve=False`, staging best-effort, без `ingest_file`).
- `pipeline/materials.py`: pre-HTTP барьер цензуры и штатная обработка HTTP `422` (`censored:*`) без исключения и без `ingest_failures`.
- `crawler.py`, `adapters/github_mai.py`, `adapters/yandex_disk.py`, `pipeline/staged.py`, `pipeline/articles.py`, `tg/pipeline.py`: 4-контурная цензура через `pipeline/censor_gate.py`; в `github_mai.py` и `articles.py` одиночный мат в теле маскируется `[***]`; в `yandex_disk.py` по умолчанию включена анонимизация (`is_anonymous_source=True`, `source_url=""`, очистка `title`/`filename`/`description`).
- `repository.py`: `LOCKED_QUARANTINE_NOTE_PREFIXES` (`W0-01:`, `AI Vision: карантин ПДн`, `auto-quarantine:`, `auto_quarantine:`, `Карантин `) исключены из `ugc_pending_audit_candidates` и ветки `pending` в `VISION_AUDIT_CANDIDATES_SQL` — закарантиненные материалы (`1536`, `2432`, `2461`) не уходят на холостой `/reprocess`.

### Ограничения
- `test_soak_prep.py` даёт `1 skipped` в контейнере (`scripts/` не смонтирован).
- Полный `pytest tests -q` (571 passed) прогонялся до финальной правки `repository.py` и удаления неиспользуемого `check_text` в `harvester.py`; после правки перепрогнаны целевые `test_w0_02b_scraper_censorship.py`, `test_soak_prep.py`, `test_vision_audit.py` и `compileall`.

## 0.-42 Пакет W0-02a — ядро 4-контурной цензуры, синхронизация `censorship.py` и шлюзы backend (2026-12-19)

Закрыты **`P0-04`**, **`P0-05`**, **`P1-20`**, **`P1-21`**, **`P1-23`** (backend-часть). Миграций **нет**; `.env` не менялся; `docker compose down`/`-v` не выполнялся; коммитов нет. `docker compose restart backend worker worker-bulk bot`. Стенд: **9/9 `Up`**, `backend`/`db`/`minio`/`redis` `(healthy)`, `/health/ready` **200**.

| Проверка | Результат |
|---|---|
| SHA-256 `censorship.py` backend = scraper (хост и контейнер) | `890FFDAD…C637CB`, LF, только stdlib-импорты |
| `compileall` | rc=0 |
| `test_w0_02a_censorship_gates` | **OK (8/8)** |
| `test_censorship` / `test_packf_autopilot` / `test_packe_redteam` | **OK (14)** / **OK (8)** / **OK (9)** |
| `test_ugc_pipeline` / `test_moderation_isolation` / `test_api_smoke` / `test_bot_routing` | **OK (12)** / **OK (21)** / **OK** / **OK (25)** |
| `scraper`: `pytest tests/test_censorship.py tests/test_no_ml_imports.py` | **12 passed** |
| Тестовый мусор (`W002A-*` в БД/MinIO) | 0 |

### Поведение после пакета
- Форум: пост с неизвестной внешней ссылкой или каналом `t.me/...` публикуется только при вердикте AI `ok`; без AI/бюджета/при сбое LLM — 422 (fail-closed). Посты только с доверенными учебными ссылками или без ссылок публикуются без эвристик спама.
- Отзывы о преподавателях: любые ссылки, кроме `SAFE_LINK_DOMAINS` без open-redirect, → 422.
- `check_text` больше не ставит `pending` на обычные ссылки каналов `t.me/<handle>` (только инвайты/`?start=`) — подготовка к `W0-02b` (TG-скрапер).

### Ограничения
- Git-ветки в `?ref=` на небелых доменах распознаются как `main|master|HEAD|dev|develop|trunk|v\d…|\d+(\.\d+)+…`; чисто числовой `?ref=123` остаётся рефералкой (совместимость с существующими тестами `test_censorship` и scraper).
- В белый список поддоменов `mai.ru` добавлен `cdn` (существующая проверка `test_packf_autopilot`); сохранены прежние безопасные хосты `drive/docs/colab.google.com`, `youtube.com`, `youtu.be`, `rutube.ru`.
- `/internal/ingest/material` теперь отклоняет текстовые файлы (`.txt`/`.md`/`text/*`) с `hard_block` в содержимом (например, учебные README про казино) — эффект на сбор проверить в `W0-02b`.
- Live-часть `test_w0_02a_censorship_gates` (UGC end-to-end, как и `test_ugc_pipeline`) ставит задачу обработки в `worker`, который делает LLM-извлечение метаданных; тест ждёт завершения обработки (до 150 с) перед очисткой.

### Следующие шаги
- `W0-02b`: адаптеры скрапера (`harvester.py`, `crawler.py`, `github_mai.py`, `yandex_disk.py`, `staged.py`, `articles.py`) на новое ядро, перезапуск `scraper`.

## 0.-41 Пакет W0-01 — герметизация ПДн (`/reports`, `vision_summary`, UGC), защита `moderation_status` и карантин утечек в БД (2026-12-19)

Закрыты **`P0-07`**, **`P0-08`**, **`P0-09`**, **`P1-08`**. Миграций **нет**; `scraper/` и `bot` не трогались; `.env` не менялся; `docker compose down`/`-v` не выполнялся; коммитов нет. `docker compose restart backend worker worker-bulk`. Стенд: **9/9 `Up`**, `backend`/`db`/`minio`/`redis` `(healthy)`, `/health/ready` **200**.

| Проверка | Результат |
|---|---|
| `quarantine_w0_01_pii --apply` | 1-й проход: карантин **3** (`1536, 2432, 2461` → `pending`, `files=1`), `materials` **329** очищено (`475` затронуто), `document_chunks` **3599** (`dedup` 0), `teacher_reviews` **8** (`/tmp/w0_01_pii_backup_20261219_010128.json`); 2-й проход после ревизии: карантин **2** (`1536, 2461`), `materials` **11** (`15` затронуто), `document_chunks` **22**, Redis `ai_answer:*` удалено **1** (`/tmp/w0_01_pii_backup_20261219_110537.json`) |
| Повторный `--dry-run` | `0/0/0/0/0/0` (полная идемпотентность) |
| SQL DoD | `explicit_mat_hits=0`, `explicit_chunk_hits=0`, `approved_mat_hits=0`, `approved_chunk_hits=0`, `approved_reviews_contact_hits=0`, `test_trash_count=0` |
| `compileall` / `npx tsc --noEmit` | rc=0 / rc=0 |
| `test_w0_01_pii_and_moderation` | **OK (18/18)** |
| `test_privacy` / `test_reports` / `test_reports_heuristic` | **OK (14)** / **OK (27)** / **OK (3)** |
| `test_media_vision_gate` / `test_ugc_pipeline` / `test_moderation_isolation` / `test_api_smoke` | **OK (16)** / **OK (12)** / **OK (21)** / **OK** |

### Ограничения
- `backend/app/services/privacy.py`: убран `|\[скрыто\]` из `_SURNAME_AFTER_LABEL_RE`, а инлайн-правила подписей (`_mask_inline_student_signatures`) вызываются и в `sanitize_student_pii`, и в `sanitize_text` — полная очистка длинных строк Vision при строгой идемпотентности.
- `backend/app/worker.py`: материалы в `pending` с пометкой `W0-01:` / `AI Vision: карантин ПДн` закрыты от повторной авто-публикации фоновым `vision_audit` скрапера (`_is_pii_quarantined`).

## 0.-40 Пакет I.1 — фикс `NOT NULL crawled_pages.last_crawled_at` в soak-сбросе, применён сброс, запущен 4-часовой soak-монитор (2026-12-17)

Ветка `feature/scraper`. Миграций **нет**; живой `.env` не менялся; `docker compose down`/`-v` не
выполнялся, тома `pgdata`/`miniodata`/`hf_cache`/`tg_staging` не трогались, данные из таблиц и
объекты MinIO не удалялись; `docker compose restart scraper`. Коммитов нет. Стенд: **9/9 `Up`**,
`db`/`redis` `(healthy)`, `/health/ready` **200**.

### Что теперь работает (факт)

| Слой | Факт |
|---|---|
| `scripts/soak_soft_reset.py` | `APPLY_SQL`: `crawled_pages.last_crawled_at` — `NOT NULL DEFAULT now()`, поэтому вместо `NULL` ставится `'1970-01-01 00:00:00+00'::timestamptz` (`etag`/`last_modified`/`content_hash` → `NULL`, как раньше); docstring и текст плана обновлены; остальные присваивания `APPLY_SQL` сверены с `information_schema.columns` и триггеров нет — иных нарушений `NOT NULL` не было |
| `scraper/tests/test_soak_prep.py` | +2 теста: статический контракт `APPLY_SQL` (`= NULL` только у `web_sources`; `SKIP` в контейнере — `scripts/` не смонтирован) и живой контракт схемы (`is_nullable='NO'` + UPDATE с датой 1970 в транзакции с `ROLLBACK`) |
| Применённый сброс | `--apply` rc=0: `web_sources` **32**, `crawled_pages` **829** (дата 1970), `web_sources`(telegram) **7**, `materials.heal_retry_count` **308→0**, `markup_quality` **636→'unknown'**, `moderation_note LIKE 'AI Vision:%'` **336→NULL**; `scheduler_state.json` **33 ключа** удалено → `{}`, `tg_sync_checkpoint.json` **7** каналов `last_msg_id→0` (дедуп сохранён), `github_mai_sync_checkpoint.json` `done_repos` **65→0**, `retro_discover_etags.json` **17→0**; бэкапы `/app/.state/soak_backup_20261217_024031_*`; baseline `docs/soak_logs/baseline_20261217_024031.json` |
| Активный soak-монитор | отвязанный фоновый процесс Windows **PID 22656** (старт 02:41:24 MSK 17.12.2026, `--duration-minutes 240 --interval-minutes 5`, ≈ 48 тиков, финиш ≈ 06:41 MSK); файлы `docs/soak_logs/soak_20261217_024124.jsonl` и `soak_20261217_024124_summary.md`; stdout/stderr — `monitor_stdout.log` / `monitor_stderr.log` (stderr пуст), PID — `monitor_pid.txt` |
| `autoheal --mode recheck-all` (после сброса) | `titles` scanned=2175 renamed=1 needs_rename=20 garbage=0; `tree` materials=2298 matched=0 skipped=2298; `duplicates` file_hash_groups=0 phash_pairs=1 (897/963, dist 6); `storage` objects=2188 orphans=0 deleted=0; `autoheal_fast` candidates=25 processed=25 dirty=25, `vision_audit` 15 поставлено (ids 1929–1944), `ugc_audit` 0, `processing_watchdog` 0; LLM за прогон text=25 vision=9 0.0306¥, за сутки text=144/800 vision=154/300 0.4084¥/4.00¥; **errors=0** (лог `docs/soak_logs/recheck_all_after_reset.log`) |

### Проверки (факт)

| Проверка | Результат |
|---|---|
| `python -m py_compile scripts/soak_soft_reset.py` (хост) | rc=0 |
| статический контракт `APPLY_SQL` (хост) | OK |
| `docker compose exec -T scraper python -m pytest tests/test_soak_prep.py -q` | **9 passed, 1 skipped** |
| `pytest tests -q` c `SCRAPER_STATE_DIR=/tmp/pytest-state` и `SCRAPER_OVERNIGHT_LOCK=/tmp/pytest-overnight.lock` | **559 passed, 1 skipped in 10.93s** |
| `pytest tests -q` без изоляции | 3 failed — среда: живой scraper держит `pipeline.lock` и `/tmp/overnight.lock` (pid=1), не регрессия |
| `soak_soft_reset.py --dry-run` / `--apply` | rc=0, без Traceback; перепроверка SQL: 32/32, 829/829, 7/7, `heal_retry_count>0`=0 |
| `docker compose restart scraper` | `/health` ok (`startup_sync_active=true`, `pipeline_held=true`, `telegram_held=true`), `/health/ready` **200** |
| Живой стенд | 9/9 `Up`, `db`/`redis` `(healthy)`, `/health/ready` **200** |

### Итог 4-часового прогона (проверено 07:35 MSK 17.12.2026)

| Проверка | Факт |
|---|---|
| Монитор `soak_20261217_024124` | **48/48 тиков** выполнено, штатное завершение **06:41:29 MSK** (03:41:29 UTC); PID 22656 больше не существует (`Get-CimInstance Win32_Process` по `soak_monitor.py` — пусто), `monitor_stderr.log` пуст (0 Б), `.jsonl` — 49 записей (baseline + 48 тиков) |
| Счётчики за прогон | materials 2342 → 2361 (approved 1858 → 1925, pending 330 → 246, rejected 154 → 190), chunks 60184 → 60396, files 2188 → 2171, teachers 2159 → 2160, reviews 3214 → 3229, discovered 45 → 85, queue 2420 → 2485, web_sources 41 → 43 (active 32 → 31), MinIO 2188 → 2171 (orphans/missing **0**) |
| Целостность | все аномалии **0** (дубли чанков, approved без файлов, rejected с файлами, processing > 15 мин, `crawl_runs` с ошибками/partial) |
| Логи 9 контейнеров | error-групп **3** (8 строк) — только сеть Telegram в `bot`; Traceback/CRITICAL/HTTP 500 — **0**; warn-групп 33 (pypdf/telethon/селекторы отзывов/DDG 202/бюджет тика/2 не-UTF-8 файла GitHub/HTTP 403/DNS/1 Vision `RemoteProtocolError`) |
| Планировщик | `last_tick` не двигался в 16/48 сэмплов (длинные тики), max пауза 3301.9 c, `pipeline.lock` ≤ 32 тиков (~160 мин), `telegram.lock` ≤ 28 тиков (~140 мин), `last_error=None`; маркеры `last_*` двигались, `cooldown=None`; `tg_discovery=ok`, `web_discovery=rate_limited` |
| RAM / health | утечек нет (backend 653.8 → 616.1, worker 1395.7 → 1316.9, worker-bulk 1157.1 → 1080.3, bot 121.5 → 110.1; scraper 100.7 → 522 MiB — индексация PDF, лимит 1.5 GiB); `/health/ready` **200** на всех 49 сэмплах |
| Эффект сброса (07:35 MSK) | из 829 страниц с датой 1970 осталось **82** (747 переобойдено); `web_sources` **31/31** активных не-TG `last_status='ok'`, `max(last_crawled_at)` = 07:31 MSK; TG `last_msg_id` двинулись с 0 порциями (`-1003014351506` 12308 → 2055, `-1002952183324` 6048 → 1998, `-1003505936948` 2314 → 1922, `-1003012967605` 2302 → 2060, `-1002893460657` 1999 → 1928), дедуп `documents` сохранён; GitHub `done_repos` — 1 новый репозиторий, `retro_etags` = 0; `scheduler_state.json` — 33 ключа заново; `/health` scraper `ok=true`, `last_tick` свежий, `queue_pending=1`, `last_error=null` |
| Стенд | 9/9 `Up`, `db`/`redis` `(healthy)`, `/health/ready` **200**; скрапер в свежем проходе (последние 30 мин — 0 `Traceback`/`ERROR`/`CRITICAL`) |
| Отчёт | создан `docs/SOAK_TEST_REPORT.md` (+ строка в `docs/00_INDEX.md`) |
| Проверки кода | `python -m py_compile scripts/soak_soft_reset.py` rc=0; `pytest tests/test_soak_prep.py` (изолированный state) — **9 passed, 1 skipped**; NOT NULL-контракт `APPLY_SQL` перепроверен по `information_schema.columns` (NOT NULL-столбцы получают 1970/0/now()/'unknown', триггеров нет) |

### Ограничения и следующие шаги
1. Фоновый монитор (PID 22656) **уже завершил** 4-часовой прогон 06:41:29 MSK и вышел штатно —
   сейчас `soak_monitor.py` не запущен (перезапуск при необходимости: `Start-Process` из
   `docs/SOAK_TEST_REPORT.md` §7). Сводка — `docs/soak_logs/soak_20261217_024124_summary.md`.
2. `markup_quality`/`moderation_note` — «живые» маркеры: работающий scraper/worker перезаписывает
   их сразу после сброса (307 `clean/dirty` и 3 новых `AI Vision:` появились уже после `--apply`);
   сброс нужен для повторного прохода автохила, а не для удержания нулей.
3. `tree` в `recheck-all`: `matched=0/skipped=2298` — все материалы уже привязаны (прошлая сессия),
   перепривязка не требовалась; `phash_pairs=1` (897/963) — только счётчик, данные не удаляются.
4. Старые файлы `soak_20261217_023327.*`/`baseline_20261217_023302.json` от 1-минутного смоука
   прошлой сессии оставлены в `docs/soak_logs/`; активный прогон — `soak_20261217_024124.*`.
5. Итоговый аналитический отчёт по soak-тесту — `docs/SOAK_TEST_REPORT.md` (создан 17.12.2026
   после завершения прогона).

## 0.-39 Пакет I — подготовка к 4-часовому soak-тесту: фикс `varchar[] && text[]`, `autoheal --mode recheck-all`, скрипты сброса и мониторинга (2026-12-17)

Ветка `feature/scraper`. Миграций **нет**; живой `.env` не менялся; `docker compose down`/`-v` не
выполнялся, тома `pgdata`/`miniodata`/`hf_cache`/`tg_staging` не трогались;
`docker compose restart scraper`. Коммитов нет. Стенд: **9/9 `Up`**,
`db`/`redis` `(healthy)`, `/health/ready` **200**.

### Что теперь работает (факт)

| Слой | Факт |
|---|---|
| Баг `ugc-audit` (WARNING) | `repository.ugc_pending_audit_candidates`: `materials.tags` — `varchar[]`, литерал — `text[]`; было `character varying[] && text[]`. Фикс: `COALESCE(m.tags, ARRAY[]::varchar[])::text[] && ARRAY['photo-material','scan-material']::text[]`; в логе `ugc-audit: кандидатов=0 поставлено=0 ошибок=0` (INFO) |
| `autoheal --mode recheck-all` | `run_title_recheck` — детерминированная проверка заголовков `approved`/`pending` по всей базе (`title_quality`: rename безопасных обрывов, `needs_rename`/`garbage` — только счётчики); `run_recheck_all` = заголовки + `run_tree` + `duplicate_material_pairs` + `run_storage` + `run_autoheal_fast` (watchdog/Vision/UGC/DeepSeek строго в остатке дневной квоты `ai/budget.py`); CLI `python -m scraper autoheal --mode recheck-all [--dry-run] [--limit N]` |
| `/health` scraper | новые поля `pipeline_held`, `telegram_held` (`locks.lock_is_held` без ожидания) — для soak-мониторинга |
| `scripts/soak_soft_reset.py` | `--dry-run`/`--apply` (только stdlib + `docker compose exec`): baseline `docs/soak_logs/baseline_<ts>.json`; сброс `web_sources` (активные не-TG: `last_crawled_at`, `etag`, `last_modified`, `last_new_item_at`, `empty_runs_count=0`, `last_status`, `last_error`, `run_requested_at=now()`), `crawled_pages` (валидаторы/`content_hash` → NULL), TG-курсоров (`tg_sync_checkpoint.json` `last_msg_id=0` с сохранением `documents`/`hashes`/`unique_ids`/`ingested`; `web_sources.last_message_id`/`last_sync_at`), `scheduler_state.json` (маркеры интервалов, `full_sync_progress`, SHA GitHub, курсоры discovery; активный `tg_discovery_cooldown_until` СОХРАНЯЕТСЯ), `github_mai_sync_checkpoint.json` (`done_repos=[]`), `retro_discover_etags.json` (`{}`), маркеров ревизии `materials` (`heal_retry_count=0`, `markup_quality='unknown'`, `moderation_note LIKE 'AI Vision:%' → NULL`); бэкапы state в `/app/.state/soak_backup_<ts>_*`; **ничего не удаляет** (таблицы, MinIO, volumes, квоты `llm_budget:*`, `.env` не трогаются) |
| `scripts/soak_monitor.py` | автономный наблюдатель (`--duration-minutes 240 --interval-minutes 5 --out-dir docs/soak_logs --compose-dir .`, только stdlib): `docker stats` 9 контейнеров, `/health/ready` + `/health` scraper, срез БД (materials/discovered_sources/queue/аномалии/crawl_runs/web_sources/новые за прогон), Redis (квоты/очереди/`rl:*`), MinIO↔`material_files` раз в час + 1-й/последний тик, дельта логов 9 контейнеров с группировкой по сигнатуре; пишет `soak_<ts>.jsonl`, печатает строку прогресса, обновляет `soak_<ts>_summary.md` после каждого тика и при `Ctrl+C` |
| `.gitignore` | добавлен `docs/soak_logs/` |

### Проверки (факт)

| Проверка | Результат |
|---|---|
| `scraper/tests/test_soak_prep.py` (**новый**) | **8 passed**: SQL-контракт + живой вызов `ugc_pending_audit_candidates`; `run_title_recheck`; `run_recheck_all`; CLI `--mode recheck-all`; `health_state.pipeline_held` |
| `scraper pytest tests -q` (isolated state) | **558 passed in 12.19s** |
| `python -m scraper autoheal --mode fast --dry-run` | `ugc_audit.candidates=0, errors=0`; WARNING `ugc-audit ... character varying[] && text[]` отсутствует |
| `python -m scraper autoheal --mode recheck-all --dry-run` | `titles: scanned=2190 renamed=0 needs_rename=20 garbage=0`; `tree: materials=2294 matched=78 subject_id=74`; `duplicates: file_hash_groups=0 phash_pairs=1`; `storage: objects=2190 orphans=0`; `errors=0` |
| `python scripts/soak_soft_reset.py --dry-run` | 32 активных не-TG источника (828 `crawled_pages`), 6 TG-каналов (`last_msg_id→0`), 34 ключа `scheduler_state.json`, маркеры `materials` 295/935/319; план не меняет БД/MinIO/Redis |
| Смоук `soak_monitor.py --duration-minutes 1 --interval-minutes 1` | созданы `.jsonl` (baseline+tick) и `_summary.md`; `[1/1 00:01] mat: 1845/345/147 \| disc: 44 \| errs: 0 \| warn: 0 \| ram_backend: 666.5M \| tick: fresh`; MinIO 2190/0/0; `pipeline_held=true`; секции 1–5 заполнены; тестовые файлы удалены |
| Живой стенд | 9/9 `Up`, `db`/`redis` `(healthy)`, `/health/ready` **200** |

### Ограничения и следующие шаги
1. 4-часовой прогон и `soak_soft_reset.py --apply` запускает пользователь (в этой сессии
   выполнялась только проверка `--dry-run` + 1-минутный смоук монитора).
2. Telegram: повторный проход порциями `TG_SYNC_CHUNK_MESSAGES=200`/канал за тик
   (`TG_SYNC_MINUTES=30`), паузы `TG_DELAY_MIN/MAX=2–5 с`, `telegram.lock`; канал с 12107
   сообщениями перечитается ≈ за 30.5 ч, за 4 часа — до 1600 самых старых сообщений на канал;
   дедуп-списки/`file_unique_id`/sha256 не сбрасываются (дублей нет).
3. `recheck-all` переименовывает только детерминированно «подрезаемые» заголовки; 20 коротких
   заголовков (`UGO01`, `КП 1`, …) остаются `needs_rename` (данные не портятся).
4. LLM/Vision в `recheck-all` — строго в остатке дневной квоты (`text_calls=74/800`,
   `vision_calls=122/300` на момент проверки).
5. Сырые логи soak-теста — `docs/soak_logs/` (`.gitignore`); итоговый отчёт — `docs/SOAK_TEST_REPORT.md`.
6. Пункт 5 Пакета H (WARNING `ugc-audit ... character varying[] && text[]`) — исправлено в Пакете I.

## 0.-38 Пакет H — глобальный автономный поиск источников и автопилот всех типов (2026-12-17)

Ветка `feature/scraper`. Миграций **нет**; живой `.env` не менялся (новые ключи — только в
`.env.example`/`.env.prod.example` с безопасными дефолтами); `docker compose down`/`-v` не
выполнялся, тома `pgdata`/`miniodata`/`hf_cache`/`tg_staging` не трогались;
`docker compose restart backend scraper`. Коммитов нет. Стенд: **9/9 `Up`**,
`db`/`redis` `(healthy)`, `/health/ready` **200**.

### Что теперь работает (факт)

| Слой | Факт |
|---|---|
| Глобальный TG-поиск | `tg_discovery.py`: `contacts.SearchRequest` под `telegram.lock` (занят → `skipped/telegram_lock_busy`), ротация 11 запросов по курсору (≤5/тик), пауза 3–5 с, `FloodWaitError` → `tg_discovery_cooldown_until = now+seconds+60` в `scheduler_state.json`, строгий фильтр `strict_tg_channel_filter`/`blacklist_hit` (мусор/боты/мемы/новости/«курсовые на заказ»/«маинчик», маркер МАИ + файлы/учебные слова по описанию и последним 8 постам) → `propose_candidate("telegram")` |
| Веб-поиск | `web_discovery.py`: DuckDuckGo HTML (`uddg=`-редиректы) + GitLab public projects (`/api/v4/projects?search=`, без токена), ротация 9 запросов (сайты, `site:mai.ru`, `site:disk.yandex.ru`, `site:yadi.sk`, `site:t.me`), пауза 2–4 с, таймаут 15 с, `make_client` (TLS `certifi+Минцифры`, без `verify=False`); `403/429/202`/капча → `status=rate_limited` без ретраев (GitLab при этом проверяется); `is_blocked_web_domain` + `strict_web_filter` (соцсети/биржи `author24/studwork/vse-sdal/homework/napishem/zachet/studopedia`, `studfile`/`infourok`/`multiurok`/`nsportal`/`cyberleninka`, новости, app stores, SSRF, файлы `/upload/iblock/`, `/login`), `known_source_hosts`; живые проверки: сайт `fetch_page`+маркеры МАИ+учебные слова, `t.me/s/<handle>` веб-превью (0 нагрузки на Telethon), Я.Диск — `GET` + листинг `cloud-api.yandex.net` |
| Маршрутизация URL | `discovery.classify_discovery_url`: `t.me`→`telegram`, `disk.yandex.ru/d`/`yadi.sk/d`→`cloud_folder`, `github.com/o/r`→`github`, прочее→`website` (строго CHECK-схема `discovered_sources`); починен латентный `NameError` (`urlsplit`) в `classify_external_url` |
| Ретро-проход | `retro_discover.py`: батч-чтение `materials`/`scraped_items_queue`/первых `document_chunks` + README/`.md` из `seed_repos` (GitHub API + `GITHUB_TOKEN`, ETag-кэш `.state/retro_discover_etags.json`), те же строгие фильтры, дедуп, `--dry-run`/`--apply`; CLI `retro-discover` |
| Я.Диск в сборе | `adapters/yandex_disk.py` (`run_yandex_source`: листинг, дедуп по `md5`/`sha256` из метаданных ДО скачивания, SSRF, лимит, ingest) + `crawler.run_source` роутит `adapter_name='yandex_disk'`; `source_commands.add_cloud_folder_source` создаёт `web_sources` (`edu_archive`/`yandex_disk`, `is_active=true`, `run_requested_at`) — планировщик реально подхватывает (`due_sources`) |
| Автопилот всех типов | `discovery_autopilot`: `evaluate_candidate` для `github`/`telegram`/`website`/`cloud_folder`; `_find_web_source` — точное сопоставление по `base_url`/`seed_urls`/`name="Сайт: <host>"` (папки Я.Диска не путаются); `_check_site_availability` — TLS `tls_ca.verify_value(None)`, ручные редиректы с SSRF на каждом хопе, `/login` → отказ, Я.Диск через cloud-api; approve ужесточён (маркеры МАИ или кириллица+edu); `_FOREIGN_NOISE_RE` += `мирэа`; `post_check_auto_sources` отключает неэффективные источники всех типов |
| Планировщик | `maybe_run_tg_discovery`/`maybe_run_web_discovery` в цикле `_tick_locked` (бюджет `SCRAPER_TICK_BUDGET_SECONDS`), интервалы 24 ч, флаги `TG_DISCOVERY_ENABLED`/`WEB_DISCOVERY_ENABLED`; маркер двигается только при `status=ok`; `FloodWait`/`rate_limited`/занятый lock → повтор на следующем тике |
| `/health` scraper | новые поля: `last_tg_discovery_at`, `last_tg_discovery_status` (`ok`), `last_tg_discovery_summary`, `last_web_discovery_at` (`null` — маркер не сдвинут при `rate_limited`), `last_web_discovery_status` (`rate_limited`), `last_web_discovery_summary`, `tg_discovery_cooldown_until` (`null`) |
| CLI | `web-discovery [--dry-run] [--max-queries N] [--queries "a|b"] [--no-verify]`; `tg-discovery [--dry-run] [--max-queries N]`; `retro-discover [--dry-run|--apply] [--max-repos N] [--max-rows N] [--max-candidates N]` |
| Настройки | `TG_DISCOVERY_ENABLED=true`, `TG_DISCOVERY_INTERVAL_HOURS=24`, `TG_DISCOVERY_MAX_QUERIES=5`, `WEB_DISCOVERY_ENABLED=true`, `WEB_DISCOVERY_INTERVAL_HOURS=24`, `WEB_DISCOVERY_MAX_QUERIES=5`, `WEB_DISCOVERY_GITLAB_ENABLED=true` (`.env.example`, `.env.prod.example`) |

### Проверки (факт)

| Проверка | Результат |
|---|---|
| `scraper/tests/test_packh_global_discovery.py` (**новый**) | 13 тестов: Telethon-моки `SearchRequest`/`GetFullChannel`/`FloodWait`/`telegram.lock`; DuckDuckGo/`uddg=`/`rate_limited`; блок-лист+SSRF+маршрутизация; ретро-извлечение/дедуп/фильтры; роутинг Я.Диска; гейты планировщика |
| `scraper pytest tests -q` (isolated state) | **550 passed in 11.04s** |
| `backend/tests/test_packh_autopilot_all_types.py` (**новый**) | **ИТОГ: OK (4 проверок)**: решения для 4 типов, disable всех типов, approve→адаптер/сайт, живой post-check dry+apply с очисткой |
| `test_packf_autopilot` / `test_discovery_pack_d` / `test_discovery_approve` | **OK (8)** / **OK (35)** / **OK (10)** |
| `test_packe_redteam` / `test_prod_architecture` / `compileall` | **OK (9)** / **OK (5)** / exit 0 |
| Живой `retro-discover --dry-run` | 996 текстов, 1150 ссылок (`website` 1147, `cloud_folder` 3), GitHub 20–21 запрос/10 репо (`not_modified=8` на повторе — ETag), 3 сайта-кандидата; `--apply` — все 3 отклонены живой проверкой (`no_edu_markers` ×2, `fetch_failed` ×1), 0 записей |
| Живой `web-discovery` | DuckDuckGo из IP контейнера — **HTTP 202** → `status=rate_limited` (0 ретраев); GitLab `search=МАИ` → 10 проектов → 3 кандидата `website` |
| Живой `tg-discovery --max-queries 2` | `status=ok`, `queries=2`, `found=10`, `previews=8`, `proposed=1` (`@calmobiro`), без FloodWait/Traceback; повтор через `scheduler.maybe_run_tg_discovery` — `ok`, `found=3`, `proposed=0` |
| `auto_decide_discovered --apply --ai-calls 5` | approve 3 (`auto:borderline_heuristic`), reject 1 (`auto:filter`, `foreign_false_positive` — РТУ МИРЭА), `ai_calls=0`; post-check проверено 33 / отключено 0 (`too_early`) |
| `discovered_sources` (SQL) | `github approved auto:high_confidence 29`, `github approved auto:borderline_heuristic 1`, `github rejected auto:filter 8`, `github rejected auto:borderline_ai 2`, `telegram approved auto:borderline_heuristic 1`, `website approved auto:borderline_heuristic 2`, `website rejected auto:filter 1` |
| Реальные эффекты approve | `web_sources #401 «Сайт: gitlab.com»` (`universal`, `is_active=true`, `run_requested_at`, `seed_urls` = 2 проекта GitLab); `@calmobiro` добавлен в `scraper/seed/tg_channels.yaml` (`approved`); 3 задачи в `scraper:sync_requests` |
| Живой стенд | 9/9 `Up`, `db`/`redis` `(healthy)`, `/health/ready` **200**, новые метрики в `/health` scraper; логи backend/scraper за окно — 0 `Traceback`/`\| ERROR`/`\| CRITICAL` |
| Уборка | тестовые `web_sources`/`discovered_sources`/`crawl_runs`/`scraped_items_queue` (QA-PackH) удалены; в БД остались только реальные находки живого прогона |

### Ограничения и следующие шаги

1. DuckDuckGo из IP контейнера отдаёт `HTTP 202` (anti-bot) — `web_discovery` штатно
   завершается `status=rate_limited` и повторяет на следующем тике; реальные находки веб-ветки
   сейчас идут через GitLab. При смене IP/прокси HTML-выдача DuckDuckGo включится без правок.
2. `retro-discover --apply` нашёл 3 сайта (`preduniversariy.mai.ru`, `mai.kaf801.ru`,
   `my.mai.ru`), но живая проверка их отклонила (`no_edu_markers` ×2, `fetch_failed` ×1) —
   строгие требования к маркерам/доступности работают как задумано.
3. `@calmobiro` («Конспекты МАИ», 3 подписчика, 0 файлов) одобрен `auto:borderline_heuristic`;
   если после реальных прогонов не даст учебных материалов — `post_check_auto_sources`
   отключит его (`auto:post_check_failed`) и уберёт из `tg_channels.yaml`.
4. `website`-кандидаты GitLab оба легли в один источник `Сайт: gitlab.com` (`add_site_source`
   ключуется по хосту, `seed_urls` = оба проекта) — post-check считает статистику по этому
   источнику.
5. `autoheal` при старте пишет WARNING `ugc-audit: выборка pending UGC не удалась
   (character varying[] && text[])` — существующая проблема вне Пакета H (на discovery не влияет).
6. Прод-образы `backend`/`scraper` не пересобирались (кэш HF/тома не трогались); новые
   переменные имеют безопасные дефолты в коде.

## 0.-37 Пакет G — финальная продуктовая полировка перед боевым VPS (2026-12-16)

Ветка `feature/scraper`. Миграций **нет**; живой `.env` не менялся (новые ключи — только в
`.env.example`/`.env.prod.example` с безопасными дефолтами); `docker compose down`/`-v` не
выполнялся, тома `pgdata`/`miniodata`/`hf_cache`/`tg_staging` не трогались;
`docker compose restart backend`, `frontend` пересоздан (`up -d --no-deps frontend` — применён
passthrough env `VITE_*`). Коммитов нет. Стенд: **9/9 `Up`**, `db`/`redis` `(healthy)`,
`/health/ready` **200**.

### Что теперь работает (факт)

| Слой | Факт |
|---|---|
| OG-превью (backend) | `app/routers/og.py` (`/og/default`, `/og/m/{id}`, `/og/teachers/{id}`, `/og/forum/{id}`): `html.escape` всех строк, только `approved` (иначе нейтральный шаблон без названия), `mask_contacts` (e-mail в `og:description` не попадает), `og:type=article/profile`, `twitter:card=summary`, `Cache-Control: public, max-age=300`; `og:url` = `PUBLIC_WEB_URL`, иначе `X-Forwarded-Proto`+`Host` запроса (Caddy) |
| Caddy | 4 `handle`-блока: `User-Agent` (`TelegramBot\|WhatsApp\|vkShare\|Discordbot\|Twitterbot\|facebookexternalhit\|Slackbot`) + `path_regexp` (`^/m/\d+$`, `^/teachers/\d+$`, `^/forum/\d+$`, `/`) → `rewrite * /og{path}` / `/og/default` → `reverse_proxy backend:8000`; браузеры — SPA; `caddy validate` — `Valid configuration` |
| Форма отзыва (сайт) | `TeacherDetailPage`: оценка 1–5, текст (5…2000, счётчик), «Отправить» → `POST /teachers/{id}/reviews` (`{rating, text}` — тот же контракт, что у бота F2); 201 → toast «Отзыв опубликован» + отзыв сразу в списке и `reviews_count +1`; 409 → «Вы уже оставляли отзыв этому преподавателю»; 422 → текст причины цензуры; 429 → «Слишком много запросов, попробуйте позже»; бейдж источника `bot:review` → «сайт / бот» |
| Favicon и мета | `frontend/public/favicon.svg` (бейдж SD + дельта-крыло), `index.html`: `<title>` «STUDENT DUMP — База знаний студентов МАИ», description, `theme-color`, базовые `og:*`/`twitter:*` |
| `document.title` | хук `usePageTitle`: Главная, Дерево МАИ, Библиотека, Преподаватели, ИИ-поиск, Форум, карточки материала/преподавателя/ветки, Загрузка, Кабинет, новая тема, 404 → «Страница · STUDENT DUMP» |
| «Поделиться» | `ShareButton` (Clipboard API + fallback `textarea`/`execCommand` для HTTP, toast «Ссылка скопирована») на `/m/:id`, `/teachers/:id`, `/forum/:id` |
| Telegram-бот | `VITE_TG_BOT_URL` (`lib/env.ts`): кнопка в блоке действий на главной, ссылка в футере и в окне «Правила»; пусто — блоки скрыты (сборка не ломается). В прод-compose проброшено build-arg'ами `proxy` → `frontend/Dockerfile.prod` |
| Пустые состояния | `/library` — «Спросить ИИ-поиск» (с текущим `q`) + «Загрузить конспект»; `/teachers` — «Спросить ИИ-поиск» + «Открыть дерево МАИ»; `/forum` — «Создать первую тему» + «Спросить ИИ-поиск» |
| Футер и право | На всех страницах: дисклеймер UGC («неофициальная площадка… не является официальным ресурсом МАИ»), кнопка «Правила и правообладателям» → модалка (что такое STUDENT DUMP, как пожаловаться, ПДн, правообладателям, контакты из `VITE_CONTACT_URL`/`VITE_TG_BOT_URL`) |
| Прод-ссылки | в `docker-compose.prod.yml` `PUBLIC_WEB_URL`/`CORS_ORIGINS` — обязательные `${VAR:?…}` (было `:-http://localhost`), `bot` тоже; в `og.py`/Caddyfile зашитого `localhost` нет |

### Проверки (факт)

| Проверка | Результат |
|---|---|
| `backend/tests/test_packg_og.py` (**новый**) | **ИТОГ: OK (2 проверок)** — `og_live` (реальные approved материал/преподаватель, общее превью, `pending`/`rejected`/несуществующие id без утечки, экранирование `<script>&"` в материале/преподавателе/ветке, маска e-mail, `pending`-ветка и `pending`-пост скрыты, `og:url` = `https://dump.example.com/m/{id}` при `Host`+`X-Forwarded-Proto`), `caddyfile_routes` (SKIP в контейнере — корень не смонтирован; синтаксис проверен `caddy validate`) |
| `test_packf2_bot_parity` | **ИТОГ: OK (42 проверок)** |
| `test_censorship` / `test_packe_redteam` | **ИТОГ: OK (14 проверок)** / **ИТОГ: OK (9 проверок)** |
| `test_prod_architecture` | **ИТОГ: OK (5 проверок)** |
| `compileall` (backend app/tests) | exit 0 |
| `frontend npm run build` | `tsc` 0 ошибок, `✓ built in 45.78s`, JS 412.37 kB / gzip 116.44 kB, CSS 40.17 kB / gzip 8.29 kB |
| Сборка с `VITE_*` | отдельный `vite build` с `VITE_TG_BOT_URL`/`VITE_CONTACT_URL` — URL присутствуют в бандле |
| `caddy validate` | `Valid configuration` (EXIT=0) |
| `docker compose config -q` | dev — exit 0; prod с временным `.env.prod` (из `init_prod_env.py`) — exit 0, `VITE_TG_BOT_URL: ""` в build args; без `PUBLIC_WEB_URL`/`CORS_ORIGINS` — явная ошибка интерполяции; временные файлы удалены |
| Playwright (dev 5173) | 0 JS-ошибок/`pageerror` (только ожидаемые сетевые 409/422 при негативных проверках формы); `document.title` на всех страницах; футер + модалка «Правила»; «Поделиться» → toast «Ссылка скопирована»; форма отзыва: публикация (toast + список) → 409 → 422; пустые состояния `/library?q=qxzvbnm`, `/teachers?q=…`, `/forum` |
| Живой стенд | 9/9 `Up`, `db`/`redis` `(healthy)`, `/health/ready` **200**, `GET /og/m/661` → 200 с `og:title`/`og:description`/`og:url`, `/favicon.svg` → 200 |
| Уборка | тестовый отзыв `QA-PackG…` удалён (id 13720), `teachers.reviews_count` для 319 восстановлен (3 → 2), тестовая ветка 104 удалена, `rl:*` в Redis — 0, временные `.env.prod*` и логи — удалены |

### Ограничения и следующие шаги

1. `VITE_TG_BOT_URL`/`VITE_CONTACT_URL` — переменные **сборки** фронтенда: в dev-контейнере
   значения применяются при пересоздании (`docker compose up -d frontend`), в проде — при
   `up -d --build proxy`; пустое значение скрывает соответствующие блоки интерфейса.
2. Живой `.env` не менялся; `PUBLIC_WEB_URL` на стенде берётся из дефолта `config.py`
   (`http://localhost:5173`), поэтому `og:url` в dev строится от `Host` запроса; в проде
   значение обязательно в `.env.prod` (иначе прод-compose не стартует).
3. Telegram кэширует превью ссылок: после смены метаданных старое превью может держаться
   (`Cache-Control: max-age=300` + кэш самого Telegram).
4. `caddyfile_routes` в `test_packg_og.py` пропускается внутри контейнера (корень репозитория
   не смонтирован) — в CI/локально проверяется статически; синтаксис подтверждён `caddy validate`.
5. `POST /teachers/{id}/reviews` по-прежнему пишет `source_url="bot:review"` и для сайта
   (единый контракт с ботом), поэтому дедуп `409` работает между сайтом и ботом.

## 0.-36 Пакет F2 — Telegram-бот как карманный двойник сайта (2026-12-16)

Ветка `feature/scraper`. Миграций **нет**; живой `.env` не менялся (только дефолты:
`BOT_AI_RATE_PER_MINUTE=5`, `review_rate_per_token_hour=5`, `review_rate_per_ip_hour=20`,
`review_rate_per_day=100`); `docker compose down`/пересоздание не выполнялись, тома
`pgdata`/`miniodata`/`hf_cache`/`tg_staging` не трогались; `docker compose restart backend bot`.
Коммитов нет. Стенд: **9/9 `Up`**, `db`/`redis` `(healthy)`, `/health/ready` **200**.

### Что теперь работает (факт)

| Слой | Факт |
|---|---|
| Модули бота | `backend/app/bot_routers/`: `common.py`, `tree.py`, `library.py`, `teachers.py`, `ai_search.py`, `forum.py`, `cabinet.py`, `__init__.py` — отдельные `aiogram.Router` без импорта `bot.py`; подключены в `bot.py` (`dp.include_router`) и командами на `dp` (собственные хэндлеры `Dispatcher` приоритетнее роутеров, иначе `/tree`… перехватывал `unknown_command`) |
| Нижнее меню и команды | `ReplyKeyboardMarkup` 4×2: `🌳 Дерево МАИ`, `📚 Библиотека`, `🤖 ИИ-поиск`, `👨‍🏫 Преподаватели`, `💬 Форум`, `➕ Загрузить`, `🎓 Кабинет`, `🔍 Поиск`; `bot.set_my_commands` при старте (`setup_bot_commands`): `/start`, `/tree`, `/library`, `/ai`, `/teachers`, `/forum`, `/upload`, `/cabinet`, `/cancel` |
| FSM-устойчивость | `main_menu_dispatch` (`StateFilter("*")`, `F.text.in_(MAIN_MENU_BUTTONS)`) и `/cancel` объявлены раньше FSM-хэндлеров текста и общего поиска: `state.clear()` → сразу открывается раздел; текст кнопки меню не улетает в ИИ/ветку/фильтр |
| 🌳 Дерево МАИ | институты (12, пагинация) → группы института (курсы, поиск по шифру через FSM `tr:gq:`, пагинация) → предметы группы (`/structure/groups/{gid}/subjects`) → карточка предмета (`tr:sb:`) → материалы (`tr:sm:`, кнопки `mt:<id>`) и преподаватели (`tr:st:`, кнопки `tc:v:<id>`); плюс «📚 Предметы института» (`/tree/institutes/{id}/subjects`); «⚡ Моя группа» из профиля |
| 📚 Библиотека | фильтры институт/предмет (`/directory/subjects?with_materials=true` → ~76 предметов)/тип/поиск (`lb:*`), пагинация; карточка `mt:<id>`: название/предмет/институт/тип/преподаватель/описание/файлы+размеры; **скачивание в чат** ≤ 45 МБ через `GET /materials/download/{key}` → `send_document(BufferedInputFile)`, >45 МБ → ссылка `/api/materials/download/...` + `/m/<id>`; избранное (`mt:f:`), жалоба (`mt:r:`/`mt:rp:`: `broken_file`/`wrong_meta`/`trash`/`pii` → `POST /reports` с авто-триажем F1), «🌐 Открыть на сайте»; в текстовом поиске бота под выдачей кнопки `1`–`5` (`mt:<id>`) |
| 🤖 ИИ-поиск | `/ai вопрос` и интерактивный режим; `guard_bot_query` до сети (запрещённый запрос → 0 вызовов LLM), `ChatThrottle` (5/мин на чат), `typing` + «⏳ Ищу в базе и формирую ответ...», `GET /search/ai` (таймаут 180 c), HTML-экранирование, разбивка ответа ≤ 4000 с сохранением HTML-сущностей, кнопки источников `mt:<id>` и преподавателей `tc:v:<id>`, обработка 429 с `Retry-After` |
| 👨‍🏫 Преподаватели | поиск по фамилии (FSM) и по институту/предмету (пагинация), карточка (кафедра/институт/предметы/средняя оценка по отзывам), «💬 Отзывы» (`approved`, контакты уже замаскированы), «📄 Материалы» (`mt:<id>`), «✍️ Оставить отзыв» (оценка 1–5 → текст → `POST /teachers/{id}/reviews`); мат/жёсткий блок → 422 в чат, 429 с повтором |
| 💬 Форум | список веток, ветка с ответами (пагинация), «✍️ Новая ветка» (заголовок → текст), «💬 Ответить»; `POST /threads` и `POST /threads/{id}/posts` через автопилот F1: нормальные посты публикуются сразу, мат и сокращатели (`bit.ly`) → 422 в чат без падения |
| 🎓 Кабинет | профиль (`GET/PUT /me/profile`) по детерминированному `anon_token` (`tg + sha256("telegram-bot:{id}")[:40]` — тот же механизм cookie сайта), институт/группа/курс, счётчик избранного; «🎓 Выбрать / сменить группу» (поиск по шифру + выбор по институту), «⭐ Моё избранное» (`/me/favorites`, пагинация, `mt:<id>`, удаление `cb:fd:`), «📚 Материалы моей группы» (1 клик → предметы группы) |
| Изоляция пользователей | бот шлёт `X-TG-User-Id` и `X-Forwarded-For` = псевдо-IP `198.18.x.y` по `telegram_user_id` (контейнер `bot` — доверенный прокси; диапазон не входит в `TRUSTED_PROXIES`): лимиты `/search`, `/search/ai`, `/threads`, `/reports` и профиль/избранное изолированы per-user |
| Загрузка | `➕ Загрузить` / `/upload`: подсказка «киньте файл/фото/альбом», лимит 20 МБ на Bot API → веб-форма `/upload`; статус `pending` — «принято на автоматическую проверку (модерацию) — появится в библиотеке сразу после авто-аудита» |
| Backend | `POST /teachers/{id}/reviews` (201): цензура (мат/жёсткий блок → 422), `mask_contacts`, дедуп `review_hash` (409), `review_rate_limiter` (namespace `review`: 5/час на пользователя, 20/час на IP, 100/сутки), `moderation_status='approved'`, `reviews_count += 1` |
| Безопасность/лимиты | все `callback_data` ≤ 64 байт (`btn()` проверяет), `esc()` на всех динамических строках, `safe_edit` игнорирует `message is not modified` и всегда вызывает `callback.answer()`, тексты ≤ 4000, подписи ≤ 1024 |

### Проверки (факт)

| Проверка | Результат |
|---|---|
| `backend/tests/test_packf2_bot_parity.py` (**новый**) | **ИТОГ: OK (42 проверок)** ×2 прогона (живой `Dispatcher`+`FakeSession`+живой backend): меню/`set_my_commands`, дерево, библиотека+`with_materials=true`+пагинация, карточка, реальное `send_document` (605 Б, `Учебный_материал_5.md`), fallback >45 МБ (материал 1078), жалоба `broken_file` (авто-триаж), ИИ (0 вызовов на мат, мок ответа с кнопками `mt:`/`tc:`, 429), преподаватели (отзывы без e-mail, мат → 422, публикация), форум (ветка+ответ, мат/`bit.ly` → 422), кабинет (группа, избранное, изоляция `USER2`), FSM-переключения, HTML `<>&`, все `callback_data` ≤ 64 байт, очистка |
| `test_bot_routing` | **ИТОГ: OK (25 проверок)** |
| `test_packe_bot_live` | **ИТОГ: OK (28 проверок)** (адаптирован: при пустой очереди `discovered_sources` создаёт 2 временных кандидата и удаляет их) |
| `test_bot_api_urls` | **ИТОГ: OK (4 проверок)** |
| `test_tg_upload_flow` | **ИТОГ: OK (6 проверок)** |
| `test_discovery_pack_d` / `test_packf_autopilot` | **OK (35)** / **ИТОГ: OK (8 проверок)** (контрактные `SKIP` в контейнере — repo-root не смонтирован) |
| `test_censorship` / `test_packe_redteam` | **ИТОГ: OK (14 проверок)** / **ИТОГ: OK (9 проверок)** |
| Доп. регрессия | `test_api_smoke` — **OK**; `test_teacher_card_subjects` — **OK** |
| `compileall` (backend app/tests) | exit 0 |
| Живой стенд | 9/9 `Up`, `db`/`redis` `(healthy)`, `/health/ready` **200**; `bot` 153 MiB, `backend` ~1.0 GiB, `scraper` 138 MiB |
| Логи | `bot`/`backend`: 0 `Traceback`/`CRITICAL`; в `bot` только сетевые `TelegramNetworkError` (среда, как в Фазе 24/Пакете F1) |
| Уборка | `threads` 0 / `posts` 0, `teacher_reviews` с `source_url='bot:review'` 0, жалобы из бота 0, тестовые `anon_profiles`/`anon_favorites`/`anonymous_users` удалены, `materials` 661 восстановлен (`downloads=0`, `approved`), `rl:*` в Redis — 0, `discovered_sources` candidate 0 (30 approved / 10 rejected — состояние F1) |

### Ограничения и следующие шаги

1. Очередь `discovered_sources(status='candidate')` пуста (автопилот F1: 30 approved / 10 rejected),
   поэтому `test_packe_bot_live` при необходимости создаёт 2 временных кандидата на время прогона.
2. В логе `bot` периодически появляются сетевые `TelegramNetworkError`/`ConnectError` к
   `api.telegram.org` (среда/сеть, не новый код); `ReadTimeout` в окне рестарта `backend`
   также сетевой шум.
3. Файлы > 45 МБ в Telegram не отправляются (лимит Bot API) — бот отдаёт ссылку
   `/api/materials/download/{key}` и страницу `/m/<id>`.
4. Отзывы преподавателей из бота публикуются сразу (`approved`), проходят цензуру (мат/жёсткий
   блок → 422) и маскировку контактов; отдельной ручной модерации для них нет.
5. `BOT_AI_RATE_PER_MINUTE` и лимиты отзывов добавлены дефолтами в `config.py`; живой `.env`
   не редактировался (для кастомных значений — `docker compose up -d --force-recreate bot backend`).

## 0.-35 Пакет F1 — полная автоматизация (автопилот источников/модерации), баги библиотеки, эксплуатационные хвосты (2026-12-16)

Ветка `feature/scraper`. Миграций **нет**; `.env` не менялся (только `.env.example`),
`docker compose down`/пересоздание не выполнялись, тома `pgdata`/`miniodata`/`hf_cache`/
`tg_staging` не трогались; `docker compose restart backend worker worker-bulk bot scraper`
(+ `scraper` повторно после правки ретрая автопилота). Коммитов нет. Стенд: **9/9 `Up`**,
`db`/`redis` `(healthy)`, `/health/ready` **200**.

### Что теперь работает (факт)

| Слой | Факт |
|---|---|
| Discovery-фильтр | `discovery.strict_github_filter`: кириллица+учёба / шифры `М1О..М12О`/`m3o`/`m8o` / `маи`/`май`/`московский авиационный` / `mai`+учебные слова; иностранные ложняки (`balajivis/mai-*-labs`, `Chiang Mai University`, `skeleton`, `Modern AI Pro`) отсекаются; лимит `MAX_REPOS_PER_AUTHOR=4`; сортировка по звёздам/размеру |
| Автопилот источников (контур 1) | `services/discovery_autopilot.py` + `POST /internal/discovery/auto_decide` + `seeds/auto_decide_discovered.py` (dry-run/`--apply`): `auto:filter` (SSRF/HTTP/иностранцы/пустые/спам/без маркеров), `auto:high_confidence` (регистрация через `approve_discovered_source`, SSRF для сайтов/облаков), `auto:borderline_heuristic` / `auto:borderline_ai` (≤5 AI-вызовов за проход, при исчерпанном бюджете — `wait`), `AUTO_DISCOVERY_DECIDE=true` |
| Автопилот источников (контур 2) | `post_check_auto_sources`: `decided_by LIKE 'auto:%'` + 2+ прогона/3+ элемента и 0 принятых материалов или >80% отсева → отключение (`is_active=False`, `status='rejected'`, `decided_by='auto:post_check_failed'`, github — удаление из `seed_repos`, telegram — из YAML/`tg_chats.txt`) |
| 40 кандидатов `discovered_sources` | dry-run → `--apply`: **approve 30** (`auto:high_confidence` 29 + `auto:borderline_heuristic` 1; `seed_repos` 18→48), **reject 10** (`auto:filter` 8 + `auto:borderline_ai` 2: `kirillbel/mai-aida-2`, `kirillbel/mai-cuda-cp`), `ai_calls=2`; post-check: проверено 30, отключено 0 (`too_early`) |
| Бот-дайджест | при автопилоте — тихая сводка «🤖 Автопилот: +N источников, -M отсеяно» не чаще раза в сутки (endpoint `/summary` отдаёт `auto_approved/auto_rejected`); `TG_DISCOVERY_DIGEST_AUTO_NOTIFY=false` по умолчанию; `/discover`/`/mod`/`/reports` — резерв |
| Форум | `services/forum_moderation.py`: `approved` или `422` (без `pending`): мат/18+/казино/фишинг → 422; `bit.ly`/`tinyurl`/`clck.ru`/рефералки/инвайты → 422; белые домены (`mai.ru`, `github.com`, `disk.yandex.ru`, `wikipedia.org`…) → сразу `approved`; прочие внешние ссылки → цензура + эвристики спама + (при бюджете) короткий AI-чек в `to_thread` |
| UGC | `services/ugc_audit.py` + `worker._index_text`: `pending` только на время фоновой проверки → `audit_ugc` (цензура метаданных, `mask_pii` телефон/e-mail/паспорт, DeepSeek-аудит под стоп-краном, нормализация заголовка/предмета) → `approved` или `rejected` с удалением MinIO/`material_files`/чанков; бюджет исчерпан → `pending` + `autoheal.run_ugc_pending_audit` (в `fast`/`deep`) доберёт на след. день |
| Жалобы | `reports_service`: `broken_file` → проверка MinIO (`stat_object` в потоке): битый/нет → карантин + `auto_quarantined`, целый → `dismissed`; `trash`/`other`/`pii` → усиленная цензура/ПДн (`_triage_abuse`): hard → карантин, мат → `[***]`, телефон/e-mail/паспорт → `[скрыто]` + `auto_fixed` |
| Заголовки | `title_quality.py` (backend+scraper): `is_garbage_title` (`EdF 'rii2s*9'sa+egF ii`), `is_broken_title` (`… анализу за`, `… по (на уровне`, `… им. М.В`), `clean_broken_title`; false-positive защита (формулы `U(x,t)=…`, `№6. СЛАУ: фср [Фото, 3 стр.]`, `Чертежи деталей: (04.1…)`) |
| Причина бага «Материаловедение» | алиас `материалы` у subject 21 + форум-топик TG «Учебные материалы» → `SubjectIndex.match(topic_title)` → 181 материал с «Материаловедение» + «Институт №9» (департамент 903 → институт 9). Исправлено: `_GENERIC_ALIAS_KEYS` в `classify_index.py` (алиасы `материалы/материал/учебные материалы/пособия/лекции/…` не матчатся) |
| Чистка БД | `seeds/fix_library_quality.py --apply`: 3 OCR-мусора → `rejected` (+3 объекта MinIO удалено, `material_files` 0), 15 переименований, 163+1 снятие ложного «Материаловедение»/«Институт №9», 14 перепривязок предмета (Линейная алгебра, Философия и др.); осталось approved с «Материаловедение» — 2 (реальные: «Шероховатость поверхностей», «laboratory 4» про марки стали) |
| Фильтр предметов | `GET /directory/subjects?with_materials=true` → **76** предметов (было 1662); `LibraryPage` передаёт флаг; новый сбор не пропускает мусорные заголовки (`material_naming.clean_material_fields`, `worker._index_text`) |
| `CTRL K` | бейдж убран из `HeaderSearch.tsx` (хоткей `Ctrl+K` остался; `npm run build` OK, 45.84 c, JS 398.68 kB / gzip 112.76 kB) |
| Планировщик | `SCRAPER_TICK_BUDGET_SECONDS=600`: обход сайтов/TG обрывается по бюджету (остальные — на след. тик, авто-TG откладывается); `_run_autoheal_tasks` (+watchdog `processing`) и `maybe_run_auto_decide` — в НАЧАЛЕ тика и при занятом `pipeline.lock`; ошибка автопилота не двигает маркер интервала |
| `/health` скрапера | `tg_sources_active=6` (учитываются TG-источники с `tg_chat_id`, даже при `is_active=false`); `sources_active=31`, `last_auto_decide_status=ok` |
| XFF-спуфинг | `deploy/Caddyfile`: `header_up X-Forwarded-For {remote_host}` (перезапись); `client_ip` берёт правый (последний) адрес XFF от доверенного прокси; не-доверенный пир XFF игнорирует |
| Non-root права | `backend` prod: `/scraper/seed`, `/scraper/.state` создаются и `chown app:app` (без этого `/add_tg` и пост-чек автопилота падали бы `PermissionError`); `scraper` prod: `/app/seed`; `.state`, `/staging`, HF_HOME, `/tmp` (CA-бандл) — под `app` (uid 10001) |
| Скрипты/бэкапы | `bash -n backup.sh restore.sh` OK, `init_prod_env.py` py_compile OK; живой `pg_dump -Fc` 301 МБ (заголовок PGDMP, `pg_restore --list` 56 записей TABLE) + `mc mirror` 1002.53 MiB — валидны, временные файлы удалены; `caddy validate` — `Valid configuration` |

### Проверки (факт)

| Проверка | Результат |
|---|---|
| `scraper pytest tests -q` (изолированный state) | **537 passed in 12.22s** (+5 `test_subject_generic_alias.py`) |
| backend `tests/test_packf_autopilot.py` (**новый**) | **ИТОГ: OK (8 проверок)** (2 контрактных `SKIP` внутри контейнера — repo-root не смонтирован; XFF-логика и Dockerfile/Caddy проверяются статически + в CI) |
| backend `test_censorship` | **ИТОГ: OK (14 проверок)** (обновлён под автопилот форума; live: `bit.ly` → 422, `mai.ru` → 201 `approved`) |
| backend `test_packe_redteam` | **ИТОГ: OK (9 блоков)** (censorship_forum: bit.ly→422 без записи в БД, mai.ru→approved; rate_limits — редко мигает на границе минуты) |
| backend регрессия | `test_reports` 27, `test_reports_heuristic` 3, `test_ugc_pipeline` 12, `test_prod_architecture` 5, `test_moderation_isolation` 21, `test_discovery_pack_d` 35, `test_discovery_approve` 10, `test_media_vision_gate` 16, `test_privacy` 14, `test_hardening_b1` 11, `test_phase10_fixes` 9, `test_deepseek_policy` 10, `test_security_p0` 9, `test_queue_reliability` 5, `test_ugc_layers` 8, `test_moderation_view` 8, `test_qa_batch2` 9, `test_material_naming` 9, `test_chunk_filters` OK, `test_worker_llm` 6, `test_teacher_card_subjects` OK |
| `compileall` (backend app/tests, scraper scraper/tests) | exit 0 |
| `frontend npm run build` | exit 0, `tsc` 0 ошибок, `✓ built in 45.84s`, JS 398.68 kB / gzip 112.76 kB |
| Живой стенд | 9/9 `Up`, `db`/`redis` `(healthy)`, `/health/ready` **200**, `/health` scraper `tg_sources_active=6` / `last_auto_decide_status=ok`; логи за окно — 0 `Traceback`/`ERROR`/`CRITICAL` |
| Уборка | тестовые `materials`/`user_reports` (QA-PackF, packf) — 0, MinIO `tests/` — пусто, Redis `rl:*` — 0, `pending` UGC (web/bot) — 0 |

### Ограничения и следующие шаги

1. Post-check автопилота (`auto:post_check_failed`) на текущих 30 одобренных источниках ещё не
   сработал: `verdict=wait (too_early)` — нужно 2 реальных прогона/3 элемента; `seed_repos` уже
   пополнен (18→48), scraper обрабатывает очередь `sync_requests` по 3 репозитория за тик в
   пределах бюджета `SCRAPER_TICK_BUDGET_SECONDS=600`.
2. 20 материалов в approved имеют короткие/неполные заголовки (`UGO01`, `КП 1`, `Upr 1`…) —
   `fix_library_quality` помечает их `needs-rename` (без порчи данных), переименование — задача
   автохила/профилировщика.
3. Vision-хвост `pending` (≈345, сканы/фото scraper) по-прежнему ждёт суточной квоты
   `VISION_MAX_CALLS_PER_DAY=300`; UGC-аудит (web/bot) в этот `pending` не входит.
4. Шлюз `AUTO_DISCOVERY_DECIDE=false` или `TG_DISCOVERY_DIGEST_AUTO_NOTIFY=true` возвращает
   ручной `/discover` и старые напоминания без пересборки образов (env читается при старте).
5. Prod-образы `backend`/`scraper` не пересобирались (кэш HF/тома не трогались): права non-root
   на `/scraper/seed` и `/app/seed` применятся при следующем `docker compose ... up -d --build`.
6. `test_packe_redteam::rate_limits_429` (автодополнение, 120/мин) редко мигает на границе
   минутного окна — не связано с Пакетом F1 (повторный прогон — OK).

## 0.-34 Пакет E — боевые фиксы (роутинг бота, TLS Минцифры), сквозной QA, аудит, стресс-тест, Red-Team (2026-12-16)

Ветка `feature/scraper`. Применена миграция **`e9a4b6c2f1d3`** (`alembic upgrade head`,
`alembic current` = `e9a4b6c2f1d3 (head)`). `.env`/compose не менялись, `docker compose down`
не выполнялся, тома `pgdata`/`miniodata`/`hf_cache`/`tg_staging` не трогались;
`docker compose restart backend bot worker worker-bulk scraper frontend`. Коммитов нет.
Живой стенд: **9/9 Up**, `db`/`redis` `(healthy)`, `/health/ready` **200**.
Полный отчёт — `docs/STRESS_TEST_REPORT.md`.

### Что теперь работает (факт)

| Слой | Факт |
|---|---|
| Роутинг бота | `cmd_discover` объявлен ВЫШЕ `handle_message`; поиск: `F.text, ~F.text.startswith("/"), StateFilter(None)`; catch-all `unknown_command`; FSM-текст `~F.text.startswith("/")`; чужому `/discover` — «⛔ Команда доступна только администратору» |
| TLS Минцифры РФ | `deploy/certs/russian_trusted_{root_ca,sub_ca,ca}.pem` (+ `scraper/certs`, `backend/certs`); `tls_ca.py` в scraper и backend (`certifi` + Russian Trusted Root/Sub CA, кешируемый `SSLContext`, `verify_value`, `configure_ca_env`); `make_client`/адаптеры/`tg/collector` без `verify=False`; Dockerfile ставят PEM в системный store; `crawl-preview https://mai.ru/education/` работает **без `--insecure`** |
| Фронт: длинный запрос | `maxLength=200` + обрезка в `LibraryPage`/`HeaderSearch`/`api.ts::getMaterials` — 0×422 |
| Чанки | миграция `e9a4b6c2f1d3`: удалены 15 дублей (материал 2254) + `UNIQUE INDEX uq_document_chunks_material_content_md5 (material_id, md5(content))`; `worker._index_text` → `ON CONFLICT DO NOTHING`; дублей 0 |
| MinIO | 1 исторический сирота (605 965 Б) удалён; `create_material_record` при сбое чистит ВСЕ загруженные ключи; objects 2113 == files 2113 (orphans 0, missing 0) |
| NUL-санитайз | `app/services/text_safety.py` (`strip_nul`, `sanitize_query_string`, `sanitize_body`, `NulSafeModel`); middleware query-string в `main.py`; `NulSafeModel` у 12 входных схем; NUL-стрип в `ugc_pipeline._clean_text` и `reports_service`; NUL больше не даёт 500 |
| Dev-фронт | `npm ci` + restart → **Vite 7.3.8 / react-router-dom 7.18.7**; смоук 5173 чистый |

### Проверки (факт)

| Проверка | Результат |
|---|---|
| `backend/tests/test_bot_routing.py` (**новый**) | **OK (25 проверок)** |
| `backend/tests/test_packe_bot_live.py` (**новый**) | **OK (27 проверок)**: все 40 реальных кандидатов `/discover`, админ-команды + SSRF, поиск/мат/throttle, FSM, UGC-документ/альбом/>20МБ/ошибка `_send_ugc` |
| `backend/tests/test_packe_redteam.py` (**новый**) | **OK (9 блоков)**: 403, fuzzing 0×500, 4 контура цензуры, вредоносные UGC-файлы + EXIF, 429/Retry-After, SSRF approve, маска отзывов/карантин |
| `backend/tests/stress_qa_suite.py` (**новый**) | **OK**: 900 запросов, 11.49 c, **78.3 RPS**, p50 284.7 / p95 499.45 / max 814.36 мс, **0×5xx**; скачивание 68 МБ: 15 полных + 15 обрывов (0 ошибок); пробы `/health` p95 40.7 мс, `/search` p95 88.3 мс; PG peak active 11 (после 1, idle 5→9); RAM 558.9→700.3→683.9 МБ (cgroup), `docker stats` без утечек |
| Сайт (Playwright, prod Caddy 18080, desktop+mobile) | 0 `console.error`/`pageerror`, 0 CSP-нарушений; `/internal/*` и `/api/internal/*` → 403; deep-links + F5 → 200; mobile overflow=false |
| `scraper pytest tests -q` (isolated state) | **532 passed in 14.72s** (+6 `test_russian_ca.py`, +16 `test_packe_security.py`) |
| backend регрессия | `test_api_smoke` OK; `test_hardening_b1` 11, `test_security_p0` 9, `test_ugc_layers` 8, `test_censorship` 13, `test_privacy` 14, `test_ugc_pipeline` 12, `test_media_vision_gate` 16, `test_moderation_isolation` 21, `test_queue_reliability` 5, `test_phase10_fixes` 9, `test_deepseek_policy` 10, `test_prod_architecture` 5 |
| `compileall` / `frontend npm run build` | exit 0 / 0 ошибок, `✓ built in 47.37s`, JS 398.79 kB (gzip 112.78 kB) |
| Сбор (живые проверки) | `crawl-preview` mai.ru/institutes.mai.ru/mai-sten.online — 0 ошибок; GitHub token: core 5000, ETag 304 без квоты, git tree 200; `file_unique_id` живой insert→find→delete OK |
| Целостность БД/MinIO | дублей чанков 0; `approved` без файлов/tsv 0; `rejected` с файлами/чанками 0; MinIO orphans/missing 0; ПДн/email 0; Vision-хвост `pending` 341 и `approved` без Vision 463 (300/300 за сутки) |
| Уборка | `threads`/`posts` 0, тестовые `materials`/`user_reports`/`discovered_sources` удалены, `rl:*` 0, `/search?q=физика` → 200, временный Caddy-контейнер/образы удалены |

### Ограничения и следующие шаги

1. `vision_calls=300/300` за 2026-12-16 МСК — Vision-хвост (341 `pending` + 463 `approved`
   медиа без Vision) доберётся после 00:00 МСК (лимит не менялся).
2. Внешний транспортный флуд Telegram (`HTTP 429`/`InvalidBufferError`) в одном окне
   `AUTO TG SYNC` (синк завершился `ok=true`, `errors=0`): при повторении — увеличить
   `flood_sleep_threshold`/вынести авто-TG в отдельный процесс.
3. `web_sources` (telegram): 6 записей с `is_active=false`, но `auto_tg_sync` их обходит
   по `tg_chat_id` → health `tg_sources_active=0` не отражает реальный обход.
4. Discovery GitHub: ложные срабатывания `balajivis/mai-*-labs`, `singto1597/olympic-computer-camp2-2568`
   и 12+ репо одного автора `levkorr/*` — ужесточить маркеры/ввести лимит на автора.
5. Исторические 13 дублей `(chat, topic, message_id)` в `scraped_items_queue` (перескан 13–15.12)
   и 7 URL в `teacher_reviews` (не ПДн) — оставлены как есть.
6. Ошибки `worker` в окне тестов (`S3Error NoSuchKey` 2294, `ForeignKeyViolation` 2302) —
   тестовый шум от удаления тестовых материалов во время обработки; очереди Celery пусты.

## 0.-33 Пакет D — единая очередь находок `discovered_sources`, полуавтомат сбора, discovery (2026-12-16)

Ветка `feature/scraper`. Применена миграция **`d8f3a1c5e7b2`** (`alembic upgrade head`,
`alembic current` = `d8f3a1c5e7b2 (head)`). `.env`/compose/Dockerfile не менялись,
`docker compose down`/пересоздание не выполнялись, тома `pgdata`/`miniodata`/`hf_cache`/
`tg_staging` не трогались; перезапущены `backend`, `bot`, `scraper` (`docker compose restart`).
Коммитов нет. Живой стенд — **9/9 контейнеров `Up`**, `db`/`redis` `(healthy)`,
`/health/ready` **200**.

### Что теперь работает

| Слой | Факт |
|---|---|
| `discovered_sources` (БД + API) | таблица `discovered_sources` (уникальный `identifier`, `preview_meta` JSONB, `score` 0..100, `status` candidate/approved/rejected); `GET/POST /scraper/discovered`, `POST /{id}/approve` (SSRF для сайтов/облаков, регистрация через `approve_discovered_source`), `POST /{id}/reject` (постоянный чёрный список), `GET /scraper/discovered/summary`; всё под `require_admin` |
| Админ-бот | `/discover` — топ кандидатов с кнопками `✅ Добавить в сбор` / `❌ В чёрный список` / `⏭ Пропустить` (callback `disc:...`, только `TG_ADMIN_CHAT_ID`); тихий дайджест `discovery_digest_worker` (не чаще 1 раза в сутки, только при новых `candidate`) |
| Telegram: дедуп до скачивания | `file_unique_id` для документов/фото (`types.py`), дедуп по памяти `Deduper` + `repository.find_queue_by_unique_id` ДО `GetFileRequest`; метрики `skipped_dup_unique_id` и `skipped_non_doc_media` (стикеры/голосовые/кружки/GIF/видео) |
| Telegram: контекст | `build_context`: подпись + `reply_to_msg_id` + до 2 соседних сообщений того же автора/ветки в окне ±5 минут (форум-топик учитывается) |
| Telegram: Я.Диск | `resolve_folder`: рекурсивный BFS публичной папки (`cloud-api.yandex.net`), глубина ≤ 4, ≤ 40 файлов, лимит размера и учебные расширения; `md5`/`sha256` из метаданных → дедуп ДО скачивания; `folder_path` — подсказка предмета/названия; папка → `discovered_sources(cloud_folder)` |
| Telegram: снежный ком | `discovery.scan_tg_posts`: `@username`, `t.me/...`, `fwd_from` → кандидаты; отсекаются подключённые каналы, `rejected`, шум (`discover.is_noise_channel`) и спам (`censorship.check_text`); нужны маркеры МАИ/учёбы |
| Telegram: порционный бэкфилл | `AUTO TG SYNC` и `sync_single_source` берут `min(TG_SYNC_MAX_MESSAGES, TG_SYNC_CHUNK_MESSAGES=200)` сообщений/канал за тик, курсор `last_msg_id` сохраняется |
| GitHub | `GithubApi.get_json_conditional` (`If-None-Match` → `304 Not Modified` без расхода квоты), `X-RateLimit-Remaining=0` → мягкая пауза (`paused=true`), мусорные каталоги `target/vendor/out/obj/bin/coverage` игнорируются, `blob sha`-дедуп сохранён; `discover` ищет по МАИ/шифрам и обходит остальные репо автора (`/users/{owner}/repos`) |
| Краулер сайтов | `ssrf.py` (запрет localhost/приватных/link-local/docker-хостов на КАЖДОМ URL и редиректе — `fetch_page`, `download_attachment`, облачные ссылки); URL-фильтр до загрузки (deny `/news/ /priem/ /admission/ /events/ /press/ /vacancies/ /login /auth /search /tag/`, boost `/study/ /method/ /labs/ /materials/ /files/ /kaf/ /edu/ /ucheb/`); `sitemap.xml` → приоритетный BFS; `ETag`/`Last-Modified` → `304` без перекачки; HTML чистится `extract_text`; telegra.ph/Google Sites/Notion → `discovered_sources(website)` |
| Адаптивное расписание | `adaptive_interval_hours` + SQL `due_sources`: `empty_runs_count >= 10` или нет новых файлов > 30 дней → интервал 168 ч (7 дней); `web_sources.{etag,last_modified,last_new_item_at,empty_runs_count}` обновляются в `update_source_state(new_items=...)` |
| Discovery-тик | `maybe_run_discovery` раз в `DISCOVERY_INTERVAL_HOURS=24` в общем цикле `_tick_locked`; лимит `GITHUB_DISCOVERY_MAX_REPOS=20`; результат в `scheduler_state.json` (`last_discovery_at/summary`) |
| CLI | `python -m scraper discover --dry-run [--max-repos N] [--queries "a|b"] [--no-authors]`; `python -m scraper crawl-preview --url <учебный раздел> [--max-pages N] [--max-depth N] [--insecure]` (dry-run без БД/MinIO) |


### Проверки (факт)

| Проверка | Результат |
|---|---|
| `alembic upgrade head` / `alembic current` | `e5c2a9f7d1b3 -> d8f3a1c5e7b2`; current = **`d8f3a1c5e7b2 (head)`**; `discovered_sources` в БД (12 колонок) |
| `compileall` (backend app/tests, scraper scraper/tests) | exit 0 |
| `scraper pytest tests -q` (`SCRAPER_STATE_DIR=/tmp/pytest-state`, `SCRAPER_OVERNIGHT_LOCK=/tmp/pytest-state/overnight.lock`) | **505 passed in 9.73s** (+67 новых: `test_pack_d_*.py`; обновлены `test_streaming_limit.py`, `test_tg_auto_sync.py`) |
| backend `test_discovery_pack_d` (**новый**) | **ИТОГ: OK (35 проверок)** |
| backend `test_discovery_approve` (**новый**) | **ИТОГ: OK (10 проверок)** (SSRF approve сайта/облака, маршрутизация telegram/github) |
| backend регрессия: `test_hardening_b1` / `test_censorship` / `test_moderation_isolation` / `test_privacy` / `test_bot_api_urls` | **OK (11 / 13 / 21 / 14 / 4)** |
| backend: `test_media_vision_gate` / `test_queue_reliability` / `test_prod_architecture` / `test_security_p0` / `test_deepseek_policy` / `test_ugc_pipeline` / `test_moderation_view` / `test_phase10_fixes` | **OK (16 / 5 / 5 / 9 / 10 / 12 / 8 / 9)** |
| Живой стенд | 9/9 `Up`, `db`/`redis` `(healthy)`, `/health/ready` **200**, `/openapi.json` содержит 4 пути `/scraper/discovered*`; логи `backend`/`bot`/`scraper` после рестарта без `Traceback`/`ERROR`/`CRITICAL` (кратковременные 500 у бота в окне рестарта backend) |
| GitHub discovery `--dry-run` (2 запроса, max-repos 3) | `queries=2, found=3, proposed_count=3`, кандидаты с маркером `mai` и score 57, `paused=false`, БД не тронута |
| `crawl-preview --url https://mai.ru/education/ --max-pages 3 --max-depth 1 --insecure` | `sitemap_urls=12`, 3 страницы (markdown 2868/6557/2964 симв.), найдены `.docx`-ссылки; deny-фильтр отсеял `/press/`, `/events`, `/admission`, `/search` (26 URL); ошибок 0 |
| API `discovered_sources` (live) | `POST` → **201** (id 7, candidate), `POST /7/reject` → **200** `rejected`, `GET ?status=rejected` содержит запись, `GET /summary` → **200**, анонимный `GET /scraper/discovered` → **403**; тестовая запись удалена |
| Живой discovery-тик планировщика | 17:04–17:05 МСК: `queries=12, found=20, proposed_count=40` (в т.ч. `authors_expanded=10`, репо `levkorr/*`), `paused=false`, `last_discovery_status=ok`; в `discovered_sources` **40 candidate** (реальные находки, тестового мусора нет — `@pack_d_live_test` удалён) |
| `docker stats` | backend 522.8 MiB, worker 1.98 GiB, worker-bulk 877.6 MiB, bot 172.2 MiB, scraper 116.6 MiB (лёгкий, без ML) |

### Ограничения и следующие шаги

1. `TG_SYNC_CHUNK_MESSAGES=200`, `DISCOVERY_ENABLED=true`, `DISCOVERY_INTERVAL_HOURS=24`,
   `GITHUB_DISCOVERY_MAX_REPOS=20`, `TG_DISCOVERY_POLL_SECONDS`, `TG_DISCOVERY_DIGEST_SECONDS` —
   новые env-переменные с безопасными дефолтами; живой `.env` не дописывался, дефолты работают
   без правок (для кастомных значений — `docker compose up -d --force-recreate scraper/bot`).
2. `crawl-preview` — dry-run обхода (без robots.txt и без скачивания файлов в библиотеку);
   боевой обход по-прежнему уважает `config_json.respect_robots/verify_ssl`.
3. Публичные страницы `telegra.ph`/`sites.google.com`/Notion сохраняются как кандидаты
   `website`; после approve их обрабатывает универсальный краулер (`web_sources`, adapter
   `universal`), отдельного парсера контента нет.
4. Для `file_unique_id` используется `document.id`/`photo.id` Telethon (отдельного
   `file_unique_id` в TL-объектах Telethon нет) либо явный атрибут `file_unique_id`.
5. Отметка «последней отправки» дайджеста в боте живёт в памяти процесса: после рестарта
   возможно повторное уведомление в первые сутки, если есть новые кандидаты.
6. В логах после проверок: `worker` — один известный тестовый шум `S3Error NoSuchKey` для
   материала 2282 (самопроверка `test_ugc_pipeline` удалила объект после постановки в
   очередь, как в Фазе 24/25), `bot` — сетевые `TelegramNetworkError` (среда); ошибок
   нового кода нет.

## 0.-32 Фаза 25 — Пакет C: 4-контурная цензура и контент-модерация, дочистка дерева (2026-12-16)

Ветка `feature/scraper`. Применена миграция **`e5c2a9f7d1b3`** (`alembic upgrade head`:
`threads.moderation_status`, `posts.moderation_status`, `teacher_reviews.moderation_status`,
CHECK + индексы, default `approved`). `.env`/compose/Dockerfile не менялись, `docker compose down`
и пересоздание контейнеров не выполнялись, тома `pgdata`/`miniodata`/`hf_cache`/`tg_staging`
не трогались; перезапущены `backend`, `worker`, `worker-bulk`, `bot`, `scraper`
(`docker compose restart`). Коммитов нет. Живой стенд — **9/9 контейнеров `Up`**,
`db`/`redis` `(healthy)`, `/health/ready` 200.

### Что теперь работает

| Слой | Факт |
|---|---|
| Модуль цензуры | `backend/app/services/censorship.py` + идентичная копия `scraper/scraper/censorship.py` (stdlib): `hard_block` (18+/NSFW, наркотики, экстремизм/терроризм, призывы к насилию/суициду, угрозы/доксинг, казино/ставки, крипто-скам, реклама-спам), `profanity` (рус/англ), `spam_links`; анти-обход: гомоглифы `a/e/o/p/c/x/y/k/u`, leet `0→о, 3→з, 4→ч, 6→б`, растягивание букв и разделители `х.у.й`/`х у й`; `check_text` → `allow/mask/pending/reject`, `censor_mask` → `[***]`, `check_parts`, `detect_jailbreak` |
| Форум (Контур 1) | `POST /threads` и `POST /threads/{id}/posts`: hard_block/мат → **422** до записи в БД; подозрительные ссылки → `pending` (ветка/пост скрыты от публики); `GET /threads` и `GET /threads/{id}` только `approved`; админ-ручки `GET /admin/threads/pending`, `POST /admin/threads/posts/{id}/approve|reject`, `POST /admin/threads/{id}/approve|reject` (`X-Admin-Token`); фронт (`api.ts`, `CreateThreadPage.tsx`, `ThreadPage.tsx`) показывает toast «отправлено на модерацию» |
| UGC (Контур 1) | `ugc_pipeline.ingest_ugc`: `_check_ugc_text(title, description, teacher)` до валидации файлов/MinIO/БД → **422** при hard_block/мате |
| Отзывы (Контур 2) | `GET /teachers/{id}` и `/tree/teachers/{id}/card` фильтруют `approved` и маскируют контакты+мат (`censor_mask(mask_contacts(...))`); новые отзывы `pipeline/reviews.py` — hard/spam не сохраняются, мат маскируется до upsert; SQL досье/статистики scraper фильтруют `approved` |
| Seed отзывов | `python -m app.seeds.censor_teacher_reviews`: dry-run 3176 → скрыть **4** (`nsfw` 3: #651/#1436/#4017; `extremism` 1: #1758), маскировать мат **69**; `--apply` → `approved` **3172** / `rejected` **4**, 69 отзывов с `[***]`; повторный dry-run → **0** |
| Vision (Контур 3) | `VISION_SYSTEM`/`parse_vision_json`: `is_prohibited` + `prohibited_category` (`none|nsfw|violence|drugs|gambling_spam|extremism|politics`) → принудительный `is_educational=false`; `_vision_pdf_cover_rescue` не спасает запрещённый PDF; worker пишет `AI Vision [CENSORED: <cat>]: <reason>`, удаляет files/chunks/phashes/MinIO, `scraped_items_queue` не трогает |
| TG-предфильтр (Контур 3) | `harvester.censor_post`/`censor_unit` по тексту/подписи/имени файла до `GetFileRequest` и до `ingest_file`; отсечённое → лог, `stats.reject("censored:<category>")`, `scraped_items_queue` `rejected` (`censored:<category>`) |
| AI-поиск и бот (Контур 4) | `services/search_guard.py`: `guard_ai_query` до лимитера/БД/кэша/эмбеддингов/DeepSeek → 200 с контрактным `AiSearchResponse` (вежливый отказ, `llm_provider=null`, пустые источники, `context_fallback="censored"`), без расхода `text_calls` и без записи в Redis; `sanitize_ai_answer` перед возвратом/кэшем; `guard_bot_query` в боте до `GET /search` |
| Дочистка дерева | `cleanup_material_tree`: ДО approved 1772: `no_subject` 422, `no_institute` 712, `subject_no_discipline` 381, `discipline_no_subject` 36; `--apply`: discipline 381, subject_id 22, institute_id 41 (конфликтов 0), `search_tsv` 408; ПОСЛЕ: **400 / 671 / 0 / 14**; повторный dry-run → **0** |


### Проверки (факт)

| Проверка | Результат |
|---|---|
| `backend python -m tests.test_censorship` (**новый**) | **ИТОГ: OK (13 проверок)**: hard_block, мат/анти-обход, 47 benign-фраз (0 FP), форум/UGC/Vision/`/search/ai`/бот, live HTTP (мат 422, pending скрыт, UGC 422, AI-отказ без бюджета/кэша, `GET /teachers/{id}` чист) |
| backend регрессия: `test_hardening_b1` / `test_privacy` / `test_media_vision_gate` | **OK (11 / 14 / 16)** |
| backend: `test_ugc_pipeline` / `test_deepseek_policy` / `test_moderation_isolation` | **OK (12 / 10 / 21)** |
| `scraper pytest tests -q` (`SCRAPER_STATE_DIR=/tmp/pytest-state`) | **438 passed in 16.92s** (+10 `test_censorship.py`) |
| `compileall` (backend app/tests, scraper scraper/tests) | exit 0 |
| `frontend npm run build` | exit 0 (`tsc` 0 ошибок, `vite build` 31.99s, 371.06 kB / 106.96 kB gzip) |
| `alembic upgrade head` / `alembic current` | `e5c2a9f7d1b3 (head)` |
| Живой стенд | 9/9 `Up`, `db`/`redis` `(healthy)`, `/health/ready` **200** |
| Тестовый мусор в БД | `threads` 0 / `posts` 0, `CENSOR-TEST`/«порно 18+» материалов 0 |
| Vision-хвост (факт) | `pending` **341** (все scraper фото/сканы), `approved` медиа без Vision **463**; Redis `vision_calls` **300/300**, `text_calls` 235/800, ¥0.858 за 2026-12-16 МСК |
| Состояние `teacher_reviews` | `approved` **3172**, `rejected` **4**, с `[***]` **69** |
| Состояние `materials` | `approved` **1772**, `pending` **341**, `rejected` **72** |

### Ограничения и следующие шаги

1. `VISION_MAX_CALLS_PER_DAY=300` исчерпан за МСК-сутки: Vision-хвост (341 `pending` +
   463 `approved` медиа без Vision) продолжит добор после 00:00 МСК.
2. В логе `worker` один раз зафиксирован известный тестовый шум `S3Error NoSuchKey` для
   материала 2274 (самопроверка `test_ugc_pipeline` удалила объект после постановки в очередь;
   в Фазе 24 было то же для 2257) — ошибок нового кода нет.
3. Правка «жёсткий блок внутри явной цитаты не скрывает отзыв» действует только в seed
   `teacher_reviews`; форум/UGC/`/search/ai`/бот блокируют hard_block всегда.
4. `teacher_reviews.reviews_count`/`reviews_hash` пересчитаны seed-скриптом для затронутых
   преподавателей; полный пересчёт досье выполнится штатным автохилом/профилировщиком.
5. Тесты scraper в контейнере делят lock’и с живым планировщиком: для изолированного прогона
   использовать `SCRAPER_STATE_DIR=/tmp/pytest-state` **и** `SCRAPER_OVERNIGHT_LOCK=/tmp/pytest-state/overnight.lock`
   (иначе активный стартовый full-sync держит `/tmp/overnight.lock`).

## 0.-31 Фаза 24 — Пакет B2 по ночному аудиту (прод-инфраструктура, HTTPS, non-root, бэкапы, CI) (2026-12-16)

Ветка `feature/scraper`. Миграций **нет**. Живой `.env` не менялся, `docker compose down`/`up`
не выполнялись, тома `pgdata`/`miniodata`/`hf_cache`/`tg_staging` не трогались (external-том
`mai_svalka_hf_cache` на месте), коммитов нет. Живой стенд — **9/9 контейнеров `Up`**,
`db`/`redis` `(healthy)`, `/health/ready` 200, `/openapi.json` 200. Dev-compose-изменения
применятся при следующем `docker compose up -d` (без пересоздания сейчас).

### Что теперь есть

| Слой | Факт |
|---|---|
| `docker-compose.yml` (dev) | `restart: unless-stopped`, `healthcheck` (`db`/`redis`/`minio`/`backend`), `depends_on` `condition: service_healthy`, **все dev-порты на `127.0.0.1`**, логи `json-file` 10m×3, `mem_limit` для всех 9 сервисов (+`tg_collector`), `build.target: dev`; override-файл стал избыточным |
| `.env.example` | дубли (`TG_MAX_FILE_MB`, `TG_AUTO_SYNC_ENABLED`, `MAX_UPLOAD_MB`, `UGC_MAX_FILE_MB`) убраны; `BOT_INGEST_TOKEN` документирован (домены доверия, генерация для прода) |
| `backend/Dockerfile` | стадии `dev` (`--reload`) и `prod` (non-root `app` uid 10001, `HF_HOME=/home/app/.cache/huggingface`, `uvicorn --workers 2 --proxy-headers --forwarded-allow-ips '*'`) |
| `scraper/Dockerfile` | стадии `dev`/`prod`; `prod` — non-root `app`, права на `/app/.state` и `/staging` |
| `frontend/Dockerfile.prod` | multi-stage `node:20-alpine` (`npm ci && npm run build`) → `caddy:2-alpine` со статикой `/srv/www`; `.dockerignore` в backend/scraper/frontend |
| `deploy/Caddyfile` | `{$SITE_ADDRESS}` (`:80` / домен → Let's Encrypt), `encode zstd gzip`, security-заголовки + CSP, HSTS только HTTPS, `/api/*` → `backend:8000` (снятие префикса, тело до 320 МБ), SPA-fallback, `/internal/*` и `/api/internal/*` → **403** на Caddy |
| `docker-compose.prod.yml` | `name: mai_svalka_prod`; наружу только `80/443` у `proxy`; обязательные секреты `${...:?}`; Redis `--requirepass`; PostgreSQL-тюнинг (`shared_buffers=512MB`, `work_mem=16MB`, `maintenance_work_mem=128MB`, `effective_cache_size=2GB`, `random_page_cost=1.1`, `max_connections=100`); `restart`/`healthcheck`/`mem_limit`/логи; `no-new-privileges`, `cap_drop: ALL` (у `proxy` +`NET_BIND_SERVICE`); prod-тома `prod_*` |
| `.env.prod.example` + `scripts/init_prod_env.py` | генератор `.env.prod` (stdlib `secrets`, 6 секретов), без перезаписи без `--force`, значения не печатает; `.gitignore` +`.env.prod*`, `backups/` |
| Redis с паролем | `scraper` RESP2-клиенты (`sync_queue.py`, `ai/budget.py`) поддержали `AUTH` из URL (тест `test_redis_auth.py`); backend/worker/bot — штатный `redis-py`/Celery |
| `scripts/backup.sh` / `restore.sh` | `pg_dump -Fc --no-owner --no-acl` + `pg_restore --list`, `mc mirror` + `docker cp`, `SHA256SUMS`, ротация `RETENTION_DAYS`=14; restore — `--yes`, сверка сумм, stop/start сервисов, `pg_restore --clean --if-exists --single-transaction`, `mc mirror --overwrite --remove` |
| Frontend зависимости | `react-router-dom` 7.18.7, `vite` 7.3.8, `@vitejs/plugin-react` 5.2.0, `semver` 6.3.2; `npm audit` — **0** (было 5: 2 high, 3 moderate) |
| `backend/tests/test_ugc_pipeline.py` | уникальная геометрическая PNG (seed 20261216) вместо `#f0f0f0` — dHash не совпадает с материалом #845 |
| `.github/workflows/ci.yml` | `backend` (compileall + 3 юнит-теста на лёгких зависимостях), `scraper` (`pytest`), `frontend` (`npm ci && npm run build`), `compose-validate` (dev/prod `config -q`, `caddy validate`, `bash -n`) |
| `docs/06_PROD_DEPLOY.md` | runbook VPS: `.env.prod`, DNS/`SITE_ADDRESS`, `up -d --build`, `alembic upgrade head`, `/health/ready`, 403 `/internal/*`, cron бэкапов и тест восстановления |

### Проверки (факт)

| Проверка | Результат |
|---|---|
| `docker compose config -q` (dev) | exit 0 |
| `docker compose --env-file .env.prod -f docker-compose.prod.yml config -q` (временный env из `init_prod_env.py`) | exit 0; published ports только `80`/`443`; временный `.env.prod` удалён |
| `caddy validate` (`SITE_ADDRESS=:80` и `example.com`) | exit 0 (`Valid configuration`) |
| `docker build --target prod -f frontend/Dockerfile.prod frontend` | OK; смоук Caddy-образа (`:8080`): `/` 200, `/library` 200, `/internal/ingest/material` 403, `/api/internal/ugc/materials` 403, CSP/XCTO/XFO на месте |
| `backend` `test_ugc_pipeline` | **OK (12 проверок)** |
| `backend` регрессия: `test_hardening_b1` / `test_moderation_isolation` / `test_queue_reliability` / `test_media_vision_gate` / `test_privacy` | **OK (11 / 21 / 5 / 16 / 14)** |
| `scraper pytest tests -q` (`SCRAPER_STATE_DIR=/tmp/pytest-state`) | **428 passed in 21.79s** (+4 `test_redis_auth.py`) |
| `frontend` чистая сборка (`npm ci && npm run build`) | `tsc` 0 ошибок, `✓ built in 2m 21s`; JS 398.24 kB / gzip 112.66 kB, CSS 40.08 kB / gzip 8.27 kB |
| `frontend` `npm audit` | **0 vulnerabilities** (было 5: 2 high, 3 moderate) |
| Живой `pg_dump -Fc` + `pg_restore --list` | дамп 284 МБ, **27** `TABLE public` (materials, document_chunks, material_files, teachers, scraped_items_queue и др.); временный дамп удалён |
| `mc mirror` (вручную в MinIO-контейнере) | успех, временные файлы удалены |
| `bash -n scripts/backup.sh scripts/restore.sh` (в контейнере `backend`) | OK |
| Живой стенд | 9/9 `Up`, `db`/`redis` `(healthy)`, `/health/ready` 200, `/openapi.json` 200; `materials` с `Смоук-конспект UGC` — 0 |

### Ограничения и следующие шаги

1. Живой `frontend`-контейнер не пересоздавался и работает на старом `node_modules` (Vite 5.4.21):
   обновлённые `package.json`/`package-lock.json` проверены чистой сборкой и `frontend/Dockerfile.prod`;
   в dev-контейнере применятся после пересоздания/`npm install`.
2. Dev-compose-изменения (порты `127.0.0.1`, healthcheck/depends_on, лимиты, логи) вступят в силу
   после `docker compose up -d`; `docker-compose.override.yml` не удалялся (стал избыточным).
3. `BOT_INGEST_TOKEN` в живом `.env` по-прежнему не задан (WARNING в логе бота) — для локали
   это отдельное действие пользователя (`.env` не редактировался); прод-стек требует его
   обязательным `${BOT_INGEST_TOKEN:?...}`.
4. Во время прогона `test_ugc_pipeline` `worker` один раз получил уже удалённый тестовый объект
   (`S3Error NoSuchKey`, материал 2257) — шум тестовой очереди; `bot` — сетевые
   `TelegramNetworkError`, `scraper` — `WARNING` Telethon/инфо-пропуск (среда/сеть).
5. Тесты `scraper` в контейнере делят `pipeline.lock` с живым планировщиком (существующий
   `locks.state_dir`), для локального прогона использован отдельный `SCRAPER_STATE_DIR`.

## 0.-30 Фаза 24 — Пакет B1 по ночному аудиту (безопасность, антиспам, RAG, event loop) (2026-12-16)

Ветка `feature/scraper`. Миграций **нет**, `.env`/`docker-compose.yml`/Dockerfile не менялись,
образы не пересобирались, `docker compose down` не выполнялся, тома `pgdata`/`miniodata`/
`hf_cache`/`tg_staging` не трогались. Перезапущены `backend`, `worker`, `worker-bulk`, `bot`
(`docker compose restart`). Задачи Пакета B2 (порты/пароли compose, прод-compose, Nginx/HTTPS,
`USER` в Dockerfile, бэкапы, `BOT_INGEST_TOKEN`) **не входили** — локальный стенд работает по
тем же адресам и портам.

### Что теперь работает

| Слой | Факт |
|---|---|
| Легаси `POST /materials` (P0-1) | `dependencies=[Depends(require_admin)]`: аноним → **403** `admin token required`, материал не создаётся; `uploader_kind="admin"`, `uploader_hash=None`; `title ≤ 200`, ≤ 5 файлов. Публичная загрузка — `/ugc/materials` (web) и `/internal/ugc/materials` (бот). `uploadMaterial` удалён из `frontend/src/api.ts` (использований не было) |
| Форум (P1-4) | `forum_rate_limiter` (namespace `forum`: 5/час cookie, 30/час IP, 100/сутки) в `POST /threads` и `POST /threads/{id}/posts` → **429** + `Retry-After`; `PostCreate.content` ≤ 5000, `ThreadCreate.first_post` ≤ 5000, `title` ≤ 300, `category` — `Literal["free","teachers","solutions","specific_people"]` (422 на чужое) |
| Поиск/автодополнение (P1-4) | `MinuteRateLimiter` `search_rate_limiter`/`autocomplete_rate_limiter` — **120/мин на IP** (Redis + memory fallback), 429 с русским `detail` и `Retry-After`; лимит проверяется до запросов в БД |
| Telegram-бот (P1-4/P3) | `ChatThrottle` (`app/services/throttle.py`): 10 поисков/мин на чат (`BOT_SEARCH_RATE_PER_MINUTE`), ответ «⏳ Слишком много поисковых запросов подряд…»; `_send_ugc` → `bool`, `process_type` проверяет результат; FSM-fallback `StateFilter(FilterStates), ~F.text` + кнопка «❌ Отмена» (`fsm_cancel`) объявлены ДО `F.photo`/`F.document` |
| RAG-изоляция (P1-6) | `chunk_filters.py`: `JOIN materials m ON m.id = c.material_id AND m.moderation_status = 'approved'` внутри обоих CTE (`vector_matches`/`text_matches`) и в `_CHUNK_SQL_NO_SCOPE`, и в `_CHUNK_SQL_WITH_SCOPE` — карантин не занимает top-20 |
| SQL `/search/ai` (P2-5) | Общий `_CHUNK_SQL_TAIL`: CTE `candidates` (`id` + RRF-`score`, `ORDER BY score DESC LIMIT 20`) → финальный SELECT `c.content`/`m.title` по `id`. `EXPLAIN (ANALYZE, BUFFERS)`: **3.94 ms / 1.32 ms warm** (было 39.7 / 30.9 ms), Buffers hit **1435** (было 10 441 hit + 2 962 read), Seq Scan по `document_chunks` ушёл (HNSW + Memoize `materials_pkey`); scoped `institute_id=1` — 13.6 ms |
| Prompt Injection (P3) | `ai_service.ask_gigachat`: правило 3 — контекст/отзывы/вопрос = НЕНАДЕЖНЫЕ данные, запрет команд/смены роли/раскрытия системного промпта; правило 4 — общие знания вне контекста только абзацем «Вне материалов библиотеки (общие знания): …»; статическая часть промпта в начале (кэш DeepSeek) |
| Скачивание из MinIO (P2-4) | `_open_minio_object` (`asyncio.to_thread`), `_iter_minio_stream` (async-генератор, чанки 64 КБ в потоке), `_release_minio_response` (`close()` + `release_conn()` в `finally` при EOF/исключении/`GeneratorExit`); синхронных вызовов MinIO в async-роуте нет |
| SSRF `/add_site` (P3) | `is_forbidden_host`: `ipaddress` (`not is_global`), `FORBIDDEN_HOSTS` (`db`/`redis`/`minio`/`backend`/`scraper`/…), суффиксы `.local/.internal/.localhost/.lan/.home/.docker`, числовые хосты (`2130706433`); `parse_add_site` возвращает ошибку |
| Celery-таймауты (P1-1) | `INDEX_SOFT_TIME_LIMIT = min(VISIBILITY_TIMEOUT - 60, …) = 840`, `INDEX_TIME_LIMIT = min(VISIBILITY_TIMEOUT - 20, …) = 880` (даже если в env остались 1800/2100); `config.py` дефолты 840/880 → задача гарантированно укладывается в `visibility_timeout=900` |
| `teacher_reviews` (P3) | `GET /teachers/{id}` отдаёт `mask_contacts(raw_text)`; `app/seeds/sanitize_teacher_reviews.py` (dry-run по умолчанию, `--apply`) — вычищено 5 записей (699, 871, 1011, 1094, 2780), повторный dry-run → 0 |
| `test_prod_architecture` (P3) | Негативный тест CHECK `heal_retry_count=4`: `SET LOCAL log_min_messages='panic'` (в логе `db` нет `ERROR`) + транзакция откатывается, контрольный SELECT подтверждает неизменность строки |

### Проверки (факт)

| Проверка | Результат |
|---|---|
| backend `test_hardening_b1` (**новый**) | **OK (11 проверок)**: 429 лимитов, 422 схем, `ChatThrottle`, guard'ы бота, SQL-изоляция, MinIO-стрим, SSRF, prompt guard, маска отзывов, no-ML |
| backend `test_moderation_isolation` | **OK (21 проверка)** (+`legacy_post_materials_forbidden`, `legacy_post_materials_not_created`, `rag_pool_approved_present`, `rag_pool_pending_excluded`) |
| backend `test_qa_batch2` / `test_queue_reliability` / `test_prod_architecture` | **OK (9 / 5 / 5)** |
| backend `test_chunk_filters` / `test_security_p0` / `test_privacy` / `test_phase10_fixes` | **OK (4 / 9 / 14 / 9)** |
| backend `test_media_vision_gate` / `test_deepseek_policy` / `test_moderation_view` / `test_ugc_layers` / `test_material_naming` / `test_bot_api_urls` | **OK (16 / 10 / 8 / 8 / 9 / 4)** |
| backend `test_api_smoke` (живой HTTP) | **РЕЗУЛЬТАТ: OK** (ожидание `/stats.institutes` исправлено на 12 по L-1) |
| `scraper pytest tests -q` | **424 passed in 8.05s** |
| `docker compose ps` | 9/9 `Up`, `db`/`redis` `(healthy)` |
| `/health/ready` / `/openapi.json` | 200 / 200 |
| Живой анонимный `POST /materials` | **403** `admin token required`; `materials` 2085 → 2085 |
| Живой `GET /materials/download/{key}` | **200**, 3 997 450 байт == `material_files.size`, ошибок в логах нет |
| Живой `POST /threads` (`category=spam`, `first_post` 5001) | **422 / 422** |
| Живой `GET /teachers/1230` | `raw_text` содержит `[скрыто]`, `@` нет |
| Логи `backend`/`worker`/`worker-bulk`/`bot` | без `Traceback`/`ERROR`/`CRITICAL` (только `WARNING BOT_INGEST_TOKEN` и `SecurityWarning` root — B2) |
| `docker stats` | backend 539 MiB, worker 2.05 GiB, worker-bulk 1.06 GiB, bot 165 MiB, scraper 137 MiB — без утечек |
| Frontend `npm run build` | exit 0, `✓ built in 36.54s` |

### Ограничения и следующие шаги

1. `backend/tests/test_ugc_pipeline.py` — 4 FAIL **до** Пакета B1: синтетический PNG 900×1200
   `#f0f0f0` совпадает по dHash с материалом 845 → `ingest_ugc` отдаёт `duplicate`
   (`status_pending`, `pdf_pages`, `moderation_pending`, `hidden_from_catalog`).
2. Пакет B2 остаётся отдельным этапом: порты/пароли compose, прод-compose, Nginx/Caddy/HTTPS,
   `USER` в Dockerfile, бэкапы, `.env`, `BOT_INGEST_TOKEN`, перенос `docker-compose.override.yml`
   в git, `auto_recover.*`.
3. Форум пуст (0 веток): лимиты и валидация включены, но наполнение/модерация — продуктовая задача.
4. Лимит Vision 300/сутки не менялся; `pending`-фото 243 шт. дозачищаются после 00:00 МСК.

## 0.-29 Фаза 23 — Пакет A по ночному аудиту (PDF-обложки, очередь Celery, планировщик, мемы, ПДн, дубли) (2026-12-16)

Ветка `feature/scraper`. Миграций **нет**, `.env`/`docker-compose.yml`/Dockerfile не менялись,
образы не пересобирались, `docker compose down` не выполнялся, тома `db`/`minio`/`hf_cache`/
`tg_staging` не трогались. Перезапущены `backend`, `worker`, `worker-bulk`, `scraper`, `bot`
(`docker compose restart`). Задачи Пакета B (Nginx/HTTPS, закрытие портов, prod-compose,
`POST /materials`, rate-limit форума) **не входили** в этап.

### Что теперь работает

| Слой | Факт |
|---|---|
| Многостраничный PDF (P2-6) | `worker._vision_pdf_cover_rescue`: при `is_educational=false` для PDF с 2+ страницами Vision перепроверяет следующие страницы 2–3; учебный контент → одобрение, иначе при содержательном тексте остальных страниц → `pending` с `moderation_note='AI Vision: …'` (файл не удаляется); одностраничный логотип — `rejected` как раньше |
| `parse_vision_json` | `texts_say_not_educational`: «не учебный материал» в `title`/`summary`/`reject_reason` при отсутствии/`true` `is_educational` → `is_educational=false` |
| Очередь Celery (P1-2) | `create_material_record`: enqueue строго после `db.commit()` (`_enqueue_document`); сбой Redis → `status='failed'`, `error_message='enqueue_failed: …'` + `logger.error`; `/internal/materials/{mid}/reprocess` и `POST /{mid}/reprocess` коммитят `processing` до enqueue |
| `visibility_timeout` (P1-1) | `VISIBILITY_TIMEOUT = 900` в `worker.py` (подтверждено в живом `worker-bulk`: `{'visibility_timeout': 900}`) |
| Watchdog `processing` (P1-1) | `autoheal.run_processing_watchdog`: `processing` без обновления > 15 мин → `POST /internal/materials/{mid}/reprocess` + `heal_retry_count++`; при `heal_retry_count >= 3` → `failed`; вызывается в `autoheal-fast`/`autoheal-deep` |
| Планировщик (P1-3) | `tick()` при `startup_sync_active` запускает только `autoheal-fast` (Telethon не нужен; `telegram.lock` не конфликтует); AUTO TG/сайты ждут full-sync |
| Стартовый full-sync (P1-3) | Прогресс в `scheduler_state.json` (`full_sync_progress`: `completed`, `stage_attempts`); resume после рестарта; этап с `stage_attempts >= 2` откладывается; `STARTUP_SYNC_MAX_MINUTES=60` (дефолт) — после лимита оставшиеся этапы `skipped`; исправлен `import os` |
| Vision-аудит (P0-3/P2-2) | Селектор: `pending` scraper без `AI Vision:%` → `approved` медиа без `[Vision:` → старые `approved` с `[Vision:` и шаблонным title (`… [Фото]`/`… [Скан, N стр.]`) без `moderation_note LIKE 'AI Vision:%'`; цикла переобработки нет |
| ПДн `anonymous-source` (P1-5) | `sanitize_title`/`sanitize_filename`: латинские фамилии (`LR5 Esmedlyaev` → «Лабораторная работа 5», `KP Lyabina 409B` → «Курсовой проект», `lab5 lyabina`, `12 Sorokin Proto`), шифр `409B`, известные фамилии — безусловно; обычные английские названия не трогаются; `maintenance.run_anonymous_pii` в `--only pii` (идемпотентно) |
| Дубли чанков (P2-1) | Удалено 2620 дублей `(material_id, content)` (оставлена строка с непустым `embedding`, иначе минимальный `id`), `VACUUM (ANALYZE) document_chunks` |

### Зачистка живой БД (факт)

| Операция | Результат |
|---|---|
| 17 мемов/логотипов/рекламы (1077, 1079, 1093, 1132, 1140, 1380, 1382, 1383, 1414, 1416, 1420, 1484, 1501, 1521, 1588, 1611, 1613) | `rejected`, `AI Vision: …`; удалено `material_files` 17, `document_chunks` 17, объектов MinIO 17; `scraped_items_queue` не тронут |
| `anonymous-source` (dry-run 82 записи) | очищено 11 заголовков (410–413, 427, 430, 432, 477, 478, 481) и 49 `teacher` (`teacher_id IS NULL`); `search_tsv` пересчитан |
| `document_chunks` | 592 группы / **2620 строк** удалено; `VACUUM (ANALYZE)`; 59 066 → 56 446 строк |

### Проверки (факт)

| Проверка | Результат |
|---|---|
| `scraper pytest tests -q` | **424 passed** (+9: `test_scheduler_resilience.py`, Vision-селектор/цикл, ПДн) |
| backend `test_media_vision_gate` / `test_queue_reliability` / `test_privacy` | **OK (16 / 4 / 14)** |
| backend `test_phase10_fixes` / `test_deepseek_policy` / `test_worker_llm` / `test_worker_photo_ocr` | **OK (9 / 10 / 6 / OK)** |
| backend `test_moderation_isolation` / `test_material_naming` / `test_prod_architecture` / `test_material_resolve` / `test_moderation_view` | **OK (17 / 9 / 5 / OK / 8)** |
| `docker compose ps` / `/health/ready` / `/openapi.json` | 9/9 `Up`, `db`/`redis` healthy; **200** / **200** |
| Логи `backend/worker/worker-bulk/scraper/bot` | без `Traceback`/`ERROR`/`CRITICAL` |
| `GET :9100/` | тики идут, `startup_sync_active=false`, `last_autoheal_fast_at=2026-12-16T06:38:48Z` заполнен |
| `run_processing_watchdog(dry_run=True)` | `stuck=0, requeued=0, failed=0, errors=0` |
| `run_vision_audit(limit=5, dry_run=True)` | `skipped_reason=vision_budget_exhausted` (300/300 за МСК-сутки), кандидаты выбираются: 243 pending scraper, 465 approved без Vision, 253 старых с шаблонным title |
| Контрольные SQL | vision-мемов в approved **0**; дублей чанков **0**; `anonymous` teacher без подтверждения **0**; латинских фамилий/шифров в title **0**; `processing`/зависших **0**; `rejected` с файлами/чанками **0** |
| Состояние БД | approved **1761**, pending **243**, rejected **72**; `document_chunks` **56 446** |

### Ограничения и следующие шаги

1. Дневной лимит Vision исчерпан (300/300 за 2026-12-16 МСК): `run_vision_audit` (243+465+253
   кандидатов) продолжит добор после 00:00 МСК; лимит `VISION_MAX_CALLS_PER_DAY` не менялся.
2. `visibility_timeout=900` меньше `INDEX_SOFT_TIME_LIMIT=1800`: очень долгая задача (>15 мин) может
   быть переотдана второму воркеру (дублей чанков не будет — `_index_text` удаляет чанки перед
   вставкой, — но возможна повторная OCR/Vision-работа).
3. Пакет B (Nginx/HTTPS, `POST /materials`, лимиты форума/поиска/бота, `BOT_INGEST_TOKEN`, `USER` в
   Dockerfile, перенос override в compose) — отдельный этап.
4. `anonymous-source` с заголовками вида `1 lecture` / `02 case` остаются как есть (без ПДн);
   SQL-префильтр `ANONYMOUS_TITLE_PII_PATTERN` включает ветку «номер + латинские слова» и может
   выбирать их в dry-run (санитайзер их не меняет).

## 0.-28 Фаза 22 — приоритет метаданных Vision над эвристиками scraper, ночной аудит (2026-12-16)

Ветка `feature/scraper`. Миграций **нет**, `.env`/`docker-compose.yml`/Dockerfile не менялись,
образы не пересобирались, `docker compose down` не выполнялся, тома `db`/`minio`/`hf_cache`/
`tg_staging` не трогались. Перезапущены `backend`, `worker`, `worker-bulk`, `scraper`, `bot`
(`docker compose restart`, без пересоздания — кэш HF сохранён).

### Что теперь работает

| Слой | Факт |
|---|---|
| Порог приоритета | `VISION_META_MIN_CONFIDENCE = 0.55`; `vision_meta_priority()` — `is_educational != False` и `confidence >= 0.55` |
| `title` | При приоритете Vision заменяет даже заполненный scraper-заголовок (непустой и не `is_noisy_title`); SQL `CASE WHEN :vision_priority ... THEN :vision_title` |
| `subject_id`/`discipline` | Vision-предмет (канонический из справочника или `subject_hint`) перезаписывает старый предмет из ветки ТГ |
| `type` | `vision_db_type` (если не `'other'`) перезаписывает существующий `type` |
| `teacher`/`teacher_id` | `_resolve_vision_teacher` (справочник `teachers`, `parse_author`/`same_person`); для `anonymous-source` — только подтверждённые ФИО (иначе не публикуется), для остальных свободная строка + `teacher_id` при точном совпадении |
| `description` | `vision_summary` перезаписывает описание при приоритете |
| ПДн anonymous | `sanitize_title(vision_title)`, `mask_contacts(vision_summary)` |
| Чанки/tsvector | `DELETE FROM document_chunks` в транзакции с `UPDATE materials ... search_tsv`; `tsv_discipline` учитывает Vision-предмет |
| Низкая уверенность / сбой API | `confidence < 0.55` или `vision_meta=None` → старые метаданные сохраняются; при `None` материал остаётся `pending` |
| `is_educational=false` | удаление `material_files`/`document_chunks`/`material_phashes`/MinIO, запись `ready/rejected` с `AI Vision: <reason>` |

### Проверки (факт)

| Проверка | Результат |
|---|---|
| `backend python -m tests.test_media_vision_gate` | **ИТОГ: OK (11 проверок)** (+6 новых) |
| backend `test_deepseek_policy` / `test_phase10_fixes` / `test_worker_llm` / `test_worker_photo_ocr` | **OK (10 / 9 / 6 / OK)** |
| backend `test_moderation_isolation` / `test_material_naming` / `test_privacy` / `test_prod_architecture` | **OK (17 / 9 / 13 / 5)** |
| `scraper pytest tests -q` | **415 passed in 10.36s** |
| `docker compose ps` | все **9** контейнеров Up; `db`/`redis` healthy |
| Живой `run_vision_audit(limit=5)` | `1657/802/805` approved с Vision-метаданными (802: `title` и `type test→lecture`; 805: `title`/`discipline`/`type`/description), `1658/803` rejected (логотип/обложка), файлы/чанки удалены |
| Живой поток TG | `1662` (скан 7 стр.) после visibility timeout 3600 с обработан: `ready/approved`, Vision `title` + `subject_id=68`; `1697/1698/1699` — Vision-метаданные у новых фото |
| `frontend npm run build` | OK, `dist` 370.78 kB JS / 106.89 kB gzip |

### Состояние БД после задачи

| Метрика | Значение |
|---|---|
| `materials` | approved **1627**, rejected **14**, pending/processing **0** |
| `document_chunks` | 54 841 (без эмбеддингов 11 087) |
| Vision / text / ¥ | 152/300, 40/800, ¥0.3267 |
| Redis очереди | `bulk` 0, `high` 0, `celery` 0, `unacked` 0 |
| `approved` медиа без `[Vision:` | **465** (аудит не завершён; Vision-бюджет 300/сутки) |
| approved медиа с `[Vision:` и scraper-title | **296 из 301** (нужен бэкфилл, см. отчёт) |
| approved медиа с вердиктом «не учебный материал» | **17** (мемы/реклама/логотипы — требуют `rejected`, см. отчёт P0-3) |

### Ограничения и следующие шаги

1. **Отчёт ночного аудита:** `docs/OVERNIGHT_AUDIT_REPORT.md` — 3 P0-блокера, 7 P1, 10 P2,
   14 P3; дорожная карта §6. Главное: `POST /materials` обходит модерацию (P0-1), порты БД/
   Redis/MinIO на 0.0.0.0 с дефолтными паролями (P0-2), 17 мемов/рекламы в approved (P0-3).
2. Vision-аудит ограничен `VISION_MAX_CALLS_PER_DAY=300`; 465 старых медиа дочищаются
   лавинообразно (нужно разблокировать планировщик — P1-3: стартовый full-sync блокирует `tick()`).
3. `POST /materials` и форум в этой задаче не менялись (см. отчёт).

## 0.-27 Фаза 21 — обязательный Vision-гейт для фото/сканов, карантин на входе, Vision-аудит (2026-12-16)

Ветка `feature/scraper`. Миграций **нет**, `.env`/`docker-compose.yml`/Dockerfile не менялись,
образы не пересобирались, `docker compose down` не выполнялся, тома `db`/`minio`/`hf_cache`
не трогались. Перезапущены `backend`, `worker`, `worker-bulk`, `scraper`
(`docker compose restart`, без пересоздания — кэш HF в томе сохранён).

### Что теперь работает

| Слой | Факт |
|---|---|
| Карантин на входе | `POST /internal/ingest/material`: материалы с тегами `photo-material`/`scan-material` или изображения создаются `moderation_status='pending'` (`moderation_note='Фото/скан: ожидает проверки DeepSeek Vision'`) — до вердикта Vision не видны в поиске/каталоге/боте |
| Внутренний reprocess | `POST /internal/materials/{mid}/reprocess` (`X-Ingest-Token`): ставит все `material_files.storage_key` в очередь Celery `bulk`, `status='processing'`, `error_message=NULL` |
| Vision-классификация | `VISION_SYSTEM`/`parse_vision_json`: `is_educational` + `reject_reason`; `describe_pages` принимает валидный `is_educational=false` с пустыми `title`/`summary` |
| Обязательный гейт | `vision_trigger(..., force_media=True)` → `(True, "forced_media_gate")` при `vision_enabled`, игнорируя `subject_id` и `VISION_MIN_OCR_CHARS`; воркер вызывает его для изображений, тегов `photo-material`/`scan-material` и PDF-сканов |
| Отклонение мусора | `worker._reject_non_educational`: удаляет `material_files`/`document_chunks`/`material_phashes`, ставит `status='ready'`, `moderation_status='rejected'`, `moderation_note='AI Vision: <reason>'`, `moderated_at=now()`, `error_message`, удаляет объекты MinIO; `scraped_items_queue` (sha256) не трогается — повторно не скачивается |
| Одобрение | `is_educational=true` → метаданные/описание Vision + `_index_text(approve_moderation=True)`: `pending → approved`, `moderated_at=now()`, `moderation_note='AI Vision: учебный материал (…)'`; `rejected` не воскрешается |
| Vision недоступен | для фото/скана при `vision_meta is None` (лимит `VISION_MAX_CALLS_PER_DAY`, сбой API, выключен) материал остаётся/переводится в `pending` с понятной пометкой |
| Vision-аудит | `scraper.autoheal.run_vision_audit`: остаток `vision_calls` из бюджета, выборка `vision_audit_candidates` (сначала `pending` scraper, затем `approved` фото/сканы без `[Vision:` в `error_message`), `POST /internal/materials/{mid}/reprocess`; `autoheal-fast` — 15, `autoheal-deep` — 60 за проход |

### Проверки (факт)

| Проверка | Результат |
|---|---|
| `docker compose exec scraper python -m pytest tests -q` | **415 passed in 10.57s** (+5 `test_vision_audit.py`) |
| backend `python -m tests.test_deepseek_policy` | **ИТОГ: OK (10 проверок)** (+2 Vision-проверки) |
| backend `python -m tests.test_media_vision_gate` | **ИТОГ: OK (5 проверок)** |
| backend `test_phase10_fixes` / `test_prod_architecture` / `test_worker_llm` / `test_worker_photo_ocr` / `test_moderation_isolation` | **OK (9 / 5 / 6 / OK / 17)** |
| `GET /openapi.json` | путь `/internal/materials/{mid}/reprocess` присутствует |
| `scraper autoheal --mode fast --dry-run --limit 3` | `vision-audit: кандидатов=15`, `Vision 113/300`, остаток 187 |
| Живой аудит малой пачки (`run_vision_audit(limit=2)` ×2) | 1653/1654/1655 → `approved` (Vision `educational=True`, `[Vision: …]` в `error_message`); 1656 → `rejected` (`AI Vision: Бытовое фото детали с вопросом о её наличии; учебного контента нет.`), файлы и чанки удалены |
| `docker compose ps` / `docker stats` | все сервисы up; перезапуск без пересоздания, кэш HF на месте |

### Состояние БД после задачи

| Метрика | Значение |
|---|---|
| `materials` | approved **1600**, pending **3**, rejected **6** |
| Старые `approved` фото/сканы без `[Vision:` | **468** (дочищаются `autoheal-fast`/`deep` пачками 15/60 с учётом бюджета) |
| Redis `vision_calls` за сутки | **117 / 300** |
| Redis `LLEN bulk` | **0** |

### Ограничения и следующие шаги

1. 468 старых фото/сканов обрабатываются фоном: `autoheal-fast` (каждые 45 мин, до 15) и
   `autoheal-deep` (до 60). При исчерпании `VISION_MAX_CALLS_PER_DAY` материалы остаются
   `pending` до следующего дня — в поиск/бот не попадают.
2. UGC-загрузки (`uploader_kind=web|bot`) Vision-аудит не выбирает: их по-прежнему одобряет
   админ (карантинный слой UGC сохранён).
3. При `VISION_ENABLED=false` фото/сканы остаются `pending` (fail-closed) — для локальной
   отладки без Vision нужно учитывать это поведение.

## 0.-26 Фаза 20 — фиксы ночного прогона: `file_reference`, таймауты индексации, «мусорный OCR» (2026-12-15)

Ветка `feature/scraper`. Миграций **нет**. `docker compose down` не выполнялся, образы не
пересобирались, тома `db`/`minio`/`hf_cache` не трогались. Перезапущен только `worker-bulk`
(без пересоздания; кэш HF в `mai_svalka_hf_cache` на месте). В `.env` подняты лимиты
`LLM_MAX_CALLS_PER_DAY=800`, `VISION_MAX_CALLS_PER_DAY=300`, `LLM_MAX_DAILY_YUAN=4.0`,
`VISION_MAX_PAGES=2`; `DEEPSEEK_API_KEY` не тронут и не выводится.

### Что исправлено

| Слой | Факт |
|---|---|
| Telegram `file_reference` | `TelegramGateway.download_document/download_photo` ловят `FileReferenceExpiredError`, перечитывают сообщение (для альбома — все `ids`) через `get_messages(entity, ids=...)` и повторяют загрузку (1+2 попытки); `harvester` перед скачиванием пачки, прочитанной >45 мин назад, проактивно освежает `raw_view.raw` (`needs_reference_refresh`/`refresh_post_views`, `FILE_REFERENCE_TTL_MINUTES=45`) |
| Гонка старта | `scheduler.startup_sync_active()`: пока стартовый `full-sync` активен, `tick()` пропускается, `auto_tg_sync()` → `None` (убрана параллельная попытка второго TG-сбора в `telegram.lock`) |
| `worker-bulk` таймауты | `process_document`/`process_pdf_file`: `soft_time_limit=1800`, `time_limit=2100` (`INDEX_TASK_SOFT_TIME_LIMIT`/`INDEX_TASK_TIME_LIMIT`, дефолты в `config.py`/`docker-compose.yml`) |
| Аномальные файлы | `MAX_EMBED_CHUNKS=1500` — эмбеддинги первых 1500 чанков, остальные с `embedding IS NULL` и `search_tsv`; `MAX_INDEX_CHUNKS=5000` — потолок строк чанков (68 МБ markdown = ~113k); файл, `content_text`, `materials.search_tsv` полные; `SoftTimeLimitExceeded` в эмбеддингах/до индексации не оставляет `failed` (досохраняет остаток / `ready` с пометкой) |
| «Мусорный OCR» | `vision.is_noisy_ocr(text)` (низкая доля валидных слов ≥3 букв, одиночные буквы, мало букв/цифр); `vision_trigger` срабатывает при шуме даже если `meaningful_chars >= 80` (`triggered_noisy_ocr`), в рамках бюджета |
| Заголовки | `material_naming.is_noisy_title` (на базе `is_noisy_ocr`); шумные OCR-строки отбрасываются локальным неймингом, `needs_naming` видит мусорный title, `suggest_names`/`_llm_names` не сохраняют кракозябры — DeepSeek (`deepseek-flash`) или фолбэк с предметом/типом; `worker` заменяет мусорный/безликий существующий title результатом нейминга/Vision |
| Лимиты | `.env`, `.env.example`, `backend/app/config.py`, `scraper/scraper/settings.py`: 800 text / 300 vision / 4.0¥ / 2 страницы Vision (дефолты обновлены; реальные контейнеры получат новые env после пересоздания) |
| Зависимости | `scraper/requirements.txt`: `pydantic>=2.0` |

### Состояние БД и очередей после задачи

| Метрика | Значение |
|---|---|
| Материалы 493, 740, 1186, 1190 | `status='processing'`, `error_message=NULL` (были `failed` — `SoftTimeLimitExceeded`) |
| Redis `LLEN bulk` | **4** (задачи `process_document` для 493/740/1186/1190; `worker-bulk` перезапущен на новом коде) |
| `materials` | `ready` **1315**, `processing` **5** (4 возвращённых + материал 1372 в работе у `worker-bulk`) |

### Проверки (факт)

| Проверка | Результат |
|---|---|
| `docker compose exec scraper python -m pytest tests -q` | **410 passed in 13.91s** (+ `test_tg_file_reference.py`, тест блокировки AUTO TG при стартовом full-sync) |
| backend `test_deepseek_policy` | **ИТОГ: OK (8 проверок)** (+ `noisy_ocr_trigger` для «ПЕ ми 3 tere т)») |
| backend `test_material_naming` | **ИТОГ: OK (9 проверок)** (+ `noisy_ocr_title`: DeepSeek/фолбэк) |
| backend `test_worker_llm` / `test_phase10_fixes` / `test_prod_architecture` / `test_privacy` / `test_llm_fallback` / `test_worker_photo_ocr` | **OK (6 / 9 / 5 / 13 / 23 / OK)** |
| `docker compose config -q` | exit 0 |

### Ограничения и следующие шаги

1. **Пересоздать контейнеры для новых env**: `docker compose up -d --force-recreate backend worker worker-bulk bot scraper`
   (бэкап `hf_cache` перед `backend`/`worker` — `docs/01_ARCHITECTURE.md §4`). Код `scraper`
   смонтирован, но планировщик-процесс подхватит правки только после рестарта/пересоздания.
2. `worker-bulk` уже обрабатывает очередь `bulk` (concurrency=1): материалы с аномальным числом
   чанков получат `embedding IS NULL` для чанков после 1500-го и пометку в `error_message`.
3. Для экстремальных файлов (1186/1190) в `document_chunks` пишутся первые 5000 чанков
   (`MAX_INDEX_CHUNKS`), `content_text` и `materials.search_tsv` — полные.

## 0.-25 Фаза 19 — DeepSeek-only (`deepseek-flash`), экономия токенов, Vision, стоп-кран (2026-12-14)

Ветка `feature/scraper`. Миграций **нет**. `docker compose down` не выполнялся, образы не
пересобирались, тома `db`/`minio`/`hf_cache` не трогались. `.env` обновлён (существующий
`DEEPSEEK_API_KEY` не тронут, в отчёт не выводится); `GIGACHAT_CREDENTIALS` оставлен строкой,
но код его не использует. **Новые переменные `.env`/compose применятся после пересоздания
контейнеров** (`docker compose up -d --force-recreate backend worker worker-bulk bot scraper`,
перед `backend`/`worker` — бэкап `hf_cache` по `docs/01_ARCHITECTURE.md §4`).

### Что работает сейчас

| Слой | Факт |
|---|---|
| Провайдер LLM | Только DeepSeek (`https://api.deepseek.com`, `DEEPSEEK_MODEL=deepseek-flash`). GigaChat удалён из активного провайдера/fallback: `LLM_FALLBACK_PROVIDER=none`, `provider_chain()` backend и `client.chain` scraper — только `["deepseek"]`; `gigachat_chat*` — заглушки без сети; legacy `gigachat` в env нормализуется в `deepseek` |
| Compose env | `DEEPSEEK_API_KEY`, `DEEPSEEK_BASE_URL`, `LLM_PROVIDER`, `DEEPSEEK_MODEL=deepseek-flash` явно прокинуты в `scraper`, `backend`, `worker`, `worker-bulk`, `bot` (`docker compose config -q` → exit 0) |
| Бесплатные правила | Классификатор scraper сначала `SubjectIndex` по имени файла/пути/`topic_title`/подписи; `confidence>=0.7` → DeepSeek не вызывается (`classification_source=rules`). Автохил/reports тоже сначала бесплатные правила; `should_call_llm_for_material` блокирует LLM для `markup_quality=clean`, `heal_retry_count>=3`, уверенного `subject_id` без жалобы |
| Экономия токенов | `LLM_MAX_INPUT_CHARS=3000` (метаданные + начало/оглавление), `LLM_MAX_OUTPUT_TOKENS=400`, `DEEPSEEK_AUTOHEAL_REASONING_EFFORT=none` для фона, `DEEPSEEK_CHAT_REASONING_EFFORT=low` для живых ответов; статическая часть промпта (правила/схема/24 базовых предмета) — в начале `system` для Context Caching |
| Досье преподавателей | `DOSSIER_MIN_NEW_REVIEWS=3`: `needs_dossier`/SQL `teachers_needing_profile` пересобирают досье только при ≥3 новых отзывах с прошлой генерации или отсутствии досье при ≥3 отзывах; при стоп-кране досье не сохраняется |
| Дневной стоп-кран | `LLM_MAX_CALLS_PER_DAY=400`, `VISION_MAX_CALLS_PER_DAY=100`, `LLM_MAX_DAILY_YUAN=3.0`; счётчики в Redis `llm_budget:{date}:*` (TTL до 00:00 МСК) + fallback JSON `/app/.state/llm_budget.json`; учитываются `prompt_tokens`, `prompt_cache_hit_tokens`, `completion_tokens`, ¥. При достижении — фоновые вызовы пропускаются с WARNING; живые `/search/ai` не блокируются; после цикла автохила — одна сводная строка бюджета |
| Vision | `backend/app/services/vision.py` + `worker.py`: только изображение/скан-PDF + OCR < `VISION_MIN_OCR_CHARS=80` осмысленных символов + предмет не определён правилами; ≤`VISION_MAX_PAGES=1` страница, сжатие до `VISION_MAX_IMAGE_PX=1280` (JPEG q75), `image_url` base64 `detail=auto`, `reasoning_effort=none`, `max_tokens=400`; строгий JSON, `summary` → `content_text`/`document_chunks`/`search_tsv`, пустые поля материала заполняются |
| Зависимости | `gigachat` удалён из `scraper/requirements.txt` и `backend/pyproject.toml` (образы не пересобирались; для запуска текущих контейнеров не требуется) |

### Проверки (факт)

| Проверка | Результат |
|---|---|
| `docker compose exec scraper python -m pytest tests -q` | **404 passed in 12.18s** (вкл. `test_deepseek_policy.py` — 9 тестов) |
| backend `python -m tests.test_deepseek_policy` | **ИТОГ: OK (7 проверок)** |
| backend `test_llm_fallback` / `test_worker_llm` / `test_phase10_fixes` / `test_prod_architecture` | **OK (23 / 6 / 9 / 5)** |
| backend `test_material_naming` / `test_worker_photo_ocr` / `test_privacy` | **OK (8 / OK / 13)** |
| Живой Text JSON (1 вызов, `deepseek-flash`) | валидный JSON; prompt 81, completion 21 токен; ¥0.000165 |
| Живой Vision (1 вызов, `deepseek-flash`, PNG 960×360 с надписью) | валидный JSON: `title`, `subject_hint=Физика`, `summary` с `F = m a`, `confidence=0.9`; prompt 465, completion 120 токенов; ¥0.000945 |
| `docker compose config -q` | exit 0 |

### Ограничения и следующие шаги

1. **Пересоздать контейнеры для новых env**: `docker compose up -d --force-recreate backend worker worker-bulk bot scraper`
   (кэш HF сохраняется в томе `hf_cache`; бэкап перед пересозданием `backend`/`worker` — по §4).
   До этого работающий процесс видит старые env-переменные, хотя код уже смонтирован.
2. Цены `DEEPSEEK_PRICE_*_PER_M` (0.1/1.0/4.0 ¥ за 1M) — оценочные для расчёта стоп-крана,
   при необходимости уточнить в `.env`.
3. Vision проверяется на реальных «слепых» фото/сканах в `worker-bulk`/`worker` после пересоздания;
   живые unit-тесты покрывают триггер, сжатие 1280 px и формат payload.

## 0.-24 Фаза 18 — автономная прод-архитектура (2026-12-14)

Ветка `feature/scraper`. Применена миграция **`c7d2e9f4a1b8`** (`alembic upgrade head`,
`alembic current` = `c7d2e9f4a1b8`). В реальный `.env` добавлены рабочие ключи (старые
не тронуты). `GigaChat`-конфиг/клиент/модель не менялись. `docker compose down` не выполнялся,
тома `db`/`minio`/`hf_cache` не трогались. Образы **не пересобирались**: `TZ`/`tzdata`,
`worker-bulk`, `SCRAPER_DIR` и новые лимиты применятся после `docker compose up -d --build`.

### Что записано в реальный `.env`

`TZ=Europe/Moscow`, `TG_AUTO_SYNC_ENABLED=true`, `TG_SYNC_MINUTES=30`, `GITHUB_SYNC_HOURS=24`,
`WEB_HARVEST_HOURS=24`, `REVIEWS_SYNC_DAYS=7`, `AUTOHEAL_FAST_MINUTES=45`,
`AUTOHEAL_DEEP_CRON=0 4 * * 0`, `STARTUP_SYNC_IF_STALE_HOURS=6`, `MAX_UPLOAD_MB=100`,
`MAX_UPLOAD_REQUEST_MB=300`, `TG_MAX_FILE_MB=100`, `GITHUB_MAX_FILE_MB=100`,
`SCRAPER_MAX_FILE_MB=100`, `UGC_MAX_FILE_MB=100`, `OCR_MAX_SCAN_PAGES=25`.
Секреты/ключи не менялись и в отчёт не выводятся.

### Что теперь работает

| Слой | Факт |
|---|---|
| Время и расписания | `TZ=Europe/Moscow` в `docker-compose.yml` для `backend`, `worker`, `worker-bulk`, `bot`, `scraper`, `tg_collector`; `tzdata` в Dockerfile'ах. Планировщик: TG каждые `TG_SYNC_MINUTES=30`; GitHub раз в `GITHUB_SYNC_HOURS=24` с SHA-пречеком коммитов (не изменился → `skipped: sha_unchanged`); сайты раз в `WEB_HARVEST_HOURS=24`; отзывы раз в `REVIEWS_SYNC_DAYS=7`; автохил fast каждые `AUTOHEAL_FAST_MINUTES=45`, deep по cron `AUTOHEAL_DEEP_CRON=0 4 * * 0` (вс 04:00 МСК) |
| Стартовый сбор | `STARTUP_SYNC_IF_STALE_HOURS=6`: при старте `scraper`, если `last_full_sync_at` старше 6 ч (или отсутствует), в фоне запускается `run_full_sync(trigger="startup")` под `pipeline.lock` (ждёт lock до 120 с), цикл планировщика не блокируется |
| Мгновенный триггер | `/add_tg`, `/add_github`, `/add_site` в админ-чате → `POST /scraper/sources/add-*` (X-Admin-Token) → запись в `seed/tg_channels.yaml` / `.state/tg_chats.txt` / `web_sources.config_json` → `RPUSH scraper:sync_requests`; `scraper` на каждом тике `LPOP` и запускает `sync_single_source` (TG/один GitHub-репо/сайт) под `pipeline.lock` и `telegram.lock` |
| Автохил | `materials.heal_retry_count` (CHECK 0..3) + `markup_quality` (`clean|dirty|unknown`, индекс `ix_materials_autoheal`). `autoheal-fast`: только `subject_id IS NULL`, `confidence < 0.7`, открытая жалоба, `status='failed'`, новые непроверенные; `heal_retry_count < 3`; чисто размеченные не выбираются. `autoheal-deep`: дубли (`file_hash` + dHash), осиротевшие объекты MinIO, дерево, жалобы |
| Очереди | `worker`: `-Q high,celery` (живые пользователи + обратная совместимость); новый `worker-bulk`: `-Q bulk --concurrency=1`, `cpus: 2.0`, `mem_limit: 3g`. Scraper-ingest и reprocess → `bulk`; сайт/бот → `high`; дефолт `task_default_queue="high"` |
| Лимиты и OCR | 100 МБ: `MAX_UPLOAD_MB`, `TG_MAX_FILE_MB`, `GITHUB_MAX_FILE_MB`, `SCRAPER_MAX_FILE_MB`, `UGC_MAX_FILE_MB`; `scraper` `mem_limit: 1536m`; OCR: текстовый слой PDF — целиком, скан длиннее `OCR_MAX_SCAN_PAGES=25` — только первые 25 стр., PDF хранится целиком |
| `tsvector` | `services/tsvector.py` режет текст до ~500 КБ UTF-8 (NUL убирается) во всех `to_tsvector` worker/backend/scraper; `document_chunks` сохраняются целиком |
| Telegram Bot API 20 МБ | бот не падает: отвечает «Файл больше 20 МБ…» со ссылкой на веб-форму `/upload` (до 100 МБ) |
| Backfill dHash | CLI `python -m scraper backfill-dhash` (идемпотентно, `--dry-run`, `--limit`); выполнено: **223** записи в `material_phashes` (из 224 фото-материалов; единственный без файла — материал 1024 в ручном карантине), 0 ошибок; повторный `--dry-run` → `candidates: 0` |

### Состояние БД после задачи

| Метрика | Значение |
|---|---|
| `alembic_version` | `c7d2e9f4a1b8` |
| `materials` с `failed` | **0** (было 2: 493 и 740 переведены в `processing`, `error_message=NULL`) |
| Redis `LLEN bulk` | **2** (переиндексация 493 и 740) |
| `material_phashes` | **223** |
| `markup_quality` | `clean` 719, `unknown` 304 (после миграции) |

### Проверки (факт)

| Проверка | Результат |
|---|---|
| `pytest tests -q` (scraper) | **405 passed in 21.96s** |
| backend `python -m tests.test_prod_architecture` | **ИТОГ: OK (5 проверок)** |
| backend `test_phase10_fixes` / `test_ugc_layers` / `test_privacy` / `test_reports_heuristic` / `test_worker_photo_ocr` | **OK (9 / 8 / 13 / 3 / OK)** |
| `scraper autoheal --mode fast --dry-run --limit 3` | `candidates=3, processed=3, errors=0` |
| `docker compose config -q` | exit 0 |

### Ограничения и следующие шаги

1. **Применить compose/Dockerfile-изменения**: `docker compose up -d --build backend worker worker-bulk bot scraper`
   (кэш HuggingFace в общем томе `hf_cache` не теряется; перед пересозданием `backend`/`worker`
   бэкап кэша по `docs/01_ARCHITECTURE.md §4`). До старта `worker-bulk` две задачи переиндексации
   (493, 740) ждут в Redis-очереди `bulk`.
2. **Nginx-конфига в репозитории нет** (фронтенд в dev-режиме Vite) — `client_max_body_size 100m;`
   добавить некуда; при появлении reverse-proxy выставить 100m.
3. Ручная команда миграции после пересборки **не нужна** — миграция `c7d2e9f4a1b8` уже применена.
4. Стартовый `full-sync` при первом старте `scraper` может занять длительное время (TG/GitHub/сайты) —
   это фоновый поток под `pipeline.lock`, планировщик продолжает тикать.

## 0.-23 Фаза 17 — автоматический сбор (Telegram/GitHub/сайты) + автохил (2026-12-14)

Ветка `feature/scraper`. Миграций **нет**, `.env` **не менялся** (новые переменные только в
`.env.example` с дефолтами), образы не пересобирались, `docker compose down` не выполнялся,
тома `db`/`minio`/`hf_cache` не трогались. **`scraper` ещё не пересоздан** — новый
entrypoint/явный mount применятся командой `docker compose up -d scraper` (только scraper).

### Что теперь автоматически

| Что | Как |
|---|---|
| Entrypoint `scraper` | `python -u -m scraper scheduler`, `restart: unless-stopped`, явный mount `./scraper/.state:/app/.state` (у `tg_collector` тоже) |
| Инкрементальный Telegram | `scheduler.tick()` → `auto_tg_sync()` каждые `TG_SYNC_INTERVAL_MINUTES=180` (3 ч), без `--channels`: `approved` из `tg_channels.yaml` + 5 id из `.state/tg_chats.txt` |
| Ночной полный цикл | окно 2–5 UTC, раз в 24 ч: `sync-tg-mai → sync-github-mai → harvest-materials → overnight → autonomous_maintenance` (`full_sync.py`, лог `/app/.state/full_sync.log`, состояние `/app/.state/scheduler_state.json`) |
| Lock’и | `pipeline.lock` (`flock`, reentrant) вокруг тика/full-sync/overnight/harvest; `telegram.lock` вокруг Telethon-сессии (gateway + `tg-login`); старый `/tmp/overnight.lock` сохранён |
| `full-sync` вручную | `docker compose exec scraper python -m scraper full-sync` (под тем же lock, маркеры `[i/5] <этап>: START/OK`) |

### Приватные чаты (5, только локально в `.state/tg_chats.txt`, gitignored)

`-1002952183324` (ИиКГ/начерталка), `-1003505936948` (экзамены), `-1003012967605` (конспекты~),
`-1002893460657` (09.03.04 ПрогИнж 2025), `-1003014351506` (М30-211БВ-25). Все — форумы с
топиками; ранее недоступный `-1002893460657` теперь резолвится.

### Проверки (факт)

| Проверка | Результат |
|---|---|
| `pytest tests -q` (scraper) | **395 passed** (+12 `test_tg_auto_sync.py`) |
| `tg-probe-chat -1003505936948 --limit 500` | **7 топиков**, **500 сообщений** (id 1800–2314), **18 фото**, **21 документ** |
| `tg-probe-chat -1003012967605 --limit 500` | **36 топиков**, **500 сообщений** (id 1734–2284), **243 фото**, **18 документов** |
| `sync-tg-mai --dry-run --max-messages 100` (без `--channels`) | **6 каналов**, 122 топика, 500 сообщений, 95 фото, 49 документов, 0 ошибок; чекпоинт не тронут |

### Что изменилось в скрапере

* `tg/harvester.py`: топики форумов (`GetForumTopicsRequest`) → `tg_topic_id/tg_topic_title` в
  `payload_json`, «Ветка: …» в контексте привязки предмета (матчинг по названию топика);
  лимит файлов из `TG_MAX_FILE_MB` (дефолт **50 МБ**, потолок 200 МБ, проверка фактического
  размера после скачивания); forward-обход истории (`reverse=True`) и чекпоинт по фактически
  обработанному id (не перескакивает при обрыве по бюджету); фонд `topics_seen` в статистике.
* `tg/telethon.py`: `fetch_history(reverse=, reply_to=)`, `fetch_topics()`, file-lock сессии.
* CLI: `sync-tg-mai` (`--chats-file`, `--max-messages` дефолт 1500, resume по умолчанию),
  `tg-probe-chat`, `full-sync`.

### Ограничения и следующие шаги

1. **Применить compose-изменения**: `docker compose up -d scraper` (пересоздаст только
   scraper; `hf_cache` не используется scraper’ом, `backend`/`worker` не трогаются).
2. Первый реальный авто-TG-прогон после пересоздания пойдёт по 6 каналам без бюджетов файлов
   (можно ограничить `TG_SYNC_MAX_FILES`/`TG_SYNC_MAX_PER_CHANNEL` в `.env`).
3. `tg_photos_checkpoint.json` — легаси прошлых ручных скриптов, кодом не читается.
4. История читается от старых к новым по 1500 сообщений на канал за проход (продолжение с
   чекпоинта); полностью догрузится за несколько циклов, `--fresh` начинает с `min_id=0`.

## 0.-22 Фаза 16.1 — аудит: `/reports` в боте, изоляция карантина, шапка 390px (2026-12-14)

Ветка `feature/scraper`. Миграций **нет**, `.env` **не менялся** (K-3 — вариант A:
оставлен рабочий fallback `BOT_INGEST_TOKEN → SCRAPER_INGEST_TOKEN`, в `bot` добавлен
стартовый WARNING). Образы не пересобирались, `docker compose down` не выполнялся,
тома `db`/`minio`/`hf_cache` не трогались. Перезапускался только `bot`.

### Что починено (корневые причины)

| Баг | Причина | Фикс |
|---|---|---|
| `/reports` = «0 обращений», авто-пуши не приходят, `/mod` UGC = 0 | `bot._api_call` клеил `API_URL` к уже абсолютным `REPORTS_API`/`UGC_MODERATION_API` → `http://backend:8000http://backend:8000/…` → `httpx.InvalidURL: Invalid port: '8000http:'` | `flow.api_url()` + использование в `_api_call` |
| Молчаливое «0» | `except → continue`, `status != 200 → continue` без лога | `(sent, errors)`, `logging.warning` с кодом/телом, честный текст админу |
| `#1024` (0 чанков + `trash`) остался `approved` | эвристика шума не ловила авто-описание фото («Фотоматериал из 2 стр. …»), порог 2 жалобы | вариант C: `auto_photo_without_text()` → `pending` с первой жалобы |
| `download` отдавал файлы карантина | в `GET /materials/download/{key}` не было проверки `moderation_status` | 404 для не-`approved`, `X-Admin-Token` — исключение |
| Шапка 390px в 3 строки | чип группы до 208 px + правый блок не влезал в 358 px | чип `max-w-[8rem]` на `<sm`, `nav px-3` |
| `pending` в `/structure`, `/teachers/{id}`, `/me/favorites`, `vote`, `POST /reports` | не было фильтра `approved` | добавлен во всех местах |

Дополнительно: `reject` сначала пишет БД-транзакцию и только потом удаляет объекты
MinIO; `create_material_record` убирает загруженные объекты при сбое вставки/коммита;
`process_document.delay` больше не блокирует event loop; легаси `process_type` в боте
идёт через `/internal/ugc/materials`.

### Фактическое состояние стенда сейчас

| Метрика | Значение |
|---|---|
| `materials` | **1015**, `moderation_status='approved'` — **1014**, `pending` — **1** (материал **1024**, ручной карантин для проверки) |
| `user_reports` | **1** — реальный тикет **#42** (`material_id=1024`, `trash`, статус **`auto_quarantined`**, в `auto_action_log` — `old_moderation_status=approved`) |
| `material_files` / `document_chunks` | **1015** / **38678** |
| `material_phashes` / `upload_prefs` | **0** / **0** (синтетика тестов убрана) |
| `/m/1024`, `/materials/download/{key}` | **404** (проверено HTTP) |
| `GET /reports?status=auto_quarantined` | **200**, содержит `#42` |
| Логи `bot` после рестарта | `Invalid port` — **0**; `GET /reports?status=open` и `auto_quarantined` → **200** |

### Тесты (факт)

`test_bot_api_urls` **OK (4)**, `test_bot_api_probe` (в контейнере `bot`) **OK (6)**,
`test_reports_heuristic` **OK (3)**, `test_moderation_isolation` **OK (17)**,
регрессия: `test_reports` 27, `test_ugc_pipeline` 12, `test_privacy` 13,
`test_moderation_view` 8, `test_ugc_layers` 8, `test_tg_upload_flow` 6 — **все OK**.
`npm run build` — **OK**, `tsc` 0 ошибок, `✓ built in 55.80s`.

### Скриншоты

`.screenshots/debug_01_mobile_header_group.png` — 390×844, шапка в одной строке
(`SD`, поиск, чип `М8О-202БВ-25 · 2 курс`, «Кабинет ★3», `+`), `header` 89 px.
`.screenshots/debug_02_material_quarantine_or_404.png` — `/m/1024` → «Материал не найден».

### Как проверить вручную (Telegram)

В админ-чате: `/reports` → карточка «Жалоба #42 · trash · auto_quarantined» с кнопками
«✅ Закрыть» / «↩️ Вернуть из карантина» / «🗑 Удалить материал»; `/mod` → «Карточек UGC: 0,
из Telegram-сбора: 0» (без ошибок URL). «↩️ Вернуть из карантина» вернёт материал 1024
в `approved` и карточка снова откроется по `/m/1024`.

### Ограничения и следующие шаги

1. **`BOT_INGEST_TOKEN` не задан** — бот использует `SCRAPER_INGEST_TOKEN` как общий
   секрет (WARNING в логе). Для разделения доверия нужен отдельный токен в `.env`
   и одновременное пересоздание `backend`+`bot`.
2. **Порог одиночной жалобы** работает только для фото/сканов без OCR и смыслового
   описания; остальные материалы скрываются по 2 жалобам от разных `reporter_key`.
3. **Материал 1024 оставлен в `pending`** — это проверка изоляции; вернуть можно
   кнопкой в боте или `PATCH /reports/42 {restore_material:true}`.
4. `material_phashes` пуст → dHash-дедуп по-прежнему работает только для новых фото.



Ветка `feature/scraper`. Применена миграция **`b4e8d2f6a1c3`**
(`alembic upgrade head`, `alembic current` = head). `.env` не перезаписывался —
новые ключи только в `.env.example` (`REPORTS_RATE_PER_HOUR=5`,
`REPORTS_RATE_PER_DAY=25`, `REPORTS_MAX_ATTACHMENT_MB=10`). Образы не
пересобирались, тома `db`/`minio`/`hf_cache` не трогались, `docker compose down`
не выполнялся, новых зависимостей нет. `backend` подхватил код через
`uvicorn --reload`; `bot` перезапущен не был (код подхватится при следующем
рестарте; уведомления работают только при заданном `TG_ADMIN_CHAT_ID`).

### Что умеет система

| Слой | Факт |
|---|---|
| `POST /reports` | JSON или `multipart/form-data`; `kind=material_report|bug_report`; категории `trash|wrong_meta|pii|duplicate|broken_file` и `ui_bug|search_bug|upload_bug|other`; лимит скользящего окна **5/час, 25/сутки** на анонимный `reporter_key` (хэш cookie/IP) + IP → **429** с `Retry-After`; 1 открытая жалоба на материал от того же ключа → **409** |
| Скриншот | только изображение по magic bytes, ≤10 МБ, `probe_image` (image-бомбы), **EXIF/GPS вычищаются** `ugc_photos.normalize_page` до заливки в MinIO (`reports/<uuid>.jpg`) |
| Санитизация | описание → `privacy.mask_contacts`; `client_meta` — только `viewport`, `user_agent`, `console_errors` (≤4 КБ), лишние ключи отбрасываются |
| Авто-триаж `pii` | контакты в `title`/`description` маскируются, `search_tsv` пересчитывается, тикет → `auto_fixed`, diff `old/new` в `auto_action_log` |
| Авто-триаж `trash`/`broken_file` | ≥2 жалоб от разных `reporter_key` **или** 0 текстовых чанков + жалоба `trash` + эвристика шума → материал `moderation_status='pending'` (скрыт из каталога/поиска/карточка 404), **файл в MinIO цел**, тикет → `auto_quarantined`; старые значения в логе для отката |
| Авто-триаж `duplicate` | ID дубля из описания (`/m/123`, `#123`, `дубль 123`) или совпавший sha256/dHash → карантин дубля, тикет → `auto_quarantined` |
| `wrong_meta` | остаётся `open` с `auto_action_log.action='queued_for_classifier'`; ночной `--only reports` может исправить при `confidence ≥ 0.8` (diff в лог) |
| `bug_report` | тег подсистемы (`ui/search/upload/materials/tree/forum/ai`) в `auto_action_log`; сводка `GET /reports/export.md` (Markdown, `require_admin`) |
| Админ-ручки | `GET /reports?status=&kind=&limit=`, `PATCH /reports/{id}` (`resolved`/`dismissed`, `restore_material=true` — откат карантина по `old_moderation_status`, `delete_material=true` — удаление файлов MinIO/чанков/dHash + `rejected`) |
| «Самохил» | `autonomous_maintenance --only reports` (+ в ночном `maybe_run_nightly`): ≤20 жалоб за прогон, `--dry-run` без БД/LLM, LLM (GigaChat) + эвристика, только карантин `pending`, никакого жёсткого удаления |
| Telegram-бот | `/reports` в админ-чате: `open` + `auto_quarantined` с кнопками «✅ Закрыть» / «↩️ Вернуть из карантина» / «🗑 Удалить материал»; фоновый `reports_notify_worker` (`TG_REPORT_POLL_SECONDS=60`) шлёт новые тикеты в `TG_ADMIN_CHAT_ID`, если переменная задана (первый проход не спамит) |

### Отдельный баг-фикс

`backend/app/services/ugc_limits.py`: `_redis_state` распаковывал 3 результата
pipeline в 2 переменные (`ValueError` перехватывался и окно читалось из пустой
памяти процесса — лимит не срабатывал при живом Redis). Исправлено на
`_removed, oldest_rows, count`; скользящее окно теперь реально ограничивает и
UGC-загрузки, и жалобы.

### Frontend

`HeaderSearch` больше не рендерит `[не указано]`/технические заглушки
(`cleanMetaText` понимает скобки); `MaterialPage` — бейдж **СКАН БЕЗ ТЕКСТА**
в стиле карточки, контраст института `text-slate-200`, кнопка «Пожаловаться» +
`ReportModal`; глобальная кнопка «Сообщить о баге» в футере + `BugReportModal`
(адрес, экран, UA, `console_errors`); `UploadPage` — бейдж `Стр. N` поверх
миниатюры, кнопки `↑ ↓ 🗑` в ровной строке; `SearchableSelect` — контраст
`text-slate-200`/`placeholder:text-slate-300`; мобильная навигация —
`scrollIntoView({inline:"center"})` активной вкладки + `pr-6`.

### Тесты и смоук (факт)

| Проверка | Результат |
|---|---|
| backend `tests.test_reports` (HTTP+БД+MinIO, с уборкой) | **ИТОГ: OK (27 проверок)** |
| `pytest tests -q` (scraper) | **383 passed in 18.67s** (+4 теста `--only reports`) |
| backend регрессия (`test_privacy`, `test_ugc_layers`, `test_security_p0`, `test_moderation_view`, `test_ugc_pipeline`) | **OK (13 / 8 / 9 / 8 / 12)** |
| `npm run build` (frontend) | **OK**, `tsc` 0 ошибок, `✓ built in 43.33s` |
| `autonomous_maintenance --only reports --dry-run` | `reports=0, processed=0, errors=0, dry_run=true` |
| Smoke `POST /reports` (жалоба+файл, баг) | `200 open` оба; уборка: `user_reports` **0**, вложение в MinIO удалено |
| Состояние после тестов | `materials` **1015** (все `approved`), `pending`/`rejected` 0, `user_reports` **0** |

### Скриншоты (`.screenshots/`)

`fix_01_search_modal_desktop.png`, `fix_02_library_filters_desktop.png`,
`fix_03_material_desktop.png`, `fix_04_report_material_modal.png`,
`fix_05_bug_report_modal.png` (CSS 1440×900; PNG 1800×1125 при DPR 1.25);
`fix_06_library_mobile.png`, `fix_07_upload_mobile.png` (CSS 390×844; PNG
488×1055). Формы в UI не отправлялись.

### Ограничения и следующие шаги

1. **`TG_ADMIN_CHAT_ID` по-прежнему не задан** — `/reports` и уведомления в
   админ-чат работают после задания переменной и пересоздания контейнера `bot`;
   API-ручки доступны с `ADMIN_API_TOKEN`.
2. **`wrong_meta` не правится синхронно в HTTP-запросе** — жалоба остаётся
   `open`, ночной `--only reports` пробует классификатор (≤20 за прогон,
   `confidence ≥ 0.8`), иначе ждёт админа.
3. **Авто-карантин `trash` на 0 чанков** опирается на эвристику (маркеры
   рекламы/шума + техническое имя) — при сомнительной записи лучше пропуск.
4. **Уведомления бота не сохраняют «прочитанность» между рестартами** —
   `_SEEN_REPORT_IDS` в памяти процесса; после рестарта первый проход только
   запоминает текущие тикеты (без отправки).
5. **Вложения жалоб не отдаются публичным эндпоинтом** — ключ хранится в
   `user_reports.attachment_key` и удаляется при уборке/отказе.

## 0.-20 Фаза 15 — безопасный UGC (сайт + бот), карантин и UX (2026-12-14)

Ветка `feature/scraper`. Применена миграция **`f2b7c9d1a4e6`**
(`alembic upgrade head`). `.env` не перезаписывался — новые ключи `UGC_*` и
`BOT_INGEST_TOKEN` добавлены только в `.env.example` с безопасными дефолтами.
Образы **не пересобирались** (фото→PDF только на Pillow, `img2pdf` не
добавлялся), тома `db`/`minio`/`hf_cache` не трогались, `docker compose down`
не выполнялся, `worker.max_processing=3` не менялся. Перезапущен только `bot`.

### 5 слоёв защиты UGC (единый пайплайн для web и бота)

| Слой | Что делает | Где |
|---|---|---|
| 1 | Скользящее окно 5/10 мин и 20/сутки на `user`/`tg_user`/`IP`, 429 + `Retry-After` по-русски | `services/ugc_limits.py` |
| 2 | magic bytes (не доверяем расширению/MIME), 25 МБ/файл, ≤40 фото, ZIP- и image-бомбы, min сторона 350 px, `safe_filename` | `services/ugc_validation.py` |
| 3 | sha256 + dHash (Хэмминг 6) **до** MinIO, отсев пустых/спам-текста; дубль → `duplicate` со ссылкой на существующий `/m/{id}` | `services/ugc_dedup.py` |
| 4 | `title`/`description` через санитайзер ПДн: телефоны/e-mail/`t.me`/`@ники` → `[скрыто]`, ФИО преподавателей и `[Фото…]` сохраняются | `services/privacy.py` + `ugc_pipeline.py` |
| 5 | `moderation_status='pending'` до решения админа; `reject` удаляет объект MinIO, `material_files`, чанки и dHash, запись остаётся `rejected` с причиной | `services/ugc_pipeline.py`, `routers/moderation.py` |

### Что изменилось в API

* `POST /ugc/materials` (cookie) и `POST /internal/ugc/materials`
  (`X-Bot-Token` + `X-TG-User-Id`, fail-closed 503/403) → `pending|published|duplicate`;
* `GET /moderation/queue`, `GET /moderation/count`, `POST /moderation/{id}/approve|reject`
  (только `X-Admin-Token`);
* `GET /autocomplete?kind=institutes|subjects|teachers|groups`;
* `GET/PUT/DELETE /me/upload-prefs` (+ внутренние для бота) — институт/группа/предмет
  по умолчанию и `skip_prompts`;
* каталог, карточка, `/search`, `/search/ai`, `/tree`, `/stats` отдают только
  `approved`; `pending` публично = 404.

### Фото-материалы

EXIF-поворот, **полная очистка метаданных** (новый `Image` — без GPS и модели
телефона), даунскейл до 1600 px, JPEG q80, склейка в один **детерминированный**
PDF (фиксированные `creationDate/modDate` + стабилизация `/ID`), маркеры
`[Фото]`/`[Фото, N стр.]` и теги `photo-material`/`photo-pages-N` — совместимо с
`harvest_report.py` и бейджем ФОТО в карточке.

### Telegram-бот

Файл/фото/альбом принимаются сразу (альбом склеивается по `media_group_id` с
дебаунсом 2.5 c); ответ — «принято на модерацию / дубль со ссылкой / лимит /
причина отказа». Кнопка **«✅ Запомнить и больше не спрашивать»**, `/settings`
(институт кнопками, сброс), `/mod` — очередь UGC с ✅/❌ (отказ удаляет файл).

### Frontend

Sticky-поиск с `Ctrl+K` → `/library?q=…`; мобильные «Фильтры (N)» (тач 44 px) и
счётчики институтов; карточка с бюджетом 4 бейджей; встроенный просмотр PDF и
кликабельные метаданные; `/upload` — превью фото с перестановкой/удалением,
бейдж «Соберётся в 1 PDF из N стр.», камера, автодополнение, «Запомнить…»,
шаги Проверка → Загрузка → На модерацию, toast при дубле.

### Тесты (факт)

| Проверка | Результат |
|---|---|
| backend `tests.test_ugc_layers` | **ИТОГ: OK (8)** |
| backend `tests.test_tg_upload_flow` | **ИТОГ: OK (6)** |
| backend `tests.test_ugc_pipeline` (БД+MinIO, с уборкой) | **ИТОГ: OK (12)** |
| backend `tests.test_ugc_api_smoke` (HTTP, с уборкой) | **ИТОГ: OK (10)** |
| регрессия backend (`test_privacy`, `test_moderation_view`, `test_chunk_filters`, `test_security_p0`, `test_extractors`) | **OK** |
| `pytest tests -q` (scraper) | **379 passed in 19.81s** |
| `npm run build` (frontend) | **OK**, `tsc` без ошибок, `✓ built in 43.87s` |
| После тестов | `materials` **1015** (все `approved`), `pending`/`rejected` 0, `material_phashes` 0, `upload_prefs` 0, тестовых материалов **0** |
| Дерево (факт) | без `institute_id` **294**, без `subject_id` **300**, без `teacher_id` **971** |

### Ограничения и следующие шаги

1. **Телеграм Bot API не отдаёт боту файлы > 20 МБ** — бот честно просит
   загрузить такой файл на сайте (там лимит 25 МБ).
2. **`TG_ADMIN_CHAT_ID` в `.env` не задан** — карточки в админ-чат сами не
   прилетают; очередь доступна по `/mod` (и в API с `ADMIN_API_TOKEN`).
   Чтобы включить автоуведомления, задайте `TG_ADMIN_CHAT_ID` и пересоздайте
   контейнер `bot` (`restart` не перечитывает `env_file`).
3. **Группа в профиле загрузки** сохраняется как `group_id` (если передана), но
   форма сайта пока выбирает институт/предмет: группа берётся из `ProfileChip`.
4. **dHash-индекс копится только для новых UGC-фото**; 219 исторических
   фото-материалов не имеют отпечатков (пересчёт — отдельная задача).
5. Материалы в карантине индексируются воркером (файл готов к публикации), но в
   RAG и каталог не попадают до `approve`; при `reject` чанки удаляются.

### Как потыкать вручную (3 строки)

```powershell
# 1) сайт: /upload → фото конспекта (2–3 страницы) → «Отправить на модерацию» → «принято на модерацию»
# 2) повторно тот же файл → toast «Этот материал уже есть в базе» со ссылкой; битый .pdf → «Формат не поддерживается»
# 3) бот: отправьте альбом фото, затем /mod (в админ-чате) → ✅ Одобрить / ❌ Отклонить
docker compose exec -T backend python -m tests.test_ugc_api_smoke
```

## 0.-19 Фаза 14 — ежедневный «самохил»: `autonomous_maintenance` (2026-12-14)

Ветка `feature/scraper`. Миграций **нет**, `.env` не перезаписывался (ключи
`SCRAPER_MAINTENANCE_*` добавлены только в `.env.example`), тома `db`/`minio`/
`hf_cache` не трогались, `docker compose down` не выполнялся. `backend`/`worker`
не менялись; пересоздавался только `scraper` (код монтируется томом `./scraper`).

### Аудит предыдущего прогона (фото/сканы)

| Метрика | Значение |
|---|---|
| `materials` | **1015** (ready 1013, failed 2, processing 0), `document_chunks` **38 678** |
| Дыры дерева (до прохода) | без `institute_id` **481**, без `subject_id` **597**, без `teacher_id` **1008**; полностью привязано **6** |
| Фото/сканы | **219** материалов (218 `photo-material` + 1 `scan-material`), у всех маркер в заголовке |
| `frontend` `npm run build` | **OK**, `✓ built in 44.39s` (dist/index.html + 2 ассета); временный `frontend/build_photos.log` и `build_check.log` удалены |
| Материал **493** | `failed` (`SoftTimeLimitExceeded`), файл 2.7 МБ на месте, **3456 чанков** уже записаны — переиндексация возможна, но повторит таймаут; оставлен `failed` до ручного решения |
| Материал **740** | `failed`: `ProgramLimitExceeded` — строка > 1 МБ для `tsvector`; переиндексация не поможет (нужно дробление чанков в backend), оставлен `failed` |
| Материал **809** | `ready` и **проиндексирован** (2358 чанков, 1.06 МБ текста) — отдельная переиндексация не нужна |
| MinIO | объектов **1028**, ключей в `material_files` **1015**, «осиротевших» **13** (12.6 МБ): 11 PDF удалённых web-шумовых материалов от 13.12 20:46–20:51 (на момент прогона младше 24 ч) + 2 `demo-material.txt` от 09.12 (удалены мини-тестом) |
| ПДн/контакты | `title` **0**, `description` **1** (материал 487 — shell-промпт `root@kuantan`, не контакт), чанков по широкому правилу отчёта **673**: из них 670 — служебные `@`-токены кода/Doxygen/линкера (`@plt`, `@GLIBC_2`, `@vitos`), 78 — числа из данных KSP; `t.me`/`vk.com`/e-mail — **0**. Реальных утечек нет, санитайзер эти токены намеренно не трогает |

### Что появилось

| Слой | Факт |
|---|---|
| `scraper/scraper/maintenance.py` | `MODULES = tree|pii|dossiers|storage`; `ProgressReporter` (строка каждые 10 %), `TreeResolver`, `run_tree/run_pii/run_dossiers/run_storage`, `run_maintenance`, `maybe_run_nightly`; лог `/app/.state/maintenance.log`, состояние `/app/.state/maintenance_state.json`, lock `maintenance.lock` |
| `scraper/scraper/pii_sanitizer.py` | маскировка телефонов/почты/`t.me`/`vk.com`/`@ников`/студбилетов; сохраняет ФИО преподавателей, маркеры `[Фото…]`/`[Скан…]`, домены `mai.ru`/`mai904.ru`/`strela.mai.ru`, `@`-теги кода |
| `repository.py` | 12 функций: выборка дыр дерева, первые 3 чанка, 5 справочников, `update_material_tree` (только пустые поля), ПДн-выборки/обновления (+`search_tsv`), `dossier_candidates`, `count/reset_stale_processing`, `storage_keys` |
| `storage.py` | `list_objects()` — SigV4 `ListObjectsV2` на stdlib (+ `_sign`/`_canonical_query`/`_parse_list_response`) |
| `classify_index.py` | `iter_group_tokens()`; `SubjectIndex` — мягкая основа длинных слов (`дискретной` → `дискрет`), короткие (< 7) строго |
| `scheduler.py` | в `tick()` — `maybe_run_nightly()` (окно 2–5 ч, интервал 24 ч) |
| `__main__.py` | `autonomous_maintenance --limit N --dossier-limit M --only … --dry-run --log PATH` |
| `pipeline/materials.py` | `ingest_file()` чистит `title`/`description` на входе |
| `tests/test_autonomous_maintenance.py` | 22 теста |

### Тесты

| Проверка | Результат |
|---|---|
| `pytest tests -q` (scraper) | **379 passed in 22.28s** (было 357; +22) |
| `test_no_ml_imports` | зелёный (ML не импортируется) |
| `--only storage --dry-run` | 1028 объектов, 13 сирот (12.6 МБ), удалено 0, `stale processing` 0 |
| `--only pii --dry-run` | 673 чанка просмотрено, к маскировке 0 (только служебные токены) |

### Мини-тест `--limit 10 --dossier-limit 2` (факт)

| Модуль | Результат |
|---|---|
| `tree` | 10 материалов, привязано **4** (`teacher_id` +4: Анисимов В.М. ×3 — материалы 8/9/13, Черкасова М.В. — материал 14; все подтверждены титульником/ссылками), 6 пропущено, **0 ошибок** |
| `pii` | 1 материал, 10 чанков — маскировать нечего (только shell-промпты) |
| `dossiers` | кандидатов 4, к обновлению 2, **обновлено 2** через GigaChat (резервный host `api.giga.chat`), 0 ошибок |
| `storage` | 2 `demo-material.txt` (09.12) удалены, 11 web-шумовых PDF младше 24 ч — оставлены до следующей ночи |
| Прогресс в логе | `[2026-12-14 07:48] [storage] 50% выполнено | осталось 50% (1/2)` … `100% выполнено` — формат соблюдён |
| После прохода | без `teacher_id` **1008 → 1004**; `failed` 2 (493/740), `processing` 0 |

### Полный фоновый проход (запущен 2026-12-14 07:50:52 UTC)

Команда: `docker compose exec -d scraper sh -c "cd /app && python -m scraper
autonomous_maintenance > /app/.state/maintenance_full.log 2>&1"`, PID **14**
(из `/app/.state/maintenance.lock`), лог `/app/.state/maintenance_full.log`,
прогресс — `/app/.state/maintenance.log`.

| Модуль (по первым данным) | Факт |
|---|---|
| `tree` | **1006** материалов, привязано **327** (`inst=187`, `subj=297`, `teacher=33`), пропущено 679, **0 ошибок**; в БД: без `institute_id` 481→**294**, без `subject_id` 597→**300**, без `teacher_id` 1004→**971** (привязано к институту 721, к предмету 715, к преподавателю 44) |
| `pii` | 674 строки просмотрено, к маскировке 0 (только `@`-теги кода и shell-промпты) |
| `dossiers` | 12 к обновлению, идёт через GigaChat (резервный host), 0 ошибок на момент остановки отчёта |
| `storage` | запускается после досье; сирот старше 24 ч уже нет |

Чтобы смотреть прогресс (PowerShell):

```powershell
docker compose exec scraper tail -f /app/.state/maintenance.log
docker compose exec scraper tail -f /app/.state/maintenance_full.log
docker compose exec scraper cat /app/.state/maintenance.lock   # PID живого прохода
```

### Ограничения и следующие шаги

1. **ПДн-метрика отчёта остаётся 673**, потому что широкое правило
   `harvest_report.py` ловит `@`-теги листингов; для «честной» метрики нужен
   отдельный счётчик реальных контактов (телефоны/почта/`t.me` = 0).
2. **Материал 740** нельзя переиндексировать без дробления чанков в `worker`
   (ограничение `tsvector` 1 МБ) — отдельная задача backend.
3. **Осиротевшие web-шумовые PDF** (11 шт., 12.6 МБ) удалятся автоматически
   следующим ночным прогоном (правило «старше 24 ч»).
4. Ночное окно считается по **локальному времени контейнера (UTC)**: 02:00–05:00
   UTC = 05:00–08:00 МСК; меняется `SCRAPER_MAINTENANCE_HOUR_FROM/TO`.
5. Авто-раскладка консервативна: `institute_id` заполняется только по шифру
   группы/предмету с кафедрой; фамилия без подтверждения расписанием не
   привязывается (лучше пропуск, чем ложная привязка).

## 0.-18 Фаза 13 — фото, изображения и сканы во всех трёх источниках (2026-12-13)

Ветка `feature/scraper`. Миграций **нет** (`materials.tags` — существующая
ARRAY-колонка), `.env` не перезаписывался (новые переменные только в
`.env.example`, дефолты безопасны), том `hf_cache` не удалялся. Перед
пересозданием `backend`/`worker` кэш HuggingFace **забэкаплен** в отдельный
named volume `mai_svalka_hf_cache_backup` (`tar`, 2.0 ГБ). Платные Vision API не
подключались: OCR — локальный `tesseract 5.5` (`rus+eng`).

### Что теперь умеют все три источника

| Источник | Фото/сканы | Группировка | Порядок страниц |
|---|---|---|---|
| Telegram (`sync-tg-mai`) | сжатые фото (`msg.photo`), альбомы `grouped_id`, изображения-документы (`image/*`), PDF-сканы без текста | альбом + серия подряд идущих фото одного автора в окне 12 мин → один PDF; >40 стр. — «часть K» | `message_id` (линейный, альбом не перемешивается) |
| GitHub (`sync-github-mai --images-only`) | `jpg/jpeg/png/webp/bmp/tif` из учебных папок/галерей | одна логическая папка (`lections/lec_04/`, `kr1/`) → один PDF | естественные имена (`1,2,…,10`), EXIF — только для `IMG_1234.jpg` |
| Сайты (`harvest-materials --skip-github`) | `<img>`/`srcset`/ссылки на изображения учебных страниц | одна страница/галерея → один PDF | порядок DOM |

Антишум: `logo/icon/badge/shields/favicon/sprite/banner/screenshot/avatar/
emoji/preview/cover/assets/img/icons` + минимальная сторона 350 px (TG — 360),
aspect ≤ 6 (баннеры), файл ≥ 12 КБ. Дедуп: `sha256` + dHash (64-бит, порог
Хэмминга 6, индекс `/app/.state/image_hashes.json` общий для трёх источников).

Маркировка: заголовок `[Фото]` / `[Фото, N стр.]` / `[Скан, N стр.]` /
`[Фото, N стр., часть K]`, теги `photo-material` / `scan-material` /
`photo-pages-N`, бейдж **ФОТО** в карточке материала. Описание всегда непустое
(«Фотоматериал из N стр., текст распознаётся автоматически (OCR)»).

### OCR в `worker`

`app/services/image_ocr.py`: изображение → OCR; PDF-скан — **постранично**
(`first_page=i, last_page=i`, dpi 200), до 40 страниц, без загрузки всех
страниц в RAM. Текст сшивается `--- Страница N ---` в один `content_text`.
Пустой/нечитаемый лист → `ready` + `OCR_EMPTY_NOTE` (файл доступен, воркер не
падает). `max_processing=3` не менялся.

### Тесты

| Проверка | Результат |
|---|---|
| `pytest tests -q` (scraper) | **357 passed** in 17.52 s (было 328; +29) |
| backend `python -m tests.test_worker_photo_ocr` | **ИТОГ: OK** (image kind, marker в privacy, разделители, постраничный OCR, пустой лист, реальный tesseract) |
| `test_no_ml_imports` | зелёный (torch/onnx не загружены) |

### Живой прогон (итоги)

| Этап | Факт |
|---|---|
| Telegram `--fresh` | `@mai_konspekty_pmi`: 12 сообщений → **2** материала; `-1003505936948` («экзамены»): 2000 сообщений → **31** материал (`last_msg_id=2314`) |
| Telegram `--resume` | «конспекты~» (`-1003012967605`): 2000 сообщений, **137** фото-материалов (169 фото + 1 скан всего по TG); прогон остановлен вручную после 38 минут, чтобы перейти к GitHub/Web (прогресс в БД, чекпоинт канала не сохранён) |
| Баг по ходу | зависшее скачивание Telethon → добавлен `DOWNLOAD_TIMEOUT_SECONDS=180`; после перезапуска `--resume` продолжил без потерь |
| GitHub `--images-only` | 78 найдено → 22 принято → 468 файлов; **49** фото-материалов залито, 35 дублей (dHash/blob), 45 отказов антишума (tiny_image/banner/logo), 0 `ingest_failures` |
| Веб `harvest-materials --skip-github` | 14 источников, 283 с; 11 «фото-материалов» из новостных/рекламных страниц mai.ru были **удалены** как шум, фильтр ужесточён (учебные маркеры в URL/именах картинок); образовательных галерей на текущих источниках нет — **0** валидных web-фото |
| БД | `materials` **1015** (было 792, +223), `ready` **1013**, `failed` **2** (старые 493/740), `processing` **0**; чанков **38 678** |
| Фото/сканы | **219** материалов (218 `photo-material` + 1 `scan-material`), **156** многостраничных, **62** одиночных, **16** без OCR-текста (честный «скан без текста»), **все 219 с маркером** |
| Примеры | `[Фото, 3 стр.]`, `[Фото, 5 стр.]`, `[Фото, 22 стр.]`, `[Фото, 11 стр.]`, `[Скан, 22 стр.]`; OCR-заголовки вида «§4. Ранг матрицы, обратные матрицы, СЛАУ» |
| RAM | `scraper` пик **279 MiB / 512**, в покое 77 MiB; `worker` до **2.64 GiB**, OCR постранично, OOM нет |
| Метрики | `технические имена: 0`, `пустых описаний: 0`, `title ILIKE 'учебный материал%': 0`, очередь `t.me`: **0** |

### Найденные и исправленные по ходу прогона баги

1. **`privacy._strip_lone_surnames`** принимал «Фото»/«Скан» за фамилию →
   заголовок терял маркер (`[ ]`). Исправлено в `scraper/privacy.py` и
   `backend/app/services/privacy.py` (`фото/скан/стр` в `_TITLE_KEEP_WORDS`).
2. **`material_naming.is_generic_title`** считал «Учебные материалы (PDF) [Фото]»
   безликим и worker переименовывал материал. Теперь наличие маркера
   `[Фото…]/[Скан…]` отключает переименование.
3. **Зависшее скачивание Telethon** (файл в другом DC, соединение рвётся) —
   добавлен таймаут 180 с, обход продолжается, файл пропускается.
4. **Кэш деревьев GitHub** мог не содержать изображений (создан до Фазы 13) —
   `--images-only` принудительно перечитывает дерево.

### Ограничения и следующие шаги

1. Исторические названия (`[ ]`, `[скрыто]`, «Учебные материалы (PDF)`) уже
   восстановлены по `tags`; SQL-скрипт остаётся в
   `scraper/.state/repair_photo_titles.sql` для повторного применения.
2. Рукописный текст tesseract распознаёт частично; формулы/схемы могут дать
   мало текста (материал остаётся `ready`, карточка помечает «скан без текста»).
   GigaChat-Vision не подключался (нет бесплатного лимита на изображения).
3. Чат `-1002893460657` по-прежнему недоступен («Cannot find any entity»).
4. Перестановка страниц по номерам в шапке листа не выполняется: порядок
   альбома/серии сохраняется линейным (риск перемешать конспект выше пользы).
5. Материал **809** (3 МБ markdown) после перезапуска воркера остался
   неиндексированным: помечен `ready` с честной пометкой; переиндексация —
   отдельной задачей (`process_document.delay`), иначе он блокирует очередь.
6. После удаления 11 web-шумовых материалов их PDF остались объектами в MinIO
   (строки `material_files` удалены каскадом). Объём небольшой; чистка
   осиротевших объектов — отдельная задача.

## 0.-17 Фаза 12 — авторизация Telegram починена, все сборы перезапущены (2026-12-13)

Ветка `feature/scraper`. Изменён только `scraper`; миграций нет, образы не пересобирались,
`docker compose down`/`up --build` не выполнялись, `.env` и том `hf_cache` не тронуты.

### Почему падало `sync-tg-mai` (три причины, все устранены)

1. **Приоритет сессии**: `_make_session()` безусловно брала `TG_SESSION_STRING`, а файл
   `/app/.state/tg_user.session` (его пишет `tg-login`) игнорировался.
2. **`tg login` ничего не сохранял**: печатал строку в stdout → «вход успешен», а следующая
   команда снова брала старый файл/пустую строку.
3. **`env_file` применяется только при создании контейнера**: после правки `.env` и
   `docker compose restart` в контейнере `TG_SESSION_STRING=""` (`docker inspect` → `len=0`),
   хотя в `.env` строка 353 символа и она авторизована (`test_string_session.py` →
   `authorized: True`). Файл-сессия при этом цела (`integrity ok`, `dc_id=2`, ключ 256 Б),
   но ключ **отозван** — `is_user_authorized()` → `False`.

### Что изменилось в коде

| Файл | Факт |
|---|---|
| `scraper/scraper/tg/telethon.py` | `session_sources()` (file → string, `TG_SESSION_PREFER`), `_make_session(settings, source)`, `build_client(settings, source=)`, `TelegramGateway._connect_authorized()` — перебор источников, откат при `not_authorized`/`AuthKeyUnregistered`/битой строке, маркер `/app/.state/tg_session_source.txt`; `whoami()` отдаёт `session_source` |
| `scraper/scraper/settings.py` | поле `tg_session_prefer` |
| `scraper/scraper/__main__.py` | `tg login` сохраняет сессию в файл (+`--print-string` для `.env`); `sync-tg-mai` → код возврата **2** при ошибке авторизации |
| `scraper/tests/test_tg_session_sources.py` | 11 тестов; `pytest tests -q` → **328 passed** |

Локально (`.state`, gitignored): `run_tg_with_session.sh` (подставляет строку из
`tg_session_string.txt`, `chmod 600`, если env пуст), `tg_dryrun_phase12.sh`,
`run_after_harvest.sh` (глубокий проход TG после основного конвейера), `diag_tg.py`,
`test_string_session.py`.

### Живые проверки

| Проверка | Результат |
|---|---|
| TCP до DC Telegram | **4/4 OK** (VPN поднят) |
| `tg_check.py` | `session_sources: ['file','string']` → «Источник сессии file не авторизован — использую string» → `authorized: True`, `is_bot: False`, `session_source: string` |
| `sync-tg-mai --dry-run` | 5 каналов, 372 сообщения, 3 документа, 0 `TelegramAuthError`; 1 чат недоступен (`-1002893460657` — «Cannot find any entity») |
| `sync-tg-mai --resume` (в конвейере) | 46 с, `exit=0`, 0 новых (чекпоинт на фронтире: `id > 2313/2284/17958`) |

### Что крутится прямо сейчас

| Процесс | PID | Лог / чекпоинт |
|---|---|---|
| `sync-schedule-structure --group-first` (18 недель) | 17 / 23 | `schedule_18w.log`, `schedule_18w_checkpoint.json` (640/947, ETA ~8 мин) |
| `run_full_harvest.sh` (A → B → C → D) | 304 / 310 | `full_harvest.log`, `full_harvest.done` по завершении |
| `sync-github-mai --resume` (волна B1) | 385 | `full_harvest.log`, `github_mai_sync_checkpoint.json` |
| `run_after_harvest.sh` (ждёт `full_harvest.done`) | — | `tg_deep.log` → глубокий TG (`--fresh --max-messages 1500`) |

Ресурсы на 15:50: `scraper` **209 MiB / 512**, `worker` 2.59 GiB, `backend` 504 MiB, `bot` 161 MiB,
`db` 420 MiB, `minio` 147 MiB, `redis` 7 MiB, `frontend` 136 MiB. БД: `materials` **420**
(было 268 в начале дня), `document_chunks` **19 085**, `processing=3` (очередь под контролем),
`failed=0`; в логе GitHub видны `skipped_duplicate_blob` (дедуп работает).

### Что осталось пользователю

1. **Чтобы env контейнера стал честным** (по желанию, не блокирует работу):
   `docker compose up -d --no-build --force-recreate scraper` — `restart` не перечитывает
   `env_file`. После пересоздания поднять с чекпоинтов:
   ```powershell
   docker compose exec -d scraper sh -c "python -m scraper sync-schedule-structure --group-first --weeks 1-5,8-18 --delay-min 1.2 --delay-max 1.8 --checkpoint /app/.state/schedule_18w_checkpoint.json > /app/.state/schedule_18w_run.log 2>&1"
   docker compose exec -d scraper sh -c "sh /app/.state/run_full_harvest.sh > /app/.state/full_harvest_stdout.log 2>&1"
   ```
2. **Чат `-1002893460657` недоступен** («Cannot find any entity») — аккаунт, вероятно, вышел из
   чата или id изменился; остальные 4 чата + публичный канал работают.
3. **Глубина истории**: `--resume` берёт только сообщения новее чекпоинта, а он на «фронтире».
   Для углубления есть `run_after_harvest.sh` (запущен) и ручной прогон:
   `sync-tg-mai --fresh --max-messages 1500 --max-files 400 --max-per-channel 120`.


## 0.-16 Фаза 11 — запуск полного автономного фул-добора (2026-12-13)

Ветка `feature/scraper`. Код в отслеживаемых путях не менялся, миграций нет, образы не
пересобирались, `docker compose down`/`up --build` не выполнялись, `.env` и `hf_cache`
не тронуты. Всё новое — в gitignored `scraper/.state/` (`/app/.state` в контейнере).

### Одним взглядом

| Пункт | Факт |
|---|---|
| Точка «ДО» | `materials` **268** (ready 268, processing 0, failed 0), `document_chunks` **14 865**, без `institute_id` **98**, без `subject_id` **137**; И1 0, И2 1, И3 19, И4 0, И5 6, И6 0, И7 5, И8 113, И9 26, И10 0, И11 0, И12 0, И14 0 |
| 18-недельный обход | 503/947 на старте проверки → **525/947** во время фул-добора, `block_waits=0`, процесс жив (PID 7/13) |
| Раннер | `scraper/.state/run_full_harvest.sh`, PID **387**, лог `/app/.state/full_harvest.log` |
| Этап A (Telegram) | **пропущен**: TCP до всех DC Telegram — `TimeoutError` (`tg_tcp_check.py` → «доступно: 0/4»). Раннер не зациклился, сразу ушёл на этап B |
| Этап B (GitHub) | идёт: `sync-github-mai --resume --max-repos 250 --max-files 1200 --max-per-repo 25` → план **57 репозиториев**, первый материал залит (`materials` 268 → **269**, `processing=1`); затем волна 2 по `--institutes 1,2,4,6,10,14` |
| RAM | `scraper` 134 → **188.8 MiB / 512 MiB**; `worker` 2.15 GiB, `backend` 548 MiB, `bot` 159 MiB |
| Секреты | только `bool`: `TG_API_ID/TG_API_HASH/GITHUB_TOKEN/GIGACHAT_CREDENTIALS` = **есть**, `OPENAI_API_KEY` = нет |
| Нейминг | бесплатный GigaChat проверен: `chain: ['gigachat']`, ответ получен (основной host 403 → резервный `api.giga.chat`) |

### Что именно делает раннер (последовательно, без параллелизма)

1. **A** `sync-tg-mai --channels="@mai_konspekty_pmi,<приватные id из .state/tg_chats.txt>" --resume --max-messages 1500 --max-files 400 --max-per-channel 120` — перед запуском TCP-проверка DC и `tg_check.py` (по 120 с на попытку, 3 попытки).
2. **B1** `sync-github-mai --resume --checkpoint .state/github_mai_sync_checkpoint.json --max-repos 250 --max-files 1200 --max-per-repo 25`; **B2** `--fresh --institutes 1,2,4,6,10,14 --max-repos 120 --max-files 300 --max-per-repo 15` (антишум `looks_like_mai` и дедуп `sha256` внутри адаптера).
3. **C** `harvest-materials --skip-github --ingest-budget 60` — активные `universal`-источники (`department`, `edu_archive`, `wiki_guide`, `official_mai`); в конце `run_source` вызывается `ingest_approved`, поэтому 7 одобренных элементов Фазы 10 уходят в библиотеку.
4. **D** ожидание пустой очереди (`processing/pending = 0`, 3 чистых проверки) → `harvest_backfill_tree.py` (те же 5 идемпотентных SQL, что в `backend/app/seeds/backfill_material_links.py`) → `harvest_naming.py` (правила → бесплатный GigaChat → фолбэк, `--limit 250`) → `harvest_report.py` (итоговые метрики и утечки ПДн).

### Как смотреть и останавливать (PowerShell)

```powershell
# живой прогресс
docker compose exec scraper tail -f /app/.state/full_harvest.log
docker compose exec scraper sh /app/.state/diag_harvest.sh   # PID, дети, состояние
# готовность (маркер появляется по завершении всех этапов)
docker compose exec scraper cat /app/.state/full_harvest.done

# итоги в БД
docker compose exec scraper python /app/.state/harvest_report.py

# остановить (18-недельный обход НЕ трогаем)
docker compose exec scraper sh -c "kill $(cat /app/.state/full_harvest.lock)"
# перезапуск с чекпоинтов (TG/GitHub позиции сохранены в .state/*.json)
docker compose exec -d scraper sh -c "sh /app/.state/run_full_harvest.sh > /app/.state/full_harvest_stdout.log 2>&1"
```

### Ограничения

1. **Telegram недоступен с этого хоста**: `149.154.167.51`, `149.154.175.50`,
   `91.108.56.130`, `api.telegram.org` — `TimeoutError` (ранее фиксировался
   `ConnectionRefusedError`). Сессия `/app/.state/tg_user.session` на месте, ключи есть,
   но без сети этап A не запускается. Когда сеть вернётся:
   `docker compose exec scraper python /app/.state/tg_tcp_check.py` → должно быть `4/4`,
   затем `docker compose exec scraper python -m scraper sync-tg-mai --channels=… --resume --max-messages 1500 --max-files 400 --max-per-channel 120`.
   `tg-login` нужен только если Telegram отозвал ключ (`TelegramAuthError`), а не при сетевом таймауте.
2. **Этап C берёт `/tmp/overnight.lock`** (общий с планировщиком): при занятом локе
   раннер повторяет запуск до 6 раз по 5 минут, иначе пропускает этап и пишет это в лог.
3. **GigaChat-нейминг идёт из контейнера `scraper`** (SDK `gigachat` уже в образе),
   провайдер жёстко `gigachat`; платный DeepSeek не вызывается. Описания/заголовки
   дополнительно проходят `privacy.py`, при найденных ПДн запись пропускается.
4. **Косметика лога**: строки `log()` внутри этапов дублируются (`tee -a` + перенаправление
   вывода этапа). Файл скрипта во время прогона не правится (sh читает его инкрементально).
5. **Утечки `@ник` в старых чанках** (`harvest_report.py` → `chunks=306`): это shell-промпты
   Doxygen/линкерные символы из Фазы 8 (`@vitos`, `@plt`, `@GLIBC_2…`), не Telegram-ники;
   для ужесточения правила нужна отдельная правка `privacy.py` и переиндексация.


## 0.-15 Фаза 10 — закрытие аудита (C/H/M/L) и UI по скриншотам (2026-12-13)

Ветка `feature/scraper`. Применена миграция **`e2b8c4d7f9a1`** (`pg_trgm` + GIN по
`materials.title/teacher`); образы **не пересобирались**, `docker compose down`/`up --build`
не выполнялись, том `hf_cache` и `.env` не тронуты. Применение:
`alembic upgrade head` → `docker compose up -d --no-build backend worker bot scraper` →
`docker compose restart scraper` → **сразу** поднят фоновый 18-недельный обход с чекпоинта.
Массового фул-добора не было, платный DeepSeek не вызывался.

### Итоги одним взглядом

| Пункт | Факт |
|---|---|
| `pytest tests -q` (scraper) | **317 passed** (было 308; +9 `tests/test_phase10_fixes.py`) |
| backend `tests.test_phase10_fixes` | **ИТОГ: OK (9 проверок)** — C-1, H-3, H-5, M-2, M-3, M-4 |
| backend `tests.test_security_p0` / `test_privacy` | **OK (9)** / **OK (13)** |
| фронтенд `tsc --noEmit` | **0 ошибок**, Vite HMR подхватил все `.tsx` (в логах только `hmr update`) |
| 18-недельный обход | поднят с чекпоинта 13:55, к 14:16 — **466/947** групп, `updated_at` растёт |
| RAM | `scraper` **130.3 MiB / 512**, `worker` 2.16 GiB, `backend` 549 MiB, `bot` 159 MiB, `frontend` 134 MiB |
| БД | `materials` **268**, `teachers` **2118**, активных институтов **12**, `pending` в очереди **0** |

### Живые проверки API (через Vite-прокси)

| Запрос | Ответ |
|---|---|
| `GET /search?q=@#$` | `200`, `total=0`, «Уточните запрос: нужны буквы или цифры…» (M-4) |
| `GET /search?q=и` | `200`, `total=0`, то же сообщение (стоп-слово) |
| `GET /search?q=физика` | `200`, `total=19` |
| `GET /stats` | `institutes=12`, `teachers=2118`, `materials=268` (L-1/L-2 — единый источник) |
| `POST /internal/ingest/material` без токена | **403** `invalid ingest token` (C-1 fail-closed) |

### Telegram

| Проверка | Результат |
|---|---|
| `docker compose logs --tail 40 bot` | `Run polling for bot …`, **0** `TelegramNetworkError` (мёртвый SOCKS5 убран, H-1) |
| `tg-list-chats --limit 3` | работает (чаты выводятся, личные переписки скрыты) |
| `tg probe` | `problems`: только `TG_COLLECTOR_ENABLED=false` и `TG_ADMIN_CHAT_ID` — **жалобы на сессию нет** (H-2) |
| Файлы сессий | ровно один: `/app/.state/tg_user.session` (авторизован). Дубль `/app/tg_user.session` **неавторизован** (`TelegramAuthError`) и удалён (M-7) |

### UI: скриншоты и переполнение (`scraper/.state/audit_screens_after/`, gitignored)

Снято по 8 страниц (`/`, `/library`, `/m/267`, `/teachers`, `/teachers/1246`, `/forum/new`,
`/ai`, `/upload`) на `1152×720` и `1280×800` (браузер аудита имеет DPR 1.25 — окно
`1440×900`/`1600×1000` даёт CSS ровно `1152`/`1280`).

| Проверка | 1152×720 | 1280×800 |
|---|---|---|
| `documentElement.scrollWidth ≤ innerWidth` | 0 … −12 (скроллбар) на всех 8 | 0 … −12 на всех 8 |
| Высота шапки | **73 px** (одна строка) на всех 8 | **73 px** на всех 8 |
| Правый край элементов шапки | `maxChildRight = navRight − 32` → ничего не обрезано | то же |
| Ошибки консоли | **0** | **0** |

Чип группы на `lg` (1024–1279) сжимается до `max-w-[8.5rem]` (виден шифр, «· 2 КУРС»
усечён), словесный логотип и подписи «Кабинет»/«Загрузить» на `lg` скрыты — на `xl` (1280+)
возвращаются. Карточка `#6` в `/library` показывает бейдж «СКАН БЕЗ ТЕКСТА» (`chunk_count=0`).

### Чистка БД (проверено запросами)

| Метрика | Значение |
|---|---|
| `document_chunks` с e-mail/«по телефону» (материалы 5, 12–16) | **0** (было 7) |
| `teacher`-плейсхолдеры (`[пусто]`, `[не указано]`, `пусто`, `-`) | **0** (было 3) |
| `title ILIKE 'учебный материал%'` и хвосты `(MD)`/`(TXT)` | **0** |
| `scraped_items_queue` `pending` | **0** (7 одобрено, 12 отклонено через `queue-pending`) |

Топ `/library` теперь: «Пример оформления титульного листа курсовой работы», «Магнитное поле,
его особенности», «Информатика и информация», «Дифференциальные уравнения: приближённые
методы», «Оценка границ погрешности измерений», «Алгебраическая сумма комплексов токов …»,
«Абстрактные методы классов» — все с корректным типом (`lecture`/`exam`).

### Ограничения и следующие шаги

1. **Скриншоты в `scraper/.state/audit_screens_after/`** содержат фоновую картинку героя и
   реальные данные стенда, поэтому папка остаётся gitignored и в Git не коммитится.
2. **`tg_collector` по-прежнему выключен** (`TG_COLLECTOR_ENABLED=false`, профиль `tg`):
   фоновый слушатель не нужен, сбор идёт по расписанию/вручную.
3. **7 одобренных `department`-элементов** уйдут в библиотеку на следующем обходе `crawler`
   (интервал источника 168 ч); это точечная докачка, не массовый фул-добор.
4. **`--dry-run` расписания** больше не портит чекпоинт, но и не ускоряет реальный обход:
   фон продолжается с 466/947 (ETA ~4 ч).

## 0.-14 Фаза 9B (продолжение) — приватные чаты, полный `tg-discover`, первая волна (2026-12-13)

Ветка `feature/scraper`. Миграций **нет**, образы не пересобирались, `docker compose down`/
`up --build` не выполнялись, том `hf_cache` и `.env` не тронуты. `scraper` **не
перезапускался**: фоновый 18-недельный обход шёл всё время (110 → **225/947**).

### Итоги одним взглядом

| Пункт | Факт |
|---|---|
| Сессия Telegram | жива: `is_user_authorized()=True`, `is_bot=False` (телефон/ник не печатались) |
| Учебные чаты из `tg_chats.txt` | **4**: «конспекты~», «экзамены», «09.03.04 ПрогИнж 2025», «М30-211БВ-25»; личка/анонсы/абитуриенты отброшены |
| `tg-discover` (полный) | **69 каналов**, `noise=5`, `reject=57`, `review=7`, `approve=0`; лучший публичный учебный — `@mai_konspekty_pmi` («Конспекты ПМИ 25-26») |
| `--dry-run` | 6 публичных + 4 приватных: 1694 сообщения, **97 документов** отобрано, скачиваний 0 |
| Первая волна | 5 источников, 812 сообщений, 13 документов, **10 залито** (1 дубль, 2 скана), `errors=0`, `ingest_failures=0` |
| БД | `materials` **268 / ready 268** (+10), чанков **14 865** (+290), `title ILIKE 'учебный материал%'` = **0**, `web_sources` telegram **5**, очередь tg **10** |
| Тесты | scraper **308 passed**; backend `test_privacy` **OK (13)**, `test_api_smoke` **OK** |
| RAM | `scraper` 157 MiB / 512 MiB (пик волны ~271 MiB), `worker` 2.68 GiB, `backend` 534 MiB |

### Что починилось в коде

| Слой | Факт |
|---|---|
| `tg/telethon.py` | `resolve_chat()` для numeric `-100…` при пустом кэше `access_hash` делает read-only `get_dialogs` и ищет entity по нормализованному id (`find_dialog_by_id`, кэш на шлюз). Без этого приватные чаты давали `Cannot find any entity corresponding to "-100…"` |
| `tg/harvester.py` | `ensure_tg_source()`: `web_sources.name` приватного чата — только «TG: <название>», без числового id; публичный — «TG: @handle» |
| `tg/harvester.py` | `_title_hint()` отбрасывает подписи-служебки (`ЛК // // 21.10.26 //`, `Тема 1.pdf`) — такие файлы получают авто-нейминг из предмета/типа |
| `seed/tg_channels.yaml` | `approved: ["@mai_konspekty_pmi"]` + в комментарии зафиксировано, какие `review` отклонены и почему |
| `docs/04_SCRAPER_SPEC.md` | реальный приватный `chat_id` убран из документа (синтетический `-1001234567890`), добавлено правило «id приватных чатов в Git не коммитятся» |
| Локально (`.state`, gitignored) | `tg_check.py`, `tg_edu_chats.py` (отбор чатов без печати id), `probe_channels.py` (проба 40 постов), `run_dryrun*.sh`, `run_wave1.sh`, `ps_check.sh` |

### Анонимность / ПДн

| Проверка | Результат |
|---|---|
| новые материалы (10) и их 290 чанков: `@ник`, `t.me`, телефоны, e-mail | **0** |
| `web_sources.name` с числовым id приватного чата | **0** (4 записи переименованы в «TG: экзамены» и т.п.) |
| очередь модерации tg-элементов (`url`) | пусто у всех 10 |
| `chat_ref`/`tg_chat_id` источника | остаются техническим ключом (нужен для чекпоинта/дедупа), URL-ссылки на чат нет |

### Ограничения

1. **Публичный Telegram почти не дал учебных архивов.** Из 69 каналов учебный архив
   только `@mai_konspekty_pmi`, и 3 из 4 его PDF весят 38–76 МБ (лимит антишума 15 МБ) —
   в библиотеку прошёл 1 файл, и тот оказался сканом без текстового слоя.
   Остальные `review` — абитуриентские/новостные (`@kosmos_mai`, `@institute7mai`,
   `@exchange_programs_mai`, `@info307`, `@kaf311`).
2. **Приватные чаты — источник основного прироста.** За 200 сообщений на чат нашлось
   13 документов; глубже истории (`--max-messages 500+`) материала будет больше, но
   прогон дольше и требует слежения за RAM.
3. **Привязка к дереву знаний слабая**: у 10 новых материалов `subject_id`/`institute_id`
   пусты — контекст чата не содержит названий института/кафедры, а фрагменты лекций
   («ЛК // 21.10.26», «Тема 1») тему не называют. Авто-нейминг теперь отсекает такие
   подписи, но заполнять предмет придётся `backfill_material_titles`/ручной модерацией.
4. **`participants_count` = 0 у всех публичных каналов** (ограничение `contacts.Search`),
   поэтому вердикт `approve` автоматически не выставляется — только вручную.
5. **`10.26` в подписях** — это даты 2026 года в чатах; чекпоинт хранит `last_msg_id`,
   повторный `--resume` эти сообщения не перекачивает.

### Следующие шаги

1. `sync-tg-mai --resume --channels=… --max-messages 500` по тем же 4 чатам для второй волны.
2. Дозаполнить предметы у 10 материалов (`backfill_material_titles --apply --ids 268…277`).
3. Добить оставшиеся 18 недель расписания (225/947) — фон продолжается.
4. Периодически повторять `tg-discover` (раз в 1–2 недели) и руками утверждать новые
   публичные архивы в `approved`.

## 0.-13 Фаза 9B — `tg-list-chats`, числовые `chat_id`, разведка и первая волна (2026-12-13)

Ветка `feature/scraper`. Миграций **нет**, образы не пересобирались, `docker compose down`/
`up --build` не выполнялись, том `hf_cache` и `.env` не тронуты. `scraper` **не
перезапускался** — фоновый 18-недельный обход продолжался (`110/947`, ETA ~7 ч).

### Итоги одним взглядом

| Пункт | Факт |
|---|---|
| `tg-list-chats` | реализован (`types.py` → `dialog_view`, `telethon.py` → `list_dialogs`, `__main__.py` → команда); live-прогон: **222** чата (`channel=165`, `megagroup=42`, `group=15`), личные переписки не выводились |
| Учебные/МАИ чаты аккаунта | публичные: `@MAIuniversity`, `@molodejkaMAI`, `@reo_vuc_mai` (новости/объявления), `@MAIslushaet` и `@mainchik` (шум: «подслушано»/«знакомства»); приватные учебные: «М30-211БВ-25», «09.03.04 ПрогИнж 2025», «МАИ 3 МН чат абитуриентов (2025)», «конспекты~», «экзамены», «Анонки МАИ» — их id сохранены только в локальном `scraper/.state/tg_chats.txt` (gitignored) |
| `tg-discover` | **не завершён**: 54 кандидата (`noise=2`, `reject=52`, `approve/review=0`), учебных файлов в 40 постах — 0 у всех проверенных; МАИ-подтверждение только у `@maiuniversity` (strong), `@reo_vuc_mai` (strong), `@molodejkamai` (weak) |
| `sync-tg-mai --dry-run` | `TelegramAuthError: сессия не авторизована` → скачиваний 0, записей в БД 0 |
| БД | `materials` **258 / ready 258** (+0 за фазу), `title ILIKE 'учебный материал%'` = **0**, элементов очереди `source='tg_mai'` = **0**, `web_sources` telegram = **0** |
| Тесты | scraper **304 passed** (было 299: +4 `test_tg_list_chats`, +1 в `test_tg_discovery_and_pipeline`); backend `test_privacy` **OK (13)**, `test_api_smoke` **OK** |
| RAM | `scraper` **218.9 MiB / 512 MiB** на пике разведки |

### Блокер: Telegram отозвал сессию

* `AuthKeyUnregisteredError: The key is not registered in the system` (проверка `client.get_dialogs`).
* Сам файл сессии цел: `pragma integrity_check = ok`, `sessions` — `dc_id=2`, `149.154.167.51:443`,
  `auth_key` 256 Б; `is_user_authorized()` = **False**, `get_me()` пуст.
* Перед этим ~2 мин шли `Server closed the connection: 0 bytes read on a total of 8 expected bytes`
  и `Cannot send requests while disconnected` — разведка успела обработать ~12–15 каналов.
* Ни `TG_PROXY`, ни повторное подключение не помогают: ключ снят на стороне Telegram.
  Лечение — только новый интерактивный вход:

```powershell
docker compose exec -it scraper python -m scraper tg-login   # телефон/код/2FA спрашивает Telethon
docker compose exec scraper python -m scraper tg-list-chats  # проверка: 222 чата
```

### Что появилось в коде

| Слой | Факт |
|---|---|
| `tg/types.py` | `TgDialog`, `entity_kind`, `normalized_entity_id`, `dialog_view` — личные диалоги (`is_user`) возвращают `None`, в отчёт не попадают |
| `tg/telethon.py` | `TelegramGateway.list_dialogs(limit=0)` — read-only `get_dialogs` через `call` (FloodWait `e.seconds + 5`) |
| `__main__.py` | `tg-list-chats [--limit N] [--json]`: таблица `Название \| Тип \| ID \| @username`, сортировка channel → megagroup → group, сводка по типам |
| `tg/harvester.py` | `normalize_channel_ref` принимает `@handle` и числовой `-100…`; `channel_ref_target`; `ensure_tg_source(..., chat_id=…)`; `source_url=""` для приватных чатов; `--channels=-100…` (знак `=` для argparse) |
| Сессия | файл лежал в `/app/tg_user.session` (гейт `tg_session_ready=false`); копия — в `/app/.state/tg_user.session`, дубль удалён, `.gitignore` покрывает `*.session` |

### Анонимность / ПДн

| Проверка | Результат |
|---|---|
| Новые материалы/чанки за фазу | **0 / 0** (волна не выполнялась) |
| `t.me/` и Telegram-ники в `title`/`description` новых материалов | **0** |
| Артефакты в уже лежащих материалах Фазы 8 | 313 чанков и 1 `description` (#93) содержат `@vitos` (216), `@karma` (33), `@mbp` (18), `@entry` (12), `@MacBook` (11), `@mail`, `@GLIBC_2…`, `@plt` — это shell-промпты/Doxygen/линкерные символы, **не Telegram**; рекомендация: правило в `privacy.py` на `login@host` + переиндексация |

### Следующие шаги

1. `tg-login` → `tg-list-chats` (проверка) → `tg-discover` (полный проход, `--depth 1`).
2. По таблице кандидатов вручную заполнить `approved`; приватные учебные чаты запускать
   точечно: `sync-tg-mai --dry-run --channels=-100…` (id из `tg-list-chats`).
3. Первая волна: `--max-messages 200 --max-files 120 --max-per-channel 25 --resume`.
4. Добавить в `privacy.py` правило для `login@host` и прогнать `sanitize_anonymous_materials`.

### Ограничения

1. **Сессия отозвана** — без `tg-login` ни разведка, ни сбор не работают; гейт честно печатает
   `TelegramAuthError`, в БД ничего не пишется.
2. **Приватные учебные чаты не в `approved`**: их числовые id не коммитятся в Git (личные чаты —
   в локальном `scraper/.state/tg_chats.txt`).
3. У публичных каналов `participants_count` из `contacts.Search` часто 0, а без полного
   `GetFullChannel` подписчики не подтягиваются; вердикт `approve` требует ≥30 подписчиков,
   поэтому канал с реальным контентом может остаться в `review`.
4. Файлы `@vitos`/`@MacBook` в старых материалах — ПДн-риск Фазы 8, к Telegram-движку не относятся.

## 0.-12 Фаза 9A — безопасный Telegram-движок: сессии, Discovery, антишум, привязка к БД (2026-12-13)

Ветка `feature/scraper`. Миграций **нет**, образы не пересобирались, `docker compose down`/
`up --build` не выполнялись, том `hf_cache` и `.env` не тронуты. `scraper` **не
перезапускался** — фоновый 18-недельный обход продолжался. Состояние прогонов — в
`scraper/.state/` (gitignored, в контейнере `/app/.state`).

### Готовность Telegram (только `bool`, без значений)

| Переменная/файл | Состояние |
|---|---|
| `TG_API_ID` | **есть** |
| `TG_API_HASH` | **есть** |
| `TG_SESSION_STRING` | **нет** |
| `TG_SESSION` / `TG_STRING_SESSION` | **нет** |
| файлы `*.session` в `/app` и `/app/.state` | **0** |
| `TG_COLLECTOR_ENABLED` | не задан (сервис `tg_collector` не стартует — профиль `tg`) |

Вывод: **живое подключение не выполнялось** (нет авторизованной сессии). Одна команда
пользователя: `docker compose exec -it scraper python -m scraper tg-login`
(файл `/app/.state/tg_user.session`, телефон/код/2FA спрашивает Telethon).

### Что появилось

| Слой | Факт |
|---|---|
| Сессии | `.gitignore`: `*.session`, `*.session-journal`, `*.session-*`, `*.session.sqlite`; `git check-ignore -v` подтвердил для `test.session`, `test.session-journal`, `scraper/.state/tg.session` |
| Telethon | `_make_session()` (StringSession важнее файла), `paced_call()` (FloodWait решает вызывающий), `whoami()` (без телефона/ника), `search_public()`, `recommendations()`, `channel_about()`, `interactive_login_to_file()`; Telethon только в `tg/telethon.py`/`tg/collector.py` (страж `test_tg_readonly_guard`) |
| Индексы | `scraper/scraper/classify_index.py` — `SubjectIndex`/`TeacherIndex`/`GroupIndex` + `detect_*`/`dominant_*` вынесены из `github_mai.py`; адаптер реэкспортирует их (тесты Фазы 8 зелёные) |
| Discovery | `python -m scraper tg-discover`: `contacts.Search` (12 запросов МАИ), `channels.GetChannelRecommendations`, «снежный ком» упоминаний; 40 последних постов, оценка без скачивания; `scraper/.state/tg_candidates.json` (атомарно) + таблица `название \| @handle \| подписчики \| файлов в 40 постах \| оценка МАИ \| вердикт` |
| FloodWait (discovery) | `≤ 120 c` → `sleep(e.seconds + 3)`; больше → `DiscoveryStopped`, кандидаты сохранены, штатный выход (без «часового» ожидания) |
| Harvester | `python -m scraper sync-tg-mai`: только `approved`/`--channels`; `--dry-run` (0 скачиваний), `--max-messages 300`, `--max-files`, `--max-per-channel`, `--resume/--fresh`, чекпоинт `scraper/.state/tg_sync_checkpoint.json` (`last_msg_id` по каналам) |
| Антишум | документы `.pdf .docx .doc .pptx .md .tex .txt .djvu .ipynb`, 500 Б…15 МБ; текстовые гайды ≥1200 символов с ≥2 учебными маркерами; голосовые/стикеры/мемы/реклама/короткие объявления — отказ до скачивания |
| Контекст | подпись к файлу + ±2 соседних сообщения того же автора/`grouped_id` → `binding_from_context` (институт, курс, предмет, преподаватель, тип) |
| Анонимность | `strip_identities()` + `privacy.sanitize_text(strict=True)`; `title`/`description` — через `material_naming` и `privacy.sanitize_title`; `source_url=""`, `is_anonymous_source=True`; ники/`t.me`/ФИО в публичные поля не попадают |
| Дедуп | `(channel_id, message_id)`, `document_id` (`TgDocument.document_id`), `sha256` + БД (`find_existing_file`/`find_queue_by_sha`) |
| Конфиг | `scraper/seed/tg_channels.yaml`: `seeds: []`, `approved: []` (только вручную), `blocked: []`, 12 `queries`, `blocked_keywords` |

### Проверки

| Проверка | Результат |
|---|---|
| `pytest tests -q` (scraper) | **299 passed in 15.61 s** (было 282; новый `tests/test_tg_discovery_and_pipeline.py` — 17 тестов) |
| backend `tests.test_privacy` | **ИТОГ: OK (13 проверок)** |
| backend `tests.test_api_smoke` | **РЕЗУЛЬТАТ: OK** |
| `tg-discover --limit-queries 3` | «нет авторизованной сессии» + точная команда `tg-login` (зависания нет) |
| `sync-tg-mai --dry-run` | тот же гейт, без обращений к Telegram |
| Фоновый обход 18 недель | **72/947** групп, `requests=1224`, `block_waits=0`, процесс жив (PID в `/proc` найден), лог `scraper/.state/schedule_18w.log` |
| RAM | `scraper` **130.7 MiB / 512 MiB** (планировщик + обход), `backend` 527 MiB, `worker` 2.54 GiB |

### Ограничения

1. **Живой проверки Telegram нет** — нет `TG_SESSION_STRING` и файла сессии. Discovery/harvester
   проверены офлайн-тестами (17) и штатными отчётами о нехватке сессии.
2. `tg_channels.yaml` пуст: каналы не выдуманы. Порядок работы —
   `tg-login` → `tg-discover` → вручную добавить `@handle` в `approved` → `sync-tg-mai`.
3. `--resume` включается флагом: без него повторный прогон заново смотрит последние 300
   сообщений (дубли отсекаются по `sha256`/`document_id`, но скачивание повторяется).
4. Discovery не вступает в каналы и не читает приватные инвайты (`t.me/+…` отбрасывается),
   поэтому закрытые «барахолки» с билетами недоступны by design.


## 0.-11 Фаза 9 — полный обход всех 18 недель расписания (`--group-first`) (2026-12-13)

Ветка `feature/scraper`. Миграций **нет**, образы не пересобирались, `docker compose down`/
`up --build` не выполнялись, том `hf_cache` и `.env` не тронуты. Применение:
`docker compose restart scraper`. Состояние долгого прогона — в `scraper/.state/`
(gitignored, в контейнере `/app/.state`).

### Почему у `М3О-211БВ-25` не было «Алгоритмов и обработки данных»

Живая разведка (1 прогрев + недели 1…18 через `httpx`, `verify=False`) показала:
предмет преподаётся **только неделями 9–16** (модульная дисциплина второго модуля),
«Дифференциальные уравнения» заканчиваются на 14-й, «Теория графов» и
«Программирование» чередуются по неделям. В БД были только недели 6 и 7 — предмет не
мог появиться. **Это не баг разбора HTML**: вёрстка штатная (название из двух узлов
`Алгоритмы и обработка ` + `<span>данных`), парсер читает и название, и типы `ЛК/ЛР/ПЗ`
(`parse_schedule_page` возвращает `Pair(subject='Алгоритмы и обработка данных',
lesson_type='ЛК', room='3-Зал А')`).

Настоящая особенность вёрстки, которую парсер терял: **подгруппы в одном слоте**.
У ЛР «Алгоритмы и обработка данных» в одном блоке два `ppc.php`-линка
(Дмитриева Е.А. + Лебедев И.И.), а код брал только первый. Теперь на каждого
преподавателя создаётся отдельная пара.

Первая строка диагностики по неделям (`tmp`-скрипт, удалён): недели 1–8 — 7–9 предметов
без «Алгоритмов», недели 9–16 — 8–9 предметов с «Алгоритмами», неделя 17 — 7, неделя 18 — 2.

### Что появилось

| Слой | Факт |
|---|---|
| CLI | `sync-schedule-structure --group-first --weeks 1-5,8-18 --delay-min 1.2 --delay-max 1.8 --checkpoint /app/.state/schedule_18w_checkpoint.json`; также `--exclude-weeks 6,7`, `--groups М3О-211БВ-25,М8О-202БВ-25`, `--log`, `--fresh` |
| `--weeks` | диапазоны (`1-5,8-18`, en dash тоже), одиночные номера, ошибки (`0`, `19`, `5-1`, мусор) → `ValueError` и код возврата 2 |
| Режим `--group-first` | внешний цикл по `study_groups` (порядок: номер института, шифр), **1 прогрев Bitrix-кэша** на группу, затем все недели подряд; связи мержатся `ON CONFLICT` — недели 6/7 не удаляются |
| 403 nginx | паузы **60/120/180/300 с × 3 раунда**, повтор того же запроса; после исчерпания — остановка с сохранённым чекпоинтом |
| Чекпоинт | `scraper/.state/schedule_18w_checkpoint.json` — атомарная запись (`tmp` + `replace`) **после каждой группы**: `completed[]`, `new_links`, `new_subjects`, `new_teachers`, `empty_weeks`, `block_waits`, `requests` |
| Лог прогресса | `scraper/.state/schedule_18w.log` каждые 5 групп: `[25/947] М3О-211БВ-25 \| new_links=+142 new_subjects=+18 new_teachers=+4 \| 403_waits=0 \| elapsed=12m \| eta=7.4h` |
| Быстрый режим (7A) | `sync_schedule_structure` теперь **всегда** запрашивает две недели (6 и 12) и объединяет пары — модульный предмет, стартующий в середине семестра, больше не теряется |
| Память | сырой HTML не сохраняется, `gc.collect()` каждые 5 групп; контейнер `scraper` — **127 MiB / 512 MiB** (планировщик ~52 MiB + обход ~75 MiB) |

### Проверки

| Проверка | Результат |
|---|---|
| `pytest tests -q` (scraper) | **282 passed in 14.64 s** |
| Живой тест 2 групп (`М3О-211БВ-25`, `М8О-202БВ-25`; недели 1-5,8-18) | 2/2 группы, `pairs=647`, `links=40`, `new_links=12`, `new_teachers=1`, `empty_weeks=0`, `errors=0`, **58 с** |
| `М3О-211БВ-25` в `group_subject_teachers` | **10 предметов / 25 связей** (было 9/14); «Алгоритмы и обработка данных» — Дмитриева `ЛК,ЛР` + Лебедев `ЛР` |
| Полный обход 947 групп | запущен detached, в логе `group-first: групп 947, недель 16`, первая группа `М1В-102БВк-26` уже в чекпоинте |

### Как управлять фоновым прогоном (PowerShell)

```powershell
# прогресс (хвост строк, каждые 5 групп)
docker compose exec scraper tail -f /app/.state/schedule_18w.log
# оживить после перезагрузки контейнера во время Фазы 9 — чекпоинт продолжит с места
docker compose exec -d scraper sh -c "python -m scraper sync-schedule-structure --group-first --weeks 1-5,8-18 --delay-min 1.2 --delay-max 1.8 --checkpoint /app/.state/schedule_18w_checkpoint.json > /app/.state/schedule_18w_run.log 2>&1"
```

Остановить: `docker compose exec scraper pkill -f sync-schedule-structure`
(прогресс уже в чекпоинте). Ожидаемое время полного обхода —
947 групп × 17 запросов × ~1.5 с ≈ **7–8 часов**, плюс паузы на 403.

### Ограничения

1. **Неделя 18 почти пустая** (`Военная подготовка` заканчивается на 17-й, у ряда групп
   на 18-й только физкультура/элективные) — это нормальный хвост семестра, `empty_week`
   для неё не баг.
2. **Группы из `study_groups` только активные** (`is_active`), филиал КНАГУ в обход не входит.
3. **`new_links` считается по паре «предмет + преподаватель»**, а не по `lesson_types`:
   добавление типа занятия (`{ЛК}` → `{ЛК,ЛР}`) в счётчик не попадает.
4. Если за время обхода МАИ переразметит расписание, старые связи не удаляются
   (`ON CONFLICT` без `DELETE`) — устаревшие пары нужно чистить отдельной сверкой.

## 0.-10 Фаза 8 — массовый сбор учебных материалов МАИ с GitHub (антишум + привязка к БД) (2026-12-13)

Ветка `feature/scraper`. Миграций **нет**, образы не пересобирались, `docker compose down`/
`up --build` не выполнялись, том `hf_cache` и `.env` не тронуты. Применение:
`docker compose restart scraper` (backend/worker не менялись — схема и ингест-эндпоинт прежние).
Долгие прогоны запускались detached (`docker compose exec -d`), логи `/tmp/gh_dryrun4.log`,
`/tmp/gh_wave1.log`, чекпоинт `/tmp/github_mai_sync_checkpoint.json`.

### Что сделано

| Слой | Факт |
|---|---|
| Авторизация GitHub | `Authorization: Bearer <GITHUB_TOKEN>` во всех REST-запросах; `X-RateLimit-Remaining/Reset`; `403` secondary rate limit → пауза по `Retry-After` (≤60 с); при 0 квоте запрос пропускается, час не ждём; поиск — пауза 2.2 с (лимит 30/мин) |
| Охват институтов | **44 поисковых запроса**: тематика (`"МАИ" конспекты/билеты/лекции/методичка/экзамен/коллоквиум`, `mai.ru lectures`, `mai university notes`, `mai_labs`/`mai-study`/`mai-materials`, `mai oop`, `MAI M8O`, `mai-labs`) + шифры `М1О`…`М10О` + `M1O`…`M9O` |
| Скоринг | звёзды + свежесть + плотность учебных файлов + **+5** за институт, где у нас <15 материалов; `--max-repos 60` сканирует до 120 кандидатов и сортирует по скору |
| Антишум репозитория | `fork` — сразу нет; шифр МАИ **только с номером группы** (`М8О-211Б`, `M3O-101`); «Московский авиационный», `mai.ru`, `labsmai/maistudy/mai_oop/python-mai`; редкая фамилия преподавателя из БД; ложно-положительные `май`/`Mai`-персонаж/`mail`/`main`/`maimai`/`M1OS`/`m1oky`/`m2o` (Mafia 2 Online) отсекаются; слабое совпадение — только при `mai` в имени репо и русском контексте; репо-приложения (`blog/admin/bot/site/calculator/sdk/sample/test`, <3 файлов) и репо без учебных файлов — отказ |
| Антишум файла | `.pdf .docx .doc .pptx .md .tex .txt .djvu .ipynb`, 500 Б…15 МБ; `.md/.txt/.tex/.ipynb` ≥400 символов смысла, PDF/DOCX/PPTX ≥300; `README.md` только ≥1500 символов и не оглавление; стоп-лист лицензий/CI/зависимостей/сборки/Doxygen/резюме/иконок |
| Дедупликация | `source_url`, Git blob SHA (`payload_json->>'blob_sha'`), sha256/md5 контента и sha256 очереди — одинаковые PDF/методички из разных реп не дублируются |
| Извлечение текста | PDF (`pypdf`), DOCX (stdlib), PPTX (stdlib), IPYNB (JSON-ячейки), legacy `.doc` (best-effort), `.djvu` — как скан без слоя; `FILE_EXTENSIONS` расширены `.ipynb/.tex/.djvu` |
| Привязка к БД | индексы `subjects` (1 627 + алиасы, транслит `terver`→`тервер`), `teachers` (2 106 фамилий, омонимы — только с институтом), `study_groups` (947, латиница↔кириллица); институт — мода по путям файлов, курс — из `М8О-2xx`/`2_course`/`3_sem`, тип — `material_type_hint` + путь |
| Классификация и нейминг | `classify_with_llm: false` — детерминированно (файл прошёл антишум ⇒ учебный), GigaChat остаётся только для авто-нейминга в `worker`; публичные поля проходят `privacy.py`, сырые `tickets/lections/lab1_v2` заменяются авто-неймингом |
| CLI | `python -m scraper sync-github-mai [--dry-run] [--max-repos 60] [--max-files N] [--max-per-repo 12] [--institutes 1,2,4,6,7,9,10] [--checkpoint ...] [--resume|--fresh]`; отчёт — воронка, институты, типы, причины отказов, решения по репозиториям |

### Проверки

| Проверка | Результат |
|---|---|
| `pytest tests -q` (scraper) | **277 passed** |
| backend `test_api_smoke` / `test_privacy` / `test_qa_batch2` / `test_structure_profile` | **OK / OK (13) / OK (9) / OK (6 без сети)** |
| `GITHUB_TOKEN` в контейнере `scraper` | **есть** (значение не выводится) |
| `--dry-run --max-repos 60` | 78 найдено → **57 прошло антишум** → **418 файлов** отобрано |
| RAM (`docker stats --no-stream`) | `scraper` в покое **~52 MiB**, пик на Волне 1 **~214 MiB** (лимит 512 MiB); `worker` ~2.5 GiB, `backend` ~512 MiB |

### Волна 1 (контролируемая) и состояние библиотеки

`sync-github-mai --max-repos 50 --max-files 200 --max-per-repo 12` (detached). План:
**78 найдено → 50 принято → 378 файлов**. Прогон остановлен на чекпоинте после 9
репозиториев (8 в `/tmp/github_mai_sync_checkpoint.json`): `worker` индексирует крупные
PDF-лекции по 500–900 чанков, темп ~2–3 материала/мин. Всё залитое дочитано:
`processing = 0`, `ingest failed = 0`. Продолжение — `--resume` (репозитории из
чекпоинта и дубли по URL/blob SHA повторно не качаются).

| Метрика | До | После |
|---|---|---|
| `materials` | 205 | **258** (+53, все `ready`) |
| `with institute_id` | 149 (72.7 %) | **170 (65.9 %)** |
| `with subject_id` | 102 (49.8 %) | **131 (50.8 %)** |
| `title ILIKE 'учебный материал%'` | 0 | **0** |
| ПДн/ники в новых `title`/`description`/`teacher` | — | **0** |
| GitHub-ссылки/ники в новых `document_chunks` | — | **0** |
| mojibake в новых материалах/чанках | 2 / 42 | **0 / 0** |
| `download_only` / `error` / `processing` | 0 / 0 / 0 | **0 / 0 / 0** |

Прирост по институтам: И3 13 → 19, И5 5 → 6, И8 99 → 113, И9 26, И2 1, И7 5.
И1/И4/И6/И10/И11/И14 пока без новых материалов: в первых 9 репозиториях по скору
их файлов не было. Следующий шаг — `sync-github-mai --resume --institutes 1,4,6,10,14`
(и/или отдельные поисковые запросы по этим институтам).

Ограничения: `.ipynb`/`.tex`/`.djvu` в этой волне частью отброшены как
`unsupported extension` — `FILE_EXTENSIONS` уже расширены, новые прогоны их берут;
сырые английские имена (`OOP ExamQuestions 2018`) остаются осмысленными и не
переименовываются, `title`-шаблоны «Учебные материалы (MD)» встречаются только там,
где не нашлось ни академического заголовка, ни предмета.



## 0.-9 Фаза 7D-2 — ppc.php, вторая неделя расписания (week=7), фиксы шапки и `test_teacher_detect` (2026-12-13)

Ветка `feature/scraper`. Миграций **нет**, образы не пересобирались, `docker compose down`/
`up --build` не выполнялись, том `hf_cache` и `.env` не тронуты. Применение:
`docker compose restart scraper` (backend/worker не менялись; Vite dev подхватил `.tsx`).

### Что сделано

| Слой | Факт |
|---|---|
| Шапка (`App.tsx`, `ProfileChip.tsx`) | на `lg+` строго одна строка: `flex-nowrap`, компактные `gap/px` на `lg`, бренд и кнопка `shrink-0`, чип группы `min-w-0 + truncate`; мобилка `390×844` осталась 2-строчной с `.nav-fade` |
| `/teachers/:id` | дисциплины — компактные горизонтальные пиллы `flex flex-wrap gap-1.5` (`max-w-[16rem]` + `truncate`), по 2 в ряд вместо столбика |
| `test_teacher_detect` | переведён на синтетическую запись «Тестпетров»/«тестчеча» (реальные «Чечиковы» не мешают), уборка в `finally` — тест снова **OK** |
| `sync-mai-ppc` | новый CLI: `ppc.php?guid=` → кафедра (создаётся заглушкой при отсутствии), учёная степень в пустой `academic_degree`, должности/звание в `bio_raw` без затирания; `--dry-run/--limit/--delay/--fresh`, 403-бэкофф 60/120 с, чекпоинт `/tmp/mai_ppc_done.txt` |
| `week=7` | `sync-schedule-structure --weeks 7`: обход всех активных групп из `study_groups` (прогрев + неделя), **мёрж** связей `ON CONFLICT` (связи `week=6` не удаляются), JSON-чекпоинт `/tmp/schedule_weeks_progress.json` для продолжения после 403 |
| Сессия | заготовка `sync-schedule-session` (`session/index.php?group=`): парсер блока/таблицы, тип контроля, ФИО+guid, штатный выход «расписание сессии ещё не готово»; **вживую не запускался** (данных до января нет), покрыт unit-тестом |

### Проверки

| Проверка | Результат |
|---|---|
| `frontend`: `npm run build` (`tsc && vite build` в контейнере) | 0 ошибок TS, `2262 modules`, CSS **37.02 kB**, JS **335.09 kB**, `✓ built in 24.14s` |
| `pytest tests -q` (scraper) | **259 passed** (было 251; +4 `test_ppc`, +3 `test_schedule_session`, +1 чекпоинт недель) |
| backend (14 модулей `tests/test_*.py`) | **14/14 OK**, включая `test_teacher_detect` (**OK**) |
| Playwright `1280×800` | шапка в одну строку (`nav` 72 px, бренд/меню/кнопки на одной линии), `overflow = 0` |
| Playwright `1440×900`, `/teachers/323` | шапка в одну строку, 8 пилл дисциплин = 4 ряда по 2, `overflow = 0` |
| Playwright `390×844` | 2-строчная шапка (88 px), `.nav-fade` с `mask-image`, `overflow = 0` |
| Консоль/сеть | 0 console error, 0 ответов 4xx/5xx (только `net::ERR_ABORTED` от `AbortController`) |

Скриншоты (`tmp_screens/`, в `.gitignore`, не удалены): `13_header_1280_fixed.png`
(1280×800, `/tree` ур. 4 «Дифференциальные уравнения», шапка в одну строку),
`14_teacher_pills_fixed.png` (1440×900, `/teachers/323`, шапка + компактные пиллы).

### Статистика до/после (dbhub)

| Метрика | До 7D-2 | После 7D-2 |
|---|---|---|
| `group_subject_teachers` | 8 687 | **10 714** (+2 027) |
| `subjects` | 1 435 | **1 627** (+192) |
| `teachers` | 2 074 | **2 106** (+32) |
| `teachers.department_id IS NULL` | 441 | **331** (−110) |
| `teachers.academic_degree` заполнено | 701 | **968** (+267) |
| `departments` | 98 | **106** (+8) |
| `teachers.bio_raw` «Должности: …» / «Звание: …» | 0 / 0 | **149 / 210** |

Сводки прогонов: `sync-mai-ppc` — 1036/1036 целей (последнее окно: `dept_filled=28`,
`degree_filled=79`, `bio_filled=73`, `no_dept_center=42`, `dept_missing=126`, `errors=0`);
`week=7` — 947/947 групп, пар **10 584**, связей **6 521**, `errors=0`, `empty_week=16`
(выпускные группы, где 7-й недели нет). Из-за nginx-лимита прогон шёл несколькими окнами:
сначала перегруз (3 шарда + ppc одновременно) дал `403` и паузы 60/120/180 с, затем
докачка продолжена по чекпоинтам (`/tmp/w7a.json`, `/tmp/w7b.json`, `/tmp/w7c.json`,
`/tmp/mai_ppc_done.txt`) — обработанные группы/GUID повторно не запрашивались.

### Ограничения и следующие шаги

1. **`ppc.php` — 1036 целевых преподавателей** (у 970 не было степени, у 401 — кафедры).
   Кафедры из расписания часто без названия → создаются заглушками «Кафедра NNN»;
   названия по-прежнему уточняются `sync-mai-staff` (страницы кафедр).
2. **«Образовательный центр Института № 8»** не содержит номера кафедры — такие записи
   считаются в `no_dept_center` и не привязываются (иначе поехала бы чужая кафедра).
3. **`ppc.php` отдаёт ~484 КБ HTML** на страницу: полный прогон идёт ~40–50 минут при
   паузе 1.2–1.8 с; при nginx `403` прогон останавливается, повторный запуск продолжает
   по чекпоинту (обработанные GUID не запрашиваются снова).
4. **Сессия**: в декабре МАИ отвечает «расписание сессии ещё не готово» для всех групп —
   парсер написан и покрыт тестом, живой прогон отложен до январской сессии.
   Схемы `session_*` в БД пока нет: `sync-schedule-session` только считает.

## 0.-8 Фаза 7D-1 — UI-фиксы, авто-нейминг материалов, обогащение из sveden/staff (2026-12-13)

Ветка `feature/scraper`. Применена миграция **`a7c4e1f8b2d6`** (`study_programs`),
образы **не пересобирались**, `docker compose down`/`up --build` не выполнялись,
том `hf_cache` и `.env` не тронуты. Применение: `alembic upgrade head` →
`docker compose restart backend worker scraper frontend`.

### Что изменилось в UI

| Экран | Факт |
|---|---|
| Шапка | дубль пункта «Кабинет» убран из `NAV_ITEMS` — остался только чип `Кабинет ★ N` справа; на 390×844 меню плавно растворяется справа (`.nav-fade`, `mask-image`) |
| `/profile` | у преподавателя без кафедры больше нет заглушки «кафедра —» (подпись не рендерится) |
| `/teachers/:id` | «Институт №8» и хлебные крошки рисуются без tofu-бокса: `fontFamily.mono` = `IBM Plex Mono → Manrope` |
| `/tree` ур. 4 | алиасы без повтора канонического названия (у «Дифференциальных уравнений» осталось только «дифуры»); под названием материала — 1–2 строки описания (`line-clamp-2`) |

### Авто-нейминг материалов

* `backend/app/services/material_naming.py` — 3 ступени: текст (без LLM) → **бесплатный
  GigaChat** (JSON `{title, description}`, `providers=["gigachat"]`) → фолбэк из метаданных
  (`Лабораторная работа · Информатика (PDF)`). Сгенерированные поля повторно проходят
  `privacy.py`; дополнительно отсекаются шумные заголовки («доцент 806 кафедры»,
  латиница вместо темы) и КАПС-OCR-описания.
* `worker` догенерирует поля после извлечения текста и обезличивания; `ingest` сразу
  подставляет фолбэк; `scraper` (`crawler`, `github_mai`, `tg/pipeline`) не пропускает
  безликие имена; `app.seeds.backfill_material_titles` обновляет уже лежащие материалы.

### Статистика до/после (dbhub)

| Метрика | До | После |
|---|---|---|
| `materials` с `title ILIKE 'учебный материал%'` | 101 (54 «N» + 47 без номера) | **0** |
| обновлено `description` | 0 содержательных | **205** |
| `teachers` без кафедры | 579 | **441** (−138 по staff-страницам) |
| `teachers.subjects_json` непустые | 568 | **1331** (+763 из `sveden/employees`) |
| `teachers.bio_raw` «Должность: …» | 0 | **1394** |
| кафедры-заглушки | 313/915/918/920 | реальные названия («Проектирование цифровых систем», «Физика», «История», «Социология, психология и социальный менеджмент») |
| `study_programs` | — | **333** уникальные программы, 1 789 ссылок `EP_*`, 1 749 `Annotations_*` |

Примеры «было → стало»: «Учебный материал 1» → «Конфигурация компьютера 3»;
«Учебный материал 2» → «Оборудование лабораторий 5»; «Учебный материал» →
«Лекции по дифференциальным уравнениям»; «Учебный материал» →
«Лекции · Дифференциальные уравнения (MD)»; «Учебный материал» →
«Отчёт по лабораторной работе № 10 по курсу».

### Проверки

| Проверка | Результат |
|---|---|
| `pytest tests -q` (scraper) | **251 passed in 15.19 s** |
| `tests.test_material_naming` | **OK (8)** |
| privacy / qa_batch2 / security_p0 / worker_llm / llm_fallback / material_resolve / chunk_filters / extractors / moderation_view / teacher_card_subjects / structure_profile(+live) / api_smoke | OK (13/9/9/6/18), остальные OK |
| `test_teacher_detect` | **FAIL (предсуществующее)**: в БД два «Чечиков» (id 41 и 319), `detect_teachers(limit=2)` не включает временного тестового; изменениями 7D-1 не вызвано |
| `frontend`: `npm run build` | 0 ошибок TS, `2262 modules`, CSS 36.53 kB, JS 334.87 kB |
| Playwright | 0 console error, 0 ответов 4xx/5xx, `overflow = 0` (в т.ч. 390×844) |

Скриншоты (`tmp_screens/`, в `.gitignore`, не удалены): `09_subject_detail_fixed_desktop.png`
(1440×900), `10_profile_fixed_desktop.png` (1440×900), `11_teacher_detail_fixed_desktop.png`
(1440×900, «Институт №8» без tofu), `12_tree_mobile_fixed.png` (390×844, градиент навигации).

### Ограничения и следующие шаги

1. **`study_programs` = 333 уникальные строки** при 1 960 строках таблицы: одна и та же
   программа публикуется многократно (филиалы/годы) с разными PDF; ключ
   `(code, name, level, form)` и объединение `jsonb`-массивов сохраняют все ссылки.
   Сами PDF не скачиваются — это карта документов.
2. **441 преподаватель без кафедры**: на staff-страницах МАИ их нет (И11/И12 публикуют
   общий список без разбивки), кафедра уточняется отзывами/досье.
3. **Описания-OCR**: часть сканов даёт мусорный текст; правило «КАПС/повторы» отсекает
   явный мусор, но идеальная очистка без OCR-модели невозможна — при необходимости
   запускается `backfill_material_titles --apply --ids …`.
4. **`test_teacher_detect`** требует уникальной фамилии в БД: после Фазы 7A появились
   однофамильцы, тест нужно переводить на временного преподавателя с гарантией попадания
   в top-2 (следующая задача).
5. **7D-2 (долгие прогоны)**: `ppc.php` и `week=7` не запускались — вынесены отдельно.




Ветка `feature/scraper`. Бэкенд **не изменялся**, миграций нет, образы не пересобирались,
`docker compose down`/`up --build` не выполнялись, том `hf_cache` и `.env` не тронуты.
Фронтенд отдаётся Vite dev-сервером (`localhost:5173`), prod-сборка проверена отдельно.

### Что появилось на фронтенде

| Экран | Факт |
|---|---|
| Шторка выбора группы | Открывается при первом визите, если профиль пуст и нет `localStorage.mai_onboarding_dismissed`. Вкладка «Найти свою группу» — поиск по `/structure/groups?q=…` (debounce 250 мс, подсказка `М8О-202БВ-25` / `211`); вкладка «Вручную» — институт (без неактивного И12) + курс 1–6. Закрывается крестиком, Escape, «Пропустить», кликом по фону |
| Чип профиля в шапке | `М8О-202БВ-25 · 2 курс` / `И8 · 2 курс` / `Выбрать группу`; клик → шторка. Рядом — «Кабинет» со счётчиком избранного (живой, оптимистичный) |
| `/tree` уровень 1 | Быстрый переход по шифру группы (сразу на уровень 3), плашка «Моя группа», сетка из 12 активных институтов: И1–И11 + И14 (`kind=school`, бейдж «школа»); **И12 скрыт** (неактивная плашка «Нет в расписании»); счётчики групп/предметов/преподавателей/материалов — 947 групп, 12 институтов |
| `/tree` уровень 2 | Вкладки курсов только из `courses` института (у И8 — 1–4), по умолчанию курс пользователя; чипы ступени из фактических значений; локальный фильтр по номеру («202», «11»); плотная сетка карточек со ★ |
| `/tree` уровень 3 | Шапка группы (шифр, И8 · 2 курс · БВ, 9 предметов, 9 преподавателей), «Сделать моей группой» (1 клик), ★; карточки предметов с `ЛК`/`ПЗ`/`ЛР`, фамилиями, `👤 N`, `📄 M` |
| `/tree` уровень 4 | «Преподаватели вашей группы» (Лунева С.Ю. — ПЗ, Мартюшова Я.Г. — ЛК) с переходом в `/teachers/:id` и ★; спойлер «Ещё 17 преподавателей этого предмета в институте»; материалы предмета (3 шт. для «Дифференциальных уравнений») → `/m/:id` + ★ |
| `/profile` | «Моя учёба»: карточка профиля, «Изменить»/«Сбросить», 9 предметов семестра с бейджами и прямым переходом в дерево; для режима «институт+курс» — «Открыть мой институт в дереве». «Избранное»: вкладки Преподаватели/Предметы/Группы/Материалы со счётчиками, снятие ★, empty state |
| Интеграции | ★ в `MaterialCard`/`TeacherCard` (оверлейный `Link`, клик по звезде не уводит со страницы), чип в `/teachers/:id` и `/m/:id`, «Мой институт (И8)» в `/library`, «Контекст: М8О-202БВ-25 · 2 курс» в `/ai` |

**URL — единственный источник шага**: `/tree?institute_id=8&course=2&group_id=1000&subject_id=11`
работает после перезагрузки, шарится ссылкой и корректно ходит кнопкой «Назад» (переходы
пишутся в историю, `replace` не используется).

### Проверки Фазы 7B

| Проверка | Результат |
|---|---|
| `frontend`: `tsc --noEmit` | **0 ошибок** |
| `frontend`: `npm run build` (`tsc && vite build` в контейнере) | `✓ built in 43.76s`; index.html 1.22 kB, CSS **36.30 kB**, JS **334.44 kB** (gzip 96.28 kB) |
| `backend/tests/test_structure_profile.py` | ИТОГ: OK (6 проверок без сети) |
| `backend/tests/test_api_smoke.py` | РЕЗУЛЬТАТ: OK |
| Playwright, живой сценарий (`/` → шторка → выбор группы → `/tree` ур. 1–4 → `/profile`) | **0 консольных ошибок** (2 warnings — React Router v7 future flags); сеть: `net::ERR_ABORTED` только от `AbortController` при переходах, **0 ответов 4xx/5xx** |
| `/library?institute_id=8` (чип «Мой институт») | фильтр применяется, 99 материалов И8; ★ на карточке не уводит со страницы |
| `/teachers/327` | чип «В избранном» (состояние из профиля) |
| `/ai` | бейдж «Контекст: М8О-202БВ-25 · 2 курс» |
| `/` | `13 ИНСТИТУТОВ · 2074 ПРЕПОДАВАТЕЛЕЙ · 590 ИИ-ДОСЬЕ · 205 МАТЕРИАЛОВ В RAG`, ссылка `/tree` работает |
| Mobile `390×844` (`/tree` ур. 4, `/profile`) | `overflow = 0` |

### Скриншоты визуальной проверки (`tmp_screens/`, в `.gitignore`, не удалены)

| Файл | Что на нём |
|---|---|
| `01_onboarding_desktop.png` | 1440×900, чистая сессия: шторка «Выберите свою группу» |
| `02_tree_institutes_desktop.png` | `/tree` уровень 1: быстрый поиск группы, плашка «Моя группа», сетка институтов (И12 нет, И14 есть) |
| `03_tree_groups_desktop.png` | `/tree?institute_id=8&course=2`: вкладки курсов, ступени, фильтр, сетка групп |
| `04_tree_subjects_desktop.png` | уровень 3: предметы `М8О-202БВ-25` с `ЛК`/`ПЗ`/`ЛР` |
| `05_tree_subject_detail_desktop.png` | уровень 4: «Дифференциальные уравнения» — преподаватели, спойлер, материалы |
| `06_profile_desktop.png` | `/profile` с группой и избранным (преподаватель + предмет) |
| `07_tree_mobile.png` | 390×844, уровень 4 |
| `08_profile_mobile.png` | 390×844, `/profile` |

### Ограничения и следующие шаги

1. **`№` в IBM Plex Mono** рисуется tofu-боксом, поэтому в новых kicker/крошках используется
   «Институт 8» / «И8». В старых бейджах (`tech-badge` в карточках преподавателей) это
   встречается до сих пор — кандидат на общий фикс (замена `№` на `N` или подключение
   шрифта с U+2116).
2. **Фавориты по предмету** ведут в `/library?subject_id=…` (прямой URL предмета в дереве
   требует `group_id`, которого в избранном нет).
3. **Уровень 2 грузит до 200 групп курса** одним запросом (`limit=200`); фильтр по номеру и
   ступени — локальный, без повторных запросов.
4. **Направления (`09.03.04`) по-прежнему не связаны с группами** (ограничение Фазы 7A,
   фронт это не обходит).
5. Следующее по фронтенду: расписание по дням/аудиториям (когда появится в БД),
   персональные подсказки ИИ на основе `track_key`, «Мой поток».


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
  **Уточнение Фазы 9 (13.12.2026):** «одна неделя = 100 % предметов» неверно для модульных
  дисциплин — у `М3О-211БВ-25` «Алгоритмы и обработка данных» идут только неделями 9–16.
  Теперь быстрый режим всегда берёт недели 6 **и** 12, а полный обход — `--group-first
  --weeks 1-5,8-18` (см. §0.-11).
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
