"""Чистая логика Telegram-загрузки: статусы, «больше не спрашивать», модерация.

Модуль без aiogram: его можно проверять отдельным процессом
(`python -m tests.test_tg_upload_flow`) и он не тянет сеть/Telegram.
"""
from __future__ import annotations

#: Сколько ждём «хвост» альбома (`media_group_id`), прежде чем склеить/отправить.
MEDIA_GROUP_DEBOUNCE_SECONDS = 2.5
#: Сколько фото допускаем в одном альбоме (совпадает с лимитом backend).
MAX_ALBUM_PHOTOS = 40
#: Сколько документов допускаем в одном альбоме.
MAX_ALBUM_DOCS = 10
#: Максимальный суммарный размер альбома при приёме ботом.
MAX_ALBUM_TOTAL_BYTES = 50 * 1024 * 1024

REMEMBER_BUTTON = "✅ Запомнить и больше не спрашивать"
FORGET_BUTTON = "⚙️ Настройки загрузки"
SKIP_BUTTON = "Не сейчас"


def status_text(result: dict, *, public_url: str = "") -> str:
    """Русский статус по ответу UGC-API (никогда не пустой)."""
    status = str(result.get("status") or "").strip()
    material_id = result.get("material_id")
    link = f"{public_url.rstrip('/')}/m/{int(material_id)}" if material_id and public_url else ""
    pages = result.get("page_count") or 0

    if status == "pending":
        body = (
            "✅ Принято на автоматическую проверку (модерацию) — материал появится "
            "в библиотеке сразу после авто-аудита."
        )
        if pages:
            body += f"\n📄 Собрано страниц в PDF: {pages}."
        return body
    if status == "published":
        body = "✅ Опубликовано — материал уже в каталоге."
        return f"{body}\n🔗 {link}" if link else body
    if status == "duplicate":
        body = "♻️ Этот материал уже есть в базе — повторно не сохраняю."
        return f"{body}\n🔗 {link}" if link else body
    if status == "rejected":
        return str(result.get("message") or "🚫 Материал отклонён.")
    return str(result.get("message") or "Готово.")


def http_error_text(status_code: int, detail: str) -> str:
    """Человеческая подпись к HTTP-ошибке UGC-API (429/413/415/422/503)."""
    message = (detail or "").strip() or "Не удалось загрузить материал."
    prefix = {
        400: "⚠️ ",
        409: "⏳ ",
        413: "📦 ",
        415: "🚫 ",
        422: "🧹 ",
        429: "⏳ ",
        503: "⚙️ ",
    }.get(int(status_code), "❌ ")
    if int(status_code) == 503:
        return (
            "⚙️ Загрузка временно недоступна: администратор ещё не настроил "
            "токен приёма файлов."
        )
    return f"{prefix}{message}"


def prefs_ready(prefs: dict | None) -> bool:
    """Можно ли грузить без вопросов: включённый `skip_prompts` и известный институт/группа."""
    if not prefs:
        return False
    if not prefs.get("skip_prompts"):
        return False
    return bool(prefs.get("institute_id") or prefs.get("group_id"))


def remember_prompt() -> str:
    """Текст после первой загрузки: предложение включить «молчаливый» режим."""
    return (
        "Хочешь, чтобы следующие файлы принимались сразу, без вопросов?\n"
        "Включи режим «Больше не спрашивать» — институт и группу можно изменить "
        "в /settings в любой момент."
    )


def parse_callback(prefix: str, data: str) -> tuple[str, int | None, str]:
    """Разбор callback_data бота: `ugcmod:approve:42` → `("approve", 42, "")`."""
    parts = str(data or "").split(":")
    if len(parts) < 2 or parts[0] != prefix:
        return "", None, ""
    action = parts[1]
    ident = parts[2] if len(parts) > 2 else ""
    return action, (int(ident) if ident.isdigit() else None), ident


def moderation_result_text(action: str) -> str:
    """Итоговая строка для карточки после решения админа."""
    if action == "approve":
        return "✅ Одобрено — материал в каталоге."
    if action == "reject":
        return "❌ Отклонено — файл удалён из MinIO."
    return "Готово."


def settings_text(prefs: dict | None, *, names: dict[str, str] | None = None) -> str:
    """Сводка текущих настроек загрузки для `/settings`."""
    if not prefs:
        return "Настройки загрузки пусты: институт и группа не сохранены."
    resolved = names or {}
    inst_val = resolved.get("institute") or prefs.get("institute_id") or "—"
    group_val = resolved.get("group") or prefs.get("group_id") or "—"
    subj_val = resolved.get("subject") or prefs.get("subject_id") or "—"
    parts = [
        "⚙️ Настройки загрузки:",
        f"• институт: {inst_val}",
        f"• группа: {group_val}",
        f"• предмет: {subj_val}",
        "• режим «больше не спрашивать»: "
        + ("включён" if prefs.get("skip_prompts") else "выключен"),
    ]
    return "\n".join(parts)


def upload_help_text(
    limit_mb: int = 20,
    web_url: str = "",
    max_mb: int | None = None,
) -> str:
    """Текст справки `/upload` (без `.MD` в первой строке, с JPG/PNG)."""
    max_hint = f" (до {int(max_mb)} МБ)" if max_mb else ""
    return (
        "➕ <b>Загрузка материалов</b>\n"
        "Просто отправьте файл (PDF, DOCX, PPTX, TXT), фото (JPG/PNG) или альбом — "
        "фото склеятся в один PDF.\n"
        "Название и предмет можно указать в подписи к файлу.\n"
        f"📦 Файлы больше {int(limit_mb)} МБ лучше загрузить через веб-форму{max_hint}: "
        f"{web_url}\n"
        "После отправки файл уходит на автоматическую проверку и появляется в "
        "библиотеке сразу после авто-аудита."
    )


def photo_confirm_text(filename: str = "") -> str:
    """Компактное подтверждение одиночного фото без подписи при `not prefs_ready`."""
    clean = str(filename or "").strip()
    head = f"🖼 Фото «{clean}» готово к загрузке." if clean else "🖼 Фото готово к загрузке."
    return (
        f"{head}\n"
        "Нажмите «Загрузить в базу» или настройте предмет, чтобы материалы принимались в 1 шаг."
    )


def api_url(base: str, path: str) -> str:
    """Склеивает базовый адрес backend с относительным путём запроса."""
    target = str(path or "").strip()
    if target.startswith(("http://", "https://")):
        return target
    root = str(base or "").rstrip("/")
    if not target:
        return root
    return f"{root}/{target.lstrip('/')}"


__all__ = [
    "FORGET_BUTTON",
    "MAX_ALBUM_DOCS",
    "MAX_ALBUM_PHOTOS",
    "MAX_ALBUM_TOTAL_BYTES",
    "MEDIA_GROUP_DEBOUNCE_SECONDS",
    "REMEMBER_BUTTON",
    "SKIP_BUTTON",
    "api_url",
    "http_error_text",
    "moderation_result_text",
    "parse_callback",
    "photo_confirm_text",
    "prefs_ready",
    "remember_prompt",
    "settings_text",
    "status_text",
    "upload_help_text",
]
