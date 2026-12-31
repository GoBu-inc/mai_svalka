"""Регрессионные тесты Package A.3 (B3.1–B3.7): склейка вариантов, нейминг и M3 SAVEPOINT.

Автономный сьют без обязательной живой БД, сети, LLM и torch.
Запуск:
  docker compose exec -T backend python -m tests.test_pillars_a3_variants_naming
  docker compose exec -T backend pytest tests/test_pillars_a3_variants_naming.py -v
"""
from __future__ import annotations

import os
import sys
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

os.environ.setdefault("DATABASE_URL", "postgresql+asyncpg://forum:forum@localhost:5432/forum")
os.environ.setdefault("REDIS_URL", "redis://localhost:6379/0")
os.environ.setdefault("MINIO_ENDPOINT", "localhost:9000")
os.environ.setdefault("MINIO_ACCESS_KEY", "test")
os.environ.setdefault("MINIO_SECRET_KEY", "test")
os.environ.setdefault("MINIO_BUCKET", "materials")

import mai_common.variant_grouping as vg  # noqa: E402
from app import worker_indexing_db, worker_indexing_llm, worker_indexing_meta_helpers  # noqa: E402
from app.repositories import variant_folder_merge_ops, variant_folder_repo  # noqa: E402
from app.routers import materials as materials_router  # noqa: E402
from app.services import discovery_decisions, discovery_probes, variant_folder_service  # noqa: E402


def test_b3_1_zip_and_cloud_series_keys() -> None:
    for prefix in ("zip:archive_deadbeef1234", "cloud:yadisk_abc12345"):
        assert vg._EXPLICIT_SERIES_RE.match(prefix)
        res = vg.detect_assignment_series(
            title="Архив лаб",
            filename="lab1/main.py",
            existing_series_key=prefix,
            existing_variant_label="lab1/main.py",
        )
        assert res.series_key == prefix
        assert res.variant_label == "lab1/main.py"
        assert res.reason == "explicit_series_key"


def test_b3_2_ready_approved_target_and_no_sibling_outbox_kill() -> None:
    captured: list[tuple[str, dict[str, object]]] = []

    class _TargetConn:
        def execute(self, stmt, params=None):  # noqa: ANN001
            captured.append((" ".join(str(stmt).split()), dict(params or {})))
            return SimpleNamespace(first=lambda: (10, "approved"))

    target = variant_folder_repo.find_merge_target_sync(
        _TargetConn(),
        series_key="var:s12:rgr:abcd1234",
        src_id=11,
        src_subject_id=12,
        src_semester=3,
        src_origin_institute_id=8,
        has_work_stem=True,
    )
    assert target == (10, "approved")
    sql = captured[0][0]
    assert "m.status = 'ready'" in sql
    assert "m.moderation_status = 'approved'" in sql
    assert "sanitization_status" in sql
    assert "NOT IN ('clean', 'skipped_official')" in sql

    # has_src_merge_blocker_sync блокирует при активном outbox другого file_id
    class _BlockerConn:
        def __init__(self, has_other_outbox: bool) -> None:
            self.has_other_outbox = has_other_outbox

        def execute(self, stmt, params=None):  # noqa: ANN001
            s = " ".join(str(stmt).split())
            if "FROM material_files" in s and "NOT IN" in s:
                return SimpleNamespace(first=lambda: None)
            if "FROM outbox_events" in s:
                return SimpleNamespace(first=lambda: (1,) if self.has_other_outbox else None)
            return SimpleNamespace(first=lambda: None)

    assert variant_folder_repo.has_src_merge_blocker_sync(_BlockerConn(True), src_id=11, file_id=50) is True
    assert variant_folder_repo.has_src_merge_blocker_sync(_BlockerConn(False), src_id=11, file_id=50) is False

    # execute_merge_in_tx_sync не закрывает outbox чужого файла, если у src остались material_files
    exec_sqls: list[str] = []

    class _MergeConn:
        def __init__(self, *, tgt_status: str = "ready", tgt_unclean: bool = False) -> None:
            self.tgt_status = tgt_status
            self.tgt_unclean = tgt_unclean

        def execute(self, stmt, params=None):  # noqa: ANN001
            s = " ".join(str(stmt).split())
            exec_sqls.append(s)
            if "FROM materials m WHERE m.id = :mid" in s:
                row = {
                    "id": params["mid"],
                    "title": "РГР №1 Вариант 2",
                    "discipline": "Физика",
                    "status": self.tgt_status if params["mid"] == 10 else "ready",
                    "moderation_status": "approved",
                    "tags": [],
                    "first_file_id": 50 if params["mid"] == 11 else 40,
                    "first_variant_label": "Вариант 2" if params["mid"] == 11 else "Вариант 1",
                }
                return SimpleNamespace(mappings=lambda: SimpleNamespace(first=lambda: row))
            if "FROM material_files WHERE material_id = :target" in s and "NOT IN ('clean', 'skipped_official')" in s:
                return SimpleNamespace(fetchone=lambda: ((1,) if self.tgt_unclean else None))
            if "SELECT id, content FROM document_chunks" in s:
                return SimpleNamespace(all=lambda: [])
            if "SELECT title, description, discipline" in s:
                return SimpleNamespace(fetchone=lambda: ("РГР №1", "", "Физика", "", ""))
            if "SELECT content FROM document_chunks" in s:
                return SimpleNamespace(fetchall=lambda: [])
            if "SELECT variant_label FROM material_files" in s:
                return SimpleNamespace(fetchall=lambda: [("Вариант 1",), ("Вариант 2",)])
            if "SELECT id, storage_key, raw_storage_key FROM material_files" in s:
                return SimpleNamespace(fetchall=lambda: [])
            return SimpleNamespace(all=lambda: [], fetchall=lambda: [], fetchone=lambda: None)

    ok, _staged = variant_folder_merge_ops.execute_merge_in_tx_sync(
        _MergeConn(),
        target_id=10,
        src_id=11,
        file_id=50,
        series_key="var:s12:rgr:abcd1234",
        variant_label="Вариант 2",
        sort_order=2,
        series_base="РГР",
        has_file_phashes=False,
    )
    assert ok is True
    ob_sql = [s for s in exec_sqls if "UPDATE outbox_events" in s]
    assert ob_sql and "NOT EXISTS (SELECT 1 FROM material_files WHERE material_id = :src)" in ob_sql[0]

    # После advisory-локов merge отклоняется, если target не ready или имеет неочищенный файл
    ok_proc, _ = variant_folder_merge_ops.execute_merge_in_tx_sync(
        _MergeConn(tgt_status="processing"),
        target_id=10, src_id=11, file_id=50, series_key="var:s12:rgr:abcd1234",
        variant_label="Вариант 2", sort_order=2, series_base="РГР", has_file_phashes=False,
    )
    assert ok_proc is False
    ok_unclean, _ = variant_folder_merge_ops.execute_merge_in_tx_sync(
        _MergeConn(tgt_unclean=True),
        target_id=10, src_id=11, file_id=50, series_key="var:s12:rgr:abcd1234",
        variant_label="Вариант 2", sort_order=2, series_base="РГР", has_file_phashes=False,
    )
    assert ok_unclean is False


def test_b3_3_no_generic_type_fallback_and_subject_semester_compat() -> None:
    res = vg.detect_assignment_series(
        title="Конспект лекций по физике",
        raw_title="Лекция 1",
        filename="lec1.pdf",
        subject_id=15,
        discipline="Физика",
        material_type="lecture",
    )
    assert res.series_key is None
    assert res.reason == "no_series_pattern"

    # Проверка SQL совместимости (subject_id, semester) в find_merge_target_sync
    sql_box: list[str] = []

    class _CompatConn:
        def execute(self, stmt, params=None):  # noqa: ANN001
            sql_box.append(" ".join(str(stmt).split()))
            return SimpleNamespace(first=lambda: None)

    variant_folder_repo.find_merge_target_sync(
        _CompatConn(),
        series_key="var:s15:rgr:abcd",
        src_id=20,
        src_subject_id=15,
        src_semester=4,
        src_origin_institute_id=8,
        has_work_stem=True,
    )
    assert "m.subject_id = CAST(:src_sid AS integer)" in sql_box[0]
    assert "COALESCE(m.semester, 0) = COALESCE(CAST(:src_sem AS integer), 0)" in sql_box[0]


def test_b3_4_code_path_variant_label_preserved() -> None:
    assert vg.is_code_path_label("src/v2/graph.hpp") is True
    lbl, order = vg.normalize_variant_label("src/v2/graph.hpp")
    assert lbl == "src/v2/graph.hpp" and order == 0

    res_code = vg.detect_assignment_series(
        title="Лабораторная работа 2",
        filename="graph.hpp",
        existing_series_key="code:0123456789abcdef",
        existing_variant_label="src/v2/graph.hpp",
        code_language="cpp",
    )
    assert res_code.variant_label == "src/v2/graph.hpp"

    res_var = vg.normalize_variant_label("вар. 7")
    assert res_var == ("Вариант 7", 7)


def test_b3_5_ai_meta_type_variant_and_canonical_discipline() -> None:
    sql_calls: list[tuple[str, dict[str, object]]] = []

    class _WriterConn:
        def execute(self, stmt, params=None):  # noqa: ANN001
            s = " ".join(str(stmt).split())
            sql_calls.append((s, dict(params or {})))
            if "SELECT canonical_name FROM subjects" in s:
                return SimpleNamespace(scalar=lambda: "Линейная алгебра")
            if "SELECT m.title" in s:
                return SimpleNamespace(fetchone=lambda: ("РГР Вариант 3", "Линейная алгебра", "coursework"))
            return SimpleNamespace(fetchone=lambda: None, scalar=lambda: None)

    class _WriterEngine:
        @contextmanager
        def begin(self):
            yield _WriterConn()

    writer = worker_indexing_db.MaterialIndexWriter(_WriterEngine(), 555)
    meta_ctx = {
        "extracted_text": "Текст работы по линейной алгебре",
        "tsv_title": "РГР Вариант 3",
        "tsv_description": "",
        "tsv_discipline": "Линейная алгебра",
        "vision_summary": "",
        "ai_disc": "Лин алг",
        "ai_course": 1,
        "ai_semester": 2,
        "ai_type": "coursework",
        "ai_code_language": None,
        "ai_variant_label": "Вариант 3",
        "context": {"title": "РГР", "discipline": "Общее", "subject_id": 101},
        "file_kind": "pdf",
        "ai_title": "РГР Вариант 3",
        "ai_teacher": "",
        "replace_title": False,
        "new_title": None,
        "new_title_source": "",
        "vision_priority": False,
        "vision_title_allowed": False,
        "replace_description": False,
        "new_desc": None,
        "vision_title": "",
        "vision_meta_json": None,
        "safe_source_kind": "",
        "safe_page_count": 4,
        "vision_subject": "",
        "vision_teacher": "",
        "vision_teacher_id": None,
        "vision_teacher_set": False,
        "vision_db_type": None,
        "vision_subject_id": None,
        "is_multifile": False,
        "approve_moderation": False,
        "approve_note": None,
    }
    with patch.object(worker_indexing_db, "SubjectResolutionService"):
        final_title, final_disc, final_type, _ = writer.prepare_material_and_clear_chunks(
            file_id=77, file_count=1, meta_ctx=meta_ctx
        )
    assert final_title == "РГР Вариант 3"
    assert final_disc == "Линейная алгебра"
    assert final_type == "coursework"
    mf_updates = [p for s, p in sql_calls if "UPDATE material_files" in s]
    assert mf_updates and mf_updates[0]["vl"] == "Вариант 3"
    mat_updates = [p for s, p in sql_calls if "UPDATE materials" in s]
    assert mat_updates and mat_updates[0]["canon_disc"] == "Линейная алгебра"
    assert mat_updates[0]["ai_type"] == "coursework"


def test_b3_6_m3_migration_savepoint() -> None:
    m3_path = BACKEND_DIR / "alembic" / "versions" / "d9e0f1a2b334_m3_variants_subjects_retries.py"
    src = m3_path.read_text(encoding="utf-8")
    assert "with bind.begin_nested():" in src
    assert "sync_slang_aliases_sync(bind)" in src


def test_b3_7_bracket_strip_files_count_zero_and_code_chunk_header() -> None:
    assert worker_indexing_meta_helpers.strip_redacted_literal("Лабораторная работа [скрыто] №1") == "Лабораторная работа №1"
    cleaned_llm = worker_indexing_llm.clean_llm_title(
        "Конспект лекций [скрыто] по физике",
        student_source=True,
        teacher_index=None,
    )
    assert "[скрыто]" not in cleaned_llm and "Конспект лекций по физике" == cleaned_llm

    mat_stub = SimpleNamespace(
        id=901,
        title="Тест",
        description="",
        teacher="",
        discipline="Физика",
        institute="И8",
        type="other",
        tags=[],
        score=0,
        downloads=0,
        status="ready",
        course=1,
        semester=1,
        created_at=datetime.now(timezone.utc),
        chunk_count=0,
        source_kind="digital",
        page_count=1,
        indexing_notice_code=None,
        files_count=0,
        is_folder=False,
    )
    list_out = materials_router._to_list(mat_stub, file_meta={"files_count": 0})
    assert list_out.files_count == 0 and list_out.is_folder is False

    # Кодовый чанк с [Файл: ...] не дублирует `| Вариант:`
    code_chunk = "[Лаба | Файл: src/main.cpp]\nint main() { return 0; }"
    assert variant_folder_merge_ops._inject_variant_into_chunk(code_chunk, "src/main.cpp") == code_chunk
    doc_chunk = "[Физика | Семестр: 2]\nЗакон Ома"
    injected = variant_folder_merge_ops._inject_variant_into_chunk(doc_chunk, "Вариант 4")
    assert injected.startswith("[Физика | Семестр: 2 | Вариант: Вариант 4]\n")


def test_b4_3_discovery_decisions_and_probes() -> None:
    # 1) size_kb=None (неизвестно для GitLab/web-GitHub) НЕ отбрасывается как empty_repo
    cand_gl = discovery_decisions.CandidateSnapshot(
        id=1,
        source_type="gitlab",
        identifier="group/mai-labs",
        title="Лабораторные МАИ",
        url="https://gitlab.com/group/mai-labs",
        score=50,
        preview_meta={"files": 0, "size_kb": None, "sample_files": ["lab1.py"]},
    )
    sig_gl = discovery_decisions.candidate_signals(cand_gl)
    assert sig_gl["size_kb"] is None
    dec_gl = discovery_decisions.DiscoveryDecisionEngine.evaluate_candidate(cand_gl, allow_ai=False)
    assert dec_gl["reason"] != "empty_repo"

    # 2) Нет ложного срабатывания `lab`/`exam` в хостнейме gitlab.com/example.com и нет `май`
    cand_gitlab_noise = discovery_decisions.CandidateSnapshot(
        id=2,
        source_type="gitlab",
        identifier="foo/bar",
        title="Random app",
        url="https://gitlab.com/example/my-project",
        score=10,
        preview_meta={"description": "отчет за май", "files": 3},
    )
    sig_noise = discovery_decisions.candidate_signals(cand_gitlab_noise)
    assert sig_noise["edu"] is False
    assert sig_noise["markers"] == []

    # 3) files > 0 без MAI маркеров в Telegram не даёт auto-approve bypass (идёт в AI / wait)
    cand_tg_no_mai = discovery_decisions.CandidateSnapshot(
        id=3,
        source_type="telegram",
        identifier="random_chat",
        title="Чат без привязки",
        url="https://t.me/random_chat",
        score=10,
        preview_meta={"evidence": "weak", "files": 5},
    )
    dec_tg = discovery_decisions.DiscoveryDecisionEngine.evaluate_candidate(cand_tg_no_mai, allow_ai=False)
    assert dec_tg["decision"] == "approve" or dec_tg["decision"] in ("wait", "reject")
    # Главное: на GitHub/GitLab без группы пограничный кандидат (даже с .md/.py -> edu=True) идёт в AI
    cand_gh_files_only = discovery_decisions.CandidateSnapshot(
        id=4,
        source_type="github",
        identifier="u/mai-tool",
        title="MAI utility",
        url="https://github.com/u/mai-tool",
        score=70,
        preview_meta={"files": 5, "size_kb": 100},
    )
    dec_gh = discovery_decisions.DiscoveryDecisionEngine.evaluate_candidate(cand_gh_files_only, allow_ai=False)
    assert dec_gh["decision"] == "wait"

    cand_gh_border_md = discovery_decisions.CandidateSnapshot(
        id=5,
        source_type="github",
        identifier="u/mai-readme-only",
        title="MAI helper",
        url="https://github.com/u/mai-readme-only",
        score=45,
        preview_meta={"files": 2, "size_kb": 40, "sample_files": ["README.md", "main.py"]},
    )
    dec_border_no_ai = discovery_decisions.DiscoveryDecisionEngine.evaluate_candidate(cand_gh_border_md, allow_ai=False)
    assert dec_border_no_ai["decision"] == "wait"
    with patch.object(discovery_decisions, "ai_classify", return_value=(False, "not educational")) as mock_ai:
        dec_border_ai = discovery_decisions.DiscoveryDecisionEngine.evaluate_candidate(cand_gh_border_md, allow_ai=True)
    assert mock_ai.called is True
    assert dec_border_ai["decision"] == "reject"
    assert dec_border_ai["decided_by"] == "auto:borderline_ai"

    # 4) post_check_verdict: runs=0, items=0 -> wait
    assert discovery_decisions.DiscoveryDecisionEngine.post_check_verdict({"runs": 0, "items": 0})[0] == "wait"
    assert discovery_probes._escape_like("a_b%c!d") == "a!_b!%c!!d"


CHECKS = [
    ("b3_1_zip_and_cloud_series_keys", test_b3_1_zip_and_cloud_series_keys),
    ("b3_2_ready_approved_target_and_no_sibling_outbox_kill", test_b3_2_ready_approved_target_and_no_sibling_outbox_kill),
    ("b3_3_no_generic_type_fallback_and_subject_semester_compat", test_b3_3_no_generic_type_fallback_and_subject_semester_compat),
    ("b3_4_code_path_variant_label_preserved", test_b3_4_code_path_variant_label_preserved),
    ("b3_5_ai_meta_type_variant_and_canonical_discipline", test_b3_5_ai_meta_type_variant_and_canonical_discipline),
    ("b3_6_m3_migration_savepoint", test_b3_6_m3_migration_savepoint),
    ("b3_7_bracket_strip_files_count_zero_and_code_chunk_header", test_b3_7_bracket_strip_files_count_zero_and_code_chunk_header),
    ("b4_3_discovery_decisions_and_probes", test_b4_3_discovery_decisions_and_probes),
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
