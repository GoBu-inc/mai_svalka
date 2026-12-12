"""Материалы: каталог, карточка, скачивание файлов, переиндексация.

Изменения относительно исходной версии (доводка перед Фазой 4 UI):
* появился `GET /materials` — каталог с фильтрами и пагинацией (раньше был только POST);
* `status`/`error_message` отдаются наружу — UI видит `failed`/`processing`;
* скачивание собирает RFC 6266-заголовок (`filename*` + ASCII-фолбэк) и считает
  `downloads`;
* `PATCH`/`reprocess` закрыты `require_admin` (раньше править мог кто угодно);
* переиндексация ставит в очередь любой поддерживаемый формат, а не только PDF.
"""
import re

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import StreamingResponse
from pydantic import BaseModel
from sqlalchemy import func, or_, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from .. import storage
from ..auth import current_user
from ..config import settings
from ..db import get_db
from ..deps import require_admin
from ..models import AnonymousUser, Material, MaterialFile
from ..schemas import MaterialFileOut, MaterialListOut, MaterialOut, MaterialPageOut
from ..services import extractors
from ..services.downloads import content_disposition
from ..services.like_utils import LIKE_ESCAPE, contains_pattern
from ..services.material_types import normalize_material_type
from ..services.materials_service import create_material_record, resolve_material_links
from ..services.privacy import (
    is_anonymous_material,
    neutral_anonymous_filename,
    public_tags,
)
from ..services.rate_limit import client_ip, upload_rate_limiter

router = APIRouter(prefix="/materials", tags=["materials"])

STATUSES = ("processing", "ready", "failed")
#: Единственный MIME, который отдаём `inline` (PDF читается в браузере).
INLINE_MIME = "application/pdf"

# Студенческие сокращения → основы слов для русского FTS.
# «методичка» в базе не встречается, а «Методические указания…» — да: без
# расширения запроса `plainto_tsquery('russian', 'методичка')` не находит ничего.
QUERY_SYNONYMS: dict[str, str] = {
    "методичк": "методическ",
    "методич": "методическ",
    "лаба": "лабораторн",
    "лабы": "лабораторн",
    "лабе": "лабораторн",
    "лабу": "лабораторн",
    "лаб": "лабораторн",
    "лабораторк": "лабораторн",
    "курсач": "курсов",
    "курсовик": "курсов",
    "курсов": "курсов",
    "домашк": "домашн",
    "домашн": "домашн",
    "дз": "домашн",
    "лекц": "лекци",
    "лекция": "лекци",
    "лекции": "лекци",
    "шпор": "билет",
    "билеты": "билет",
}


def _expand_query_terms(raw: str) -> list[str]:
    """Дополнительные основы для FTS: «методичка» → «методическ», «лаба» → «лабораторн»."""
    words = re.findall(r"[а-яёa-z0-9]+", raw.lower().replace("ё", "е"))
    extra: list[str] = []
    for word in words:
        for stem, token in QUERY_SYNONYMS.items():
            if word.startswith(stem) and token not in extra:
                extra.append(token)
    return extra


class MaterialUpdate(BaseModel):
    title: str | None = None
    description: str | None = None
    discipline: str | None = None
    institute: str | None = None
    course: int | None = None
    semester: int | None = None
    teacher: str | None = None
    type: str | None = None
    # Явная привязка к дереву знаний (альтернатива текстовым полям).
    institute_id: int | None = None
    subject_id: int | None = None
    teacher_id: int | None = None


def _to_list(m: Material) -> MaterialListOut:
    return MaterialListOut(
        id=m.id,
        title=m.title,
        teacher=m.teacher or "",
        discipline=m.discipline or "",
        institute=m.institute or "",
        type=m.type,
        tags=public_tags(m.tags or []),
        score=m.score or 0,
        downloads=m.downloads or 0,
        status=m.status or "ready",
        course=m.course,
        created_at=m.created_at,
    )


def _to_out(m: Material) -> MaterialOut:
    return MaterialOut(
        id=m.id, title=m.title, description=m.description,
        discipline=m.discipline, institute=m.institute,
        course=m.course, semester=m.semester, teacher=m.teacher,
        type=m.type, tags=public_tags(m.tags), score=m.score, views=m.views,
        downloads=m.downloads, created_at=m.created_at,
        institute_id=m.institute_id, subject_id=m.subject_id, teacher_id=m.teacher_id,
        status=m.status or "ready", error_message=m.error_message, updated_at=m.updated_at,
        files=[
            MaterialFileOut(
                id=f.id, filename=f.filename, size=f.size,
                mime_type=f.mime_type, url=f"/api/materials/download/{f.storage_key}",
            ) for f in m.files
        ],
    )

@router.post("", response_model=MaterialOut, status_code=201)
async def create_material(
    request: Request,
    title: str = Form(..., min_length=1, max_length=200),
    description: str = Form(""),
    discipline: str = Form(""),
    institute: str = Form(""),
    course: int | None = Form(None),
    semester: int | None = Form(None),
    teacher: str = Form(""),
    type: str = Form("other"),
    tags: str = Form(""),
    files: list[UploadFile] = File(default=[]),
    institute_id: int | None = Form(None),
    subject_id: int | None = Form(None),
    teacher_id: int | None = Form(None),
    db: AsyncSession = Depends(get_db),
    user: AnonymousUser = Depends(current_user),
):
    """Анонимная загрузка материала.

    Аудит 12.12.2026 (P2-9): добавлены лимит файлов (5), `title` ≤ 200 символов
    и лимитер `upload_rate_limiter` (10 загрузок/час на cookie, 30/час на IP).
    """
    decision = await upload_rate_limiter.check(
        token=user.token_hash, ip=client_ip(request)
    )
    if not decision.allowed:
        raise HTTPException(
            status_code=429,
            detail=(
                "Слишком много загрузок. "
                "Лимит: 10 в час на пользователя, 30 в час на адрес, 200 в сутки."
            ),
            headers={"Retry-After": str(max(1, decision.retry_after))},
        )

    max_files = max(1, int(settings.max_upload_files))
    if len(files or []) > max_files:
        raise HTTPException(
            status_code=400,
            detail=f"За одну загрузку можно приложить не больше {max_files} файлов",
        )

    tag_list = [t.strip() for t in tags.split(",") if t.strip()]
    limit_bytes = max(1, settings.max_upload_mb) * 1024 * 1024

    payload: list[tuple[str, bytes, str]] = []
    for f in files or []:
        data = await f.read()
        if len(data) > limit_bytes:
            raise HTTPException(
                413,
                f"Файл {f.filename or 'file.bin'} больше {settings.max_upload_mb} МБ",
            )
        payload.append(
            (
                f.filename or "file.bin",
                data,
                f.content_type or "application/octet-stream",
            )
        )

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
        uploader_hash=user.token_hash,
        files=payload,
        institute_id=institute_id,
        subject_id=subject_id,
        teacher_id=teacher_id,
    )

    result = await db.execute(
        select(Material).where(Material.id == saved.material_id).options(selectinload(Material.files))
    )
    return _to_out(result.scalar_one())


@router.get("", response_model=MaterialPageOut, summary="Каталог материалов (фильтры + пагинация)")
async def list_materials(
    q: str | None = Query(default=None, max_length=200, description="поиск по названию/описанию/автору"),
    status: str | None = Query(default=None, description="ready|processing|failed"),
    type: str | None = Query(default=None, description="lecture|lab|test|exam|report|homework|coursework|other"),
    institute_id: int | None = Query(default=None, ge=1),
    subject_id: int | None = Query(default=None, ge=1),
    no_subject: bool = Query(
        default=False,
        description="только материалы института без предмета (subject_id IS NULL)",
    ),
    teacher_id: int | None = Query(default=None, ge=1),
    course: int | None = Query(default=None, ge=1, le=6),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    db: AsyncSession = Depends(get_db),
):
    """Лента/каталог для UI: единственный эндпоинт материалов с `total/page/page_size`."""
    stmt = select(Material)

    if status:
        if status not in STATUSES:
            raise HTTPException(400, f"Unknown status: {status}")
        stmt = stmt.where(Material.status == status)
    if type:
        normalized = normalize_material_type(type)
        if normalized is None:
            raise HTTPException(400, f"Unknown material type: {type}")
        stmt = stmt.where(Material.type == normalized)
    if institute_id is not None:
        stmt = stmt.where(Material.institute_id == institute_id)
    if subject_id is not None:
        stmt = stmt.where(Material.subject_id == subject_id)
    if no_subject:
        # Карточка «Без предмета (N)» в дереве знаний (P1-3).
        stmt = stmt.where(Material.subject_id.is_(None))
    if teacher_id is not None:
        stmt = stmt.where(Material.teacher_id == teacher_id)
    if course is not None:
        stmt = stmt.where(Material.course == course)
    if q and q.strip():
        raw = q.strip()
        # P2-5: `%` и `_` экранируются, иначе `q=%` возвращал всю базу.
        pattern = contains_pattern(raw)
        words = re.findall(r"[а-яёa-z0-9]+", raw.lower().replace("ё", "е"))[:8]

        # 1) Кириллический ILIKE по всем текстовым полям (+ каждое слово отдельно:
        #    «методичка физика» находит «Методические указания … по физике»).
        like_clauses = [
            Material.title.ilike(pattern, escape=LIKE_ESCAPE),
            Material.description.ilike(pattern, escape=LIKE_ESCAPE),
            Material.discipline.ilike(pattern, escape=LIKE_ESCAPE),
            Material.teacher.ilike(pattern, escape=LIKE_ESCAPE),
        ]
        for word in words:
            word_pattern = contains_pattern(word)
            like_clauses.append(Material.title.ilike(word_pattern, escape=LIKE_ESCAPE))
            like_clauses.append(Material.discipline.ilike(word_pattern, escape=LIKE_ESCAPE))
            like_clauses.append(Material.teacher.ilike(word_pattern, escape=LIKE_ESCAPE))

        # 2) Русский FTS с расширением студенческих сокращений.
        #    ВАЖНО: `plainto_tsquery` склеивает слова через AND, поэтому «методичка»
        #    И «методическ» одновременно никогда не совпадут. Собираем OR-запрос:
        #    «методичка | методическ» → достаточно любого терма.
        fts_terms = list(dict.fromkeys(words + _expand_query_terms(raw)))
        or_clauses: list = list(like_clauses)
        if fts_terms:
            fts_query = " | ".join(fts_terms)
            or_clauses.append(
                text("search_tsv @@ to_tsquery('russian', :fts_q)").bindparams(
                    fts_q=fts_query
                )
            )
            or_clauses.append(
                text(
                    "to_tsvector('russian', coalesce(title,'') || ' ' || "
                    "coalesce(description,'') || ' ' || coalesce(discipline,'') || ' ' || "
                    "coalesce(teacher,'')) @@ to_tsquery('russian', :fts_doc)"
                ).bindparams(fts_doc=fts_query)
            )

        stmt = stmt.where(or_(*or_clauses))

    total = (await db.execute(select(func.count()).select_from(stmt.subquery()))).scalar_one()
    rows = (
        await db.execute(
            stmt.order_by(Material.created_at.desc(), Material.id.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
    ).scalars().all()

    return MaterialPageOut(
        items=[_to_list(m) for m in rows], total=int(total), page=page, page_size=page_size
    )


@router.patch("/{mid}", response_model=MaterialOut, dependencies=[Depends(require_admin)])
async def update_material(
    mid: int,
    data: MaterialUpdate,
    db: AsyncSession = Depends(get_db),
):
    """Ручная правка карточки. Раньше была без авторизации — правил кто угодно."""
    m = await db.get(Material, mid)
    if not m:
        raise HTTPException(404, "Material not found")

    update_data = data.model_dump(exclude_unset=True)
    for key, value in update_data.items():
        setattr(m, key, value)

    # Если менялись поля дерева — пересчитываем привязку (ID ↔ канонический текст).
    tree_fields = {"institute", "discipline", "teacher", "institute_id", "subject_id", "teacher_id"}
    if tree_fields & set(update_data):
        links = await resolve_material_links(
            db,
            institute_id=m.institute_id,
            subject_id=m.subject_id,
            teacher_id=m.teacher_id,
            institute=m.institute or "",
            discipline=m.discipline or "",
            teacher=m.teacher or "",
        )
        m.institute_id, m.subject_id, m.teacher_id = (
            links.institute_id,
            links.subject_id,
            links.teacher_id,
        )
        m.institute, m.discipline, m.teacher = links.institute, links.discipline, links.teacher

    # Обновляем FTS-индекс после изменения
    await db.execute(text("""
        UPDATE materials
        SET search_tsv = to_tsvector('russian', coalesce(title,'') || ' ' || coalesce(description,'') || ' ' || coalesce(discipline,''))
        WHERE id = :id
    """), {"id": mid})

    await db.commit()

    result = await db.execute(
        select(Material).where(Material.id == mid).options(selectinload(Material.files))
    )
    return _to_out(result.scalar_one())


@router.get("/download/{key:path}", summary="Скачивание файла материала")
async def download_file(
    key: str,
    download: bool = Query(default=False, description="True — отдать как вложение (attachment)"),
    db: AsyncSession = Depends(get_db),
):
    """Отдаёт файл из MinIO. Заголовок по RFC 6266: `filename*` + ASCII-фолбэк."""
    row = (
        await db.execute(
            select(MaterialFile, Material)
            .join(Material, Material.id == MaterialFile.material_id)
            .where(MaterialFile.storage_key == key)
        )
    ).first()

    if not row:
        raise HTTPException(404, "File not found")

    file_record, material = row

    try:
        response = storage.client().get_object(settings.minio_bucket, key)
    except Exception:
        raise HTTPException(404, "File not found in storage")

    # PDF удобнее читать в браузере, всё остальное — скачивать.
    inline = bool(not download and (file_record.mime_type or "") == INLINE_MIME)
    # Студенческий архив: в HTTP-заголовок не должно попасть ни ФИО, ни шифр
    # группы — ни в `filename*`, ни в ASCII-фолбэке (аудит 11.12.2026, P0-3).
    display_name = file_record.filename
    if is_anonymous_material(material.tags):
        extension = ""
        if display_name and "." in display_name:
            extension = display_name.rsplit(".", 1)[-1]
        display_name = neutral_anonymous_filename(material.id, extension)
    headers = {"Content-Disposition": content_disposition(display_name, inline=inline)}
    # Значения из ORM читаем ДО commit: после UPDATE объект может быть помечен
    # устаревшим, а ленивая догрузка в AsyncSession → MissingGreenlet.
    media_type = file_record.mime_type
    try:
        content_length = response.headers.get("Content-Length")
    except Exception:  # noqa: BLE001 — у некоторых ответов нет headers
        content_length = None
    if content_length:
        headers["Content-Length"] = str(content_length)

    def iter_file():
        try:
            for chunk in response.stream(64 * 1024):
                yield chunk
        finally:
            response.close()
            response.release_conn()

    # Счётчик скачиваний: раньше `downloads` всегда оставался нулём.
    await db.execute(
        update(Material)
        .where(Material.id == file_record.material_id)
        .values(downloads=Material.downloads + 1)
    )
    await db.commit()

    return StreamingResponse(iter_file(), media_type=media_type, headers=headers)


@router.get("/{mid}", response_model=MaterialOut)
async def get_material(mid: int, db: AsyncSession = Depends(get_db)):
    m = (await db.execute(
        select(Material).where(Material.id == mid).options(selectinload(Material.files))
    )).scalar_one_or_none()
    if not m:
        raise HTTPException(404)

    # Ответ собираем ДО инкремента просмотров: ORM-UPDATE помечает `updated_at`
    # устаревшим (onupdate=func.now()), а ленивая догрузка атрибута в AsyncSession
    # падает с `MissingGreenlet` — из-за этого `/materials/{id}` отдавал 500.
    payload = _to_out(m)

    await db.execute(update(Material).where(Material.id == mid).values(views=Material.views + 1))
    await db.commit()

    payload.views += 1
    return payload


@router.post("/{mid}/reprocess", dependencies=[Depends(require_admin)])
async def reprocess_material(mid: int, db: AsyncSession = Depends(get_db)):
    """Переиндексация: PDF/DOCX/TXT/MD (и `.doc` → честная пометка без чанков).

    Статус `processing` ставится только если хотя бы один файл реально попал в
    очередь — раньше для `.doc`/`.docx` материал навсегда оставался в `processing`.
    """
    m = await db.get(Material, mid)
    if not m:
        raise HTTPException(404, "Material not found")

    files = (await db.execute(
        select(MaterialFile).where(MaterialFile.material_id == mid).order_by(MaterialFile.id)
    )).scalars().all()
    if not files:
        raise HTTPException(400, "No files found for this material")

    queued: list[str] = []
    for f in files:
        kind = extractors.detect_kind(f.filename, f.mime_type)
        if kind not in extractors.INDEXABLE_KINDS:
            continue
        from ..worker import process_document

        process_document.delay(m.id, f.storage_key)
        queued.append(f.filename)

    if not queued:
        raise HTTPException(
            400, "Нет файлов, поддерживаемых для индексации (.pdf/.docx/.txt/.doc)"
        )

    m.status = "processing"
    m.error_message = None
    await db.commit()

    return {
        "status": "ok",
        "queued": queued,
        "message": f"Reprocessing started for {len(queued)} file(s)",
    }

