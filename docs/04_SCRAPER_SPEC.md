# docs/04_SCRAPER_SPEC.md — спецификация подсистемы сбора знаний (`scraper`)

Актуально после закрытия **Фаз 1–5 (`RESCRAPE_REMEDIATION_PLAN`, Alembic head `d9e0f1a2b334`, `M3`)**. `scraper` работает без ML и без `PyMuPDF`/`fitz` (`test_no_ml_imports.py`), вся бинарная ПДн-редакция и WebP-превью выполняются в `backend`/`worker`. Для декодирования CFF Type1 шрифтов в `pypdf` добавлен **`fonttools>=4.53.0`** с приглушением шторма `pypdf._cmap` до `logging.ERROR`. Для интеграции с инфраструктурой используются официальные SDK **`redis` (`redis.Redis`, `protocol=2`)** и **`minio` (`minio.Minio`, `urllib3.PoolManager(maxsize=16)`)**.

## 1. Архитектура и планировщик (3 независимых цикла)

- **Entrypoint и `/health` (`http/health.py`):** `python -u -m scraper scheduler` (`restart: unless-stopped`, `127.0.0.1:9100/health`). Эндпоинт `/health` возвращает HTTP `200` при `ok: true` и **HTTP `503`** при `ok: false` / `db: false`, публикуя `pipeline_lock_age_sec`, `telegram_lock_age_sec`, `tg_sources_active`, `last_tg_sync_at`, `last_github_sync_at`, `last_web_harvest_at`, `web_discovery_cooldown_until`, `web_discovery_backoff_level` и `last_gitlab_discovery_at`. Логирование поддерживает `LOG_FORMAT=json|text` (`logging_setup.py`).
- **Персистентность и `/staging`:** bind-mounts `./scraper/.state:/app/.state` (чекпоинты, `scheduler_state.json`, `tg_chats.txt`, `tg_user.session`, локи — в `.gitignore`) и `./scraper/seed:/app/seed` (`sources.yaml`, `tg_channels.yaml`); все временные скачивания/архивы изолированы в томе `/staging` (`SpooledTemporaryFile(..., dir=staging_dir)` в `attachments.py`, `staging.py`, `github_ingest.py`, `yandex.py`, `adapters/yandex_disk.py`).
- **Три независимых параллельных цикла (`scheduler_loops.py`):**
  1. **`tg_loop`:** работает под `telegram.lock` без блокировки GitHub/Web, бюджет цикла `300s`, адаптивная пауза `8s` при наличии непрочитанной истории (`catch-up`) и `15 мин` после догонки всех каналов (`caught-up`), `TG_SYNC_CHUNK_MESSAGES=200`.
  2. **`github_loop`:** независимый обход GitHub/GitLab-репозиториев (бюджет `600s`, `GITHUB_SYNC_HOURS=24`, SHA-пречек и `If-None-Match 304`).
  3. **`web_discovery_loop`:** сайты МАИ/кафедр (`WEB_HARVEST_HOURS=24`), отзывы преподавателей (`REVIEWS_SYNC_DAYS=7`, `REVIEWS_MAX_PAGES_PER_TICK=40`), `discovery` (GitHub/TG/Web раз в `24ч`), `auto_decide` (`60 мин`), `autoheal-fast` (`45 мин`) и `autoheal-deep` (`0 4 * * 0`).
  - Ручная очередь `scraper:sync_requests` из Redis диспетчеризуется по бакетам `tg`/`github`/`web` в соответствующий цикл; `full_sync` (`stage_sync_tg`) корректно принимает `deadline`.
- **Межбатчевый backpressure (без удержания БД и `sleep` на файл):** синхронный `wait_for_worker_slot` удалён; вместо него между батчами `check_batch_backpressure` проверяет `LLEN(bulk) + LLEN(bulk-fast) <= 250` в Redis и свободное место `/staging >= 512 MiB` (при превышении цикл уходит в неблокирующую паузу `15s` без открытых транзакций). Лёгкие форматы (`CODE/TXT/DOCX/XLSX/PPTX/IPYNB/TEX`) отправляются в `bulk-fast`, тяжёлые (`PDF/IMAGE/DOC`/архивы) — в `bulk`.
- **Инфраструктурные клиенты:** доступ к БД разбит на пакет `repository/` (вкл. `retries_repo.py` и `sources_dns_repo.py`), очереди и бюджет LLM — через `redis.Redis`, объектное хранилище — через `minio.Minio`.
- **`autoheal-deep`:** по cron `AUTOHEAL_DEEP_CRON=0 4 * * 0` (вс 04:00 МСК), включает `run_applicability_refresh_missing` и `run_legacy_backup_gc` (управляется `LEGACY_BACKUP_GC_ENABLED`).

## 2. Адаптеры и политика сбора

| Адаптер | Источники | Особенности |
|---|---|---|
| `universal` | Кафедры МАИ, открытые архивы, статьи | `sitemap.xml` + приоритетный BFS, `site_filter.py` (вкл. отсев ФГОС/тарифов/приказов УМО), `ETag`/`304`, `follow_link_regex`, `deadline`, `normalize_fetch_url`, авто-заморозка `NXDOMAIN` (`sources_dns_repo.py`) + автопоиск замены (`mai_structure_discovery.py`) |
| `mai_official` | `institutes.mai.ru` (`staff-*`, `*_book/`, `edu/`) | Извлечение ФИО, степеней, кафедр (**И1–И12 + И14 ПИШ**, `13` записей без фейкового И13); `mai_structure_discovery.py` автоподхватывает новые подразделения с `mai.ru` и `sitemap.xml`; `keep_trailing_slash: true` |
| `teacher_reviews` | `mai-sten.online`, `studzona.com` | Двухуровневый обход обоих сайтов (актуальная HTML-разметка `studzona.com` и фильтрация навигационных карточек `mai-sten.online` без ложных ворнингов), `decode_html` (`utf-8`/`cp1251`), цензура и дедуп `review_hash` |
| `github_mai` (`github_*.py`) | Студенческие репозитории МАИ | Поиск + `seed_repos`, `deadline`, дедуп по URL / `blob_sha` / `original_sha256`; `README.md` используется как контекст и источник облачных ссылок Я.Диск/GDrive (`github_cloud.py`, не публикуется как «Лекции»); безопасная распаковка `.zip` (`archive_unpack.py`/`archive_ingest.py`); `.doc` и отдельные файлы кода (`.cpp/.c/.h/.hpp/.py/.java/.rs/.ts/.tsx/.js/.go/.kt/.cs/.sql/.m`) отправляются с `series_key`, `variant_label`, `code_language` и `quarantine_raw=1` |
| `yandex_disk` | Публичные папки Я.Диска | Листинг `cloud-api.yandex.net`, скачивание бинарников и кода, дедуп по `md5`/`sha256`, изоляция в `/staging` |
| `telethon` (`tg/harvester*.py`, `tg/telethon*.py`) | Публичные `approved` каналы + локальный `.state/tg_chats.txt` | **Устойчивый сбор:** `TelegramClient(..., receive_updates=False)` + единая сессия `TelegramGateway` на весь цикл `tg_loop`; **`_AsyncRWLock`** (`telethon_io.py`) синхронизирует параллельное скачивание `Semaphore(3)` и эксклюзивный `_reconnect()`; watchdog `45s`/`120s` + `20s` отсутствия прогресса байтов; сбойные скачивания пишутся в `tg_media_retries` (`harvester_retries.py`, до 3 попыток → `done`/`dead`); серийная группировка фото (`page_grouping.py`), альбомов (`harvester_albums.py`) с `series_key` и скачивание публичных папок GDrive/Я.Диск (`cloud/gdrive.py`, `cloud/yandex.py`); склейка фото через `BoundedSemaphore(1)` (`merge.py`) |
| `mai_schedule_structure` / `mai_sveden` / `mai_ppc` | Расписание, `sveden`, `ppc.php` | Группы (И1–И12, И14 ПИШ), `group_subject_teachers`, `study_programs` (`semesters SMALLINT[]`), **закрытый реестр** в `schedule_repo.py` (запрет `INSERT INTO subjects` → `unmapped_subject_candidates`) |

## 3. Безопасность, цензура и приватность

- **TLS (`tls_ca.py`, `crawler.py`):** бандл `certifi` + корневые сертификаты Минцифры РФ. Для доверенных доменов МАИ (`SCRAPER_TRUSTED_MAI_TLS_DOMAINS=mai.ru,institutes.mai.ru,files.mai.ru,strela.mai.ru,mai904.ru`) разрешены `SECLEVEL=1`/`OP_LEGACY_SERVER_CONNECT`, контролируемый fallback `https -> http` и per-source `verify_ssl=false`; для недоверенных хостов `verify_ssl=false` по умолчанию **игнорируется** (`SCRAPER_ALLOW_INSECURE_TLS=false`).
- **URL, SSRF и `NXDOMAIN` (`ssrf_core.py`, `urls.py`, `sources_dns_repo.py`):** `normalize_fetch_url` percent-кодирует пробелы и кириллицу в path/query (сохраняя `%2F` и уже экранированные последовательности), что исключает `RobotsCache invalid url` на ссылках `files.mai.ru`. При повторных сбоях резолва (`consecutive_dns_failures`) `web_source` автоматически замораживается (`frozen_reason='nxdomain'`, `frozen_at`), а `mai_structure_discovery` ищет актуальный URL кафедры. SSRF IP-pinning (`install_ssrf_pinning`, `follow_redirects=False`).
- **Цензура (`pipeline/censor_gate.py`):** pre-HTTP барьер поверх `mai_common.censorship` во всех конвейерах (`harvester`, `crawler`, `github_mai`, `yandex_disk`, `staged`, `articles`, `reviews`); `422 censored:*` от `backend` обрабатывается штатно.
- **Приватность:** реальные `chat_id` приватных чатов и `*.session*` никогда не коммитятся в Git (только локально в `.state/`). Студенческие материалы помечаются `is_anonymous_source=True` с `source_url=""`.
- **Защита карантина:** `LOCKED_QUARANTINE_NOTE_PREFIXES` (`W0-01:`, `AI Vision: карантин ПДн`, `auto-quarantine:`, `auto_quarantine:`, `Карантин `) исключены из авто-аудита и `VISION_AUDIT_CANDIDATES_SQL`.

## 4. Discovery и двухступенчатый автопилот

1. **Поиск кандидатов** (`discovered_sources`):
   - `github` (`discovery.py`, лимит `GITHUB_DISCOVERY_MAX_PER_AUTHOR=4`);
   - `telegram` (`tg_discovery.py`, `contacts.SearchRequest` под `telegram.lock`);
   - `website`/`cloud_folder` (`web_discovery.py` DuckDuckGo + GitLab, `retro_discover.py`). При антибот-блокировке DuckDuckGo (`HTTP 202` / rate-limit) действует экспоненциальный **cooldown `6 ч → 12 ч → 24 ч`** (`WEB_DISCOVERY_COOLDOWN_HOURS=6`, `web_discovery_cooldown_until` / `web_discovery_backoff_level`, сброс в `0` при `status == "ok"`), а обход GitLab отделён от cooldown'а DDG (`run_ddg=False`, `last_gitlab_discovery_at`).
2. **Контур 1 (`auto_decide`):** `backend/app/services/discovery_autopilot.py` + `discovery_decisions.py` отсеивает шум/SSRF/чужие вузы (негативный фильтр с границами слова для ИТМО/МГТУ/МИРЭА/ВШЭ/МФТИ/СПбГУ/ЛЭТИ без привязки к МАИ, уверенный пропуск латинских/кириллических шифров групп МАИ и реальных списков `files`/`sample_files` из `discovery_github.py`), одобряет уверенные МАИ-источники (`auto:high_confidence` / `auto:borderline_heuristic` / `auto:borderline_ai`, ≤5 LLM-вызовов за тик) и регистрирует их в рабочих конфигах.
3. **Контур 2 (`post_check`):** автодобавленные источники, давшие 0 принятых материалов или >80% отсева после 2+ прогонов, автоматически отключаются (`auto:post_check_failed`).

## 5. LLM, бюджет и досье

- **Провайдер:** только DeepSeek (`deepseek-flash`, `reasoning_effort=none`, `max_tokens=400`, `LLM_MAX_INPUT_CHARS=3000`, учёт `last_call_transient`).
- **Бесплатные правила и семестры:** `classify_index.py` использует `subject_aliases` + `mai_common.subject_normalizer` (`MAI_SLANG_SEED` 60+ групп) и `detect_semester` для передачи `semester`, `series_key`, `variant_label`, `code_language` на `POST /internal/ingest/material` без автосоздания `subjects`.
- **Новые env-переменные (`.env.example` / `docker-compose*.yml`):** `SCRAPER_TRUSTED_MAI_TLS_DOMAINS`, `TG_SYNC_CHUNK_MESSAGES=200`, `VISION_MAX_OUTPUT_TOKENS=800`, `BOT_INGEST_TOKEN` (строго отличен от `SCRAPER_INGEST_TOKEN`), `ALLOW_BOT_TOKEN_FALLBACK=false`.
- **Бюджет (`ai/budget.py`):** общий с `backend` атомарный Redis Lua-счётчик `llm_budget:{YYYY-MM-DD}:*` через `redis.Redis` + `mai_common.llm_budget_core` (МСК, `LLM_MAX_CALLS_PER_DAY=800`, `VISION_MAX_CALLS_PER_DAY=300`, `LLM_MAX_DAILY_YUAN=4.0`) + `flock` JSON-fallback.
- **Досье:** обновляются при `DOSSIER_MIN_NEW_REVIEWS=3`, извлекают `nicknames` → `teachers.aliases` и `subjects` → `teachers.subjects_json`.

## 6. Основные CLI-команды

```bash
# Базовые операции
docker compose exec scraper python -m scraper seed --file seed/sources.yaml
docker compose exec scraper python -m scraper run --source <ID> --max-pages 5 --force
docker compose exec scraper python -m scraper autoheal --mode fast|deep|recheck-all [--dry-run]
docker compose exec scraper python -m scraper autonomous_maintenance [--only tree|pii|dossiers|storage|reports] [--dry-run]

# Telegram (приватные chat_id берутся из .state/tg_chats.txt)
docker compose exec -it scraper python -m scraper tg-login
docker compose exec scraper python -m scraper tg-list-chats
docker compose exec scraper python -m scraper sync-tg-mai --dry-run --max-messages 100
docker compose exec scraper python -m scraper backfill-tg-originals --dry-run

# GitHub, Discovery, расписание и справочники МАИ
docker compose exec scraper python -m scraper sync-github-mai --dry-run --max-repos 30
docker compose exec scraper python -m scraper discover --dry-run
docker compose exec scraper python -m scraper web-discovery --dry-run --max-queries 3
docker compose exec scraper python -m scraper tg-discovery --dry-run --max-queries 3
docker compose exec scraper python -m scraper retro-discover --dry-run
docker compose exec scraper python -m scraper.adapters.mai_structure_discovery --dry-run
docker compose exec scraper python -m scraper sync-schedule-structure --group-first --weeks 1-5,8-18
docker compose exec scraper python -m scraper sync-mai-staff --dry-run
docker compose exec scraper python -m scraper sync-sveden-programs --dry-run
docker compose exec scraper python -m scraper crawl-preview --url https://mai.ru/education/ --max-pages 3
```
