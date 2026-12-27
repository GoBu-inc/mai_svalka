"""Матчинг входящих файлов по реестру `takedown_hashes` (SHA-256 + dHash ДО MinIO)."""
from __future__ import annotations

import asyncio
import logging
import sys
from collections.abc import Sequence

from sqlalchemy.engine import Connection, Engine
from sqlalchemy.ext.asyncio import AsyncSession

from ...config import settings
from ...observability import safe_filename_meta
from ...repositories import takedown_repo
from .. import ugc_dedup
from ..upload_stream import SpooledUpload
from .hashing import (
    MAX_DHASH_BYTES,
    TakedownBlockedError,
    TakedownMatch,
    _try_norm_dhash,
    _try_norm_sha256,
    compute_file_sha256 as _compute_file_sha256,
    compute_visual_dhash as _compute_visual_dhash,
    is_visual_candidate as _is_visual_candidate,
)

logger = logging.getLogger(__name__)


def _facade():
    return sys.modules.get("app.services.takedown_service")


def _dep(name: str, default):
    facade = _facade()
    if facade is not None and name in facade.__dict__:
        return facade.__dict__[name]
    return default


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


class TakedownMatcher:
    """Проверяет SHA-256 и перцептивный dHash по таблице `takedown_hashes`."""

    @staticmethod
    async def check_async(
        db: AsyncSession,
        *,
        sha256: str | None = None,
        extra_sha256: Sequence[str] = (),
        dhash: str | None = None,
        max_distance: int | None = None,
    ) -> TakedownMatch:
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

    @staticmethod
    def check_sync(
        conn_or_engine: Connection | Engine,
        *,
        sha256: str | None = None,
        extra_sha256: Sequence[str] = (),
        dhash: str | None = None,
        max_distance: int | None = None,
    ) -> TakedownMatch:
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

    @staticmethod
    async def check_payload_async(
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
        check_fn = _dep("check_takedown_match_async", check_takedown_match_async)
        sha_fn = _dep("compute_file_sha256", _compute_file_sha256)
        dhash_fn = _dep("compute_visual_dhash", _compute_visual_dhash)
        visual_fn = _dep("is_visual_candidate", _is_visual_candidate)

        effective_sha = sha256
        if effective_sha is None:
            if spool is not None:
                effective_sha = spool.sha256
            elif data is not None:
                effective_sha = await asyncio.to_thread(sha_fn, data)

        sha_match = await check_fn(
            db, sha256=effective_sha, extra_sha256=extra_sha256
        )
        if sha_match.matched:
            return sha_match

        head = spool.head_bytes if spool is not None else (data[:1024] if data else b"")
        size = spool.size if spool is not None else len(data or b"")
        fname = filename or (spool.filename if spool is not None else None)
        mime = mime_type or (spool.content_type if spool is not None else None)
        if size <= 0 or size > MAX_DHASH_BYTES or not visual_fn(fname, mime, head):
            return TakedownMatch(matched=False)

        blob = data if data is not None else (
            await asyncio.to_thread(spool.read_all_bytes) if spool is not None else b""
        )
        computed_dhash = await asyncio.to_thread(dhash_fn, blob, fname, mime)
        if computed_dhash is None:
            return TakedownMatch(matched=False)
        return await check_fn(db, dhash=computed_dhash, max_distance=max_distance)

    @staticmethod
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
        check_payload_fn = _dep("check_file_payload_async", check_file_payload_async)
        match = await check_payload_fn(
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

    @staticmethod
    async def ensure_spools_allowed_async(
        db: AsyncSession, spools: Sequence[SpooledUpload]
    ) -> None:
        ensure_fn = _dep("ensure_file_allowed_async", ensure_file_allowed_async)
        for spooled in spools:
            await ensure_fn(
                db,
                sha256=spooled.sha256,
                spool=spooled,
                filename=spooled.filename,
                mime_type=spooled.content_type,
            )


async def check_takedown_match_async(
    db: AsyncSession,
    *,
    sha256: str | None = None,
    extra_sha256: Sequence[str] = (),
    dhash: str | None = None,
    max_distance: int | None = None,
) -> TakedownMatch:
    return await TakedownMatcher.check_async(
        db, sha256=sha256, extra_sha256=extra_sha256, dhash=dhash, max_distance=max_distance
    )


def check_takedown_match_sync(
    conn_or_engine: Connection | Engine,
    *,
    sha256: str | None = None,
    extra_sha256: Sequence[str] = (),
    dhash: str | None = None,
    max_distance: int | None = None,
) -> TakedownMatch:
    return TakedownMatcher.check_sync(
        conn_or_engine,
        sha256=sha256,
        extra_sha256=extra_sha256,
        dhash=dhash,
        max_distance=max_distance,
    )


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
    return await TakedownMatcher.check_payload_async(
        db,
        sha256=sha256,
        extra_sha256=extra_sha256,
        data=data,
        spool=spool,
        filename=filename,
        mime_type=mime_type,
        max_distance=max_distance,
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
    await TakedownMatcher.ensure_file_allowed_async(
        db,
        sha256=sha256,
        extra_sha256=extra_sha256,
        data=data,
        spool=spool,
        filename=filename,
        mime_type=mime_type,
    )


async def ensure_spools_allowed_async(
    db: AsyncSession, spools: Sequence[SpooledUpload]
) -> None:
    await TakedownMatcher.ensure_spools_allowed_async(db, spools)
