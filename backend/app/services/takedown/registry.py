"""Управление реестром `takedown_hashes` и снятие материалов через Outbox."""
from __future__ import annotations

import asyncio
import logging
import sys
from collections.abc import Sequence
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from ... import storage as _storage
from ...config import settings
from ...models import UserReport
from ...repositories import takedown_repo
from ..ai_cache import bump_ai_cache_epoch
from ..material_delivery import drain_outbox_after_tx
from ..outbox import collect_file_minio_keys
from .hashing import (
    MAX_DHASH_BYTES,
    _try_norm_dhash,
    _try_norm_sha256,
    compute_file_sha256,
    compute_visual_dhash,
    is_visual_candidate,
    normalize_dhash,
    normalize_sha256,
)

logger = logging.getLogger(__name__)


def _facade():
    return sys.modules.get("app.services.takedown_service")


def _dep(name: str, default):
    facade = _facade()
    if facade is not None and name in facade.__dict__:
        return facade.__dict__[name]
    return default


def _read_minio_object_bytes(key: str) -> bytes | None:
    storage_mod = _dep("storage", _storage)
    resp = None
    try:
        resp = storage_mod.client().get_object(settings.minio_bucket, key)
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


class TakedownRegistryService:
    """Регистрация/удаление хешей и полное снятие материалов по жалобе/DMCA."""

    @staticmethod
    async def extract_material_hash_entries(
        files: Sequence[Any],
        existing_phash: str | None,
    ) -> list[dict[str, str | None]]:
        read_fn = _dep("_read_minio_object_bytes", _read_minio_object_bytes)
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
                blob = await asyncio.to_thread(read_fn, storage_key)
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

    @staticmethod
    async def register_hash(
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

    @classmethod
    async def register_hashes_from_material(
        cls,
        db: AsyncSession,
        *,
        material_id: int,
        reason: str,
        source_report_id: int | None = None,
        added_by: str = "admin",
        commit: bool = True,
    ) -> list[dict[str, Any]]:
        cleaned_reason = _clean_reason(reason)
        if source_report_id is not None and not await takedown_repo.report_exists_async(db, source_report_id):
            raise LookupError(f"Обращение #{source_report_id} не найдено")
        material, files, existing_phash = await takedown_repo.get_material_snapshot_async(db, material_id)
        if material is None:
            raise LookupError(f"Материал #{material_id} не найден")
        await takedown_repo.rollback_readonly_tx(db)
        entries = await cls.extract_material_hash_entries(files, existing_phash)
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

    @classmethod
    async def takedown_material(
        cls,
        db: AsyncSession,
        *,
        material_id: int,
        reason: str,
        source_report_id: int | None = None,
        added_by: str = "admin",
        commit: bool = True,
        drain_outbox: bool = True,
    ) -> dict[str, Any]:
        cleaned_reason = _clean_reason(reason)
        mid = int(material_id)
        if source_report_id is not None and not await takedown_repo.report_exists_async(db, source_report_id):
            raise LookupError(f"Обращение #{source_report_id} не найдено")
        material, files, existing_phash = await takedown_repo.get_material_snapshot_async(db, mid)
        if material is None:
            raise LookupError(f"Материал #{mid} не найден")

        primary_keys, aux_keys = collect_file_minio_keys(files)
        all_keys = primary_keys + aux_keys
        await takedown_repo.rollback_readonly_tx(db)
        entries = await cls.extract_material_hash_entries(files, existing_phash)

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
    return await TakedownRegistryService.register_hash(
        db,
        sha256=sha256,
        dhash=dhash,
        reason=reason,
        source_report_id=source_report_id,
        source_material_id=source_material_id,
        original_filename=original_filename,
        added_by=added_by,
        commit=commit,
    )


async def register_hashes_from_material(
    db: AsyncSession,
    *,
    material_id: int,
    reason: str,
    source_report_id: int | None = None,
    added_by: str = "admin",
    commit: bool = True,
) -> list[dict[str, Any]]:
    return await TakedownRegistryService.register_hashes_from_material(
        db,
        material_id=material_id,
        reason=reason,
        source_report_id=source_report_id,
        added_by=added_by,
        commit=commit,
    )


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
    return await TakedownRegistryService.takedown_material(
        db,
        material_id=material_id,
        reason=reason,
        source_report_id=source_report_id,
        added_by=added_by,
        commit=commit,
        drain_outbox=drain_outbox,
    )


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
    await takedown_repo.rollback_readonly_tx(db)


def attach_takedown_to_report_log(report: UserReport, summary: dict[str, Any]) -> None:
    log = dict(report.auto_action_log or {})
    resolution = dict(log.get("resolution") or {})
    resolution["deleted_objects"] = int(summary.get("enqueued_deletes") or 0)
    resolution["takedown_hashes_added"] = int(summary.get("added_hashes") or 0)
    log["resolution"] = resolution
    report.auto_action_log = log
