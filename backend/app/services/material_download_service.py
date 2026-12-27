"""Потоковая отдача файлов материалов: Range/206/416, `%PDF-` magic check, честный `downloads` (Фаза F.1)."""
from __future__ import annotations

import asyncio
import logging
import re

from fastapi import HTTPException, Request, Response
from fastapi.responses import StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession

from ..config import settings
from ..models import Material, MaterialFile
from ..repositories import materials_repo
from .downloads import build_public_download_filename, content_disposition
from .material_delivery import (
    DOWNLOAD_CHUNK_BYTES,
    increment_downloads,
    iter_minio_stream,
    open_minio_object,
    release_minio_response,
    stat_minio_object,
)

logger = logging.getLogger(__name__)

INLINE_MIME = "application/pdf"
#: Фаза F.2 (`PII-004`): блокировка публичной отдачи несанитизированного legacy.
BLOCK_LEGACY_UNSANITIZED_DOWNLOADS: bool = True
_BASE_BLOCKED_SANITIZATION_STATUSES = frozenset(
    {"pending", "failed", "manual_review", "quarantine", "rejected"}
)
_RANGE_RE = re.compile(r"^\s*bytes=(\d*)-(\d*)\s*$", re.IGNORECASE)


class RangeNotSatisfiableError(ValueError):
    """Запрошенный заголовок `Range` невалиден или выходит за пределы файла."""

    def __init__(self, total_size: int) -> None:
        super().__init__(f"Range not satisfiable for size {total_size}")
        self.total_size = max(0, int(total_size))


def is_sanitization_blocked(sanitization_status: str) -> bool:
    blocked = set(_BASE_BLOCKED_SANITIZATION_STATUSES)
    if BLOCK_LEGACY_UNSANITIZED_DOWNLOADS or bool(
        getattr(settings, "block_legacy_unsanitized_downloads", False)
    ):
        blocked.add("legacy")
    return str(sanitization_status or "").strip().lower() in blocked


def parse_byte_range(range_header: str | None, total_size: int) -> tuple[int, int] | None:
    """Разбирает single-range `Range: bytes=<start>-<end>`; иначе `RangeNotSatisfiableError`."""
    if range_header is None or not str(range_header).strip():
        return None
    raw = str(range_header).strip()
    if "," in raw or total_size <= 0:
        raise RangeNotSatisfiableError(total_size)
    match = _RANGE_RE.match(raw)
    if not match:
        raise RangeNotSatisfiableError(total_size)
    start_s, end_s = match.group(1), match.group(2)
    if not start_s and not end_s:
        raise RangeNotSatisfiableError(total_size)
    if not start_s:
        suffix = int(end_s)
        if suffix <= 0:
            raise RangeNotSatisfiableError(total_size)
        return max(0, total_size - suffix), total_size - 1
    start = int(start_s)
    if start >= total_size:
        raise RangeNotSatisfiableError(total_size)
    end = int(end_s) if end_s else (total_size - 1)
    if end < start:
        raise RangeNotSatisfiableError(total_size)
    return start, min(end, total_size - 1)


def _format_etag(raw_etag: str | None) -> str | None:
    val = str(raw_etag or "").strip()
    if not val:
        return None
    return val if (val.startswith('"') and val.endswith('"')) else f'"{val.strip(chr(34))}"'


class MaterialDownloadService:
    """ООП-сервис потоковой отдачи файлов с `Range/206` и честным учётом `downloads`."""

    @staticmethod
    async def serve_file_download(
        file_record: MaterialFile,
        material: Material,
        *,
        inline: bool,
        download: bool,
        preview: bool = False,
        is_admin: bool,
        db: AsyncSession,
        request: Request | None = None,
    ) -> Response:
        storage_key = str(file_record.storage_key or "")
        sanitization_status = str(getattr(file_record, "sanitization_status", "legacy") or "legacy")
        if not is_admin:
            if (material.moderation_status or "approved") != "approved":
                raise HTTPException(404, "File not found")
            if storage_key.startswith("quarantine-raw/") or is_sanitization_blocked(sanitization_status):
                raise HTTPException(404, "File not found")

        material_id = int(file_record.material_id)
        mime_raw = str(file_record.mime_type or "").strip()
        display_name, ext = build_public_download_filename(material, file_record)
        range_header = request.headers.get("range") if request is not None else None

        await materials_repo.close_session(db)

        total_size: int | None = None
        etag: str | None = None
        try:
            stat = await stat_minio_object(storage_key)
            total_size = int(getattr(stat, "size", 0) or 0)
            etag = _format_etag(getattr(stat, "etag", None))
        except Exception as exc:  # noqa: BLE001
            if range_header:
                logger.warning("materials: stat_object недоступен для %r: %s", storage_key, exc)
                raise HTTPException(404, "File not found in storage") from exc
            logger.debug("materials: stat_object пропущен для %r: %s", storage_key, exc)

        byte_range: tuple[int, int] | None = None
        if range_header and total_size is not None:
            try:
                byte_range = parse_byte_range(range_header, total_size)
            except RangeNotSatisfiableError as exc:
                return Response(
                    status_code=416,
                    headers={"Accept-Ranges": "bytes", "Content-Range": f"bytes */{exc.total_size}"},
                )

        is_range = byte_range is not None
        if is_range:
            assert byte_range is not None and total_size is not None
            start, end = byte_range
            expected_len, status_code = end - start + 1, 206
        else:
            start, end = 0, max(0, (total_size or 0) - 1)
            expected_len, status_code = total_size, 200

        try:
            response = await open_minio_object(
                storage_key,
                offset=(start if is_range else None),
                length=(expected_len if is_range else None),
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("materials: объект %r недоступен в MinIO: %s", storage_key, exc)
            raise HTTPException(404, "File not found in storage") from exc

        if expected_len is None:
            try:
                cl = response.headers.get("Content-Length")
                if cl is not None:
                    expected_len = int(cl)
                    total_size = expected_len if total_size is None else total_size
                    end = max(0, expected_len - 1)
            except Exception:  # noqa: BLE001
                expected_len = None

        mime_lower = mime_raw.lower()
        is_pdf_candidate = mime_lower.startswith(INLINE_MIME) or ext == "pdf"
        is_pdf = False
        first_chunk: bytes | None = None

        if inline and not download and is_pdf_candidate and start == 0 and (expected_len is None or expected_len > 0):
            read_sz = min(DOWNLOAD_CHUNK_BYTES, expected_len) if (expected_len is not None and expected_len > 0) else DOWNLOAD_CHUNK_BYTES
            try:
                first_chunk = await asyncio.to_thread(response.read, read_sz)
            except Exception as exc:  # noqa: BLE001
                logger.warning("materials: сбой чтения заголовка PDF %r из MinIO: %s", storage_key, exc)
                await asyncio.to_thread(release_minio_response, response)
                raise HTTPException(404, "File not found in storage") from exc
            is_pdf = bool(first_chunk and first_chunk.lstrip().startswith(b"%PDF-"))
        elif inline and not download and mime_lower.startswith(INLINE_MIME) and start > 0:
            is_pdf = True

        serve_inline = bool(inline and not download and is_pdf)
        if serve_inline:
            media_type = INLINE_MIME
        elif mime_lower.startswith(INLINE_MIME) and not is_pdf and inline and not download:
            media_type = "application/octet-stream"
        else:
            media_type = mime_raw or "application/octet-stream"

        headers: dict[str, str] = {
            "Accept-Ranges": "bytes",
            "Content-Disposition": content_disposition(display_name, inline=serve_inline),
            "X-Content-Type-Options": "nosniff",
        }
        if expected_len is not None:
            headers["Content-Length"] = str(expected_len)
        if is_range and total_size is not None:
            headers["Content-Range"] = f"bytes {start}-{end}/{total_size}"
        if etag:
            headers["ETag"] = etag

        should_count = (
            (not preview)
            and (total_size is not None and total_size > 0)
            and ((not is_range) or (start == 0 and end == total_size - 1))
        )

        async def _stream_with_download_count():
            bytes_sent = 0
            completed = False
            try:
                async for chunk in iter_minio_stream(response, chunk_size=DOWNLOAD_CHUNK_BYTES, first_chunk=first_chunk):
                    bytes_sent += len(chunk)
                    yield chunk
                if expected_len is None or bytes_sent == expected_len:
                    completed = True
            except (asyncio.CancelledError, GeneratorExit):
                completed = False
                raise
            finally:
                if completed and should_count:
                    await increment_downloads(material_id)

        return StreamingResponse(
            _stream_with_download_count(),
            status_code=status_code,
            media_type=media_type,
            headers=headers,
        )


async def serve_file_download(
    file_record: MaterialFile,
    material: Material,
    *,
    inline: bool,
    download: bool,
    preview: bool = False,
    is_admin: bool,
    db: AsyncSession,
    request: Request | None = None,
) -> Response:
    return await MaterialDownloadService.serve_file_download(
        file_record, material, inline=inline, download=download,
        preview=preview, is_admin=is_admin, db=db, request=request,
    )


__all__ = [
    "BLOCK_LEGACY_UNSANITIZED_DOWNLOADS", "INLINE_MIME", "MaterialDownloadService",
    "RangeNotSatisfiableError", "is_sanitization_blocked", "parse_byte_range", "serve_file_download",
]
