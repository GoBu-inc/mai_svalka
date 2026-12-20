"""Валидация «грязных» JSON-ответов LLM."""
from scraper.ai.client import DeepSeekJSON, find_json_object, parse_llm_json
from scraper.ai.schemas import MATERIAL_TYPE_TO_DB, MaterialClassification, TeacherProfileLLM


def test_find_json_object_ignores_text_around():
    raw = 'Вот ответ: {"a": 1, "b": {"c": "}"}} надеюсь помог'
    assert find_json_object(raw) == '{"a": 1, "b": {"c": "}"}}'


def test_parse_llm_json_strips_markdown_fence():
    raw = '```json\n{"is_educational": true, "confidence": 0.9}\n```'
    parsed = parse_llm_json(raw)
    assert parsed is not None
    assert parsed["is_educational"] is True


def test_parse_llm_json_returns_none_for_garbage():
    assert parse_llm_json("совсем не json") is None


def test_material_classification_normalizes_dirty_values():
    parsed = MaterialClassification.model_validate(
        {
            "is_educational": "true",
            "confidence": "1.5",
            "material_type": "Лабораторная",
            "canonical_subject": "матан",
            "course": "2",
            "institute_number": 13,
            "clean_title": "  Лаба №3\nпо БД  ",
        }
    )
    assert parsed.confidence == 1.0
    assert parsed.material_type == "лаба"
    assert parsed.course == 2
    # вне диапазона 1..12 → None (данные не выдумываем, но и не падаем)
    assert parsed.institute_number is None
    assert parsed.clean_title == "Лаба №3 по БД"
    assert MATERIAL_TYPE_TO_DB["лаба"] == "lab"


def test_material_classification_out_of_range_course_is_none():
    parsed = MaterialClassification.model_validate({"course": "9"})
    assert parsed.course is None


def test_material_classification_unknown_type_falls_back():
    parsed = MaterialClassification.model_validate({"material_type": "что-то новое"})
    assert parsed.material_type == "другое"
    assert parsed.is_educational is False


def test_teacher_profile_normalizes():
    profile = TeacherProfileLLM.model_validate(
        {
            "teaching_style": "Очень строгий теоретик",
            "strictness_score": 9,
            "requirements_summary": "Нужно писать доказательства",
            "exam_tips": "Учить конспект",
            "ai_assistant_instructions": "1) Пиши шаги\n2) Указывай теоремы\n3) Проверяй ответ",
            "confidence": 0.7,
        }
    )
    assert profile.teaching_style == "строгий теоретик"
    assert profile.strictness_score == 5.0
    assert len(profile.ai_assistant_instructions) == 3


def test_teacher_profile_repairs_cyrillic_homoglyph_keys():
    """Реальный кейс ответа LLM: ключ `ai_assистant_instructions` (гомоглифы)."""
    profile = TeacherProfileLLM.model_validate(
        {
            "teaching_style": "практик",
            "strictness_score": 3,
            "requirements_summary": "Требует знания SQL",
            "exam_tips": "Готовиться по конспекту",
            "ai_assистant_instructions": [
                "Акцентируй внимание на нормальных формах.",
                "Проверяй корректность SQL-запросов.",
            ],
            "confidence": 0.6,
        }
    )
    assert len(profile.ai_assistant_instructions) == 2
    assert "нормальных формах" in profile.ai_assistant_instructions[0]


def test_material_classification_repairs_dirty_keys():
    parsed = MaterialClassification.model_validate(
        {
            "is_educational": "да",
            "confidence": 0.8,
            "material_type": "методичка",
            "canonical_subject": "Физика",
            "clean_titlе": "Методичка по физике",
        }
    )
    assert parsed.is_educational is True
    assert parsed.clean_title == "Методичка по физике"


def test_material_type_supports_homework_and_coursework():
    """Расширенные типы: у ДЗ и курсовой собственные категории в materials.type."""
    homework = MaterialClassification.model_validate({"material_type": "Домашнее задание"})
    assert homework.material_type == "дз"
    assert MATERIAL_TYPE_TO_DB["дз"] == "homework"

    coursework = MaterialClassification.model_validate({"material_type": "Курсовая работа"})
    assert coursework.material_type == "курсовая"
    assert MATERIAL_TYPE_TO_DB["курсовая"] == "coursework"

    project = MaterialClassification.model_validate({"material_type": "курсовой проект"})
    assert project.material_type == "курсовая"
    assert MATERIAL_TYPE_TO_DB["курсовая"] == "coursework"



def test_deepseek_json_mode_always_mentions_json():
    """DeepSeek c response_format=json_object требует слово `json` в промпте (иначе HTTP 400)."""
    assert "json" in DeepSeekJSON._ensure_json_word("system", "пользовательский текст").lower()
    # Если JSON уже упомянут в системном промпте — текст пользователя не меняется.
    assert DeepSeekJSON._ensure_json_word("Верни JSON-объект", "user") == "user"
