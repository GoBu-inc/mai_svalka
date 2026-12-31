"""Тесты Milestone 3B (scraper): SubjectIndex с семестрами, classifier gate и закрытый schedule_repo."""
from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

from scraper.ai.classifier import SubjectMatcher, classify_material
from scraper.classify_index import SubjectIndex, detect_semester
from scraper.repository import schedule_repo
from scraper.settings import get_settings


def test_detect_semester_and_subject_index_disambiguation() -> None:
    assert detect_semester("1 сем лабы по физике") == 1
    assert detect_semester("материалы/sem_2/dz1.pdf") == 2
    assert detect_semester("3 семестр термех") == 3
    assert detect_semester("М8О-201БВ-25 весенний семестр") == 4

    idx = SubjectIndex(
        [
            {
                "id": 101,
                "canonical_name": "Введение в авиационную и ракетно-космическую технику",
                "aliases": ["авиация основы"],
                "semesters": [1],
                "institute_numbers": [1],
            },
            {
                "id": 202,
                "canonical_name": "Аэродинамика",
                "aliases": ["авиация основы"],
                "semesters": [5, 6],
                "institute_numbers": [1],
            },
        ]
    )
    # При известном 1-м семестре выбирается ВАРКТ, при 5-м — Аэродинамика.
    sid_1, _name_1, _mode_1 = idx.match("авиация основы", semester=1, institute_number=1)
    assert sid_1 == 101
    sid_5, _name_5, _mode_5 = idx.match("авиация основы", semester=5, institute_number=1)
    assert sid_5 == 202

    # MAI_SLANG_SEED подхватывается автоматически даже без явного алиаса в списке.
    slang_idx = SubjectIndex(
        [{"id": 303, "canonical_name": "Введение в авиационную и ракетно-космическую технику", "aliases": []}]
    )
    assert slang_idx.match("лаба по варкт")[0] == 303


def test_classifier_does_not_auto_approve_umo_or_osh_on_subject_match(tmp_path: Path) -> None:
    called = {"llm": 0}

    class _MockAI:
        last_call_ok = True

        def complete_json(self, system, user, *, stub=None, retries=3):
            called["llm"] += 1
            return {
                "is_educational": False,
                "confidence": 0.95,
                "material_type": "другое",
                "canonical_subject": "new_subject",
                "new_subject_suggestion": None,
                "course": None,
                "institute_number": None,
                "teacher_name": None,
                "clean_title": "Инструкция по охране труда",
            }

    settings = replace(
        get_settings(),
        llm_provider="deepseek",
        deepseek_api_key="test-key",
        redis_url="",
        llm_budget_state=str(tmp_path / "budget.json"),
    )
    matcher = SubjectMatcher([{"id": 5, "canonical_name": "Физика", "aliases": ["физика"]}])
    res = classify_material(
        _MockAI(),
        settings,
        matcher,
        url="https://mai.ru/files/ot_physics.pdf",
        page_title="Инструкция по охране труда в лаборатории физики",
        anchor_text="Охрана труда",
        filename="ot_physics.pdf",
        mime="application/pdf",
        size_bytes=4096,
        page_markdown="Инструкция по технике безопасности и охране труда в кабинете физики.",
    )
    assert called["llm"] == 1
    assert res["is_educational"] is False


def test_schedule_repo_never_inserts_into_subjects(monkeypatch) -> None:
    sql_calls: list[str] = []

    class _DummyRes:
        def first(self):
            return None

    class _FakeDB:
        def execute(self, stmt, params=None):
            sql_calls.append(str(stmt))
            return _DummyRes()

    class _FakeCtx:
        def __enter__(self):
            return _FakeDB()

        def __exit__(self, *a):
            return False

    monkeypatch.setattr(schedule_repo, "session", lambda: _FakeCtx())
    sid, created = schedule_repo.upsert_schedule_subject("Несуществующий спецкурс МАИ")
    assert sid is None and created is False
    assert not any("INSERT INTO subjects" in s for s in sql_calls)
    assert any("INSERT INTO unmapped_subject_candidates" in s for s in sql_calls)
