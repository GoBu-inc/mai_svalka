"""Запрет на тяжёлые ML-библиотеки, numpy и PyMuPDF в лёгком сервисе scraper."""
import importlib
import sys
from pathlib import Path

FORBIDDEN = (
    "torch",
    "sentence_transformers",
    "transformers",
    "cross_encoder",
    "onnxruntime",
    "numpy",
    "fitz",
    "pymupdf",
)


def test_no_ml_imports_after_loading_modules():
    import scraper.crawler  # noqa: F401
    import scraper.scheduler  # noqa: F401
    import scraper.ai.client  # noqa: F401
    import scraper.ai.classifier  # noqa: F401
    import scraper.ai.subject_candidates  # noqa: F401
    import scraper.adapters  # noqa: F401
    import scraper.pipeline.materials  # noqa: F401
    import scraper.classify_index  # noqa: F401
    # Фаза 3: Telegram-сборщик (типы/фильтры/альбомы/PDF/облака/конвейер)
    import scraper.pipeline.staged  # noqa: F401
    # Фаза 13: фото/сканы (Pillow/img2pdf, без ML)
    import scraper.extract.image_dedup  # noqa: F401
    import scraper.extract.image_filters  # noqa: F401
    import scraper.extract.image_utils  # noqa: F401
    import scraper.extract.page_grouping  # noqa: F401
    import scraper.photo_marking  # noqa: F401
    import scraper.tg.albums  # noqa: F401
    import scraper.tg.cloud  # noqa: F401
    import scraper.tg.decision  # noqa: F401
    import scraper.tg.filters  # noqa: F401
    import scraper.tg.limiter  # noqa: F401
    import scraper.tg.merge  # noqa: F401
    import scraper.tg.pipeline  # noqa: F401
    import scraper.tg.staging  # noqa: F401
    import scraper.tg.types  # noqa: F401
    # Фаза 9A: разведка каналов и промышленный сбор (без ML/Telethon на импорте)
    import scraper.tg.discover  # noqa: F401
    import scraper.tg.harvester  # noqa: F401
    import scraper.tg.signals  # noqa: F401
    # Фаза 17: полный цикл и файловые блокировки (только stdlib)
    import scraper.full_sync  # noqa: F401
    import scraper.locks  # noqa: F401
    # Фаза 18: автохил, очередь точечных задач, backfill dHash (без ML)
    import scraper.autoheal  # noqa: F401
    import scraper.backfill_dhash  # noqa: F401
    import scraper.sync_queue  # noqa: F401
    import scraper.tg.backfill_originals  # noqa: F401
    # Фаза F.2: сплит maintenance* без ML/numpy/fitz
    import scraper.maintenance  # noqa: F401
    for path in sorted((Path(__file__).resolve().parents[1] / "scraper").glob("maintenance*.py")):
        importlib.import_module(f"scraper.{path.stem}")

    loaded = {name.split(".")[0] for name in sys.modules}
    forbidden_loaded = sorted(set(FORBIDDEN) & loaded)
    assert not forbidden_loaded, f"в scraper загружены запрещённые библиотеки: {forbidden_loaded}"


def test_backend_modules_are_not_imported():
    import scraper.crawler  # noqa: F401

    assert not any(name.startswith("app.") for name in sys.modules), (
        "scraper не должен импортировать backend-модули (они тянут torch)"
    )
