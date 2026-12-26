"""Сервис реестра `takedown_hashes` (Трек B.4): проверка SHA-256 + dHash ДО MinIO.

Инварианты:
* 0 ML-зависимостей и 0 вызовов DeepSeek (`Pillow` + опциональный ленивый `pymupdf` для PDF).
* При отсутствии `pymupdf`, невизуальном или битом файле `compute_visual_dhash`
  возвращает `None` без исключений (fail-open для dHash, проверка по SHA-256 работает).
* Сетевые вызовы MinIO при снятии материала выполняются строго вне транзакции БД.
"""
from __future__ import annotations

import asyncio
import hashlib
import logging
import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Literal

from PIL import Image
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.ext.asyncio import AsyncSession

from .. import storage
from ..config import settings
from ..models import UserReport
from ..observability import safe_filename_meta
from ..repositories import takedown_repo
from . import ugc_dedup
from .ai_cache import bump_ai_cache_epoch
from .material_delivery import drain_outbox_after_tx
from .outbox import collect_file_minio_keys
from .upload_stream import SpooledUpload

logger = logging.getLogger(__name__)

TAKEDOWN_BLOCK_DETAIL = (
    "Материал заблокирован по требованию правообладателя или правилам площадки."
)
TAKEDOWN_BLOCK_CODE = "takedown_blocked"
MAX_DHASH_BYTES = 30 * 1024 * 1024
IMAGE_EXTS = frozenset({"png", "jpg", "jpeg", "webp", "bmp", "tif", "tiff"})
Image.MAX_IMAGE_PIXELS = 50_000_000

_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_DHASH_RE = re.compile(r"^[0-9a-f]{16}$")
_BMP_MAGIC = b"BM"
_TIFF_MAGIC = (b"II*\x00", b"MM\x00*")
_JPEG_MAGIC = b"\xff\xd8\xff"
_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"


@dataclass(frozen=True, slots=True)
class TakedownMatch:
    matched: bool
    match_type: Literal["sha256", "dhash"] | None = None
    record_id: int | None = None
    reason: str | None = None
    distance: int | None = None


class TakedownBlockedError(Exception):
    """Загружаемый файл совпал с реестром `takedown_hashes` (отдаётся как HTTP 451)."""

    def __init__(
        self,
        match: TakedownMatch,
        *,
        detail: str = TAKEDOWN_BLOCK_DETAIL,
        code: str = TAKEDOWN_BLOCK_CODE,
    ) -> None:
        super().__init__(detail)
        self.match = match
        self.detail = detail
        self.code = code


def compute_file_sha256(data: bytes) -> str:
    """Возвращает 64-символьный SHA-256 hex в нижнем регистре."""
    return hashlib.sha256(data or b"").hexdigest()


def normalize_sha256(value: str | None) -> str | None:
    raw = str(value or "").strip().lower()
    if not raw:
        return None
    if not _SHA256_RE.fullmatch(raw):
        raise ValueError("sha256 должен содержать ровно 64 hex-символа")
    return raw


def normalize_dhash(value: str | None) -> str | None:
    raw = str(value or "").strip().lower()
    if not raw:
        return None
    if not _DHASH_RE.fullmatch(raw):
        raise ValueError("dhash должен содержать ровно 16 hex-символов")
    return raw


def _try_norm_sha256(value: str | None) -> str | None:
    raw = str(value or "").strip().lower()
    return raw if _SHA256_RE.fullmatch(raw) else None


def _try_norm_dhash(value: str | None) -> str | None:
    raw = str(value or "").strip().lower()
    return raw if _DHASH_RE.fullmatch(raw) else None


def hamming_distance_hex64(a: str, b: str) -> int:
    """Расстояние Хэмминга между двумя 64-битными hex-строками."""
    norm_a = normalize_dhash(a)
    norm_b = normalize_dhash(b)
    assert norm_a is not None and norm_b is not None
    return ugc_dedup.hamming_distance(int(norm_a, 16), int(norm_b, 16))


def _ext_from_name(filename: str | None) -> str:
    name = str(filename or "").strip().lower()
    if "." not in name:
        return ""
    return name.rsplit(".", 1)[-1].strip()


def _detect_visual_kind(
    filename: str | None,
    mime_type: str | None,
    head_bytes: bytes = b"",
) -> Literal["pdf", "image"] | None:
    head = head_bytes[:1024] if head_bytes else b""
    ext = _ext_from_name(filename)
    mime = str(mime_type or "").split(";", 1)[0].strip().lower()
    if b"%PDF" in head or ext == "pdf" or mime == "application/pdf":
        return "pdf"
    if (
        head.startswith(_PNG_MAGIC)
        or head.startswith(_JPEG_MAGIC)
        or (head[:4] == b"RIFF" and head[8:12] == b"WEBP")
        or head.startswith(_BMP_MAGIC)
        or head[:4] in _TIFF_MAGIC
    ):
        return "image"
    if ext in IMAGE_EXTS or mime.startswith("image/"):
        return "image"
    return None


def is_visual_candidate(
    filename: str | None,
    mime_type: str | None,
    head_bytes: bytes = b"",
) -> bool:
    """True для поддерживаемых изображений и PDF (где применим `dhash`)."""
    return _detect_visual_kind(filename, mime_type, head_bytes) is not None


def compute_visual_dhash(
    data: bytes,
    filename: str | None = None,
    mime_type: str | None = None,
) -> str | None:
    """64-битный dHash (16 hex lowercase) для изображений и 1-й страницы PDF.

    Для `.docx`/`.txt`/`.py`/битых файлов или при отсутствии `pymupdf` возвращает `None`.
    """
    if not data or len(data) > MAX_DHASH_BYTES:
        return None
    kind = _detect_visual_kind(filename, mime_type, data[:1024])
    if kind is None:
        return None
    try:
        if kind == "pdf":
            val = ugc_dedup.dhash_from_pdf_bytes(data)
        else:
            val = ugc_dedup.dhash_from_bytes(data)
    except Exception:  # noqa: BLE001 — fail-open: не роняем проверку из-за битого файла
        return None
    if val is None:
        return None
    return ugc_dedup.phash_hex(val)


def _max_distance(override: int | None) -> int:
    raw = settings.takedown_dhash_max_distance if override is None else override
    return max(0, min(12, int(raw)))


def _collect_valid_sha256(
    sha256: str | None, extra_sha256: Sequence[str] = ()
) -> list[str]:
    out: list[str] = []
    for raw in (sha256, *extra_sha256):
        norm = _try_norm_sha256(raw)
        if norm and norm not in out:
            out.append(norm)
    return out


def _match_dhash_rows(
    target_hex: str, rows: Sequence[tuple[int, str, str]], max_dist: int
) -> TakedownMatch | None:
    target_int = int(target_hex, 16)
    best: TakedownMatch | None = None
    for rec_id, stored_hex, reason in rows:
        norm_stored = _try_norm_dhash(stored_hex)
        if norm_stored is None:
            continue
        dist = ugc_dedup.hamming_distance(int(norm_stored, 16), target_int)
        if dist <= max_dist and (best is None or dist < (best.distance or 999)):
            best = TakedownMatch(
                matched=True,
                match_type="dhash",
                record_id=int(rec_id),
                reason=str(reason),
                distance=dist,
            )
            if dist == 0:
                return best
    return best


async def check_takedown_match_async(
    db: AsyncSession,
    *,
    sha256: str | None = None,
    extra_sha256: Sequence[str] = (),
    dhash: str | None = None,
    max_distance: int | None = None,
) -> TakedownMatch:
    """Async-проверка совпадения по точному `sha256` и перцептивному `dhash`."""
    sha_list = _collect_valid_sha256(sha256, extra_sha256)
    if sha_list:
        hit = await takedown_repo.find_by_sha256_async(db, sha_list)
        if hit is not None:
            return TakedownMatch(
                matched=True,
                match_type="sha256",
                record_id=int(hit["id"]),
                reason=str(hit["reason"]),
                distance=0,
            )

    norm_dhash = _try_norm_dhash(dhash)
    if norm_dhash is not None:
        rows = await takedown_repo.list_dhash_candidates_async(db)
        matched = _match_dhash_rows(norm_dhash, rows, _max_distance(max_distance))
        if matched is not None:
            return matched

    return TakedownMatch(matched=False)


def check_takedown_match_sync(
    conn_or_engine: Connection | Engine,
    *,
    sha256: str | None = None,
    extra_sha256: Sequence[str] = (),
    dhash: str | None = None,
    max_distance: int | None = None,
) -> TakedownMatch:
    """Sync-проверка совпадения по `sha256`/`dhash` для воркера и CLI."""
    def _run(conn: Connection) -> TakedownMatch:
        sha_list = _collect_valid_sha256(sha256, extra_sha256)
        if sha_list:
            hit = takedown_repo.find_by_sha256_sync(conn, sha_list)
            if hit is not None:
                return TakedownMatch(
                    matched=True,
                    match_type="sha256",
                    record_id=int(hit["id"]),
                    reason=str(hit["reason"]),
                    distance=0,
                )
        norm_dhash = _try_norm_dhash(dhash)
        if norm_dhash is not None:
            rows = takedown_repo.list_dhash_candidates_sync(conn)
            matched = _match_dhash_rows(norm_dhash, rows, _max_distance(max_distance))
            if matched is not None:
                return matched
        return TakedownMatch(matched=False)

    if isinstance(conn_or_engine, Engine):
        with conn_or_engine.connect() as conn:
            return _run(conn)
    return _run(conn_or_engine)


async def check_file_payload_async(
    db: AsyncSession,
    *,
    sha256: str | None = None,
    extra_sha256: Sequence[str] = (),
    data: bytes | None = None,
    spool: SpooledUpload | None = None,
    filename: str | None = None,
    mime_type: str | None = None,
    max_distance: int | None = None,
) -> TakedownMatch:
    """Проверяет `sha256` без чтения тела; `dhash` вычисляет только для визуальных файлов."""
    effective_sha = sha256
    if effective_sha is None:
        if spool is not None:
            effective_sha = spool.sha256
        elif data is not None:
            effective_sha = await asyncio.to_thread(compute_file_sha256, data)

    sha_match = await check_takedown_match_async(
        db, sha256=effective_sha, extra_sha256=extra_sha256
    )
    if sha_match.matched:
        return sha_match

    head = spool.head_bytes if spool is not None else (data[:1024] if data else b"")
    size = spool.size if spool is not None else len(data or b"")
    fname = filename or (spool.filename if spool is not None else None)
    mime = mime_type or (spool.content_type if spool is not None else None)
    if size <= 0 or size > MAX_DHASH_BYTES or not is_visual_candidate(fname, mime, head):
        return TakedownMatch(matched=False)

    blob = data if data is not None else (
        await asyncio.to_thread(spool.read_all_bytes) if spool is not None else b""
    )
    computed_dhash = await asyncio.to_thread(compute_visual_dhash, blob, fname, mime)
    if computed_dhash is None:
        return TakedownMatch(matched=False)
    return await check_takedown_match_async(
        db, dhash=computed_dhash, max_distance=max_distance
    )


async def ensure_file_allowed_async(
    db: AsyncSession,
    *,
    sha256: str | None = None,
    extra_sha256: Sequence[str] = (),
    data: bytes | None = None,
    spool: SpooledUpload | None = None,
    filename: str | None = None,
    mime_type: str | None = None,
) -> None:
    """Бросает `TakedownBlockedError` (HTTP 451), если файл заблокирован в `takedown_hashes`."""
    match = await check_file_payload_async(
        db,
        sha256=sha256,
        extra_sha256=extra_sha256,
        data=data,
        spool=spool,
        filename=filename,
        mime_type=mime_type,
    )
    if match.matched:
        fname = filename or (spool.filename if spool is not None else "")
        logger.info(
            "takedown: заблокирована загрузка (%s, match=%s, rec=%s, dist=%s)",
            safe_filename_meta(fname),
            match.match_type,
            match.record_id,
            match.distance,
        )
        raise TakedownBlockedError(match)


async def ensure_spools_allowed_async(
    db: AsyncSession, spools: Sequence[SpooledUpload]
) -> None:
    """Проверяет список потоковых файлов до любой записи в MinIO."""
    for spooled in spools:
        await ensure_file_allowed_async(
            db,
            sha256=spooled.sha256,
            spool=spooled,
            filename=spooled.filename,
            mime_type=spooled.content_type,
        )


def _read_minio_object_bytes(key: str) -> bytes | None:
    resp = None
    try:
        resp = storage.client().get_object(settings.minio_bucket, key)
        return resp.read()
    except Exception as exc:  # noqa: BLE001 — fail-open при отсутствующем/недоступном файле
        logger.warning("takedown: не удалось прочитать %r из MinIO: %s", key, type(exc).__name__)
        return None
    finally:
        if resp is not None:
            try:
                resp.close()
                resp.release_conn()
            except Exception:  # noqa: BLE001
                pass


def _clean_reason(reason: str) -> str:
    cleaned = str(reason or "").replace("\x00", "").strip()
    if not cleaned:
        raise ValueError("Причина блокировки (reason) обязательна")
    return cleaned[:1000]


def _clean_added_by(added_by: str | None) -> str:
    return (str(added_by or "admin").replace("\x00", "").strip() or "admin")[:128]


def _clean_filename(filename: str | None) -> str | None:
    cleaned = str(filename or "").replace("\x00", "").strip()
    return cleaned[:255] if cleaned else None


async def register_takedown_hash(
    db: AsyncSession,
    *,
    sha256: str | None = None,
    dhash: str | None = None,
    reason: str,
    source_report_id: int | None = None,
    source_material_id: int | None = None,
    original_filename: str | None = None,
    added_by: str = "admin",
    commit: bool = True,
) -> tuple[dict[str, Any], bool]:
    norm_sha = normalize_sha256(sha256)
    norm_dhash = normalize_dhash(dhash)
    if norm_sha is None and norm_dhash is None:
        raise ValueError("Нужно указать sha256 и/или dhash")
    cleaned_reason = _clean_reason(reason)
    if source_report_id is not None and not await takedown_repo.report_exists_async(db, source_report_id):
        raise LookupError(f"Обращение #{source_report_id} не найдено")
    record, created = await takedown_repo.upsert_takedown_hash_async(
        db,
        sha256=norm_sha,
        dhash=norm_dhash,
        reason=cleaned_reason,
        source_report_id=int(source_report_id) if source_report_id is not None else None,
        source_material_id=int(source_material_id) if source_material_id is not None else None,
        original_filename=_clean_filename(original_filename),
        added_by=_clean_added_by(added_by),
    )
    if commit:
        await takedown_repo.commit_tx(db)
    return record, created


async def _extract_material_hash_entries(
    files: Sequence[Any],
    existing_phash: str | None,
) -> list[dict[str, str | None]]:
    """Собирает пары `(sha256, dhash, filename)` по файлам материала (MinIO вне транзакции БД)."""
    entries: list[dict[str, str | None]] = []
    seen_sha: set[str] = set()
    seen_dhash_only: set[str] = set()
    fallback_phash = _try_norm_dhash(existing_phash)

    for idx, f in enumerate(files):
        def _val(key: str, default: Any = None) -> Any:
            return f.get(key, default) if isinstance(f, dict) else getattr(f, key, default)

        fname = _clean_filename(_val("filename"))
        mime = str(_val("mime_type") or "")
        file_sha = _try_norm_sha256(_val("file_hash"))
        orig_sha = _try_norm_sha256(_val("original_sha256"))
        size_bytes = int(_val("size") or 0)
        storage_key = str(_val("storage_key") or "").strip()

        computed_dhash: str | None = None
        need_blob = bool(
            storage_key
            and size_bytes <= MAX_DHASH_BYTES
            and (is_visual_candidate(fname, mime) or file_sha is None)
        )
        if need_blob:
            blob = await asyncio.to_thread(_read_minio_object_bytes, storage_key)
            if blob:
                if file_sha is None:
                    file_sha = await asyncio.to_thread(compute_file_sha256, blob)
                computed_dhash = await asyncio.to_thread(compute_visual_dhash, blob, fname, mime)

        if computed_dhash is None and idx == 0 and fallback_phash is not None:
            computed_dhash = fallback_phash

        if file_sha and file_sha not in seen_sha:
            seen_sha.add(file_sha)
            entries.append({"sha256": file_sha, "dhash": computed_dhash, "filename": fname})
        if orig_sha and orig_sha != file_sha and orig_sha not in seen_sha:
            seen_sha.add(orig_sha)
            entries.append({"sha256": orig_sha, "dhash": computed_dhash, "filename": fname})
        if not file_sha and not orig_sha and computed_dhash and computed_dhash not in seen_dhash_only:
            seen_dhash_only.add(computed_dhash)
            entries.append({"sha256": None, "dhash": computed_dhash, "filename": fname})

    if not entries and fallback_phash is not None:
        entries.append({"sha256": None, "dhash": fallback_phash, "filename": None})
    return entries


async def register_hashes_from_material(
    db: AsyncSession,
    *,
    material_id: int,
    reason: str,
    source_report_id: int | None = None,
    added_by: str = "admin",
    commit: bool = True,
) -> list[dict[str, Any]]:
    """Извлекает хеши существующего материала в `takedown_hashes` без его удаления."""
    cleaned_reason = _clean_reason(reason)
    if source_report_id is not None and not await takedown_repo.report_exists_async(db, source_report_id):
        raise LookupError(f"Обращение #{source_report_id} не найдено")
    material, files, existing_phash = await takedown_repo.get_material_snapshot_async(db, material_id)
    if material is None:
        raise LookupError(f"Материал #{material_id} не найден")
    # Не держим открытую read-only транзакцию во время чтения файлов из MinIO.
    await takedown_repo.rollback_readonly_tx(db)
    entries = await _extract_material_hash_entries(files, existing_phash)
    saved: list[dict[str, Any]] = []
    for entry in entries:
        rec, _created = await takedown_repo.upsert_takedown_hash_async(
            db,
            sha256=entry["sha256"],
            dhash=entry["dhash"],
            reason=cleaned_reason,
            source_report_id=int(source_report_id) if source_report_id is not None else None,
            source_material_id=int(material_id),
            original_filename=entry["filename"],
            added_by=_clean_added_by(added_by),
        )
        saved.append(rec)
    if commit:
        await takedown_repo.commit_tx(db)
    return saved


async def takedown_material_and_register_hashes(
    db: AsyncSession,
    *,
    material_id: int,
    reason: str,
    source_report_id: int | None = None,
    added_by: str = "admin",
    commit: bool = True,
    drain_outbox: bool = True,
) -> dict[str, Any]:
    """Полный takedown: регистрация хешей + `rejected` + удаление MinIO через Outbox."""
    cleaned_reason = _clean_reason(reason)
    mid = int(material_id)
    if source_report_id is not None and not await takedown_repo.report_exists_async(db, source_report_id):
        raise LookupError(f"Обращение #{source_report_id} не найдено")
    material, files, existing_phash = await takedown_repo.get_material_snapshot_async(db, mid)
    if material is None:
        raise LookupError(f"Материал #{mid} не найден")

    primary_keys, aux_keys = collect_file_minio_keys(files)
    all_keys = primary_keys + aux_keys
    # Чтение MinIO для вычисления dHash — строго вне транзакции БД.
    await takedown_repo.rollback_readonly_tx(db)
    entries = await _extract_material_hash_entries(files, existing_phash)

    saved_hashes: list[dict[str, Any]] = []
    for entry in entries:
        rec, _created = await takedown_repo.upsert_takedown_hash_async(
            db,
            sha256=entry["sha256"],
            dhash=entry["dhash"],
            reason=cleaned_reason,
            source_report_id=int(source_report_id) if source_report_id is not None else None,
            source_material_id=mid,
            original_filename=entry["filename"],
            added_by=_clean_added_by(added_by),
        )
        saved_hashes.append(rec)

    enqueued = await takedown_repo.apply_material_takedown_db_async(
        db,
        material_id=mid,
        reason=cleaned_reason,
        all_minio_keys=all_keys,
        outbox_reason="material_takedown",
    )
    if commit:
        await takedown_repo.commit_tx(db)
        await bump_ai_cache_epoch()
        if drain_outbox and enqueued > 0:
            await drain_outbox_after_tx(limit=max(20, enqueued))

    return {
        "material_id": mid,
        "moderation_status": "rejected",
        "added_hashes": len(saved_hashes),
        "enqueued_deletes": enqueued,
        "reason": cleaned_reason,
        "hashes": saved_hashes,
    }


async def list_takedown_hashes_async(
    db: AsyncSession, *, q: str | None = None, limit: int = 50, offset: int = 0
) -> dict[str, Any]:
    items, total = await takedown_repo.list_takedown_hashes_async(
        db, q=q, limit=limit, offset=offset
    )
    return {"items": items, "total": total}


async def delete_takedown_hash_async(db: AsyncSession, takedown_id: int) -> bool:
    deleted = await takedown_repo.delete_by_id_async(db, takedown_id)
    if deleted:
        await takedown_repo.commit_tx(db)
    return deleted


async def release_readonly_tx(db: AsyncSession) -> None:
    """Освобождает read-only транзакцию перед длинным sync-вызовом в роутере."""
    await takedown_repo.rollback_readonly_tx(db)


def attach_takedown_to_report_log(report: UserReport, summary: dict[str, Any]) -> None:
    """Записывает сводку takedown в `report.auto_action_log['resolution']`."""
    log = dict(report.auto_action_log or {})
    resolution = dict(log.get("resolution") or {})
    resolution["deleted_objects"] = int(summary.get("enqueued_deletes") or 0)
    resolution["takedown_hashes_added"] = int(summary.get("added_hashes") or 0)
    log["resolution"] = resolution
    report.auto_action_log = log


__all__ = [
    "MAX_DHASH_BYTES",
    "TAKEDOWN_BLOCK_CODE",
    "TAKEDOWN_BLOCK_DETAIL",
    "TakedownBlockedError",
    "TakedownMatch",
    "attach_takedown_to_report_log",
    "check_file_payload_async",
    "check_takedown_match_async",
    "check_takedown_match_sync",
    "compute_file_sha256",
    "compute_visual_dhash",
    "delete_takedown_hash_async",
    "ensure_file_allowed_async",
    "ensure_spools_allowed_async",
    "hamming_distance_hex64",
    "is_visual_candidate",
    "list_takedown_hashes_async",
    "normalize_dhash",
    "normalize_sha256",
    "register_hashes_from_material",
    "register_takedown_hash",
    "release_readonly_tx",
    "takedown_material_and_register_hashes",
]
