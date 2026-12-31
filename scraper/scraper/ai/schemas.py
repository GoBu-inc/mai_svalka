"""Pydantic-схемы строгих JSON-ответов LLM (DeepSeek) + мягкая нормализация."""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_validator

import difflib
import re


def _repair_keys(data, expected: list[str]):
    """Чинит имена ключей от LLM: кириллические гомоглифы, опечатки.

    Пример реального поведения LLM: `ai_assистant_instructions`
    (часть букв кириллицей) вместо `ai_assistant_instructions`.
    """
    if not isinstance(data, dict):
        return data
    fixed: dict = {}
    for key, value in data.items():
        lowered = str(key).strip().lower()
        if lowered in expected:
            fixed[lowered] = value
            continue
        matches = difflib.get_close_matches(lowered, expected, n=1, cutoff=0.72)
        fixed[matches[0] if matches else key] = value
    return fixed

MaterialType = Literal[
    "конспект", "контрольная", "лаба", "типовик", "билеты", "методичка",
    "дз", "курсовая", "другое",
]
TeachingStyle = Literal[
    "старая классическая школа", "строгий теоретик", "практик", "лояльный", "смешанный"
]

MATERIAL_TYPE_TO_DB = {
    "конспект": "lecture",
    "контрольная": "test",
    "лаба": "lab",
    "типовик": "test",
    "билеты": "exam",
    "методичка": "other",
    # Фаза 2: у ДЗ и курсовой появились собственные категории дерева знаний.
    "дз": "homework",
    "курсовая": "coursework",
    "другое": "other",
}


# --- Студенческие прозвища преподавателей ------------------------------------

# Прозвища-пустышки не сохраняем (иначе «дед» привяжется к случайному преподавателю).
NICKNAME_STOPWORDS = frozenset(
    {
        "препод", "преподаватель", "препода", "преподша", "учитель", "училка",
        "дед", "деды", "старик", "мужик", "мужики", "дядька", "женщина", "бабка",
        "бабушка", "тетя", "парень", "чел", "муж", "шеф", "товарищ", "гражданин",
    }
)
NICKNAME_LIMIT = 5
_MIN_NICKNAME_LEN = 3
_MAX_NICKNAME_LEN = 30


def normalize_nicknames(value) -> list[str]:
    """Нормализует прозвища от LLM: lower, ё→е, пунктуация, стоп-слова, dedupe.

    Копия политики backend (`app/services/teacher_context.normalize_aliases`):
    scraper не может импортировать backend (правило изоляции от ML).
    """
    if value is None:
        return []
    if isinstance(value, str):
        raw = re.split(r"[,;\n]+", value)
    elif isinstance(value, (list, tuple, set)):
        raw = [str(item) for item in value]
    else:
        raw = [str(value)]

    result: list[str] = []
    for item in raw:
        text_value = str(item).strip().lower().replace("ё", "е")
        text_value = re.sub(r"[^а-яa-z\- ]", "", text_value)
        text_value = re.sub(r"\s+", " ", text_value).strip(" -")
        if not (_MIN_NICKNAME_LEN <= len(text_value) <= _MAX_NICKNAME_LEN):
            continue
        if text_value in NICKNAME_STOPWORDS or text_value.isdigit():
            continue
        if text_value not in result:
            result.append(text_value)
        if len(result) >= NICKNAME_LIMIT:
            break
    return result


# --- Учебные дисциплины преподавателя ----------------------------------------

SUBJECT_LIMIT = 6
_MIN_SUBJECT_LEN = 2
_MAX_SUBJECT_LEN = 80
# Мусор, который модель иногда возвращает вместо дисциплины.
SUBJECT_STOPWORDS = frozenset(
    {
        "разное", "другое", "прочее", "нет", "неизвестно", "не указано",
        "предмет", "предметы", "дисциплина", "дисциплины", "см выше", "различные",
    }
)


def normalize_subjects(value) -> list[str]:
    """Нормализует дисциплины от LLM: trim, 2..80 символов, dedupe, максимум 6.

    Реальные дисциплины МАИ, которых нет в коротком справочнике, **сохраняются**
    («Конструкция РДТТ», «Основы САПР»): близкие к каноническим названия приводит
    к справочнику отдельная функция `canonicalize_subjects`.
    """
    if value is None:
        return []
    if isinstance(value, str):
        raw = re.split(r"[,;\n]+", value)
    elif isinstance(value, (list, tuple, set)):
        raw = [str(item) for item in value]
    else:
        raw = [str(value)]

    result: list[str] = []
    seen: set[str] = set()
    for item in raw:
        text_value = str(item).replace("\u00a0", " ")
        text_value = re.sub(r"\s+", " ", text_value).strip(" \t\"'«».,;:-–—")
        if not (_MIN_SUBJECT_LEN <= len(text_value) <= _MAX_SUBJECT_LEN):
            continue
        if text_value.casefold() in SUBJECT_STOPWORDS:
            continue
        if text_value.isdigit():
            continue
        key = text_value.casefold()
        if key in seen:
            continue
        seen.add(key)
        result.append(text_value)
        if len(result) >= SUBJECT_LIMIT:
            break
    return result


def canonicalize_subjects(names, canonical: list[str] | None) -> list[str]:
    """Приводит близкие названия к каноническим (`cutoff=0.8`), остальные сохраняет.

    Нужно каскадному фильтру: `/tree/subjects/{id}/teachers` матчит
    `teachers.subjects_json @> jsonb_build_array(canonical_name)` — точное совпадение
    строки, поэтому «Физика (механика)» должно стать «Физика».
    """
    canon = [str(item).strip() for item in (canonical or []) if str(item).strip()]
    lookup = {item.casefold(): item for item in canon}
    canon_keys = list(lookup)

    result: list[str] = []
    seen: set[str] = set()
    for name in normalize_subjects(names):
        key = name.casefold()
        target = lookup.get(key)
        if target is None and canon_keys:
            matches = difflib.get_close_matches(key, canon_keys, n=1, cutoff=0.8)
            if matches:
                target = lookup.get(matches[0])
        resolved = target or name
        resolved_key = resolved.casefold()
        if resolved_key in seen:
            continue
        seen.add(resolved_key)
        result.append(resolved)
        if len(result) >= SUBJECT_LIMIT:
            break
    return result


class MaterialClassification(BaseModel):
    """Ответ ИИ-классификатора учебных материалов."""

    is_educational: bool = False
    confidence: float = Field(default=0.0, ge=0, le=1)
    material_type: MaterialType = "другое"
    canonical_subject: str = "new_subject"
    new_subject_suggestion: str | None = None
    course: int | None = Field(default=None, ge=1, le=6)
    institute_number: int | None = Field(default=None, ge=1, le=14)
    teacher_name: str | None = None
    clean_title: str = Field(default="Без названия", min_length=1, max_length=200)

    @field_validator("is_educational", mode="before")
    @classmethod
    def _to_bool(cls, value):
        if isinstance(value, str):
            return value.strip().lower() in {"true", "1", "да", "yes"}
        return bool(value)

    @model_validator(mode="before")
    @classmethod
    def _repair_field_names(cls, data):
        return _repair_keys(
            data,
            [
                "is_educational", "confidence", "material_type", "canonical_subject",
                "new_subject_suggestion", "course", "institute_number", "teacher_name",
                "clean_title",
            ],
        )

    @field_validator("confidence", mode="before")
    @classmethod
    def _clamp_confidence(cls, value):
        try:
            number = float(value)
        except (TypeError, ValueError):
            return 0.0
        return max(0.0, min(1.0, number))

    @field_validator("material_type", mode="before")
    @classmethod
    def _normalize_material_type(cls, value):
        text = str(value or "").strip().lower()
        aliases = {
            "конспект": "конспект", "лекция": "конспект", "лекции": "конспект",
            "контрольная": "контрольная", "кр": "контрольная",
            "лаба": "лаба", "лабораторная": "лаба", "лаб": "лаба",
            "типовик": "типовик", "типовой расчёт": "типовик", "типовой расчет": "типовик",
            "билеты": "билеты", "экзамен": "билеты",
            "методичка": "методичка", "пособие": "методичка",
            "дз": "дз", "домашнее задание": "дз", "домашняя работа": "дз", "домашка": "дз",
            "курсовая": "курсовая", "курсовая работа": "курсовая",
            "курсовой проект": "курсовая", "курсовик": "курсовая",
        }
        return aliases.get(text, "другое")

    @field_validator("clean_title", mode="before")
    @classmethod
    def _clean_title(cls, value):
        text = str(value or "").strip().replace("\n", " ")
        return (text or "Без названия")[:200]

    @field_validator("course", mode="before")
    @classmethod
    def _course_or_none(cls, value):
        try:
            number = int(str(value).strip())
        except (TypeError, ValueError):
            return None
        return number if 1 <= number <= 6 else None

    @field_validator("institute_number", mode="before")
    @classmethod
    def _institute_or_none(cls, value):
        try:
            number = int(str(value).strip())
        except (TypeError, ValueError):
            return None
        return number if (1 <= number <= 12 or number == 14) else None


class TeacherProfileLLM(BaseModel):
    """Ответ ИИ-профилировщика преподавателя."""

    teaching_style: TeachingStyle = "смешанный"
    strictness_score: float = Field(default=3.0, ge=1, le=5)
    requirements_summary: str = Field(default="", max_length=1200)
    exam_tips: str = Field(default="", max_length=1200)
    ai_assistant_instructions: list[str] = Field(default_factory=list, max_length=6)
    # Студенческие прозвища («чеча») — только те, что явно встречаются в отзывах.
    nicknames: list[str] = Field(default_factory=list, max_length=NICKNAME_LIMIT)
    # Дисциплины преподавателя: канонические названия или аккуратные реальные.
    subjects: list[str] = Field(default_factory=list, max_length=SUBJECT_LIMIT)
    confidence: float = Field(default=0.5, ge=0, le=1)

    @model_validator(mode="before")
    @classmethod
    def _repair_field_names(cls, data):
        return _repair_keys(
            data,
            [
                "teaching_style", "strictness_score", "requirements_summary",
                "exam_tips", "ai_assistant_instructions", "nicknames", "subjects",
                "confidence",
            ],
        )

    @field_validator("nicknames", mode="before")
    @classmethod
    def _normalize_nicknames(cls, value):
        return normalize_nicknames(value)

    @field_validator("subjects", mode="before")
    @classmethod
    def _normalize_subjects_field(cls, value):
        return normalize_subjects(value)

    @field_validator("teaching_style", mode="before")
    @classmethod
    def _normalize_style(cls, value):
        text = str(value or "").strip().lower()
        allowed = {
            "старая классическая школа", "строгий теоретик", "практик",
            "лояльный", "смешанный",
        }
        if text in allowed:
            return text
        if "классич" in text:
            return "старая классическая школа"
        if "строг" in text or "теорет" in text:
            return "строгий теоретик"
        if "практ" in text:
            return "практик"
        if "лояльн" in text or "добр" in text or "мягк" in text:
            return "лояльный"
        return "смешанный"

    @field_validator("strictness_score", mode="before")
    @classmethod
    def _clamp_strictness(cls, value):
        try:
            number = float(value)
        except (TypeError, ValueError):
            return 3.0
        return max(1.0, min(5.0, number))

    @field_validator("ai_assistant_instructions", mode="before")
    @classmethod
    def _normalize_instructions(cls, value):
        if isinstance(value, str):
            items = [line.strip(" -•\t") for line in value.splitlines()]
        elif isinstance(value, (list, tuple)):
            items = [str(item).strip(" -•\t") for item in value]
        else:
            items = []
        return [item[:220] for item in items if len(item) >= 5][:4]
