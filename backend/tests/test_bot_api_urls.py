"""Склейка внутренних адресов бота — регрессия на `Invalid port: '8000http:'`.

Запуск: `docker compose exec backend python -m tests.test_bot_api_urls`

Проверяем без aiogram/сети:
* относительный путь получает ровно один `API_URL`;
* уже абсолютный адрес (`REPORTS_API`, `UGC_MODERATION_API`) не дублируется;
* в результате нет подстроки `8000http`, из-за которой `/reports`, уведомления о
  жалобах и очередь UGC в `/mod` падали с `httpx.InvalidURL`.
"""
from app.services import tg_upload_flow as flow

BASE = "http://backend:8000"


def check_relative_paths() -> bool:
    ok = True
    cases = {
        "/reports": "http://backend:8000/reports",
        "scraper/moderation": "http://backend:8000/scraper/moderation",
        "/moderation/queue": "http://backend:8000/moderation/queue",
    }
    for path, expected in cases.items():
        url = flow.api_url(BASE, path)
        if url != expected:
            print(f"FAIL api_url: {path!r} → {url!r}, ожидалось {expected!r}")
            ok = False
    return ok


def check_absolute_paths_kept() -> bool:
    ok = True
    for absolute in (
        "http://backend:8000/reports",
        "http://backend:8000/moderation/queue",
        "https://example.test/reports",
    ):
        url = flow.api_url(BASE, absolute)
        if url != absolute:
            print(f"FAIL api_url: абсолютный {absolute!r} изменён на {url!r}")
            ok = False
    return ok


def check_no_double_prefix() -> bool:
    absolute = f"{BASE}/reports"
    url = flow.api_url(BASE, absolute)
    ok = url.count("backend:8000") == 1 and "8000http" not in url
    if not ok:
        print(f"FAIL api_url: двойной префикс в {url!r}")
    return ok


def check_edges() -> bool:
    ok = True
    if flow.api_url("http://backend:8000/", "/reports") != "http://backend:8000/reports":
        print("FAIL api_url: хвостовой слэш базы не нормализован")
        ok = False
    if flow.api_url(BASE, "") != BASE:
        print("FAIL api_url: пустой путь должен давать базовый адрес")
        ok = False
    if flow.api_url(BASE, "   ") != BASE:
        print("FAIL api_url: путь из пробелов должен давать базовый адрес")
        ok = False
    return ok


def main() -> int:
    results = {
        "relative_paths": check_relative_paths(),
        "absolute_kept": check_absolute_paths_kept(),
        "no_double_prefix": check_no_double_prefix(),
        "edges": check_edges(),
    }
    for name, passed in results.items():
        print(f"{'OK  ' if passed else 'FAIL'} {name}")
    ok = all(results.values())
    print(f"ИТОГ: {'OK' if ok else 'FAIL'} ({len(results)} проверок)")
    return 0 if ok else 2


if __name__ == "__main__":
    raise SystemExit(main())
