"""Чистые функции карточки `/discover` (Пакет D, без aiogram/БД).

Вынесены из `app/bot.py`, чтобы тесты проверяли контракт кнопок и текста
без импорта aiogram (лёгкие зависимости CI).
"""
from __future__ import annotations

from typing import Any

TYPE_LABELS = {
    "telegram": "📡 Telegram-канал",
    "github": "🐙 GitHub-репозиторий",
    "gitlab": "🦊 GitLab-репозиторий",
    "website": "🌐 Сайт",
    "cloud_folder": "📁 Облачная папка",
}

#: Префикс callback-данных карточки `/discover`.
CALLBACK_PREFIX = "disc"


def card_text(item: dict[str, Any]) -> str:
    """Короткая карточка кандидата: тип, название/ссылка, откуда, превью."""
    kind = str(item.get("source_type") or "")
    label = TYPE_LABELS.get(kind, kind or "Источник")
    preview = item.get("preview_meta") if isinstance(item.get("preview_meta"), dict) else {}
    files = preview.get("files") or preview.get("file_count") or 0
    markers = preview.get("matched_markers") or []
    samples = preview.get("sample_files") or preview.get("samples") or []
    lines = [
        f"{label} · кандидат #{item.get('id')} · score {item.get('score', 0)}",
        f"🏷 {str(item.get('title') or item.get('identifier') or '')[:200]}",
        f"🔗 {str(item.get('url') or item.get('identifier') or '')[:300]}",
    ]
    if files:
        lines.append(f"📄 Файлов: {files}")
    if samples:
        lines.append("📎 " + ", ".join(str(x) for x in list(samples)[:3])[:250])
    if markers:
        lines.append("✅ Маркеры: " + ", ".join(str(x) for x in list(markers)[:5])[:150])
    if item.get("discovered_from"):
        lines.append(f"🧭 Найден: {str(item.get('discovered_from'))[:200]}")
    return "\n".join(lines)[:3800]


def keyboard_rows(item_id: int) -> list[list[dict[str, str]]]:
    """Инлайн-кнопки: `✅ Добавить в сбор`, `❌ В чёрный список`, `⏭ Пропустить`."""
    number = int(item_id)
    return [
        [
            {"text": "✅ Добавить в сбор", "callback_data": f"{CALLBACK_PREFIX}:approve:{number}"},
            {"text": "❌ В чёрный список", "callback_data": f"{CALLBACK_PREFIX}:reject:{number}"},
        ],
        [
            {"text": "⏭ Пропустить", "callback_data": f"{CALLBACK_PREFIX}:skip:{number}"},
        ],
    ]


def parse_callback(data: str) -> tuple[str, int] | None:
    """`disc:approve:12` → (`approve`, 12); некорректное → None."""
    parts = str(data or "").split(":")
    if len(parts) < 3 or parts[0] != CALLBACK_PREFIX:
        return None
    action = parts[1]
    if action not in {"approve", "reject", "skip"}:
        return None
    try:
        item_id = int(parts[2])
    except ValueError:
        return None
    return action, item_id


def result_text(action: str) -> str:
    if action == "approve":
        return "✅ Добавлено в сбор"
    if action == "reject":
        return "❌ В чёрный список"
    return "⏭ Пропущено"


def digest_text(new_candidates: int) -> str:
    """Короткое уведомление дайджеста (ручной режим, `AUTO_DISCOVERY_DECIDE=false`)."""
    return f"🕸 Найдено {int(new_candidates)} новых источников — откройте /discover"


def autopilot_digest_text(approved: int, rejected: int) -> str:
    """Тихая сводка автопилота (Пакет F1): без призыва нажимать кнопки.

    Отправляется не чаще раза в сутки и только если автопилот реально что-то
    принял или отсеял за окно.
    """
    return f"🤖 Автопилот: +{int(approved)} источников, -{int(rejected)} отсеяно"


__all__ = [
    "CALLBACK_PREFIX",
    "TYPE_LABELS",
    "autopilot_digest_text",
    "card_text",
    "digest_text",
    "keyboard_rows",
    "parse_callback",
    "result_text",
]
