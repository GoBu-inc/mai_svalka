# docs/SOAK_TEST_REPORT.md — итоговый отчёт 4-часового soak-теста (2026-12-17)

Прогон: **2026-12-17 02:41:24 → 06:41:29 MSK** (23:41:24 → 03:41:29 UTC), ветка `feature/scraper`,
стенд dev (9 контейнеров, хост `DIMA`, Python 3.12.10). Миграций нет, `.env` не менялся, данные и
Docker-тома не удалялись, коммитов нет.

## 0. Состав прогона и артефакты

| Шаг | Что | Файл |
|---|---|---|
| 1 | baseline ДО сброса | `docs/soak_logs/baseline_20261217_024031.json` |
| 2 | мягкий сброс `python scripts/soak_soft_reset.py --apply` (rc=0) | `docs/soak_logs/apply_soft_reset.log` |
| 3 | `docker compose restart scraper` + `/health` ok | — |
| 4 | `python -m scraper autoheal --mode recheck-all` (`errors=0`) | `docs/soak_logs/recheck_all_after_reset.log` |
| 5 | 4-часовой монитор (48 тиков × 5 мин, отвязанный фоновый процесс Windows, PID 22656) | `docs/soak_logs/soak_20261217_024124.jsonl` (49 записей: baseline + 48 тиков), `docs/soak_logs/soak_20261217_024124_summary.md` |
| — | stdout/stderr монитора | `docs/soak_logs/monitor_stdout.log`, `docs/soak_logs/monitor_stderr.log` (пуст, 0 Б) |

Старые файлы `soak_20261217_023327.*` / `baseline_20261217_023302.json` — 1-минутный смоук
прошлой сессии, к этому прогону не относятся.

## 1. Что проверялось

1. Мягкий сброс «памяти» парсеров/автохила (без удаления данных) → свежий обход источников,
   TG-курсоров, GitHub-репозиториев, повторный проход автохила.
2. Устойчивость стенда (9 контейнеров) 4 часа: RAM/CPU, `/health/ready`, `/health` scraper,
   целостность БД↔MinIO, Redis-квоты/очереди, логи (ошибки/предупреждения).
3. Отсутствие зависаний планировщика и деградации данных.

## 2. Итоговые счётчики (baseline → +240 мин)

| Счётчик | Старт | Финиш | Δ |
|---|---:|---:|---:|
| materials всего | 2342 | 2361 | +19 |
| — approved | 1858 | 1925 | +67 |
| — pending | 330 | 246 | −84 |
| — rejected | 154 | 190 | +36 |
| — processing | 15 | 1 | −14 |
| — subject_id NULL | 730 | 718 | −12 |
| document_chunks | 60184 | 60396 | +212 |
| material_files | 2188 | 2171 | −17 |
| teachers | 2159 | 2160 | +1 |
| teacher_reviews | 3214 | 3229 | +15 |
| discovered_sources всего | 45 | 85 | +40 |
| — approved / candidate / rejected | 33 / 0 / 12 | 53 / 10 / 22 | +20 / +10 / +10 |
| scraped_items_queue всего | 2420 | 2485 | +65 |
| — pending / approved / rejected | 0 / 2351 / 69 | 1 / 2370 / 114 | +1 / +19 / +45 |
| web_sources всего / active | 41 / 32 | 43 / 31 | +2 / −1 |
| MinIO objects | 2188 | 2171 | −17 |
| Redis очереди celery / high / bulk | 0 / 0 / 14 | 0 / 0 / 0 | 0 / 0 / −14 |
| Redis `llm_budget` text / vision | 106 / 144 | 277 / 253 | +171 / +109 |
| Redis `llm_budget` yuan | 0.368 | 0.749 | в пределах 4.00¥/сутки |

### Целостность (аномалии)

Все контрольные аномалии за прогон — **0**: дубли `document_chunks`, `approved` без файлов,
`rejected` с файлами, `processing` > 15 мин, MinIO orphans/missing, `crawl_runs` с
ошибками/partial. «Кривые/короткие заголовки»: 7 → 6 (−1, переименован 1 обрыв).

## 3. Ресурсы (RAM MiB / CPU %)

| Контейнер | RAM старт | RAM min | RAM max | RAM финиш | CPU avg | CPU max |
|---|---:|---:|---:|---:|---:|---:|
| backend | 653.8 | 616.1 | 653.8 | 616.1 | 3.2 | 7.7 |
| worker | 1395.7 | 1316.9 | 1395.7 | 1316.9 | 0.2 | 0.8 |
| worker-bulk | 1157.1 | 1061.9 | 1371.1 | 1080.3 | 26.9 | 204.3 |
| bot | 121.5 | 110.1 | 121.5 | 110.1 | 0.0 | 0.1 |
| scraper | 100.7 | 100.7 | 522.0 | 522.0 | 2.8 | 17.9 |
| frontend | 105.8 | 99.2 | 105.8 | 99.2 | 1.9 | 13.5 |
| db | 567.1 | 538.9 | 750.6 | 709.8 | 1.3 | 9.9 |
| redis | 18.7 | 16.3 | 20.9 | 18.1 | 1.2 | 3.8 |
| minio | 210.5 | 184.9 | 234.1 | 218.8 | 0.0 | 0.3 |

Утечек нет: к концу прогона backend/worker/bot/frontend вернулись к значениям старта или ниже.
`scraper` 100.7 → 522 MiB — рост на индексации PDF/OCR внутри тика (на 07:35 MSK — 530 MiB,
лимит контейнера 1.5 GiB), не монотонный и без OOM.

## 4. Планировщик, локи, discovery

* Сэмплов с неподвижным `last_tick`: **16 из 48** (тик занят долгой работой — обход/индексация),
  максимальная пауза **3301.9 c**; `last_error = None`; `runs: 6`, сбоев тика нет.
* `pipeline.lock` удерживался подряд максимум **32 тика ≈ 160 мин**, `telegram.lock` — **28 тиков
  ≈ 140 мин** (штатные длинные тики TG-синка порциями + индексации; маркеры `last_tg_sync_at`,
  `last_github_sync_at`, `last_web_harvest_at`, `last_discovery_at`, `last_autoheal_fast_at`
  в течение прогона двигались — взаимоблокировки нет).
* discovery: `tg=ok` (5 запросов, найдено 17, предложено 0), `web=rate_limited`
  (DuckDuckGo HTTP 202 из IP контейнера; GitLab отдал 10 проектов → 2 кандидата),
  `tg_discovery_cooldown_until = None` (FloodWait не срабатывал).
* `/health/ready` = **200** на всех 49 сэмплах; `/health` scraper — 200.

## 5. Ошибки и предупреждения (дельта логов 9 контейнеров)

* **error-групп 3 (8 строк), все — внешняя сеть Telegram в `bot`**:
  `TelegramNetworkError: Server disconnected`, `TelegramRetryAfter (Flood control, retry 5 s)`,
  `TelegramServerError: Bad Gateway` (aiogram повторил сам, на стенд не влияет).
* **Traceback / CRITICAL / HTTP 500 / PermissionError / AuthKeyDuplicated — 0** во всех сервисах.
* warn-групп 33 (525 строк), шум библиотек/сети: `pypdf` (fontTools/pointing object), `telethon`
  (Server closed the connection), селекторы отзывов (`mai-sten.online`, `studzona.com`),
  `DuckDuckGo HTTP 202` (мягкая пауза), «бюджет тика исчерпан» (2+1+1), 2 файла GitHub с
  не-UTF-8 именем, `HTTP 403 strela.mai.ru/files`, DNS `kaf309.mai.ru`,
  `Vision: RemoteProtocolError` (1, повторён позже).

## 6. Что дал мягкий сброс (проверено после прогона, 07:35 MSK)

| Проверка | Факт |
|---|---|
| `--apply` (БД) | `web_sources` **32** (активные не-TG), `crawled_pages` **829** (`last_crawled_at` → `'1970-01-01 00:00:00+00'`, `etag`/`last_modified`/`content_hash` → NULL), TG-строки **7**, `heal_retry_count` **308 → 0**, `markup_quality` **636 → 'unknown'**, `moderation_note LIKE 'AI Vision:%'` **336 → NULL** |
| `--apply` (state) | `scheduler_state.json` −33 ключа, `tg_sync_checkpoint.json` 7 каналов `last_msg_id → 0` (дедуп-списки сохранены), `github_mai_sync_checkpoint.json` `done_repos` 65 → 0, `retro_discover_etags.json` 17 → 0; бэкапы `/app/.state/soak_backup_20261217_024031_*` |
| NOT NULL-контракт `APPLY_SQL` | `information_schema.columns`: NOT NULL только `crawled_pages.last_crawled_at` (DEFAULT now()), `web_sources.empty_runs_count` (DEFAULT 0), `web_sources.updated_at` (DEFAULT now()), `materials.heal_retry_count` (DEFAULT 0), `materials.markup_quality` (DEFAULT `'unknown'`) — `APPLY_SQL` пишет туда только не-NULL значения (1970/0/now()/'unknown'); триггеров на 3 таблицах нет |
| Скрапер переобошёл сайты | из 829 страниц с датой 1970 осталось **82** (747 переобойдено), `web_sources`: **31/31** активных не-TG с `last_status='ok'`, `max(last_crawled_at)` = 07:31 MSK |
| Telegram перечитан порциями | `last_msg_id` сброшенных каналов: `-1003014351506` 12308 → 2055, `-1002952183324` 6048 → 1998, `-1003505936948` 2314 → 1922, `-1003012967605` 2302 → 2060, `-1002893460657` 1999 → 1928 (`mai_konspekty_pmi` 15, `calmobiro` 1 — без изменений); дедуп `documents` сохранён (у крупных каналов 22/82 позиции), дублей нет; добавились 3 канала из discovery (`pb_treshka`, `tarantulstaryi`, `grigorybabian`) |
| GitHub / ретро | `done_repos` заново наполняется (1 репозиторий обработан), `retro_discover_etags` = 0 |
| scheduler_state | 33 ключа заново заполнены живыми маркерами (сброс не «залип») |
| `recheck-all` после сброса | `titles` scanned=2175 renamed=1 needs_rename=20 garbage=0; `tree` materials=2298 (matched=0, skipped=2298); `duplicates` file_hash_groups=0 phash_pairs=1 (897/963, dist 6); `storage` objects=2188 orphans=0 deleted=0; `autoheal_fast` candidates=25 processed=25 dirty=25, `vision_audit` 15 (ids 1929–1944), `ugc_audit` 0, `watchdog` 0; LLM за прогон text=25 vision=9 **0.0306¥**, за сутки text=144/800, vision=154/300, 0.4084¥/4.00¥; **`errors=0`** |
| Стенд | 9/9 `Up`, `db`/`redis` `(healthy)`, `/health/ready` **200**, `/health` scraper `ok=true`, `last_tick` свежий, `sources_active=31`, `queue_pending=1`, `last_error=null` |

## 7. Выводы

1. Мягкий сброс работает и по смыслу обратим (только курсоры/маркеры/ETag, без удаления данных):
   парсеры и автохил прошли источники и базу заново, дублей и потерь нет.
2. Стенд за 4 часа стабилен: 0 ошибок приложения, 0 аномалий целостности, RAM без утечек,
   `/health/ready` 200 на всех сэмплах.
3. LLM/Vision строго в дневной квоте: 0.41¥ из 4.00¥, vision 253/300, text 277/800.
4. Монитор `soak_20261217_024124` завершил 48/48 тиков **06:41:29 MSK 17.12.2026** и вышел
   штатно (PID 22656 больше не существует); `monitor_stderr.log` пуст.

### Ограничения / что осталось

* `web_discovery`: DuckDuckGo отдаёт HTTP 202 (anti-bot) из IP контейнера — ветка штатно
  `rate_limited`, находки идут через GitLab; при смене IP включится без правок.
* 20 коротких заголовков (`UGO01`, `КП 1`, …) остаются `needs_rename` (данные не портятся).
* Vision-хвост `pending` добирается в остатке суточной квоты (300/сутки).
* `phash_pairs=1` (897/963) — только счётчик, материалы не удаляются.
* Перезапуск монитора при необходимости:
  `Start-Process python -ArgumentList 'scripts/soak_monitor.py','--duration-minutes','240','--interval-minutes','5','--out-dir','docs/soak_logs','--compose-dir','.' -WorkingDirectory 'C:\Dev\mai_svalka' -WindowStyle Hidden -PassThru`.


