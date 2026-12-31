"""ИИ-классификатор найденных файлов: учебный материал или мусор.

Фаза 19 — жёсткая экономия токенов:
1. Сначала ВСЕГДА бесплатные правила: `SubjectIndex` по имени файла, пути
   GitHub/URL, названию ветки Telegram (`topic_title`), заголовку/подписи.
2. Если предмет уверенно определён (`confidence >= 0.7`) — DeepSeek НЕ вызывается.
3. Иначе DeepSeek (`deepseek-flash`): Thinking Mode выключен (`reasoning_effort=none`),
   `max_tokens=LLM_MAX_OUTPUT_TOKENS`, в промпт идёт только начало текста до
   `LLM_MAX_INPUT_CHARS=3000` символов (никогда полный текст книги).
"""
from __future__ import annotations

import difflib
import re
from typing import Any
from urllib.parse import urlsplit

from ..classify_index import SubjectIndex
from ..logging_setup import get_logger
from ..settings import Settings
from ..title_quality import (
    is_cover_page_only,
    is_garbage_or_broken_title,
    is_junk_text_content,
    normalize_homoglyphs_and_nfkc,
)
from .client import DeepSeekJSON
from .material_type_hint import infer_type_from_title
from .prompts import (
    CLASSIFIER_SYSTEM,
    STUB_CLASSIFICATION,
    build_classifier_system,
    build_classifier_user,
)
from .schemas import MATERIAL_TYPE_TO_DB, MaterialClassification
from .subject_candidates import CORE_DISCIPLINES, SubjectCandidateRanker

logger = get_logger("ai.classifier")

#: Порог уверенности бесплатных правил: >= 0.7 — DeepSeek не вызывается.
FREE_SUBJECT_CONFIDENCE = 0.85
FREE_SUBJECT_THRESHOLD = 0.7

_ADMIN_GATE_RE = re.compile(
    r"(?i)(?:приказ\w*\s+(?:умо|ректора|об\s+утверждении)|охрана\s+труда|пожарн\w+\s+безопасност"
    r"|техник[аи]\s+безопасност|\bфгос\b|образовательн\w*\s+стандарт|устав\s+(?:вуза|института|маи)"
    r"|положение\s+о\s+|тариф[ыа]?\b|расписани[ея]\s+(?:занятий|экзаменов)|ведомост[ьи]\s+(?:оценок|баллов)"
    r"|аккредитац|сведения\s+об\s+образовательной|инструктаж\s+по\s+)"
)


def _needs_llm_educational_gate(
    *,
    filename: str,
    page_title: str,
    anchor_text: str,
    page_markdown: str,
) -> bool:
    """True — SubjectIndex совпал, но заголовок/сниппет похож на УМО/ОТ/ФГОС/пустышку."""
    meta = normalize_homoglyphs_and_nfkc(
        " ".join(p for p in (page_title, anchor_text, filename) if p)
    )
    snippet = normalize_homoglyphs_and_nfkc(str(page_markdown or "")[:3000])
    if _ADMIN_GATE_RE.search(meta) or _ADMIN_GATE_RE.search(snippet):
        return True
    if snippet:
        is_junk, _ = is_junk_text_content(snippet, title=page_title, filename=filename)
        if is_junk or is_cover_page_only(snippet):
            return True
    elif is_garbage_or_broken_title(page_title) and not anchor_text.strip():
        return True
    return False

_DB_TO_MATERIAL = {
    "lecture": "конспект",
    "lab": "лаба",
    "exam": "билеты",
    "test": "контрольная",
    "homework": "дз",
    "coursework": "курсовая",
    "report": "другое",
    "other": "методичка",
}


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
    """Справочник предметов: матч LLM-ответа, бесплатный SubjectIndex и компактная ссылка."""

    def __init__(self, subjects: list[dict[str, Any]]) -> None:
        self.subjects = list(subjects or [])
        self.canonical = [str(s.get("canonical_name") or "") for s in self.subjects]
        self.alias_map: dict[str, str] = {}
        self._id_by_name: dict[str, int] = {}
        for subject in self.subjects:
            name = str(subject.get("canonical_name") or "")
            for alias in subject.get("aliases") or []:
                self.alias_map[str(alias).lower().strip()] = name
            if name and subject.get("id") is not None:
                try:
                    self._id_by_name.setdefault(name.lower(), int(subject["id"]))
                except (TypeError, ValueError):
                    pass
        self.index = SubjectIndex(self.subjects)
        self.ranker = SubjectCandidateRanker(self.subjects)
        # Компактный статический справочник для system-промпта: при <= 25 предметах
        # оставляем переданные канонические названия, при > 25 (1654+ предметов) —
        # статический CORE_DISCIPLINES (<= 25), чтобы system-промпт оставался <= 3500 симв.
        if len(self.subjects) <= 25:
            self.reference = [
                str(item.get("canonical_name") or "").strip()
                for item in self.subjects
                if str(item.get("canonical_name") or "").strip()
            ]
        else:
            self.reference = list(CORE_DISCIPLINES[:25])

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

    def subject_id_for(self, name: str | None) -> int | None:
        """id предмета по каноническому названию/алиасу (для автохила)."""
        text = str(name or "").strip().lower()
        if not text:
            return None
        canonical = self.alias_map.get(text) or text
        return self._id_by_name.get(canonical.lower())

    def match_free(self, *texts: str | None) -> dict[str, Any]:
        """Бесплатный матч предмета по SubjectIndex: точный/алиасный/по основе."""
        subject_id, canonical, mode = self.index.match(*texts)
        if subject_id:
            return {
                "subject_id": int(subject_id),
                "canonical_subject": canonical,
                "confidence": FREE_SUBJECT_CONFIDENCE,
                "mode": mode,
            }
        return {
            "subject_id": None,
            "canonical_subject": "",
            "confidence": 0.0,
            "mode": mode or "none",
        }


def _filename_title(filename: str) -> str:
    stem = str(filename or "").rsplit("/", 1)[-1].rsplit("\\", 1)[-1]
    if "." in stem:
        stem = stem.rsplit(".", 1)[0]
    stem = stem.replace("_", " ").replace("-", " ").strip()
    return stem[:200] or "Материал"


def _rules_classification(
    settings: Settings,
    *,
    url: str,
    page_title: str,
    anchor_text: str,
    filename: str,
    free: dict[str, Any],
) -> dict[str, Any]:
    """Результат без DeepSeek: предмет уверенно найден бесплатными правилами."""
    title = (
        str(page_title or "").strip()
        or str(anchor_text or "").strip()
        or _filename_title(filename)
    )[:200]
    db_type = infer_type_from_title(title) or infer_type_from_title(filename) or "other"
    material_type = _DB_TO_MATERIAL.get(db_type, "методичка")
    confidence = min(0.92, max(float(free.get("confidence") or 0.0), FREE_SUBJECT_CONFIDENCE))
    threshold = auto_approve_threshold(settings, url)
    auto_approve = confidence >= threshold and material_type != "другое"
    return {
        "is_educational": True,
        "confidence": round(confidence, 2),
        "material_type": material_type,
        "db_type": db_type,
        "canonical_subject": str(free.get("canonical_subject") or ""),
        "subject_id": free.get("subject_id"),
        "subject_confidence": FREE_SUBJECT_CONFIDENCE,
        "new_subject_suggestion": None,
        "course": None,
        "institute_number": None,
        "teacher_name": None,
        "clean_title": title,
        "auto_approve": auto_approve,
        "auto_approve_threshold": threshold,
        "classification_source": "rules",
    }


def _neutral_classification(
    settings: Settings,
    *,
    url: str,
    page_title: str,
    anchor_text: str,
    filename: str,
) -> dict[str, Any]:
    """LLM недоступен/стоп-кран: не подставляем демо-предмет, отправляем на модерацию."""
    title = (
        str(page_title or "").strip()
        or str(anchor_text or "").strip()
        or _filename_title(filename)
    )[:200]
    db_type = infer_type_from_title(title) or infer_type_from_title(filename) or "other"
    return {
        "is_educational": True,
        "confidence": 0.0,
        "material_type": _DB_TO_MATERIAL.get(db_type, "другое"),
        "db_type": db_type,
        "canonical_subject": "new_subject",
        "subject_id": None,
        "subject_confidence": 0.0,
        "new_subject_suggestion": None,
        "course": None,
        "institute_number": None,
        "teacher_name": None,
        "clean_title": title,
        "auto_approve": False,
        "auto_approve_threshold": auto_approve_threshold(settings, url),
        "classification_source": "rules-fallback",
    }


def classify_material(
    ai: DeepSeekJSON,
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
    topic_title: str = "",
) -> dict[str, Any]:
    """Возвращает нормализованный результат классификации (dict)."""
    # 1. Бесплатные правила: SubjectIndex по имени файла, пути, ветке Telegram,
    #    заголовку/подписи. Уверенный предмет (>=0.7) — DeepSeek не вызываем,
    #    ЕСЛИ заголовок/сниппет не триггерит УМО/ОТ/ФГОС/пустышки.
    free = matcher.match_free(
        filename,
        topic_title,
        page_title,
        anchor_text,
        urlsplit(url).path,
    )
    if (
        free["subject_id"]
        and float(free["confidence"]) >= FREE_SUBJECT_THRESHOLD
        and not _needs_llm_educational_gate(
            filename=filename,
            page_title=page_title,
            anchor_text=anchor_text,
            page_markdown=page_markdown,
        )
    ):
        result = _rules_classification(
            settings,
            url=url,
            page_title=page_title,
            anchor_text=anchor_text,
            filename=filename,
            free=free,
        )
        logger.info(
            "Классификация без LLM (правила): предмет=%s (%s), файл=%s",
            result["canonical_subject"],
            free.get("mode"),
            filename[:120],
        )
        return result

    # 2. DeepSeek нужен: статический system (кэш), top-K кандидаты + обрезанный вход.
    max_chars = int(getattr(settings, "llm_max_input_chars", 3000) or 3000)
    stub = dict(STUB_CLASSIFICATION)
    stub["clean_title"] = _filename_title(filename)
    system_prompt = build_classifier_system(matcher.reference)
    candidate_context = "\n".join(
        part
        for part in (
            filename,
            page_title,
            anchor_text,
            topic_title,
            str(page_markdown or "")[:1500],
        )
        if part
    )
    candidates = (
        matcher.ranker.rank_names(candidate_context, top_k=24)
        if len(matcher.subjects) > 25
        else None
    )
    user_prompt = build_classifier_user(
        url=url,
        page_title=page_title,
        anchor_text=anchor_text,
        filename=filename,
        mime=mime,
        size_kb=max(1, size_bytes // 1024),
        subjects=None,
        candidates=candidates,
        context=page_markdown,
        max_context_chars=max_chars,
    )
    # Thinking Mode выключен и max_tokens=LLM_MAX_OUTPUT_TOKENS по умолчанию в
    # DeepSeekJSON (settings.deepseek_autoheal_reasoning_effort=none).
    data = ai.complete_json(system_prompt, user_prompt, stub=stub)
    if getattr(ai, "last_call_ok", True) is False:
        logger.warning("Классификация: LLM недоступен/стоп-кран — материал на модерацию")
        return _neutral_classification(
            settings, url=url, page_title=page_title, anchor_text=anchor_text, filename=filename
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
    subject_id = matcher.subject_id_for(subject) if subject != "new_subject" else None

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
        "subject_id": subject_id,
        "subject_confidence": parsed.confidence,
        "new_subject_suggestion": parsed.new_subject_suggestion,
        "course": parsed.course,
        "institute_number": parsed.institute_number,
        "teacher_name": parsed.teacher_name,
        "clean_title": parsed.clean_title,
        "auto_approve": auto_approve,
        "auto_approve_threshold": threshold,
        "classification_source": "deepseek",
    }


__all__ = [
    "CLASSIFIER_SYSTEM",
    "FREE_SUBJECT_CONFIDENCE",
    "FREE_SUBJECT_THRESHOLD",
    "SubjectMatcher",
    "auto_approve_threshold",
    "classify_material",
    "is_trusted_domain",
]
