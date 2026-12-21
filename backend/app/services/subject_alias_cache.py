"""In-memory кэш `subject_aliases` и `subject_redirects` + fallback `pg_trgm` (W2-04).

Этапы резолва:
1. Exact / n-gram поиск в памяти (`< 1 мс`, `0` SQL, `0` DeepSeek).
2. Fallback `pg_trgm` по GIN-индексу `ix_subject_aliases_norm_trgm`.
"""
from __future__ import annotations

import asyncio
import logging
import threading
import time
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.services.subject_normalizer import (
    AliasEntry,
    NormalizedSubjectQuery,
    normalize_alias_key,
    normalize_subject_query,
)

logger = logging.getLogger(__name__)

_CACHE_TTL_SECONDS = 120.0
_state_lock = threading.Lock()
_async_lock: asyncio.Lock | None = None
_async_lock_loop: asyncio.AbstractEventLoop | None = None

_cached_at: float = 0.0
_cached_alias_map: dict[str, AliasEntry] = {}
_cached_redirects: dict[int, int] = {}


def _get_async_lock() -> asyncio.Lock:
    global _async_lock, _async_lock_loop
    loop = asyncio.get_running_loop()
    if _async_lock is None or _async_lock_loop is not loop:
        _async_lock = asyncio.Lock()
        _async_lock_loop = loop
    return _async_lock


def invalidate_subject_alias_cache() -> None:
    """Сбрасывает кэш `subject_aliases` и `subject_redirects`."""
    global _cached_at, _cached_alias_map, _cached_redirects
    with _state_lock:
        _cached_at = 0.0
        _cached_alias_map = {}
        _cached_redirects = {}


def get_cached_alias_map_if_fresh() -> dict[str, AliasEntry] | None:
    """Возвращает свежий снимок `alias_map` без обращения к БД (или `None`)."""
    with _state_lock:
        if _cached_alias_map and (time.monotonic() - _cached_at) < _CACHE_TTL_SECONDS:
            return _cached_alias_map
    return None


def _resolve_redirect_chain(subject_id: int, redirects: dict[int, int]) -> int:
    cur = int(subject_id)
    seen: set[int] = set()
    while cur in redirects and cur not in seen:
        seen.add(cur)
        nxt = int(redirects[cur])
        if nxt == cur:
            break
        cur = nxt
    return cur


async def _load_cache_locked(db: AsyncSession) -> tuple[dict[str, AliasEntry], dict[int, int]]:
    global _cached_at, _cached_alias_map, _cached_redirects
    now = time.monotonic()
    with _state_lock:
        if _cached_alias_map and (now - _cached_at) < _CACHE_TTL_SECONDS:
            return _cached_alias_map, _cached_redirects

    alias_rows = (
        await db.execute(
            text(
                "SELECT sa.alias, sa.alias_norm, sa.subject_id, sa.alias_type, sa.priority, "
                "       s.canonical_name "
                "FROM subject_aliases sa "
                "JOIN subjects s ON s.id = sa.subject_id "
                "ORDER BY sa.priority DESC, sa.id ASC"
            )
        )
    ).mappings().all()

    redirect_rows = (
        await db.execute(
            text("SELECT old_subject_id, canonical_subject_id FROM subject_redirects")
        )
    ).mappings().all()

    alias_map: dict[str, AliasEntry] = {}
    for row in alias_rows:
        norm_key = str(row["alias_norm"] or "").strip()
        if not norm_key or norm_key in alias_map:
            continue
        alias_map[norm_key] = AliasEntry(
            alias_norm=norm_key,
            subject_id=int(row["subject_id"]),
            canonical_name=str(row["canonical_name"]),
            alias_type=str(row["alias_type"] or "official_variant"),
            priority=int(row["priority"] or 100),
            alias=str(row["alias"] or norm_key),
        )

    redirects: dict[int, int] = {
        int(row["old_subject_id"]): int(row["canonical_subject_id"])
        for row in redirect_rows
    }

    with _state_lock:
        _cached_alias_map = alias_map
        _cached_redirects = redirects
        _cached_at = time.monotonic()
    return alias_map, redirects


async def get_alias_map(db: AsyncSession) -> dict[str, AliasEntry]:
    """Загружает (или берёт из TTL-кэша) карту `alias_norm -> AliasEntry`."""
    fresh = get_cached_alias_map_if_fresh()
    if fresh is not None:
        return fresh
    async with _get_async_lock():
        alias_map, _ = await _load_cache_locked(db)
        return alias_map


async def get_redirects_map(db: AsyncSession) -> dict[int, int]:
    """Загружает (или берёт из TTL-кэша) карту `old_subject_id -> canonical_subject_id`."""
    with _state_lock:
        if _cached_alias_map and (time.monotonic() - _cached_at) < _CACHE_TTL_SECONDS:
            return _cached_redirects
    async with _get_async_lock():
        _, redirects = await _load_cache_locked(db)
        return redirects


async def resolve_subject_redirect(db: AsyncSession, subject_id: int | None) -> int | None:
    """Прозрачно разрешает устаревший `subject_id` после слияния дублей."""
    if subject_id is None:
        return None
    redirects = await get_redirects_map(db)
    resolved = _resolve_redirect_chain(int(subject_id), redirects)
    if resolved != int(subject_id):
        return resolved
    # Если в кэше не было свежей записи (например, сразу после CLI-слияния), проверяем точечно.
    row = (
        await db.execute(
            text("SELECT canonical_subject_id FROM subject_redirects WHERE old_subject_id = :sid"),
            {"sid": int(subject_id)},
        )
    ).scalar_one_or_none()
    if row is not None:
        with _state_lock:
            _cached_redirects[int(subject_id)] = int(row)
        return int(row)
    return int(subject_id)


async def _trgm_alias_lookup(
    db: AsyncSession,
    q_norm: str,
    *,
    threshold: float,
) -> tuple[AliasEntry, float] | None:
    if len(q_norm) < 3:
        return None
    try:
        # Выставляем порог локально в текущей транзакции, чтобы планировщик мог
        # использовать GIN-индекс `ix_subject_aliases_norm_trgm` для оператора `%`.
        await db.execute(
            text("SELECT set_config('pg_trgm.similarity_threshold', :thr, true)"),
            {"thr": f"{max(0.2, min(0.95, float(threshold))):.3f}"},
        )
        row = (
            await db.execute(
                text(
                    "SELECT sa.alias, sa.alias_norm, sa.subject_id, sa.alias_type, sa.priority, "
                    "       s.canonical_name, "
                    "       similarity(sa.alias_norm, :q_norm) AS sim "
                    "FROM subject_aliases sa "
                    "JOIN subjects s ON s.id = sa.subject_id "
                    "WHERE sa.alias_norm % :q_norm "
                    "  AND sa.subject_id <> 24 "
                    "  AND similarity(sa.alias_norm, :q_norm) >= :thr "
                    "ORDER BY sim DESC, sa.priority DESC "
                    "LIMIT 1"
                ),
                {"q_norm": q_norm, "thr": float(threshold)},
            )
        ).mappings().first()
    except Exception:  # pragma: no cover - защитный fallback на несовместимой БД
        logger.exception("pg_trgm lookup failed for %r", q_norm)
        return None
    if row is None:
        return None
    entry = AliasEntry(
        alias_norm=str(row["alias_norm"]),
        subject_id=int(row["subject_id"]),
        canonical_name=str(row["canonical_name"]),
        alias_type=str(row["alias_type"] or "official_variant"),
        priority=int(row["priority"] or 100),
        alias=str(row["alias"] or row["alias_norm"]),
    )
    return entry, float(row["sim"] or 0.0)


async def resolve_subject_query(
    db: AsyncSession,
    q: str | None,
    *,
    trgm_threshold: float = 0.62,
    use_trgm_fallback: bool = True,
) -> NormalizedSubjectQuery:
    """Полная цепочка нормализации запроса: in-memory alias_map → `pg_trgm` GIN."""
    alias_map = await get_alias_map(db)
    res = normalize_subject_query(q, alias_map)
    if res.match_kind != "none" or not use_trgm_fallback or len(res.norm) < 3:
        return res

    hit = await _trgm_alias_lookup(db, res.norm, threshold=trgm_threshold)
    if hit is None:
        return res
    entry, sim = hit
    canon_tokens = tuple(dict.fromkeys(normalize_alias_key(entry.canonical_name).split()))[:8]
    merged_terms = canon_tokens or res.fts_terms[:8]
    return NormalizedSubjectQuery(
        raw=res.raw,
        norm=res.norm,
        matched_alias=entry.alias_norm,
        subject_id=entry.subject_id,
        canonical_name=entry.canonical_name,
        match_kind="trgm",
        confidence=round(sim, 4),
        fts_terms=merged_terms,
        skip_llm_keywords=True,
        is_pure_subject=True,
    )


def resolve_subject_query_sync_cached(q: str | None) -> NormalizedSubjectQuery | None:
    """Быстрый sync-резолв только по свежему in-memory кэшу (0 SQL)."""
    fresh = get_cached_alias_map_if_fresh()
    if fresh is None:
        return None
    return normalize_subject_query(q, fresh)


__all__ = [
    "get_alias_map",
    "get_cached_alias_map_if_fresh",
    "get_redirects_map",
    "invalidate_subject_alias_cache",
    "resolve_subject_query",
    "resolve_subject_query_sync_cached",
    "resolve_subject_redirect",
]
