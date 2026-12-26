"""Тесты Пакета W5-04 (B-5.1, P2-18, P2-20, P3-06, P3-11):
наблюдаемость, JSON-логи, маскировка ПДн, Prometheus `/metrics`, prod-hardening и TG-алерты.

Совместим и с лёгким CI (без БД/сети/torch), и с живым dev-стендом.
Запуск: `docker compose exec -T backend python -m tests.test_w5_04_observability_and_hardening`
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import pathlib
import sys
from unittest.mock import AsyncMock, patch

BACKEND_DIR = pathlib.Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app import observability  # noqa: E402
from app.config import Settings, settings  # noqa: E402
from app.bot_routers import alerts_worker  # noqa: E402


def _repo_root() -> pathlib.Path | None:
    here = pathlib.Path(__file__).resolve()
    for parent in here.parents:
        if (parent / "docker-compose.prod.yml").is_file() and (parent / "deploy" / "Caddyfile").is_file():
            return parent
    return None


def test_request_id_json_logs_and_pii_helpers() -> None:
    assert observability.sanitize_request_id("req-abc_123.4") == "req-abc_123.4"
    generated = observability.sanitize_request_id("bad id with spaces / <script>")
    assert len(generated) == 32 and generated.isalnum()

    q_meta = observability.safe_query_meta("Иванов Иван М8О-307Б")
    assert set(q_meta.keys()) == {"q_len", "q_hash"}
    assert "Иванов" not in json.dumps(q_meta, ensure_ascii=False)
    assert len(q_meta["q_hash"]) == 12

    f_meta = observability.safe_filename_meta("Курсовая_Иванов_М8О.pdf")
    assert f_meta["ext"] == ".pdf"
    assert "Иванов" not in json.dumps(f_meta, ensure_ascii=False)

    token = observability.request_id_var.set("req-test-42")
    try:
        formatter = observability.JsonLogFormatter()
        rec = logging.LogRecord(
            name="app.test",
            level=logging.INFO,
            pathname=__file__,
            lineno=1,
            msg="hello",
            args=(),
            exc_info=None,
        )
        parsed = json.loads(formatter.format(rec))
        assert parsed["request_id"] == "req-test-42"
        assert parsed["level"] == "INFO"
        assert parsed["logger"] == "app.test"
        assert parsed["msg"] == "hello"
        assert "ts" in parsed
    finally:
        observability.request_id_var.reset(token)

    assert observability.init_sentry("", "prod") is False

    ms_src = (BACKEND_DIR / "app" / "services" / "materials_service.py").read_text(encoding="utf-8")
    assert 'файл %s уже есть в базе (дубликат), пропуск", filename' not in ms_src
    assert "safe_filename_meta(filename)" in ms_src


def test_prometheus_metrics_format() -> None:
    observability.metrics.inc_inflight()
    observability.metrics.dec_inflight()
    observability.metrics.inc_cache("hit")
    observability.metrics.inc_cache("miss")
    observability.metrics.inc_zero_sources()
    observability.metrics.observe_stage("embed", 0.04)
    observability.metrics.observe_stage("db", 0.02)
    observability.metrics.observe_stage("rerank", 0.12)
    observability.metrics.observe_stage("llm", 1.25)

    body = observability.render_prometheus_metrics(
        outbox_counts={"pending": 2, "dead": 1},
        queue_depths={"high": 3, "bulk": 7},
        llm_snap={"live_yuan": 0.01, "yuan": 0.05, "live_calls": 4, "text_calls": 10, "vision_calls": 2},
    )
    for expected in (
        "mai_ai_search_inflight",
        'mai_rag_stage_duration_seconds_bucket{stage="embed",le="0.05"}',
        'mai_rag_stage_duration_seconds_count{stage="llm"}',
        'mai_ai_cache_total{result="hit"}',
        'mai_ai_cache_total{result="miss"}',
        "mai_ai_zero_sources_total",
        'mai_outbox_events{status="pending"} 2',
        'mai_outbox_events{status="dead"} 1',
        'mai_celery_queue_depth{queue="high"} 3',
        'mai_celery_queue_depth{queue="bulk"} 7',
        'mai_llm_cost_yuan_total{scope="live"}',
        'mai_llm_cost_yuan_total{scope="bg"}',
        'mai_llm_calls_total{scope="vision"} 2',
    ):
        assert expected in body, f"Отсутствует метрика: {expected}"


def test_prod_docs_cors_and_metrics_access() -> None:
    cfg_prod = Settings(
        _env_file=None,
        database_url="postgresql+asyncpg://u:p@localhost:5432/db",
        redis_url="redis://localhost:6379/0",
        minio_endpoint="localhost:9000",
        minio_access_key="ak",
        minio_secret_key="sk",
        app_env="prod",
    )
    assert cfg_prod.is_prod is True
    assert cfg_prod.api_docs_enabled is False
    assert cfg_prod.effective_log_format == "json"

    from app import main as main_mod

    orig_env = settings.app_env
    orig_tok = settings.metrics_token
    try:
        settings.app_env = "prod"
        settings.metrics_token = "secret-metrics-token-123"
        assert main_mod._check_metrics_access(None, None, None) is False
        assert main_mod._check_metrics_access("wrong", None, None) is False
        assert main_mod._check_metrics_access("secret-metrics-token-123", None, None) is True
        assert main_mod._check_metrics_access(None, "Bearer secret-metrics-token-123", None) is True
    finally:
        settings.app_env = orig_env
        settings.metrics_token = orig_tok

    main_src = (BACKEND_DIR / "app" / "main.py").read_text(encoding="utf-8")
    assert 'allow_methods=["*"' not in main_src
    assert 'allow_headers=["*"' not in main_src
    assert "TrustedHostMiddleware" in main_src
    assert "RequestIdMiddleware" in main_src

    assert main_mod.resolve_cors_config(["*"]) == (["*"], False)
    assert main_mod.resolve_cors_config(["https://mai.example", "*"]) == (["https://mai.example"], True)
    assert main_mod.resolve_cors_config(["http://localhost:5173"]) == (["http://localhost:5173"], True)


def test_alerts_worker_conditions_and_cooldown() -> None:
    down = alerts_worker.evaluate_alert_conditions(backend_ready=False, backend_error="ConnectError")
    assert len(down) == 1 and down[0][0] == "backend_down"

    multi = alerts_worker.evaluate_alert_conditions(
        backend_ready=True,
        status_payload={
            "scraper_ok": False,
            "scraper_error": "HTTP 503",
            "outbox_dead": 2,
            "pipeline_lock_age_sec": 1200,
            "telegram_lock_age_sec": 950,
            "llm_budget_blocked": True,
            "llm_budget_reason": "yuan limit",
        },
    )
    keys = {k for k, _msg in multi}
    assert keys == {"scraper_down", "outbox_dead", "lock_pipeline", "lock_telegram", "llm_budget"}

    # Проверка дедупа/cooldown.
    alerts_worker._LOCAL_COOLDOWNS.clear()
    sent_msgs: list[str] = []

    class _FakeBot:
        async def send_message(self, _cid, text):  # noqa: ANN001
            sent_msgs.append(text)

    class _FakeResp:
        def __init__(self, code: int, data: dict) -> None:
            self.status_code = code
            self._data = data

        def json(self):
            return self._data

    async def _fake_api(_method: str, path: str, **_kw):
        if path == "/health/ready":
            return _FakeResp(200, {"ok": True})
        return _FakeResp(200, {"scraper_ok": True, "outbox_dead": 3, "llm_budget_blocked": False})

    async def _run():
        with (
            patch.object(alerts_worker, "_admin_chat_id", return_value=12345),
            patch.object(alerts_worker, "_cur_bot", return_value=_FakeBot()),
            patch.object(alerts_worker, "_cur_api_call", return_value=_fake_api),
            patch.object(alerts_worker.bot_storage, "bot_state_get", AsyncMock(return_value=(False, None))),
            patch.object(alerts_worker.bot_storage, "bot_state_put", AsyncMock(return_value=True)),
        ):
            s1 = await alerts_worker.alerts_poll_once(now=1000.0)
            s2 = await alerts_worker.alerts_poll_once(now=1100.0)
            s3 = await alerts_worker.alerts_poll_once(now=5000.0)
            return s1, s2, s3

    s1, s2, s3 = asyncio.run(_run())
    assert (s1, s2, s3) == (1, 0, 1), f"ожидался cooldown (1, 0, 1), получено {(s1, s2, s3)}"
    assert len(sent_msgs) == 2


def test_live_endpoints_and_request_id() -> None:
    if os.getenv("SKIP_LIVE_HTTP") == "1":
        print("  SKIP live_endpoints")
        return
    import httpx

    base = os.getenv("BACKEND_URL", "http://127.0.0.1:8000")
    try:
        with httpx.Client(base_url=base, timeout=5.0) as client:
            r_live = client.get("/health/live", headers={"X-Request-ID": "gate4-req-001"})
            assert r_live.status_code == 200
            assert r_live.json() == {"ok": True}
            assert r_live.headers.get("x-request-id") == "gate4-req-001"

            r_metrics = client.get("/metrics")
            assert r_metrics.status_code == 200
            txt = r_metrics.text
            for metric_name in (
                "mai_ai_search_inflight",
                "mai_rag_stage_duration_seconds",
                "mai_ai_cache_total",
                "mai_ai_zero_sources_total",
                "mai_outbox_events",
                "mai_celery_queue_depth",
                "mai_llm_cost_yuan_total",
            ):
                assert metric_name in txt, f"Нет {metric_name} в живом /metrics"
    except httpx.ConnectError:
        print("  SKIP live_endpoints: backend недоступен")


def test_host_hardening_files() -> None:
    root = _repo_root()
    if root is None:
        print("  SKIP host_hardening_files: корень репозитория не смонтирован")
        return

    caddy = (root / "deploy" / "Caddyfile").read_text(encoding="utf-8")
    for token in (
        "ACME_EMAIL",
        "format json",
        "/metrics",
        "/docs",
        "/redoc",
        "/openapi.json",
        "/internal",
        "/internal;* /api/internal",
        ":2020 {",
        'respond /healthz "ok" 200',
        "max_size 16KB",
        "dial_timeout 5s",
        "response_header_timeout 120s",
        'X-Frame-Options "SAMEORIGIN"',
    ):
        assert token in caddy, f"Caddyfile отсутствует {token!r}"
    blocked_line = next((ln for ln in caddy.splitlines() if ln.strip().startswith("@blocked")), "")
    assert "/admin" not in blocked_line, f"/admin ошибочно добавлен в @blocked: {blocked_line}"
    for p in ("/internal", "/internal/*", "/internal;*", "/metrics", "/metrics/*", "/docs", "/docs/*", "/redoc", "/redoc/*", "/openapi.json", "/openapi.json/*"):
        assert p in blocked_line and f"/api{p}" in blocked_line, f"@blocked отсутствует {p}"
    stream_block = caddy.split("handle /api/search/ai/stream", 1)[1].split("handle /api/search/ai ", 1)[0]
    assert "request_body" in stream_block and "max_size 16KB" in stream_block

    pgb_ep = (root / "deploy" / "pgbouncer" / "entrypoint.sh").read_text(encoding="utf-8")
    assert "sed 's/\"/\"\"/g'" in pgb_ep, "pgbouncer/entrypoint.sh должен экранировать кавычки через CSV \"\""
    assert "\\\\\\\\" not in pgb_ep

    prod_compose = (root / "docker-compose.prod.yml").read_text(encoding="utf-8")
    for token in (
        "ml-service:",
        "redis-cache:",
        "pgbouncer:",
        "edge-net:",
        "data-net:",
        "internal: true",
        "read_only: true",
        "pids_limit:",
        "memswap_limit:",
        "cap_drop:",
        "ACME_EMAIL:",
        'INSTALL_ML: "false"',
        'user: "999:999"',
        "/tmp/users.acl",
        "exec redis-server --aclfile /tmp/users.acl",
    ):
        assert token in prod_compose, f"docker-compose.prod.yml отсутствует {token!r}"
    assert "env_file:" not in prod_compose
    assert "--requirepass" not in prod_compose

    for rel in ("backend/.dockerignore", "scraper/.dockerignore", "ml_service/.dockerignore"):
        di = (root / rel).read_text(encoding="utf-8")
        assert ".env.*" in di and "*.session*" in di, f"{rel} не исключает .env.* / *.session*"

    ci = (root / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    for tool in ("pip-audit", "npm audit", "gitleaks", "trivy"):
        assert tool in ci, f"ci.yml отсутствует security-скан {tool!r}"


def test_scraper_health_503_and_json_logging() -> None:
    root = _repo_root()
    if root is None:
        print("  SKIP scraper_health_503_and_json_logging: корень репозитория не смонтирован")
        return
    health_src = (root / "scraper" / "scraper" / "http" / "health.py").read_text(encoding="utf-8")
    assert "503" in health_src and "status_code = 200 if payload.get(\"ok\") is True else 503" in health_src
    log_src = (root / "scraper" / "scraper" / "logging_setup.py").read_text(encoding="utf-8")
    assert "JsonLogFormatter" in log_src and "LOG_FORMAT" in log_src
    sched_src = (root / "scraper" / "scraper" / "scheduler_state.py").read_text(encoding="utf-8")
    assert '"tg_sources_active": 0' in sched_src


CHECKS = [
    ("request_id_json_logs_and_pii_helpers", test_request_id_json_logs_and_pii_helpers),
    ("prometheus_metrics_format", test_prometheus_metrics_format),
    ("prod_docs_cors_and_metrics_access", test_prod_docs_cors_and_metrics_access),
    ("alerts_worker_conditions_and_cooldown", test_alerts_worker_conditions_and_cooldown),
    ("live_endpoints_and_request_id", test_live_endpoints_and_request_id),
    ("host_hardening_files", test_host_hardening_files),
    ("scraper_health_503_and_json_logging", test_scraper_health_503_and_json_logging),
]


def main() -> int:
    failed = 0
    for name, fn in CHECKS:
        try:
            fn()
            print(f"OK   {name}")
        except Exception as exc:  # noqa: BLE001
            import traceback

            failed += 1
            print(f"FAIL {name}: {type(exc).__name__}: {exc}")
            traceback.print_exc()
    print(f"ИТОГ: {'OK' if not failed else 'FAIL'} ({len(CHECKS)} проверок)")
    return 0 if not failed else 1


if __name__ == "__main__":
    raise SystemExit(main())
