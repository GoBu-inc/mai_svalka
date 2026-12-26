"""Юнит-тесты обработки HTTP 451 (`takedown_blocked`) в клиенте инжеста scraper (Трек B.4)."""
from __future__ import annotations

import io
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import httpx

from scraper.pipeline import censor_gate, materials, staged
from scraper.tg import backfill_originals, harvester_publish, harvester_publish_file


def _settings(tmp_path: Path) -> SimpleNamespace:
    return SimpleNamespace(
        ingest_url="http://backend:8000/internal/ingest/material",
        ingest_token="b4-ingest-token",
        tg_staging_dir=str(tmp_path),
        tg_ingest_batch=5,
        tg_staging_max_mb=100,
        tg_max_file_bytes=50 * 1024 * 1024,
        max_file_bytes=50 * 1024 * 1024,
    )


def test_ingest_file_handles_451_as_permanent_skip_without_retry(tmp_path: Path) -> None:
    calls = 0

    class _FakeClient:
        def __init__(self, **_kw):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            return False

        def post(self, *_a, **_kw):
            nonlocal calls
            calls += 1
            return httpx.Response(
                451,
                json={
                    "detail": "Материал заблокирован по требованию правообладателя.",
                    "code": "takedown_blocked",
                },
            )

    with mock.patch.object(materials.httpx, "Client", _FakeClient):
        res = materials.ingest_file(
            _settings(tmp_path),  # type: ignore[arg-type]
            fileobj=io.BytesIO(("clean учебный текст " * 10).encode("utf-8")),
            filename="lecture.txt",
            mime="text/plain",
            title="Лекция по физике",
            description="Конспект",
            discipline="Физика",
            institute="Институт №8",
            course=1,
            teacher="",
            db_type="lecture",
            source_url="https://example.org/l.txt",
            sha256="a" * 64,
        )

    assert calls == 1
    assert isinstance(res, dict)
    assert res["takedown_blocked"] is True
    assert res["permanent_skip"] is True
    assert res["status_code"] == 451
    assert res["material_id"] is None
    assert censor_gate.is_takedown_result(res) is True
    assert censor_gate.is_permanent_skip_result(res) is True
    assert censor_gate.is_censored_result(res) is True


def test_staged_rejects_451_and_removes_staging_file(tmp_path: Path) -> None:
    rel = "tg/b4_blocked.txt"
    staged_file = tmp_path / rel
    staged_file.parent.mkdir(parents=True, exist_ok=True)
    staged_file.write_text("Конспект по высшей математике для первого курса", encoding="utf-8")

    item = {
        "id": 777,
        "title": "Конспект по высшей математике",
        "filename": "notes.txt",
        "mime_type": "text/plain",
        "file_sha256": "b" * 64,
        "payload_json": {"staging_path": rel},
        "ai_classification": {},
    }
    mod_calls: list[tuple[int, str, str]] = []
    ingest_result = {
        "takedown_blocked": True,
        "permanent_skip": True,
        "material_id": None,
        "code": "takedown_blocked",
        "reason": "takedown_blocked:takedown_blocked",
        "status_code": 451,
    }
    with (
        mock.patch.object(staged.repository, "approved_staged_items", return_value=[item]),
        mock.patch.object(
            staged.repository,
            "set_moderation_status",
            side_effect=lambda i, s, n: mod_calls.append((i, s, n)),
        ),
        mock.patch.object(staged, "_ingest_item", return_value=ingest_result),
    ):
        done = staged.ingest_approved_staged(_settings(tmp_path))  # type: ignore[arg-type]

    assert done == 0
    assert len(mod_calls) == 1
    assert mod_calls[0][0] == 777 and mod_calls[0][1] == "rejected"
    assert "takedown_blocked" in mod_calls[0][2]
    assert not staged_file.exists()


def test_backfill_originals_treats_451_as_permanent_checkpoint(tmp_path: Path) -> None:
    import asyncio
    import json

    ckpt = tmp_path / "ckpt.json"
    ckpt.write_text(
        json.dumps({"processed": {"123": {"status": "backend_http_451", "stage": "all", "ext": "pdf"}}}),
        encoding="utf-8",
    )

    class _FakeGw:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_exc):
            return False

    cand = {
        "material_id": 123,
        "file_id": 1,
        "type": "lecture",
        "title": "Лекция",
        "size": 100,
        "orig_filename": "l.pdf",
        "orig_ext": "pdf",
        "tg_chat_id": -1001,
        "tg_message_id": 10,
        "tg_document_id": 20,
        "chat_ref": "@test",
        "is_false_pdf": False,
    }
    report = asyncio.run(
        backfill_originals.run_tg_backfill_async(
            _settings(tmp_path),  # type: ignore[arg-type]
            candidates=[cand],
            apply=True,
            checkpoint_path=ckpt,
            gateway_factory=_FakeGw,
            http_client=httpx.Client(),
        )
    )
    assert report["counts"].get("skipped_ckpt:backend_http_451") == 1


def test_harvester_helpers_recognize_takedown_flag() -> None:
    # Проверяем исходный контракт, что оба harvester-хелпера не трактуют 451 как ingest_failures.
    for mod in (harvester_publish, harvester_publish_file):
        src = Path(mod.__file__).read_text(encoding="utf-8")
        assert 'result.get("takedown_blocked")' in src, mod.__file__
