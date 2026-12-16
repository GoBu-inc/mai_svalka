"""Пакет D: approve кандидата `discovered_sources` — SSRF-отклонение и маршрутизация.

Автономно: без сети, БД, LLM и torch.
Запуск: `docker compose exec backend python -m tests.test_discovery_approve`.
"""
import asyncio
import inspect
from types import SimpleNamespace

from app.services import source_commands

CHECKS: list[str] = []


def check(name: str, condition: bool, detail: str = "") -> None:
    if not condition:
        raise AssertionError(f"{name}: {detail or 'FAILED'}")
    CHECKS.append(name)


def test_approve_website_ssrf_rejected() -> None:
    item = SimpleNamespace(
        source_type="website",
        identifier="http://127.0.0.1:8000/internal",
        url="http://127.0.0.1:8000/internal",
    )
    result = asyncio.run(source_commands.approve_discovered_source(db=None, item=item))
    check("approve_ssrf_rejected", result.get("ok") is False, str(result))
    check("approve_ssrf_reason", "локальн" in str(result.get("error", "")).lower(), str(result))
    for bad in (
        "http://localhost:8000/internal",
        "http://10.0.0.5/study",
        "http://redis:6379/",
        "http://service.local/x",
    ):
        refused = asyncio.run(
            source_commands.approve_discovered_source(
                db=None,
                item=SimpleNamespace(source_type="cloud_folder", identifier=bad, url=bad),
            )
        )
        check(f"approve_ssrf:{bad}", refused.get("ok") is False, str(refused))


def test_approve_routes_by_source_type() -> None:
    calls: list[tuple[str, str]] = []

    async def fake_tg(value, **kwargs):
        calls.append(("tg", value))
        return {"ok": True, "message": "tg added"}

    async def fake_github(db, value, **kwargs):
        calls.append(("github", value))
        return {"ok": True, "message": "github added"}

    original_tg = source_commands.add_tg_source
    original_github = source_commands.add_github_source
    source_commands.add_tg_source = fake_tg
    source_commands.add_github_source = fake_github
    try:
        tg_result = asyncio.run(
            source_commands.approve_discovered_source(
                None,
                SimpleNamespace(
                    source_type="telegram", identifier="@mai_labs", url="https://t.me/mai_labs"
                ),
            )
        )
        gh_result = asyncio.run(
            source_commands.approve_discovered_source(
                None,
                SimpleNamespace(source_type="github", identifier="owner/repo", url=""),
            )
        )
        unknown = asyncio.run(
            source_commands.approve_discovered_source(
                None, SimpleNamespace(source_type="unknown", identifier="x", url="")
            )
        )
    finally:
        source_commands.add_tg_source = original_tg
        source_commands.add_github_source = original_github
    check("approve_tg_routed", bool(tg_result.get("ok")) and calls[0] == ("tg", "@mai_labs"))
    check(
        "approve_github_routed",
        bool(gh_result.get("ok")) and calls[1] == ("github", "owner/repo"),
    )
    check("approve_unknown_type", unknown.get("ok") is False)


def test_approve_is_async() -> None:
    check("approve_is_coroutine", inspect.iscoroutinefunction(source_commands.approve_discovered_source))


def main() -> None:
    test_approve_website_ssrf_rejected()
    test_approve_routes_by_source_type()
    test_approve_is_async()
    print(f"ИТОГ: OK ({len(CHECKS)} проверок)")


if __name__ == "__main__":
    main()
