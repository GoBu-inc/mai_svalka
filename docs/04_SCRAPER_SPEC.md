# docs/04_SCRAPER_SPEC.md — спецификация подсистемы сбора знаний (`scraper`)

Актуально после Волны 4 (`W4-05`). `scraper` работает без ML и без `PyMuPDF`/`fitz` (`test_no_ml_imports.py`), вся бинарная ПДн-редакция и WebP-превью выполняются в `backend`/`worker`.

## 1. Архитектура и планировщик

- **Entrypoint:** `python -u -m scraper scheduler` (`restart: unless-stopped`, health `127.0.0.1:9100/health`).
- **Персистентность:** bind-mounts `./scraper/.state:/app/.state` (чекпоинты, `scheduler_state.json`, `tg_chats.txt`, `tg_user.session`, локи — в `.gitignore`) и `./scraper/seed:/app/seed` (`sources.yaml`, `tg_channels.yaml`).
- **Блокировки (`locks.py`):** `pipeline.lock` (`flock`, reentrant) сериализует тики/сборы, `telegram.lock` защищает Telethon-сессию.
- **Гибкие интервалы (`TZ=Europe/Moscow`):**
  - `autoheal-fast` — каждые `AUTOHEAL_FAST_MINUTES=45` (watchdog `processing`, `vision-audit` по `m.vision_meta IS NULL`, `ugc-audit`);
  - `auto_decide` кандидатов — каждые `AUTO_DECIDE_INTERVAL_MINUTES=60` (`POST /internal/discovery/auto_decide`);
  - `auto_tg_sync` — каждые `TG_SYNC_MINUTES=30` (порциями `TG_SYNC_CHUNK_MESSAGES=200`);
  - `github_sync` — раз в `GITHUB_SYNC_HOURS=24` (с SHA-пречеком и `If-None-Match` 304);
  - `web_harvest` — раз в `WEB_HARVEST_HOURS=24`;
  - `discovery` (GitHub / TG / Web) — раз в `24` ч;
  - `reviews_sync` — раз в `REVIEWS_SYNC_DAYS=7`;
  - `autoheal-deep` — по cron `AUTOHEAL_DEEP_CRON=0 4 * * 0` (вс 04:00 МСК);
  - мгновенная очередь `scraper:sync_requests` (Redis, `/add_tg`, `/add_github`, `/add_site` из админ-бота).

## 2. Адаптеры и политика сбора

| Адаптер | Источники | Особенности |
|---|---|---|
| `universal` | Кафедры МАИ, открытые архивы, статьи | `sitemap.xml` + приоритетный BFS, `site_filter.py` (deny `/news/`, `/priem/`, `/login`…), `ETag`/`304`, `follow_link_regex` |
| `mai_official` | `institutes.mai.ru` (`staff-*`) | Извлечение ФИО, степеней, кафедр (1..12, 14 ПИШ); `keep_trailing_slash: true` |
| `teacher_reviews` | `mai-sten.online`, `studzona.com` | Двухуровневый обход, `decode_html` (`utf-8` / `cp1251`), цензура и дедуп `review_hash` по `(teacher_id, norm_text)` |
| `github_mai` | Студенческие репозитории МАИ | 44 запроса + `seed_repos`, дедуп по URL / `blob_sha` / `original_sha256`, **оригинальные бинарники** (`.pdf`/`.docx`/`.pptx`/`.xlsx`/`.ipynb`/`.tex`) уходят в `backend` с `quarantine_raw=1` и `is_anonymous_source=1` |
| `yandex_disk` | Публичные папки Я.Диска | Листинг `cloud-api.yandex.net`, дедуп по `md5`/`sha256` до скачивания, анонимизация по умолчанию |
| `telethon` (`tg/harvester.py`) | Публичные `approved` каналы + локальный `.state/tg_chats.txt` | Строго read-only, паузы 2–5 с, `FloodWait` `seconds+5`, форумы с топиками, альбомы → PDF, дедуп по `file_unique_id`/`document_id`/`sha256`, **оригинальные бинарники** с `quarantine_raw=1` |
| `mai_schedule_structure` / `mai_sveden` / `mai_ppc` | Расписание, `sveden`, `ppc.php` | Группы (И1–И12, И14 ПИШ), `group_subject_teachers`, `study_programs` (`EP_*` ссылки без загрузки PDF в MinIO), степени и кафедры |

## 3. Безопасность, цензура и приватность

- **TLS (`tls_ca.py`):** бандл `certifi` + корневые сертификаты Минцифры РФ. Per-source `verify_ssl=false` в `crawler.py` по умолчанию **игнорируется** с `WARNING` (`SCRAPER_ALLOW_INSECURE_TLS=false`).
- **SSRF (`ssrf.py`):** DNS-резолв `resolve_public_ips` (fail-closed) + `install_ssrf_pinning` на `httpcore.connect_tcp` + `follow_redirects=False` с ручной проверкой каждого хопа и снятием `Authorization` на CDN.
- **Цензура (`pipeline/censor_gate.py`):** pre-HTTP барьер поверх `mai_common.censorship` во всех конвейерах (`harvester`, `crawler`, `github_mai`, `yandex_disk`, `staged`, `articles`, `reviews`); `422 censored:*` от `backend` обрабатывается штатно.
- **Приватность:** реальные `chat_id` приватных чатов и `*.session*` никогда не коммитятся в Git (только локально в `.state/`). Студенческие материалы помечаются `is_anonymous_source=True` с `source_url=""`.
- **Защита карантина:** `LOCKED_QUARANTINE_NOTE_PREFIXES` (`W0-01:`, `AI Vision: карантин ПДн`, `auto-quarantine:`, `auto_quarantine:`, `Карантин `) исключены из авто-аудита и `VISION_AUDIT_CANDIDATES_SQL`.

## 4. Discovery и двухступенчатый автопилот

1. **Поиск кандидатов** (`discovered_sources`): `github` (`discovery.py`, лимит `GITHUB_DISCOVERY_MAX_PER_AUTHOR=4`), `telegram` (`tg_discovery.py`, `contacts.SearchRequest` под `telegram.lock`), `website`/`cloud_folder` (`web_discovery.py` DuckDuckGo + GitLab, `retro_discover.py`).
2. **Контур 1 (`auto_decide`):** `backend/app/services/discovery_autopilot.py` отсеивает шум/SSRF/иностранные ложняки (`auto:filter`), одобряет уверенные МАИ-источники (`auto:high_confidence` / `auto:borderline_heuristic` / `auto:borderline_ai`, ≤5 LLM-вызовов за тик) и регистрирует их в рабочих конфигах.
3. **Контур 2 (`post_check`):** автодобавленные источники, давшие 0 принятых материалов или >80% отсева после 2+ прогонов, автоматически отключаются (`auto:post_check_failed`).

## 5. LLM, бюджет и досье

- **Провайдер:** только DeepSeek (`deepseek-flash`, `reasoning_effort=none`, `max_tokens=400`, `LLM_MAX_INPUT_CHARS=3000`).
- **Бесплатные правила:** `SubjectIndex` (с `subject_aliases` и `mai_common.subject_normalizer`, без общих стоп-алиасов вроде `материалы`) отрабатывает до LLM.
- **Бюджет (`ai/budget.py`):** общий с `backend` атомарный Redis Lua-счётчик `llm_budget:{YYYY-MM-DD}:*` (МСК, `LLM_MAX_CALLS_PER_DAY=800`, `VISION_MAX_CALLS_PER_DAY=300`, `LLM_MAX_DAILY_YUAN=4.0`) + `flock` JSON-fallback.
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
docker compose exec scraper python -m scraper sync-schedule-structure --group-first --weeks 1-5,8-18
docker compose exec scraper python -m scraper sync-mai-staff --dry-run
docker compose exec scraper python -m scraper sync-sveden-programs --dry-run
docker compose exec scraper python -m scraper crawl-preview --url [https://mai.ru/education/](https://mai.ru/education/) --max-pages 3