"""Политика LLM для фонового извлечения метаданных (`worker` / `worker-bulk`).

Фаза 3 (M3):
* пропуск LLM-синтеза по тегам `scraper` и `anonymous-source` снят — все
  материалы проходят единый JSON-синтез (под кэшем `llm_meta:v1:*` и
  дневным стоп-краном `app/llm_budget.py`);
* `is_anonymous_source` отделён от `skip_metadata_llm`: для студенческих
  материалов (`student_source=True` / `anonymous-source`) `ai_teacher` из LLM
  по-прежнему подавляется в `worker_indexing_meta.py`.

Модуль без torch/БД — проверяется отдельным процессом (`tests/test_worker_llm.py`).
"""
from __future__ import annotations

from .privacy import ANONYMOUS_TAG, is_anonymous_material

#: Тег, который `scraper` ставит всем автоматически собранным материалам.
SCRAPER_TAG = "scraper"
#: Провайдеры, которых понимает `llm_client`.
WORKER_PROVIDERS = frozenset({"deepseek"})
DEFAULT_WORKER_PROVIDER = "deepseek"


def is_anonymous_source(tags: list[str] | None) -> bool:
    """Является ли материал анонимным/студенческим источником (`anonymous-source`)."""
    return is_anonymous_material(tags)


def should_skip_metadata_llm(tags: list[str] | None, *, skip_flag: bool = False) -> bool:
    """Нужно ли пропустить LLM-извлечение метаданных для этого материала.

    Теги `scraper` и `anonymous-source` больше НЕ отключают синтез метаданных;
    пропуск возможен только при явном `skip_flag=True` (напр., повторная индексация
    уже одобренного и очищенного апгрейда).
    """
    _ = tags
    return bool(skip_flag)


def metadata_provider(value: str | None = None) -> str:
    """Провайдер для фонового извлечения метаданных — всегда `deepseek`."""
    candidate = str(value or "").strip().lower()
    return candidate if candidate in WORKER_PROVIDERS else DEFAULT_WORKER_PROVIDER


__all__ = [
    "DEFAULT_WORKER_PROVIDER",
    "SCRAPER_TAG",
    "ANONYMOUS_TAG",
    "WORKER_PROVIDERS",
    "is_anonymous_source",
    "metadata_provider",
    "should_skip_metadata_llm",
]
