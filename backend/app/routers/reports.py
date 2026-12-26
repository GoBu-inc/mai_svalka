"""Жалобы на материалы и баг-репорты: приём от пользователей и админ-ручки."""
from __future__ import annotations

from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from ..config import settings
from ..db import get_db
from ..deps import require_admin
from ..models import UserReport
from ..repositories import reports_repo
from ..schemas import PositiveInt32
from ..services import takedown_service
from ..services.ai_cache import bump_ai_cache_epoch
from ..services.material_delivery import drain_outbox_after_tx
from ..services.outbox import stage_orphan_deletions_best_effort
from ..services.pow_service import require_pow_for_anon
from ..services.reports_service import (
    BUG_CATEGORIES,
    CATEGORIES,
    KINDS,
    MATERIAL_CATEGORIES,
    STATUSES,
    export_markdown,
    prepare_broken_file_snapshot,
    report_rate_limiter,
    report_to_dict,
    reporter_key_for,
    resolve_report,
    sanitize_client_meta,
    sanitize_description,
    sanitize_page_url,
    save_attachment,
    user_message,
    validate_report_description,
)
from ..services.text_safety import NulSafeModel
from ..services.tg_identity import resolve_rate_limit_identity
from ..services.ugc_validation import UgcRejected

router = APIRouter(prefix="/reports", tags=["reports"])

_FIELD_KEYS = ("kind", "category", "description", "material_id", "page_url", "client_meta")
_INT32_MAX = 2_147_483_647


class ReportPublicOut(BaseModel):
    id: int
    kind: str
    material_id: int | None = None
    category: str
    status: str
    created_at: datetime | None = None
    message: str


class ReportOut(BaseModel):
    id: int
    kind: str
    material_id: int | None = None
    material_title: str | None = None
    category: str
    description: str = ""
    page_url: str | None = None
    client_meta: dict[str, Any] | None = None
    attachment_key: str | None = None
    reporter_key: str | None = None
    status: str
    resolution_note: str | None = None
    auto_action_log: dict[str, Any] | None = None
    created_at: str | None = None
    updated_at: str | None = None


class ReportResolve(NulSafeModel):
    status: str = "resolved"
    resolution_note: str = ""
    restore_material: bool = False
    delete_material: bool = False
    quarantine_material: bool = False
    add_to_takedown_hashes: bool = False


async def _read_upload(upload) -> bytes:
    limit = max(1, int(settings.reports_max_attachment_mb)) * 1024 * 1024
    buffer = bytearray()
    while True:
        chunk = await upload.read(1024 * 1024)
        if not chunk:
            break
        buffer.extend(chunk)
        if len(buffer) > limit:
            raise HTTPException(413, f"Скриншот больше {settings.reports_max_attachment_mb} МБ.")
    return bytes(buffer)


async def _parse_payload(request: Request) -> tuple[dict, bytes | None, str | None]:
    content_type = (request.headers.get("content-type") or "").lower()
    if "application/json" in content_type:
        try:
            raw = await request.json()
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(400, "Некорректный JSON") from exc
        if not isinstance(raw, dict):
            raise HTTPException(400, "Ожидается JSON-объект")
        return raw, None, None

    try:
        form = await request.form()
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(400, "Некорректная форма запроса") from exc
    data: dict = {}
    for key in _FIELD_KEYS:
        value = form.get(key)
        if isinstance(value, str):
            data[key] = value
    upload = form.get("attachment")
    if upload is not None and getattr(upload, "filename", None):
        return data, await _read_upload(upload), str(upload.filename)
    return data, None, None


@router.post(
    "",
    response_model=ReportPublicOut,
    dependencies=[Depends(require_pow_for_anon)],
    summary="Отправить жалобу на материал или баг-репорт",
)
async def create_report(
    request: Request,
    db: AsyncSession = Depends(get_db),
):
    # API-011: проверка Content-Length и rate-limit ДО вычитывания 10 МБ формы/файла в RAM.
    max_body = (max(1, int(settings.reports_max_attachment_mb)) + 2) * 1024 * 1024
    raw_cl = request.headers.get("content-length")
    if raw_cl is not None:
        try:
            if int(raw_cl) > max_body:
                raise HTTPException(
                    413, f"Скриншот больше {settings.reports_max_attachment_mb} МБ."
                )
        except ValueError as exc:
            raise HTTPException(400, "Некорректный Content-Length") from exc

    identity = resolve_rate_limit_identity(request)
    ip = identity.ip or None
    reporter_key = reporter_key_for(request, ip)
    decision = await report_rate_limiter.check(
        [f"report:{reporter_key}"],
        ip=ip,
        verified_tg=identity.is_verified_tg,
    )
    if not decision.allowed:
        minutes = max(1, (decision.retry_after + 59) // 60)
        raise HTTPException(
            429,
            f"Слишком много обращений: не более {settings.reports_rate_per_hour} в час. "
            f"Попробуйте через {minutes} мин.",
            headers={"Retry-After": str(max(1, decision.retry_after))},
        )

    data, attachment_data, attachment_name = await _parse_payload(request)

    kind = str(data.get("kind") or "").strip().lower()
    if kind not in KINDS:
        raise HTTPException(422, "kind должен быть material_report или bug_report")
    category = str(data.get("category") or "").strip().lower()
    allowed_categories = BUG_CATEGORIES if kind == "bug_report" else MATERIAL_CATEGORIES
    if category not in CATEGORIES or category not in allowed_categories:
        raise HTTPException(422, "Некорректная категория обращения")

    material_id: int | None = None
    raw_mid = data.get("material_id")
    if raw_mid not in (None, ""):
        try:
            material_id = int(raw_mid)
        except (TypeError, ValueError) as exc:
            raise HTTPException(422, "material_id должен быть числом") from exc
        if material_id <= 0 or material_id > _INT32_MAX:
            raise HTTPException(422, "material_id должен быть корректным целым (1..int32)")
    if kind == "material_report" and material_id is None:
        raise HTTPException(422, "Для жалобы на материал нужен material_id")
    if kind == "bug_report":
        material_id = None

    refusal = validate_report_description(data.get("description"))
    if refusal is not None:
        raise HTTPException(422, refusal)

    description = sanitize_description(data.get("description"))
    page_url = sanitize_page_url(data.get("page_url"))
    client_meta = sanitize_client_meta(data.get("client_meta"))

    attachment_key: str | None = None
    if attachment_data is not None:
        try:
            attachment_key = await save_attachment(attachment_data, attachment_name)
        except UgcRejected as exc:
            raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc

    async def _cleanup_attachment() -> None:
        if attachment_key:
            await stage_orphan_deletions_best_effort(
                [attachment_key], reason="report_create_rollback"
            )

    if material_id is not None:
        material = await reports_repo.get_material(db, material_id)
        if material is None or (material.moderation_status or "approved") != "approved":
            await reports_repo.rollback_session(db)
            await _cleanup_attachment()
            raise HTTPException(404, "Материал не найден")
        if await reports_repo.has_active_report(
            db, material_id=material_id, reporter_key=reporter_key
        ):
            await reports_repo.rollback_session(db)
            await _cleanup_attachment()
            raise HTTPException(
                409, "Вы уже отправляли жалобу на этот материал — она на проверке."
            )

    report = UserReport(
        kind=kind,
        material_id=material_id,
        category=category,
        description=description,
        page_url=page_url,
        client_meta=client_meta,
        attachment_key=attachment_key,
        reporter_key=reporter_key,
        status="open",
    )
    if kind == "material_report" and category == "broken_file" and material_id is not None:
        # CORE-002: проверка MinIO ДО открытия write-транзакции create_and_triage_report.
        broken_snap = await prepare_broken_file_snapshot(db, material_id)
        setattr(report, "_broken_file_snapshot", broken_snap)

    try:
        report = await reports_repo.create_and_triage_report(db, report)
        if report.status in ("auto_fixed", "auto_quarantined"):
            await bump_ai_cache_epoch()
    except Exception:
        await reports_repo.rollback_session(db)
        await _cleanup_attachment()
        raise

    return ReportPublicOut(
        id=report.id,
        kind=report.kind,
        material_id=report.material_id,
        category=report.category,
        status=report.status,
        created_at=report.created_at,
        message=user_message(report),
    )


@router.get(
    "/export.md",
    response_class=PlainTextResponse,
    response_model=None,
    dependencies=[Depends(require_admin)],
    summary="Сводка открытых багов и жалоб (Markdown, админ)",
)
async def reports_export_md(db: AsyncSession = Depends(get_db)):
    markdown = await export_markdown(db)
    return PlainTextResponse(markdown, media_type="text/markdown; charset=utf-8")


@router.get(
    "",
    response_model=list[ReportOut],
    dependencies=[Depends(require_admin)],
    summary="Список обращений (админ)",
)
async def list_reports(
    status: str | None = Query(default=None, max_length=32),
    kind: str | None = Query(default=None, max_length=32),
    limit: int = Query(default=50, ge=1, le=200),
    db: AsyncSession = Depends(get_db),
):
    if status and status not in STATUSES:
        raise HTTPException(400, f"Unknown report status: {status}")
    if kind and kind not in KINDS:
        raise HTTPException(400, f"Unknown report kind: {kind}")

    rows = await reports_repo.list_reports(db, status=status, kind=kind, limit=limit)
    return [report_to_dict(report, material_title) for report, material_title in rows]


@router.patch(
    "/{report_id}",
    response_model=ReportOut,
    dependencies=[Depends(require_admin)],
    summary="Закрыть/отклонить обращение, откатить карантин или удалить материал",
)
async def patch_report(
    report_id: PositiveInt32,
    payload: ReportResolve,
    db: AsyncSession = Depends(get_db),
):
    report = await reports_repo.get_report(db, report_id)
    if report is None:
        raise HTTPException(404, "Обращение не найдено")
    if payload.status not in ("resolved", "dismissed"):
        raise HTTPException(400, "status должен быть resolved или dismissed")
    if payload.delete_material and not report.material_id:
        raise HTTPException(400, "У обращения нет связанного материала")
    if payload.add_to_takedown_hashes and not report.material_id:
        raise HTTPException(400, "У обращения нет связанного материала")
    if payload.quarantine_material and payload.restore_material:
        raise HTTPException(400, "Нельзя одновременно скрыть и вернуть материал")
    selected_material_actions = sum(
        bool(flag)
        for flag in (
            payload.restore_material,
            payload.quarantine_material,
            payload.delete_material,
        )
    )
    if selected_material_actions > 1:
        raise HTTPException(
            400,
            "Выберите только одно действие с материалом: вернуть, скрыть в карантин или удалить",
        )
    if payload.restore_material and payload.add_to_takedown_hashes:
        raise HTTPException(
            400,
            "Нельзя одновременно вернуть материал из карантина и добавить его в takedown_hashes",
        )

    target_material_id = int(report.material_id) if report.material_id else None
    td_summary: dict[str, Any] | None = None
    if payload.add_to_takedown_hashes and target_material_id is not None:
        td_reason = (payload.resolution_note or f"Жалоба #{report_id}").strip()
        try:
            if payload.delete_material:
                td_summary = await takedown_service.takedown_material_and_register_hashes(
                    db,
                    material_id=target_material_id,
                    reason=td_reason,
                    source_report_id=int(report_id),
                    added_by="admin",
                    commit=False,
                    drain_outbox=False,
                )
            else:
                saved_hashes = await takedown_service.register_hashes_from_material(
                    db,
                    material_id=target_material_id,
                    reason=td_reason,
                    source_report_id=int(report_id),
                    added_by="admin",
                    commit=False,
                )
                td_summary = {
                    "added_hashes": len(saved_hashes),
                    "enqueued_deletes": 0,
                }
        except LookupError as exc:
            raise HTTPException(404, str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

        report = await reports_repo.get_report(db, report_id, populate_existing=True)
        if report is None:
            raise HTTPException(404, "Обращение не найдено")

    await resolve_report(
        db,
        report,
        status=payload.status,
        note=payload.resolution_note or "",
        restore_material=payload.restore_material,
        delete_material=(payload.delete_material and td_summary is None),
        quarantine_material=payload.quarantine_material,
    )
    if td_summary is not None:
        takedown_service.attach_takedown_to_report_log(report, td_summary)
    report = await reports_repo.commit_and_refresh(db, report)
    if payload.restore_material or payload.delete_material or payload.quarantine_material:
        await bump_ai_cache_epoch()
    if payload.delete_material:
        enq = int((td_summary or {}).get("enqueued_deletes") or 0)
        await drain_outbox_after_tx(limit=max(20, enq))

    material_title = None
    if report.material_id:
        material_title = await reports_repo.get_material_title(db, report.material_id)
    return report_to_dict(report, material_title)


__all__ = ["router"]
