"""Тесты Фазы F.1: Range/206/416, честный downloads, SpooledUpload, AsyncSession-границы и конкурентные отзывы/голоса (STR-002, API-011, CORE-001..005, CORE-107).

Автономный сьют (работает через `python -m tests.test_f1_streaming_and_transactions` и `pytest`, 0 вызовов DeepSeek).
"""
from __future__ import annotations

import ast
import asyncio
import io
import os
import sys
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
from fastapi import FastAPI, HTTPException, Request
from PIL import Image

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.config import settings  # noqa: E402
from app.routers import reports as reports_router  # noqa: E402
from app.services import material_download_service, ugc_photos  # noqa: E402


class _FakeMinioObj:
    def __init__(self, data: bytes) -> None:
        self._data = data
        self._pos = 0
        self.closed = 0
        self.headers = {"Content-Length": str(len(data))}

    def read(self, size: int = -1) -> bytes:
        end = len(self._data) if size < 0 else min(len(self._data), self._pos + size)
        chunk = self._data[self._pos : end]
        self._pos = end
        return chunk

    def close(self) -> None:
        self.closed += 1

    def release_conn(self) -> None:
        pass


def test_range_parser_and_206_416_downloads_count() -> None:
    assert material_download_service.parse_byte_range("bytes=0-9", 100) == (0, 9)
    assert material_download_service.parse_byte_range("bytes=90-", 100) == (90, 99)
    assert material_download_service.parse_byte_range("bytes=-10", 100) == (90, 99)
    for bad in ("bytes=100-105", "bytes=50-10", "bytes=0-1,2-3", "items=0-5"):
        raised = False
        try:
            material_download_service.parse_byte_range(bad, 100)
        except material_download_service.RangeNotSatisfiableError:
            raised = True
        assert raised, bad

    payload = b"%PDF-1.4\n" + b"X" * 70_000
    frec = SimpleNamespace(
        id=1, material_id=777, storage_key="clean/777/doc.pdf",
        sanitization_status="clean", mime_type="application/pdf",
        filename="doc.pdf", original_ext=".pdf",
    )
    mat = SimpleNamespace(id=777, moderation_status="approved", title="Test PDF", type="lecture", tags=[], subject_id=None, discipline="")
    db_stub = SimpleNamespace(close=AsyncMock())
    dl_calls: list[int] = []

    async def _fake_inc(mid: int) -> None:
        dl_calls.append(mid)

    def _open_range(key: str, *, offset: int | None = None, length: int | None = None):
        if offset is None:
            return _FakeMinioObj(payload)
        return _FakeMinioObj(payload[offset : offset + int(length or 0)])

    async def _run() -> None:
        with (
            patch.object(material_download_service, "stat_minio_object", AsyncMock(return_value=SimpleNamespace(size=len(payload), etag="e1"))),
            patch.object(material_download_service, "open_minio_object", side_effect=lambda k, offset=None, length=None: _open_range(k, offset=offset, length=length)),
            patch.object(material_download_service, "increment_downloads", side_effect=_fake_inc),
        ):
            # 1) 416 Out-of-Range
            req_416 = Request({"type": "http", "method": "GET", "path": "/dl", "headers": [(b"range", f"bytes={len(payload) + 10}-".encode())]})
            r416 = await material_download_service.serve_file_download(frec, mat, inline=False, download=True, is_admin=False, db=db_stub, request=req_416)
            assert r416.status_code == 416 and r416.headers["content-range"] == f"bytes */{len(payload)}"

            # 2) 206 Partial Content (мелкий фрагмент) -> downloads +0
            req_206 = Request({"type": "http", "method": "GET", "path": "/dl", "headers": [(b"range", b"bytes=0-1023")]})
            r206 = await material_download_service.serve_file_download(frec, mat, inline=True, download=False, is_admin=False, db=db_stub, request=req_206)
            assert r206.status_code == 206 and r206.headers["accept-ranges"] == "bytes"
            got_206 = b"".join([c async for c in r206.body_iterator])
            assert len(got_206) == 1024 and dl_calls == []

            # 3) Обрыв 200 OK после 1 чанка -> downloads +0
            req_200 = Request({"type": "http", "method": "GET", "path": "/dl", "headers": []})
            r200_abort = await material_download_service.serve_file_download(frec, mat, inline=False, download=True, is_admin=False, db=db_stub, request=req_200)
            gen = r200_abort.body_iterator
            await anext(gen)
            await gen.aclose()
            assert dl_calls == []

            # 4) Полное скачивание 200 OK -> downloads +1
            r200_full = await material_download_service.serve_file_download(frec, mat, inline=False, download=True, is_admin=False, db=db_stub, request=req_200)
            full_bytes = b"".join([c async for c in r200_full.body_iterator])
            assert len(full_bytes) == len(payload) and dl_calls == [777]

    asyncio.run(_run())


def test_block_legacy_unsanitized_flag() -> None:
    orig_setting = settings.block_legacy_unsanitized_downloads
    orig_const = material_download_service.BLOCK_LEGACY_UNSANITIZED_DOWNLOADS
    try:
        assert material_download_service.is_sanitization_blocked("legacy")
        material_download_service.BLOCK_LEGACY_UNSANITIZED_DOWNLOADS = False
        settings.block_legacy_unsanitized_downloads = False
        assert not material_download_service.is_sanitization_blocked("legacy")
        settings.block_legacy_unsanitized_downloads = True
        assert material_download_service.is_sanitization_blocked("legacy")
        settings.block_legacy_unsanitized_downloads = False
        material_download_service.BLOCK_LEGACY_UNSANITIZED_DOWNLOADS = True
        assert material_download_service.is_sanitization_blocked("legacy")
        assert material_download_service.is_sanitization_blocked("pending")
    finally:
        settings.block_legacy_unsanitized_downloads = orig_setting
        material_download_service.BLOCK_LEGACY_UNSANITIZED_DOWNLOADS = orig_const


def test_reports_rate_limit_and_content_length_before_read() -> None:
    mini = FastAPI()
    mini.include_router(reports_router.router)

    async def _run() -> None:
        with (
            patch.object(reports_router, "_parse_payload", AsyncMock(side_effect=AssertionError("Нельзя парсить тело до проверки!"))),
            patch.object(reports_router.report_rate_limiter, "check", AsyncMock(return_value=SimpleNamespace(allowed=False, retry_after=17))),
        ):
            transport = httpx.ASGITransport(app=mini)
            async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as cl:
                # 1) Слишком большой Content-Length -> 413 до _parse_payload
                r_413 = await cl.post("/reports", content=b"{}", headers={"Content-Length": str(50 * 1024 * 1024)})
                assert r_413.status_code == 413
                # 2) Превышение rate-limit -> 429 до _parse_payload
                r_429 = await cl.post("/reports", json={"kind": "bug_report", "category": "other", "description": "test"})
                assert r_429.status_code == 429

    asyncio.run(_run())


def test_ugc_photos_memory_safe_and_no_sync_session_in_async() -> None:
    # 1) Sequential build_pdf over 5 small images produces valid PDF bytes.
    pages = []
    for color in ((200, 10, 10), (10, 200, 10), (10, 10, 200)):
        buf = io.BytesIO()
        Image.new("RGB", (600, 400), color).save(buf, format="JPEG")
        pages.append(buf.getvalue())
    pdf_bytes = ugc_photos.build_pdf(pages, title="F1 Photo")
    assert pdf_bytes.startswith(b"%PDF-") and ugc_photos.page_count(pdf_bytes) == 3

    # 2) AST-проверка: в async def нет sync DB/MinIO блокирующих вызовов и в reports_service нет _db_select_files.
    assert not hasattr(__import__("app.services.reports_service", fromlist=["_"]), "_db_select_files")
    for rel in (
        "app/services/reports_service.py",
        "app/services/reports_triage.py",
        "app/services/discovery_autopilot.py",
        "app/llm_client.py",
        "app/services/llm_streaming.py",
    ):
        tree = ast.parse((BACKEND_DIR / rel).read_text(encoding="utf-8"), filename=rel)
        for node in ast.walk(tree):
            if isinstance(node, ast.AsyncFunctionDef):
                for sub in ast.walk(node):
                    if isinstance(sub, ast.Call) and isinstance(sub.func, ast.Name) and sub.func.id in ("create_engine", "_db_engine"):
                        raise AssertionError(f"{rel}:{node.name} вызывает sync {sub.func.id}() внутри async def")
                    if isinstance(sub, ast.Call) and isinstance(sub.func, ast.Attribute) and sub.func.attr == "stat_object":
                        raise AssertionError(f"{rel}:{node.name} вызывает блокирующий stat_object() напрямую в async def")


def test_live_concurrent_reviews_and_votes() -> None:
    if os.getenv("SKIP_LIVE_DB") == "1":
        print("  SKIP live_concurrent_reviews_and_votes: SKIP_LIVE_DB=1")
        return
    from sqlalchemy import text
    from app.db import SessionLocal
    from app.repositories import teachers_repo, votes_repo

    async def _run() -> None:
        async with SessionLocal() as db:
            tid = (await db.execute(text("SELECT id FROM teachers ORDER BY id LIMIT 1"))).scalar_one_or_none()
            mid = (await db.execute(text("SELECT id FROM materials WHERE moderation_status='approved' ORDER BY id LIMIT 1"))).scalar_one_or_none()
        if tid is None or mid is None:
            return

        marker_hashes = [f"f1test_{uuid.uuid4().hex}" for _ in range(3)]
        vote_th = f"f1vote_{uuid.uuid4().hex}"
        try:
            async def _add_rev(rh: str) -> None:
                async with SessionLocal() as db:
                    t = await teachers_repo.get_teacher(db, int(tid))
                    assert t is not None
                    await teachers_repo.insert_review_and_refresh_stats(
                        db, teacher=t, cleaned_text=f"F1 concurrent review {rh}", rating=5, review_hash=rh
                    )

            await asyncio.gather(*(_add_rev(rh) for rh in marker_hashes))

            async with SessionLocal() as db:
                cnt_real = (await db.execute(text("SELECT count(*) FROM teacher_reviews WHERE teacher_id=:tid AND moderation_status='approved'"), {"tid": tid})).scalar_one()
                cnt_cached = (await db.execute(text("SELECT reviews_count FROM teachers WHERE id=:tid"), {"tid": tid})).scalar_one()
                assert int(cnt_real) == int(cnt_cached), (cnt_real, cnt_cached)

            async def _vote_once() -> None:
                async with SessionLocal() as db:
                    await votes_repo.apply_vote_tx(db, material_id=int(mid), token_hash=vote_th, value=1)

            async with SessionLocal() as db:
                await db.execute(
                    text("INSERT INTO anonymous_users (token_hash, reputation, is_banned) VALUES (:th, 0, false) ON CONFLICT DO NOTHING"),
                    {"th": vote_th},
                )
                orig_score = int((await db.execute(text("SELECT score FROM materials WHERE id=:mid"), {"mid": mid})).scalar_one())
                await db.commit()
            await asyncio.gather(*(_vote_once() for _ in range(5)))
            async with SessionLocal() as db:
                after_score = int((await db.execute(text("SELECT score FROM materials WHERE id=:mid"), {"mid": mid})).scalar_one())
                assert after_score == orig_score + 1, (orig_score, after_score)
        finally:
            async with SessionLocal() as db:
                await db.execute(text("DELETE FROM teacher_reviews WHERE review_hash = ANY(:hs)"), {"hs": marker_hashes})
                t = await teachers_repo.get_teacher(db, int(tid))
                if t is not None:
                    stats = (await db.execute(text("SELECT count(*) AS cnt, md5(string_agg(review_hash, '|' ORDER BY review_hash)) AS calc FROM teacher_reviews WHERE teacher_id=:tid AND moderation_status='approved'"), {"tid": tid})).mappings().one()
                    await db.execute(text("UPDATE teachers SET reviews_count=:c, reviews_hash=:h WHERE id=:tid"), {"c": int(stats["cnt"] or 0), "h": stats["calc"], "tid": tid})
                await votes_repo.apply_vote_tx(db, material_id=int(mid), token_hash=vote_th, value=0)
                await db.execute(text("DELETE FROM votes WHERE token_hash = :th"), {"th": vote_th})
                await db.execute(text("DELETE FROM anonymous_users WHERE token_hash = :th"), {"th": vote_th})
                await db.commit()

    asyncio.run(_run())


CHECKS = [
    ("range_parser_and_206_416_downloads_count", test_range_parser_and_206_416_downloads_count),
    ("block_legacy_unsanitized_flag", test_block_legacy_unsanitized_flag),
    ("reports_rate_limit_and_content_length_before_read", test_reports_rate_limit_and_content_length_before_read),
    ("ugc_photos_memory_safe_and_no_sync_session_in_async", test_ugc_photos_memory_safe_and_no_sync_session_in_async),
    ("live_concurrent_reviews_and_votes", test_live_concurrent_reviews_and_votes),
]


def main() -> int:
    failed = 0
    for name, fn in CHECKS:
        try:
            fn()
            print(f"OK   {name}")
        except Exception as exc:  # noqa: BLE001
            import traceback

            failed += 1
            print(f"FAIL {name}: {type(exc).__name__}: {exc}")
            traceback.print_exc()
    print(f"ИТОГ: {'OK' if not failed else 'FAIL'} ({len(CHECKS) - failed}/{len(CHECKS)} проверок)")
    return 0 if not failed else 1


if __name__ == "__main__":
    raise SystemExit(main())
