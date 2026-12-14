"""Живая проба внутренних адресов бота: `/reports`, UGC-очередь, Telegram-модерация.

Запуск ВНУТРИ контейнера `bot` (важна его docker-сеть и env):

    docker compose exec -T bot python -m tests.test_bot_api_probe

Тест импортирует `app.bot` (polling не запускается), делает те же вызовы, что
`/reports`, `/mod` и фоновый `reports_notify_worker`, и печатает HTTP-коды.
Регрессия K-1: раньше здесь был `httpx.InvalidURL: Invalid port: '8000http:'`.
Сообщения в Telegram не отправляются — проверяется только HTTP-слой.
"""
import asyncio

from app import bot as bot_module


async def probe() -> dict[str, bool]:
    checks: dict[str, bool] = {}
    calls = {
        "reports": ("GET", bot_module.REPORTS_API, {"status": "open", "limit": 5}),
        "ugc_queue": (
            "GET",
            f"{bot_module.UGC_MODERATION_API}/queue",
            {"status": "pending", "limit": 5},
        ),
        "telegram_moderation": (
            "GET",
            "/scraper/moderation",
            {"status": "pending", "source_type": "telegram", "notified": "false", "limit": 5},
        ),
    }
    for name, (method, path, params) in calls.items():
        url = bot_module.flow.api_url(bot_module.API_URL, path)
        checks[f"{name}_url"] = "8000http" not in url and "http://backend:8000/" in url
        try:
            response = await bot_module._api_call(method, path, params=params)
        except Exception as exc:  # noqa: BLE001 — как раз то, что раньше было «0 карточек»
            print(f"FAIL {name}: {type(exc).__name__}: {exc}")
            checks[f"{name}_http"] = False
            continue
        print(f"HTTP {name}: {response.status_code} ({url})")
        checks[f"{name}_http"] = response.status_code == 200
    return checks


def main() -> int:
    checks = asyncio.run(probe())
    for name, passed in checks.items():
        print(f"{'OK  ' if passed else 'FAIL'} {name}")
    ok = all(checks.values())
    print(f"ИТОГ: {'OK' if ok else 'FAIL'} ({len(checks)} проверок)")
    return 0 if ok else 2


if __name__ == "__main__":
    raise SystemExit(main())
