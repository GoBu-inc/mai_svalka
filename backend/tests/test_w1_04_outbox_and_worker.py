"""Автономные и живые тесты пакета W1-04 (P1-04, P1-06, P2-07; вехи B-2.1, B-2.2, часть B-2.3).

Запуск: `docker compose exec -T backend python -m tests.test_w1_04_outbox_and_worker`
Совместим с лёгким CI без `torch`, `celery` и без живой PostgreSQL
(зависимые от `celery`/БД проверки помечаются `SKIP`).
"""
from __future__ import annotations

import asyncio
import json
import sys
import types
import uuid
from pathlib import Path
from types import SimpleNamespace

# Лёгкие заглушки ML-модулей до любых импортов `app.worker`, чтобы не тянуть PyTorch.
if "app.ml_embed" not in sys.modules:
    _embed_stub = types.ModuleType("app.ml_embed")
    _embed_stub.get_embedding = lambda _text: [0.01] * 1024  # type: ignore[attr-defined]
    _embed_stub.get_embeddings = lambda texts, *a, **k: [[0.01] * 1024 for _ in texts]  # type: ignore[attr-defined]
    _embed_stub.shutdown_ml_executor = lambda: None  # type: ignore[attr-defined]
    sys.modules["app.ml_embed"] = _embed_stub

from fastapi import HTTPException  # noqa: E402
from minio.error import S3Error  # noqa: E402
from sqlalchemy import text  # noqa: E402
from sqlalchemy.dialects import postgresql  # noqa: E402
from sqlalchemy.schema import CreateIndex  # noqa: E402

from app import models, storage, worker_relay  # noqa: E402
from app.services import materials_service, outbox, ugc_dedup  # noqa: E402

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
        "id",
        "event_type",
        "payload",
        "dedup_key",
        "status",
        "attempts",
        "available_at",
        "claimed_at",
        "locked_by",
        "last_error",
        "created_at",
        "updated_at",
    }
    assert expected_cols <= {c.name for c in table.columns}
    idx_names = {idx.name for idx in table.indexes}
    assert "ix_outbox_events_active_due" in idx_names
    assert "uq_outbox_events_active_dedup" in idx_names
    ck_names = {c.name for c in table.constraints if getattr(c, "name", None)}
    assert {
        "ck_outbox_events_type",
        "ck_outbox_events_status",
        "ck_outbox_events_attempts",
    } <= ck_names

    # Проверка отражения uq_document_chunks_material_content_md5 в DocumentChunk.__table_args__.
    chunk_indexes = {idx.name: idx for idx in models.DocumentChunk.__table__.indexes}
    assert "uq_document_chunks_material_content_md5" in chunk_indexes
    compiled = str(
        CreateIndex(chunk_indexes["uq_document_chunks_material_content_md5"]).compile(
            dialect=postgresql.dialect()
        )
    )
    assert "UNIQUE INDEX" in compiled and "md5(content)" in compiled, compiled

    # Проверка scraper/scraper/models.py, если корень репо доступен (CI / хост).
    scraper_models_path = REPO_ROOT / "scraper" / "scraper" / "models.py"
    if scraper_models_path.is_file():
        src = scraper_models_path.read_text(encoding="utf-8")
        assert 'outbox_events = Table(' in src
        for col in expected_cols:
            assert f'"{col}"' in src, f"scraper.models.outbox_events без колонки {col}"
    else:
        print("SKIP scraper_models_parity: корень репозитория не смонтирован в контейнер")


def test_storage_remove_strict_and_dedup_key() -> None:
    p = _Patcher()
    try:
        # NoSuchKey / NoSuchBucket → идемпотентно успешно.
        for code in ("NoSuchKey", "NoSuchBucket", "ResourceNotFound"):
            class _NotFoundClient:
                def __init__(self, c: str) -> None:
                    self._c = c

                def remove_object(self, _bucket: str, _key: str) -> None:
                    raise _s3_error(self._c, status=404)

            p.setattr(storage, "client", lambda c=code: _NotFoundClient(c))
            storage.remove_strict("tests/gone.pdf")

        # InternalError / ConnectionError → пробрасывается для backoff/retry в Outbox.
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

    # Дедуп-ключ всегда укладывается в VARCHAR(160), даже на 280-символьном storage_key.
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

        # (a) Сбой storage.upload() при 0 дублях → HTTP 503.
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

        # (b) Единая транзакция: Material + MaterialFile + MaterialPhash + OutboxEvent (1 commit).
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
        phash_idx = next(
            i for i, e in enumerate(events) if e[0] == "execute" and "material_phashes" in e[1]
        )
        outbox_idx = next(
            i for i, e in enumerate(events) if e[0] == "execute" and "outbox_events" in e[1]
        )
        assert phash_idx < commits[0] and outbox_idx < commits[0]
        assert drained == [True]

        # (c) Откат commit() → компенсирующее удаление через stage_orphan_deletions_best_effort.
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

        # (d) В ugc_pipeline больше нет второй транзакции save_phash.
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

    # 1) Классификатор транзиентных ошибок.
    deadlock_exc = DBAPIError(
        "UPDATE ...", {}, SimpleNamespace(pgcode="40P01")
    )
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

    # 2) Bound task retry/lock/failed.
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
        p.setattr(
            worker,
            "update_status",
            lambda mid, st, err=None, **_kw: statuses.append((mid, st, err)),
        )

        # 2a) Лок занят → retry(countdown=20), _process НЕ вызывается, release НЕ вызывается.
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

        # 2b) Транзиентный сбой на retries=0,1,2 → retry 15/30/60, статус НЕ failed, лок снят.
        p.setattr(worker, "_acquire_material_lock", lambda mid: (True, f"tok-{mid}"))
        p.setattr(
            worker,
            "_process",
            lambda mid, key, reraise_transient=False: (_ for _ in ()).throw(
                _s3_error("ServiceUnavailable", 503)
            ),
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

        # 2c) Исчерпание max_retries=3 → статус failed.
        released.clear()
        statuses.clear()
        worker._run_bound_index_task(_FakeTask(3), 102, "k.pdf")
        assert len(statuses) == 1 and statuses[0][1] == "failed"
        assert released == [(102, "tok-102")]

        # 2d) Перманентная ошибка (ValueError) → сразу failed без retry.
        released.clear()
        statuses.clear()
        p.setattr(
            worker,
            "_process",
            lambda mid, key, reraise_transient=False: (_ for _ in ()).throw(ValueError("broken")),
        )
        worker._run_bound_index_task(_FakeTask(0), 103, "k.pdf")
        assert len(statuses) == 1 and statuses[0][1] == "failed"
        assert released == [(103, "tok-103")]

        # 3) Батчевая вставка чанков (executemany) + pg_advisory_xact_lock.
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
                "title": "Лекция",
                "description": "Описание",
                "discipline": "Физика",
                "type": "lecture",
                "moderation_status": "approved",
                "uploader_kind": "scraper",
            },
        )
        p.setattr(worker, "get_embeddings", lambda batch: [[0.0] * 4 for _ in batch])
        p.setattr(worker, "bump_ai_cache_epoch_sync", lambda: 1)
        chunks_20 = [f"Учебный абзац номер {i} с формулами и определениями." for i in range(20)]
        p.setattr(worker.extractors, "split_text", lambda _t: list(chunks_20))
        p.setattr(worker, "MAX_EMBED_CHUNKS", 16)
        p.setattr(worker, "EMBED_BATCH_SIZE", 16)
        p.setattr(worker, "NO_EMBED_BATCH_SIZE", 200)

        worker._index_text(
            555,
            "k.pdf",
            "Длинный текст. " * 20,
            skip_metadata_llm=True,
        )
        insert_calls = [
            (sql, params) for sql, params in executed if "INSERT INTO document_chunks" in sql
        ]
        assert len(insert_calls) == 2, f"ожидалось 2 батч-вызова (16 + 4), было {len(insert_calls)}"
        assert isinstance(insert_calls[0][1], list) and len(insert_calls[0][1]) == 16
        assert isinstance(insert_calls[1][1], list) and len(insert_calls[1][1]) == 4
        assert any("pg_advisory_xact_lock" in sql for sql, _ in executed)
    finally:
        p.undo()


def test_live_outbox_e2e_failures_dlq_and_dedup() -> None:
    from app.db import SessionLocal, engine
    from app.routers import materials as materials_router
    from app.routers import moderation as moderation_router
    from app.services import reports_service

    async def _run() -> None:
        try:
            async with SessionLocal() as db:
                await db.execute(text("SELECT 1"))
        except Exception as exc:  # noqa: BLE001 — лёгкий CI без БД
            print(f"SKIP live_outbox_e2e_failures_dlq_and_dedup: БД недоступна ({type(exc).__name__})")
            await engine.dispose()
            return

        marker = f"W104-OUTBOX-{uuid.uuid4().hex[:10]}"
        created_mids: list[int] = []
        created_keys: list[str] = []
        dedup_keys_to_clean: list[str] = []
        p = _Patcher()
        try:
            # --- 1) Частичная уникальность dedup_key ---
            fake_mid = 99990001
            fake_key = f"tests/{marker}-dedup.pdf"
            dkey = outbox.index_dedup_key(fake_mid, fake_key)
            dedup_keys_to_clean.append(dkey)
            async with SessionLocal() as db:
                await outbox.stage_index_material(db, material_id=fake_mid, storage_key=fake_key, queue="bulk")
                await outbox.stage_index_material(db, material_id=fake_mid, storage_key=fake_key, queue="high")
                await db.commit()
                cnt_active = int(
                    (
                        await db.execute(
                            text(
                                "SELECT count(*) FROM outbox_events "
                                "WHERE dedup_key = :dk AND status IN ('pending', 'claimed')"
                            ),
                            {"dk": dkey},
                        )
                    ).scalar_one()
                )
                assert cnt_active == 1, f"дубликаты активного dedup_key: {cnt_active}"
                # Переводим в done → новый reprocess должен создать новую строку без UniqueViolation.
                await db.execute(
                    text("UPDATE outbox_events SET status = 'done' WHERE dedup_key = :dk"),
                    {"dk": dkey},
                )
                await db.commit()
                await outbox.stage_index_material(db, material_id=fake_mid, storage_key=fake_key, queue="bulk")
                await db.commit()
                cnt_total = int(
                    (
                        await db.execute(
                            text("SELECT count(*) FROM outbox_events WHERE dedup_key = :dk"),
                            {"dk": dkey},
                        )
                    ).scalar_one()
                )
                assert cnt_total == 2, f"ожидались 2 строки (1 done + 1 pending), было {cnt_total}"
                await db.execute(text("DELETE FROM outbox_events WHERE dedup_key = :dk"), {"dk": dkey})
                await db.commit()

            # --- 2) Сбой Redis при create_material_record и reprocess_material ---
            def _fail_publish(_mid: int, _key: str, *, queue: str = "high") -> None:
                raise ConnectionError("simulated redis down")

            def _fail_delete(_key: str) -> None:
                raise ConnectionError("simulated minio down")

            p.setattr(worker_relay, "publish_index_material", _fail_publish)
            p.setattr(worker_relay, "delete_minio_object", _fail_delete)

            pdf_bytes = b"%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF\n" + uuid.uuid4().bytes
            async with SessionLocal() as db:
                saved = await materials_service.create_material_record(
                    db,
                    title=marker,
                    description="Тест outbox",
                    files=[(f"{marker}.pdf", pdf_bytes, "application/pdf")],
                    moderation_status="pending",
                    uploader_kind="test",
                    task_queue="bulk",
                )
            mid = int(saved.material_id)
            created_mids.append(mid)
            async with SessionLocal() as db:
                file_key = str(
                    (
                        await db.execute(
                            text("SELECT storage_key FROM material_files WHERE material_id = :m"),
                            {"m": mid},
                        )
                    ).scalar_one()
                )
                created_keys.append(file_key)
                idx_dk = outbox.index_dedup_key(mid, file_key)
                dedup_keys_to_clean.append(idx_dk)
                row = (
                    await db.execute(
                        text(
                            "SELECT status, attempts, available_at > now() AS future_due, last_error "
                            "FROM outbox_events WHERE dedup_key = :dk AND status = 'pending'"
                        ),
                        {"dk": idx_dk},
                    )
                ).mappings().first()
                assert row is not None, "событие index_material не сохранилось в outbox_events"
                assert int(row["attempts"]) >= 1
                assert row["future_due"] is True
                assert "simulated redis down" in str(row["last_error"] or "")

            # reprocess при недоступном Redis не падает 503, материал остаётся processing.
            async with SessionLocal() as db:
                reproc = await materials_router.reprocess_material(mid, db)
            assert reproc["status"] == "ok"

            # reject при недоступном MinIO коммитит rejected и оставляет delete_minio_object в outbox.
            del_dk = outbox.delete_minio_dedup_key(file_key)
            dedup_keys_to_clean.append(del_dk)
            async with SessionLocal() as db:
                rej = await moderation_router.reject_material(mid, "w104 reject test", db)
            assert rej["status"] == "rejected"
            async with SessionLocal() as db:
                del_row = (
                    await db.execute(
                        text(
                            "SELECT status, attempts, available_at > now() AS future_due, last_error "
                            "FROM outbox_events WHERE dedup_key = :dk AND status = 'pending'"
                        ),
                        {"dk": del_dk},
                    )
                ).mappings().first()
                assert del_row is not None
                assert int(del_row["attempts"]) >= 1
                assert del_row["future_due"] is True
                assert "simulated minio down" in str(del_row["last_error"] or "")

            # --- 3) Проверка DLQ (dead) при max_attempts=2 ---
            # Используем future available_at, чтобы живой фоновый relay uvicorn не перехватил
            # синтетический ключ с дефолтным max_attempts=8 между commit и drain.
            dlq_key = f"tests/{marker}-dlq.pdf"
            dlq_dk = outbox.delete_minio_dedup_key(dlq_key)
            dedup_keys_to_clean.append(dlq_dk)
            async with SessionLocal() as db:
                await outbox.stage_delete_minio_object(
                    db, storage_key=dlq_key, reason="dlq_test"
                )
                await db.execute(
                    text(
                        "UPDATE outbox_events SET available_at = now() - interval '10 seconds' "
                        "WHERE dedup_key = :dk"
                    ),
                    {"dk": dlq_dk},
                )
                await db.commit()
            await worker_relay.drain_outbox_once(limit=50, max_attempts=2)
            async with SessionLocal() as db:
                await db.execute(
                    text(
                        "UPDATE outbox_events SET available_at = now() - interval '10 seconds' "
                        "WHERE dedup_key = :dk AND status = 'pending'"
                    ),
                    {"dk": dlq_dk},
                )
                await db.commit()
            await worker_relay.drain_outbox_once(limit=50, max_attempts=2)
            async with SessionLocal() as db:
                dlq_status = (
                    await db.execute(
                        text("SELECT status, attempts FROM outbox_events WHERE dedup_key = :dk"),
                        {"dk": dlq_dk},
                    )
                ).mappings().first()
                assert dlq_status is not None and dlq_status["status"] == "dead", f"dlq={dlq_status}"
                assert int(dlq_status["attempts"]) == 2, f"dlq={dlq_status}"

            # --- 4) Снимаем сбой: relay доставляет 100% pending (index + delete) и удаляет файл из MinIO ---
            published: list[tuple[int, str, str]] = []
            p.setattr(
                worker_relay,
                "publish_index_material",
                lambda m, k, queue="high": published.append((int(m), str(k), str(queue))),
            )
            p.setattr(worker_relay, "delete_minio_object", storage.remove_strict)
            async with SessionLocal() as db:
                await db.execute(
                    text(
                        "UPDATE outbox_events SET available_at = now() "
                        "WHERE dedup_key = ANY(:dks) AND status = 'pending'"
                    ),
                    {"dks": [idx_dk, del_dk]},
                )
                await db.commit()
            drain_stats = await worker_relay.drain_outbox_once(limit=50)
            assert drain_stats["done"] >= 2, drain_stats
            assert (mid, file_key, "bulk") in published, published

            # Проверяем, что реальный объект в MinIO удалён через remove_strict.
            from app.config import settings

            obj_exists = True
            try:
                storage.client().stat_object(settings.minio_bucket, file_key)
            except S3Error as exc:
                if getattr(exc, "code", "") == "NoSuchKey":
                    obj_exists = False
                else:
                    raise
            assert obj_exists is False, "объект в MinIO должен быть удалён через Outbox-relay"

            # --- 5) Живой delete_material_files (reports_service) ставит удаление в outbox ---
            rpt_key = f"tests/{marker}-report.txt"
            storage.upload(rpt_key, b"report delete test", "text/plain")
            created_keys.append(rpt_key)
            rpt_dk = outbox.delete_minio_dedup_key(rpt_key)
            dedup_keys_to_clean.append(rpt_dk)
            async with SessionLocal() as db:
                rpt_mid = int(
                    (
                        await db.execute(
                            text(
                                "INSERT INTO materials (title, description, discipline, institute, teacher, "
                                "tags, score, views, downloads, status, moderation_status, type, uploader_kind, "
                                "created_at, updated_at) VALUES (:t, '', '', '', '', '{}', 0, 0, 0, "
                                "'ready', 'approved', 'other', 'test', now(), now()) RETURNING id"
                            ),
                            {"t": f"{marker}-rpt"},
                        )
                    ).scalar_one()
                )
                created_mids.append(rpt_mid)
                await db.execute(
                    text(
                        "INSERT INTO material_files (material_id, filename, storage_key, size, mime_type, file_hash) "
                        "VALUES (:m, 'r.txt', :k, 18, 'text/plain', :h)"
                    ),
                    {"m": rpt_mid, "k": rpt_key, "h": uuid.uuid4().hex + uuid.uuid4().hex},
                )
                await db.commit()
                deleted_cnt = await reports_service.delete_material_files(db, rpt_mid)
                assert deleted_cnt == 1
                rpt_event = (
                    await db.execute(
                        text(
                            "SELECT status FROM outbox_events WHERE dedup_key = :dk"
                        ),
                        {"dk": rpt_dk},
                    )
                ).scalar_one_or_none()
                # Проверяем ВНУТРИ транзакции до commit, чтобы не гоняться с фоновым relay uvicorn.
                assert rpt_event == "pending", f"rpt_event={rpt_event!r}"
                await db.commit()
            await worker_relay.drain_outbox_once(limit=50)
            async with SessionLocal() as db:
                rpt_after = (
                    await db.execute(
                        text("SELECT status FROM outbox_events WHERE dedup_key = :dk"),
                        {"dk": rpt_dk},
                    )
                ).scalar_one_or_none()
                assert rpt_after == "done", f"rpt_after={rpt_after!r}"

            # --- 6) Живая батч-вставка в document_chunks с дублями (ON CONFLICT DO NOTHING) ---
            from app import worker

            dup_text = f"Учебный абзац для проверки батч-вставки {marker}. "
            chunk_mid = created_mids[-1]
            p.setattr(worker.extractors, "split_text", lambda _t: [dup_text, dup_text, dup_text + "часть 2"])
            p.setattr(worker, "MAX_EMBED_CHUNKS", 0)
            p.setattr(worker, "get_embeddings", lambda batch: [])
            p.setattr(worker, "bump_ai_cache_epoch_sync", lambda: 1)
            worker._index_text(
                chunk_mid,
                "k.txt",
                dup_text * 5,
                skip_metadata_llm=True,
            )
            async with SessionLocal() as db:
                chunk_cnt = int(
                    (
                        await db.execute(
                            text("SELECT count(*) FROM document_chunks WHERE material_id = :m"),
                            {"m": chunk_mid},
                        )
                    ).scalar_one()
                )
                assert chunk_cnt == 2, f"ожидалось 2 уникальных чанка после ON CONFLICT, было {chunk_cnt}"
        finally:
            p.undo()
            for key in created_keys:
                try:
                    storage.remove(key)
                except Exception:  # noqa: BLE001
                    pass
            async with SessionLocal() as db:
                if dedup_keys_to_clean:
                    await db.execute(
                        text("DELETE FROM outbox_events WHERE dedup_key = ANY(:dks)"),
                        {"dks": dedup_keys_to_clean},
                    )
                if created_mids:
                    await db.execute(
                        text("DELETE FROM document_chunks WHERE material_id = ANY(:ids)"),
                        {"ids": created_mids},
                    )
                    await db.execute(
                        text("DELETE FROM material_phashes WHERE material_id = ANY(:ids)"),
                        {"ids": created_mids},
                    )
                    await db.execute(
                        text("DELETE FROM material_files WHERE material_id = ANY(:ids)"),
                        {"ids": created_mids},
                    )
                    await db.execute(
                        text("DELETE FROM materials WHERE id = ANY(:ids)"),
                        {"ids": created_mids},
                    )
                await db.commit()
            await engine.dispose()

    asyncio.run(_run())


CHECKS = [
    ("orm_and_scraper_parity", test_orm_and_scraper_parity),
    ("storage_remove_strict_and_dedup_key", test_storage_remove_strict_and_dedup_key),
    ("single_tx_phash_503_and_orphan_compensation", test_single_tx_phash_503_and_orphan_compensation),
    ("worker_retry_lock_and_bulk_insert", test_worker_retry_lock_and_bulk_insert),
    ("live_outbox_e2e_failures_dlq_and_dedup", test_live_outbox_e2e_failures_dlq_and_dedup),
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
    print(f"ИТОГ: {'OK' if not failed else 'FAIL'} ({len(CHECKS)} проверок)")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
