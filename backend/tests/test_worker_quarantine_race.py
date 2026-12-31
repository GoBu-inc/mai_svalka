"""Тесты Milestone 1B: гонка воркеров за quarantine-raw, файловый lock/lease, safe retry и 0-chunk guard.

Автономный сьют (работает без сети и без torch):
  docker compose exec -T backend python -m tests.test_worker_quarantine_race
"""
from __future__ import annotations

import asyncio
import sys
import types
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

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

from app import worker, worker_consts, worker_indexing, worker_locks, worker_pipeline, worker_sanitization  # noqa: E402
from app.services import binary_sanitizer, materials_service  # noqa: E402


class _MemRedis:
    def __init__(self) -> None:
        self.store: dict[str, str] = {}
        self.ttls: dict[str, int] = {}

    def set(self, key: str, value: str, nx: bool = False, ex: int | None = None) -> bool:
        if nx and key in self.store:
            return False
        self.store[key] = value
        if ex is not None:
            self.ttls[key] = int(ex)
        return True

    def eval(self, script: str, numkeys: int, *args) -> int:  # noqa: ARG002
        if "exists" in script:
            lock_k, lease_k = str(args[0]), str(args[1])
            tok = str(args[2])
            lock_ttl, lease_ttl = int(args[3]), int(args[4])
            if lock_k in self.store or lease_k in self.store:
                return 0
            self.store[lock_k] = tok
            self.ttls[lock_k] = lock_ttl
            self.store[lease_k] = tok
            self.ttls[lease_k] = lease_ttl
            return 1
        key = str(args[0])
        tok = str(args[1])
        if "expire" in script:
            if self.store.get(key) == tok:
                self.ttls[key] = int(args[2])
                return 1
            return 0
        if self.store.get(key) == tok:
            self.store.pop(key, None)
            self.ttls.pop(key, None)
            return 1
        return 0


def test_file_level_lock_lease_and_backoff() -> None:
    redis_mem = _MemRedis()

    with patch.object(worker_locks, "get_sync_redis", return_value=redis_mem):
        ok1, tok1, lk1 = worker_locks.acquire_file_lock(10, 101, "quarantine-raw/a.pdf")
        assert ok1 is True and tok1 is not None and lk1 == "lock:index_file:10:101"
        assert redis_mem.store.get("lease:index_file:101") == tok1
        assert redis_mem.ttls.get("lease:index_file:101") == 180

        # Второй файл того же материала 10 не блокируется!
        ok_other, tok_other, lk_other = worker_locks.acquire_file_lock(10, 102, "quarantine-raw/b.pdf")
        assert ok_other is True and tok_other is not None and lk_other == "lock:index_file:10:102"

        # Конкурентная задача на тот же file_id=101 отклоняется
        ok2, tok2, _ = worker_locks.acquire_file_lock(10, 101, "quarantine-raw/a.pdf")
        assert ok2 is False and tok2 is None

        # Продление lease
        assert worker_locks.extend_file_lease(101, tok1, ttl=180) is True

        # Освобождение
        worker_locks.release_file_lock(lk1, tok1, 101)
        worker_locks.release_file_lock(lk_other, tok_other, 102)
        assert "lock:index_file:10:101" not in redis_mem.store
        assert "lease:index_file:101" not in redis_mem.store

        # BUG-P1-03: если lock:index_file истёк, но lease:index_file ещё активен — второй воркер не пускается!
        redis_mem.set("lease:index_file:103", "tok-active", ex=180)
        ok_lease_busy, tok_lease_busy, _ = worker_locks.acquire_file_lock(10, 103, "quarantine-raw/c.pdf")
        assert ok_lease_busy is False and tok_lease_busy is None
        redis_mem.store.pop("lease:index_file:103", None)

        # Проверка экспоненциального backoff при конкуренции в _run_bound_index_task
        class _RetryHit(Exception):
            def __init__(self, countdown: int) -> None:
                self.countdown = countdown

        class _Task:
            max_retries = worker_consts.INDEX_TASK_MAX_RETRIES

            def __init__(self, retries: int) -> None:
                self.request = SimpleNamespace(retries=retries)

            def retry(self, *, exc=None, countdown=None):  # noqa: ARG002
                raise _RetryHit(int(countdown))

        assert worker_consts.INDEX_TASK_MAX_RETRIES == 6
        redis_mem.set("lock:index_file:50:501", "busy-other", nx=True, ex=900)
        with patch.object(worker, "_resolve_file_info", return_value=(501, 1)):
            expected = [(0, 15), (1, 30), (2, 60), (3, 120), (4, 120), (5, 120)]
            for r_idx, exp_cd in expected:
                try:
                    worker_pipeline._run_bound_index_task(_Task(r_idx), 50, "quarantine-raw/x.pdf")
                    raise AssertionError(f"ожидался retry на попытке {r_idx}")
                except _RetryHit as rh:
                    assert rh.countdown == exp_cd, (r_idx, rh.countdown, exp_cd)
            # На 6-й попытке (retries == max_retries) задача чисто завершается без падения
            worker_pipeline._run_bound_index_task(_Task(6), 50, "quarantine-raw/x.pdf")


def test_quarantine_raw_preserved_until_terminal_and_safe_retry() -> None:
    raw_key = "quarantine-raw/abc/doc.pdf"
    clean_key = "clean/xyz/material_77_201.pdf"
    file_state = {
        "id": 201,
        "material_id": 77,
        "filename": "doc.pdf",
        "storage_key": raw_key,
        "raw_storage_key": raw_key,
        "legacy_storage_key": None,
        "mime_type": "application/pdf",
        "original_ext": "pdf",
        "sanitization_status": "pending",
        "preview_status": "pending",
        "preview_pages": 0,
    }
    staged_deletes: list[str] = []
    minio_objects: dict[str, bytes] = {raw_key: b"%PDF-1.4 raw-with-pii"}

    class _FakeConn:
        def execute(self, stmt, params=None):  # noqa: ANN001
            sql = " ".join(str(stmt).split())
            p = dict(params or {})
            if "SELECT id FROM material_files WHERE file_hash" in sql:
                return SimpleNamespace(fetchone=lambda: None)
            if "UPDATE material_files SET storage_key = :clean_key" in sql:
                file_state["storage_key"] = p["clean_key"]
                file_state["sanitization_status"] = p["san_st"]
                # В _sanitize_quarantined_file raw_storage_key НЕ должен обнуляться!
                assert "raw_storage_key = NULL" not in sql
                return SimpleNamespace(fetchone=lambda: None)
            if "SELECT id, storage_key, raw_storage_key FROM material_files" in sql:
                if file_state.get("raw_storage_key"):
                    return SimpleNamespace(fetchall=lambda: [(201, file_state["storage_key"], file_state["raw_storage_key"])])
                return SimpleNamespace(fetchall=lambda: [])
            if "UPDATE material_files SET raw_storage_key = NULL" in sql:
                file_state["raw_storage_key"] = None
                return SimpleNamespace()
            if "INSERT INTO outbox_events" in sql:
                import json

                payload = json.loads(p["payload"])
                staged_deletes.append(payload["storage_key"])
                return SimpleNamespace()
            if "SELECT moderation_status FROM materials" in sql:
                return SimpleNamespace(fetchone=lambda: ("pending",))
            return SimpleNamespace(fetchone=lambda: None, fetchall=lambda: [], scalar=lambda: 0)

    class _FakeEngine:
        @contextmanager
        def begin(self):
            yield _FakeConn()

    fake_storage = SimpleNamespace(
        upload=lambda k, d, _ct: minio_objects.__setitem__(k, bytes(d)),
        remove=lambda k: minio_objects.pop(k, None),
    )
    san_res = binary_sanitizer.SanitizeResult(
        ok=True, status="clean", clean_bytes=b"%PDF-1.4 clean", ext="pdf",
        mime_type="application/pdf", redactions_count=1, pages_count=1,
    )

    with (
        patch.object(worker, "_db_engine", return_value=_FakeEngine()),
        patch.object(worker, "storage", fake_storage),
        patch.object(binary_sanitizer.BinarySanitizer, "sanitize", return_value=san_res),
        patch.object(binary_sanitizer, "generate_webp_previews", return_value=[b"RIFF1234WEBP"]),
        patch.object(worker_sanitization, "stage_delete_minio_object_sync", side_effect=lambda *a, **kw: staged_deletes.append(kw["storage_key"])),
        patch.object(
            worker_sanitization,
            "_upload_clean_and_previews",
            side_effect=lambda *_a, **_kw: (minio_objects.__setitem__(clean_key, b"%PDF-1.4 clean") or (clean_key, "ready", 1, [clean_key])),
        ),
    ):
        ok, _bytes, eff_key, _ext = worker_sanitization._sanitize_quarantined_file(
            77, dict(file_state), minio_objects[raw_key], anonymous=True, context={"title": "Тест", "uploader_kind": "scraper"}
        )
    assert ok is True and eff_key == clean_key
    assert file_state["raw_storage_key"] == raw_key, "raw_storage_key не должен обнуляться до терминального исхода!"
    assert staged_deletes == [], f"quarantine-raw не должен удаляться в _sanitize_quarantined_file: {staged_deletes}"

    # Теперь имитируем безопасный retry: задача пришла со старым ключом raw_key,
    # а file_rec уже clean и указывает на clean_key.
    downloaded_keys: list[str] = []
    sanitized_called: list[bool] = []
    indexed_keys: list[str] = []

    def _fake_download(k: str) -> bytes:
        downloaded_keys.append(k)
        if k == raw_key:
            raise AssertionError("Нельзя скачивать quarantine-raw при уже clean-записи!")
        return minio_objects[k]

    with (
        patch.object(worker, "_db_engine", return_value=_FakeEngine()),
        patch.object(worker, "_resolve_file_record", return_value=dict(file_state)),
        patch.object(worker, "_resolve_file_info", return_value=(201, 1)),
        patch.object(worker, "_download", side_effect=_fake_download),
        patch.object(worker, "_sanitize_quarantined_file", side_effect=lambda *a, **kw: sanitized_called.append(True)),
        patch.object(worker, "_material_context", return_value={"title": "Тест", "moderation_status": "pending", "uploader_kind": "scraper"}),
        patch.object(worker, "_material_tags", return_value=["scraper", "anonymous-source"]),
        patch.object(worker, "update_status"),
        patch.object(worker.extractors, "pdf_page_count", return_value=1),
        patch.object(worker.image_ocr, "extract_pdf_text", return_value=("Учебный текст по физике МАИ.", None)),
        patch.object(worker.image_ocr, "pdf_is_scan", return_value=False),
        patch.object(worker, "_index_text", side_effect=lambda _mid, sk, *_a, **_k: indexed_keys.append(sk)),
    ):
        worker_pipeline._process(77, raw_key, reraise_transient=True)

    assert downloaded_keys == [clean_key], downloaded_keys
    assert sanitized_called == [], "повторная санитизация не должна запускаться"
    assert indexed_keys == [clean_key]

    # Теперь проверяем B1.4: finalize_moderation_and_applicability НЕ удаляет raw_storage_key преждевременно;
    # зачистка выполняется строго после post-index склейки через finalize_terminal_raw_cleanup.
    from app.worker_indexing_db import MaterialIndexWriter

    writer = MaterialIndexWriter(_FakeEngine(), 77)
    with (
        patch.object(worker_locks, "drain_outbox_sync_best_effort"),
        patch("app.worker_indexing_db._default_refresh"),
    ):
        active = writer.finalize_moderation_and_applicability(
            approve_moderation=True, approve_note="AI Vision", file_id=201
        )
    assert active is True
    assert file_state["raw_storage_key"] == raw_key
    assert staged_deletes == [], staged_deletes

    with patch.object(worker_locks, "drain_outbox_sync_best_effort"):
        worker_locks.finalize_terminal_raw_cleanup(
            77, 201, reason="post_index_terminal", engine=_FakeEngine()
        )
    assert file_state["raw_storage_key"] is None
    assert staged_deletes == [raw_key], staged_deletes


def test_zero_chunk_approved_blocked() -> None:
    # 1) materials_service.create_material_record с KIND_OTHER не даёт approved
    created_materials: list = []

    class _FakeRes:
        def scalar_one_or_none(self):
            return 1

        def first(self):
            return None

    class _FakeAsyncDb:
        new: set = set()
        dirty: set = set()
        deleted: list = []

        def in_transaction(self):
            return False

        def add(self, obj):
            created_materials.append(obj)

        async def flush(self):
            created_materials[-1].id = 888

        async def execute(self, stmt, params=None):  # noqa: ANN001
            return _FakeRes()

        async def commit(self):
            return None

    async def _run_create():
        with (
            patch.object(materials_service, "resolve_material_links", return_value=materials_service.ResolvedLinks()),
            patch.object(materials_service, "find_duplicate_file", return_value=None),
            patch.object(materials_service, "bump_ai_cache_epoch", return_value=0),
            patch.object(materials_service, "_drain_outbox_after_commit", return_value=None),
            patch.object(materials_service.storage, "upload", lambda *a, **k: None),
        ):
            return await materials_service.create_material_record(
                _FakeAsyncDb(),
                title="Неизвестный архив",
                files=[("arch.rar", b"Rar!\x1a\x07\x00" + b"\x00" * 16, "application/x-rar-compressed")],
                moderation_status="approved",
                quarantine_raw=False,
            )

    res = asyncio.run(_run_create())
    assert res.material_id == 888
    mat = created_materials[0]
    assert mat.moderation_status == "pending", mat.moderation_status
    assert mat.indexing_notice_code == "empty_or_unindexable", mat.indexing_notice_code

    # 2) worker_pipeline._process с KIND_OTHER переводит approved -> pending + unsupported_format
    mod_updates: list[tuple] = []
    status_updates: list[tuple] = []
    with (
        patch.object(worker, "_download", return_value=b"Rar!\x1a\x07\x00"),
        patch.object(worker, "_resolve_file_record", return_value=None),
        patch.object(worker, "_resolve_file_info", return_value=(11, 1)),
        patch.object(worker, "_material_context", return_value={"title": "Rar", "moderation_status": "approved", "uploader_kind": "scraper"}),
        patch.object(worker, "_material_tags", return_value=["scraper"]),
        patch.object(worker, "_set_moderation_status", side_effect=lambda mid, st, note=None: mod_updates.append((mid, st))),
        patch.object(worker, "update_status", side_effect=lambda mid, st, err=None, **kw: status_updates.append((mid, st, kw.get("indexing_notice_code")))),
        patch.object(worker_pipeline, "_refresh_applicability_best_effort"),
        patch.object(worker_pipeline, "finalize_terminal_raw_cleanup"),
    ):
        worker_pipeline._process(889, "raw/arch.rar", reraise_transient=False)
    assert mod_updates == [(889, "pending")]
    assert status_updates[-1] == (889, "ready", "empty_or_unindexable")

    # 3) worker_indexing._index_text при 0 валидных чанков -> pending + unsupported_format
    mod_updates.clear()
    status_updates.clear()
    meta_stub = {
        "extracted_text": "Короткий",
        "note": None,
        "anonymous": False,
        "approve_moderation": True,
        "file_id": 12,
        "file_count": 1,
        "context": {"moderation_status": "approved", "uploader_kind": "scraper"},
    }
    with (
        patch.object(worker_indexing, "_prepare_index_metadata", return_value=meta_stub),
        patch.object(worker.extractors, "split_text_with_meta", return_value=[]),
        patch.object(worker, "_set_moderation_status", side_effect=lambda mid, st, note=None: mod_updates.append((mid, st))),
        patch.object(worker, "update_status", side_effect=lambda mid, st, err=None, **kw: status_updates.append((mid, st, kw.get("indexing_notice_code")))),
        patch.object(worker_indexing, "finalize_terminal_raw_cleanup"),
    ):
        worker_indexing._index_text(890, "clean/890.txt", "Короткий", approve_moderation=True, file_id=12, file_count=1)
    assert mod_updates == [(890, "pending")]
    assert status_updates[-1] == (890, "ready", "empty_or_unindexable")


def test_terminal_cleanup_on_timeout_reject_and_pg_fallback() -> None:
    # 1) BUG-P1-02: SoftTimeLimitExceeded после _sanitize_quarantined_file чистит raw_storage_key
    from celery.exceptions import SoftTimeLimitExceeded
    from app.worker_indexing_db import MaterialIndexWriter
    from app.worker_indexing_embed import ChunkEmbedder

    cleanup_calls: list[tuple[int, int | None, str]] = []
    with (
        patch.object(worker, "_download", return_value=b"%PDF-1.4 clean"),
        patch.object(worker, "_resolve_file_record", return_value={"id": 301, "storage_key": "clean/301.pdf", "raw_storage_key": "quarantine-raw/301.pdf", "sanitization_status": "clean"}),
        patch.object(worker, "_resolve_file_info", return_value=(301, 1)),
        patch.object(worker, "_material_context", return_value={"title": "Тест", "moderation_status": "pending", "uploader_kind": "scraper"}),
        patch.object(worker, "_material_tags", return_value=["scraper"]),
        patch.object(worker, "update_status"),
        patch.object(worker.extractors, "pdf_page_count", return_value=1),
        patch.object(worker.image_ocr, "extract_pdf_text", side_effect=SoftTimeLimitExceeded()),
        patch.object(worker_pipeline, "finalize_terminal_raw_cleanup", side_effect=lambda mid, fid=None, reason="": cleanup_calls.append((mid, fid, reason))),
    ):
        worker_pipeline._process(901, "quarantine-raw/301.pdf", reraise_transient=False)
    assert cleanup_calls == [(901, 301, "soft_time_limit_terminal")], cleanup_calls

    # 2) B1.4: конкурентный moderation_status='rejected' в finalize_moderation_and_applicability
    # чистит чанки, но raw_storage_key удаляется строго через finalize_terminal_raw_cleanup
    staged_on_rej: list[str] = []
    file_row = {"id": 302, "storage_key": "clean/302.pdf", "raw_storage_key": "quarantine-raw/302.pdf"}

    class _RejConn:
        def execute(self, stmt, params=None):  # noqa: ANN001
            sql = " ".join(str(stmt).split())
            if "SELECT moderation_status FROM materials" in sql:
                return SimpleNamespace(fetchone=lambda: ("rejected",))
            if "SELECT id, storage_key, raw_storage_key FROM material_files" in sql:
                return SimpleNamespace(fetchall=lambda: [(302, file_row["storage_key"], file_row["raw_storage_key"])] if file_row["raw_storage_key"] else [])
            if "UPDATE material_files SET raw_storage_key = NULL" in sql:
                file_row["raw_storage_key"] = None
            if "INSERT INTO outbox_events" in sql and params:
                import json

                staged_on_rej.append(json.loads(params["payload"])["storage_key"])
            return SimpleNamespace(fetchone=lambda: None, fetchall=lambda: [], scalar=lambda: 0)

    class _RejEngine:
        @contextmanager
        def begin(self):
            yield _RejConn()

    res_active = MaterialIndexWriter(_RejEngine(), 902).finalize_moderation_and_applicability(
        approve_moderation=True, approve_note="AI", file_id=302
    )
    assert res_active is False
    assert file_row["raw_storage_key"] == "quarantine-raw/302.pdf"
    assert staged_on_rej == []

    with patch.object(worker_locks, "drain_outbox_sync_best_effort"):
        worker_locks.finalize_terminal_raw_cleanup(
            902, 302, reason="rejected_during_indexing", engine=_RejEngine()
        )
    assert file_row["raw_storage_key"] is None
    assert staged_on_rej == ["quarantine-raw/302.pdf"]

    # 3) B1.2: PG CAS fallback через processing_lease_until/processing_lease_token (никогда sanitization_note)
    pg_lease_box: dict[str, object] = {"token": None, "active": False}
    seen_ns: list[int] = []

    class _PgConn:
        def execute(self, stmt, params=None):  # noqa: ANN001
            sql = " ".join(str(stmt).split())
            p = dict(params or {})
            assert "sanitization_note" not in sql, f"PG lease не должен трогать sanitization_note: {sql}"
            if "information_schema.columns" in sql:
                return SimpleNamespace(scalar=lambda: 2)
            if "pg_try_advisory_xact_lock(:ns, :lid)" in sql:
                seen_ns.append(int(p["ns"]))
                return SimpleNamespace(scalar=lambda: True)
            if "SET processing_lease_until = now() + make_interval(secs => :ttl), processing_lease_token = :tok" in sql:
                if pg_lease_box["active"] and pg_lease_box["token"] != p["tok"]:
                    return SimpleNamespace(rowcount=0)
                pg_lease_box["active"] = True
                pg_lease_box["token"] = p["tok"]
                return SimpleNamespace(rowcount=1)
            if "SET processing_lease_until = now() + make_interval(secs => :ttl) WHERE id = :fid" in sql:
                if pg_lease_box["active"] and pg_lease_box["token"] == p["tok"]:
                    return SimpleNamespace(rowcount=1)
                return SimpleNamespace(rowcount=0)
            if "SET processing_lease_until = NULL, processing_lease_token = NULL" in sql:
                if pg_lease_box["token"] == p["tok"]:
                    pg_lease_box["active"] = False
                    pg_lease_box["token"] = None
                    return SimpleNamespace(rowcount=1)
                return SimpleNamespace(rowcount=0)
            return SimpleNamespace(fetchone=lambda: None)

    class _PgEngine:
        @contextmanager
        def begin(self):
            yield _PgConn()

        @contextmanager
        def connect(self):
            yield _PgConn()

    with (
        patch.object(worker_locks, "get_sync_redis", side_effect=ConnectionError("redis down")),
        patch("app.worker_helpers._db_engine", return_value=_PgEngine()),
    ):
        ok_pg1, tok_pg1, lk_pg1 = worker_locks.acquire_file_lock(903, 303, "quarantine-raw/303.pdf")
        assert ok_pg1 is True and tok_pg1 and tok_pg1.startswith("pg:")
        assert seen_ns[-1] == worker_locks.ADVISORY_NS_FILE
        ok_pg2, tok_pg2, _ = worker_locks.acquire_file_lock(903, 303, "quarantine-raw/303.pdf")
        assert ok_pg2 is False and tok_pg2 is None
        assert worker_locks.extend_file_lease(303, tok_pg1) is True
        worker_locks.release_file_lock(lk_pg1, tok_pg1, 303)
        assert pg_lease_box["token"] is None
        assert worker_locks.extend_file_lease(303, tok_pg1) is False

    lease_ticks: list[bool] = []
    writer_stub = SimpleNamespace(insert_chunk_batch=lambda *_a, **_k: None, count_file_chunks=lambda _fid: 1)
    worker_stub = SimpleNamespace(get_embeddings=lambda batch: [[0.0] * 4 for _ in batch])
    emb = ChunkEmbedder(
        worker_mod=worker_stub,
        writer=writer_stub,  # type: ignore[arg-type]
        material_id=904,
        file_id=304,
        header_builder=lambda body, _p, _s: body,
        lease_cb=lambda: lease_ticks.append(True),
    )
    emb.index_chunks(
        chunks=["c1", "c2", "c3"],
        chunk_pages=[1, 1, 2],
        chunk_sections=[None, None, None],
        max_embed_chunks=2,
        embed_batch_size=1,
        no_embed_batch_size=2,
    )
    assert len(lease_ticks) == 3, lease_ticks


CHECKS = [
    ("file_level_lock_lease_and_backoff", test_file_level_lock_lease_and_backoff),
    ("quarantine_raw_preserved_until_terminal_and_safe_retry", test_quarantine_raw_preserved_until_terminal_and_safe_retry),
    ("zero_chunk_approved_blocked", test_zero_chunk_approved_blocked),
    ("terminal_cleanup_on_timeout_reject_and_pg_fallback", test_terminal_cleanup_on_timeout_reject_and_pg_fallback),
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
