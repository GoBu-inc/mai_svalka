"""Резолвер дисциплин закрытого реестра МАИ (`SubjectResolutionService`, M3 / §3.3).

Строго закрытый реестр: НИКОГДА не создаёт новые строки в `subjects`.
Порядок резолва:
1. `normalize_alias_key` (NFKC + `\\u0138 -> к`) → точный поиск в `subject_aliases` (`priority DESC`) и `subject_redirects`;
2. контекстный маппинг узких разделов к родительским предметам с учётом `(institute_id, semester, course)`;
3. `pg_trgm >= 0.78` с приоритезацией по `study_program_subjects` (`institute_id`, `semesters`, `course`);
4. при промахе → `subject_id = None` + upsert в `unmapped_subject_candidates`.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

from sqlalchemy import text
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import AsyncSession

from mai_common.subject_slang import MAI_SLANG_SEED, NARROW_SECTION_PARENTS

from .subject_normalizer import normalize_alias_key

logger = logging.getLogger(__name__)

_SLANG_ALIAS_TO_TARGET: dict[str, str] = {
    normalize_alias_key(alias): normalize_alias_key(target)
    for target, entries in MAI_SLANG_SEED
    for alias, _atype, _prio in entries
    if normalize_alias_key(alias) and normalize_alias_key(target)
}

FALLBACK_SUBJECT_ID = 24
TRGM_THRESHOLD = 0.78
SUGGEST_TRGM_THRESHOLD = 0.45

_IGNORED_SUBJECT_KEYS = frozenset(
    {
        "",
        "другое",
        "общее",
        "прочее",
        "new subject",
        "new_subject",
        "none",
        "null",
        "не указано",
        "не указан",
        "нет",
        "разное",
    }
)


@dataclass(frozen=True, slots=True)
class ResolvedSubject:
    """Результат сопоставления названия дисциплины с закрытым реестром `subjects`."""

    subject_id: int | None
    canonical_name: str
    mode: str  # exact_alias | narrow_section | trgm | unmapped | empty
    candidate_recorded: bool = False


def _target_semesters(semester: int | None, course: int | None) -> set[int]:
    if semester is not None and 1 <= int(semester) <= 12:
        return {int(semester)}
    if course is not None and 1 <= int(course) <= 6:
        c = int(course)
        return {c * 2 - 1, c * 2}
    return set()


def resolve_narrow_section_targets(
    norm_key: str,
    *,
    semester: int | None = None,
    course: int | None = None,
    context_text: str = "",
) -> tuple[str, ...]:
    """Возвращает упорядоченные родительские канонические названия для узкого раздела."""
    if not norm_key:
        return ()
    ctx_low = normalize_alias_key(context_text)
    is_first_year = (semester in (1, 2)) or (course == 1)
    is_physics_ctx = "физик" in ctx_low or "физ " in ctx_low
    for phrases, primary, alt in NARROW_SECTION_PARENTS:
        matched = any(
            norm_key == p or f" {p} " in f" {norm_key} " for p in phrases
        )
        if not matched:
            continue
        if alt and (is_first_year or is_physics_ctx):
            return (alt, primary)
        return (primary, alt) if alt else (primary,)
    return ()


def _resolve_redirect_sync(conn: Connection, subject_id: int) -> tuple[int, str | None]:
    cur = int(subject_id)
    seen: set[int] = set()
    try:
        while cur not in seen and len(seen) < 6:
            seen.add(cur)
            nxt = conn.execute(
                text(
                    "SELECT canonical_subject_id FROM subject_redirects "
                    "WHERE old_subject_id = :sid LIMIT 1"
                ),
                {"sid": cur},
            ).scalar()
            if nxt is None or int(nxt) == cur:
                break
            cur = int(nxt)
        name = conn.execute(
            text("SELECT canonical_name FROM subjects WHERE id = :sid LIMIT 1"),
            {"sid": cur},
        ).scalar()
        return cur, (str(name) if name else None)
    except Exception:  # noqa: BLE001
        return int(subject_id), None


async def _resolve_redirect_async(db: AsyncSession, subject_id: int) -> tuple[int, str | None]:
    cur = int(subject_id)
    seen: set[int] = set()
    try:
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
            ).scalar()
            if nxt is None or int(nxt) == cur:
                break
            cur = int(nxt)
        name = (
            await db.execute(
                text("SELECT canonical_name FROM subjects WHERE id = :sid LIMIT 1"),
                {"sid": cur},
            )
        ).scalar()
        return cur, (str(name) if name else None)
    except Exception:  # noqa: BLE001
        return int(subject_id), None


def _exact_lookup_sync(conn: Connection, norm_key: str) -> tuple[int, str] | None:
    row = conn.execute(
        text(
            "SELECT sa.subject_id, s.canonical_name "
            "FROM subject_aliases sa "
            "JOIN subjects s ON s.id = sa.subject_id "
            "WHERE sa.alias_norm = :q_norm AND sa.subject_id <> :fallback_id "
            "ORDER BY sa.priority DESC, sa.id ASC LIMIT 1"
        ),
        {"q_norm": norm_key, "fallback_id": FALLBACK_SUBJECT_ID},
    ).first()
    if row is None:
        row = conn.execute(
            text(
                "SELECT id, canonical_name FROM subjects "
                "WHERE id <> :fallback_id "
                "  AND ("
                "    lower(replace(canonical_name, 'ё', 'е')) = :q_norm "
                "    OR replace(lower(replace(canonical_name, 'ё', 'е')), '-', ' ') = :q_norm"
                "  ) "
                "ORDER BY id LIMIT 1"
            ),
            {"q_norm": norm_key, "fallback_id": FALLBACK_SUBJECT_ID},
        ).first()
    if row is None:
        return None
    sid, cname = _resolve_redirect_sync(conn, int(row[0]))
    if sid == FALLBACK_SUBJECT_ID:
        return None
    return sid, (cname or str(row[1] or ""))


async def _exact_lookup_async(db: AsyncSession, norm_key: str) -> tuple[int, str] | None:
    row = (
        await db.execute(
            text(
                "SELECT sa.subject_id, s.canonical_name "
                "FROM subject_aliases sa "
                "JOIN subjects s ON s.id = sa.subject_id "
                "WHERE sa.alias_norm = :q_norm AND sa.subject_id <> :fallback_id "
                "ORDER BY sa.priority DESC, sa.id ASC LIMIT 1"
            ),
            {"q_norm": norm_key, "fallback_id": FALLBACK_SUBJECT_ID},
        )
    ).first()
    if row is None:
        row = (
            await db.execute(
                text(
                    "SELECT id, canonical_name FROM subjects "
                    "WHERE id <> :fallback_id "
                    "  AND ("
                    "    lower(replace(canonical_name, 'ё', 'е')) = :q_norm "
                    "    OR replace(lower(replace(canonical_name, 'ё', 'е')), '-', ' ') = :q_norm"
                    "  ) "
                    "ORDER BY id LIMIT 1"
                ),
                {"q_norm": norm_key, "fallback_id": FALLBACK_SUBJECT_ID},
            )
        ).first()
    if row is None:
        return None
    sid, cname = await _resolve_redirect_async(db, int(row[0]))
    if sid == FALLBACK_SUBJECT_ID:
        return None
    return sid, (cname or str(row[1] or ""))


def _pick_best_trgm_candidate(
    candidates: list[tuple[int, str, float, int]],
    sps_meta: dict[int, tuple[set[int], set[int]]],
    *,
    institute_id: int | None,
    target_sems: set[int],
) -> tuple[int, str] | None:
    if not candidates:
        return None
    best_score = -1.0
    best: tuple[int, str] | None = None
    for sid, cname, sim, prio in candidates:
        score = float(sim) + (float(prio) / 100_000.0)
        insts, sems = sps_meta.get(sid, (set(), set()))
        if target_sems and sems:
            if target_sems & sems:
                score += 0.15 if (1 in target_sems and 1 in sems) else 0.10
            else:
                score -= 0.08
        if institute_id is not None and int(institute_id) in insts:
            score += 0.08
        if score > best_score:
            best_score = score
            best = (sid, cname)
    return best


def _trgm_lookup_sync(
    conn: Connection,
    norm_key: str,
    *,
    institute_id: int | None,
    target_sems: set[int],
    threshold: float = TRGM_THRESHOLD,
) -> tuple[int, str] | None:
    if len(norm_key) < 3:
        return None
    try:
        with conn.begin_nested():
            conn.execute(
                text("SELECT set_config('pg_trgm.similarity_threshold', :thr, true)"),
                {"thr": f"{float(threshold):.3f}"},
            )
            rows = conn.execute(
                text(
                    "SELECT sa.subject_id, s.canonical_name, "
                    "       similarity(sa.alias_norm, :q_norm) AS sim, sa.priority "
                    "FROM subject_aliases sa "
                    "JOIN subjects s ON s.id = sa.subject_id "
                    "WHERE sa.alias_norm % :q_norm "
                    "  AND sa.subject_id <> :fallback_id "
                    "  AND similarity(sa.alias_norm, :q_norm) >= :thr "
                    "ORDER BY sim DESC, sa.priority DESC, sa.id ASC "
                    "LIMIT 10"
                ),
                {
                    "q_norm": norm_key,
                    "fallback_id": FALLBACK_SUBJECT_ID,
                    "thr": float(threshold),
                },
            ).all()
    except Exception:  # noqa: BLE001 — fallback без pg_trgm
        return None
    if not rows:
        return None
    cands = [(int(r[0]), str(r[1] or ""), float(r[2] or 0.0), int(r[3] or 0)) for r in rows]
    sps_meta: dict[int, tuple[set[int], set[int]]] = {}
    if institute_id is not None or target_sems:
        try:
            with conn.begin_nested():
                sps_rows = conn.execute(
                    text(
                        "SELECT sps.subject_id, sp.institute_id, sps.semesters "
                        "FROM study_program_subjects sps "
                        "JOIN study_programs sp ON sp.id = sps.program_id "
                        "WHERE sps.subject_id = ANY(:sids)"
                    ),
                    {"sids": [c[0] for c in cands]},
                ).all()
            for s_id, inst_id, sems in sps_rows:
                bucket = sps_meta.setdefault(int(s_id), (set(), set()))
                if inst_id is not None:
                    bucket[0].add(int(inst_id))
                if sems:
                    bucket[1].update(int(x) for x in sems)
        except Exception:  # noqa: BLE001
            sps_meta = {}
    picked = _pick_best_trgm_candidate(
        cands, sps_meta, institute_id=institute_id, target_sems=target_sems
    )
    if picked is None:
        return None
    sid, cname = _resolve_redirect_sync(conn, picked[0])
    return (sid, cname or picked[1]) if sid != FALLBACK_SUBJECT_ID else None


async def _trgm_lookup_async(
    db: AsyncSession,
    norm_key: str,
    *,
    institute_id: int | None,
    target_sems: set[int],
    threshold: float = TRGM_THRESHOLD,
) -> tuple[int, str] | None:
    if len(norm_key) < 3:
        return None
    try:
        async with db.begin_nested():
            await db.execute(
                text("SELECT set_config('pg_trgm.similarity_threshold', :thr, true)"),
                {"thr": f"{float(threshold):.3f}"},
            )
            rows = (
                await db.execute(
                    text(
                        "SELECT sa.subject_id, s.canonical_name, "
                        "       similarity(sa.alias_norm, :q_norm) AS sim, sa.priority "
                        "FROM subject_aliases sa "
                        "JOIN subjects s ON s.id = sa.subject_id "
                        "WHERE sa.alias_norm % :q_norm "
                        "  AND sa.subject_id <> :fallback_id "
                        "  AND similarity(sa.alias_norm, :q_norm) >= :thr "
                        "ORDER BY sim DESC, sa.priority DESC, sa.id ASC "
                        "LIMIT 10"
                    ),
                    {
                        "q_norm": norm_key,
                        "fallback_id": FALLBACK_SUBJECT_ID,
                        "thr": float(threshold),
                    },
                )
            ).all()
    except Exception:  # noqa: BLE001
        return None
    if not rows:
        return None
    cands = [(int(r[0]), str(r[1] or ""), float(r[2] or 0.0), int(r[3] or 0)) for r in rows]
    sps_meta: dict[int, tuple[set[int], set[int]]] = {}
    if institute_id is not None or target_sems:
        try:
            async with db.begin_nested():
                sps_rows = (
                    await db.execute(
                        text(
                            "SELECT sps.subject_id, sp.institute_id, sps.semesters "
                            "FROM study_program_subjects sps "
                            "JOIN study_programs sp ON sp.id = sps.program_id "
                            "WHERE sps.subject_id = ANY(:sids)"
                        ),
                        {"sids": [c[0] for c in cands]},
                    )
                ).all()
            for s_id, inst_id, sems in sps_rows:
                bucket = sps_meta.setdefault(int(s_id), (set(), set()))
                if inst_id is not None:
                    bucket[0].add(int(inst_id))
                if sems:
                    bucket[1].update(int(x) for x in sems)
        except Exception:  # noqa: BLE001
            sps_meta = {}
    picked = _pick_best_trgm_candidate(
        cands, sps_meta, institute_id=institute_id, target_sems=target_sems
    )
    if picked is None:
        return None
    sid, cname = await _resolve_redirect_async(db, picked[0])
    return (sid, cname or picked[1]) if sid != FALLBACK_SUBJECT_ID else None


def _record_unmapped_sync(
    conn: Connection,
    *,
    raw_name: str,
    norm_key: str,
    source_kind: str,
    sample_material_id: int | None,
) -> bool:
    if not norm_key or len(norm_key) < 2:
        return False
    suggested = _trgm_lookup_sync(
        conn, norm_key, institute_id=None, target_sems=set(), threshold=SUGGEST_TRGM_THRESHOLD
    )
    suggested_id = int(suggested[0]) if suggested else None
    try:
        with conn.begin_nested():
            conn.execute(
                text(
                    """
                    INSERT INTO unmapped_subject_candidates (
                        raw_name, norm_key, source_kind, sample_material_id,
                        occurrences, suggested_subject_id, status, created_at, updated_at
                    )
                    VALUES (
                        :raw_name, :norm_key, :source_kind, :sample_id,
                        1, :suggested_id, 'pending', now(), now()
                    )
                    ON CONFLICT (norm_key) DO UPDATE SET
                        occurrences = unmapped_subject_candidates.occurrences + 1,
                        sample_material_id = COALESCE(
                            unmapped_subject_candidates.sample_material_id,
                            EXCLUDED.sample_material_id
                        ),
                        suggested_subject_id = COALESCE(
                            unmapped_subject_candidates.suggested_subject_id,
                            EXCLUDED.suggested_subject_id
                        ),
                        updated_at = now()
                    """
                ),
                {
                    "raw_name": raw_name[:200],
                    "norm_key": norm_key[:200],
                    "source_kind": str(source_kind or "llm")[:32],
                    "sample_id": int(sample_material_id) if sample_material_id else None,
                    "suggested_id": suggested_id,
                },
            )
        return True
    except Exception as exc:  # noqa: BLE001 — не ломаем индексацию при mock-БД
        logger.debug("unmapped_subject_candidates upsert skipped: %s", exc)
        return False


async def _record_unmapped_async(
    db: AsyncSession,
    *,
    raw_name: str,
    norm_key: str,
    source_kind: str,
    sample_material_id: int | None,
) -> bool:
    if not norm_key or len(norm_key) < 2:
        return False
    suggested = await _trgm_lookup_async(
        db, norm_key, institute_id=None, target_sems=set(), threshold=SUGGEST_TRGM_THRESHOLD
    )
    suggested_id = int(suggested[0]) if suggested else None
    try:
        async with db.begin_nested():
            await db.execute(
                text(
                    """
                    INSERT INTO unmapped_subject_candidates (
                        raw_name, norm_key, source_kind, sample_material_id,
                        occurrences, suggested_subject_id, status, created_at, updated_at
                    )
                    VALUES (
                        :raw_name, :norm_key, :source_kind, :sample_id,
                        1, :suggested_id, 'pending', now(), now()
                    )
                    ON CONFLICT (norm_key) DO UPDATE SET
                        occurrences = unmapped_subject_candidates.occurrences + 1,
                        sample_material_id = COALESCE(
                            unmapped_subject_candidates.sample_material_id,
                            EXCLUDED.sample_material_id
                        ),
                        suggested_subject_id = COALESCE(
                            unmapped_subject_candidates.suggested_subject_id,
                            EXCLUDED.suggested_subject_id
                        ),
                        updated_at = now()
                    """
                ),
                {
                    "raw_name": raw_name[:200],
                    "norm_key": norm_key[:200],
                    "source_kind": str(source_kind or "api")[:32],
                    "sample_id": int(sample_material_id) if sample_material_id else None,
                    "suggested_id": suggested_id,
                },
            )
        return True
    except Exception as exc:  # noqa: BLE001
        logger.debug("unmapped_subject_candidates async upsert skipped: %s", exc)
        return False


class SubjectResolutionService:
    """Закрытый резолвер дисциплин МАИ (`sync` для worker + `async` для API)."""

    @staticmethod
    def resolve_sync(
        conn: Connection,
        raw_name: str | None,
        *,
        institute_id: int | None = None,
        semester: int | None = None,
        course: int | None = None,
        source_kind: str = "llm",
        sample_material_id: int | None = None,
        context_text: str = "",
        record_unmapped: bool = True,
    ) -> ResolvedSubject:
        raw = " ".join(str(raw_name or "").split()).strip()[:200]
        norm_key = normalize_alias_key(raw)
        if not norm_key or norm_key in _IGNORED_SUBJECT_KEYS or len(norm_key) < 2:
            return ResolvedSubject(None, "", "empty")

        # 1. Контекстный маппинг узких разделов (приоритет при 1-м курсе/физике).
        narrow_targets = resolve_narrow_section_targets(
            norm_key, semester=semester, course=course, context_text=context_text
        )
        for target_norm in narrow_targets:
            hit = _exact_lookup_sync(conn, target_norm)
            if hit is not None:
                return ResolvedSubject(hit[0], hit[1], "narrow_section")

        # 2. Точный поиск в `subject_aliases.alias_norm` и `subject_redirects`.
        hit = _exact_lookup_sync(conn, norm_key)
        if hit is not None:
            return ResolvedSubject(hit[0], hit[1], "exact_alias")

        # 2b. Резервный in-memory словарь `MAI_SLANG_SEED` (до прогрева/на урезанной БД).
        slang_target = _SLANG_ALIAS_TO_TARGET.get(norm_key)
        if slang_target:
            hit = _exact_lookup_sync(conn, slang_target)
            if hit is not None:
                return ResolvedSubject(hit[0], hit[1], "exact_alias")

        # 3. `pg_trgm >= 0.78` с учётом `study_program_subjects` (`institute_id`, `semester`).
        target_sems = _target_semesters(semester, course)
        hit = _trgm_lookup_sync(
            conn, norm_key, institute_id=institute_id, target_sems=target_sems
        )
        if hit is not None:
            return ResolvedSubject(hit[0], hit[1], "trgm")

        # 4. Промах -> subject_id=None + запись в unmapped_subject_candidates.
        recorded = (
            _record_unmapped_sync(
                conn,
                raw_name=raw,
                norm_key=norm_key,
                source_kind=source_kind,
                sample_material_id=sample_material_id,
            )
            if record_unmapped
            else False
        )
        return ResolvedSubject(None, "", "unmapped", candidate_recorded=recorded)

    @staticmethod
    async def resolve_async(
        db: AsyncSession,
        raw_name: str | None,
        *,
        institute_id: int | None = None,
        semester: int | None = None,
        course: int | None = None,
        source_kind: str = "api",
        sample_material_id: int | None = None,
        context_text: str = "",
        record_unmapped: bool = True,
    ) -> ResolvedSubject:
        raw = " ".join(str(raw_name or "").split()).strip()[:200]
        norm_key = normalize_alias_key(raw)
        if not norm_key or norm_key in _IGNORED_SUBJECT_KEYS or len(norm_key) < 2:
            return ResolvedSubject(None, "", "empty")

        narrow_targets = resolve_narrow_section_targets(
            norm_key, semester=semester, course=course, context_text=context_text
        )
        for target_norm in narrow_targets:
            hit = await _exact_lookup_async(db, target_norm)
            if hit is not None:
                return ResolvedSubject(hit[0], hit[1], "narrow_section")

        hit = await _exact_lookup_async(db, norm_key)
        if hit is not None:
            return ResolvedSubject(hit[0], hit[1], "exact_alias")

        slang_target = _SLANG_ALIAS_TO_TARGET.get(norm_key)
        if slang_target:
            hit = await _exact_lookup_async(db, slang_target)
            if hit is not None:
                return ResolvedSubject(hit[0], hit[1], "exact_alias")

        target_sems = _target_semesters(semester, course)
        hit = await _trgm_lookup_async(
            db, norm_key, institute_id=institute_id, target_sems=target_sems
        )
        if hit is not None:
            return ResolvedSubject(hit[0], hit[1], "trgm")

        recorded = (
            await _record_unmapped_async(
                db,
                raw_name=raw,
                norm_key=norm_key,
                source_kind=source_kind,
                sample_material_id=sample_material_id,
            )
            if record_unmapped
            else False
        )
        return ResolvedSubject(None, "", "unmapped", candidate_recorded=recorded)


__all__ = [
    "FALLBACK_SUBJECT_ID",
    "ResolvedSubject",
    "SUGGEST_TRGM_THRESHOLD",
    "SubjectResolutionService",
    "TRGM_THRESHOLD",
    "resolve_narrow_section_targets",
]
