"""Внутренний эндпоинт приёма файлов от сервиса `scraper`."""
import asyncio
import logging
import re

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile, status
from sqlalchemy.ext.asyncio import AsyncSession

from ..config import settings
from ..db import get_db
from ..deps import require_ingest_token
from ..repositories import ingest_repo, scraper_admin_repo
from ..schemas import PositiveInt32
from ..schemas_api import (
    ApplicabilityRefreshMissingOut,
    DiscoveryAutoDecideOut,
    IngestMaterialOut,
    InternalReprocessOut,
    LegacyBackupGcRequest,
    LegacyBackupGcResponse,
    OkOut,
    UpgradeOriginalOut,
)
from ..schemas_sources import RepoSyncInternalIn, TgDialogsInternalSyncIn
from ..services import censorship, extractors, material_naming, takedown_service
from ..services.ai_cache import bump_ai_cache_epoch
from ..services.material_delivery import drain_outbox_after_tx
from ..services.materials_service import (
    create_material_record,
    find_duplicate_file,
    normalize_course,
    normalize_semester,
)
from ..services.privacy import (
    ANONYMOUS_TAG,
    clean_placeholder,
    sanitize_filename,
    sanitize_title,
)
from ..services.teacher_verify import verify_author
from ..services.upload_stream import SpooledUpload, spool_upload_file

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/internal", tags=["internal"])

MEDIA_TAGS = frozenset({"photo-material", "scan-material"})
VISION_PENDING_NOTE = "Фото/скан: ожидает проверки DeepSeek Vision"
SANITIZE_PENDING_NOTE = "Ожидает обезличивания бинарного оригинала"
_URL_IN_TEXT_RE = re.compile(r"(?:https?://|www\.)\S+", re.IGNORECASE)


def _check_and_mask_ingest_text(
    title: str,
    description: str,
    discipline: str,
    teacher: str,
    filename: str,
    content_type: str,
    data: bytes,
    *,
    manual_override: bool = False,
) -> tuple[str, str, str | None]:
    gate_parts: list[str] = [title, description, discipline, teacher, filename]
    lowered_name = filename.lower()
    if content_type.lower().startswith("text/") or lowered_name.endswith((".md", ".txt")):
        gate_parts.append(data.decode("utf-8", errors="ignore")[:50000])
    gate = censorship.check_parts(*gate_parts, mask_profanity=True)
    if gate.action == censorship.ACTION_REJECT:
        hard = next(
            (item for item in gate.matches if item.category == censorship.HARD_CATEGORY),
            None,
        )
        category = hard.subcategory if hard else censorship.hard_block_subcategory(gate)
        rule = hard.rule if hard else "reject"
        return title, description, f"censored:{category}:{rule}"
    for field_name in ("title", "description"):
        value = title if field_name == "title" else description
        if censorship.PROFANITY_CATEGORY in censorship.check_text(value, mask_profanity=manual_override).categories:
            masked = censorship.censor_mask(value)
            if field_name == "title":
                title = masked
            else:
                description = masked
    return title, description, None


def _sanitize_ingest_source_url(raw_url: str | None, *, anonymous: bool) -> str | None:  # noqa: ARG001
    cleaned = clean_placeholder(raw_url or "").strip()
    if not cleaned:
        return None
    low = cleaned.lower()
    if not (low.startswith("http://") or low.startswith("https://")):
        return None
    if "t.me/" in low or "telegram.me/" in low or "telegram.dog/" in low:
        return None
    return cleaned[:1000]


def _prepare_ingest_naming(
    *,
    anonymous: bool,
    title: str,
    description: str,
    discipline: str,
    material_type: str,
    filename: str,
    course: int | None,
) -> tuple[str, str, str]:
    if anonymous:
        title = sanitize_title(title) or "Учебный материал"
        filename = sanitize_filename(filename)
    if material_naming.is_generic_title(title):
        title = material_naming.fallback_title(
            discipline=discipline,
            material_type=material_type,
            filename=filename,
            course=course,
        )
    if not (description or "").strip():
        description = material_naming.fallback_description(
            discipline=discipline,
            material_type=material_type,
            filename=filename,
            course=course,
        )
    return title, description, filename


def _neutral_description(description: str) -> str:
    cleaned = _URL_IN_TEXT_RE.sub("", description or "").strip(" .;,-–—")
    return cleaned or "Открытый студенческий архив МАИ"


@router.post(
    "/ingest/material",
    response_model=IngestMaterialOut,
    dependencies=[Depends(require_ingest_token)],
)
async def ingest_material(
    title: str = Form(...),
    description: str = Form(""),
    discipline: str = Form(""),
    institute: str = Form(""),
    course: int | None = Form(None),
    semester: int | None = Form(None),
    teacher: str = Form(""),
    type: str = Form("other"),
    source_url: str = Form(""),
    file_sha256: str | None = Form(None),
    original_sha256: str | None = Form(None),
    quarantine_raw: int = Form(0),
    institute_id: PositiveInt32 | None = Form(None),
    subject_id: PositiveInt32 | None = Form(None),
    teacher_id: PositiveInt32 | None = Form(None),
    is_anonymous_source: int = Form(0),
    manual_override: int = Form(0),
    tags: str = Form(""),
    series_key: str | None = Form(None),
    variant_label: str | None = Form(None),
    code_language: str | None = Form(None),
    file: UploadFile = File(...),
    db: AsyncSession = Depends(get_db),
):
    anonymous = bool(is_anonymous_source)
    resolved_source_url = _sanitize_ingest_source_url(source_url, anonymous=anonymous)
    title = clean_placeholder(title)
    description = clean_placeholder(description)
    discipline = clean_placeholder(discipline)
    teacher = clean_placeholder(teacher)
    course = normalize_course(course)
    semester = normalize_semester(semester)
    limit_bytes = max(1, int(settings.max_upload_mb)) * 1024 * 1024
    spooled: SpooledUpload = await spool_upload_file(file, limit_bytes=limit_bytes)
    try:
        head_sample = spooled.read_head(50000)
        title, description, censor_detail = await asyncio.to_thread(
            _check_and_mask_ingest_text,
            title,
            description,
            discipline,
            teacher,
            spooled.filename,
            spooled.content_type,
            head_sample,
            manual_override=bool(manual_override),
        )
        if censor_detail:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, detail=censor_detail)
        raw_title_val = material_naming.build_masked_raw_title(title)

        sha256, md5 = spooled.sha256, spooled.md5
        if file_sha256 and file_sha256 != sha256:
            ext_log = spooled.filename.rsplit(".", 1)[-1].lower() if "." in spooled.filename else ""
            logger.warning("ingest: sha256 от scraper не совпал (ext=.%s, size=%d)", ext_log, spooled.size)

        effective_orig_sha = (original_sha256 or "").strip() or sha256
        # Трек B.4: проверка реестра takedown_hashes (sha256 + dhash) ДО дедупа и MinIO.
        await takedown_service.ensure_file_allowed_async(
            db,
            sha256=sha256,
            extra_sha256=([effective_orig_sha] if effective_orig_sha != sha256 else ()),
            spool=spooled,
            filename=spooled.filename,
            mime_type=spooled.content_type,
        )
        dedup_hashes = [sha256, md5]
        if effective_orig_sha not in dedup_hashes:
            dedup_hashes.append(effective_orig_sha)
        existing = await find_duplicate_file(db, *dedup_hashes)
        if existing:
            return {
                "material_id": existing.material_id,
                "duplicate": True,
                "files_saved": 0,
            }

        tag_list = ["scraper"]
        for raw_tag in re.split(r"[,\s]+", str(tags or "")):
            tag = re.sub(r"[^a-z0-9_-]+", "", raw_tag.strip().lower())[:32]
            if tag and tag not in tag_list:
                tag_list.append(tag)
        tag_list = tag_list[:12]
        if source_url:
            tag_list.append("auto-collected")
        filename = spooled.filename
        orig_filename_val = filename[:300] if filename else None
        content_type = spooled.content_type
        detected_kind = await asyncio.to_thread(
            extractors.detect_kind, filename, content_type, spooled.head_bytes
        )
        is_media = bool(MEDIA_TAGS.intersection(tag_list)) or (detected_kind == extractors.KIND_IMAGE)
        if anonymous:
            tag_list.append(ANONYMOUS_TAG)
            description = _neutral_description(description)
            verified = await verify_author(db, teacher)
            if verified is None:
                teacher = ""
                teacher_id = None
            else:
                teacher, teacher_id = verified

        title, description, filename = await asyncio.to_thread(
            _prepare_ingest_naming,
            anonymous=anonymous,
            title=title,
            description=description,
            discipline=discipline,
            material_type=type,
            filename=filename,
            course=course,
        )

        raw_ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
        raw_ext = re.sub(r"[^a-z0-9]", "", raw_ext)[:16] or None
        parsed_tags = material_naming.extract_legacy_title_tags(title)
        resolved_source_kind = parsed_tags.source_kind
        if resolved_source_kind is None:
            if "scan-material" in tag_list:
                resolved_source_kind = "scan"
            elif "photo-material" in tag_list or detected_kind == extractors.KIND_IMAGE:
                resolved_source_kind = "photo"
            elif raw_ext in ("ppt", "pptx"):
                resolved_source_kind = "slides"
            elif raw_ext in ("zip", "rar", "7z", "tar", "gz"):
                resolved_source_kind = "archive"
            else:
                resolved_source_kind = "digital"
        resolved_page_count = parsed_tags.page_count
        if resolved_page_count is None:
            for t in tag_list:
                m_pg = re.fullmatch(r"photo-pages-(\d{1,4})", t)
                if m_pg and int(m_pg.group(1)) > 0:
                    resolved_page_count = int(m_pg.group(1))
                    break
        if resolved_page_count is None and detected_kind == extractors.KIND_PDF and spooled.size <= 30 * 1024 * 1024:
            pdf_bytes = await asyncio.to_thread(spooled.read_all_bytes)
            pdf_pages = await asyncio.to_thread(extractors.pdf_page_count, pdf_bytes)
            if pdf_pages > 0:
                resolved_page_count = pdf_pages
        if parsed_tags.clean_title:
            title = parsed_tags.clean_title
        use_quarantine = bool(quarantine_raw) or (anonymous and detected_kind != extractors.KIND_TXT)
        pending_moderation = bool(is_media or use_quarantine)
        pending_note = (
            VISION_PENDING_NOTE if is_media else (SANITIZE_PENDING_NOTE if use_quarantine else None)
        )

        phash_value: int | None = None
        if is_media and spooled.size <= 30 * 1024 * 1024:
            from ..services import ugc_dedup

            media_bytes = await asyncio.to_thread(spooled.read_all_bytes)
            if detected_kind == extractors.KIND_IMAGE:
                phash_value = await asyncio.to_thread(ugc_dedup.dhash_from_bytes, media_bytes)
            elif detected_kind == extractors.KIND_PDF:
                phash_value = await asyncio.to_thread(ugc_dedup.dhash_from_pdf_bytes, media_bytes)

        spooled.filename = filename
        saved = await create_material_record(
            db,
            title=title,
            description=description,
            discipline=discipline,
            institute=institute,
            course=course,
            semester=semester,
            teacher=teacher,
            type_=type,
            tags=tag_list,
            uploader_hash=None,
            files=[spooled],
            institute_id=institute_id,
            subject_id=subject_id,
            teacher_id=teacher_id,
            moderation_status="pending" if pending_moderation else "approved",
            moderation_note=pending_note,
            task_queue="bulk" if (detected_kind == extractors.KIND_DOC or detected_kind not in extractors.LIGHT_FAST_KINDS) else "bulk-fast",
            uploader_kind="scraper",
            quarantine_raw=use_quarantine,
            original_sha256=effective_orig_sha,
            original_ext=raw_ext,
            source_kind=resolved_source_kind,
            page_count=resolved_page_count,
            title_source="raw",
            phash_value=phash_value,
            source_url=resolved_source_url,
            raw_title=raw_title_val,
            series_key=series_key,
            variant_label=variant_label,
            code_language=code_language,
            original_filename=orig_filename_val,
        )

        return {
            "material_id": saved.material_id,
            "duplicate": saved.files_saved == 0,
            "files_saved": saved.files_saved,
            "sha256": sha256,
            "source_url": resolved_source_url,
        }
    finally:
        spooled.close()


@router.post(
    "/materials/{mid}/reprocess",
    response_model=InternalReprocessOut,
    dependencies=[Depends(require_ingest_token)],
)
async def reprocess_internal_material(
    mid: PositiveInt32, db: AsyncSession = Depends(get_db)
):
    material = await ingest_repo.get_material(db, mid)
    if material is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Material not found")

    files = await ingest_repo.get_material_files(db, mid)
    keys = [str(file.storage_key) for file in files if file.storage_key]
    if not keys:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "No files found for this material")

    await ingest_repo.stage_reprocess_all_keys(db, material, keys, files=files)
    await bump_ai_cache_epoch()
    await drain_outbox_after_tx()
    return {"status": "queued", "material_id": mid, "queued": len(keys)}


@router.post(
    "/materials/{mid}/upgrade-original",
    response_model=UpgradeOriginalOut,
    dependencies=[Depends(require_ingest_token)],
    summary="W2-02b: атомарный fail-safe апгрейд существующего .md в очищенный оригинал",
)
async def upgrade_material_original(
    mid: PositiveInt32,
    file: UploadFile = File(...),
    original_ext: str = Form("", max_length=32),
    original_sha256: str | None = Form(None, max_length=128),
    owner_login: str | None = Form(None, max_length=200),
    repo_name: str | None = Form(None, max_length=300),
    enqueue_reindex: int = Form(1),
    smart_reindex: int = Form(0),
    db: AsyncSession = Depends(get_db),
):
    from ..services import original_upgrade

    limit_bytes = max(1, int(settings.max_upload_mb)) * 1024 * 1024
    spooled = await spool_upload_file(file, limit_bytes=limit_bytes)
    try:
        orig_hint = (original_sha256 or "").strip()
        await takedown_service.ensure_file_allowed_async(
            db,
            sha256=spooled.sha256,
            extra_sha256=([orig_hint] if orig_hint and orig_hint != spooled.sha256 else ()),
            spool=spooled,
            filename=spooled.filename,
            mime_type=spooled.content_type,
        )
        await takedown_service.release_readonly_tx(db)
        res = await asyncio.to_thread(
            original_upgrade.upgrade_material_file,
            mid,
            spooled,
            spooled.filename,
            original_ext or None,
            expected_sha256=(original_sha256 or "").strip() or None,
            owner_login=(owner_login or "").strip() or None,
            repo_name=(repo_name or "").strip() or None,
            enqueue_reindex=bool(enqueue_reindex),
            smart_reindex=bool(smart_reindex),
        )
    finally:
        spooled.close()
    if res.status == "not_found":
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Material or file not found")
    return {
        "status": res.status,
        "material_id": res.material_id,
        "file_id": res.file_id,
        "ext": res.ext,
        "preview_status": res.preview_status,
        "preview_pages": res.preview_pages,
        "duplicate_of": res.duplicate_of,
        "reindexed": res.reindexed,
        "note": res.note,
    }


@router.post(
    "/discovery/auto_decide",
    response_model=DiscoveryAutoDecideOut,
    dependencies=[Depends(require_ingest_token)],
    summary="Пакет F1: автопилот источников (решения по кандидатам + post-check)",
)
async def discovery_auto_decide():
    from ..services import discovery_autopilot

    report = await discovery_autopilot.run_cycle(dry_run=False)
    decide = report.get("auto_decide") or {}
    post_check = report.get("post_check") or {}
    return {
        "ok": True,
        "auto_decide": {
            key: decide.get(key)
            for key in ("skipped", "reason", "scanned", "approved", "rejected", "waiting", "ai_calls")
        },
        "post_check": {
            key: post_check.get(key)
            for key in ("skipped", "reason", "checked", "disabled")
        },
    }


@router.post(
    "/applicability/refresh-missing",
    response_model=ApplicabilityRefreshMissingOut,
    dependencies=[Depends(require_ingest_token)],
    summary="Трек A.2: страховочный добор centroid/material_applicability без LLM и ML",
)
async def refresh_missing_applicability_endpoint(
    dry_run: int = Form(0),
    limit: int = Form(200, ge=1, le=2000),
    material_ids: str | None = Form(default=None, max_length=20000),
    db: AsyncSession = Depends(get_db),
):
    from ..services.applicability_service import refresh_missing_applicability_async

    parsed_ids: list[int] | None = None
    if material_ids is not None and material_ids.strip():
        parsed_ids = []
        for token in material_ids.split(","):
            raw = token.strip()
            if not raw:
                continue
            try:
                val = int(raw)
            except ValueError as exc:
                raise HTTPException(422, f"Invalid material_id: {raw[:32]}") from exc
            if val > 0:
                parsed_ids.append(val)

    summary = await refresh_missing_applicability_async(
        db,
        apply=not bool(dry_run),
        limit=int(limit or 200),
        material_ids=parsed_ids,
    )
    if not summary.dry_run and (
        summary.centroids_updated > 0 or summary.rows_written > 0 or summary.rows_deleted > 0
    ):
        await bump_ai_cache_epoch()
    return summary.to_dict()


@router.post(
    "/scraper/tg-dialogs",
    response_model=OkOut,
    dependencies=[Depends(require_ingest_token)],
    summary="Фаза F.3: синхронизация групповых Telegram-диалогов (строго без личных переписок)",
)
async def sync_internal_tg_dialogs(
    payload: TgDialogsInternalSyncIn,
    db: AsyncSession = Depends(get_db),
):
    await scraper_admin_repo.upsert_tg_dialogs_batch(
        db, [item.model_dump() for item in payload.dialogs]
    )
    return OkOut(ok=True)


@router.post(
    "/scraper/repositories/sync",
    response_model=OkOut,
    dependencies=[Depends(require_ingest_token)],
    summary="Фаза F.3: обновление прогресса обхода GitHub/GitLab репозиториев",
)
async def sync_internal_repositories(
    payload: RepoSyncInternalIn,
    db: AsyncSession = Depends(get_db),
):
    await scraper_admin_repo.upsert_tracked_repo_sync_batch(
        db, [item.model_dump() for item in payload.repositories]
    )
    return OkOut(ok=True)


@router.post(
    "/maintenance/cleanup-legacy-backups",
    response_model=LegacyBackupGcResponse,
    dependencies=[Depends(require_ingest_token)],
    summary="Трек B.2: 14-дневный сборщик мусора legacy_storage_key через Transactional Outbox",
)
async def cleanup_legacy_backups_endpoint(
    payload: LegacyBackupGcRequest | None = None,
    db: AsyncSession = Depends(get_db),
):
    from ..services.legacy_backup_gc import cleanup_expired_legacy_backups_async

    req = payload or LegacyBackupGcRequest()
    summary = await cleanup_expired_legacy_backups_async(
        db,
        min_age_days=req.min_age_days,
        limit=req.limit,
        dry_run=req.dry_run,
    )
    return summary.to_dict()
