"""Тесты пакета W1-04 (часть 1/2): ORM/scraper parity, remove_strict, single-tx phash, worker retry/lock."""
from __future__ import annotations

import asyncio
import sys
import types
from pathlib import Path
from types import SimpleNamespace

if "app.ml_embed" not in sys.modules:
    _embed_stub = types.ModuleType("app.ml_embed")
    _embed_stub.get_embedding = lambda _text: [0.01] * 1024  # type: ignore[attr-defined]
    _embed_stub.get_embeddings = lambda texts, *a, **k: [[0.01] * 1024 for _ in texts]  # type: ignore[attr-defined]
    _embed_stub.shutdown_ml_executor = lambda: None  # type: ignore[attr-defined]
    sys.modules["app.ml_embed"] = _embed_stub

from fastapi import HTTPException  # noqa: E402
from minio.error import S3Error  # noqa: E402
from sqlalchemy.dialects import postgresql  # noqa: E402
from sqlalchemy.schema import CreateIndex  # noqa: E402

from app import models, storage, worker_relay  # noqa: E402
from app.services import materials_service, outbox  # noqa: E402

APP_DIR = Path(__file__).resolve().parents[1] / "app"
REPO_ROOT = APP_DIR.parents[1]


class _Patcher:
    def __init__(self) -> None:
        self._undo: list[tuple[object, str, object]] = []

    def setattr(self, target: object, name: str, value: object) -> None:
        self._undo.append((target, name, getattr(target, name)))
        setattr(target, name, value)

    def undo(self) -> None:
        for target, name, value in reversed(self._undo):
            try:
                setattr(target, name, value)
            except Exception:  # noqa: BLE001
                pass
        self._undo.clear()


def _s3_error(code: str, status: int = 500) -> S3Error:
    resp = SimpleNamespace(status=status, data=b"", headers={})
    return S3Error(
        code=code,
        message=f"simulated {code}",
        resource="/materials/test",
        request_id="req-1",
        host_id="host-1",
        response=resp,
    )


def test_orm_and_scraper_parity() -> None:
    assert hasattr(models, "OutboxEvent")
    table = models.OutboxEvent.__table__
    expected_cols = {
        "id", "event_type", "payload", "dedup_key", "status", "attempts",
        "available_at", "claimed_at", "locked_by", "last_error", "created_at", "updated_at",
    }
    assert expected_cols <= {c.name for c in table.columns}
    idx_names = {idx.name for idx in table.indexes}
    assert "ix_outbox_events_active_due" in idx_names
    assert "uq_outbox_events_active_dedup" in idx_names
    ck_names = {c.name for c in table.constraints if getattr(c, "name", None)}
    assert {"ck_outbox_events_type", "ck_outbox_events_status", "ck_outbox_events_attempts"} <= ck_names

    chunk_indexes = {idx.name: idx for idx in models.DocumentChunk.__table__.indexes}
    assert "uq_document_chunks_material_content_md5" in chunk_indexes
    compiled = str(
        CreateIndex(chunk_indexes["uq_document_chunks_material_content_md5"]).compile(
            dialect=postgresql.dialect()
        )
    )
    assert "UNIQUE INDEX" in compiled and "md5(content)" in compiled, compiled

    scraper_models_path = REPO_ROOT / "scraper" / "scraper" / "models.py"
    if scraper_models_path.is_file():
        src = scraper_models_path.read_text(encoding="utf-8")
        assert "outbox_events = Table(" in src
        for col in expected_cols:
            assert f'"{col}"' in src, f"scraper.models.outbox_events без колонки {col}"
    else:
        print("SKIP scraper_models_parity: корень репозитория не смонтирован в контейнер")


def test_storage_remove_strict_and_dedup_key() -> None:
    p = _Patcher()
    try:
        for code in ("NoSuchKey", "NoSuchBucket", "ResourceNotFound"):
            class _NotFoundClient:
                def __init__(self, c: str) -> None:
                    self._c = c

                def remove_object(self, _bucket: str, _key: str) -> None:
                    raise _s3_error(self._c, status=404)

            p.setattr(storage, "client", lambda c=code: _NotFoundClient(c))
            storage.remove_strict("tests/gone.pdf")

        class _InternalErrClient:
            def remove_object(self, _bucket: str, _key: str) -> None:
                raise _s3_error("InternalError", status=500)

        p.setattr(storage, "client", lambda: _InternalErrClient())
        try:
            storage.remove_strict("tests/fail.pdf")
            raise AssertionError("ожидался S3Error(InternalError)")
        except S3Error as exc:
            assert exc.code == "InternalError"

        class _NetErrClient:
            def remove_object(self, _bucket: str, _key: str) -> None:
                raise ConnectionError("minio unreachable")

        p.setattr(storage, "client", lambda: _NetErrClient())
        try:
            storage.remove_strict("tests/net.pdf")
            raise AssertionError("ожидался ConnectionError")
        except ConnectionError:
            pass
    finally:
        p.undo()

    long_key = "a" * 280 + ".pdf"
    idx_key = outbox.index_dedup_key(999999, long_key)
    del_key = outbox.delete_minio_dedup_key(long_key)
    assert len(idx_key) <= outbox.MAX_DEDUP_KEY_LEN, len(idx_key)
    assert len(del_key) <= outbox.MAX_DEDUP_KEY_LEN, len(del_key)
    assert idx_key == outbox.index_dedup_key(999999, long_key)
    assert del_key == outbox.delete_minio_dedup_key(long_key)
    assert idx_key != outbox.index_dedup_key(999999, "b" * 280 + ".pdf")
    assert worker_relay.backoff_seconds(1) == 2
    assert worker_relay.backoff_seconds(2) == 4
    assert worker_relay.backoff_seconds(20) == 300


def test_single_tx_phash_503_and_orphan_compensation() -> None:
    from app.services import extractors, privacy

    class _Res:
        def __init__(self, value=None) -> None:
            self._v = value

        def scalar_one_or_none(self):
            return self._v

    class _FakeDb:
        def __init__(self, events: list, *, fail_commit: bool = False) -> None:
            self.events = events
            self.added: list = []
            self.new: set = set()
            self.dirty: set = set()
            self.deleted: list = []
            self._fail_commit = fail_commit

        def in_transaction(self) -> bool:
            return False

        def add(self, obj: object) -> None:
            self.added.append(obj)
            self.events.append(("add", getattr(obj, "title", "")))

        async def flush(self) -> None:
            for obj in self.added:
                if getattr(obj, "id", None) is None:
                    obj.id = 777
            self.events.append(("flush", None))

        async def execute(self, stmt, params=None):  # noqa: ANN001
            sql = " ".join(str(stmt).split())
            self.events.append(("execute", sql, dict(params or {})))
            if "RETURNING material_files.id" in sql or "RETURNING material_files" in sql:
                return _Res(1)
            return _Res(None)

        async def commit(self) -> None:
            self.events.append(("commit", None))
            if self._fail_commit:
                raise RuntimeError("simulated commit failure")

        async def rollback(self) -> None:
            self.events.append(("rollback", None))

        async def delete(self, obj: object) -> None:
            self.deleted.append(obj)
            self.events.append(("delete", getattr(obj, "id", None)))

    p = _Patcher()
    try:
        async def _no_resolve(db, **kw):  # noqa: ANN001
            return materials_service.ResolvedLinks()

        async def _no_dup(db, *hashes):  # noqa: ANN001
            return None

        p.setattr(materials_service, "resolve_material_links", _no_resolve)
        p.setattr(materials_service, "find_duplicate_file", _no_dup)
        p.setattr(materials_service, "bump_ai_cache_epoch", lambda: asyncio.sleep(0))
        p.setattr(extractors, "detect_kind", lambda *a, **k: extractors.KIND_PDF)
        p.setattr(privacy, "clean_placeholder", lambda v: str(v or "").strip())

        def _boom_upload(_k, _d, _ct):
            raise RuntimeError("minio down")

        p.setattr(materials_service.storage, "upload", _boom_upload)
        try:
            asyncio.run(
                materials_service.create_material_record(
                    _FakeDb([]),
                    title="Тест 503",
                    files=[("a.pdf", b"%PDF-1.4 x", "application/pdf")],
                )
            )
            raise AssertionError("ожидался HTTPException(503)")
        except HTTPException as exc:
            assert exc.status_code == 503

        events: list = []
        drained: list[bool] = []

        async def _fake_drain() -> None:
            drained.append(True)

        p.setattr(materials_service.storage, "upload", lambda k, d, ct: None)
        p.setattr(materials_service, "_drain_outbox_after_commit", _fake_drain)
        res = asyncio.run(
            materials_service.create_material_record(
                _FakeDb(events),
                title="Фото-конспект",
                files=[("photo.pdf", b"%PDF-1.4 x", "application/pdf")],
                phash_value=0x1234567890ABCDEF,
            )
        )
        assert res.material_id == 777 and res.files_saved == 1
        commits = [i for i, e in enumerate(events) if e[0] == "commit"]
        assert len(commits) == 1, f"ожидалась ровно 1 транзакция: {events}"
        phash_idx = next(i for i, e in enumerate(events) if e[0] == "execute" and "material_phashes" in e[1])
        outbox_idx = next(i for i, e in enumerate(events) if e[0] == "execute" and "outbox_events" in e[1])
        assert phash_idx < commits[0] and outbox_idx < commits[0]
        assert drained == [True]

        orphans: list[tuple[list[str], str]] = []

        async def _fake_orphan(keys, *, reason="db_commit_rollback") -> None:
            orphans.append((list(keys), reason))

        p.setattr(materials_service, "stage_orphan_deletions_best_effort", _fake_orphan)
        try:
            asyncio.run(
                materials_service.create_material_record(
                    _FakeDb([], fail_commit=True),
                    title="Откат",
                    files=[("rollback.pdf", b"%PDF-1.4 x", "application/pdf")],
                )
            )
            raise AssertionError("ожидался RuntimeError при commit")
        except RuntimeError as exc:
            assert "simulated commit failure" in str(exc)
        assert len(orphans) == 1 and orphans[0][0] and orphans[0][0][0].endswith("/rollback.pdf")
        assert orphans[0][1] == "create_material_rollback"

        ugc_src = (APP_DIR / "services" / "ugc_pipeline.py").read_text(encoding="utf-8")
        assert "phash_value=phash_value" in ugc_src
        assert "ugc_dedup.save_phash" not in ugc_src
    finally:
        p.undo()


def test_worker_retry_lock_and_bulk_insert() -> None:
    try:
        import celery  # noqa: F401
    except ImportError:
        print("SKIP worker_retry_lock_and_bulk_insert: celery не установлен в CI")
        return

    import httpx
    from sqlalchemy.exc import DBAPIError, OperationalError

    from app import worker
    from app.llm_client import LLMUnavailable

    deadlock_exc = DBAPIError("UPDATE ...", {}, SimpleNamespace(pgcode="40P01"))
    assert worker._is_transient_worker_error(OperationalError("s", {}, Exception("down"))) is True
    assert worker._is_transient_worker_error(deadlock_exc) is True
    assert worker._is_transient_worker_error(_s3_error("ServiceUnavailable", 503)) is True
    assert worker._is_transient_worker_error(_s3_error("SlowDown", 503)) is True
    assert worker._is_transient_worker_error(TimeoutError("t")) is True
    assert worker._is_transient_worker_error(ConnectionError("c")) is True
    assert worker._is_transient_worker_error(httpx.ConnectTimeout("timeout")) is True
    assert worker._is_transient_worker_error(LLMUnavailable("429", status=429)) is True
    assert worker._is_transient_worker_error(LLMUnavailable("503", status=503)) is True
    assert worker._is_transient_worker_error(LLMUnavailable("net", status=None)) is True

    assert worker._is_transient_worker_error(_s3_error("NoSuchKey", 404)) is False
    assert worker._is_transient_worker_error(_s3_error("AccessDenied", 403)) is False
    assert worker._is_transient_worker_error(ValueError("bad pdf")) is False
    assert worker._is_transient_worker_error(LLMUnavailable("401", status=401)) is False
    assert worker._is_transient_worker_error(LLMUnavailable("402", status=402)) is False
    assert worker._is_transient_worker_error(LLMUnavailable("403", status=403)) is False

    class _RetryTriggered(Exception):
        def __init__(self, exc, countdown) -> None:
            self.exc = exc
            self.countdown = countdown

    class _FakeTask:
        max_retries = 3

        def __init__(self, retries: int) -> None:
            self.request = SimpleNamespace(retries=retries)

        def retry(self, *, exc=None, countdown=None):
            raise _RetryTriggered(exc, countdown)

    p = _Patcher()
    try:
        released: list[tuple[int, str | None]] = []
        statuses: list[tuple[int, str, str | None]] = []
        p.setattr(worker, "_release_material_lock", lambda mid, tok: released.append((mid, tok)))
        p.setattr(worker, "update_status", lambda mid, st, err=None, **_kw: statuses.append((mid, st, err)))

        p.setattr(worker, "_acquire_material_lock", lambda mid: (False, None))
        called_process = False

        def _should_not_run(*a, **k):
            nonlocal called_process
            called_process = True

        p.setattr(worker, "_process", _should_not_run)
        try:
            worker._run_bound_index_task(_FakeTask(0), 101, "k.pdf")
            raise AssertionError("ожидался retry при занятом локе")
        except _RetryTriggered as rt:
            assert isinstance(rt.exc, worker.MaterialLockBusyError)
            assert rt.countdown == worker.MATERIAL_LOCK_RETRY_DELAY
        assert called_process is False
        assert released == [] and statuses == []

        p.setattr(worker, "_acquire_material_lock", lambda mid: (True, f"tok-{mid}"))
        p.setattr(
            worker,
            "_process",
            lambda mid, key, reraise_transient=False: (_ for _ in ()).throw(_s3_error("ServiceUnavailable", 503)),
        )
        for attempt, expected_cd in ((0, 15), (1, 30), (2, 60)):
            released.clear()
            statuses.clear()
            try:
                worker._run_bound_index_task(_FakeTask(attempt), 102, "k.pdf")
                raise AssertionError(f"ожидался retry на попытке {attempt}")
            except _RetryTriggered as rt:
                assert rt.countdown == expected_cd, (attempt, rt.countdown)
            assert released == [(102, "tok-102")]
            assert statuses == []

        released.clear()
        statuses.clear()
        worker._run_bound_index_task(_FakeTask(3), 102, "k.pdf")
        assert len(statuses) == 1 and statuses[0][1] == "failed"
        assert released == [(102, "tok-102")]

        released.clear()
        statuses.clear()
        p.setattr(worker, "_process", lambda mid, key, reraise_transient=False: (_ for _ in ()).throw(ValueError("broken")))
        worker._run_bound_index_task(_FakeTask(0), 103, "k.pdf")
        assert len(statuses) == 1 and statuses[0][1] == "failed"
        assert released == [(103, "tok-103")]

        executed: list[tuple[str, object]] = []

        class _Res:
            def fetchone(self):
                return ("Заголовок", "Дисциплина")

            def scalar(self):
                return 0

        class _Conn:
            def execute(self, stmt, params=None):  # noqa: ANN001
                executed.append((" ".join(str(stmt).split()), params))
                return _Res()

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

        class _Eng:
            def begin(self):
                return _Conn()

        p.setattr(worker, "_db_engine", lambda: _Eng())
        p.setattr(
            worker,
            "_material_context",
            lambda mid: {
                "title": "Лекция", "description": "Описание", "discipline": "Физика",
                "type": "lecture", "moderation_status": "approved", "uploader_kind": "scraper",
            },
        )
        p.setattr(worker, "get_embeddings", lambda batch: [[0.0] * 4 for _ in batch])
        p.setattr(worker, "bump_ai_cache_epoch_sync", lambda: 1)
        chunks_20 = [f"Учебный абзац номер {i} с формулами и определениями." for i in range(20)]
        p.setattr(worker.extractors, "split_text", lambda _t: list(chunks_20))
        p.setattr(worker, "MAX_EMBED_CHUNKS", 16)
        p.setattr(worker, "EMBED_BATCH_SIZE", 16)
        p.setattr(worker, "NO_EMBED_BATCH_SIZE", 200)

        worker._index_text(555, "k.pdf", "Длинный текст. " * 20, skip_metadata_llm=True)
        insert_calls = [(sql, params) for sql, params in executed if "INSERT INTO document_chunks" in sql]
        assert len(insert_calls) == 2, f"ожидалось 2 батч-вызова (16 + 4), было {len(insert_calls)}"
        assert isinstance(insert_calls[0][1], list) and len(insert_calls[0][1]) == 16
        assert isinstance(insert_calls[1][1], list) and len(insert_calls[1][1]) == 4
        assert any("pg_advisory_xact_lock" in sql for sql, _ in executed)
    finally:
        p.undo()


CHECKS = [
    ("orm_and_scraper_parity", test_orm_and_scraper_parity),
    ("storage_remove_strict_and_dedup_key", test_storage_remove_strict_and_dedup_key),
    ("single_tx_phash_503_and_orphan_compensation", test_single_tx_phash_503_and_orphan_compensation),
    ("worker_retry_lock_and_bulk_insert", test_worker_retry_lock_and_bulk_insert),
]


def main() -> int:
    failed = 0
    for name, fn in CHECKS:
        try:
            fn()
        except Exception as exc:  # noqa: BLE001
            failed += 1
            print(f"FAIL {name}: {type(exc).__name__}: {exc}")
        else:
            print(f"OK   {name}")
    print(f"ИТОГ part1: {'OK' if not failed else 'FAIL'} ({len(checks) if False else len(CHECKS)} проверок)")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
