"""Внутренний эндпоинт приёма файлов от сервиса `scraper`.

Не публикуется наружу: доступен только из docker-сети и защищён X-Ingest-Token.
Переиспользует единый пайплайн MinIO + БД + Celery (OCR/RAG).
"""
import re

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile, status
from sqlalchemy.ext.asyncio import AsyncSession

from ..config import settings
from ..db import get_db
from ..deps import require_ingest_token
from ..services.materials_service import compute_hashes, create_material_record, find_duplicate_file
from ..services import material_naming
from ..services.privacy import (
    ANONYMOUS_TAG,
    clean_placeholder,
    sanitize_filename,
    sanitize_title,
)
from ..services.teacher_verify import verify_author

router = APIRouter(prefix="/internal", tags=["internal"])

#: Ссылка в описании (`Автоматически собрано: https://…`) — для студенческих
#: архивов её быть не должно: ник и URL личного репозитория не раскрываем.
_URL_IN_TEXT_RE = re.compile(r"(?:https?://|www\.)\S+", re.IGNORECASE)

#: Размер блока при потоковом чтении загруженного файла (C-1/H-4).
CHUNK_SIZE = 1024 * 1024


async def _read_upload_limited(file: UploadFile, limit_bytes: int) -> bytes:
    """Потоково читает файл блоками, обрывая чтение при превышении лимита.

    Аудит Фазы 10 (C-1): раньше `await file.read()` поднимал в RAM весь файл
    (гигабайты при массовом сборе). Теперь читаем кусками и не выходим за
    `max_upload_mb`, лишние блоки не материализуются.
    """
    buffer = bytearray()
    while True:
        chunk = await file.read(CHUNK_SIZE)
        if not chunk:
            break
        buffer.extend(chunk)
        if len(buffer) > limit_bytes:
            raise HTTPException(
                status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                f"Файл {file.filename or 'file.bin'} больше {limit_bytes // (1024 * 1024)} МБ",
            )
    return bytes(buffer)


def _neutral_description(description: str) -> str:
    """Описание студенческого материала без URL (иначе — нейтральная метка)."""
    cleaned = _URL_IN_TEXT_RE.sub("", description or "").strip(" .;,-–—")
    return cleaned or "Открытый студенческий архив МАИ"


@router.post("/ingest/material", dependencies=[Depends(require_ingest_token)])
async def ingest_material(
    title: str = Form(...),
    description: str = Form(""),
    discipline: str = Form(""),
    institute: str = Form(""),
    course: int | None = Form(None),
    teacher: str = Form(""),
    type: str = Form("other"),
    source_url: str = Form(""),
    file_sha256: str | None = Form(None),
    institute_id: int | None = Form(None),
    subject_id: int | None = Form(None),
    teacher_id: int | None = Form(None),
    is_anonymous_source: int = Form(0),
    tags: str = Form(""),
    file: UploadFile = File(...),
    db: AsyncSession = Depends(get_db),
):
    """Принимает найденный парсером файл и запускает стандартную обработку.

    Возвращает `duplicate=true` + `material_id`, если файл уже есть в библиотеке.

    `is_anonymous_source=1` — материал из студенческого архива: ставится служебный
    тег `anonymous-source` (worker чистит текст до записи чанков), а URL источника
    в описание не попадает.
    """
    anonymous = bool(is_anonymous_source)
    # M-3: плейсхолдеры (`[пусто]`, `пусто`, `-`, `None`, `null`, `N/A`) → пусто.
    title = clean_placeholder(title)
    description = clean_placeholder(description)
    discipline = clean_placeholder(discipline)
    teacher = clean_placeholder(teacher)
    limit_bytes = max(1, int(settings.max_upload_mb)) * 1024 * 1024
    data = await _read_upload_limited(file, limit_bytes)
    sha256, md5 = compute_hashes(data)

    if file_sha256 and file_sha256 != sha256:
        print(f"[ingest] sha256 от scraper не совпал с фактическим для {file.filename}")

    existing = await find_duplicate_file(db, sha256, md5)
    if existing:
        return {
            "material_id": existing.material_id,
            "duplicate": True,
            "files_saved": 0,
        }

    tag_list = ["scraper"]
    # Фаза 13: публичная маркировка фото/сканов от scraper (`photo-material`,
    # `photo-pages-N`) — валидируем, чтобы в БД не попал произвольный текст.
    for raw_tag in re.split(r"[,\s]+", str(tags or "")):
        tag = re.sub(r"[^a-z0-9_-]+", "", raw_tag.strip().lower())[:32]
        if tag and tag not in tag_list:
            tag_list.append(tag)
    tag_list = tag_list[:12]
    if source_url:
        tag_list.append("auto-collected")
    filename = file.filename or "file.bin"
    if anonymous:
        tag_list.append(ANONYMOUS_TAG)
        description = _neutral_description(description)
        # Подпись автора публикуем ТОЛЬКО если она точно подтверждена справочником
        # `teachers` (фамилия + первая буква имени). Иначе в публичном поле
        # оказывалось ФИО студента-автора («Никулин С.П.», «Оценка:») — P0-2.
        verified = await verify_author(db, teacher)
        if verified is None:
            teacher = ""
            teacher_id = None
        else:
            teacher, teacher_id = verified
        # Фамилия в заголовке/имени файла («ЛР4 6 Довженко») — P0-3.
        title = sanitize_title(title) or "Учебный материал"
        filename = sanitize_filename(filename)

    # Авто-нейминг (Фаза 7D-1): безликое «Учебный материал» сразу получает
    # информативное имя из метаданных; GigaChat доуточнит его в `worker`.
    if material_naming.is_generic_title(title):
        title = material_naming.fallback_title(
            discipline=discipline,
            material_type=type,
            filename=filename,
            course=course,
        )
    if not (description or "").strip():
        description = material_naming.fallback_description(
            discipline=discipline,
            material_type=type,
            filename=filename,
            course=course,
        )

    saved = await create_material_record(
        db,
        title=title,
        description=description,
        discipline=discipline,
        institute=institute,
        course=course,
        teacher=teacher,
        type_=type,
        tags=tag_list,
        uploader_hash=None,
        files=[(filename, data, file.content_type or "application/octet-stream")],
        institute_id=institute_id,
        subject_id=subject_id,
        teacher_id=teacher_id,
        # Фаза 18: массовый сбор scraper идёт в фоновую очередь `bulk`.
        task_queue="bulk",
        uploader_kind="scraper",
    )

    return {
        "material_id": saved.material_id,
        "duplicate": False,
        "files_saved": saved.files_saved,
        "sha256": sha256,
        "source_url": "" if anonymous else source_url,
    }

