"""Логика Telegram-загрузки: статусы, «больше не спрашивать», модерация, partial merge.

Запуск: `docker compose exec -T backend python -m tests.test_tg_upload_flow`

Проверяем без aiogram и сети:
* понятные статусы для `pending` / `published` / `duplicate`;
* подписи ошибок 413/415/422/429/503 (лимиты и форматы — по-русски);
* режим «больше не спрашивать» включается только при институте/группе;
* разбор callback-ов `/settings` и кнопок ✅/❌ в админ-чате;
* лимит альбома и дебаунс склейки;
* `settings_text(prefs, names=...)` с человеческими именами справочников;
* подсказка форматов без `.MD` на первом месте и partial merge `upload_prefs`.
"""
from __future__ import annotations

import asyncio
from pathlib import Path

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
    prefs = {"institute_id": 8, "group_id": 15, "subject_id": 3, "skip_prompts": True}
    filled = flow.settings_text(prefs)
    if "включён" not in filled or "8" not in filled:
        print("FAIL settings: без names должны выводиться идентификаторы и статус")
        return False
    named = flow.settings_text(
        prefs,
        names={
            "institute": "Институт №8 — ИТ",
            "group": "М8О-305Б-23",
            "subject": "Алгоритмы и структуры данных",
        },
    )
    return (
        "Институт №8 — ИТ" in named
        and "М8О-305Б-23" in named
        and "Алгоритмы и структуры данных" in named
        and "включён" in named
    )


def check_upload_formats_without_md_first() -> bool:
    help_fn = getattr(flow, "upload_help_text", None)
    if callable(help_fn):
        text = str(help_fn(limit_mb=20, web_url="https://mai.test/upload", max_mb=100))
    else:
        ugc_path = Path(__file__).resolve().parents[1] / "app" / "bot_routers" / "ugc_upload.py"
        text = ugc_path.read_text(encoding="utf-8")
    upper = text.upper()
    if "PDF" not in upper:
        print("FAIL formats: ожидается PDF в подсказке загрузки")
        return False
    pos_md = upper.find(".MD")
    if pos_md == -1:
        pos_md = upper.find("(MD")
    pos_pdf = upper.find("PDF")
    if pos_md != -1 and pos_md < pos_pdf:
        print("FAIL formats: .MD не должен стоять раньше PDF")
        return False
    return True


def check_upload_prefs_partial_merge() -> bool:
    from app.routers.autocomplete import UploadPrefsIn
    from app.services.upload_prefs import save_prefs

    body = UploadPrefsIn(skip_prompts=True)
    dumped = body.model_dump(exclude_unset=True)
    if dumped != {"skip_prompts": True} or set(body.model_fields_set) != {"skip_prompts"}:
        print(f"FAIL partial_merge: unexpected dump={dumped} fields={body.model_fields_set}")
        return False

    executed: list[tuple[str, dict]] = []

    class _FakeResult:
        def mappings(self):
            return self

        def first(self):
            return {
                "owner_key": "web:test",
                "institute_id": 8,
                "group_id": 15,
                "subject_id": 3,
                "skip_prompts": True,
            }

    class _FakeDb:
        async def execute(self, stmt, params=None):
            executed.append((str(stmt), dict(params or {})))
            return _FakeResult()

        async def commit(self):
            return None

    saved = asyncio.run(
        save_prefs(
            _FakeDb(),
            "web:test",
            **dumped,
            fields_set=set(body.model_fields_set),
        )
    )
    if not executed or not saved:
        print("FAIL partial_merge: SQL не выполнен")
        return False
    upsert_sql = executed[0][0]
    if "skip_prompts = EXCLUDED.skip_prompts" not in upsert_sql:
        print(f"FAIL partial_merge: skip_prompts не обновлён: {upsert_sql}")
        return False
    for untouched in ("institute_id = EXCLUDED", "group_id = EXCLUDED", "subject_id = EXCLUDED"):
        if untouched in upsert_sql:
            print(f"FAIL partial_merge: перезаписано незаданное поле ({untouched})")
            return False
    return True


def main() -> int:
    results = {
        "status_texts": check_status_texts(),
        "http_errors": check_http_errors(),
        "remember_mode": check_remember_mode(),
        "moderation_callbacks": check_moderation_callbacks(),
        "album_limits": check_album_limits(),
        "settings_text": check_settings_text(),
        "upload_formats_without_md_first": check_upload_formats_without_md_first(),
        "upload_prefs_partial_merge": check_upload_prefs_partial_merge(),
    }
    for name, passed in results.items():
        print(f"{'OK  ' if passed else 'FAIL'} {name}")
    ok = all(results.values())
    print(f"ИТОГ: {'OK' if ok else 'FAIL'} ({len(results)} проверок)")
    return 0 if ok else 2


if __name__ == "__main__":
    raise SystemExit(main())
