"""Политика LLM для фонового извлечения метаданных (`worker` / `worker-bulk`).

Фаза 19: весь стек переведён на DeepSeek (`deepseek-flash`), GigaChat отключён.
Массовый сбор по-прежнему не тратит токены зря:

* материал уже классифицирован `scraper` (теги `scraper`/`anonymous-source`) —
  метаданные (`title`, `discipline`, `teacher`, `course`) пришли при ингесте,
  LLM не нужен;
* студенческие материалы (`anonymous-source`) — `teacher` из LLM игнорируется
  по политике конфиденциальности, значит вызов тоже бессмысленен.

Для «пользовательских» загрузок `worker` вызывает DeepSeek под жёстким дневным
стоп-краном (`app/llm_budget.py`): `LLM_MAX_CALLS_PER_DAY`, `LLM_MAX_DAILY_YUAN`.

Модуль без torch/БД — проверяется отдельным процессом (`tests/test_worker_llm.py`).
"""
from __future__ import annotations

from .privacy import ANONYMOUS_TAG, is_anonymous_material

#: Тег, который `scraper` ставит всем автоматически собранным материалам.
SCRAPER_TAG = "scraper"
#: Провайдеры, которых понимает `llm_client` (GigaChat удалён из стека).
WORKER_PROVIDERS = frozenset({"deepseek"})
DEFAULT_WORKER_PROVIDER = "deepseek"


def should_skip_metadata_llm(tags: list[str] | None) -> bool:
    """Нужно ли пропустить LLM-извлечение метаданных для этого материала.

    `True` — материал пришёл от `scraper` (метаданные уже есть) или это
    студенческий архив (`anonymous-source`, где `teacher` всё равно не берётся).
    """
    values = {str(tag) for tag in (tags or [])}
    if SCRAPER_TAG in values:
        return True
    return is_anonymous_material(tags)


def metadata_provider(value: str | None = None) -> str:
    """Провайдер для фонового извлечения метаданных — всегда `deepseek`."""
    candidate = str(value or "").strip().lower()
    return candidate if candidate in WORKER_PROVIDERS else DEFAULT_WORKER_PROVIDER


__all__ = [
    "DEFAULT_WORKER_PROVIDER",
    "SCRAPER_TAG",
    "ANONYMOUS_TAG",
    "WORKER_PROVIDERS",
    "metadata_provider",
    "should_skip_metadata_llm",
]
