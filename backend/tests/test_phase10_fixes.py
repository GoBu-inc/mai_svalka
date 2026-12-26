"""Фаза 10: регрессионные тесты backend (C-1, H-3, H-5, M-4, M-2, M-3).

Запуск: `docker compose exec backend python -m tests.test_phase10_fixes`
(или `pytest tests/test_phase10_fixes.py -q`). Без сети, torch и реальных LLM.
"""
from __future__ import annotations

import asyncio
import pathlib

from fastapi import HTTPException

from app import deps
from app.config import settings
from app.services import material_naming, privacy
from app.services.rate_limit import RateLimiter

APP_DIR = pathlib.Path(__file__).resolve().parents[1] / "app"


class _BrokenRedis:
    """Redis всегда падает: проверяем in-memory fallback."""

    def get(self, key):  # noqa: ANN001
        raise ConnectionError("redis is down")

    def pipeline(self):
        raise ConnectionError("redis is down")


# --- C-1: ingest fail-closed --------------------------------------------------


def _call_ingest(token: str | None) -> str:
    try:
        asyncio.run(deps.require_ingest_token(x_ingest_token=token))
        return "ok"
    except HTTPException as exc:
        return f"err:{exc.status_code}"


def test_require_ingest_token_fail_closed() -> None:
    original = settings.scraper_ingest_token
    try:
        # Пустой токен — сервис закрыт (503), а не «проверка выключена».
        settings.scraper_ingest_token = ""
        assert _call_ingest(None) == "err:503"
        assert _call_ingest("dev-ingest-token") == "err:503"
        # Дефолтная заглушка тоже считается ненастроенной.
        settings.scraper_ingest_token = "dev-ingest-token"
        assert _call_ingest("dev-ingest-token") == "err:503"
        # Реальный токен: неверный → 403, верный → доступ.
        settings.scraper_ingest_token = "real-ingest-token-0123456789"
        assert _call_ingest(None) == "err:403"
        assert _call_ingest("wrong") == "err:403"
        assert _call_ingest("real-ingest-token-0123456789") == "ok"
    finally:
        settings.scraper_ingest_token = original


def test_ingest_streams_upload_with_limit() -> None:
    source = (APP_DIR / "routers" / "ingest.py").read_text(encoding="utf-8")
    orig_up = (APP_DIR / "services" / "original_upgrade.py").read_text(encoding="utf-8")
    # Потоковый приём через SpooledUpload (не читаем 100 МБ целиком в RAM).
    assert "spool_upload_file" in source
    assert "SpooledUpload" in source and "SpooledUpload" in orig_up
    assert "max_upload_mb" in source


# --- H-5: отказ не сжигает глобальную квоту ----------------------------------


def test_rate_limit_refusal_does_not_consume_global_quota() -> None:
    limiter = RateLimiter(per_token=1, per_ip=100, per_day=2, client=_BrokenRedis())

    async def scenario():
        first = await limiter.check(token="token-a", ip="10.9.9.1")  # allowed, day=1
        blocked = await limiter.check(token="token-a", ip="10.9.9.1")  # denied (token)
        other = await limiter.check(token="token-b", ip="10.9.9.1")  # должен пройти (day=2)
        return first, blocked, other

    first, blocked, other = asyncio.run(scenario())
    assert first.allowed is True
    assert blocked.allowed is False and blocked.reason == "token_hour"
    assert other.allowed is True, "отказ не должен расходовать суточную квоту (H-5)"


def test_client_ip_ignores_xff_from_untrusted_peer() -> None:
    from app.services.rate_limit import client_ip

    class Request:
        headers = {"x-forwarded-for": "1.2.3.4"}

        class client:
            host = "203.0.113.9"  # внешний IP, не в TRUSTED_PROXIES

    assert client_ip(Request()) == "203.0.113.9"

    class TrustedRequest(Request):
        class client:
            host = "172.18.0.5"  # внутренняя docker-сеть → XFF доверяем

    assert client_ip(TrustedRequest()) == "1.2.3.4"


# --- H-3: атомарность и дедуп по file_hash -----------------------------------


def test_material_create_dedupes_and_uses_on_conflict() -> None:
    source = (APP_DIR / "services" / "materials_service.py").read_text(encoding="utf-8")
    assert "on_conflict_do_nothing(index_elements=[\"file_hash\"])" in source
    assert "prepared" in source, "файлы должны делиться на новые/дубликаты до создания"
    assert "asyncio.to_thread(storage.upload" in source
    assert "stage_index_material" in source and "_drain_outbox_after_commit" in source


# --- M-4: пустой запрос не отдаёт всю библиотеку -----------------------------


def test_search_rejects_symbol_only_query() -> None:
    source = (APP_DIR / "routers" / "search.py").read_text(encoding="utf-8")
    repo_source = (APP_DIR / "repositories" / "search_repo.py").read_text(encoding="utf-8")
    assert "Уточните запрос" in source
    assert "empty_tokens" in source and "search_materials_fts" in repo_source
    assert source.index("Уточните запрос") < source.index("MaterialListOut(")


# --- M-2 / M-3: контакты и плейсхолдеры --------------------------------------


def test_mask_contacts_keeps_teacher_names() -> None:
    text = "Проверил: Петров П.П.\nПочта: student@mai.ru, тел. +7 999 123-45-67"
    masked = privacy.mask_contacts(text)
    assert "student@mai.ru" not in masked
    assert "123-45-67" not in masked
    assert "Петров П.П." in masked, "ФИО преподавателя не маскируется"


def test_clean_placeholder_normalizes_empty_markers() -> None:
    for value in ("[пусто]", "пусто", "-", "—", "None", "null", "N/A", "не указано"):
        assert privacy.clean_placeholder(value) == "", value
    assert privacy.clean_placeholder("Иванов И.И.") == "Иванов И.И."


def test_material_naming_strips_md_and_cuts_sentence() -> None:
    title = material_naming.fallback_title(
        discipline="Базы данных", material_type="lecture", filename="lecture.md"
    )
    assert "(MD)" not in title

    cleaned = material_naming.sanitize_description(
        "# Тема 3 * : Понятие транзакции и ее роль в СУБД. Далее идут примеры и упражнения."
    )
    assert "#" not in cleaned and "*" not in cleaned
    assert cleaned.startswith("Тема 3")


def main() -> int:
    """Раннер без pytest (в образе backend pytest нет): `python -m tests.test_phase10_fixes`."""
    checks = {
        "ingest_fail_closed": test_require_ingest_token_fail_closed,
        "ingest_streaming": test_ingest_streams_upload_with_limit,
        "rate_limit_no_quota_burn": test_rate_limit_refusal_does_not_consume_global_quota,
        "xff_trusted_only": test_client_ip_ignores_xff_from_untrusted_peer,
        "dedup_on_conflict": test_material_create_dedupes_and_uses_on_conflict,
        "search_symbol_only": test_search_rejects_symbol_only_query,
        "mask_contacts": test_mask_contacts_keeps_teacher_names,
        "clean_placeholder": test_clean_placeholder_normalizes_empty_markers,
        "naming_md_and_sentence": test_material_naming_strips_md_and_cuts_sentence,
    }
    failed: list[str] = []
    for name, check in checks.items():
        try:
            check()
            print(f"OK   {name}")
        except Exception as exc:  # noqa: BLE001 — раннер печатает причину
            failed.append(name)
            print(f"FAIL {name}: {type(exc).__name__}: {exc}")
    ok = not failed
    print(f"ИТОГ: {'OK' if ok else 'FAIL'} ({len(checks)} проверок)")
    return 0 if ok else 2


if __name__ == "__main__":
    raise SystemExit(main())


