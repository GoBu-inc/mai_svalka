"""Тесты обратной совместимости фасадов Трека C (`backend/**`, `ml_service/**`).

Проверяет:
1. Наличие всех публичных и тестово-используемых символов и сигнатур на фасадах.
2. Работу lazy lookup (`patch.object(facade, ...)` перехватывается подмодулями).
3. Отсутствие коллизий `foo.py` + `foo/__init__.py` в одном каталоге.
4. Отсутствие импортов `torch`/`onnxruntime` при импорте фасадов (вкл. `onnx_exporter`).
"""
from __future__ import annotations

import asyncio
import importlib
import inspect
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

BACKEND_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = BACKEND_DIR.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))


def test_no_package_module_collisions() -> None:
    roots = [BACKEND_DIR / "app", BACKEND_DIR / "scripts"]
    ml_dir = REPO_ROOT / "ml_service"
    if ml_dir.is_dir():
        roots.append(ml_dir)
    collisions: list[str] = []
    for root in roots:
        for init_py in root.rglob("__init__.py"):
            pkg_dir = init_py.parent
            sibling_mod = pkg_dir.parent / f"{pkg_dir.name}.py"
            if sibling_mod.is_file():
                collisions.append(f"{sibling_mod.as_posix()} vs {init_py.as_posix()}")
    assert not collisions, f"Обнаружены коллизии модуль/пакет: {collisions}"


def test_ai_search_service_facade() -> None:
    from app.services import ai_search, ai_search_service

    required = (
        "ANON_COOKIE",
        "NO_CONFIDENT_CONTEXT_ANSWER",
        "ChunkRow",
        "RagPreparedContext",
        "RagRetriever",
        "AiSearchOrchestrator",
        "SseStreamRenderer",
        "redis_client",
        "_open_search_db",
        "_predict_rerank",
        "_prepare_ai_request",
        "_static_sse_response",
        "get_content_versions",
        "get_cached_student_profile",
        "detect_teachers",
        "load_dossiers",
        "load_dossier_by_pk",
        "get_articles_for",
        "run_singleflight",
        "provider_used",
        "ai_service",
        "retrieve_rag_context",
        "handle_ai_search",
        "handle_ai_search_stream",
        "format_chunk_for_rerank",
        "format_chunk_for_llm",
    )
    for name in required:
        assert hasattr(ai_search_service, name), f"ai_search_service.{name} отсутствует"
    assert hasattr(ai_search, "RagRetriever")
    assert hasattr(ai_search, "AiSearchOrchestrator")
    assert hasattr(ai_search, "SseStreamRenderer")

    sig_h = inspect.signature(ai_search_service.handle_ai_search)
    assert {"request", "q", "institute_id", "subject_id", "teacher_id", "material_type"} <= set(sig_h.parameters)
    sig_s = inspect.signature(ai_search_service.handle_ai_search_stream)
    assert {"request", "q", "institute_id", "subject_id", "teacher_id", "material_type"} <= set(sig_s.parameters)

    # Lazy lookup проверка: patch.object на фасаде управляет оркестратором.
    fake_req = SimpleNamespace(cookies={}, headers={}, client=SimpleNamespace(host="127.0.0.1"), app=SimpleNamespace(dependency_overrides={}))
    fake_ctx = ai_search_service.RagPreparedContext(
        teachers_ctx=[], articles=[], accepted_rows=[], top_rows=[],
        sources=["Doc"], source_items=[{"id": 1, "title": "Doc", "index": 1}],
        context_chunks=["[1] Doc\nBody"], max_source_index=1, teacher_ctx="",
        applied_context={}, requested_context={}, context_fallback="none",
        no_confident_context=False,
    )
    fake_redis = SimpleNamespace(get=AsyncMock(return_value=None), set=AsyncMock(return_value=True))
    fake_ai = SimpleNamespace(ask_llm=AsyncMock(return_value="Ответ [1]"))
    async def _fake_sf(_k, fn, **_kw):
        return await fn()

    with (
        patch.object(ai_search_service, "_prepare_ai_request", AsyncMock(return_value=(SimpleNamespace(), None, None, "k1"))),
        patch.object(ai_search_service, "redis_client", fake_redis),
        patch.object(ai_search_service, "retrieve_rag_context", AsyncMock(return_value=fake_ctx)),
        patch.object(ai_search_service, "run_singleflight", _fake_sf),
        patch.object(ai_search_service, "provider_used", return_value="stub-prov"),
        patch.object(ai_search_service, "ai_service", fake_ai),
    ):
        res = asyncio.run(
            ai_search_service.handle_ai_search(
                fake_req, q="что такое предел", institute_id=None, subject_id=None, teacher_id=None, material_type=None, skip_rate_limit=True
            )
        )
    assert res["llm_provider"] == "stub-prov"
    assert res["sources"] == ["Doc"]


def test_takedown_service_facade() -> None:
    from app.services import takedown, takedown_service

    required = (
        "TakedownMatch",
        "TakedownBlockedError",
        "PayloadHasher",
        "TakedownMatcher",
        "TakedownRegistryService",
        "compute_file_sha256",
        "compute_visual_dhash",
        "normalize_sha256",
        "normalize_dhash",
        "hamming_distance_hex64",
        "is_visual_candidate",
        "check_takedown_match_async",
        "check_takedown_match_sync",
        "check_file_payload_async",
        "ensure_file_allowed_async",
        "ensure_spools_allowed_async",
        "register_takedown_hash",
        "register_hashes_from_material",
        "takedown_material_and_register_hashes",
        "list_takedown_hashes_async",
        "delete_takedown_hash_async",
        "release_readonly_tx",
        "attach_takedown_to_report_log",
        "storage",
    )
    for name in required:
        assert hasattr(takedown_service, name), f"takedown_service.{name} отсутствует"
    assert hasattr(takedown, "TakedownMatcher")

    fake_match = takedown_service.TakedownMatch(matched=True, match_type="sha256", record_id=9, reason="dmca", distance=0)
    with patch.object(takedown_service, "check_takedown_match_async", AsyncMock(return_value=fake_match)):
        res = asyncio.run(
            takedown_service.check_file_payload_async(None, sha256="a" * 64, filename="x.txt", mime_type="text/plain")  # type: ignore[arg-type]
        )
    assert res.matched is True and res.record_id == 9


def test_legacy_pdf_backfill_facade() -> None:
    from app.services import legacy_backfill, legacy_pdf_backfill

    required = (
        "PdfCategory",
        "LegacyPdfCandidate",
        "BackfillItemResult",
        "RollbackItemResult",
        "LegacyPdfProcessor",
        "LegacyPdfRollback",
        "sync_db_url",
        "get_sync_engine",
        "dispose_sync_engine",
        "parse_github_owner_repo",
        "classify_legacy_pdf",
        "is_pdf_magic",
        "is_pdf_candidate_meta",
        "release_pdf_memory",
        "select_canary_candidates",
        "load_legacy_pdf_candidates",
        "process_legacy_pdf",
        "rollback_legacy_pdf",
        "storage",
        "stage_delete_minio_object_sync",
        "drain_outbox_sync_best_effort",
    )
    for name in required:
        assert hasattr(legacy_pdf_backfill, name), f"legacy_pdf_backfill.{name} отсутствует"
    assert hasattr(legacy_backfill, "LegacyPdfProcessor")

    fake_storage = MagicMock()
    fake_storage.client.return_value.get_object.side_effect = RuntimeError("no-minio")
    cand = legacy_pdf_backfill.LegacyPdfCandidate(
        file_id=1, material_id=2, title="T", filename="a.pdf", storage_key="k.pdf", size=10,
        mime_type="application/pdf", file_hash=None, original_sha256=None, original_ext="pdf",
        sanitization_status="legacy", preview_status="none", preview_pages=0, moderation_status="approved",
        uploader_kind="scraper", tags=(), source_kind="digital", page_count=1, adapter_name=None,
        source_url="https://mai.ru/a.pdf", category="official",
    )
    with patch.object(legacy_pdf_backfill, "storage", fake_storage):
        res = legacy_pdf_backfill.process_legacy_pdf(cand, engine=MagicMock())
    assert res.status == "minio_missing"


def test_worker_indexing_and_eval_and_seeds_facades() -> None:
    from app import worker_indexing, worker_indexing_db, worker_indexing_embed
    from app.seeds import backfill_w2_03_naming_and_chunks as w203
    from app.seeds import repair_w1_01b_scientist_titles as w101b
    from scripts import eval_metrics, eval_metrics_report

    for sym in ("_index_text", "_prepare_index_metadata", "refresh_material_applicability_sync", "_w", "MaterialIndexWriter", "ChunkEmbedder"):
        assert hasattr(worker_indexing, sym), f"worker_indexing.{sym} отсутствует"
    assert hasattr(worker_indexing_db, "MaterialIndexWriter")
    assert hasattr(worker_indexing_embed, "ChunkEmbedder")

    for sym in ("EvalCase", "RetrievedChunk", "CaseEvalResult", "EvalReportFormatter", "summarize_eval", "check_thresholds", "format_markdown_report"):
        assert hasattr(eval_metrics, sym), f"eval_metrics.{sym} отсутствует"
    assert hasattr(eval_metrics_report, "summarize_eval")

    for sym in ("main", "stage_vision_split", "stage_anomalies", "stage_titles", "stage_chunks", "stage_reembed_sample", "rollback_from_backup", "VisionSplitStage"):
        assert hasattr(w203, sym), f"backfill_w2_03.{sym} отсутствует"

    for sym in ("main", "is_damaged_title", "repair_title", "clean_broken_title", "TitleRepairer"):
        assert hasattr(w101b, sym), f"repair_w1_01b.{sym} отсутствует"
    assert w101b.is_damaged_title("Лекции по физике") == []


def test_ml_service_onnx_exporter_facade() -> None:
    ml_dir = REPO_ROOT / "ml_service"
    if not ml_dir.is_dir():
        print("  SKIP ml_service_onnx_exporter_facade: ml_service/ не смонтирован")
        return
    if str(REPO_ROOT) not in sys.path:
        sys.path.insert(0, str(REPO_ROOT))
    onnx_exporter = importlib.import_module("ml_service.onnx_exporter")
    onnx_meta = importlib.import_module("ml_service.onnx_meta")
    for sym in (
        "EXPORTER_VERSION", "DEFAULT_OPSET", "DEFAULT_QUANT_OPS",
        "OnnxModelMeta", "OnnxArtifactExporter",
        "resolve_onnx_cache_dir", "model_slug", "resolve_hf_snapshot_dir",
        "inspect_model_meta", "ensure_onnx_artifact", "_main",
    ):
        assert hasattr(onnx_exporter, sym), f"onnx_exporter.{sym} отсутствует"
    assert onnx_exporter.OnnxModelMeta is onnx_meta.OnnxModelMeta
    assert "torch" not in sys.modules
    assert "onnxruntime" not in sys.modules


def main() -> int:
    checks = [
        ("no_package_module_collisions", test_no_package_module_collisions),
        ("ai_search_service_facade", test_ai_search_service_facade),
        ("takedown_service_facade", test_takedown_service_facade),
        ("legacy_pdf_backfill_facade", test_legacy_pdf_backfill_facade),
        ("worker_indexing_and_eval_and_seeds_facades", test_worker_indexing_and_eval_and_seeds_facades),
        ("ml_service_onnx_exporter_facade", test_ml_service_onnx_exporter_facade),
    ]
    failed = 0
    for name, fn in checks:
        try:
            fn()
            print(f"OK   {name}")
        except Exception as exc:  # noqa: BLE001
            failed += 1
            print(f"FAIL {name}: {type(exc).__name__}: {exc}")
    print(f"ИТОГ: {'OK' if not failed else 'FAIL'} ({len(checks) - failed}/{len(checks)} проверок)")
    return 0 if not failed else 1


if __name__ == "__main__":
    raise SystemExit(main())
