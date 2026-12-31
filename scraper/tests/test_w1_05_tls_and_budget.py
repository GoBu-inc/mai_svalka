"""Тесты W1-05 для scraper: гейт SCRAPER_ALLOW_INSECURE_TLS, доверенные домены МАИ и Lua-бюджет LLM."""
from __future__ import annotations

import logging
from types import SimpleNamespace

from scraper import crawler
from scraper.ai import budget


def _fake_settings(
    tmp_path,
    *,
    allow_insecure_tls: bool = False,
    redis_url: str = "",
    trusted_mai_tls_domains: tuple[str, ...] = (
        "mai.ru",
        "institutes.mai.ru",
        "files.mai.ru",
        "strela.mai.ru",
        "mai904.ru",
    ),
):
    return SimpleNamespace(
        verify_ssl=True,
        allow_insecure_tls=allow_insecure_tls,
        trusted_mai_tls_domains=trusted_mai_tls_domains,
        redis_url=redis_url,
        llm_budget_state=str(tmp_path / "llm_budget.json"),
        image_hash_path=str(tmp_path / "image_hashes.json"),
        image_phash_distance=6,
        llm_max_calls_per_day=3,
        vision_max_calls_per_day=2,
        llm_max_daily_yuan=5.0,
        deepseek_price_cache_hit_per_m=0.1,
        deepseek_price_input_per_m=1.0,
        deepseek_price_output_per_m=4.0,
        user_agent="test-agent",
        http_timeout=5.0,
        delay_min=0.0,
        delay_max=0.0,
        allow_local_domains=False,
        max_depth_default=0,
        max_pages_default=1,
        max_file_mb=10,
        max_ingest_per_run=1,
        max_processing_materials=1,
        auto_approve_confidence=0.8,
        auto_approve_confidence_official=0.6,
        trusted_domains=("mai.ru",),
    )


def _dummy_source(
    *,
    base_url: str = "https://untrusted.example.org/",
    allowed_domains: list[str] | None = None,
    config_json: dict | None = None,
) -> dict:
    cfg = {"verify_ssl": False, "seed_urls": []}
    if config_json is not None:
        cfg = dict(config_json)
    return {
        "id": 1,
        "name": "TestSource",
        "base_url": base_url,
        "source_type": "department",
        "adapter_name": "universal",
        "allowed_domains": allowed_domains if allowed_domains is not None else ["untrusted.example.org"],
        "max_pages": 1,
        "config_json": cfg,
    }


def _patch_crawler(monkeypatch, seen_verify: list[bool], seen_policies: list[str], adapter_cfg: dict) -> None:
    class _DummyClient:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    def _fake_make_client(_settings, verify=None, **kwargs):
        seen_verify.append(bool(verify))
        seen_policies.append(str(kwargs.get("tls_policy") or "strict"))
        return _DummyClient()

    class _DummyAdapter:
        name = "universal"
        config = dict(adapter_cfg)

        def seed_urls(self):
            return []

    monkeypatch.setattr(crawler, "make_client", _fake_make_client)
    monkeypatch.setattr(crawler, "create_adapter", lambda *_a, **_k: _DummyAdapter())
    monkeypatch.setattr(crawler.repository, "create_run", lambda *_a, **_k: 1)
    monkeypatch.setattr(crawler.repository, "finish_run", lambda *_a, **_k: None)
    monkeypatch.setattr(crawler.repository, "update_source_state", lambda *_a, **_k: None)


def test_crawler_ignores_verify_ssl_false_by_default(monkeypatch, tmp_path, caplog):
    seen_verify: list[bool] = []
    seen_policies: list[str] = []
    src = _dummy_source(base_url="https://untrusted.example.org/", allowed_domains=["untrusted.example.org"])
    _patch_crawler(monkeypatch, seen_verify, seen_policies, src["config_json"])

    caplog.set_level(logging.WARNING)
    crawler.run_source(_fake_settings(tmp_path, allow_insecure_tls=False), src)
    assert seen_verify == [True]
    assert "проигнорирован" in caplog.text


def test_crawler_allows_verify_ssl_false_for_trusted_mai_domain(monkeypatch, tmp_path, caplog):
    seen_verify: list[bool] = []
    seen_policies: list[str] = []
    src = _dummy_source(base_url="https://kaf305.mai.ru/", allowed_domains=["kaf305.mai.ru"])
    _patch_crawler(monkeypatch, seen_verify, seen_policies, src["config_json"])

    caplog.set_level(logging.WARNING)
    crawler.run_source(_fake_settings(tmp_path, allow_insecure_tls=False), src)
    assert seen_verify == [False]
    assert seen_policies == ["insecure_trusted"]
    assert "TLS-проверка отключена" in caplog.text


def test_crawler_rejects_tls_policies_for_untrusted_domain(monkeypatch, tmp_path, caplog):
    seen_verify: list[bool] = []
    seen_policies: list[str] = []
    src = _dummy_source(
        base_url="https://evil-discovery.example.com/",
        allowed_domains=["evil-discovery.example.com"],
        config_json={"tls_policy": "insecure_trusted", "seed_urls": []},
    )
    _patch_crawler(monkeypatch, seen_verify, seen_policies, src["config_json"])

    caplog.set_level(logging.WARNING)
    crawler.run_source(_fake_settings(tmp_path, allow_insecure_tls=False), src)
    assert seen_verify == [True]
    assert "проигнорирован" in caplog.text


def test_crawler_allows_insecure_tls_when_flag_enabled(monkeypatch, tmp_path, caplog):
    seen_verify: list[bool] = []
    seen_policies: list[str] = []
    src = _dummy_source(base_url="https://untrusted.example.org/", allowed_domains=["untrusted.example.org"])
    _patch_crawler(monkeypatch, seen_verify, seen_policies, src["config_json"])

    caplog.set_level(logging.WARNING)
    crawler.run_source(_fake_settings(tmp_path, allow_insecure_tls=True), src)
    assert seen_verify == [False]
    assert "TLS-проверка отключена" in caplog.text


def test_budget_reserve_call_uses_lua_and_warns_on_fallback(monkeypatch, tmp_path, caplog):
    captured_cmds: list[tuple[str, ...]] = []

    def _fake_cmd_ok(url, *args, **kwargs):
        captured_cmds.append(args)
        if args[0] == "EVAL":
            return ["1", "", "1", "0.0"]
        return "OK"

    monkeypatch.setattr(budget, "_redis_command", _fake_cmd_ok)
    cfg = _fake_settings(tmp_path, redis_url="redis://redis:6379/0")
    allowed, reason = budget.reserve_call(cfg, "text")
    assert allowed is True and reason == ""
    assert captured_cmds and captured_cmds[0][0] == "EVAL"
    assert captured_cmds[0][1] == budget.RESERVE_CALL_LUA

    def _fake_cmd_fail(url, *args, **kwargs):
        raise OSError("connection refused")

    monkeypatch.setattr(budget, "_redis_command", _fake_cmd_fail)
    caplog.set_level(logging.WARNING)
    allowed2, reason2 = budget.reserve_call(cfg, "text")
    assert allowed2 is True and reason2 == ""
    assert "fallback на файл" in caplog.text.lower()
