"""Наблюдаемость API: `X-Request-ID`, JSON-логи, маскировка ПДн, Prometheus `/metrics` и Sentry.

W5-04 (B-5.1, P2-20): чистый stdlib без тяжёлых внешних зависимостей;
`sentry_sdk` подключается опционально (no-op, если `SENTRY_DSN` пуст или пакет не установлен).
"""
from __future__ import annotations

import contextvars
import hashlib
import json
import logging
import re
import sys
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from starlette.middleware.base import BaseHTTPMiddleware

request_id_var: contextvars.ContextVar[str] = contextvars.ContextVar("request_id", default="-")
_REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")

RAG_STAGES = ("embed", "db", "rerank", "llm")
HISTOGRAM_BUCKETS: tuple[float, ...] = (
    0.01,
    0.05,
    0.1,
    0.25,
    0.5,
    1.0,
    2.5,
    5.0,
    10.0,
    30.0,
    60.0,
)


def sanitize_request_id(raw: str | None) -> str:
    val = str(raw or "").strip()
    if val and _REQUEST_ID_RE.match(val):
        return val
    return uuid.uuid4().hex


def safe_query_meta(q: str | None) -> dict[str, Any]:
    """Безопасное описание поискового запроса для логов (без сырого текста/ПДн)."""
    text_val = str(q or "")
    digest = hashlib.sha256(text_val.encode("utf-8", "replace")).hexdigest()[:12]
    return {"q_len": len(text_val), "q_hash": digest}


def safe_filename_meta(filename: str | None) -> dict[str, Any]:
    """Безопасное описание имени файла для логов (только расширение и длина)."""
    name = str(filename or "")
    ext = Path(name).suffix.lower()[:16] if name else ""
    return {"ext": ext or "none", "name_len": len(name)}


class RequestIdMiddleware(BaseHTTPMiddleware):
    """Генерирует/пробрасывает `X-Request-ID` через `contextvars` в ответы и JSON-логи."""

    async def dispatch(self, request, call_next):
        req_id = sanitize_request_id(request.headers.get("x-request-id"))
        token = request_id_var.set(req_id)
        try:
            response = await call_next(request)
            response.headers["X-Request-ID"] = req_id
            return response
        finally:
            request_id_var.reset(token)


class JsonLogFormatter(logging.Formatter):
    """Однострочный структурированный JSON-форматтер с `request_id`."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": datetime.fromtimestamp(record.created, tz=timezone.utc).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
            "request_id": request_id_var.get(),
        }
        if record.exc_info:
            payload["exc"] = self.formatException(record.exc_info)
        return json.dumps(payload, ensure_ascii=False)


def configure_logging(log_format: str = "text", log_level: str = "INFO") -> None:
    level = getattr(logging, str(log_level or "INFO").upper(), logging.INFO)
    root = logging.getLogger()
    root.setLevel(level)
    if str(log_format or "text").lower() == "json":
        formatter: logging.Formatter = JsonLogFormatter()
    else:
        formatter = logging.Formatter(
            "%(asctime)s | %(levelname)-7s | %(name)s | %(message)s"
        )
    if not root.handlers:
        handler = logging.StreamHandler(sys.stdout)
        handler.setFormatter(formatter)
        root.addHandler(handler)
    else:
        for handler in root.handlers:
            handler.setFormatter(formatter)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)


def init_sentry(dsn: str | None, app_env: str = "dev") -> bool:
    """Опциональная инициализация Sentry (мягкий no-op без DSN или пакета)."""
    target = str(dsn or "").strip()
    if not target:
        return False
    try:
        import sentry_sdk  # type: ignore[import-not-found]
    except ImportError:
        logging.getLogger(__name__).info(
            "SENTRY_DSN задан, но пакет sentry_sdk не установлен — инициализация пропущена"
        )
        return False
    sentry_sdk.init(dsn=target, environment=str(app_env or "dev"))
    return True


class _MetricsRegistry:
    """Лёгкий потокобезопасный реестр метрик Prometheus exposition v0.0.4."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.ai_search_inflight = 0
        self.ai_cache_total: dict[str, int] = {"hit": 0, "miss": 0}
        self.ai_zero_sources_total = 0
        self.stage_counts: dict[str, int] = {s: 0 for s in RAG_STAGES}
        self.stage_sums: dict[str, float] = {s: 0.0 for s in RAG_STAGES}
        self.stage_buckets: dict[str, list[int]] = {
            s: [0] * len(HISTOGRAM_BUCKETS) for s in RAG_STAGES
        }

    def inc_inflight(self) -> None:
        with self._lock:
            self.ai_search_inflight += 1

    def dec_inflight(self) -> None:
        with self._lock:
            self.ai_search_inflight = max(0, self.ai_search_inflight - 1)

    def inc_cache(self, result: str) -> None:
        key = "hit" if result == "hit" else "miss"
        with self._lock:
            self.ai_cache_total[key] = self.ai_cache_total.get(key, 0) + 1

    def inc_zero_sources(self) -> None:
        with self._lock:
            self.ai_zero_sources_total += 1

    def observe_stage(self, stage: str, duration_seconds: float) -> None:
        if stage not in self.stage_counts:
            return
        val = max(0.0, float(duration_seconds))
        with self._lock:
            self.stage_counts[stage] += 1
            self.stage_sums[stage] += val
            buckets = self.stage_buckets[stage]
            for idx, bound in enumerate(HISTOGRAM_BUCKETS):
                if val <= bound:
                    buckets[idx] += 1

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {
                "inflight": self.ai_search_inflight,
                "cache": dict(self.ai_cache_total),
                "zero_sources": self.ai_zero_sources_total,
                "stage_counts": dict(self.stage_counts),
                "stage_sums": dict(self.stage_sums),
                "stage_buckets": {k: list(v) for k, v in self.stage_buckets.items()},
            }


metrics = _MetricsRegistry()


class StageTimer:
    """Контекст-менеджер замера длительности этапа RAG (`embed`/`db`/`rerank`/`llm`)."""

    def __init__(self, stage: str) -> None:
        self._stage = stage
        self._started = 0.0

    def __enter__(self) -> StageTimer:
        self._started = time.perf_counter()
        return self

    def __exit__(self, *_exc) -> None:
        metrics.observe_stage(self._stage, time.perf_counter() - self._started)


def render_prometheus_metrics(
    *,
    outbox_counts: dict[str, int] | None = None,
    queue_depths: dict[str, int] | None = None,
    llm_snap: dict[str, Any] | None = None,
) -> str:
    """Рендерит все 7 групп метрик в валидном Prometheus text format v0.0.4."""
    snap = metrics.snapshot()
    ob = outbox_counts or {}
    qd = queue_depths or {}
    ls = llm_snap or {}

    lines: list[str] = [
        "# HELP mai_ai_search_inflight Active /search/ai requests currently executing.",
        "# TYPE mai_ai_search_inflight gauge",
        f"mai_ai_search_inflight {int(snap['inflight'])}",
        "# HELP mai_rag_stage_duration_seconds Latency histogram of RAG pipeline stages.",
        "# TYPE mai_rag_stage_duration_seconds histogram",
    ]
    for stage in RAG_STAGES:
        buckets = snap["stage_buckets"][stage]
        for bound, count in zip(HISTOGRAM_BUCKETS, buckets):
            lines.append(
                f'mai_rag_stage_duration_seconds_bucket{{stage="{stage}",le="{bound}"}} {count}'
            )
        total_cnt = int(snap["stage_counts"][stage])
        total_sum = float(snap["stage_sums"][stage])
        lines.append(
            f'mai_rag_stage_duration_seconds_bucket{{stage="{stage}",le="+Inf"}} {total_cnt}'
        )
        lines.append(
            f'mai_rag_stage_duration_seconds_sum{{stage="{stage}"}} {total_sum:.6f}'
        )
        lines.append(
            f'mai_rag_stage_duration_seconds_count{{stage="{stage}"}} {total_cnt}'
        )

    lines.extend(
        [
            "# HELP mai_ai_cache_total Total /search/ai cache lookups by result.",
            "# TYPE mai_ai_cache_total counter",
            f'mai_ai_cache_total{{result="hit"}} {int(snap["cache"].get("hit", 0))}',
            f'mai_ai_cache_total{{result="miss"}} {int(snap["cache"].get("miss", 0))}',
            "# HELP mai_ai_zero_sources_total Total /search/ai answers with zero confident sources.",
            "# TYPE mai_ai_zero_sources_total counter",
            f"mai_ai_zero_sources_total {int(snap['zero_sources'])}",
            "# HELP mai_outbox_events Current number of outbox_events rows by status.",
            "# TYPE mai_outbox_events gauge",
            f'mai_outbox_events{{status="pending"}} {int(ob.get("pending", 0))}',
            f'mai_outbox_events{{status="dead"}} {int(ob.get("dead", 0))}',
            "# HELP mai_celery_queue_depth Current Redis queue length for Celery queues.",
            "# TYPE mai_celery_queue_depth gauge",
            f'mai_celery_queue_depth{{queue="high"}} {int(qd.get("high", 0))}',
            f'mai_celery_queue_depth{{queue="bulk"}} {int(qd.get("bulk", 0))}',
            f'mai_celery_queue_depth{{queue="bulk-fast"}} {int(qd.get("bulk-fast", 0))}',
            f'mai_celery_queue_depth{{queue="celery"}} {int(qd.get("celery", 0))}',
            "# HELP mai_llm_cost_yuan_total Daily DeepSeek cost in yuan by scope (MSK day).",
            "# TYPE mai_llm_cost_yuan_total gauge",
            f'mai_llm_cost_yuan_total{{scope="live"}} {float(ls.get("live_yuan") or 0.0):.8f}',
            f'mai_llm_cost_yuan_total{{scope="bg"}} {float(ls.get("yuan") or 0.0):.8f}',
            f'mai_llm_cost_yuan_total{{scope="vision"}} {float(ls.get("vision_yuan") or 0.0):.8f}',
            "# HELP mai_llm_calls_total Daily DeepSeek calls by scope (MSK day).",
            "# TYPE mai_llm_calls_total gauge",
            f'mai_llm_calls_total{{scope="live"}} {int(ls.get("live_calls") or 0)}',
            f'mai_llm_calls_total{{scope="bg"}} {int(ls.get("text_calls") or 0)}',
            f'mai_llm_calls_total{{scope="vision"}} {int(ls.get("vision_calls") or 0)}',
            "",
        ]
    )
    return "\n".join(lines)


__all__ = [
    "HISTOGRAM_BUCKETS",
    "RAG_STAGES",
    "JsonLogFormatter",
    "RequestIdMiddleware",
    "StageTimer",
    "configure_logging",
    "init_sentry",
    "metrics",
    "render_prometheus_metrics",
    "request_id_var",
    "safe_filename_meta",
    "safe_query_meta",
    "sanitize_request_id",
]
