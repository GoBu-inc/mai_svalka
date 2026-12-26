"""Эмбеддинги `deepvk/USER-bge-m3`: удалённый `ml-service` или локальный fallback.

W5-03 (B-6.1):
* при заданном `ML_SERVICE_URL` запросы уходят по HTTP в `ml-service`, а `torch`
  и `sentence_transformers` вообще НЕ импортируются в `backend`/`worker`/`worker-bulk`;
* при пустом `ML_SERVICE_URL` сохраняется ленивый локальный fallback (`threading.Lock`).
"""
from __future__ import annotations

import asyncio
import functools
import logging
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any, TypeVar

from .services import ml_client

logger = logging.getLogger(__name__)

EMBED_MODEL_NAME = "deepvk/USER-bge-m3"
EMBED_DIM = 1024
ML_EXECUTOR_WORKERS = 2

_embed_lock = threading.Lock()
_embed_model: Any = None

_executor_lock = threading.Lock()
_ml_executor: ThreadPoolExecutor | None = None

_T = TypeVar("_T")


class _RemoteVector:
    """Лёгкая обёртка для совместимости с вызовом `.encode(...).tolist()`."""

    def __init__(self, values: list[float]) -> None:
        self._values = values

    def tolist(self) -> list[float]:
        return list(self._values)


class _RemoteVectorBatch(list):
    """Список векторов с `.tolist()` для совместимости с numpy.ndarray (CORE-210)."""

    def tolist(self) -> list[list[float]]:
        return [v.tolist() if hasattr(v, "tolist") else list(v) for v in self]


class _RemoteEmbedProxy:
    """Прокси над `ml-service /embed` без импорта PyTorch."""

    def encode(
        self,
        texts: str | list[str],
        batch_size: int = 16,
        normalize_embeddings: bool = True,
    ):
        if isinstance(texts, str):
            return _RemoteVector(
                ml_client.embed_text_sync(
                    texts, normalize_embeddings=normalize_embeddings
                )
            )
        vectors = ml_client.embed_texts_sync(
            list(texts),
            batch_size=batch_size,
            normalize_embeddings=normalize_embeddings,
        )
        return _RemoteVectorBatch(_RemoteVector(vec) for vec in vectors)


def _get_ml_executor() -> ThreadPoolExecutor:
    global _ml_executor
    if _ml_executor is None:
        with _executor_lock:
            if _ml_executor is None:
                _ml_executor = ThreadPoolExecutor(
                    max_workers=ML_EXECUTOR_WORKERS,
                    thread_name_prefix="ml-infer",
                )
    return _ml_executor


async def run_ml_inference(fn: Callable[..., _T], *args: Any, **kwargs: Any) -> _T:
    """Запускает синхронный инференс (или HTTP к `ml-service`) в выделенном пуле `ml-infer`."""
    loop = asyncio.get_running_loop()
    call = functools.partial(fn, *args, **kwargs) if kwargs else functools.partial(fn, *args)
    return await loop.run_in_executor(_get_ml_executor(), call)


def shutdown_ml_executor() -> None:
    """Корректно завершает выделенный пул потоков ML (вызывается из `lifespan`)."""
    global _ml_executor
    with _executor_lock:
        executor = _ml_executor
        _ml_executor = None
    if executor is not None:
        executor.shutdown(wait=False, cancel_futures=True)


def get_embed_model():
    """Возвращает remote-прокси при `ML_SERVICE_URL`, иначе ленивый `SentenceTransformer`."""
    if ml_client.is_ml_service_enabled():
        return _RemoteEmbedProxy()
    global _embed_model
    if _embed_model is None:
        with _embed_lock:
            if _embed_model is None:
                from sentence_transformers import SentenceTransformer

                logger.info("Загрузка локальной модели эмбеддингов %s...", EMBED_MODEL_NAME)
                _embed_model = SentenceTransformer(EMBED_MODEL_NAME)
    return _embed_model


def get_embedding(text: str) -> list[float]:
    """Возвращает L2-нормализованный вектор текста (1024 числа, `USER-bge-m3`)."""
    if ml_client.is_ml_service_enabled():
        return ml_client.embed_text_sync(text, normalize_embeddings=True)
    return get_embed_model().encode(text, normalize_embeddings=True).tolist()


def get_embeddings(texts: list[str], batch_size: int = 16) -> list[list[float]]:
    """Батч-эмбеддинги (`1024` L2-норм. числа) через `ml-service` или локально."""
    if not texts:
        return []
    if ml_client.is_ml_service_enabled():
        return ml_client.embed_texts_sync(
            texts, batch_size=batch_size, normalize_embeddings=True
        )
    vectors = get_embed_model().encode(
        texts, batch_size=batch_size, normalize_embeddings=True
    )
    return [vector.tolist() for vector in vectors]


__all__ = [
    "EMBED_DIM",
    "EMBED_MODEL_NAME",
    "ML_EXECUTOR_WORKERS",
    "get_embed_model",
    "get_embedding",
    "get_embeddings",
    "run_ml_inference",
    "shutdown_ml_executor",
]
