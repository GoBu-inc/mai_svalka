"""Исполнитель бэкфилла `legacy` PDF (`official` + `student` через `BinarySanitizer`)."""
from __future__ import annotations

import hashlib
import logging
import sys
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any, Sequence

from sqlalchemy.engine import Connection, Engine
from sqlalchemy.exc import IntegrityError

from ... import storage as _storage
from ...config import settings
from .. import binary_sanitizer
from .models import (
    _DUP_HASH_SQL,
    _LOCK_FILE_SQL,
    _UPDATE_OFFICIAL_SQL,
    _UPDATE_STUDENT_SQL,
    PREVIEW_MAX_PAGES,
    STREAM_CHUNK_BYTES,
    TEMPFILE_THRESHOLD_BYTES,
    BackfillItemResult,
    LegacyPdfCandidate,
    _res,
    get_sync_engine as _get_sync_engine,
    is_pdf_magic,
    release_pdf_memory as _release_pdf_memory,
)

logger = logging.getLogger(__name__)


def _facade():
    return sys.modules.get("app.services.legacy_pdf_backfill")


def _dep(name: str, default):
    facade = _facade()
    if facade is not None and name in facade.__dict__:
        return facade.__dict__[name]
    return default


def _stream_minio_pdf(
    storage_key: str, *, expected_size: int = 0
) -> tuple[bytes | None, str | None, bytes, str, int]:
    """Потоково читает объект MinIO; при размере > 10 МБ пишет в `NamedTemporaryFile`."""
    storage_mod = _dep("storage", _storage)
    resp = storage_mod.client().get_object(settings.minio_bucket, storage_key)
    hasher, head, mem_buf = hashlib.sha256(), bytearray(), bytearray()
    total_size, tmp_path, tmp_fh = 0, None, None
    try:
        if expected_size > TEMPFILE_THRESHOLD_BYTES:
            tmp_fh = tempfile.NamedTemporaryFile(suffix=".pdf", delete=False)
            tmp_path = tmp_fh.name
        while chunk := resp.read(STREAM_CHUNK_BYTES):
            hasher.update(chunk)
            total_size += len(chunk)
            if len(head) < 1024:
                head.extend(chunk[: 1024 - len(head)])
            if tmp_fh is None and (len(mem_buf) + len(chunk)) > TEMPFILE_THRESHOLD_BYTES:
                tmp_fh = tempfile.NamedTemporaryFile(suffix=".pdf", delete=False)
                tmp_path = tmp_fh.name
                if mem_buf:
                    tmp_fh.write(mem_buf)
                    mem_buf.clear()
            (tmp_fh.write(chunk) if tmp_fh is not None else mem_buf.extend(chunk))
    except Exception:
        if tmp_fh is not None:
            tmp_fh.close()
        if tmp_path:
            Path(tmp_path).unlink(missing_ok=True)
        raise
    finally:
        if tmp_fh is not None:
            tmp_fh.close()
        resp.close()
        resp.release_conn()
    raw_bytes = None if tmp_path is not None else bytes(mem_buf)
    mem_buf.clear()
    return raw_bytes, tmp_path, bytes(head), hasher.hexdigest(), total_size


def _cleanup_uploaded_keys(keys: Sequence[str]) -> None:
    storage_mod = _dep("storage", _storage)
    for key in keys:
        try:
            storage_mod.remove(key)
        except Exception as exc:  # noqa: BLE001
            logger.warning("b1_backfill: compensate remove(%r) failed: %s", key, exc)


def _upload_previews(file_id: int, previews: Sequence[bytes]) -> tuple[str, int, list[str]]:
    if not previews:
        return "failed", 0, []
    storage_mod = _dep("storage", _storage)
    uploaded: list[str] = []
    try:
        for idx, webp_bytes in enumerate(previews, start=1):
            p_key = f"preview/{int(file_id)}/p{idx}.webp"
            storage_mod.upload(p_key, webp_bytes, "image/webp")
            uploaded.append(p_key)
        return "ready", len(previews), uploaded
    except Exception as exc:  # noqa: BLE001
        logger.warning("b1_backfill: ошибка загрузки превью fid=%s: %s", file_id, exc)
        _cleanup_uploaded_keys(uploaded)
        return "failed", 0, []


def _lock_legacy_row(conn: Connection, file_id: int) -> tuple[bool, str]:
    locked = conn.execute(_LOCK_FILE_SQL, {"fid": file_id}).mappings().first()
    if locked is None:
        return False, "missing"
    cur_st = str(locked["sanitization_status"])
    return cur_st == "legacy", cur_st


def _dup_res(c: LegacyPdfCandidate, dup: Any, red_cnt: int, pages: int | None, t0: float) -> BackfillItemResult:
    return _res(
        c, "duplicate_clean_hash", t0, reason=f"duplicate_file_id={dup['id']}",
        redactions_count=red_cnt, pages_count=pages, duplicate_of=int(dup["material_id"]),
    )


class LegacyPdfProcessor:
    """Обрабатывает один `legacy` PDF (`official` или `student`) вне долгих транзакций БД."""

    @staticmethod
    def process_official(
        c: LegacyPdfCandidate, *, engine: Engine, raw_bytes: bytes | None,
        tmp_path: str | None, head: bytes, t0: float,
    ) -> BackfillItemResult:
        uploaded: list[str] = []
        if not is_pdf_magic(head):
            preview_status, preview_pages, san_note = "unsupported", 0, "not_pdf_magic"
            result_status, reason = "skipped_official_unsupported", "not_pdf_magic"
        else:
            previews = binary_sanitizer.generate_webp_previews(
                raw_bytes or b"", "pdf", max_pages=PREVIEW_MAX_PAGES, source_path=tmp_path
            )
            preview_status, preview_pages, uploaded = _upload_previews(c.file_id, previews)
            del previews
            san_note = None if preview_status == "ready" else "preview_failed"
            result_status = "skipped_official" if preview_status == "ready" else "skipped_official_preview_failed"
            reason = "" if preview_status == "ready" else "preview_generation_failed"

        try:
            with engine.begin() as conn:
                is_leg, cur_st = _lock_legacy_row(conn, c.file_id)
                if not is_leg:
                    _cleanup_uploaded_keys(uploaded)
                    return _res(c, "already_processed", t0, sanitization_status=cur_st)
                conn.execute(
                    _UPDATE_OFFICIAL_SQL,
                    {"note": san_note, "prev_st": preview_status, "prev_pages": preview_pages, "fid": c.file_id},
                )
        except Exception:
            _cleanup_uploaded_keys(uploaded)
            raise

        return _res(
            c, result_status, t0, sanitization_status="skipped_official",
            preview_status=preview_status, preview_pages=preview_pages, reason=reason,
        )

    @staticmethod
    def process_student(
        c: LegacyPdfCandidate, *, engine: Engine, raw_bytes: bytes | None,
        tmp_path: str | None, head: bytes, raw_sha256: str, t0: float,
    ) -> BackfillItemResult:
        if not is_pdf_magic(head):
            return _res(c, "not_pdf_magic", t0, reason="not_pdf_magic")

        storage_mod = _dep("storage", _storage)
        src_bytes = raw_bytes if raw_bytes is not None else Path(str(tmp_path)).read_bytes()
        res = binary_sanitizer.BinarySanitizer.sanitize(
            src_bytes, filename=c.filename or f"material_{c.material_id}_{c.file_id}.pdf",
            mime_type="application/pdf", original_ext="pdf", title=c.title,
            anonymous=True, official_source=False, owner_login=c.owner_login, repo_name=c.repo_name,
        )
        del src_bytes
        if not res.ok or res.status != "clean" or res.clean_bytes is None:
            return _res(
                c, f"sanitizer_{res.status or 'failed'}", t0,
                reason=str(res.note or "sanitize_failed")[:240], residual_pii=list(res.residual_pii or ()),
                redactions_count=int(res.redactions_count or 0), pages_count=res.pages_count,
            )

        clean_bytes = res.clean_bytes
        res.clean_bytes = None
        clean_sha256, clean_size = hashlib.sha256(clean_bytes).hexdigest(), len(clean_bytes)
        old_sha256, red_cnt = (c.file_hash or raw_sha256), int(res.redactions_count or 0)
        with engine.connect() as conn:
            dup = conn.execute(_DUP_HASH_SQL, {"h": clean_sha256, "fid": c.file_id}).mappings().first()
        if dup is not None:
            del clean_bytes
            return _dup_res(c, dup, red_cnt, res.pages_count, t0)

        clean_key = f"clean/{uuid.uuid4().hex}/material_{c.material_id}_{c.file_id}.pdf"
        uploaded, clean_tmp = [], None
        try:
            storage_mod.upload(clean_key, clean_bytes, "application/pdf")
            uploaded.append(clean_key)
            if clean_size > TEMPFILE_THRESHOLD_BYTES:
                with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as tf:
                    tf.write(clean_bytes)
                    clean_tmp = tf.name
                del clean_bytes
                previews = binary_sanitizer.generate_webp_previews(
                    b"", "pdf", max_pages=PREVIEW_MAX_PAGES, source_path=clean_tmp
                )
            else:
                previews = binary_sanitizer.generate_webp_previews(clean_bytes, "pdf", max_pages=PREVIEW_MAX_PAGES)
                del clean_bytes
            preview_status, preview_pages, prev_keys = _upload_previews(c.file_id, previews)
            del previews
            uploaded.extend(prev_keys)
        except Exception:
            _cleanup_uploaded_keys(uploaded)
            raise
        finally:
            if clean_tmp:
                Path(clean_tmp).unlink(missing_ok=True)

        note_parts = [f"b1:{res.note or 'clean'}"] + ([f"red={red_cnt}"] if red_cnt else [])
        if preview_status != "ready":
            note_parts.append("preview_failed")
        san_note = ";".join(note_parts)[:240]

        try:
            with engine.begin() as conn:
                is_leg, cur_st = _lock_legacy_row(conn, c.file_id)
                if not is_leg:
                    _cleanup_uploaded_keys(uploaded)
                    return _res(c, "already_processed", t0, sanitization_status=cur_st)
                dup_locked = conn.execute(_DUP_HASH_SQL, {"h": clean_sha256, "fid": c.file_id}).mappings().first()
                if dup_locked is not None:
                    _cleanup_uploaded_keys(uploaded)
                    return _dup_res(c, dup_locked, red_cnt, res.pages_count, t0)
                conn.execute(
                    _UPDATE_STUDENT_SQL,
                    {
                        "clean_key": clean_key, "clean_size": clean_size, "clean_sha": clean_sha256,
                        "old_sha": old_sha256, "note": san_note, "prev_st": preview_status,
                        "prev_pages": preview_pages, "fid": c.file_id,
                    },
                )
        except IntegrityError:
            _cleanup_uploaded_keys(uploaded)
            with engine.connect() as conn:
                dup_race = conn.execute(_DUP_HASH_SQL, {"h": clean_sha256, "fid": c.file_id}).mappings().first()
            if dup_race is not None:
                return _dup_res(c, dup_race, red_cnt, res.pages_count, t0)
            raise
        except Exception:
            _cleanup_uploaded_keys(uploaded)
            raise

        return _res(
            c, "clean" if preview_status == "ready" else "clean_preview_failed", t0, sanitization_status="clean",
            preview_status=preview_status, preview_pages=preview_pages,
            reason="" if preview_status == "ready" else "preview_generation_failed",
            redactions_count=red_cnt, pages_count=res.pages_count, new_storage_key=clean_key, size_after=clean_size,
        )

    @classmethod
    def process(cls, candidate: LegacyPdfCandidate, *, engine: Engine | None = None) -> BackfillItemResult:
        get_eng_fn = _dep("get_sync_engine", _get_sync_engine)
        rel_mem_fn = _dep("release_pdf_memory", _release_pdf_memory)
        db_engine = get_eng_fn(engine)
        t0 = time.monotonic()
        raw_bytes: bytes | None = None
        tmp_path: str | None = None
        try:
            try:
                raw_bytes, tmp_path, head, raw_sha256, _sz = _stream_minio_pdf(
                    candidate.storage_key, expected_size=candidate.size
                )
            except Exception as exc:  # noqa: BLE001
                return _res(candidate, "minio_missing", t0, reason=f"{type(exc).__name__}: {exc}"[:200])
            if candidate.category == "official":
                return cls.process_official(
                    candidate, engine=db_engine, raw_bytes=raw_bytes, tmp_path=tmp_path, head=head, t0=t0
                )
            return cls.process_student(
                candidate, engine=db_engine, raw_bytes=raw_bytes, tmp_path=tmp_path,
                head=head, raw_sha256=raw_sha256, t0=t0,
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "b1_backfill: unexpected error fid=%s mid=%s: %s",
                candidate.file_id, candidate.material_id, exc,
            )
            return _res(candidate, "error", t0, reason=f"{type(exc).__name__}: {exc}"[:200])
        finally:
            raw_bytes = None
            if tmp_path:
                Path(tmp_path).unlink(missing_ok=True)
            rel_mem_fn()


def _process_official_pdf(
    c: LegacyPdfCandidate, *, engine: Engine, raw_bytes: bytes | None,
    tmp_path: str | None, head: bytes, t0: float,
) -> BackfillItemResult:
    return LegacyPdfProcessor.process_official(
        c, engine=engine, raw_bytes=raw_bytes, tmp_path=tmp_path, head=head, t0=t0
    )


def _process_student_pdf(
    c: LegacyPdfCandidate, *, engine: Engine, raw_bytes: bytes | None,
    tmp_path: str | None, head: bytes, raw_sha256: str, t0: float,
) -> BackfillItemResult:
    return LegacyPdfProcessor.process_student(
        c, engine=engine, raw_bytes=raw_bytes, tmp_path=tmp_path, head=head, raw_sha256=raw_sha256, t0=t0
    )


def process_legacy_pdf(candidate: LegacyPdfCandidate, *, engine: Engine | None = None) -> BackfillItemResult:
    """Обрабатывает один `legacy` PDF (official или student) с изоляцией ошибок и очисткой RAM."""
    return LegacyPdfProcessor.process(candidate, engine=engine)
