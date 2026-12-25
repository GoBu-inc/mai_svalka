"""HTTP-клиент изолированного `ml-service` с keep-alive пулом и ретраями (W5-03 / B-6.1)."""
from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

import httpx

from ..config import settings
from ..http_clients import use_async_http_client, use_sync_http_client

logger = logging.getLogger(__name__)

_RETRYABLE_STATUS_CODES = frozenset({502, 503, 504})
_RETRY_BACKOFF_SECONDS = (0.3, 0.8, 1.5)


class MLServiceError(RuntimeError):
    """Ошибка обращения к `ml-service` после исчерпания попыток."""


def ml_service_url() -> str:
    return str(getattr(settings, "ml_service_url", "") or "").strip().rstrip("/")


def is_ml_service_enabled() -> bool:
    return bool(ml_service_url())


def _timeout_seconds() -> float:
    return max(2.0, float(getattr(settings, "ml_service_timeout", 60.0) or 60.0))


def _max_retries() -> int:
    return max(0, int(getattr(settings, "ml_service_retries", 2) or 0))


def _backoff_for(attempt: int) -> float:
    idx = min(max(0, attempt), len(_RETRY_BACKOFF_SECONDS) - 1)
    return _RETRY_BACKOFF_SECONDS[idx]


def _is_retryable_exc(exc: Exception) -> bool:
    return isinstance(
        exc,
        (
            httpx.ConnectError,
            httpx.ConnectTimeout,
            httpx.ReadTimeout,
            httpx.RemoteProtocolError,
        ),
    )


def _post_sync(path: str, payload: dict[str, Any]) -> dict[str, Any]:
    base = ml_service_url()
    if not base:
        raise MLServiceError("ML_SERVICE_URL не задан")
    url = f"{base}{path}"
    timeout = _timeout_seconds()
    retries = _max_retries()
    last_exc: Exception | None = None
    for attempt in range(retries + 1):
        try:
            with use_sync_http_client(
                "ml_service",
                client_cls=httpx.Client,
                trust_env=False,
                timeout=timeout,
            ) as (client, is_pooled):
                kwargs = {"timeout": timeout} if is_pooled else {}
                resp = client.post(url, json=payload, **kwargs)
            if resp.status_code in _RETRYABLE_STATUS_CODES and attempt < retries:
                time.sleep(_backoff_for(attempt))
                continue
            if resp.status_code >= 400:
                raise MLServiceError(f"ml-service {path} HTTP {resp.status_code}: {resp.text[:200]}")
            return resp.json()
        except Exception as exc:  # noqa: BLE001
            if _is_retryable_exc(exc) and attempt < retries:
                last_exc = exc
                time.sleep(_backoff_for(attempt))
                continue
            if isinstance(exc, MLServiceError):
                raise
            last_exc = exc
            break
    raise MLServiceError(f"ml-service {path} недоступен: {type(last_exc).__name__}: {last_exc}")


async def _post_async(path: str, payload: dict[str, Any]) -> dict[str, Any]:
    base = ml_service_url()
    if not base:
        raise MLServiceError("ML_SERVICE_URL не задан")
    url = f"{base}{path}"
    timeout = _timeout_seconds()
    retries = _max_retries()
    last_exc: Exception | None = None
    for attempt in range(retries + 1):
        try:
            async with use_async_http_client(
                "ml_service",
                client_cls=httpx.AsyncClient,
                trust_env=False,
                timeout=timeout,
            ) as (client, is_pooled):
                kwargs = {"timeout": timeout} if is_pooled else {}
                resp = await client.post(url, json=payload, **kwargs)
            if resp.status_code in _RETRYABLE_STATUS_CODES and attempt < retries:
                await asyncio.sleep(_backoff_for(attempt))
                continue
            if resp.status_code >= 400:
                raise MLServiceError(f"ml-service {path} HTTP {resp.status_code}: {resp.text[:200]}")
            return resp.json()
        except Exception as exc:  # noqa: BLE001
            if _is_retryable_exc(exc) and attempt < retries:
                last_exc = exc
                await asyncio.sleep(_backoff_for(attempt))
                continue
            if isinstance(exc, MLServiceError):
                raise
            last_exc = exc
            break
    raise MLServiceError(f"ml-service {path} недоступен: {type(last_exc).__name__}: {last_exc}")


def embed_texts_sync(
    texts: list[str],
    *,
    batch_size: int = 16,
    normalize_embeddings: bool = True,
) -> list[list[float]]:
    if not texts:
        return []
    result: list[list[float]] = []
    chunk_size = 64
    for offset in range(0, len(texts), chunk_size):
        batch = texts[offset : offset + chunk_size]
        data = _post_sync(
            "/embed",
            {
                "texts": batch,
                "batch_size": max(1, min(int(batch_size), 256)),
                "normalize_embeddings": bool(normalize_embeddings),
            },
        )
        embeddings = data.get("embeddings")
        if not isinstance(embeddings, list) or len(embeddings) != len(batch):
            raise MLServiceError("ml-service /embed вернул некорректное число векторов")
        result.extend(embeddings)
    return result


def embed_text_sync(text: str, *, normalize_embeddings: bool = True) -> list[float]:
    return embed_texts_sync([text], batch_size=1, normalize_embeddings=normalize_embeddings)[0]


def rerank_pairs_sync(pairs: list[list[str]], *, batch_size: int = 16) -> list[float]:
    if not pairs:
        return []
    data = _post_sync(
        "/rerank",
        {
            "pairs": [[str(a), str(b)] for a, b in pairs],
            "batch_size": max(1, min(int(batch_size), 256)),
        },
    )
    scores = data.get("scores")
    if not isinstance(scores, list) or len(scores) != len(pairs):
        raise MLServiceError("ml-service /rerank вернул некорректное число скоров")
    return [float(s) for s in scores]


async def rerank_pairs_async(pairs: list[list[str]], *, batch_size: int = 16) -> list[float]:
    if not pairs:
        return []
    data = await _post_async(
        "/rerank",
        {
            "pairs": [[str(a), str(b)] for a, b in pairs],
            "batch_size": max(1, min(int(batch_size), 256)),
        },
    )
    scores = data.get("scores")
    if not isinstance(scores, list) or len(scores) != len(pairs):
        raise MLServiceError("ml-service /rerank вернул некорректное число скоров")
    return [float(s) for s in scores]


async def check_ml_health_async(*, timeout: float = 2.5) -> tuple[bool, dict[str, Any] | str]:
    base = ml_service_url()
    if not base:
        return True, "local"
    try:
        async with use_async_http_client(
            "ml_service_health",
            client_cls=httpx.AsyncClient,
            trust_env=False,
            timeout=timeout,
        ) as (client, is_pooled):
            kwargs = {"timeout": timeout} if is_pooled else {}
            resp = await client.get(f"{base}/health", **kwargs)
        if resp.status_code == 200:
            payload = resp.json()
            return bool(payload.get("ok", True)), payload
        return False, f"HTTP {resp.status_code}"
    except Exception as exc:  # noqa: BLE001
        return False, f"{type(exc).__name__}: {exc}"


__all__ = [
    "MLServiceError",
    "check_ml_health_async",
    "embed_text_sync",
    "embed_texts_sync",
    "is_ml_service_enabled",
    "ml_service_url",
    "rerank_pairs_async",
    "rerank_pairs_sync",
]
