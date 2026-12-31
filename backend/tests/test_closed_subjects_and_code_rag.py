"""Тесты Milestone 3C / §3.3: закрытый реестр дисциплин МАИ, unmapped API, ВАРКТ и zero-chunk guard.

Автономный сьют (работает без сети и без torch):
  docker compose exec -T backend python -m tests.test_closed_subjects_and_code_rag
"""
from __future__ import annotations

import asyncio
import os
import sys
import types
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

BACKEND_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = BACKEND_DIR.parent
SHARED_DIR = REPO_ROOT / "shared"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))
if SHARED_DIR.exists() and str(SHARED_DIR) not in sys.path:
    sys.path.insert(0, str(SHARED_DIR))

if "app.ml_embed" not in sys.modules:
    _embed_stub = types.ModuleType("app.ml_embed")
    _embed_stub.get_embedding = lambda _t: [0.01] * 1024  # type: ignore[attr-defined]
    _embed_stub.get_embeddings = lambda texts, *a, **k: [[0.01] * 1024 for _ in texts]  # type: ignore[attr-defined]
    _embed_stub.shutdown_ml_executor = lambda: None  # type: ignore[attr-defined]

    async def _run_ml_inference(fn, *args, **kwargs):  # noqa: ANN001, ANN002, ANN003
        return fn(*args, **kwargs)

    _embed_stub.run_ml_inference = _run_ml_inference  # type: ignore[attr-defined]
    sys.modules["app.ml_embed"] = _embed_stub

from fastapi.testclient import TestClient  # noqa: E402
from mai_common import subject_slang  # noqa: E402
from app.config import settings  # noqa: E402
from app.db import get_db  # noqa: E402
from app.main import app  # noqa: E402
from app.repositories import subjects_admin_repo  # noqa: E402
from app.services import public_sanitize, subject_resolution  # noqa: E402
from app.services.subject_resolution import SubjectResolutionService  # noqa: E402


def test_no_insert_into_subjects_in_schedule_repo() -> None:
    sched_repo = REPO_ROOT / "scraper" / "scraper" / "repository" / "schedule_repo.py"
    if not sched_repo.exists():
        print("  SKIP schedule_repo check: каталог scraper не смонтирован")
        return
    src = sched_repo.read_text(encoding="utf-8")
    assert "INSERT INTO subjects" not in src.upper(), (
        "schedule_repo.py не должен делать INSERT INTO subjects (закрытый реестр)"
    )
    assert "unmapped_subject_candidates" in src


def test_slang_groups_and_vark_vs_aerodynamics() -> None:
    # 1) Словарь сленга покрывает >= 60 канонических групп, включая ВАРКТ и Аэродинамику
    assert len(subject_slang.MAI_SLANG_SEED) >= 60, len(subject_slang.MAI_SLANG_SEED)
    canons = {canonical.lower() for canonical, _aliases in subject_slang.MAI_SLANG_SEED}
    assert "введение в авиационную и ракетно космическую технику" in canons
    assert "аэродинамика" in canons

    # 2) На 1-м семестре _pick_best_trgm_candidate отдаёт приоритет предмету 1-го семестра (ВАРКТ vs Аэродинамика)
    cands = [
        (101, "Аэродинамика", 0.80, 100),
        (102, "Введение в авиационную и ракетно-космическую технику", 0.79, 100),
    ]
    sps_meta = {
        101: ({1}, {5, 6}),  # Аэродинамика — 5-6 семестр
        102: ({1}, {1}),     # ВАРКТ — 1 семестр
    }
    picked_sem1 = subject_resolution._pick_best_trgm_candidate(
        cands, sps_meta, institute_id=1, target_sems={1}
    )
    assert picked_sem1 is not None and picked_sem1[0] == 102, picked_sem1

    picked_sem5 = subject_resolution._pick_best_trgm_candidate(
        cands, sps_meta, institute_id=1, target_sems={5}
    )
    assert picked_sem5 is not None and picked_sem5[0] == 101, picked_sem5

    # 3) In-memory MAI_SLANG_SEED fallback (ВАРКТ) работает даже при пустом subject_aliases
    assert (
        subject_resolution._SLANG_ALIAS_TO_TARGET.get("варкт")
        == "введение в авиационную и ракетно космическую технику"
    )

    class _FallbackConn:
        def execute(self, stmt, params=None):  # noqa: ANN001, ANN201
            sql = str(stmt)
            p = params or {}
            class _R:
                def __init__(self, rows):
                    self._rows = rows
                def first(self):
                    return self._rows[0] if self._rows else None
                def fetchall(self):
                    return self._rows
            if "FROM subject_aliases" in sql:
                return _R([])  # симулируем промах alias в таблице
            if "FROM subjects" in sql and p.get("q_norm") == "введение в авиационную и ракетно космическую технику":
                return _R([(26, "Введение в авиационную и ракетно-космическую технику")])
            if "FROM subjects" in sql and p.get("sid") == 26:
                return _R([("Введение в авиационную и ракетно-космическую технику",)])
            return _R([])

    res = subject_resolution.SubjectResolutionService.resolve_sync(_FallbackConn(), "ВАРКТ", semester=1)
    assert res.subject_id == 26 and res.mode == "exact_alias", res


def test_unmapped_subject_candidates_recording_on_miss() -> None:
    executed_sql: list[str] = []

    class _FakeRes:
        def first(self):
            return None

        def all(self):
            return []

        def scalar(self):
            return None

    class _FakeConn:
        @contextmanager
        def begin_nested(self):
            yield self

        def execute(self, stmt, params=None):  # noqa: ANN001, ARG002
            executed_sql.append(" ".join(str(stmt).split()))
            return _FakeRes()

    res = SubjectResolutionService.resolve_sync(
        _FakeConn(),  # type: ignore[arg-type]
        "Квантовая астробиология двигателей",
        institute_id=1,
        semester=1,
        source_kind="llm",
        sample_material_id=777,
    )
    assert res.subject_id is None
    assert res.mode == "unmapped"
    assert res.candidate_recorded is True
    joined = "\n".join(executed_sql)
    assert "INSERT INTO unmapped_subject_candidates" in joined
    assert "INSERT INTO subjects" not in joined.upper()


def test_admin_subjects_unmapped_map_and_ignore_api() -> None:
    now = datetime.now(timezone.utc)
    cand = SimpleNamespace(
        id=15,
        raw_name="Спецкурс по БПЛА",
        norm_key="спецкурс по бпла",
        source_kind="llm",
        sample_material_id=55,
        occurrences=3,
        suggested_subject_id=7,
        suggested_subject_name="Беспилотные летательные аппараты",
        status="pending",
        created_at=now,
        updated_at=now,
    )
    target_subj = SimpleNamespace(id=7, canonical_name="Беспилотные летательные аппараты")

    class _DummyDb:
        async def rollback(self) -> None:
            return None

    async def _fake_get_db():
        yield _DummyDb()

    old_admin = settings.admin_api_token
    settings.admin_api_token = "m3-admin-test-token-123456"
    app.dependency_overrides[get_db] = _fake_get_db
    try:
        client = TestClient(app)
        headers = {"X-Admin-Token": "m3-admin-test-token-123456"}

        # Без токена -> 401/403
        r_unauth = client.get("/admin/subjects/unmapped")
        assert r_unauth.status_code in (401, 403)

        # GET /admin/subjects/unmapped
        with patch.object(
            subjects_admin_repo,
            "list_unmapped_candidates",
            return_value=(
                [
                    {
                        "id": cand.id,
                        "raw_name": cand.raw_name,
                        "norm_key": cand.norm_key,
                        "source_kind": cand.source_kind,
                        "sample_material_id": cand.sample_material_id,
                        "occurrences": cand.occurrences,
                        "suggested_subject_id": cand.suggested_subject_id,
                        "suggested_subject_name": cand.suggested_subject_name,
                        "status": cand.status,
                        "created_at": cand.created_at,
                        "updated_at": cand.updated_at,
                    }
                ],
                1,
            ),
        ):
            r_list = client.get("/admin/subjects/unmapped?status=pending", headers=headers)
        assert r_list.status_code == 200, r_list.text
        data = r_list.json()
        assert data["total"] == 1 and data["items"][0]["raw_name"] == "Спецкурс по БПЛА"

        # POST /admin/subjects/unmapped/{id}/map
        with (
            patch.object(subjects_admin_repo, "get_unmapped_candidate", return_value=cand),
            patch.object(subjects_admin_repo, "resolve_target_subject", return_value=target_subj),
            patch.object(subjects_admin_repo, "map_unmapped_candidate", return_value=(True, [55])),
            patch("app.services.subjects_admin_service.refresh_missing_applicability_async"),
            patch("app.services.subjects_admin_service.bump_ai_cache_epoch"),
        ):
            r_map = client.post(
                "/admin/subjects/unmapped/15/map",
                json={"subject_id": 7, "add_alias": True, "alias_type": "official_variant"},
                headers=headers,
            )
        assert r_map.status_code == 200, r_map.text
        map_data = r_map.json()
        assert map_data == {
            "ok": True,
            "candidate_id": 15,
            "subject_id": 7,
            "alias_added": True,
            "materials_updated": 1,
        }

        # POST /admin/subjects/unmapped/{id}/ignore
        ignored_cand = SimpleNamespace(**{**cand.__dict__, "status": "ignored"})
        with (
            patch.object(subjects_admin_repo, "get_unmapped_candidate", return_value=cand),
            patch.object(subjects_admin_repo, "ignore_unmapped_candidate", return_value=ignored_cand),
        ):
            r_ign = client.post("/admin/subjects/unmapped/15/ignore", headers=headers)
        assert r_ign.status_code == 200, r_ign.text
        assert r_ign.json() == {"ok": True, "candidate_id": 15, "status": "ignored"}
    finally:
        app.dependency_overrides.pop(get_db, None)
        settings.admin_api_token = old_admin


def test_zero_chunks_invariant_and_notice_codes() -> None:
    from app import worker, worker_helpers, worker_indexing, worker_pipeline
    from app.services import materials_service

    assert "empty_or_unindexable" in public_sanitize.INDEXING_NOTICE_MESSAGES
    assert "ocr_partial_25p" in public_sanitize.INDEXING_NOTICE_MESSAGES
    assert public_sanitize.format_indexing_notice("empty_or_unindexable") is not None
    assert public_sanitize.format_indexing_notice("ocr_partial_25p") is not None
    assert worker_helpers.classify_indexing_notice_code("Документ распознан OCR только на первых 25 страницах.") == "ocr_partial_25p"
    assert worker_helpers.classify_indexing_notice_code("После нарезки не осталось валидных чанков.") == "empty_or_unindexable"

    # Неиндексируемый файл (KIND_OTHER) и 0-chunk не могут остаться approved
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
            created_materials[-1].id = 1234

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
                title="Пустой архив",
                files=[("arch.rar", b"Rar!\x1a\x07\x00" + b"\x00" * 16, "application/x-rar-compressed")],
                moderation_status="approved",
                quarantine_raw=False,
            )

    asyncio.run(_run_create())
    assert created_materials[0].moderation_status == "pending"
    assert created_materials[0].indexing_notice_code == "empty_or_unindexable"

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
        worker_pipeline._process(1235, "raw/arch.rar", reraise_transient=False)
    assert mod_updates == [(1235, "pending")]
    assert status_updates[-1] == (1235, "ready", "empty_or_unindexable")

    mod_updates.clear()
    status_updates.clear()
    meta_stub = {
        "extracted_text": "Мало",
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
        worker_indexing._index_text(1236, "clean/1236.txt", "Мало", approve_moderation=True, file_id=12, file_count=1)
    assert mod_updates == [(1236, "pending")]
    assert status_updates[-1] == (1236, "ready", "empty_or_unindexable")


def test_code_indentation_and_code_chunker() -> None:
    from app.services import extractors
    from app.services.extractors import code_chunker

    # 1) Сохранение отступов и переводов строк в readers + text_quality_guard при KIND_CODE
    py_raw = (
        "import math\x00   \n"
        "CONST = 42  \n"
        "\n"
        "def dijkstra(graph, start):\n"
        "    dist = {start: 0}   \n"
        "    for u in graph:\n"
        "        dist.setdefault(u, math.inf)\n"
        "    return dist\n"
    )
    extracted_py = extractors.extract_plain_text(py_raw.encode("utf-8"), kind=extractors.KIND_CODE)
    assert "\x00" not in extracted_py
    assert "    dist = {start: 0}\n" in extracted_py
    assert "        dist.setdefault(u, math.inf)\n" in extracted_py
    assert "import math\nCONST = 42\n" in extracted_py  # не схлопнуто в \n\n

    cleaned_py = extractors.clean_extracted_text(extracted_py, kind=extractors.KIND_CODE)
    assert cleaned_py == extracted_py
    assert "    dist = {start: 0}\n" in cleaned_py
    assert "        dist.setdefault" in cleaned_py

    # Сравнение с KIND_TXT: обычный текст по-прежнему схлопывает пробелы и переносы
    txt_clean = extractors.clean_extracted_text("Строка   1\n\n\n\nСтрока 2")
    assert "Строка 1\n\nСтрока 2" == txt_clean

    cpp_raw = (
        "#include <vector>\x00\n"
        "int main() {   \n"
        "\tstd::vector<int> v = {1, 2, 3};\n"
        "    return v.size();\n"
        "}\n"
    )
    cleaned_cpp = extractors.clean_extracted_text(
        extractors.extract_code_text(cpp_raw.encode("utf-8")),
        kind=extractors.KIND_CODE,
    )
    assert "\tstd::vector<int> v = {1, 2, 3};\n" in cleaned_cpp
    assert "    return v.size();\n" in cleaned_cpp

    # 2) Python AST-чанкинг (module imports/constants, async def, class)
    py_full = (
        "import heapq\n"
        "INF = 10**9\n"
        "\n"
        "@staticmethod\n"
        "def helper(x):\n"
        "    return x + 1\n"
        "\n"
        "async def fetch_node(idx):\n"
        "    return idx * 2\n"
        "\n"
        "class Graph:\n"
        "    def __init__(self, n):\n"
        "        self.n = n\n"
        "\n"
        "    def shortest(self, s):\n"
        "        return [INF] * self.n\n"
    )
    py_pieces = code_chunker.split_code_with_meta(py_full, filename="dijkstra.py")
    py_syms = [p.symbol_name for p in py_pieces]
    assert py_syms == ["module", "helper", "fetch_node", "Graph"], py_syms
    assert "    return idx * 2" in py_pieces[2].text

    # 3) C++ {} балансировщик (игнорирует фигурные скобки внутри строк/комментариев)
    cpp_full = (
        "#include <vector>\n"
        "// ignore } { in comment\n"
        "const char* BRACES = \"}{}{\";\n\n"
        "struct Edge {\n"
        "    int to;\n"
        "    int w;\n"
        "};\n\n"
        "int dijkstra(int n, const std::vector<Edge>& g) {\n"
        "    if (n <= 0) {\n"
        "        return 0;\n"
        "    }\n"
        "    return n;\n"
        "}\n"
    )
    cpp_pieces = code_chunker.split_code_with_meta(cpp_full, code_language="cpp", filename="main.cpp")
    cpp_syms = [p.symbol_name for p in cpp_pieces]
    assert "module" in cpp_syms and "Edge" in cpp_syms and "dijkstra" in cpp_syms, cpp_syms
    assert any("    if (n <= 0) {\n        return 0;\n    }" in p.text for p in cpp_pieces)

    # 4) Fallback на логические блоки 40-60 строк (overlap=8) для длинного кода без скобок
    long_sql_lines = [f"SELECT col_{i}, val_{i} FROM mai_table_{i};" for i in range(1, 131)]
    sql_pieces = code_chunker.split_code_with_meta("\n".join(long_sql_lines), filename="queries.sql")
    assert len(sql_pieces) >= 3, len(sql_pieces)
    for idx in range(len(sql_pieces) - 1):
        prev_tail = sql_pieces[idx].text.splitlines()[-8:]
        next_head = sql_pieces[idx + 1].text.splitlines()[:8]
        assert prev_tail == next_head, (prev_tail, next_head)

    # 5) Шапка кодового чанка и strip_chunk_header
    hdr = code_chunker.build_code_chunk_header(
        discipline="Алгоритмы и структуры данных",
        lang="C++",
        variant_label="dijkstra.cpp",
        filename="main.cpp",
        symbol_name="dijkstra",
        title="Лабораторная работа №3",
    )
    assert hdr == (
        "[Предмет: Алгоритмы и структуры данных | Язык: C++ | "
        "Файл: dijkstra.cpp | Символ: dijkstra | Документ: Лабораторная работа №3]\n"
    ), hdr
    assert extractors.strip_chunk_header(hdr + "int dijkstra() {}") == "int dijkstra() {}"

    # 6) Регрессии: `]` в title/filename, сохранение 4-пробельного отступа в strip_chunk_header
    hdr_brackets = code_chunker.build_code_chunk_header(
        discipline="Программирование",
        lang="Python",
        variant_label="lab_[1].py",
        symbol_name="MyClass.method",
        title="Работа [2026]",
    )
    stripped_indented = extractors.strip_chunk_header(hdr_brackets + "    def method(self):\n        return 1\n")
    assert stripped_indented == "    def method(self):\n        return 1", repr(stripped_indented)

    # 7) Регрессия: `template <class T>` не должен перебивать имя функции/класса и C++11 R"(...)"
    cpp_tpl = (
        "template <class T>\n"
        "T identity(T x) {\n"
        '    const char* s = R"(say " { not a block } )";\n'
        "    return x;\n"
        "}\n\n"
        "template <typename K, typename V = std::pair<int, int>>\n"
        "class Box {\n"
        "    K key;\n"
        "};\n"
    )
    tpl_pieces = code_chunker.split_code_with_meta(cpp_tpl, code_language="cpp", filename="tpl.hpp")
    tpl_syms = [p.symbol_name for p in tpl_pieces]
    assert tpl_syms == ["identity", "Box"], tpl_syms
    assert any('R"(say " { not a block } )"' in p.text for p in tpl_pieces)

    # 8) Регрессия: 100 длинных строк SQL (~166 симв.) -> <= 30 чанков (без дегенерации step=1)
    long_166 = [
        f"SELECT id_{i:03d}, name_{i:03d}, " + ("col_value_" * 13) + f" FROM mai_long_table_{i:03d};"
        for i in range(100)
    ]
    assert len(long_166[0]) >= 160
    long_sql_pieces = code_chunker.split_code_with_meta("\n".join(long_166), filename="big.sql")
    assert 12 <= len(long_sql_pieces) <= 30, len(long_sql_pieces)


def test_worker_indexing_code_rag_wiring() -> None:
    from app import worker, worker_indexing
    from app.services import extractors

    inserted_rows: list[dict] = []

    class _FakeRes:
        def fetchone(self):
            return None
        def scalar(self):
            return 0

    class _FakeWriter:
        def __init__(self, engine, material_id):  # noqa: ARG002
            pass

        def prepare_material_and_clear_chunks(self, **_kw):
            return (
                "Лабораторная №3: Дейкстра",
                "Алгоритмы и структуры данных",
                "lab",
                "Лабы",
            )

        def insert_chunk_batch(self, rows_params, **_kw):
            inserted_rows.extend(rows_params)

        def count_file_chunks(self, _fid):
            return len(inserted_rows)

        def finalize_moderation_and_applicability(self, **_kw):
            return True

    py_src = (
        "def solve_lab(n):\n"
        "    total = 0\n"
        "    for i in range(n):\n"
        "        total += i\n"
        "    return total\n"
    )
    meta_stub = {
        "extracted_text": py_src,
        "note": None,
        "anonymous": False,
        "approve_moderation": False,
        "file_id": 77,
        "file_count": 1,
        "file_kind": extractors.KIND_CODE,
        "ai_code_language": "python",
        "ai_variant_label": "lab3.py",
        "context": {"filename": "lab3.py", "moderation_status": "approved"},
    }
    with (
        patch.object(worker_indexing, "_prepare_index_metadata", return_value=meta_stub),
        patch.object(worker_indexing, "MaterialIndexWriter", _FakeWriter),
        patch.object(worker_indexing, "_resolve_code_file_meta", return_value=("lab3.py", "lab3.py", "python")),
        patch.object(worker, "get_embeddings", side_effect=lambda batch: [[0.01] * 4 for _ in batch]),
        patch.object(worker, "update_status"),
        patch.object(worker, "bump_ai_cache_epoch_sync"),
    ):
        worker_indexing._index_text(
            501,
            "clean/501/lab3.py",
            py_src,
            file_id=77,
            file_count=1,
            file_kind=extractors.KIND_CODE,
        )

    assert len(inserted_rows) == 1
    row = inserted_rows[0]
    assert row["section_heading"] == "solve_lab"
    assert "[Предмет: Алгоритмы и структуры данных | Язык: Python | Файл: lab3.py | Символ: solve_lab | Документ: Лабораторная №3: Дейкстра]\n" in row["content"]
    assert "    for i in range(n):\n        total += i\n" in row["content"]


CHECKS = [
    ("no_insert_into_subjects_in_schedule_repo", test_no_insert_into_subjects_in_schedule_repo),
    ("slang_groups_and_vark_vs_aerodynamics", test_slang_groups_and_vark_vs_aerodynamics),
    ("unmapped_subject_candidates_recording_on_miss", test_unmapped_subject_candidates_recording_on_miss),
    ("admin_subjects_unmapped_map_and_ignore_api", test_admin_subjects_unmapped_map_and_ignore_api),
    ("zero_chunks_invariant_and_notice_codes", test_zero_chunks_invariant_and_notice_codes),
    ("code_indentation_and_code_chunker", test_code_indentation_and_code_chunker),
    ("worker_indexing_code_rag_wiring", test_worker_indexing_code_rag_wiring),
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
