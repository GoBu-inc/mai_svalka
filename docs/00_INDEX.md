# docs/00_INDEX.md — карта документации mai_svalka

## Актуальные документы

| Файл | О чём | Когда обновлять |
|---|---|---|
| `05_CURRENT_STATE.md` | **Текущий срез стенда** (≤ 180 строк): Alembic head, прогресс волн, метрики БД/RAG/Frontend, известные ограничения, следующий шаг | Перезаписывать срез после каждой задачи |
| `01_ARCHITECTURE.md` | Сервисы, порты, RAM, потоки данных (UGC, BinarySanitizer, Outbox, RAG v2, TMA), актуальная схема БД и работа с `mai_svalka_hf_cache` | При изменении compose, схемы БД или пайплайнов |
| `02_MODULES_OVERVIEW.md` | Карта модулей `shared/mai_common`, `backend`, `scraper`, `frontend`, `bot`, `scripts` | При добавлении/переносе/удалении модулей |
| `04_SCRAPER_SPEC.md` | Источники, адаптеры, `config_json`, Telegram/GitHub/Web discovery, автопилот, автохил и env-переменные `scraper` | При изменении логики или CLI скрапера |
| `06_PROD_DEPLOY.md` | Runbook Linux VPS: `.env.prod`, least-privilege, Caddy/HTTPS/OG/TMA, миграции, шифрованные бэкапы и восстановление | При изменении `docker-compose.prod.yml`, `Caddyfile`, `scripts/backup*` |
| `03_CHANGELOG.md` | **Архивная хронология** всех фаз и пакетов (только дописывать сверху, **не читать целиком на старте**) | Дописывать 1 блок сверху после каждой задачи |
| `MASTER_AUDIT_AND_PERFECTION_PLAN.md` | Мастер-план волн `W0`–`W5` (используется до закрытия Волны 5) | Только чтение / сверка DoD пакетов |

## Правила поддержки

1. Каждую задачу начинай с чтения `docs/00_INDEX.md` и `docs/05_CURRENT_STATE.md` (не читай весь `03_CHANGELOG.md`).
2. `05_CURRENT_STATE.md` всегда держи компактным (≤ 180 строк): обновляй таблицы актуальных фактов, а историю переноси в `03_CHANGELOG.md`.
3. Вся документация — строго UTF-8 без BOM, LF (`CR=0`), только подтверждённые факты.
4. Git строго read-only для агента; коммиты делает пользователь.