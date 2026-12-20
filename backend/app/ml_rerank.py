"""Ленивая загрузка реранкера `DiTy/cross-encoder-russian-msmarco` (W1-02 / P1-09, B-0.6).

Используется только в API (`/search/ai`). Celery-воркеры (`worker`, `worker-bulk`)
этот модуль НЕ импортируют и не держат модель реранкера в памяти (~400–500 МБ).
"""
from __future__ import annotations

import logging
import threading
from typing import Any

from .ml_embed import run_ml_inference

logger = logging.getLogger(__name__)

RERANK_MODEL_NAME = "DiTy/cross-encoder-russian-msmarco"
RERANK_MAX_LENGTH = 512

_reranker_lock = threading.Lock()
_reranker_model: Any = None


def get_reranker_model():
    """Потокобезопасная ленивая загрузка `DiTy/cross-encoder-russian-msmarco`."""
    global _reranker_model
    if _reranker_model is None:
        with _reranker_lock:
            if _reranker_model is None:
                from sentence_transformers import CrossEncoder

                logger.info("Загрузка реранкера %s...", RERANK_MODEL_NAME)
                _reranker_model = CrossEncoder(RERANK_MODEL_NAME, max_length=RERANK_MAX_LENGTH)
    return _reranker_model


def predict_rerank(pairs: list[list[str]]):
    """Синхронный скоринг пар `[запрос, фрагмент]` моделью CrossEncoder."""
    return get_reranker_model().predict(pairs)


async def predict_rerank_async(pairs: list[list[str]]):
    """Асинхронный скоринг в выделенном ML executor (`ml-infer`)."""
    return await run_ml_inference(predict_rerank, pairs)


__all__ = [
    "RERANK_MAX_LENGTH",
    "RERANK_MODEL_NAME",
    "get_reranker_model",
    "predict_rerank",
    "predict_rerank_async",
]
