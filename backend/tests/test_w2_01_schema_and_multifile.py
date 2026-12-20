"""Автономные и живые тесты пакета W2-01 (P1-07, P1-12; веха B-2.3 и схема B-4.2).

Запуск: `docker compose exec -T backend python -m tests.test_w2_01_schema_and_multifile`
Совместим с лёгким CI без `torch`, `celery` и без живой PostgreSQL
(зависимые от `celery`/БД проверки помечаются `SKIP`).
"""
from __future__ import annotations

import asyncio
import importlib.util
import sys
import types
import uuid
from pathlib import Path

# Подключаем shared/ при запуске с хоста без PYTHONPATH.
if "mai_common" not in sys.modules and importlib.util.find_spec("mai_common") is None:
    for _parent in Path(__file__).resolve().parents:
        _shared = _parent / "shared"
        if (_shared / "mai_common" / "__init__.py").is_file():
            sys.path.insert(0, str(_shared))
            break

# Лёгкие заглушки ML-модулей до любых импортов `app.worker`, чтобы не тянуть PyTorch.
if "app.ml_embed" not in sys.modules:
    _embed_stub = types.ModuleType("app.ml_embed")
    _embed_stub.get_embedding = lambda _text: [0.01] * 1024  # type: ignore[attr-defined]
    _embed_stub.get_embeddings = lambda texts, *a, **k: [[0.01] * 1024 for _ in texts]  # type: ignore[attr-defined]
    _embed_stub.shutdown_ml_executor = lambda: None  # type: ignore[attr-defined]
    sys.modules["app.ml_embed"] = _embed_stub

from sqlalchemy import text  # noqa: E402
from sqlalchemy.exc import IntegrityError  # noqa: E402

from app import models, storage  # noqa: E402
from app.services.materials_service import normalize_course, normalize_semester  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parents[2]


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


def _test_orm_contracts() -> None:
    # 1. Новые модели и таблицы M1–M3
    for cls_name, table_name in (
        ("MaterialApplicability", "material_applicability"),
        ("StudyProgramSubject", "study_program_subjects"),
        ("SubjectAlias", "subject_aliases"),
        ("SubjectRedirect", "subject_redirects"),
        ("SubjectTeacher", "subject_teachers"),
    ):
        cls = getattr(models, cls_name, None)
        assert cls is not None, f"models.{cls_name} отсутствует"
        assert cls.__tablename__ == table_name

    # 2. Новые колонки в существующих моделях
    mat_cols = {c.name for c in models.Material.__table__.columns}
    assert {
        "origin_institute_id",
        "origin_department_id",
        "origin_teacher_id",
        "origin_group_code",
        "centroid_embedding",
    } <= mat_cols

    chunk_cols = {c.name for c in models.DocumentChunk.__table__.columns}
    assert {"file_id", "chunk_index", "page_number", "section_heading"} <= chunk_cols
    assert models.DocumentChunk.__table__.c.file_id.nullable is True

    group_cols = {c.name for c in models.models_knowledge.StudyGroup.__table__.columns}
    assert "program_id" in group_cols

    subj_cols = {c.name for c in models.models_knowledge.Subject.__table__.columns}
    assert "scope_kind" in subj_cols

    prog_table = models.models_knowledge.StudyProgram.__table__
    prog_cols = {c.name for c in prog_table.columns}
    assert {
        "institute_id",
        "department_id",
        "program_embedding",
        "sync_status",
        "synced_at",
    } <= prog_cols
    prog_indexes = {idx.name for idx in prog_table.indexes}
    assert "ix_study_programs_code" not in prog_indexes
    assert {"ix_study_programs_institute", "ix_study_programs_department"} <= prog_indexes

    # 3. ondelete на 4 FK к anonymous_users
    expected_ondelete = {
        (models.Material.__table__, "uploader_hash"): "SET NULL",
        (models.Post.__table__, "author_hash"): "SET NULL",
        (models.Thread.__table__, "author_hash"): "SET NULL",
        (models.Vote.__table__, "token_hash"): "CASCADE",
    }
    for (tbl, col_name), want in expected_ondelete.items():
        fks = list(tbl.c[col_name].foreign_keys)
        assert len(fks) == 1, f"{tbl.name}.{col_name}: ожидался 1 FK"
        assert (fks[0].ondelete or "").upper() == want, (
            f"{tbl.name}.{col_name}: ondelete={fks[0].ondelete!r}, ожидалось {want!r}"
        )

    # 4. Проверка Core-моделей scraper (если корень репо доступен)
    scraper_models_path = REPO_ROOT / "scraper" / "scraper" / "models.py"
    if scraper_models_path.is_file():
        src = scraper_models_path.read_text(encoding="utf-8")
        for needle in (
            "class HalfVec(",
            'study_programs = Table(',
            'material_applicability = Table(',
            'study_program_subjects = Table(',
            'subject_aliases = Table(',
            'subject_redirects = Table(',
            'subject_teachers = Table(',
            'document_chunks = Table(',
            '"origin_institute_id"',
            '"centroid_embedding"',
            '"program_id"',
            '"scope_kind"',
            '"file_id"',
            '"chunk_index"',
            '"page_number"',
            '"section_heading"',
        ):
            assert needle in src, f"scraper/scraper/models.py не содержит {needle}"
    else:
        print("SKIP scraper_models_text_check: корень репо не смонтирован")


def _test_normalize_course_and_semester() -> None:
    for bad in (None, "", " ", True, False, 0, -1, 7, 2024, 301116, "0", "-3", "7", "2024", "301116", "abc", "2 курс", 2.5):
        assert normalize_course(bad) is None, f"normalize_course({bad!r}) != None"
    for good in range(1, 7):
        assert normalize_course(good) == good
        assert normalize_course(str(good)) == good
        assert normalize_course(f" {good} ") == good

    for bad in (None, "", " ", True, False, 0, -1, 13, 2024, "0", "13", "xyz", 1.5):
        assert normalize_semester(bad) is None, f"normalize_semester({bad!r}) != None"
    for good in range(1, 13):
        assert normalize_semester(good) == good
        assert normalize_semester(str(good)) == good
        assert normalize_semester(f" {good} ") == good


def _test_annotate_chunks_with_pages() -> None:
    try:
        import celery  # noqa: F401
    except ImportError:
        print("SKIP annotate_chunks_with_pages: celery не установлен в CI")
        return

    from app import worker

    raw = [
        "--- Страница 1 ---\n\nПервый абзац первой страницы достаточно длинный.",
        "Второй абзац всё ещё на первой странице.",
        "--- Страница 2 ---",
        "Первый абзац второй страницы после короткого маркера.",
    ]
    annotated = worker._annotate_chunks_with_pages(raw)
    assert len(annotated) == 4, annotated
    assert [p for _, p in annotated] == [1, 1, 2, 2], annotated

    plain = ["Просто текстовый файл без маркеров страниц и достаточной длины."]
    annotated_plain = worker._annotate_chunks_with_pages(plain)
    assert annotated_plain == [(plain[0], None)], annotated_plain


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


async def _check_live_constraints_and_indexes() -> None:
    from app.db import SessionLocal

    async with SessionLocal() as db:
        # 1. Все FK схемы public имеют валидный ведущий индекс
        missing_fks = (
            await db.execute(
                text(
                    """
                    WITH fk AS (
                        SELECT
                            con.conname,
                            con.conrelid,
                            con.conrelid::regclass::text AS table_name,
                            con.conkey,
                            (SELECT array_agg(a.attname ORDER BY u.ord)
                             FROM unnest(con.conkey) WITH ORDINALITY AS u(attnum, ord)
                             JOIN pg_attribute a ON a.attrelid = con.conrelid AND a.attnum = u.attnum) AS fk_cols
                        FROM pg_constraint con
                        JOIN pg_namespace ns ON ns.oid = con.connamespace
                        WHERE con.contype = 'f' AND ns.nspname = 'public'
                    )
                    SELECT fk.table_name, fk.fk_cols, fk.conname
                    FROM fk
                    WHERE NOT EXISTS (
                        SELECT 1 FROM pg_index idx
                        WHERE idx.indrelid = fk.conrelid
                          AND idx.indisvalid
                          AND (string_to_array(idx.indkey::text, ' ')::int2[])[1:array_length(fk.conkey, 1)] = fk.conkey
                    )
                    ORDER BY fk.table_name, fk.conname
                    """
                )
            )
        ).all()
        assert not missing_fks, f"Неиндексированные FK в схеме public: {missing_fks}"

        # 2. Политики ON DELETE для FK на anonymous_users (0 NO ACTION)
        au_fks = (
            await db.execute(
                text(
                    """
                    SELECT tc.table_name, kcu.column_name, rc.delete_rule
                    FROM information_schema.table_constraints tc
                    JOIN information_schema.key_column_usage kcu
                      ON tc.constraint_name = kcu.constraint_name AND tc.table_schema = kcu.table_schema
                    JOIN information_schema.referential_constraints rc
                      ON tc.constraint_name = rc.constraint_name AND tc.table_schema = rc.constraint_schema
                    JOIN information_schema.constraint_column_usage ccu
                      ON rc.unique_constraint_name = ccu.constraint_name AND rc.unique_constraint_schema = ccu.constraint_schema
                    WHERE tc.table_schema = 'public'
                      AND tc.constraint_type = 'FOREIGN KEY'
                      AND ccu.table_name = 'anonymous_users'
                    ORDER BY tc.table_name, kcu.column_name
                    """
                )
            )
        ).all()
        au_map = {(r[0], r[1]): r[2] for r in au_fks}
        assert all(rule != "NO ACTION" for rule in au_map.values()), au_map
        assert au_map.get(("materials", "uploader_hash")) == "SET NULL", au_map
        assert au_map.get(("posts", "author_hash")) == "SET NULL", au_map
        assert au_map.get(("threads", "author_hash")) == "SET NULL", au_map
        assert au_map.get(("votes", "token_hash")) == "CASCADE", au_map

        # 3. Очищенные данные
        bad_course_cnt = int(
            (
                await db.execute(
                    text(
                        "SELECT count(*) FROM materials "
                        "WHERE course IS NOT NULL AND course NOT BETWEEN 1 AND 6"
                    )
                )
            ).scalar_one()
        )
        assert bad_course_cnt == 0, f"Невалидные course остались: {bad_course_cnt}"

        # 4. Проверка CHECK и UNIQUE NULLS NOT DISTINCT (в откатываемой транзакции)
        await db.execute(text("SET LOCAL log_min_messages = 'panic'"))

        async def _expect_check_or_unique(sql: str, params: dict, expected_err: str) -> None:
            sp = await db.begin_nested()
            try:
                await db.execute(text(sql), params)
                await sp.commit()
                raise AssertionError(f"Ожидалась ошибка {expected_err} для {sql}")
            except IntegrityError as exc:
                await sp.rollback()
                assert expected_err in str(exc.orig) or expected_err in str(exc), (
                    f"Ожидалось {expected_err}, получено: {exc}"
                )

        # ck_materials_course: 2024 и 301116 блокируются
        for bad_course in (2024, 301116):
            await _expect_check_or_unique(
                "INSERT INTO materials (title, description, discipline, institute, teacher, "
                "tags, score, views, downloads, status, moderation_status, type, course) "
                "VALUES ('t', '', '', '', '', '{}', 0, 0, 0, 'ready', 'pending', 'other', :c)",
                {"c": bad_course},
                "ck_materials_course",
            )
        await _expect_check_or_unique(
            "INSERT INTO materials (title, description, discipline, institute, teacher, "
            "tags, score, views, downloads, status, moderation_status, type, semester) "
            "VALUES ('t', '', '', '', '', '{}', 0, 0, 0, 'ready', 'pending', 'other', 13)",
            {},
            "ck_materials_semester",
        )

        # Создаём временный материал для проверки material_applicability (откатится с транзакцией)
        temp_mid = int(
            (
                await db.execute(
                    text(
                        "INSERT INTO materials (title, description, discipline, institute, teacher, "
                        "tags, score, views, downloads, status, moderation_status, type) "
                        "VALUES ('w201_chk', '', '', '', '', '{}', 0, 0, 0, 'ready', 'pending', 'other') "
                        "RETURNING id"
                    )
                )
            ).scalar_one()
        )
        inst_id = (await db.execute(text("SELECT id FROM institutes ORDER BY id LIMIT 1"))).scalar_one()

        await _expect_check_or_unique(
            "INSERT INTO material_applicability (material_id, scope_type, institute_id, match_kind, relevance_score, source) "
            "VALUES (:m, 'institute', NULL, 'same_program', 0.8, 'origin')",
            {"m": temp_mid},
            "ck_mat_app_scope_target",
        )
        await _expect_check_or_unique(
            "INSERT INTO material_applicability (material_id, scope_type, institute_id, match_kind, relevance_score, source) "
            "VALUES (:m, 'general_mai', :i, 'general_mai', 0.5, 'gst_rule')",
            {"m": temp_mid, "i": inst_id},
            "ck_mat_app_scope_target",
        )

        # uq_mat_app_target_kind (NULLS NOT DISTINCT): дубль general_mai блокируется
        await db.execute(
            text(
                "INSERT INTO material_applicability (material_id, scope_type, match_kind, relevance_score, source) "
                "VALUES (:m, 'general_mai', 'general_mai', 0.5, 'gst_rule')"
            ),
            {"m": temp_mid},
        )
        await _expect_check_or_unique(
            "INSERT INTO material_applicability (material_id, scope_type, match_kind, relevance_score, source) "
            "VALUES (:m, 'general_mai', 'general_mai', 0.5, 'gst_rule')",
            {"m": temp_mid},
            "uq_mat_app_target_kind",
        )

        # 5. EXPLAIN подтверждает наличие и выбор планировщиком 4 ключевых индексов
        await db.execute(text("SET LOCAL enable_seqscan = off"))
        vec_literal = "[" + ",".join(["0.01"] * 1024) + "]"
        plan_checks = [
            (
                "ix_subject_aliases_norm_trgm",
                "EXPLAIN SELECT id FROM subject_aliases WHERE alias_norm % 'дискрет мат'",
            ),
            (
                "ix_mat_app_inst_score",
                "EXPLAIN SELECT material_id FROM material_applicability "
                "WHERE scope_type = 'institute' AND institute_id = 1 "
                "ORDER BY relevance_score DESC, material_id LIMIT 10",
            ),
            (
                "ix_sps_embed_hnsw",
                f"EXPLAIN SELECT program_id, subject_id FROM study_program_subjects "
                f"WHERE annotation_embedding IS NOT NULL "
                f"ORDER BY annotation_embedding <=> '{vec_literal}'::halfvec(1024) LIMIT 5",
            ),
            (
                "ix_chunks_file_chunk",
                "EXPLAIN SELECT id FROM document_chunks "
                "WHERE file_id = 1 ORDER BY chunk_index ASC LIMIT 10",
            ),
        ]
        for idx_name, explain_sql in plan_checks:
            plan_lines = [
                str(r[0]) for r in (await db.execute(text(explain_sql))).fetchall()
            ]
            plan_text = "\n".join(plan_lines)
            assert idx_name in plan_text, f"Индекс {idx_name} не выбран в EXPLAIN:\n{plan_text}"

        await db.rollback()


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
        # Гарантируем 0 вызовов DeepSeek во время теста.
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

        # Шаг 1: последовательная обработка файла 1 и файла 2.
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
            assert any(r[3] == 1 for r in f1_chunks) and any(r[3] == 2 for r in f1_chunks), (
                f"page_number 1/2 не извлечён для file_1: {f1_chunks}"
            )
            assert all(r[3] is None for r in f2_chunks), f"Ожидался NULL page_number для file_2: {f2_chunks}"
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

        # Шаг 2: переиндексация ТОЛЬКО файла 2 — чанки файла 1 не должны измениться.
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

        # Шаг 3: неиндексируемый файл 3 (.zip) не должен затереть content_text / search_tsv.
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
                await db.execute(
                    text("DELETE FROM document_chunks WHERE material_id = :m"),
                    {"m": created_mid},
                )
                await db.execute(
                    text("DELETE FROM material_files WHERE material_id = :m"),
                    {"m": created_mid},
                )
                await db.execute(
                    text("DELETE FROM materials WHERE id = :m"),
                    {"m": created_mid},
                )
                await db.commit()


def main() -> int:
    tests = [
        ("orm_contracts", _test_orm_contracts),
        ("normalize_course_and_semester", _test_normalize_course_and_semester),
        ("annotate_chunks_with_pages", _test_annotate_chunks_with_pages),
    ]
    for name, fn in tests:
        fn()
        print(f"OK   {name}")

    async def _run_live() -> None:
        from app.db import engine

        if not await _db_available():
            return
        try:
            await _check_live_constraints_and_indexes()
            print("OK   live_constraints_and_indexes")
            await _check_live_multifile_indexing()
            print("OK   live_multifile_indexing")
        finally:
            await engine.dispose()

    asyncio.run(_run_live())
    print("ИТОГ: OK (W2-01)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
