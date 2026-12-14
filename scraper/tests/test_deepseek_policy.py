"""Фаза 19: экономия токенов DeepSeek, стоп-кран, правила-первыми, троттлинг досье."""
from __future__ import annotations

from dataclasses import replace

import pytest

from scraper import autoheal, maintenance
from scraper.ai import budget
from scraper.ai.classifier import SubjectMatcher, classify_material
from scraper.ai.client import DeepSeekJSON, llm_health
from scraper.ai.prompts import (
    CLASSIFIER_RULES,
    build_classifier_system,
    build_classifier_user,
)
from scraper.settings import get_settings


@pytest.fixture(autouse=True)
def _clean_env():
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def _settings(tmp_path, **overrides):
    base = replace(
        get_settings(),
        llm_provider="deepseek",
        llm_fallback_provider="",
        deepseek_api_key="test-deepseek-key",
        deepseek_base_url="https://deepseek.test",
        deepseek_model="deepseek-flash",
        llm_rps=1000.0,
        llm_timeout=5.0,
        redis_url="",
        llm_budget_state=str(tmp_path / "llm_budget.json"),
        deepseek_autoheal_reasoning_effort="none",
        deepseek_chat_reasoning_effort="low",
        llm_max_input_chars=3000,
        llm_max_output_tokens=400,
        llm_max_calls_per_day=400,
        vision_max_calls_per_day=100,
        llm_max_daily_yuan=3.0,
    )
    return replace(base, **overrides) if overrides else base


class _FakeResponse:
    status_code = 200

    def __init__(self, content: str, usage: dict | None = None):
        self._content = content
        self._usage = usage or {
            "prompt_tokens": 100,
            "prompt_cache_hit_tokens": 40,
            "completion_tokens": 20,
        }

    def raise_for_status(self) -> None:
        return None

    def json(self) -> dict:
        return {
            "choices": [{"message": {"content": self._content}}],
            "usage": self._usage,
        }


class _FakeHttpxClient:
    captured: dict = {}
    fail = False

    def __init__(self, *args, **kwargs):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def post(self, url, *, json=None, headers=None):
        if _FakeHttpxClient.fail:
            raise AssertionError("сеть не должна вызываться")
        _FakeHttpxClient.captured = {"url": url, "payload": json, "headers": headers}
        return _FakeResponse('{"ok": true}')


def test_gigachat_fully_disabled_and_not_in_chain(monkeypatch, tmp_path):
    monkeypatch.setenv("SCRAPER_LLM_PROVIDER", "gigachat")
    monkeypatch.setenv("LLM_FALLBACK_PROVIDER", "gigachat")
    monkeypatch.setenv("SCRAPER_LLM_FALLBACK_PROVIDER", "gigachat")
    get_settings.cache_clear()
    settings = get_settings()
    assert settings.llm_provider == "deepseek"
    assert settings.llm_fallback_provider == ""
    client = DeepSeekJSON(_settings(tmp_path, llm_provider=settings.llm_provider))
    assert client.chain == ["deepseek"]
    health = llm_health(settings)
    assert health["fallback"]["provider"] is None
    assert health["primary"]["provider"] == "deepseek"


def test_payload_reasoning_effort_none_and_limits(monkeypatch, tmp_path):
    captured = {}

    class FakeClient:
        def __init__(self, *a, **k):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def post(self, url, *, json=None, headers=None):
            captured["payload"] = json
            captured["url"] = url
            return _FakeResponse('{"ok": true}')

    import scraper.ai.client as client_module

    monkeypatch.setattr(client_module.httpx, "Client", FakeClient)
    settings = _settings(tmp_path)
    client = DeepSeekJSON(settings)
    assert client.complete_json("system", "user", stub={}) == {"ok": True}
    payload = captured["payload"]
    assert payload["model"] == "deepseek-flash"
    assert payload["reasoning_effort"] == "none"
    assert payload["max_tokens"] == 400
    assert payload["response_format"] == {"type": "json_object"}
    assert client.last_call_ok is True
    assert client.last_usage["prompt_tokens"] == 100
    assert client.last_usage["prompt_cache_hit_tokens"] == 40
    assert client.last_usage["yuan"] > 0
    snap = budget.snapshot(settings)
    assert snap["text_calls"] == 1
    assert snap["prompt_cache_hit_tokens"] == 40


def test_daily_yuan_stop_cock_blocks_without_network(monkeypatch, tmp_path):
    settings = _settings(tmp_path, llm_max_daily_yuan=0.000001)
    budget.record_usage(
        settings,
        {"prompt_tokens": 100000, "completion_tokens": 100000, "prompt_cache_hit_tokens": 0},
        kind="text",
    )
    allowed, reason = budget.check_budget(settings, "text")
    assert allowed is False
    assert "LLM_MAX_DAILY_YUAN" in reason

    _FakeHttpxClient.fail = True
    import scraper.ai.client as client_module

    monkeypatch.setattr(client_module.httpx, "Client", _FakeHttpxClient)
    try:
        client = DeepSeekJSON(settings)
        data = client.complete_json("system", "user", stub={"stub": True})
        assert data == {"stub": True}
        assert client.last_call_ok is False
    finally:
        _FakeHttpxClient.fail = False
    assert budget.snapshot(settings)["text_calls"] == 0


def test_classifier_skips_deepseek_when_free_rules_confident(tmp_path):
    class BombAI:
        def complete_json(self, *a, **k):
            raise AssertionError("DeepSeek не должен вызываться при уверенном subject_id")

    settings = _settings(tmp_path)
    matcher = SubjectMatcher(
        [{"id": 1, "canonical_name": "Математический анализ", "aliases": ["матан"]}]
    )
    result = classify_material(
        BombAI(),
        settings,
        matcher,
        url="https://example.org/files/matan_konspekt.pdf",
        page_title="матан конспект",
        anchor_text="Скачать",
        filename="matan_konspekt.pdf",
        mime="application/pdf",
        size_bytes=1024,
        page_markdown="очень длинный текст " * 1000,
    )
    assert result["classification_source"] == "rules"
    assert result["canonical_subject"] == "Математический анализ"
    assert result["subject_id"] == 1
    assert result["confidence"] >= 0.7


def test_classifier_uses_topic_title_for_free_match(tmp_path):
    class BombAI:
        def complete_json(self, *a, **k):
            raise AssertionError("topic_title должен был решить бесплатно")

    matcher = SubjectMatcher(
        [{"id": 3, "canonical_name": "Дискретная математика", "aliases": ["дискретка"]}]
    )
    result = classify_material(
        BombAI(),
        _settings(tmp_path),
        matcher,
        url="https://t.me/c/1/2",
        page_title="Чат",
        anchor_text="фото",
        filename="photo_2026.jpg",
        mime="image/jpeg",
        size_bytes=100,
        page_markdown="",
        topic_title="Дискретная математика",
    )
    assert result["classification_source"] == "rules"
    assert result["subject_id"] == 3


def test_classifier_truncates_input_and_static_prompt_first(tmp_path):
    captured = {}

    class CaptureAI:
        last_call_ok = True

        def complete_json(self, system, user, *, stub=None, retries=3):
            captured["system"] = system
            captured["user"] = user
            return {
                "is_educational": True,
                "confidence": 0.8,
                "material_type": "конспект",
                "canonical_subject": "Физика",
                "new_subject_suggestion": None,
                "course": 1,
                "institute_number": None,
                "teacher_name": None,
                "clean_title": "Конспект",
            }

    settings = _settings(tmp_path, llm_max_input_chars=3000)
    matcher = SubjectMatcher([{"id": 5, "canonical_name": "Физика", "aliases": ["физика"]}])
    long_text = "НАЧАЛО_ТЕКСТА " + ("x" * 5000) + " ХВОСТ_КНИГИ_123456789"
    classify_material(
        CaptureAI(),
        settings,
        matcher,
        url="https://example.org/file.pdf",
        page_title="Файл",
        anchor_text="Скачать",
        filename="document.pdf",
        mime="application/pdf",
        size_bytes=1024,
        page_markdown=long_text,
    )
    assert captured["system"].startswith(CLASSIFIER_RULES)
    assert "СХЕМА ОТВЕТА" in captured["system"]
    assert "СПРАВОЧНИК ПРЕДМЕТОВ" in captured["system"]
    assert "СПРАВОЧНИК ПРЕДМЕТОВ" not in captured["user"]
    assert "НАЧАЛО_ТЕКСТА" in captured["user"]
    assert "ХВОСТ_КНИГИ_123456789" not in captured["user"]
    body = captured["user"].split("символов):\n", 1)[1]
    assert len(body) == 3000


def test_prompt_builder_context_limit():
    prompt = build_classifier_user(
        url="u", page_title="t", anchor_text="a", filename="f.pdf",
        mime="pdf", size_kb=1, context="A" * 10000, max_context_chars=3000,
    )
    assert "A" * 3000 in prompt
    assert "A" * 3001 not in prompt
    system = build_classifier_system(["Физика"])
    assert system.startswith(CLASSIFIER_RULES)
    assert "- Физика" in system


def test_dossier_throttling_min_new_reviews():
    from datetime import datetime, timezone

    now = datetime.now(timezone.utc)
    assert maintenance.needs_dossier(
        materials_count=5, last_material_at=now, profile_updated_at=None,
        reviews_count=2, new_reviews_count=2, min_new_reviews=3,
    ) is False
    assert maintenance.needs_dossier(
        materials_count=5, last_material_at=now, profile_updated_at=None,
        reviews_count=3, new_reviews_count=3, min_new_reviews=3,
    ) is True
    assert maintenance.needs_dossier(
        materials_count=5, last_material_at=now, profile_updated_at=now,
        reviews_count=20, new_reviews_count=2, min_new_reviews=3,
    ) is False
    assert maintenance.needs_dossier(
        materials_count=5, last_material_at=now, profile_updated_at=now,
        reviews_count=20, new_reviews_count=3, min_new_reviews=3,
    ) is True


def test_autoheal_llm_gate_policy():
    clean = {
        "status": "ready",
        "subject_id": 5,
        "has_open_report": False,
        "ai_confidence": 0.9,
        "markup_quality": "clean",
        "heal_retry_count": 0,
    }
    assert autoheal.should_call_llm_for_material(clean) is False
    assert autoheal.should_call_llm_for_material({**clean, "markup_quality": "dirty"}) is False
    assert autoheal.should_call_llm_for_material(
        {**clean, "markup_quality": "dirty", "heal_retry_count": 3}
    ) is False
    assert autoheal.should_call_llm_for_material(
        {**clean, "markup_quality": "dirty", "subject_id": 5, "ai_confidence": 0.95}
    ) is False
    assert autoheal.should_call_llm_for_material(
        {**clean, "markup_quality": "dirty", "subject_id": None, "ai_confidence": None}
    ) is True
    assert autoheal.should_call_llm_for_material(
        {**clean, "markup_quality": "dirty", "has_open_report": True}
    ) is True
