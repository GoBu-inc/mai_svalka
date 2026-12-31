"""Репозиторий админки закрытого реестра дисциплин (`/admin/subjects/*`, M3)."""
from __future__ import annotations

from typing import Any

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from ..models_knowledge import Subject
from ..models_subjects import UnmappedSubjectCandidate
from ..services.subject_normalizer import normalize_alias_key

UNMAPPED_STATUSES: frozenset[str] = frozenset({"pending", "mapped", "ignored"})


async def list_unmapped_candidates(
    db: AsyncSession,
    *,
    status: str | None = "pending",
    limit: int = 50,
    offset: int = 0,
) -> tuple[list[dict[str, Any]], int]:
    where_clause = "WHERE c.status = :st" if status else ""
    params: dict[str, Any] = {"lim": int(limit), "off": int(offset)}
    if status:
        params["st"] = status

    total_sql = f"SELECT count(*) FROM unmapped_subject_candidates c {where_clause}"
    total = int((await db.execute(text(total_sql), params)).scalar_one() or 0)

    rows_sql = f"""
        SELECT c.id, c.raw_name, c.norm_key, c.source_kind,
               c.sample_material_id, c.occurrences,
               c.suggested_subject_id, s.canonical_name AS suggested_subject_name,
               c.status, c.created_at, c.updated_at
        FROM unmapped_subject_candidates c
        LEFT JOIN subjects s ON s.id = c.suggested_subject_id
        {where_clause}
        ORDER BY c.occurrences DESC, c.id ASC
        LIMIT :lim OFFSET :off
    """
    rows = (await db.execute(text(rows_sql), params)).mappings().all()
    return [dict(r) for r in rows], total


async def get_unmapped_candidate(
    db: AsyncSession, candidate_id: int
) -> UnmappedSubjectCandidate | None:
    return await db.get(UnmappedSubjectCandidate, int(candidate_id))


async def resolve_target_subject(db: AsyncSession, subject_id: int) -> Subject | None:
    cur = int(subject_id)
    seen: set[int] = set()
    while cur not in seen and len(seen) < 6:
        seen.add(cur)
        nxt = (
            await db.execute(
                text(
                    "SELECT canonical_subject_id FROM subject_redirects "
                    "WHERE old_subject_id = :sid LIMIT 1"
                ),
                {"sid": cur},
            )
        ).scalar_one_or_none()
        if nxt is None or int(nxt) == cur:
            break
        cur = int(nxt)
    return await db.get(Subject, cur)


async def map_unmapped_candidate(
    db: AsyncSession,
    candidate: UnmappedSubjectCandidate,
    target_subject: Subject,
    *,
    add_alias: bool,
    alias_type: str,
) -> tuple[bool, list[int]]:
    """Привязывает кандидата к каноническому предмету, обновляет материалы и `subject_aliases`."""
    target_sid = int(target_subject.id)
    alias_added = False
    norm_key = normalize_alias_key(candidate.raw_name or candidate.norm_key)[:255]
    if add_alias and norm_key:
        priority = {
            "official_variant": 900,
            "slang": 800,
            "abbr": 700,
            "typo": 500,
        }.get(alias_type, 800)
        res = await db.execute(
            text(
                """
                INSERT INTO subject_aliases (
                    subject_id, alias, alias_norm, alias_type, priority, created_by
                )
                VALUES (:sid, :alias, :norm, :atype, :prio, 'admin')
                ON CONFLICT (alias_norm) DO UPDATE SET
                    subject_id = EXCLUDED.subject_id,
                    alias_type = EXCLUDED.alias_type,
                    priority = GREATEST(subject_aliases.priority, EXCLUDED.priority)
                RETURNING id
                """
            ),
            {
                "sid": target_sid,
                "alias": str(candidate.raw_name or norm_key)[:255],
                "norm": norm_key,
                "atype": str(alias_type),
                "prio": int(priority),
            },
        )
        alias_added = res.scalar_one_or_none() is not None

    # Обновляем материалы, у которых subject_id IS NULL и совпадает discipline или sample_material_id.
    updated_ids_rows = (
        await db.execute(
            text(
                """
                UPDATE materials
                SET subject_id = :sid,
                    discipline = :cname,
                    updated_at = now()
                WHERE subject_id IS NULL
                  AND (
                      lower(replace(coalesce(discipline, ''), 'ё', 'е')) = :raw_low
                      OR id = :sample_id
                  )
                RETURNING id
                """
            ),
            {
                "sid": target_sid,
                "cname": str(target_subject.canonical_name)[:200],
                "raw_low": str(candidate.raw_name or "").strip().lower().replace("ё", "е"),
                "sample_id": int(candidate.sample_material_id or -1),
            },
        )
    ).all()
    updated_ids = [int(r[0]) for r in updated_ids_rows]

    candidate.status = "mapped"
    candidate.suggested_subject_id = target_sid
    await db.commit()
    return alias_added, updated_ids


async def ignore_unmapped_candidate(
    db: AsyncSession, candidate: UnmappedSubjectCandidate
) -> UnmappedSubjectCandidate:
    candidate.status = "ignored"
    await db.commit()
    await db.refresh(candidate)
    return candidate


__all__ = [
    "UNMAPPED_STATUSES",
    "get_unmapped_candidate",
    "ignore_unmapped_candidate",
    "list_unmapped_candidates",
    "map_unmapped_candidate",
    "resolve_target_subject",
]
