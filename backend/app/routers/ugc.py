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
from ..deps import is_admin_token, require_bot_token, require_tg_user_id
from ..models import AnonymousUser
from ..repositories import auth_repo
from ..schemas_api import UgcUploadOut
from ..services.materials_service import normalize_course
from ..services.pow_service import require_pow_for_anon
from ..services.text_safety import has_unsafe_chars
from ..services.tg_identity import hash_token, resolve_rate_limit_identity, tg_anon_token
from ..services.ugc_limits import LimitDecision, rate_limit_message, ugc_rate_limiter
from ..services.ugc_pipeline import UgcFile, ingest_ugc
from ..services.ugc_validation import UgcRejected
from ..services.upload_prefs import get_prefs_tg, owner_key_tg
from ..services.upload_stream import SpooledUpload, close_spools, spool_upload_file

router = APIRouter(prefix="/ugc", tags=["ugc"])
internal_router = APIRouter(prefix="/internal/ugc", tags=["ugc-internal"])

#: Читаем загрузку блоками (не поднимаем в RAM гигабайты).
CHUNK_SIZE = 1024 * 1024
_MAX_INT32 = 2_147_483_647


def _validate_ugc_form_inputs(
    *,
    texts: tuple[str, ...],
    ids: tuple[int | None, ...],
    course: int | None,
) -> None:
    for item in texts:
        if has_unsafe_chars(item):
            raise HTTPException(status_code=422, detail="Недопустимые символы в форме")
    for val in ids:
        if val is not None and (val < 1 or val > _MAX_INT32):
            raise HTTPException(status_code=422, detail="Идентификатор вне диапазона int32")
    if course is not None and (course < 0 or course > _MAX_INT32):
        raise HTTPException(status_code=422, detail="Курс вне допустимого диапазона")


async def _read_payload(files: list[UploadFile] | None) -> tuple[list[UgcFile], list[SpooledUpload]]:
    """Все файлы запроса потоково через `SpooledTemporaryFile` с общим лимитом."""
    per_file = max(1, int(settings.ugc_max_file_mb)) * 1024 * 1024
    total_limit = max(1, int(settings.max_upload_request_mb)) * 1024 * 1024
    payload: list[UgcFile] = []
    spools: list[SpooledUpload] = []
    total = 0
    try:
        for item in files or []:
            spooled = await spool_upload_file(
                item,
                limit_bytes=per_file,
                on_limit_error=lambda _lim, fname: UgcRejected(
                    413, f"Файл «{fname}» больше {settings.ugc_max_file_mb} МБ."
                ),
            )
            spools.append(spooled)
            total += spooled.size
            if total > total_limit:
                raise UgcRejected(413, "Суммарный размер файлов слишком большой.")
            payload.append(
                UgcFile(
                    filename=spooled.filename,
                    content_type=spooled.content_type,
                    spool=spooled,
                )
            )
        return payload, spools
    except Exception:
        close_spools(spools)
        raise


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
    dependencies=[Depends(require_pow_for_anon)],
    summary="Загрузить материал от студента (web, карантин)",
)
async def upload_ugc_web(
    request: Request,
    title: str = Form("", max_length=300),
    description: str = Form("", max_length=5000),
    discipline: str = Form("", max_length=200),
    institute: str = Form("", max_length=200),
    course: int | None = Form(None),
    teacher: str = Form("", max_length=200),
    type: str = Form("other", max_length=32),
    tags: str = Form("", max_length=500),
    institute_id: int | None = Form(None),
    subject_id: int | None = Form(None),
    teacher_id: int | None = Form(None),
    title_source: str = Form("manual", max_length=32),
    files: list[UploadFile] = File(default=[]),
    db: AsyncSession = Depends(get_db),
    user: AnonymousUser = Depends(current_user),
    x_admin_token: str | None = Header(default=None, alias="X-Admin-Token"),
):
    """Слой 1 → 5: лимит, формат, дедуп, ПДн, `pending` (админ — сразу public)."""
    _validate_ugc_form_inputs(
        texts=(title, description, discipline, institute, teacher, type, tags, title_source),
        ids=(institute_id, subject_id, teacher_id),
        course=course,
    )
    identity = resolve_rate_limit_identity(request)
    idents = (
        _idents(tg_user_id=str(identity.tg_user_id))
        if identity.is_verified_tg
        else _idents(token_hash=user.token_hash)
    )
    decision = await ugc_rate_limiter.check(
        idents,
        ip=identity.ip or None,
        verified_tg=identity.is_verified_tg,
    )
    if not decision.allowed:
        _raise_limit(decision)

    spools: list[SpooledUpload] = []
    try:
        payload, spools = await _read_payload(files)
        auto_approve = bool(settings.ugc_autoapprove_admins and is_admin_token(x_admin_token))
        effective_title_source = (
            "manual" if str(title or "").strip() else "filename"
        )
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
    finally:
        close_spools(spools)
    return result.as_dict()


@internal_router.post(
    "/materials",
    response_model=UgcUploadOut,
    dependencies=[Depends(require_bot_token)],
    summary="Загрузить материал из Telegram-бота (карантин)",
)
async def upload_ugc_bot(
    request: Request,
    title: str = Form("", max_length=300),
    description: str = Form("", max_length=5000),
    discipline: str = Form("", max_length=200),
    institute: str = Form("", max_length=200),
    course: int | None = Form(None),
    teacher: str = Form("", max_length=200),
    type: str = Form("other", max_length=32),
    tags: str = Form("", max_length=500),
    institute_id: int | None = Form(None),
    subject_id: int | None = Form(None),
    teacher_id: int | None = Form(None),
    #: 1 — дозаполнить институт/предмет из сохранённых предпочтений автора.
    use_prefs: int = Form(1),
    files: list[UploadFile] = File(default=[]),
    db: AsyncSession = Depends(get_db),
    tg_user_id: int = Depends(require_tg_user_id),
):
    """Тот же пайплайн, что у web; лимит — по обезличенному `tg_user_id` + IP."""
    _validate_ugc_form_inputs(
        texts=(title, description, discipline, institute, teacher, type, tags),
        ids=(institute_id, subject_id, teacher_id),
        course=course,
    )
    identity = resolve_rate_limit_identity(request)
    decision = await ugc_rate_limiter.check(
        _idents(tg_user_id=str(tg_user_id)),
        ip=identity.ip or None,
        verified_tg=identity.is_verified_tg,
    )
    if not decision.allowed:
        _raise_limit(decision)

    tg_token_hash = hash_token(tg_anon_token(tg_user_id))
    spools: list[SpooledUpload] = []
    try:
        payload, spools = await _read_payload(files)
        if use_prefs and (institute_id is None or subject_id is None):
            prefs = await get_prefs_tg(db, tg_user_id)
            if prefs:
                institute_id = institute_id or prefs.get("institute_id")
                subject_id = subject_id or prefs.get("subject_id")

        await auth_repo.upsert_anon_user_if_missing(db, tg_token_hash)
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
            uploader_hash=tg_token_hash,
            uploader_kind="bot",
            auto_approve=False,
            institute_id=institute_id,
            subject_id=subject_id,
            teacher_id=teacher_id,
        )
    except UgcRejected as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    finally:
        close_spools(spools)
    return result.as_dict()


__all__ = ["internal_router", "router"]


def _parse_tags(tags: str | None) -> list[str]:
    return [part.strip() for part in str(tags or "").split(",") if part.strip()]
