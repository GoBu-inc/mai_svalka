"""Репозиторий реестра `takedown_hashes` (Трек B.4).

Чистый слой доступа к PostgreSQL (без MinIO, Pillow, ML и HTTP).
"""
from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from sqlalchemy import delete, select, text, update
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import AsyncSession

from ..models import Material, MaterialFile, UserReport
from ..services.applicability_service import (
    acquire_material_lock_async,
    clear_material_applicability_async,
)
from ..services.like_utils import escape_like
from ..services.outbox import stage_delete_minio_object

_ROW_COLS = (
    "id, sha256, dhash, reason, source_report_id, source_material_id, "
    "original_filename, added_by, created_at"
)

_FIND_BY_SHA256_SQL = text(
    "SELECT id, sha256, dhash, reason FROM takedown_hashes "
    "WHERE sha256 = ANY(CAST(:hashes AS text[])) "
    "ORDER BY id ASC LIMIT 1"
)

_LIST_DHASH_CANDIDATES_SQL = text(
    "SELECT id, dhash, reason FROM takedown_hashes "
    "WHERE dhash IS NOT NULL ORDER BY id ASC LIMIT :lim"
)

_UPSERT_BY_SHA256_SQL = text(
    f"""
    INSERT INTO takedown_hashes (
        sha256, dhash, reason, source_report_id, source_material_id,
        original_filename, added_by
    )
    VALUES (
        :sha256, :dhash, :reason, :source_report_id, :source_material_id,
        :original_filename, :added_by
    )
    ON CONFLICT (sha256) WHERE sha256 IS NOT NULL
    DO UPDATE SET
        dhash = COALESCE(takedown_hashes.dhash, EXCLUDED.dhash),
        reason = EXCLUDED.reason,
        source_report_id = COALESCE(takedown_hashes.source_report_id, EXCLUDED.source_report_id),
        source_material_id = COALESCE(takedown_hashes.source_material_id, EXCLUDED.source_material_id),
        original_filename = COALESCE(takedown_hashes.original_filename, EXCLUDED.original_filename)
    RETURNING {_ROW_COLS}, (xmax = 0) AS created
    """
)

_UPSERT_BY_DHASH_ONLY_SQL = text(
    f"""
    INSERT INTO takedown_hashes (
        sha256, dhash, reason, source_report_id, source_material_id,
        original_filename, added_by
    )
    VALUES (
        NULL, :dhash, :reason, :source_report_id, :source_material_id,
        :original_filename, :added_by
    )
    ON CONFLICT (dhash) WHERE sha256 IS NULL AND dhash IS NOT NULL
    DO UPDATE SET
        reason = EXCLUDED.reason,
        source_report_id = COALESCE(takedown_hashes.source_report_id, EXCLUDED.source_report_id),
        source_material_id = COALESCE(takedown_hashes.source_material_id, EXCLUDED.source_material_id),
        original_filename = COALESCE(takedown_hashes.original_filename, EXCLUDED.original_filename)
    RETURNING {_ROW_COLS}, (xmax = 0) AS created
    """
)


def _row_to_dict(row: Any) -> dict[str, Any]:
    return {
        "id": int(row["id"]),
        "sha256": row["sha256"],
        "dhash": row["dhash"],
        "reason": str(row["reason"]),
        "source_report_id": int(row["source_report_id"]) if row["source_report_id"] is not None else None,
        "source_material_id": int(row["source_material_id"]) if row["source_material_id"] is not None else None,
        "original_filename": row["original_filename"],
        "added_by": str(row["added_by"]),
        "created_at": row["created_at"],
    }


async def find_by_sha256_async(
    db: AsyncSession, sha256_values: Sequence[str]
) -> dict[str, Any] | None:
    vals = [str(v) for v in sha256_values if v]
    if not vals:
        return None
    row = (await db.execute(_FIND_BY_SHA256_SQL, {"hashes": vals})).mappings().first()
    return dict(row) if row is not None else None


def find_by_sha256_sync(
    conn: Connection, sha256_values: Sequence[str]
) -> dict[str, Any] | None:
    vals = [str(v) for v in sha256_values if v]
    if not vals:
        return None
    row = conn.execute(_FIND_BY_SHA256_SQL, {"hashes": vals}).mappings().first()
    return dict(row) if row is not None else None


async def list_dhash_candidates_async(
    db: AsyncSession, *, limit: int = 50000
) -> list[tuple[int, str, str]]:
    rows = (
        await db.execute(_LIST_DHASH_CANDIDATES_SQL, {"lim": max(1, int(limit))})
    ).all()
    return [(int(r[0]), str(r[1]), str(r[2])) for r in rows]


def list_dhash_candidates_sync(
    conn: Connection, *, limit: int = 50000
) -> list[tuple[int, str, str]]:
    rows = conn.execute(_LIST_DHASH_CANDIDATES_SQL, {"lim": max(1, int(limit))}).all()
    return [(int(r[0]), str(r[1]), str(r[2])) for r in rows]


async def upsert_takedown_hash_async(
    db: AsyncSession,
    *,
    sha256: str | None,
    dhash: str | None,
    reason: str,
    source_report_id: int | None = None,
    source_material_id: int | None = None,
    original_filename: str | None = None,
    added_by: str = "admin",
) -> tuple[dict[str, Any], bool]:
    params = {
        "sha256": sha256,
        "dhash": dhash,
        "reason": reason,
        "source_report_id": source_report_id,
        "source_material_id": source_material_id,
        "original_filename": original_filename,
        "added_by": added_by,
    }
    stmt = _UPSERT_BY_SHA256_SQL if sha256 is not None else _UPSERT_BY_DHASH_ONLY_SQL
    row = (await db.execute(stmt, params)).mappings().one()
    return _row_to_dict(row), bool(row["created"])


async def list_takedown_hashes_async(
    db: AsyncSession,
    *,
    q: str | None = None,
    limit: int = 50,
    offset: int = 0,
) -> tuple[list[dict[str, Any]], int]:
    where_sql = ""
    params: dict[str, Any] = {"lim": int(limit), "off": int(offset)}
    needle = str(q or "").strip()
    if needle:
        pattern = f"%{escape_like(needle)}%"
        where_sql = (
            "WHERE (COALESCE(sha256, '') ILIKE :pat ESCAPE '\\' "
            "   OR COALESCE(dhash, '') ILIKE :pat ESCAPE '\\' "
            "   OR reason ILIKE :pat ESCAPE '\\' "
            "   OR COALESCE(original_filename, '') ILIKE :pat ESCAPE '\\' "
            "   OR added_by ILIKE :pat ESCAPE '\\')"
        )
        params["pat"] = pattern

    total = int(
        (
            await db.execute(
                text(f"SELECT count(*) FROM takedown_hashes {where_sql}"),
                params,
            )
        ).scalar_one()
    )
    rows = (
        await db.execute(
            text(
                f"SELECT {_ROW_COLS} FROM takedown_hashes {where_sql} "
                "ORDER BY created_at DESC, id DESC LIMIT :lim OFFSET :off"
            ),
            params,
        )
    ).mappings().all()
    return [_row_to_dict(r) for r in rows], total


async def get_by_id_async(db: AsyncSession, takedown_id: int) -> dict[str, Any] | None:
    row = (
        await db.execute(
            text(f"SELECT {_ROW_COLS} FROM takedown_hashes WHERE id = :tid"),
            {"tid": int(takedown_id)},
        )
    ).mappings().first()
    return _row_to_dict(row) if row is not None else None


async def delete_by_id_async(db: AsyncSession, takedown_id: int) -> bool:
    result = await db.execute(
        text("DELETE FROM takedown_hashes WHERE id = :tid RETURNING id"),
        {"tid": int(takedown_id)},
    )
    return result.scalar_one_or_none() is not None


async def report_exists_async(db: AsyncSession, report_id: int) -> bool:
    row = (
        await db.execute(
            select(UserReport.id).where(UserReport.id == int(report_id)).limit(1)
        )
    ).scalar_one_or_none()
    return row is not None


async def get_material_snapshot_async(
    db: AsyncSession, material_id: int
) -> tuple[dict[str, Any] | None, list[dict[str, Any]], str | None]:
    """Возвращает отвязанные от ORM словари материала/файлов (безопасно после rollback)."""
    mid = int(material_id)
    mat_row = (
        await db.execute(
            text("SELECT id, moderation_status FROM materials WHERE id = :mid"),
            {"mid": mid},
        )
    ).mappings().first()
    if mat_row is None:
        return None, [], None
    file_rows = (
        await db.execute(
            text(
                "SELECT id, material_id, filename, storage_key, raw_storage_key, "
                "legacy_storage_key, size, mime_type, file_hash, original_sha256, preview_pages "
                "FROM material_files WHERE material_id = :mid ORDER BY id ASC"
            ),
            {"mid": mid},
        )
    ).mappings().all()
    phash = (
        await db.execute(
            text("SELECT phash FROM material_phashes WHERE material_id = :mid"),
            {"mid": mid},
        )
    ).scalar_one_or_none()
    return (
        {"id": int(mat_row["id"]), "moderation_status": str(mat_row["moderation_status"] or "approved")},
        [dict(r) for r in file_rows],
        (str(phash).strip().lower() if phash else None),
    )


async def apply_material_takedown_db_async(
    db: AsyncSession,
    *,
    material_id: int,
    reason: str,
    all_minio_keys: Sequence[str],
    outbox_reason: str = "material_takedown",
) -> int:
    """Скрывает материал (`rejected`), чистит файлы/чанки/dHash и ставит удаление MinIO в Outbox."""
    mid = int(material_id)
    await acquire_material_lock_async(db, mid)
    has_file_phashes = False
    try:
        from ..services.ugc_dedup import has_file_phashes_table_async

        has_file_phashes = await has_file_phashes_table_async()
    except Exception:  # noqa: BLE001
        has_file_phashes = False
    if has_file_phashes:
        await db.execute(
            text("DELETE FROM material_file_phashes WHERE material_id = :mid"),
            {"mid": mid},
        )
    await db.execute(delete(MaterialFile).where(MaterialFile.material_id == mid))
    await db.execute(
        text("DELETE FROM document_chunks WHERE material_id = :mid"),
        {"mid": mid},
    )
    await db.execute(
        text("DELETE FROM material_phashes WHERE material_id = :mid"),
        {"mid": mid},
    )
    enqueued = 0
    for key in all_minio_keys:
        clean_key = str(key or "").strip()
        if not clean_key:
            continue
        await stage_delete_minio_object(
            db,
            storage_key=clean_key,
            material_id=mid,
            reason=outbox_reason,
        )
        enqueued += 1
    await db.execute(
        update(Material)
        .where(Material.id == mid)
        .values(
            moderation_status="rejected",
            moderation_note=f"takedown: {reason}"[:500],
            moderated_at=text("now()"),
            chunk_count=0,
            files_count=0,
            is_folder=False,
            centroid_embedding=None,
            indexing_notice_code=None,
            content_text=None,
            vision_summary=None,
            vision_meta=None,
        )
    )
    await clear_material_applicability_async(db, mid, clear_centroid=True)
    return enqueued


async def commit_tx(db: AsyncSession) -> None:
    await db.commit()


async def rollback_readonly_tx(db: AsyncSession) -> None:
    if db.in_transaction():
        await db.rollback()


__all__ = [
    "apply_material_takedown_db_async",
    "commit_tx",
    "delete_by_id_async",
    "find_by_sha256_async",
    "find_by_sha256_sync",
    "get_by_id_async",
    "get_material_snapshot_async",
    "list_dhash_candidates_async",
    "list_dhash_candidates_sync",
    "list_takedown_hashes_async",
    "report_exists_async",
    "rollback_readonly_tx",
    "upsert_takedown_hash_async",
]
