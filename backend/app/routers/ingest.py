"""Внутренний эндпоинт приёма файлов от сервиса `scraper`.

Не публикуется наружу: доступен только из docker-сети и защищён X-Ingest-Token.
Переиспользует единый пайплайн MinIO + БД + Celery (OCR/RAG).
"""
import asyncio
import re

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..config import settings
from ..db import get_db
from ..deps import require_ingest_token
from ..models import Material, MaterialFile
from ..services.materials_service import compute_hashes, create_material_record, find_duplicate_file
from ..services import censorship, extractors, material_naming
from ..services.privacy import (
    ANONYMOUS_TAG,
    clean_placeholder,
    sanitize_filename,
    sanitize_title,
)
from ..services.teacher_verify import verify_author

router = APIRouter(prefix="/internal", tags=["internal"])

#: Теги фото/сканов (Фаза 13): такие материалы публикуются только после вердикта Vision.
MEDIA_TAGS = frozenset({"photo-material", "scan-material"})
#: Пометка карантина до проверки DeepSeek Vision.
VISION_PENDING_NOTE = "Фото/скан: ожидает проверки DeepSeek Vision"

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
    return await asyncio.to_thread(bytes, buffer)


def _check_and_mask_ingest_text(
    title: str,
    description: str,
    discipline: str,
    teacher: str,
    filename: str,
    content_type: str,
    data: bytes,
) -> tuple[str, str, str | None]:
    """Синхронный шлюз цензуры и маскирование мата (выполняется в `to_thread`)."""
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
        if censorship.PROFANITY_CATEGORY in censorship.check_text(value).categories:
            masked = censorship.censor_mask(value)
            if field_name == "title":
                title = masked
            else:
                description = masked
    return title, description, None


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
    """Синхронная санитизация и авто-нейминг (выполняется в `to_thread`)."""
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

    # W0-02a (P1-23): входной шлюз цензуры до MinIO и БД. `hard_block` → 422,
    # мат в title/description маскируется перед сохранением.
    title, description, censor_detail = await asyncio.to_thread(
        _check_and_mask_ingest_text,
        title,
        description,
        discipline,
        teacher,
        file.filename or "",
        file.content_type or "",
        data,
    )
    if censor_detail:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, detail=censor_detail)

    sha256, md5 = await asyncio.to_thread(compute_hashes, data)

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
    # Фаза 21: карантин на входе. Фото/сканы и изображения не публикуются сразу —
    # до вердикта DeepSeek Vision материал скрыт из поиска, каталога и бота.
    content_type = file.content_type or "application/octet-stream"
    detected_kind = await asyncio.to_thread(extractors.detect_kind, filename, content_type, data)
    is_media = bool(MEDIA_TAGS.intersection(tag_list)) or (
        detected_kind == extractors.KIND_IMAGE
    )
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

    # Авто-нейминг (Фаза 7D-1): безликое «Учебный материал» сразу получает
    # информативное имя из метаданных; GigaChat доуточнит его в `worker`.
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
        files=[(filename, data, content_type)],
        institute_id=institute_id,
        subject_id=subject_id,
        teacher_id=teacher_id,
        # Фаза 21: фото/сканы/изображения идут в карантин до вердикта Vision,
        # остальные материалы scraper публикуются как раньше.
        moderation_status="pending" if is_media else "approved",
        moderation_note=VISION_PENDING_NOTE if is_media else None,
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


@router.post("/materials/{mid}/reprocess", dependencies=[Depends(require_ingest_token)])
async def reprocess_internal_material(mid: int, db: AsyncSession = Depends(get_db)):
    """Внутренняя переиндексация материала (Vision-аудит scraper).

    Ставит все файлы материала в очередь Celery `bulk` по `storage_key` из
    `material_files`. Защищена `X-Ingest-Token` (доверие между scraper и backend).
    """
    material = await db.get(Material, mid)
    if material is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Material not found")

    files = (
        await db.execute(
            select(MaterialFile)
            .where(MaterialFile.material_id == mid)
            .order_by(MaterialFile.id)
        )
    ).scalars().all()
    keys = [str(file.storage_key) for file in files if file.storage_key]
    if not keys:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "No files found for this material")

    from ..worker import enqueue_process_document

    # Фаза 23 (P1-2): сначала фиксируем `processing` в БД, и только потом
    # ставим задачи в Celery — воркер не должен ловить незакоммиченную запись.
    material.status = "processing"
    material.error_message = None
    await db.commit()

    queued: list[str] = []
    errors: list[str] = []
    for key in keys:
        try:
            await asyncio.to_thread(enqueue_process_document, mid, key, queue="bulk")
        except Exception as exc:  # noqa: BLE001 — Redis недоступен: не 500
            errors.append(f"{type(exc).__name__}: {exc}")
            print(f"[ingest] не удалось поставить материал {mid} в очередь: {exc}")
            continue
        queued.append(key)
    if not queued:
        material.status = "failed"
        material.error_message = (
            f"enqueue_failed: {errors[0] if errors else 'queue unavailable'}"
        )[:1000]
        await db.commit()
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "Queue unavailable")

    return {
        "status": "queued",
        "material_id": mid,
        "queued": len(queued),
    }


@router.post(
    "/discovery/auto_decide",
    dependencies=[Depends(require_ingest_token)],
    summary="Пакет F1: автопилот источников (решения по кандидатам + post-check)",
)
async def discovery_auto_decide():
    """Вызывается планировщиком scraper после discovery-тика и по расписанию.

    Контур 1 — автоматические approve/reject кандидатов `discovered_sources`;
    контур 2 — отключение автодобавленных источников, давших только мусор.
    Защищено `X-Ingest-Token` (внутренняя ручка, наружу Caddy отдаёт 403).
    """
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

