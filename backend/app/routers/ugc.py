"""UGC-загрузка материалов: сайт (cookie) и Telegram-бот (X-Bot-Token).

Оба эндпоинта идут через один пайплайн `services/ugc_pipeline.ingest_ugc`,
поэтому все 5 слоёв защиты (лимиты → формат → дедуп → ПДн → карантин)
одинаковы для web и бота. Ответ всегда содержит `status`:
`pending` | `published` | `duplicate` | `rejected` и ссылку `url` на материал
(для дубля — на уже существующий).
"""
from __future__ import annotations

from pathlib import Path

from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    Header,
    HTTPException,
    Request,
    UploadFile,
)
from sqlalchemy.ext.asyncio import AsyncSession

from ..auth import current_user
from ..config import settings
from ..db import get_db
from ..deps import is_admin_token, require_bot_token
from ..models import AnonymousUser
from ..schemas_api import UgcUploadOut
from ..services.materials_service import normalize_course
from ..services.rate_limit import client_ip
from ..services.ugc_limits import LimitDecision, rate_limit_message, ugc_rate_limiter
from ..services.ugc_pipeline import UgcFile, ingest_ugc
from ..services.ugc_validation import UgcRejected
from ..services.upload_prefs import get_prefs_tg, owner_key_tg

router = APIRouter(prefix="/ugc", tags=["ugc"])
internal_router = APIRouter(prefix="/internal/ugc", tags=["ugc-internal"])

#: Читаем загрузку блоками (не поднимаем в RAM гигабайты).
CHUNK_SIZE = 1024 * 1024


async def _read_limited(file: UploadFile, limit: int) -> bytes:
    """Потоковое чтение файла с обрывом при превышении лимита UGC."""
    buffer = bytearray()
    while True:
        chunk = await file.read(CHUNK_SIZE)
        if not chunk:
            break
        buffer.extend(chunk)
        if len(buffer) > limit:
            raise UgcRejected(
                413, f"Файл «{file.filename or 'file.bin'}» больше {settings.ugc_max_file_mb} МБ."
            )
    return bytes(buffer)


def _idents(
    *,
    token_hash: str | None = None,
    tg_user_id: str | None = None,
    ip: str | None = None,
) -> list[str]:
    """Обезличенные идентификаторы для скользящего окна (HMAC для TG)."""
    idents: list[str] = []
    if token_hash:
        idents.append(f"user:{token_hash}")
    if tg_user_id:
        tg_key = owner_key_tg(tg_user_id)
        if tg_key:
            idents.append(tg_key)
    if ip:
        idents.append(f"ip:{ip}")
    return idents


def _raise_limit(decision: LimitDecision) -> None:
    raise HTTPException(
        status_code=429,
        detail=rate_limit_message(decision),
        headers={"Retry-After": str(max(1, decision.retry_after))},
    )


async def _read_payload(files: list[UploadFile] | None) -> list[UgcFile]:
    """Все файлы запроса: лимит на файл + суммарный предохранитель."""
    per_file = max(1, int(settings.ugc_max_file_mb)) * 1024 * 1024
    total_limit = max(1, int(settings.max_upload_request_mb)) * 1024 * 1024
    payload: list[UgcFile] = []
    total = 0
    for item in files or []:
        data = await _read_limited(item, per_file)
        total += len(data)
        if total > total_limit:
            raise UgcRejected(413, "Суммарный размер файлов слишком большой.")
        payload.append(
            UgcFile(
                filename=item.filename or "material.bin",
                data=data,
                content_type=item.content_type or "application/octet-stream",
            )
        )
    return payload


def _default_title(payload: list[UgcFile], title: str) -> str:
    """Пустой заголовок → имя первого файла без расширения (санитайзится ниже)."""
    if str(title or "").strip():
        return title
    if payload:
        return Path(payload[0].filename).stem[:200]
    return ""


@router.post(
    "/materials",
    response_model=UgcUploadOut,
    summary="Загрузить материал от студента (web, карантин)",
)
async def upload_ugc_web(
    request: Request,
    title: str = Form(""),
    description: str = Form(""),
    discipline: str = Form(""),
    institute: str = Form(""),
    course: int | None = Form(None),
    teacher: str = Form(""),
    type: str = Form("other"),
    tags: str = Form(""),
    institute_id: int | None = Form(None),
    subject_id: int | None = Form(None),
    teacher_id: int | None = Form(None),
    title_source: str = Form("manual"),
    files: list[UploadFile] = File(default=[]),
    db: AsyncSession = Depends(get_db),
    user: AnonymousUser = Depends(current_user),
    x_admin_token: str | None = Header(default=None, alias="X-Admin-Token"),
):
    """Слой 1 → 5: лимит, формат, дедуп, ПДн, `pending` (админ — сразу public)."""
    decision = await ugc_rate_limiter.check(
        _idents(token_hash=user.token_hash, ip=client_ip(request))
    )
    if not decision.allowed:
        _raise_limit(decision)

    payload = await _read_payload(files)
    auto_approve = bool(settings.ugc_autoapprove_admins and is_admin_token(x_admin_token))
    effective_title_source = (
        "manual" if str(title or "").strip() else "filename"
    )
    try:
        result = await ingest_ugc(
            db,
            title=_default_title(payload, title),
            description=description,
            discipline=discipline,
            institute=institute,
            course=normalize_course(course),
            teacher=teacher,
            type_=type or "other",
            tags=_parse_tags(tags),
            files=payload,
            uploader_hash=user.token_hash,
            uploader_kind="web",
            auto_approve=auto_approve,
            institute_id=institute_id,
            subject_id=subject_id,
            teacher_id=teacher_id,
            title_source=effective_title_source,
        )
    except UgcRejected as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    return result.as_dict()


@internal_router.post(
    "/materials",
    response_model=UgcUploadOut,
    dependencies=[Depends(require_bot_token)],
    summary="Загрузить материал из Telegram-бота (карантин)",
)
async def upload_ugc_bot(
    request: Request,
    title: str = Form(""),
    description: str = Form(""),
    discipline: str = Form(""),
    institute: str = Form(""),
    course: int | None = Form(None),
    teacher: str = Form(""),
    type: str = Form("other"),
    tags: str = Form(""),
    institute_id: int | None = Form(None),
    subject_id: int | None = Form(None),
    teacher_id: int | None = Form(None),
    #: 1 — дозаполнить институт/предмет из сохранённых предпочтений автора.
    use_prefs: int = Form(1),
    files: list[UploadFile] = File(default=[]),
    db: AsyncSession = Depends(get_db),
    x_tg_user_id: str | None = Header(default=None, alias="X-TG-User-Id"),
):
    """Тот же пайплайн, что у web; лимит — по обезличенному `tg_user_id` + IP."""
    decision = await ugc_rate_limiter.check(
        _idents(tg_user_id=x_tg_user_id, ip=client_ip(request))
    )
    if not decision.allowed:
        _raise_limit(decision)

    payload = await _read_payload(files)
    if use_prefs and (institute_id is None or subject_id is None):
        prefs = await get_prefs_tg(db, x_tg_user_id)
        if prefs:
            institute_id = institute_id or prefs.get("institute_id")
            subject_id = subject_id or prefs.get("subject_id")

    try:
        result = await ingest_ugc(
            db,
            title=_default_title(payload, title),
            description=description,
            discipline=discipline,
            institute=institute,
            course=normalize_course(course),
            teacher=teacher,
            type_=type or "other",
            tags=_parse_tags(tags),
            files=payload,
            uploader_hash=None,
            uploader_kind="bot",
            auto_approve=False,
            institute_id=institute_id,
            subject_id=subject_id,
            teacher_id=teacher_id,
        )
    except UgcRejected as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    return result.as_dict()


__all__ = ["internal_router", "router"]


def _parse_tags(tags: str | None) -> list[str]:
    return [part.strip() for part in str(tags or "").split(",") if part.strip()]
