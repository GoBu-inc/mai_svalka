"""Офлайн-тесты LLM-клиента scraper (Фаза 19): только DeepSeek, breaker, stub.

GigaChat полностью отключён: цепочка не содержит провайдера, fallback пуст.
Запуск: docker compose exec scraper python -m pytest tests/test_llm_fallback.py -q
"""
from __future__ import annotations

import json
from dataclasses import replace

import pytest

from scraper.ai import client as ai_client
from scraper.ai.client import DeepSeekJSON, LLMError, llm_health, reset_breaker
from scraper.settings import get_settings


def make_settings(tmp_path, **overrides):
    base = replace(
        get_settings(),
        llm_provider="deepseek",
        llm_fallback_provider="",
        llm_cooldown_seconds=300.0,
        llm_timeout=5.0,
        llm_rps=1000.0,
        deepseek_api_key="test-deepseek-key",
        deepseek_base_url="https://deepseek.test",
        deepseek_model="deepseek-flash",
        redis_url="",
        llm_budget_state=str(tmp_path / "llm_budget.json"),
    )
    return replace(base, **overrides) if overrides else base


@pytest.fixture(autouse=True)
def _clean_state():
    reset_breaker()
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()
    reset_breaker()


def _raise_deepseek(status: int):
    calls = {"count": 0}

    def fake(self, system: str, user: str, **kwargs) -> str:
        calls["count"] += 1
        raise LLMError(f"DeepSeek HTTP {status}", provider="deepseek", status=status)

    return fake, calls


def test_no_gigachat_alias_and_deepseek_only_chain(tmp_path):
    assert not hasattr(ai_client, "GigaChatJSON")
    assert not hasattr(get_settings(), "gigachat_credentials")
    client = DeepSeekJSON(make_settings(tmp_path))
    assert client.chain == ["deepseek"]
    assert client.available is True


def test_breaker_skips_retry_on_hard_error(monkeypatch, tmp_path):
    monkeypatch.setattr(ai_client.time, "sleep", lambda seconds: None)
    fake, calls = _raise_deepseek(402)
    monkeypatch.setattr(DeepSeekJSON, "_call_deepseek", fake)
    client = DeepSeekJSON(make_settings(tmp_path))
    assert client.complete_json("system", "user", stub={"stub": True}) == {"stub": True}
    assert calls["count"] == 1, "после 402 повторные попытки не идут в сеть"
    assert ai_client.breaker_remaining("deepseek") > 290


def test_breaker_disabled_with_zero_cooldown(monkeypatch, tmp_path):
    monkeypatch.setattr(ai_client.time, "sleep", lambda seconds: None)
    fake, calls = _raise_deepseek(402)
    monkeypatch.setattr(DeepSeekJSON, "_call_deepseek", fake)
    client = DeepSeekJSON(make_settings(tmp_path, llm_cooldown_seconds=0.0))
    client.complete_json("system", "user", stub={})
    assert calls["count"] == 3
    assert ai_client.breaker_remaining("deepseek") == 0.0


def test_stub_provider_does_not_touch_network(monkeypatch, tmp_path):
    def boom(self, system: str, user: str, **kwargs) -> str:
        raise AssertionError("stub не должен обращаться к сети")

    monkeypatch.setattr(DeepSeekJSON, "_call_deepseek", boom)
    client = DeepSeekJSON(make_settings(tmp_path, llm_provider="stub"))
    assert client.available is False
    assert client.chain == []
    assert client.complete_json("system", "user", stub={"stub": True}) == {"stub": True}


def test_legacy_gigachat_values_are_ignored(monkeypatch, tmp_path):
    monkeypatch.setenv("SCRAPER_LLM_PROVIDER", "gigachat")
    monkeypatch.setenv("SCRAPER_LLM_FALLBACK_PROVIDER", "gigachat")
    get_settings.cache_clear()
    settings = get_settings()
    assert settings.llm_provider == "deepseek"
    assert settings.llm_fallback_provider == ""
    assert DeepSeekJSON(settings).chain == ["deepseek"]


def test_legacy_scraper_llm_mode_stub(monkeypatch):
    monkeypatch.delenv("SCRAPER_LLM_PROVIDER", raising=False)
    monkeypatch.setenv("SCRAPER_LLM_MODE", "stub")
    get_settings.cache_clear()
    assert get_settings().llm_provider == "stub"


def test_llm_health_has_no_secrets(tmp_path):
    settings = make_settings(tmp_path)
    health = llm_health(settings)
    dumped = json.dumps(health, ensure_ascii=False)
    assert health["primary"] == {"provider": "deepseek", "configured": True, "cooldown": 0.0}
    assert health["fallback"]["provider"] is None
    assert health["fallback"]["configured"] is False
    assert "test-deepseek-key" not in dumped


def test_deepseek_payload_model_reasoning_and_max_tokens(monkeypatch, tmp_path):
    captured: dict = {}

    class FakeResponse:
        status_code = 200

        def raise_for_status(self) -> None:
            return None

        def json(self) -> dict:
            return {
                "choices": [{"message": {"content": '{"ok": true}'}}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 5},
            }

    class FakeHttpClient:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def post(self, url, *, json=None, headers=None):
            captured["url"] = url
            captured["payload"] = json
            captured["headers"] = headers
            return FakeResponse()

    monkeypatch.setattr(ai_client.httpx, "Client", FakeHttpClient)
    client = DeepSeekJSON(make_settings(tmp_path))
    assert client.complete_json("system", "верни json", stub={}) == {"ok": True}
    assert captured["payload"]["model"] == "deepseek-flash"
    assert captured["payload"]["reasoning_effort"] == "none"
    assert captured["payload"]["max_tokens"] == 400
    assert captured["url"] == "https://deepseek.test/chat/completions"
    assert captured["headers"]["Authorization"].startswith("Bearer ")
