"""Сохранение текстовых статей/гайдов в knowledge_articles."""
from __future__ import annotations

import hashlib

from .. import censorship, repository
from ..adapters.base import ArticleItem
from ..logging_setup import get_logger
from . import censor_gate

logger = get_logger("pipeline.articles")

_WINDOW_CHARS = 50_000
_OVERLAP_CHARS = 500
_STEP_CHARS = _WINDOW_CHARS - _OVERLAP_CHARS


def _check_body_windows(summary: str, content_md: str) -> censorship.CensorshipResult:
    """Проверяет summary и весь `content_md` скользящими окнами 50_000 с перекрытием 500."""
    verdicts = [censorship.check_text(summary[:10_000], mask_profanity=True)]
    if content_md:
        total = len(content_md)
        for offset in range(0, total, _STEP_CHARS):
            verdicts.append(
                censorship.check_text(
                    content_md[offset : offset + _WINDOW_CHARS],
                    mask_profanity=True,
                )
            )
            if offset + _WINDOW_CHARS >= total:
                break
    return censorship.combine_results(*verdicts)


def save_article(article: ArticleItem, source_id: int | None) -> bool:
    title = str(article.title or "")
    title_verdict = censorship.check_text(title)
    if title_verdict.action != censorship.ACTION_ALLOW:
        category, _fragment = censor_gate.verdict_detail(title_verdict)
        logger.info("Статья отклонена цензурой по заголовку %s (%s)", article.url, category)
        return False

    summary = str(getattr(article, "summary", "") or "")
    content_md = str(article.markdown or "")
    body_verdict = _check_body_windows(summary, content_md)
    if (
        body_verdict.hard_blocked
        or body_verdict.action == censorship.ACTION_REJECT
        or censor_gate.has_spam_links(body_verdict)
    ):
        category, _fragment = censor_gate.verdict_detail(body_verdict)
        logger.info("Статья отклонена цензурой по телу %s (%s)", article.url, category)
        return False
    if censorship.PROFANITY_CATEGORY in body_verdict.categories:
        content_md = censorship.censor_mask(content_md)
        if summary and hasattr(article, "summary"):
            try:
                article.summary = censorship.censor_mask(summary)
            except Exception:  # noqa: BLE001 — неизменяемый dataclass
                pass

    content_hash = hashlib.sha256(content_md.encode("utf-8", "ignore")).hexdigest()
    try:
        created = repository.upsert_article(
            source_id=source_id,
            url=article.url,
            title=title,
            category=article.category,
            content_md=content_md,
            content_hash=content_hash,
        )
    except Exception as exc:  # noqa: BLE001 — ошибка БД не должна ронять обход
        logger.warning("Не удалось сохранить статью %s: %s", article.url, exc)
        return False
    if created:
        logger.info("Статья сохранена: %s (%s)", title[:60], article.category)
    return created
