"""Жалобы на материалы и баг-репорты: приём от пользователей и админ-ручки.

* `POST /reports` — анонимный приём (JSON или multipart с `attachment`):
  лимит 5/час, защита от повторной жалобы, magic bytes + EXIF-очистка
  скриншота, санитизация ПДн в описании, безопасный авто-триаж
  (`reports_service.triage_report`).
* `GET /reports` — список под `X-Admin-Token` (`require_admin`).
* `GET /reports/export.md` — компактная сводка открытых багов/жалоб.
* `PATCH /reports/{id}` — `resolved`/`dismissed`, опции `restore_material`
  (откат карантина из `auto_action_log`) и `delete_material` (удаление файлов
  из MinIO по подтверждению админа).
"""
from __future__ import annotations

from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..config import settings
from ..db import get_db
from ..deps import require_admin
from ..models import Material, UserReport
from ..services.ai_cache import bump_ai_cache_epoch
from ..services.outbox import stage_orphan_deletions_best_effort
from ..services.rate_limit import client_ip
from ..worker_relay import drain_outbox_best_effort
from ..services.text_safety import NulSafeModel
from ..services.reports_service import (
    ACTIVE_STATUSES,
    BUG_CATEGORIES,
    CATEGORIES,
    KINDS,
    MATERIAL_CATEGORIES,
    STATUSES,
    export_markdown,
    report_rate_limiter,
    report_to_dict,
    reporter_key_for,
    resolve_report,
    sanitize_client_meta,
    sanitize_description,
    sanitize_page_url,
    save_attachment,
    triage_report,
    user_message,
    validate_report_description,
)
from ..services.ugc_validation import UgcRejected

router = APIRouter(prefix="/reports", tags=["reports"])

_FIELD_KEYS = ("kind", "category", "description", "material_id", "page_url", "client_meta")


class ReportPublicOut(BaseModel):
    """Публичный ответ `POST /reports` (W0-01, P0-08): без `auto_action_log` и `attachment_key`."""

    id: int
    kind: str
    material_id: int | None = None
    category: str
    status: str
    created_at: datetime | None = None
    message: str


class ReportOut(BaseModel):
    """Полное представление обращения для админских ручек (`GET /reports`, `PATCH /reports/{id}`)."""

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
    #: Ручной карантин (`pending`) с сохранением прежних значений для отката.
    quarantine_material: bool = False


async def _read_upload(upload) -> bytes:
    """Читает вложение блоками с обрывом при превышении лимита скриншота."""
    limit = max(1, int(settings.reports_max_attachment_mb)) * 1024 * 1024
    buffer = bytearray()
    while True:
        chunk = await upload.read(1024 * 1024)
        if not chunk:
            break
        buffer.extend(chunk)
        if len(buffer) > limit:
            raise HTTPException(
                413, f"Скриншот больше {settings.reports_max_attachment_mb} МБ."
            )
    return bytes(buffer)


async def _parse_payload(request: Request) -> tuple[dict, bytes | None, str | None]:
    """Поддерживает JSON и multipart/form-data (опциональный `attachment`)."""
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
    summary="Отправить жалобу на материал или баг-репорт",
)
async def create_report(
    request: Request,
    db: AsyncSession = Depends(get_db),
):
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
        if material_id <= 0:
            raise HTTPException(422, "material_id должен быть положительным")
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

    ip = client_ip(request)
    reporter_key = reporter_key_for(request, ip)
    idents = [f"report:{reporter_key}"] + ([f"ip:{ip}"] if ip else [])
    decision = await report_rate_limiter.check(idents)
    if not decision.allowed:
        minutes = max(1, (decision.retry_after + 59) // 60)
        raise HTTPException(
            429,
            f"Слишком много обращений: не более {settings.reports_rate_per_hour} в час. "
            f"Попробуйте через {minutes} мин.",
            headers={"Retry-After": str(max(1, decision.retry_after))},
        )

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
        material = await db.get(Material, material_id)
        if material is None:
            await db.rollback()
            await _cleanup_attachment()
            raise HTTPException(404, "Материал не найден")
        if (material.moderation_status or "approved") != "approved":
            # Не подтверждаем существование скрытого материала (404 как у карточки).
            await db.rollback()
            await _cleanup_attachment()
            raise HTTPException(404, "Материал не найден")
        existing = (
            await db.execute(
                select(UserReport.id)
                .where(
                    UserReport.material_id == material_id,
                    UserReport.reporter_key == reporter_key,
                    UserReport.status.in_(ACTIVE_STATUSES),
                )
                .limit(1)
            )
        ).scalar_one_or_none()
        if existing is not None:
            await db.rollback()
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
    db.add(report)
    try:
        await db.flush()
        await triage_report(db, report)
        await db.commit()
        if report.status in ("auto_fixed", "auto_quarantined"):
            await bump_ai_cache_epoch()
        await db.refresh(report)
    except Exception:
        await db.rollback()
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
    status: str | None = Query(default=None, description="open|auto_fixed|auto_quarantined|resolved|dismissed"),
    kind: str | None = Query(default=None, description="material_report|bug_report"),
    limit: int = Query(default=50, ge=1, le=200),
    db: AsyncSession = Depends(get_db),
):
    if status and status not in STATUSES:
        raise HTTPException(400, f"Unknown report status: {status}")
    if kind and kind not in KINDS:
        raise HTTPException(400, f"Unknown report kind: {kind}")

    stmt = select(UserReport, Material.title).outerjoin(
        Material, Material.id == UserReport.material_id
    )
    if status:
        stmt = stmt.where(UserReport.status == status)
    if kind:
        stmt = stmt.where(UserReport.kind == kind)
    stmt = stmt.order_by(UserReport.created_at.desc(), UserReport.id.desc()).limit(limit)
    rows = (await db.execute(stmt)).all()
    return [report_to_dict(report, material_title) for report, material_title in rows]


@router.patch(
    "/{report_id}",
    response_model=ReportOut,
    dependencies=[Depends(require_admin)],
    summary="Закрыть/отклонить обращение, откатить карантин или удалить материал",
)
async def patch_report(
    report_id: int,
    payload: ReportResolve,
    db: AsyncSession = Depends(get_db),
):
    report = await db.get(UserReport, report_id)
    if report is None:
        raise HTTPException(404, "Обращение не найдено")
    if payload.status not in ("resolved", "dismissed"):
        raise HTTPException(400, "status должен быть resolved или dismissed")
    if payload.delete_material and not report.material_id:
        raise HTTPException(400, "У обращения нет связанного материала")
    if payload.quarantine_material and payload.restore_material:
        raise HTTPException(400, "Нельзя одновременно скрыть и вернуть материал")

    await resolve_report(
        db,
        report,
        status=payload.status,
        note=payload.resolution_note or "",
        restore_material=payload.restore_material,
        delete_material=payload.delete_material,
        quarantine_material=payload.quarantine_material,
    )
    await db.commit()
    if payload.restore_material or payload.delete_material or payload.quarantine_material:
        await bump_ai_cache_epoch()
    if payload.delete_material:
        await drain_outbox_best_effort()
    await db.refresh(report)

    material_title = None
    if report.material_id:
        material_title = (
            await db.execute(select(Material.title).where(Material.id == report.material_id))
        ).scalar_one_or_none()
    return report_to_dict(report, material_title)


__all__ = ["router"]


