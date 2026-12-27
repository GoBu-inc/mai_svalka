"""ИИ-профилировщик преподавателя: bio + отзывы → строгий JSON → досье."""
from __future__ import annotations

from typing import Any

from ..logging_setup import get_logger
from .client import DeepSeekJSON
from .prompts import (
    PROFILER_SYSTEM,
    STUB_PROFILE,
    build_profiler_system,
    build_profiler_user,
)
from .schemas import TeacherProfileLLM, canonicalize_subjects
from .subject_candidates import CORE_DISCIPLINES, SubjectCandidateRanker

logger = get_logger("ai.profiler")

FALLBACK_INSTRUCTIONS = [
    "Оформляй решение по шагам, с пояснением каждого перехода.",
    "Явно указывай используемые теоремы/формулы и условия их применимости.",
    "Проверяй размерности и граничные случаи в конце решения.",
]


def _heuristic_strictness(reviews: list[dict[str, Any]]) -> float:
    ratings = [float(r["rating"]) for r in reviews if r.get("rating") is not None]
    if not ratings:
        return 3.0
    average = sum(ratings) / len(ratings)
    # 5 звёзд «легко сдавать» → низкая строгость
    return round(max(1.0, min(5.0, 6.0 - average)), 1)


def build_profile(
    ai: DeepSeekJSON,
    *,
    full_name: str,
    department_code: str | None,
    academic_degree: str | None,
    bio: str | None,
    reviews: list[dict[str, Any]],
    subjects: list[str] | None = None,
) -> dict[str, Any] | None:
    """Возвращает поля для teachers (без reviews_hash) или None, если профиль бесполезен.

    `subjects` — канонические названия из справочника `subjects` (24 предмета):
    они попадают в промпт как «допустимые», а ответ модели каноникализируется
    (difflib 0.8). Дисциплины, которых в справочнике нет, сохраняются как есть —
    иначе реальные курсы МАИ («Конструкция РДТТ») терялись бы.
    """
    review_texts = [str(r.get("raw_text") or "") for r in reviews if r.get("raw_text")]
    canonical_subjects = [str(item).strip() for item in (subjects or []) if str(item).strip()]
    max_chars = int(getattr(getattr(ai, "settings", None), "llm_max_input_chars", 3000) or 3000)

    candidate_subjects: list[str] | None = None
    if not canonical_subjects:
        system_prompt = PROFILER_SYSTEM
    elif len(canonical_subjects) <= 40:
        system_prompt = build_profiler_system(canonical_subjects)
    else:
        system_prompt = build_profiler_system(list(CORE_DISCIPLINES))
        ranker = SubjectCandidateRanker(
            [{"canonical_name": name} for name in canonical_subjects]
        )
        rank_ctx = " ".join(
            part
            for part in (department_code or "", academic_degree or "", bio or "", *review_texts[:10])
            if part
        )
        candidate_subjects = ranker.rank_names(rank_ctx, top_k=40)

    data = ai.complete_json(
        system_prompt,
        build_profiler_user(
            full_name=full_name,
            department_code=department_code,
            academic_degree=academic_degree,
            bio=bio,
            reviews=review_texts,
            candidate_subjects=candidate_subjects,
            max_input_chars=max_chars,
        ),
        stub=STUB_PROFILE,
    )

    # Стоп-кран/недоступность LLM: не сохраняем stub-досье с выдуманными полями.
    if getattr(ai, "last_call_ok", True) is False:
        logger.warning("Досье не обновлено: DeepSeek недоступен или сработал дневной стоп-кран")
        return None

    try:
        parsed = TeacherProfileLLM.model_validate(data)
    except Exception as exc:  # noqa: BLE001
        logger.warning("Профиль не прошёл валидацию (%s), использую stub", exc)
        parsed = TeacherProfileLLM.model_validate(STUB_PROFILE)

    logger.debug("Ответ профилировщика: %r", data)

    instructions = list(parsed.ai_assistant_instructions)
    if not instructions:
        # Модель не вернула массив — выводим инструкции из её же выводов (специфично для препода).
        if parsed.requirements_summary:
            instructions.append(
                f"Учитывай требования преподавателя: {parsed.requirements_summary[:200]}"
            )
        if parsed.exam_tips:
            instructions.append(
                f"Готовь к сдаче с учётом: {parsed.exam_tips[:200]}"
            )
        instructions.append("Оформляй решение по шагам с пояснением каждого перехода.")
    if not instructions:
        instructions = FALLBACK_INSTRUCTIONS[:3]

    formatted = "\n".join(f"{index}) {text}" for index, text in enumerate(instructions[:4], start=1))

    summary = parsed.requirements_summary.strip()
    tips = parsed.exam_tips.strip()
    if not summary and not tips and not review_texts:
        return None

    if not summary and review_texts:
        summary = "Основное из отзывов: " + " ".join(text[:200] for text in review_texts[:3])

    return {
        "teaching_style": parsed.teaching_style,
        "strictness_score": parsed.strictness_score
        if ai.available
        else _heuristic_strictness(reviews),
        "requirements_summary": summary[:1200] or None,
        "exam_tips": tips[:1200] or None,
        "ai_assistant_instructions": formatted[:2000],
        # Прозвища мёржатся с существующими `teachers.aliases` (repository.save_profile).
        "nicknames": list(parsed.nicknames),
        # Дисциплины мёржатся с `teachers.subjects_json` (repository.save_profile).
        "subjects": canonicalize_subjects(parsed.subjects, canonical_subjects),
    }
