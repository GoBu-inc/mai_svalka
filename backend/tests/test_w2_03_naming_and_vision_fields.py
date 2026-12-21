"""Автотесты W2-03: нейминг без `[Фото]`/`[Скан]`, разводка Vision, честный `chunk_count`, триггер `search_tsv` и P3-03.

Запуск: `docker compose exec -T backend python -m tests.test_w2_03_naming_and_vision_fields`
В no-DB окружении CI live-проверки аккуратно пропускаются с `SKIP`.
Не требует `torch`, `fitz`, `psycopg2` при импорте; 0 вызовов DeepSeek.
"""
from __future__ import annotations

import inspect
import os
import sys
import types
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import create_engine, text

from app.config import settings
from app.services import material_naming, public_sanitize, title_quality, vision


def _import_worker_light():
    if "app.ai_service" not in sys.modules:
        stub = types.ModuleType("app.ai_service")
        stub.extract_metadata_sync = lambda *a, **k: {}  # type: ignore[attr-defined]
        stub.get_embeddings = lambda *a, **k: []  # type: ignore[attr-defined]
        sys.modules["app.ai_service"] = stub
    import app.worker as worker_mod

    return worker_mod


def _sync_db_url() -> str:
    return (
        settings.database_url.replace("postgresql+asyncpg://", "postgresql+psycopg2://")
        .replace("postgresql+psycopg://", "postgresql+psycopg2://")
    )


def test_bug1_legacy_title_tags_and_generic_detection() -> None:
    tags = material_naming.extract_legacy_title_tags("Конспект [Фото, 2 стр.]")
    assert tags.clean_title == "Конспект", tags
    assert tags.source_kind == "photo", tags
    assert tags.page_count == 2, tags

    scan_tags = material_naming.extract_legacy_title_tags("Документ (PDF) [Скан, 7 стр.]")
    assert scan_tags.clean_title == "Документ", scan_tags
    assert scan_tags.source_kind == "scan", scan_tags
    assert scan_tags.page_count == 7, scan_tags
    assert scan_tags.stripped_ext == "pdf", scan_tags

    combo = material_naming.extract_legacy_title_tags("Курсовая работа (PDF, 1 курс)")
    assert combo.clean_title == "Курсовая работа (1 курс)", combo
    assert combo.stripped_ext == "pdf", combo

    assert material_naming.is_generic_title("Конспект [Фото]") is True
    assert material_naming.is_generic_title("Конспект [Фото, 2 стр.]") is True
    assert material_naming.is_generic_title("(PDF) [Фото]") is True
    assert material_naming.is_generic_title("Лекции (PDF) [Фото, 2 стр.]") is True
    assert material_naming.is_generic_title("ЛРv2") is True
    assert material_naming.is_generic_title("КП 1") is True
    assert material_naming.is_generic_title("Метод Гаусса [Фото, 3 стр.]") is False
    assert material_naming.is_generic_title("Лабораторная работа №3 по физике") is False

    assert material_naming.has_broken_punctuation('Конспект "Основы права') is True
    assert material_naming.has_broken_punctuation("Чертёж детали « »") is True
    assert material_naming.has_broken_punctuation("БФУ им. . Основы") is True
    assert material_naming.has_broken_punctuation("Нормальный заголовок по физике") is False
    assert title_quality.clean_broken_title("Чертёж детали « » [Фото, 2 стр.]") == "Чертёж детали"


def test_bug2_vision_title_hierarchy_and_sanitization() -> None:
    worker = _import_worker_light()

    # manual осмысленный никогда не перетирается
    assert (
        worker.should_apply_vision_title(
            existing_title="Лабораторная работа №2: маятник Максвелла",
            existing_title_source="manual",
            vision_title="Конспект по механике и колебаниям",
            vision_confidence=0.95,
        )
        is False
    )
    # legacy + Конспект [Фото] заменяется при confidence=0.40
    assert (
        worker.should_apply_vision_title(
            existing_title="Конспект [Фото]",
            existing_title_source="legacy",
            vision_title="Чертёж детали типа кронштейн с разрезом А-А",
            vision_confidence=0.40,
        )
        is True
    )
    # осмысленный сторонний legacy требует >= 0.55
    assert (
        worker.should_apply_vision_title(
            existing_title="Лекции по дифференциальным уравнениям",
            existing_title_source="legacy",
            vision_title="Конспект: линейные дифференциальные уравнения второго порядка",
            vision_confidence=0.45,
        )
        is False
    )
    assert (
        worker.should_apply_vision_title(
            existing_title="Лекции по дифференциальным уравнениям",
            existing_title_source="legacy",
            vision_title="Конспект: линейные дифференциальные уравнения второго порядка",
            vision_confidence=0.60,
        )
        is True
    )
    # vision/llm не дребезжит без +0.20 и >= 0.70
    assert (
        worker.should_apply_vision_title(
            existing_title="Эпюр 2: натуральная величина высоты SD пирамиды SABC",
            existing_title_source="vision",
            vision_title="Эпюр по начертательной геометрии: пирамида SABC",
            vision_confidence=0.72,
            existing_vision_confidence=0.60,
        )
        is False
    )
    # is_educational=False / is_prohibited=True никогда не перезаписывает
    assert (
        worker.should_apply_vision_title(
            existing_title="Конспект [Фото]",
            existing_title_source="legacy",
            vision_title="Карандашный набросок",
            vision_confidence=0.99,
            is_educational=False,
        )
        is False
    )

    cleaned = public_sanitize.sanitize_vision_summary(
        "[Vision: Конспект группы М30-111Б, студент Иванов И.И., « » мат хуй]"
    )
    assert cleaned is not None
    assert "[Vision:" not in cleaned
    assert "М30-111Б" not in cleaned
    assert "Иванов И.И." not in cleaned
    assert "хуй" not in cleaned.lower()

    deduped = public_sanitize.sanitize_teacher_list(
        ["Физика", "физика", "  Физика  ", "Ёлка и палка", "Елка и палка", "Общая физика"]
    )
    assert deduped == ["Физика", "Ёлка и палка", "Общая физика"], deduped


def test_bug3_public_material_out_and_error_message() -> None:
    from app.routers.materials import _to_out

    stub = types.SimpleNamespace(
        id=1567,
        title="Эпюр 2: натуральная величина высоты SD пирамиды SABC",
        description="",
        discipline="Начертательная геометрия",
        institute="Институт №1",
        course=1,
        semester=1,
        teacher="",
        type="lecture",
        tags=["scraper", "anonymous-source"],
        score=0,
        views=10,
        downloads=2,
        created_at=datetime.now(timezone.utc),
        institute_id=1,
        subject_id=59,
        teacher_id=None,
        status="ready",
        error_message="[Vision: секрет] RuntimeError: boom",
        source_kind="scan",
        page_count=3,
        title_source="vision",
        vision_summary="[Vision: Натуральная величина высоты SD пирамиды SABC]",
        chunk_count=4,
        indexing_notice_code=None,
        updated_at=datetime.now(timezone.utc),
        files=[],
    )
    out = _to_out(stub)  # type: ignore[arg-type]
    assert out.chunk_count == 4
    assert out.source_kind == "scan"
    assert out.page_count == 3
    assert out.title_source == "vision"
    assert out.error_message is None, out.error_message
    assert out.indexing_notice_code is None
    assert out.indexing_notice is None
    assert out.vision_summary is not None and "[Vision:" not in out.vision_summary

    stub_partial = types.SimpleNamespace(**{**stub.__dict__, "indexing_notice_code": "ocr_partial_5p"})
    out_partial = _to_out(stub_partial)  # type: ignore[arg-type]
    assert out_partial.indexing_notice_code == "ocr_partial_5p"
    assert out_partial.indexing_notice == public_sanitize.INDEXING_NOTICE_MESSAGES["ocr_partial_5p"]
    assert out_partial.error_message == out_partial.indexing_notice


def test_p3_03_defaults_and_needs_review_skips_indexing() -> None:
    sig = inspect.signature(vision.prepare_page_images)
    assert sig.parameters["max_pages"].default == 2

    seed_path = Path(__file__).resolve().parents[1] / "app" / "seeds" / "backfill_material_titles.py"
    src = seed_path.read_text(encoding="utf-8")
    assert "statement_timeout" in src

    worker = _import_worker_light()
    indexed: list[int] = []
    status_calls: list[tuple] = []
    mod_calls: list[tuple] = []

    saved = (
        worker.update_status,
        worker._set_moderation_status,
        worker._material_tags,
        worker._material_context,
        worker._download,
        worker._resolve_file_record,
        worker._resolve_file_info,
        worker._vision_for_material,
        worker._index_text,
        worker.extractors.detect_kind,
        worker.image_ocr.extract_pdf_text,
        worker.image_ocr.pdf_is_scan,
        worker._db_engine,
    )

    class _NoopCtx:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def execute(self, *a, **k):
            return None

    class _NoopEngine:
        def begin(self):
            return _NoopCtx()

    try:
        worker.update_status = lambda *a, **k: status_calls.append((a, k))
        worker._set_moderation_status = lambda *a, **k: mod_calls.append(a)
        worker._material_tags = lambda mid: ["scraper", "anonymous-source", "scan-material"]
        worker._material_context = lambda mid: {
            "title": "Документ",
            "description": "",
            "moderation_status": "pending",
            "uploader_kind": "scraper",
            "title_source": "legacy",
        }
        worker._download = lambda key: b"%PDF-1.4\nfake"
        worker._resolve_file_record = lambda mid, key: {
            "id": 1,
            "filename": "scan.pdf",
            "storage_key": key,
            "raw_storage_key": None,
            "sanitization_status": "clean",
            "original_ext": "pdf",
        }
        worker._resolve_file_info = lambda mid, key: (1, 1)
        worker._vision_for_material = lambda *a, **k: {
            "is_educational": False,
            "is_prohibited": False,
            "needs_review": True,
            "review_note": worker.VISION_PDF_REVIEW_NOTE,
        }
        worker._index_text = lambda *a, **k: indexed.append(1)
        worker.extractors.detect_kind = lambda *a, **k: worker.extractors.KIND_PDF
        worker.image_ocr.extract_pdf_text = lambda *a, **k: ("Учебный текст " * 40, None)
        worker.image_ocr.pdf_is_scan = lambda *a, **k: True
        worker._db_engine = lambda: _NoopEngine()

        worker._process(777, "clean/test/scan.pdf")
        assert indexed == [], "needs_review=True не должен индексировать чанки в карантине"
        assert mod_calls and mod_calls[0][1] == "pending"
        assert status_calls and status_calls[-1][0][1] == "ready"
        assert status_calls[-1][1].get("sync_chunk_count") is True
    finally:
        (
            worker.update_status,
            worker._set_moderation_status,
            worker._material_tags,
            worker._material_context,
            worker._download,
            worker._resolve_file_record,
            worker._resolve_file_info,
            worker._vision_for_material,
            worker._index_text,
            worker.extractors.detect_kind,
            worker.image_ocr.extract_pdf_text,
            worker.image_ocr.pdf_is_scan,
            worker._db_engine,
        ) = saved


def _live_db_checks() -> None:
    try:
        engine = create_engine(_sync_db_url(), future=True, connect_args={"connect_timeout": 3})
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
    except Exception as exc:  # noqa: BLE001
        print(f"SKIP live_db_checks: БД недоступна ({type(exc).__name__})")
        return

    # 1. Тест триггера search_tsv (Баг 4): UPDATE title сохраняет content_text и teacher
    test_id = None
    try:
        with engine.begin() as conn:
            test_id = conn.execute(
                text(
                    """
                    INSERT INTO materials (
                        title, description, discipline, institute, teacher, tags,
                        status, moderation_status, type, content_text, source_kind, title_source,
                        views, downloads, score
                    )
                    VALUES (
                        'Исходный заголовок теста триггера',
                        'Описание теста',
                        'Физика',
                        'Институт №1',
                        'Тестопреподаватель Триггерович',
                        ARRAY[]::varchar[],
                        'ready', 'pending', 'lecture',
                        'Уникальноесловоконтента для проверки триггера search_tsv',
                        'digital', 'manual',
                        0, 0, 0
                    )
                    RETURNING id
                    """
                )
            ).scalar_one()
            conn.execute(
                text("UPDATE materials SET title = 'Обновлённоеназвание триггера' WHERE id = :id"),
                {"id": test_id},
            )
            ok = conn.execute(
                text(
                    """
                    SELECT
                        search_tsv @@ plainto_tsquery('russian', 'Обновлённоеназвание'),
                        search_tsv @@ plainto_tsquery('russian', 'Уникальноесловоконтента'),
                        search_tsv @@ plainto_tsquery('russian', 'Тестопреподаватель')
                    FROM materials WHERE id = :id
                    """
                ),
                {"id": test_id},
            ).fetchone()
            assert ok == (True, True, True), f"search_tsv trigger lost fields: {ok}"
    finally:
        if test_id is not None:
            with engine.begin() as conn:
                conn.execute(text("DELETE FROM materials WHERE id = :id"), {"id": test_id})

    # 2. Живые инварианты БД после бэкфилла W2-03
    with engine.connect() as conn:
        vision_err = conn.execute(
            text(
                "SELECT count(*) FROM materials "
                "WHERE moderation_status = 'approved' AND error_message LIKE '%[Vision:%'"
            )
        ).scalar_one()
        assert vision_err == 0, f"vision_in_error_message={vision_err}"

        chunk_mismatch = conn.execute(
            text(
                """
                SELECT count(*) FROM materials m
                LEFT JOIN (
                    SELECT material_id, count(*)::int AS cnt FROM document_chunks GROUP BY material_id
                ) c ON c.material_id = m.id
                WHERE m.chunk_count <> COALESCE(c.cnt, 0)
                """
            )
        ).scalar_one()
        assert chunk_mismatch == 0, f"chunk_count_mismatch={chunk_mismatch}"

        bad_titles = conn.execute(
            text(
                r"""
                SELECT count(*) FROM materials
                WHERE moderation_status = 'approved'
                  AND (title ~ '\[(Фото|Скан|Рукопись)' OR title ~ '\((PDF|DOCX|MD|TXT)\)')
                """
            )
        ).scalar_one()
        assert bad_titles == 0, f"approved_titles_with_legacy_tags={bad_titles}"

        bad_dates = conn.execute(
            text(
                """
                SELECT count(*) FROM teacher_reviews
                WHERE review_date > CURRENT_DATE + INTERVAL '1 year'
                   OR review_date < DATE '1990-01-01'
                """
            )
        ).scalar_one()
        assert bad_dates == 0, f"teacher_reviews_bad_dates={bad_dates}"

        q_approved = conn.execute(
            text(
                "SELECT count(*) FROM materials "
                "WHERE id IN (1614, 1615, 1825, 2432) AND (moderation_status = 'approved' OR chunk_count > 0)"
            )
        ).scalar_one()
        assert q_approved == 0, f"quarantine_ids_leaked={q_approved}"

        t231 = conn.execute(
            text("SELECT subjects_json FROM teachers WHERE id = 231")
        ).scalar_one_or_none()
        if isinstance(t231, list):
            normed = [str(x).strip().lower().replace("ё", "е") for x in t231]
            assert len(normed) == len(set(normed)), f"teacher 231 dup subjects: {t231}"


def main() -> None:
    test_bug1_legacy_title_tags_and_generic_detection()
    test_bug2_vision_title_hierarchy_and_sanitization()
    test_bug3_public_material_out_and_error_message()
    test_p3_03_defaults_and_needs_review_skips_indexing()
    _live_db_checks()
    print("OK test_w2_03_naming_and_vision_fields (5/5)")


if __name__ == "__main__":
    main()
