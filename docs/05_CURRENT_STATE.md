# docs/05_CURRENT_STATE.md — текущее состояние стенда

Дата среза: **2026-12-21** · Ветка: **`feature/scraper`** · Alembic head: **`e4f5a6b7c809`** (ровно 1 head).

## 1. Прогресс по мастер-плану (`24 / 29` пакетов закрыто)

| Волна | Статус | Ключевые результаты |
|---|---|---|
| **Волна 0** (`W0-01`…`W0-05`) | **Закрыта** | Карантин ПДн, 4-контурная цензура, тюнинг PG/Celery/Caddy, фикс event loop и `AsyncSession`, SSRF IP-pinning, шифрованные `backup.sh`/`restore.sh` |
| **Волна 1** (`W1-01a/b`…`W1-05`) | **Закрыта** | Единый `shared/mai_common/`, полное удаление GigaChat, единые пулы PG/Redis/MinIO/HTTP + ленивые ML (`CrossEncoder` убран из воркеров), кэш `/search/ai` v6 + singleflight, Transactional Outbox (`outbox_events`), атомарные Redis Lua лимиты/LLM-бюджет/circuit-breaker, Redis `maxmemory 192mb volatile-lru`, HMAC `anon_token`/`owner_key_tg`, least-privilege `docker-compose.prod.yml`, атомарный `votes.py` |
| **Волна 2** (`W2-01`…`W2-05`) | **Закрыта** | Миграции M1–M3 + `document_chunks.{file_id,chunk_index,page_number,section_heading}` + 57/57 индексированных FK + мультифайл в `worker.py`; `BinarySanitizer` + `quarantine-raw/ → clean/` + WebP-превью + восстановлено `663` оригинала из `.md` (`legacy_storage_key` на 14 дней); разводка `[Vision:]` → `vision_summary`/`vision_meta` + честный `chunk_count` + триггер `trg_materials_sync_search_tsv`; `subject_aliases` (`1 762`) + `subject_normalizer.py` + дедуп `subjects`/100% `material_phashes`/`55` отзывов/`53` текстовых дубля; анти-«пылесос» И8 (`material_applicability` `22 469`, `281/333` `study_programs`, `material_scope.py` — тождество `/tree == /structure == /materials` по всем 13 институтам вкл. И14 ПИШ) |
| **Волна 3** (`W3-01`…`W3-04`) | **Закрыта** | Бэкфилл `18 248` `NULL`-эмбеддингов (`71 716 / 71 716`), `ix_chunks_embedding_hv` `halfvec(1024)` (`187 MB` против `560 MB`, `recall@20 = 0.988`), облегчение TOAST `search_tsv` (`16 000` симв., `max 36.8 KB`), чистка 8 индексов и SQL-ускорение (`3.6×`–`12.5×`); RAG v2 (`query_expansion.py` = 1 вызов LLM, `LIMIT 40 → top-6`, Confidence Gate, Contextual Retrieval v2, `citation_guard.py`, SSE `/search/ai/stream`, `GET /search` `AND`); сортировки `/library`/`/teachers`/`/tree`, 1:1 `HeaderSearch == /library?q=`, активация `/vote` в UI и боте; офлайн-оценка `golden_qa.jsonl` (`50` кейсов) + `eval_rag.py` |
| **Волна 4** (`W4-01`…`W4-05`) | **Закрыта** | WebP-превью + lazy `PdfViewerModal` (`pdfjs-dist@4.10.38`, `0` `<iframe>`), `React.lazy` по 13 маршрутам (`index.js` `249.68 kB` / `81.01 kB gzip`), self-hosted `@fontsource/*` (`0` Google Fonts), `su57-hero.webp` (`223 KB` / `104 KB`), мобильный/a11y полиш (`0` `: any`, `0` `console.*`, `maxMainRight <= 375px`); персистентный FSM и курсоры бота через `/internal/bot/state/{key}` (без нарушения least-privilege `W1-05`, `0` спама дайджестов при рестарте), стриминг файлов до 45 МБ в `FSInputFile`, `avg_rating` + пагинация `GET /teachers/{id}`; пилот TMA (`POST /auth/telegram-webapp`, `TG_WEBAPP_DATA_SECRET`, `telegramWebApp.ts` без CDN) |
| **Волна 5** (`W5-01`…`W5-05`) | **Впереди** | Скрапер/WSL RAM (`W5-01`), SDK скрапера + `response_model` + `repositories/` + распил god-files (`W5-02`), `ml-service`/Redis split/PgBouncer (`W5-03`), наблюдаемость/hardening (`W5-04`), приёмочный load/DR/soak (`W5-05`) |

## 2. Состояние живого стенда (последняя верификация Gate 5, `W4-05`)

| Слой | Фактический статус |
|---|---|
| **Контейнеры (`docker compose ps`)** | **9/9 `Up`**, `db`/`redis`/`minio`/`backend` `(healthy)`; `GET /health/ready` → `200`, `GET /scraper/health` → `200`; `0` свежих `Traceback`/`ERROR`/`CRITICAL` |
| **RAM (типовое)** | `db ~511 MiB`, `backend ~131 MiB`, `worker ~254 MiB`, `worker-bulk ~125 MiB`, `scraper ~70–150 MiB`, `bot ~115 MiB` (лимит WSL `7.6 GiB`, том `mai_svalka_hf_cache` на месте) |
| **Redis** | `maxmemory = 192mb` (`201326592`), `maxmemory-policy = volatile-lru`, кэш `ai_answer:v6:*` |
| **БД (`approved`)** | ~`2 198` материалов (`0` без файлов, `0` `[Vision:` в `error_message`, `0` ложных `(PDF)`, `0` расхождений `chunk_count`), `71 716 / 71 716` чанков с эмбеддингами (`ix_chunks_embedding_hv` `187 MB`), `1 654` `subjects` (`1 762` `subject_aliases`), `2 160` `teachers`, `22 469` `material_applicability`, `281/333` `study_programs`, `outbox_events` (`0` активных/`dead`), `votes = 0` |
| **RAG baseline (`eval_rag.py`, 50 кейсов)** | `Recall@20 = 1.0000` (`>= 0.85`), `Abstention = 1.0000` (`>= 0.95`), `Guard = 1.0000` (`== 1.00`), **`Faithfulness = 0.9433`** (`>= 0.90`), `MRR = 0.9550`, `Rerank Precision = 0.8994`, `80` валидных / `0` выдуманных цитат, цена `--mode full` `0.2327¥` (`0.0063¥`/запрос) |
| **Frontend build** | `npx tsc --noEmit && npm run build` → `RC=0`, `0` `: any`, `0` `console.*`, `0` Google Fonts; браузер `1440×900` и `390×844` → `0` ошибок, `0` `<iframe>`, `0` overflow |
| **Тесты и паритет** | 17/17 сьютов `backend` (Gate 5) + `662 passed` в `scraper` (Gate C `W3-01`); SHA-256 `censorship.py` (`8CD1E74C4F273CFF…`) и `subject_normalizer.py` (`D0FCBFD8C6F0BD83…`) — `MATCH=True`; `caddy validate` и dev/prod `docker compose config` → `RC=0` |

## 3. Известные ограничения и отложенные мелочи

1. **`shared/mai_common/censorship.py` (`crypto_scam`):** подстрока `памп` без правой границы слова даёт ложное срабатывание на «пампушками» — закрывается границей слова в **`W5-01`**.
2. **`shm_size` у `db`:** сейчас `64M` по умолчанию (миграции `W3-01` обходят через `max_parallel_maintenance_workers = 0` / `VACUUM (PARALLEL 0)`) — поднять до `shm_size: 256m` в **`W5-01`**.
3. **DuckDuckGo HTTP 202:** с IP dev-контейнера DDG отвечает `202` — экспоненциальный cooldown и отделение от суточного GitLab запланированы в **`W5-01`**.
4. **Legacy-бэкапы `.md` (`W2-02b`):** `663` обновлённых карточки хранят ключ старого `.md` в `material_files.legacy_storage_key` (14-дневное окно отката), `1 213` исторических PDF имеют статус `sanitization_status='legacy'`.
5. **Windows-хост:** системный `bash` в `PATH` — пустой WSL-stub; синтаксис `scripts/backup.sh`/`restore.sh` проверяется через Git Bash или Linux-контейнер.

## 4. Следующие шаги (Волна 5)

1. **`W5-01` + `W5-02`:** cooldown DuckDuckGo HTTP 202, бюджет тика и дробление локов скрапера, баланс RAM WSL `<= 7.6 GiB` + `shm_size: 256m` у `db`, фикс `памп`; перевод `scraper` на SDK `redis`/`minio`, 100% `response_model`, изоляция `repositories/` и декомпозиция god-files (`P1-34`, `P1-35`, `P2-02`, `P2-03`, `P2-29`, `P2-31`, `B-5.2`).
2. **`W5-03` + `W5-04` + `W5-05`:** выделение `ml-service`, разделение Redis, `PgBouncer`, 7 band-индексов dHash, потоковая загрузка; JSON-логи, Prometheus `/metrics`, TG-алерты, prod-hardening и CI-сканы; финальный нагрузочный/DR/soak-прогон.