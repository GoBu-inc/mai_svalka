"""Репозиторий SQL-операций для `materials.centroid_embedding`, `material_applicability` и `subject_teachers`."""
from __future__ import annotations

from typing import Any, Sequence

from sqlalchemy import text
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import AsyncSession

SQL_ADVISORY_LOCK = text("SELECT pg_advisory_xact_lock(:lock_id)")

SQL_FETCH_MATERIAL = text(
    """
    SELECT m.id, m.moderation_status, m.subject_id, m.course, m.semester,
           m.origin_institute_id, m.origin_department_id, m.origin_teacher_id,
           m.teacher_id, m.centroid_embedding::text AS cent_txt,
           COALESCE(s.scope_kind, 'unknown') AS scope_kind
    FROM materials m
    LEFT JOIN subjects s ON s.id = m.subject_id
    WHERE m.id = :mid
    """
)

SQL_FETCH_CHUNK_EMBEDDINGS = text(
    """
    SELECT embedding::text
    FROM document_chunks
    WHERE material_id = :mid AND embedding IS NOT NULL
    """
)

SQL_CLEAR_CENTROID = text(
    """
    UPDATE materials
    SET centroid_embedding = NULL
    WHERE id = :mid AND centroid_embedding IS NOT NULL
    """
)

SQL_UPDATE_CENTROID = text(
    """
    UPDATE materials
    SET centroid_embedding = CAST(:emb AS halfvec(1024))
    WHERE id = :mid
      AND centroid_embedding IS DISTINCT FROM CAST(:emb AS halfvec(1024))
    RETURNING centroid_embedding::text
    """
)

SQL_CAST_HALFVEC = text("SELECT CAST(:emb AS halfvec(1024))::text")

SQL_DELETE_ALL_APPLICABILITY = text(
    "DELETE FROM material_applicability WHERE material_id = :mid"
)

SQL_FETCH_EXISTING_AUTO_ROWS = text(
    """
    SELECT id, scope_type, institute_id, department_id, program_id, group_id,
           match_kind, relevance_score, source
    FROM material_applicability
    WHERE material_id = :mid
    """
)

SQL_DELETE_BY_IDS = text(
    "DELETE FROM material_applicability WHERE id = ANY(:ids)"
)

SQL_UPSERT_APPLICABILITY = text(
    """
    INSERT INTO material_applicability (
        material_id, scope_type, institute_id, department_id,
        program_id, group_id, match_kind, relevance_score, source, computed_at
    )
    VALUES (
        :material_id, :scope_type, :institute_id, :department_id,
        :program_id, :group_id, :match_kind, :relevance_score, :source, now()
    )
    ON CONFLICT (material_id, scope_type, institute_id, department_id, program_id, group_id, match_kind)
    DO UPDATE SET
        relevance_score = EXCLUDED.relevance_score,
        source = EXCLUDED.source,
        computed_at = now()
    WHERE material_applicability.source <> 'manual_admin'
    """
)

SQL_FETCH_TEACHER_BINDINGS = text(
    """
    SELECT gst.group_id, sg.institute_id
    FROM group_subject_teachers gst
    JOIN study_groups sg ON sg.id = gst.group_id
    WHERE gst.teacher_id = :tid AND gst.subject_id = :sid
    """
)

SQL_FETCH_SPS_FOR_SUBJECT = text(
    """
    SELECT sps.program_id, sp.institute_id, sps.annotation_embedding::text AS emb_txt,
           sps.semesters
    FROM study_program_subjects sps
    JOIN study_programs sp ON sp.id = sps.program_id
    WHERE sps.subject_id = :sid
    """
)

SQL_FETCH_GST_INSTS_FOR_SUBJECT = text(
    """
    SELECT DISTINCT sg.institute_id
    FROM group_subject_teachers gst
    JOIN study_groups sg ON sg.id = gst.group_id
    WHERE gst.subject_id = :sid AND sg.institute_id IS NOT NULL
    """
)

SQL_UPSERT_SUBJECT_TEACHER = text(
    """
    INSERT INTO subject_teachers (subject_id, teacher_id)
    VALUES (:sid, :tid)
    ON CONFLICT DO NOTHING
    """
)

SQL_FIND_MISSING_APPROVED = text(
    """
    SELECT m.id
    FROM materials m
    LEFT JOIN subjects s ON s.id = m.subject_id
    WHERE m.moderation_status = 'approved'
      AND (
          (
              m.centroid_embedding IS NULL
              AND EXISTS (
                  SELECT 1 FROM document_chunks dc
                  WHERE dc.material_id = m.id AND dc.embedding IS NOT NULL
              )
          )
          OR (
              m.centroid_embedding IS NOT NULL
              AND NOT EXISTS (
                  SELECT 1 FROM document_chunks dc
                  WHERE dc.material_id = m.id AND dc.embedding IS NOT NULL
              )
          )
          OR (
              (
                  m.subject_id IS NULL
                  OR m.subject_id = 24
                  OR COALESCE(s.scope_kind, 'unknown') IN ('narrow_dept', 'unknown')
              )
              AND EXISTS (
                  SELECT 1 FROM material_applicability ma
                  WHERE ma.material_id = m.id
                    AND ma.match_kind IN ('cross_institute_similar', 'general_mai')
              )
          )
          OR (
              m.origin_institute_id IS NOT NULL
              AND NOT EXISTS (
                  SELECT 1 FROM material_applicability ma
                  WHERE ma.material_id = m.id
                    AND ma.scope_type = 'institute'
                    AND ma.institute_id = m.origin_institute_id
                    AND ma.match_kind = 'same_program'
              )
          )
          OR (
              m.origin_department_id IS NOT NULL
              AND NOT EXISTS (
                  SELECT 1 FROM material_applicability ma
                  WHERE ma.material_id = m.id
                    AND ma.scope_type = 'department'
                    AND ma.department_id = m.origin_department_id
                    AND ma.match_kind = 'same_department'
              )
          )
          OR (
              m.origin_teacher_id IS NOT NULL
              AND m.subject_id IS NOT NULL
              AND EXISTS (
                  SELECT 1 FROM group_subject_teachers gst
                  WHERE gst.teacher_id = m.origin_teacher_id
                    AND gst.subject_id = m.subject_id
                    AND NOT EXISTS (
                        SELECT 1 FROM material_applicability ma
                        WHERE ma.material_id = m.id
                          AND ma.scope_type = 'group'
                          AND ma.group_id = gst.group_id
                          AND ma.match_kind = 'exact_teacher'
                    )
              )
          )
          OR (
              m.subject_id IS NOT NULL
              AND m.subject_id <> 24
              AND s.scope_kind = 'university_core'
              AND NOT EXISTS (
                  SELECT 1 FROM material_applicability ma
                  WHERE ma.material_id = m.id
                    AND ma.match_kind IN ('cross_institute_similar', 'general_mai')
              )
              AND (
                  EXISTS (
                      SELECT 1
                      FROM group_subject_teachers gst
                      JOIN study_groups sg ON sg.id = gst.group_id
                      WHERE gst.subject_id = m.subject_id
                        AND sg.institute_id IS NOT NULL
                        AND sg.institute_id IS DISTINCT FROM m.origin_institute_id
                  )
                  OR EXISTS (
                      SELECT 1
                      FROM study_program_subjects sps
                      JOIN study_programs sp ON sp.id = sps.program_id
                      WHERE sps.subject_id = m.subject_id
                        AND sp.institute_id IS NOT NULL
                        AND sp.institute_id IS DISTINCT FROM m.origin_institute_id
                  )
              )
          )
          OR (
              m.subject_id IS NOT NULL
              AND m.subject_id <> 24
              AND s.scope_kind = 'multi_institute'
              AND m.centroid_embedding IS NOT NULL
              AND NOT EXISTS (
                  SELECT 1 FROM material_applicability ma
                  WHERE ma.material_id = m.id
                    AND ma.match_kind = 'cross_institute_similar'
              )
              AND EXISTS (
                  SELECT 1
                  FROM study_program_subjects sps
                  JOIN study_programs sp ON sp.id = sps.program_id
                  WHERE sps.subject_id = m.subject_id
                    AND sps.annotation_embedding IS NOT NULL
                    AND (
                        (1.0 - (sps.annotation_embedding <=> m.centroid_embedding)) >= 0.6205
                        OR (
                            sp.institute_id IS NOT NULL
                            AND sp.institute_id IS DISTINCT FROM m.origin_institute_id
                            AND (1.0 - (sps.annotation_embedding <=> m.centroid_embedding)) >= 0.5805
                        )
                    )
              )
          )
          OR (
              m.subject_id IS NOT NULL
              AND COALESCE(m.origin_teacher_id, m.teacher_id) IS NOT NULL
              AND NOT EXISTS (
                  SELECT 1 FROM subject_teachers st
                  WHERE st.subject_id = m.subject_id
                    AND st.teacher_id = COALESCE(m.origin_teacher_id, m.teacher_id)
              )
          )
      )
    ORDER BY m.id
    LIMIT :lim
    """
)

SQL_FIND_STALE_NON_APPROVED = text(
    """
    SELECT DISTINCT ma.material_id
    FROM material_applicability ma
    JOIN materials m ON m.id = ma.material_id
    WHERE m.moderation_status <> 'approved'
    ORDER BY ma.material_id
    LIMIT :lim
    """
)

SQL_COUNT_APPLICABILITY = text(
    "SELECT count(*) FROM material_applicability WHERE material_id = :mid"
)

SQL_HAS_CENTROID = text(
    "SELECT centroid_embedding IS NOT NULL FROM materials WHERE id = :mid"
)


# ---------------------------------------------------------------------------
# Sync helpers
# ---------------------------------------------------------------------------

def acquire_lock_sync(conn: Connection, material_id: int) -> None:
    conn.execute(SQL_ADVISORY_LOCK, {"lock_id": int(material_id)})


def fetch_material_sync(conn: Connection, material_id: int) -> dict[str, Any] | None:
    row = conn.execute(SQL_FETCH_MATERIAL, {"mid": int(material_id)}).mappings().first()
    return dict(row) if row is not None else None


def fetch_chunk_embeddings_sync(conn: Connection, material_id: int) -> list[str]:
    rows = conn.execute(SQL_FETCH_CHUNK_EMBEDDINGS, {"mid": int(material_id)}).all()
    return [str(r[0]) for r in rows if r and r[0] is not None]


def clear_centroid_sync(conn: Connection, material_id: int) -> bool:
    res = conn.execute(SQL_CLEAR_CENTROID, {"mid": int(material_id)})
    return int(getattr(res, "rowcount", 0) or 0) > 0


def update_centroid_sync(conn: Connection, material_id: int, emb_literal: str) -> str | None:
    row = conn.execute(
        SQL_UPDATE_CENTROID, {"mid": int(material_id), "emb": emb_literal}
    ).first()
    return str(row[0]) if row is not None and row[0] is not None else None


def cast_halfvec_sync(conn: Connection, emb_literal: str) -> str:
    return str(conn.execute(SQL_CAST_HALFVEC, {"emb": emb_literal}).scalar_one())


def delete_all_applicability_sync(conn: Connection, material_id: int) -> int:
    res = conn.execute(SQL_DELETE_ALL_APPLICABILITY, {"mid": int(material_id)})
    return int(getattr(res, "rowcount", 0) or 0)


def fetch_existing_auto_rows_sync(conn: Connection, material_id: int) -> list[dict[str, Any]]:
    rows = conn.execute(SQL_FETCH_EXISTING_AUTO_ROWS, {"mid": int(material_id)}).mappings().all()
    return [dict(r) for r in rows]


def apply_applicability_diff_sync(
    conn: Connection,
    ids_to_delete: Sequence[int],
    to_upsert: Sequence[dict[str, Any]],
) -> tuple[int, int]:
    deleted = 0
    if ids_to_delete:
        res = conn.execute(SQL_DELETE_BY_IDS, {"ids": list(ids_to_delete)})
        rc = getattr(res, "rowcount", None)
        deleted = int(rc) if (rc is not None and int(rc) >= 0) else len(ids_to_delete)
    written = 0
    if to_upsert:
        conn.execute(SQL_UPSERT_APPLICABILITY, list(to_upsert))
        written = len(to_upsert)
    return written, deleted


def fetch_subject_context_raw_sync(
    conn: Connection,
    *,
    subject_id: int | None,
    scope_kind: str,
    origin_teacher_id: int | None,
    allow_cross: bool,
) -> tuple[Sequence[Any], Sequence[Any], Sequence[Any]]:
    teacher_rows: Sequence[Any] = ()
    sps_rows: Sequence[Any] = ()
    gst_inst_rows: Sequence[Any] = ()
    if origin_teacher_id is not None and subject_id is not None:
        teacher_rows = conn.execute(
            SQL_FETCH_TEACHER_BINDINGS,
            {"tid": int(origin_teacher_id), "sid": int(subject_id)},
        ).all()
    if allow_cross and subject_id is not None:
        sps_rows = conn.execute(
            SQL_FETCH_SPS_FOR_SUBJECT, {"sid": int(subject_id)}
        ).all()
        if str(scope_kind) == "university_core":
            gst_inst_rows = conn.execute(
                SQL_FETCH_GST_INSTS_FOR_SUBJECT, {"sid": int(subject_id)}
            ).all()
    return teacher_rows, sps_rows, gst_inst_rows


def upsert_subject_teacher_sync(conn: Connection, subject_id: int, teacher_id: int) -> bool:
    res = conn.execute(
        SQL_UPSERT_SUBJECT_TEACHER, {"sid": int(subject_id), "tid": int(teacher_id)}
    )
    return int(getattr(res, "rowcount", 0) or 0) > 0


def find_missing_and_stale_sync(conn: Connection, limit: int) -> tuple[list[int], list[int]]:
    missing = [
        int(r[0]) for r in conn.execute(SQL_FIND_MISSING_APPROVED, {"lim": int(limit)}).all()
    ]
    stale = [
        int(r[0]) for r in conn.execute(SQL_FIND_STALE_NON_APPROVED, {"lim": int(limit)}).all()
    ]
    return missing, stale


def count_applicability_sync(conn: Connection, material_id: int) -> int:
    return int(conn.execute(SQL_COUNT_APPLICABILITY, {"mid": int(material_id)}).scalar_one() or 0)


def has_centroid_sync(conn: Connection, material_id: int) -> bool:
    return bool(conn.execute(SQL_HAS_CENTROID, {"mid": int(material_id)}).scalar_one())


# ---------------------------------------------------------------------------
# Async helpers
# ---------------------------------------------------------------------------

async def acquire_lock_async(db: AsyncSession, material_id: int) -> None:
    await db.execute(SQL_ADVISORY_LOCK, {"lock_id": int(material_id)})


async def fetch_material_async(db: AsyncSession, material_id: int) -> dict[str, Any] | None:
    row = (await db.execute(SQL_FETCH_MATERIAL, {"mid": int(material_id)})).mappings().first()
    return dict(row) if row is not None else None


async def fetch_chunk_embeddings_async(db: AsyncSession, material_id: int) -> list[str]:
    rows = (await db.execute(SQL_FETCH_CHUNK_EMBEDDINGS, {"mid": int(material_id)})).all()
    return [str(r[0]) for r in rows if r and r[0] is not None]


async def clear_centroid_async(db: AsyncSession, material_id: int) -> bool:
    res = await db.execute(SQL_CLEAR_CENTROID, {"mid": int(material_id)})
    return int(getattr(res, "rowcount", 0) or 0) > 0


async def update_centroid_async(
    db: AsyncSession, material_id: int, emb_literal: str
) -> str | None:
    row = (
        await db.execute(SQL_UPDATE_CENTROID, {"mid": int(material_id), "emb": emb_literal})
    ).first()
    return str(row[0]) if row is not None and row[0] is not None else None


async def cast_halfvec_async(db: AsyncSession, emb_literal: str) -> str:
    return str((await db.execute(SQL_CAST_HALFVEC, {"emb": emb_literal})).scalar_one())


async def delete_all_applicability_async(db: AsyncSession, material_id: int) -> int:
    res = await db.execute(SQL_DELETE_ALL_APPLICABILITY, {"mid": int(material_id)})
    return int(getattr(res, "rowcount", 0) or 0)


async def fetch_existing_auto_rows_async(
    db: AsyncSession, material_id: int
) -> list[dict[str, Any]]:
    rows = (
        await db.execute(SQL_FETCH_EXISTING_AUTO_ROWS, {"mid": int(material_id)})
    ).mappings().all()
    return [dict(r) for r in rows]


async def apply_applicability_diff_async(
    db: AsyncSession,
    ids_to_delete: Sequence[int],
    to_upsert: Sequence[dict[str, Any]],
) -> tuple[int, int]:
    deleted = 0
    if ids_to_delete:
        res = await db.execute(SQL_DELETE_BY_IDS, {"ids": list(ids_to_delete)})
        rc = getattr(res, "rowcount", None)
        deleted = int(rc) if (rc is not None and int(rc) >= 0) else len(ids_to_delete)
    written = 0
    if to_upsert:
        await db.execute(SQL_UPSERT_APPLICABILITY, list(to_upsert))
        written = len(to_upsert)
    return written, deleted


async def fetch_subject_context_raw_async(
    db: AsyncSession,
    *,
    subject_id: int | None,
    scope_kind: str,
    origin_teacher_id: int | None,
    allow_cross: bool,
) -> tuple[Sequence[Any], Sequence[Any], Sequence[Any]]:
    teacher_rows: Sequence[Any] = ()
    sps_rows: Sequence[Any] = ()
    gst_inst_rows: Sequence[Any] = ()
    if origin_teacher_id is not None and subject_id is not None:
        teacher_rows = (
            await db.execute(
                SQL_FETCH_TEACHER_BINDINGS,
                {"tid": int(origin_teacher_id), "sid": int(subject_id)},
            )
        ).all()
    if allow_cross and subject_id is not None:
        sps_rows = (
            await db.execute(SQL_FETCH_SPS_FOR_SUBJECT, {"sid": int(subject_id)})
        ).all()
        if str(scope_kind) == "university_core":
            gst_inst_rows = (
                await db.execute(
                    SQL_FETCH_GST_INSTS_FOR_SUBJECT, {"sid": int(subject_id)}
                )
            ).all()
    return teacher_rows, sps_rows, gst_inst_rows


async def upsert_subject_teacher_async(
    db: AsyncSession, subject_id: int, teacher_id: int
) -> bool:
    res = await db.execute(
        SQL_UPSERT_SUBJECT_TEACHER, {"sid": int(subject_id), "tid": int(teacher_id)}
    )
    return int(getattr(res, "rowcount", 0) or 0) > 0


async def find_missing_and_stale_async(db: AsyncSession, limit: int) -> tuple[list[int], list[int]]:
    missing = [
        int(r[0])
        for r in (await db.execute(SQL_FIND_MISSING_APPROVED, {"lim": int(limit)})).all()
    ]
    stale = [
        int(r[0])
        for r in (await db.execute(SQL_FIND_STALE_NON_APPROVED, {"lim": int(limit)})).all()
    ]
    return missing, stale


async def count_applicability_async(db: AsyncSession, material_id: int) -> int:
    return int((await db.execute(SQL_COUNT_APPLICABILITY, {"mid": int(material_id)})).scalar_one() or 0)
