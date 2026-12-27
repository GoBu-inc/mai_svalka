"""Тесты адаптера `github_mai`: фильтры мусора и полная анонимизация материала.

Офлайн: сеть и БД замоканы, LLM не вызывается.
"""
import contextlib
import io
from types import SimpleNamespace

from scraper.adapters import github_mai
from scraper.adapters.github_mai import (
    collect_repos,
    decode_plain,
    looks_like_mai,
    raw_url,
    repo_full_name,
    select_files,
    skip_path,
    teacher_from_text,
)

OWNER = "vitosotdihaet"
REPO = "mai-fundinf-labs"


def test_repo_full_name_normalizes_links() -> None:
    assert repo_full_name("vitosotdihaet/mai-labs") == "vitosotdihaet/mai-labs"
    assert repo_full_name("https://github.com/vitosotdihaet/mai-labs") == "vitosotdihaet/mai-labs"
    assert repo_full_name("github.com/owner/repo/tree/main") == "owner/repo"
    assert repo_full_name("") == ""


def test_skip_path_filters_noise() -> None:
    assert skip_path("node_modules/lib/index.pdf") is True
    assert skip_path(".github/workflows/ci.md") is True
    assert skip_path("LICENSE") is True
    assert skip_path("readme.md") is True
    assert skip_path("labs/tests/test_lab1.pdf") is True
    assert skip_path("logs/run.log") is True
    # Полезные файлы не отсекаются.
    assert skip_path("labs/ЛР3_наследование.pdf") is False
    assert skip_path("lectures/oop.md") is False


def test_select_files_applies_limits() -> None:
    tree = [
        {"type": "blob", "path": "labs/ЛР1.pdf", "size": 40_000},
        {"type": "blob", "path": "labs/ЛР2.pdf", "size": 10},  # слишком маленький
        {"type": "blob", "path": "labs/huge.pdf", "size": 150 * 1024 * 1024},
        {"type": "blob", "path": "src/main.py", "size": 40_000},  # не учебный формат
        {"type": "blob", "path": "node_modules/x.pdf", "size": 40_000},
        {"type": "blob", "path": "lectures/oop.md", "size": 20_000},
        {"type": "tree", "path": "labs"},
    ]
    selected = select_files(tree, {"max_files_per_repo": 10})
    assert [item["path"] for item in selected] == ["labs/ЛР1.pdf", "lectures/oop.md"]


def test_teacher_from_text_only_teacher_lines() -> None:
    text = "Выполнил: Иванов И.И.\nПроверил: проф. Петров П.П.\n"
    assert teacher_from_text(text) == "Петров П.П."
    assert teacher_from_text("студент Сидоров А.В.") == ""


def test_raw_url_points_to_githubusercontent() -> None:
    url = raw_url(OWNER, REPO, "main", "labs/ЛР 1.pdf")
    assert url.startswith("https://raw.githubusercontent.com/vitosotdihaet/mai-fundinf-labs/main/")
    assert " " not in url


def test_collect_repos_seeds_and_search_without_forks() -> None:
    class _Api:
        def __init__(self) -> None:
            self.calls = 0

        def get_json(self, url, params=None):  # noqa: ANN001
            self.calls += 1
            return {
                "items": [
                    {
                        "full_name": "newbie/mai-labs",
                        "description": "лабы МАИ",
                        "fork": False,
                        "size": 5000,
                    },
                    {"full_name": "empty/repo", "description": "МАИ", "fork": False, "size": 1},
                    {"full_name": "forked/mai", "description": "МАИ", "fork": True, "size": 9000},
                    # GitHub ищет по подстроке: эти результаты не про МАИ
                    {
                        "full_name": "XiaoLan9999/maimai-dghub-link",
                        "description": "maimai",
                        "fork": False,
                        "size": 9000,
                    },
                    {
                        "full_name": "IceCreamYou/MainLoop.js",
                        "description": "game loop",
                        "fork": False,
                        "size": 9000,
                    },
                ]
            }

    api = _Api()
    repos = collect_repos(
        api,
        {
            "seed_repos": ["vitosotdihaet/mai-labs"],
            "search_queries": ["mai labs"],
            "max_search_repos": 5,
            "min_repo_size_kb": 30,
        },
    )
    assert repos == ["vitosotdihaet/mai-labs", "newbie/mai-labs"]


def test_looks_like_mai_filters_foreign_repos() -> None:
    assert looks_like_mai({"full_name": "denfad/LabsMAI", "description": ""}) is True
    assert looks_like_mai({"full_name": "calculation-methods/M8O-408B-20"}) is True
    assert looks_like_mai({"full_name": "someone/М8О-211Б"}) is True
    assert looks_like_mai({"full_name": "DVDemon/mai_oop"}) is True
    assert looks_like_mai({"full_name": "user/game", "description": "MAI labs demo"}) is True
    assert looks_like_mai({"full_name": "IceCreamYou/MainLoop.js"}) is False
    assert looks_like_mai({"full_name": "cunninghamp/Start-MailGen.ps1"}) is False


def test_tree_cache_roundtrip(tmp_path) -> None:
    path = str(tmp_path / "cache.json")
    cache = {"owner/repo": {"branch": "main", "files": [{"path": "a.pdf"}], "checked_at": 1e12}}
    github_mai.save_cache(cache, path)
    loaded = github_mai.load_cache(path)
    assert loaded["owner/repo"]["branch"] == "main"
    assert loaded["owner/repo"]["files"] == [{"path": "a.pdf"}]


def test_tree_cache_drops_expired(tmp_path) -> None:
    path = str(tmp_path / "cache.json")
    stale = {"owner/old": {"branch": "main", "files": [], "checked_at": 1.0}}
    github_mai.save_cache(stale, path)
    assert github_mai.load_cache(path) == {}



def test_decode_plain_handles_cp1251() -> None:
    assert decode_plain("конспект".encode("cp1251")) == "конспект"
    assert decode_plain("конспект".encode("utf-8")) == "конспект"


# --- Полный проход одного файла (сеть/БД замоканы) ------------------------------

LONG_BODY = (
    "Наследование и полиморфизм в ООП. Базовый класс описывает интерфейс, "
    "наследники переопределяют методы. Виртуальные функции обеспечивают позднее "
    "связывание, чисто виртуальные делают класс абстрактным. Правило: деструктор "
    "базового класса должен быть виртуальным. Задача: реализовать иерархию фигур, "
    "переопределить площадь и периметр, проверить через массив указателей на базу. "
) * 3


def _settings_stub():
    return SimpleNamespace(
        llm_provider="stub",
        max_ingest_per_run=5,
        max_processing_materials=3,
        max_file_bytes=20 * 1024 * 1024,
        ingest_url="http://backend:8000/internal/ingest/material",
        ingest_token="test",
    )


def _ctx_stub():
    return SimpleNamespace(
        settings=_settings_stub(),
        config={},
        source_id=7,
        run_id=42,
        ai=object(),
        matcher=object(),
        subject_map={"ООП": 5},
        institute_map={8: 8},
    )


def _classify_stub() -> dict:
    return {
        "is_educational": True,
        "confidence": 0.95,
        "material_type": "лабораторная",
        "db_type": "lab",
        "canonical_subject": "ООП",
        "new_subject_suggestion": "",
        "course": 2,
        "institute_number": 8,
        "teacher_name": "",
        "clean_title": "Лабораторная работа 3 по ООП",
        "auto_approve": True,
        "auto_approve_threshold": 0.75,
    }


def _patch_download(monkeypatch, text: str, filename: str, mime: str) -> None:
    @contextlib.contextmanager
    def fake_download(client, url, settings):  # noqa: ANN001
        payload = text.encode("utf-8")
        yield SimpleNamespace(
            url=url,
            filename=filename,
            size=len(payload),
            sha256="a" * 64,
            md5="b" * 32,
            mime=mime,
            tmp=io.BytesIO(payload),
        )

    monkeypatch.setattr(github_mai, "download_attachment", fake_download)


def test_process_file_anonymizes_everything(monkeypatch) -> None:
    source_text = (
        "Выполнил: Иванов Иван Иванович, группа М8О-211Б-23\n"
        "Проверил: проф. Петров П.П.\n"
        f"Ссылка на репозиторий: https://github.com/{OWNER}/{REPO}\n"
        f"{LONG_BODY}"
    )
    _patch_download(monkeypatch, source_text, "ЛР3_Иванов_М8О-211Б-23.md", "text/markdown")

    captured: dict = {}

    def fake_ingest(settings, **kwargs):  # noqa: ANN001, ANN003
        captured.update(kwargs)
        captured["content"] = kwargs["fileobj"].read().decode("utf-8")
        return {"material_id": 101}

    monkeypatch.setattr(github_mai, "classify_material", lambda *a, **k: _classify_stub())
    monkeypatch.setattr(github_mai, "ingest_file", fake_ingest)
    monkeypatch.setattr(github_mai, "wait_for_worker_slot", lambda *a, **k: 0)
    monkeypatch.setattr(github_mai.repository, "find_existing_file", lambda *a, **k: None)
    monkeypatch.setattr(github_mai.repository, "find_queue_by_sha", lambda *a, **k: None)
    monkeypatch.setattr(github_mai.repository, "insert_queue_item", lambda payload: 55)
    monkeypatch.setattr(github_mai.repository, "mark_item_ingested", lambda *a, **k: None)

    stats = github_mai.HarvestStats()
    outcome = github_mai._process_file(
        _ctx_stub(),
        client=object(),
        item={"path": "labs/ЛР3_Иванов_М8О-211Б-23.md", "size": 4000},
        owner=OWNER,
        name=REPO,
        branch="main",
        stats=stats,
    )

    assert outcome == "ingested"
    # Публичные поля: без ФИО, ника, шифра группы и лишних ссылок в тексте, но CAT-012 source_url сохранён.
    assert captured["title"] == "Лабораторная работа 3 по ООП"
    assert captured["description"] == "Открытый студенческий архив МАИ"
    expected_url = github_mai.blob_html_url(OWNER, REPO, "main", "labs/ЛР3_Иванов_М8О-211Б-23.md")
    assert captured["source_url"] == expected_url
    assert captured["is_anonymous_source"] is True
    assert "Иванов" not in captured["filename"]
    assert OWNER not in captured["content"].lower()
    assert "github.com" not in captured["content"].lower()
    assert "М8О-211Б-23" not in captured["content"]
    assert "Иванов" not in captured["content"]
    # Преподаватель из строки «Проверил» сохранён.
    assert "Петров П.П." in captured["content"]
    assert captured["teacher"] == "Петров П.П."
    # Привязка к дереву: институт из шифра группы, предмет из классификатора.
    assert captured["institute_id"] == 8
    assert captured["subject_id"] == 5


def test_process_file_skips_scan_without_text(monkeypatch) -> None:
    _patch_download(monkeypatch, "скан", "scan.pdf", "application/pdf")
    called = {"ingest": False}
    monkeypatch.setattr(
        github_mai, "ingest_file", lambda *a, **k: called.__setitem__("ingest", True)
    )
    monkeypatch.setattr(github_mai.repository, "find_existing_file", lambda *a, **k: None)
    monkeypatch.setattr(github_mai.repository, "find_queue_by_sha", lambda *a, **k: None)

    stats = github_mai.HarvestStats()
    outcome = github_mai._process_file(
        _ctx_stub(),
        client=object(),
        item={"path": "labs/scan.pdf", "size": 4000},
        owner=OWNER,
        name=REPO,
        branch="main",
        stats=stats,
    )
    assert outcome == "skipped"
    assert called["ingest"] is False
    assert stats.items_skipped == 1
