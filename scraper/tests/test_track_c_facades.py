"""Трек C: тесты обратной совместимости фасадов scraper и соблюдения лимитов."""
from __future__ import annotations

import importlib
import inspect
import sys
from pathlib import Path
from types import SimpleNamespace

from scraper.adapters import mai_schedule_structure, mai_sveden, schedule, sveden
from scraper import retro_discover, retro_discover_pkg, tg_discovery, tg_discovery_pkg


def test_facades_reexport_identical_objects_and_signatures() -> None:
    pairs = [
        (
            mai_schedule_structure,
            schedule,
            (
                "BASE_URL",
                "GROUPS_URL",
                "DETAIL_URL",
                "SESSION_URL",
                "GROUP_RE",
                "GUID_RE",
                "GroupCode",
                "Pair",
                "SyncStats",
                "ScheduleBlocked",
                "ScheduleClient",
                "ScheduleParser",
                "ScheduleStructureSyncer",
                "parse_group_code",
                "parse_schedule_page",
                "parse_weeks_spec",
                "sync_schedule_structure",
                "sync_schedule_weeks",
                "sync_schedule_group_first",
            ),
        ),
        (
            tg_discovery,
            tg_discovery_pkg,
            (
                "COOLDOWN_KEY",
                "CURSOR_KEY",
                "FLOOD_COOLDOWN_EXTRA",
                "TG_DISCOVERY_QUERIES",
                "TgChannelFilter",
                "TgDiscoveryState",
                "TgChannelDiscoverer",
                "blacklist_hit",
                "has_edu_marker",
                "has_mai_marker",
                "strict_tg_channel_filter",
                "run_tg_discovery",
            ),
        ),
        (
            retro_discover,
            retro_discover_pkg,
            (
                "ETAG_CACHE_FILE",
                "KIND_PRIORITY",
                "URL_RE",
                "UrlExtractor",
                "DatabaseLinkScanner",
                "GithubReadmeScanner",
                "extract_urls_from_text",
                "collect_links",
                "scan_database",
                "scan_github_readmes",
                "run_retro_discover",
            ),
        ),
        (
            mai_sveden,
            sveden,
            (
                "SITEMAP_URL",
                "EMPLOYEES_URL",
                "PROGRAMS_URL",
                "SvedenStats",
                "MaiStaffSyncer",
                "SvedenEmployeesParser",
                "SvedenProgramsParser",
                "parse_department_name",
                "parse_staff_rows",
                "sync_mai_staff",
                "normalize_person_name",
                "parse_employees_table",
                "sync_sveden_employees",
                "parse_programs_table",
                "sync_sveden_programs",
            ),
        ),
    ]
    for facade, pkg, names in pairs:
        for name in names:
            f_obj = getattr(facade, name)
            p_obj = getattr(pkg, name)
            assert f_obj is p_obj, f"{facade.__name__}.{name} != {pkg.__name__}.{name}"
            if callable(f_obj) and not isinstance(f_obj, type):
                assert inspect.signature(f_obj) == inspect.signature(p_obj)


def test_facade_monkeypatch_schedule_and_retro(monkeypatch, tmp_path) -> None:
    calls: list[str] = []

    class FakeClient:
        block_waits = 0
        requests = 1

        def __init__(self, *args, **kwargs):  # noqa: ANN002, ANN003
            calls.append("client")

        def __enter__(self):
            return self

        def __exit__(self, *args):  # noqa: ANN002
            return False

        def warm(self, code):  # noqa: ANN001
            calls.append(f"warm:{code}")

        def week(self, code, week):  # noqa: ANN001
            calls.append(f"week:{code}:{week}")
            return "<html></html>"

    monkeypatch.setattr(mai_schedule_structure.repository, "schedule_groups", lambda inst=None: [{"code": "М8О-101БВ-25", "number": 8}])
    monkeypatch.setattr(mai_schedule_structure, "ScheduleClient", FakeClient)
    monkeypatch.setattr(mai_schedule_structure, "parse_schedule_page", lambda html: calls.append("parse") or [])
    res = mai_schedule_structure.sync_schedule_weeks(
        SimpleNamespace(http_timeout=10.0, user_agent="Test/1.0"),
        weeks=[6],
        dry_run=True,
        checkpoint=tmp_path / "wk.json",
    )
    assert res["groups_synced"] == 1
    assert "client" in calls and "parse" in calls

    accepted: list[str] = []
    monkeypatch.setattr(retro_discover, "_accept_finding", lambda f: (accepted.append(f["identifier"]) or False, "filtered"))
    monkeypatch.setattr(retro_discover, "scan_database", lambda **_kw: {"report": {}, "texts": [("m:1", "https://example.org/notes")]})
    monkeypatch.setattr(retro_discover, "scan_github_readmes", lambda *_a, **_kw: {"report": {}, "texts": []})
    retro_res = retro_discover.run_retro_discover(SimpleNamespace(), dry_run=True, verify=False)
    assert retro_res["status"] == "ok"
    assert "https://example.org/notes" in accepted


def test_no_package_module_shadowing_and_no_ml_imports() -> None:
    scraper_pkg_root = Path(__file__).resolve().parents[1] / "scraper"
    for init_file in scraper_pkg_root.rglob("__init__.py"):
        pkg_dir = init_file.parent
        sibling_py = pkg_dir.with_suffix(".py")
        assert not sibling_py.exists(), f"Коллизия имени: {sibling_py} и {pkg_dir}/__init__.py"

    for mod_name in (
        "scraper.adapters.schedule",
        "scraper.adapters.schedule.models",
        "scraper.adapters.schedule.parser",
        "scraper.adapters.schedule.client",
        "scraper.adapters.schedule.syncer",
        "scraper.tg_discovery_pkg",
        "scraper.tg_discovery_pkg.filters",
        "scraper.tg_discovery_pkg.state",
        "scraper.tg_discovery_pkg.runner",
        "scraper.retro_discover_pkg",
        "scraper.retro_discover_pkg.extract",
        "scraper.retro_discover_pkg.db_scanner",
        "scraper.retro_discover_pkg.readme_scanner",
        "scraper.adapters.sveden",
        "scraper.adapters.sveden.staff",
        "scraper.adapters.sveden.employees_programs",
    ):
        importlib.import_module(mod_name)

    forbidden = {"torch", "sentence_transformers", "transformers", "cross_encoder", "onnxruntime", "numpy", "fitz", "pymupdf"}
    loaded = {name.split(".")[0] for name in sys.modules}
    assert not (forbidden & loaded), f"Запрещённые импорты в scraper: {sorted(forbidden & loaded)}"


def test_scraper_files_line_budget_and_lf_utf8() -> None:
    scraper_root = Path(__file__).resolve().parents[1]
    for sub in ("scraper", "tests"):
        for path in sorted((scraper_root / sub).rglob("*")):
            if not path.is_file() or path.suffix not in {".py", ".sh"} or "__pycache__" in path.parts:
                continue
            raw = path.read_bytes()
            assert not raw.startswith(b"\xef\xbb\xbf"), f"BOM в {path}"
            assert b"\r" not in raw, f"CR в {path}"
            lines = len(raw.decode("utf-8").splitlines())
            assert lines <= 650, f"{path} превышает 650 строк: {lines}"
