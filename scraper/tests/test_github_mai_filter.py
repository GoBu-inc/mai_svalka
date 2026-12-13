"""Фаза 8: антишум GitHub-адаптера МАИ и автопривязка к БД (офлайн-тесты).

Сеть и БД не используются: API/скачивание/репозиторий замоканы.
"""
import contextlib
import io
from types import SimpleNamespace

from scraper import material_naming, privacy
from scraper.adapters import github_mai
from scraper.adapters.github_mai import (
    GroupIndex,
    SubjectIndex,
    TeacherIndex,
    build_plan,
    collect_repo_rows,
    detect_course,
    detect_institute_number,
    dominant_institute,
    has_cyrillic,
    infer_material_type,
    is_technical_stem,
    looks_like_mai,
    meaningful_length,
    name_has_mai,
    select_files,
    skip_path,
)

LONG_BODY = (
    "Теория вероятностей: формула полной вероятности, независимость событий, "
    "условная вероятность и закон больших чисел. "
) * 10


def _settings_stub():
    return SimpleNamespace(
        llm_provider="stub",
        max_ingest_per_run=5,
        max_processing_materials=3,
        max_file_bytes=15 * 1024 * 1024,
        ingest_url="http://backend:8000/internal/ingest/material",
        ingest_token="test",
    )


def _ctx_stub():
    subjects = [
        {
            "id": 4,
            "canonical_name": "Теория вероятностей и математическая статистика",
            "aliases": ["тервер"],
        },
        {"id": 12, "canonical_name": "Сопротивление материалов", "aliases": ["сопромат"]},
    ]
    return SimpleNamespace(
        settings=_settings_stub(),
        config={},
        source_id=7,
        run_id=42,
        ai=object(),
        matcher=object(),
        subject_map={item["canonical_name"]: item["id"] for item in subjects},
        institute_map={3: 3, 6: 6, 8: 8},
        subject_institute_map={},
        institute_material_counts={},
        subject_index=SubjectIndex(subjects),
        group_index=GroupIndex(
            [{"code": "М3О-211Б-25", "course": 2, "institute_id": 3, "number": 3}]
        ),
        teacher_index=TeacherIndex([]),
        rare_surnames=set(),
    )


def test_forks_and_false_positives_are_dropped() -> None:
    class _Api:
        def search(self, query, per_page=20):  # noqa: ANN001, ANN201
            return [
                {"full_name": "forker/mai-labs", "fork": True, "size": 5000, "description": "МАИ лабы"},
                {
                    "full_name": "someone/Mai-chan",
                    "fork": False,
                    "size": 5000,
                    "description": "Mai is a cute anime character",
                },
                {
                    "full_name": "user/calendar",
                    "fork": False,
                    "size": 5000,
                    "description": "1 мая — праздник",
                },
                {"full_name": "someone/mailer", "fork": False, "size": 5000, "description": "mail bot"},
                {"full_name": "student/M3O-211B-25", "fork": False, "size": 5000, "description": ""},
            ]

    rows = collect_repo_rows(
        _Api(),
        {
            "seed_repos": ["owner/seed"],
            "search_queries": ["x"],
            "max_search_repos": 10,
            "min_repo_size_kb": 30,
        },
    )
    names = [row["full_name"] for row in rows]
    assert "student/M3O-211B-25" in names
    assert not {"forker/mai-labs", "someone/Mai-chan", "user/calendar", "someone/mailer"} & set(names)


def test_looks_like_mai_rejects_month_names_and_japanese_names() -> None:
    assert looks_like_mai({"full_name": "someone/Mai-chan", "description": "Mai is a character"}) is False
    assert looks_like_mai({"full_name": "user/calendar", "description": "1 мая — праздник"}) is False
    assert looks_like_mai({"full_name": "someone/mailgen"}) is False
    assert looks_like_mai({"full_name": "someone/maimai-bot"}) is False
    # «M1OS», «m1oky», «m1otg» — не шифры групп МАИ (после «О» идёт буква).
    assert looks_like_mai({"full_name": "bedge117/M1OS"}) is False
    assert looks_like_mai({"full_name": "m1oky/m1oky"}) is False
    assert looks_like_mai({"full_name": "Bapti100/ter.m1otg.baptiste.io"}) is False
    # «M2O» без номера группы — Mafia 2 Online, а не МАИ.
    assert looks_like_mai({"full_name": "mafia2online/m2o-reborn"}) is False
    assert looks_like_mai({"full_name": "IBM/m2o-head-tail-assign"}) is False
    assert looks_like_mai({"full_name": "student/M3O-211B-25"}) is True
    assert looks_like_mai({"full_name": "student/M8O-408B-20"}) is True
    assert looks_like_mai({"full_name": "DKazhekin/MoscowAviationInstitute"}) is True
    assert looks_like_mai({"full_name": "student/notes", "description": "МАИ: лекции и билеты"}) is True
    assert looks_like_mai({"full_name": "student/repo", "description": "конспекты"}, "M8O-211B") is True


def test_non_educational_repo_names_are_detected() -> None:
    for name in ("mai-blog-admin", "sample-repo", "m1os-sdk", "MAI-labs-calculator"):
        assert github_mai._NON_EDU_REPO_RE.search(name), name
    assert github_mai._NON_EDU_REPO_RE.search("mai-labs") is None
    assert github_mai._NON_EDU_REPO_RE.search("mai_oop_examples_public") is None


def test_select_files_rejects_noise_and_big_files() -> None:
    tree = [
        {"type": "blob", "path": "LICENSE", "size": 1000},
        {"type": "blob", "path": "CMakeLists.txt", "size": 1000},
        {"type": "blob", "path": "Makefile", "size": 1000},
        {"type": "blob", "path": "requirements.txt", "size": 1000},
        {"type": "blob", "path": "docs/huge.pdf", "size": 16 * 1024 * 1024},
        {"type": "blob", "path": "docs/tiny.pdf", "size": 400},
        {"type": "blob", "path": "assets/logo.png", "size": 4000},
        {"type": "blob", "path": "M3O-211B-25/terver/tickets.pdf", "size": 40_000, "sha": "a" * 40},
        {"type": "blob", "path": "И6/сопромат/лекции.md", "size": 20_000, "sha": "b" * 40},
        {"type": "blob", "path": "README.md", "size": 30_000, "sha": "c" * 40},
        {"type": "blob", "path": "src/main.py", "size": 5000},
    ]
    selected = select_files(
        tree, {"max_files_per_repo": 10, "min_file_kb": 0.5, "max_file_mb": 15}
    )
    assert [item["path"] for item in selected] == [
        "M3O-211B-25/terver/tickets.pdf",
        "И6/сопромат/лекции.md",
        "README.md",
    ]
    assert selected[-1]["readme"] is True
    assert selected[0]["sha"] == "a" * 40


def test_skip_path_stop_list() -> None:
    for path in (
        "LICENSE",
        "CONTRIBUTING.md",
        "CHANGELOG.md",
        ".github/workflows/ci.yml",
        "node_modules/x/readme.md",
        "venv/lib/a.pdf",
        "build/a.pdf",
        "docs/Doxyfile.html",
        "resume.pdf",
        "assets/logo.png",
    ):
        assert skip_path(path) is True, path
    assert skip_path("M3O-211B-25/terver/tickets.pdf") is False
    assert skip_path("README.md") is True
    assert skip_path("README.md", allow_readme=True) is False


def test_institute_and_course_from_paths() -> None:
    path = "M3O-211B-25/terver/tickets.pdf"
    assert detect_institute_number(path) == 3
    assert detect_course(path) == 2
    assert detect_institute_number("И6/сопромат/лекции.md") == 6
    assert detect_course("И6/сопромат/лекции.md") is None
    assert detect_course("2_course/difury/lections.pdf") == 2
    assert detect_course("materials/3_sem/physics/lab1.docx") == 2
    assert detect_institute_number("files/Институт 7/robotics/book.pdf") == 7


def test_group_index_matches_latin_and_cyrillic_codes() -> None:
    index = GroupIndex(
        [{"code": "М3О-211Б-25", "course": 2, "institute_id": 3, "number": 3}]
    )
    assert index.match("M3O-211B-25/terver/tickets.pdf")[:2] == (3, 2)
    assert index.match("М3О-211Б-25/terver/tickets.pdf")[:2] == (3, 2)


def test_subject_index_matches_aliases() -> None:
    index = SubjectIndex(
        [
            {
                "id": 4,
                "canonical_name": "Теория вероятностей и математическая статистика",
                "aliases": ["тервер"],
            },
            {"id": 12, "canonical_name": "Сопротивление материалов", "aliases": ["сопромат"]},
        ]
    )
    subject_id, _name, status = index.match("M3O-211B-25/terver/tickets.pdf")
    assert (subject_id, status) == (4, "exact")
    assert index.match("И6/сопромат/лекции.md")[0] == 12
    assert index.match("files/unknown/notes.pdf")[0] is None


def test_material_type_by_path_and_title() -> None:
    assert infer_material_type("M3O-211B-25/terver/tickets.pdf") == "exam"
    assert infer_material_type("2_course/difury/лекции.pdf") == "lecture"
    assert infer_material_type("labs/lab1.docx", "Лабораторная работа 1") == "lab"
    assert infer_material_type("methodichka.pdf") == "other"


def test_titles_are_cleaned_from_nicks_and_students() -> None:
    title = privacy.sanitize_title(
        "ЛР4 Иванов М8О-211Б-23 https://github.com/ivanov/mai-labs",
        owner_login="ivanov",
        repo_name="mai-labs",
    )
    lowered = title.lower()
    assert "иванов" not in lowered
    assert "м8о" not in lowered
    assert "github" not in lowered
    assert "ivanov" not in lowered
    assert title.startswith("Лабораторная работа 4")


def test_meaningful_length_ignores_links_and_duplicates() -> None:
    stub = "Ссылка: https://github.com/ivanov/mai-labs\n" * 5
    assert meaningful_length(stub) == 0
    assert meaningful_length(LONG_BODY) > 400


def test_weak_evidence_requires_name_and_russian_context() -> None:
    assert name_has_mai({"full_name": "user/MaiLabs"}) is True
    assert name_has_mai({"full_name": "user/mailgen"}) is False
    assert name_has_mai({"full_name": "user/mai_oop"}) is True
    assert has_cyrillic("лабы по физике") is True
    assert has_cyrillic("fde labs") is False


def test_dominant_institute_picks_majority() -> None:
    paths = ["M3O-211B-25/a.pdf", "M3O-211B-25/b.pdf", "И6/сопромат/лекции.md"]
    assert dominant_institute(paths) == 3


def test_mojibake_names_are_restored_and_sanitized() -> None:
    broken = "NM lab 6 ╨┤╨╗╤П ╨Т╨╗╨░╨┤╨░"
    assert privacy.fix_mojibake(broken) == "NM lab 6 для Влада"
    cleaned = privacy.sanitize_title(broken)
    assert "╨" not in cleaned
    assert "Влада" not in cleaned
    assert "влад" not in cleaned.lower()


def test_technical_stems_force_naming() -> None:
    assert is_technical_stem("tickets") is True
    assert is_technical_stem("lections.pdf") is True
    assert is_technical_stem("proto.pdf") is True
    assert is_technical_stem("OOP 2024 01 02.pdf") is True
    assert is_technical_stem("матан") is False
    assert material_naming.is_generic_title("lab1_v2") is True


@contextlib.contextmanager
def _fake_download(text: str, filename: str, mime: str):
    payload = text.encode("utf-8")
    yield SimpleNamespace(
        url="https://raw.githubusercontent.com/o/r/main/file",
        filename=filename,
        size=len(payload),
        sha256="a" * 64,
        md5="b" * 32,
        mime=mime,
        tmp=io.BytesIO(payload),
    )


def _patch_dedupe(monkeypatch) -> None:
    monkeypatch.setattr(github_mai.repository, "find_queue_by_blob_sha", lambda *a, **k: False)
    monkeypatch.setattr(github_mai.repository, "find_queue_by_url", lambda *a, **k: False)
    monkeypatch.setattr(github_mai.repository, "find_existing_file", lambda *a, **k: None)
    monkeypatch.setattr(github_mai.repository, "find_queue_by_sha", lambda *a, **k: None)


def test_readme_stub_and_short_md_are_skipped(monkeypatch) -> None:
    _patch_dedupe(monkeypatch)
    short_readme = "Краткое описание репозитория. " * 40  # < 1500 осмысленных символов
    monkeypatch.setattr(
        github_mai,
        "download_attachment",
        lambda *a, **k: _fake_download(short_readme, "README.md", "text/markdown"),
    )
    stats = github_mai.HarvestStats()
    outcome = github_mai._process_file(
        _ctx_stub(),
        object(),
        {"path": "README.md", "size": len(short_readme), "readme": True},
        "o",
        "r",
        "main",
        stats,
    )
    assert outcome == "skipped"
    assert stats.reject_reasons.get("readme_stub") == 1

    monkeypatch.setattr(
        github_mai,
        "download_attachment",
        lambda *a, **k: _fake_download("текст\n" * 100, "notes.md", "text/markdown"),
    )
    stats = github_mai.HarvestStats()
    outcome = github_mai._process_file(
        _ctx_stub(), object(), {"path": "notes.md", "size": 100}, "o", "r", "main", stats
    )
    assert outcome == "skipped"
    assert stats.reject_reasons.get("empty_or_scan") == 1


def test_blob_sha_dedup_skips_without_download(monkeypatch) -> None:
    called = {"download": False}

    def _no_download(*args, **kwargs):  # noqa: ANN002, ANN003
        called["download"] = True
        raise AssertionError("дубль по blob SHA не должен скачиваться")

    monkeypatch.setattr(github_mai, "download_attachment", _no_download)
    monkeypatch.setattr(github_mai.repository, "find_queue_by_blob_sha", lambda *a, **k: True)

    stats = github_mai.HarvestStats()
    outcome = github_mai._process_file(
        _ctx_stub(),
        object(),
        {"path": "M3O-211B-25/terver/tickets.pdf", "size": 40_000, "sha": "x" * 40},
        "o",
        "r",
        "main",
        stats,
    )
    assert outcome == "skipped"
    assert stats.files_deduped == 1
    assert called["download"] is False


def test_build_plan_scores_and_rejects_noise(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(github_mai, "CACHE_PATH", str(tmp_path / "cache.json"))

    class _Api:
        def search(self, query, per_page=20):  # noqa: ANN001, ANN201
            return [
                {"full_name": "fork/mai-labs", "fork": True, "size": 5000},
                {"full_name": "tiny/repo", "fork": False, "size": 1},
                {"full_name": "noise/maimai", "fork": False, "size": 5000},
                {
                    "full_name": "student/M3O-211B-25",
                    "fork": False,
                    "size": 5000,
                    "description": "лабы МАИ",
                    "stargazers_count": 5,
                    "pushed_at": "2026-12-01T00:00:00Z",
                },
            ]

        def get_json(self, url, params=None):  # noqa: ANN001, ANN201
            if url.endswith("/repos/fork/seed"):
                return {"default_branch": "main", "size": 5000, "fork": True}
            if url.endswith("/repos/student/M3O-211B-25"):
                return {
                    "default_branch": "main",
                    "size": 5000,
                    "fork": False,
                    "pushed_at": "2026-12-01T00:00:00Z",
                    "stargazers_count": 5,
                }
            if url.endswith("/git/trees/main"):
                return {
                    "tree": [
                        {
                            "type": "blob",
                            "path": "M3O-211B-25/terver/tickets.pdf",
                            "size": 40_000,
                            "sha": "a" * 40,
                        }
                    ]
                }
            return {}

        def readme_head(self, full_name, limit=4000):  # noqa: ANN001, ANN201
            return ""

    config = {
        "seed_repos": ["fork/seed"],
        "search_queries": ["x"],
        "max_search_repos": 10,
        "min_repo_size_kb": 30,
        "min_file_kb": 0.5,
        "max_file_mb": 15,
        "max_files_per_repo": 5,
    }
    stats = github_mai.HarvestStats()
    plan = build_plan(_ctx_stub(), _Api(), config, {}, max_repos=10, stats=stats)

    assert [entry.full_name for entry in plan] == ["student/M3O-211B-25"]
    assert plan[0].institute_number == 3
    assert plan[0].course == 2
    assert plan[0].score > 0
    assert stats.reject_reasons.get("reject_fork") == 1
    assert stats.files_selected == 1


