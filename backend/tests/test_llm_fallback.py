"""Офлайн-тесты LLM backend (Фаза 19): только DeepSeek, breaker, статус без секретов.

Запуск: `docker compose exec backend python -m tests.test_llm_fallback`
GigaChat отключён полностью (не в цепочке и не вызывается по сети).
"""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import httpx

import app.llm_client as llm

_ORIG_SETTINGS = llm.settings
_ORIG_BACKOFF = llm._backoff
_ORIG_ASYNC = httpx.AsyncClient
_ORIG_SYNC = httpx.Client


class FakeAsyncClient:
    handler = None
    calls: list[str] = []

    def __init__(self, *a, **k):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def post(self, url, *, json=None, headers=None):
        FakeAsyncClient.calls.append(url)
        return FakeAsyncClient.handler(url, json, headers)


class FakeClient:
    calls: list[str] = []
    captured: dict = {}

    def __init__(self, *a, **k):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def post(self, url, *, json=None, headers=None):
        FakeClient.calls.append(url)
        FakeClient.captured = {"url": url, "payload": json, "headers": headers}
        return ok_response()


def ok_response(text: str = "ответ") -> httpx.Response:
    return httpx.Response(200, json={"choices": [{"message": {"content": text}}]})


def make_settings(**overrides):
    base = dict(
        llm_provider="deepseek",
        llm_fallback_provider="gigachat",
        llm_cooldown_seconds=300.0,
        deepseek_api_key="test-deepseek-key",
        deepseek_base_url="https://deepseek.test",
        deepseek_model="deepseek-flash",
        deepseek_timeout=5.0,
        deepseek_chat_reasoning_effort="low",
        deepseek_autoheal_reasoning_effort="none",
        llm_max_output_tokens=400,
        redis_url="",
        llm_budget_state="/tmp/test_llm_fallback_budget.json",
        gigachat_credentials="test-gigachat-credentials",
    )
    base.update(overrides)
    return SimpleNamespace(**base)


class Case:
    def __init__(self) -> None:
        self.failures = 0
        self.total = 0

    def check(self, condition: bool, message: str) -> bool:
        self.total += 1
        if not condition:
            self.failures += 1
            print(f"FAIL {message}")
        return bool(condition)


def prepare(settings, *, async_handler=None, sync_handler=None) -> None:
    llm.reset_runtime_state()
    llm.settings = settings
    llm._backoff = lambda attempt: 0.0
    FakeAsyncClient.calls = []
    FakeClient.calls = []
    FakeAsyncClient.handler = async_handler or (lambda url, payload, headers: ok_response())
    httpx.AsyncClient = FakeAsyncClient
    httpx.Client = FakeClient


def test_deepseek_success(case: Case) -> None:
    captured: dict = {}

    def handler(url, payload, headers):
        captured["payload"] = payload
        return ok_response("ответ")

    prepare(make_settings(), async_handler=handler)

    async def scenario():
        text = await llm.chat([{"role": "user", "content": "вопрос"}])
        return text, llm.provider_used()

    text, used = asyncio.run(scenario())
    case.check(text == "ответ", "DeepSeek вернул ответ")
    case.check(used == "deepseek", f"provider_used()={used!r}")
    case.check(len(FakeAsyncClient.calls) == 1, "ровно один запрос в DeepSeek")
    case.check(captured["payload"]["reasoning_effort"] == "low", "живой чат: reasoning_effort=low")
    case.check(captured["payload"]["model"] == "deepseek-flash", "модель deepseek-flash")


def test_deepseek_only_chain(case: Case) -> None:
    prepare(make_settings())
    case.check(llm.provider_chain() == ["deepseek"], "цепочка только deepseek")
    case.check(llm.fallback_provider() is None, "GigaChat не в fallback")
    case.check(llm.provider() == "deepseek", "legacy gigachat → deepseek")


def test_breaker_skips_primary(case: Case) -> None:
    prepare(
        make_settings(),
        async_handler=lambda url, payload, headers: httpx.Response(402),
    )
    for _ in range(2):
        try:
            asyncio.run(llm.chat([{"role": "user", "content": "q"}]))
        except llm.LLMUnavailable:
            pass
    case.check(len(FakeAsyncClient.calls) == 1, "breaker: второй вызов не идёт в сеть")
    case.check(llm.breaker_remaining("deepseek") > 290, "breaker на ~300 c после 402")


def test_stub_and_gigachat_disabled(case: Case) -> None:
    prepare(make_settings(llm_provider="stub"))
    case.check(llm.provider_chain() == [], "stub → пустая цепочка")
    try:
        asyncio.run(llm.chat([{"role": "user", "content": "q"}]))
        case.check(False, "stub должен бросать LLMUnavailable")
    except llm.LLMUnavailable:
        case.check(True, "stub без сети")

    try:
        asyncio.run(llm.gigachat_chat([{"role": "user", "content": "q"}]))
        case.check(False, "gigachat_chat должен быть отключён")
    except llm.LLMUnavailable:
        case.check(True, "gigachat_chat отключён без сети")
    try:
        llm.gigachat_chat_sync([{"role": "user", "content": "q"}])
        case.check(False, "gigachat_chat_sync должен быть отключён")
    except llm.LLMUnavailable:
        case.check(True, "gigachat_chat_sync отключён без сети")


def test_sync_payload_and_status(case: Case) -> None:
    prepare(make_settings())
    text = llm.chat_sync([{"role": "user", "content": "json"}], json_mode=True)
    payload = FakeClient.captured.get("payload") or {}
    case.check(text == "ответ", "sync DeepSeek вернул ответ")
    case.check(payload.get("reasoning_effort") == "none", "фон: reasoning_effort=none")
    case.check(payload.get("max_tokens") == 400, "фон: max_tokens=400")
    case.check(payload.get("model") == "deepseek-flash", "фон: deepseek-flash")

    status = llm.llm_status()
    dumped = json.dumps(status, ensure_ascii=False)
    case.check(status["primary"]["provider"] == "deepseek", "primary = deepseek")
    case.check(status["fallback"]["provider"] is None, "fallback = None")
    case.check(status["last_provider"] == "deepseek", "last_provider = deepseek")
    case.check("test-deepseek-key" not in dumped, "ключ не попал в статус")
    case.check("test-gigachat-credentials" not in dumped, "credentials не попали в статус")


def main() -> int:
    case = Case()
    tests = [
        test_deepseek_success,
        test_deepseek_only_chain,
        test_breaker_skips_primary,
        test_stub_and_gigachat_disabled,
        test_sync_payload_and_status,
    ]
    try:
        for test in tests:
            print(f"--- {test.__name__}")
            test(case)
    finally:
        llm.settings = _ORIG_SETTINGS
        llm._backoff = _ORIG_BACKOFF
        httpx.AsyncClient = _ORIG_ASYNC
        httpx.Client = _ORIG_SYNC
        llm.reset_runtime_state()

    if case.failures:
        print(f"ИТОГ: FAIL ({case.failures})")
        return 1
    print(f"ИТОГ: OK ({case.total} проверок)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
