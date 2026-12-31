"""Материалы: каталог, карточка, скачивание файлов, переиндексация (Фаза F.1)."""
from __future__ import annotations

import asyncio
import logging
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, File, Form, Header, HTTPException, Path, Query, Request, UploadFile
from fastapi.responses import StreamingResponse
from pydantic import Field
from sqlalchemy.ext.asyncio import AsyncSession

from ..auth import COOKIE as ANON_COOKIE
from ..config import settings
from ..db import get_db
from ..deps import is_admin_token, require_admin
from ..models import Material, MaterialFile
from ..repositories import materials_repo, variant_folder_repo
from ..repositories.materials_repo import build_materials_relevance_order as _build_materials_relevance_order
from ..schemas import MaterialFileOut, MaterialListOut, MaterialOut, MaterialPageOut, PageInt32, PositiveInt32
from ..schemas_api import MaterialReprocessOut
from ..services import extractors
from ..services.ai_cache import bump_ai_cache_epoch
from ..services.downloads import build_public_download_filename
from ..services.material_delivery import (
    drain_outbox_after_tx,
    increment_downloads as _increment_downloads,
    iter_minio_stream,
    iter_minio_stream as _iter_minio_stream,
    open_minio_object,
    should_count_view,
    sniff_file_kind_from_storage,
)
from ..services.material_download_service import serve_file_download
from ..services.material_types import normalize_material_type
from ..services.text_safety import reject_unsafe_text
from ..services.materials_service import create_material_record, normalize_course, normalize_semester, resolve_material_links
from ..services.privacy import is_anonymous_material, public_tags, sanitize_filename
from ..services.public_sanitize import (
    format_indexing_notice, resolve_public_material_error, sanitize_list_description, sanitize_vision_summary,
)
from ..services.search_guard import guard_search_query
from ..services.takedown_service import ensure_spools_allowed_async
from ..services.text_safety import NulSafeModel
from ..services.tg_identity import hash_token
from ..services.upload_stream import SpooledUpload, close_spools, spool_upload_file

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/materials", tags=["materials"])

STATUSES = ("processing", "ready", "failed")
_ALLOWED_PREVIEW_SANITIZATION_STATUSES = frozenset({"clean", "skipped_official"})


class MaterialUpdate(NulSafeModel):
    title: str | None = None
    description: str | None = None
    discipline: str | None = None
    institute: str | None = None
    course: int | None = None
    semester: int | None = None
    teacher: str | None = None
    type: str | None = None
    institute_id: PositiveInt32 | None = None
    subject_id: PositiveInt32 | None = None
    teacher_id: PositiveInt32 | None = None
    origin_institute_id: PositiveInt32 | None = None
    origin_department_id: PositiveInt32 | None = None
    origin_teacher_id: PositiveInt32 | None = None
    origin_group_code: str | None = Field(default=None, max_length=40)


def _to_list(
    m: Material, chunk_count: int | None = None, file_meta: dict | None = None
) -> MaterialListOut:
    resolved_chunks = int(getattr(m, "chunk_count", 0) or 0) if chunk_count is None else int(chunk_count or 0)
    meta = file_meta or {}
    raw_fc = meta.get("files_count")
    if raw_fc is None:
        raw_fc = getattr(m, "files_count", 0)
    files_count = max(0, int(raw_fc if raw_fc is not None else 0))
    is_folder = bool(getattr(m, "is_folder", False)) or files_count > 1
    return MaterialListOut(
        id=m.id,
        title=m.title,
        description=sanitize_list_description(getattr(m, "description", None)),
        teacher=m.teacher or "",
        discipline=m.discipline or "",
        institute=m.institute or "",
        type=m.type,
        tags=public_tags(m.tags or []),
        score=m.score or 0,
        downloads=m.downloads or 0,
        status=m.status or "ready",
        course=m.course,
        semester=getattr(m, "semester", None),
        created_at=m.created_at,
        chunk_count=resolved_chunks,
        source_kind=getattr(m, "source_kind", None) or "digital",
        page_count=getattr(m, "page_count", None),
        indexing_notice_code=getattr(m, "indexing_notice_code", None),
        files_count=files_count,
        is_folder=is_folder,
        primary_ext=meta.get("primary_ext"),
        code_language=meta.get("code_language"),
        format_badges=list(meta.get("format_badges") or []),
    )


def _public_source_url(raw_url: str | None) -> str | None:
    val = str(raw_url or "").strip()
    if not val:
        return None
    low = val.lower()
    if not (low.startswith("http://") or low.startswith("https://")):
        return None
    if "t.me/" in low or "telegram.me/" in low or "telegram.dog/" in low:
        return None
    return val


def _to_out(m: Material, *, user_vote: int = 0) -> MaterialOut:
    anonymous = is_anonymous_material(m.tags)
    files_out: list[MaterialFileOut] = []
    for f in sorted(
        m.files,
        key=lambda item: (int(getattr(item, "sort_order", 0) or 0), int(getattr(item, "id", 0) or 0)),
    ):
        dl_name, ext = build_public_download_filename(m, f)
        if anonymous:
            public_name, public_url = dl_name, f"/api/materials/files/{f.id}/download"
        else:
            cand = sanitize_filename(f.filename) if f.filename else dl_name
            public_name = (f.filename or dl_name) if (not cand or cand.startswith("Учебный_материал")) else cand
            public_url = f"/api/materials/download/{f.storage_key}"
        files_out.append(MaterialFileOut(
            id=f.id, filename=public_name, size=f.size, mime_type=f.mime_type, url=public_url,
            download_filename=dl_name, ext=ext,
            sanitization_status=str(getattr(f, "sanitization_status", None) or "clean"),
            preview_status=str(getattr(f, "preview_status", None) or "none"),
            preview_pages=int(getattr(f, "preview_pages", None) or 0),
            telegram_file_id=getattr(f, "telegram_file_id", None),
            variant_label=getattr(f, "variant_label", None),
            sort_order=int(getattr(f, "sort_order", 0) or 0),
            code_language=getattr(f, "code_language", None),
        ))
    notice_code = getattr(m, "indexing_notice_code", None)
    return MaterialOut(
        id=m.id, title=m.title, description=m.description, discipline=m.discipline, institute=m.institute,
        course=m.course, semester=m.semester, teacher=m.teacher, type=m.type, tags=public_tags(m.tags),
        score=m.score, views=m.views, downloads=m.downloads, created_at=m.created_at,
        institute_id=m.institute_id, subject_id=m.subject_id, teacher_id=m.teacher_id,
        status=m.status or "ready",
        error_message=resolve_public_material_error(status=m.status, indexing_notice_code=notice_code),
        source_kind=getattr(m, "source_kind", None) or "digital",
        page_count=getattr(m, "page_count", None),
        title_source=getattr(m, "title_source", None) or "legacy",
        vision_summary=sanitize_vision_summary(getattr(m, "vision_summary", None)),
        chunk_count=int(getattr(m, "chunk_count", 0) or 0),
        indexing_notice_code=notice_code, indexing_notice=format_indexing_notice(notice_code),
        source_url=_public_source_url(getattr(m, "source_url", None)),
        updated_at=m.updated_at, user_vote=int(user_vote), files=files_out,
    )


@router.post(
    "", response_model=MaterialOut, status_code=201, dependencies=[Depends(require_admin)],
    summary="Админская загрузка материала (публичная загрузка — только /ugc/materials)",
)
async def create_material(
    title: str = Form(..., min_length=1, max_length=200),
    description: str = Form("", max_length=5000),
    discipline: str = Form("", max_length=200),
    institute: str = Form("", max_length=200),
    course: int | None = Form(None, ge=1, le=6),
    semester: int | None = Form(None, ge=1, le=12),
    teacher: str = Form("", max_length=200),
    type: str = Form("other", max_length=32),
    tags: str = Form("", max_length=500),
    files: list[UploadFile] = File(default=[]),
    institute_id: PositiveInt32 | None = Form(None),
    subject_id: PositiveInt32 | None = Form(None),
    teacher_id: PositiveInt32 | None = Form(None),
    db: AsyncSession = Depends(get_db),
):
    for field_name, field_val in (
        ("title", title), ("description", description), ("discipline", discipline),
        ("institute", institute), ("teacher", teacher), ("type", type), ("tags", tags),
    ):
        try:
            reject_unsafe_text(field_val, field_name)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
    max_files = max(1, int(settings.max_upload_files))
    if len(files or []) > max_files:
        raise HTTPException(400, f"За одну загрузку можно приложить не больше {max_files} файлов")
    tag_list = [t.strip() for t in tags.split(",") if t.strip()]
    limit_bytes = max(1, settings.max_upload_mb) * 1024 * 1024
    total_limit = max(1, settings.max_upload_request_mb) * 1024 * 1024
    payload: list[SpooledUpload] = []
    total_bytes = 0
    try:
        for f in files or []:
            spooled = await spool_upload_file(f, limit_bytes=limit_bytes)
            payload.append(spooled)
            total_bytes += spooled.size
            if total_bytes > total_limit:
                raise HTTPException(413, f"Суммарный размер файлов больше {settings.max_upload_request_mb} МБ")
        await ensure_spools_allowed_async(db, payload)
        has_doc = any(
            extractors.detect_kind(sp.filename, sp.content_type, sp.head_bytes)
            == extractors.KIND_DOC
            for sp in payload
        )
        saved = await create_material_record(
            db, title=title, description=description, discipline=discipline, institute=institute,
            course=normalize_course(course), semester=normalize_semester(semester), teacher=teacher,
            type_=type, tags=tag_list, uploader_hash=None, files=payload,
            institute_id=institute_id, subject_id=subject_id, teacher_id=teacher_id,
            uploader_kind="admin", title_source="manual",
            task_queue=("bulk" if has_doc else "high"),
        )
    finally:
        close_spools(payload)
    material = await materials_repo.get_material_with_files(db, saved.material_id)
    assert material is not None
    return _to_out(material)


@router.get("", response_model=MaterialPageOut, summary="Каталог материалов (фильтры + пагинация)")
async def list_materials(
    q: str | None = Query(default=None, max_length=200),
    status: str | None = Query(default=None, max_length=32),
    type: str | None = Query(default=None, max_length=32),
    institute_id: PositiveInt32 | None = Query(default=None),
    subject_id: PositiveInt32 | None = Query(default=None),
    no_subject: bool = Query(default=False),
    teacher_id: PositiveInt32 | None = Query(default=None),
    group_id: PositiveInt32 | None = Query(default=None),
    scope_mode: str = Query(default="applicable", pattern="^(applicable|origin_only|shared_only)$"),
    include_all_institutes: bool = Query(default=False),
    course: int | None = Query(default=None, ge=1, le=6),
    sort: Literal["relevance", "created_at", "score", "downloads"] | None = Query(default=None),
    page: PageInt32 = 1,
    page_size: int = Query(default=20, ge=1, le=100),
    include_pending: bool = Query(default=False),
    x_admin_token: str | None = Header(default=None, alias="X-Admin-Token"),
    db: AsyncSession = Depends(get_db),
):
    if q and guard_search_query(q) is not None:
        return MaterialPageOut(items=[], total=0, page=page, page_size=page_size)
    if status and status not in STATUSES:
        raise HTTPException(400, f"Unknown status: {status}")
    normalized_type = None
    if type:
        normalized_type = normalize_material_type(type)
        if normalized_type is None:
            raise HTTPException(400, f"Unknown material type: {type}")

    effective_sort = sort or ("relevance" if bool(q and q.strip()) else "created_at")
    is_admin_pending = bool(include_pending and is_admin_token(x_admin_token))
    rows, total = await materials_repo.list_materials(
        db, q=q, status=status, normalized_type=normalized_type, institute_id=institute_id,
        subject_id=subject_id, no_subject=no_subject, teacher_id=teacher_id, group_id=group_id,
        scope_mode=scope_mode, include_all_institutes=include_all_institutes, course=course,
        effective_sort=effective_sort, page=page, page_size=page_size, is_admin_pending=is_admin_pending,
    )
    meta_map = await variant_folder_repo.get_list_file_meta(db, [m.id for m in rows])
    return MaterialPageOut(
        items=[_to_list(m, file_meta=meta_map.get(m.id)) for m in rows],
        total=int(total),
        page=page,
        page_size=page_size,
    )


@router.patch("/{mid}", response_model=MaterialOut, dependencies=[Depends(require_admin)])
async def update_material(mid: PositiveInt32, data: MaterialUpdate, db: AsyncSession = Depends(get_db)):
    await materials_repo.lock_material_tx(db, mid)
    m = await materials_repo.get_material(db, mid)
    if not m:
        raise HTTPException(404, "Material not found")
    update_data = data.model_dump(exclude_unset=True)
    origin_err = await materials_repo.validate_origin_links(
        db,
        origin_institute_id=update_data.get("origin_institute_id"),
        origin_department_id=update_data.get("origin_department_id"),
        origin_teacher_id=update_data.get("origin_teacher_id"),
    )
    if origin_err:
        raise HTTPException(422, origin_err)

    prev_teacher_id = m.teacher_id
    prev_scope = (
        m.subject_id, m.institute_id, m.teacher_id, m.origin_institute_id,
        m.origin_department_id, m.origin_teacher_id, m.origin_group_code, m.moderation_status,
    )
    if "course" in update_data:
        update_data["course"] = normalize_course(update_data["course"])
    if "semester" in update_data:
        update_data["semester"] = normalize_semester(update_data["semester"])
    for key, value in update_data.items():
        setattr(m, key, value)
    if "title" in update_data:
        m.title_source = "manual"
    if "subject_id" in update_data and "discipline" not in update_data:
        m.discipline = ""
    if "institute_id" in update_data and "institute" not in update_data:
        m.institute = ""
    if "teacher_id" in update_data and "teacher" not in update_data:
        m.teacher = ""
    if {"institute", "discipline", "teacher", "institute_id", "subject_id", "teacher_id"} & set(update_data):
        links = await resolve_material_links(
            db, institute_id=m.institute_id, subject_id=m.subject_id, teacher_id=m.teacher_id,
            institute=m.institute or "", discipline=m.discipline or "", teacher=m.teacher or "",
        )
        m.institute_id, m.subject_id, m.teacher_id = links.institute_id, links.subject_id, links.teacher_id
        m.institute, m.discipline, m.teacher = links.institute, links.discipline, links.teacher

    await materials_repo.sync_origin_fields_on_patch(db, m, update_data, prev_teacher_id=prev_teacher_id)
    new_scope = (
        m.subject_id, m.institute_id, m.teacher_id, m.origin_institute_id,
        m.origin_department_id, m.origin_teacher_id, m.origin_group_code, m.moderation_status,
    )
    await materials_repo.commit_material(db, refresh_applicability_for=(mid if new_scope != prev_scope else None))
    await bump_ai_cache_epoch()
    updated = await materials_repo.get_material_with_files(db, mid)
    assert updated is not None
    return _to_out(updated)


async def _serve_file_download(
    file_record: MaterialFile, material: Material, *, inline: bool, download: bool,
    preview: bool = False, x_admin_token: str | None, db: AsyncSession, request: Request | None = None,
):
    return await serve_file_download(
        file_record, material, inline=inline, download=download, preview=preview,
        is_admin=is_admin_token(x_admin_token), db=db, request=request,
    )


@router.get("/files/{file_id}/download", response_class=StreamingResponse, response_model=None)
async def download_file_by_id(
    file_id: PositiveInt32, request: Request, inline: bool = Query(default=False),
    download: bool = Query(default=False), preview: bool = Query(default=False),
    x_admin_token: str | None = Header(default=None, alias="X-Admin-Token"),
    db: AsyncSession = Depends(get_db),
):
    row = await materials_repo.get_file_with_material_by_id(db, file_id)
    if not row:
        raise HTTPException(404, "File not found")
    return await _serve_file_download(
        row[0], row[1], inline=inline, download=download, preview=preview,
        x_admin_token=x_admin_token, db=db, request=request,
    )


@router.get("/download/{key:path}", response_class=StreamingResponse, response_model=None)
async def download_file(
    key: str, request: Request, inline: bool = Query(default=False),
    download: bool = Query(default=False), preview: bool = Query(default=False),
    x_admin_token: str | None = Header(default=None, alias="X-Admin-Token"),
    db: AsyncSession = Depends(get_db),
):
    row = await materials_repo.get_file_with_material_by_key(db, key)
    if not row:
        raise HTTPException(404, "File not found")
    return await _serve_file_download(
        row[0], row[1], inline=inline, download=download, preview=preview,
        x_admin_token=x_admin_token, db=db, request=request,
    )


@router.get("/{mid}/files/{fid}/preview/{page}", response_class=StreamingResponse, response_model=None)
async def get_file_preview(
    mid: PositiveInt32, fid: PositiveInt32,
    page: Annotated[int, Path(le=2_147_483_647)], db: AsyncSession = Depends(get_db),
):
    if page < 1:
        raise HTTPException(404, "Preview not found")
    row = await materials_repo.get_file_with_material_by_pair(db, mid, fid)
    if not row:
        raise HTTPException(404, "Preview not found")
    file_record, material = row
    if (material.moderation_status or "approved") != "approved":
        raise HTTPException(404, "Preview not found")
    raw_key = str(file_record.storage_key or "")
    sanitization_status = str(getattr(file_record, "sanitization_status", "legacy") or "legacy")
    preview_status = str(getattr(file_record, "preview_status", "none") or "none")
    preview_pages = int(getattr(file_record, "preview_pages", 0) or 0)
    if (
        raw_key.startswith("quarantine-raw/")
        or sanitization_status not in _ALLOWED_PREVIEW_SANITIZATION_STATUSES
        or preview_status != "ready" or page > preview_pages
    ):
        raise HTTPException(404, "Preview not found")

    storage_key = f"preview/{fid}/p{page}.webp"
    await materials_repo.close_session(db)
    try:
        response = await open_minio_object(storage_key)
    except Exception as exc:  # noqa: BLE001
        logger.debug("materials: превью %r недоступно в MinIO: %s", storage_key, exc)
        raise HTTPException(404, "Preview not found") from exc

    headers = {"X-Content-Type-Options": "nosniff", "Cache-Control": "public, max-age=86400"}
    try:
        if (cl := response.headers.get("Content-Length")):
            headers["Content-Length"] = str(cl)
    except Exception:  # noqa: BLE001
        pass
    return StreamingResponse(iter_minio_stream(response), media_type="image/webp", headers=headers)


@router.get("/{mid}", response_model=MaterialOut)
async def get_material(
    mid: PositiveInt32, request: Request,
    x_admin_token: str | None = Header(default=None, alias="X-Admin-Token"),
    db: AsyncSession = Depends(get_db),
):
    m = await materials_repo.get_material_with_files(db, mid)
    if not m or ((m.moderation_status or "approved") != "approved" and not is_admin_token(x_admin_token)):
        raise HTTPException(404)
    user_vote = 0
    if (raw_cookie := request.cookies.get(ANON_COOKIE)):
        user_vote = await materials_repo.get_user_vote(db, mid, hash_token(raw_cookie))
    payload = _to_out(m, user_vote=user_vote)
    if await should_count_view(mid, request):
        await materials_repo.increment_views_raw(db, mid)
        payload.views += 1
    return payload


@router.post("/{mid}/reprocess", response_model=MaterialReprocessOut, dependencies=[Depends(require_admin)])
async def reprocess_material(mid: PositiveInt32, db: AsyncSession = Depends(get_db)):
    m = await materials_repo.get_material(db, mid)
    if not m:
        raise HTTPException(404, "Material not found")
    files = await materials_repo.get_material_files(db, mid)
    if not files:
        raise HTTPException(400, "No files found for this material")
    indexable_files = []
    for f in files:
        kind = await asyncio.to_thread(extractors.detect_kind, f.filename, f.mime_type)
        if kind not in extractors.INDEXABLE_KINDS and getattr(f, "original_ext", None):
            kind = await asyncio.to_thread(extractors.detect_kind, f"file.{str(f.original_ext).lstrip('.')}", f.mime_type)
        if kind not in extractors.INDEXABLE_KINDS and f.storage_key:
            kind = await sniff_file_kind_from_storage(str(f.storage_key)) or kind
        if kind in extractors.INDEXABLE_KINDS:
            indexable_files.append(f)
    if not indexable_files:
        raise HTTPException(400, "Нет файлов, поддерживаемых для индексации (.pdf/.docx/.pptx/.xlsx/.ipynb/.tex/.txt/.doc)")
    queued = await materials_repo.stage_reprocess_files(db, m, indexable_files)
    await bump_ai_cache_epoch()
    await drain_outbox_after_tx()
    return {"status": "ok", "queued": queued, "message": f"Reprocessing started for {len(queued)} file(s)"}
