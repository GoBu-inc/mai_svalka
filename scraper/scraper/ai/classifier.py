"""ИИ-классификатор найденных файлов: учебный материал или мусор."""
from __future__ import annotations

import difflib
from typing import Any
from urllib.parse import urlsplit

from ..logging_setup import get_logger
from ..settings import Settings
from .client import GigaChatJSON
from .material_type_hint import infer_type_from_title
from .prompts import CLASSIFIER_SYSTEM, STUB_CLASSIFICATION, build_classifier_user
from .schemas import MATERIAL_TYPE_TO_DB, MaterialClassification

logger = get_logger("ai.classifier")


def is_trusted_domain(url: str, domains: tuple[str, ...] | list[str]) -> bool:
    """Хост файла относится к официальному домену МАИ (`mai.ru`, `institutes.mai.ru`)."""
    host = (urlsplit(url).hostname or "").lower()
    if not host:
        return False
    for domain in domains or ():
        domain = str(domain).lower().lstrip(".").strip()
        if domain and (host == domain or host.endswith("." + domain)):
            return True
    return False


def auto_approve_threshold(settings: Settings, url: str) -> float:
    """Порог автопубликации: ниже для файлов с официальных доменов вуза."""
    if is_trusted_domain(url, settings.trusted_domains):
        return min(settings.auto_approve_confidence, settings.auto_approve_confidence_official)
    return settings.auto_approve_confidence


class SubjectMatcher:
    """Приводит название предмета от LLM к справочнику `subjects` (канон или алиас)."""

    def __init__(self, subjects: list[dict[str, Any]]) -> None:
        self.canonical = [str(s.get("canonical_name") or "") for s in subjects]
        self.alias_map: dict[str, str] = {}
        for subject in subjects:
            name = str(subject.get("canonical_name") or "")
            for alias in subject.get("aliases") or []:
                self.alias_map[str(alias).lower().strip()] = name

    def match(self, raw: str | None) -> str:
        text = (raw or "").strip().lower()
        if not text:
            return "new_subject"
        if text in self.alias_map:
            return self.alias_map[text]

        lowered = {name.lower(): name for name in self.canonical}
        if text in lowered:
            return lowered[text]

        candidates = list(self.alias_map) + list(lowered)
        matches = difflib.get_close_matches(text, candidates, n=1, cutoff=0.75)
        if matches:
            return self.alias_map.get(matches[0]) or lowered[matches[0]]
        return "new_subject"


def classify_material(
    ai: GigaChatJSON,
    settings: Settings,
    matcher: SubjectMatcher,
    *,
    url: str,
    page_title: str,
    anchor_text: str,
    filename: str,
    mime: str,
    size_bytes: int,
    page_markdown: str,
) -> dict[str, Any]:
    """Возвращает нормализованный результат классификации (dict)."""
    stub = dict(STUB_CLASSIFICATION)
    stub["clean_title"] = (filename.rsplit(".", 1)[0] or "Материал")[:200]

    data = ai.complete_json(
        CLASSIFIER_SYSTEM,
        build_classifier_user(
            url=url,
            page_title=page_title,
            anchor_text=anchor_text,
            filename=filename,
            mime=mime,
            size_kb=max(1, size_bytes // 1024),
            subjects=matcher.canonical,
            context=page_markdown,
        ),
        stub=stub,
    )

    try:
        parsed = MaterialClassification.model_validate(data)
    except Exception as exc:  # noqa: BLE001 — «грязный» JSON от модели
        logger.warning("Классификация не прошла валидацию (%s), использую stub", exc)
        parsed = MaterialClassification.model_validate(stub)

    subject_source = (
        parsed.canonical_subject
        if parsed.canonical_subject != "new_subject"
        else (parsed.new_subject_suggestion or "")
    )
    subject = matcher.match(subject_source)

    threshold = auto_approve_threshold(settings, url)
    auto_approve = (
        parsed.is_educational
        and parsed.confidence >= threshold
        and parsed.material_type != "другое"
    )

    # Тип по названию перекрывает ответ модели: «Реферат …» — это report,
    # «Лабораторные работы …» — lab (аудит 12.12.2026, P1-1/P1-2).
    db_type = MATERIAL_TYPE_TO_DB.get(parsed.material_type, "other")
    hinted = infer_type_from_title(parsed.clean_title)
    if hinted and hinted != db_type:
        logger.info(
            "тип по названию перекрыл модель: %s → %s (%s)",
            db_type,
            hinted,
            parsed.clean_title[:80],
        )
        db_type = hinted

    return {
        "is_educational": parsed.is_educational,
        "confidence": parsed.confidence,
        "material_type": parsed.material_type,
        "db_type": db_type,
        "canonical_subject": subject,
        "new_subject_suggestion": parsed.new_subject_suggestion,
        "course": parsed.course,
        "institute_number": parsed.institute_number,
        "teacher_name": parsed.teacher_name,
        "clean_title": parsed.clean_title,
        "auto_approve": auto_approve,
        "auto_approve_threshold": threshold,
    }
