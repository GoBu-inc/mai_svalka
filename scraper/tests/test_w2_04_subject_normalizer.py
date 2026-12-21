"""Тесты скрапера для Пакета W2-04: нормализатор предметов, SubjectIndex, review_hash."""
from __future__ import annotations

import sys

from scraper.classify_index import SubjectIndex
from scraper.subject_normalizer import (
    AliasEntry,
    SHORT_ACADEMIC_TERMS,
    normalize_alias_key,
    normalize_subject_query,
)
from scraper.teachers.stats import normalize_review_text, review_hash


def test_subject_normalizer_and_no_ml_imports() -> None:
    amap = {
        "матан": AliasEntry("матан", 1, "Математический анализ", "slang", 800),
        "дискретка": AliasEntry("дискретка", 3, "Дискретная математика", "slang", 800),
        "бд": AliasEntry("бд", 8, "Базы данных", "abbr", 700),
    }
    assert normalize_alias_key("Деньги. Кредит. Банки") == "деньги кредит банки"
    assert normalize_alias_key("Программирование на C++") == "программирование на c++"
    assert "бд" in SHORT_ACADEMIC_TERMS and "ос" in SHORT_ACADEMIC_TERMS

    r1 = normalize_subject_query("матан", amap)
    assert r1.subject_id == 1 and r1.skip_llm_keywords is True
    r2 = normalize_subject_query("дискретка", amap)
    assert r2.subject_id == 3 and r2.skip_llm_keywords is True

    for forbidden in ("torch", "sentence_transformers", "transformers", "app"):
        assert forbidden not in sys.modules, f"Forbidden module imported: {forbidden}"


def test_subject_index_uses_normalized_aliases() -> None:
    idx = SubjectIndex(
        [
            {"id": 1, "canonical_name": "Математический анализ", "aliases": ["матан", "матану", "матанализ"]},
            {"id": 21, "canonical_name": "Материаловедение", "aliases": ["материалы"]},
        ]
    )
    assert idx.match("конспект по матану", min_len=4)[0] == 1
    assert idx.match("учебные материалы", min_len=4)[0] is None


def test_review_hash_dedup_by_teacher_id_and_norm_text() -> None:
    h1 = review_hash(
        source_url="https://mai-sten.online/t/1",
        teacher_name="Иванов Иван",
        text="Отличный   преподаватель,\nвсё понятно объясняет!",
        review_date="2024-01-10",
        teacher_id=42,
    )
    h2 = review_hash(
        source_url="https://mai-sten.online/t/1?page=2",
        teacher_name="Иванов И. И.",
        text="отличный преподаватель, все понятно обьясняет!".replace("обьясняет", "объясняет"),
        review_date=None,
        teacher_id=42,
    )
    h3 = review_hash(
        source_url="https://mai-sten.online/t/2",
        teacher_name="Петров Пётр",
        text="Отличный преподаватель, всё понятно объясняет!",
        review_date="2024-01-10",
        teacher_id=99,
    )
    assert normalize_review_text("  Ёжик   и\tкот ") == "ежик и кот"
    assert h1 == h2
    assert h1 != h3
