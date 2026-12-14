"""Логика Telegram-загрузки: статусы, «больше не спрашивать», модерация.

Запуск: `docker compose exec backend python -m tests.test_tg_upload_flow`

Проверяем без aiogram и сети:
* понятные статусы для `pending` / `published` / `duplicate`;
* подписи ошибок 413/415/422/429/503 (лимиты и форматы — по-русски);
* режим «больше не спрашивать» включается только при институте/группе;
* разбор callback-ов `/settings` и кнопок ✅/❌ в админ-чате;
* лимит альбома и дебаунс склейки.
"""
from app.services import tg_upload_flow as flow


def check_status_texts() -> bool:
    ok = True
    pending = flow.status_text({"status": "pending", "material_id": 7, "page_count": 3})
    if "модерацию" not in pending or "3" not in pending:
        print("FAIL status: pending должен упоминать модерацию и число страниц")
        ok = False
    published = flow.status_text(
        {"status": "published", "material_id": 7}, public_url="http://localhost:5173/"
    )
    if "Опубликовано" not in published or "/m/7" not in published:
        print("FAIL status: published должен содержать ссылку на материал")
        ok = False
    duplicate = flow.status_text(
        {"status": "duplicate", "material_id": 42}, public_url="http://localhost:5173"
    )
    if "уже есть" not in duplicate or "/m/42" not in duplicate:
        print("FAIL status: duplicate должен вести на существующий материал")
        ok = False
    if flow.status_text({}) == "":
        print("FAIL status: пустой ответ не должен давать пустой текст")
        ok = False
    return ok


def check_http_errors() -> bool:
    ok = True
    cases = {
        413: "📦",
        415: "🚫",
        422: "🧹",
        429: "⏳",
    }
    for code, prefix in cases.items():
        text = flow.http_error_text(code, "Файл больше 25 МБ")
        if not text.startswith(prefix) or "25 МБ" not in text:
            print(f"FAIL error: HTTP {code} должен начинаться с {prefix}")
            ok = False
    blocked = flow.http_error_text(503, "")
    if "недоступна" not in blocked:
        print("FAIL error: 503 должен объяснять, что загрузка выключена")
        ok = False
    return ok


def check_remember_mode() -> bool:
    ok = True
    if flow.prefs_ready(None):
        print("FAIL prefs: без настроек режим не может быть включён")
        ok = False
    if flow.prefs_ready({"skip_prompts": True}):
        print("FAIL prefs: без института/группы режим не включается")
        ok = False
    if not flow.prefs_ready({"skip_prompts": True, "institute_id": 8}):
        print("FAIL prefs: институт + skip_prompts = мгновенная загрузка")
        ok = False
    if flow.prefs_ready({"skip_prompts": False, "institute_id": 8}):
        print("FAIL prefs: выключенный skip_prompts не даёт мгновенной загрузки")
        ok = False
    return ok


def check_moderation_callbacks() -> bool:
    ok = True
    action, material_id, _ = flow.parse_callback("ugcmod", "ugcmod:approve:42")
    if action != "approve" or material_id != 42:
        print("FAIL callback: ugcmod:approve:42 разобран неверно")
        ok = False
    action, material_id, _ = flow.parse_callback("ugcmod", "ugcmod:reject:7")
    if action != "reject" or material_id != 7:
        print("FAIL callback: ugcmod:reject:7 разобран неверно")
        ok = False
    if flow.parse_callback("ugcmod", "ugcmod:approve:abc")[1] is not None:
        print("FAIL callback: нечисловой id должен давать None")
        ok = False
    if flow.parse_callback("ugcpref", "ugcmod:approve:1")[0] != "":
        print("FAIL callback: чужой prefix не должен разбираться")
        ok = False
    if "Одобрено" not in flow.moderation_result_text("approve"):
        print("FAIL callback: текст одобрения потерялся")
        ok = False
    if "MinIO" not in flow.moderation_result_text("reject"):
        print("FAIL callback: текст отказа должен упоминать удаление файла")
        ok = False
    return ok


def check_album_limits() -> bool:
    if flow.MAX_ALBUM_PHOTOS != 40:
        print("FAIL album: лимит альбома должен совпадать с backend (40)")
        return False
    if not 0 < flow.MEDIA_GROUP_DEBOUNCE_SECONDS <= 5:
        print("FAIL album: дебаунс склейки должен быть коротким (0…5 c)")
        return False
    return True


def check_settings_text() -> bool:
    empty = flow.settings_text(None)
    if "пусты" not in empty:
        print("FAIL settings: пустые настройки должны это говорить")
        return False
    filled = flow.settings_text(
        {"institute_id": 8, "group_id": None, "subject_id": 3, "skip_prompts": True}
    )
    return "включён" in filled and "8" in filled


def main() -> int:
    results = {
        "status_texts": check_status_texts(),
        "http_errors": check_http_errors(),
        "remember_mode": check_remember_mode(),
        "moderation_callbacks": check_moderation_callbacks(),
        "album_limits": check_album_limits(),
        "settings_text": check_settings_text(),
    }
    for name, passed in results.items():
        print(f"{'OK  ' if passed else 'FAIL'} {name}")
    ok = all(results.values())
    print(f"ИТОГ: {'OK' if ok else 'FAIL'} ({len(results)} проверок)")
    return 0 if ok else 2


if __name__ == "__main__":
    raise SystemExit(main())
