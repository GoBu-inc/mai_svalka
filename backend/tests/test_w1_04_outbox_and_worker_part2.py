"""Тесты пакета W1-04 (часть 2/2): живой E2E Outbox-relay, DLQ, дедуп и ON CONFLICT."""
from __future__ import annotations

import asyncio
import sys
import types
import uuid

if "app.ml_embed" not in sys.modules:
    _embed_stub = types.ModuleType("app.ml_embed")
    _embed_stub.get_embedding = lambda _text: [0.01] * 1024  # type: ignore[attr-defined]
    _embed_stub.get_embeddings = lambda texts, *a, **k: [[0.01] * 1024 for _ in texts]  # type: ignore[attr-defined]
    _embed_stub.shutdown_ml_executor = lambda: None  # type: ignore[attr-defined]
    sys.modules["app.ml_embed"] = _embed_stub

from minio.error import S3Error  # noqa: E402
from sqlalchemy import text  # noqa: E402

from app import storage, worker_relay  # noqa: E402
from app.services import materials_service, outbox  # noqa: E402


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


def test_live_outbox_e2e_failures_dlq_and_dedup() -> None:
    from app.db import SessionLocal, engine
    from app.routers import materials as materials_router
    from app.routers import moderation as moderation_router
    from app.services import reports_service

    async def _run() -> None:
        try:
            async with SessionLocal() as db:
                await db.execute(text("SELECT 1"))
        except Exception as exc:  # noqa: BLE001
            print(f"SKIP live_outbox_e2e_failures_dlq_and_dedup: БД недоступна ({type(exc).__name__})")
            await engine.dispose()
            return

        marker = f"W104-OUTBOX-{uuid.uuid4().hex[:10]}"
        created_mids: list[int] = []
        created_keys: list[str] = []
        dedup_keys_to_clean: list[str] = []
        p = _Patcher()
        try:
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

            async with SessionLocal() as db:
                reproc = await materials_router.reprocess_material(mid, db)
            assert reproc["status"] == "ok"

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
                        text("SELECT status FROM outbox_events WHERE dedup_key = :dk"),
                        {"dk": rpt_dk},
                    )
                ).scalar_one_or_none()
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

            from app import worker

            dup_text = f"Учебный абзац для проверки батч-вставки {marker}. "
            chunk_mid = created_mids[-1]
            p.setattr(worker.extractors, "split_text", lambda _t: [dup_text, dup_text, dup_text + "часть 2"])
            p.setattr(worker, "MAX_EMBED_CHUNKS", 0)
            p.setattr(worker, "get_embeddings", lambda batch: [])
            p.setattr(worker, "bump_ai_cache_epoch_sync", lambda: 1)
            worker._index_text(chunk_mid, "k.txt", dup_text * 5, skip_metadata_llm=True)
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
                    await db.execute(text("DELETE FROM document_chunks WHERE material_id = ANY(:ids)"), {"ids": created_mids})
                    await db.execute(text("DELETE FROM material_phashes WHERE material_id = ANY(:ids)"), {"ids": created_mids})
                    await db.execute(text("DELETE FROM material_files WHERE material_id = ANY(:ids)"), {"ids": created_mids})
                    await db.execute(text("DELETE FROM materials WHERE id = ANY(:ids)"), {"ids": created_mids})
                await db.commit()
            await engine.dispose()

    asyncio.run(_run())


CHECKS = [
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
    print(f"ИТОГ part2: {'OK' if not failed else 'FAIL'} ({len(CHECKS)} проверок)")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
