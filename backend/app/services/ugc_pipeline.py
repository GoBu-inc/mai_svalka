"""Единый безопасный UGC-пайплайн: 5 слоёв защиты для web и Telegram-бота.

Порядок (важен для экономии ресурсов):
1. **Слой 4** — `title`/`description` через санитайзер ПДн (`sanitize_student_pii`):
   телефоны, e-mail, `t.me/…`, `@ники`, шифры групп, номера студбилетов и
   подписи «Выполнил студент …» → `[скрыто]` (W0-01, P0-09), а ФИО преподавателей и
   маркеры `[Фото…]`/`[Скан…]` сохраняются;
2. **Слой 2** — magic bytes, размер файла, ZIP/image-бомбы, число фото, min px;
3. **Слой 3** — пустые файлы, спам-текст, sha256 и dHash (до записи в MinIO:
   дубль не создаёт ни объекта, ни строки);
4. фото → один детерминированный PDF + маркировка `[Фото, N стр.]`;
5. **Слой 5** — материал создаётся со `moderation_status='pending'`
   (админ/доверенный автор — сразу `approved`).
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass, field

from sqlalchemy.ext.asyncio import AsyncSession

from ..config import settings
from . import materials_service, takedown_service, ugc_dedup, ugc_photos, ugc_validation
from .censorship import ACTION_REJECT, PROFANITY_CATEGORY, check_text
from .extractors import validate_extracted_text
from .material_types import DEFAULT_MATERIAL_TYPE, normalize_material_type
from .privacy import REDACTED, clean_placeholder, sanitize_student_pii
from .ugc_validation import UgcRejected
from .upload_stream import SpooledUpload

PENDING_NOTE = "Ожидает проверки администратором"
APPROVED_NOTE = "Опубликовано без модерации (доверенный автор)"
DUPLICATE_PENDING_MESSAGE = (
    "Такой файл уже отправлен и находится на проверке модерации."
)
#: Пакет C: нейтральный отказ цензуры до записи в MinIO/БД.
UGC_CENSOR_MESSAGE = (
    "Загрузка отклонена: заголовок, описание или имя преподавателя "
    "содержат запрещённый контент или нецензурную лексику."
)


def _check_ugc_text(title: str, description: str, teacher: str, *extra: object) -> None:
    """Контур 1 (Пакет C, W0-02a): `check_text` по всем текстовым полям → 422.

    `extra` — discipline, institute, пользовательские теги и имена файлов.
    """
    for value in (title, description, teacher, *extra):
        verdict = check_text(value)
        if verdict.action == ACTION_REJECT or PROFANITY_CATEGORY in verdict.categories:
            raise UgcRejected(422, UGC_CENSOR_MESSAGE, reason="censored")


@dataclass(slots=True)
class UgcFile:
    """Один присланный файл (документ или фото): `bytes` или потоковый `SpooledUpload`."""

    filename: str
    data: bytes = b""
    content_type: str = "application/octet-stream"
    spool: SpooledUpload | None = None

    @property
    def size(self) -> int:
        return self.spool.size if self.spool is not None else len(self.data)

    @property
    def head_bytes(self) -> bytes:
        return self.spool.head_bytes if self.spool is not None else self.data[:8192]

    def read_bytes(self) -> bytes:
        if self.spool is not None:
            return self.spool.read_all_bytes()
        return self.data


@dataclass(slots=True)
class UgcResult:
    """Итог пайплайна для API/бота (без исключений на бизнес-исходах)."""

    status: str  # pending | published | duplicate | rejected
    material_id: int | None = None
    files_saved: int = 0
    reason: str = ""
    message: str = ""
    page_count: int = 0
    extra_tags: list[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        payload: dict = {
            "status": self.status,
            "material_id": self.material_id,
            "files_saved": self.files_saved,
            "message": self.message,
        }
        if self.material_id:
            payload["url"] = f"/m/{self.material_id}"
        if self.page_count:
            payload["page_count"] = self.page_count
        if self.extra_tags:
            payload["tags"] = list(self.extra_tags)
        return payload


def _clean_text(value: str | None, limit: int, fallback: str = "") -> str:
    """Плейсхолдеры → пусто, NUL → удалить, ПДн студента → `[скрыто]`, длина ≤ limit.

    W0-01 (P0-09): вместо одного `mask_contacts` — `sanitize_student_pii`
    (контакты + шифры групп + студбилеты + «Выполнил студент …») до записи
    в БД. Если после очистки остались только `[скрыто]` и пунктуация — фолбэк.
    """
    cleaned = clean_placeholder(str(value or "").replace("\x00", ""))
    if not cleaned:
        return fallback
    result = sanitize_student_pii(cleaned).replace("\x00", "").strip()[:limit]
    meaningful = result.replace(REDACTED, "").strip(" \t\n.,:;-–—()[]")
    return result if meaningful else fallback


def _duplicate(material_id: int | None) -> UgcResult:
    message = (
        "Этот материал уже есть в базе — повторно не сохраняем."
        if material_id
        else "Такой файл уже есть в базе."
    )
    return UgcResult(
        status="duplicate",
        material_id=int(material_id) if material_id else None,
        message=message,
    )



#: W0-02a (P1-23): системные теги, которые пользователь не может проставить сам.
RESERVED_TAGS = frozenset(
    {"scraper", "anonymous-source", "photo-material", "scan-material", "needs-rename"}
)
RESERVED_TAG_PREFIXES: tuple[str, ...] = ("photo-pages-", "scan-pages-", "auto:", "system:")


def _is_reserved_tag(raw: object) -> bool:
    value = str(raw or "").strip().lower()
    return value in RESERVED_TAGS or value.startswith(RESERVED_TAG_PREFIXES)


def _clean_tags(tags: list[str] | None, extra: list[str] | None = None) -> list[str]:
    """Теги UGC: только `[a-z0-9_-]`, максимум 12 (как в ingest-пути).

    Пользовательские `tags` очищаются от зарезервированных системных тегов
    (проверка и до, и после нормализации символов); системные `extra`
    (`photo-material`, `photo-pages-N`) добавляются пайплайном ПОСЛЕ фильтра.
    """
    result: list[str] = ["ugc"]
    for raw in list(tags or []):
        if _is_reserved_tag(raw):
            continue
        tag = "".join(ch for ch in str(raw).strip().lower() if ch.isalnum() or ch in "-_")[:32]
        if tag and not _is_reserved_tag(tag) and tag not in result:
            result.append(tag)
    system: list[str] = []
    for raw in list(extra or []):
        tag = str(raw).strip().lower()[:32]
        if tag and tag not in result and tag not in system:
            system.append(tag)
    # Системные теги не должны вытесняться лимитом пользовательских.
    return result[: max(1, 12 - len(system))] + system


def _normalize_type(value: str | None) -> str:
    """W0-02a (P1-23): тип материала только из допустимого множества."""
    return normalize_material_type(value) or DEFAULT_MATERIAL_TYPE


async def ingest_ugc(
    db: AsyncSession,
    *,
    title: str,
    description: str = "",
    discipline: str = "",
    institute: str = "",
    course: int | None = None,
    semester: int | None = None,
    teacher: str = "",
    type_: str = "other",
    tags: list[str] | None = None,
    files: list[UgcFile] | None = None,
    uploader_hash: str | None = None,
    uploader_kind: str = "web",
    auto_approve: bool = False,
    institute_id: int | None = None,
    subject_id: int | None = None,
    teacher_id: int | None = None,
    title_source: str | None = None,
    series_key: str | None = None,
    variant_label: str | None = None,
) -> UgcResult:
    """Принимает файлы студента через все 5 слоёв и возвращает статус.

    Бросает `UgcRejected` (415/413/422) при отказе; дубль — не ошибка, а
    штатный результат `status="duplicate"` со ссылкой на существующий материал.
    """
    # Пакет C: цензура метаданных ДО валидации файлов, MinIO и БД.
    _check_ugc_text(
        title,
        description,
        teacher,
        discipline,
        institute,
        *[str(tag) for tag in (tags or [])],
        *[str(item.filename or "") for item in (files or []) if item],
    )
    type_ = _normalize_type(type_)

    incoming = [item for item in (files or []) if item and item.size > 0]
    if not incoming:
        raise UgcRejected(400, "Не приложен ни один файл.")

    max_file_bytes = max(1, int(settings.ugc_max_file_mb)) * 1024 * 1024
    max_photos = max(1, int(settings.ugc_max_photos))
    docs: list[UgcFile] = []
    images: list[UgcFile] = []
    has_legacy_doc = False

    for item in incoming:
        name = ugc_validation.safe_filename(item.filename)
        if item.size > max_file_bytes:
            raise UgcRejected(
                413, f"Файл «{name}» больше {settings.ugc_max_file_mb} МБ."
            )
        if await asyncio.to_thread(ugc_dedup.looks_empty, item.head_bytes):
            continue
        if item.spool is not None:
            kind = await asyncio.to_thread(
                ugc_validation.detect_kind_from_head,
                item.head_bytes,
                item.spool.as_fileobj(),
                name,
            )
        else:
            kind = await asyncio.to_thread(ugc_validation.detect_kind, item.data, name)
        if kind is None:
            raise UgcRejected(
                415,
                f"Формат файла «{name}» не поддерживается. "
                "Разрешены PDF, DOC, DOCX, PPTX, TXT, MD и фото JPG/PNG/WebP.",
            )
        if kind == ugc_validation.KIND_DOC:
            has_legacy_doc = True
        problem = ugc_validation.name_problem(name, kind)
        if problem:
            raise UgcRejected(415, problem)
        if kind == ugc_validation.KIND_TXT:
            if item.size > ugc_validation.MAX_PLAIN_TEXT_BYTES:
                raise UgcRejected(
                    413,
                    f"Текстовый файл «{name}» слишком большой (максимум 5 МБ).",
                    reason="plain_text_too_large",
                )
            prefix_bytes = (
                item.spool.read_head(262_144)
                if item.spool is not None
                else item.data[:262_144]
            )
            prefix_text: str | None = None
            for trim in range(min(4, len(prefix_bytes))):
                candidate = prefix_bytes[:-trim] if trim else prefix_bytes
                try:
                    prefix_text = candidate.decode("utf-8-sig")
                    break
                except UnicodeDecodeError as exc:
                    if exc.start < len(candidate) - 3:
                        break
            if prefix_text is None:
                try:
                    prefix_text = prefix_bytes.decode("cp1251")
                except UnicodeDecodeError:
                    prefix_text = prefix_bytes.decode("utf-8", errors="replace")
            verdict = check_text(prefix_text)
            if verdict.action == ACTION_REJECT or PROFANITY_CATEGORY in verdict.categories:
                raise UgcRejected(422, UGC_CENSOR_MESSAGE, reason="censored")
            is_junk, junk_reason = validate_extracted_text(
                prefix_text,
                discipline=discipline,
                title=title,
                filename=name,
            )
            if is_junk:
                raise UgcRejected(
                    422,
                    f"Файл «{name}» отклонён: некорректная кодировка или шаблонный текст.",
                    reason=junk_reason or "junk_text",
                )
        # Трек B.4: проверка takedown_hashes (sha256 + dhash) ДО любых записей в MinIO/БД.
        item_sha = (
            item.spool.sha256
            if item.spool is not None
            else await asyncio.to_thread(takedown_service.compute_file_sha256, item.data)
        )
        await takedown_service.ensure_file_allowed_async(
            db,
            sha256=item_sha,
            data=(None if item.spool is not None else item.data),
            spool=item.spool,
            filename=name,
            mime_type=item.content_type,
        )
        prepared = UgcFile(
            filename=name,
            data=item.data,
            content_type=item.content_type or "application/octet-stream",
            spool=item.spool,
        )
        (images if kind == ugc_validation.KIND_IMAGE else docs).append(prepared)

    if not docs and not images:
        raise UgcRejected(400, "Ни один присланный файл не подошёл (пустые отброшены).")
    if len(images) > max_photos:
        raise UgcRejected(413, f"В одном наборе не больше {max_photos} фото.")
    if len(docs) > 5:
        raise UgcRejected(413, "За одну загрузку можно приложить не больше 5 документов.")

    base_title = _clean_text(title, 200)
    base_description = _clean_text(description, 2000)
    phash_value: int | None = None
    pages = 0
    payload: list[UgcFile] = list(docs)
    extra_tags: list[str] = []

    if images:
        first_blob: bytes | None = None
        for idx, item in enumerate(images):
            blob = await asyncio.to_thread(item.read_bytes)
            width, height = await asyncio.to_thread(ugc_validation.probe_image, blob)
            if min(width, height) < max(50, int(settings.ugc_min_image_side)):
                raise UgcRejected(
                    415,
                    f"Фото «{item.filename}» слишком маленькое ({width}×{height} px): "
                    "нужен снимок страницы, а не значок.",
                )
            if idx == 0:
                first_blob = blob
            del blob
        assert first_blob is not None
        phash_value = await asyncio.to_thread(ugc_dedup.dhash_from_bytes, first_blob)
        del first_blob
        duplicate_id = await ugc_dedup.find_phash_duplicate(
            db, phash_value, series_key=series_key, variant_label=variant_label
        )
        if duplicate_id:
            return _duplicate(duplicate_id)

        if db.in_transaction() and not (db.new or db.dirty or db.deleted):
            await db.rollback()

        pdf_bytes = await asyncio.to_thread(
            ugc_photos.build_pdf,
            images,
            title=base_title,
        )
        pages = await asyncio.to_thread(ugc_photos.page_count, pdf_bytes) or len(images)
        pdf_name = f"photo-material-{pages}p.pdf"
        await takedown_service.ensure_file_allowed_async(
            db,
            sha256=await asyncio.to_thread(takedown_service.compute_file_sha256, pdf_bytes),
            data=pdf_bytes,
            filename=pdf_name,
            mime_type="application/pdf",
        )
        payload.append(
            UgcFile(
                filename=pdf_name,
                data=pdf_bytes,
                content_type="application/pdf",
            )
        )
        extra_tags = ugc_photos.photo_tags(pages)

    # --- Слой 3: sha256-дедуп до записи в MinIO ------------------------------
    # W1-03 (P2-16): для `approved` возвращаем штатный `duplicate` со ссылкой `/m/{id}`;
    # для `pending`/`rejected` (чужой карантин) не раскрываем скрытый `material_id`.
    kept: list[UgcFile] = []
    kept_hashes: list[str] = []
    duplicate_id: int | None = None
    pending_duplicate_seen = False
    for item in payload:
        if item.spool is not None:
            sha256, md5 = item.spool.sha256, item.spool.md5
        else:
            sha256, md5 = await asyncio.to_thread(materials_service.compute_hashes, item.data)
        found = await materials_service.find_duplicate_file_with_status(db, sha256, md5)
        if found is not None:
            existing, mod_status = found
            if mod_status == "approved":
                duplicate_id = duplicate_id or int(existing.material_id)
            else:
                pending_duplicate_seen = True
            continue
        kept.append(item)
        kept_hashes.append(sha256)
    if not kept:
        if duplicate_id:
            return _duplicate(duplicate_id)
        if pending_duplicate_seen:
            raise UgcRejected(409, DUPLICATE_PENDING_MESSAGE, reason="duplicate_pending")
        return _duplicate(None)

    # --- Слой 4 + структурная маркировка фото (W2-03: без [Фото] в title) ---
    final_title = base_title or "Учебный материал"
    final_description = base_description
    source_kind: str | None = None
    page_count_val: int | None = None
    if images:
        source_kind = "photo"
        page_count_val = pages if pages > 0 else None
        if not final_description:
            final_description = ugc_photos.photo_description(pages)

    # --- Слой 3: антимусор по тексту ----------------------------------------
    spam = ugc_dedup.spam_reason(final_title, final_description)
    if spam:
        raise UgcRejected(422, spam, reason="spam")

    # --- Слой 5: карантинная модерация --------------------------------------
    raw_title_val = clean_placeholder(title)[:500] or None
    resolved_title_source = title_source if title_source in (
        "manual", "vision", "llm", "heuristic", "filename", "legacy", "raw"
    ) else ("manual" if base_title else "heuristic")
    moderation_status = "approved" if auto_approve else "pending"
    saved = await materials_service.create_material_record(
        db,
        title=final_title,
        description=final_description,
        discipline=clean_placeholder(discipline),
        institute=clean_placeholder(institute),
        course=materials_service.normalize_course(course),
        semester=materials_service.normalize_semester(semester),
        teacher=clean_placeholder(teacher),
        type_=type_,
        tags=_clean_tags(tags, extra_tags),
        uploader_hash=uploader_hash,
        files=[
            item.spool if item.spool is not None else (item.filename, item.data, item.content_type)
            for item in kept
        ],
        institute_id=institute_id,
        subject_id=subject_id,
        teacher_id=teacher_id,
        moderation_status=moderation_status,
        moderation_note=APPROVED_NOTE if auto_approve else PENDING_NOTE,
        uploader_kind=uploader_kind,
        task_queue=("bulk" if has_legacy_doc else "high"),
        phash_value=phash_value,
        quarantine_raw=(not auto_approve),
        source_kind=source_kind,
        page_count=page_count_val,
        title_source=resolved_title_source,
        raw_title=raw_title_val,
        series_key=series_key,
        variant_label=variant_label,
    )

    if saved.files_saved == 0:
        winner = duplicate_id
        if winner is None:
            found_winner = await materials_service.find_duplicate_file_with_status(
                db, *kept_hashes
            )
            if found_winner is not None:
                winner_file, winner_status = found_winner
                if winner_status == "approved":
                    winner = int(winner_file.material_id)
                else:
                    raise UgcRejected(
                        409, DUPLICATE_PENDING_MESSAGE, reason="duplicate_pending"
                    )
        if winner is None and pending_duplicate_seen:
            raise UgcRejected(409, DUPLICATE_PENDING_MESSAGE, reason="duplicate_pending")
        return _duplicate(winner)

    if moderation_status == "pending":
        message = (
            "Принято на модерацию: материал появится в каталоге после проверки. "
            "Спасибо!"
        )
        status = "pending"
    else:
        message = "Опубликовано: материал уже доступен в каталоге."
        status = "published"

    return UgcResult(
        status=status,
        material_id=int(saved.material_id),
        files_saved=int(saved.files_saved),
        message=message,
        page_count=pages,
        extra_tags=extra_tags,
    )


__all__ = ["APPROVED_NOTE", "PENDING_NOTE", "UgcFile", "UgcResult", "ingest_ugc"]

