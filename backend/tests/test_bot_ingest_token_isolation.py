"""Тесты изоляции токенов бота (`BOT_INGEST_TOKEN != SCRAPER_INGEST_TOKEN`) и infra-контрактов Фазы 1.

Запуск: `docker compose exec -T backend python -m tests.test_bot_ingest_token_isolation`
"""
from __future__ import annotations

import importlib.util
import pathlib
import sys

TESTS_DIR = pathlib.Path(__file__).resolve().parent
BACKEND_DIR = TESTS_DIR.parent
REPO_ROOT = BACKEND_DIR.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))


def test_bot_ingest_token_strict_isolation() -> None:
    if importlib.util.find_spec("pydantic_settings") is None:
        print("SKIP bot_ingest_token_strict_isolation: pydantic_settings не установлен на хосте")
        return
    from app.config import settings
    from app.services import tg_identity

    orig_bot = settings.bot_ingest_token
    orig_scraper = settings.scraper_ingest_token
    orig_fb = settings.allow_bot_token_fallback
    try:
        settings.allow_bot_token_fallback = False
        settings.scraper_ingest_token = "scraper-secret-token-value-123"
        settings.bot_ingest_token = ""
        tok, is_fb, err = tg_identity.resolve_bot_ingest_token()
        assert tok == "" and is_fb is False and "not configured" in err

        settings.bot_ingest_token = "scraper-secret-token-value-123"
        tok2, is_fb2, err2 = tg_identity.resolve_bot_ingest_token()
        assert tok2 == "" and is_fb2 is False and "must differ" in err2
        assert tg_identity.is_valid_bot_token("scraper-secret-token-value-123") is False

        settings.bot_ingest_token = "distinct-bot-secret-token-456"
        tok3, is_fb3, err3 = tg_identity.resolve_bot_ingest_token()
        assert tok3 == "distinct-bot-secret-token-456" and is_fb3 is False and err3 == ""
        assert tg_identity.is_valid_bot_token("distinct-bot-secret-token-456") is True
        assert tg_identity.is_valid_bot_token("scraper-secret-token-value-123") is False
    finally:
        settings.bot_ingest_token = orig_bot
        settings.scraper_ingest_token = orig_scraper
        settings.allow_bot_token_fallback = orig_fb


def test_infra_compose_and_pgbouncer_contracts() -> None:
    if not (REPO_ROOT / "docker-compose.yml").is_file():
        print("SKIP infra_compose_and_pgbouncer_contracts: корень репозитория не смонтирован")
        return

    pgb_sh = (REPO_ROOT / "deploy" / "pgbouncer" / "entrypoint.sh").read_text(encoding="utf-8")
    assert 'rm -f "$WORK_DIR/pgbouncer.pid"' in pgb_sh
    assert pgb_sh.index('rm -f "$WORK_DIR/pgbouncer.pid"') < pgb_sh.index('exec pgbouncer "$WORK_DIR/pgbouncer.ini"')

    dev_yml = (REPO_ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    prod_yml = (REPO_ROOT / "docker-compose.prod.yml").read_text(encoding="utf-8")
    for label, text in (("dev", dev_yml), ("prod", prod_yml)):
        assert "-Q high,celery,bulk-fast" in text, f"{label}: worker должен слушать bulk-fast"
        assert "--max-tasks-per-child=200" in text, f"{label}: worker должен иметь --max-tasks-per-child=200"
        assert "VISION_MAX_OUTPUT_TOKENS" in text, f"{label}: отсутствует VISION_MAX_OUTPUT_TOKENS"
        assert "BOT_INGEST_TOKEN" in text, f"{label}: отсутствует BOT_INGEST_TOKEN"
        assert "ALLOW_BOT_TOKEN_FALLBACK=${ALLOW_BOT_TOKEN_FALLBACK:-true}" not in text, (
            f"{label}: ALLOW_BOT_TOKEN_FALLBACK не должен быть true по умолчанию"
        )

    assert "/tmp:rw,nosuid,size=32m" in dev_yml
    dockerfile = (REPO_ROOT / "backend" / "Dockerfile").read_text(encoding="utf-8")
    for pkg in ("libreoffice-writer-nogui", "fonts-dejavu-core", "fonts-liberation"):
        assert pkg in dockerfile, f"backend/Dockerfile: отсутствует {pkg}"

    env_ex = (REPO_ROOT / ".env.example").read_text(encoding="utf-8")
    assert "ALLOW_BOT_TOKEN_FALLBACK=false" in env_ex
    assert "VISION_MAX_OUTPUT_TOKENS=800" in env_ex
    assert "WORKER_HIGH_CONCURRENCY=2" in env_ex


def main() -> int:
    tests = [
        ("bot_ingest_token_strict_isolation", test_bot_ingest_token_strict_isolation),
        ("infra_compose_and_pgbouncer_contracts", test_infra_compose_and_pgbouncer_contracts),
    ]
    for name, fn in tests:
        fn()
        print(f"OK   {name}")
    print(f"ИТОГ: OK ({len(tests)}/{len(tests)} проверок)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
