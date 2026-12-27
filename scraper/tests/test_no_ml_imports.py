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

    # Фаза F.3: сплиты CLI, autoheal, crawler, discovery, GitLab и TG без ML/numpy/fitz
    import scraper.cli  # noqa: F401
    for path in sorted((Path(__file__).resolve().parents[1] / "scraper" / "cli").glob("*.py")):
        if path.name != "__init__.py":
            importlib.import_module(f"scraper.cli.{path.stem}")
    import scraper.autoheal_fast  # noqa: F401
    import scraper.autoheal_deep  # noqa: F401
    import scraper.autoheal_reports  # noqa: F401
    import scraper.crawler_links  # noqa: F401
    import scraper.crawler_media  # noqa: F401
    import scraper.web_discovery_parsers  # noqa: F401
    import scraper.discovery_github  # noqa: F401
    import scraper.full_sync_repos  # noqa: F401
    import scraper.adapters.gitlab_mai  # noqa: F401
    import scraper.adapters.github_readme  # noqa: F401
    import scraper.adapters.github_bundling  # noqa: F401
    import scraper.tg.pipeline_candidates  # noqa: F401
    import scraper.tg.discover_scoring  # noqa: F401
    import scraper.tg.telethon_session  # noqa: F401
    import scraper.tg.harvester_albums  # noqa: F401
    import scraper.tg.dialogs_export  # noqa: F401

    loaded = {name.split(".")[0] for name in sys.modules}
    forbidden_loaded = sorted(set(FORBIDDEN) & loaded)
    assert not forbidden_loaded, f"в scraper загружены запрещённые библиотеки: {forbidden_loaded}"


def test_backend_modules_are_not_imported():
    import scraper.crawler  # noqa: F401

    assert not any(name.startswith("app.") for name in sys.modules), (
        "scraper не должен импортировать backend-модули (они тянут torch)"
    )


def test_prod_dockerfile_and_requirements_have_no_pytest():
    scraper_root = Path(__file__).resolve().parents[1]
    req_lines = [
        line.split("#", 1)[0].strip().lower()
        for line in (scraper_root / "requirements.txt").read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]
    assert not any(line.startswith("pytest") for line in req_lines), (
        f"pytest запрещён в requirements.txt: {req_lines}"
    )

    dockerfile_text = (scraper_root / "Dockerfile").read_text(encoding="utf-8")
    stages: dict[str, list[str]] = {}
    current_stage = ""
    for line in dockerfile_text.splitlines():
        stripped = line.strip()
        if stripped.upper().startswith("FROM "):
            parts = stripped.split()
            if "AS" in [p.upper() for p in parts]:
                idx = [p.upper() for p in parts].index("AS")
                current_stage = parts[idx + 1].lower()
            else:
                current_stage = "stage"
            stages.setdefault(current_stage, [])
        elif current_stage:
            stages[current_stage].append(stripped)

    for stage_name in ("base", "prod"):
        stage_body = "\n".join(stages.get(stage_name, []))
        assert "requirements-dev.txt" not in stage_body, (
            f"Стадия {stage_name} не должна устанавливать requirements-dev.txt"
        )
        assert "pytest" not in stage_body.lower(), (
            f"Стадия {stage_name} не должна содержать pytest"
        )
