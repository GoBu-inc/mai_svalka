# docs/05_CURRENT_STATE.md — текущее состояние стенда

Дата среза: **2026-12-25** · Ветка: **`feature/scraper`** · Alembic head: **`e4f5a6b7c809`** (ровно 1 head).

## 1. Прогресс по мастер-плану (`26 / 29` пакетов закрыто)

| Волна | Статус | Ключевые результаты |
|---|---|---|
| **Волна 0** (`W0-01`…`W0-05`) | **Закрыта** | Карантин ПДн, 4-контурная цензура, тюнинг PG/Celery/Caddy, фикс event loop и `AsyncSession`, SSRF IP-pinning, шифрованные `backup.sh`/`restore.sh` |
| **Волна 1** (`W1-01a/b`…`W1-05`) | **Закрыта** | Единый `shared/mai_common/`, полное удаление GigaChat, единые пулы PG/Redis/MinIO/HTTP + ленивые ML (`CrossEncoder` убран из воркеров), кэш `/search/ai` v6 + singleflight, Transactional Outbox (`outbox_events`), атомарные Redis Lua лимиты/LLM-бюджет/circuit-breaker, Redis `maxmemory 192mb volatile-lru`, HMAC `anon_token`/`owner_key_tg`, least-privilege `docker-compose.prod.yml`, атомарный `votes.py` |
| **Волна 2** (`W2-01`…`W2-05`) | **Закрыта** | Миграции M1–M3 + `document_chunks.{file_id,chunk_index,page_number,section_heading}` + 57/57 индексированных FK + мультифайл в `worker.py`; `BinarySanitizer` + `quarantine-raw/ → clean/` + WebP-превью + восстановлено `663` оригинала из `.md` (`legacy_storage_key` на 14 дней); разводка `[Vision:]` → `vision_summary`/`vision_meta` + честный `chunk_count` + триггер `trg_materials_sync_search_tsv`; `subject_aliases` (`1 762`) + `subject_normalizer.py` + дедуп `subjects`/100% `material_phashes`/`55` отзывов/`53` текстовых дубля; анти-«пылесос» И8 (`material_applicability` `22 469`, `281/333` `study_programs`, `material_scope.py` — тождество `/tree == /structure == /materials` по всем 13 институтам вкл. И14 ПИШ) |
| **Волна 3** (`W3-01`…`W3-04`) | **Закрыта** | Бэкфилл `18 248` `NULL`-эмбеддингов (`71 716 / 71 716`), `ix_chunks_embedding_hv` `halfvec(1024)` (`187 MB` против `560 MB`, `recall@20 = 0.988`), облегчение TOAST `search_tsv` (`16 000` симв., `max 36.8 KB`), чистка 8 индексов и SQL-ускорение (`3.6×`–`12.5×`); RAG v2 (`query_expansion.py` = 1 вызов LLM, `LIMIT 40 → top-6`, Confidence Gate, Contextual Retrieval v2, `citation_guard.py`, SSE `/search/ai/stream`, `GET /search` `AND`); сортировки `/library`/`/teachers`/`/tree`, 1:1 `HeaderSearch == /library?q=`, активация `/vote` в UI и боте; офлайн-оценка `golden_qa.jsonl` (`50` кейсов) + `eval_rag.py` |
| **Волна 4** (`W4-01`…`W4-05`) | **Закрыта** | WebP-превью + lazy `PdfViewerModal` (`pdfjs-dist@4.10.38`, `0` `<iframe>`), `React.lazy` по 13 маршрутам (`index.js` `249.68 kB` / `81.01 kB gzip`), self-hosted `@fontsource/*` (`0` Google Fonts), `su57-hero.webp` (`223 KB` / `104 KB`), мобильный/a11y полиш (`0` `: any`, `0` `console.*`, `maxMainRight <= 375px`); персистентный FSM и курсоры бота через `/internal/bot/state/{key}` (без нарушения least-privilege `W1-05`, `0` спама дайджестов при рестарте), стриминг файлов до 45 МБ в `FSInputFile`, `avg_rating` + пагинация `GET /teachers/{id}`; пилот TMA (`POST /auth/telegram-webapp`, `TG_WEBAPP_DATA_SECRET`, `telegramWebApp.ts` без CDN) |
| **Волна 5** (`W5-01`…`W5-05`) | **В работе (`2/5`)** | **`W5-01` + `W5-02` (веха `B-5.2`) закрыты**: DDG cooldown/backoff, `deadline`, дробление `telegram.lock`, `autoheal`/web-фото/MTProto, RAM WSL `7552 MiB <= 7.6 GiB` + `db shm_size: 256m`, фикс `памп`; SDK `redis`/`minio` в скрапере, `100%` `response_model` (`87` JSON + `9` non-JSON), `repositories/` (18 модулей, `0` AST-нарушений), декомпозиция 8 god-files (`<= 623 L`). Впереди: `W5-03`, `W5-04`, `W5-05` |

## 2. Состояние живого стенда (после Gate 2, `W5-01` + `W5-02`)

| Слой | Фактический статус |
|---|---|
| **Контейнеры (`docker compose ps`)** | **9/9 `Up`**, `db`/`redis`/`minio`/`backend` `(healthy)`; `db ShmSize = 256 MiB`; `GET /health/ready` → `200`, `GET /openapi.json` → `200`, `GET /scraper/health` → `200` (`last_error: null`, с `web_discovery_cooldown_until`) |
| **RAM (dev `mem_limit` / факт при старте)** | Сумма 9 активных **`7552 MiB` (`7.375 GiB <= 7.6 GiB`)**: `db 768m`, `redis 256m`, `minio 384m`, `backend 1280m`, `worker 1536m`, `worker-bulk 1792m`, `frontend 384m`, `bot 384m`, `scraper 768m`; том `mai_svalka_hf_cache` на месте |
| **Redis** | `maxmemory = 192mb` (`201326592`), `maxmemory-policy = volatile-lru`, кэш `ai_answer:v6:*` |
| **Архитектура (`W5-02`)** | `96` APIRoute (`87` JSON с `response_model`, `9` non-JSON, `0` без `response_model`, `80` paths OpenAPI), `19/19` роутеров AST-чистые, `60` распиленных модулей `<= 623 L`, `scraper` на `redis-8.2.1` и `minio-7.2.20` |
| **БД (`approved`)** | ~`2 198` материалов (`0` без файлов, `0` `[Vision:` в `error_message`, `0` ложных `(PDF)`, `0` расхождений `chunk_count`), `71 716 / 71 716` чанков с эмбеддингами (`ix_chunks_embedding_hv` `187 MB`), `1 654` `subjects` (`1 762` `subject_aliases`), `2 160` `teachers`, `22 469` `material_applicability`, `281/333` `study_programs`, `outbox_events` (`0` активных/`dead`), `votes = 0` |
| **RAG baseline (`eval_rag.py`, 50 кейсов)** | `Recall@20 = 1.0000` (`>= 0.85`), `Abstention = 1.0000` (`>= 0.95`), `Guard = 1.0000` (`== 1.00`), **`Faithfulness = 0.9433`** (`>= 0.90`), `MRR = 0.9550`, `Rerank Precision = 0.8994`, `80` валидных / `0` выдуманных цитат, цена `--mode full` `0.2327¥` (`0.0063¥`/запрос) |
| **Frontend build** | `npx tsc --noEmit && npm run build` → `RC=0` (`index-Bj7SAcwR.js` `248.61 kB` / `80.83 kB gzip`), `0` `: any`, `0` вызовов `console.*`, `0` Google Fonts |
| **Тесты и паритет** | Gate 2 (`W5-01` + `W5-02`): `test_w5_02` контейнер `4/4` + хост `60` модулей `OK`, `backend` `compileall` `RC=0`, `scraper` `670 passed, 1 skipped` (без активного `/tmp/overnight.lock`), SHA-256 `censorship.py` (`8cd1e74c4f27`) и `subject_normalizer.py` (`d0fcbfd8c6f0`) — `True`; dev/prod `docker compose config` → `RC=0` |

## 3. Известные ограничения и отложенные мелочи

1. **Legacy-бэкапы `.md` (`W2-02b`):** `663` обновлённых карточки хранят ключ старого `.md` в `material_files.legacy_storage_key` (14-дневное окно отката), `1 213` исторических PDF имеют статус `sanitization_status='legacy'`.
2. **Предсуществующий дубль `teacher_reviews`:** `teacher_id=1436`, `id=1787` (`2026-12-10`) и `id=27805` (`2026-12-21`) — триггерит live-проверку `test_w2_04` (автономный `SKIP_LIVE_DB=1` проходит `5/5`).
3. **Windows-хост:** системный `bash` в `PATH` — пустой WSL-stub; синтаксис `scripts/backup.sh`/`restore.sh` проверяется через Git Bash или Linux-контейнер.

## 4. Следующие шаги (Волна 5)

1. **`W5-03` + `W5-04` + `W5-05`:** выделение `ml-service`, разделение Redis, `PgBouncer`, 7 band-индексов dHash, потоковая загрузка; JSON-логи, Prometheus `/metrics`, TG-алерты, prod-hardening и CI-сканы; финальный нагрузочный/DR/soak-прогон.