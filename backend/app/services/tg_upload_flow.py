"""Чистая логика Telegram-загрузки: тексты статусов и режим «больше не спрашивать».

Модуль без aiogram: его можно проверять отдельным процессом
(`python -m tests.test_tg_upload_flow`) и он не тянет сеть/Telegram.

Бот использует эти функции для:
* понятного ответа на `pending` / `published` / `duplicate` / ошибку;
* решения «спрашивать институт/группу или грузить молча» (`prefs_ready`);
* подписи кнопки «Запомнить и больше не спрашивать».
"""
from __future__ import annotations

#: Сколько ждём «хвост» альбома (media_group_id), прежде чем склеить в один PDF.
MEDIA_GROUP_DEBOUNCE_SECONDS = 2.5
#: Сколько фото допускаем в одном альбоме (совпадает с лимитом backend).
MAX_ALBUM_PHOTOS = 40

REMEMBER_BUTTON = "✅ Запомнить и больше не спрашивать"
FORGET_BUTTON = "⚙️ Настройки загрузки"
SKIP_BUTTON = "Не сейчас"


def status_text(result: dict, *, public_url: str = "") -> str:
    """Русский статус по ответу UGC-API (никогда не пустой)."""
    status = str(result.get("status") or "").strip()
    material_id = result.get("material_id")
    link = ""
    if material_id and public_url:
        link = f"{public_url.rstrip('/')}/m/{int(material_id)}"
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
        if link:
            body += f"\n🔗 {link}"
        return body
    if status == "duplicate":
        body = "♻️ Этот материал уже есть в базе — повторно не сохраняю."
        if link:
            body += f"\n🔗 {link}"
        return body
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
    """Разбор callback_data бота: `ugcmod:approve:42` → `("approve", 42, "")`.

    Чистая функция (без aiogram), поэтому модерация в боте проверяется тестом.
    """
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


def settings_text(prefs: dict | None) -> str:
    """Сводка текущих настроек загрузки для `/settings`."""
    if not prefs:
        return "Настройки загрузки пусты: институт и группа не сохранены."
    parts = ["⚙️ Настройки загрузки:"]
    parts.append(f"• институт: {prefs.get('institute_id') or '—'}")
    parts.append(f"• группа: {prefs.get('group_id') or '—'}")
    parts.append(f"• предмет: {prefs.get('subject_id') or '—'}")
    parts.append(
        "• режим «больше не спрашивать»: "
        + ("включён" if prefs.get("skip_prompts") else "выключен")
    )
    return "\n".join(parts)


def api_url(base: str, path: str) -> str:
    """Склеивает базовый адрес backend с относительным путём запроса.

    Бот держит часть адресов уже абсолютными (`REPORTS_API`, `UGC_MODERATION_API`).
    Раньше `_api_call` безусловно подставлял `API_URL`, получалось
    `http://backend:8000http://backend:8000/reports` → `httpx.InvalidURL:
    Invalid port: '8000http:'` (из-за этого `/reports`, уведомления о жалобах и
    очередь UGC в `/mod` молча не работали). Абсолютный URL возвращается как есть.
    """
    target = str(path or "").strip()
    if target.startswith(("http://", "https://")):
        return target
    root = str(base or "").rstrip("/")
    if not target:
        return root
    return f"{root}/{target.lstrip('/')}"


__all__ = [
    "FORGET_BUTTON",
    "MAX_ALBUM_PHOTOS",
    "api_url",
    "MEDIA_GROUP_DEBOUNCE_SECONDS",
    "REMEMBER_BUTTON",
    "SKIP_BUTTON",
    "http_error_text",
    "moderation_result_text",
    "parse_callback",
    "prefs_ready",
    "remember_prompt",
    "settings_text",
    "status_text",
]
