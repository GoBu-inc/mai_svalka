"""Реестр адаптеров: новый сайт = запись в web_sources + (опционально) новый класс."""
from __future__ import annotations

from typing import Any

from ..logging_setup import get_logger
from ..settings import Settings
from .base import (
    ArticleItem,
    BaseSiteAdapter,
    FileCandidate,
    ParsedPage,
    ReviewItem,
    TeacherCandidate,
)
from .mai_official import MaiOfficialAdapter
from .teacher_reviews import TeacherReviewsAdapter
from .universal import UniversalWebAdapter
from .github_mai import GithubMaiAdapter
from .gitlab_mai import GitlabMaiAdapter

logger = get_logger("adapters")

ADAPTER_REGISTRY: dict[str, type[BaseSiteAdapter]] = {
    "universal": UniversalWebAdapter,
    "mai_official": MaiOfficialAdapter,
    "teacher_reviews": TeacherReviewsAdapter,
    # Фаза 6: студенческие архивы МАИ на GitHub (строгая анонимизация).
    "github_mai": GithubMaiAdapter,
    # Фаза F.3: студенческие архивы МАИ на GitLab.
    "gitlab_mai": GitlabMaiAdapter,
    "gitlab": GitlabMaiAdapter,
}


def create_adapter(source: dict[str, Any], settings: Settings) -> BaseSiteAdapter:
    name = (source.get("adapter_name") or "universal").strip().lower()
    adapter_cls = ADAPTER_REGISTRY.get(name)
    if adapter_cls is None:
        logger.warning("Неизвестный адаптер '%s' — использую universal", name)
        adapter_cls = UniversalWebAdapter
    return adapter_cls(source, settings)


__all__ = [
    "ADAPTER_REGISTRY",
    "ArticleItem",
    "BaseSiteAdapter",
    "FileCandidate",
    "GithubMaiAdapter",
    "GitlabMaiAdapter",
    "MaiOfficialAdapter",
    "ParsedPage",
    "ReviewItem",
    "TeacherCandidate",
    "TeacherReviewsAdapter",
    "UniversalWebAdapter",
    "create_adapter",
]

