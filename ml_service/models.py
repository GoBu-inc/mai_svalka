"""Ленивая загрузка моделей и bounded threadpool с backpressure (W5-03 / B-6.1)."""
from __future__ import annotations

import asyncio
import functools
import logging
import os
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any, TypeVar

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
QUEUE_TIMEOUT_SECONDS = max(1.0, float(os.getenv("ML_QUEUE_TIMEOUT_SECONDS", "60.0") or 60.0))
PRELOAD_MODE = os.getenv("ML_PRELOAD", "none").strip().lower()

_embed_lock = threading.Lock()
_rerank_lock = threading.Lock()
_embed_model: Any = None
_rerank_model: Any = None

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


def get_embed_model():
    global _embed_model
    if _embed_model is None:
        with _embed_lock:
            if _embed_model is None:
                from sentence_transformers import SentenceTransformer

                logger.info("Загрузка модели эмбеддингов %s...", EMBED_MODEL_NAME)
                _embed_model = SentenceTransformer(EMBED_MODEL_NAME)
                logger.info("Модель эмбеддингов %s готова", EMBED_MODEL_NAME)
    return _embed_model


def get_rerank_model():
    global _rerank_model
    if _rerank_model is None:
        with _rerank_lock:
            if _rerank_model is None:
                from sentence_transformers import CrossEncoder

                logger.info("Загрузка модели реранкера %s...", RERANK_MODEL_NAME)
                _rerank_model = CrossEncoder(RERANK_MODEL_NAME, max_length=RERANK_MAX_LENGTH)
                logger.info("Модель реранкера %s готова", RERANK_MODEL_NAME)
    return _rerank_model


def encode_texts(
    texts: list[str],
    *,
    batch_size: int = 16,
    normalize_embeddings: bool = True,
) -> list[list[float]]:
    if not texts:
        return []
    effective_batch = max(1, min(int(batch_size), MAX_BATCH_SIZE))
    model = get_embed_model()
    vectors: list[list[float]] = []
    for offset in range(0, len(texts), effective_batch):
        chunk = texts[offset : offset + effective_batch]
        encoded = model.encode(
            chunk,
            batch_size=effective_batch,
            normalize_embeddings=bool(normalize_embeddings),
        )
        vectors.extend(vec.tolist() if hasattr(vec, "tolist") else list(vec) for vec in encoded)
    return vectors


def score_pairs(pairs: list[list[str]], *, batch_size: int = 16) -> list[float]:
    if not pairs:
        return []
    effective_batch = max(1, min(int(batch_size), MAX_BATCH_SIZE))
    model = get_rerank_model()
    scores: list[float] = []
    for offset in range(0, len(pairs), effective_batch):
        chunk = pairs[offset : offset + effective_batch]
        raw = model.predict(chunk)
        if hasattr(raw, "tolist"):
            raw = raw.tolist()
        scores.extend(float(val) for val in raw)
    return scores


def preload_models() -> None:
    if PRELOAD_MODE in {"embed", "all"}:
        get_embed_model()
    if PRELOAD_MODE == "all":
        get_rerank_model()


def status() -> dict[str, Any]:
    return {
        "ok": True,
        "embed_loaded": _embed_model is not None,
        "rerank_loaded": _rerank_model is not None,
        "embed_model": EMBED_MODEL_NAME,
        "rerank_model": RERANK_MODEL_NAME,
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
