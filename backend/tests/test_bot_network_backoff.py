"""Тесты стабилизации Telegram-бота: BackoffConfig, ThrottledWarningFilter и circuit-breaker воркеров.

Запуск: `docker compose exec -T backend python -m tests.test_bot_network_backoff`
"""
from __future__ import annotations

import asyncio
import importlib.util
import logging
import pathlib
import sys
from unittest.mock import AsyncMock, patch

TESTS_DIR = pathlib.Path(__file__).resolve().parent
BACKEND_DIR = TESTS_DIR.parent
APP_DIR = BACKEND_DIR / "app"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))


def _has_aiogram() -> bool:
    return importlib.util.find_spec("aiogram") is not None


def test_bot_polling_backoff_and_filter_contracts() -> None:
    bot_src = (APP_DIR / "bot.py").read_text(encoding="utf-8")
    assert "BackoffConfig(min_delay=2.0, max_delay=120.0, factor=2.0, jitter=0.2)" in bot_src
    assert "ThrottledWarningFilter" in bot_src
    assert '"aiogram.dispatcher"' in bot_src
    assert '"aiogram.event"' in bot_src

    if not _has_aiogram():
        print("SKIP aiogram runtime checks: aiogram не установлен")
        return

    import app.bot as bot_mod

    for lg_name in ("aiogram.dispatcher", "aiogram.event"):
        lg = logging.getLogger(lg_name)
        assert any(isinstance(f, bot_mod.ThrottledWarningFilter) for f in lg.filters), (
            f"ThrottledWarningFilter не прикреплён к {lg_name}"
        )

    flt = bot_mod.ThrottledWarningFilter(window_sec=60.0)
    rec1 = logging.LogRecord("aiogram.dispatcher", logging.WARNING, "x.py", 1, "Polling error", (), None)
    rec2 = logging.LogRecord("aiogram.dispatcher", logging.WARNING, "x.py", 1, "Polling error", (), None)
    rec_err = logging.LogRecord("aiogram.dispatcher", logging.ERROR, "x.py", 1, "Polling error", (), None)
    rec_other = logging.LogRecord("aiogram.event", logging.WARNING, "x.py", 1, "Other warn", (), None)
    assert flt.filter(rec1) is True
    assert flt.filter(rec2) is False
    assert flt.filter(rec_other) is True
    assert flt.filter(rec_err) is True


def test_telegram_network_backoff_schedule_and_summary() -> None:
    if not _has_aiogram():
        print("SKIP telegram_network_backoff_schedule: aiogram не установлен")
        return

    from app.bot_routers.alerts_worker import TelegramNetworkBackoff, is_tg_network_error

    assert is_tg_network_error(OSError("network unreachable")) is True
    assert is_tg_network_error(TimeoutError("timed out")) is True
    assert is_tg_network_error(ValueError("bad value")) is False

    from aiogram.exceptions import TelegramNetworkError

    net_exc = TelegramNetworkError(method=None, message="ClientConnectorError")  # type: ignore[arg-type]
    assert is_tg_network_error(net_exc) is True

    bk = TelegramNetworkBackoff(delays=(60.0, 180.0, 600.0), summary_interval_sec=300.0)
    warnings: list[str] = []

    class _CapHandler(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            warnings.append(self.format(record))

    aw_logger = logging.getLogger("app.bot_routers.alerts_worker")
    cap = _CapHandler()
    aw_logger.addHandler(cap)
    try:
        # 1-й сбой при t=100 -> 60s, 1 summary warning.
        d1 = bk.record_failure(net_exc, source="alerts_worker", now=100.0)
        assert d1 == 60.0
        assert bk.is_open(now=120.0) is True
        assert abs(bk.remaining(now=120.0) - 40.0) < 1e-6

        # Повторный вызов внутри окна (t=120 < 160) не эскалирует стадию и не спамит лог.
        d_same = bk.record_failure(net_exc, source="moderation_worker", now=120.0)
        assert d_same == 40.0
        assert len(warnings) == 1

        # 2-й сбой после истечения 60s (t=165 >= 160) -> 180s, но summary-лог подавлен (< 300s).
        d2 = bk.record_failure(net_exc, source="alerts_worker", now=165.0)
        assert d2 == 180.0
        assert len(warnings) == 1

        # 3-й сбой после истечения 180s (t=350 >= 345) -> 600s, всё ещё < 300s от t=100 (250s).
        d3 = bk.record_failure(net_exc, source="alerts_worker", now=350.0)
        assert d3 == 600.0
        assert len(warnings) == 1

        # 4-й сбой после истечения 600s (t=960) -> 600s (cap) + новый summary warning (> 300s).
        d4 = bk.record_failure(net_exc, source="alerts_worker", now=960.0)
        assert d4 == 600.0
        assert len(warnings) == 2

        bk.record_success()
        assert bk.is_open(now=961.0) is False
        assert bk.remaining(now=961.0) == 0.0
    finally:
        aw_logger.removeHandler(cap)


def test_workers_trip_circuit_breaker_on_network_error() -> None:
    if not _has_aiogram():
        print("SKIP workers_trip_circuit_breaker: aiogram не установлен")
        return

    from aiogram.exceptions import TelegramNetworkError

    from app.bot_routers import alerts_worker, background_workers

    class _Resp:
        def __init__(self, code: int, payload) -> None:  # noqa: ANN001
            self.status_code = code
            self._payload = payload
            self.text = ""

        def json(self):
            return self._payload

    class _FailTgBot:
        def __init__(self) -> None:
            self.calls = 0

        async def send_message(self, *_a, **_kw):
            self.calls += 1
            raise TelegramNetworkError(method=None, message="Cannot connect to api.telegram.org")  # type: ignore[arg-type]

    async def _run() -> None:
        alerts_worker.tg_network_backoff.reset()
        bot_stub = _FailTgBot()

        async def _fake_api(_method: str, path: str, **_kw):
            if path == "/health/ready":
                return _Resp(200, {"ok": True})
            if path == "/scraper/alerts-status":
                return _Resp(200, {"scraper_ok": False, "outbox_dead": 2})
            if path == "/scraper/moderation":
                return _Resp(200, [{"id": 1}, {"id": 2}])
            return _Resp(200, [])

        with (
            patch.object(alerts_worker, "_admin_chat_id", return_value=12345),
            patch.object(alerts_worker, "_cur_bot", return_value=bot_stub),
            patch.object(alerts_worker, "_cur_api_call", return_value=_fake_api),
            patch.object(alerts_worker.bot_storage, "bot_state_get", AsyncMock(return_value=(False, None))),
            patch.object(background_workers, "_admin_chat_id", return_value=12345),
            patch.object(background_workers, "_cur_bot", return_value=bot_stub),
            patch.object(background_workers, "_cur_api_call", return_value=_fake_api),
        ):
            # 1-й вызов alerts_poll_once получает сетевую ошибку на 1-м алерте, рвёт цикл и открывает breaker.
            sent_a = await alerts_worker.alerts_poll_once(now=1000.0)
            assert sent_a == 0
            assert bot_stub.calls == 1
            assert alerts_worker.tg_network_backoff.is_open() is True

            # Пока breaker открыт, moderation_poll_once и discovery_digest_once НЕ долбят Telegram.
            sent_m, err_m = await background_workers.moderation_poll_once()
            sent_d = await background_workers.discovery_digest_once(now=1000.0)
            assert (sent_m, err_m, sent_d) == (0, None, 0)
            assert bot_stub.calls == 1
        alerts_worker.tg_network_backoff.reset()

    asyncio.run(_run())


def main() -> int:
    tests = [
        ("bot_polling_backoff_and_filter_contracts", test_bot_polling_backoff_and_filter_contracts),
        ("telegram_network_backoff_schedule_and_summary", test_telegram_network_backoff_schedule_and_summary),
        ("workers_trip_circuit_breaker_on_network_error", test_workers_trip_circuit_breaker_on_network_error),
    ]
    for name, fn in tests:
        fn()
        print(f"OK   {name}")
    print(f"ИТОГ: OK ({len(tests)}/{len(tests)} проверок)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
