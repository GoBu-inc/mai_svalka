"""Репозиторий карточек-папок вариантов и батчевых файловых метаданных каталога (M3 / §3.4)."""
from __future__ import annotations

import logging
from typing import Any, Sequence

from sqlalchemy import text
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import AsyncSession

from ..services.downloads import _resolve_ext
from .variant_folder_merge_ops import (
    _inject_variant_into_chunk,
    _prepare_src_chunks_for_merge_sync,
    _refresh_target_content_and_tsv_sync,
    _stage_merged_raw_cleanup_sync,
    build_series_title,
    execute_merge_in_tx_sync,
)

logger = logging.getLogger(__name__)

_EXT_TO_CODE_LANG: dict[str, str] = {
    "py": "python",
    "cpp": "cpp",
    "hpp": "cpp",
    "hh": "cpp",
    "cc": "cpp",
    "c": "c",
    "h": "c",
    "java": "java",
    "rs": "rust",
    "ts": "typescript",
    "tsx": "typescript",
    "js": "javascript",
    "jsx": "javascript",
    "go": "go",
    "sql": "sql",
    "m": "matlab",
    "kt": "kotlin",
    "cs": "csharp",
    "sh": "bash",
}

_FILE_PHASHES_EXISTS_BY_URL: dict[str, bool] = {}


def clear_file_phashes_schema_cache() -> None:
    """Сбрасывает кэш проверки наличия `material_file_phashes` (тесты / пост-M4)."""
    _FILE_PHASHES_EXISTS_BY_URL.clear()


def has_file_phashes_table_sync(engine: Any) -> bool:
    """Pre-tx проверка существования `public.material_file_phashes` на отдельном connect()."""
    url_key = str(getattr(engine, "url", "") or "")
    if url_key and url_key in _FILE_PHASHES_EXISTS_BY_URL:
        return _FILE_PHASHES_EXISTS_BY_URL[url_key]
    exists = False
    query_ok = False
    try:
        ctx = engine.connect() if hasattr(engine, "connect") else engine.begin()
        with ctx as conn:
            res = conn.execute(text("SELECT to_regclass('public.material_file_phashes')")).first()
            if res is not None:
                exists = res[0] is not None
                query_ok = True
    except Exception:  # noqa: BLE001
        exists = False
    if url_key and query_ok:
        _FILE_PHASHES_EXISTS_BY_URL[url_key] = exists
    return exists


async def get_list_file_meta(
    db: AsyncSession, material_ids: Sequence[int]
) -> dict[int, dict[str, Any]]:
    """Батчевый запрос файловых метаданных для списков каталога/поиска (без lazy `m.files`)."""
    clean_ids = sorted({int(mid) for mid in material_ids if mid is not None and int(mid) > 0})
    if not clean_ids:
        return {}

    rows = (
        await db.execute(
            text(
                "SELECT material_id, filename, original_ext, mime_type, code_language, sort_order, id "
                "FROM material_files "
                "WHERE material_id = ANY(:ids) "
                "ORDER BY material_id ASC, sort_order ASC, id ASC"
            ),
            {"ids": clean_ids},
        )
    ).mappings().all()

    grouped: dict[int, list[dict[str, Any]]] = {}
    for row in rows:
        mid = int(row["material_id"])
        grouped.setdefault(mid, []).append(dict(row))

    result: dict[int, dict[str, Any]] = {}
    for mid, items in grouped.items():
        primary_ext: str | None = None
        code_lang: str | None = None
        badges: list[str] = []
        seen_badges: set[str] = set()
        for item in items:
            ext = _resolve_ext(item)
            if primary_ext is None and ext and ext != "bin":
                primary_ext = ext
            if not code_lang:
                raw_lang = str(item.get("code_language") or "").strip().lower()
                if raw_lang and raw_lang != "other":
                    code_lang = raw_lang
                elif ext in _EXT_TO_CODE_LANG:
                    code_lang = _EXT_TO_CODE_LANG[ext]
            if ext and ext != "bin":
                badge = ext.upper()
                if badge not in seen_badges and len(badges) < 5:
                    seen_badges.add(badge)
                    badges.append(badge)
        result[mid] = {
            "files_count": len(items),
            "primary_ext": primary_ext,
            "code_language": code_lang,
            "format_badges": badges,
        }
    return result


def acquire_series_lock_sync(conn: Connection, series_key: str) -> None:
    """Берёт транзакционный lock по `(2, hashtext(series_key))` (уровень 1 иерархии блокировок)."""
    conn.execute(text("SELECT pg_advisory_xact_lock(2, hashtext(:sk))"), {"sk": str(series_key)})


def acquire_material_pair_locks_sync(conn: Connection, id_a: int, id_b: int) -> None:
    """Берёт блокировки в каноническом порядке `min(id) -> max(id)` (защита от AB-BA deadlock)."""
    low_id = min(int(id_a), int(id_b))
    high_id = max(int(id_a), int(id_b))
    conn.execute(text("SELECT pg_advisory_xact_lock(:lid)"), {"lid": low_id})
    if high_id != low_id:
        conn.execute(text("SELECT pg_advisory_xact_lock(:lid)"), {"lid": high_id})


def fetch_material_state_sync(conn: Connection, material_id: int) -> dict[str, Any] | None:
    row = (
        conn.execute(
            text(
                "SELECT m.id, m.title, m.raw_title, m.description, m.discipline, m.type, m.status, "
                "       m.subject_id, m.origin_institute_id, m.course, m.semester, m.tags, m.moderation_status, "
                "       m.moderation_note, m.chunk_count, "
                "       m.series_key, m.is_folder, m.files_count, m.vision_summary, m.content_text, "
                "       (SELECT f.id FROM material_files f WHERE f.material_id = m.id "
                "        ORDER BY f.sort_order ASC, f.id ASC LIMIT 1) AS first_file_id, "
                "       (SELECT f.filename FROM material_files f WHERE f.material_id = m.id "
                "        ORDER BY f.sort_order ASC, f.id ASC LIMIT 1) AS first_filename, "
                "       (SELECT f.variant_label FROM material_files f WHERE f.material_id = m.id "
                "        ORDER BY f.sort_order ASC, f.id ASC LIMIT 1) AS first_variant_label, "
                "       (SELECT f.code_language FROM material_files f WHERE f.material_id = m.id "
                "        ORDER BY f.sort_order ASC, f.id ASC LIMIT 1) AS first_code_language, "
                "       (SELECT f.sanitization_status FROM material_files f WHERE f.material_id = m.id "
                "        ORDER BY f.sort_order ASC, f.id ASC LIMIT 1) AS first_sanitization_status "
                "FROM materials m WHERE m.id = :mid"
            ),
            {"mid": int(material_id)},
        )
        .mappings()
        .first()
    )
    return dict(row) if row else None


def has_src_merge_blocker_sync(
    conn: Connection, *, src_id: int, file_id: int | None
) -> bool:
    """True, если у `src` есть неочищенный файл или активный outbox другого `file_id` (B3.2)."""
    unclean = conn.execute(
        text(
            "SELECT 1 FROM material_files "
            "WHERE material_id = :src_id "
            "  AND COALESCE(sanitization_status, 'pending') NOT IN ('clean', 'skipped_official') "
            "LIMIT 1"
        ),
        {"src_id": int(src_id)},
    ).first()
    if unclean is not None:
        return True
    fid_str = str(int(file_id)) if file_id is not None else ""
    other_ob = conn.execute(
        text(
            "SELECT 1 FROM outbox_events "
            "WHERE status IN ('pending', 'claimed') "
            "  AND event_type = 'index_material' "
            "  AND payload->>'material_id' = :src_str "
            "  AND ("
            "    (:fid_str <> '' AND COALESCE(payload->>'file_id', '') <> '' "
            "     AND payload->>'file_id' <> :fid_str)"
            "    OR ("
            "      :fid_str <> '' AND COALESCE(payload->>'file_id', '') = '' "
            "      AND EXISTS (SELECT 1 FROM material_files mf WHERE mf.material_id = :src_id AND mf.id <> :fid)"
            "    )"
            "    OR (:fid_str = '' AND EXISTS (SELECT 1 FROM material_files mf WHERE mf.material_id = :src_id))"
            "  ) "
            "LIMIT 1"
        ),
        {
            "src_str": str(int(src_id)),
            "fid_str": fid_str,
            "src_id": int(src_id),
            "fid": int(file_id) if file_id is not None else -1,
        },
    ).first()
    return other_ob is not None


def find_merge_target_sync(
    conn: Connection,
    *,
    series_key: str,
    src_id: int,
    src_subject_id: int | None = None,
    src_semester: int | None = None,
    src_origin_institute_id: int | None = None,
    has_work_stem: bool = True,
) -> tuple[int, str] | None:
    sk = str(series_key)
    is_explicit_bundle = sk.lower().startswith(("code:", "zip:", "cloud:", "tg_album:"))
    row = conn.execute(
        text(
            "SELECT id, moderation_status FROM materials m "
            "WHERE series_key = :sk AND id != :src_id "
            "  AND m.status = 'ready' "
            "  AND m.moderation_status = 'approved' "
            "  AND NOT EXISTS ("
            "      SELECT 1 FROM material_files mf "
            "      WHERE mf.material_id = m.id "
            "        AND COALESCE(mf.sanitization_status, 'pending') NOT IN ('clean', 'skipped_official')"
            "  ) "
            "  AND ("
            "      :is_explicit_bundle "
            "      OR (CAST(:src_sid AS integer) IS NULL AND m.subject_id IS NULL) "
            "      OR m.subject_id = CAST(:src_sid AS integer)"
            "  ) "
            "  AND ("
            "      :is_explicit_bundle "
            "      OR COALESCE(m.semester, 0) = COALESCE(CAST(:src_sem AS integer), 0) "
            "      OR ("
            "          (m.semester IS NULL OR CAST(:src_sem AS integer) IS NULL) "
            "          AND :has_work_stem "
            "          AND ("
            "              CAST(:src_inst_id AS integer) IS NULL "
            "              OR m.origin_institute_id IS NULL "
            "              OR m.origin_institute_id = CAST(:src_inst_id AS integer)"
            "          )"
            "      )"
            "  ) "
            "ORDER BY m.is_folder DESC, m.id ASC LIMIT 1"
        ),
        {
            "sk": sk,
            "src_id": int(src_id),
            "is_explicit_bundle": bool(is_explicit_bundle),
            "src_sid": int(src_subject_id) if src_subject_id is not None else None,
            "src_sem": int(src_semester) if src_semester is not None else None,
            "src_inst_id": int(src_origin_institute_id) if src_origin_institute_id is not None else None,
            "has_work_stem": bool(has_work_stem),
        },
    ).first()
    if not row:
        return None
    return int(row[0]), str(row[1] or "approved").strip().lower()


def assign_series_on_material_sync(
    conn: Connection,
    *,
    material_id: int,
    file_id: int | None,
    series_key: str | None,
    variant_label: str | None,
    sort_order: int,
) -> None:
    if file_id is not None and variant_label:
        conn.execute(
            text(
                "UPDATE material_files SET variant_label = :vl "
                "WHERE id = :fid AND material_id = :mid AND variant_label IS NULL"
            ),
            {"vl": str(variant_label)[:120], "fid": int(file_id), "mid": int(material_id)},
        )
    if file_id is not None and sort_order:
        conn.execute(
            text(
                "UPDATE material_files SET sort_order = :so "
                "WHERE id = :fid AND material_id = :mid AND sort_order = 0 AND :so <> 0"
            ),
            {"so": int(sort_order), "fid": int(file_id), "mid": int(material_id)},
        )
    if series_key:
        conn.execute(
            text(
                "UPDATE materials "
                "SET series_key = COALESCE(NULLIF(series_key, ''), :sk), "
                "    files_count = COALESCE((SELECT count(*) FROM material_files WHERE material_id = :mid), 0), "
                "    is_folder = (COALESCE((SELECT count(*) FROM material_files WHERE material_id = :mid), 0) > 1), "
                "    updated_at = now() "
                "WHERE id = :mid"
            ),
            {"sk": str(series_key)[:160], "mid": int(material_id)},
        )


__all__ = [
    "_inject_variant_into_chunk",
    "_prepare_src_chunks_for_merge_sync",
    "_refresh_target_content_and_tsv_sync",
    "_stage_merged_raw_cleanup_sync",
    "acquire_material_pair_locks_sync",
    "acquire_series_lock_sync",
    "assign_series_on_material_sync",
    "build_series_title",
    "clear_file_phashes_schema_cache",
    "execute_merge_in_tx_sync",
    "fetch_material_state_sync",
    "find_merge_target_sync",
    "get_list_file_meta",
    "has_file_phashes_table_sync",
    "has_src_merge_blocker_sync",
]
