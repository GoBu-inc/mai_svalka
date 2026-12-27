"""Откат обработанных B.1 файлов в `legacy` с Outbox-удалением `clean/` и `preview/*`."""
from __future__ import annotations

import hashlib
import sys

from sqlalchemy import text
from sqlalchemy.engine import Engine

from ... import storage as _storage
from ...config import settings
from ...worker_relay import drain_outbox_sync_best_effort as _drain_outbox
from ..outbox import stage_delete_minio_object_sync as _stage_delete
from .models import (
    _DUP_HASH_SQL,
    _LOCK_FILE_SQL,
    _ROLLBACK_CLEAN_SQL,
    _ROLLBACK_OFFICIAL_SQL,
    STREAM_CHUNK_BYTES,
    RollbackItemResult,
    get_sync_engine as _get_sync_engine,
    is_pdf_magic,
)


def _facade():
    return sys.modules.get("app.services.legacy_pdf_backfill")


def _dep(name: str, default):
    facade = _facade()
    if facade is not None and name in facade.__dict__:
        return facade.__dict__[name]
    return default


def _stream_minio_stats(storage_key: str) -> tuple[str, int, bytes]:
    """Потоково вычисляет `(sha256, size, head)` объекта MinIO без загрузки файла в RAM."""
    storage_mod = _dep("storage", _storage)
    resp = storage_mod.client().get_object(settings.minio_bucket, storage_key)
    hasher, head, total_size = hashlib.sha256(), bytearray(), 0
    try:
        while chunk := resp.read(STREAM_CHUNK_BYTES):
            hasher.update(chunk)
            total_size += len(chunk)
            if len(head) < 1024:
                head.extend(chunk[: 1024 - len(head)])
    finally:
        resp.close()
        resp.release_conn()
    return hasher.hexdigest(), total_size, bytes(head)


class LegacyPdfRollback:
    """Выполняет безопасный откат B.1 файла в статус `legacy`."""

    @staticmethod
    def rollback(file_id: int, *, engine: Engine | None = None) -> RollbackItemResult:
        get_eng_fn = _dep("get_sync_engine", _get_sync_engine)
        stage_del_fn = _dep("stage_delete_minio_object_sync", _stage_delete)
        drain_fn = _dep("drain_outbox_sync_best_effort", _drain_outbox)

        db_engine = get_eng_fn(engine)
        fid = int(file_id)
        with db_engine.connect() as conn:
            row = conn.execute(
                text(
                    "SELECT id, material_id, storage_key, legacy_storage_key, sanitization_status "
                    "FROM material_files WHERE id = :fid"
                ),
                {"fid": fid},
            ).mappings().first()
        if row is None:
            return RollbackItemResult(file_id=fid, material_id=0, status="not_found")
        mid = int(row["material_id"])
        prev_san = str(row["sanitization_status"] or "")
        legacy_key = str(row["legacy_storage_key"] or "")
        is_clean = prev_san == "clean" and bool(legacy_key)
        is_official = prev_san == "skipped_official"
        if not (is_clean or is_official):
            return RollbackItemResult(
                file_id=fid,
                material_id=mid,
                status="not_rollbackable",
                previous_status=prev_san,
                note="no_legacy_backup_or_not_processed",
            )

        legacy_sha, legacy_size = "", 0
        if is_clean:
            try:
                legacy_sha, legacy_size, legacy_head = _stream_minio_stats(legacy_key)
            except Exception as exc:  # noqa: BLE001
                return RollbackItemResult(
                    file_id=fid,
                    material_id=mid,
                    status="legacy_object_missing",
                    previous_status=prev_san,
                    note=f"{type(exc).__name__}: {exc}"[:200],
                )
            if not is_pdf_magic(legacy_head):
                return RollbackItemResult(
                    file_id=fid,
                    material_id=mid,
                    status="not_rollbackable",
                    previous_status=prev_san,
                    note="legacy_backup_not_pdf",
                )

        deleted_keys: list[str] = []
        with db_engine.begin() as conn:
            locked = conn.execute(_LOCK_FILE_SQL, {"fid": fid}).mappings().first()
            if locked is None or str(locked["sanitization_status"]) != prev_san:
                return RollbackItemResult(
                    file_id=fid, material_id=mid, status="not_rollbackable", previous_status=prev_san
                )
            deleted_keys.extend(
                f"preview/{fid}/p{p}.webp" for p in range(1, int(locked["preview_pages"] or 0) + 1)
            )
            if is_clean:
                restored_key = str(locked["legacy_storage_key"] or "")
                if not restored_key or restored_key != legacy_key:
                    return RollbackItemResult(
                        file_id=fid, material_id=mid, status="not_rollbackable", previous_status=prev_san
                    )
                old_clean = str(locked["storage_key"] or "")
                if old_clean and old_clean != restored_key:
                    deleted_keys.append(old_clean)
                dup = conn.execute(_DUP_HASH_SQL, {"h": legacy_sha, "fid": fid}).fetchone()
                conn.execute(
                    _ROLLBACK_CLEAN_SQL,
                    {"lk": restored_key, "sz": legacy_size, "fh": (None if dup else legacy_sha), "fid": fid},
                )
            else:
                restored_key = str(locked["storage_key"] or "")
                conn.execute(_ROLLBACK_OFFICIAL_SQL, {"fid": fid})
            for d_key in deleted_keys:
                stage_del_fn(
                    conn, storage_key=d_key, material_id=mid, reason="b1_legacy_pdf_rollback"
                )

        drain_fn(limit=max(20, len(deleted_keys) + 2), engine=db_engine)
        return RollbackItemResult(
            file_id=fid,
            material_id=mid,
            status="rolled_back",
            previous_status=prev_san,
            restored_storage_key=restored_key,
            deleted_keys=deleted_keys,
        )


def rollback_legacy_pdf(file_id: int, *, engine: Engine | None = None) -> RollbackItemResult:
    """Откатывает обработанный B.1 файл в `legacy` с Outbox-удалением `clean/` и `preview/*`."""
    return LegacyPdfRollback.rollback(file_id, engine=engine)
