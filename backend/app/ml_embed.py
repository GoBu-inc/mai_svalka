"""Ленивая загрузка модели эмбеддингов `deepvk/USER-bge-m3` и выделенный ML executor.

W1-02 (P1-09, B-0.6):
* ни `torch`, ни `sentence_transformers` НЕ импортируются на уровне модуля;
* модель загружается потокобезопасно под `threading.Lock()` только при первом вызове;
* CPU-инференс PyTorch вынесен в отдельный ограниченный `ThreadPoolExecutor(max_workers=2)`,
  чтобы `/search/ai` не забивал дефолтный пул `asyncio.to_thread` (MinIO-стриминг,
  хэширование файлов, PIL).

Фактические параметры модели: `deepvk/USER-bge-m3`, ~568M параметров, размерность `1024`.
"""
from __future__ import annotations

import asyncio
import functools
import logging
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any, TypeVar

logger = logging.getLogger(__name__)

EMBED_MODEL_NAME = "deepvk/USER-bge-m3"
EMBED_DIM = 1024
ML_EXECUTOR_WORKERS = 2

_embed_lock = threading.Lock()
_embed_model: Any = None

_executor_lock = threading.Lock()
_ml_executor: ThreadPoolExecutor | None = None

_T = TypeVar("_T")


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
    """Запускает синхронный CPU-инференс в выделенном пуле `ml-infer`."""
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
    """Потокобезопасная ленивая загрузка `deepvk/USER-bge-m3` (~568M, 1024 dim)."""
    global _embed_model
    if _embed_model is None:
        with _embed_lock:
            if _embed_model is None:
                from sentence_transformers import SentenceTransformer

                logger.info("Загрузка модели эмбеддингов %s...", EMBED_MODEL_NAME)
                _embed_model = SentenceTransformer(EMBED_MODEL_NAME)
    return _embed_model


def get_embedding(text: str) -> list[float]:
    """Возвращает L2-нормализованный вектор текста (1024 числа, `USER-bge-m3`)."""
    return get_embed_model().encode(text, normalize_embeddings=True).tolist()


def get_embeddings(texts: list[str], batch_size: int = 16) -> list[list[float]]:
    """Батч-эмбеддинги: одна прогонка модели на пачку чанков (`1024` L2-норм. числа)."""
    if not texts:
        return []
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
