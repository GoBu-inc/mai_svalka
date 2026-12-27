"""Тесты закрытия P0/P1 аудита 11.12.2026 — БЕЗ сети, torch и реальных LLM.

Запуск: `docker compose exec backend python -m tests.test_security_p0`
(или `pytest tests/test_security_p0.py -q`).

Проверяем:
* `require_admin` работает **fail-closed**: пустой `ADMIN_API_TOKEN` → 403,
  неверный токен → 403, верный → доступ есть;
* внутренняя инструкция промпта `ai_assistant_instructions` не публикуется
  в схемах `TeacherDetailOut` / `TeacherCardOut`;
* лимитер `/search/ai` режет запросы по токену/IP/суткам и не падает 500,
  когда Redis недоступен (in-memory fallback);
* в исходнике `/search/ai` есть границы `q` (2…500) и проверка лимита стоит
  ДО вызова LLM-функций;
* `worker` проверяет остаточные ПДн и умеет не писать «грязные» чанки.
"""
from __future__ import annotations

import asyncio
import pathlib
import sys

from fastapi import HTTPException

from app import deps
from app.config import settings
from app.schemas_knowledge import TeacherCardOut, TeacherDetailOut
from app.services.rate_limit import LimitDecision, RateLimiter


class _BrokenRedis:
    """Клиент, который всегда падает: проверяем in-memory fallback."""

    def pipeline(self) -> None:
        raise ConnectionError("redis is down")


def _call_require_admin(token: str | None) -> str:
    """Возвращает 'ok' или '403:<code>' — без проброса исключения наружу."""
    try:
        asyncio.run(deps.require_admin(x_admin_token=token))
        return "ok"
    except HTTPException as exc:
        return f"403:{exc.status_code}"


def test_require_admin_fail_closed_when_token_not_configured() -> None:
    original = settings.admin_api_token
    settings.admin_api_token = None
    try:
        assert _call_require_admin(None) == "403:403"
        assert _call_require_admin("any-token") == "403:403"
    finally:
        settings.admin_api_token = original


def test_require_admin_checks_token() -> None:
    original = settings.admin_api_token
    settings.admin_api_token = "test-admin-token-0123456789"
    try:
        assert _call_require_admin(None) == "403:403"
        assert _call_require_admin("wrong") == "403:403"
        assert _call_require_admin("test-admin-token-0123456789") == "ok"
    finally:
        settings.admin_api_token = original


def test_public_teacher_schemas_hide_internal_instructions() -> None:
    assert "ai_assistant_instructions" not in TeacherDetailOut.model_fields
    assert "ai_assistant_instructions" not in TeacherCardOut.model_fields


def test_rate_limiter_blocks_by_token() -> None:
    limiter = RateLimiter(per_token=2, per_ip=100, per_day=100, client=_BrokenRedis())

    async def scenario() -> list[LimitDecision]:
        return [
            await limiter.check(token="same-token", ip="10.0.0.1"),
            await limiter.check(token="same-token", ip="10.0.0.1"),
            await limiter.check(token="same-token", ip="10.0.0.1"),
        ]

    first, second, third = asyncio.run(scenario())
    assert first.allowed and second.allowed
    assert third.allowed is False
    assert third.reason == "token_hour"
    assert third.retry_after > 0


def test_rate_limiter_blocks_by_ip_and_day() -> None:
    limiter = RateLimiter(per_token=100, per_ip=2, per_day=3, client=_BrokenRedis())

    async def scenario() -> tuple[LimitDecision, LimitDecision, LimitDecision]:
        one = await limiter.check(token="t1", ip="10.0.0.2")
        two = await limiter.check(token="t2", ip="10.0.0.2")
        three = await limiter.check(token="t3", ip="10.0.0.2")
        return one, two, three

    one, two, three = asyncio.run(scenario())
    assert one.allowed and two.allowed
    assert three.allowed is False
    assert three.reason in {"ip_hour", "global_day"}


def test_rate_limiter_survives_redis_failure() -> None:
    """Redis недоступен → лимит всё равно работает, но не 500."""
    limiter = RateLimiter(per_token=1, per_ip=1, per_day=1, client=_BrokenRedis())

    async def scenario() -> LimitDecision:
        await limiter.check(token="a", ip="10.0.0.3")
        return await limiter.check(token="a", ip="10.0.0.3")

    assert asyncio.run(scenario()).allowed is False


def test_search_ai_has_bounds_and_limit_before_llm() -> None:
    app_dir = pathlib.Path(__file__).resolve().parents[1] / "app"
    source = (app_dir / "routers" / "search.py").read_text(encoding="utf-8")
    svc_source = "\n".join(
        p.read_text(encoding="utf-8")
        for p in sorted((app_dir / "services" / "ai_search").glob("*.py"))
    )
    assert "min_length=2, max_length=500" in source
    assert "ai_rate_limiter.check(" in source
    # Роутер проверяет rate-limit до делегирования в сервис (где живёт extract_search_keywords).
    assert source.index("ai_rate_limiter.check(") < source.index("ai_search_service.handle_ai_search(")
    assert "extract_search_keywords(q)" in svc_source


def test_teacher_verify_rejects_wrong_patronymic() -> None:
    """«Анатольевич» ≠ «Алексеевич»: сравниваются полные слова, а не первые буквы."""
    from app.services.teacher_verify import parse_author, same_person

    student = parse_author("Иванов Дмитрий Анатольевич")
    teacher = parse_author("Иванов Дмитрий Алексеевич")
    assert student is not None and teacher is not None
    assert same_person(student, teacher) is False

    assert (
        same_person(
            parse_author("Никулин С.П."), parse_author("Никулин Сергей Александрович")
        )
        is False
    )
    assert (
        same_person(
            parse_author("Никулин С.А."), parse_author("Никулин Сергей Александрович")
        )
        is True
    )
    assert (
        same_person(
            parse_author("Кузнецова Е. В."), parse_author("Кузнецова Елена Викторовна")
        )
        is True
    )
    assert parse_author("Оценка:") is None


def test_worker_rejects_residual_pii() -> None:
    """Воркер обязан проверять остаточные ПДн (torch не импортируем: читаем код)."""
    app_dir = pathlib.Path(__file__).resolve().parents[1] / "app"
    source = "\n".join(
        p.read_text(encoding="utf-8") for p in sorted(app_dir.glob("worker*.py"))
    )
    assert "residual_pii(extracted_text)" in source
    assert "privacy_residual" in source
    assert "strict=True" in source


def main() -> int:
    checks = [
        (
            "require_admin_fail_closed",
            test_require_admin_fail_closed_when_token_not_configured,
        ),
        ("require_admin_checks_token", test_require_admin_checks_token),
        (
            "public_schemas_hide_instructions",
            test_public_teacher_schemas_hide_internal_instructions,
        ),
        ("rate_limit_token", test_rate_limiter_blocks_by_token),
        ("rate_limit_ip_day", test_rate_limiter_blocks_by_ip_and_day),
        ("rate_limit_redis_down", test_rate_limiter_survives_redis_failure),
        ("search_ai_bounds", test_search_ai_has_bounds_and_limit_before_llm),
        ("teacher_verify_patronymic", test_teacher_verify_rejects_wrong_patronymic),
        ("worker_residual_pii", test_worker_rejects_residual_pii),
    ]
    failed = 0
    for name, check in checks:
        try:
            check()
            print(f"OK   {name}")
        except AssertionError as exc:
            failed += 1
            print(f"FAIL {name}: {exc}")
    if "torch" in sys.modules:
        failed += 1
        print("FAIL: тест не должен тянуть torch")
    print(f"ИТОГ: {'OK' if not failed else 'FAIL'} ({len(checks)} проверок)")
    return 0 if not failed else 2


if __name__ == "__main__":
    raise SystemExit(main())
