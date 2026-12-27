"""Тесты Фазы F.2 для `scraper` (OWN-03, OWN-04, OWN-06, SCR-002, SCR-004, SCR-006, SCR-010).

Офлайн-сьют без сети, DeepSeek API, БД, ML-библиотек, numpy и fitz.
"""
from __future__ import annotations

import inspect
import io
import sys
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import httpx

from scraper import censorship, maintenance, material_naming, title_quality
from scraper.adapters.base import ArticleItem
from scraper.ai.classifier import SubjectMatcher, classify_material
from scraper.ai.profiler import build_profile
from scraper.ai.prompts import build_classifier_system, build_profiler_system
from scraper.ai.subject_candidates import SubjectCandidateRanker
from scraper.classify_index import GroupIndex, SubjectIndex, detect_institute_number
from scraper.pipeline import articles, censor_gate, materials, staged
from scraper.repository import maintenance_repo, materials_repo
from scraper.settings import get_settings
from scraper.teachers.normalize import normalize_fio


def _synthetic_subjects(total: int = 1654) -> list[dict]:
    """1 654 синтетических предмета (включая «Физика» и «Математический анализ» в конце)."""
    items: list[dict] = []
    for idx in range(1, total - 3):
        items.append(
            {
                "id": idx,
                "canonical_name": f"Академический курс {idx:04d}",
                "aliases": [f"курс {idx}", f"ак{idx}"],
            }
        )
    items.extend(
        [
            {"id": total - 3, "canonical_name": "Другое", "aliases": ["разное"]},
            {
                "id": total - 2,
                "canonical_name": "Математический анализ",
                "aliases": ["матан", "пределы", "интегралы"],
            },
            {
                "id": total - 1,
                "canonical_name": "Теоретическая механика",
                "aliases": ["термех", "статика", "кинематика"],
            },
            {
                "id": total,
                "canonical_name": "Физика",
                "aliases": ["оптика", "электродинамика", "закон ома"],
            },
        ]
    )
    return items


# --- 1. SubjectCandidateRanker, SubjectMatcher и profiler (SCR-002) ----------


def test_subject_candidate_ranker_pure_python_and_fallback(monkeypatch) -> None:
    subjects = _synthetic_subjects(1654)
    ranker = SubjectCandidateRanker(subjects)
    ranked = ranker.rank(
        "Конспект лекций по оптике и электродинамике, закон Ома, физика",
        top_k=24,
        must_include=("Теоретическая механика",),
    )
    names = [item["canonical_name"] for item in ranked]
    assert 1 <= len(ranked) <= 24
    assert "Другое" not in names
    assert "Физика" in names
    assert "Теоретическая механика" in names

    # При недоступном ML_SERVICE_URL тихий фолбэк на лексико-триграммный скоринг
    monkeypatch.setenv("ML_SERVICE_URL", "http://127.0.0.1:1")
    ranked_fb = ranker.rank("Интегралы и пределы, матан", top_k=20)
    assert "Математический анализ" in [item["canonical_name"] for item in ranked_fb]
    assert "numpy" not in sys.modules and "torch" not in sys.modules


def test_classifier_prompt_under_3500_and_resolves_subject_id(tmp_path: Path) -> None:
    subjects = _synthetic_subjects(1654)
    matcher = SubjectMatcher(subjects)
    sys_prompt = build_classifier_system(matcher.reference)
    assert len(sys_prompt) <= 3500, f"system prompt слишком длинный: {len(sys_prompt)}"

    captured: dict[str, str] = {}

    class _CaptureAI:
        last_call_ok = True

        def complete_json(self, system: str, user: str, *, stub=None, retries=3):
            captured["system"] = system
            captured["user"] = user
            return {
                "is_educational": True,
                "confidence": 0.88,
                "material_type": "конспект",
                "canonical_subject": "Физика",
                "new_subject_suggestion": None,
                "course": 1,
                "institute_number": 8,
                "teacher_name": None,
                "clean_title": "Конспект по оптике и электродинамике",
            }

    settings = replace(
        get_settings(),
        llm_provider="deepseek",
        deepseek_api_key="test-key",
        redis_url="",
        llm_budget_state=str(tmp_path / "budget.json"),
    )
    res = classify_material(
        _CaptureAI(),
        settings,
        matcher,
        url="https://example.org/doc.pdf",
        page_title="Конспект",
        anchor_text="Скачать",
        filename="optics_notes.pdf",
        mime="application/pdf",
        size_bytes=2048,
        page_markdown="Электродинамика, уравнения Максвелла и оптика. Закон Ома для полной цепи.",
    )
    assert len(captured["system"]) <= 3500
    assert "КАНДИДАТЫ ПРЕДМЕТОВ" in captured["user"]
    assert "Физика" in captured["user"]
    assert res["canonical_subject"] == "Физика"
    assert res["subject_id"] == 1654


def test_profiler_no_40_slice_and_finds_f_m_subjects() -> None:
    subjects_60 = [f"Дисциплина {i:02d}" for i in range(1, 61)]
    sys_60 = build_profiler_system(subjects_60)
    assert "- Дисциплина 60" in sys_60

    subjects_1654 = [s["canonical_name"] for s in _synthetic_subjects(1654) if s["canonical_name"] != "Другое"]
    captured: dict[str, str] = {}

    class _CaptureProfileAI:
        available = True

        def complete_json(self, system: str, user: str, stub=None):
            captured["system"] = system
            captured["user"] = user
            return {
                "teaching_style": "практик",
                "strictness_score": 3,
                "requirements_summary": "Ведёт физику и математический анализ.",
                "exam_tips": "Решать задачи.",
                "ai_assistant_instructions": ["Поясняй шаги."],
                "nicknames": [],
                "subjects": ["Физика", "Математический анализ"],
                "confidence": 0.85,
            }

    profile = build_profile(
        _CaptureProfileAI(),
        full_name="Иванов Пётр Сергеевич",
        department_code="806",
        academic_degree="доцент",
        bio="Читает курсы: Физика и Математический анализ на 1-2 курсах.",
        reviews=[{"raw_text": "Отлично объясняет матан и физику.", "rating": 5}],
        subjects=subjects_1654,
    )
    assert profile is not None
    combined = f"{captured.get('system', '')}\n{captured.get('user', '')}"
    assert "Физика" in combined and "Математический анализ" in combined
    assert "Физика" in profile["subjects"] and "Математический анализ" in profile["subjects"]


# --- 2. classify_index и teachers/normalize (SCR-006) -------------------------


def test_classify_index_institute_and_group_precision() -> None:
    for false_text in (
        "варианты 23 и 14",
        "проекций и 3D моделей",
        "упражнения 4.1.1 и 4.1.2",
        "задачи и 12 примеров",
    ):
        assert detect_institute_number(false_text) is None, false_text

    assert detect_institute_number("И4/Лекции/конспект.pdf") == 4
    assert detect_institute_number("Материалы Институт № 8 МАИ") == 8
    assert detect_institute_number("И-3_лабы") == 3

    g_index = GroupIndex(
        [
            {"code": "М10О-201Б-23", "number": 10, "course": 2, "institute_id": 10},
            {"code": "М10О-202Б-23", "number": 10, "course": 2, "institute_id": 10},
            {"code": "М8О-201Б-23", "number": 8, "course": 2, "institute_id": 8},
            {"code": "М8О-201М-23", "number": 8, "course": 2, "institute_id": 8},
        ]
    )
    assert bool(g_index) is True
    assert g_index.match("М8О-201Б-24") == (8, 2, "М8О-201Б-23")
    assert g_index.match("М8О-201М-24") == (8, 2, "М8О-201М-23")
    assert g_index.match("М8О-201С-23") != (8, 2, "М8О-201Б-23")
    assert g_index.match("М10О-201Б-24") == (10, 2, "М10О-201Б-23")
    assert g_index.match("М10О-202Б-24") == (10, 2, "М10О-202Б-23")


def test_normalize_fio_filters_non_persons_and_keeps_valid() -> None:
    for bad in (
        "Республика Бурятия",
        "Доска Нет",
        "Кафедра Физики",
        "Анатолий Васильевич",
        "Алексея Аркадьевича",
    ):
        assert normalize_fio(bad) is None, f"ожидался None для {bad!r}"

    for good in ("Богданович Иван", "Петрович Алексей", "Чечиков", "Чечиков А.Б."):
        parsed = normalize_fio(good)
        assert parsed is not None and parsed.surname, f"ложный отсев {good!r}"


# --- 3. Цензура, CJK и паритет нейминга в scraper (CORE-105, SCR-010, CAT-010)


def test_scraper_censorship_articles_censor_gate_and_staged(monkeypatch, tmp_path: Path) -> None:
    # CORE-105: голые гомоглифные домены
    for bad_dom in ("pоrnhub.com/video", "1хbet.com", "mаi.ru/?to=https://evil.com"):
        assert censorship.check_text(bad_dom).action != censorship.ACTION_ALLOW, bad_dom

    # SCR-010: articles.py проверяет дальше 50_000 символов
    saved: list[dict] = []
    monkeypatch.setattr(articles.repository, "upsert_article", lambda **kw: saved.append(kw) or True)
    long_ok = ("Учебный конспект по физике. " * 2500)[:55_000]
    tail_spam = long_ok + "\nПодробности на https://bit.ly/hidden_tail"
    assert articles.save_article(ArticleItem(url="https://mai.ru/long", title="Физика", markdown=tail_spam), 1) is False
    assert len(saved) == 0

    # SCR-010: censor_gate cp1251
    cp_bytes = "Конспект лекций по математическому анализу".encode("cp1251")
    preview = censor_gate.extract_text_preview(cp_bytes, filename="notes.txt")
    assert "математическому анализу" in preview

    # CAT-007: CJK-мусор отсеивается через title_quality
    cjk_100k = "一二三四五六七八九十" * 5000
    is_junk, reason = title_quality.is_junk_text_content(cjk_100k, filename="dump.txt")
    assert is_junk and reason == "cjk_corrupt_binary"

    # SCR-010: staged передаёт allow_profanity_override=True при manual_override, а hard_block отклоняет
    rel_prof = "in/prof_ovr.txt"
    p_prof = tmp_path / rel_prof
    p_prof.parent.mkdir(parents=True, exist_ok=True)
    p_prof.write_text("Учебный конспект по матану", encoding="utf-8")

    rel_hard = "in/hard_ovr.txt"
    p_hard = tmp_path / rel_hard
    p_hard.parent.mkdir(parents=True, exist_ok=True)
    p_hard.write_text("казино 1xbet промокод", encoding="utf-8")

    items = [
        {
            "id": 10, "title": "Конспект хуйня", "filename": "prof.txt", "mime_type": "text/plain",
            "file_sha256": "d" * 64, "payload_json": {"staging_path": rel_prof},
            "ai_classification": {"manual_override": {"canonical_subject": "Физика"}},
        },
        {
            "id": 11, "title": "Конспект", "filename": "hard.txt", "mime_type": "text/plain",
            "file_sha256": "e" * 64, "payload_json": {"staging_path": rel_hard},
            "ai_classification": {"manual_override": {"canonical_subject": "Физика"}},
        },
    ]
    statuses: list[tuple[int, str, str | None]] = []
    ingested_calls: list[dict] = []
    monkeypatch.setattr(staged.repository, "approved_staged_items", lambda limit=10: items)
    monkeypatch.setattr(staged.repository, "set_moderation_status", lambda iid, st, note=None: statuses.append((iid, st, note)))
    monkeypatch.setattr(staged.repository, "mark_item_ingested", lambda *a, **k: None)
    monkeypatch.setattr(staged, "ingest_file", lambda *a, **k: ingested_calls.append(dict(k)) or {"material_id": 888})

    settings = replace(get_settings(), tg_staging_dir=str(tmp_path), tg_staging_max_mb=100)
    done = staged.ingest_approved_staged(settings, limit=10)
    assert done == 1
    assert len(ingested_calls) == 1 and ingested_calls[0].get("allow_profanity_override") is True
    assert any(iid == 11 and st == "rejected" for iid, st, _ in statuses)

    # Проверка allow_profanity_override в materials.ingest_file:
    # мат маскируется и проходит, а hard_block и spam_links блокируются
    sent_titles: list[str] = []

    def _ok_handler(request: httpx.Request) -> httpx.Response:
        sent_titles.append(request.content.decode("utf-8", errors="ignore"))
        return httpx.Response(200, json={"material_id": 999})

    real_client = httpx.Client
    monkeypatch.setattr(materials.httpx, "Client", lambda *a, **k: real_client(transport=httpx.MockTransport(_ok_handler)))
    res_ovr = materials.ingest_file(
        get_settings(), fileobj=io.BytesIO(b"clean"), filename="a.txt", mime="text/plain",
        title="Конспект хуйня", description="описание", discipline="Физика",
        institute="", course=1, teacher="", db_type="lecture", source_url="",
        sha256="f" * 64, allow_profanity_override=True,
    )
    assert res_ovr is not None and res_ovr.get("material_id") == 999
    assert sent_titles and "хуйн" not in sent_titles[0]

    for bad_title in ("Конспект https://bit.ly/x", "казино 1xbet промокод"):
        res_blk = materials.ingest_file(
            get_settings(), fileobj=io.BytesIO(b"clean"), filename="b.txt", mime="text/plain",
            title=bad_title, description="описание", discipline="Физика",
            institute="", course=1, teacher="", db_type="lecture", source_url="",
            sha256="0" * 64, allow_profanity_override=True,
        )
        assert res_blk is not None and res_blk.get("censored") is True and res_blk.get("material_id") is None, bad_title


def test_scraper_material_naming_and_materials_repo_dhash() -> None:
    # CAT-010: silent formats & subject_replaces_other паритет + отсев шума
    assert material_naming.fallback_title(
        discipline="Физика", material_type="other", filename="note.md"
    ) == "Физика"
    for bad_t in ("titlepage", "ИвченкоМатвей lr4 prez", "Лекции (№84)", "у меня вот такое есть"):
        cleaned_t, _ = material_naming.clean_material_fields(
            title=bad_t, description="", discipline="Физика", material_type="lecture", filename="scan.pdf"
        )
        assert cleaned_t != bad_t and "Физика" in cleaned_t, (bad_t, cleaned_t)

    # SCR-001 + SCR-010: duplicate_material_pairs использует b0..b6 при max_distance <= 6
    src = inspect.getsource(materials_repo.duplicate_material_pairs)
    assert "..extract.image_dedup" in src
    assert "b0" in src and "b6" in src


# --- 4. Защита карантина жалоб (SCR-004) --------------------------------------


def test_scr_004_reports_quarantine_and_wrong_meta_matching(monkeypatch) -> None:
    assert "reports maintenance:" in maintenance_repo.LOCKED_QUARANTINE_NOTE_PREFIXES
    assert "reports maintenance:" in maintenance_repo.VISION_AUDIT_CANDIDATES_SQL
    open_sql = inspect.getsource(maintenance_repo.open_report_rows)
    assert "subject_id" in open_sql

    # wrong_meta: старый title/discipline="Физика" НЕ должен подавлять LLM-пересмотр,
    # когда жалоба студента указывает на "Теоретическая механика" или нематчится в report_description.
    rows = [
        {
            "report_id": 701,
            "material_id": 801,
            "category": "wrong_meta",
            "report_description": "На самом деле это теоретическая механика, а не физика!",
            "title": "Конспект по физике",
            "description": "Физика",
            "discipline": "Физика",
            "subject_id": 2,
            "type": "lecture",
            "chunk_count": 5,
        }
    ]
    subjects = [
        {"id": 2, "canonical_name": "Физика", "aliases": ["физика"]},
        {"id": 3, "canonical_name": "Теоретическая механика", "aliases": ["термех"]},
    ]
    applied_updates: list[tuple[int, dict]] = []
    report_statuses: list[tuple[int, str]] = []

    monkeypatch.setattr(maintenance.repository, "open_report_rows", lambda limit=20: rows)
    monkeypatch.setattr(maintenance.repository, "list_subjects", lambda: subjects)
    monkeypatch.setattr(
        maintenance.repository,
        "update_material_meta_fields",
        lambda mid, upd: applied_updates.append((mid, dict(upd))) or {"changes": upd},
    )
    monkeypatch.setattr(
        maintenance.repository,
        "set_report_status",
        lambda rid, st, **_k: report_statuses.append((rid, st)),
    )

    class _NoCallAI:
        available = True

        def complete_json(self, *a, **k):
            raise AssertionError("Жалоба уже содержит «теоретическая механика»")

    stats = maintenance.run_reports(get_settings(), limit=5, dry_run=False, ai=_NoCallAI())
    assert stats["metadata_fixed"] == 1
    assert applied_updates and applied_updates[0][1].get("subject_id") == 3
    assert (701, "auto_fixed") in report_statuses

    # Случай 2: report_description не содержит предмет → старый discipline="Физика" НЕ блокирует вызов LLM
    rows[0]["report_description"] = "Неверно указан предмет, проверьте документ!"
    llm_called = {"n": 0}

    class _FixAI:
        available = True

        def complete_json(self, *a, **k):
            llm_called["n"] += 1
            return {"verdict": "study", "subject": "Теоретическая механика", "type": "lecture", "confidence": 0.92}

    applied_updates.clear()
    report_statuses.clear()
    stats2 = maintenance.run_reports(get_settings(), limit=5, dry_run=False, ai=_FixAI())
    assert llm_called["n"] == 1
    assert stats2["metadata_fixed"] == 1
    assert applied_updates[0][1].get("subject_id") == 3
