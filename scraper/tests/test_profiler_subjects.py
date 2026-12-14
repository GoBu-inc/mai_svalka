"""Дисциплины преподавателя: нормализация, каноникализация и профиль (офлайн).

Запуск: `docker compose exec scraper python -m pytest tests/test_profiler_subjects.py -q`
"""
from scraper.ai.profiler import build_profile
from scraper.ai.prompts import STUB_PROFILE, build_profiler_system, build_profiler_user
from scraper.ai.schemas import (
    TeacherProfileLLM,
    canonicalize_subjects,
    normalize_subjects,
)

CANON = ["Базы данных", "Программирование", "Теоретическая механика", "Физика"]


class _FakeAI:
    """Заглушка LLM: отдаёт заранее заданный JSON, без сети."""

    available = False

    def __init__(self, payload: dict) -> None:
        self.payload = payload

    def complete_json(self, system: str, user: str, stub: dict | None = None) -> dict:
        return dict(self.payload)


def test_normalize_subjects_trims_and_dedupes():
    assert normalize_subjects(["  Физика ", "физика", "ФИЗИКА"]) == ["Физика"]


def test_normalize_subjects_keeps_real_disciplines_and_drops_junk():
    raw = ["Конструкция РДТТ", "разное", "", "я", "12", "«Основы САПР»"]
    assert normalize_subjects(raw) == ["Конструкция РДТТ", "Основы САПР"]


def test_normalize_subjects_accepts_string_and_caps_at_six():
    names = ["Физика", "Механика", "Оптика", "Электроника", "САПР", "РДТТ", "Лишнее"]
    result = normalize_subjects(", ".join(names))
    assert len(result) == 6
    assert result[0] == "Физика"


def test_canonicalize_maps_close_names_to_dictionary():
    # Опечатка и лишние символы должны схлопнуться к каноническому названию.
    assert canonicalize_subjects(["теоретическая механника"], CANON) == [
        "Теоретическая механика"
    ]
    assert canonicalize_subjects(["ПРОГРАММИРОВАНИЕ"], CANON) == ["Программирование"]


def test_canonicalize_keeps_unknown_real_disciplines():
    """Реальные дисциплины МАИ вне справочника НЕ выбрасываются (требование Фазы 5)."""
    result = canonicalize_subjects(["Конструкция РДТТ", "Основы САПР"], CANON)
    assert result == ["Конструкция РДТТ", "Основы САПР"]


def test_canonicalize_dedupes_after_mapping():
    result = canonicalize_subjects(["Физика", "физика"], CANON)
    assert result == ["Физика"]


def test_teacher_profile_parses_subjects():
    profile = TeacherProfileLLM.model_validate(
        {
            "teaching_style": "строгий теоретик",
            "strictness_score": 4,
            "requirements_summary": "Требует обоснования",
            "exam_tips": "Учить теорию",
            "ai_assistant_instructions": ["Пиши шаги решения."],
            "nicknames": ["Чеча"],
            "subjects": ["Конструкция РДТТ", "разное"],
            "confidence": 0.7,
        }
    )
    assert profile.subjects == ["Конструкция РДТТ"]
    assert profile.nicknames == ["чеча"]


def test_stub_profile_has_no_subjects():
    """Stub ничего не выдумывает: предметы берутся только из реального текста."""
    assert TeacherProfileLLM.model_validate(STUB_PROFILE).subjects == []


def test_prompt_lists_canonical_subjects():
    """Статический справочник/схема — в SYSTEM (кэш DeepSeek), динамика — в user."""
    system = build_profiler_system(CANON)
    assert "СПИСОК ДОПУСТИМЫХ ПРЕДМЕТОВ" in system
    assert "- Теоретическая механика" in system
    assert '"subjects"' in system
    prompt = build_profiler_user(
        full_name="Абашев Виктор Михайлович",
        department_code="203",
        academic_degree=None,
        bio=None,
        reviews=["Читает ДиП и конструкцию РДТТ"],
        subjects=CANON,
    )
    assert "СПИСОК ДОПУСТИМЫХ ПРЕДМЕТОВ" not in prompt
    assert "Читает ДиП" in prompt


def test_build_profile_returns_canonical_subjects():
    payload = {
        "teaching_style": "практик",
        "strictness_score": 3,
        "requirements_summary": "Читает конструкцию РДТТ и основы САПР.",
        "exam_tips": "Повторить расчёты.",
        "ai_assistant_instructions": ["Пиши шаги решения.", "Проверяй размерности."],
        "nicknames": ["Абаша"],
        "subjects": ["Конструкция РДТТ", "физика", "Основы САПР"],
        "confidence": 0.7,
    }
    profile = build_profile(
        _FakeAI(payload),
        full_name="Абашев Виктор Михайлович",
        department_code="203",
        academic_degree=None,
        bio=None,
        reviews=[{"raw_text": "Читает ДиП, конструкцию РДТТ, основы САПР", "rating": 5}],
        subjects=CANON,
    )
    assert profile is not None
    assert profile["subjects"] == ["Конструкция РДТТ", "Физика", "Основы САПР"]
    assert profile["nicknames"] == ["абаша"]


def test_build_profile_without_subject_list_keeps_names():
    """Без справочника (например, БД недоступна) названия сохраняются как есть."""
    payload = {
        "teaching_style": "смешанный",
        "strictness_score": 3,
        "requirements_summary": "Ведёт электронику.",
        "exam_tips": "Готовиться по конспекту.",
        "ai_assistant_instructions": ["Пиши шаги решения."],
        "nicknames": [],
        "subjects": ["Электроника"],
        "confidence": 0.5,
    }
    profile = build_profile(
        _FakeAI(payload),
        full_name="Афонин Александр Анатольевич",
        department_code="305",
        academic_degree=None,
        bio=None,
        reviews=[{"raw_text": "Ведёт электронику и микропроцессорную технику", "rating": 4}],
    )
    assert profile is not None
    assert profile["subjects"] == ["Электроника"]
