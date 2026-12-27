"""Форматирование карточек модерации Telegram (чистая логика без `aiogram`/`torch`).

Архитектурная граница (W1-02 / P3-02): чистый stdlib-модуль без `aiogram`,
`torch` и `SQLAlchemy` — только строки и словари `{"text": ..., "callback_data": ...}`.
Используется ботом (`app/bot.py`) для рендера карточек/inline-кнопок и
изолированным тестом `tests/test_moderation_view.py`.
"""
from __future__ import annotations

from typing import Any, Sequence

CALLBACK_PREFIX = "tgmod"
MAX_CALLBACK_BYTES = 64
MAX_CARD_CHARS = 3600

TYPE_LABELS = {
    "lecture": "лекция",
    "lab": "лабораторная",
    "test": "контрольная / тест",
    "exam": "билеты к экзамену",
    "homework": "домашнее задание",
    "coursework": "курсовая",
    "report": "отчёт",
    "other": "другое",
}

SUBJECT_LABELS = {
    "new_subject": "не определён (требует уточнения)",
    "other": "другое",
}

ACTION_TEXTS = {
    "approve": "✅ Одобрить как есть",
    "reject": "❌ Отклонить (мусор/флуд)",
    "subject": "🏷 Уточнить предмет",
    "teacher": "👩‍🏫 Уточнить преподавателя",
    "skip_teacher": "⏭ Без преподавателя",
    "approve_no_subject": "📦 Одобрить без предмета",
    "cancel": "↩️ Отмена",
}


def callback_data(action: str, item_id: int, extra: str = "") -> str:
    """Компактный callback_data (лимит Telegram — 64 байта)."""
    payload = f"{CALLBACK_PREFIX}:{action}:{int(item_id)}"
    if extra:
        payload = f"{payload}:{extra}"
    return payload


def parse_callback(data: str) -> tuple[str, int, str] | None:
    """`tgmod:approve:12` → `("approve", 12, "")`; мусор → None."""
    if not data or not data.startswith(CALLBACK_PREFIX + ":"):
        return None
    parts = data.split(":")
    if len(parts) < 3:
        return None
    try:
        item_id = int(parts[2])
    except (TypeError, ValueError):
        return None
    return parts[1], item_id, ":".join(parts[3:])


def _button(text: str, action: str, item_id: int, extra: str = "") -> dict[str, str]:
    return {"text": text, "callback_data": callback_data(action, item_id, extra)}


def moderation_keyboard(item_id: int) -> list[list[dict[str, str]]]:
    """Главная клавиатура карточки: одобрить / уточнить / отклонить."""
    return [
        [_button(ACTION_TEXTS["approve"], "approve", item_id)],
        [
            _button(ACTION_TEXTS["subject"], "subject", item_id),
            _button(ACTION_TEXTS["teacher"], "teacher", item_id),
        ],
        [_button(ACTION_TEXTS["reject"], "reject", item_id)],
    ]


def subject_keyboard(
    item_id: int, subjects: Sequence[dict[str, Any]], limit: int = 6
) -> list[list[dict[str, str]]]:
    """Быстрый выбор предмета из справочника (`/directory/subjects?q=`)."""
    rows: list[list[dict[str, str]]] = []
    for subject in list(subjects)[:limit]:
        name = str(subject.get("canonical_name") or "")[:40]
        if not name:
            continue
        rows.append([_button(f"📚 {name}", "subject_set", item_id, str(subject.get("id")))])
    rows.append([_button(ACTION_TEXTS["approve_no_subject"], "approve", item_id)])
    rows.append([_button(ACTION_TEXTS["cancel"], "cancel", item_id)])
    return rows


def teacher_keyboard(
    item_id: int, teachers: Sequence[dict[str, Any]], limit: int = 6
) -> list[list[dict[str, str]]]:
    """Быстрый выбор преподавателя (`/teachers?q=`)."""
    rows: list[list[dict[str, str]]] = []
    for teacher in list(teachers)[:limit]:
        name = str(teacher.get("full_name") or "")[:40]
        if not name:
            continue
        rows.append([_button(f"👤 {name}", "teacher_set", item_id, str(teacher.get("id")))])
    rows.append([_button(ACTION_TEXTS["skip_teacher"], "skip_teacher", item_id)])
    rows.append([_button(ACTION_TEXTS["cancel"], "cancel", item_id)])
    return rows


def human_type(value: str | None) -> str:
    key = str(value or "").strip().lower()
    return TYPE_LABELS.get(key, key or "другое")


def human_subject(value: str | None) -> str:
    raw = str(value or "").strip()
    if not raw:
        return "—"
    return SUBJECT_LABELS.get(raw.lower(), raw)


def _size_label(size: int | None) -> str:
    try:
        value = int(size or 0)
    except (TypeError, ValueError):
        return "?"
    if value <= 0:
        return "?"
    if value < 1024 * 1024:
        return f"{value / 1024:.0f} КБ"
    return f"{value / (1024 * 1024):.1f} МБ"


def format_card(item: dict[str, Any]) -> str:
    """Подпись к карточке модерации (без разметки, чтобы не ломать parse_mode)."""
    findings = item.get("ai_classification")
    if not isinstance(findings, dict):
        findings = {}
    payload = item.get("payload_json")
    if not isinstance(payload, dict):
        payload = {}
    override = findings.get("manual_override")
    if not isinstance(override, dict):
        override = {}

    title = str(
        item.get("title") or findings.get("clean_title") or item.get("filename") or "Без названия"
    )
    subject = human_subject(override.get("discipline") or findings.get("canonical_subject"))
    raw_teacher = str(override.get("teacher") or findings.get("teacher_name") or "").strip()
    teacher = "—" if not raw_teacher or raw_teacher.lower() in {"other", "unknown"} else raw_teacher
    material_type = human_type(override.get("db_type") or findings.get("db_type"))
    confidence = item.get("ai_confidence")
    if confidence is None:
        confidence = findings.get("confidence")
    try:
        confidence_label = f"{float(confidence):.2f}"
    except (TypeError, ValueError):
        confidence_label = "?"

    source_name = item.get("source_name") or payload.get("chat_title") or "Telegram"
    lines = [
        f"📥 Новая находка из «{source_name}»",
        "",
        f"📄 {title}",
        f"🏷 Тип: {material_type}",
        f"📚 Предмет: {subject}",
        f"👤 Преподаватель: {teacher}",
        f"🎯 Уверенность ИИ: {confidence_label}",
        f"📦 Файл: {item.get('filename') or '—'} ({_size_label(item.get('file_size'))})",
    ]
    try:
        page_count = int(payload.get("page_count") or 0)
    except (TypeError, ValueError):
        page_count = 0
    if page_count > 1:
        lines.append(f"🖼 Страниц в PDF: {page_count} (склеенный альбом)")
    if payload.get("cloud_host"):
        lines.append(f"☁️ Источник: {payload['cloud_host']}")
    note = str(item.get("moderation_note") or "").strip()
    if note:
        lines.append(f"ℹ️ {note[:200]}")
    link = str(payload.get("source_link") or item.get("url") or "")
    if link.startswith("http"):
        lines.append("")
        lines.append(link)
    lines.append("")
    lines.append("Решение:")
    return "\n".join(lines)[:MAX_CARD_CHARS]


__all__ = [
    "ACTION_TEXTS",
    "CALLBACK_PREFIX",
    "MAX_CALLBACK_BYTES",
    "SUBJECT_LABELS",
    "TYPE_LABELS",
    "callback_data",
    "format_card",
    "human_subject",
    "human_type",
    "moderation_keyboard",
    "parse_callback",
    "subject_keyboard",
    "teacher_keyboard",
]
