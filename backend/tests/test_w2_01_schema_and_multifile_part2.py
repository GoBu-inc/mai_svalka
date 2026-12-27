"""Автономные и живые тесты пакета W2-01 (часть 2/2): многофайловая индексация и search_tsv."""
from __future__ import annotations

import asyncio
import importlib.util
import sys
import types
import uuid
from pathlib import Path

if "mai_common" not in sys.modules and importlib.util.find_spec("mai_common") is None:
    for _parent in Path(__file__).resolve().parents:
        _shared = _parent / "shared"
        if (_shared / "mai_common" / "__init__.py").is_file():
            sys.path.insert(0, str(_shared))
            break

if "app.ml_embed" not in sys.modules:
    _embed_stub = types.ModuleType("app.ml_embed")
    _embed_stub.get_embedding = lambda _text: [0.01] * 1024  # type: ignore[attr-defined]
    _embed_stub.get_embeddings = lambda texts, *a, **k: [[0.01] * 1024 for _ in texts]  # type: ignore[attr-defined]
    _embed_stub.shutdown_ml_executor = lambda: None  # type: ignore[attr-defined]
    sys.modules["app.ml_embed"] = _embed_stub

from sqlalchemy import text  # noqa: E402

from app import storage  # noqa: E402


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


async def _db_available() -> bool:
    from app.db import SessionLocal, engine

    try:
        async with SessionLocal() as db:
            await db.execute(text("SELECT 1"))
        return True
    except Exception as exc:  # noqa: BLE001
        print(f"SKIP live_db_checks: БД недоступна ({type(exc).__name__})")
        await engine.dispose()
        return False


async def _check_live_multifile_indexing() -> None:
    try:
        import celery  # noqa: F401
    except ImportError:
        print("SKIP live_multifile_indexing: celery не установлен в CI")
        return

    from app import worker
    from app.db import SessionLocal

    marker = f"W201_{uuid.uuid4().hex[:8].upper()}"
    f1_key = f"tests/{marker}/file_1.txt"
    f2_key = f"tests/{marker}/file_2.txt"
    f3_key = f"tests/{marker}/file_3.zip"
    created_mid: int | None = None
    p = _Patcher()

    try:
        def _forbid_llm(*_a, **_kw):
            raise AssertionError("DeepSeek запрещён в test_w2_01_schema_and_multifile")

        p.setattr(worker, "get_embeddings", lambda batch: [[0.01] * 1024 for _ in batch])
        p.setattr(worker, "extract_metadata_sync", _forbid_llm)
        p.setattr(worker.material_naming, "suggest_names", _forbid_llm)
        p.setattr(worker, "bump_ai_cache_epoch_sync", lambda: 1)

        f1_data = (
            "--- Страница 1 ---\n\n"
            f"Первый учебный файл содержит уникальный термин W201_ALPHA_QUANTUM {marker} "
            "и базовые определения квантовой механики. "
            + ("Уравнение Шрёдингера описывает эволюцию волновой функции системы во времени. " * 10)
            + "\n\n--- Страница 2 ---\n\n"
            "Продолжение первого файла на второй странице с дополнительным материалом и примерами задач."
        ).encode("utf-8")
        f2_data = (
            f"Второй учебный файл содержит уникальный термин W201_BETA_THERMO {marker} "
            "и основные законы термодинамики и энтропии."
        ).encode("utf-8")
        f2_data_v2 = (
            f"Обновлённая версия второго файла содержит термин W201_BETA_V2 {marker} "
            "и новые примеры задач по термодинамике."
        ).encode("utf-8")
        f3_zip = b"PK\x03\x04dummy-zip-archive-bytes"

        storage.upload(f1_key, f1_data, "text/plain")
        storage.upload(f2_key, f2_data, "text/plain")

        async with SessionLocal() as db:
            created_mid = int(
                (
                    await db.execute(
                        text(
                            "INSERT INTO materials (title, description, discipline, institute, teacher, "
                            "tags, score, views, downloads, status, moderation_status, type, uploader_kind) "
                            "VALUES (:t, :d, 'Физика', '', '', ARRAY['scraper'], 0, 0, 0, "
                            "'processing', 'approved', 'lecture', 'scraper') RETURNING id"
                        ),
                        {
                            "t": f"Лекции по физике {marker}",
                            "d": "Интеграционный тест многофайловой индексации W2-01",
                        },
                    )
                ).scalar_one()
            )
            f1_id = int(
                (
                    await db.execute(
                        text(
                            "INSERT INTO material_files (material_id, filename, storage_key, size, mime_type, file_hash) "
                            "VALUES (:m, 'file_1.txt', :k, :s, 'text/plain', :h) RETURNING id"
                        ),
                        {
                            "m": created_mid,
                            "k": f1_key,
                            "s": len(f1_data),
                            "h": uuid.uuid4().hex + uuid.uuid4().hex,
                        },
                    )
                ).scalar_one()
            )
            f2_id = int(
                (
                    await db.execute(
                        text(
                            "INSERT INTO material_files (material_id, filename, storage_key, size, mime_type, file_hash) "
                            "VALUES (:m, 'file_2.txt', :k, :s, 'text/plain', :h) RETURNING id"
                        ),
                        {
                            "m": created_mid,
                            "k": f2_key,
                            "s": len(f2_data),
                            "h": uuid.uuid4().hex + uuid.uuid4().hex,
                        },
                    )
                ).scalar_one()
            )
            await db.commit()

        worker._process(created_mid, f1_key)
        worker._process(created_mid, f2_key)

        async with SessionLocal() as db:
            rows = (
                await db.execute(
                    text(
                        "SELECT id, file_id, chunk_index, page_number, content "
                        "FROM document_chunks WHERE material_id = :m ORDER BY file_id, chunk_index, id"
                    ),
                    {"m": created_mid},
                )
            ).all()
            f1_chunks = [r for r in rows if r[1] == f1_id]
            f2_chunks = [r for r in rows if r[1] == f2_id]
            assert f1_chunks, f"Чанки файла 1 утеряны после обработки файла 2: {rows}"
            assert f2_chunks, f"Чанки файла 2 не записаны: {rows}"
            assert [r[2] for r in f1_chunks] == list(range(len(f1_chunks)))
            assert [r[2] for r in f2_chunks] == list(range(len(f2_chunks)))
            assert any(r[3] == 1 for r in f1_chunks) and any(r[3] == 2 for r in f1_chunks)
            assert all(r[3] is None for r in f2_chunks)
            assert any("W201_ALPHA_QUANTUM" in r[4] for r in f1_chunks)
            assert any("W201_BETA_THERMO" in r[4] for r in f2_chunks)

            f1_ids_before = [r[0] for r in f1_chunks]

            mat = (
                await db.execute(
                    text(
                        "SELECT status, content_text, "
                        "search_tsv @@ plainto_tsquery('russian', 'W201_ALPHA_QUANTUM') AS has_alpha, "
                        "search_tsv @@ plainto_tsquery('russian', 'W201_BETA_THERMO') AS has_beta "
                        "FROM materials WHERE id = :m"
                    ),
                    {"m": created_mid},
                )
            ).first()
            assert mat is not None and mat[0] == "ready", mat
            assert "W201_ALPHA_QUANTUM" in (mat[1] or ""), mat[1]
            assert "W201_BETA_THERMO" in (mat[1] or ""), mat[1]
            assert mat[2] is True and mat[3] is True, mat

        storage.upload(f2_key, f2_data_v2, "text/plain")
        worker._process(created_mid, f2_key)

        async with SessionLocal() as db:
            rows = (
                await db.execute(
                    text(
                        "SELECT id, file_id, content FROM document_chunks "
                        "WHERE material_id = :m ORDER BY file_id, chunk_index, id"
                    ),
                    {"m": created_mid},
                )
            ).all()
            f1_ids_after = [r[0] for r in rows if r[1] == f1_id]
            f2_after = [r for r in rows if r[1] == f2_id]
            assert f1_ids_after == f1_ids_before, "Переиндексация file_2 затронула чанки file_1!"
            assert any("W201_BETA_V2" in r[2] for r in f2_after)
            assert not any("W201_BETA_THERMO" in r[2] for r in f2_after)

            mat = (
                await db.execute(
                    text(
                        "SELECT content_text, "
                        "search_tsv @@ plainto_tsquery('russian', 'W201_ALPHA_QUANTUM') AS has_alpha, "
                        "search_tsv @@ plainto_tsquery('russian', 'W201_BETA_V2') AS has_beta_v2 "
                        "FROM materials WHERE id = :m"
                    ),
                    {"m": created_mid},
                )
            ).first()
            assert mat is not None
            assert "W201_ALPHA_QUANTUM" in (mat[0] or "") and "W201_BETA_V2" in (mat[0] or "")
            assert mat[1] is True and mat[2] is True, mat

        storage.upload(f3_key, f3_zip, "application/zip")
        async with SessionLocal() as db:
            await db.execute(
                text(
                    "INSERT INTO material_files (material_id, filename, storage_key, size, mime_type, file_hash) "
                    "VALUES (:m, 'file_3.zip', :k, :s, 'application/zip', :h)"
                ),
                {
                    "m": created_mid,
                    "k": f3_key,
                    "s": len(f3_zip),
                    "h": uuid.uuid4().hex + uuid.uuid4().hex,
                },
            )
            await db.commit()

        worker._process(created_mid, f3_key)
        async with SessionLocal() as db:
            mat = (
                await db.execute(
                    text(
                        "SELECT status, error_message, content_text, "
                        "search_tsv @@ plainto_tsquery('russian', 'W201_ALPHA_QUANTUM') AS has_alpha, "
                        "search_tsv @@ plainto_tsquery('russian', 'W201_BETA_V2') AS has_beta_v2 "
                        "FROM materials WHERE id = :m"
                    ),
                    {"m": created_mid},
                )
            ).first()
            assert mat is not None and mat[0] == "ready", mat
            assert mat[1] is None, f"Неожиданная заметка после неиндексируемого file_3: {mat[1]!r}"
            assert "W201_ALPHA_QUANTUM" in (mat[2] or "") and "W201_BETA_V2" in (mat[2] or "")
            assert mat[3] is True and mat[4] is True, mat
    finally:
        p.undo()
        for key in (f1_key, f2_key, f3_key):
            try:
                storage.remove(key)
            except Exception:  # noqa: BLE001
                pass
        if created_mid is not None:
            async with SessionLocal() as db:
                await db.execute(text("DELETE FROM document_chunks WHERE material_id = :m"), {"m": created_mid})
                await db.execute(text("DELETE FROM material_files WHERE material_id = :m"), {"m": created_mid})
                await db.execute(text("DELETE FROM materials WHERE id = :m"), {"m": created_mid})
                await db.commit()


def test_live_multifile_indexing() -> None:
    async def _run() -> None:
        from app.db import engine

        if not await _db_available():
            return
        try:
            await _check_live_multifile_indexing()
        finally:
            await engine.dispose()

    asyncio.run(_run())


def main() -> int:
    async def _run_live() -> None:
        from app.db import engine

        if not await _db_available():
            return
        try:
            await _check_live_multifile_indexing()
            print("OK   live_multifile_indexing")
        finally:
            await engine.dispose()

    asyncio.run(_run_live())
    print("ИТОГ part2: OK (W2-01)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
