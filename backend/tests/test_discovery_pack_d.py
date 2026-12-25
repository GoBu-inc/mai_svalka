"""Пакет D: `/discover` (админ-бот) и API `discovered_sources` (лёгкие проверки).

Автономно: без сети, БД, aiogram и torch (лёгкие зависимости CI).
Запуск: `docker compose exec backend python -m tests.test_discovery_pack_d`.
"""
from pathlib import Path

from app.services import discovery_view

APP_DIR = Path(__file__).resolve().parent.parent / "app"
CHECKS: list[str] = []


def check(name: str, condition: bool, detail: str = "") -> None:
    if not condition:
        raise AssertionError(f"{name}: {detail or 'FAILED'}")
    CHECKS.append(name)


def test_card_text_and_keyboard() -> None:
    item = {
        "id": 7,
        "source_type": "telegram",
        "identifier": "@mai_labs",
        "title": "МАИ лабы",
        "url": "https://t.me/mai_labs",
        "discovered_from": "tg:snowball:mai_notes",
        "score": 72,
        "preview_meta": {
            "files": 5,
            "sample_files": ["laba1.pdf", "laba2.pdf"],
            "matched_markers": ["маи", "лабораторные"],
        },
    }
    text = discovery_view.card_text(item)
    check("card_has_type", "Telegram-канал" in text, text)
    check("card_has_title", "МАИ лабы" in text and "mai_labs" in text)
    check("card_has_preview", "Файлов: 5" in text and "laba1.pdf" in text)
    check("card_has_source", "tg:snowball:mai_notes" in text)
    check("card_score", "score 72" in text)

    rows = discovery_view.keyboard_rows(7)
    flat = [button for row in rows for button in row]
    data = [button["callback_data"] for button in flat]
    check("keyboard_approve", "disc:approve:7" in data, str(data))
    check("keyboard_reject", "disc:reject:7" in data, str(data))
    check("keyboard_skip", "disc:skip:7" in data, str(data))
    labels = " ".join(button["text"] for button in flat)
    check("keyboard_labels", "Добавить в сбор" in labels and "чёрный список" in labels)

    check("parse_callback_ok", discovery_view.parse_callback("disc:approve:7") == ("approve", 7))
    check("parse_callback_bad", discovery_view.parse_callback("disc:approve:abc") is None)
    check("parse_callback_foreign", discovery_view.parse_callback("tgmod:approve:7") is None)
    check("result_text", "Добавлено" in discovery_view.result_text("approve"))
    check("digest_text", "3 новых источников" in discovery_view.digest_text(3))


def test_bot_discover_command_and_callbacks() -> None:
    source = (APP_DIR / "bot.py").read_text(encoding="utf-8") + "\n" + "\n".join(
        p.read_text(encoding="utf-8") for p in sorted((APP_DIR / "bot_routers").glob("*.py"))
    )
    check("cmd_discover_exists", 'Command("discover")' in source)
    check("disc_callback_exists", 'F.data.startswith("disc:")' in source)
    check(
        "discover_admin_guard",
        "if not _is_admin(message):" in source
        and "if not _is_admin(callback):" in source,
    )
    check(
        "discover_api_endpoints",
        'DISCOVERY_API = "/scraper/discovered"' in source
        and 'f"{DISCOVERY_API}/{item_id}/{endpoint}"' in source,
    )
    check(
        "discover_approve_endpoint",
        'endpoint = "approve" if action == "approve" else "reject"' in source,
    )
    check("digest_worker_registered", "asyncio.create_task(discovery_digest_worker())" in source)
    check("digest_once_guard", "DISCOVERY_DIGEST_INTERVAL_SECONDS" in source)
    check(
        "digest_only_with_new_candidates",
        "if new_count <= 0:" in source and "discovery_view.digest_text(new_count)" in source,
    )


def test_router_has_discovered_endpoints() -> None:
    source = (APP_DIR / "routers" / "scraper_admin.py").read_text(encoding="utf-8")
    repo_source = (APP_DIR / "repositories" / "scraper_admin_repo.py").read_text(encoding="utf-8")
    combined = source + "\n" + repo_source
    for needle in (
        '"/discovered"',
        '"/discovered/summary"',
        '"/discovered/{item_id}/approve"',
        '"/discovered/{item_id}/reject"',
        "score.desc()",
        "created_at.desc()",
        "require_admin",
    ):
        check(f"router_has:{needle}", needle in combined, needle)
    check(
        "router_status_transitions",
        'item.status = "approved"' in combined and 'item.status = "rejected"' in combined,
    )


def test_migration_and_models_registered() -> None:
    from app.models_knowledge import DiscoveredSource

    check("model_table", DiscoveredSource.__tablename__ == "discovered_sources")
    columns = set(DiscoveredSource.__table__.columns.keys())
    expected = {
        "id",
        "source_type",
        "identifier",
        "title",
        "url",
        "discovered_from",
        "preview_meta",
        "score",
        "status",
        "created_at",
        "decided_at",
        "decided_by",
    }
    check("model_columns", expected <= columns, str(expected - columns))
    migration = (
        APP_DIR.parent
        / "alembic"
        / "versions"
        / "d8f3a1c5e7b2_discovered_sources_and_adaptive_state.py"
    )
    text = migration.read_text(encoding="utf-8")
    check("migration_table", '"discovered_sources"' in text and "op.create_table(" in text)
    check("migration_adaptive_cols", "empty_runs_count" in text and "last_new_item_at" in text)
    check("migration_unique_id", "file_unique_id" in text)


def main() -> None:
    test_card_text_and_keyboard()
    test_bot_discover_command_and_callbacks()
    test_router_has_discovered_endpoints()
    test_migration_and_models_registered()
    print(f"ИТОГ: OK ({len(CHECKS)} проверок)")


if __name__ == "__main__":
    main()
