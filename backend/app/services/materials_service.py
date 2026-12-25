"""Единая точка создания материала: MinIO + БД + Celery.

Используется и пользовательской загрузкой (`routers/materials.py`),
и внутренним ингестом найденных парсером файлов (`routers/ingest.py`),
чтобы не дублировать логику OCR/RAG-пайплайна.

Дополнительно здесь живёт `resolve_material_links`: лёгкая привязка материала
к дереву «Институт → Предмет → Преподаватель» по явным ID или по текстовым полям
(справочники кэшируются в процессе, N+1 нет).
"""
from __future__ import annotations

import asyncio
import hashlib
import logging
import re
import time
import uuid
from dataclasses import dataclass

from fastapi import HTTPException
from sqlalchemy import or_, select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from .material_naming import (
    extract_legacy_title_tags,
    normalize_course,
    normalize_semester,
)

from .. import storage
from .upload_stream import SpooledUpload
from ..config import settings
from ..models import Material, MaterialFile
from ..observability import safe_filename_meta
from . import extractors
from .ai_cache import bump_ai_cache_epoch
from .outbox import (
    stage_delete_minio_object,
    stage_index_material,
    stage_orphan_deletions_best_effort,
)
from .privacy import clean_placeholder
from .teacher_context import nickname_forms, surname_stems

logger = logging.getLogger(__name__)


#: Фаза 23 (P1-2): префикс `error_message` (оставлен для обратной совместимости логов/тестов).
ENQUEUE_FAILED_PREFIX = "enqueue_failed"


async def _drain_outbox_after_commit() -> None:
    """Best-effort дренирование `outbox_events` после `db.commit()` (не роняет запрос)."""
    from ..worker_relay import drain_outbox_best_effort

    await drain_outbox_best_effort()


@dataclass(slots=True)
class SaveResult:
    material_id: int
    files_saved: int
    files_skipped: int


def compute_hashes(data: bytes) -> tuple[str, str]:
    """Возвращает (sha256, md5). SHA-256 — основной стандарт, MD5 — совместимость."""
    return hashlib.sha256(data).hexdigest(), hashlib.md5(data).hexdigest()


async def find_duplicate_file(
    db: AsyncSession, *hashes: str | None, approved_only: bool = False
) -> MaterialFile | None:
    """Ищет уже загруженный файл по `file_hash` или `original_sha256` (W2-02a).

    `approved_only=True` ограничивает поиск опубликованными материалами.
    """
    candidates = [h for h in hashes if h]
    if not candidates:
        return None
    stmt = select(MaterialFile).where(
        or_(
            MaterialFile.file_hash.in_(candidates),
            MaterialFile.original_sha256.in_(candidates),
        )
    )
    if approved_only:
        stmt = stmt.join(Material, Material.id == MaterialFile.material_id).where(
            Material.moderation_status == "approved"
        )
    stmt = stmt.limit(1)
    return (await db.execute(stmt)).scalar_one_or_none()


async def find_duplicate_file_with_status(
    db: AsyncSession, *hashes: str | None
) -> tuple[MaterialFile, str] | None:
    """Возвращает `(MaterialFile, moderation_status)` для проверки дубля без утечки ID."""
    candidates = [h for h in hashes if h]
    if not candidates:
        return None
    stmt = (
        select(MaterialFile, Material.moderation_status)
        .join(Material, Material.id == MaterialFile.material_id)
        .where(
            or_(
                MaterialFile.file_hash.in_(candidates),
                MaterialFile.original_sha256.in_(candidates),
            )
        )
        .limit(1)
    )
    row = (await db.execute(stmt)).first()
    if row is None:
        return None
    return row[0], str(row[1] or "approved")


# --- Привязка материала к дереву знаний -------------------------------------

@dataclass(slots=True)
class ResolvedLinks:
    """Итог резолва: ID для FK + канонические тексты для старых колонок."""

    institute_id: int | None = None
    subject_id: int | None = None
    teacher_id: int | None = None
    institute: str = ""
    discipline: str = ""
    teacher: str = ""


@dataclass(slots=True)
class _DirectoryCache:
    """Снапшот справочников для O(1)-матчинга (12 институтов, ~24 предмета, преподаватели)."""

    institutes_by_number: dict[int, int]
    institutes_by_name: dict[str, int | None]
    institute_names: dict[int, str]
    subjects_by_key: dict[str, int | None]
    subject_names: dict[int, str]
    teachers_by_key: dict[str, int | None]
    teacher_names: dict[int, str]


_CACHE: _DirectoryCache | None = None
_CACHE_LOCK = asyncio.Lock()
_CACHE_BUILT_AT = 0.0
_CACHE_TTL = 60.0

_PK_TABLES = frozenset({"institutes", "subjects", "teachers"})
_INSTITUTE_NUMBER_RE = re.compile(r"(\d{1,2})")


def parse_institute_number(value: str | None) -> int | None:
    """«Институт №8» / «И8» / «ПИШ (№14)» / «14» → 8 / 14. Несуществующий 13 и мусор → None."""
    if not value:
        return None
    match = _INSTITUTE_NUMBER_RE.search(str(value))
    if not match:
        return None
    number = int(match.group(1))
    return number if (1 <= number <= 12 or number == 14) else None


def normalize_lookup_key(value: str | None) -> str:
    """Ключ сравнения справочников: нижний регистр, ё→е, единичные пробелы."""
    text_value = str(value or "").strip().lower().replace("ё", "е")
    text_value = re.sub(r"[^а-яa-z0-9\- ]", " ", text_value)
    return re.sub(r"\s+", " ", text_value).strip()


# Авторы в подписях PDF: «Петербург А.И., Тычинский Ю.Д.», «Иванов и Петров».
_AUTHOR_SPLIT_RE = re.compile(r"[,;/]+|\s+(?:и|and)\s+", re.IGNORECASE)


def split_authors(value: str | None) -> list[str]:
    """Разбивает строку авторов на отдельных людей, отбрасывая пустые обрывки."""
    raw = str(value or "").strip()
    if not raw:
        return []
    parts = [part.strip(" .;:") for part in _AUTHOR_SPLIT_RE.split(raw)]
    return [part for part in parts if part]


def _register(mapping: dict[str, int | None], key: str, value: int) -> None:
    """Регистрирует ключ; при коллизии разных записей помечает ключ неоднозначным."""
    if not key:
        return
    if key not in mapping:
        mapping[key] = value
    elif mapping[key] != value:
        mapping[key] = None


async def _load_directory_cache(db: AsyncSession) -> _DirectoryCache:
    """Три запроса по справочникам — один раз на TTL, без запросов в цикле."""
    institutes = (
        await db.execute(text("SELECT id, number, name, short_name FROM institutes"))
    ).all()
    subjects = (
        await db.execute(text("SELECT id, canonical_name, aliases FROM subjects"))
    ).all()
    teachers = (
        await db.execute(
            text("SELECT id, full_name, surname, normalized_name, aliases FROM teachers")
        )
    ).all()

    institutes_by_name: dict[str, int | None] = {}
    institute_names: dict[int, str] = {}
    for row in institutes:
        institute_names[row.id] = row.name
        _register(institutes_by_name, normalize_lookup_key(row.name), row.id)
        if row.short_name:
            _register(institutes_by_name, normalize_lookup_key(row.short_name), row.id)

    subjects_by_key: dict[str, int | None] = {}
    subject_names: dict[int, str] = {}
    for row in subjects:
        subject_names[row.id] = row.canonical_name
        _register(subjects_by_key, normalize_lookup_key(row.canonical_name), row.id)
        for alias in row.aliases or []:
            _register(subjects_by_key, normalize_lookup_key(alias), row.id)

    teachers_by_key: dict[str, int | None] = {}
    teacher_names: dict[int, str] = {}
    for row in teachers:
        teacher_names[row.id] = row.full_name
        _register(teachers_by_key, normalize_lookup_key(row.full_name), row.id)
        _register(teachers_by_key, normalize_lookup_key(row.normalized_name), row.id)
        _register(teachers_by_key, normalize_lookup_key(row.surname), row.id)
        for alias in row.aliases or []:
            # Прозвища — со всеми падежными формами (как в индексе /search/ai).
            for form in nickname_forms(str(alias)):
                _register(teachers_by_key, form, row.id)
            _register(teachers_by_key, normalize_lookup_key(alias), row.id)

    return _DirectoryCache(
        institutes_by_number={row.number: row.id for row in institutes},
        institutes_by_name=institutes_by_name,
        institute_names=institute_names,
        subjects_by_key=subjects_by_key,
        subject_names=subject_names,
        teachers_by_key=teachers_by_key,
        teacher_names=teacher_names,
    )


async def _get_directory_cache(db: AsyncSession) -> _DirectoryCache:
    """TTL-кэш под `asyncio.Lock` + атомарная подмена ссылки (без `.clear()`)."""
    global _CACHE, _CACHE_BUILT_AT

    cache = _CACHE
    if cache is not None and (time.monotonic() - _CACHE_BUILT_AT) < _CACHE_TTL:
        return cache

    async with _CACHE_LOCK:
        cache = _CACHE
        if cache is not None and (time.monotonic() - _CACHE_BUILT_AT) < _CACHE_TTL:
            return cache
        cache = await _load_directory_cache(db)
        _CACHE = cache
        _CACHE_BUILT_AT = time.monotonic()
        return cache


async def get_directory_cache(db: AsyncSession) -> _DirectoryCache:
    """Публичный доступ к TTL-кэшу справочников (seed-скрипты, диагностика, тесты)."""
    return await _get_directory_cache(db)


def reset_directory_cache() -> None:
    """Сбрасывает TTL-кэш справочников (после массовых вставок/тестов)."""
    global _CACHE, _CACHE_BUILT_AT
    _CACHE = None
    _CACHE_BUILT_AT = 0.0


async def _primary_key_exists(db: AsyncSession, table: str, pk: int) -> bool:
    """Проверка существования id, которого ещё нет в кэше (свежая запись)."""
    if table not in _PK_TABLES:  # защита от подстановки имени таблицы
        return False
    row = (await db.execute(text(f"SELECT 1 FROM {table} WHERE id = :pk"), {"pk": pk})).first()
    return row is not None


def _match_teacher(
    cache: _DirectoryCache, value: str, *, allow_first: bool | None = None
) -> int | None:
    """Однозначный матч преподавателя по ФИО/фамилии/прозвищу (иначе None).

    Строка авторов разбивается по запятым/точкам с запятой/«и»: реальные пособия
    МАИ подписаны «Петербург А.И., Тычинский Ю.Д.». Раньше вся строка уходила в
    нормализацию целиком, ни один автор не находился и `teacher_id` оставался NULL.

    `allow_first` (по умолчанию `settings.auto_link_first_author`) разрешает
    привязать первого распознанного автора, когда авторов несколько — иначе у
    многоваторных методичек вкладки материалов в карточке преподавателя пусты.
    """
    if allow_first is None:
        allow_first = settings.auto_link_first_author

    found: list[int] = []
    for author in split_authors(value):
        teacher_id = _match_single_author(cache, author)
        if teacher_id is not None and teacher_id not in found:
            found.append(teacher_id)

    if len(found) == 1:
        return found[0]
    if allow_first and found:
        return found[0]
    return None


def _match_single_author(cache: _DirectoryCache, value: str) -> int | None:
    """Матч одного автора: полная строка → первое слово → падежные основы.

    Матч по одной фамилии проверяется на совместимость инициалов: «Одинцова Г.А.»
    не должна привязываться к «Одинцова Екатерина Игоревна» (разные люди).
    """
    key = normalize_lookup_key(value)
    if not key:
        return None
    candidate = cache.teachers_by_key.get(key)
    if candidate:
        return candidate

    initials = _author_initials(value)
    first = key.split(" ", 1)[0]
    candidate = cache.teachers_by_key.get(first)
    if candidate and _initials_compatible(initials, cache.teacher_names.get(candidate, "")):
        return candidate
    for stem in surname_stems(first):
        candidate = cache.teachers_by_key.get(stem)
        if candidate and _initials_compatible(initials, cache.teacher_names.get(candidate, "")):
            return candidate
    return None


def _author_initials(value: str) -> str:
    """«Одинцова Г.А.» → «га»; «Анисимов» → '' (инициалов в строке нет)."""
    tokens = [token for token in re.split(r"[\s.]+", str(value or "").strip()) if token]
    if len(tokens) < 2:
        return ""
    tail = re.sub(r"[^а-яa-z]", "", "".join(tokens[1:]).lower())
    return tail[:2]


def _teacher_initials(full_name: str) -> str:
    """«Одинцова Екатерина Игоревна» → «еи»."""
    tokens = [token for token in re.split(r"\s+", str(full_name or "").strip()) if token]
    if len(tokens) < 2:
        return ""
    return "".join(token[0].lower() for token in tokens[1:])[:2]


def _initials_compatible(author_initials: str, teacher_full_name: str) -> bool:
    """Не противоречат ли инициалы автора инициалам найденного преподавателя.

    Сравниваем только первую букву (имя): отчество в подписях часто сокращено
    иначе. Если в справочнике только фамилия — проверить нечем, пропускаем.
    """
    if not author_initials:
        return True
    teacher_initials = _teacher_initials(teacher_full_name)
    if not teacher_initials:
        return True
    return teacher_initials[0] == author_initials[0]


def match_teacher_id(
    cache: _DirectoryCache, value: str, *, allow_first: bool | None = None
) -> int | None:
    """Публичная обёртка над `_match_teacher` (seed-скрипты, диагностика, тесты)."""
    return _match_teacher(cache, value, allow_first=allow_first)


async def resolve_material_links(
    db: AsyncSession,
    *,
    institute_id: int | None = None,
    subject_id: int | None = None,
    teacher_id: int | None = None,
    institute: str = "",
    discipline: str = "",
    teacher: str = "",
) -> ResolvedLinks:
    """Привязывает материал к дереву знаний: ID → текст и текст → ID.

    Никогда не бросает исключений: если сущность не найдена или матч
    неоднозначный (однофамильцы), соответствующее поле остаётся `None`.
    """
    cache = await _get_directory_cache(db)
    links = ResolvedLinks(
        institute=institute or "", discipline=discipline or "", teacher=teacher or ""
    )

    # --- институт ---
    inst_id = institute_id
    if inst_id is not None and inst_id not in cache.institute_names:
        inst_id = inst_id if await _primary_key_exists(db, "institutes", inst_id) else None
    if inst_id is None and links.institute.strip():
        number = parse_institute_number(links.institute)
        if number is not None:
            inst_id = cache.institutes_by_number.get(number)
        if inst_id is None:
            inst_id = cache.institutes_by_name.get(normalize_lookup_key(links.institute))
    links.institute_id = inst_id
    if inst_id is not None and not links.institute.strip():
        links.institute = cache.institute_names.get(inst_id, "")

    # --- предмет ---
    subj_id = subject_id
    if subj_id is not None and subj_id not in cache.subject_names:
        # W2-04: сначала проверяем subject_redirects (слитые дубли subjects).
        redir_row = (
            await db.execute(
                text("SELECT canonical_subject_id FROM subject_redirects WHERE old_subject_id = :sid"),
                {"sid": int(subj_id)},
            )
        ).scalar_one_or_none()
        if redir_row is not None:
            subj_id = int(redir_row)
    if subj_id is not None and subj_id not in cache.subject_names:
        subj_id = subj_id if await _primary_key_exists(db, "subjects", subj_id) else None
    if subj_id is None and links.discipline.strip():
        subj_id = cache.subjects_by_key.get(normalize_lookup_key(links.discipline))
    links.subject_id = subj_id
    if subj_id is not None and not links.discipline.strip():
        links.discipline = cache.subject_names.get(subj_id, "")

    # --- преподаватель ---
    tch_id = teacher_id
    if tch_id is not None and tch_id not in cache.teacher_names:
        tch_id = tch_id if await _primary_key_exists(db, "teachers", tch_id) else None
    if tch_id is None and links.teacher.strip():
        tch_id = _match_teacher(cache, links.teacher)
    links.teacher_id = tch_id
    if tch_id is not None and not links.teacher.strip():
        links.teacher = cache.teacher_names.get(tch_id, "")

    return links


async def create_material_record(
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
    uploader_hash: str | None = None,
    files: list[tuple[str, bytes, str] | SpooledUpload] | None = None,
    institute_id: int | None = None,
    subject_id: int | None = None,
    teacher_id: int | None = None,
    moderation_status: str = "approved",
    moderation_note: str | None = None,
    uploader_kind: str | None = None,
    task_queue: str = "high",
    phash_value: int | None = None,
    quarantine_raw: bool = False,
    original_sha256: str | None = None,
    original_ext: str | None = None,
    source_kind: str | None = None,
    page_count: int | None = None,
    title_source: str | None = None,
) -> SaveResult:
    """Создаёт материал и складывает файлы в MinIO, ставя PDF в Celery.

    `files` — список троек (filename, data, content_type).
    Дубликаты по sha256/md5 пропускаются (файл не дублируется в хранилище).
    Привязка к дереву знаний (`institute_id/subject_id/teacher_id` и текстовые
    поля) резолвится в `resolve_material_links`: можно передать только ID или
    только текст — второе подтянется, если найдено однозначно.

    Аудит Фазы 10:
    * **H-3** — дедупликация ДО создания материала: если все присланные файлы уже
      есть в библиотеке, «пустой» материал не создаётся (возвращается владелец
      файла); гонка параллельных загрузок одного файла разрешается
      `INSERT ... ON CONFLICT (file_hash) DO NOTHING` без `500 IntegrityError`;
    * **H-4** — блокирующие `storage.upload()` и `process_document.delay()` идут
      через `asyncio.to_thread`, event loop не залипает во время массового сбора.
    """
    raw_title = clean_placeholder(title)
    parsed_title = extract_legacy_title_tags(raw_title)
    title = parsed_title.clean_title or "Учебный материал"
    description = clean_placeholder(description)
    discipline = clean_placeholder(discipline)
    institute = clean_placeholder(institute)
    teacher = clean_placeholder(teacher)
    course = normalize_course(course)
    semester = normalize_semester(semester)

    links = await resolve_material_links(
        db,
        institute_id=institute_id,
        subject_id=subject_id,
        teacher_id=teacher_id,
        institute=institute,
        discipline=discipline,
        teacher=teacher,
    )

    payload = list(files or [])
    # --- H-3: делим файлы на «новые» и «уже в базе» ДО создания материала ---
    prepared: list[tuple[str, bytes | SpooledUpload, str, str, int, bytes]] = []
    existing_material_id: int | None = None
    duplicates = 0
    upload_failures = 0
    skipped = 0
    for item in payload:
        if isinstance(item, SpooledUpload):
            filename = item.filename
            data_or_spool: bytes | SpooledUpload = item
            content_type = item.content_type or "application/octet-stream"
            sha256, md5 = item.sha256, item.md5
            size_bytes = item.size
            head_bytes = item.head_bytes
        else:
            filename, raw_bytes, raw_ct = item
            data_or_spool = raw_bytes
            content_type = raw_ct or "application/octet-stream"
            sha256, md5 = await asyncio.to_thread(compute_hashes, raw_bytes)
            size_bytes = len(raw_bytes)
            head_bytes = raw_bytes[:8192]
        dedup_hashes = [sha256, md5]
        if original_sha256 and original_sha256 not in dedup_hashes:
            dedup_hashes.append(original_sha256)
        existing = await find_duplicate_file(db, *dedup_hashes)
        if existing:
            logger.debug("materials_service: файл (%s) уже есть в базе (дубликат), пропуск", safe_filename_meta(filename))
            duplicates += 1
            skipped += 1
            if existing_material_id is None:
                existing_material_id = int(existing.material_id)
            continue
        prepared.append((filename, data_or_spool, content_type, sha256, size_bytes, head_bytes))

    if payload and not prepared:
        # Все файлы — дубликаты: создавать материал не из чего.
        return SaveResult(
            material_id=int(existing_material_id or 0), files_saved=0, files_skipped=skipped
        )

    kinds = [
        await asyncio.to_thread(extractors.detect_kind, filename, content_type, head_bytes)
        for filename, _dos, content_type, _sha, _sz, head_bytes in prepared
    ]
    to_index = [bool(quarantine_raw) or (kind in extractors.INDEXABLE_KINDS) for kind in kinds]

    # W0-04 (P1-03): завершаем read-only транзакцию ДО сетевой заливки в MinIO,
    # чтобы медленная загрузка файла до 100 МБ не удерживала коннект PG в пуле.
    if db.in_transaction() and not (db.new or db.dirty or db.deleted):
        await db.rollback()

    def _safe_ext(fname: str, explicit: str | None) -> str:
        raw = str(explicit or "").strip().lower().lstrip(".")
        if not raw and "." in (fname or ""):
            raw = str(fname).rsplit(".", 1)[-1].lower()
        cleaned = re.sub(r"[^a-z0-9]", "", raw)[:16]
        return cleaned or "bin"

    uploaded_items: list[tuple[str, str, int, str, str, bool, str]] = []
    saved_keys: list[str] = []
    for (filename, data_or_spool, content_type, sha256, size_bytes, _head), indexable in zip(
        prepared, to_index
    ):
        ext_norm = _safe_ext(filename, original_ext if len(prepared) == 1 else None)
        if quarantine_raw:
            key = f"quarantine-raw/{uuid.uuid4().hex}.{ext_norm}"
        else:
            key = f"{uuid.uuid4().hex}/{filename}"
        # H-4 + W5-03: сетевой вызов MinIO — в пул потоков; для SpooledUpload — потоково.
        try:
            if isinstance(data_or_spool, SpooledUpload):
                await asyncio.to_thread(
                    storage.upload_fileobj,
                    key,
                    data_or_spool.as_fileobj(),
                    size_bytes,
                    content_type,
                )
            else:
                await asyncio.to_thread(storage.upload, key, data_or_spool, content_type)
        except Exception as exc:  # noqa: BLE001 — сбой MinIO фиксируем явно (503, если saved==0)
            ext_log = f".{ext_norm}" if ext_norm else ""
            logger.warning(
                "materials_service: не удалось загрузить файл (ext=%s, size=%d) в MinIO: %s",
                ext_log,
                size_bytes,
                exc,
            )
            upload_failures += 1
            skipped += 1
            continue
        saved_keys.append(key)
        uploaded_items.append((key, filename, size_bytes, content_type, sha256, indexable, ext_norm))

    if payload and not uploaded_items:
        # W1-04 (P2-07): сбой MinIO при отсутствии дублей — честный 503, а не `material_id=0`.
        if upload_failures > 0 and duplicates == 0:
            raise HTTPException(
                status_code=503,
                detail="Хранилище файлов временно недоступно, попробуйте позже",
            )
        return SaveResult(
            material_id=int(existing_material_id or 0), files_saved=0, files_skipped=skipped
        )

    # Статус выставляем по факту: есть что индексировать или файл идёт в quarantine-raw.
    uploaded_indexable = [item[5] for item in uploaded_items]
    status = "processing" if (quarantine_raw or any(uploaded_indexable)) else "ready"
    note = None
    notice_code = None
    if uploaded_items and not quarantine_raw and not any(uploaded_indexable):
        note = extractors.UNSUPPORTED_NOTE
        notice_code = "unsupported_format"
    effective_moderation = "pending" if quarantine_raw else (moderation_status or "approved")

    _valid_source_kinds = {"digital", "photo", "scan", "handwritten", "slides", "archive"}
    _valid_title_sources = {"manual", "vision", "llm", "heuristic", "filename", "legacy"}
    resolved_source_kind = str(source_kind or "").strip().lower()
    if resolved_source_kind not in _valid_source_kinds:
        tag_set = {str(t).strip().lower() for t in (tags or [])}
        if parsed_title.source_kind in _valid_source_kinds:
            resolved_source_kind = str(parsed_title.source_kind)
        elif "scan-material" in tag_set:
            resolved_source_kind = "scan"
        elif "photo-material" in tag_set:
            resolved_source_kind = "photo"
        elif kinds and all(k == extractors.KIND_IMAGE for k in kinds):
            resolved_source_kind = "photo"
        elif any(item[6] in ("ppt", "pptx") for item in uploaded_items):
            resolved_source_kind = "slides"
        elif any(item[6] in ("zip", "rar", "7z", "tar", "gz") for item in uploaded_items):
            resolved_source_kind = "archive"
        else:
            resolved_source_kind = "digital"

    resolved_page_count: int | None = (
        int(page_count) if (page_count is not None and int(page_count) > 0) else parsed_title.page_count
    )
    if resolved_page_count is None:
        for t in tags or []:
            m_pg = re.fullmatch(r"photo-pages-(\d{1,4})", str(t).strip().lower())
            if m_pg and int(m_pg.group(1)) > 0:
                resolved_page_count = int(m_pg.group(1))
                break

    resolved_title_source = str(title_source or "").strip().lower()
    if resolved_title_source not in _valid_title_sources:
        resolved_title_source = "legacy" if parsed_title.clean_title else "heuristic"

    # W2-05: фактическое происхождение новых материалов (без COALESCE из subjects.department_id!).
    origin_teacher_id = links.teacher_id
    origin_department_id: int | None = None
    origin_institute_id = links.institute_id
    if origin_teacher_id is not None:
        td_row = (
            await db.execute(
                text(
                    "SELECT t.department_id, d.institute_id "
                    "FROM teachers t LEFT JOIN departments d ON d.id = t.department_id "
                    "WHERE t.id = :tid"
                ),
                {"tid": int(origin_teacher_id)},
            )
        ).first()
        if td_row is not None:
            origin_department_id = int(td_row[0]) if td_row[0] is not None else None
            if origin_institute_id is None and td_row[1] is not None:
                origin_institute_id = int(td_row[1])

    material = Material(
        title=title,
        description=description,
        discipline=links.discipline,
        institute=links.institute,
        course=course,
        semester=semester,
        teacher=links.teacher,
        type=type_,
        tags=tags or [],
        uploader_hash=uploader_hash,
        status=status,
        error_message=note,
        indexing_notice_code=notice_code,
        source_kind=resolved_source_kind,
        page_count=resolved_page_count,
        title_source=resolved_title_source,
        chunk_count=0,
        institute_id=links.institute_id,
        subject_id=links.subject_id,
        teacher_id=links.teacher_id,
        origin_institute_id=origin_institute_id,
        origin_department_id=origin_department_id,
        origin_teacher_id=origin_teacher_id,
        moderation_status=effective_moderation,
        moderation_note=moderation_note,
        uploader_kind=uploader_kind,
    )

    is_student = (
        ("anonymous-source" in (tags or []))
        or str(uploader_kind or "").strip().lower() in ("web", "bot")
    )
    saved = 0
    staged_events = 0
    try:
        db.add(material)
        await db.flush()

        for key, filename, size_bytes, content_type, sha256, indexable, ext_norm in uploaded_items:
            file_orig_sha = (original_sha256 or sha256) if len(uploaded_items) == 1 else sha256
            if quarantine_raw:
                raw_key_val = key
                san_status = "pending"
                prev_status = "pending"
            elif is_student:
                raw_key_val = None
                san_status = "legacy"
                prev_status = "none"
            else:
                raw_key_val = None
                san_status = "skipped_official"
                prev_status = "none"

            # H-3: атомарная вставка; при гонке (файл только что вставил другой запрос)
            # строка не создаётся, а удаление объекта-сироты фиксируется в outbox.
            insert_stmt = (
                pg_insert(MaterialFile)
                .values(
                    material_id=material.id,
                    filename=filename,
                    storage_key=key,
                    size=size_bytes,
                    file_hash=sha256,
                    mime_type=content_type,
                    original_sha256=file_orig_sha,
                    original_ext=ext_norm,
                    raw_storage_key=raw_key_val,
                    sanitization_status=san_status,
                    preview_status=prev_status,
                    preview_pages=0,
                )
                .on_conflict_do_nothing(index_elements=["file_hash"])
                .returning(MaterialFile.id)
            )
            inserted_id = (await db.execute(insert_stmt)).scalar_one_or_none()
            if inserted_id is None:
                # Не удаляем `key` из `saved_keys`: если транзакция откатится позже до commit(),
                # запись outbox также откатится, и `stage_orphan_deletions_best_effort(saved_keys)`
                # обязан компенсировать этот объект в MinIO.
                await stage_delete_minio_object(
                    db,
                    storage_key=key,
                    reason="duplicate_race_orphan",
                )
                staged_events += 1
                duplicates += 1
                skipped += 1
                continue
            saved += 1
            if indexable:
                # W1-04 (B-2.1/B-2.2): задача индексации пишется в outbox В ТОЙ ЖЕ транзакции.
                await stage_index_material(
                    db,
                    material_id=int(material.id),
                    storage_key=key,
                    queue=task_queue,
                )
                staged_events += 1

        # Ни одного файла не сохранилось (все — дубликаты/гонка):
        # материал без файлов не оставляем — удаляем и коммитим outbox-удаления сирот.
        if payload and saved == 0:
            winner_id = existing_material_id
            if winner_id is None:
                hashes = [item[4] for item in uploaded_items]
                winner = await find_duplicate_file(db, *hashes)
                winner_id = int(winner.material_id) if winner else None
            await db.delete(material)
            await db.commit()
            if staged_events:
                await _drain_outbox_after_commit()
            logger.debug("materials_service: ни один файл не сохранён — материал-пустышка откатан")
            return SaveResult(material_id=int(winner_id or 0), files_saved=0, files_skipped=skipped)

        # W1-04 (B-2.2): dHash записывается атомарно в той же транзакции, что и материал/outbox.
        if phash_value is not None:
            from . import ugc_dedup

            await ugc_dedup.save_phash(db, int(material.id), phash_value)

        # Трек A.2: для сразу `approved` материалов без индексации в воркере
        # (нет индексируемых файлов / .doc / metadata-only) считаем applicability сразу.
        if effective_moderation == "approved" and status == "ready":
            from .applicability_service import refresh_material_applicability_async

            await refresh_material_applicability_async(
                db, int(material.id), recompute_centroid=False
            )

        # W3-01a: `search_tsv` автоматически формируется триггером `trg_materials_sync_search_tsv`
        # через `materials_build_search_tsv(...)` (лимит `content_text` = 16 000 симв.).
        await db.commit()
    except Exception:
        try:
            await db.rollback()
        except Exception as rollback_exc:  # noqa: BLE001
            logger.warning("materials_service: ошибка rollback: %s", rollback_exc)
        # Транзакция не зафиксирована — компенсирующее удаление через outbox (или напрямую при сбое БД).
        await stage_orphan_deletions_best_effort(
            saved_keys, reason="create_material_rollback"
        )
        raise

    material_id = int(material.id)
    if (material.moderation_status or "approved") == "approved":
        await bump_ai_cache_epoch()
    if staged_events:
        await _drain_outbox_after_commit()
    return SaveResult(material_id=material_id, files_saved=saved, files_skipped=skipped)
