"""Очередь обнаруженных источников `discovered_sources`."""


from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import func, or_, select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert

from ..db import session
from ..models import (
    crawl_runs,
    crawled_pages,
    discovered_sources,
    knowledge_articles,
    material_files,
    scraped_items_queue,
    teacher_reviews,
    teachers,
    telegram_messages,
    web_sources,
)
from .base import _now, logger
from .sources_repo import list_sources



def get_discovered_source(identifier: str) -> dict[str, Any] | None:
    """Кандидат по нормализованному `identifier` (любой статус, включая rejected)."""
    value = str(identifier or "").strip()
    if not value:
        return None
    with session() as db:
        row = (
            db.execute(
                select(discovered_sources).where(discovered_sources.c.identifier == value[:600])
            )
            .mappings()
            .first()
        )
    return dict(row) if row else None


def get_discovered_source_by_id(item_id: int) -> dict[str, Any] | None:
    with session() as db:
        row = (
            db.execute(select(discovered_sources).where(discovered_sources.c.id == int(item_id)))
            .mappings()
            .first()
        )
    return dict(row) if row else None


def list_discovered_sources(status: str = "candidate", limit: int = 20) -> list[dict[str, Any]]:
    """Кандидаты `score DESC, created_at DESC` (как в API)."""
    stmt = select(discovered_sources)
    if status and status.lower() != "all":
        stmt = stmt.where(discovered_sources.c.status == status.lower())
    stmt = stmt.order_by(
        discovered_sources.c.score.desc(), discovered_sources.c.created_at.desc()
    ).limit(max(1, int(limit)))
    with session() as db:
        rows = db.execute(stmt).mappings().all()
    return [dict(row) for row in rows]


def insert_discovered_source(payload: dict[str, Any]) -> tuple[int, bool]:
    """Идемпотентно добавляет кандидата с дедупом по `identifier`.

    Возвращает `(id, created)`:
    * новый кандидат → `(id, True)`;
    * существующий `candidate` → обновляем превью/score, `(id, False)`;
    * существующий `approved`/`rejected` → `(id, False)` без изменений
      (rejected = постоянный чёрный список, скрапер больше не предлагает).
    """
    data = dict(payload)
    identifier = str(data.get("identifier") or "").strip()[:600]
    if not identifier:
        return 0, False
    source_type = str(data.get("source_type") or "").strip().lower()
    if source_type not in {"telegram", "github", "website", "cloud_folder"}:
        return 0, False
    score = max(0, min(100, int(data.get("score") or 0)))
    preview_meta = data.get("preview_meta") or {}
    stmt = text(
        """
        INSERT INTO discovered_sources
            (source_type, identifier, title, url, discovered_from, preview_meta, score, status, created_at)
        VALUES
            (:source_type, :identifier, :title, :url, :discovered_from,
             CAST(:preview_meta AS jsonb), :score, 'candidate', :created_at)
        ON CONFLICT (identifier) DO UPDATE SET
            title = EXCLUDED.title,
            url = EXCLUDED.url,
            discovered_from = EXCLUDED.discovered_from,
            preview_meta = EXCLUDED.preview_meta,
            score = GREATEST(discovered_sources.score, EXCLUDED.score)
        WHERE discovered_sources.status = 'candidate'
        RETURNING id, (xmax = 0) AS inserted
        """
    )
    params = {
        "source_type": source_type,
        "identifier": identifier,
        "title": (data.get("title") or None) and str(data.get("title"))[:300],
        "url": (data.get("url") or None) and str(data.get("url"))[:1000],
        "discovered_from": (data.get("discovered_from") or None)
        and str(data.get("discovered_from"))[:1000],
        "preview_meta": json.dumps(preview_meta, ensure_ascii=False, default=str),
        "score": score,
        "created_at": data.get("created_at") or _now(),
    }
    with session() as db:
        row = db.execute(stmt, params).first()
    if row is not None:
        return int(row[0]), bool(row[1])
    existing = get_discovered_source(identifier)
    return (int(existing["id"]), False) if existing else (0, False)


def decide_discovered_source(
    item_id: int, status: str, decided_by: str = "scraper"
) -> dict[str, Any] | None:
    """Переводит кандидата в `approved`/`rejected` (rejected = чёрный список)."""
    value = str(status or "").strip().lower()
    if value not in {"approved", "rejected", "candidate"}:
        return None
    with session() as db:
        db.execute(
            discovered_sources.update()
            .where(discovered_sources.c.id == int(item_id))
            .values(
                status=value,
                decided_at=_now() if value != "candidate" else None,
                decided_by=(decided_by or "")[:100] or None,
            )
        )
    return get_discovered_source_by_id(item_id)


def count_new_discovered_sources(hours: int = 24) -> int:
    """Число новых `candidate` за окно (для тихого дайджеста)."""
    with session() as db:
        row = db.execute(
            text(
                "SELECT count(*) FROM discovered_sources "
                "WHERE status = 'candidate' AND created_at >= now() - "
                "(CAST(:hours AS integer) * interval '1 hour')"
            ),
            {"hours": max(1, int(hours))},
        ).first()
    return int(row[0] or 0) if row else 0


def discovered_identifiers_by_status(status: str) -> set[str]:
    """`identifier` всех записей в статусе (например, `rejected` — чёрный список)."""
    with session() as db:
        rows = db.execute(
            select(discovered_sources.c.identifier).where(
                discovered_sources.c.status == str(status).lower()
            )
        ).all()
    return {str(row[0]) for row in rows if row and row[0]}


def known_source_identifiers() -> set[str]:
    """Уже подключённые источники (каналы/репозитории/сайты) — для снежного кома.

    Возвращает нормализованные ключи: `@handle`, `owner/repo`, `https://host/…`.
    """
    known: set[str] = set()
    try:
        sources = list_sources()
    except Exception as exc:  # noqa: BLE001 — дедуп снежного кома не критичен
        logger.debug("known_source_identifiers недоступен: %s", exc)
        return known
    for source in sources or []:
        source_type = str(source.get("source_type") or "").lower()
        config = source.get("config_json") or {}
        chat_ref = str(source.get("chat_ref") or "").strip().lower()
        if source_type == "telegram":
            if chat_ref:
                known.add(chat_ref if chat_ref.startswith("-") else f"@{chat_ref.lstrip('@')}")
            base_url = str(source.get("base_url") or "").lower()
            if "t.me/" in base_url:
                handle = base_url.rsplit("t.me/", 1)[-1].strip("/")
                if handle:
                    known.add(f"@{handle.lstrip('@')}")
        if str(source.get("adapter_name") or "").lower() == "github_mai":
            for repo in config.get("seed_repos") or []:
                value = str(repo or "").strip().strip("/").lower()
                if "/" in value:
                    known.add("/".join(value.split("/")[:2]))
        base_url = str(source.get("base_url") or "").strip().lower().rstrip("/")
        if base_url:
            known.add(base_url)
        for seed in config.get("seed_urls") or []:
            value = str(seed or "").strip().lower().rstrip("/")
            if value:
                known.add(value)
    return known
