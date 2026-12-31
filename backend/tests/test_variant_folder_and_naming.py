"""Тесты Milestone 3C / §3.4: склейка вариантов в папки, дедуп, downloads, нейминг и схемы API.

Автономный сьют (работает без сети и без torch):
  docker compose exec -T backend python -m tests.test_variant_folder_and_naming
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import threading
import types
import uuid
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

from mai_common import title_quality, variant_grouping  # noqa: E402
from app import schemas, worker, worker_indexing_llm, worker_pipeline  # noqa: E402
from app.config import settings  # noqa: E402
from app.routers import materials as materials_router, search as search_router  # noqa: E402
from app.services import downloads, ugc_dedup, variant_folder_service, vision  # noqa: E402


def test_variant_grouping_series_and_anchor() -> None:
    # 1) Без subject_id / подтверждённой пары discipline+type авто-склейка запрещена
    unmapped = variant_grouping.detect_assignment_series(
        title="Деталь Е, Вариант 7",
        subject_id=None,
        discipline="",
        material_type="other",
    )
    assert unmapped.series_key is None
    assert unmapped.variant_label == "Вариант 7"
    assert unmapped.sort_order == 7

    # 2) С subject_id Деталь Е Вариант 4 и Вариант 7 дают один series_key и разные variant_label
    g4 = variant_grouping.detect_assignment_series(
        title="Инженерная графика: Деталь Е, Вариант 4",
        subject_id=59,
        material_type="homework",
    )
    g7 = variant_grouping.detect_assignment_series(
        title="Деталь Е — вариант №7",
        subject_id=59,
        material_type="homework",
    )
    assert g4.series_key is not None and g4.series_key == g7.series_key
    assert g4.variant_label == "Вариант 4" and g4.sort_order == 4
    assert g7.variant_label == "Вариант 7" and g7.sort_order == 7

    # 3) Деталь Е и Деталь И без номера варианта объединяются в серию Деталь с разными буквами
    g_e = variant_grouping.detect_assignment_series(
        title="Чертеж: Деталь Е", subject_id=59, material_type="homework"
    )
    g_i = variant_grouping.detect_assignment_series(
        title="Чертеж: Деталь И", subject_id=59, material_type="homework"
    )
    assert g_e.series_key == g_i.series_key and g_e.series_key is not None
    assert g_e.variant_label == "Деталь Е"
    assert g_i.variant_label == "Деталь И"
    assert g_e.sort_order < g_i.sort_order

    # 4) Эпюр 1/2/3, РГР №2, Типовой расчёт №3
    ep2 = variant_grouping.detect_assignment_series(
        title="Начертательная геометрия: Эпюр 2",
        discipline="Начертательная геометрия",
        material_type="homework",
    )
    ep3 = variant_grouping.detect_assignment_series(
        title="Эпюр №3 (задание)",
        discipline="Начертательная геометрия",
        material_type="homework",
    )
    assert ep2.series_key is not None and ep2.series_key == ep3.series_key
    assert ep2.variant_label == "Эпюр 2" and ep2.sort_order == 2
    assert ep3.variant_label == "Эпюр 3" and ep3.sort_order == 3

    rgr = variant_grouping.detect_assignment_series(
        title="РГР №2, Вариант 11", subject_id=12, material_type="test"
    )
    tr = variant_grouping.detect_assignment_series(
        title="Типовой расчёт №3 — Вариант 5", subject_id=12, material_type="test"
    )
    assert rgr.series_key is not None and rgr.variant_label == "Вариант 11"
    assert tr.series_key is not None and tr.variant_label == "Вариант 5"

    # 5) Папка кода code:{sha256_prefix16} сохраняется даже при subject_id=None
    code_sk = variant_grouping.build_code_series_key("owner/mai-oop", "lab3")
    assert code_sk.startswith("code:") and len(code_sk) == 21
    gc = variant_grouping.detect_assignment_series(
        title="Алгоритм Дейкстры",
        filename="main.cpp",
        existing_series_key=code_sk,
        code_language="cpp",
    )
    assert gc.series_key == code_sk
    assert gc.variant_label == "main.cpp"


def test_variant_folder_merge_locks_and_moderation_guards() -> None:
    sql_log: list[str] = []
    base_st = {
        "description": "Чертёж детали Е", "discipline": "Инженерная графика", "type": "homework",
        "subject_id": 59, "course": 1, "semester": 1, "vision_summary": None,
        "series_key": None, "is_folder": False, "files_count": 1,
        "first_variant_label": None, "first_code_language": None, "first_sanitization_status": "clean",
    }
    states: dict[int, dict] = {
        10: {
            **base_st, "id": 10, "title": "Инженерная графика: Деталь Е",
            "raw_title": "Деталь Е вар 4", "tags": ["scraper", "anonymous-source"],
            "moderation_status": "approved", "content_text": "Текст 4",
            "first_file_id": 1001, "first_filename": "detal_e_v4.pdf",
        },
        20: {
            **base_st, "id": 20, "title": "Инженерная графика: Деталь Е, Вариант 7",
            "raw_title": "Деталь Е вар 7", "tags": ["scraper", "auto-collected"],
            "moderation_status": "approved", "content_text": "Текст 7",
            "first_file_id": 2001, "first_filename": "detal_e_v7.pdf",
        },
    }
    target_row_override: list[tuple[int, str] | None] = [None]

    class _FakeRes:
        def __init__(self, *, first=None, all_rows=None, mapping_first=None):
            self._first, self._all, self._mf = first, all_rows or [], mapping_first
        def first(self): return self._first
        def fetchone(self): return self._first
        def fetchall(self): return self._all
        def all(self): return self._all
        def mappings(self): return SimpleNamespace(first=lambda: self._mf)

    class _FakeConn:
        def execute(self, stmt, params=None):  # noqa: ANN001
            sql = " ".join(str(stmt).split())
            p = dict(params or {})
            sql_log.append(f"{sql} :: {p}")
            if "FROM materials m WHERE m.id = :mid" in sql:
                return _FakeRes(mapping_first=states.get(int(p["mid"])))
            if "WHERE series_key = :sk AND id != :src_id" in sql:
                if target_row_override[0] is not None:
                    return _FakeRes(first=target_row_override[0])
                for mid, st in sorted(states.items()):
                    if mid != int(p["src_id"]) and st.get("series_key") == p["sk"]:
                        return _FakeRes(first=(mid, st["moderation_status"]))
                return _FakeRes(first=None)
            if "UPDATE materials SET series_key =" in sql:
                st = states[int(p["mid"])]
                st["series_key"] = st["series_key"] or p["sk"]
                return _FakeRes()
            if "SELECT id, content FROM document_chunks WHERE material_id = :src" in sql:
                return _FakeRes(all_rows=[(501, "[Предмет: Инженерная графика]\nЧертёж Е вариант 7")])
            if "SELECT title, description, discipline, vision_summary, content_text FROM materials" in sql:
                st = states[int(p["id"])]
                return _FakeRes(first=(st["title"], st["description"], st["discipline"], None, st["content_text"]))
            if "SELECT content FROM document_chunks WHERE material_id = :id" in sql:
                return _FakeRes(all_rows=[("Чертёж Е вариант 4",), ("Чертёж Е вариант 7",)])
            if "SELECT id, storage_key, raw_storage_key FROM material_files" in sql:
                return _FakeRes(all_rows=[(2001, "clean/2001.pdf", "quarantine-raw/2001.pdf")])
            if "DELETE FROM materials WHERE id = :src" in sql:
                states.pop(int(p["src"]), None)
                return _FakeRes()
            return _FakeRes()

    class _FakeEngine:
        @contextmanager
        def begin(self):
            yield _FakeConn()

    refresh_calls: list[int] = []
    bump_calls: list[bool] = []
    eng = _FakeEngine()

    with patch("app.services.variant_folder_service.drain_outbox_sync_best_effort"):
        # Первый файл создаёт серию на id=10
        res1 = variant_folder_service.merge_or_assign_variant_folder_sync(
            eng,
            10,
            refresh_fn=lambda _c, mid, **_k: refresh_calls.append(mid),
            bump_cache_fn=lambda: bump_calls.append(True),
        )
        assert res1 == 10 and states[10]["series_key"] is not None

        # Запрет смешивания pending в approved
        states[20]["moderation_status"] = "pending"
        sql_log.clear()
        res_pending = variant_folder_service.merge_or_assign_variant_folder_sync(
            eng,
            20,
            refresh_fn=lambda _c, mid, **_k: refresh_calls.append(mid),
            bump_cache_fn=lambda: bump_calls.append(True),
        )
        assert res_pending == 20
        assert not any("DELETE FROM materials" in s for s in sql_log)

        # Запрет смешивания rejected
        states[20]["moderation_status"] = "approved"
        target_row_override[0] = (10, "rejected")
        sql_log.clear()
        res_rej = variant_folder_service.merge_or_assign_variant_folder_sync(
            eng,
            20,
            refresh_fn=lambda _c, mid, **_k: refresh_calls.append(mid),
            bump_cache_fn=lambda: bump_calls.append(True),
        )
        assert res_rej == 20
        assert not any("DELETE FROM materials" in s for s in sql_log)
        target_row_override[0] = None

        # Слияние approved 20 -> approved 10
        sql_log.clear()
        res_merged = variant_folder_service.merge_or_assign_variant_folder_sync(
            eng,
            20,
            refresh_fn=lambda _c, mid, **_k: refresh_calls.append(mid),
            bump_cache_fn=lambda: bump_calls.append(True),
        )
    assert res_merged == 10
    assert 20 not in states
    assert refresh_calls == [10]
    assert bump_calls == [True]

    # Проверяем строгий порядок блокировок: hashtext(series_key) -> lock(10) -> lock(20)
    lock_entries = [s for s in sql_log if "pg_advisory_xact_lock" in s]
    assert len(lock_entries) >= 3
    assert "hashtext(:sk)" in lock_entries[0]
    assert "{'lid': 10}" in lock_entries[1]
    assert "{'lid': 20}" in lock_entries[2]

    # Проверяем ключевые SQL-шаги: md5 dedup чанков, Вариант в шапке, PK-конфликты, outbox
    joined_sql = "\n".join(sql_log)
    for required_fragment in (
        "Вариант: Вариант 7",
        "md5(content) IN",
        "INSERT INTO material_phashes",
        "ON CONFLICT (material_id) DO NOTHING",
        "INSERT INTO votes",
        "INSERT INTO anon_favorites",
        "UPDATE scraped_items_queue SET material_id = :target",
        "UPDATE user_reports SET material_id = :target",
        "UPDATE outbox_events SET status = 'done'",
        "INSERT INTO outbox_events",
        "DELETE FROM materials WHERE id = :src",
    ):
        assert required_fragment in joined_sql, f"Отсутствует SQL-шаг: {required_fragment}"


def test_worker_pipeline_skips_src_cleanup_after_merge() -> None:
    status_calls: list[tuple] = []
    cleanup_calls: list[tuple] = []

    with (
        patch.object(worker, "_download", return_value=b"text content for lab"),
        patch.object(worker, "_resolve_file_record", return_value={"id": 501, "storage_key": "clean/501.txt", "sanitization_status": "skipped_official"}),
        patch.object(worker, "_resolve_file_info", return_value=(501, 1)),
        patch.object(worker, "_material_context", return_value={"title": "Деталь Е, Вариант 7", "moderation_status": "approved", "uploader_kind": "scraper"}),
        patch.object(worker, "_material_tags", return_value=["scraper"]),
        patch.object(worker, "update_status", side_effect=lambda *a, **k: status_calls.append(a)),
        patch.object(worker, "_index_text"),
        patch.object(worker_pipeline, "process_variant_folder_after_index", return_value=10),
        patch.object(worker_pipeline, "finalize_terminal_raw_cleanup", side_effect=lambda *a, **k: cleanup_calls.append(a)),
    ):
        worker_pipeline._process(20, "clean/501.txt", reraise_transient=False)

    # Только начальный update_status(20, "processing"), но НЕ терминальный update_status(20, "ready") и НЕ raw cleanup
    assert status_calls == [(20, "processing")], status_calls
    assert cleanup_calls == [], cleanup_calls


def test_ugc_dedup_tightens_threshold_for_different_variants() -> None:
    # Base hash = 0, candidate has 4 differing bits (0x0f -> hamming distance 4).
    # При одном series_key и РАЗНЫХ variant_label (Вариант 4 vs Вариант 7) порог <= 2 -> не дубль!
    cand_hex = f"{0x0F:016x}"

    class _FakeDb:
        def __init__(self, rows):
            self._rows = rows

        async def execute(self, stmt, params=None):  # noqa: ANN001, ARG002
            return SimpleNamespace(all=lambda: list(self._rows))

    async def _run():
        # Разные варианты одной серии, Hamming=4 -> НЕ дубль
        res_diff = await ugc_dedup.find_phash_duplicate(
            _FakeDb([(10, cand_hex, "var:s59:detail:abc", ["Вариант 4"])]),
            0,
            max_distance=6,
            series_key="var:s59:detail:abc",
            variant_label="Вариант 7",
        )
        assert res_diff is None

        # Тот же вариант, Hamming=4 -> дубль!
        res_same = await ugc_dedup.find_phash_duplicate(
            _FakeDb([(10, cand_hex, "var:s59:detail:abc", ["Вариант 7"])]),
            0,
            max_distance=6,
            series_key="var:s59:detail:abc",
            variant_label="Вариант 7",
        )
        assert res_same == 10

        # Разные варианты, но Hamming=2 (<= 2) -> всё равно дубль!
        res_close = await ugc_dedup.find_phash_duplicate(
            _FakeDb([(10, f"{0x03:016x}", "var:s59:detail:abc", ["Вариант 4"])]),
            0,
            max_distance=6,
            series_key="var:s59:detail:abc",
            variant_label="Вариант 7",
        )
        assert res_close == 10

    asyncio.run(_run())


def test_downloads_variant_filename_and_code_extensions() -> None:
    mat = SimpleNamespace(
        id=42,
        title="Инженерная графика: Деталь Е",
        discipline="Инженерная графика",
        type="homework",
        tags=["scraper", "anonymous-source"],
    )
    f_pdf = SimpleNamespace(
        id=1,
        filename="secret_student_name.pdf",
        original_ext="pdf",
        mime_type="application/pdf",
        variant_label="Вариант 7",
    )
    dl_name, ext = downloads.build_public_download_filename(mat, f_pdf)
    assert ext == "pdf"
    assert "Вариант 7" in dl_name and dl_name.endswith(".pdf"), dl_name
    assert "secret_student_name" not in dl_name

    # Проверка сохранения расширений .hpp, .h, .hh, .tsx, .jsx при совпадающем MIME-семействе
    cases = [
        ("graph.hpp", "hpp", "text/x-c++", "hpp"),
        ("graph.h", "h", "text/x-c", "h"),
        ("graph.hh", "hh", "text/x-c++", "hh"),
        ("App.tsx", "tsx", "text/typescript", "tsx"),
        ("Widget.jsx", "jsx", "text/javascript", "jsx"),
    ]
    for fname, orig_ext, mime, expected in cases:
        rec = SimpleNamespace(filename=fname, original_ext=orig_ext, mime_type=mime)
        assert downloads._resolve_ext(rec) == expected, (fname, mime, downloads._resolve_ext(rec))


def test_naming_nfkc_llm_cache_and_vision_tokens() -> None:
    # 1) NFKC + \u0138 -> к + сохранение №
    norm = title_quality.normalize_homoglyphs_and_nfkc("Э\u0138заменационные билеты №2 по физи\u0138е")
    assert "Экзаменационные" in norm and "№2" in norm and "физике" in norm, norm

    # 2) Отбраковка оглавлений/методических фраз/обрывков после точки/ГОСТ-обрывков
    for bad in (
        "Введение в механику ……..26",
        "Отчёт должен содержать следующие разделы",
        "Размер для справок инв. № подл.",
        "Механика твёрдого тела. и характер движения",
    ):
        assert title_quality.is_garbage_or_broken_title(bad) is True, bad

    # 3) Vision tokens >= 800 и repair обрезанного JSON
    assert int(settings.vision_max_output_tokens) >= 800
    repaired = vision.parse_vision_json(
        '{"is_educational": true, "title": "Эпюр 2: пересечение плоскостей", '
        '"summary": "Построение линии пересечения треугольников'
    )
    assert repaired["is_educational"] is True
    assert "Эпюр 2" in repaired["title"]

    # 4) 1-вызовный LLM + кэш llm_meta:v1
    calls: list[str] = []
    mem_cache: dict[str, str] = {}

    class _CacheRedis:
        def get(self, k):
            return mem_cache.get(k)

        def set(self, k, v, ex=None):  # noqa: ARG002
            mem_cache[k] = v

    def _fake_extract(text, **kwargs):  # noqa: ARG001
        calls.append(text[:20])
        return {
            "title": "Лабораторная работа №1: Деревья поиска",
            "description": "Реализация AVL-дерева на C++.",
            "discipline": "Алгоритмы и структуры данных",
            "material_type": "lab",
            "code_language": "cpp",
        }

    with (
        patch.object(worker_indexing_llm.settings, "redis_cache_url", "redis://localhost:6380/0"),
        patch.object(worker_indexing_llm, "get_sync_cache_redis", return_value=_CacheRedis()),
    ):
        m1, used1 = worker_indexing_llm.synthesize_metadata_with_cache(
            extracted_text="int main() { return 0; }",
            kind="code",
            skip_metadata_llm=False,
            vision_meta=None,
            provider="deepseek",
            extract_fn=_fake_extract,
        )
        m2, used2 = worker_indexing_llm.synthesize_metadata_with_cache(
            extracted_text="int main() { return 0; }",
            kind="code",
            skip_metadata_llm=False,
            vision_meta=None,
            provider="deepseek",
            extract_fn=_fake_extract,
        )
    assert used1 is True and used2 is True and len(calls) == 1
    assert m1 == m2 and m1["code_language"] == "cpp"


def test_list_file_meta_and_api_schemas() -> None:
    now = datetime.now(timezone.utc)
    f_base = {
        "mime_type": "text/x-c++", "sanitization_status": "skipped_official",
        "preview_status": "none", "preview_pages": 0, "telegram_file_id": None, "code_language": "cpp",
    }
    f1 = SimpleNamespace(**f_base, id=11, filename="main.cpp", size=1200, storage_key="clean/11.cpp", variant_label="main.cpp", sort_order=1)
    f2 = SimpleNamespace(**f_base, id=12, filename="graph.hpp", size=600, storage_key="clean/12.hpp", variant_label="graph.hpp", sort_order=0)
    mat = SimpleNamespace(
        id=100, title="Лабораторная работа №3: Дейкстра", description="Реализация на C++",
        discipline="АиСД", institute="Институт №8", course=2, semester=3, teacher="", type="lab",
        tags=["scraper"], score=5, views=10, downloads=3, created_at=now, updated_at=now,
        institute_id=8, subject_id=10, teacher_id=None, status="ready", source_kind="digital",
        page_count=None, title_source="llm", vision_summary=None, chunk_count=4,
        indexing_notice_code=None, source_url="https://github.com/test/repo",
        is_folder=True, files_count=2, files=[f1, f2],
    )
    out = materials_router._to_out(mat)  # type: ignore[arg-type]
    assert len(out.files) == 2
    assert out.files[0].variant_label == "graph.hpp" and out.files[0].ext == "hpp"
    assert out.files[0].sort_order == 0 and out.files[0].code_language == "cpp"
    assert out.files[1].variant_label == "main.cpp"

    mat_no_files = SimpleNamespace(**{k: v for k, v in mat.__dict__.items() if k != "files"})
    list_out = materials_router._to_list(
        mat_no_files,  # type: ignore[arg-type]
        file_meta={"files_count": 2, "primary_ext": "hpp", "code_language": "cpp", "format_badges": ["HPP", "CPP"]},
    )
    assert isinstance(list_out, schemas.MaterialListOut)
    assert list_out.files_count == 2 and list_out.is_folder is True
    assert list_out.primary_ext == "hpp" and list_out.code_language == "cpp"
    assert list_out.semester == 3 and list_out.format_badges == ["HPP", "CPP"]


def test_live_db_variant_folder_merge_and_api() -> None:
    if os.getenv("SKIP_LIVE_DB") == "1":
        print("  SKIP live_db_variant_folder_merge_and_api: SKIP_LIVE_DB=1")
        return
    from fastapi.testclient import TestClient
    from sqlalchemy import text
    from app.main import app
    from app.worker_helpers import _db_engine

    engine = _db_engine()
    uid = uuid.uuid4().hex[:10]
    sk = f"var:test_{uid}"
    token_hash = f"test_vf_{uid}".ljust(64, "0")[:64]
    created_mids: list[int] = []
    outbox_ids: list[int] = []
    try:
        with engine.begin() as conn:
            sid = conn.execute(text("SELECT id FROM subjects WHERE id <> 24 ORDER BY id LIMIT 1")).scalar()
            assert sid is not None
            conn.execute(text("INSERT INTO anonymous_users (token_hash, reputation, is_banned) VALUES (:th, 0, false) ON CONFLICT DO NOTHING"), {"th": token_hash})
            for idx, (lbl, s_ord) in enumerate((("Вариант 7", 7), ("Вариант 4", 4))):
                mid = int(conn.execute(
                    text(
                        "INSERT INTO materials (title, description, discipline, institute, teacher, type, tags, subject_id, "
                        "status, views, downloads, score, moderation_status, series_key, is_folder, files_count, chunk_count, title_source) "
                        "VALUES (:t, 'Тест слияния вариантов', 'Инженерная графика', '', '', 'homework', :tags, :sid, "
                        "'ready', 0, 0, 1, 'approved', :sk, false, 1, 2, 'llm') RETURNING id"
                    ),
                    {"t": f"Деталь Е, {lbl} [{uid}]", "tags": ["scraper", f"t_{idx}_{uid}"], "sid": int(sid), "sk": sk},
                ).scalar_one())
                created_mids.append(mid)
                fid = int(conn.execute(
                    text(
                        "INSERT INTO material_files (material_id, filename, storage_key, size, mime_type, "
                        "file_hash, original_ext, sanitization_status, variant_label, sort_order) "
                        "VALUES (:mid, :fn, :skey, 123, 'application/pdf', :fh, 'pdf', 'clean', :vl, :so) RETURNING id"
                    ),
                    {
                        "mid": mid, "fn": f"detal_{s_ord}_{uid}.pdf", "skey": f"clean/test_{uid}_{s_ord}.pdf",
                        "fh": f"{uid}{idx}".ljust(64, "a")[:64], "vl": lbl, "so": s_ord,
                    },
                ).scalar_one())
                for c_idx, txt in enumerate((
                    f"[Предмет: Инженерная графика | Вариант: Вариант 4 | Вариант: Вариант 7]\nДубль {uid}",
                    f"[Предмет: Инженерная графика | Вариант: {lbl}]\nУникальный {lbl} {uid}",
                )):
                    conn.execute(
                        text(
                            "INSERT INTO document_chunks (material_id, file_id, chunk_index, content, search_tsv) "
                            "VALUES (:mid, :fid, :ci, :cnt, to_tsvector('russian', :cnt))"
                        ),
                        {"mid": mid, "fid": fid, "ci": c_idx, "cnt": txt},
                    )
                conn.execute(
                    text("INSERT INTO material_phashes (material_id, phash, b0,b1,b2,b3,b4,b5,b6) VALUES (:mid, :ph, 1,2,3,4,5,6,7)"),
                    {"mid": mid, "ph": f"{mid:016x}"},
                )
                conn.execute(
                    text("INSERT INTO votes (token_hash, material_id, value) VALUES (:th, :mid, 1)"),
                    {"th": token_hash, "mid": mid},
                )
                ob_id = int(conn.execute(
                    text(
                        "INSERT INTO outbox_events (event_type, payload, dedup_key, status, locked_by, claimed_at) "
                        "VALUES ('index_material', CAST(:pl AS jsonb), :dk, 'claimed', 'w-test', now()) RETURNING id"
                    ),
                    {"pl": json.dumps({"material_id": mid, "storage_key": f"clean/test_{uid}_{s_ord}.pdf", "queue": "high"}), "dk": f"index:{mid}:test_{uid}"},
                ).scalar_one())
                outbox_ids.append(ob_id)

        m1_id, m2_id = created_mids
        barrier = threading.Barrier(2)
        results: list[int] = []
        errs: list[BaseException] = []

        def _worker(mid: int) -> None:
            try:
                barrier.wait(timeout=5)
                with patch("app.services.variant_folder_service.drain_outbox_sync_best_effort"):
                    results.append(variant_folder_service.merge_or_assign_variant_folder_sync(engine, mid))
            except BaseException as exc:  # noqa: BLE001
                errs.append(exc)

        t1 = threading.Thread(target=_worker, args=(m1_id,))
        t2 = threading.Thread(target=_worker, args=(m2_id,))
        t1.start(); t2.start(); t1.join(timeout=15); t2.join(timeout=15)
        assert not errs, errs
        assert len(results) == 2 and len(set(results)) == 1, results
        target_id = results[0]
        src_id = m2_id if target_id == m1_id else m1_id

        with engine.begin() as conn:
            assert conn.execute(text("SELECT id FROM materials WHERE id = :id"), {"id": src_id}).fetchone() is None
            tgt_row = conn.execute(
                text("SELECT is_folder, files_count, chunk_count FROM materials WHERE id = :id"),
                {"id": target_id},
            ).fetchone()
            assert tgt_row is not None and bool(tgt_row[0]) is True and int(tgt_row[1]) == 2 and int(tgt_row[2]) == 3, tgt_row
            src_ob = conn.execute(
                text("SELECT status, claimed_at, locked_by FROM outbox_events WHERE id = ANY(:oids) AND payload->>'material_id' = :s"),
                {"oids": outbox_ids, "s": str(src_id)},
            ).fetchone()
            assert src_ob is not None and src_ob[0] == "done" and src_ob[1] is None and src_ob[2] is None, src_ob

        with TestClient(app) as client:
            resp = client.get(f"/materials/{target_id}")
            assert resp.status_code == 200, resp.text
            files_json = resp.json()["files"]
            assert [f["sort_order"] for f in files_json] == [4, 7], files_json
            assert [f["variant_label"] for f in files_json] == ["Вариант 4", "Вариант 7"], files_json
    finally:
        with engine.begin() as conn:
            if outbox_ids:
                conn.execute(text("DELETE FROM outbox_events WHERE id = ANY(:ids)"), {"ids": outbox_ids})
            if created_mids:
                conn.execute(text("DELETE FROM document_chunks WHERE material_id = ANY(:ids)"), {"ids": created_mids})
                conn.execute(text("DELETE FROM material_files WHERE material_id = ANY(:ids)"), {"ids": created_mids})
                conn.execute(text("DELETE FROM material_phashes WHERE material_id = ANY(:ids)"), {"ids": created_mids})
                conn.execute(text("DELETE FROM votes WHERE material_id = ANY(:ids)"), {"ids": created_mids})
                conn.execute(text("DELETE FROM material_applicability WHERE material_id = ANY(:ids)"), {"ids": created_mids})
                conn.execute(text("DELETE FROM materials WHERE id = ANY(:ids)"), {"ids": created_mids})
            conn.execute(text("DELETE FROM anonymous_users WHERE token_hash = :th"), {"th": token_hash})


CHECKS = [
    ("variant_grouping_series_and_anchor", test_variant_grouping_series_and_anchor),
    ("variant_folder_merge_locks_and_moderation_guards", test_variant_folder_merge_locks_and_moderation_guards),
    ("worker_pipeline_skips_src_cleanup_after_merge", test_worker_pipeline_skips_src_cleanup_after_merge),
    ("ugc_dedup_tightens_threshold_for_different_variants", test_ugc_dedup_tightens_threshold_for_different_variants),
    ("downloads_variant_filename_and_code_extensions", test_downloads_variant_filename_and_code_extensions),
    ("naming_nfkc_llm_cache_and_vision_tokens", test_naming_nfkc_llm_cache_and_vision_tokens),
    ("list_file_meta_and_api_schemas", test_list_file_meta_and_api_schemas),
    ("live_db_variant_folder_merge_and_api", test_live_db_variant_folder_merge_and_api),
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
