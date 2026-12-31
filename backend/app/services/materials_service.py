"""Единая точка создания материала: MinIO + БД + Outbox/Celery (Фаза F.1)."""
from __future__ import annotations

import asyncio
import hashlib
import logging
import re
import uuid
from dataclasses import dataclass

from fastapi import HTTPException
from sqlalchemy import or_, select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from .. import storage
from ..models import Material, MaterialFile
from ..observability import safe_filename_meta
from . import extractors
from .ai_cache import bump_ai_cache_epoch
from .material_links_service import (  # noqa: F401
    MaterialLinksService, ResolvedLinks, _DirectoryCache, get_directory_cache,
    match_teacher_id, normalize_lookup_key, parse_institute_number,
    reset_directory_cache, resolve_material_links, split_authors,
)
from .material_naming import (  # noqa: F401
    extract_legacy_title_tags, normalize_course, normalize_semester,
)
from .outbox import (
    stage_delete_minio_object, stage_index_material, stage_orphan_deletions_best_effort,
)
from .privacy import clean_placeholder
from .upload_stream import SpooledUpload
from mai_common.variant_grouping import is_code_path_label, normalize_variant_label

logger = logging.getLogger(__name__)

_EXT_LANG_MAP: dict[str, str] = {
    "py": "python", "cpp": "cpp", "hpp": "cpp", "hh": "cpp", "cc": "cpp", "cxx": "cpp", "hxx": "cpp",
    "c": "c", "h": "c", "java": "java", "rs": "rust", "ts": "typescript", "tsx": "typescript",
    "js": "javascript", "jsx": "javascript", "go": "go", "sql": "sql", "m": "matlab",
    "kt": "kotlin", "cs": "csharp", "sh": "bash",
}

ENQUEUE_FAILED_PREFIX = "enqueue_failed"


async def _drain_outbox_after_commit() -> None:
    from ..worker_relay import drain_outbox_best_effort

    await drain_outbox_best_effort()


@dataclass(slots=True)
class SaveResult:
    material_id: int
    files_saved: int
    files_skipped: int


def compute_hashes(data: bytes) -> tuple[str, str]:
    return hashlib.sha256(data).hexdigest(), hashlib.md5(data).hexdigest()


async def find_duplicate_file(
    db: AsyncSession, *hashes: str | None, approved_only: bool = False
) -> MaterialFile | None:
    candidates = [h for h in hashes if h]
    if not candidates:
        return None
    stmt = select(MaterialFile).where(
        or_(MaterialFile.file_hash.in_(candidates), MaterialFile.original_sha256.in_(candidates))
    )
    if approved_only:
        stmt = stmt.join(Material, Material.id == MaterialFile.material_id).where(
            Material.moderation_status == "approved"
        )
    return (await db.execute(stmt.limit(1))).scalar_one_or_none()


async def find_duplicate_file_with_status(
    db: AsyncSession, *hashes: str | None
) -> tuple[MaterialFile, str] | None:
    candidates = [h for h in hashes if h]
    if not candidates:
        return None
    stmt = (
        select(MaterialFile, Material.moderation_status)
        .join(Material, Material.id == MaterialFile.material_id)
        .where(
            or_(MaterialFile.file_hash.in_(candidates), MaterialFile.original_sha256.in_(candidates))
        )
        .limit(1)
    )
    row = (await db.execute(stmt)).first()
    return (row[0], str(row[1] or "approved")) if row is not None else None


def _safe_ext(fname: str, explicit: str | None) -> str:
    raw = str(explicit or "").strip().lower().lstrip(".")
    if not raw and "." in (fname or ""):
        raw = str(fname).rsplit(".", 1)[-1].lower()
    return re.sub(r"[^a-z0-9]", "", raw)[:16] or "bin"


def _resolve_source_kind(
    source_kind: str | None, parsed_source_kind: str | None, tags: list[str] | None,
    kinds: list[str], uploaded_items: list[tuple[str, str, int, str, str, bool, str]],
) -> str:
    valid = {"digital", "photo", "scan", "handwritten", "slides", "archive"}
    resolved = str(source_kind or "").strip().lower()
    if resolved in valid:
        return resolved
    tag_set = {str(t).strip().lower() for t in (tags or [])}
    if parsed_source_kind in valid:
        return str(parsed_source_kind)
    if "scan-material" in tag_set:
        return "scan"
    if "photo-material" in tag_set or (kinds and all(k == extractors.KIND_IMAGE for k in kinds)):
        return "photo"
    if any(item[6] in ("ppt", "pptx") for item in uploaded_items):
        return "slides"
    if any(item[6] in ("zip", "rar", "7z", "tar", "gz") for item in uploaded_items):
        return "archive"
    return "digital"


def _sanitize_source_url(source_url: str | None, tags: list[str] | None) -> str | None:
    cleaned = clean_placeholder(source_url or "").strip()
    if not cleaned:
        return None
    low = cleaned.lower()
    if not (low.startswith("http://") or low.startswith("https://")):
        return None
    tag_set = {str(t).strip().lower() for t in (tags or [])}
    if "anonymous-source" in tag_set and (
        "t.me/" in low or "telegram.me/" in low or "telegram.dog/" in low
    ):
        return None
    return cleaned[:1000]


async def create_material_record(
    db: AsyncSession, *, title: str, description: str = "", discipline: str = "",
    institute: str = "", course: int | None = None, semester: int | None = None,
    teacher: str = "", type_: str = "other", tags: list[str] | None = None,
    uploader_hash: str | None = None, files: list[tuple[str, bytes, str] | SpooledUpload] | None = None,
    institute_id: int | None = None, subject_id: int | None = None, teacher_id: int | None = None,
    moderation_status: str = "approved", moderation_note: str | None = None,
    uploader_kind: str | None = None, task_queue: str = "high", phash_value: int | None = None,
    quarantine_raw: bool = False, original_sha256: str | None = None, original_ext: str | None = None,
    source_kind: str | None = None, page_count: int | None = None, title_source: str | None = None,
    source_url: str | None = None, raw_title: str | None = None, series_key: str | None = None,
    variant_label: str | None = None, code_language: str | None = None,
    original_filename: str | None = None,
) -> SaveResult:
    """Создаёт материал и складывает файлы в MinIO, ставя задачи в `outbox_events`."""
    raw_title_clean = clean_placeholder(raw_title) if raw_title is not None else clean_placeholder(title)
    parsed_title = extract_legacy_title_tags(clean_placeholder(title))
    title = parsed_title.clean_title or "Учебный материал"
    description, discipline = clean_placeholder(description), clean_placeholder(discipline)
    institute, teacher = clean_placeholder(institute), clean_placeholder(teacher)
    course, semester = normalize_course(course), normalize_semester(semester)

    links = await resolve_material_links(
        db, institute_id=institute_id, subject_id=subject_id, teacher_id=teacher_id,
        institute=institute, discipline=discipline, teacher=teacher,
        course=course, semester=semester,
    )

    payload = list(files or [])
    prepared: list[tuple[str, bytes | SpooledUpload, str, str, int, bytes]] = []
    existing_material_id: int | None = None
    duplicates = upload_failures = skipped = 0
    for item in payload:
        if isinstance(item, SpooledUpload):
            filename, data_or_spool = item.filename, item
            content_type = item.content_type or "application/octet-stream"
            sha256, md5, size_bytes, head_bytes = item.sha256, item.md5, item.size, item.head_bytes
        else:
            filename, raw_bytes, raw_ct = item
            data_or_spool = raw_bytes
            content_type = raw_ct or "application/octet-stream"
            sha256, md5 = await asyncio.to_thread(compute_hashes, raw_bytes)
            size_bytes, head_bytes = len(raw_bytes), raw_bytes[:8192]
        dedup_hashes = [sha256, md5]
        if original_sha256 and original_sha256 not in dedup_hashes:
            dedup_hashes.append(original_sha256)
        existing = await find_duplicate_file(db, *dedup_hashes)
        if existing:
            logger.debug("materials_service: дубликат (%s), пропуск", safe_filename_meta(filename))
            duplicates += 1
            skipped += 1
            if existing_material_id is None:
                existing_material_id = int(existing.material_id)
            continue
        prepared.append((filename, data_or_spool, content_type, sha256, size_bytes, head_bytes))

    if payload and not prepared:
        return SaveResult(material_id=int(existing_material_id or 0), files_saved=0, files_skipped=skipped)

    kinds = [
        await asyncio.to_thread(extractors.detect_kind, fn, ct, head)
        for fn, _dos, ct, _sha, _sz, head in prepared
    ]
    to_index = [bool(quarantine_raw) or (k in extractors.INDEXABLE_KINDS) for k in kinds]

    if db.in_transaction() and not (db.new or db.dirty or db.deleted):
        await db.rollback()

    uploaded_items: list[tuple[str, str, int, str, str, bool, str, str]] = []
    saved_keys: list[str] = []
    for (filename, data_or_spool, content_type, sha256, size_bytes, _head), indexable, kind in zip(
        prepared, to_index, kinds
    ):
        ext_norm = _safe_ext(filename, original_ext if len(prepared) == 1 else None)
        key = f"quarantine-raw/{uuid.uuid4().hex}.{ext_norm}" if quarantine_raw else f"{uuid.uuid4().hex}/{filename}"
        try:
            if isinstance(data_or_spool, SpooledUpload):
                await asyncio.to_thread(
                    storage.upload_fileobj, key, data_or_spool.as_fileobj(), size_bytes, content_type
                )
            else:
                await asyncio.to_thread(storage.upload, key, data_or_spool, content_type)
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "materials_service: не удалось загрузить файл (ext=%s, size=%d) в MinIO: %s",
                f".{ext_norm}" if ext_norm else "", size_bytes, exc,
            )
            upload_failures += 1
            skipped += 1
            continue
        saved_keys.append(key)
        uploaded_items.append((key, filename, size_bytes, content_type, sha256, indexable, ext_norm, kind))

    if payload and not uploaded_items:
        if upload_failures > 0 and duplicates == 0:
            raise HTTPException(status_code=503, detail="Хранилище файлов временно недоступно, попробуйте позже")
        return SaveResult(material_id=int(existing_material_id or 0), files_saved=0, files_skipped=skipped)

    uploaded_indexable = [item[5] for item in uploaded_items]
    unindexable_only = bool(uploaded_items and not quarantine_raw and not any(uploaded_indexable))
    status = "processing" if (quarantine_raw or any(uploaded_indexable)) else "ready"
    note = extractors.UNSUPPORTED_NOTE if unindexable_only else None
    notice_code = "empty_or_unindexable" if unindexable_only else None
    effective_moderation = (
        "pending"
        if (quarantine_raw or unindexable_only)
        else (moderation_status or "approved")
    )
    effective_moderation_note = (
        moderation_note
        if (moderation_note is not None or not unindexable_only)
        else extractors.UNSUPPORTED_NOTE
    )

    resolved_source_kind = _resolve_source_kind(source_kind, parsed_title.source_kind, tags, kinds, uploaded_items)
    resolved_page_count: int | None = (
        int(page_count) if (page_count is not None and int(page_count) > 0) else parsed_title.page_count
    )
    if resolved_page_count is None:
        for t in tags or []:
            if (m_pg := re.fullmatch(r"photo-pages-(\d{1,4})", str(t).strip().lower())) and int(m_pg.group(1)) > 0:
                resolved_page_count = int(m_pg.group(1))
                break

    resolved_title_source = str(title_source or "").strip().lower()
    if resolved_title_source not in {"manual", "vision", "llm", "heuristic", "filename", "legacy", "raw"}:
        resolved_title_source = "legacy" if parsed_title.clean_title else "heuristic"
    resolved_raw_title = (raw_title_clean[:500] or None) if raw_title_clean else None
    resolved_series_key = (str(series_key or "").strip()[:160] or None)
    is_bundle_series = bool(
        resolved_series_key
        and resolved_series_key.lower().startswith(("code:", "zip:", "cloud:"))
    )
    if is_bundle_series or is_code_path_label(variant_label):
        raw_vl = str(variant_label or "").replace("\\", "/").strip().lstrip("/")
        vl_norm = re.sub(r"\s+", " ", raw_vl)[:120] or None
        vl_order = 0
    else:
        vl_norm, vl_order = normalize_variant_label(variant_label)
    explicit_code_lang = str(code_language or "").strip().lower()[:32] or None

    origin_teacher_id, origin_department_id, origin_institute_id = links.teacher_id, None, links.institute_id
    if origin_teacher_id is not None:
        td_row = (await db.execute(
            text("SELECT t.department_id, d.institute_id FROM teachers t LEFT JOIN departments d ON d.id = t.department_id WHERE t.id = :tid"),
            {"tid": int(origin_teacher_id)},
        )).first()
        if td_row is not None:
            origin_department_id = int(td_row[0]) if td_row[0] is not None else None
            if origin_institute_id is None and td_row[1] is not None:
                origin_institute_id = int(td_row[1])

    resolved_source_url = _sanitize_source_url(source_url, tags)
    material = Material(
        title=title, description=description, discipline=links.discipline, institute=links.institute,
        course=course, semester=semester, teacher=links.teacher, type=type_, tags=tags or [],
        uploader_hash=uploader_hash, status=status, error_message=note, indexing_notice_code=notice_code,
        source_kind=resolved_source_kind, page_count=resolved_page_count, title_source=resolved_title_source,
        source_url=resolved_source_url, raw_title=resolved_raw_title, series_key=resolved_series_key,
        is_folder=(len(uploaded_items) > 1), files_count=(len(uploaded_items) or 1),
        chunk_count=0, institute_id=links.institute_id, subject_id=links.subject_id, teacher_id=links.teacher_id,
        origin_institute_id=origin_institute_id, origin_department_id=origin_department_id,
        origin_teacher_id=origin_teacher_id, moderation_status=effective_moderation,
        moderation_note=effective_moderation_note, uploader_kind=uploader_kind,
    )
    req_queue = str(task_queue or "high").strip().lower()
    is_student = ("anonymous-source" in (tags or [])) or str(uploader_kind or "").strip().lower() in ("web", "bot")
    saved = staged_events = 0
    first_saved_file_id: int | None = None
    try:
        db.add(material)
        await db.flush()
        for idx, (key, filename, size_bytes, content_type, sha256, indexable, ext_norm, kind) in enumerate(uploaded_items):
            file_orig_sha = (original_sha256 or sha256) if len(uploaded_items) == 1 else sha256
            if quarantine_raw:
                raw_key_val, san_status, prev_status = key, "pending", "pending"
            elif is_student:
                raw_key_val, san_status, prev_status = None, "legacy", "none"
            else:
                raw_key_val, san_status, prev_status = None, "skipped_official", "none"
            orig_fn_val = str(original_filename or filename or "").strip()[:300] or None
            file_vl = vl_norm if len(uploaded_items) == 1 else None
            file_so = vl_order if (len(uploaded_items) == 1 and vl_order) else idx
            file_lang = explicit_code_lang or (
                _EXT_LANG_MAP.get(ext_norm) if kind == extractors.KIND_CODE else None
            )
            insert_stmt = (
                pg_insert(MaterialFile)
                .values(
                    material_id=material.id, filename=filename, storage_key=key, size=size_bytes,
                    file_hash=sha256, mime_type=content_type, original_sha256=file_orig_sha,
                    original_ext=ext_norm, raw_storage_key=raw_key_val, sanitization_status=san_status,
                    preview_status=prev_status, preview_pages=0,
                    original_filename=orig_fn_val, variant_label=file_vl,
                    sort_order=file_so, code_language=file_lang,
                )
                .on_conflict_do_nothing(index_elements=["file_hash"])
                .returning(MaterialFile.id)
            )
            inserted_fid = (await db.execute(insert_stmt)).scalar_one_or_none()
            if inserted_fid is None:
                await stage_delete_minio_object(db, storage_key=key, reason="duplicate_race_orphan")
                staged_events += 1
                duplicates += 1
                skipped += 1
                continue
            saved += 1
            if first_saved_file_id is None:
                first_saved_file_id = int(inserted_fid)
            if indexable:
                if kind == extractors.KIND_DOC:
                    file_queue = "bulk"
                elif req_queue in ("bulk", "bulk-fast"):
                    file_queue = extractors.resolve_bulk_queue(kind)
                else:
                    file_queue = "high"
                await stage_index_material(
                    db,
                    material_id=int(material.id),
                    storage_key=key,
                    queue=file_queue,
                    file_id=int(inserted_fid),
                )
                staged_events += 1

        if payload and saved == 0:
            winner_id = existing_material_id
            if winner_id is None:
                winner = await find_duplicate_file(db, *[item[4] for item in uploaded_items])
                winner_id = int(winner.material_id) if winner else None
            await db.delete(material)
            await db.commit()
            if staged_events:
                await _drain_outbox_after_commit()
            return SaveResult(material_id=int(winner_id or 0), files_saved=0, files_skipped=skipped)
        if saved > 0 and saved != len(uploaded_items):
            material.files_count = saved
            material.is_folder = saved > 1

        if phash_value is not None:
            from . import ugc_dedup

            await ugc_dedup.save_phash(
                db, int(material.id), phash_value, file_id=first_saved_file_id
            )

        if effective_moderation == "approved" and status == "ready":
            from .applicability_service import refresh_material_applicability_async

            await refresh_material_applicability_async(db, int(material.id), recompute_centroid=False)

        await db.commit()
    except Exception:
        try:
            await db.rollback()
        except Exception as rollback_exc:  # noqa: BLE001
            logger.warning("materials_service: ошибка rollback: %s", rollback_exc)
        await stage_orphan_deletions_best_effort(saved_keys, reason="create_material_rollback")
        raise

    material_id = int(material.id)
    if (material.moderation_status or "approved") == "approved":
        await bump_ai_cache_epoch()
    if staged_events:
        await _drain_outbox_after_commit()
    return SaveResult(material_id=material_id, files_saved=saved, files_skipped=skipped)
