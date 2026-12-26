"""Тесты Фазы F.1: воркеры, clean-fallback, MLServiceError retry, гонка с rejected, worker_relay и llm_streaming (CORE-201..210).

Автономный сьют (работает через `python -m tests.test_f1_workers_and_outbox` и `pytest`, 0 вызовов DeepSeek).
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import types
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import httpx
from minio.error import S3Error

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

if "app.ml_embed" not in sys.modules:
    _embed_stub = types.ModuleType("app.ml_embed")
    _embed_stub.get_embedding = lambda _t: [0.01] * 1024  # type: ignore[attr-defined]
    _embed_stub.get_embeddings = lambda texts, *a, **k: [[0.01] * 1024 for _ in texts]  # type: ignore[attr-defined]
    _embed_stub.shutdown_ml_executor = lambda: None  # type: ignore[attr-defined]
    sys.modules["app.ml_embed"] = _embed_stub

from app import llm_budget, llm_client, worker, worker_helpers, worker_relay  # noqa: E402, F401
from app.config import settings  # noqa: E402
from app.services import llm_streaming  # noqa: E402
from app.services.ml_client import MLServiceError  # noqa: E402


def test_ml_service_error_is_transient_and_no_early_approve() -> None:
    assert worker_helpers._is_transient_worker_error(MLServiceError("ml busy"))

    # Проверяем в worker_indexing._index_text: если во время индексации материал стал rejected,
    # approve_moderation НЕ переводит его в approved и чанки очищаются.
    from app import worker, worker_indexing

    sql_log: list[tuple[str, dict]] = []

    class _FakeConn:
        def execute(self, stmt, params=None):
            s = str(stmt)
            sql_log.append((s, dict(params) if isinstance(params, dict) else {}))
            if "SELECT moderation_status FROM materials" in s:
                return SimpleNamespace(fetchone=lambda: ("rejected",))
            return SimpleNamespace(fetchone=lambda: None, scalar=lambda: 0)

    class _Ctx:
        def __enter__(self): return _FakeConn()
        def __exit__(self, *a): return False

    fake_engine = SimpleNamespace(begin=lambda: _Ctx())
    meta = {
        "extracted_text": "Математический анализ: пределы, интегралы и производные функций.",
        "note": None, "source_kind": "digital", "page_count": 1, "anonymous": False,
        "approve_moderation": True, "file_id": 1, "file_count": 1,
        "context": {"type": "lecture"},
        "tsv_title": "Матан", "tsv_description": "", "tsv_discipline": "Математика",
        "approve_note": None, "vision_summary": None, "is_multifile": False,
    }
    orig_engine = worker._db_engine
    orig_embed = worker.get_embeddings
    try:
        worker._db_engine = lambda: fake_engine
        worker.get_embeddings = lambda texts, *a, **k: [[0.01] * 1024 for _ in texts]
        with (
            patch.object(worker_indexing, "_prepare_index_metadata", return_value=meta),
            patch.object(worker, "update_status") as upd_mock,
            patch.object(worker_indexing, "refresh_material_applicability_sync"),
        ):
            worker_indexing._index_text(
                999001, "clean/999001/test.pdf", meta["extracted_text"], approve_moderation=True, file_id=1, file_count=1
            )
            assert not upd_mock.called, "rejected материал не должен переводиться в ready"
            assert any("DELETE FROM document_chunks WHERE material_id" in s for s, _ in sql_log)
            assert not any("SET moderation_status = 'approved'" in s for s, _ in sql_log)
    finally:
        worker._db_engine = orig_engine
        worker.get_embeddings = orig_embed


def test_clean_fallback_on_missing_quarantine_raw() -> None:
    from app import worker, worker_pipeline

    raw_key = "quarantine-raw/123/doc.pdf"
    clean_key = "clean/123/doc.pdf"
    seen_keys: list[str] = []

    def _fake_download(key: str) -> bytes:
        seen_keys.append(key)
        if key == raw_key:
            raise S3Error(code="NoSuchKey", message="missing", resource="/materials", request_id="r1", host_id="h1", response=None)
        return b"%PDF-1.4 clean"

    fake_clean_rec = {
        "id": 10, "filename": "doc.pdf", "storage_key": clean_key,
        "raw_storage_key": raw_key, "legacy_storage_key": None,
        "mime_type": "application/pdf", "original_ext": ".pdf",
        "sanitization_status": "clean", "preview_status": "ready", "preview_pages": 1,
    }
    indexed_args: list[tuple] = []
    with (
        patch.object(worker, "_download", side_effect=_fake_download),
        patch.object(worker, "_resolve_file_record", return_value=None),
        patch.object(worker_pipeline, "_resolve_clean_fallback_record", return_value=fake_clean_rec),
        patch.object(worker, "_resolve_file_info", return_value=(10, 1)),
        patch.object(worker, "_material_context", return_value={"title": "Test", "tags": [], "moderation_status": "pending", "uploader_kind": "user"}),
        patch.object(worker, "_material_tags", return_value=[]),
        patch.object(worker, "update_status"),
        patch.object(worker.extractors, "detect_kind", return_value=worker.extractors.KIND_PDF),
        patch.object(worker.extractors, "pdf_page_count", return_value=1),
        patch.object(worker.image_ocr, "extract_pdf_text", return_value=("Достаточный текст учебного пособия МАИ по физике.", None)),
        patch.object(worker.image_ocr, "pdf_is_scan", return_value=False),
        patch.object(worker, "_index_text", side_effect=lambda mid, sk, txt, *a, **k: indexed_args.append((mid, sk))),
    ):
        worker_pipeline._process(123, raw_key, reraise_transient=True)

    assert seen_keys == [raw_key, clean_key], seen_keys
    assert indexed_args == [(123, clean_key)], indexed_args


def test_worker_relay_claim_token_and_poison_payload() -> None:
    # 1) SQL фазы 3 содержат VARCHAR claim_token без ::uuid и с AND locked_by = :worker_id.
    for sql_obj in (worker_relay._MARK_DONE_SQL, worker_relay._MARK_RETRY_SQL, worker_relay._MARK_DEAD_SQL):
        s = str(sql_obj)
        assert "::uuid" not in s and "CAST(:worker_id AS uuid)" not in s
        assert "AND status = 'claimed' AND locked_by = :worker_id" in s

    # 2) PoisonPayloadError сразу переводит в dead независимо от attempts < max_attempts.
    for bad_raw in ("{bad json", "[1, 2, 3]", '{"material_id": "abc", "storage_key": "k"}'):
        try:
            worker_relay._dispatch_event_sync("index_material", bad_raw)
            raise AssertionError(f"Ожидалась PoisonPayloadError для {bad_raw}")
        except worker_relay.PoisonPayloadError as exc:
            status, params = worker_relay._build_outcome(
                10, "index_material", 0, exc, 8, "host:1:abcd1234"
            )
            assert status == "dead" and params["last_error"].startswith("poison_payload:")

    if os.getenv("SKIP_LIVE_DB") == "1":
        print("  SKIP live_worker_relay_stale_claim: SKIP_LIVE_DB=1")
        return

    from sqlalchemy import text
    from app.db import SessionLocal

    async def _check_live_relay() -> None:
        async with SessionLocal() as db:
            id_poison = (await db.execute(text(
                "INSERT INTO outbox_events (event_type, payload, status, attempts) "
                "VALUES ('index_material', '{\"material_id\":\"bad\"}'::jsonb, 'pending', 0) RETURNING id"
            ))).scalar_one()
            id_stolen = (await db.execute(text(
                "INSERT INTO outbox_events (event_type, payload, status, attempts, claimed_at, locked_by) "
                "VALUES ('delete_minio_object', '{\"storage_key\":\"f1/never\"}'::jsonb, 'claimed', 0, now(), 'other-worker:999:ff') RETURNING id"
            ))).scalar_one()
            await db.commit()
        try:
            stats = worker_relay.drain_outbox_sync_once(limit=20, max_attempts=8)
            assert stats["claimed"] >= 1
            async with SessionLocal() as db:
                st_poison = (await db.execute(text("SELECT status, last_error FROM outbox_events WHERE id=:id"), {"id": id_poison})).one()
                assert st_poison[0] == "dead" and "poison_payload:" in (st_poison[1] or ""), st_poison
                # Попытка перезаписать чужую claimed-строку старым worker_id игнорируется благодаря AND locked_by = :worker_id.
                await db.execute(worker_relay._MARK_DONE_SQL, {"id": id_stolen, "worker_id": "stale-worker:1:00"})
                await db.commit()
                st_stolen = (await db.execute(text("SELECT status, locked_by FROM outbox_events WHERE id=:id"), {"id": id_stolen})).one()
                assert st_stolen[0] == "claimed" and st_stolen[1] == "other-worker:999:ff", st_stolen
        finally:
            async with SessionLocal() as db:
                await db.execute(text("DELETE FROM outbox_events WHERE id = ANY(:ids)"), {"ids": [id_poison, id_stolen]})
                await db.commit()

    asyncio.run(_check_live_relay())


def test_llm_streaming_usage_on_disconnect_and_empty_stream() -> None:
    orig_key = settings.deepseek_api_key
    settings.deepseek_api_key = "sk-f1-test-mock-key"
    live_calls: list[dict] = []

    class _FakeResp:
        def __init__(self, lines: list[str], *, fail_after_first: bool = False) -> None:
            self.status_code = 200
            self._lines = lines
            self._fail = fail_after_first

        async def __aenter__(self): return self
        async def __aexit__(self, *a): return False
        def raise_for_status(self): return None

        async def aiter_lines(self):
            for idx, ln in enumerate(self._lines):
                if self._fail and idx > 0:
                    raise httpx.ReadError("client disconnected")
                yield ln

    try:
        async def _run() -> None:
            # 1) Обрыв после первого чанка -> usage фиксируется в finally с fallback оценкой.
            resp_part = _FakeResp(
                ['data: {"choices":[{"delta":{"content":"Привет МАИ"}}]}', "data: [DONE]"],
                fail_after_first=True,
            )
            with (
                patch.object(llm_streaming, "use_async_http_client") as mk_cl,
                patch.object(llm_budget, "arecord_live_usage", side_effect=lambda _cfg, payload, **_k: live_calls.append(payload)),
                patch.object(llm_streaming, "anote_success"),
            ):
                mk_cl.return_value.__aenter__.return_value = (SimpleNamespace(stream=lambda *a, **k: resp_part), False)
                gen = llm_streaming.deepseek_chat_stream([{"role": "user", "content": "вопрос по физике"}], retries=1)
                first = await anext(gen)
                assert first == "Привет МАИ"
                try:
                    await anext(gen)
                except llm_client.LLMUnavailable:
                    pass
                assert len(live_calls) == 1 and live_calls[0]["completion_tokens"] >= 1

            # 2) Пустой стрим (0 символов отдано) -> arecord_live_usage НЕ вызывается.
            live_calls.clear()
            resp_empty = _FakeResp(["data: [DONE]"])
            with (
                patch.object(llm_streaming, "use_async_http_client") as mk_cl,
                patch.object(llm_budget, "arecord_live_usage", side_effect=lambda _cfg, payload, **_k: live_calls.append(payload)),
                patch.object(llm_streaming, "anote_success"),
            ):
                mk_cl.return_value.__aenter__.return_value = (SimpleNamespace(stream=lambda *a, **k: resp_empty), False)
                try:
                    _ = [c async for c in llm_streaming.deepseek_chat_stream([{"role": "user", "content": "тест"}], retries=1)]
                    raise AssertionError("Пустой стрим должен поднимать LLMUnavailable")
                except llm_client.LLMUnavailable:
                    pass
                assert live_calls == []

        asyncio.run(_run())
    finally:
        settings.deepseek_api_key = orig_key
        assert llm_client.chat_stream is not None


CHECKS = [
    ("ml_service_error_is_transient_and_no_early_approve", test_ml_service_error_is_transient_and_no_early_approve),
    ("clean_fallback_on_missing_quarantine_raw", test_clean_fallback_on_missing_quarantine_raw),
    ("worker_relay_claim_token_and_poison_payload", test_worker_relay_claim_token_and_poison_payload),
    ("llm_streaming_usage_on_disconnect_and_empty_stream", test_llm_streaming_usage_on_disconnect_and_empty_stream),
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
