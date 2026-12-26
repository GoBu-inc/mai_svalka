"""Ленивая загрузка бэкендов инференса и bounded threadpool с backpressure."""
from __future__ import annotations

import asyncio
import functools
import logging
import os
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any, TypeVar

from .backends import (
    EmbedderBackend,
    RerankerBackend,
    create_embedder_backend,
    create_reranker_backend,
    parse_backend_name,
    resolve_intra_threads,
)
from .onnx_exporter import resolve_onnx_cache_dir
from .onnx_quantizer import resolve_reduce_range

os.environ.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")
os.environ.setdefault("TOKENIZERS_PARALLELISM", "false")

logger = logging.getLogger("ml_service.models")

EMBED_MODEL_NAME = os.getenv("ML_EMBED_MODEL", "deepvk/USER-bge-m3").strip() or "deepvk/USER-bge-m3"
RERANK_MODEL_NAME = (
    os.getenv("ML_RERANK_MODEL", "DiTy/cross-encoder-russian-msmarco").strip()
    or "DiTy/cross-encoder-russian-msmarco"
)
RERANK_MAX_LENGTH = max(64, int(os.getenv("ML_RERANK_MAX_LENGTH", "512") or 512))
MAX_CONCURRENT = max(1, int(os.getenv("ML_MAX_CONCURRENT", "2") or 2))
MAX_BATCH_SIZE = max(1, int(os.getenv("ML_MAX_BATCH_SIZE", "32") or 32))
QUEUE_TIMEOUT_SECONDS = max(
    0.5,
    float(os.getenv("ML_QUEUE_TIMEOUT_SECONDS", os.getenv("ML_QUEUE_TIMEOUT_SEC", "60.0")) or 60.0),
)
PRELOAD_MODE = os.getenv("ML_PRELOAD", "none").strip().lower()

EMBED_BACKEND = parse_backend_name(os.getenv("ML_EMBED_BACKEND"), default="onnx_int8")
RERANK_BACKEND = parse_backend_name(os.getenv("ML_RERANK_BACKEND"), default="onnx_int8")
ONNX_INTRA_THREADS = resolve_intra_threads(
    os.getenv("ML_ONNX_INTRA_THREADS"),
    max_concurrent=MAX_CONCURRENT,
)
ONNX_CACHE_DIR = resolve_onnx_cache_dir(os.getenv("ML_ONNX_CACHE_DIR"))
ONNX_REDUCE_RANGE = resolve_reduce_range(os.getenv("ML_ONNX_REDUCE_RANGE"))

_export_lock = threading.Lock()
_embed_backend: EmbedderBackend | None = None
_rerank_backend: RerankerBackend | None = None

_executor_lock = threading.Lock()
_executor: ThreadPoolExecutor | None = None
_semaphores: dict[int, tuple[asyncio.AbstractEventLoop, asyncio.Semaphore]] = {}

_T = TypeVar("_T")


class QueueTimeoutError(TimeoutError):
    """Превышено ожидание слота инференса (backpressure)."""


def _get_executor() -> ThreadPoolExecutor:
    global _executor
    if _executor is None:
        with _executor_lock:
            if _executor is None:
                _executor = ThreadPoolExecutor(
                    max_workers=MAX_CONCURRENT,
                    thread_name_prefix="ml-svc",
                )
    return _executor


def _get_semaphore() -> asyncio.Semaphore:
    loop = asyncio.get_running_loop()
    key = id(loop)
    entry = _semaphores.get(key)
    if entry is not None and entry[0] is loop:
        return entry[1]
    stale = [k for k, (saved_loop, _sem) in _semaphores.items() if saved_loop.is_closed()]
    for k in stale:
        _semaphores.pop(k, None)
    sem = asyncio.Semaphore(MAX_CONCURRENT)
    _semaphores[key] = (loop, sem)
    return sem


async def run_with_backpressure(fn: Callable[..., _T], *args: Any, **kwargs: Any) -> _T:
    """Выполняет синхронный инференс в пуле с ограничением `ML_MAX_CONCURRENT`."""
    sem = _get_semaphore()
    try:
        await asyncio.wait_for(sem.acquire(), timeout=QUEUE_TIMEOUT_SECONDS)
    except asyncio.TimeoutError as exc:
        raise QueueTimeoutError("ML-сервис перегружен, повторите запрос позже") from exc
    try:
        loop = asyncio.get_running_loop()
        call = functools.partial(fn, *args, **kwargs) if kwargs else functools.partial(fn, *args)
        return await loop.run_in_executor(_get_executor(), call)
    finally:
        sem.release()


def get_embed_model() -> EmbedderBackend:
    global _embed_backend
    if _embed_backend is None:
        with _export_lock:
            if _embed_backend is None:
                _embed_backend = create_embedder_backend(
                    EMBED_BACKEND,
                    EMBED_MODEL_NAME,
                    intra_threads=ONNX_INTRA_THREADS,
                    cache_dir=ONNX_CACHE_DIR,
                    reduce_range=ONNX_REDUCE_RANGE,
                )
    return _embed_backend


def get_rerank_model() -> RerankerBackend:
    global _rerank_backend
    if _rerank_backend is None:
        with _export_lock:
            if _rerank_backend is None:
                _rerank_backend = create_reranker_backend(
                    RERANK_BACKEND,
                    RERANK_MODEL_NAME,
                    max_length=RERANK_MAX_LENGTH,
                    intra_threads=ONNX_INTRA_THREADS,
                    cache_dir=ONNX_CACHE_DIR,
                    reduce_range=ONNX_REDUCE_RANGE,
                )
    return _rerank_backend


def encode_texts(
    texts: list[str],
    *,
    batch_size: int = 16,
    normalize_embeddings: bool = True,
) -> list[list[float]]:
    if not texts:
        return []
    effective_batch = max(1, min(int(batch_size), MAX_BATCH_SIZE))
    backend = get_embed_model()
    return backend.encode(
        texts,
        batch_size=effective_batch,
        normalize_embeddings=bool(normalize_embeddings),
    )


def score_pairs(pairs: list[list[str]], *, batch_size: int = 16) -> list[float]:
    if not pairs:
        return []
    effective_batch = max(1, min(int(batch_size), MAX_BATCH_SIZE))
    backend = get_rerank_model()
    return backend.predict(pairs, batch_size=effective_batch)


def preload_models() -> None:
    if PRELOAD_MODE in {"embed", "all"}:
        get_embed_model()
    if PRELOAD_MODE == "all":
        get_rerank_model()


def status() -> dict[str, Any]:
    return {
        "ok": True,
        "embed_loaded": _embed_backend is not None,
        "rerank_loaded": _rerank_backend is not None,
        "embed_model": EMBED_MODEL_NAME,
        "rerank_model": RERANK_MODEL_NAME,
        "embed_backend": _embed_backend.backend_name if _embed_backend is not None else EMBED_BACKEND,
        "rerank_backend": _rerank_backend.backend_name if _rerank_backend is not None else RERANK_BACKEND,
        "max_concurrent": MAX_CONCURRENT,
        "max_batch_size": MAX_BATCH_SIZE,
    }


def shutdown() -> None:
    global _executor
    with _executor_lock:
        executor = _executor
        _executor = None
    if executor is not None:
        executor.shutdown(wait=False, cancel_futures=True)
